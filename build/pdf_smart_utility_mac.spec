# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for PDF Smart Utility – macOS Universal / Native .app Bundle.

Builds a standalone macOS application bundle (dist/PDFSmartUtility.app) with
optional bundled offline Tesseract OCR + English tessdata, PDF/Excel/Word/
Compress/Split/Merge/Images/Organize engines, and local Wi-Fi / LAN Transfer.
"""

import os
import re
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files

block_cipher = None
ROOT = Path(SPECPATH).resolve().parent

# Read APP_VERSION from src/pdf_smart_utility/__init__.py
_init_file = ROOT / "src" / "pdf_smart_utility" / "__init__.py"
_app_version = os.environ.get("APP_VERSION", "1.1.0")
if _init_file.is_file():
    _m = re.search(r'APP_VERSION\s*=\s*"([^"]+)"', _init_file.read_text(encoding="utf-8"))
    if _m:
        _app_version = _m.group(1)

datas = collect_data_files("docx")
binaries = []

assets_dir = ROOT / "src" / "pdf_smart_utility" / "assets"
if assets_dir.is_dir():
    datas.append((str(assets_dir), "assets"))

# Bundle staged macOS Tesseract binary + dylibs + tessdata if present
mac_tess_dir = ROOT / "third_party" / "tesseract_mac"
if mac_tess_dir.is_dir():
    tess_bin = mac_tess_dir / "tesseract"
    if tess_bin.is_file():
        binaries.append((str(tess_bin), "third_party/tesseract"))
    libs_dir = mac_tess_dir / "libs"
    if libs_dir.is_dir():
        for dylib in libs_dir.glob("*.dylib"):
            binaries.append((str(dylib), "third_party/tesseract/libs"))
    for dylib in mac_tess_dir.glob("*.dylib"):
        binaries.append((str(dylib), "third_party/tesseract"))

# Prefer macOS tessdata, otherwise reuse shared traineddata from third_party/tesseract/tessdata
tessdata_candidates = [
    mac_tess_dir / "tessdata",
    ROOT / "third_party" / "tesseract" / "tessdata",
]
for tessdata_dir in tessdata_candidates:
    if tessdata_dir.is_dir():
        for item in tessdata_dir.iterdir():
            if item.is_file() and item.suffix.lower() == ".traineddata":
                datas.append((str(item), "third_party/tesseract/tessdata"))
            elif item.is_dir() and item.name in {"configs", "tessconfigs"}:
                datas.append((str(item), f"third_party/tesseract/tessdata/{item.name}"))
        break

_EXCLUDED_MODULES = [
    "tkinter",
    "unittest",
    "pytest",
    "pytesseract",
    "xmlrpc",
    "pydoc",
    "doctest",
    "test",
    "setuptools",
    "pip",
    "wheel",
    "matplotlib",
    "scipy",
    "pandas",
    "IPython",
    "PySide6.QtWebEngine",
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
    "PySide6.QtWebChannel",
    "PySide6.QtWebSockets",
    "PySide6.QtMultimedia",
    "PySide6.QtMultimediaWidgets",
    "PySide6.Qt3DCore",
    "PySide6.Qt3DRender",
    "PySide6.Qt3DInput",
    "PySide6.Qt3DLogic",
    "PySide6.Qt3DExtras",
    "PySide6.Qt3DAnimation",
    "PySide6.QtQuick",
    "PySide6.QtQuick3D",
    "PySide6.QtQuickWidgets",
    "PySide6.QtQml",
    "PySide6.QtSql",
    "PySide6.QtCharts",
    "PySide6.QtDataVisualization",
    "PySide6.QtGraphs",
    "PySide6.QtBluetooth",
    "PySide6.QtNfc",
    "PySide6.QtPositioning",
    "PySide6.QtLocation",
    "PySide6.QtSensors",
    "PySide6.QtSerialPort",
    "PySide6.QtDesigner",
    "PySide6.QtHelp",
    "PySide6.QtTest",
    "PySide6.QtOpenGL",
    "PySide6.QtOpenGLWidgets",
    "PySide6.QtPdf",
    "PySide6.QtPdfWidgets",
    "PySide6.QtNetwork",
    "PySide6.QtSvg",
    "PySide6.QtSvgWidgets",
    "PySide6.QtPrintSupport",
    "PySide6.QtDBus",
    "PySide6.QtXml",
    "PySide6.QtStateMachine",
    "PySide6.QtRemoteObjects",
    "PySide6.QtScxml",
]

a = Analysis(
    [str(ROOT / "main.py")],
    pathex=[str(ROOT / "src")],
    binaries=binaries,
    datas=datas,
    hiddenimports=[
        "fitz",
        "pdfplumber",
        "pdfminer",
        "pikepdf",
        "openpyxl",
        "docx",
        "cv2",
        "PIL",
        "PySide6.QtCore",
        "PySide6.QtGui",
        "PySide6.QtWidgets",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=_EXCLUDED_MODULES,
    noarchive=False,
    cipher=block_cipher,
)

_DROP_BINARY_SUBSTRINGS = (
    "qt6qml",
    "qt6quick",
    "qt6network",
    "qt6pdf",
    "qt6sql",
    "qt6opengl",
    "qt6svg",
    "qt6virtualkeyboard",
    "qt6shadertools",
    "qt6multimedia",
    "qt6webengine",
    "qtqml",
    "qtquick",
    "qtnetwork",
    "qtpdf",
    "qtsql",
    "qtopengl",
    "qtsvg",
    "qtmultimedia",
    "qtwebengine",
)

a.binaries = [
    entry
    for entry in a.binaries
    if not any(tok in entry[0].lower() for tok in _DROP_BINARY_SUBSTRINGS)
]
a.datas = [
    entry
    for entry in a.datas
    if "pyside6/translations" not in entry[0].replace("\\", "/").lower()
]

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

icns_path = assets_dir / "app_icon.icns"
icon_file = str(icns_path if icns_path.is_file() else assets_dir / "app_icon.png")

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="PDFSmartUtility",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=os.environ.get("MACOS_TARGET_ARCH") or None,
    codesign_identity=None,
    entitlements_file=None,
    icon=icon_file,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="PDFSmartUtility",
)

app = BUNDLE(
    coll,
    name="PDFSmartUtility.app",
    icon=icon_file,
    bundle_identifier="com.pnrdassam.pdfsmartutility",
    info_plist={
        "CFBundleName": "PDF Smart Utility",
        "CFBundleDisplayName": "PDF Smart Utility",
        "CFBundleShortVersionString": _app_version,
        "CFBundleVersion": _app_version,
        "NSHighResolutionCapable": True,
        "LSMinimumSystemVersion": "11.0",
        "NSLocalNetworkUsageDescription": (
            "PDF Smart Utility uses the local Wi-Fi network only when you open "
            "the Wi-Fi Transfer tab to discover and send files to nearby devices."
        ),
    },
)
