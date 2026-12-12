"""
logger_setup.py - centralized logging for FileOrganizer.

The app runs headless in the system tray with no attached console, so
print() output goes nowhere. This configures a single rotating log file
that every module imports and writes to instead.
"""

import contextlib
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

from .app_paths import (
    LEGACY_LOG_FILENAME,
    LOG_FILENAME,
    legacy_app_data_dir,
    log_path,
    migrate_file,
    project_root,
)

DEFAULT_LOG_PATH = str(log_path())
LOG_PATH = DEFAULT_LOG_PATH

_logger: logging.Logger | None = None


def _migrate_existing_logs() -> None:
    """Bring a pre-rename log across before the new handler opens it."""
    if Path(LOG_PATH).exists():
        return
    sources = (
        project_root() / LOG_FILENAME,
        project_root() / LEGACY_LOG_FILENAME,
        legacy_app_data_dir() / LEGACY_LOG_FILENAME,
    )
    for suffix in ("", ".1", ".2", ".3"):
        destination = f"{LOG_PATH}{suffix}"
        if Path(destination).exists():
            continue
        for source in sources:
            if migrate_file(f"{source}{suffix}", destination):
                break


def get_logger() -> logging.Logger:
    """Returns the shared app logger, configuring it on first call.

    Guarded so repeated imports (main.py, ai_sorter.py, background_watcher.py,
    dashboard_bridge.py) don't each attach their own duplicate file handler,
    which would otherwise write every log line multiple times.
    """
    global _logger
    if _logger is not None:
        return _logger

    logger = logging.getLogger("fileorganizer")
    logger.setLevel(logging.INFO)

    if not logger.handlers:
        # Copy an existing project-root or pre-rename log into AppData the
        # first time the packaged app runs. Tests override LOG_PATH, so they
        # skip this.
        if LOG_PATH == DEFAULT_LOG_PATH:
            with contextlib.suppress(OSError):
                _migrate_existing_logs()

        Path(LOG_PATH).parent.mkdir(parents=True, exist_ok=True)
        # 2MB x 3 backups keeps this from growing unbounded on a machine
        # that stays logged in for weeks, while still holding plenty of
        # history for debugging a "why didn't this file move" report.
        handler = RotatingFileHandler(LOG_PATH, maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8")
        formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S")
        handler.setFormatter(formatter)
        logger.addHandler(handler)

    _logger = logger
    return _logger
