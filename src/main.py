import os
import sys
import tempfile
from dataclasses import replace
from pathlib import Path

from PyQt6.QtCore import QLockFile, QThread, pyqtSignal
from PyQt6.QtGui import QAction, QIcon
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

import startup_manager
from app_paths import (
    config_path,
    history_path,
    migrate_legacy_data,
    resource_path,
)
from background_watcher import BackgroundWatcher
from config_store import load_config as load_app_config
from config_store import save_config as save_app_config
from history import MoveHistory
from history_dialog import HistoryDialog
from logger_setup import LOG_PATH, get_logger

logger = get_logger()

SRC_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(SRC_DIR)
CONFIG_PATH = str(config_path())
HISTORY_PATH = str(history_path())
ICON_PATH = resource_path("assets/FileOrganizerStealth.png")
TRAY_ICON_PATH = resource_path("assets/tray_icon.png")
MAIN_PY_PATH = os.path.join(SRC_DIR, "main.py")
STARTUP_TARGET = startup_manager.launch_target(MAIN_PY_PATH)

CATEGORIES_LIST = [
    "Images", "Documents", "Spreadsheets", "Presentations",
    "Code", "Archives", "Videos", "Audio", "Executables", "Fonts", "Others"
]


def load_icon(*paths):
    """Return the first icon that exists, or an empty QIcon."""
    for path in paths:
        if os.path.exists(path):
            return QIcon(path)
    return QIcon()


def instance_lock_path():
    """Return a per-user path for the single-instance lock file."""
    base = os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()
    folder = os.path.join(base, "FileOrganizerStealth")
    try:
        os.makedirs(folder, exist_ok=True)
    except OSError:
        folder = tempfile.gettempdir()
    return os.path.join(folder, "app.lock")


class ScanResultsDialog(QDialog):
    def __init__(self, matches, parent=None):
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

        self.selected_results = {}
        self.checkboxes = {}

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

    def apply_selections(self):
        self.selected_results = {cat: path for cat, (chk, path) in self.checkboxes.items() if chk.isChecked()}
        self.accept()

class SettingsWindow(QDialog):
    def __init__(self, config, parent=None):
        super().__init__(parent)
        self.config = config
        self.setWindowTitle("FileOrganizerStealth - Settings")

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
            QLineEdit:focus, QListWidget:focus, QComboBox:focus, QSpinBox:focus {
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
        subheader = QLabel("Configure where FileOrganizerStealth watches and routes your files.")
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
        watch_layout.addWidget(self._section_hint("FileOrganizerStealth monitors these folders and sorts new files automatically."))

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
        self.combo_duplicate = QComboBox()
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
        self.spin_age = QSpinBox()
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
        handling_layout.addWidget(self._checkbox_hint("Also skips symlinks and files starting with a dot"))

        handling_layout.addWidget(self._field_label("Ignore patterns"))
        self.txt_ignore_patterns = QLineEdit()
        self.txt_ignore_patterns.setText(", ".join(self.config.ignore_patterns))
        self.txt_ignore_patterns.setPlaceholderText("*.tmp, ~$*, desktop.ini")
        handling_layout.addWidget(self.txt_ignore_patterns)
        handling_layout.addWidget(self._checkbox_hint("Comma-separated glob patterns matched against file names"))
        main_layout.addWidget(handling_card)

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
        main_layout.addWidget(dashboard_card)

        # ---- Card: Startup & Diagnostics ----------------------------------------
        startup_card, startup_layout = self._card()
        startup_layout.addWidget(self._section_title("Startup & Diagnostics"))

        self.chk_startup = QCheckBox("Launch automatically when Windows starts")
        if startup_manager.is_available():
            self.chk_startup.setChecked(startup_manager.is_startup_enabled())
            startup_layout.addWidget(self.chk_startup)
            startup_layout.addWidget(self._checkbox_hint("Runs silently in the tray at login - no console window"))
        else:
            self.chk_startup.setChecked(False)
            self.chk_startup.setEnabled(False)
            startup_layout.addWidget(self.chk_startup)
            startup_layout.addWidget(self._checkbox_hint("Only available on Windows"))

        logs_row = QHBoxLayout()
        logs_row.setSpacing(10)
        logs_hint = self._section_hint("Errors and file moves are written to stealth_organizer.log")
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
    def _card(self):
        frame = QFrame()
        frame.setObjectName("card")
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)
        return frame, layout

    def _section_title(self, text):
        lbl = QLabel(text)
        lbl.setObjectName("sectionTitle")
        return lbl

    def _section_hint(self, text):
        lbl = QLabel(text)
        lbl.setObjectName("sectionHint")
        lbl.setWordWrap(True)
        return lbl

    def _field_label(self, text):
        lbl = QLabel(text)
        lbl.setObjectName("fieldLabel")
        return lbl

    def _checkbox_hint(self, text):
        lbl = QLabel(text)
        lbl.setObjectName("checkboxHint")
        lbl.setWordWrap(True)
        return lbl

    def add_watch_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "Select Folder to Watch")
        if folder and folder not in [self.list_widget.item(i).text() for i in range(self.list_widget.count())]:
            self.list_widget.addItem(folder)

    def remove_watch_folder(self):
        for item in self.list_widget.selectedItems():
            self.list_widget.takeItem(self.list_widget.row(item))

    def run_smart_scan(self):
        home = Path.home()

        # Added Archives to the scanner so it actually picks up your ZIP folder
        scan_targets = {
            "Documents": [home / "OneDrive" / "Documents", home / "Documents"],
            "Images": [home / "OneDrive" / "Pictures", home / "Pictures"],
            "Videos": [home / "OneDrive" / "Videos", home / "Videos"],
            "Audio": [home / "OneDrive" / "Music", home / "Music"],
            "Code": [home / "OneDrive" / "Documents" / "VS code", home / "Documents" / "VS code"],
            "Spreadsheets": [home / "OneDrive" / "Documents", home / "Documents"],
            "Presentations": [home / "OneDrive" / "Documents", home / "Documents"],
            "Archives": [home / "OneDrive" / "Documents", home / "Documents"]
        }

        found_matches = {}
        for cat, paths in scan_targets.items():
            for p in paths:
                if p.exists() and not self.path_inputs[cat].text():
                    if cat not in found_matches:
                        found_matches[cat] = str(p)
                    break

        if found_matches:
            dialog = ScanResultsDialog(found_matches, self)
            if dialog.exec():
                selected = dialog.selected_results
                if selected:
                    for cat, path in selected.items():
                        self.path_inputs[cat].setText(path)

                    self.chk_ext.setChecked(True)
                    self.btn_scan.setText("Scan Complete: Destinations Applied")
                    self.btn_scan.setStyleSheet("background-color: #2e7d32; color: white;")
                else:
                    self.btn_scan.setText("Scan Complete: No changes applied.")
        else:
            self.btn_scan.setText("Scan Complete: No standard folders found.")

    def browse_category(self, category, line_edit):
        folder = QFileDialog.getExistingDirectory(self, f"Select Destination for {category}")
        if folder:
            line_edit.setText(folder)

    def browse_dashboard_db(self):
        file_path, _ = QFileDialog.getOpenFileName(self, "Select freelance.db", "", "SQLite Database (*.db)")
        if file_path:
            self.txt_db_path.setText(file_path)

    def view_logs(self):
        if not os.path.exists(LOG_PATH):
            QMessageBox.information(self, "No Logs Yet", "No log entries have been written yet. This appears once the watcher records its first event.")
            return
        try:
            os.startfile(LOG_PATH)
        except OSError as e:
            QMessageBox.warning(self, "Couldn't Open Log", f"Could not open the log file automatically.\n\nLocation: {LOG_PATH}\nError: {e}")

    def save_and_close(self):
        ignore_patterns = [
            pattern.strip()
            for pattern in self.txt_ignore_patterns.text().split(",")
            if pattern.strip()
        ]
        self.config = replace(
            self.config,
            watch_folders=[
                self.list_widget.item(i).text()
                for i in range(self.list_widget.count())
            ],
            routing_map={
                cat: txt.text().strip()
                for cat, txt in self.path_inputs.items()
                if txt.text().strip()
            },
            use_chronological=self.chk_chrono.isChecked(),
            sort_by_extension=self.chk_ext.isChecked(),
            dashboard_db_path=self.txt_db_path.text().strip(),
            duplicate_policy=self.combo_duplicate.currentData() or "rename",
            min_file_age_seconds=self.spin_age.value(),
            ignore_hidden=self.chk_hidden.isChecked(),
            ignore_patterns=ignore_patterns,
        )

        if startup_manager.is_available():
            if self.chk_startup.isChecked():
                if not startup_manager.enable_startup(STARTUP_TARGET):
                    logger.warning("Failed to enable startup registry entry")
                    QMessageBox.warning(self, "Startup Failed", "Could not update the Windows registry to enable auto-start. Check your permissions.")
                    self.chk_startup.setChecked(False)
            else:
                if not startup_manager.disable_startup():
                    logger.warning("Failed to disable startup registry entry")
                    QMessageBox.warning(self, "Startup Failed", "Could not update the Windows registry to disable auto-start. Check your permissions.")
                    self.chk_startup.setChecked(True)

        self.accept()

class WatcherThread(QThread):
    # Emitted from the background thread whenever a file is organized and
    # matched to a dashboard project/client. Qt signals are thread-safe to
    # emit from any thread; connect() in the GUI thread handles the marshal.
    file_organized = pyqtSignal(str)

    def __init__(self, config, history=None):
        super().__init__()
        self.watcher = BackgroundWatcher(
            config,
            history=history,
            on_file_organized=self.file_organized.emit,
        )

    def run(self):
        self.watcher.start_watching()

    def scan_now(self):
        self.watcher.wake()

    def stop(self):
        self.watcher.stop()
        self.quit()
        self.wait()


class StealthOrganizer:
    def __init__(self, app=None):
        self.app = app or QApplication.instance() or QApplication(sys.argv)
        self.app.setApplicationName("FileOrganizerStealth")
        self.app.setApplicationDisplayName("FileOrganizerStealth")
        self.app.setQuitOnLastWindowClosed(False)

        self.app.setWindowIcon(load_icon(ICON_PATH))

        self.thread = None
        self.is_paused = False
        self.config = self.load_config()
        self.history = MoveHistory(HISTORY_PATH)
        logger.info("FileOrganizerStealth starting up")

        self.init_tray()

        if self.config.watch_folders:
            self.start_watching()
        else:
            self.open_settings()

    def load_config(self):
        return load_app_config(CONFIG_PATH)

    def save_config(self, config):
        save_app_config(CONFIG_PATH, config)

    def init_tray(self):
        self.tray = QSystemTrayIcon()
        self.tray.setIcon(load_icon(TRAY_ICON_PATH, ICON_PATH))

        self.menu = QMenu()
        self.status_action = QAction("Idle")
        self.status_action.setEnabled(False)
        self.menu.addAction(self.status_action)
        self.menu.addSeparator()

        self.pause_action = QAction("Pause Watching")
        self.pause_action.triggered.connect(self.toggle_pause)
        self.menu.addAction(self.pause_action)

        self.scan_action = QAction("Scan Now")
        self.scan_action.triggered.connect(self.scan_now)
        self.menu.addAction(self.scan_action)
        self.menu.addSeparator()

        self.history_action = QAction("Move History...")
        self.history_action.triggered.connect(self.open_history)
        self.menu.addAction(self.history_action)

        self.settings_action = QAction("Settings")
        self.settings_action.triggered.connect(self.open_settings)
        self.menu.addAction(self.settings_action)

        self.logs_action = QAction("Open Logs")
        self.logs_action.triggered.connect(self.open_logs)
        self.menu.addAction(self.logs_action)
        self.menu.addSeparator()

        self.quit_action = QAction("Quit Organizer")
        self.quit_action.triggered.connect(self.quit_app)
        self.menu.addAction(self.quit_action)

        self.tray.setContextMenu(self.menu)
        self.update_tray_state()
        self.tray.show()

    def update_tray_state(self):
        folder_count = len(self.config.watch_folders)

        if folder_count and not self.is_paused:
            noun = "folder" if folder_count == 1 else "folders"
            self.status_action.setText(f"Watching {folder_count} {noun}")
            self.tray.setToolTip(
                f"FileOrganizerStealth Active\nWatching {folder_count} {noun}"
            )
            self.pause_action.setText("Pause Watching")
            self.pause_action.setEnabled(True)
            self.scan_action.setEnabled(True)
        elif folder_count and self.is_paused:
            self.status_action.setText("Paused")
            self.tray.setToolTip("FileOrganizerStealth (Paused)")
            self.pause_action.setText("Resume Watching")
            self.pause_action.setEnabled(True)
            self.scan_action.setEnabled(False)
        else:
            self.status_action.setText("Idle - no watched folders")
            self.tray.setToolTip("FileOrganizerStealth (Idle)")
            self.pause_action.setText("Pause Watching")
            self.pause_action.setEnabled(False)
            self.scan_action.setEnabled(False)

    def open_settings(self):
        dialog = SettingsWindow(self.config, self)
        if dialog.exec():
            self.config = dialog.config

            try:
                self.save_config(self.config)
            except (OSError, TypeError, ValueError) as e:
                logger.error(f"Failed to save config '{CONFIG_PATH}': {e}")
                QMessageBox.warning(
                    self,
                    "Could Not Save Settings",
                    f"Your settings are active for this session, but couldn't be written to:\n{CONFIG_PATH}\n\nError: {e}",
                )

            self.start_watching()

    def start_watching(self):
        if self.thread:
            self.thread.stop()
        self.thread = None
        self.is_paused = False

        if not self.config.watch_folders:
            self.update_tray_state()
            return

        self.thread = WatcherThread(self.config, self.history)
        self.thread.file_organized.connect(self.show_organize_alert)
        self.thread.start()
        self.update_tray_state()

        count = len(self.config.watch_folders)
        noun = "folder" if count == 1 else "folders"
        self.tray.showMessage(
            "FileOrganizerStealth Active",
            f"Silently organizing {count} {noun}",
            QSystemTrayIcon.MessageIcon.Information,
            2000,
        )

    def toggle_pause(self):
        if self.is_paused:
            self.resume_watching()
        else:
            self.pause_watching()

    def pause_watching(self):
        if not self.config.watch_folders:
            return
        if self.thread:
            self.thread.stop()
        self.thread = None
        self.is_paused = True
        self.update_tray_state()
        self.tray.showMessage(
            "FileOrganizerStealth",
            "Watching paused. Files will stay where they are.",
            QSystemTrayIcon.MessageIcon.Information,
            2000,
        )

    def resume_watching(self):
        if not self.is_paused:
            return
        self.is_paused = False
        self.start_watching()

    def scan_now(self):
        if self.thread and self.thread.isRunning():
            self.thread.scan_now()
            self.tray.showMessage(
                "FileOrganizerStealth",
                "Scanning watched folders now.",
                QSystemTrayIcon.MessageIcon.Information,
                1500,
            )

    def open_history(self):
        HistoryDialog(self.history, self).exec()

    def open_logs(self):
        if not os.path.exists(LOG_PATH):
            self.tray.showMessage(
                "FileOrganizerStealth",
                "No log entries have been written yet.",
                QSystemTrayIcon.MessageIcon.Information,
                2000,
            )
            return
        try:
            os.startfile(LOG_PATH)
        except OSError as e:
            self.tray.showMessage(
                "FileOrganizerStealth",
                f"Could not open the log file:\n{e}",
                QSystemTrayIcon.MessageIcon.Warning,
                3000,
            )

    def show_organize_alert(self, message):
        self.tray.showMessage(
            "Stealth Organizer",
            f"Organized: {message}",
            QSystemTrayIcon.MessageIcon.Information,
            3000,
        )

    def quit_app(self):
        logger.info("FileOrganizerStealth shutting down")
        if self.thread:
            self.thread.stop()
        self.thread = None
        self.tray.hide()
        self.app.quit()


def main():
    try:
        migrated = migrate_legacy_data(PROJECT_ROOT)
    except OSError as e:
        logger.warning(f"Could not migrate legacy project data: {e}")
    else:
        if migrated:
            logger.info(f"Migrated legacy files to AppData: {', '.join(migrated)}")

    app = QApplication(sys.argv)
    app.setApplicationName("FileOrganizerStealth")
    app.setApplicationDisplayName("FileOrganizerStealth")
    app.setQuitOnLastWindowClosed(False)
    app.setWindowIcon(load_icon(ICON_PATH))

    lock = QLockFile(instance_lock_path())
    if not lock.tryLock(100):
        QMessageBox.information(
            None,
            "FileOrganizerStealth",
            "FileOrganizerStealth is already running.",
        )
        return 1

    try:
        StealthOrganizer(app)
        return app.exec()
    finally:
        lock.unlock()


if __name__ == "__main__":
    sys.exit(main())
