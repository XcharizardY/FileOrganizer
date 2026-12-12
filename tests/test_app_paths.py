from pathlib import Path

import fileorganizer.app_paths as app_paths


def test_app_data_dir_uses_appdata(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))

    expected = tmp_path / "Roaming" / "FileOrganizer"
    assert app_paths.app_data_dir() == expected
    assert app_paths.config_path() == expected / "config.json"
    assert app_paths.history_path() == expected / "history.db"
    assert app_paths.log_path() == expected / "fileorganizer.log"


def test_app_data_dir_falls_back_to_localappdata(tmp_path, monkeypatch):
    monkeypatch.delenv("APPDATA", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))

    assert app_paths.app_data_dir() == tmp_path / "Local" / "FileOrganizer"


def test_backups_dir_uses_local_appdata(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))

    expected = tmp_path / "Local" / "FileOrganizer" / "backups"
    assert app_paths.backups_dir() == expected
    assert app_paths.legacy_backups_dirs() == (
        tmp_path / "Local" / "FileOrganizerStealth" / "backups",
        tmp_path / "Roaming" / "FileOrganizerStealth" / "backups",
    )


def test_backups_dir_falls_back_to_appdata_without_localappdata(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    monkeypatch.delenv("LOCALAPPDATA", raising=False)

    assert (
        app_paths.backups_dir()
        == tmp_path / "Roaming" / "FileOrganizer" / "backups"
    )


def test_migrate_renamed_data_copies_config_history_and_crash_log(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    old = tmp_path / "Roaming" / "FileOrganizerStealth"
    old.mkdir(parents=True)
    (old / "config.json").write_text("cfg", encoding="utf-8")
    (old / "history.db").write_text("hist", encoding="utf-8")
    (old / "history.db-wal").write_text("wal", encoding="utf-8")
    (old / "stealth_organizer_crash.log").write_text("crash", encoding="utf-8")
    (old / ".legacy-migration-complete").write_text("", encoding="utf-8")

    migrated = app_paths.migrate_renamed_data()

    assert set(migrated) == {
        "config.json",
        "history.db",
        "history.db-wal",
        "fileorganizer_crash.log",
    }
    assert app_paths.config_path().read_text(encoding="utf-8") == "cfg"
    assert app_paths.history_path().read_text(encoding="utf-8") == "hist"
    wal = app_paths.history_path().with_name("history.db-wal")
    assert wal.read_text(encoding="utf-8") == "wal"
    assert app_paths.crash_log_path().read_text(encoding="utf-8") == "crash"
    assert (old / "config.json").is_file()
    assert app_paths.migrate_renamed_data() == []


def test_migrate_renamed_data_keeps_newer_history(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    old = tmp_path / "Roaming" / "FileOrganizerStealth"
    old.mkdir(parents=True)
    (old / "history.db").write_text("old", encoding="utf-8")
    (old / "history.db-wal").write_text("old-wal", encoding="utf-8")
    app_paths.ensure_app_data_dir()
    app_paths.history_path().write_text("new", encoding="utf-8")

    app_paths.migrate_renamed_data()

    assert app_paths.history_path().read_text(encoding="utf-8") == "new"
    assert not app_paths.history_path().with_name("history.db-wal").exists()


def test_ensure_app_data_dir_creates_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))

    path = app_paths.ensure_app_data_dir()

    assert path.is_dir()
    assert path == tmp_path / "Roaming" / "FileOrganizer"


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
    icon = Path(app_paths.resource_path("assets/FileOrganizer.png"))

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
