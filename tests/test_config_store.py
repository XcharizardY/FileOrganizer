import json
from pathlib import Path

from fileorganizer.config_store import (
    CONFIG_VERSION,
    DEFAULT_IGNORE_PATTERNS,
    AppConfig,
    consume_load_warning,
    load_config,
    save_config,
)


def test_missing_file_returns_defaults(tmp_path):
    config = load_config(tmp_path / "missing.json")

    assert isinstance(config, AppConfig)
    assert config.config_version == CONFIG_VERSION
    assert config.watch_folders == []
    assert config.use_chronological is True
    assert config.routing_map == {}
    assert config.extension_map == {}
    assert config.sort_by_extension is False
    assert config.dashboard_db_path == ""
    assert config.duplicate_policy == "rename"
    assert config.ignore_patterns == DEFAULT_IGNORE_PATTERNS
    assert config.ignore_hidden is True
    assert config.skip_cloud_only is True
    assert config.min_file_age_seconds == 10


def test_legacy_target_folder_is_migrated(tmp_path):
    config_path = tmp_path / "config.json"
    config_path.write_text(
        json.dumps({"target_folder": "C:/Downloads"}),
        encoding="utf-8",
    )

    config = load_config(config_path)

    assert config.watch_folders == [str(Path("C:/Downloads"))]
    assert config.config_version == CONFIG_VERSION


def test_malformed_values_are_sanitized(tmp_path):
    config_path = tmp_path / "config.json"
    config_path.write_text(
        json.dumps({
            "watch_folders": [" C:/Downloads ", 123, "", "C:/Downloads"],
            "use_chronological": "false",
            "routing_map": {"Documents": " C:/Docs ", "Bad": None},
            "sort_by_extension": "yes",
            "dashboard_db_path": 123,
            "duplicate_policy": "explode",
            "ignore_patterns": [" *.tmp ", 42, "", "*.tmp"],
            "ignore_hidden": "no",
            "min_file_age_seconds": 9000,
        }),
        encoding="utf-8",
    )

    config = load_config(config_path)

    assert config.watch_folders == [str(Path("C:/Downloads"))]
    assert config.use_chronological is False
    assert config.routing_map == {"Documents": str(Path("C:/Docs"))}
    assert config.sort_by_extension is True
    assert config.dashboard_db_path == ""
    assert config.duplicate_policy == "rename"
    assert config.ignore_patterns == ["*.tmp"]
    assert config.ignore_hidden is False
    assert config.min_file_age_seconds == 300


def test_invalid_json_returns_defaults(tmp_path):
    config_path = tmp_path / "config.json"
    config_path.write_text("{not valid json", encoding="utf-8")

    assert load_config(config_path) == AppConfig()


def test_extension_map_is_normalized_and_validated(tmp_path):
    config_path = tmp_path / "config.json"
    config_path.write_text(
        json.dumps({
            "extension_map": {
                "psd": "Images",
                "*.JSON": "Documents",
                ".bad": "NotACategory",
                "": "Images",
            },
        }),
        encoding="utf-8",
    )

    config = load_config(config_path)

    assert config.extension_map == {
        ".psd": "Images",
        ".json": "Documents",
    }


def test_save_config_round_trips_utf8_paths_atomically(tmp_path):
    config_path = tmp_path / "config.json"
    config = AppConfig(
        watch_folders=[str(tmp_path / "مجلد التحميلات")],
        routing_map={"Documents": str(tmp_path / "مستندات")},
        duplicate_policy="skip",
        ignore_patterns=["*.tmp", "~$*"],
        ignore_hidden=False,
        skip_cloud_only=False,
        min_file_age_seconds=0,
    )

    save_config(config_path, config)
    loaded = load_config(config_path)

    assert loaded == config
    assert not (tmp_path / "config.json.tmp").exists()


def test_saved_config_contains_version_and_new_defaults(tmp_path):
    config_path = tmp_path / "config.json"
    save_config(config_path, AppConfig())

    data = json.loads(config_path.read_text(encoding="utf-8"))

    assert data["config_version"] == CONFIG_VERSION
    assert data["duplicate_policy"] == "rename"
    assert data["ignore_hidden"] is True
    assert data["skip_cloud_only"] is True
    assert data["min_file_age_seconds"] == 10
    assert data["extension_map"] == {}


def test_older_config_without_cloud_setting_defaults_to_skipping(tmp_path):
    config_path = tmp_path / "config.json"
    config_path.write_text(
        json.dumps({"config_version": 5, "watch_folders": ["C:/Downloads"]}),
        encoding="utf-8",
    )

    config = load_config(config_path)

    assert config.config_version == CONFIG_VERSION
    assert config.skip_cloud_only is True


def test_utf8_bom_is_accepted(tmp_path):
    config_path = tmp_path / "config.json"
    config_path.write_bytes(
        '\ufeff{"watch_folders": ["C:/Downloads"], "min_file_age_seconds": 0}'.encode("utf-8")
    )

    config = load_config(config_path)

    assert config.watch_folders == [str(Path("C:/Downloads"))]
    assert config.min_file_age_seconds == 0


def test_infinite_age_is_sanitized(tmp_path):
    config_path = tmp_path / "config.json"
    config_path.write_text(
        '{"min_file_age_seconds": 1e999}',
        encoding="utf-8",
    )

    config = load_config(config_path)

    assert config.min_file_age_seconds == 10


def test_boolean_age_is_ignored(tmp_path):
    config_path = tmp_path / "config.json"
    config_path.write_text('{"min_file_age_seconds": true}', encoding="utf-8")

    config = load_config(config_path)

    assert config.min_file_age_seconds == 10


def test_corrupt_config_is_backed_up_and_warns(tmp_path):
    config_path = tmp_path / "config.json"
    config_path.write_text("{not valid json", encoding="utf-8")

    config = load_config(config_path)

    assert config == AppConfig()
    assert (tmp_path / "config.json.bak").read_text(encoding="utf-8") == "{not valid json"
    assert "could not be read" in consume_load_warning().lower()
    assert consume_load_warning() == ""


def test_second_corrupt_config_does_not_overwrite_the_first_backup(tmp_path):
    config_path = tmp_path / "config.json"
    config_path.write_text("{first corrupt config", encoding="utf-8")
    load_config(config_path)
    first_backup = (tmp_path / "config.json.bak").read_text(encoding="utf-8")

    config_path.write_text("{second corrupt config", encoding="utf-8")
    warning = ""
    config = load_config(config_path)
    warning = consume_load_warning()

    assert config == AppConfig()
    assert (tmp_path / "config.json.bak").read_text(encoding="utf-8") == first_backup
    corrupt_copies = list(tmp_path.glob("config.json.corrupt-*.bak"))
    assert len(corrupt_copies) == 1
    assert corrupt_copies[0].read_text(encoding="utf-8") == "{second corrupt config"
    assert str(corrupt_copies[0]) in warning


def test_paused_state_round_trips(tmp_path):
    config_path = tmp_path / "config.json"
    config = AppConfig(paused=True)

    save_config(config_path, config)

    assert load_config(config_path).paused is True
