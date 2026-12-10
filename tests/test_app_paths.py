from pathlib import Path

import fileorganizer.app_paths as app_paths


def test_app_data_dir_uses_appdata(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))

    expected = tmp_path / "Roaming" / "FileOrganizerStealth"
    assert app_paths.app_data_dir() == expected
    assert app_paths.config_path() == expected / "config.json"
    assert app_paths.history_path() == expected / "history.db"
    assert app_paths.log_path() == expected / "stealth_organizer.log"


def test_app_data_dir_falls_back_to_localappdata(tmp_path, monkeypatch):
    monkeypatch.delenv("APPDATA", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))

    assert app_paths.app_data_dir() == tmp_path / "Local" / "FileOrganizerStealth"


def test_backups_dir_uses_local_appdata(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))

    expected = tmp_path / "Local" / "FileOrganizerStealth" / "backups"
    assert app_paths.backups_dir() == expected
    assert (
        app_paths.legacy_backups_dir()
        == tmp_path / "Roaming" / "FileOrganizerStealth" / "backups"
    )


def test_backups_dir_falls_back_to_appdata_without_localappdata(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    monkeypatch.delenv("LOCALAPPDATA", raising=False)

    assert (
        app_paths.backups_dir()
        == tmp_path / "Roaming" / "FileOrganizerStealth" / "backups"
    )


def test_ensure_app_data_dir_creates_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))

    path = app_paths.ensure_app_data_dir()

    assert path.is_dir()
    assert path == tmp_path / "Roaming" / "FileOrganizerStealth"


def test_migrate_legacy_data_copies_without_removing_originals(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    legacy = tmp_path / "legacy"
    legacy.mkdir()
    (legacy / "config.json").write_text('{"watch_folders": []}', encoding="utf-8")
    (legacy / "history.db").write_text("history", encoding="utf-8")

    migrated = app_paths.migrate_legacy_data(legacy)

    assert set(migrated) == {"config.json", "history.db"}
    assert (legacy / "config.json").is_file()
    assert (legacy / "history.db").is_file()
    assert (app_paths.config_path()).read_text(encoding="utf-8") == '{"watch_folders": []}'
    assert app_paths.history_path().read_text(encoding="utf-8") == "history"


def test_migrate_does_not_overwrite_existing_app_data(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    legacy = tmp_path / "legacy"
    legacy.mkdir()
    (legacy / "config.json").write_text("old", encoding="utf-8")
    app_paths.ensure_app_data_dir()
    app_paths.config_path().write_text("new", encoding="utf-8")

    assert app_paths.migrate_legacy_data(legacy) == []
    assert app_paths.config_path().read_text(encoding="utf-8") == "new"


def test_migrate_is_idempotent(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    legacy = tmp_path / "legacy"
    legacy.mkdir()
    (legacy / "config.json").write_text("{}", encoding="utf-8")

    assert app_paths.migrate_legacy_data(legacy) == ["config.json"]
    assert app_paths.migrate_legacy_data(legacy) == []


def test_resource_path_finds_bundled_assets_in_source_tree():
    icon = Path(app_paths.resource_path("assets/FileOrganizerStealth.png"))

    assert icon.is_file()


def test_bundle_root_uses_meipass_when_frozen(tmp_path, monkeypatch):
    monkeypatch.setattr(app_paths.sys, "frozen", True, raising=False)
    monkeypatch.setattr(app_paths.sys, "_MEIPASS", str(tmp_path), raising=False)

    assert app_paths.bundle_root() == tmp_path
    assert (
        Path(app_paths.resource_path("assets/tray_icon.png"))
        == tmp_path / "assets" / "tray_icon.png"
    )


def test_migrate_file_skips_missing_source(tmp_path):
    assert app_paths.migrate_file(tmp_path / "missing.json", tmp_path / "out.json") is False
    assert not (tmp_path / "out.json").exists()
