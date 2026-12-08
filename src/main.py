import contextlib
import ctypes
import faulthandler
import os
import sys
import tempfile
import threading
from dataclasses import replace
from pathlib import Path

from PyQt6.QtCore import QLockFile, QStandardPaths, Qt, QThread, pyqtSignal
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
from ai_sorter import sort_folder
from app_paths import (
    config_path,
    history_path,
    migrate_legacy_data,
    resource_path,
)
from background_watcher import BackgroundWatcher
from config_store import consume_load_warning
from config_store import load_config as load_app_config
from config_store import save_config as save_app_config
from dashboard_bridge import DashboardBridge
from destination_safety import (
    filter_routing_map,
    normalize_path,
    validate_destination,
    validate_watch_folder,
)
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
MUTEX_NAME = "FileOrganizerStealthSingleInstance"

_mutex_handle = None
_faulthandler_stream = None


class _WheelGuard:
    """Let a combo/spin box change only after it has been clicked.

    Scrolling over an unfocused control used to silently change the duplicate
    policy (including to Overwrite), which became permanent on Save.
    """

    def _init_wheel_guard(self):
        self._wheel_enabled = False
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def mousePressEvent(self, event):
        self._wheel_enabled = True
        super().mousePressEvent(event)

    def focusOutEvent(self, event):
        self._wheel_enabled = False
        super().focusOutEvent(event)

    def wheelEvent(self, event):
        if self._wheel_enabled:
            super().wheelEvent(event)
        else:
            event.ignore()


class WheelSafeComboBox(_WheelGuard, QComboBox):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._init_wheel_guard()


class WheelSafeSpinBox(_WheelGuard, QSpinBox):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._init_wheel_guard()


def install_exception_hooks():
    """Log unhandled GUI/thread exceptions and low-level crashes."""
    global _faulthandler_stream
    if _faulthandler_stream is None:
        _faulthandler_stream = open(LOG_PATH, "a", encoding="utf-8")  # noqa: SIM115
        faulthandler.enable(file=_faulthandler_stream, all_threads=True)

    def handle_exception(exc_type, exc_value, traceback):
        logger.critical(
            "Unhandled exception",
            exc_info=(exc_type, exc_value, traceback),
        )

    def handle_thread_exception(args):
        logger.critical(
            "Unhandled exception in thread %s",
            args.thread.name if args.thread else "<unknown>",
            exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
        )

    sys.excepthook = handle_exception
    threading.excepthook = handle_thread_exception


def _kernel32():
    """Return a kernel32 handle with correct 64-bit HANDLE signatures."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_bool,
        ctypes.c_wchar_p,
    ]
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_bool
    return kernel32


def acquire_instance_mutex():
    """Create the named mutex the Inno Setup installer uses as AppMutex."""
    global _mutex_handle
    if os.name != "nt" or _mutex_handle is not None:
        return True
    kernel32 = _kernel32()
    handle = kernel32.CreateMutexW(None, False, MUTEX_NAME)
    if not handle:
        return True
    ERROR_ALREADY_EXISTS = 183
    if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(handle)
        return False
    _mutex_handle = handle
    return True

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

class PreviewDialog(QDialog):
    """Show what the first scan of a newly watched folder would move."""

    def __init__(self, planned_actions, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Preview Existing Files")
        self.setMinimumSize(700, 480)
        self.choice = "leave"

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
            f"{count} {noun} already in this folder would be organized. "
            "Choose whether to move those existing files or only organize "
            "files that arrive from now on."
        )
        subtitle.setObjectName("dialogSubheader")
        subtitle.setWordWrap(True)
        layout.addWidget(header)
        layout.addWidget(subtitle)

        listing = QListWidget()
        for action in planned_actions[:200]:
            listing.addItem(
                f"{action['filename']}  ->  {action['dest_path']}"
            )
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

    def leave_existing(self):
        self.choice = "leave"
        self.accept()

    def organize_existing(self):
        self.choice = "organize"
        self.accept()


class SettingsWindow(QDialog):
    def __init__(self, config, parent=None):
        super().__init__(parent)
        self.config = config
        self._startup_available = startup_manager.is_available()
        self._initial_startup_checked = bool(
            self._startup_available and startup_manager.is_startup_enabled()
        )
        self._startup_target_matches = bool(
            self._startup_available
            and startup_manager.is_startup_enabled(STARTUP_TARGET)
        )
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
        if self._startup_available:
            self.chk_startup.setChecked(self._initial_startup_checked)
            startup_layout.addWidget(self.chk_startup)
            startup_layout.addWidget(self._checkbox_hint("Runs silently in the tray at login - no console window"))
            if self._initial_startup_checked and not self._startup_target_matches:
                startup_layout.addWidget(self._checkbox_hint(
                    "The current startup entry points at a different copy of the app. "
                    "Toggle this setting to point it at this copy."
                ))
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
        if not folder:
            return
        folder = normalize_path(folder)
        if folder not in [self.list_widget.item(i).text() for i in range(self.list_widget.count())]:
            self.list_widget.addItem(folder)

    def remove_watch_folder(self):
        for item in self.list_widget.selectedItems():
            self.list_widget.takeItem(self.list_widget.row(item))

    def run_smart_scan(self):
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

        found_matches = {}
        for category, path in scan_targets.items():
            if path and Path(path).is_dir() and not self.path_inputs[category].text():
                found_matches.setdefault(category, path)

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
        routing_map = {
            cat: normalize_path(txt.text().strip())
            for cat, txt in self.path_inputs.items()
            if txt.text().strip()
        }
        destination_errors = []
        for category, path in routing_map.items():
            error = validate_destination(path)
            if error:
                destination_errors.append(f"{category}: {error}")

        dashboard_path = (
            normalize_path(self.txt_db_path.text())
            if self.txt_db_path.text().strip()
            else ""
        )
        dashboard_error = ""
        if dashboard_path and not Path(dashboard_path).is_file():
            dashboard_error = (
                "The FreelanceDashboard database must be an existing "
                f"freelance.db file:\n{dashboard_path}"
            )

        watch_folders = [
            normalize_path(self.list_widget.item(i).text())
            for i in range(self.list_widget.count())
        ]
        watch_errors = []
        for index, folder in enumerate(watch_folders):
            others = watch_folders[:index] + watch_folders[index + 1:]
            error = validate_watch_folder(folder, routing_map, others)
            if error:
                watch_errors.append(f"{folder}: {error}")

        if destination_errors or watch_errors or dashboard_error:
            sections = []
            if watch_errors:
                sections.append("Watch folders:\n" + "\n".join(watch_errors))
            if destination_errors:
                sections.append("Destinations:\n" + "\n".join(destination_errors))
            if dashboard_error:
                sections.append("Dashboard:\n" + dashboard_error)
            QMessageBox.warning(
                self,
                "Invalid Folders",
                "Fix these paths before saving:\n\n" + "\n\n".join(sections),
            )
            return

        self.config = replace(
            self.config,
            watch_folders=list(dict.fromkeys(watch_folders)),
            routing_map=routing_map,
            use_chronological=self.chk_chrono.isChecked(),
            sort_by_extension=self.chk_ext.isChecked(),
            dashboard_db_path=dashboard_path,
            duplicate_policy=self.combo_duplicate.currentData() or "rename",
            min_file_age_seconds=self.spin_age.value(),
            ignore_hidden=self.chk_hidden.isChecked(),
            ignore_patterns=ignore_patterns,
        )

        if self._startup_available:
            desired_startup = self.chk_startup.isChecked()
            if desired_startup != self._initial_startup_checked:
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

class WatcherThread(QThread):
    # Emitted once per scan with the number of files moved and a short
    # sample of their names. Qt signals are thread-safe to emit from any
    # thread; connect() in the GUI thread handles the marshal.
    files_organized = pyqtSignal(int, str)
    status_changed = pyqtSignal(int, int, str, str)

    def __init__(self, config, history=None):
        super().__init__()
        self.watcher = BackgroundWatcher(
            config,
            history=history,
            on_files_organized=self._emit_batch,
            on_status=self.status_changed.emit,
        )
        self.invalid_destinations = self.watcher.invalid_destinations

    def _emit_batch(self, moved_files):
        count = len(moved_files)
        names = [
            data.get("filename", "")
            for data in moved_files
            if data.get("filename")
        ]
        sample = ", ".join(names[:3])
        if count > 3:
            sample = f"{sample}, +{count - 3} more"
        self.files_organized.emit(count, sample)

    def run(self):
        self.watcher.start_watching()

    def retry_now(self):
        self.watcher.retry_now()

    def stop(self, timeout_ms=5000):
        self.watcher.stop()
        self.quit()
        return self.wait(timeout_ms)


class StealthOrganizer:
    def __init__(self, app=None):
        self.app = app or QApplication.instance() or QApplication(sys.argv)
        self.app.setApplicationName("FileOrganizerStealth")
        self.app.setApplicationDisplayName("FileOrganizerStealth")
        self.app.setQuitOnLastWindowClosed(False)

        self.app.setWindowIcon(load_icon(ICON_PATH))

        self.thread = None
        self.is_paused = False
        self.waiting_count = 0
        self.failed_count = 0
        self.last_error = ""
        self.missing_folders = []
        self.invalid_destination_count = 0
        self._history_warning_shown = False
        # QDialog/QMessageBox require a QWidget parent. This hidden widget is
        # used for dialogs opened from the tray; passing the StealthOrganizer
        # object itself raises TypeError and killed the windowed build.
        self.ui_parent = QWidget()
        self.ui_parent.setWindowFlag(Qt.WindowType.Tool)
        self.config = self.load_config()
        config_warning = consume_load_warning()
        self.history = MoveHistory(HISTORY_PATH)
        logger.info("FileOrganizerStealth starting up")

        self.init_tray()
        if config_warning:
            self.tray.showMessage(
                "Settings Reset",
                config_warning,
                QSystemTrayIcon.MessageIcon.Warning,
                8000,
            )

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
        self.missing_folders = [
            folder
            for folder in self.config.watch_folders
            if folder and not Path(folder).is_dir()
        ]

        if folder_count and not self.is_paused:
            noun = "folder" if folder_count == 1 else "folders"
            status = f"Watching {folder_count} {noun}"
            tooltip = f"FileOrganizerStealth Active\nWatching {folder_count} {noun}"

            if self.missing_folders:
                status += f" - {len(self.missing_folders)} unavailable"
                tooltip += (
                    "\nUnavailable: "
                    + ", ".join(self.missing_folders[:3])
                )
            if self.waiting_count:
                waiting_noun = "file" if self.waiting_count == 1 else "files"
                status += f" - {self.waiting_count} waiting"
                tooltip += (
                    f"\nWaiting on {self.waiting_count} {waiting_noun}"
                )
            if self.failed_count:
                failed_noun = "file" if self.failed_count == 1 else "files"
                status += f" - {self.failed_count} failed"
                tooltip += (
                    f"\n{failed_noun.capitalize()} that could not be moved: "
                    f"{self.failed_count} (use Scan Now to retry)"
                )
            if self.invalid_destination_count:
                status += (
                    f" - {self.invalid_destination_count} unsafe "
                    "destination(s) ignored"
                )
                tooltip += (
                    "\nSome destinations were rejected as unsafe; open "
                    "Settings to fix them."
                )
            if self.last_error and (self.waiting_count or self.failed_count):
                tooltip += f"\nLast error: {self.last_error[:120]}"
            self.status_action.setText(status)
            self.tray.setToolTip(tooltip)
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
        was_paused = self.is_paused
        dialog = SettingsWindow(self.config, self.ui_parent)
        if not dialog.exec():
            return

        self.config = dialog.config

        try:
            self.save_config(self.config)
        except (OSError, TypeError, ValueError) as e:
            logger.error(f"Failed to save config '{CONFIG_PATH}': {e}")
            QMessageBox.warning(
                self.ui_parent,
                "Could Not Save Settings",
                f"Your settings are active for this session, but couldn't be written to:\n{CONFIG_PATH}\n\nError: {e}",
            )

        if was_paused:
            if self.thread:
                self.thread.stop()
            self.thread = None
            self.is_paused = True
            self.update_tray_state()
        else:
            self.start_watching()

    def _preview_unseen_folders(self):
        """Show one dry-run preview before the first scan of a new folder."""
        previewed = set(self.config.previewed_watch_folders)
        unseen = [
            folder
            for folder in self.config.watch_folders
            if folder not in previewed and Path(folder).is_dir()
        ]
        if not unseen:
            return

        routing_map, _problems = filter_routing_map(self.config.routing_map)
        planned = []
        for folder in unseen:
            planned.extend(
                sort_folder(
                    folder,
                    use_chronological=self.config.use_chronological,
                    routing_map=routing_map,
                    sort_by_extension=self.config.sort_by_extension,
                    active_projects=[],
                    duplicate_policy=self.config.duplicate_policy,
                    ignore_patterns=self.config.ignore_patterns,
                    ignore_hidden=self.config.ignore_hidden,
                    # A dry run is safe to preview immediately; postponing
                    # young files here would hide them from the first-scan
                    # choice and let them move later without consent.
                    min_file_age_seconds=0,
                    dry_run=True,
                )
            )

        if planned:
            dialog = PreviewDialog(planned, self.ui_parent)
            dialog.exec()
            if dialog.choice == "leave":
                existing = []
                for folder in unseen:
                    try:
                        with os.scandir(folder) as entries:
                            existing.extend(
                                entry.path
                                for entry in entries
                                if entry.is_file(follow_symlinks=False)
                            )
                    except OSError as e:
                        logger.warning(
                            f"Could not list '{folder}' for preview exclusions: {e}"
                        )
                self.history.exclude_paths(existing)
                logger.info(
                    f"Left {len(existing)} existing file(s) in newly watched "
                    "folder(s) untouched"
                )

        self.config = replace(
            self.config,
            previewed_watch_folders=list(
                dict.fromkeys(
                    self.config.previewed_watch_folders + unseen
                )
            ),
        )
        try:
            self.save_config(self.config)
        except (OSError, TypeError, ValueError) as e:
            logger.error(f"Failed to save preview state: {e}")

    def start_watching(self):
        if self.thread and not self.thread.stop():
            logger.warning(
                "Previous watcher thread did not stop within the timeout; "
                "not starting a second watcher"
            )
            self.update_tray_state()
            return
        self.thread = None
        self.waiting_count = 0
        self.failed_count = 0
        self.last_error = ""
        self.invalid_destination_count = 0
        self._history_warning_shown = False

        if not self.config.watch_folders:
            self.update_tray_state()
            return

        self._preview_unseen_folders()

        self.thread = WatcherThread(self.config, self.history)
        self.thread.files_organized.connect(self.show_organize_summary)
        self.thread.status_changed.connect(self.update_health)
        self.thread.start()
        self.invalid_destination_count = len(self.thread.invalid_destinations)
        self.update_tray_state()

        if self.thread.invalid_destinations:
            details = "\n".join(self.thread.invalid_destinations[:3])
            remaining = len(self.thread.invalid_destinations) - 3
            if remaining > 0:
                details += f"\nand {remaining} more"
            self.tray.showMessage(
                "Unsafe Destinations Ignored",
                f"{details}\nOpen Settings to fix them.",
                QSystemTrayIcon.MessageIcon.Warning,
                6000,
            )
            return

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
        self.waiting_count = 0
        self.last_error = ""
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
            self.thread.retry_now()
            self.tray.showMessage(
                "FileOrganizerStealth",
                "Scanning watched folders now.",
                QSystemTrayIcon.MessageIcon.Information,
                1500,
            )

    def open_history(self):
        HistoryDialog(
            self.history,
            self.ui_parent,
            on_undone=self._handle_undone,
        ).exec()

    def _handle_undone(self, record):
        if not self.config.dashboard_db_path:
            return
        try:
            DashboardBridge(self.config.dashboard_db_path).mark_restored(
                record.get("dest_path", ""),
                record.get("source_path", ""),
            )
        except Exception as e:  # noqa: BLE001
            logger.warning(f"Could not update the dashboard after undo: {e}")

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

    def show_organize_summary(self, count, sample):
        if count <= 0:
            return
        noun = "file" if count == 1 else "files"
        message = f"Moved {count} {noun}"
        if sample:
            message += f"\n{sample}"
        self.tray.showMessage(
            "FileOrganizerStealth",
            message,
            QSystemTrayIcon.MessageIcon.Information,
            3000,
        )

    def update_health(self, waiting, failed, last_error, missing=""):
        self.waiting_count = max(0, int(waiting))
        self.failed_count = max(0, int(failed))
        self.last_error = last_error or ""
        if missing:
            self.missing_folders = [
                line for line in missing.splitlines() if line
            ]
        else:
            self.missing_folders = []
        if (
            self.thread
            and self.thread.watcher.history_failed
            and not self._history_warning_shown
        ):
            self._history_warning_shown = True
            self.tray.showMessage(
                "Sorting Paused",
                self.thread.watcher.history_error
                or "Move history could not be written.",
                QSystemTrayIcon.MessageIcon.Warning,
                6000,
            )
        self.update_tray_state()

    def quit_app(self):
        logger.info("FileOrganizerStealth shutting down")
        if self.thread and not self.thread.stop(timeout_ms=10000):
            logger.warning("Watcher thread did not stop before shutdown")
        self.thread = None
        self.tray.hide()
        self.app.quit()


def release_instance_mutex():
    global _mutex_handle
    if os.name == "nt" and _mutex_handle is not None:
        with contextlib.suppress(OSError):
            _kernel32().CloseHandle(_mutex_handle)
        _mutex_handle = None


def main():
    install_exception_hooks()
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

    if not acquire_instance_mutex():
        QMessageBox.information(
            None,
            "FileOrganizerStealth",
            "FileOrganizerStealth is already running.",
        )
        return 1

    lock = QLockFile(instance_lock_path())
    if not lock.tryLock(100):
        QMessageBox.information(
            None,
            "FileOrganizerStealth",
            "FileOrganizerStealth is already running.",
        )
        release_instance_mutex()
        return 1

    try:
        StealthOrganizer(app)
        return app.exec()
    finally:
        lock.unlock()
        release_instance_mutex()


if __name__ == "__main__":
    sys.exit(main())
