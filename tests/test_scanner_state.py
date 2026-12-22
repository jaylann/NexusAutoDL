"""Scanner state-machine tests with a stubbed detector (mock win32 + FakeMSS)."""

from __future__ import annotations

import pytest

from models import AppConfig, ButtonType, DetectionResult, Monitor, ScanState
from services import scanner as scanner_module
from services import window_manager as wm_module
from services.screen_capture import ScreenCapture
from tests.fake_mss import FakeMSS
from tests.test_geometry import LAYOUTS
from utils import mock_win32
from utils.platform import IS_WINDOWS

pytestmark = pytest.mark.skipif(IS_WINDOWS, reason="asserts on the mock win32 backend")


class StubDetector:
    """Programmable detector double keyed by button type."""

    def __init__(self) -> None:
        self.responses: dict[ButtonType, DetectionResult | None] = {}
        self.calls: list[ButtonType] = []

    def detect(self, img, button_type, **kwargs):
        self.calls.append(button_type)
        return self.responses.get(button_type)


def _detection(bt: ButtonType) -> DetectionResult:
    return DetectionResult(button_type=bt, x=500, y=400, confidence=0.9, num_matches=10)


@pytest.fixture()
def make_scanner(monkeypatch: pytest.MonkeyPatch):
    """Factory building a Scanner on the single-monitor mock layout."""
    layout = LAYOUTS["single"]
    monitors = [
        Monitor(x=m["left"], y=m["top"], width=m["width"], height=m["height"])
        for m in layout[1:]
    ]
    mock_win32.configure(windows={"Vortex": (100, 100, 1820, 980)})
    monkeypatch.setattr(wm_module, "IS_WINDOWS", True)
    monkeypatch.setattr(scanner_module, "DOWNLOAD_START_SECONDS", 0)
    monkeypatch.setattr(
        scanner_module,
        "ScreenCapture",
        lambda mons, force_primary=False: ScreenCapture(
            mons, force_primary, mss_factory=lambda: FakeMSS(layout)
        ),
    )

    def build(**config_kwargs):
        config = AppConfig(click_delay=0.1, retry_delay=0.1, **config_kwargs)
        scanner = scanner_module.Scanner(config, monitors)
        stub = StubDetector()
        scanner.button_detector = stub
        return scanner, stub

    yield build
    mock_win32.reset()


def test_full_vortex_web_dialog_cycle(make_scanner) -> None:
    scanner, stub = make_scanner(vortex=True)
    stub.responses[ButtonType.VORTEX] = _detection(ButtonType.VORTEX)
    stub.responses[ButtonType.WEBSITE] = _detection(ButtonType.WEBSITE)

    # iter1: vortex clicked; iter2: website clicked; iter3: dialog skipped
    # (non-legacy) -> state machine resets for the next mod.
    scanner.scan_loop(max_iterations=3)

    assert scanner.status.clicks_count == 2
    assert [d.button_type for d in scanner.status.detections] == [
        ButtonType.VORTEX,
        ButtonType.WEBSITE,
    ]
    assert scanner.status.state == ScanState.WAITING_FOR_VORTEX


def test_web_retry_falls_back_to_vortex_search(make_scanner) -> None:
    scanner, stub = make_scanner(vortex=True)
    stub.responses[ButtonType.VORTEX] = _detection(ButtonType.VORTEX)
    stub.responses[ButtonType.WEBSITE] = None

    # iter1 clicks vortex; iters 2-4 exhaust VORTEX_WEB_RETRY_LIMIT=3 web
    # attempts; iter5 resets to vortex search.
    scanner.scan_loop(max_iterations=5)

    assert scanner.status.clicks_count == 1
    assert scanner.status.web_retry_count == 0
    assert scanner.status.state == ScanState.WAITING_FOR_VORTEX


def test_a_mod_is_not_clicked_again_while_its_download_starts(
    make_scanner, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Vortex on its own monitor keeps showing the mod until the site's
    # countdown is over; it was clicked a second time in between.
    now = [100.0]
    monkeypatch.setattr(scanner_module, "DOWNLOAD_START_SECONDS", 8.0)
    monkeypatch.setattr(scanner_module.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(
        scanner_module.time, "sleep", lambda s: now.__setitem__(0, now[0] + 2.0)
    )
    scanner, stub = make_scanner(vortex=True)
    stub.responses[ButtonType.VORTEX] = _detection(ButtonType.VORTEX)
    stub.responses[ButtonType.WEBSITE] = _detection(ButtonType.WEBSITE)
    clicks: list[tuple[float, ButtonType]] = []
    monkeypatch.setattr(
        scanner,
        "_click_detection",
        lambda d, frame: clicks.append((now[0], d.button_type)) or True,
    )

    scanner.scan_loop(max_iterations=8)

    assert [b for _, b in clicks] == [
        ButtonType.VORTEX,
        ButtonType.WEBSITE,
        ButtonType.VORTEX,
        ButtonType.WEBSITE,
    ]
    assert clicks[2][0] - clicks[1][0] == 8.0


def test_vortex_is_raised_when_the_web_button_is_missing(make_scanner) -> None:
    # On one monitor the browser is still in front at that point and hides the
    # button the app goes back to look for.
    scanner, stub = make_scanner(vortex=True)
    stub.responses[ButtonType.VORTEX] = _detection(ButtonType.VORTEX)
    mock_win32.state.raised.clear()  # set-up raises it once

    scanner.scan_loop(max_iterations=4)
    assert mock_win32.state.raised == []

    scanner.scan_loop(max_iterations=5)
    assert mock_win32.state.raised == ["Vortex"]


def test_vortex_waits_when_window_missing(make_scanner) -> None:
    mock_win32.configure(windows={})  # no Vortex window at all
    scanner, stub = make_scanner(vortex=True)
    stub.responses[ButtonType.VORTEX] = _detection(ButtonType.VORTEX)

    scanner.scan_loop(max_iterations=1)

    assert scanner.status.clicks_count == 0
    assert stub.calls == []  # detector never consulted without a window bbox
    assert "Vortex window" in scanner.status.current_action


def test_legacy_popup_clicked_before_vortex(make_scanner) -> None:
    scanner, stub = make_scanner(vortex=True, legacy=True)
    stub.responses[ButtonType.UNDERSTOOD] = _detection(ButtonType.UNDERSTOOD)
    stub.responses[ButtonType.VORTEX] = _detection(ButtonType.VORTEX)

    scanner.scan_loop(max_iterations=2)

    # Popup is handled every iteration without ever claiming vortex_found:
    # the handler returns False so the vortex search restarts next sweep.
    assert scanner.status.clicks_count == 2
    assert all(
        d.button_type == ButtonType.UNDERSTOOD for d in scanner.status.detections
    )
    assert scanner.status.state == ScanState.HANDLING_POPUP


def test_wabbajack_mode_clicks_and_resets_each_iteration(make_scanner) -> None:
    scanner, stub = make_scanner(vortex=False)
    stub.responses[ButtonType.WABBAJACK] = _detection(ButtonType.WABBAJACK)

    scanner.scan_loop(max_iterations=2)

    assert scanner.status.clicks_count == 2
    assert all(d.button_type == ButtonType.WABBAJACK for d in scanner.status.detections)
    # On every sweep: the prompt for large files, then WEBSITE, then WABBAJACK.
    assert stub.calls[:3] == [
        ButtonType.STANDARD_DOWNLOAD,
        ButtonType.WEBSITE,
        ButtonType.WABBAJACK,
    ]


def test_large_file_prompt_is_answered_before_the_button_behind_it(
    make_scanner,
) -> None:
    # "Slow download" is still found, dimmed, behind the prompt. Clicking it
    # only closes the prompt, and the app would go round in circles.
    scanner, stub = make_scanner(vortex=False)
    stub.responses[ButtonType.STANDARD_DOWNLOAD] = _detection(
        ButtonType.STANDARD_DOWNLOAD
    )
    stub.responses[ButtonType.WEBSITE] = _detection(ButtonType.WEBSITE)

    scanner.scan_loop(max_iterations=1)

    assert [d.button_type for d in scanner.status.detections] == [
        ButtonType.STANDARD_DOWNLOAD
    ]
    assert stub.calls == [ButtonType.STANDARD_DOWNLOAD]


def test_vortex_mode_never_looks_for_the_large_file_prompt(make_scanner) -> None:
    # The site does not ask on links that Vortex opened.
    scanner, stub = make_scanner(vortex=True)
    stub.responses[ButtonType.VORTEX] = _detection(ButtonType.VORTEX)

    scanner.scan_loop(max_iterations=3)

    assert ButtonType.WEBSITE in stub.calls
    assert ButtonType.STANDARD_DOWNLOAD not in stub.calls


def test_website_checked_before_wabbajack(make_scanner) -> None:
    scanner, stub = make_scanner(vortex=False)
    stub.responses[ButtonType.WEBSITE] = _detection(ButtonType.WEBSITE)
    stub.responses[ButtonType.WABBAJACK] = _detection(ButtonType.WABBAJACK)

    scanner.scan_loop(max_iterations=1)

    assert scanner.status.clicks_count == 1
    assert scanner.status.detections[0].button_type == ButtonType.WEBSITE


def test_vortex_window_off_every_scanned_monitor_is_reported(make_scanner) -> None:
    # Minimised windows report a rect far outside the desktop.
    scanner, stub = make_scanner(vortex=True)
    mock_win32.configure(windows={"Vortex": (-32000, -32000, -31840, -31972)})
    stub.responses[ButtonType.VORTEX] = _detection(ButtonType.VORTEX)

    scanner.scan_loop(max_iterations=2)

    assert scanner.status.current_action == "Vortex window is not on a scanned monitor"
    assert stub.calls == []
    assert scanner.status.clicks_count == 0


def test_legacy_mode_does_not_wait_forever_for_the_click_here_link(
    make_scanner,
) -> None:
    # Today's Nexus site starts the download itself; the old "click here" link
    # never shows. With --legacy the app must give up on it and go on to the
    # next mod instead of stalling after the first one.
    scanner, stub = make_scanner(vortex=True, legacy=True)
    stub.responses[ButtonType.VORTEX] = _detection(ButtonType.VORTEX)
    stub.responses[ButtonType.WEBSITE] = _detection(ButtonType.WEBSITE)

    scanner.scan_loop(max_iterations=2 + scanner_module.CLICK_DIALOG_RETRY_LIMIT + 2)

    # Vortex, website, a bounded wait for the link, then Vortex again.
    assert stub.calls.count(ButtonType.CLICK) == scanner_module.CLICK_DIALOG_RETRY_LIMIT
    assert scanner.status.clicks_count >= 3
    assert [c for c in stub.calls if c is ButtonType.VORTEX][1:] != []


@pytest.fixture()
def minutes(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """A clock on which every wait between two scans takes one minute."""
    now = [0.0]
    monkeypatch.setattr(scanner_module.time, "monotonic", lambda: now[0] * 60)
    monkeypatch.setattr(
        scanner_module.time, "sleep", lambda _s: now.__setitem__(0, now[0] + 1)
    )
    return now


def test_the_scan_stops_after_the_idle_timeout(make_scanner, minutes, tmp_path) -> None:
    scanner, _stub = make_scanner(
        vortex=False, idle_timeout=5, debug_frame_dir=str(tmp_path)
    )

    scanner.scan_loop(max_iterations=50)

    assert minutes[0] == 5
    assert scanner.status.state == ScanState.IDLE
    assert [p.name for p in tmp_path.iterdir()] == ["frame_000006_m0_idle_timeout.png"]


def test_a_click_restarts_the_idle_timeout(make_scanner, minutes, monkeypatch) -> None:
    scanner, stub = make_scanner(vortex=False, idle_timeout=5)
    found = _detection(ButtonType.WEBSITE)
    # The button is there once, three minutes in.
    monkeypatch.setattr(
        stub,
        "detect",
        lambda img, kind, **kw: (
            found if minutes[0] == 3 and kind is ButtonType.WEBSITE else None
        ),
    )

    scanner.scan_loop(max_iterations=50)

    assert scanner.status.clicks_count == 1
    # Pressing the button waits twice, two minutes on this clock, and the
    # timeout counts from the moment the click is done.
    assert minutes[0] == 3 + 2 + 5
    assert scanner.status.state == ScanState.IDLE


def test_idle_timeout_zero_never_stops(make_scanner, minutes) -> None:
    scanner, _stub = make_scanner(vortex=False, idle_timeout=0)

    scanner.scan_loop(max_iterations=200)

    assert minutes[0] == 200


PAGE = "Some Mod at Skyrim Special Edition Nexus - Mods and Community - Google Chrome"
CLOSE_TAB = ("message", PAGE, wm_module.WM_APPCOMMAND, wm_module.APPCOMMAND_CLOSE << 16)


@pytest.fixture()
def seconds(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """A clock that only moves between two scans, by two seconds."""
    now = [100.0]
    monkeypatch.setattr(scanner_module.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(
        scanner_module.time,
        "sleep",
        lambda s: now.__setitem__(0, now[0] + (2.0 if s == 0.1 else 0.0)),
    )
    monkeypatch.setattr(scanner_module, "DOWNLOAD_START_SECONDS", 8.0)
    return now


def _browser_over_vortex(cls: str = "Chrome_WidgetWin_1", title: str = PAGE) -> None:
    mock_win32.configure(
        windows={"Vortex": (100, 100, 1820, 980), title: (100, 100, 1820, 980)}
    )
    mock_win32.state.classes[title] = cls
    mock_win32.state.foreground = title


def _messages() -> list[tuple]:
    return [e for e in mock_win32.state.events if e[0] == "message"]


def _click_page(scanner, stub, monkeypatch) -> None:
    """One mod: Vortex, then the website. Clicks take no time on this clock."""
    monkeypatch.setattr(scanner.click_controller, "click", lambda x, y: True)
    stub.responses[ButtonType.VORTEX] = _detection(ButtonType.VORTEX)
    stub.responses[ButtonType.WEBSITE] = _detection(ButtonType.WEBSITE)
    scanner.scan_loop(max_iterations=2)
    stub.responses.clear()


def test_the_tab_is_closed_once_vortex_has_the_download(
    make_scanner, seconds, monkeypatch
) -> None:
    scanner, stub = make_scanner(vortex=True)
    _browser_over_vortex()
    _click_page(scanner, stub, monkeypatch)
    clicked_at = seconds[0] - 2

    # Still counting down, and the browser is in front.
    scanner._close_finished_tab()
    seconds[0] = clicked_at + 6
    scanner._close_finished_tab()
    assert _messages() == []

    mock_win32.state.foreground = "Vortex"
    scanner._close_finished_tab()
    scanner._close_finished_tab()
    assert _messages() == [CLOSE_TAB]


def test_vortex_in_front_during_the_countdown_does_not_close_the_tab(
    make_scanner, seconds, monkeypatch
) -> None:
    # The user looked at Vortex: the site has not handed over the link yet.
    scanner, stub = make_scanner(vortex=True)
    _browser_over_vortex()
    _click_page(scanner, stub, monkeypatch)
    mock_win32.state.foreground = "Vortex"

    seconds[0] += 1
    scanner._close_finished_tab()

    assert _messages() == []


def test_a_tab_the_user_switched_away_from_stays_open(
    make_scanner, seconds, monkeypatch
) -> None:
    scanner, stub = make_scanner(vortex=True)
    _browser_over_vortex()
    _click_page(scanner, stub, monkeypatch)
    windows = mock_win32.state.windows
    mock_win32.state.windows = {
        ("Online banking - Google Chrome" if title == PAGE else title): rect
        for title, rect in windows.items()
    }
    mock_win32.state.foreground = "Vortex"
    seconds[0] += 6

    scanner._close_finished_tab()

    assert _messages() == []
    assert scanner._open_tab is None


@pytest.mark.parametrize(
    ("config", "cls", "title"),
    [
        ({"vortex": True, "keep_tabs": True}, "Chrome_WidgetWin_1", PAGE),
        ({"vortex": False}, "Chrome_WidgetWin_1", PAGE),
        # Not a browser, and a browser that shows something else.
        ({"vortex": True}, "Notepad", PAGE),
        ({"vortex": True}, "MozillaWindowClass", "Inbox - Mozilla Firefox"),
    ],
)
def test_no_tab_is_remembered(make_scanner, monkeypatch, config, cls, title) -> None:
    scanner, stub = make_scanner(**config)
    _browser_over_vortex(cls, title)
    _click_page(scanner, stub, monkeypatch)

    assert scanner.status.clicks_count >= 1
    assert scanner._open_tab is None


def test_the_next_click_in_vortex_forgets_the_tab(
    make_scanner, seconds, monkeypatch
) -> None:
    # Vortex never came to the front by itself. After the app clicks in it, it
    # is in front anyway, which must not count as the sign.
    scanner, stub = make_scanner(vortex=True)
    _browser_over_vortex()
    _click_page(scanner, stub, monkeypatch)
    assert scanner._open_tab is not None
    stub.responses[ButtonType.VORTEX] = _detection(ButtonType.VORTEX)

    seconds[0] += 10
    scanner.scan_loop(max_iterations=1)

    assert scanner._open_tab is None
    assert _messages() == []
