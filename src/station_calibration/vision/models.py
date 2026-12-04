# SPDX-FileCopyrightText: 2026 Forschungszentrum Jülich GmbH
# SPDX-License-Identifier: Apache-2.0

"""Value objects produced by single-image analysis."""

__all__ = [
    "SphereFitResult",
    "SphereObservation",
    "ImageAnalysisResult",
    "edge_method_counts",
    "format_edge_method_counts",
]

from collections.abc import Iterable
from dataclasses import dataclass

import numpy as np

from ..models import EdgeMethod, coerce_edge_method, validate_center_covariance


def edge_method_counts(
    values: Iterable[EdgeMethod | str],
) -> dict[str, int]:
    """Count frames by edge method, ignoring zero entries."""
    counts = {method.value: 0 for method in EdgeMethod}
    for value in values:
        try:
            key = coerce_edge_method(value).value
        except ValueError:
            key = EdgeMethod.UNKNOWN.value
        counts[key] += 1
    return {key: count for key, count in counts.items() if count}


def format_edge_method_counts(
    values: Iterable[EdgeMethod | str],
) -> str:
    """Return a stable, human-readable edge-method summary."""
    counts = edge_method_counts(values)
    if not counts:
        return "no frames"
    order = [method.value for method in EdgeMethod]
    return ", ".join(
        f"{key}={counts[key]}" for key in order if key in counts
    )


@dataclass(frozen=True)
class SphereFitResult:
    """A fitted sphere circle plus the edge method that produced it."""

    x: float
    y: float
    radius: float
    center_covariance: np.ndarray
    edge_method: EdgeMethod | str = EdgeMethod.BINARY
    fallback_reason: str | None = None

    def __post_init__(self) -> None:
        edge_method = coerce_edge_method(self.edge_method)
        fallback_reason = (
            None
            if self.fallback_reason is None
            else (str(self.fallback_reason).strip() or None)
        )
        object.__setattr__(self, "edge_method", edge_method)
        object.__setattr__(self, "fallback_reason", fallback_reason)


@dataclass(frozen=True)
class SphereObservation:
    """Sphere parameters extracted from one image."""
    x: float
    y: float
    radius: float
    sigma: float
    center_covariance: np.ndarray | None = None
    binary_radius: float | None = None
    edge_method: EdgeMethod | str = EdgeMethod.BINARY
    fallback_reason: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "center_covariance",
            validate_center_covariance(self.center_covariance),
        )
        object.__setattr__(
            self,
            "edge_method",
            coerce_edge_method(self.edge_method),
        )
        object.__setattr__(
            self,
            "fallback_reason",
            None
            if self.fallback_reason is None
            else (str(self.fallback_reason).strip() or None),
        )


@dataclass(frozen=True)
class ImageAnalysisResult:
    """Result of analyzing one image, including a reason when nothing was found.

    ``edge_method`` and ``fallback_reason`` are retained for rejected frames as
    well, so a point cache can explain why a frame did not become an
    observation.
    """
    observation: SphereObservation | None
    direction: int
    image_shape: tuple[int, int]
    reason: str | None = None
    edge_method: EdgeMethod | str = EdgeMethod.UNKNOWN
    fallback_reason: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "edge_method",
            coerce_edge_method(self.edge_method),
        )
        object.__setattr__(
            self,
            "fallback_reason",
            None
            if self.fallback_reason is None
            else (str(self.fallback_reason).strip() or None),
        )
