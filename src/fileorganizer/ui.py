"""Dialogs, settings, and reusable controls for FileOrganizer."""

from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path
from typing import Any

from PyQt6.QtCore import QStandardPaths, Qt, QThread, pyqtSignal
from PyQt6.QtGui import QFocusEvent, QIcon, QMouseEvent, QWheelEvent
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from . import startup_manager
from .config_store import AppConfig
from .dashboard_bridge import DashboardBridge
from .destination_safety import (
    normalize_path,
    validate_destination,
    validate_watch_folder,
)
from .file_types import CATEGORIES_LIST, parse_extension_map
from .locations import ICON_PATH, STARTUP_TARGET
from .logger_setup import LOG_PATH, get_logger

logger = get_logger()


class ValidationWorker(QThread):
    completed = pyqtSignal(object)

    def __init__(
        self,
        routing_map: dict[str, str],
        watch_folders: list[str],
        dashboard_db_path: str = "",
    ) -> None:
        super().__init__()
        self.routing_map = routing_map
        self.watch_folders = watch_folders
        self.dashboard_db_path = dashboard_db_path

    def run(self) -> None:
        try:
            destination_errors: list[str] = []
            for category, path in self.routing_map.items():
                error = validate_destination(path)
                if error:
                    destination_errors.append(f"{category}: {error}")
            if self.dashboard_db_path:
                dashboard_error = DashboardBridge.validate_database(
                    self.dashboard_db_path
                )
                if dashboard_error:
                    destination_errors.append(
                        "FreelanceDashboard database: " + dashboard_error
                    )
            watch_errors: list[str] = []
            for index, folder in enumerate(self.watch_folders):
                others = (
                    self.watch_folders[:index] + self.watch_folders[index + 1 :]
                )
                error = validate_watch_folder(folder, self.routing_map, others)
                if error:
                    watch_errors.append(f"{folder}: {error}")
            self.completed.emit((destination_errors, watch_errors))
        except Exception as error:
            # Never leave the Save dialog stuck disabled because the worker
            # thread died before emitting a result.
            logger.exception("Settings validation crashed")
            self.completed.emit(
                ([f"Validation failed unexpectedly: {error}"], [])
            )


def load_icon(*paths: str) -> QIcon:
    """Return the first icon that exists, or an empty QIcon."""
    for path in paths:
        if path and os.path.exists(path):
            return QIcon(path)
    return QIcon()


class _WheelGuard:
    """Let a combo/spin box change only after it has been clicked.

    Scrolling over an unfocused control used to silently change the duplicate
    policy (including to Overwrite), which became permanent on Save.
    """

    def _init_wheel_guard(self) -> None:
        self._wheel_enabled = False
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)  # type: ignore[attr-defined]

    def mousePressEvent(self, event: QMouseEvent) -> None:
        self._wheel_enabled = True
        super().mousePressEvent(event)  # type: ignore[misc]

    def _popup_holds_focus(self) -> bool:
        """True while our own popup has temporarily taken keyboard focus."""
        return False

    def focusOutEvent(self, event: QFocusEvent) -> None:
        # Opening a combo-box popup moves focus to the popup's list view.
        # That is not the user leaving the control, so keep wheel support.
        if not self._popup_holds_focus():
            self._wheel_enabled = False
        super().focusOutEvent(event)  # type: ignore[misc]

    def wheelEvent(self, event: QWheelEvent) -> None:
        if self._wheel_enabled:
            super().wheelEvent(event)  # type: ignore[misc]
        else:
            event.ignore()

class WheelSafeComboBox(_WheelGuard, QComboBox):  # type: ignore[misc]
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._init_wheel_guard()

    def _popup_holds_focus(self) -> bool:
        view = self.view()
        return view is not None and view.isVisible()

class WheelSafeSpinBox(_WheelGuard, QSpinBox):  # type: ignore[misc]
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._init_wheel_guard()

class ScanResultsDialog(QDialog):
    def __init__(
        self,
        matches: dict[str, str],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Scan Results")
        self.setFixedSize(560, 400)

        self.setStyleSheet("""
            QDialog { background-color: #0b0b0d; }
            QWidget#scrollWidget { background-color: transparent; }
            QLabel#dialogHeader { color: #FFFFFF; font-size: 16px; font-weight: 800; }
            QLabel#dialogSubheader { color: #86868c; font-size: 12px; font-weight: 400; }
            QFrame#card { background-color: #16161a; border: 1px solid #26262b; border-radius: 8px; }
            QCheckBox { color: #e5e5e8; font-size: 13px; font-weight: 600; spacing: 10px; padding: 10px 4px; }
            QLabel#matchPath { color: #86868c; font-size: 11px; font-weight: 400; margin-left: 28px; margin-top: -6px; }
            QPushButton { background-color: #7a0518; color: #FFFFFF; border: none; padding: 9px 16px; border-radius: 6px; font-weight: 600; font-size: 12px; }
            QPushButton:hover { background-color: #9c0b24; }
            QPushButton:pressed { background-color: #5c0210; }
            QPushButton#btnCancel { background-color: #232328; color: #e5e5e8; }
            QPushButton#btnCancel:hover { background-color: #2d2d33; }
            QScrollArea { border: none; background-color: transparent; }
            QScrollBar:vertical { border: none; background: transparent; width: 8px; margin: 0; }
            QScrollBar::handle:vertical { background: #333338; min-height: 24px; border-radius: 4px; }
            QScrollBar::handle:vertical:hover { background: #48484f; }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }
        """)

        self.selected_results: dict[str, str] = {}
        self.checkboxes: dict[str, tuple[QCheckBox, str]] = {}

        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 20)
        layout.setSpacing(12)

        title = QLabel("Destinations Found")
        title.setObjectName("dialogHeader")
        subtitle = QLabel("Uncheck any you don't want to apply.")
        subtitle.setObjectName("dialogSubheader")
        layout.addWidget(title)
        layout.addWidget(subtitle)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        card = QFrame()
        card.setObjectName("card")
        scroll_layout = QVBoxLayout(card)
        scroll_layout.setContentsMargins(14, 10, 14, 10)
        scroll_layout.setSpacing(0)

        for i, (cat, path) in enumerate(matches.items()):
            if i > 0:
                divider = QFrame()
                divider.setFixedHeight(1)
                divider.setStyleSheet("background-color: #232328; border: none;")
                scroll_layout.addWidget(divider)
            chk = QCheckBox(cat)
            chk.setChecked(True)
            path_lbl = QLabel(path)
            path_lbl.setObjectName("matchPath")
            self.checkboxes[cat] = (chk, path)
            scroll_layout.addWidget(chk)
            scroll_layout.addWidget(path_lbl)

        scroll_layout.addStretch()
        scroll.setWidget(card)
        layout.addWidget(scroll)

        btn_layout = QHBoxLayout()
        btn_layout.setSpacing(10)
        btn_cancel = QPushButton("Cancel")
        btn_cancel.setObjectName("btnCancel")
        btn_cancel.clicked.connect(self.reject)

        btn_apply = QPushButton("Apply Selected")
        btn_apply.clicked.connect(self.apply_selections)

        btn_layout.addStretch()
        btn_layout.addWidget(btn_cancel)
        btn_layout.addWidget(btn_apply)
        layout.addLayout(btn_layout)

    def apply_selections(self) -> None:
        self.selected_results = {cat: path for cat, (chk, path) in self.checkboxes.items() if chk.isChecked()}
        self.accept()

class PreviewDialog(QDialog):
    """Show what the first scan of a newly watched folder would move."""

    def __init__(
        self,
        planned_actions: list[dict[str, Any]],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Preview Existing Files")
        self.setMinimumSize(700, 480)
        self.choice = "leave"
        self._decision_made = False

        self.setStyleSheet("""
            QDialog { background-color: #0b0b0d; }
            QLabel#dialogHeader { color: #FFFFFF; font-size: 18px; font-weight: 800; }
            QLabel#dialogSubheader { color: #86868c; font-size: 12px; }
            QListWidget {
                background-color: #16161a;
                color: #f2f2f2;
                border: 1px solid #26262b;
                border-radius: 8px;
                font-size: 12px;
                padding: 6px;
            }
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
            QPushButton#secondaryBtn { background-color: #232328; color: #e5e5e8; }
            QPushButton#secondaryBtn:hover { background-color: #2d2d33; }
        """)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 20)
        layout.setSpacing(12)

        header = QLabel("Preview Existing Files")
        header.setObjectName("dialogHeader")
        count = len(planned_actions)
        noun = "file" if count == 1 else "files"
        subtitle = QLabel(
            f"{count} {noun} would be organized now. "
            "Choose Only Organize New Files to leave all existing files in place "
            "until they change, including files missing from this list."
        )
        subtitle.setObjectName("dialogSubheader")
        subtitle.setWordWrap(True)
        layout.addWidget(header)
        layout.addWidget(subtitle)

        listing = QListWidget()
        for action in planned_actions[:200]:
            operation = "Back up and replace" if action.get("overwrite") else "Move"
            source = action.get("source_path", action["filename"])
            description = f"{operation}: {source}  ->  {action['dest_path']}"
            item = QListWidgetItem(description)
            item.setToolTip(description)
            listing.addItem(item)
        if count > 200:
            listing.addItem(f"...and {count - 200} more")
        layout.addWidget(listing, stretch=1)

        buttons = QHBoxLayout()
        buttons.setSpacing(10)
        btn_leave = QPushButton("Only Organize New Files")
        btn_leave.setObjectName("secondaryBtn")
        btn_leave.clicked.connect(self.leave_existing)
        btn_organize = QPushButton("Organize Existing Files")
        btn_organize.clicked.connect(self.organize_existing)
        buttons.addStretch()
        buttons.addWidget(btn_leave)
        buttons.addWidget(btn_organize)
        layout.addLayout(buttons)

    def leave_existing(self) -> None:
        self._decision_made = True
        self.choice = "leave"
        self.accept()

    def organize_existing(self) -> None:
        self._decision_made = True
        self.choice = "organize"
        self.accept()

    def reject(self) -> None:
        # Closing with X or Escape must not silently mean "leave everything".
        # The caller keeps the folder un-previewed, so the user is asked again
        # instead of the choice being made for them.
        if not self._decision_made:
            self.choice = "cancel"
        super().reject()

class SettingsWindow(QDialog):
    def __init__(
        self,
        config: AppConfig,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.config = config
        self._validation_worker: ValidationWorker | None = None
        self._validation_result: tuple[list[str], list[str]] | None = None
        self._startup_available = startup_manager.is_available()
        self._initial_startup_checked = bool(
            self._startup_available and startup_manager.is_startup_enabled()
        )
        self._startup_target_matches = bool(
            self._startup_available
            and startup_manager.is_startup_enabled(STARTUP_TARGET)
        )
        self.setWindowTitle("FileOrganizer - Settings")

        self.setWindowIcon(load_icon(ICON_PATH))
        self.setFixedSize(660, 760)

        self.setStyleSheet("""
            QDialog { background-color: #0b0b0d; }
            QWidget#scrollWidget { background-color: transparent; }

            QFrame#card {
                background-color: #16161a;
                border: 1px solid #26262b;
                border-radius: 10px;
            }

            QLabel#sectionTitle { color: #FFFFFF; font-size: 14px; font-weight: 700; }
            QLabel#sectionHint { color: #86868c; font-size: 11px; font-weight: 400; }
            QLabel#fieldLabel { color: #d9d9dc; font-size: 12px; font-weight: 600; }
            QLabel#dialogHeader { color: #FFFFFF; font-size: 19px; font-weight: 800; }
            QLabel#dialogSubheader { color: #86868c; font-size: 12px; font-weight: 400; }

            QLineEdit, QListWidget, QComboBox, QSpinBox {
                background-color: #0b0b0d;
                color: #f2f2f2;
                border: 1px solid #2b2b30;
                border-radius: 6px;
                padding: 8px 10px;
                font-size: 12px;
                font-weight: 400;
            }
            QPlainTextEdit {
                background-color: #0b0b0d;
                color: #f2f2f2;
                border: 1px solid #2b2b30;
                border-radius: 6px;
                padding: 6px 8px;
                font-size: 12px;
                font-weight: 400;
            }
            QLineEdit:focus, QListWidget:focus, QComboBox:focus, QSpinBox:focus, QPlainTextEdit:focus {
                border: 1px solid #9c0b24;
            }
            QListWidget::item { padding: 3px 2px; }
            QComboBox::drop-down { border: none; width: 22px; }
            QComboBox QAbstractItemView {
                background-color: #16161a;
                color: #f2f2f2;
                border: 1px solid #2b2b30;
                selection-background-color: #7a0518;
                selection-color: #ffffff;
            }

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
                font-weight: 600;
            }
            QPushButton#secondaryBtn:hover { background-color: #2d2d33; }
            QPushButton#secondaryBtn:pressed { background-color: #1a1a1e; }

            QPushButton#scanBtn {
                background-color: #D69E00;
                color: #121212;
            }
            QPushButton#scanBtn:hover { background-color: #FFCC00; }

            QPushButton#saveBtn {
                background-color: #7F0002;
                font-size: 13.5px;
                font-weight: 700;
            }
            QPushButton#saveBtn:hover { background-color: #9c0b24; }

            QCheckBox { color: #e5e5e8; font-size: 12.5px; font-weight: 600; spacing: 10px; }
            QLabel#checkboxHint { color: #86868c; font-size: 11px; font-weight: 400; margin-left: 28px; }

            QScrollArea { border: none; background: transparent; }
            QScrollBar:vertical { border: none; background: transparent; width: 8px; margin: 0; }
            QScrollBar::handle:vertical { background: #333338; min-height: 24px; border-radius: 4px; }
            QScrollBar::handle:vertical:hover { background: #48484f; }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }
        """)

        self.path_inputs = {}

        outer_layout = QVBoxLayout(self)
        outer_layout.setContentsMargins(24, 22, 24, 22)
        outer_layout.setSpacing(16)

        # ---- Header ------------------------------------------------------
        header = QLabel("Settings")
        header.setObjectName("dialogHeader")
        subheader = QLabel("Configure where this quiet background organizer watches and routes your files.")
        subheader.setObjectName("dialogSubheader")
        outer_layout.addWidget(header)
        outer_layout.addWidget(subheader)

        # Everything below the header scrolls as one column, so the window
        # itself stays a fixed, predictable size regardless of how many
        # routing categories exist.
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll_widget = QWidget()
        scroll_widget.setObjectName("scrollWidget")
        main_layout = QVBoxLayout(scroll_widget)
        main_layout.setContentsMargins(0, 0, 4, 0)
        main_layout.setSpacing(14)

        # ---- Card: Watched Folders ----------------------------------------
        watch_card, watch_layout = self._card()
        watch_layout.addWidget(self._section_title("Watched Folders"))
        watch_layout.addWidget(self._section_hint("FileOrganizer monitors these folders and sorts new files automatically."))

        watch_row = QHBoxLayout()
        watch_row.setSpacing(10)
        self.list_widget = QListWidget()
        self.list_widget.setFixedHeight(76)
        self.list_widget.addItems(self.config.watch_folders)
        watch_row.addWidget(self.list_widget)

        watch_btn_col = QVBoxLayout()
        watch_btn_col.setSpacing(8)
        btn_add = QPushButton("Add")
        btn_add.clicked.connect(self.add_watch_folder)
        btn_rem = QPushButton("Remove")
        btn_rem.setObjectName("secondaryBtn")
        btn_rem.clicked.connect(self.remove_watch_folder)
        watch_btn_col.addWidget(btn_add)
        watch_btn_col.addWidget(btn_rem)
        watch_btn_col.addStretch()
        watch_row.addLayout(watch_btn_col)
        watch_layout.addLayout(watch_row)
        main_layout.addWidget(watch_card)

        # ---- Card: Sorting Behavior ----------------------------------------
        behavior_card, behavior_layout = self._card()
        behavior_layout.addWidget(self._section_title("Sorting Behavior"))

        self.chk_ext = QCheckBox("Organize into exact file-type folders")
        self.chk_ext.setChecked(self.config.sort_by_extension)
        behavior_layout.addWidget(self.chk_ext)
        behavior_layout.addWidget(self._checkbox_hint("e.g. PDF/, DOCX/, ZIP/ instead of one general folder per category"))

        self.chk_chrono = QCheckBox("Enable chronological sub-folders")
        self.chk_chrono.setChecked(self.config.use_chronological)
        behavior_layout.addWidget(self.chk_chrono)
        behavior_layout.addWidget(self._checkbox_hint("Adds a Year/Month sub-folder inside each destination"))

        self.btn_scan = QPushButton("Smart Scan System for Existing Destinations")
        self.btn_scan.setObjectName("scanBtn")
        self.btn_scan.clicked.connect(self.run_smart_scan)
        behavior_layout.addWidget(self.btn_scan)
        main_layout.addWidget(behavior_card)

        # ---- Card: File Handling -------------------------------------------
        handling_card, handling_layout = self._card()
        handling_layout.addWidget(self._section_title("File Handling"))
        handling_layout.addWidget(self._section_hint("Safety rules applied before a file is moved."))

        duplicate_row = QHBoxLayout()
        duplicate_row.setSpacing(10)
        duplicate_label = self._field_label("Duplicate files")
        duplicate_label.setFixedWidth(170)
        self.combo_duplicate = WheelSafeComboBox()
        self.combo_duplicate.addItem("Rename the new file (keep both)", "rename")
        self.combo_duplicate.addItem("Skip the new file", "skip")
        self.combo_duplicate.addItem("Overwrite the existing file", "overwrite")
        duplicate_index = self.combo_duplicate.findData(self.config.duplicate_policy)
        self.combo_duplicate.setCurrentIndex(max(0, duplicate_index))
        duplicate_row.addWidget(duplicate_label)
        duplicate_row.addWidget(self.combo_duplicate, 1)
        handling_layout.addLayout(duplicate_row)

        age_row = QHBoxLayout()
        age_row.setSpacing(10)
        age_label = self._field_label("Wait before moving")
        age_label.setFixedWidth(170)
        self.spin_age = WheelSafeSpinBox()
        self.spin_age.setRange(0, 300)
        self.spin_age.setSuffix(" seconds")
        self.spin_age.setValue(self.config.min_file_age_seconds)
        age_row.addWidget(age_label)
        age_row.addWidget(self.spin_age)
        age_row.addStretch()
        handling_layout.addLayout(age_row)

        self.chk_hidden = QCheckBox("Skip hidden and system files")
        self.chk_hidden.setChecked(self.config.ignore_hidden)
        handling_layout.addWidget(self.chk_hidden)
        handling_layout.addWidget(self._checkbox_hint("Also skips hidden and system files, symlinks, and dot-prefixed files"))

        self.chk_cloud = QCheckBox("Skip OneDrive/cloud-only files")
        self.chk_cloud.setChecked(self.config.skip_cloud_only)
        self.chk_cloud.setToolTip(
            "Leaves files that are only in the cloud untouched. Reading or "
            "copying a placeholder can download it."
        )
        handling_layout.addWidget(self.chk_cloud)
        handling_layout.addWidget(
            self._checkbox_hint(
                "Prevents cloud placeholders from being downloaded. Turn off "
                "only if you want the app to hydrate them."
            )
        )

        handling_layout.addWidget(self._field_label("Ignore patterns"))
        self.txt_ignore_patterns = QLineEdit()
        self.txt_ignore_patterns.setText(", ".join(self.config.ignore_patterns))
        self.txt_ignore_patterns.setPlaceholderText("*.tmp, ~$*, desktop.ini")
        handling_layout.addWidget(self.txt_ignore_patterns)
        handling_layout.addWidget(self._checkbox_hint("Comma-separated glob patterns matched against file names"))
        main_layout.addWidget(handling_card)

        # ---- Card: Custom File Types ---------------------------------------
        file_types_card, file_types_layout = self._card()
        file_types_layout.addWidget(self._section_title("Custom File Types"))
        file_types_layout.addWidget(
            self._section_hint(
                "Optional overrides for the built-in extension table. Add one "
                "rule per line, for example '.psd = Images' or "
                "'.json = Documents'."
            )
        )
        self.txt_extension_map = QPlainTextEdit()
        self.txt_extension_map.setFixedHeight(96)
        self.txt_extension_map.setPlaceholderText(
            ".psd = Images\n.json = Documents"
        )
        self.txt_extension_map.setPlainText(
            "\n".join(
                f"{extension} = {category}"
                for extension, category in sorted(
                    self.config.extension_map.items()
                )
            )
        )
        file_types_layout.addWidget(self.txt_extension_map)
        file_types_layout.addWidget(
            self._checkbox_hint(
                "Extensions are case-insensitive; the leading dot is optional."
            )
        )
        main_layout.addWidget(file_types_card)

        # ---- Card: Dashboard Link ----------------------------------------
        dashboard_card, dashboard_layout = self._card()
        dashboard_layout.addWidget(self._section_title("FreelanceDashboard Link"))
        dashboard_layout.addWidget(self._section_hint("Optional - matches organized files to projects/clients in freelance.db"))

        db_row = QHBoxLayout()
        db_row.setSpacing(10)
        self.txt_db_path = QLineEdit()
        self.txt_db_path.setText(self.config.dashboard_db_path)
        self.txt_db_path.setPlaceholderText("Path to freelance.db")
        db_row.addWidget(self.txt_db_path)
        btn_db_browse = QPushButton("Browse")
        btn_db_browse.setObjectName("secondaryBtn")
        btn_db_browse.setFixedWidth(90)
        btn_db_browse.clicked.connect(self.browse_dashboard_db)
        db_row.addWidget(btn_db_browse)
        dashboard_layout.addLayout(db_row)
        dashboard_layout.addWidget(
            self._checkbox_hint(
                "Keep freelance.db outside OneDrive or another sync folder "
                "when possible; two apps writing a live database can create "
                "sync conflicts."
            )
        )
        main_layout.addWidget(dashboard_card)

        # ---- Card: Startup & Diagnostics ----------------------------------------
        startup_card, startup_layout = self._card()
        startup_layout.addWidget(self._section_title("Startup & Diagnostics"))

        self.chk_startup = QCheckBox("Launch automatically when Windows starts")
        if self._startup_available:
            self.chk_startup.setChecked(self._initial_startup_checked)
            startup_layout.addWidget(self.chk_startup)
            startup_layout.addWidget(self._checkbox_hint("Runs silently in the tray at login - no console window"))
            if self._initial_startup_checked and not self._startup_target_matches:
                startup_layout.addWidget(self._checkbox_hint(
                    "The current startup entry points at a different copy of the app. "
                    "Save updates the startup entry."
                ))
        else:
            self.chk_startup.setChecked(False)
            self.chk_startup.setEnabled(False)
            startup_layout.addWidget(self.chk_startup)
            startup_layout.addWidget(self._checkbox_hint("Only available on Windows"))

        logs_row = QHBoxLayout()
        logs_row.setSpacing(10)
        logs_hint = self._section_hint("Errors and file moves are written to fileorganizer.log")
        btn_view_logs = QPushButton("View Logs")
        btn_view_logs.setObjectName("secondaryBtn")
        btn_view_logs.setFixedWidth(120)
        btn_view_logs.clicked.connect(self.view_logs)
        logs_row.addWidget(logs_hint, stretch=1)
        logs_row.addWidget(btn_view_logs)
        startup_layout.addLayout(logs_row)
        main_layout.addWidget(startup_card)

        # ---- Card: Custom Destinations ----------------------------------------
        routing_card, routing_layout = self._card()
        routing_layout.addWidget(self._section_title("Custom Destinations"))
        routing_layout.addWidget(self._section_hint("Leave a category blank to sort it locally inside the watched folder."))

        for i, cat in enumerate(CATEGORIES_LIST):
            if i > 0:
                divider = QFrame()
                divider.setFixedHeight(1)
                divider.setStyleSheet("background-color: #232328; border: none;")
                routing_layout.addWidget(divider)

            row = QHBoxLayout()
            row.setSpacing(10)
            lbl = QLabel(cat)
            lbl.setObjectName("fieldLabel")
            lbl.setFixedWidth(100)

            txt = QLineEdit()
            txt.setText(self.config.routing_map.get(cat, ""))
            txt.setPlaceholderText("Sort locally")
            self.path_inputs[cat] = txt

            btn = QPushButton("Browse")
            btn.setObjectName("secondaryBtn")
            btn.setFixedWidth(90)
            btn.clicked.connect(lambda checked, c=cat, t=txt: self.browse_category(c, t))

            row.addWidget(lbl)
            row.addWidget(txt)
            row.addWidget(btn)
            routing_layout.addLayout(row)

        main_layout.addWidget(routing_card)
        main_layout.addStretch()

        scroll.setWidget(scroll_widget)
        outer_layout.addWidget(scroll)

        self.btn_save = QPushButton("Save & Apply")
        self.btn_save.setObjectName("saveBtn")
        self.btn_save.setFixedHeight(46)
        self.btn_save.clicked.connect(self.save_and_close)
        outer_layout.addWidget(self.btn_save)

    # ---- Style helpers ----------------------------------------------------
    def _card(self) -> tuple[QFrame, QVBoxLayout]:
        frame = QFrame()
        frame.setObjectName("card")
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)
        return frame, layout

    def _section_title(self, text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setObjectName("sectionTitle")
        return lbl

    def _section_hint(self, text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setObjectName("sectionHint")
        lbl.setWordWrap(True)
        return lbl

    def _field_label(self, text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setObjectName("fieldLabel")
        return lbl

    def _checkbox_hint(self, text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setObjectName("checkboxHint")
        lbl.setWordWrap(True)
        return lbl

    def _watch_folder_texts(self) -> list[str]:
        texts = []
        for index in range(self.list_widget.count()):
            item = self.list_widget.item(index)
            if item is not None:
                texts.append(item.text())
        return texts

    def add_watch_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Select Folder to Watch")
        if not folder:
            return
        folder = normalize_path(folder)
        if folder not in self._watch_folder_texts():
            self.list_widget.addItem(folder)

    def remove_watch_folder(self) -> None:
        for item in self.list_widget.selectedItems():
            self.list_widget.takeItem(self.list_widget.row(item))

    def run_smart_scan(self) -> None:
        documents = QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.DocumentsLocation
        )
        pictures = QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.PicturesLocation
        )
        videos = QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.MoviesLocation
        )
        music = QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.MusicLocation
        )

        scan_targets = {
            "Documents": documents,
            "Spreadsheets": documents,
            "Presentations": documents,
            "Archives": documents,
            "Images": pictures,
            "Videos": videos,
            "Audio": music,
        }

        found_matches: dict[str, str] = {}
        for category, path in scan_targets.items():
            if not path:
                continue
            normalized = normalize_path(path)
            if (
                Path(normalized).is_dir()
                and not self.path_inputs[category].text().strip()
            ):
                found_matches.setdefault(category, normalized)

        if found_matches:
            dialog = ScanResultsDialog(found_matches, self)
            if dialog.exec():
                selected = dialog.selected_results
                if selected:
                    for category, path in selected.items():
                        self.path_inputs[category].setText(path)

                    self.btn_scan.setText("Scan Complete: Destinations Applied")
                    self.btn_scan.setStyleSheet("background-color: #2e7d32; color: white;")
                else:
                    self.btn_scan.setText("Scan Complete: No changes applied.")
        else:
            self.btn_scan.setText("Scan Complete: No standard folders found.")

    def browse_category(self, category: str, line_edit: QLineEdit) -> None:
        folder = QFileDialog.getExistingDirectory(self, f"Select Destination for {category}")
        if folder:
            line_edit.setText(normalize_path(folder))

    def browse_dashboard_db(self) -> None:
        file_path, _ = QFileDialog.getOpenFileName(self, "Select freelance.db", "", "SQLite Database (*.db)")
        if file_path:
            self.txt_db_path.setText(normalize_path(file_path))

    def view_logs(self) -> None:
        if not os.path.exists(LOG_PATH):
            QMessageBox.information(self, "No Logs Yet", "No log entries have been written yet. This appears once the watcher records its first event.")
            return
        try:
            os.startfile(LOG_PATH)
        except OSError as e:
            QMessageBox.warning(self, "Couldn't Open Log", f"Could not open the log file automatically.\n\nLocation: {LOG_PATH}\nError: {e}")

    def save_and_close(self) -> None:
        extension_errors = parse_extension_map(
            self.txt_extension_map.toPlainText()
        )[1]
        routing_map = {
            cat: normalize_path(txt.text().strip())
            for cat, txt in self.path_inputs.items()
            if txt.text().strip()
        }
        if self._validation_worker is not None:
            return

        watch_folders = [
            normalize_path(text) for text in self._watch_folder_texts()
        ]
        dashboard_path = (
            normalize_path(self.txt_db_path.text())
            if self.txt_db_path.text().strip()
            else ""
        )
        if extension_errors:
            sections = []
            if extension_errors:
                sections.append("File types:\n" + "\n".join(extension_errors))
            QMessageBox.warning(
                self,
                "Invalid Settings",
                "Fix these settings before saving:\n\n" + "\n\n".join(sections),
            )
            return

        self.setEnabled(False)
        self.btn_save.setEnabled(False)
        self.btn_save.setText("Checking folders...")
        self._validation_worker = ValidationWorker(
            routing_map, watch_folders, dashboard_path
        )
        self._validation_worker.completed.connect(self._validation_completed)
        self._validation_worker.finished.connect(self._validation_worker_finished)
        self._validation_worker.start()

    def _validation_completed(
        self, result: tuple[list[str], list[str]]
    ) -> None:
        self._validation_result = result

    def _validation_worker_finished(self) -> None:
        worker = self._validation_worker
        if worker is not None:
            worker.wait()
        self._validation_worker = None
        result = self._validation_result
        self._validation_result = None
        if result is not None:
            destination_errors, watch_errors = result
            if destination_errors or watch_errors:
                sections = []
                if watch_errors:
                    sections.append("Watch folders:\n" + "\n".join(watch_errors))
                if destination_errors:
                    sections.append("Destinations:\n" + "\n".join(destination_errors))
                QMessageBox.warning(
                    self,
                    "Invalid Folders",
                    "Fix these paths before saving:\n\n" + "\n\n".join(sections),
                )
            else:
                self._apply_validated_settings()
        else:
            QMessageBox.warning(
                self,
                "Validation Failed",
                "The folder check did not finish, so the settings were not "
                "saved. Try again or review the log for details.",
            )
        self.setEnabled(True)
        self.btn_save.setEnabled(True)
        self.btn_save.setText("Save & Apply")

    def reject(self) -> None:
        if self._validation_worker is not None:
            return
        super().reject()

    def _apply_validated_settings(self) -> None:
        ignore_patterns = [
            pattern.strip()
            for pattern in self.txt_ignore_patterns.text().split(",")
            if pattern.strip()
        ]
        extension_map, _extension_errors = parse_extension_map(
            self.txt_extension_map.toPlainText()
        )
        routing_map = {
            cat: normalize_path(txt.text().strip())
            for cat, txt in self.path_inputs.items()
            if txt.text().strip()
        }
        dashboard_path = (
            normalize_path(self.txt_db_path.text())
            if self.txt_db_path.text().strip()
            else ""
        )
        watch_folders = [normalize_path(text) for text in self._watch_folder_texts()]

        self.config = replace(
            self.config,
            watch_folders=list(dict.fromkeys(watch_folders)),
            routing_map=routing_map,
            extension_map=extension_map,
            use_chronological=self.chk_chrono.isChecked(),
            sort_by_extension=self.chk_ext.isChecked(),
            dashboard_db_path=dashboard_path,
            duplicate_policy=self.combo_duplicate.currentData() or "rename",
            min_file_age_seconds=self.spin_age.value(),
            ignore_hidden=self.chk_hidden.isChecked(),
            skip_cloud_only=self.chk_cloud.isChecked(),
            ignore_patterns=ignore_patterns,
        )

        if self._startup_available:
            desired_startup = self.chk_startup.isChecked()
            startup_already_correct = (
                desired_startup == self._initial_startup_checked
                and (not desired_startup or self._startup_target_matches)
            )
            if not startup_already_correct:
                if desired_startup:
                    if not startup_manager.enable_startup(STARTUP_TARGET):
                        logger.warning("Failed to enable startup registry entry")
                        QMessageBox.warning(
                            self,
                            "Startup Failed",
                            "Could not update the Windows registry to enable "
                            "auto-start. Check your permissions.",
                        )
                        self.chk_startup.setChecked(False)
                        return
                else:
                    if not startup_manager.disable_startup():
                        logger.warning("Failed to disable startup registry entry")
                        QMessageBox.warning(
                            self,
                            "Startup Failed",
                            "Could not update the Windows registry to disable "
                            "auto-start. Check your permissions.",
                        )
                        self.chk_startup.setChecked(True)
                        return
                self._initial_startup_checked = desired_startup

        self.accept()
