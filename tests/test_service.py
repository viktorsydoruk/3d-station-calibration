# SPDX-FileCopyrightText: 2026 Forschungszentrum Jülich GmbH
# SPDX-License-Identifier: Apache-2.0

"""Tests for the application service used by incremental frontends."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

import station_calibration.service as service_module
from station_calibration import (
    CalibrationObservation,
    CalibrationService,
    EdgeMethod,
    ImageAnalysisResult,
    Settings,
    SphereObservation,
    StopReason,
)


def _settings(tmp_path: Path) -> Settings:
    return Settings(tmp_path, debug=False, load_stored_data=False)


def test_service_analyzes_image_bytes_and_feeds_session(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    settings = _settings(tmp_path)
    captured = {}

    def fake_analyze(image_bytes, **kwargs):
        captured["image_bytes"] = image_bytes
        captured["kwargs"] = kwargs
        return ImageAnalysisResult(
            observation=SphereObservation(600.0, 650.0, 12.0, 1.5),
            direction=1,
            image_shape=(900, 1200),
        )

    monkeypatch.setattr(service_module, "analyze_image_bytes", fake_analyze)

    service = CalibrationService(settings, fit_every_n=None)
    result = service.add_image_bytes(
        b"encoded-image",
        np.array([1.0, 2.0, 3.0]),
        source="camera-1",
    )

    assert result is None
    assert service.session.n_observations == 1
    observation = service.session.observations[0]
    assert observation.robot_position.tolist() == [1.0, 2.0, 3.0]
    assert observation.image_center.tolist() == [600.0, 650.0]
    assert observation.source == "camera-1"

    assert captured["image_bytes"] == b"encoded-image"
    assert captured["kwargs"]["bg_height_px"] == settings.bg_height_pxs
    assert captured["kwargs"]["bg_color_est_perc"] == settings.bg_color_est_perc
    assert captured["kwargs"]["bg_threshold_method"] == settings.bg_threshold_method
    assert captured["kwargs"]["bg_noise_sigma"] == settings.bg_noise_sigma
    assert captured["kwargs"]["image_index"] == 0
    assert captured["kwargs"]["debug_imagefile"] == settings.debug_folder / "ice_0000.png"
    assert captured["kwargs"]["print_debug"] is service.print_debug


def test_service_analyzes_image_array_and_feeds_session(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    settings = _settings(tmp_path)
    captured = {}
    image = np.zeros((4, 4, 3), dtype=np.uint8)

    def fake_split(image_array):
        captured["image"] = image_array
        return image_array, None

    def fake_analyze(image_gray, image_color, **kwargs):
        captured["image_gray"] = image_gray
        captured["image_color"] = image_color
        captured["kwargs"] = kwargs
        return ImageAnalysisResult(
            observation=SphereObservation(600.0, 650.0, 12.0, 1.5),
            direction=1,
            image_shape=(4, 4),
        )

    monkeypatch.setattr(service_module, "split_image", fake_split)
    monkeypatch.setattr(service_module, "analyze_image", fake_analyze)

    service = CalibrationService(settings, fit_every_n=None)
    result = service.add_image_array(
        image,
        np.array([1.0, 2.0, 3.0]),
        source="camera-1",
    )

    assert result is None
    assert service.session.n_observations == 1
    observation = service.session.observations[0]
    assert observation.robot_position.tolist() == [1.0, 2.0, 3.0]
    assert observation.source == "camera-1"

    np.testing.assert_array_equal(captured["image"], image)
    assert captured["image_color"] is None
    assert captured["kwargs"]["image_index"] == 0
    assert captured["kwargs"]["debug_imagefile"] == settings.debug_folder / "ice_0000.png"
    assert captured["kwargs"]["print_debug"] is service.print_debug


def test_service_tracks_rejected_image_arrays(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    settings = _settings(tmp_path)

    def fake_split(image_array):
        return image_array, None

    def fake_analyze(image_gray, image_color, **kwargs):
        return ImageAnalysisResult(
            observation=None,
            direction=0,
            image_shape=(4, 4),
            reason="direction is undefined",
        )

    monkeypatch.setattr(service_module, "split_image", fake_split)
    monkeypatch.setattr(service_module, "analyze_image", fake_analyze)

    service = CalibrationService(settings, fit_every_n=None)
    service.add_image_array(np.zeros((4, 4, 3), np.uint8), np.zeros(3), source="camera-1")
    service.add_image_array(np.zeros((4, 4, 3), np.uint8), np.zeros(3), source="camera-1")

    assert service.session.n_observations == 0
    assert service.session.n_rejections == 2
    assert service.session.rejections[0].reason == "direction is undefined"
    assert service.session.rejections[1].source == "camera-1"


def test_service_tracks_rejected_images(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    settings = _settings(tmp_path)

    def fake_analyze(image_bytes, **kwargs):
        return ImageAnalysisResult(
            observation=None,
            direction=0,
            image_shape=(900, 1200),
            reason="direction is undefined",
        )

    monkeypatch.setattr(service_module, "analyze_image_bytes", fake_analyze)

    service = CalibrationService(settings, fit_every_n=None)
    service.add_image_bytes(b"first", np.zeros(3), source="camera-1")
    service.add_image_bytes(b"second", np.zeros(3), source="camera-1")

    assert service.session.n_observations == 0
    assert service.session.n_rejections == 2
    assert service.session.rejections[0].reason == "direction is undefined"
    assert service.session.rejections[1].source == "camera-1"


def test_service_turns_analysis_exception_into_rejection(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    settings = _settings(tmp_path)

    monkeypatch.setattr(service_module, "split_image", lambda image: (image, None))

    def fake_analyze(image_gray, image_color, **kwargs):
        raise RuntimeError("bad frame")

    monkeypatch.setattr(service_module, "analyze_image", fake_analyze)

    service = CalibrationService(settings, fit_every_n=None)
    result = service.add_image_array(
        np.zeros((4, 4), dtype=np.uint8),
        np.zeros(3),
        source="camera-1",
    )

    assert result is None
    assert service.session.n_observations == 0
    assert service.session.n_rejections == 1
    rejection = service.session.rejections[0]
    assert "image analysis failed" in rejection.reason
    assert "RuntimeError" in rejection.reason
    assert "bad frame" in rejection.reason
    assert rejection.source == "camera-1"


def test_service_records_frames_for_the_point_cache(tmp_path: Path) -> None:
    service = CalibrationService(_settings(tmp_path), fit_every_n=None)
    rejected = ImageAnalysisResult(
        observation=None,
        direction=-1,
        image_shape=(900, 1200),
        reason="sphere is not found or out of FOV",
        edge_method=EdgeMethod.BINARY_FALLBACK,
        fallback_reason="too few sub-pixel edge points",
    )
    accepted = ImageAnalysisResult(
        observation=SphereObservation(
            x=600.0,
            y=650.0,
            radius=12.0,
            sigma=1.5,
            binary_radius=13.0,
            edge_method=EdgeMethod.SUBPIXEL,
        ),
        direction=1,
        image_shape=(900, 1200),
        edge_method=EdgeMethod.SUBPIXEL,
    )

    service.add_analysis(rejected, np.array([1.0, 2.0, 3.0]))
    service.add_analysis(accepted, np.array([4.0, 5.0, 6.0]))

    assert len(service.frames) == 2
    cache = service.point_cache_data()
    assert len(cache) == 2
    np.testing.assert_allclose(
        cache.robot_positions,
        [[1.0, 2.0, 3.0], [4.0, 5.0, 6.0]],
    )
    assert np.isnan(cache.radii[0])
    assert cache.radii[1] == pytest.approx(12.0)
    assert list(cache.edge_methods) == ["binary_fallback", "subpixel"]
    assert list(cache.fallback_reasons) == [
        "too few sub-pixel edge points",
        "",
    ]


def test_service_records_manual_observation_for_the_point_cache(
    tmp_path: Path,
) -> None:
    service = CalibrationService(_settings(tmp_path), fit_every_n=None)
    observation = CalibrationObservation(
        robot_position=np.array([1.0, 2.0, 3.0]),
        image_center=np.array([600.0, 650.0]),
        radius=12.0,
        sigma=1.5,
        direction=1,
        image_shape=(900, 1200),
        binary_radius=13.0,
        edge_method=EdgeMethod.BINARY,
        fallback_reason="manual",
    )

    service.add_observation(observation)

    assert len(service.frames) == 1
    cache = service.point_cache_data()
    np.testing.assert_allclose(cache.center_points, [[600.0, 650.0]])
    assert cache.binary_radii[0] == pytest.approx(13.0)
    assert cache.edge_methods[0] == "binary"
    assert cache.fallback_reasons[0] == "manual"


def test_service_delegates_readiness_and_stop_request(tmp_path: Path) -> None:
    service = CalibrationService(_settings(tmp_path), fit_every_n=None)

    assert service.is_ready is False
    service.request_stop("operator finished")
    assert service.is_ready is False  # minimum observations are still required
    assert service.stop_detail is not None
    assert "operator finished" in service.stop_detail
    assert service.readiness_reason is StopReason.NOT_READY
    assert service.count_reason is StopReason.NOT_READY
    assert service.readiness_status.ready is False


def _background_service(
    tmp_path: Path,
    *,
    mode: str,
    frames: int = 2,
) -> CalibrationService:
    settings = Settings(
        tmp_path,
        debug=False,
        load_stored_data=False,
        background_mode=mode,
        background_frames=frames,
        background_percentile=20.0,
        nozzle_direction="along_z",
    )
    return CalibrationService(settings, fit_every_n=None)


def _fake_background_analyze(calls: list[dict]):
    def fake_analyze(image_gray, image_color, **kwargs):
        calls.append(kwargs)
        return ImageAnalysisResult(
            observation=SphereObservation(10.0, 12.0, 5.0, 1.0),
            direction=0,
            image_shape=image_gray.shape,
        )

    return fake_analyze


def test_service_first_background_frame_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    calls: list[dict] = []
    monkeypatch.setattr(
        service_module,
        "split_image",
        lambda image: (image, None),
    )
    monkeypatch.setattr(
        service_module,
        "analyze_image",
        _fake_background_analyze(calls),
    )

    service = _background_service(tmp_path, mode="first", frames=1)
    first = service.add_image_array(
        np.full((8, 8), 10, dtype=np.uint8),
        np.array([1.0, 2.0, 3.0]),
    )
    second = service.add_image_array(
        np.full((8, 8), 20, dtype=np.uint8),
        np.array([4.0, 5.0, 6.0]),
    )

    assert first is None
    assert second is None
    assert service.session.n_rejections == 1
    assert service.session.rejections[0].reason == "background reference frame"
    assert service.session.n_observations == 1
    assert len(calls) == 1
    assert calls[0]["background"] is not None
    assert calls[0]["nozzle_direction"] == "along_z"

    cache = service.point_cache_data()
    assert len(cache) == 2
    assert cache.fallback_reasons[0] == "background reference frame"
    assert np.isnan(cache.radii[0])
    assert cache.radii[1] == pytest.approx(5.0)


def test_service_median_background_buffers_then_reanalyzes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    calls: list[dict] = []
    monkeypatch.setattr(
        service_module,
        "split_image",
        lambda image: (image, None),
    )
    monkeypatch.setattr(
        service_module,
        "analyze_image",
        _fake_background_analyze(calls),
    )

    service = _background_service(tmp_path, mode="median", frames=3)
    for index in range(3):
        result = service.add_image_array(
            np.full((8, 8), 10 + index, dtype=np.uint8),
            np.array([float(index), 0.0, 0.0]),
        )
        assert result is None
        if index < 2:
            assert service.session.n_observations == 0

    assert service.session.n_observations == 3
    assert len(calls) == 3
    assert all(call["background"] is not None for call in calls)
    assert len(service.point_cache_data()) == 3


def test_service_stores_background_reference_when_debug_enabled(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    calls: list[dict] = []
    monkeypatch.setattr(
        service_module,
        "split_image",
        lambda image: (image, None),
    )
    monkeypatch.setattr(
        service_module,
        "analyze_image",
        _fake_background_analyze(calls),
    )

    settings = Settings(
        tmp_path,
        debug=True,
        load_stored_data=False,
        background_mode="median",
        background_frames=2,
        background_percentile=20.0,
        nozzle_direction="along_z",
    )
    service = CalibrationService(settings, fit_every_n=None)
    for index in range(2):
        service.add_image_array(
            np.full((8, 8), 10 + index, dtype=np.uint8),
            np.array([float(index), 0.0, 0.0]),
        )

    stored = np.load(settings.debug_folder / "background_reference.npy")
    assert stored.shape == (8, 8)
    assert (settings.debug_folder / "background_reference.png").is_file()
    # Frames 10 and 11 interpolate to 10.2 at the 20th percentile.
    np.testing.assert_allclose(stored, 10.2, atol=0.01)


def test_service_flushes_a_partial_median_background(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    calls: list[dict] = []
    monkeypatch.setattr(
        service_module,
        "split_image",
        lambda image: (image, None),
    )
    monkeypatch.setattr(
        service_module,
        "analyze_image",
        _fake_background_analyze(calls),
    )

    service = _background_service(tmp_path, mode="median", frames=5)
    for index in range(2):
        service.add_image_array(
            np.full((8, 8), 10 + index, dtype=np.uint8),
            np.array([float(index), 0.0, 0.0]),
        )

    # The session is not ready yet, but the frames must not be lost when the
    # caller finalizes or writes the cache.
    assert service.session.n_observations == 0
    cache = service.point_cache_data()
    assert len(cache) == 2
    assert service.session.n_observations == 2
    assert len(calls) == 2


def test_service_finish_if_ready_does_not_flush_a_partial_buffer(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    calls: list[dict] = []
    monkeypatch.setattr(
        service_module,
        "split_image",
        lambda image: (image, None),
    )
    monkeypatch.setattr(
        service_module,
        "analyze_image",
        _fake_background_analyze(calls),
    )

    service = _background_service(tmp_path, mode="median", frames=3)
    for index in range(2):
        service.add_image_array(
            np.full((8, 8), 10 + index, dtype=np.uint8),
            np.array([float(index), 0.0, 0.0]),
        )

    # A readiness probe must not turn a half-filled buffer into a reference.
    assert service.finish_if_ready() is None
    assert service.session.n_observations == 0
    assert len(calls) == 0

    service.add_image_array(
        np.full((8, 8), 30, dtype=np.uint8),
        np.array([2.0, 0.0, 0.0]),
    )

    assert service.session.n_observations == 3
    assert len(calls) == 3


def test_service_first_background_decodes_encoded_images(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    calls: list[dict] = []
    monkeypatch.setattr(
        service_module,
        "decode_image",
        lambda image_bytes: (
            np.full((8, 8), int(image_bytes[-1]), dtype=np.uint8),
            None,
        ),
    )
    monkeypatch.setattr(
        service_module,
        "analyze_image",
        _fake_background_analyze(calls),
    )

    service = _background_service(tmp_path, mode="first", frames=1)
    service.add_image_bytes(b"frame-1", np.zeros(3))
    service.add_image_bytes(b"frame-2", np.ones(3))

    assert service.session.n_rejections == 1
    assert service.session.n_observations == 1
    assert calls[0]["background"] is not None


def test_service_records_background_decode_failure_as_rejection(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    def fail_decode(image_bytes):
        raise ValueError("broken image")

    monkeypatch.setattr(service_module, "decode_image", fail_decode)

    service = _background_service(tmp_path, mode="first", frames=1)
    service.add_image_bytes(b"broken", np.zeros(3))

    assert service.session.n_observations == 0
    assert service.session.n_rejections == 1
    assert "broken image" in service.session.rejections[0].reason


def test_service_delegates_observation_and_result_accessors(
    tmp_path: Path,
) -> None:
    service = CalibrationService(_settings(tmp_path), fit_every_n=None)
    service.session = SimpleNamespace(
        add_observation=lambda observation, fit=None: "observation-result",
        stop_reason="ready",
        last_result="last-result",
        finish=lambda: "finished-result",
        finish_if_ready=lambda: "ready-result",
    )

    assert service.add_observation(object()) == "observation-result"
    assert service.stop_reason == "ready"
    assert service.last_result == "last-result"
    assert service.finish() == "finished-result"
    assert service.finish_if_ready() == "ready-result"
