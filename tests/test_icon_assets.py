import struct
from pathlib import Path

from PyQt6.QtGui import QIcon

import main


def _png_size(path):
    data = Path(path).read_bytes()[:24]
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    return struct.unpack(">II", data[16:24])


def test_app_and_tray_icons_exist_and_load(app):
    assert Path(main.ICON_PATH).is_file()
    assert Path(main.TRAY_ICON_PATH).is_file()
    assert not QIcon(main.ICON_PATH).isNull()
    assert not QIcon(main.TRAY_ICON_PATH).isNull()


def test_tray_icon_is_256_square():
    assert _png_size(main.TRAY_ICON_PATH) == (256, 256)


def test_load_icon_falls_back_to_existing_path(app):
    icon = main.load_icon("missing/icon.png", main.ICON_PATH)
    assert not icon.isNull()
