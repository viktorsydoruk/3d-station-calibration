# SPDX-FileCopyrightText: 2026 Forschungszentrum Jülich GmbH
# SPDX-License-Identifier: Apache-2.0

"""Application service shared by incremental calibration frontends."""

__all__ = ["CalibrationService"]

from collections.abc import Callable

import numpy as np

from .debug import DebugInfo
from .models import CalibrationObservation, CalibrationResult, ObservationRejection
from .pointcache import PointCacheData, build_point_cache
from .readiness import ReadinessStatus
from .session import CalibrationSession
from .settings import Settings
from .stop import StopReason
from .vision import (
    BACKGROUND_REFERENCE_REASON,
    BackgroundModel,
    ImageAnalysisResult,
    SphereObservation,
    analyze_image,
    analyze_image_bytes,
    build_background,
    decode_image,
    split_image,
)
from .vision.debug import store_background_reference


class CalibrationService:
    """
        Coordinate image analysis and a calibration session.

        This is the seam used by frontends that receive one image at a time. It
        owns the settings-to-analysis mapping and delegates all fit policy,
        readiness, and observation storage to :class:`CalibrationSession`.
    """

    def __init__(self,
                 settings: Settings,
                 print_debug: DebugInfo | None = None,
                 *,
                 session: CalibrationSession | None = None,
                 fit_every_n: int | None = 1,
                 apply_radius_filter: bool = True) -> None:
        self.settings = settings
        self.print_debug = (
            print_debug if print_debug is not None else DebugInfo(settings.debug)
        )
        self.session = (
            session
            if session is not None
            else CalibrationSession(
                settings,
                self.print_debug,
                fit_every_n=fit_every_n,
                apply_radius_filter=apply_radius_filter,
            )
        )
        self._image_index = 0
        self._frames: list[tuple[np.ndarray, ImageAnalysisResult]] = []
        self._background_model: BackgroundModel | None = None
        self._pending_background: list[
            tuple[np.ndarray, np.ndarray, str | None]
        ] = []

    @property
    def frames(self) -> tuple[tuple[np.ndarray, ImageAnalysisResult], ...]:
        """Per-frame analyses in arrival order, including rejected frames."""
        self._flush_background()
        return tuple(
            (robot_position.copy(), analysis)
            for robot_position, analysis in self._frames
        )

    def point_cache_data(self) -> PointCacheData:
        """Return the point-cache columns for every frame received so far."""
        self._flush_background()
        return build_point_cache(self._frames)

    def add_observation(self,
                        observation: CalibrationObservation,
                        *,
                        fit: bool | None = None) -> CalibrationResult | None:
        """Add one already analyzed observation."""
        if isinstance(observation, CalibrationObservation):
            self._record_observation(observation)
        return self.session.add_observation(observation, fit=fit)

    def add_analysis(self,
                     analysis: ImageAnalysisResult,
                     robot_position: np.ndarray,
                     *,
                     source: str | None = None,
                     fit: bool | None = None) -> CalibrationResult | None:
        """Add one analyzed image and its matching robot position."""
        self._frames.append(
            (
                np.asarray(robot_position, dtype=np.float64).reshape(3).copy(),
                analysis,
            )
        )
        return self.session.add_analysis(
            analysis,
            robot_position,
            source=source,
            fit=fit,
        )

    def _record_observation(self, observation: CalibrationObservation) -> None:
        """Record an already analyzed observation for the point cache."""
        reconstructed = ImageAnalysisResult(
            observation=SphereObservation(
                x=float(observation.image_center[0]),
                y=float(observation.image_center[1]),
                radius=observation.radius,
                sigma=observation.sigma,
                center_covariance=observation.center_covariance,
                binary_radius=observation.binary_radius,
                edge_method=observation.edge_method,
                fallback_reason=observation.fallback_reason,
            ),
            direction=observation.direction,
            image_shape=observation.image_shape,
            edge_method=observation.edge_method,
            fallback_reason=observation.fallback_reason,
        )
        self._frames.append(
            (
                observation.robot_position.copy(),
                reconstructed,
            )
        )

    def add_rejection(self, rejection: ObservationRejection) -> None:
        """Record one rejected image."""
        self.session.add_rejection(rejection)

    def add_image_bytes(self,
                        image_bytes: bytes,
                        robot_position: np.ndarray,
                        *,
                        source: str | None = None,
                        fit: bool | None = None) -> CalibrationResult | None:
        """
            Analyze one encoded image and add it to the calibration session.

            The robot position must already be expressed in the same coordinate
            system as the observations produced by the folder workflow.
        """
        if self.settings.background_mode == "none":
            image_index = self._image_index
            self._image_index += 1
            return self._analyze_and_add(
                lambda: analyze_image_bytes(
                    image_bytes,
                    **self._analysis_kwargs(image_index),
                ),
                robot_position,
                source=source,
                fit=fit,
            )

        try:
            image_gray, image_color = decode_image(image_bytes)
        except Exception as exc:  # noqa: BLE001 - bad frames must not abort the RPC
            return self._add_failure(
                exc, robot_position, source=source, fit=fit
            )
        return self._add_gray_frame(
            image_gray,
            image_color,
            robot_position,
            source=source,
            fit=fit,
        )

    def add_image_array(self,
                        image: np.ndarray,
                        robot_position: np.ndarray,
                        *,
                        source: str | None = None,
                        fit: bool | None = None) -> CalibrationResult | None:
        """
            Analyze one raw NumPy image and add it to the calibration session.

            Two-dimensional arrays are interpreted as raw Bayer frames, matching
            the folder workflow. Three-channel arrays are interpreted as BGR.
            The robot position must already be expressed in the same coordinate
            system as the observations produced by the folder workflow.
        """
        if self.settings.background_mode == "none":
            image_index = self._image_index
            self._image_index += 1

            def analyze() -> ImageAnalysisResult:
                image_gray, image_color = split_image(image)
                return analyze_image(
                    image_gray,
                    image_color,
                    **self._analysis_kwargs(image_index),
                )

            return self._analyze_and_add(
                analyze,
                robot_position,
                source=source,
                fit=fit,
            )

        try:
            image_gray, image_color = split_image(image)
        except Exception as exc:  # noqa: BLE001 - bad frames must not abort the RPC
            return self._add_failure(
                exc, robot_position, source=source, fit=fit
            )
        return self._add_gray_frame(
            image_gray,
            image_color,
            robot_position,
            source=source,
            fit=fit,
        )

    def _add_gray_frame(self,
                        image_gray: np.ndarray,
                        image_color: np.ndarray | None,
                        robot_position: np.ndarray,
                        *,
                        source: str | None,
                        fit: bool | None) -> CalibrationResult | None:
        """Route one decoded frame through the configured background mode."""
        mode = self.settings.background_mode

        if mode == "first":
            if self._background_model is None:
                self._background_model = BackgroundModel.from_first(image_gray)
                self._store_background_debug(self._background_model)
                return self._add_background_reference(
                    image_gray.shape,
                    robot_position,
                    source=source,
                    fit=fit,
                )
            return self._analyze_with_background(
                image_gray,
                image_color,
                robot_position,
                self._background_model,
                source=source,
                fit=fit,
            )

        # mode == "median": buffer until the configured number of frames is
        # available, then build the per-pixel reference and analyze every
        # buffered frame in arrival order.
        self._pending_background.append(
            (
                np.array(image_gray, copy=True),
                np.array(robot_position, dtype=np.float64).reshape(3).copy(),
                source,
            )
        )
        if len(self._pending_background) < self.settings.background_frames:
            return None
        return self._flush_background(fit=fit)

    def _flush_background(
        self,
        *,
        fit: bool | None = None,
    ) -> CalibrationResult | None:
        """Build the median background from buffered frames and analyze them."""
        if not self._pending_background:
            return None
        if self.settings.background_mode != "median":
            # ``first`` mode never buffers; keep the invariant explicit.
            return None

        pending = self._pending_background
        self._pending_background = []
        model = build_background(
            [frame for frame, _, _ in pending],
            percentile=self.settings.background_percentile,
        )
        self._background_model = model
        self._store_background_debug(model)

        result = None
        for image_gray, robot_position, source in pending:
            result = self._analyze_with_background(
                image_gray,
                None,
                robot_position,
                model,
                source=source,
                fit=fit,
            )
        return result

    def _store_background_debug(self, model: BackgroundModel) -> None:
        """Write the estimated background when debug output is enabled."""
        if not (
            self.settings.store_debug_images or self.print_debug.debug
        ):
            return
        try:
            target = store_background_reference(
                model.reference,
                self.settings.debug_folder,
            )
        except Exception as error:  # noqa: BLE001 - debug output is optional
            self.print_debug(f"background reference debug image failed: {error}")
            return
        self.print_debug(f"background reference stored in {target.parent}")

    def _analyze_with_background(self,
                                 image_gray: np.ndarray,
                                 image_color: np.ndarray | None,
                                 robot_position: np.ndarray,
                                 model: BackgroundModel,
                                 *,
                                 source: str | None,
                                 fit: bool | None) -> CalibrationResult | None:
        """Analyze one frame with a background reference model."""
        image_index = self._image_index
        self._image_index += 1
        return self._analyze_and_add(
            lambda: analyze_image(
                image_gray,
                image_color,
                **self._analysis_kwargs(image_index),
                background=model.reference,
            ),
            robot_position,
            source=source,
            fit=fit,
        )

    def _add_background_reference(self,
                                  image_shape: tuple[int, int],
                                  robot_position: np.ndarray,
                                  *,
                                  source: str | None,
                                  fit: bool | None) -> CalibrationResult | None:
        """Record the dedicated reference frame as a rejected analysis."""
        image_index = self._image_index
        self._image_index += 1
        self.print_debug(
            f"{image_index:>03d} image - background reference frame"
            + (f": {source}" if source else "")
        )
        return self.add_analysis(
            ImageAnalysisResult(
                observation=None,
                direction=0,
                image_shape=(int(image_shape[0]), int(image_shape[1])),
                reason=BACKGROUND_REFERENCE_REASON,
                fallback_reason=BACKGROUND_REFERENCE_REASON,
            ),
            robot_position,
            source=source,
            fit=fit,
        )

    def _add_failure(self,
                     error: Exception,
                     robot_position: np.ndarray,
                     *,
                     source: str | None,
                     fit: bool | None) -> CalibrationResult | None:
        """Record an image decode/split failure as a rejection."""
        reason = f"image analysis failed: {type(error).__name__}: {error}"
        self.print_debug(reason)
        return self.add_analysis(
            ImageAnalysisResult(
                observation=None,
                direction=0,
                image_shape=(0, 0),
                reason=reason,
            ),
            robot_position,
            source=source,
            fit=fit,
        )

    def _analyze_and_add(self,
                         analyze: Callable[[], ImageAnalysisResult],
                         robot_position: np.ndarray,
                         *,
                         source: str | None,
                         fit: bool | None) -> CalibrationResult | None:
        """Analyze one frame, converting analysis failures into rejections."""
        try:
            analysis = analyze()
        except Exception as exc:  # noqa: BLE001 - bad frames must not abort the RPC
            reason = f"image analysis failed: {type(exc).__name__}: {exc}"
            self.print_debug(reason)
            return self.add_analysis(
                ImageAnalysisResult(
                    observation=None,
                    direction=0,
                    image_shape=(0, 0),
                    reason=reason,
                ),
                robot_position,
                source=source,
                fit=fit,
            )

        return self.add_analysis(
            analysis,
            robot_position,
            source=source,
            fit=fit,
        )

    def _analysis_kwargs(self, image_index: int) -> dict:
        return {
            "bg_height_px": self.settings.bg_height_pxs,
            "bg_color_est_perc": self.settings.bg_color_est_perc,
            "bg_threshold_method": self.settings.bg_threshold_method,
            "bg_noise_sigma": self.settings.bg_noise_sigma,
            "fixed_bg_threshold": self.settings.fixed_bg_threshold,
            "n_mov_aver": self.settings.n_move_aver,
            "sphere_center_to_nozzle_part": self.settings.sphere_center_to_nozzle_part,
            "min_bg_pixels_on_edges": self.settings.min_bg_pixels_on_edges,
            "blur_est_border_thickness": self.settings.blur_est_border_thickness,
            "subpixel_edges": self.settings.subpixel_edges,
            "nozzle_direction": self.settings.nozzle_direction,
            "print_debug": self.print_debug,
            "image_index": image_index,
            "debug_imagefile": self.settings.debug_folder / f"ice_{image_index:04d}.png",
            "store_debug_images": self.settings.store_debug_images,
        }

    @property
    def is_ready(self) -> bool:
        """Whether the session's fit has saturated."""
        return self.session.is_ready

    @property
    def readiness_status(self) -> ReadinessStatus:
        """Full saturation-based readiness result from the session."""
        return self.session.readiness_status

    @property
    def readiness_reason(self) -> StopReason:
        """Reason for the saturation-based readiness state."""
        return self.session.readiness_reason

    @property
    def readiness_detail(self) -> str | None:
        """Human-readable saturation-based readiness detail."""
        return self.session.readiness_detail

    @property
    def stop_reason(self) -> StopReason:
        """Combined count and saturation readiness reason from the session."""
        return self.session.stop_reason

    @property
    def stop_detail(self) -> str | None:
        """Combined readiness detail from the session."""
        return self.session.stop_detail

    @property
    def count_reason(self) -> StopReason:
        """Count-only stop-policy reason from the session."""
        return self.session.count_reason

    @property
    def count_detail(self) -> str | None:
        """Count-only stop-policy detail from the session."""
        return self.session.count_detail

    @property
    def last_result(self) -> CalibrationResult | None:
        return self.session.last_result

    def request_stop(self, detail: str | None = None) -> None:
        """Request an explicit stop; readiness still requires the count floor."""
        self.session.request_stop(detail)

    def finish(self) -> CalibrationResult:
        """Return the guaranteed final fit, including all new observations."""
        self._flush_background()
        return self.session.finish()

    def finish_if_ready(self) -> CalibrationResult | None:
        """Finish only when the session has reached its stop condition."""
        if self._pending_background:
            # A partial median buffer is not a usable reference.  Wait for the
            # next frames to complete it; ``finish()`` handles an explicit stop.
            return None
        return self.session.finish_if_ready()
