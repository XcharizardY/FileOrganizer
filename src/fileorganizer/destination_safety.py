"""Validation for watch folders and routing destinations.

The organizer is allowed to create folders, but it should never be pointed at
a drive root, a Windows-managed directory, a device path, or an admin share.
Keeping this check in one place means the settings UI and the background
watcher enforce the same rules, and the expanded absolute path saved by the
UI is exactly the one the sorter uses.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from .app_paths import (
    app_data_dir,
    legacy_app_data_dir,
    legacy_local_app_data_dir,
    local_app_data_dir,
)

_PROGRAM_FILES_ENV = ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432")


def expand_path(path: str) -> str:
    return os.path.expandvars(os.path.expanduser(str(path).strip()))


def normalize_path(path: str) -> str:
    """Expand ~/%VAR% and return an absolute, normalized path."""
    expanded = expand_path(path)
    return os.path.normpath(os.path.abspath(expanded))


def _resolved(path: str) -> str:
    try:
        return str(Path(path).resolve(strict=False))
    except OSError:
        return os.path.abspath(path)


def _normalized(path: str) -> str:
    return os.path.normcase(os.path.normpath(path)).rstrip("\\/") or os.sep


def _same_path(first: str, second: str) -> bool:
    return _normalized(first) == _normalized(second)


def _is_inside(path: str, root: str) -> bool:
    path_value = _normalized(path)
    root_value = _normalized(root)
    if not root_value:
        return False
    return path_value == root_value or path_value.startswith(root_value + os.sep)


def _protected_roots() -> list[tuple[str, str]]:
    roots: list[tuple[str, str]] = []

    windows = os.environ.get("WINDIR") or os.environ.get("SYSTEMROOT")
    if windows:
        roots.append(("Windows", windows))

    for name in _PROGRAM_FILES_ENV:
        value = os.environ.get(name)
        if value:
            roots.append(("Program Files", value))

    program_data = os.environ.get("PROGRAMDATA")
    if program_data:
        roots.append(("ProgramData", program_data))

    data_dirs = {
        str(app_data_dir()): "FileOrganizer data",
        str(local_app_data_dir()): "FileOrganizer local data",
        str(legacy_app_data_dir()): "FileOrganizer legacy data",
        str(legacy_local_app_data_dir()): "FileOrganizer legacy local data",
    }
    roots.extend((label, path) for path, label in data_dirs.items())

    if getattr(sys, "frozen", False):
        roots.append(("FileOrganizer install", str(Path(sys.executable).parent)))

    return roots


def _is_device_or_admin_share(raw: str) -> bool:
    lowered = raw.lower()
    if lowered.startswith(("\\\\?\\", "\\\\.\\")):
        return True
    if lowered.startswith("\\\\"):
        parts = [part for part in lowered[2:].split("\\") if part]
        # \\server\C$ is an administrative share.
        if len(parts) >= 2 and parts[1].endswith("$"):
            return True
    return False


def _validate_location(raw_path: str, label: str) -> str | None:
    if not isinstance(raw_path, str) or not raw_path.strip():
        return f"{label} cannot be empty."

    raw = raw_path.strip()
    if _is_device_or_admin_share(raw):
        return f"{label} cannot be a device path or an administrative share."

    expanded = expand_path(raw)
    if not os.path.isabs(expanded):
        return f"{label} must be an absolute folder path."

    resolved = _resolved(expanded)
    drive, tail = os.path.splitdrive(resolved)
    if drive and not tail.strip("\\/"):
        return f"{label} cannot be a drive root."

    for root_label, root in _protected_roots():
        if _is_inside(resolved, root):
            return f"{label} cannot be inside {root_label}."

    users_root = Path.home().parent
    if _same_path(resolved, str(users_root)):
        return f"{label} cannot be the shared Users folder."
    if _same_path(resolved, str(Path.home())):
        return f"{label} cannot be your user-profile root."

    candidate = Path(resolved)
    if candidate.exists() and not candidate.is_dir():
        return f"{label} is a file, not a folder."

    return None


def validate_destination(path: str) -> str | None:
    """Return a user-facing error, or None when the destination is safe."""
    return _validate_location(path, "Destination")


def _validate_watch_folder(
    path: str,
    routing_map: dict[str, str] | None = None,
    other_watch_folders: list[str] | None = None,
    *,
    require_exists: bool = True,
) -> str | None:
    error = _validate_location(path, "Watch folder")
    if error:
        return error

    resolved = _resolved(expand_path(path))
    if require_exists and not Path(resolved).is_dir():
        return "Watch folder no longer exists."

    for category, destination in (routing_map or {}).items():
        if not destination:
            continue
        destination_resolved = _resolved(expand_path(destination))
        if _same_path(resolved, destination_resolved):
            return (
                f"Watch folder cannot be the same as the {category} "
                "destination; files would be moved onto themselves."
            )
        if _is_inside(resolved, destination_resolved):
            return (
                f"Watch folder cannot be inside the {category} destination "
                "folder."
            )

    for other in other_watch_folders or []:
        if not other:
            continue
        other_resolved = _resolved(expand_path(other))
        if _same_path(resolved, other_resolved):
            continue
        if _is_inside(resolved, other_resolved) or _is_inside(other_resolved, resolved):
            return "Watch folders cannot overlap each other."

    return None


def validate_watch_folder(
    path: str,
    routing_map: dict[str, str] | None = None,
    other_watch_folders: list[str] | None = None,
) -> str | None:
    """Return a user-facing error, or None when a watch folder is safe."""
    return _validate_watch_folder(
        path, routing_map, other_watch_folders, require_exists=True
    )


def filter_watch_folders(
    watch_folders: list[str],
    routing_map: dict[str, str] | None = None,
) -> tuple[list[str], list[str]]:
    """Return only safe, non-overlapping watch folders plus descriptions of rejects.

    Missing folders are kept so a disconnected drive is surfaced as
    unavailable rather than silently dropped from the watch list.
    """
    safe: list[str] = []
    problems: list[str] = []
    for raw_folder in watch_folders:
        if not isinstance(raw_folder, str) or not raw_folder.strip():
            continue
        normalized = normalize_path(raw_folder)
        if any(_same_path(normalized, existing) for existing in safe):
            continue
        error = _validate_watch_folder(
            normalized,
            routing_map,
            safe,
            require_exists=False,
        )
        if error:
            problems.append(f"{raw_folder}: {error}")
        else:
            safe.append(normalized)
    return safe, problems


def filter_routing_map(
    routing_map: dict[str, str],
) -> tuple[dict[str, str], list[str]]:
    """Return only safe routes plus human-readable descriptions of rejects.

    Paths are normalized here so the watcher uses the same expanded absolute
    path the settings dialog validated.
    """
    safe: dict[str, str] = {}
    problems: list[str] = []
    for category, path in routing_map.items():
        error = validate_destination(path)
        if error:
            problems.append(f"{category} ({path}): {error}")
        else:
            safe[category] = normalize_path(path)
    return safe, problems
