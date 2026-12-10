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

from .app import StealthOrganizer
from .app_paths import migrate_legacy_data
from .locations import CRASH_LOG_PATH, ICON_PATH, MUTEX_NAME, PROJECT_ROOT
from .logger_setup import get_logger
from .ui import load_icon

logger = get_logger()

_mutex_handle = None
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
    return kernel32

def acquire_instance_mutex() -> bool:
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


def instance_lock_path() -> str:
    """Return a per-user path for the single-instance lock file."""
    base = os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()
    folder = os.path.join(base, "FileOrganizerStealth")
    try:
        os.makedirs(folder, exist_ok=True)
    except OSError:
        folder = tempfile.gettempdir()
    return os.path.join(folder, "app.lock")


def release_instance_mutex() -> None:
    global _mutex_handle
    if os.name == "nt" and _mutex_handle is not None:
        with contextlib.suppress(OSError):
            _kernel32().CloseHandle(_mutex_handle)
        _mutex_handle = None


def main() -> int:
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

    install_exception_hooks()
    try:
        migrated = migrate_legacy_data(PROJECT_ROOT)
    except OSError as e:
        logger.warning(f"Could not migrate legacy project data: {e}")
    else:
        if migrated:
            logger.info(f"Migrated legacy files to AppData: {', '.join(migrated)}")

    try:
        StealthOrganizer(app)
        return app.exec()
    finally:
        lock.unlock()
        release_instance_mutex()
