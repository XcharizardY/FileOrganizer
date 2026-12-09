# -*- mode: python ; coding: utf-8 -*-

from pathlib import Path

project_root = Path(SPECPATH).resolve().parent

a = Analysis(
    [str(project_root / "src" / "main.py")],
    pathex=[str(project_root / "src")],
    binaries=[],
    datas=[(str(project_root / "assets"), "assets")],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "PyQt6.QtBluetooth",
        "PyQt6.QtMultimedia",
        "PyQt6.QtMultimediaWidgets",
        "PyQt6.QtNfc",
        "PyQt6.QtNetwork",
        "PyQt6.QtPdf",
        "PyQt6.QtPdfWidgets",
        "PyQt6.QtPositioning",
        "PyQt6.QtQml",
        "PyQt6.QtQuick",
        "PyQt6.QtQuickWidgets",
        "PyQt6.QtSensors",
        "PyQt6.QtSerialPort",
        "PyQt6.QtSql",
        "PyQt6.QtTest",
        "PyQt6.QtWebChannel",
        "PyQt6.QtWebEngineCore",
        "PyQt6.QtWebEngineWidgets",
    ],
    noarchive=False,
)

# Translation catalogs account for a large part of the bundle and are not
# needed by this English-only tray application.
a.datas = [
    item
    for item in a.datas
    if "translations" not in item[0].replace("\\", "/").lower()
]

# PyInstaller's PyQt6 hook collects every Qt DLL and plugin, including
# components this tray app never imports. Keep only what QtCore/QtGui/QtWidgets
# and the Windows platform plugin need; this avoids shipping the network,
# PDF, TLS, and software-OpenGL stacks.
_UNUSED_BINARIES = {
    "opengl32sw.dll",
    "qt6network.dll",
    "qt6pdf.dll",
    "libcrypto-3.dll",
    "libssl-3.dll",
}
_KEPT_IMAGE_PLUGINS = {"qico.dll", "qsvg.dll"}
_UNUSED_PLUGIN_DIRS = (
    "/plugins/tls/",
    "/plugins/networkinformation/",
    "/plugins/pdf/",
)


def _keep_binary(entry) -> bool:
    normalized = entry[0].replace("\\", "/").lower()
    name = normalized.rsplit("/", 1)[-1]
    if name in _UNUSED_BINARIES:
        return False
    if any(folder in normalized for folder in _UNUSED_PLUGIN_DIRS):
        return False
    if "/plugins/imageformats/" in normalized:
        return name in _KEPT_IMAGE_PLUGINS
    if "/plugins/platforms/" in normalized:
        return name == "qwindows.dll"
    return True


a.binaries = [entry for entry in a.binaries if _keep_binary(entry)]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="FileOrganizerStealth",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(project_root / "assets" / "FileOrganizerStealth.ico"),
    version=str(project_root / "packaging" / "version_info.txt"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="FileOrganizerStealth",
)
