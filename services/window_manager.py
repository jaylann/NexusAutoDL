"""
Window management for browser and Vortex positioning.
"""

from __future__ import annotations

import subprocess
import time
from typing import NamedTuple

from models import BoundingBox, BrowserType, Monitor
from services.geometry import MonitorFrame, VirtualDesktop
from utils.dpi import ensure_dpi_awareness
from utils.logger import get_logger
from utils.platform import IS_WINDOWS, user32, win32api, win32con, win32gui

logger = get_logger(__name__)

# How long a freshly launched browser may take to show its window.
BROWSER_WINDOW_TIMEOUT = 10.0

# Vortex redraws itself for the scaling of the monitor it was moved to. A
# button found before that is no longer there when the click arrives.
WINDOW_SETTLE_SECONDS = 2.0

# Every page of the site ends its title like this, before the browser's name.
NEXUS_PAGE_TITLE = "Nexus - Mods and Community"
# Window classes of the browsers: Chrome, Edge and other Chromium ones, Firefox.
BROWSER_WINDOW_CLASSES = ("Chrome_WidgetWin_1", "MozillaWindowClass")
CLOSE_TIMEOUT_MS = 2000
# From WinUser.h; pywin32's win32con lacks both. Browsers close their front tab
# on this command, the one a keyboard's "Close" key sends.
WM_APPCOMMAND = 0x0319
APPCOMMAND_CLOSE = 31


class BrowserTab(NamedTuple):
    """A browser window and the title it had, which is its front tab's."""

    handle: int
    title: str


class WindowManager:
    """Manages window positioning and browser launching."""

    def __init__(self, desktop: VirtualDesktop) -> None:
        """
        Initialize window manager.

        Args:
            desktop: Monitor layout in physical virtual-desktop pixels
        """
        if not IS_WINDOWS:
            raise RuntimeError("WindowManager is only available on Windows hosts")

        self.desktop = desktop
        logger.info("Window manager initialized")

    def _place_window(self, handle: int, frame: MonitorFrame) -> None:
        """Move a window onto a monitor and maximize it there."""
        user32.ShowWindow(handle, 1)  # SW_SHOWNORMAL
        # Size it to the monitor too, not only move it: SW_MAXIMIZE picks the
        # monitor the window overlaps most, and a window that kept a size
        # larger than the target can overlap a neighbour as much.
        win32gui.SetWindowPos(
            handle,
            None,
            frame.left,
            frame.top,
            frame.width,
            frame.height,
            win32con.SWP_NOZORDER,
        )
        user32.ShowWindow(handle, 3)  # SW_MAXIMIZE

    def _raise_window(self, handle: int) -> None:
        """Put a window above all others without giving it the keyboard focus.

        Windows refuses SetForegroundWindow from a background process, and the
        app only needs the window to be visible: making it topmost for a moment
        reorders it without asking for the focus.
        """
        for position in (win32con.HWND_TOPMOST, win32con.HWND_NOTOPMOST):
            win32gui.SetWindowPos(
                handle,
                position,
                0,
                0,
                0,
                0,
                win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_NOACTIVATE,
            )

    def raise_vortex(self) -> None:
        """Bring Vortex in front of the browser when they may share a monitor.

        With several monitors Vortex sits on its own one and stays visible.
        On a shared one the browser covers the button the app looks for next.
        """
        vortex_handle: int = user32.FindWindowW(None, "Vortex")
        if vortex_handle == 0:
            return
        try:
            self._raise_window(vortex_handle)
        # Windows refuses this for a window running as administrator. The scan
        # goes on: the user can still bring Vortex to the front.
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"Could not bring Vortex to the front: {exc}")

    def nexus_tab_at(self, x: int, y: int) -> BrowserTab | None:
        """The browser tab that shows a Nexus Mods page at a point, if one does."""
        try:
            handle: int = win32gui.GetAncestor(
                win32gui.WindowFromPoint((x, y)), win32con.GA_ROOT
            )
            window_class: str = win32gui.GetClassName(handle)
            title: str = win32gui.GetWindowText(handle)
        # The window can go away between these calls. Then its tab just stays.
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"No window to read at ({x}, {y}): {exc}")
            return None
        if window_class not in BROWSER_WINDOW_CLASSES:
            return None
        return BrowserTab(handle, title) if NEXUS_PAGE_TITLE in title else None

    def vortex_has_focus(self) -> bool:
        """Whether Vortex is the window in front."""
        vortex_handle: int = user32.FindWindowW(None, "Vortex")
        return vortex_handle != 0 and vortex_handle == win32gui.GetForegroundWindow()

    def close_tab(self, tab: BrowserTab) -> bool:
        """Close a tab if its window still shows it.

        The close command goes to that one window. Ctrl+W would go to whatever
        has the focus, which by then is Vortex or something the user opened.

        Returns:
            True if the browser took the command
        """
        try:
            if win32gui.GetWindowText(tab.handle) != tab.title:
                return False
            win32gui.SendMessageTimeout(
                tab.handle,
                WM_APPCOMMAND,
                tab.handle,
                APPCOMMAND_CLOSE << 16,
                win32con.SMTO_ABORTIFHUNG,
                CLOSE_TIMEOUT_MS,
            )
        # A browser that hangs, or closed in this moment, is no reason to stop.
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"Could not close the browser tab: {exc}")
            return False
        return True

    def launch_browser(self, browser: BrowserType) -> None:
        """
        Launch and position browser on the primary monitor.

        Args:
            browser: Browser type to launch

        Raises:
            ValueError: If browser type not supported
        """
        commands: dict[BrowserType, str] = {
            BrowserType.CHROME: r"start chrome about:blank",
            BrowserType.FIREFOX: r"start firefox",
        }

        window_names: dict[BrowserType, str] = {
            BrowserType.CHROME: "about:blank - Google Chrome",
            BrowserType.FIREFOX: "Mozilla Firefox",
        }

        if browser not in commands:
            raise ValueError(f"Browser '{browser}' not supported")

        logger.info(f"Launching {browser.value}")
        subprocess.Popen(commands[browser], shell=True)

        # Wait for the window itself: one that opens after Vortex was raised
        # would cover it again.
        window_name: str = window_names[browser]
        deadline = time.monotonic() + BROWSER_WINDOW_TIMEOUT
        time.sleep(0.4)
        h_browser: int = user32.FindWindowW(None, window_name)
        while h_browser == 0 and time.monotonic() < deadline:
            time.sleep(0.2)
            h_browser = user32.FindWindowW(None, window_name)

        if h_browser == 0:
            logger.warning(f"Could not find {browser.value} window")
            return

        if len(self.desktop.frames) > 1:
            self._place_window(h_browser, self.desktop.primary)

        logger.info(f"{browser.value} positioned successfully")

    def position_vortex(self, scanned: list[MonitorFrame] | None = None) -> None:
        """Position Vortex on the first secondary monitor that is scanned.

        Without one it stays where it is and is only brought to the front, so
        that a browser on the same monitor does not cover it.

        Args:
            scanned: Monitors the app captures; all of them when None. With
                --force-primary that is only the primary, and moving Vortex to
                a secondary would put it where the app never looks.
        """
        vortex_handle: int = user32.FindWindowW(None, "Vortex")

        if vortex_handle == 0:
            logger.warning("Vortex window not found")
            return

        logger.info("Found Vortex window")

        secondaries = self.desktop.secondaries
        targets = [f for f in secondaries if scanned is None or f in scanned]
        if targets:
            self._place_window(vortex_handle, targets[0])
            time.sleep(WINDOW_SETTLE_SECONDS)
            logger.info("Vortex positioned successfully")
        else:
            self._raise_window(vortex_handle)
            logger.info(
                "Vortex brought to the front: no secondary monitor is being scanned"
            )

    def position_window_by_title(self, title_substr: str) -> None:
        """
        Position window matching title substring on the primary monitor.

        Args:
            title_substr: Substring to match in window title

        Raises:
            RuntimeError: If no matching window found
        """
        handles: list[int] = []

        def enum_callback(hwnd: int, _) -> bool:
            if win32gui.IsWindowVisible(hwnd):
                title = win32gui.GetWindowText(hwnd)
                if title and title_substr.lower() in title.lower():
                    handles.append(hwnd)
            return True

        win32gui.EnumWindows(enum_callback, None)

        if not handles:
            raise RuntimeError(f"No visible window contains title: {title_substr!r}")

        handle: int = handles[0]
        window_title: str = win32gui.GetWindowText(handle)
        logger.info(f"Found window '{window_title}' matching '{title_substr}'")

        if len(self.desktop.frames) > 1:
            self._place_window(handle, self.desktop.primary)

        logger.info(f"Window '{window_title}' positioned")

    def get_vortex_bbox(self) -> BoundingBox | None:
        """
        Get Vortex window bounding box.

        Returns:
            BoundingBox if Vortex found, None otherwise
        """
        vortex_handle: int = user32.FindWindowW(None, "Vortex")

        if vortex_handle == 0:
            logger.warning("Vortex window not found")
            return None

        rect = win32gui.GetWindowRect(vortex_handle)
        bbox = BoundingBox(x1=rect[0], y1=rect[1], x2=rect[2], y2=rect[3])

        logger.debug(f"Vortex bbox: {bbox}")
        return bbox

    @staticmethod
    def scaled_monitors() -> list[str]:
        """Monitors whose bounds Windows reports scaled to this process.

        Compares each monitor's rect, as this process sees it, with the display
        mode the monitor is really in. The two are equal once the process is
        per-monitor DPI aware. They differ when Windows holds the process in
        another mode, which a high-DPI compatibility override on python.exe
        does and the process cannot undo.

        Returns:
            One description per affected monitor; empty when all agree
        """
        ensure_dpi_awareness()

        problems: list[str] = []
        for handle, _, rect in win32api.EnumDisplayMonitors(None, None):
            device = win32api.GetMonitorInfo(handle)["Device"]
            mode = win32api.EnumDisplaySettings(device, win32con.ENUM_CURRENT_SETTINGS)
            reported = (rect[2] - rect[0], rect[3] - rect[1])
            actual = (mode.PelsWidth, mode.PelsHeight)
            if reported != actual:
                problems.append(
                    f"{device} is {actual[0]}x{actual[1]} but reported as "
                    f"{reported[0]}x{reported[1]}"
                )
        return problems

    @staticmethod
    def get_all_monitors() -> list[Monitor]:
        """
        Get all available monitors (physical pixels; primary first).

        Returns:
            List of Monitor objects
        """
        # Must precede the EnumDisplayMonitors call: an unaware process gets
        # DPI-virtualized (logical) bounds that disagree with captured pixels.
        ensure_dpi_awareness()

        raw_monitors = win32api.EnumDisplayMonitors(None, None)
        monitors: list[Monitor] = []

        for _, _, rect in raw_monitors:
            x, y, right, bottom = rect
            monitor = Monitor(x=x, y=y, width=right - x, height=bottom - y)
            monitors.append(monitor)

        monitors.sort(key=lambda m: (m.x != 0 or m.y != 0, m.x, m.y))

        logger.info(f"Found {len(monitors)} monitors: {monitors}")
        return monitors
