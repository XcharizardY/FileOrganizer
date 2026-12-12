"""Runtime paths and identifiers shared by the UI and app lifecycle."""

from __future__ import annotations

import os

from . import startup_manager
from .app_paths import (
    config_path,
    crash_log_path,
    history_path,
    project_root,
    resource_path,
)

PROJECT_ROOT = str(project_root())
CONFIG_PATH = str(config_path())
HISTORY_PATH = str(history_path())
CRASH_LOG_PATH = str(crash_log_path())
ICON_PATH = resource_path("assets/FileOrganizer.png")
TRAY_ICON_PATH = resource_path("assets/tray_icon.png")
MAIN_PY_PATH = os.path.join(PROJECT_ROOT, "src", "main.py")
STARTUP_TARGET = startup_manager.launch_target(MAIN_PY_PATH)
MUTEX_NAME = "FileOrganizerSingleInstance"
# Held only during upgrades so a pre-rename build cannot run at the same time.
LEGACY_MUTEX_NAME = "FileOrganizerStealthSingleInstance"
