"""Application entry point: hooks, single-instance guards, and Qt startup."""

from __future__ import annotations

import contextlib
import ctypes
import faulthandler
import os
import sys
import tempfile
import threading
from types import TracebackType

from PyQt6.QtCore import QLockFile
from PyQt6.QtWidgets import QApplication, QMessageBox

from . import startup_manager
from .app import FileOrganizerApp
from .app_paths import migrate_legacy_data, migrate_renamed_data
from .locations import (
    CRASH_LOG_PATH,
    ICON_PATH,
    LEGACY_MUTEX_NAME,
    MUTEX_NAME,
    PROJECT_ROOT,
    STARTUP_TARGET,
)
from .logger_setup import get_logger
from .ui import load_icon

logger = get_logger()

_mutex_handles: list[int] = []
_faulthandler_stream = None
CRASH_LOG_MAX_BYTES = 2 * 1024 * 1024
CRASH_LOG_BACKUPS = 2


def rotate_crash_log(
    path: str,
    max_bytes: int = CRASH_LOG_MAX_BYTES,
    backups: int = CRASH_LOG_BACKUPS,
) -> bool:
    """Rotate the crash log once at startup.

    The stream is closed at that point, so Windows can rename the file. During
    a run faulthandler appends to the new file; the regular rotating log is a
    different path and is never held open by faulthandler.
    """
    try:
        if not os.path.isfile(path) or os.path.getsize(path) < max_bytes:
            return False
        for index in range(backups - 1, 0, -1):
            source = f"{path}.{index}"
            destination = f"{path}.{index + 1}"
            if os.path.exists(source):
                os.replace(source, destination)
        os.replace(path, f"{path}.1")
        return True
    except OSError as error:
        logger.warning(f"Could not rotate crash log '{path}': {error}")
        return False


def install_exception_hooks() -> None:
    """Log unhandled GUI/thread exceptions and low-level crashes."""
    global _faulthandler_stream
    if _faulthandler_stream is None:
        rotate_crash_log(CRASH_LOG_PATH)
        try:
            _faulthandler_stream = open(CRASH_LOG_PATH, "a", encoding="utf-8")  # noqa: SIM115
            faulthandler.enable(file=_faulthandler_stream, all_threads=True)
        except OSError as e:
            logger.warning(f"Could not enable faulthandler log stream: {e}")

    def handle_exception(
        exc_type: type[BaseException],
        exc_value: BaseException,
        traceback: TracebackType | None,
    ) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, traceback)
            return
        logger.critical(
            "Unhandled exception",
            exc_info=(exc_type, exc_value, traceback),
        )

    def handle_thread_exception(args: threading.ExceptHookArgs) -> None:
        if args.exc_type is None or args.exc_value is None:
            return
        logger.critical(
            "Unhandled exception in thread %s",
            args.thread.name if args.thread else "<unknown>",
            exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
        )

    sys.excepthook = handle_exception
    threading.excepthook = handle_thread_exception


def _kernel32() -> ctypes.WinDLL:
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
    kernel32.SetLastError.argtypes = [ctypes.c_ulong]
    kernel32.SetLastError.restype = None
    return kernel32


def acquire_instance_mutex() -> bool:
    """Create the mutexes the Inno Setup installer checks as AppMutex.

    The legacy mutex is held as well so an older FileOrganizerStealth build
    and this build cannot run at the same time during an upgrade.
    """
    global _mutex_handles
    if os.name != "nt" or _mutex_handles:
        return True
    kernel32 = _kernel32()
    handles: list[int] = []
    ERROR_ALREADY_EXISTS = 183
    for name in (MUTEX_NAME, LEGACY_MUTEX_NAME):
        kernel32.SetLastError(0)
        handle = kernel32.CreateMutexW(None, False, name)
        if not handle:
            for existing in handles:
                kernel32.CloseHandle(existing)
            return True
        if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(handle)
            for existing in handles:
                kernel32.CloseHandle(existing)
            return False
        handles.append(handle)
    _mutex_handles = handles
    return True


def instance_lock_path() -> str:
    """Return a per-user path for the single-instance lock file."""
    base = os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()
    folder = os.path.join(base, "FileOrganizer")
    try:
        os.makedirs(folder, exist_ok=True)
    except OSError:
        folder = tempfile.gettempdir()
    return os.path.join(folder, "app.lock")


def release_instance_mutex() -> None:
    global _mutex_handles
    if os.name != "nt" or not _mutex_handles:
        return
    kernel32 = _kernel32()
    for handle in _mutex_handles:
        with contextlib.suppress(OSError):
            kernel32.CloseHandle(handle)
    _mutex_handles = []


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("FileOrganizer")
    app.setApplicationDisplayName("FileOrganizer")
    app.setQuitOnLastWindowClosed(False)
    app.setWindowIcon(load_icon(ICON_PATH))

    if not acquire_instance_mutex():
        QMessageBox.information(
            None,
            "FileOrganizer",
            "FileOrganizer is already running.",
        )
        return 1

    lock = QLockFile(instance_lock_path())
    if not lock.tryLock(100):
        QMessageBox.information(
            None,
            "FileOrganizer",
            "FileOrganizer is already running.",
        )
        release_instance_mutex()
        return 1

    try:
        renamed = migrate_renamed_data()
    except OSError as e:
        logger.warning(f"Could not migrate pre-rename app data: {e}")
    else:
        if renamed:
            logger.info(
                f"Migrated pre-rename files to AppData: {', '.join(renamed)}"
            )

    install_exception_hooks()
    try:
        migrated = migrate_legacy_data(PROJECT_ROOT)
    except OSError as e:
        logger.warning(f"Could not migrate legacy project data: {e}")
    else:
        if migrated:
            logger.info(f"Migrated legacy files to AppData: {', '.join(migrated)}")

    startup_manager.migrate_legacy_startup(STARTUP_TARGET)

    try:
        # Keep a strong reference for the lifetime of the event loop. Qt owns
        # the native tray icon, but the Python wrapper (and its menu actions)
        # is destroyed if the app object is garbage-collected, which removes
        # the tray icon while the process keeps running.
        _organizer = FileOrganizerApp(app)
        return app.exec()
    finally:
        lock.unlock()
        release_instance_mutex()
