from pathlib import Path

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

        organizer.update_health(2, 0, "file is locked", "")
        assert "2 waiting" in organizer.status_action.text()
        assert "file is locked" in organizer.tray.toolTip()

        organizer.pause_watching()
        assert organizer.is_paused is True
        assert organizer.status_action.text() == "Paused"
        assert organizer.pause_action.text() == "Resume Watching"
        assert not organizer.scan_action.isEnabled()
    finally:
        organizer.tray.hide()


def test_watcher_thread_formats_batch_summary(app, tmp_path):
    config = AppConfig(
        watch_folders=[str(tmp_path)],
        min_file_age_seconds=0,
    )
    thread = main.WatcherThread(config)
    received = []
    thread.files_organized.connect(
        lambda count, sample: received.append((count, sample))
    )

    thread.watcher.on_files_organized(
        [
            {"filename": "a.pdf"},
            {"filename": "b.pdf"},
            {"filename": "c.pdf"},
            {"filename": "d.pdf"},
        ]
    )

    assert received == [(4, "a.pdf, b.pdf, c.pdf, +1 more")]


def test_settings_rejects_unsafe_destination(app, monkeypatch):
    dialog = main.SettingsWindow(AppConfig())
    warnings = []
    monkeypatch.setattr(
        main.QMessageBox,
        "warning",
        lambda *args, **kwargs: warnings.append(args[2] if len(args) > 2 else ""),
    )
    try:
        dialog.path_inputs["Documents"].setText(str(Path.cwd().anchor))

        dialog.save_and_close()

        assert warnings
        assert "drive root" in warnings[0]
        assert dialog.result() == 0
    finally:
        dialog.close()

def test_tray_dialogs_receive_a_widget_parent(app, tmp_path, monkeypatch):
    config = AppConfig(
        watch_folders=[str(tmp_path)],
        min_file_age_seconds=0,
    )
    monkeypatch.setattr(main.StealthOrganizer, "load_config", lambda self: config)
    monkeypatch.setattr(main, "HISTORY_PATH", str(tmp_path / "history.db"))
    monkeypatch.setattr(main.StealthOrganizer, "start_watching", lambda self: None)

    organizer = main.StealthOrganizer(app)
    captured = []

    class FakeDialog:
        def __init__(self, *args, **kwargs):
            captured.append((args, kwargs))

        def exec(self):
            return 0

    monkeypatch.setattr(main, "SettingsWindow", FakeDialog)
    monkeypatch.setattr(main, "HistoryDialog", FakeDialog)
    try:
        organizer.open_settings()
        organizer.open_history()

        assert captured[0][0][1] is organizer.ui_parent
        assert captured[1][0][1] is organizer.ui_parent
        assert isinstance(organizer.ui_parent, main.QWidget)
    finally:
        organizer.tray.hide()
        organizer.ui_parent.close()


def test_preview_leave_keeps_existing_files_and_excludes_them(
    app, tmp_path, monkeypatch
):
    watch = tmp_path / "Downloads"
    watch.mkdir()
    docs = tmp_path / "Docs"
    source = watch / "report.pdf"
    source.write_text("demo", encoding="utf-8")
    config = AppConfig(
        watch_folders=[str(watch)],
        routing_map={"Documents": str(docs)},
        # Deliberately older than the fresh file below: the first-scan
        # preview must still show and exclude a file that is too young.
        min_file_age_seconds=10,
    )
    monkeypatch.setattr(main.StealthOrganizer, "load_config", lambda self: config)
    monkeypatch.setattr(main, "HISTORY_PATH", str(tmp_path / "history.db"))
    monkeypatch.setattr(main.StealthOrganizer, "start_watching", lambda self: None)

    organizer = main.StealthOrganizer(app)
    monkeypatch.setattr(organizer, "save_config", lambda config: None)
    seen = {}

    class FakePreview:
        def __init__(self, planned, parent):
            seen["planned"] = planned
            seen["parent"] = parent
            self.choice = "leave"

        def exec(self):
            return 1

    monkeypatch.setattr(main, "PreviewDialog", FakePreview)
    try:
        organizer._preview_unseen_folders()

        assert source.is_file()
        assert not docs.exists()
        assert seen["parent"] is organizer.ui_parent
        assert len(seen["planned"]) == 1
        assert organizer.history.is_excluded(source) is True
        assert str(watch) in organizer.config.previewed_watch_folders
    finally:
        organizer.tray.hide()
        organizer.ui_parent.close()
