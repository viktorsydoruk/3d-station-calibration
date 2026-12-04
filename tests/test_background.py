# SPDX-FileCopyrightText: 2026 Forschungszentrum Jülich GmbH
# SPDX-License-Identifier: Apache-2.0

"""Tests for the per-session background reference models."""

from __future__ import annotations

import cv2
import numpy as np
import pytest

import station_calibration.vision.background as background_module
from station_calibration.vision.background import (
    BACKGROUND_REFERENCE_REASON,
    BackgroundModel,
    build_background,
    difference_threshold,
)


def _moving_disk_frames() -> tuple[np.ndarray, list[np.ndarray], list[tuple[int, int]]]:
    rng = np.random.default_rng(1)
    height, width = 160, 220
    base = 30.0 + rng.normal(0.0, 1.0, (height, width)).astype(np.float32)
    base[10:40, 170:210] += 30.0  # static clutter

    centers = [(40, 40), (110, 50), (170, 70), (70, 120), (150, 120)]
    frames = []
    for cx, cy in centers:
        frame = base.copy()
        cv2.circle(frame, (cx, cy), 20, 220.0, thickness=-1)
        frame = cv2.GaussianBlur(frame, (0, 0), 1.2)
        frames.append(np.clip(frame, 0, 255).astype(np.uint8))
    return base, frames, centers


def test_background_reference_reason_is_stable() -> None:
    assert BACKGROUND_REFERENCE_REASON == "background reference frame"


def test_single_frame_background_is_the_frame() -> None:
    frame = np.arange(12, dtype=np.uint8).reshape(3, 4)

    model = build_background([frame], percentile=20.0)

    assert model.n_frames == 1
    assert model.percentile == 50.0
    np.testing.assert_array_equal(model.reference, frame.astype(np.float32))


def test_percentile_background_removes_a_moving_foreground() -> None:
    base, frames, centers = _moving_disk_frames()

    model = build_background(frames, percentile=20.0)

    assert model.n_frames == len(frames)
    assert model.percentile == 20.0
    # The moving disk must not survive in the reference.
    assert np.abs(model.reference - base).mean() < 3.0

    for center, frame in zip(centers, frames):
        difference = model.difference(frame)
        mask = (difference > 20.0).astype(np.uint8)
        count, _, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
        assert count == 2  # background + the single disk
        assert stats[1, 4] == pytest.approx(np.pi * 20.0**2, rel=0.15)
        cx, cy = center
        assert np.hypot(
            (stats[1, 0] + stats[1, 2] / 2) - cx,
            (stats[1, 1] + stats[1, 3] / 2) - cy,
        ) < 3.0


def test_percentile_background_uses_row_chunks(monkeypatch: pytest.MonkeyPatch) -> None:
    _, frames, _ = _moving_disk_frames()
    # Force one row per chunk so the multi-chunk assembly path is exercised.
    monkeypatch.setattr(background_module, "_MAX_PERCENTILE_BYTES", 1)

    chunked = build_background(frames, percentile=20.0)
    monkeypatch.setattr(
        background_module,
        "_MAX_PERCENTILE_BYTES",
        256 * 1024 * 1024,
    )
    whole = build_background(frames, percentile=20.0)

    np.testing.assert_allclose(chunked.reference, whole.reference)


def test_background_model_rejects_invalid_inputs() -> None:
    with pytest.raises(ValueError, match="at least one"):
        build_background([], percentile=50.0)
    with pytest.raises(ValueError, match="2D"):
        build_background([np.zeros((2, 2, 3), dtype=np.uint8)])
    with pytest.raises(ValueError, match="same shape"):
        build_background(
            [np.zeros((4, 4), dtype=np.uint8), np.zeros((4, 5), dtype=np.uint8)]
        )
    with pytest.raises(ValueError, match="percentile"):
        build_background([np.zeros((4, 4), dtype=np.uint8)], percentile=0.0)
    with pytest.raises(ValueError, match="percentile"):
        BackgroundModel.from_frames([np.zeros((4, 4), dtype=np.uint8)], percentile=101.0)
    with pytest.raises(ValueError, match="finite"):
        BackgroundModel(reference=np.array([[np.nan]]))
    with pytest.raises(ValueError, match="n_frames"):
        BackgroundModel(reference=np.zeros((2, 2)), n_frames=0)


def test_difference_checks_shape() -> None:
    model = BackgroundModel(reference=np.zeros((4, 4)))

    with pytest.raises(ValueError, match="same shape"):
        model.difference(np.zeros((4, 5)))

    difference = model.difference(np.full((4, 4), 7, dtype=np.uint8))
    assert difference.dtype == np.float32
    np.testing.assert_array_equal(difference, np.full((4, 4), 7.0, np.float32))


def test_difference_threshold_mad_and_percentile() -> None:
    difference = np.zeros((20, 20), dtype=np.float32)
    difference[0:2, 0:2] = 100.0

    mad_threshold = difference_threshold(
        difference,
        method="mad",
        n_sigma=5.0,
    )
    percentile_threshold = difference_threshold(
        difference,
        method="percentile",
        percentile_floor=100.0,
    )

    assert mad_threshold >= 0.0
    assert percentile_threshold >= 100.0
    assert mad_threshold < percentile_threshold


def test_difference_threshold_rejects_invalid_options() -> None:
    difference = np.zeros((4, 4), dtype=np.float32)

    with pytest.raises(ValueError, match="method"):
        difference_threshold(difference, method="otsu")
    with pytest.raises(ValueError, match="n_sigma"):
        difference_threshold(difference, method="mad", n_sigma=0.0)
    with pytest.raises(ValueError, match="percentile_floor"):
        difference_threshold(difference, method="percentile", percentile_floor=0.0)
    with pytest.raises(ValueError, match="2D"):
        difference_threshold(np.zeros(4, dtype=np.float32))
