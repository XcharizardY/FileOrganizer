"""Shared pytest setup for the FileOrganizerStealth test suite."""

import os
import sys
import tempfile
from pathlib import Path

import pytest

SRC_DIR = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC_DIR))

# Qt's offscreen platform lets the GUI smoke tests run without a desktop.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

# Keep the production log file out of the repository during tests. The
# logger reads this path when it is configured on the first get_logger()
# call, so override it before importing any application modules.
import logger_setup  # noqa: E402

logger_setup.LOG_PATH = str(Path(tempfile.gettempdir()) / "fileorganizer_stealth_pytest.log")


@pytest.fixture(scope="session")
def app():
    from PyQt6.QtWidgets import QApplication

    application = QApplication.instance() or QApplication([])
    yield application
