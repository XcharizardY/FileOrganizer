"""Filesystem locations for FileOrganizer.

Bundled assets stay with the application, while user data (config, move
history, and logs) lives in %APPDATA%\\FileOrganizer. Overwrite backups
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

APP_NAME = "FileOrganizer"
# Migration-only identifiers for data written by pre-rename builds. They are
# never used for new files, folders, assets, logs, or registry entries.
LEGACY_APP_NAME = "FileOrganizerStealth"
LOG_FILENAME = "fileorganizer.log"
CRASH_LOG_FILENAME = "fileorganizer_crash.log"
LEGACY_LOG_FILENAME = "stealth_organizer.log"
LEGACY_CRASH_LOG_FILENAME = "stealth_organizer_crash.log"
LEGACY_DATA_FILES = ("config.json", "history.db", "history.db-wal", "history.db-shm")
RENAME_MARKER = ".renamed-from-fileorganizerstealth"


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
    return _data_dir(APP_NAME)


def _data_dir(name: str) -> Path:
    base = os.environ.get("APPDATA") or os.environ.get("LOCALAPPDATA")
    if not base:
        base = str(Path.home() / "AppData" / "Roaming")
    return Path(base) / name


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


def legacy_app_data_dir() -> Path:
    """Return the roaming data directory used before the rename."""
    return _data_dir(LEGACY_APP_NAME)


def legacy_local_app_data_dir() -> Path:
    """Return the local data directory used before the rename."""
    base = os.environ.get("LOCALAPPDATA")
    if not base:
        return legacy_app_data_dir()
    return Path(base) / LEGACY_APP_NAME


def backups_dir() -> Path:
    """Return the directory that holds overwrite backups."""
    return local_app_data_dir() / "backups"


def legacy_backups_dirs() -> tuple[Path, ...]:
    """Return the backup directories used by earlier versions.

    Recent versions stored backups under LocalAppData; older ones used the
    roaming data directory. Both stay readable so undo keeps working after
    the rename.
    """
    candidates = (
        legacy_local_app_data_dir() / "backups",
        legacy_app_data_dir() / "backups",
    )
    return tuple(dict.fromkeys(candidates))


def config_path() -> Path:
    return app_data_dir() / "config.json"


def history_path() -> Path:
    return app_data_dir() / "history.db"


def log_path() -> Path:
    return app_data_dir() / LOG_FILENAME


def crash_log_path() -> Path:
    """Separate stream for faulthandler so log rotation is never blocked.

    A long-lived append handle on the rotating log prevents Windows from
    renaming it during rotation. Crash output therefore goes to its own file,
    which is rotated once at startup.
    """
    return app_data_dir() / CRASH_LOG_FILENAME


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


def migrate_renamed_data() -> list[str]:
    """Copy data from the pre-rename app folder into the new one.

    The old folder is left untouched so a user can recover anything the new
    version does not copy. Backups are not copied because overwrite backups can
    be large and existing history rows already point at their absolute paths.
    """
    data_dir = app_data_dir()
    marker = data_dir / RENAME_MARKER
    if marker.exists():
        return []

    old_dir = legacy_app_data_dir()
    if old_dir == data_dir or not old_dir.is_dir():
        return []

    migrated: list[str] = []
    for name in ("config.json",):
        if migrate_file(old_dir / name, data_dir / name):
            migrated.append(name)

    copied_history = migrate_file(old_dir / "history.db", data_dir / "history.db")
    if copied_history:
        migrated.append("history.db")
        for name in ("history.db-wal", "history.db-shm"):
            if migrate_file(old_dir / name, data_dir / name):
                migrated.append(name)

    # Carry the project-root migration marker so an old repository config is
    # not copied back into the new folder after the rename.
    migrate_file(
        old_dir / ".legacy-migration-complete",
        data_dir / ".legacy-migration-complete",
    )

    # Crash logs are not held open before main() runs, so they can be copied
    # here. The regular log is handled by logger_setup before it opens a
    # handler on the new path.
    for suffix in ("", ".1", ".2"):
        if migrate_file(
            old_dir / f"{LEGACY_CRASH_LOG_FILENAME}{suffix}",
            data_dir / f"{CRASH_LOG_FILENAME}{suffix}",
        ):
            migrated.append(f"{CRASH_LOG_FILENAME}{suffix}")

    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        marker.touch()
    except OSError:
        pass

    return migrated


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
