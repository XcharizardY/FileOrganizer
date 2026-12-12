"""Shared pytest setup for the FileOrganizer test suite."""

import os
import tempfile
from pathlib import Path

import pytest

# Qt's offscreen platform lets the GUI smoke tests run without a desktop.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

# Keep default AppData paths out of the user's real profile during collection
# and tests. Individual tests get their own per-test directory via the
# autouse fixture below.
_PYTEST_APPDATA_ROOT = Path(tempfile.gettempdir()) / "fileorganizer_pytest_appdata"
os.environ["APPDATA"] = str(_PYTEST_APPDATA_ROOT / "Roaming")
os.environ["LOCALAPPDATA"] = str(_PYTEST_APPDATA_ROOT / "Local")

# Keep the production log file out of the repository during tests. The
# logger reads this path when it is configured on the first get_logger()
# call, so override it before importing any application modules.
import fileorganizer.logger_setup as logger_setup

logger_setup.LOG_PATH = str(Path(tempfile.gettempdir()) / "fileorganizer_pytest.log")


@pytest.fixture(autouse=True)
def _isolate_app_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Prevent tests from reading or writing real user AppData folders."""
    monkeypatch.setenv("APPDATA", str(tmp_path / "_appdata" / "Roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "_appdata" / "Local"))


@pytest.fixture(scope="session")
def app():
    from PyQt6.QtWidgets import QApplication

    application = QApplication.instance() or QApplication([])
    yield application
