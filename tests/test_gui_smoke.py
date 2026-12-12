import sqlite3
from pathlib import Path

from PyQt6.QtCore import QPoint, QPointF, Qt
from PyQt6.QtGui import QCloseEvent, QMouseEvent, QWheelEvent
from PyQt6.QtWidgets import QVBoxLayout, QWidget

import fileorganizer.app as app_module
import fileorganizer.history_dialog as history_dialog
import fileorganizer.ui as ui
from fileorganizer.config_store import AppConfig
from fileorganizer.file_types import CATEGORIES_LIST
from fileorganizer.history import MoveHistory
from fileorganizer.history_dialog import HistoryDialog


def _finish_validation(dialog, app):
    worker = dialog._validation_worker
    if worker is not None:
        assert worker.wait(5000)
        app.processEvents()



def test_settings_window_builds(app):
    config = AppConfig(
        watch_folders=["C:/Downloads"],
        use_chronological=False,
        routing_map={"Documents": "C:/Docs"},
        sort_by_extension=True,
        dashboard_db_path="",
    )
    dialog = ui.SettingsWindow(config)
    try:
        assert dialog.windowTitle().startswith("FileOrganizer")
        assert set(dialog.path_inputs) == set(CATEGORIES_LIST)
        assert dialog.txt_db_path.text() == ""
        assert not dialog.windowIcon().isNull()
        assert dialog.combo_duplicate.currentData() == "rename"
        assert dialog.spin_age.value() == 10
        assert dialog.chk_hidden.isChecked()
        assert dialog.chk_cloud.isChecked()
        assert "desktop.ini" in dialog.txt_ignore_patterns.text()
        # Hint labels must be styled as labels, not checkboxes.
        assert "QLabel#checkboxHint" in dialog.styleSheet()
    finally:
        dialog.close()


def test_settings_window_captures_file_handling_options(app, monkeypatch):
    monkeypatch.setattr(ui.startup_manager, "is_available", lambda: False)
    dialog = ui.SettingsWindow(AppConfig())
    try:
        dialog.combo_duplicate.setCurrentIndex(
            dialog.combo_duplicate.findData("skip")
        )
        dialog.spin_age.setValue(45)
        dialog.chk_hidden.setChecked(False)
        dialog.chk_cloud.setChecked(False)
        dialog.txt_ignore_patterns.setText("*.bak, temp*")
        dialog.txt_extension_map.setPlainText(
            ".psd = Images\njson: Documents"
        )
        dialog.save_and_close()
        _finish_validation(dialog, app)

        assert dialog.config.duplicate_policy == "skip"
        assert dialog.config.min_file_age_seconds == 45
        assert dialog.config.ignore_hidden is False
        assert dialog.config.skip_cloud_only is False
        assert dialog.config.ignore_patterns == ["*.bak", "temp*"]
        assert dialog.config.extension_map == {
            ".psd": "Images",
            ".json": "Documents",
        }
    finally:
        dialog.close()


def test_settings_folder_validation_runs_in_worker_thread(app, monkeypatch):
    monkeypatch.setattr(ui.startup_manager, "is_available", lambda: False)
    dialog = ui.SettingsWindow(AppConfig())
    started = []
    original_run = ui.ValidationWorker.run

    def slow_validation(worker):
        started.append(True)
        original_run(worker)

    monkeypatch.setattr(ui.ValidationWorker, "run", slow_validation)
    try:
        dialog.save_and_close()
        assert dialog._validation_worker is not None
        assert dialog._validation_worker.isRunning() or started
        assert dialog.btn_save.text() == "Checking folders..."
        _finish_validation(dialog, app)
    finally:
        if dialog._validation_worker is not None:
            dialog._validation_worker.wait(5000)
            app.processEvents()
        dialog.close()


def test_settings_rejects_invalid_extension_category(app, monkeypatch):
    monkeypatch.setattr(ui.startup_manager, "is_available", lambda: False)
    dialog = ui.SettingsWindow(AppConfig())
    warnings = []
    monkeypatch.setattr(
        ui.QMessageBox,
        "warning",
        lambda *args, **kwargs: warnings.append(args[2] if len(args) > 2 else ""),
    )
    try:
        dialog.txt_extension_map.setPlainText(".psd = NotACategory")

        dialog.save_and_close()
        _finish_validation(dialog, app)

        assert warnings
        assert "not a category" in warnings[0]
        assert dialog.result() == 0
    finally:
        dialog.close()


def test_validation_worker_rejects_unrelated_dashboard_database(app, tmp_path):
    db_path = tmp_path / "unrelated.db"
    with sqlite3.connect(db_path) as connection:
        connection.execute("CREATE TABLE personal_notes (body TEXT)")
    results = []
    worker = ui.ValidationWorker({}, [], str(db_path))
    worker.completed.connect(results.append)

    worker.run()

    assert results
    destination_errors, watch_errors = results[0]
    assert watch_errors == []
    assert any("not a compatible" in error for error in destination_errors)
    assert not _dashboard_table_exists(db_path)


def _dashboard_table_exists(path):
    with sqlite3.connect(path) as connection:
        return connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' "
            "AND name = 'project_documents'"
        ).fetchone() is not None


def test_validation_worker_reports_an_unexpected_exception(app, monkeypatch):
    results = []
    worker = ui.ValidationWorker({"Documents": "C:/Docs"}, ["C:/Downloads"])
    worker.completed.connect(results.append)

    def explode(_path):
        raise RuntimeError("validation exploded")

    monkeypatch.setattr(ui, "validate_destination", explode)
    worker.run()

    assert results
    destination_errors, watch_errors = results[0]
    assert watch_errors == []
    assert "validation exploded" in destination_errors[0]


def test_settings_save_recovers_when_validation_emits_no_result(app, monkeypatch):
    monkeypatch.setattr(ui.startup_manager, "is_available", lambda: False)
    dialog = ui.SettingsWindow(AppConfig())
    warnings = []
    monkeypatch.setattr(
        ui.QMessageBox,
        "warning",
        lambda *args, **kwargs: warnings.append(args[2] if len(args) > 2 else ""),
    )
    monkeypatch.setattr(ui.ValidationWorker, "run", lambda self: None)
    try:
        dialog.save_and_close()
        _finish_validation(dialog, app)

        assert warnings
        assert "did not finish" in warnings[0]
        assert dialog.btn_save.isEnabled()
        assert dialog.btn_save.text() == "Save & Apply"
    finally:
        dialog.close()


def test_scan_results_dialog_builds(app):
    dialog = ui.ScanResultsDialog({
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


def test_reenable_all_skipped_requires_confirmation(app, tmp_path, monkeypatch):
    history = MoveHistory(str(tmp_path / "history.db"))
    source = tmp_path / "Downloads" / "report.pdf"
    source.parent.mkdir()
    source.write_text("keep skipped", encoding="utf-8")
    assert history.exclude_path(source)
    dialog = HistoryDialog(history)
    questions = []
    monkeypatch.setattr(
        history_dialog.QMessageBox,
        "question",
        lambda *args, **kwargs: questions.append(args[2])
        or history_dialog.QMessageBox.StandardButton.No,
    )
    try:
        dialog.allow_all_resorting()
        assert questions
        assert history.is_excluded(source) is True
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

    dialog = HistoryDialog(history)
    try:
        assert dialog.table.rowCount() == 1
        assert dialog.table.item(0, 1).text() == "report.pdf"
        assert dialog.table.item(0, 4).text() == "Moved"
        dialog.table.selectRow(0)
        assert dialog.btn_undo.isEnabled()
        assert dialog.btn_open.isEnabled()
        assert dialog.btn_backups.text() == "Open Backups Folder"
        assert dialog.btn_clean_backups.text() == "Clean Up Old Backups"
    finally:
        dialog.close()


def test_history_dialog_cleans_backups_without_freezing_the_gui(
    app, tmp_path, monkeypatch
):
    history = MoveHistory(str(tmp_path / "history.db"))
    dialog = HistoryDialog(history)
    messages = []
    monkeypatch.setattr(
        history_dialog.QMessageBox,
        "question",
        lambda *args, **kwargs: history_dialog.QMessageBox.StandardButton.Yes,
    )
    monkeypatch.setattr(
        history_dialog.QMessageBox,
        "information",
        lambda *args, **kwargs: messages.append(args[2]),
    )
    monkeypatch.setattr(history, "cleanup_orphan_backups", lambda: 3)
    try:
        dialog.clean_up_backups()
        worker = dialog._cleanup_worker
        assert worker is not None
        assert worker.wait(5000)
        app.processEvents()
        assert dialog._cleanup_worker is None
        assert dialog.btn_clean_backups.isEnabled()
        assert any("Removed 3" in message for message in messages)
    finally:
        dialog.close()


def test_tray_menu_exposes_controls(app, tmp_path, monkeypatch):
    config = AppConfig(
        watch_folders=[str(tmp_path)],
        min_file_age_seconds=0,
    )
    monkeypatch.setattr(
        app_module.FileOrganizerApp, "load_config", lambda self: config
    )
    monkeypatch.setattr(
        app_module, "HISTORY_PATH", str(tmp_path / "history.db")
    )
    monkeypatch.setattr(
        app_module.FileOrganizerApp, "start_watching", lambda self: None
    )

    organizer = app_module.FileOrganizerApp(app)
    try:
        texts = [action.text() for action in organizer.menu.actions() if action.text()]
        assert texts == [
            "Watching 1 folder",
            "Pause Watching",
            "Scan Now",
            "Move History...",
            "Settings",
            "Open Logs",
            "Open Backups Folder",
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
    thread = app_module.WatcherThread(config)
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
    dialog = ui.SettingsWindow(AppConfig())
    warnings = []
    monkeypatch.setattr(
        ui.QMessageBox,
        "warning",
        lambda *args, **kwargs: warnings.append(args[2] if len(args) > 2 else ""),
    )
    try:
        dialog.path_inputs["Documents"].setText(str(Path.cwd().anchor))

        dialog.save_and_close()
        _finish_validation(dialog, app)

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
    monkeypatch.setattr(
        app_module.FileOrganizerApp, "load_config", lambda self: config
    )
    monkeypatch.setattr(
        app_module, "HISTORY_PATH", str(tmp_path / "history.db")
    )
    monkeypatch.setattr(
        app_module.FileOrganizerApp, "start_watching", lambda self: None
    )

    organizer = app_module.FileOrganizerApp(app)
    captured = []

    class FakeDialog:
        def __init__(self, *args, **kwargs):
            captured.append((args, kwargs))

        def exec(self):
            return 0

    monkeypatch.setattr(app_module, "SettingsWindow", FakeDialog)
    monkeypatch.setattr(app_module, "HistoryDialog", FakeDialog)
    try:
        organizer.open_settings()
        organizer.open_history()

        assert captured[0][0][1] is organizer.ui_parent
        assert captured[1][0][1] is organizer.ui_parent
        assert isinstance(organizer.ui_parent, QWidget)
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
    monkeypatch.setattr(
        app_module.FileOrganizerApp, "load_config", lambda self: config
    )
    monkeypatch.setattr(
        app_module, "HISTORY_PATH", str(tmp_path / "history.db")
    )
    monkeypatch.setattr(
        app_module.FileOrganizerApp, "start_watching", lambda self: None
    )

    organizer = app_module.FileOrganizerApp(app)
    monkeypatch.setattr(organizer, "save_config", lambda config: None)
    seen = {}

    class FakePreview:
        def __init__(self, planned, parent):
            seen["planned"] = planned
            seen["parent"] = parent
            self.choice = "leave"

        def exec(self):
            return 1

    monkeypatch.setattr(app_module, "PreviewDialog", FakePreview)
    try:
        started = organizer._preview_unseen_folders()
        assert started is False

        import time

        deadline = time.monotonic() + 10
        while organizer.preview_thread is not None and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)
        app.processEvents()

        assert source.is_file()
        assert not docs.exists()
        assert seen["parent"] is organizer.ui_parent
        assert len(seen["planned"]) == 1
        assert organizer.history.is_excluded(source) is True
        assert str(watch) in organizer.config.previewed_watch_folders
    finally:
        organizer.tray.hide()
        organizer.ui_parent.close()


def test_wheel_guard_ignores_unfocused_scroll_until_clicked(app):
    combo = ui.WheelSafeComboBox()
    combo.addItem("Rename", "rename")
    combo.addItem("Skip", "skip")
    combo.addItem("Overwrite", "overwrite")
    spin = ui.WheelSafeSpinBox()
    spin.setRange(0, 300)
    spin.setValue(10)
    container = QWidget()
    layout = QVBoxLayout(container)
    layout.addWidget(combo)
    layout.addWidget(spin)
    try:
        container.show()
        app.processEvents()
        wheel = QWheelEvent(
            QPointF(5, 5),
            QPointF(5, 5),
            QPoint(0, 0),
            QPoint(0, -120),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        combo.wheelEvent(wheel)
        spin.wheelEvent(wheel)
        assert combo.currentData() == "rename"
        assert spin.value() == 10

        press = QMouseEvent(
            QMouseEvent.Type.MouseButtonPress,
            QPointF(5, 5),
            QPointF(5, 5),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        combo.setFocus()
        combo.mousePressEvent(press)
        # Clicking a combo box opens its popup, and QComboBox ignores wheel
        # events while the popup is visible. Close it before scrolling.
        combo.hidePopup()
        combo.wheelEvent(wheel)
        assert combo.currentData() == "skip"

        spin.setFocus()
        spin.mousePressEvent(press)
        spin.wheelEvent(wheel)
        assert spin.value() == 9

        # Focus moved to the spin box, so scrolling the combo box is guarded again.
        combo.wheelEvent(wheel)
        assert combo.currentData() == "skip"
    finally:
        container.close()


def test_saving_settings_while_paused_keeps_paused_state(
    app, tmp_path, monkeypatch
):
    config = AppConfig(
        watch_folders=[str(tmp_path)],
        min_file_age_seconds=0,
    )
    monkeypatch.setattr(
        app_module.FileOrganizerApp, "load_config", lambda self: config
    )
    monkeypatch.setattr(
        app_module, "HISTORY_PATH", str(tmp_path / "history.db")
    )
    monkeypatch.setattr(
        app_module.FileOrganizerApp, "start_watching", lambda self: None
    )

    organizer = app_module.FileOrganizerApp(app)
    monkeypatch.setattr(organizer, "save_config", lambda cfg: None)
    organizer.pause_watching()

    start_calls = []
    monkeypatch.setattr(
        organizer, "start_watching", lambda: start_calls.append(True)
    )

    class AcceptedSettings:
        def __init__(self, cfg, parent):
            self.config = cfg

        def exec(self):
            return 1

    monkeypatch.setattr(app_module, "SettingsWindow", AcceptedSettings)
    try:
        organizer.open_settings()

        assert organizer.is_paused is True
        assert organizer.status_action.text() == "Paused"
        assert start_calls == []
    finally:
        organizer.tray.hide()
        organizer.ui_parent.close()


def test_history_dialog_converts_utc_timestamps_to_local_time():
    import datetime

    utc_stamp = "2026-12-08 12:00:00"
    expected = (
        datetime.datetime(2026, 12, 8, 12, 0, 0, tzinfo=datetime.UTC)
        .astimezone()
        .strftime("%Y-%m-%d %H:%M:%S")
    )

    assert history_dialog._local_time(utc_stamp) == expected


def test_preview_dialog_close_means_cancel(app):
    dialog = ui.PreviewDialog(
        [
            {
                "filename": "report.pdf",
                "dest_path": "C:/Docs/report.pdf",
            }
        ]
    )
    try:
        dialog.reject()
        assert dialog.choice == "cancel"
    finally:
        dialog.close()


def test_history_dialog_runs_undo_off_the_interface_thread(
    app, tmp_path, monkeypatch
):
    history = MoveHistory(str(tmp_path / "history.db"))
    downloads = tmp_path / "Downloads"
    docs = tmp_path / "Docs"
    downloads.mkdir()
    docs.mkdir()
    source = downloads / "report.pdf"
    destination = docs / "report.pdf"
    destination.write_text("demo", encoding="utf-8")
    history.record_move(str(source), str(destination), "Documents", ".pdf")

    dialog = HistoryDialog(history)
    messages = []
    monkeypatch.setattr(
        history_dialog.QMessageBox,
        "information",
        lambda *args, **kwargs: messages.append(args[2]),
    )
    try:
        dialog.table.selectRow(0)
        dialog.undo_selected()

        import time

        deadline = time.monotonic() + 10
        while dialog._undo_worker is not None and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)
        app.processEvents()

        assert source.is_file()
        assert not destination.exists()
        assert messages
        assert "Restored" in messages[-1]
        assert dialog.table.item(0, 4).text() == "Undone"
    finally:
        dialog.close()
        history.close()


def test_undo_prompt_checks_status_not_message_text(app, tmp_path, monkeypatch):
    from fileorganizer.history import UndoResult

    history = MoveHistory(str(tmp_path / "history.db"))
    dialog = HistoryDialog(history)
    questions = []
    informations = []
    monkeypatch.setattr(
        history_dialog.QMessageBox,
        "question",
        lambda *args, **kwargs: questions.append(args[2])
        or history_dialog.QMessageBox.StandardButton.No,
    )
    monkeypatch.setattr(
        history_dialog.QMessageBox,
        "information",
        lambda *args, **kwargs: informations.append(
            args[2] if len(args) > 2 else ""
        ),
    )
    try:
        # A message mentioning "changed" must not open the force-restore
        # prompt unless the returned status says the file changed.
        dialog._undo_completed(
            [(1, UndoResult(False, "path changed on disk", "SOURCE_EXISTS"))]
        )
        assert questions == []

        dialog._undo_completed(
            [(1, UndoResult(False, "destination changed", "CHANGED"))]
        )
        assert len(questions) == 1

        # A modified overwrite backup cannot be restored with force. It must
        # show the specific backup message instead of the destination prompt.
        dialog._undo_completed(
            [(1, UndoResult(False, "backup changed", "BACKUP_CHANGED"))]
        )
        assert len(questions) == 1
        assert any("backup changed" in message for message in informations)
        assert dialog._pending_force_id is None
    finally:
        dialog.close()
        history.close()


def test_changed_prompt_survives_a_finished_signal_during_the_question(
    app, tmp_path, monkeypatch
):
    from fileorganizer.history import UndoResult

    history = MoveHistory(str(tmp_path / "history.db"))
    dialog = HistoryDialog(history)
    # The worker is already done, but its queued finished signal has not been
    # handled yet. The modal question can process that signal first.
    class _FinishedWorker:
        def __init__(self) -> None:
            self.wait_calls = 0

        def wait(self) -> bool:
            self.wait_calls += 1
            return True

    worker = _FinishedWorker()
    dialog._undo_worker = worker
    started = []
    monkeypatch.setattr(
        dialog,
        "_start_undo",
        lambda record_ids, force=False: started.append((record_ids, force)),
    )

    def question_then_finish(*args, **kwargs):
        dialog._undo_worker_finished()
        return history_dialog.QMessageBox.StandardButton.Yes

    monkeypatch.setattr(
        history_dialog.QMessageBox, "question", question_then_finish
    )
    try:
        dialog._undo_completed(
            [(9, UndoResult(False, "destination changed", "CHANGED"))]
        )

        assert worker.wait_calls == 1
        assert started == [([9], True)]
        assert dialog._pending_force_id is None
    finally:
        dialog.close()
        history.close()


def test_history_dialog_ignores_window_close_while_undo_is_running(
    app, tmp_path
):
    history = MoveHistory(str(tmp_path / "history.db"))
    dialog = HistoryDialog(history)
    try:
        dialog._undo_worker = object()
        event = QCloseEvent()

        dialog.closeEvent(event)

        assert event.isAccepted() is False
        assert dialog._undo_worker is not None
    finally:
        dialog._undo_worker = None
        dialog.close()
        history.close()
