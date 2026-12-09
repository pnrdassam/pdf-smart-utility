"""Entry point for PDF Smart Utility – Offline Desktop Edition."""

from __future__ import annotations

import sys
from pathlib import Path

# Ensure src/ is importable when running from source
_SRC_DIR = Path(__file__).resolve().parent / "src"
if _SRC_DIR.is_dir() and str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from pdf_smart_utility import APP_NAME, APP_ORG, APP_VERSION
from pdf_smart_utility.config import get_asset_path
from pdf_smart_utility.ui.main_window import MainWindow


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setOrganizationName(APP_ORG)
    app.setApplicationVersion(APP_VERSION)
    icon_path = get_asset_path("app_icon.png")
    if icon_path.is_file():
        app.setWindowIcon(QIcon(str(icon_path)))

    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
