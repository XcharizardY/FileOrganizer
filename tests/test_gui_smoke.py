import pytest
from PyQt6.QtWidgets import QApplication

import main


@pytest.fixture(scope="module")
def app():
    application = QApplication.instance() or QApplication([])
    yield application


def test_settings_window_builds(app):
    dialog = main.SettingsWindow(
        ["C:/Downloads"],
        False,
        {"Documents": "C:/Docs"},
        True,
        "",
    )
    try:
        assert dialog.windowTitle().startswith("FileOrganizerStealth")
        assert set(dialog.path_inputs) == set(main.CATEGORIES_LIST)
        assert dialog.txt_db_path.text() == ""
        # Hint labels must be styled as labels, not checkboxes.
        assert "QLabel#checkboxHint" in dialog.styleSheet()
    finally:
        dialog.close()


def test_scan_results_dialog_builds(app):
    dialog = main.ScanResultsDialog({
        "Documents": "C:/Docs",
        "Images": "C:/Images",
    })
    try:
        assert set(dialog.checkboxes) == {"Documents", "Images"}
        # Path labels must be styled as labels, not checkboxes.
        assert "QLabel#matchPath" in dialog.styleSheet()
        assert all(checkbox.isChecked() for checkbox, _path in dialog.checkboxes.values())
    finally:
        dialog.close()
