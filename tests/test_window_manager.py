"""WindowManager tests against the deterministic win32 mocks."""

from __future__ import annotations

import pytest

from models import BrowserType, Monitor
from services import window_manager as wm_module
from services.geometry import VirtualDesktop
from services.window_manager import WindowManager
from tests.test_geometry import LAYOUTS
from utils import mock_win32
from utils.platform import IS_WINDOWS

pytestmark = pytest.mark.skipif(IS_WINDOWS, reason="asserts on the mock win32 backend")


@pytest.fixture(autouse=True)
def _windows_mode(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(wm_module, "IS_WINDOWS", True)
    monkeypatch.setattr(wm_module, "WINDOW_SETTLE_SECONDS", 0)
    mock_win32.reset()
    yield
    mock_win32.reset()


def _manager(layout: str) -> WindowManager:
    return WindowManager(VirtualDesktop.from_mss_monitors(LAYOUTS[layout]))


def test_position_vortex_moves_to_first_secondary() -> None:
    manager = _manager("left_of_primary")
    manager.position_vortex()
    # Secondary is the monitor left of primary; window covers it fully.
    assert mock_win32.state.windows["Vortex"] == (-1920, 0, 0, 1080)


def test_vortex_may_settle_after_it_was_moved(monkeypatch: pytest.MonkeyPatch) -> None:
    # On issue #23's monitors (150 % and 100 %) the first click went to where
    # the button was before Vortex redrew itself for the other scaling.
    waits: list[tuple[float, tuple[int, int, int, int]]] = []
    monkeypatch.setattr(wm_module, "WINDOW_SETTLE_SECONDS", 2.0)
    monkeypatch.setattr(
        wm_module.time,
        "sleep",
        lambda s: waits.append((s, mock_win32.state.windows["Vortex"])),
    )
    _manager("left_of_primary").position_vortex()
    assert waits == [(2.0, (-1920, 0, 0, 1080))]


def test_position_vortex_single_monitor_leaves_window_alone() -> None:
    before = dict(mock_win32.state.windows)
    manager = _manager("single")
    manager.position_vortex()
    assert mock_win32.state.windows == before


def test_vortex_ends_up_in_front_of_the_browser_on_one_monitor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # --vortex --browser on one monitor: the blank browser window opened over
    # Vortex and the app searched it for Vortex's button forever. The window
    # also takes a moment to exist, and must not open after Vortex was raised.
    now = [0.0]

    def sleep(seconds: float) -> None:
        now[0] += seconds
        if now[0] >= 3.0 and "about:blank - Google Chrome" not in windows:
            windows["about:blank - Google Chrome"] = (0, 0, 1920, 1080)
            mock_win32.state.raised.append("about:blank - Google Chrome")

    mock_win32.configure(windows={"Vortex": (0, 0, 1920, 1080)})
    windows = mock_win32.state.windows
    monkeypatch.setattr(wm_module.subprocess, "Popen", lambda *a, **k: None)
    monkeypatch.setattr(wm_module.time, "sleep", sleep)
    monkeypatch.setattr(wm_module.time, "monotonic", lambda: now[0])

    manager = _manager("single")
    manager.launch_browser(BrowserType.CHROME)
    manager.position_vortex()

    assert mock_win32.state.raised == ["about:blank - Google Chrome", "Vortex"]
    assert windows["Vortex"] == (0, 0, 1920, 1080)


def test_raise_vortex_survives_a_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    # Vortex running as administrator: Windows denies the call. It happens in
    # the scan loop, where an exception would end the run.
    def refuse(*args: object) -> None:
        raise OSError("Access is denied.")

    monkeypatch.setattr(wm_module.win32gui, "SetWindowPos", refuse)
    _manager("single").raise_vortex()


def test_position_vortex_missing_window_is_noop() -> None:
    mock_win32.configure(windows={})
    manager = _manager("left_of_primary")
    manager.position_vortex()  # must not raise
    assert mock_win32.state.windows == {}


def test_position_window_by_title_moves_to_primary() -> None:
    manager = _manager("left_of_primary")
    manager.position_window_by_title("chro")  # case-insensitive substring
    assert mock_win32.state.windows["Chrome"] == (0, 0, 1920, 1080)


def test_position_window_by_title_raises_without_match() -> None:
    manager = _manager("left_of_primary")
    with pytest.raises(RuntimeError, match="No visible window"):
        manager.position_window_by_title("does-not-exist")


def test_get_vortex_bbox_reflects_mock_state() -> None:
    mock_win32.configure(windows={"Vortex": (-1800, 50, -200, 900)})
    manager = _manager("left_of_primary")
    bbox = manager.get_vortex_bbox()
    assert bbox is not None
    assert (bbox.x1, bbox.y1, bbox.x2, bbox.y2) == (-1800, 50, -200, 900)


def test_get_all_monitors_sorts_primary_first() -> None:
    # win32 enumerates the secondary FIRST; primary must still lead.
    mock_win32.configure(monitors=[(-1920, 0, 0, 1080), (0, 0, 1920, 1080)])
    monitors = WindowManager.get_all_monitors()
    assert monitors[0] == Monitor(x=0, y=0, width=1920, height=1080)
    assert monitors[1] == Monitor(x=-1920, y=0, width=1920, height=1080)


def test_raises_off_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(wm_module, "IS_WINDOWS", False)
    with pytest.raises(RuntimeError, match="only available on Windows"):
        WindowManager(VirtualDesktop.from_mss_monitors(LAYOUTS["single"]))


def test_position_vortex_stays_put_when_only_the_primary_is_scanned() -> None:
    # --force-primary: moving Vortex to a secondary would hide it from the app.
    before = dict(mock_win32.state.windows)
    manager = _manager("left_of_primary")
    manager.position_vortex(scanned=[manager.desktop.primary])
    assert mock_win32.state.windows == before


def test_scaled_monitors_is_empty_when_bounds_are_physical() -> None:
    assert WindowManager.scaled_monitors() == []


def test_scaled_monitors_names_a_monitor_windows_reports_scaled() -> None:
    # Issue #23's primary: 1920x1080 at 150 %, seen by an unaware process.
    mock_win32.configure(
        monitors=[(0, 0, 1280, 720), (1920, 0, 3286, 768)],
        display_modes={0: (1920, 1080)},
    )
    assert WindowManager.scaled_monitors() == [
        "\\\\.\\DISPLAY1 is 1920x1080 but reported as 1280x720"
    ]
