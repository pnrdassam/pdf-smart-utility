# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for PDF Smart Utility – Compact & Reliable Windows Build.

Builds a standalone Windows executable (PDFSmartUtility.exe) with bundled offline
Tesseract OCR + English tessdata, PDF/Excel/Word/Compress/Split/Merge engines,
and local Wi-Fi / LAN File Transfer (up to 1 GB).
"""

from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files

block_cipher = None
ROOT = Path(SPECPATH).resolve().parent

datas = collect_data_files("docx")

assets_dir = ROOT / "src" / "pdf_smart_utility" / "assets"
if assets_dir.is_dir():
    datas.append((str(assets_dir), "assets"))

# Bundle only runtime Tesseract files (skip HTML manuals, Java jars, and training docs)
tesseract_dir = ROOT / "third_party" / "tesseract"
if tesseract_dir.is_dir():
    for item in tesseract_dir.iterdir():
        if item.is_file() and item.suffix.lower() in {".exe", ".dll"}:
            datas.append((str(item), "third_party/tesseract"))
    tessdata_dir = tesseract_dir / "tessdata"
    if tessdata_dir.is_dir():
        for item in tessdata_dir.iterdir():
            if item.is_file() and item.suffix.lower() == ".traineddata":
                datas.append((str(item), "third_party/tesseract/tessdata"))
            elif item.is_dir() and item.name in {"configs", "tessconfigs"}:
                datas.append((str(item), f"third_party/tesseract/tessdata/{item.name}"))

_EXCLUDED_MODULES = [
    # Dev / test / unused stdlib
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
    # Unused heavy PySide6 modules (only QtCore, QtGui, QtWidgets are used)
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
    binaries=[],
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
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

# Trim unused Qt binaries & translation bundles that PySide6 hooks pull in automatically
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
    "opengl32sw.dll",
    "d3dcompiler_47.dll",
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

# Fast-startup --onedir bundle (packaged into a single installer PDFSmartUtility_Setup.exe)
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
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ROOT / "src" / "pdf_smart_utility" / "assets" / "app_icon.ico"),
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
