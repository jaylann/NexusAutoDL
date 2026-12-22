"""
Main scanning orchestrator with state machine.
"""

from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path
from typing import Callable

from models import (
    AppConfig,
    BoundingBox,
    ButtonType,
    DetectionResult,
    Monitor,
    ScanState,
    ScanStatus,
)
from services.button_detector import ButtonDetector
from services.click_controller import ClickController
from services.debug_recorder import DebugRecorder
from services.geometry import MonitorFrame, compute_search_bbox
from services.screen_capture import CapturedFrame, ScreenCapture
from services.window_manager import BrowserTab, WindowManager
from utils.logger import get_logger

logger = get_logger(__name__)

VORTEX_WEB_RETRY_LIMIT = 3  # Attempts before falling back to Vortex search
# Scans to wait for the old site's "click here" link (--legacy) before moving
# on. Today's site starts the download itself and never shows it.
CLICK_DIALOG_RETRY_LIMIT = 5
# After "Slow download" the site counts down five seconds, then hands the file
# to Vortex, which only then asks for the next mod. Until that point Vortex
# still shows the mod just clicked; on its own monitor it is visible all the
# time and every mod was clicked, and opened in the browser, twice.
DOWNLOAD_START_SECONDS = 8.0
# The countdown itself. Vortex coming to the front earlier than that is the
# user's doing and does not mean that it has the download.
COUNTDOWN_SECONDS = 5.0


class Scanner:
    """Orchestrates the scanning and clicking process."""

    def __init__(
        self,
        config: AppConfig,
        monitors: list[Monitor],
        status_callback: Callable[[ScanStatus], None] | None = None,
    ) -> None:
        """
        Initialize scanner.

        Args:
            config: Application configuration
            monitors: List of monitors
            status_callback: Optional callback for status updates
        """
        self.config = config
        self.monitors = monitors
        self.status_callback = status_callback

        # Initialize components
        self.screen_capture = ScreenCapture(monitors, config.force_primary)
        self.button_detector = ButtonDetector()
        self.window_manager = WindowManager(self.screen_capture.desktop)
        self.click_controller = ClickController(self.screen_capture.desktop)
        debug_path = (
            Path(self.config.debug_frame_dir) if self.config.debug_frame_dir else None
        )
        self.debug_recorder = DebugRecorder(debug_path)

        # Initialize status
        self.status = ScanStatus(current_action="Initialized")
        self._warned_vortex_unscanned = False
        # The idle timeout counts from here: scan start, then every click.
        self._active_since = time.monotonic()
        self._last_click: datetime | None = None
        # The mod page last clicked and when, until its tab is closed.
        self._open_tab: tuple[BrowserTab, float] | None = None

        # Setup windows if needed
        self._setup_windows()

        logger.info("Scanner initialized")

    def _setup_windows(self) -> None:
        """Setup browser and Vortex windows."""
        try:
            if self.config.browser:
                self.window_manager.launch_browser(self.config.browser)
                self.status.current_action = f"Launched {self.config.browser.value}"
                self._update_status()

            if self.config.vortex:
                self.window_manager.position_vortex(self.screen_capture.targets)
                self.status.current_action = "Positioned Vortex"
                self._update_status()

            if self.config.window_title:
                self.window_manager.position_window_by_title(self.config.window_title)
                self.status.current_action = (
                    f"Positioned window: {self.config.window_title}"
                )
                self._update_status()
        # Any setup failure is reported in the status; scanning still starts.
        except Exception as e:  # noqa: BLE001
            error_msg = f"Window setup error: {e}"
            logger.error(error_msg)
            self.status.errors.append(error_msg)
            self._update_status()

    def _update_status(self) -> None:
        """Update status and trigger callback."""
        if self.status_callback:
            self.status_callback(self.status)

    def _click_detection(self, detection: DetectionResult, frame: MonitorFrame) -> bool:
        """
        Click on a detection result.

        Args:
            detection: Detection to click
            frame: Monitor frame the detection was found in

        Returns:
            True if the click was performed
        """
        virtual_x, virtual_y = frame.to_virtual(detection.x, detection.y)

        if not self.click_controller.click(virtual_x, virtual_y):
            return False

        self._active_since = time.monotonic()
        self._last_click = datetime.now().astimezone()
        self.status.clicks_count += 1
        self.status.detections.append(detection)
        self._update_status()
        return True

    def _handle_vortex_state(
        self,
        frames: list[CapturedFrame],
        iteration: int,
    ) -> bool:
        """
        Handle Vortex button detection state.

        Args:
            frames: This iteration's captures, one per scanned monitor

        Returns:
            True if Vortex button found and clicked
        """
        # Looked up once per iteration (virtual-desktop coords), not per frame.
        vortex_rect = self.window_manager.get_vortex_bbox()
        if not vortex_rect:
            self.status.current_action = "Waiting for Vortex window..."
            self._update_status()
            return False

        hosting = [
            (captured, bbox)
            for captured in frames
            if (bbox := compute_search_bbox(vortex_rect, captured.frame)) is not None
        ]
        if not hosting:
            # Minimised, or on a monitor --force-primary leaves out: say so
            # instead of searching forever behind a stale status.
            self.status.current_action = "Vortex window is not on a scanned monitor"
            self._update_status()
            if not self._warned_vortex_unscanned:
                self._warned_vortex_unscanned = True
                logger.warning(
                    "The Vortex window is not on a monitor that is being scanned "
                    "(minimised, or on a secondary monitor with --force-primary)"
                )
            return False
        self._warned_vortex_unscanned = False

        for captured, padded_bbox in hosting:
            if self._search_vortex_frame(captured, padded_bbox, iteration):
                return True
        return False

    def _search_vortex_frame(
        self,
        captured: CapturedFrame,
        padded_bbox: BoundingBox,
        iteration: int,
    ) -> bool:
        """Look for Vortex's buttons on the frame that shows its window."""
        img = captured.image

        # Check for popup dialogs first (legacy workflow only)
        if self.config.legacy:
            popup_buttons: list[tuple[ButtonType, str]] = [
                (ButtonType.UNDERSTOOD, "Clicking 'Understood' button"),
                (ButtonType.STAGING, "Clicking 'Staging' button"),
            ]
            for button_type, action in popup_buttons:
                detection: DetectionResult | None = self.button_detector.detect(
                    img,
                    button_type,
                    min_matches=6,
                    ratio=self.config.ratio_threshold,
                )
                if detection:
                    self.status.state = ScanState.HANDLING_POPUP
                    self.status.current_action = action
                    self._update_status()
                    self.debug_recorder.record(
                        img,
                        detection,
                        iteration,
                        f"m{captured.frame.index}_popup_{button_type.value}",
                    )
                    self._click_detection(detection, captured.frame)
                    time.sleep(self.config.retry_delay)
                    return False

        # Detect Vortex download button
        vortex_detection: DetectionResult | None = self.button_detector.detect(
            img,
            ButtonType.VORTEX,
            min_matches=self.config.min_matches,
            ratio=self.config.ratio_threshold,
            bbox=padded_bbox,
        )

        if vortex_detection:
            self.status.current_action = "Clicking Vortex download button"
            self._update_status()
            self.debug_recorder.record(
                img,
                vortex_detection,
                iteration,
                f"m{captured.frame.index}_vortex_download",
            )
            return self._click_detection(vortex_detection, captured.frame)

        self.status.current_action = "Searching for Vortex button..."
        self._update_status()
        return False

    def _handle_web_state(
        self,
        captured: CapturedFrame,
        iteration: int,
    ) -> bool | None:
        """
        Handle web download button detection on one frame.

        Args:
            captured: Current frame

        Returns:
            True if a web button was clicked, None if nothing was found
            in this frame (caller decides about retries across frames)
        """
        targets: list[tuple[ButtonType, str]] = [
            (ButtonType.WEBSITE, "website download button")
        ]

        if not self.config.vortex:
            # For files over 500 MB the site asks how to download, after the
            # click on "Slow download". That button stays visible, dimmed,
            # behind the question and is still found there; clicked again, it
            # only closes the question. So look for the answer first. The other
            # one, "Resumable download", saves through a file dialog Wabbajack
            # does not see. Links Vortex opens never ask.
            targets.insert(
                0, (ButtonType.STANDARD_DOWNLOAD, '"Standard download" (large file)')
            )
            targets.append((ButtonType.WABBAJACK, "Wabbajack download button"))

        for button_type, label in targets:
            detection: DetectionResult | None = self.button_detector.detect(
                captured.image,
                button_type,
                min_matches=6,
                ratio=self.config.ratio_threshold,
            )

            if detection:
                self.status.current_action = f"Clicking {label}"
                self._update_status()
                self.debug_recorder.record(
                    captured.image,
                    detection,
                    iteration,
                    f"m{captured.frame.index}_web_{button_type.value}",
                )
                # Looked up first: the click may change what is on screen.
                tab = self._tab_to_close(detection, captured.frame)
                if self._click_detection(detection, captured.frame):
                    self.status.web_retry_count = 0
                    self._open_tab = (tab, time.monotonic()) if tab else None
                    return True

        return None

    def _tab_to_close(
        self, detection: DetectionResult, frame: MonitorFrame
    ) -> BrowserTab | None:
        """The mod page about to be clicked, if its tab is to be closed later."""
        if not self.config.vortex or self.config.keep_tabs:
            return None
        return self.window_manager.nexus_tab_at(
            *frame.to_virtual(detection.x, detection.y)
        )

    def _close_finished_tab(self) -> None:
        """Close the last mod's page once Vortex has taken over its download.

        The browser is in front after the click. When the countdown is over the
        site hands the link to Vortex, and Vortex comes to the front with it.
        """
        if self._open_tab is None:
            return
        tab, clicked_at = self._open_tab
        if (
            time.monotonic() - clicked_at < COUNTDOWN_SECONDS
            or not self.window_manager.vortex_has_focus()
        ):
            return
        self._open_tab = None
        if self.window_manager.close_tab(tab):
            logger.info("Closed the browser tab of the downloaded mod")
        else:
            logger.info("Left the mod's browser tab open: it is not in front any more")

    def _handle_web_retry(self) -> bool:
        """
        Track a failed web-button sweep across all frames.

        Returns:
            True if the state machine should reset to Vortex search
        """
        retry_limit = (
            VORTEX_WEB_RETRY_LIMIT
            if self.config.vortex
            else self.config.wabbajack_retry_limit
        )

        if self.status.web_retry_count >= retry_limit:
            if self.config.vortex:
                logger.info(
                    f"Web button not found after {retry_limit} attempts, "
                    "returning to Vortex scan"
                )
                self.status.current_action = "Rechecking Vortex (web button missing)"
                self.status.web_retry_count = 0
                self._update_status()
                return True

            logger.info("Web button not found, restarting...")
            self.status.current_action = "Restarting (button not found)"
            self.status.web_retry_count = 0
            self._update_status()
            return False

        self.status.web_retry_count += 1
        target_text = (
            "website download button"
            if self.config.vortex
            else "website or Wabbajack download button"
        )
        self.status.current_action = (
            f"Searching for {target_text}... "
            f"(attempt {self.status.web_retry_count}/{retry_limit})"
        )
        self._update_status()
        return False

    def _handle_click_dialog_state(
        self,
        captured: CapturedFrame,
        iteration: int,
    ) -> bool:
        """
        Handle click dialog detection state.

        Args:
            captured: Current frame

        Returns:
            True if dialog found and clicked
        """
        if not self.config.legacy:
            self.status.current_action = "Skipping legacy click dialog"
            self._update_status()
            return True

        click_detection: DetectionResult | None = self.button_detector.detect(
            captured.image,
            ButtonType.CLICK,
            min_matches=6,
            ratio=self.config.ratio_threshold,
        )

        if click_detection:
            self.status.current_action = "Clicking dialog button"
            self._update_status()
            self.debug_recorder.record(
                captured.image,
                click_detection,
                iteration,
                f"m{captured.frame.index}_click_dialog",
            )
            self._click_detection(click_detection, captured.frame)
            time.sleep(3)  # Wait for dialog to process
            return True

        return False

    def _idle_timeout_reached(self) -> bool:
        """Whether no click happened for the configured time (0 = no limit)."""
        limit = self.config.idle_timeout * 60
        return limit > 0 and time.monotonic() - self._active_since >= limit

    def _stop_idle(self, frames: list[CapturedFrame], iteration: int) -> None:
        """Say why the scan ends and keep a picture of what was on screen."""
        for captured in frames:
            self.debug_recorder.record_plain(
                captured.image, iteration, f"m{captured.frame.index}_idle_timeout"
            )
        last = (
            f"the last one at {self._last_click:%Y-%m-%d %H:%M:%S}"
            if self._last_click
            else "none since the start"
        )
        logger.warning(
            f"Stopping: no click for {self.config.idle_timeout:g} minutes "
            f"({self.status.clicks_count} clicks in total, {last}). Either "
            "everything is downloaded or something covers the button. "
            "--idle-timeout changes the limit, 0 switches it off."
        )
        self.status.state = ScanState.IDLE
        self.status.current_action = "Stopped: no click for too long"
        self._update_status()

    def scan_loop(self, max_iterations: int | None = None) -> None:
        """
        Main scanning loop. Returns when stopped by the user or when no click
        happened for ``config.idle_timeout`` minutes.

        Args:
            max_iterations: Optional maximum iterations (for testing)
        """
        self.status.state = (
            ScanState.WAITING_FOR_VORTEX
            if self.config.vortex
            else ScanState.WAITING_FOR_WEB
        )
        self._update_status()

        vortex_found: bool = False
        web_clicked: bool = False
        web_clicked_at: float | None = None
        click_dialog_waits: int = 0
        iteration: int = 0
        self._active_since = time.monotonic()

        try:
            while True:
                if max_iterations and iteration >= max_iterations:
                    break
                iteration += 1

                # Before anything is clicked in Vortex, which would bring it to
                # the front as well.
                self._close_finished_tab()

                # Capture every monitor; each handler checks the frames it
                # cares about, so windows may live on any monitor.
                frames = self.screen_capture.capture_frames()

                # State machine
                if not vortex_found and self.config.vortex:
                    self.status.state = ScanState.WAITING_FOR_VORTEX
                    if (
                        web_clicked_at is not None
                        and time.monotonic() - web_clicked_at < DOWNLOAD_START_SECONDS
                    ):
                        self.status.current_action = (
                            "Waiting for the download to start..."
                        )
                        self._update_status()
                    elif self._handle_vortex_state(frames, iteration):
                        vortex_found = True
                        # From here on Vortex in front says nothing about the
                        # mod before.
                        self._open_tab = None
                        self.status.state = ScanState.VORTEX_CLICKED
                        self._update_status()

                elif web_clicked and self.config.vortex:
                    self.status.state = ScanState.WEB_CLICKED
                    dialog_complete = False
                    for captured in frames:
                        if self._handle_click_dialog_state(captured, iteration):
                            dialog_complete = True
                            break
                    if not dialog_complete:
                        click_dialog_waits += 1
                        if click_dialog_waits >= CLICK_DIALOG_RETRY_LIMIT:
                            logger.info(
                                "No 'click here' link after "
                                f"{CLICK_DIALOG_RETRY_LIMIT} scans, moving on"
                            )
                            dialog_complete = True
                        else:
                            self.status.current_action = "Waiting for click dialog..."
                            self._update_status()
                    if dialog_complete:
                        click_dialog_waits = 0
                        # Reset for next mod
                        vortex_found = False
                        web_clicked = False
                        self.status.state = ScanState.WAITING_FOR_VORTEX
                        self._update_status()

                elif vortex_found or not self.config.vortex:
                    self.status.state = ScanState.WAITING_FOR_WEB
                    clicked = None
                    for captured in frames:
                        clicked = self._handle_web_state(captured, iteration)
                        if clicked:
                            break

                    if clicked:
                        web_clicked = True
                        web_clicked_at = time.monotonic()
                    else:
                        reset_to_vortex = self._handle_web_retry()
                        if reset_to_vortex and self.config.vortex:
                            # The browser is still in front; on a shared
                            # monitor it hides the button searched for next.
                            self.window_manager.raise_vortex()
                            vortex_found = False
                            web_clicked = False
                            self.status.state = ScanState.WAITING_FOR_VORTEX
                            self._update_status()

                    if web_clicked and not self.config.vortex:
                        # Non-Vortex mode: reset immediately
                        vortex_found = False
                        web_clicked = False

                if self._idle_timeout_reached():
                    self._stop_idle(frames, iteration)
                    break

                # Wait before next iteration
                time.sleep(self.config.click_delay)

        except KeyboardInterrupt:
            self.status.current_action = "Stopped by user"
            self.status.state = ScanState.IDLE
            self._update_status()
            logger.info("Scan stopped by user")
        except Exception as e:
            error_msg = f"Scanner error: {e}"
            # loguru ignores stdlib's exc_info=True; .exception logs the traceback.
            logger.exception(error_msg)
            self.status.errors.append(error_msg)
            self.status.state = ScanState.ERROR
            self._update_status()
            raise
