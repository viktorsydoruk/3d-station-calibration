# SPDX-FileCopyrightText: 2026 Forschungszentrum Jülich GmbH
# SPDX-License-Identifier: Apache-2.0

"""Single-image and batch sphere analysis."""

__all__ = [
    "analyze_image",
    "analyze_image_array",
    "analyze_image_bytes",
    "get_radius_outlier_mask",
    "filtering_data_by_radius",
    "analyze_images",
    "get_sphere_centers_and_blur_sigmas",
]

import time
from pathlib import Path

import numpy as np

from ..debug import DebugInfo
from ..models import EdgeMethod
from .background import (
    BACKGROUND_REFERENCE_REASON,
    build_background,
    difference_threshold,
)
from .debug import _store_debug_image, debug_images_storing, store_background_reference
from .detection import (
    _background_prefix,
    estimate_direction,
    find_sphere_on_mask,
    get_bg_noise_threshold,
    get_bg_value,
    get_blur_sigma,
    get_forground_mask,
)
from .io import decode_image, load_image, split_image
from .models import (
    ImageAnalysisResult,
    SphereObservation,
    format_edge_method_counts,
)


def _background_stats_line(image_gray: np.ndarray,
                           direction: int,
                           bg_height_px: int,
                           percentile: float,
                           threshold: float,
                           foreground_fraction: float) -> str:
    """Format background-estimation diagnostics for the debug output."""
    values = _background_prefix(
        image_gray,
        bg_height_px=bg_height_px,
        direction=direction,
    )
    median = float(np.median(values))
    mad = float(np.median(np.abs(values - median)))
    percentile_value = float(np.percentile(values, percentile))
    rows = values.size // int(image_gray.shape[1])
    return (
        f"BG_stats: median={median:0.1f}, MAD={mad:0.2f}, "
        f"p{percentile:g}={percentile_value:0.1f}, thr={threshold:0.1f}, "
        f"rows={rows}, fg={foreground_fraction:0.2%}"
    )


def _difference_stats_line(difference: np.ndarray,
                           percentile: float,
                           threshold: float,
                           foreground_fraction: float) -> str:
    """Format background-subtraction diagnostics for the debug output."""
    median = float(np.median(difference))
    mad = float(np.median(np.abs(difference - median)))
    percentile_value = float(np.percentile(difference, percentile))
    return (
        f"BG_diff: median={median:0.1f}, MAD={mad:0.2f}, "
        f"p{percentile:g}={percentile_value:0.1f}, thr={threshold:0.1f}, "
        f"fg={foreground_fraction:0.2%}"
    )


def analyze_image(image_gray: np.ndarray,
                  image_color: np.ndarray | None = None,
                  *,
                  bg_height_px: int = 300,
                  bg_color_est_perc: float = 99.9,
                  bg_threshold_method: str = "percentile",
                  bg_noise_sigma: float = 5.0,
                  fixed_bg_threshold: float = 0,
                  n_mov_aver: int = 11,
                  sphere_center_to_nozzle_part: float = 0.3,
                  min_bg_pixels_on_edges: int = 5,
                  blur_est_border_thickness: int = 2,
                  print_debug: DebugInfo = DebugInfo(),
                  image_index: int | None = None,
                  debug_imagefile: Path | None = None,
                  store_debug_images: bool = False,
                  estimate_center_covariance: bool = True,
                  subpixel_edges: bool = False,
                  background: np.ndarray | None = None,
                  nozzle_direction: str = "auto",
                  ) -> ImageAnalysisResult:
    """
        Analyze one image and extract the sphere center, radius, edge blur and nozzle direction.

        This function does not read from the filesystem. Optional debug images can be written
        when both ``debug_imagefile`` and ``image_color`` are given.

    :param image_gray: gray-scale image
    :param image_color: color image used only for optional debug images
    :param bg_height_px: estimated background height at the bottom or at the top of the image
    :param bg_color_est_perc: percentile to estimate the background color (percentile method only)
    :param bg_threshold_method: automatic background method, `"mad"` or `"percentile"`
    :param bg_noise_sigma: robust noise multiplier for the `"mad"` method
    :param fixed_bg_threshold: fixed background threshold (0 means automatic estimation)
    :param n_mov_aver: number of moving average pixels to smooth intermediate data
    :param sphere_center_to_nozzle_part: part of the sphere between center and nozzle
    :param min_bg_pixels_on_edges: min number of background pixels at image edges
    :param blur_est_border_thickness: border thickness for blur estimation
    :param print_debug: prints intermediate information if enabled
    :param image_index: optional image number used in debug output
    :param debug_imagefile: optional path for a debug image
    :param store_debug_images: whether successful results should also store a debug image
    :param estimate_center_covariance: whether to propagate the circle-fit centre covariance
    :param subpixel_edges: whether to refine the silhouette edges to sub-pixel intensity crossings
    :param background: optional per-pixel background reference; when given, the
        foreground mask is built from ``image_gray - background`` instead of a
        background band
    :param nozzle_direction: ``"auto"`` keeps per-image vertical direction
        estimation; ``"along_z"`` uses the full sphere silhouette and no
        nozzle-side cut
    :return: analysis result with an observation or a rejection reason
    """
    method = str(bg_threshold_method).strip().lower()
    if method not in ("mad", "percentile"):
        raise ValueError("bg_threshold_method must be 'mad' or 'percentile'")
    direction_mode = str(nozzle_direction).strip().lower()
    if direction_mode not in ("auto", "along_z"):
        raise ValueError(
            "nozzle_direction must be 'auto' or 'along_z', got "
            f"{nozzle_direction!r}"
        )
    full_sphere = direction_mode == "along_z"
    try:
        bg_noise_sigma = float(bg_noise_sigma)
    except (TypeError, ValueError):
        raise ValueError("bg_noise_sigma must be positive and finite") from None
    if not np.isfinite(bg_noise_sigma) or bg_noise_sigma <= 0.0:
        raise ValueError("bg_noise_sigma must be positive and finite")

    image_shape = (int(image_gray.shape[0]), int(image_gray.shape[1]))
    starting_time = time.perf_counter()

    image_label = f"{image_index:>03d} image" if image_index is not None else "image"
    if full_sphere:
        # The nozzle points away from the camera, so there is no meaningful
        # image-plane direction and no nozzle-side cut.
        direction = 0
        print_debug(f"{image_label} - direction: along_z, ", end="")
    else:
        # getting the direction (1 - nozzle on the top, -1 - nozzle at the bottom, 0 - undefined)
        direction = estimate_direction(image_gray, bg_height_px=bg_height_px // 2)
        print_debug(f"{image_label} - direction: {direction:+}, ", end="")

    def rejected(
        reason: str,
        *,
        edge_method: EdgeMethod | str = EdgeMethod.UNKNOWN,
        fallback_reason: str | None = None,
        **debug_kwargs,
    ) -> ImageAnalysisResult:
        _store_debug_image(debug_imagefile, image_color, **debug_kwargs)
        print_debug(reason)
        return ImageAnalysisResult(
            None,
            direction,
            image_shape,
            reason,
            edge_method=edge_method,
            fallback_reason=fallback_reason,
        )

    # if direction is undefined the measurement should be skipped
    if not full_sphere and direction == 0:
        return rejected("direction is undefined")

    if background is not None:
        background_array = np.asarray(background, dtype=np.float32)
        if background_array.shape != image_gray.shape:
            raise ValueError(
                "background and image_gray must have the same shape, got "
                f"{background_array.shape} and {image_gray.shape}"
            )
        difference = (
            image_gray.astype(np.float32, copy=False) - background_array
        )
        mask_source = difference
        if fixed_bg_threshold == 0:
            threshold_source = f"reference-{method}"
            bg_thr = difference_threshold(
                difference,
                method=method,
                n_sigma=bg_noise_sigma,
                percentile_floor=bg_color_est_perc,
            )
        else:
            threshold_source = "reference-fixed"
            bg_thr = fixed_bg_threshold
    else:
        mask_source = image_gray
        bg_thr = fixed_bg_threshold
        if bg_thr == 0:
            if full_sphere:
                # No nozzle side exists, so both the top and bottom bands may
                # be background.  Use the lower of the two estimates so a
                # bright object on one side cannot raise the threshold.
                threshold_source = f"{method}-band-min"
                estimates = []
                for band_direction in (1, -1):
                    if method == "mad":
                        estimates.append(
                            get_bg_noise_threshold(
                                image_gray,
                                bg_height_px=bg_height_px,
                                direction=band_direction,
                                n_sigma=bg_noise_sigma,
                                percentile_floor=bg_color_est_perc,
                            )
                        )
                    else:
                        estimates.append(
                            get_bg_value(
                                image_gray,
                                bg_height_px=bg_height_px,
                                perc=bg_color_est_perc,
                                direction=band_direction,
                            )
                        )
                bg_thr = min(estimates)
            else:
                threshold_source = method
                if method == "mad":
                    # median + n_sigma * robust sigma, floored by the legacy
                    # percentile: quantized 8-bit backgrounds can have MAD = 0.
                    bg_thr = get_bg_noise_threshold(
                        image_gray,
                        bg_height_px=bg_height_px,
                        direction=direction,
                        n_sigma=bg_noise_sigma,
                        percentile_floor=bg_color_est_perc,
                    )
                else:
                    # legacy: highest background value (allowing a few pixels higher)
                    bg_thr = get_bg_value(
                        image_gray,
                        bg_height_px=bg_height_px,
                        perc=bg_color_est_perc,
                        direction=direction,
                    )
        else:
            threshold_source = "fixed"
    print_debug(f"BG_thr ({threshold_source}): {bg_thr:0.1f}, ", end="")

    # A threshold at or above the brightest pixel produces an empty mask, while
    # one below the darkest pixel marks the whole frame as foreground.  Both
    # cases are background-estimation failures, not a missing sphere, so report
    # them separately instead of failing later inside the sphere search.
    image_min = float(np.min(mask_source))
    image_max = float(np.max(mask_source))
    if not np.isfinite(bg_thr) or bg_thr < image_min or bg_thr >= image_max:
        return rejected("background threshold is outside the usable range")

    # getting foreground mask for the nozzle with a ball only (removing the other islands)
    forground_mask = get_forground_mask(mask_source, bg_thr)
    if print_debug.debug:
        foreground_fraction = float(np.count_nonzero(forground_mask)) / forground_mask.size
        if background is not None:
            print_debug(
                _difference_stats_line(
                    difference,
                    bg_color_est_perc,
                    bg_thr,
                    foreground_fraction,
                )
            )
        else:
            print_debug(
                _background_stats_line(
                    image_gray,
                    direction,
                    bg_height_px,
                    bg_color_est_perc,
                    bg_thr,
                    foreground_fraction,
                )
            )

    # searching the sphere on the foreground mask. Keep the binary-mask radius
    # as a method-independent reference for the radius outlier filter; sub-pixel
    # radii are systematically smaller and would otherwise make the same
    # high-radius frames look like outliers.
    binary_radius: float | None = None
    fallback_reason: str | None = None
    binary_fit = None
    if subpixel_edges:
        binary_fit = find_sphere_on_mask(
            forground_mask,
            n_mov_aver=n_mov_aver,
            sphere_center_to_nozzle_part=sphere_center_to_nozzle_part,
            direction=direction,
            min_bg_pixels_on_edges=min_bg_pixels_on_edges,
            full_sphere=full_sphere,
            image_gray=None,
        )
        if binary_fit is None:
            return rejected("sphere is not found or out of FOV")
        binary_radius = float(binary_fit.radius)
        fit = find_sphere_on_mask(
            forground_mask,
            n_mov_aver=n_mov_aver,
            sphere_center_to_nozzle_part=sphere_center_to_nozzle_part,
            direction=direction,
            min_bg_pixels_on_edges=min_bg_pixels_on_edges,
            full_sphere=full_sphere,
            image_gray=image_gray,
        )
        if fit is None:
            return rejected("sphere is not found or out of FOV")
        if fit.edge_method is not EdgeMethod.SUBPIXEL:
            fallback_reason = fit.fallback_reason or "sub-pixel edge refinement failed"
            return rejected(
                f"sub-pixel edge refinement failed: {fallback_reason}",
                x_c_pos=fit.x,
                y_c_pos=fit.y,
                radius=fit.radius,
                edge_method=EdgeMethod.BINARY_FALLBACK,
                fallback_reason=fallback_reason,
            )
    else:
        fit = find_sphere_on_mask(
            forground_mask,
            n_mov_aver=n_mov_aver,
            sphere_center_to_nozzle_part=sphere_center_to_nozzle_part,
            direction=direction,
            min_bg_pixels_on_edges=min_bg_pixels_on_edges,
            full_sphere=full_sphere,
            image_gray=None,
        )
        if fit is None:
            return rejected("sphere is not found or out of FOV")

    x_c_pos = fit.x
    y_c_pos = fit.y
    radius = fit.radius
    center_covariance = (
        fit.center_covariance if estimate_center_covariance else None
    )
    edge_method = fit.edge_method
    fallback_reason = fit.fallback_reason

    # getting the sigmas of edge blurring
    sigma = get_blur_sigma(
        image_gray,
        x_c_pos,
        y_c_pos,
        radius + min_bg_pixels_on_edges,
        sphere_center_to_nozzle_part=sphere_center_to_nozzle_part,
        direction=direction,
        border_thickness=blur_est_border_thickness,
        full_sphere=full_sphere,
    )

    if sigma is None and subpixel_edges:
        # The binary circle is deliberately not used as a fallback here: mixing
        # edge estimators would bias the sphere diameter and silently disable
        # covariance weighting for the whole fit.  Reject the frame instead and
        # keep the provenance in the point cache.
        return rejected(
            "sub-pixel border sigma cannot be estimated",
            x_c_pos=x_c_pos,
            y_c_pos=y_c_pos,
            radius=radius,
            edge_method=EdgeMethod.BINARY_FALLBACK,
            fallback_reason="sub-pixel border-sigma fit failed",
        )

    if sigma is None:
        return rejected(
            "border sigma cannot be estimated",
            x_c_pos=x_c_pos,
            y_c_pos=y_c_pos,
            radius=radius,
            edge_method=edge_method,
            fallback_reason=fallback_reason,
        )

    print_debug(f"sphere center: ({x_c_pos:>07.2f}, {y_c_pos:>07.2f}), radius: {radius:0.2f}, border sigma: {sigma:>5.2f} "
                f"time: {time.perf_counter() - starting_time:0.2f} s.")

    if store_debug_images:
        _store_debug_image(
            debug_imagefile,
            image_color,
            x_c_pos=x_c_pos,
            y_c_pos=y_c_pos,
            radius=radius,
        )

    return ImageAnalysisResult(
        SphereObservation(
            x_c_pos,
            y_c_pos,
            radius,
            sigma,
            center_covariance=center_covariance,
            binary_radius=binary_radius,
            edge_method=edge_method,
            fallback_reason=fallback_reason,
        ),
        direction,
        image_shape,
        edge_method=edge_method,
        fallback_reason=fallback_reason,
    )


def analyze_image_array(image: np.ndarray, **kwargs) -> ImageAnalysisResult:
    """Analyze a raw NumPy image array.

    Two-dimensional arrays are interpreted as raw Bayer frames, matching the
    calibration camera. Three- and four-channel arrays are interpreted as BGR
    and BGRA respectively.
    """
    image_gray, image_color = split_image(image)
    return analyze_image(image_gray, image_color, **kwargs)


def analyze_image_bytes(image_bytes: bytes, **kwargs) -> ImageAnalysisResult:
    """Decode image bytes and analyze the resulting image."""
    image_gray, image_color = decode_image(image_bytes)
    return analyze_image(image_gray, image_color, **kwargs)


def get_radius_outlier_mask(radii: np.ndarray,
                            sigmas: np.ndarray,
                            reference_radii: np.ndarray | None = None) -> np.ndarray:
    """Return a mask of radii that are outside 2.5 standard deviations.

    ``reference_radii`` lets the outlier decision use a method-independent
    radius, such as the binary-mask radius when the fitted radius is sub-pixel.
    The returned mask still follows the shape of ``radii`` and the validity of
    ``sigmas``.
    """
    filter_radii = np.asarray(radii, dtype=np.float64).copy()
    if reference_radii is not None:
        reference = np.asarray(reference_radii, dtype=np.float64)
        if reference.shape != filter_radii.shape:
            raise ValueError(
                "reference_radii must have the same shape as radii, got "
                f"{reference.shape} vs {filter_radii.shape}"
            )
        valid_reference = np.isfinite(reference)
        filter_radii[valid_reference] = reference[valid_reference]

    std_radii = np.nanstd(filter_radii)
    mean_radius = np.nanmean(filter_radii)
    return (np.abs(filter_radii - mean_radius) > 2.5*std_radii) & (~np.isnan(sigmas))


def filtering_data_by_radius(image_filenames: list[Path],
                             sphere_centers: np.ndarray,
                             sigmas: np.ndarray,
                             radii: np.ndarray,
                             print_debug: DebugInfo = DebugInfo(),
                             debug_folder: Path | None = None,
                             reference_radii: np.ndarray | None = None) -> None:
    """
        Filtering data by radius. If estimated sphere radius is out of statistics the values are replaced with np.nan
    :param image_filenames:
    :param sphere_centers:
    :param sigmas:
    :param radii:
    :param print_debug:
    :param debug_folder:
    :param reference_radii: optional method-independent radii used for the outlier decision
    :return:
    """
    # filtering by radius
    bad_mask = get_radius_outlier_mask(radii, sigmas, reference_radii)
    if print_debug.debug and debug_folder is not None and image_filenames:
        for each_arg_bad_est in np.arange(len(radii))[bad_mask]:
            try:
                _, image_color = load_image(image_filenames[each_arg_bad_est])
                debug_images_storing(
                    debug_folder / f"result{each_arg_bad_est:>04d}.png",
                    image_color,
                    x_c_pos=sphere_centers[each_arg_bad_est, 0],
                    y_c_pos=sphere_centers[each_arg_bad_est, 1],
                    radius=radii[each_arg_bad_est]
                )
            except MemoryError:
                raise
            except Exception as exc:
                print_debug(
                    f"debug image failed for {image_filenames[each_arg_bad_est]}: "
                    f"{type(exc).__name__}: {exc}"
                )
    sigmas[bad_mask] = np.nan
    radii[bad_mask] = np.nan


def analyze_images(image_filenames: list[Path],
                   bg_height_px: int = 300,
                   bg_color_est_perc: float = 99.9,
                   bg_threshold_method: str = "percentile",
                   bg_noise_sigma: float = 5.0,
                   fixed_bg_threshold: float = 0,
                   n_mov_aver: int = 11,
                   sphere_center_to_nozzle_part: float = 0.3,
                   min_bg_pixels_on_edges: int = 5,
                   blur_est_border_thickness: int = 2,
                   print_debug: DebugInfo = DebugInfo(),
                   store_debug_images: bool = False,
                   debug_folder: Path | None = None,
                   estimate_center_covariance: bool = True,
                   subpixel_edges: bool = False,
                   background_mode: str = "none",
                   background_frames: int = 1,
                   background_percentile: float = 20.0,
                   nozzle_direction: str = "auto",
                   ) -> list[ImageAnalysisResult]:
    """Analyze a list of image files one by one and return each analysis result.

    With ``background_mode = "first"`` the first frame becomes the per-session
    background reference and is returned as a rejected analysis.  With
    ``"median"`` the first ``background_frames`` frames are combined per pixel
    and then all frames, including those buffered frames, are analyzed.  The
    returned list always has one entry per input file.
    """
    mode = str(background_mode).strip().lower()
    if mode not in ("none", "first", "median"):
        raise ValueError(
            "background_mode must be 'none', 'first', or 'median', got "
            f"{background_mode!r}"
        )

    background = None
    reference_index: int | None = None
    reference_shape: tuple[int, int] | None = None
    if mode != "none" and image_filenames:
        if mode == "first":
            reference_gray, _ = load_image(image_filenames[0])
            background = reference_gray
            reference_index = 0
            reference_shape = (
                int(reference_gray.shape[0]),
                int(reference_gray.shape[1]),
            )
            print_debug(
                f"background reference frame: {image_filenames[0]}"
            )
        else:
            n_frames = min(max(int(background_frames), 1), len(image_filenames))
            reference_frames = [
                load_image(image_filenames[index])[0]
                for index in range(n_frames)
            ]
            reference_shape = (
                int(reference_frames[0].shape[0]),
                int(reference_frames[0].shape[1]),
            )
            background = build_background(
                reference_frames,
                percentile=background_percentile,
            ).reference
            print_debug(
                f"background reference from {n_frames} frames "
                f"(p{background_percentile:g})"
            )

    if (
        background is not None
        and debug_folder is not None
        and (store_debug_images or print_debug.debug)
    ):
        target = store_background_reference(background, debug_folder)
        print_debug(f"background reference stored in {target.parent}")

    analyses = []
    for i, each_image in enumerate(image_filenames):
        # file to store debug image
        debug_imagefile = (
            None if debug_folder is None else debug_folder / f"result{i:>04d}.png"
        )
        image_shape = (0, 0)

        if i == reference_index:
            # Preserve the image/CSV/cache alignment: the reference frame
            # occupies its normal row but never produces an observation.
            if reference_shape is not None:
                image_shape = reference_shape
            else:
                try:
                    image_gray, _ = load_image(each_image)
                    image_shape = (
                        int(image_gray.shape[0]),
                        int(image_gray.shape[1]),
                    )
                except MemoryError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    print_debug(
                        f"background reference frame failed for {each_image}: "
                        f"{type(exc).__name__}: {exc}"
                    )
            print_debug(f"{i:>03d} image - background reference frame")
            analyses.append(
                ImageAnalysisResult(
                    observation=None,
                    direction=0,
                    image_shape=image_shape,
                    reason=BACKGROUND_REFERENCE_REASON,
                    fallback_reason=BACKGROUND_REFERENCE_REASON,
                )
            )
            continue

        try:
            # loading the image
            image_gray, image_color = load_image(each_image)
            image_shape = (int(image_gray.shape[0]), int(image_gray.shape[1]))
            analysis = analyze_image(
                image_gray,
                image_color,
                bg_height_px=bg_height_px,
                bg_color_est_perc=bg_color_est_perc,
                bg_threshold_method=bg_threshold_method,
                bg_noise_sigma=bg_noise_sigma,
                fixed_bg_threshold=fixed_bg_threshold,
                n_mov_aver=n_mov_aver,
                sphere_center_to_nozzle_part=sphere_center_to_nozzle_part,
                min_bg_pixels_on_edges=min_bg_pixels_on_edges,
                blur_est_border_thickness=blur_est_border_thickness,
                print_debug=print_debug,
                image_index=i,
                debug_imagefile=debug_imagefile,
                store_debug_images=store_debug_images,
                estimate_center_covariance=estimate_center_covariance,
                subpixel_edges=subpixel_edges,
                background=background,
                nozzle_direction=nozzle_direction,
            )
        except MemoryError:
            raise
        except Exception as exc:
            # A corrupt or unsupported frame must not abort the entire folder.
            # Keep a rejection in its position so filenames and observations
            # stay aligned.
            print_debug(
                f"image analysis failed for {each_image}: "
                f"{type(exc).__name__}: {exc}"
            )
            analysis = ImageAnalysisResult(
                observation=None,
                direction=0,
                image_shape=image_shape,
                reason=f"image analysis failed: {type(exc).__name__}: {exc}",
            )
        analyses.append(analysis)

    print_debug(
        "edge methods: "
        + format_edge_method_counts(
            analysis.edge_method for analysis in analyses
        )
    )
    return analyses


def get_sphere_centers_and_blur_sigmas(image_filenames: list[Path],
                                       bg_height_px: int = 300,
                                       bg_color_est_perc: float = 99.9,
                                       bg_threshold_method: str = "percentile",
                                       bg_noise_sigma: float = 5.0,
                                       fixed_bg_threshold: float = 0,
                                       n_mov_aver: int = 11,
                                       sphere_center_to_nozzle_part: float = 0.3,
                                       min_bg_pixels_on_edges: int = 5,
                                       blur_est_border_thickness: int = 2,
                                       print_debug: DebugInfo = DebugInfo(),
                                       store_debug_images: bool = False,
                                       debug_folder: Path | None = None,
                                       subpixel_edges: bool = False,
                                       background_mode: str = "none",
                                       background_frames: int = 1,
                                       background_percentile: float = 20.0,
                                       nozzle_direction: str = "auto",
                                       ) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """
        Getting found sphere parameters and bluring sigma at the border of the sphere
    :param image_filenames: list of the paths to images
    :param bg_height_px: estimated background height at the bottom or at the top of each image
    :param bg_color_est_perc: percentile to estimate the background color (percentile method only)
    :param bg_threshold_method: automatic background method, `"mad"` or `"percentile"`
    :param bg_noise_sigma: robust noise multiplier for the `"mad"` method
    :param fixed_bg_threshold: fixed background threshold (if 0 the threshold will be automatically calculated)
    :param n_mov_aver: number of moving average pixels to smooth the intermediate data
    :param sphere_center_to_nozzle_part: part of the sphere between its center and the nozzle that should be taken into account
    :param min_bg_pixels_on_edges: min number of pixels between the edge of the sphere and each edge of the image
    :param blur_est_border_thickness: border thickness of each step along the radius to estimate blurring sigma
    :param print_debug: print debug information if needed
    :param store_debug_images: whether to store the debug images
    :param debug_folder: folder to store debug information
    :param subpixel_edges: whether to refine silhouette edges to sub-pixel intensity crossings
    :return: sphere centers, border sigmas, radii, image sizes and nozzle directions
    """
    analyses = analyze_images(
        image_filenames,
        bg_height_px=bg_height_px,
        bg_color_est_perc=bg_color_est_perc,
        bg_threshold_method=bg_threshold_method,
        bg_noise_sigma=bg_noise_sigma,
        fixed_bg_threshold=fixed_bg_threshold,
        n_mov_aver=n_mov_aver,
        sphere_center_to_nozzle_part=sphere_center_to_nozzle_part,
        min_bg_pixels_on_edges=min_bg_pixels_on_edges,
        blur_est_border_thickness=blur_est_border_thickness,
        print_debug=print_debug,
        store_debug_images=store_debug_images,
        debug_folder=debug_folder,
        subpixel_edges=subpixel_edges,
        background_mode=background_mode,
        background_frames=background_frames,
        background_percentile=background_percentile,
        nozzle_direction=nozzle_direction,
    )

    sphere_centers_list: list[list[float]] = []
    border_sigmas_list: list[float] = []
    radii_list: list[float] = []
    image_sizes_list: list[tuple[int, int]] = []
    all_directions_list: list[int] = []

    for analysis in analyses:
        image_sizes_list.append(analysis.image_shape)
        all_directions_list.append(analysis.direction)

        if analysis.observation is None:
            sphere_centers_list.append([np.nan, np.nan])
            border_sigmas_list.append(np.nan)
            radii_list.append(np.nan)
        else:
            sphere_centers_list.append([analysis.observation.x, analysis.observation.y])
            border_sigmas_list.append(analysis.observation.sigma)
            radii_list.append(analysis.observation.radius)

    sphere_centers = np.array(sphere_centers_list, dtype=np.float64)
    border_sigmas = np.array(border_sigmas_list, dtype=np.float64)
    radii = np.array(radii_list, dtype=np.float64)
    image_sizes = np.array(image_sizes_list, dtype=np.float64)
    all_directions = np.array(all_directions_list, dtype=np.int8)

    # filtering the data that has bad radius estimation
    filtering_data_by_radius(
        image_filenames,
        sphere_centers,
        border_sigmas,
        radii,
        print_debug=print_debug,
        debug_folder=debug_folder,
    )

    return sphere_centers, border_sigmas, radii, image_sizes, all_directions
