"""Versioned configuration for FileOrganizerStealth.

The config file lives next to the application for now. Keeping the schema in
one typed object makes it much harder for a malformed or older config file to
crash the watcher, and gives us a place to add future settings without growing
the parameter lists in the UI and watcher.
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from typing import Any

from logger_setup import get_logger

logger = get_logger()

CONFIG_VERSION = 2
DEFAULT_IGNORE_PATTERNS = ["desktop.ini", "Thumbs.db", "~$*", ".DS_Store"]
DUPLICATE_POLICIES = ("rename", "skip", "overwrite")
DEFAULT_MIN_FILE_AGE_SECONDS = 10


def _as_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() not in {"", "0", "false", "no", "off"}
    if value is None:
        return default
    return bool(value)


def _as_age(value: Any, default: int) -> int:
    try:
        age = int(value)
    except (TypeError, ValueError):
        return default
    return max(0, min(300, age))


@dataclass
class AppConfig:
    config_version: int = CONFIG_VERSION
    watch_folders: list[str] = field(default_factory=list)
    use_chronological: bool = True
    routing_map: dict[str, str] = field(default_factory=dict)
    sort_by_extension: bool = False
    dashboard_db_path: str = ""
    duplicate_policy: str = "rename"
    ignore_patterns: list[str] = field(default_factory=lambda: list(DEFAULT_IGNORE_PATTERNS))
    ignore_hidden: bool = True
    min_file_age_seconds: int = DEFAULT_MIN_FILE_AGE_SECONDS

    @classmethod
    def from_dict(cls, data: Any) -> AppConfig:
        if not isinstance(data, dict):
            return cls()

        watch_folders = data.get("watch_folders", [])
        if not isinstance(watch_folders, list):
            watch_folders = []
        if not watch_folders and isinstance(data.get("target_folder"), str):
            watch_folders = [data["target_folder"]]
        watch_folders = list(dict.fromkeys(
            folder.strip()
            for folder in watch_folders
            if isinstance(folder, str) and folder.strip()
        ))

        routing_map = data.get("routing_map", {})
        if isinstance(routing_map, dict):
            routing_map = {
                category: path.strip()
                for category, path in routing_map.items()
                if isinstance(category, str)
                and isinstance(path, str)
                and path.strip()
            }
        else:
            routing_map = {}

        dashboard_db_path = data.get("dashboard_db_path", "")
        if not isinstance(dashboard_db_path, str):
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
            sort_by_extension=_as_bool(data.get("sort_by_extension"), False),
            dashboard_db_path=dashboard_db_path,
            duplicate_policy=duplicate_policy,
            ignore_patterns=ignore_patterns,
            ignore_hidden=_as_bool(data.get("ignore_hidden"), True),
            min_file_age_seconds=_as_age(
                data.get("min_file_age_seconds"),
                DEFAULT_MIN_FILE_AGE_SECONDS,
            ),
        )

    def to_dict(self) -> dict:
        return asdict(self)


def load_config(path: str | os.PathLike) -> AppConfig:
    """Load and validate a config file, returning defaults if it is unusable."""
    path = os.fspath(path)
    if not os.path.exists(path):
        return AppConfig()

    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        logger.warning(f"Could not read config '{path}': {e}")
        return AppConfig()

    if not isinstance(data, dict):
        logger.warning(f"Ignoring config '{path}': expected a JSON object")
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
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(config.to_dict(), f, indent=4, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
