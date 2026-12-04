# SPDX-FileCopyrightText: 2026 Forschungszentrum Jülich GmbH
# SPDX-License-Identifier: Apache-2.0

"""Tests for the shared per-frame point cache."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from station_calibration import EdgeMethod, ImageAnalysisResult, SphereObservation
from station_calibration.pointcache import build_point_cache, write_point_cache
from station_calibration.storage import load_all_points_with_metadata


def test_build_point_cache_keeps_rejected_frames_and_provenance() -> None:
    rejected = ImageAnalysisResult(
        observation=None,
        direction=-1,
        image_shape=(900, 1200),
        reason="sub-pixel edge refinement failed",
        edge_method=EdgeMethod.BINARY_FALLBACK,
        fallback_reason="too few sub-pixel edge points",
    )
    # The analysis-level provenance is left at its default; the observation
    # must be authoritative for both the method and the fallback reason.
    accepted = ImageAnalysisResult(
        observation=SphereObservation(
            x=600.0,
            y=650.0,
            radius=12.0,
            sigma=1.5,
            center_covariance=None,
            binary_radius=None,
            edge_method=EdgeMethod.SUBPIXEL,
            fallback_reason="manual observation",
        ),
        direction=1,
        image_shape=(900, 1200),
    )
    accepted_with_binary = ImageAnalysisResult(
        observation=SphereObservation(
            x=601.0,
            y=651.0,
            radius=13.0,
            sigma=1.6,
            binary_radius=14.0,
            edge_method=EdgeMethod.BINARY,
        ),
        direction=1,
        image_shape=(900, 1200),
        edge_method=EdgeMethod.BINARY,
    )

    cache = build_point_cache(
        [
            (np.array([1.0, 2.0, 3.0]), rejected),
            (np.array([4.0, 5.0, 6.0]), accepted),
            (np.array([7.0, 8.0, 9.0]), accepted_with_binary),
        ]
    )

    assert len(cache) == 3
    assert np.isnan(cache.radii[0])
    assert cache.radii[1] == pytest.approx(12.0)
    assert np.isnan(cache.binary_radii[1])
    assert cache.binary_radii[2] == pytest.approx(14.0)
    assert list(cache.edge_methods) == [
        "binary_fallback",
        "subpixel",
        "binary",
    ]
    assert list(cache.fallback_reasons) == [
        "too few sub-pixel edge points",
        "manual observation",
        "",
    ]


def test_write_point_cache_is_folder_compatible(tmp_path: Path) -> None:
    analysis = ImageAnalysisResult(
        observation=SphereObservation(
            x=600.0,
            y=650.0,
            radius=12.0,
            sigma=1.5,
            edge_method=EdgeMethod.SUBPIXEL,
        ),
        direction=1,
        image_shape=(900, 1200),
        edge_method=EdgeMethod.SUBPIXEL,
    )
    cache = build_point_cache([(np.array([1.0, 2.0, 3.0]), analysis)])
    point_file = tmp_path / "CalibrationAllPoints.dat"

    write_point_cache(point_file, cache)

    loaded = load_all_points_with_metadata(point_file)
    np.testing.assert_allclose(loaded[1], [[600.0, 650.0]])
    assert loaded[2][0] == pytest.approx(12.0)
    assert loaded[8][0] == "subpixel"
    assert loaded[9][0] == ""
