import main
from config_store import AppConfig
from history import MoveHistory


def test_settings_window_builds(app):
    config = AppConfig(
        watch_folders=["C:/Downloads"],
        use_chronological=False,
        routing_map={"Documents": "C:/Docs"},
        sort_by_extension=True,
        dashboard_db_path="",
    )
    dialog = main.SettingsWindow(config)
    try:
        assert dialog.windowTitle().startswith("FileOrganizerStealth")
        assert set(dialog.path_inputs) == set(main.CATEGORIES_LIST)
        assert dialog.txt_db_path.text() == ""
        assert not dialog.windowIcon().isNull()
        assert dialog.combo_duplicate.currentData() == "rename"
        assert dialog.spin_age.value() == 10
        assert dialog.chk_hidden.isChecked()
        assert "desktop.ini" in dialog.txt_ignore_patterns.text()
        # Hint labels must be styled as labels, not checkboxes.
        assert "QLabel#checkboxHint" in dialog.styleSheet()
    finally:
        dialog.close()


def test_settings_window_captures_file_handling_options(app, monkeypatch):
    monkeypatch.setattr(main.startup_manager, "is_available", lambda: False)
    dialog = main.SettingsWindow(AppConfig())
    try:
        dialog.combo_duplicate.setCurrentIndex(
            dialog.combo_duplicate.findData("skip")
        )
        dialog.spin_age.setValue(45)
        dialog.chk_hidden.setChecked(False)
        dialog.txt_ignore_patterns.setText("*.bak, temp*")
        dialog.save_and_close()

        assert dialog.config.duplicate_policy == "skip"
        assert dialog.config.min_file_age_seconds == 45
        assert dialog.config.ignore_hidden is False
        assert dialog.config.ignore_patterns == ["*.bak", "temp*"]
    finally:
        dialog.close()


def test_scan_results_dialog_builds(app):
    dialog = main.ScanResultsDialog({
        "Documents": "C:/Docs",
        "Images": "C:/Images",
    })
    try:
        assert set(dialog.checkboxes) == {"Documents", "Images"}
        # Path labels must be styled as labels, not checkboxes.
        assert "QLabel#matchPath" in dialog.styleSheet()
        assert all(checkbox.isChecked() for checkbox, _path in dialog.checkboxes.values())
    finally:
        dialog.close()


def test_history_dialog_lists_moves_and_enables_undo(app, tmp_path):
    history = MoveHistory(str(tmp_path / "history.db"))
    destination = tmp_path / "Docs" / "report.pdf"
    destination.parent.mkdir()
    destination.write_text("demo", encoding="utf-8")
    history.record_move(
        str(tmp_path / "Downloads" / "report.pdf"),
        str(destination),
        "Documents",
        ".pdf",
    )

    dialog = main.HistoryDialog(history)
    try:
        assert dialog.table.rowCount() == 1
        assert dialog.table.item(0, 1).text() == "report.pdf"
        assert dialog.table.item(0, 4).text() == "Moved"
        dialog.table.selectRow(0)
        assert dialog.btn_undo.isEnabled()
        assert dialog.btn_open.isEnabled()
    finally:
        dialog.close()


def test_tray_menu_exposes_controls(app, tmp_path, monkeypatch):
    config = AppConfig(
        watch_folders=[str(tmp_path)],
        min_file_age_seconds=0,
    )
    monkeypatch.setattr(main.StealthOrganizer, "load_config", lambda self: config)
    monkeypatch.setattr(main, "HISTORY_PATH", str(tmp_path / "history.db"))
    monkeypatch.setattr(main.StealthOrganizer, "start_watching", lambda self: None)

    organizer = main.StealthOrganizer(app)
    try:
        texts = [action.text() for action in organizer.menu.actions() if action.text()]
        assert texts == [
            "Watching 1 folder",
            "Pause Watching",
            "Scan Now",
            "Move History...",
            "Settings",
            "Open Logs",
            "Quit Organizer",
        ]
        assert not organizer.status_action.isEnabled()

        organizer.pause_watching()
        assert organizer.is_paused is True
        assert organizer.status_action.text() == "Paused"
        assert organizer.pause_action.text() == "Resume Watching"
        assert not organizer.scan_action.isEnabled()
    finally:
        organizer.tray.hide()
