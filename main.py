#!/usr/bin/env python3
"""
NexusAutoDL - Automated Nexusmods downloader.
"""

from __future__ import annotations

import click

from app import run as run_app
from models import AppConfig, BrowserType
from utils.dpi import CoordinatesScaledError, ensure_dpi_awareness
from utils.logger import configure_logging, get_logger
from utils.platform import IS_WINDOWS

logger = get_logger(__name__)

# Exit code when Windows scales the process's coordinates (see utils.dpi).
EXIT_COORDINATES_SCALED = 2


@click.command()
@click.option(
    "--browser",
    type=click.Choice(["chrome", "firefox"], case_sensitive=False),
    default=None,
    help="Browser to launch and position (requires --vortex)",
)
@click.option(
    "--vortex", is_flag=True, default=False, help="Enable Vortex mod manager mode"
)
@click.option(
    "--legacy",
    is_flag=True,
    default=False,
    help="Also handle the old Vortex 'Understood' / 'Staging' / 'click here' dialogs",
)
@click.option("--verbose", is_flag=True, default=False, help="Enable verbose logging")
@click.option(
    "--force-primary",
    is_flag=True,
    default=False,
    help="Force scanning on primary monitor only",
)
@click.option(
    "--window-title",
    type=str,
    default=None,
    help='Position window by title substring (e.g., "Wabbajack")',
)
@click.option(
    "--min-matches",
    type=int,
    default=8,
    help="Minimum SIFT matches for detection (default: 8)",
)
@click.option(
    "--ratio",
    type=float,
    default=0.75,
    help="Lowe ratio test threshold (default: 0.75)",
)
@click.option(
    "--click-delay",
    type=float,
    default=2.0,
    help="Delay between scan iterations in seconds (default: 2.0)",
)
@click.option(
    "--idle-timeout",
    type=click.FloatRange(min=0),
    default=60.0,
    help="Stop after this many minutes without a click; 0 never stops (default: 60)",
)
@click.option(
    "--keep-tabs",
    is_flag=True,
    default=False,
    help="Keep the browser tabs of downloaded mods open (Vortex mode closes them)",
)
@click.option(
    "--simulate",
    is_flag=True,
    default=False,
    help="Run in simulation mode (no Windows required, generates fake data)",
)
@click.option(
    "--debug-frame-dir",
    type=click.Path(file_okay=False, dir_okay=True, writable=True, resolve_path=True),
    default=None,
    help="Directory to store annotated debug screenshots (optional)",
)
def main(
    browser: str | None,
    vortex: bool,
    legacy: bool,
    verbose: bool,
    force_primary: bool,
    window_title: str | None,
    min_matches: int,
    ratio: float,
    click_delay: float,
    idle_timeout: float,
    keep_tabs: bool,
    simulate: bool,
    debug_frame_dir: str | None,
) -> None:
    """
    NexusAutoDL - Automated Nexusmods downloader.

    Automatically detects and clicks download buttons on Nexusmods.
    Works with Vortex, Wabbajack, and other mod managers.

    Use --simulate to test without Windows or actual button detection.
    """
    # Logging first, so the awareness result below reaches the log file a user
    # attaches to a report. Setting up loguru touches no window API.
    configure_logging(verbose)
    # Must run before any other win32/mss call: DPI awareness is process-global
    # and one-shot, and everything downstream assumes physical-pixel geometry.
    ensure_dpi_awareness()

    # Validate arguments
    effective_simulation: bool = simulate or not IS_WINDOWS
    host_supports_windows_features: bool = IS_WINDOWS or simulate
    if browser and not vortex and not effective_simulation:
        raise click.UsageError("--browser requires --vortex to be enabled")
    if vortex and not host_supports_windows_features:
        logger.warning(
            "Vortex mode requested, but this platform lacks native win32 APIs. "
            "Falling back to simulator."
        )

    # Create configuration
    config = AppConfig(
        browser=BrowserType(browser.lower()) if browser else None,
        vortex=vortex,
        verbose=verbose,
        legacy=legacy,
        debug_frame_dir=debug_frame_dir,
        force_primary=force_primary,
        window_title=window_title,
        min_matches=min_matches,
        ratio_threshold=ratio,
        click_delay=click_delay,
        idle_timeout=idle_timeout,
        keep_tabs=keep_tabs,
    )

    logger.debug(f"Configuration: {config}")

    # Run scanner
    logger.info("🚀 Starting NexusAutoDL")
    try:
        run_app(config, simulate=effective_simulation)
    except CoordinatesScaledError as exc:
        logger.error(str(exc))
        raise SystemExit(EXIT_COORDINATES_SCALED) from exc


if __name__ == "__main__":
    main()
