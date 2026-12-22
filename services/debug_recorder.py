"""
Debug frame recording utilities.
"""

from __future__ import annotations

import re
from pathlib import Path

import cv2
from numpy import uint8
from numpy.typing import NDArray

from models import DetectionResult
from utils.constants import DEFAULT_DEBUG_HEIGHT, DEFAULT_DEBUG_WIDTH
from utils.logger import get_logger

logger = get_logger(__name__)

# The names _write() gives its files. Only these are ever deleted: the folder is
# the user's choice, and "frame_0001.png" is what video tools call their stills.
_FRAME_NAME = re.compile(r"frame_\d{6,}_\w+\.png")


class DebugRecorder:
    """Writes annotated detection frames for troubleshooting."""

    MAX_FRAMES = 100

    def __init__(self, output_dir: Path | None, max_frames: int = MAX_FRAMES) -> None:
        if max_frames < 1:
            raise ValueError("max_frames must be at least 1")
        self.output_dir: Path | None = output_dir
        self.max_frames = max_frames
        if self.output_dir:
            self.output_dir.mkdir(parents=True, exist_ok=True)
            logger.info(f"Debug frames will be saved to {self.output_dir}")

    def record(
        self,
        image: NDArray[uint8],
        detection: DetectionResult,
        iteration: int,
        label: str,
    ) -> None:
        """Save an annotated frame if debug directory configured."""
        if not self.output_dir:
            return

        annotated: NDArray[uint8] = image.copy()
        self._draw_detection_box(annotated, detection, label)
        self._write(annotated, iteration, label)

    def record_plain(self, image: NDArray[uint8], iteration: int, label: str) -> None:
        """Save a frame as captured, for a moment when nothing was detected."""
        if self.output_dir:
            self._write(image, iteration, label)

    def _write(self, image: NDArray[uint8], iteration: int, label: str) -> None:
        """Write one RGB frame and drop the oldest beyond the limit."""
        if not self.output_dir:
            return
        output_path: Path = self.output_dir / f"frame_{iteration:06d}_{label}.png"
        written = cv2.imwrite(
            str(output_path),
            cv2.cvtColor(image, cv2.COLOR_RGB2BGR),
        )
        if not written:
            logger.warning(f"Could not write debug frame to {output_path}")
            return
        logger.debug(f"Wrote debug frame to {output_path}")
        self._prune_old_frames()

    def _prune_old_frames(self) -> None:
        """Delete all but the newest ``max_frames`` files this class wrote.

        Never raises for a file: someone may be clearing the folder while the
        app runs, and an exception here would end the scan.
        """
        if not self.output_dir:
            return

        frames: list[tuple[float, str, Path]] = []
        for path in self.output_dir.glob("frame_*.png"):
            if not _FRAME_NAME.fullmatch(path.name):
                continue
            try:
                if path.is_file() and not path.is_symlink():
                    frames.append((path.stat().st_mtime, path.name, path))
            except OSError:
                continue  # gone since it was listed
        frames.sort()

        for _, _, path in frames[: max(len(frames) - self.max_frames, 0)]:
            try:
                path.unlink(missing_ok=True)
            except OSError as exc:
                logger.warning(f"Could not delete old debug frame {path}: {exc}")

    def _draw_detection_box(
        self,
        image: NDArray[uint8],
        detection: DetectionResult,
        label: str,
    ) -> None:
        """Draw a bounding box and caption for a detection."""
        img_height, img_width = image.shape[:2]
        scale: float = detection.scale or 1.0
        box_width: int = int((detection.template_width or DEFAULT_DEBUG_WIDTH) * scale)
        box_height: int = int(
            (detection.template_height or DEFAULT_DEBUG_HEIGHT) * scale
        )
        half_w: int = box_width // 2
        half_h: int = box_height // 2

        x1: int = max(int(detection.x - half_w), 0)
        y1: int = max(int(detection.y - half_h), 0)
        x2: int = min(int(detection.x + half_w), img_width - 1)
        y2: int = min(int(detection.y + half_h), img_height - 1)

        color: tuple[int, int, int] = (0, 255, 0)
        cv2.rectangle(image, (x1, y1), (x2, y2), color, 2)
        text: str = (
            f"{label} | {detection.button_type.value} | "
            f"conf={detection.confidence:.2f} | matches={detection.num_matches}"
        )
        text_pos: tuple[int, int] = (x1, max(15, y1 - 10))
        cv2.putText(
            image,
            text,
            text_pos,
            cv2.FONT_HERSHEY_SIMPLEX,
            0.45,
            color,
            1,
            cv2.LINE_AA,
        )
