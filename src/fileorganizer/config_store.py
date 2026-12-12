"""Versioned configuration for FileOrganizer.

The config file lives in %APPDATA%\\FileOrganizer. Keeping the schema
in one typed object makes it much harder for a malformed or older config file
to crash the watcher, and gives us a place to add future settings without
growing the parameter lists in the UI and watcher.

Paths are expanded and normalized once, when they are loaded. That guarantees
the settings dialog validates the same absolute path the sorter later uses.
"""

from __future__ import annotations

import contextlib
import datetime
import json
import os
import shutil
from dataclasses import asdict, dataclass, field
from typing import Any

from .destination_safety import normalize_path
from .file_types import CATEGORY_SET, normalize_extension
from .logger_setup import get_logger

logger = get_logger()

CONFIG_VERSION = 6
DEFAULT_IGNORE_PATTERNS = ["desktop.ini", "Thumbs.db", "~$*", ".DS_Store"]
DUPLICATE_POLICIES = ("rename", "skip", "overwrite")
DEFAULT_MIN_FILE_AGE_SECONDS = 10

_LOAD_WARNING = ""


def consume_load_warning() -> str:
    """Return and clear the most recent config-load warning (for the tray)."""
    global _LOAD_WARNING
    warning = _LOAD_WARNING
    _LOAD_WARNING = ""
    return warning


def _as_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() not in {"", "0", "false", "no", "off"}
    if value is None:
        return default
    return bool(value)


def _as_age(value: Any, default: int) -> int:
    if isinstance(value, bool):
        return default
    try:
        age = int(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return max(0, min(300, age))


def _normalized_paths(values: Any) -> list[str]:
    if not isinstance(values, list):
        return []
    cleaned = []
    for value in values:
        if isinstance(value, str) and value.strip():
            cleaned.append(normalize_path(value))
    return list(dict.fromkeys(cleaned))


@dataclass
class AppConfig:
    config_version: int = CONFIG_VERSION
    watch_folders: list[str] = field(default_factory=list)
    use_chronological: bool = True
    routing_map: dict[str, str] = field(default_factory=dict)
    extension_map: dict[str, str] = field(default_factory=dict)
    sort_by_extension: bool = False
    dashboard_db_path: str = ""
    duplicate_policy: str = "rename"
    ignore_patterns: list[str] = field(default_factory=lambda: list(DEFAULT_IGNORE_PATTERNS))
    ignore_hidden: bool = True
    skip_cloud_only: bool = True
    min_file_age_seconds: int = DEFAULT_MIN_FILE_AGE_SECONDS
    previewed_watch_folders: list[str] = field(default_factory=list)
    paused: bool = False

    @classmethod
    def from_dict(cls, data: Any) -> AppConfig:
        if not isinstance(data, dict):
            return cls()

        watch_folders = data.get("watch_folders", [])
        if not isinstance(watch_folders, list):
            watch_folders = []
        if not watch_folders and isinstance(data.get("target_folder"), str):
            watch_folders = [data["target_folder"]]
        watch_folders = _normalized_paths(watch_folders)

        routing_map = data.get("routing_map", {})
        if isinstance(routing_map, dict):
            routing_map = {
                category: normalize_path(path)
                for category, path in routing_map.items()
                if isinstance(category, str)
                and isinstance(path, str)
                and path.strip()
            }
        else:
            routing_map = {}

        extension_map = data.get("extension_map", {})
        if isinstance(extension_map, dict):
            extension_map = {
                extension: category
                for raw_extension, category in extension_map.items()
                if isinstance(raw_extension, str)
                and isinstance(category, str)
                and (extension := normalize_extension(raw_extension))
                and category in CATEGORY_SET
            }
        else:
            extension_map = {}

        dashboard_db_path = data.get("dashboard_db_path", "")
        if not isinstance(dashboard_db_path, str):
            dashboard_db_path = ""
        elif dashboard_db_path.strip():
            dashboard_db_path = normalize_path(dashboard_db_path)
        else:
            dashboard_db_path = ""

        duplicate_policy = data.get("duplicate_policy", "rename")
        if duplicate_policy not in DUPLICATE_POLICIES:
            duplicate_policy = "rename"

        ignore_patterns = data.get("ignore_patterns", DEFAULT_IGNORE_PATTERNS)
        if isinstance(ignore_patterns, list):
            ignore_patterns = list(dict.fromkeys(
                pattern.strip()
                for pattern in ignore_patterns
                if isinstance(pattern, str) and pattern.strip()
            ))
        else:
            ignore_patterns = list(DEFAULT_IGNORE_PATTERNS)

        return cls(
            config_version=CONFIG_VERSION,
            watch_folders=watch_folders,
            use_chronological=_as_bool(data.get("use_chronological"), True),
            routing_map=routing_map,
            extension_map=extension_map,
            sort_by_extension=_as_bool(data.get("sort_by_extension"), False),
            dashboard_db_path=dashboard_db_path,
            duplicate_policy=duplicate_policy,
            ignore_patterns=ignore_patterns,
            ignore_hidden=_as_bool(data.get("ignore_hidden"), True),
            skip_cloud_only=_as_bool(data.get("skip_cloud_only"), True),
            min_file_age_seconds=_as_age(
                data.get("min_file_age_seconds"),
                DEFAULT_MIN_FILE_AGE_SECONDS,
            ),
            previewed_watch_folders=_normalized_paths(
                data.get("previewed_watch_folders", [])
            ),
            paused=_as_bool(data.get("paused"), False),
        )

    def to_dict(self) -> dict:
        return asdict(self)


def _back_up_corrupt_config(path: str) -> str | None:
    """Keep a copy of an unreadable config without losing the previous one."""
    backup = f"{path}.bak"
    try:
        if not os.path.exists(backup):
            shutil.copy2(path, backup)
            logger.warning(f"Saved a copy of the unreadable config to '{backup}'")
            return backup

        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        alternate = f"{path}.corrupt-{stamp}.bak"
        shutil.copy2(path, alternate)
        logger.warning(
            f"Unreadable config found; existing backup '{backup}' was kept "
            f"and the new copy was saved to '{alternate}'"
        )
        return alternate
    except OSError as e:
        logger.error(f"Could not back up unreadable config '{path}': {e}")
        return None


def _back_up_valid_config(path: str) -> None:
    """Keep the previous valid config as ``.bak`` before writing a new one."""
    if not os.path.isfile(path):
        return
    try:
        with open(path, encoding="utf-8-sig") as handle:
            json.load(handle)
    except (OSError, ValueError):
        # Never overwrite a good backup with a file that is already corrupt.
        return
    try:
        shutil.copy2(path, f"{path}.bak")
    except OSError as e:
        logger.warning(f"Could not back up the previous config: {e}")


def load_config(path: str | os.PathLike) -> AppConfig:
    """Load and validate a config file, returning defaults if it is unusable."""
    global _LOAD_WARNING
    path = os.fspath(path)
    if not os.path.exists(path):
        return AppConfig()

    try:
        # utf-8-sig accepts both plain UTF-8 and files saved with a BOM.
        with open(path, encoding="utf-8-sig") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        logger.warning(f"Could not read config '{path}': {e}")
        backup = _back_up_corrupt_config(path)
        _LOAD_WARNING = (
            "Your settings file could not be read and was reset to defaults."
        )
        if backup:
            _LOAD_WARNING += f" A backup was kept at {backup}"
        return AppConfig()

    if not isinstance(data, dict):
        logger.warning(f"Ignoring config '{path}': expected a JSON object")
        backup = _back_up_corrupt_config(path)
        _LOAD_WARNING = (
            "Your settings file did not contain a JSON object and was reset "
            "to defaults."
        )
        if backup:
            _LOAD_WARNING += f" A backup was kept at {backup}"
        return AppConfig()

    if data.get("config_version", 1) != CONFIG_VERSION:
        logger.info(f"Migrating config '{path}' to version {CONFIG_VERSION}")

    return AppConfig.from_dict(data)


def save_config(path: str | os.PathLike, config: AppConfig) -> None:
    """Write the config atomically so a crash cannot leave a partial file."""
    path = os.fspath(path)
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)

    tmp_path = f"{path}.tmp"
    try:
        _back_up_valid_config(path)
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(config.to_dict(), f, indent=4, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
    finally:
        if os.path.exists(tmp_path):
            with contextlib.suppress(OSError):
                os.remove(tmp_path)
