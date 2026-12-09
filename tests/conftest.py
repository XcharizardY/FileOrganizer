"""Shared pytest setup for the FileOrganizerStealth test suite."""

import os
import tempfile
from pathlib import Path

import pytest

# Qt's offscreen platform lets the GUI smoke tests run without a desktop.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

# Keep the production log file out of the repository during tests. The
# logger reads this path when it is configured on the first get_logger()
# call, so override it before importing any application modules.
import fileorganizer.logger_setup as logger_setup

logger_setup.LOG_PATH = str(Path(tempfile.gettempdir()) / "fileorganizer_stealth_pytest.log")


@pytest.fixture(scope="session")
def app():
    from PyQt6.QtWidgets import QApplication

    application = QApplication.instance() or QApplication([])
    yield application
