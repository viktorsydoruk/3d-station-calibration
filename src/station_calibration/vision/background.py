# SPDX-FileCopyrightText: 2026 Forschungszentrum Jülich GmbH
# SPDX-License-Identifier: Apache-2.0

"""Background reference models for textured or cluttered scenes."""

__all__ = [
    "BACKGROUND_REFERENCE_REASON",
    "BackgroundModel",
    "build_background",
    "difference_threshold",
]

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

# Reason recorded for the frame that is consumed as a dedicated background
# reference.  It is stored in the point cache's ``fallback_reason`` column so a
# later run can explain the NaN row without a schema change.
BACKGROUND_REFERENCE_REASON = "background reference frame"

# Keep the temporary percentile stack below this size.  ``np.percentile``
# promotes the block to float64 internally, so the limit is applied to the
# promoted copy rather than to the source frames.
_MAX_PERCENTILE_BYTES = 256 * 1024 * 1024


def _validate_frames(frames: Sequence[np.ndarray]) -> tuple[int, int]:
    """Return the common (height, width) and validate all frames."""
    if not frames:
        raise ValueError("at least one background frame is required")

    first = np.asarray(frames[0])
    if first.ndim != 2 or 0 in first.shape:
        raise ValueError("background frames must be non-empty 2D arrays")
    shape = first.shape
    for index, frame in enumerate(frames):
        array = np.asarray(frame)
        if array.shape != shape:
            raise ValueError(
                "background frames must all have the same shape, got "
                f"{array.shape} at index {index} and {shape} at index 0"
            )
    return int(shape[0]), int(shape[1])


def _combine_frames(
    frames: Sequence[np.ndarray],
    percentile: float,
) -> np.ndarray:
    """Combine frames per pixel with a percentile, in memory-bounded row blocks."""
    height, width = _validate_frames(frames)
    n_frames = len(frames)

    # float64 working copy per block: n_frames * rows * width * 8 bytes.
    bytes_per_row = max(1, n_frames * width * 8)
    rows_per_chunk = max(1, _MAX_PERCENTILE_BYTES // bytes_per_row)
    result = np.empty((height, width), dtype=np.float32)

    for start in range(0, height, rows_per_chunk):
        stop = min(start + rows_per_chunk, height)
        block = np.stack(
            [
                np.asarray(frame[start:stop], dtype=np.float32)
                for frame in frames
            ],
            axis=0,
        )
        result[start:stop] = np.percentile(block, percentile, axis=0)

    return result


@dataclass(frozen=True)
class BackgroundModel:
    """A per-pixel background reference built from one or more frames."""

    reference: np.ndarray
    percentile: float = 50.0
    n_frames: int = 1

    def __post_init__(self) -> None:
        reference = np.asarray(self.reference, dtype=np.float32)
        if reference.ndim != 2 or 0 in reference.shape:
            raise ValueError("background reference must be a non-empty 2D array")
        if not np.all(np.isfinite(reference)):
            raise ValueError("background reference must contain only finite values")

        percentile = float(self.percentile)
        if not 0.0 < percentile <= 100.0:
            raise ValueError(
                f"percentile must be in (0, 100], got {percentile}"
            )
        n_frames = int(self.n_frames)
        if n_frames < 1:
            raise ValueError(f"n_frames must be positive, got {n_frames}")

        object.__setattr__(self, "reference", reference.copy())
        object.__setattr__(self, "percentile", percentile)
        object.__setattr__(self, "n_frames", n_frames)

    @classmethod
    def from_first(cls, frame: np.ndarray) -> "BackgroundModel":
        """Build a reference from a single dedicated background frame."""
        return cls(
            reference=np.asarray(frame, dtype=np.float32),
            percentile=50.0,
            n_frames=1,
        )

    @classmethod
    def from_frames(
        cls,
        frames: Sequence[np.ndarray],
        *,
        percentile: float = 50.0,
    ) -> "BackgroundModel":
        """Build a per-pixel percentile reference from several frames."""
        percentile = float(percentile)
        if not 0.0 < percentile <= 100.0:
            raise ValueError(f"percentile must be in (0, 100], got {percentile}")
        if not frames:
            raise ValueError("at least one background frame is required")
        return cls(
            reference=_combine_frames(frames, percentile),
            percentile=percentile,
            n_frames=len(frames),
        )

    def difference(self, image: np.ndarray) -> np.ndarray:
        """Return ``image - reference`` as float32 with a shape check."""
        image = np.asarray(image)
        if image.shape != self.reference.shape:
            raise ValueError(
                "image and background reference must have the same shape, "
                f"got {image.shape} and {self.reference.shape}"
            )
        return image.astype(np.float32, copy=False) - self.reference


def build_background(
    frames: Sequence[np.ndarray],
    *,
    percentile: float = 50.0,
) -> BackgroundModel:
    """Build a background model from one (``first``) or many (``median``) frames."""
    percentile = float(percentile)
    if not 0.0 < percentile <= 100.0:
        raise ValueError(f"percentile must be in (0, 100], got {percentile}")
    if len(frames) == 1:
        return BackgroundModel.from_first(frames[0])
    return BackgroundModel.from_frames(frames, percentile=percentile)


def difference_threshold(
    difference: np.ndarray,
    *,
    method: str = "percentile",
    n_sigma: float = 5.0,
    percentile_floor: float = 99.999,
) -> float:
    """Return a foreground threshold for a background-subtracted image.

    The difference image is dominated by zero-valued background pixels, so no
    quiet band is needed.  ``mad`` uses the robust standard deviation around
    the median; ``percentile`` uses the legacy high percentile.  Both are
    floored at the median to keep the mask non-negative.
    """
    method = str(method).strip().lower()
    if method not in ("mad", "percentile"):
        raise ValueError("method must be 'mad' or 'percentile'")

    values = np.asarray(difference, dtype=np.float64)
    if values.ndim != 2 or 0 in values.shape:
        raise ValueError("difference must be a non-empty 2D array")

    median = float(np.median(values))
    if method == "mad":
        sigma = float(n_sigma)
        if not np.isfinite(sigma) or sigma <= 0.0:
            raise ValueError("n_sigma must be positive and finite")
        mad = float(np.median(np.abs(values - median)))
        threshold = median + sigma * 1.4826 * mad
    else:
        percentile = float(percentile_floor)
        if not 0.0 < percentile <= 100.0:
            raise ValueError(
                f"percentile_floor must be in (0, 100], got {percentile}"
            )
        threshold = float(np.percentile(values, percentile))

    return max(threshold, median)
