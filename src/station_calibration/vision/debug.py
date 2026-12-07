# SPDX-FileCopyrightText: 2026 Forschungszentrum Jülich GmbH
# SPDX-License-Identifier: Apache-2.0

"""Debug-image rendering for vision analysis."""

__all__ = [
    "debug_images_storing",
    "store_background_reference",
]

from pathlib import Path

import cv2
import numpy as np


def debug_images_storing(filename: Path,
                         result: np.ndarray,
                         **kwargs) -> None:
    x_c_pos = kwargs.get('x_c_pos', None)
    y_c_pos = kwargs.get('y_c_pos', None)
    radius = kwargs.get('radius', None)
    target = Path(filename)
    target.parent.mkdir(parents=True, exist_ok=True)

    canvas = result
    if (
        x_c_pos is not None
        and y_c_pos is not None
        and radius is not None
        and np.isfinite(x_c_pos)
        and np.isfinite(y_c_pos)
        and np.isfinite(radius)
        and radius >= 0
    ):
        # Callers may hand us a read-only view (for example a frame received
        # through Ice). Never mutate their array while drawing diagnostics.
        canvas = np.array(result, copy=True)
        center = (int(round(float(x_c_pos))), int(round(float(y_c_pos))))
        cv2.circle(canvas, center, int(round(float(radius))), (0, 255, 0), 2)
        cv2.circle(canvas, center, 3, (0, 0, 255), -1)
    cv2.imwrite(str(target), canvas)


def store_background_reference(background: np.ndarray,
                               debug_folder: Path,
                               filename: str = "background_reference") -> Path:
    """Store an estimated background for inspection.

    The exact float values are written next to a contrast-stretched PNG.  The
    background itself is typically very dark, so the PNG maps its 1st to 99th
    percentile onto the full 8-bit range to make textures visible.
    """
    array = np.asarray(background, dtype=np.float32)
    if array.ndim != 2:
        raise ValueError(
            f"background must be a 2D array, got shape {array.shape}"
        )

    target = Path(debug_folder) / filename
    target.parent.mkdir(parents=True, exist_ok=True)
    np.save(target.with_suffix(".npy"), array)

    low = float(np.percentile(array, 1.0))
    high = float(np.percentile(array, 99.0))
    if high <= low:
        low, high = float(array.min()), float(array.max())
    if high <= low:
        high = low + 1.0
    scaled = np.clip((array - low) / (high - low) * 255.0, 0.0, 255.0)
    cv2.imwrite(str(target.with_suffix(".png")), scaled.astype(np.uint8))
    return target


def _store_debug_image(debug_imagefile: Path | None,
                       image_color: np.ndarray | None,
                       **kwargs) -> None:
    """Store a debug image when both a target and a color image are available."""
    if debug_imagefile is None or image_color is None:
        return
    debug_images_storing(debug_imagefile, image_color, **kwargs)
