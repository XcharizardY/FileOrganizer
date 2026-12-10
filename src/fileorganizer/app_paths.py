"""Filesystem locations for FileOrganizerStealth.

Bundled assets stay with the application, while user data (config, move
history, and logs) lives in %APPDATA%\\FileOrganizerStealth. Overwrite backups
can contain large media files, so they live under %LOCALAPPDATA% instead of
roaming with the user profile. Keeping user data out of the install directory
means the app works when installed under Program Files, survives project-folder
moves, and can be upgraded without overwriting settings.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

APP_NAME = "FileOrganizerStealth"
LEGACY_DATA_FILES = ("config.json", "history.db", "history.db-wal", "history.db-shm")


def project_root() -> Path:
    """Return the repository/install root that contains assets and src."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def bundle_root() -> Path:
    """Return the directory that holds assets, including in a frozen build."""
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    return project_root()


def app_data_dir() -> Path:
    base = os.environ.get("APPDATA") or os.environ.get("LOCALAPPDATA")
    if not base:
        base = str(Path.home() / "AppData" / "Roaming")
    return Path(base) / APP_NAME


def ensure_app_data_dir() -> Path:
    path = app_data_dir()
    path.mkdir(parents=True, exist_ok=True)
    return path


def local_app_data_dir() -> Path:
    """Return the local (non-roaming) data directory used for large files."""
    base = os.environ.get("LOCALAPPDATA")
    if not base:
        return app_data_dir()
    return Path(base) / APP_NAME


def backups_dir() -> Path:
    """Return the directory that holds overwrite backups."""
    return local_app_data_dir() / "backups"


def legacy_backups_dir() -> Path:
    """Return the old roaming backup directory used by earlier versions."""
    return app_data_dir() / "backups"


def config_path() -> Path:
    return app_data_dir() / "config.json"


def history_path() -> Path:
    return app_data_dir() / "history.db"


def log_path() -> Path:
    return app_data_dir() / "stealth_organizer.log"


def crash_log_path() -> Path:
    """Separate stream for faulthandler so log rotation is never blocked.

    A long-lived append handle on the rotating log prevents Windows from
    renaming it during rotation. Crash output therefore goes to its own file,
    which is rotated once at startup.
    """
    return app_data_dir() / "stealth_organizer_crash.log"


def resource_path(relative_path: str) -> str:
    return str(bundle_root() / relative_path)


def migrate_file(source: str | os.PathLike, destination: str | os.PathLike) -> bool:
    """Copy a legacy file once, without overwriting newer app data."""
    source_path = Path(source)
    destination_path = Path(destination)
    if not source_path.is_file() or destination_path.exists():
        return False

    destination_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source_path, destination_path)
    return True


def migrate_legacy_data(legacy_root: str | os.PathLike | None = None) -> list[str]:
    """Copy project-root config/history files into the app data directory once.

    Returns the names of the files that were migrated. The originals are
    left untouched so a user can inspect or remove them manually. A marker in
    the app data directory prevents a later source run from silently
    restoring an old repository copy after the user deletes their AppData
    config.
    """
    root = Path(legacy_root) if legacy_root is not None else project_root()
    data_dir = app_data_dir()
    marker = data_dir / ".legacy-migration-complete"
    if marker.exists():
        return []

    migrated: list[str] = []

    for name in ("config.json", "history.db"):
        if migrate_file(root / name, data_dir / name):
            migrated.append(name)

    if "history.db" in migrated:
        for name in ("history.db-wal", "history.db-shm"):
            if migrate_file(root / name, data_dir / name):
                migrated.append(name)

    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        marker.touch()
    except OSError:
        pass

    return migrated
