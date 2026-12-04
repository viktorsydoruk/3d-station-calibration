# SPDX-FileCopyrightText: 2026 Forschungszentrum Jülich GmbH
# SPDX-License-Identifier: Apache-2.0

"""Build and persist the per-image point cache shared by folder and Ice."""

from __future__ import annotations

__all__ = [
    "PointCacheData",
    "build_point_cache",
    "write_point_cache",
]

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .debug import DebugInfo
from .models import EdgeMethod
from .storage.points import store_all_points
from .vision import ImageAnalysisResult
from .vision.analysis import filtering_data_by_radius


@dataclass(frozen=True)
class PointCacheData:
    """Column arrays for one point cache, in image arrival order."""

    robot_positions: np.ndarray
    center_points: np.ndarray
    radii: np.ndarray
    sigmas: np.ndarray
    image_sizes: np.ndarray
    directions: np.ndarray
    center_covariances: np.ndarray
    binary_radii: np.ndarray
    edge_methods: np.ndarray
    fallback_reasons: np.ndarray

    def __len__(self) -> int:
        return len(self.robot_positions)


def build_point_cache(
    frames: Iterable[tuple[np.ndarray, ImageAnalysisResult]],
) -> PointCacheData:
    """Convert ``(robot_position, analysis)`` pairs into cache columns.

    Rejected analyses keep their position, image shape, direction, and edge
    provenance, with ``NaN`` centre, radius, sigma, covariance, and binary
    radius.  That preserves the one-row-per-received-image invariant used by
    the folder workflow.
    """
    frame_list = list(frames)
    n_frames = len(frame_list)

    robot_positions = np.empty((n_frames, 3), dtype=np.float64)
    center_points = np.full((n_frames, 2), np.nan, dtype=np.float64)
    radii = np.full(n_frames, np.nan, dtype=np.float64)
    sigmas = np.full(n_frames, np.nan, dtype=np.float64)
    image_sizes = np.empty((n_frames, 2), dtype=np.float64)
    directions = np.empty(n_frames, dtype=np.int8)
    center_covariances = np.full((n_frames, 2, 2), np.nan, dtype=np.float64)
    binary_radii = np.full(n_frames, np.nan, dtype=np.float64)
    edge_methods = np.empty(n_frames, dtype=object)
    fallback_reasons = np.empty(n_frames, dtype=object)

    for index, (robot_position, analysis) in enumerate(frame_list):
        robot_positions[index] = np.asarray(
            robot_position,
            dtype=np.float64,
        ).reshape(3)
        image_sizes[index] = analysis.image_shape
        directions[index] = int(analysis.direction)
        edge_methods[index] = str(analysis.edge_method)
        fallback_reasons[index] = analysis.fallback_reason or ""

        observation = analysis.observation
        if observation is None:
            continue

        center_points[index] = [observation.x, observation.y]
        radii[index] = observation.radius
        sigmas[index] = observation.sigma
        if observation.center_covariance is not None:
            center_covariances[index] = observation.center_covariance
        if observation.binary_radius is not None:
            binary_radii[index] = observation.binary_radius

        # The observation is authoritative when the analysis-level provenance
        # was left at its default (for example when a caller built the result
        # manually).
        if (
            analysis.edge_method is EdgeMethod.UNKNOWN
            and observation.edge_method is not EdgeMethod.UNKNOWN
        ):
            edge_methods[index] = str(observation.edge_method)
        if not fallback_reasons[index] and observation.fallback_reason:
            fallback_reasons[index] = observation.fallback_reason

    return PointCacheData(
        robot_positions=robot_positions,
        center_points=center_points,
        radii=radii,
        sigmas=sigmas,
        image_sizes=image_sizes,
        directions=directions,
        center_covariances=center_covariances,
        binary_radii=binary_radii,
        edge_methods=edge_methods,
        fallback_reasons=fallback_reasons,
    )


def write_point_cache(
    file: Path,
    cache: PointCacheData,
    *,
    image_filenames: Sequence[Path] | None = None,
    print_debug: DebugInfo = DebugInfo(),
    debug_folder: Path | None = None,
) -> None:
    """Apply the radius filter and atomically write ``cache`` to ``file``."""
    storage_radii = cache.radii.copy()
    storage_sigmas = cache.sigmas.copy()
    filtering_data_by_radius(
        list(image_filenames) if image_filenames is not None else [],
        cache.center_points,
        storage_sigmas,
        storage_radii,
        print_debug=print_debug,
        debug_folder=debug_folder if image_filenames is not None else None,
        reference_radii=cache.binary_radii,
    )
    store_all_points(
        file,
        cache.robot_positions,
        cache.center_points,
        storage_radii,
        storage_sigmas,
        cache.image_sizes,
        cache.directions,
        cache.center_covariances,
        cache.binary_radii,
        cache.edge_methods,
        cache.fallback_reasons,
    )
