import json

import main


def test_load_config_missing_file_returns_defaults(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "CONFIG_PATH", str(tmp_path / "missing.json"))

    assert main.StealthOrganizer.load_config(None) == ([], True, {}, False, "")


def test_load_config_supports_legacy_target_folder(tmp_path, monkeypatch):
    config_path = tmp_path / "config.json"
    config_path.write_text(
        json.dumps({"target_folder": "C:/Downloads"}),
        encoding="utf-8",
    )
    monkeypatch.setattr(main, "CONFIG_PATH", str(config_path))

    folders, chrono, routing, sort_ext, db_path = main.StealthOrganizer.load_config(None)

    assert folders == ["C:/Downloads"]
    assert chrono is True
    assert routing == {}
    assert sort_ext is False
    assert db_path == ""


def test_load_config_sanitizes_malformed_values(tmp_path, monkeypatch):
    config_path = tmp_path / "config.json"
    config_path.write_text(
        json.dumps({
            "watch_folders": [" C:/Downloads ", 123, ""],
            "use_chronological": False,
            "routing_map": {"Documents": " C:/Docs ", "Bad": None},
            "sort_by_extension": True,
            "dashboard_db_path": 123,
        }),
        encoding="utf-8",
    )
    monkeypatch.setattr(main, "CONFIG_PATH", str(config_path))

    folders, chrono, routing, sort_ext, db_path = main.StealthOrganizer.load_config(None)

    assert folders == ["C:/Downloads"]
    assert chrono is False
    assert routing == {"Documents": "C:/Docs"}
    assert sort_ext is True
    assert db_path == ""


def test_load_config_ignores_invalid_json(tmp_path, monkeypatch):
    config_path = tmp_path / "config.json"
    config_path.write_text("{not valid json", encoding="utf-8")
    monkeypatch.setattr(main, "CONFIG_PATH", str(config_path))

    assert main.StealthOrganizer.load_config(None) == ([], True, {}, False, "")


def test_save_config_round_trips_utf8_paths(tmp_path, monkeypatch):
    config_path = tmp_path / "config.json"
    monkeypatch.setattr(main, "CONFIG_PATH", str(config_path))

    folders = [str(tmp_path / "مجلد التحميلات")]
    routing = {"Documents": str(tmp_path / "مستندات")}

    main.StealthOrganizer.save_config(None, folders, False, routing, True, "")
    loaded = main.StealthOrganizer.load_config(None)

    assert loaded == (folders, False, routing, True, "")
    assert not (tmp_path / "config.json.tmp").exists()
