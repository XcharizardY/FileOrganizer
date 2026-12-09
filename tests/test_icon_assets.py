import struct
from pathlib import Path

from PyQt6.QtGui import QIcon

from fileorganizer.locations import ICON_PATH, TRAY_ICON_PATH
from fileorganizer.ui import load_icon


def _png_size(path):
    data = Path(path).read_bytes()[:24]
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    return struct.unpack(">II", data[16:24])


def test_app_and_tray_icons_exist_and_load(app):
    assert Path(ICON_PATH).is_file()
    assert Path(TRAY_ICON_PATH).is_file()
    assert not QIcon(ICON_PATH).isNull()
    assert not QIcon(TRAY_ICON_PATH).isNull()


def test_tray_icon_is_256_square():
    assert _png_size(TRAY_ICON_PATH) == (256, 256)


def test_load_icon_falls_back_to_existing_path(app):
    icon = load_icon("missing/icon.png", ICON_PATH)
    assert not icon.isNull()
