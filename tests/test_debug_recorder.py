"""DebugRecorder annotation tests."""

from __future__ import annotations

import os
from pathlib import Path

import numpy as np

from models import ButtonType, DetectionResult
from services.debug_recorder import DebugRecorder


def _detection(**overrides) -> DetectionResult:
    values = {
        "button_type": ButtonType.VORTEX,
        "x": 200,
        "y": 150,
        "confidence": 0.9,
        "num_matches": 12,
        "template_width": 100,
        "template_height": 40,
    }
    values.update(overrides)
    return DetectionResult(**values)


def test_disabled_recorder_writes_nothing(tmp_path: Path) -> None:
    recorder = DebugRecorder(None)
    recorder.record(np.zeros((300, 400, 3), np.uint8), _detection(), 1, "x")
    assert list(tmp_path.iterdir()) == []


def test_record_writes_annotated_frame(tmp_path: Path) -> None:
    recorder = DebugRecorder(tmp_path)
    img = np.zeros((300, 400, 3), np.uint8)
    recorder.record(img, _detection(), 3, "vortex_download")
    out = tmp_path / "frame_000003_vortex_download.png"
    assert out.exists()

    import cv2

    written = cv2.imread(str(out))
    assert written.any(), "annotation must draw visible pixels"


def test_scaled_detection_near_edge_does_not_crash(tmp_path: Path) -> None:
    recorder = DebugRecorder(tmp_path)
    img = np.zeros((300, 400, 3), np.uint8)
    recorder.record(img, _detection(x=395, y=5, scale=2.0), 1, "edge")
    assert (tmp_path / "frame_000001_edge.png").exists()


def test_record_keeps_only_newest_100_recorder_frames(tmp_path: Path) -> None:
    existing = []
    for iteration in range(105):
        path = tmp_path / f"frame_{iteration:06d}_old.png"
        path.write_bytes(b"old frame")
        timestamp = 1_700_000_000 + iteration
        os.utime(path, (timestamp, timestamp))
        existing.append(path)

    unrelated = [
        tmp_path / "keep.txt",
        tmp_path / "other.png",
        tmp_path / "frame_keep.txt",
    ]
    for path in unrelated:
        path.write_text("keep", encoding="utf-8")
    frame_directory = tmp_path / "frame_directory.png"
    frame_directory.mkdir()

    recorder = DebugRecorder(tmp_path)
    recorder.record(
        np.zeros((300, 400, 3), np.uint8),
        _detection(),
        999,
        "newest",
    )

    remaining = sorted(tmp_path.glob("frame_*.png"))
    remaining_files = [path for path in remaining if path.is_file()]
    assert len(remaining_files) == 100
    assert all(not path.exists() for path in existing[:6])
    assert all(path.exists() for path in existing[6:])
    assert (tmp_path / "frame_000999_newest.png").exists()
    assert all(path.exists() for path in unrelated)
    assert frame_directory.is_dir()
