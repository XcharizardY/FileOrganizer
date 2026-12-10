"""Move-history viewer with undo support."""

from __future__ import annotations

import datetime
from collections.abc import Callable
from pathlib import Path
from typing import Any

from PyQt6.QtCore import Qt, QThread, QUrl, pyqtSignal
from PyQt6.QtGui import QCloseEvent, QDesktopServices
from PyQt6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .history import UNDOABLE_STATUSES, MoveHistory, UndoResult
from .logger_setup import get_logger

STATUS_LABELS = {
    "MOVED": "Moved",
    "UNDONE": "Undone",
    "MISSING": "Missing",
    "CHANGED": "Changed",
    "BACKUP_CHANGED": "Backup changed",
    "PENDING": "Interrupted",
}

logger = get_logger()


class UndoWorker(QThread):
    """Run one or more undo operations without blocking the interface.

    The dashboard callback is invoked from this worker too, so a slow or
    network-hosted dashboard database cannot freeze the tray.
    """

    completed = pyqtSignal(object)

    def __init__(
        self,
        history: MoveHistory,
        record_ids: list[int],
        on_undone: Callable[[dict[str, Any]], None] | None = None,
        force: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.history = history
        self.record_ids = list(record_ids)
        self.on_undone = on_undone
        self.force = force

    def run(self) -> None:
        try:
            results: list[tuple[int, UndoResult]] = []
            for record_id in self.record_ids:
                try:
                    result = self.history.undo(record_id, force=self.force)
                except Exception as error:
                    logger.exception(f"Unexpected undo failure for record {record_id}")
                    result = UndoResult(
                        False, f"Could not undo the move: {error}", "ERROR"
                    )
                if result.success and self.on_undone is not None:
                    try:
                        record = self.history.get(record_id)
                        self.on_undone(record or {"id": record_id})
                    except Exception as error:  # noqa: BLE001
                        logger.warning(f"Post-undo callback failed: {error}")
                results.append((record_id, result))
            self.completed.emit(results)
        finally:
            self.history.close_thread_connection()


def _local_time(value: object) -> str:
    text = str(value or "")
    if not text:
        return ""
    try:
        parsed = datetime.datetime.fromisoformat(text)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=datetime.UTC)
        return parsed.astimezone().strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return text


class HistoryDialog(QDialog):
    def __init__(
        self,
        history: MoveHistory,
        parent: QWidget | None = None,
        on_undone: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.history = history
        self.on_undone = on_undone
        self.records: dict[int, dict[str, Any]] = {}
        self.limit = 200
        self._more_available = False
        self._undo_worker: UndoWorker | None = None
        self._pending_force_id: int | None = None
        self._force_mode = False
        self._question_active = False

        self.setWindowTitle("FileOrganizerStealth - Move History")
        self.setMinimumSize(820, 460)
        self.setStyleSheet("""
            QDialog { background-color: #0b0b0d; }
            QLabel#dialogHeader { color: #FFFFFF; font-size: 18px; font-weight: 800; }
            QLabel#dialogSubheader { color: #86868c; font-size: 12px; }

            QTableWidget {
                background-color: #16161a;
                alternate-background-color: #121216;
                color: #f2f2f2;
                border: 1px solid #26262b;
                border-radius: 8px;
                gridline-color: #26262b;
                font-size: 12px;
                selection-background-color: #7a0518;
                selection-color: #ffffff;
            }
            QHeaderView::section {
                background-color: #1d1d22;
                color: #d9d9dc;
                border: none;
                border-bottom: 1px solid #2b2b30;
                padding: 7px 8px;
                font-weight: 700;
            }
            QTableWidget::item { padding: 5px 6px; }

            QPushButton {
                background-color: #7a0518;
                color: #FFFFFF;
                border: none;
                padding: 9px 16px;
                border-radius: 6px;
                font-weight: 600;
                font-size: 12px;
            }
            QPushButton:hover { background-color: #9c0b24; }
            QPushButton:pressed { background-color: #5c0210; }
            QPushButton#secondaryBtn {
                background-color: #232328;
                color: #e5e5e8;
            }
            QPushButton#secondaryBtn:hover { background-color: #2d2d33; }
            QPushButton:disabled { background-color: #1b1b1f; color: #626269; }
        """)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 20)
        layout.setSpacing(12)

        header = QLabel("Move History")
        header.setObjectName("dialogHeader")
        subtitle = QLabel("Undo restores a file when the original path is free. Missing or changed files can be retried after you fix the cause.")
        subtitle.setObjectName("dialogSubheader")
        layout.addWidget(header)
        layout.addWidget(subtitle)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(
            ["Moved At", "File", "Category", "Destination", "Status"]
        )
        self.table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self.table.setSelectionMode(
            QTableWidget.SelectionMode.SingleSelection
        )
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        vertical_header = self.table.verticalHeader()
        if vertical_header is not None:
            vertical_header.setVisible(False)
        header_view = self.table.horizontalHeader()
        if header_view is not None:
            header_view.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
            header_view.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
            header_view.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
            header_view.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
            header_view.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self.table.itemSelectionChanged.connect(self._update_buttons)
        layout.addWidget(self.table, stretch=1)

        button_row = QHBoxLayout()
        button_row.setSpacing(8)
        self.btn_undo = QPushButton("Undo Selected")
        self.btn_undo.clicked.connect(self.undo_selected)
        self.btn_undo_all = QPushButton("Undo All Listed")
        self.btn_undo_all.clicked.connect(self.undo_all_listed)
        self.btn_allow = QPushButton("Allow Re-sorting")
        self.btn_allow.setObjectName("secondaryBtn")
        self.btn_allow.clicked.connect(self.allow_resorting)
        self.btn_allow_all = QPushButton("Re-enable All Skipped")
        self.btn_allow_all.setObjectName("secondaryBtn")
        self.btn_allow_all.clicked.connect(self.allow_all_resorting)
        self.btn_open = QPushButton("Open Destination")
        self.btn_open.setObjectName("secondaryBtn")
        self.btn_open.clicked.connect(self.open_selected_destination)
        self.btn_more = QPushButton("Show Older")
        self.btn_more.setObjectName("secondaryBtn")
        self.btn_more.clicked.connect(self.show_older)
        self.btn_refresh = QPushButton("Refresh")
        self.btn_refresh.setObjectName("secondaryBtn")
        self.btn_refresh.clicked.connect(self.refresh)
        self.btn_close = QPushButton("Close")
        self.btn_close.setObjectName("secondaryBtn")
        self.btn_close.clicked.connect(self.reject)

        button_row.addWidget(self.btn_undo)
        button_row.addWidget(self.btn_undo_all)
        button_row.addWidget(self.btn_allow)
        button_row.addWidget(self.btn_allow_all)
        button_row.addWidget(self.btn_open)
        button_row.addStretch()
        button_row.addWidget(self.btn_more)
        button_row.addWidget(self.btn_refresh)
        button_row.addWidget(self.btn_close)
        layout.addLayout(button_row)

        self.refresh()

    def refresh(self) -> None:
        records = self.history.recent(self.limit)
        self.records = {
            int(str(record["id"])): record for record in records
        }
        self.table.setRowCount(len(records))

        for row_index, record in enumerate(records):
            status_value = str(record.get("status", ""))
            status = STATUS_LABELS.get(status_value, status_value)
            values = (
                _local_time(record.get("moved_at", "")),
                record.get("file_name", ""),
                record.get("base_category", ""),
                record.get("dest_path", ""),
                status,
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(str(value or ""))
                if column == 0:
                    item.setData(Qt.ItemDataRole.UserRole, record["id"])
                if column == 3:
                    item.setToolTip(str(value or ""))
                self.table.setItem(row_index, column, item)

        self.table.resizeRowsToContents()
        self._more_available = self.history.count() > len(records)
        self.btn_more.setEnabled(self._more_available and not self._busy)
        self._update_buttons()

    def show_older(self) -> None:
        self.limit = min(1000, self.limit + 200)
        self.refresh()

    def _selected_record(self) -> dict[str, Any] | None:
        selection = self.table.selectionModel()
        if selection is None:
            return None
        selected = selection.selectedRows()
        if not selected:
            return None
        item = self.table.item(selected[0].row(), 0)
        if item is None:
            return None
        return self.records.get(item.data(Qt.ItemDataRole.UserRole))

    @property
    def _busy(self) -> bool:
        return self._undo_worker is not None

    def _update_buttons(self) -> None:
        record = self._selected_record()
        busy = self._busy
        can_undo = bool(record and record.get("status") in UNDOABLE_STATUSES)
        self.btn_undo.setEnabled(can_undo and not busy)
        self.btn_undo_all.setEnabled(not busy)
        self.btn_allow.setEnabled(
            bool(record and record.get("status") == "UNDONE") and not busy
        )
        self.btn_allow_all.setEnabled(not busy)
        destination_text = record.get("dest_path") if record else ""
        self.btn_open.setEnabled(
            bool(destination_text and Path(destination_text).parent.exists())
        )
        self.btn_more.setEnabled(not busy and self._more_available)
        self.btn_refresh.setEnabled(not busy)
        self.btn_close.setEnabled(not busy)

    def reject(self) -> None:
        # Destroying a QThread while it is running kills the process. Keep the
        # dialog open until the current undo finishes.
        if self._busy or self._question_active:
            return
        super().reject()

    def closeEvent(self, event: QCloseEvent | None) -> None:
        # QDialog.closeEvent may bypass reject() when the window X is used.
        # Ignoring the event is the only safe way to keep the worker alive.
        if event is None:
            return
        if self._busy or self._question_active:
            event.ignore()
            return
        super().closeEvent(event)

    def _start_undo(self, record_ids: list[int], force: bool = False) -> None:
        if self._busy:
            return
        self._force_mode = force
        self._pending_force_id = None
        worker = UndoWorker(
            self.history,
            record_ids,
            on_undone=self.on_undone,
            force=force,
            parent=self,
        )
        worker.completed.connect(self._undo_completed)
        worker.finished.connect(self._undo_worker_finished)
        self._undo_worker = worker
        self._update_buttons()
        worker.start()

    def _undo_completed(
        self, results: list[tuple[int, UndoResult]] | None
    ) -> None:
        if not results:
            return
        if (
            len(results) == 1
            and not self._force_mode
            and results[0][1].status == "CHANGED"
        ):
            record_id = results[0][0]
            # The queued finished signal can arrive while this modal question
            # is running. Track the prompt so the handler does not clear the
            # worker state before the answer is known.
            self._question_active = True
            try:
                answer = QMessageBox.question(
                    self,
                    "File Changed",
                    "The destination file changed after it was moved.\n\n"
                    "Restore it anyway? This will move the modified file "
                    "back to its original location.",
                )
            finally:
                self._question_active = False
            if answer == QMessageBox.StandardButton.Yes:
                if self._undo_worker is None:
                    self._start_undo([record_id], force=True)
                else:
                    self._pending_force_id = record_id
            else:
                self._force_mode = False
                if self._undo_worker is None:
                    self.refresh()
                    self._update_buttons()
            return

        if len(results) == 1:
            _record_id, result = results[0]
            QMessageBox.information(self, "Undo Move", result.message)
            return

        restored = sum(1 for _record_id, result in results if result.success)
        failed = len(results) - restored
        QMessageBox.information(
            self,
            "Undo Moves",
            f"Restored {restored} file(s). {failed} could not be restored.",
        )

    def _undo_worker_finished(self) -> None:
        worker = self._undo_worker
        if worker is not None:
            # Do not destroy the QThread wrapper while its OS thread is still
            # winding down after emitting finished.
            worker.wait()
        self._undo_worker = None
        if self._question_active:
            return
        if self._pending_force_id is not None:
            record_id = self._pending_force_id
            self._pending_force_id = None
            self._start_undo([record_id], force=True)
            return
        self._force_mode = False
        self.refresh()
        self._update_buttons()

    def undo_selected(self) -> None:
        record = self._selected_record()
        if not record:
            QMessageBox.information(self, "Undo Move", "Select a move to undo.")
            return
        self._start_undo([int(record["id"])])

    def undo_all_listed(self) -> None:
        candidates = [
            record
            for record in self.records.values()
            if record.get("status") in UNDOABLE_STATUSES
        ]
        if not candidates:
            QMessageBox.information(
                self, "Undo Moves", "There are no listed moves to undo."
            )
            return
        answer = QMessageBox.question(
            self,
            "Undo All Listed",
            f"Undo {len(candidates)} listed move(s)?\n\n"
            "Files that changed since they were moved are skipped when the "
            "undo cannot be verified.",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._start_undo([int(record["id"]) for record in candidates])

    def allow_resorting(self) -> None:
        record = self._selected_record()
        if not record or record.get("status") != "UNDONE":
            return
        self.history.clear_exclusion(record.get("source_path", ""))
        QMessageBox.information(
            self,
            "Allow Re-sorting",
            "The restored file may be organized again on the next scan.",
        )
        self.refresh()

    def allow_all_resorting(self) -> None:
        count = self.history.clear_all_exclusions()
        QMessageBox.information(
            self,
            "Re-enable Skipped Files",
            f"{count} skipped file(s) may be organized again on the next scan.",
        )
        self.refresh()

    def open_selected_destination(self) -> None:
        record = self._selected_record()
        if not record:
            QMessageBox.information(
                self, "Open Destination", "Select a move to open."
            )
            return

        destination = Path(record.get("dest_path") or "")
        folder = destination.parent
        if not record.get("dest_path") or not folder.exists():
            QMessageBox.warning(
                self,
                "Destination Missing",
                f"The destination folder no longer exists:\n{folder}",
            )
            return

        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder))):
            QMessageBox.warning(
                self,
                "Couldn't Open Destination",
                f"Could not open:\n{folder}",
            )
