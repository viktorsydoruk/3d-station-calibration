# SPDX-FileCopyrightText: 2026 Forschungszentrum Jülich GmbH
# SPDX-License-Identifier: Apache-2.0

"""Folder-based source adapter for the shared calibration session."""

from __future__ import annotations

__all__ = [
    "FolderDataset",
    "FolderCalibrationSource",
    "create_folder_session",
    "observations_to_arrays",
]

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from ..debug import DebugInfo
from ..models import CalibrationObservation, ObservationRejection
from ..pointcache import build_point_cache, write_point_cache
from ..session import CalibrationSession
from ..settings import Settings
from ..storage import (
    load_all_points_with_metadata,
    load_robot_positions,
    search_images,
)
from ..vision import (
    ImageAnalysisResult,
    SphereObservation,
    analyze_images,
    get_radius_outlier_mask,
)
from .base import ObservationDataset


@dataclass(frozen=True)
class FolderDataset(ObservationDataset):
    """
        Data loaded from one folder before it is fed into a calibration session.

        ``observations`` are all successfully extracted points. ``fit_observations``
        is the subset that should enter the fit; for freshly analyzed images this
        excludes radius outliers, while a stored point cache is already assumed to
        be filtered by the folder workflow.
    """

    observations: tuple[CalibrationObservation, ...]
    fit_observations: tuple[CalibrationObservation, ...]
    rejections: tuple[ObservationRejection, ...]
    image_size_xy: tuple[int, int]
    from_stored_data: bool

    @property
    def apply_radius_filter(self) -> bool:
        """Whether the session should apply radius filtering to these observations."""
        return not self.from_stored_data


def observations_to_arrays(
    observations: Sequence[CalibrationObservation],
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Convert observations to the arrays used by the numerical pipeline."""
    if not observations:
        return (
            np.empty((0, 3), dtype=np.float64),
            np.empty((0, 2), dtype=np.float64),
            np.empty(0, dtype=np.float64),
            np.empty(0, dtype=np.float64),
            np.empty(0, dtype=np.int8),
        )

    robot_positions = np.array(
        [observation.robot_position for observation in observations], dtype=np.float64
    )
    center_points = np.array(
        [observation.image_center for observation in observations], dtype=np.float64
    )
    radii = np.array([observation.radius for observation in observations], dtype=np.float64)
    sigmas = np.array([observation.sigma for observation in observations], dtype=np.float64)
    directions = np.array(
        [observation.direction for observation in observations], dtype=np.int8
    )
    return robot_positions, center_points, radii, sigmas, directions


def _shape_from_row(image_size_row: np.ndarray) -> tuple[int, int] | None:
    row = np.asarray(image_size_row, dtype=np.float64)
    if row.shape != (2,) or not np.all(np.isfinite(row)):
        return None
    if row[0] <= 0 or row[1] <= 0:
        return None
    return int(row[0]), int(row[1])


def _image_size_xy(image_sizes: np.ndarray) -> tuple[int, int]:
    image_sizes = np.asarray(image_sizes, dtype=np.float64)
    if image_sizes.ndim != 2 or image_sizes.shape[1] != 2:
        raise ValueError(
            f"image_sizes must have shape (n, 2), got {image_sizes.shape}"
        )

    finite_rows = np.isfinite(image_sizes).all(axis=1)
    if not np.any(finite_rows):
        raise ValueError("Cannot determine image size without a valid image shape")

    height, width = np.nanmax(image_sizes[finite_rows], axis=0)
    return int(width), int(height)


def _valid_mask(
    robot_positions: np.ndarray,
    center_points: np.ndarray,
    radii: np.ndarray,
    sigmas: np.ndarray,
    image_sizes: np.ndarray,
    directions: np.ndarray,
) -> np.ndarray:
    finite = (
        np.isfinite(robot_positions).all(axis=1)
        & np.isfinite(center_points).all(axis=1)
        & np.isfinite(radii)
        & np.isfinite(sigmas)
        & (radii > 0)
        & (sigmas >= 0)
    )
    valid_shapes = np.array(
        [_shape_from_row(row) is not None for row in image_sizes], dtype=bool
    )
    # 0 marks an ``along_z`` observation with no image-plane direction.
    valid_directions = np.isin(directions, (-1, 0, 1))
    return finite & valid_shapes & valid_directions


def _make_observation(
    robot_position: np.ndarray,
    image_center: np.ndarray,
    radius: float,
    sigma: float,
    direction: int,
    image_shape: tuple[int, int],
    source: str | None,
    center_covariance: np.ndarray | None = None,
    binary_radius: float | None = None,
    edge_method: str | None = None,
    fallback_reason: str | None = None,
) -> CalibrationObservation:
    return CalibrationObservation(
        robot_position=robot_position,
        image_center=image_center,
        radius=radius,
        sigma=sigma,
        direction=direction,
        image_shape=image_shape,
        source=source,
        center_covariance=center_covariance,
        binary_radius=binary_radius,
        edge_method=edge_method or "unknown",
        fallback_reason=fallback_reason,
    )


def _make_rejection(
    reason: str,
    direction: int,
    image_shape: tuple[int, int] | None,
    source: str | None,
) -> ObservationRejection:
    return ObservationRejection(
        reason=reason,
        direction=direction,
        image_shape=image_shape,
        source=source,
    )


def _observations_from_rows(
    robot_positions: np.ndarray,
    center_points: np.ndarray,
    radii: np.ndarray,
    sigmas: np.ndarray,
    directions: np.ndarray,
    image_sizes: np.ndarray,
    valid_mask: np.ndarray,
    source_names: Sequence[str] | None = None,
    center_covariances: np.ndarray | None = None,
    binary_radii: np.ndarray | None = None,
    edge_methods: np.ndarray | None = None,
    fallback_reasons: np.ndarray | None = None,
) -> tuple[CalibrationObservation, ...]:
    observations = []
    for index in np.flatnonzero(valid_mask):
        image_shape = _shape_from_row(image_sizes[index])
        if image_shape is None:
            continue
        source = source_names[int(index)] if source_names is not None else None
        covariance = None
        if (
            center_covariances is not None
            and np.all(np.isfinite(center_covariances[index]))
        ):
            covariance = center_covariances[index]
        binary_radius = None
        if binary_radii is not None and np.isfinite(binary_radii[index]):
            binary_radius = float(binary_radii[index])
        edge_method = (
            str(edge_methods[int(index)])
            if edge_methods is not None
            else "unknown"
        )
        fallback_reason = (
            str(fallback_reasons[int(index)])
            if fallback_reasons is not None
            else None
        )
        observations.append(
            _make_observation(
                robot_position=robot_positions[index],
                image_center=center_points[index],
                radius=float(radii[index]),
                sigma=float(sigmas[index]),
                direction=int(directions[index]),
                image_shape=image_shape,
                source=source,
                center_covariance=covariance,
                binary_radius=binary_radius,
                edge_method=edge_method,
                fallback_reason=fallback_reason,
            )
        )
    return tuple(observations)


def _without_radius_outliers(
    observations: tuple[CalibrationObservation, ...],
    radii: np.ndarray,
    sigmas: np.ndarray,
) -> tuple[CalibrationObservation, ...]:
    if not observations:
        return ()

    reference_radii = np.asarray(
        [
            observation.binary_radius
            if observation.binary_radius is not None
            else observation.radius
            for observation in observations
        ],
        dtype=np.float64,
    )
    outlier_mask = get_radius_outlier_mask(
        np.asarray(radii, dtype=np.float64),
        np.asarray(sigmas, dtype=np.float64),
        reference_radii,
    )
    return tuple(
        observation
        for observation, is_outlier in zip(observations, outlier_mask)
        if not is_outlier
    )


class FolderCalibrationSource:
    """Load one calibration folder as session observations."""

    def __init__(self,
                 settings: Settings,
                 print_debug: DebugInfo | None = None) -> None:
        self.settings = settings
        self.print_debug = (
            print_debug if print_debug is not None else DebugInfo(settings.debug)
        )

    def load(self) -> FolderDataset:
        """Load a stored point cache or analyze the folder images."""
        if (
            self.settings.load_stored_data
            and self.settings.all_center_points_file.exists()
        ):
            return self._load_stored()
        return self._analyze_images()

    def open_session(self, *, fit_every_n: int | None = None) -> CalibrationSession:
        """
            Load the folder and feed all observations into a calibration session.

            Folder mode normally uses ``fit_every_n=None`` and calls ``finish()`` once
            after loading; the Ice adapter can use the same session with incremental
            fits instead.
        """
        dataset = self.load()
        session = CalibrationSession(
            self.settings,
            self.print_debug,
            fit_every_n=fit_every_n,
            apply_radius_filter=dataset.apply_radius_filter,
        )
        for rejection in dataset.rejections:
            session.add_rejection(rejection)
        for observation in dataset.observations:
            session.add_observation(observation)
        return session

    def _load_stored(self) -> FolderDataset:
        point_file = self.settings.all_center_points_file
        (
            robot_positions,
            center_points,
            radii,
            sigmas,
            image_sizes,
            directions,
            center_covariances,
            binary_radii,
            edge_methods,
            fallback_reasons,
        ) = load_all_points_with_metadata(point_file)

        valid_mask = _valid_mask(
            robot_positions,
            center_points,
            radii,
            sigmas,
            image_sizes,
            directions,
        )
        observations = _observations_from_rows(
            robot_positions,
            center_points,
            radii,
            sigmas,
            directions,
            image_sizes,
            valid_mask,
            source_names=[str(point_file)] * len(robot_positions),
            center_covariances=center_covariances,
            binary_radii=binary_radii,
            edge_methods=edge_methods,
            fallback_reasons=fallback_reasons,
        )

        rejections = []
        for index in np.flatnonzero(~valid_mask):
            stored_reason = str(fallback_reasons[index]).strip()
            rejections.append(
                _make_rejection(
                    reason=stored_reason or "stored point is invalid",
                    direction=int(directions[index]),
                    image_shape=_shape_from_row(image_sizes[index]),
                    source=str(point_file),
                )
            )

        return FolderDataset(
            observations=observations,
            fit_observations=observations,
            rejections=tuple(rejections),
            image_size_xy=_image_size_xy(image_sizes),
            from_stored_data=True,
        )

    def _store_sphere_analysis_figure(
        self,
        image_filenames: Sequence[Path],
        analyses: Sequence[ImageAnalysisResult],
    ) -> None:
        """Write a four-panel sphere-analysis figure when debug output is on."""
        if (
            self.settings.nozzle_direction != "auto"
            or self.settings.background_mode != "none"
        ):
            # The diagnostic figure reconstructs the band threshold, which is
            # not the mask used by the along_z / background-subtraction path.
            return
        valid: list[tuple[int, ImageAnalysisResult, SphereObservation]] = []
        for index, analysis in enumerate(analyses):
            observation = analysis.observation
            if observation is not None and observation.binary_radius is not None:
                valid.append((index, analysis, observation))
        if not valid:
            return

        sigmas = np.asarray(
            [observation.sigma for _, _, observation in valid],
            dtype=np.float64,
        )
        median_sigma = float(np.median(sigmas))
        index, analysis, observation = min(
            valid,
            key=lambda item: abs(float(item[2].sigma) - median_sigma),
        )

        try:
            from ..plots import visualize_sphere_analysis
            from ..vision import load_image
            from ..vision.detection import get_bg_noise_threshold, get_bg_value

            image_gray, image_color = load_image(image_filenames[index])
            threshold = float(self.settings.fixed_bg_threshold)
            if threshold == 0.0:
                method = str(self.settings.bg_threshold_method).strip().lower()
                if method == "mad":
                    threshold = get_bg_noise_threshold(
                        image_gray,
                        bg_height_px=self.settings.bg_height_pxs,
                        direction=analysis.direction,
                        n_sigma=self.settings.bg_noise_sigma,
                        percentile_floor=self.settings.bg_color_est_perc,
                    )
                else:
                    threshold = get_bg_value(
                        image_gray,
                        bg_height_px=self.settings.bg_height_pxs,
                        perc=self.settings.bg_color_est_perc,
                        direction=analysis.direction,
                    )
            visualize_sphere_analysis(
                image_gray,
                image_color,
                observation=observation,
                direction=analysis.direction,
                bg_threshold=threshold,
                debug_folder=self.settings.debug_folder,
                sphere_center_to_nozzle_part=(
                    self.settings.sphere_center_to_nozzle_part
                ),
                n_mov_aver=self.settings.n_move_aver,
                min_bg_pixels_on_edges=self.settings.min_bg_pixels_on_edges,
                filename="sphere_analysis",
            )
        except Exception as error:  # noqa: BLE001 - debug output must not abort a run
            self.print_debug(f"sphere-analysis figure failed: {error}")

    def _analyze_images(self) -> FolderDataset:
        robot_positions, image_names = load_robot_positions(
            self.settings.robot_pos_file
        )
        self.print_debug(
            len(robot_positions), "robot position coordinates are collected"
        )

        image_filenames = search_images(
            self.settings.main_folder,
            image_names,
            patterns=self.settings.image_name_patterns,
            sort_by_mtime=self.settings.sort_imagenames_by_mtime,
        )
        self.print_debug(len(image_filenames), "images are found")

        if len(robot_positions) != len(image_filenames):
            raise ValueError(
                "The number of robot positions does not match the number of images: "
                f"{len(robot_positions)} vs {len(image_filenames)}"
            )

        analyses = analyze_images(
            image_filenames,
            bg_height_px=self.settings.bg_height_pxs,
            bg_color_est_perc=self.settings.bg_color_est_perc,
            bg_threshold_method=self.settings.bg_threshold_method,
            bg_noise_sigma=self.settings.bg_noise_sigma,
            fixed_bg_threshold=self.settings.fixed_bg_threshold,
            n_mov_aver=self.settings.n_move_aver,
            sphere_center_to_nozzle_part=self.settings.sphere_center_to_nozzle_part,
            min_bg_pixels_on_edges=self.settings.min_bg_pixels_on_edges,
            blur_est_border_thickness=self.settings.blur_est_border_thickness,
            subpixel_edges=self.settings.subpixel_edges,
            background_mode=self.settings.background_mode,
            background_frames=self.settings.background_frames,
            background_percentile=self.settings.background_percentile,
            nozzle_direction=self.settings.nozzle_direction,
            print_debug=self.print_debug,
            debug_folder=self.settings.debug_folder,
            store_debug_images=self.settings.store_debug_images,
        )
        if self.settings.debug and self.settings.subpixel_edges:
            self._store_sphere_analysis_figure(image_filenames, analyses)

        cache = build_point_cache(zip(robot_positions, analyses))

        # Preserve the folder cache: radius outliers are stored as NaN, even though
        # the session receives the raw observations and applies the same filter.
        write_point_cache(
            self.settings.all_center_points_file,
            cache,
            image_filenames=image_filenames,
            print_debug=self.print_debug,
            debug_folder=self.settings.debug_folder,
        )

        valid_mask = _valid_mask(
            cache.robot_positions,
            cache.center_points,
            cache.radii,
            cache.sigmas,
            cache.image_sizes,
            cache.directions,
        )
        observations = _observations_from_rows(
            cache.robot_positions,
            cache.center_points,
            cache.radii,
            cache.sigmas,
            cache.directions,
            cache.image_sizes,
            valid_mask,
            source_names=[str(filename) for filename in image_filenames],
            center_covariances=cache.center_covariances,
            binary_radii=cache.binary_radii,
            edge_methods=cache.edge_methods,
            fallback_reasons=cache.fallback_reasons,
        )
        fit_observations = _without_radius_outliers(
            observations,
            cache.radii[valid_mask],
            cache.sigmas[valid_mask],
        )

        rejections = []
        for index, analysis in enumerate(analyses):
            if analysis.observation is None:
                rejections.append(
                    _make_rejection(
                        reason=analysis.reason or "image analysis failed",
                        direction=analysis.direction,
                        image_shape=analysis.image_shape,
                        source=str(image_filenames[index]),
                    )
                )
            elif not valid_mask[index]:
                rejections.append(
                    _make_rejection(
                        reason="invalid image analysis result",
                        direction=analysis.direction,
                        image_shape=analysis.image_shape,
                        source=str(image_filenames[index]),
                    )
                )

        return FolderDataset(
            observations=observations,
            fit_observations=fit_observations,
            rejections=tuple(rejections),
            image_size_xy=_image_size_xy(cache.image_sizes),
            from_stored_data=False,
        )


def create_folder_session(
    settings: Settings,
    print_debug: DebugInfo | None = None,
    *,
    fit_every_n: int | None = None,
) -> CalibrationSession:
    """Load a folder and return a session ready for a final fit."""
    return FolderCalibrationSource(settings, print_debug).open_session(
        fit_every_n=fit_every_n
    )
