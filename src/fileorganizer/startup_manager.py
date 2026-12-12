"""
startup_manager.py - registers/unregisters FileOrganizer to launch
automatically at Windows login via HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run.

HKCU (not HKLM) is used deliberately: it requires no admin elevation and
only affects the current user, which is the correct scope for a personal
tray utility.
"""

import os
import sys

APP_NAME = "FileOrganizer"
# Read-only compatibility name used to remove a pre-rename startup entry.
LEGACY_APP_NAME = "FileOrganizerStealth"
RUN_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"

try:
    import winreg
    _WINREG_AVAILABLE = True
except ImportError:
    # winreg only exists on Windows. Every other function below degrades
    # to a safe no-op if this is False, rather than crashing on import.
    _WINREG_AVAILABLE = False


def is_available() -> bool:
    """False on non-Windows platforms - callers should hide/disable the
    'run at startup' UI entirely in that case rather than let it silently
    fail on click."""
    return _WINREG_AVAILABLE


def launch_target(main_py_path: str) -> str:
    """Return the executable or script the Run key should launch."""
    if getattr(sys, "frozen", False):
        return sys.executable
    return main_py_path


def _launch_command(main_py_path: str) -> str:
    """Builds the command line the Run key will execute.

    Packaged builds point straight at the .exe. Development runs prefer
    pythonw.exe (no console window) over sys.executable, since
    sys.executable is python.exe (a visible console) when the app was
    launched via `python src/main.py`. If pythonw.exe isn't found alongside
    it, falls back to whatever launched this process.
    """
    if main_py_path.lower().endswith(".exe"):
        return f'"{main_py_path}"'

    python_exe = sys.executable
    pythonw_exe = os.path.join(os.path.dirname(python_exe), "pythonw.exe")
    exe_to_use = pythonw_exe if os.path.exists(pythonw_exe) else python_exe
    return f'"{exe_to_use}" "{main_py_path}"'


def _read_value(name: str) -> str | None:
    if not _WINREG_AVAILABLE:
        return None
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_READ
        ) as key:
            value, _value_type = winreg.QueryValueEx(key, name)
            return str(value)
    except OSError:
        return None


def _write_value(name: str, command: str) -> bool:
    if not _WINREG_AVAILABLE:
        return False
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_SET_VALUE
        ) as key:
            winreg.SetValueEx(key, name, 0, winreg.REG_SZ, command)
        return True
    except OSError:
        return False


def _delete_value(name: str) -> bool:
    if not _WINREG_AVAILABLE:
        return False
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_SET_VALUE
        ) as key:
            winreg.DeleteValue(key, name)
        return True
    except FileNotFoundError:
        return True  # Already absent - not an error from the caller's view.
    except OSError:
        return False


def startup_command() -> str | None:
    """Return the command currently stored in the Run key, if any."""
    return _read_value(APP_NAME)


def legacy_startup_command() -> str | None:
    """Return the Run value written before the rename, if any."""
    return _read_value(LEGACY_APP_NAME)


def migrate_legacy_startup(main_py_path: str) -> bool:
    """Move an old Run entry to the new name and current executable.

    Returns True when an old entry existed and was handled. The legacy value
    is left in place if the new value cannot be written, so the user does not
    silently lose launch-at-login.
    """
    if not _WINREG_AVAILABLE or legacy_startup_command() is None:
        return False
    if not _write_value(APP_NAME, _launch_command(main_py_path)):
        return False
    _delete_value(LEGACY_APP_NAME)
    return True


def is_startup_enabled(expected_target: str | None = None) -> bool:
    """Reads the actual registry state (source of truth) rather than any
    locally cached flag, since the user could remove the entry manually
    via msconfig/Task Manager's Startup tab without the app knowing.

    When ``expected_target`` is given, an entry pointing at a different copy
    (for example a source run after the installed build registered itself) is
    reported as stale instead of enabled.
    """
    command = startup_command()
    if command is None:
        return False
    if expected_target is None:
        return True
    return command == _launch_command(expected_target)


def enable_startup(main_py_path: str) -> bool:
    return _write_value(APP_NAME, _launch_command(main_py_path))


def disable_startup() -> bool:
    new_removed = _delete_value(APP_NAME)
    legacy_removed = _delete_value(LEGACY_APP_NAME)
    return new_removed and legacy_removed
