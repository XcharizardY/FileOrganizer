"""Move-history viewer with undo support."""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import Qt, QUrl
from PyQt6.QtGui import QDesktopServices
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
)

STATUS_LABELS = {
    "MOVED": "Moved",
    "UNDONE": "Undone",
    "MISSING": "Missing",
}


class HistoryDialog(QDialog):
    def __init__(self, history, parent=None):
        super().__init__(parent)
        self.history = history
        self.records = {}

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
        subtitle = QLabel("Undo restores the file to its original folder when that path is still free.")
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
        self.table.verticalHeader().setVisible(False)
        header_view = self.table.horizontalHeader()
        header_view.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header_view.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header_view.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header_view.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        header_view.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self.table.itemSelectionChanged.connect(self._update_buttons)
        layout.addWidget(self.table, stretch=1)

        button_row = QHBoxLayout()
        button_row.setSpacing(10)
        self.btn_undo = QPushButton("Undo Selected")
        self.btn_undo.clicked.connect(self.undo_selected)
        self.btn_open = QPushButton("Open Destination")
        self.btn_open.setObjectName("secondaryBtn")
        self.btn_open.clicked.connect(self.open_selected_destination)
        self.btn_refresh = QPushButton("Refresh")
        self.btn_refresh.setObjectName("secondaryBtn")
        self.btn_refresh.clicked.connect(self.refresh)
        self.btn_close = QPushButton("Close")
        self.btn_close.setObjectName("secondaryBtn")
        self.btn_close.clicked.connect(self.reject)

        button_row.addWidget(self.btn_undo)
        button_row.addWidget(self.btn_open)
        button_row.addStretch()
        button_row.addWidget(self.btn_refresh)
        button_row.addWidget(self.btn_close)
        layout.addLayout(button_row)

        self.refresh()

    def refresh(self):
        records = self.history.recent(500)
        self.records = {record["id"]: record for record in records}
        self.table.setRowCount(len(records))

        for row_index, record in enumerate(records):
            status = STATUS_LABELS.get(record.get("status", ""), record.get("status", ""))
            values = (
                record.get("moved_at", ""),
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
        self._update_buttons()

    def _selected_record(self):
        selected = self.table.selectionModel().selectedRows()
        if not selected:
            return None
        item = self.table.item(selected[0].row(), 0)
        if item is None:
            return None
        return self.records.get(item.data(Qt.ItemDataRole.UserRole))

    def _update_buttons(self):
        record = self._selected_record()
        can_undo = bool(record and record.get("status") == "MOVED")
        self.btn_undo.setEnabled(can_undo)
        destination_text = record.get("dest_path") if record else ""
        self.btn_open.setEnabled(
            bool(destination_text and Path(destination_text).parent.exists())
        )

    def undo_selected(self):
        record = self._selected_record()
        if not record:
            QMessageBox.information(self, "Undo Move", "Select a move to undo.")
            return

        _success, message = self.history.undo(record["id"])
        QMessageBox.information(self, "Undo Move", message)
        self.refresh()

    def open_selected_destination(self):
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
