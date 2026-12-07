# SPDX-FileCopyrightText: 2026 Forschungszentrum Jülich GmbH
# SPDX-License-Identifier: Apache-2.0

"""Domain models shared by calibration sources, sessions, and interfaces."""

__all__ = [
    "EdgeMethod",
    "CalibrationObservation",
    "ObservationRejection",
    "CalibrationResult",
    "SIGMA_OFFSET",
    "DEFAULT_LOSS_F_SCALE",
]

from dataclasses import dataclass
from enum import StrEnum

import numpy as np
from scipy.optimize import OptimizeResult


class EdgeMethod(StrEnum):
    """How the sphere boundary behind an observation was measured.

    ``BINARY`` is the normal mask-contour path and is used when sub-pixel
    refinement is disabled.  ``SUBPIXEL`` is the 50 % intensity-crossing path.
    ``BINARY_FALLBACK`` records that sub-pixel refinement was requested but the
    binary circle had to be used; production analysis rejects these frames.
    ``UNKNOWN`` is used for observations loaded from caches written before the
    provenance columns existed.
    """

    UNKNOWN = "unknown"
    BINARY = "binary"
    SUBPIXEL = "subpixel"
    BINARY_FALLBACK = "binary_fallback"


def coerce_edge_method(value: str | EdgeMethod | None) -> EdgeMethod:
    """Return a valid :class:`EdgeMethod`, treating ``None`` as unknown."""
    if value is None:
        return EdgeMethod.UNKNOWN
    try:
        return EdgeMethod(value)
    except ValueError:
        valid = ", ".join(method.value for method in EdgeMethod)
        raise ValueError(
            f"edge_method must be one of {valid}, got {value!r}"
        ) from None


def validate_center_covariance(
    value: np.ndarray | None,
) -> np.ndarray | None:
    """Validate and copy a 2x2 centre covariance matrix.

    A covariance supplied to the fit must be finite, symmetric, and positive
    semidefinite. Tiny negative eigenvalues from round-off are clipped to zero;
    materially indefinite matrices are rejected instead of silently producing
    an invalid whitening transform.
    """
    if value is None:
        return None

    covariance = np.array(value, dtype=np.float64, copy=True)
    if covariance.shape != (2, 2):
        raise ValueError(
            "center_covariance must have shape (2, 2), "
            f"got {covariance.shape}"
        )
    if not np.all(np.isfinite(covariance)):
        raise ValueError("center_covariance must contain only finite values")

    if not np.allclose(covariance, covariance.T, rtol=1e-7, atol=1e-12):
        raise ValueError("center_covariance must be symmetric")

    covariance = 0.5 * (covariance + covariance.T)
    eigenvalues = np.linalg.eigvalsh(covariance)
    scale = max(1.0, float(eigenvalues[-1]))
    if float(eigenvalues[0]) < -1e-9 * scale:
        raise ValueError(
            "center_covariance must be positive semidefinite, "
            f"got eigenvalues {eigenvalues}"
        )

    # Clip small negative round-off so later Cholesky/whitening is well defined.
    if float(eigenvalues[0]) < 0.0:
        eigenvectors = np.linalg.eigh(covariance)[1]
        covariance = (
            eigenvectors
            @ np.diag(np.maximum(eigenvalues, 0.0))
            @ eigenvectors.T
        )

    return covariance


# Blur sigmas are used as weights and as a radius-bias correction.  A small
# constant offset keeps zero sigmas usable and reflects the sub-pixel uncertainty
# that is not captured by the edge-profile fit.
SIGMA_OFFSET = 0.5

# Pixel scale at which scipy's soft_l1 loss starts downweighting residuals.  A
# value of 1.0 treats ordinary reprojection errors of several pixels as
# outliers; 5 px keeps the robust transition for gross outliers while leaving
# normal residuals close to the quadratic regime.
DEFAULT_LOSS_F_SCALE = 5.0


@dataclass(frozen=True)
class CalibrationObservation:
    """
        One valid sphere observation together with the matching robot position.

        ``image_shape`` follows :class:`ImageAnalysisResult` and is (height, width).
    """

    robot_position: np.ndarray
    image_center: np.ndarray
    radius: float
    sigma: float
    direction: int
    image_shape: tuple[int, int]
    source: str | None = None
    center_covariance: np.ndarray | None = None
    binary_radius: float | None = None
    edge_method: EdgeMethod | str = EdgeMethod.UNKNOWN
    fallback_reason: str | None = None

    def __post_init__(self) -> None:
        robot_position = np.array(self.robot_position, dtype=np.float64, copy=True)
        if robot_position.shape != (3,):
            raise ValueError(
                f"robot_position must have shape (3,), got {robot_position.shape}"
            )

        image_center = np.array(self.image_center, dtype=np.float64, copy=True)
        if image_center.shape != (2,):
            raise ValueError(
                f"image_center must have shape (2,), got {image_center.shape}"
            )

        radius = float(self.radius)
        sigma = float(self.sigma)
        direction = int(self.direction)
        image_shape = tuple(int(value) for value in self.image_shape)

        if not np.all(np.isfinite(robot_position)):
            raise ValueError("robot_position must contain only finite values")
        if not np.all(np.isfinite(image_center)):
            raise ValueError("image_center must contain only finite values")
        if not np.isfinite(radius) or radius <= 0:
            raise ValueError(f"radius must be a positive finite value, got {radius}")
        if not np.isfinite(sigma) or sigma < 0:
            raise ValueError(f"sigma must be a non-negative finite value, got {sigma}")
        # 0 is the image-plane sentinel for a nozzle pointing along the optical
        # axis (the 2D-station / ``along_z`` case); it is not an undefined
        # automatic estimate, which is rejected before an observation exists.
        if self.direction not in (-1, 0, 1):
            raise ValueError(
                f"direction must be -1, 0, or 1, got {self.direction}"
            )
        if len(image_shape) != 2 or any(value <= 0 for value in image_shape):
            raise ValueError(
                f"image_shape must contain two positive values, got {image_shape}"
            )

        object.__setattr__(self, "robot_position", robot_position)
        object.__setattr__(self, "image_center", image_center)
        center_covariance = validate_center_covariance(self.center_covariance)
        edge_method = coerce_edge_method(self.edge_method)
        fallback_reason = (
            None
            if self.fallback_reason is None
            else (str(self.fallback_reason).strip() or None)
        )

        object.__setattr__(self, "radius", radius)
        object.__setattr__(self, "sigma", sigma)
        object.__setattr__(self, "direction", direction)
        object.__setattr__(self, "image_shape", image_shape)
        object.__setattr__(self, "center_covariance", center_covariance)
        object.__setattr__(self, "edge_method", edge_method)
        object.__setattr__(self, "fallback_reason", fallback_reason)


@dataclass(frozen=True)
class ObservationRejection:
    """An image that could not produce a usable observation."""

    reason: str
    direction: int = 0
    image_shape: tuple[int, int] | None = None
    source: str | None = None


@dataclass(frozen=True)
class CalibrationResult:
    """
        Result of one camera fit.

        ``center_points_adjusted`` contains one entry per observation passed to the
        fit (after radius filtering), in ``fit_observation_indices`` order.
        ``fit_mask`` marks which of those observations survived the calibration
        outlier detection. ``used_mask`` is the same selection expressed over all
        observations currently held by the session.
    """

    pos_home: np.ndarray
    center_points_adjusted: np.ndarray
    intrinsic_matrix: np.ndarray
    extrinsic_matrix: np.ndarray
    distortion: np.ndarray
    optimize_result: OptimizeResult
    rmse: float
    used_mask: np.ndarray
    fit_observation_indices: np.ndarray
    fit_mask: np.ndarray
    n_distortion_coefs: int
    image_size_xy: tuple[int, int]
    observation_count: int

    @property
    def n_used(self) -> int:
        """Number of observations used by the fit after all filtering."""
        return int(np.count_nonzero(self.used_mask))
