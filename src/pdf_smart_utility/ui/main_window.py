"""Main desktop window with sidebar navigation and stacked module pages."""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QGuiApplication, QIcon, QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QStackedWidget,
    QStatusBar,
    QVBoxLayout,
    QWidget,
)

from pdf_smart_utility import APP_NAME, APP_SHORT_NAME, APP_VERSION
from pdf_smart_utility.config import get_asset_path
from pdf_smart_utility.core.history import HistoryStore
from pdf_smart_utility.core.security import clear_app_caches
from pdf_smart_utility.ui.compressor_page import CompressorPage
from pdf_smart_utility.ui.dashboard_page import DashboardPage
from pdf_smart_utility.ui.history_page import HistoryPage
from pdf_smart_utility.ui.images_pdf_page import ImagesPdfPage
from pdf_smart_utility.ui.lan_transfer_page import LanTransferPage
from pdf_smart_utility.ui.organize_pdf_page import OrganizePdfPage
from pdf_smart_utility.ui.pdf_merger_page import PdfMergerPage
from pdf_smart_utility.ui.pdf_splitter_page import PdfSplitterPage
from pdf_smart_utility.ui.pdf_to_excel_page import PdfToExcelPage
from pdf_smart_utility.ui.pdf_to_word_page import PdfToWordPage
from pdf_smart_utility.ui.theme import APP_STYLESHEET


class MainWindow(QMainWindow):
    """Primary desktop window for PDF Smart Utility – Offline Desktop Edition."""

    def __init__(self, history: HistoryStore | None = None) -> None:
        super().__init__()
        self.setWindowTitle(APP_NAME)
        icon_path = get_asset_path("app_icon.png")
        if icon_path.is_file():
            self.setWindowIcon(QIcon(str(icon_path)))
        self.setMinimumSize(900, 560)
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            w = min(1240, max(900, avail.width() - 40))
            h = min(760, max(560, avail.height() - 40))
            self.resize(w, h)
        else:
            self.resize(1140, 680)
        self.setStyleSheet(APP_STYLESHEET)

        self.history = history or HistoryStore()
        self._nav_buttons: dict[str, QPushButton] = {}
        self._page_indices: dict[str, int] = {}

        self._build_ui()
        self._navigate("dashboard")

        # Optional opt-in startup update check (runs only if enabled in Settings)
        if self.dashboard_page.settings.auto_check_updates and self.dashboard_page.settings.github_update_repo:
            QTimer.singleShot(2500, lambda: self.dashboard_page.check_for_updates(silent=True))

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        main_layout = QHBoxLayout(central)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        # Sidebar
        sidebar = QFrame()
        sidebar.setObjectName("Sidebar")
        sidebar.setFixedWidth(220)
        side_layout = QVBoxLayout(sidebar)
        side_layout.setContentsMargins(12, 16, 12, 14)
        side_layout.setSpacing(6)

        brand_row = QHBoxLayout()
        brand_row.setSpacing(10)
        icon_path = get_asset_path("app_icon.png")
        if icon_path.is_file():
            logo_lbl = QLabel()
            pix = QPixmap(str(icon_path)).scaled(
                38,
                38,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            logo_lbl.setPixmap(pix)
            logo_lbl.setFixedSize(40, 40)
            logo_lbl.setStyleSheet("background: transparent;")
            brand_row.addWidget(logo_lbl)

        title_col = QVBoxLayout()
        title_col.setSpacing(1)
        title = QLabel(APP_SHORT_NAME)
        title.setObjectName("SidebarTitle")
        subtitle = QLabel(f"Desktop Edition v{APP_VERSION}")
        subtitle.setObjectName("SidebarSubtitle")
        title_col.addWidget(title)
        title_col.addWidget(subtitle)
        brand_row.addLayout(title_col, 1)
        side_layout.addLayout(brand_row)
        side_layout.addSpacing(14)

        nav_items = [
            ("dashboard", "  ⊞   Dashboard"),
            ("excel", "  ▦   PDF to Excel"),
            ("word", "  ▤   PDF to Word"),
            ("compress", "  ⇣   PDF Compressor"),
            ("split", "  ✂   PDF Separator (Split)"),
            ("merge", "  ⊕   Merge PDF"),
            ("images", "  ▣   Images ↔ PDF"),
            ("organize", "  ⚙   Organize & Protect"),
            ("lan", "  ⇄   Wi-Fi File Transfer"),
            ("history", "  ◷   Processing History"),
        ]
        for key, label in nav_items:
            btn = QPushButton(label)
            btn.setProperty("navButton", True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _checked=False, k=key: self._navigate(k))
            self._nav_buttons[key] = btn
            side_layout.addWidget(btn)

        side_layout.addStretch()

        dev_card = QFrame()
        dev_card.setObjectName("DeveloperFooterCard")
        dc_layout = QVBoxLayout(dev_card)
        dc_layout.setContentsMargins(10, 8, 10, 8)
        dev_info = QLabel(
            "<b>Design and Developed by :</b><br>"
            "<span style='color: #FFFFFF; font-weight: 700;'>Samiran Bordoloi</span><br>"
            "State Program Executive<br>"
            "Panchayat and Rural Development"
        )
        dev_info.setWordWrap(True)
        dev_info.setStyleSheet("color: #BFDBFE; font-size: 11px; background: transparent;")
        dc_layout.addWidget(dev_info)
        side_layout.addWidget(dev_card)

        main_layout.addWidget(sidebar)

        # Stacked content area
        self.stack = QStackedWidget()
        self.dashboard_page = DashboardPage(self.history)
        self.excel_page = PdfToExcelPage(self.history)
        self.word_page = PdfToWordPage(self.history)
        self.compressor_page = CompressorPage(self.history)
        self.splitter_page = PdfSplitterPage(self.history)
        self.merger_page = PdfMergerPage(self.history)
        self.images_page = ImagesPdfPage(self.history)
        self.organize_page = OrganizePdfPage(self.history)
        self.lan_page = LanTransferPage(self.history)
        self.history_page = HistoryPage(self.history)

        self._page_indices["dashboard"] = self.stack.addWidget(self.dashboard_page)
        self._page_indices["excel"] = self.stack.addWidget(self.excel_page)
        self._page_indices["word"] = self.stack.addWidget(self.word_page)
        self._page_indices["compress"] = self.stack.addWidget(self.compressor_page)
        self._page_indices["split"] = self.stack.addWidget(self.splitter_page)
        self._page_indices["merge"] = self.stack.addWidget(self.merger_page)
        self._page_indices["images"] = self.stack.addWidget(self.images_page)
        self._page_indices["organize"] = self.stack.addWidget(self.organize_page)
        self._page_indices["lan"] = self.stack.addWidget(self.lan_page)
        self._page_indices["history"] = self.stack.addWidget(self.history_page)

        # Cross-page signals
        self.dashboard_page.navigate_requested.connect(self._navigate)
        self.dashboard_page.settings_updated.connect(self.excel_page.apply_settings)
        self.dashboard_page.settings_updated.connect(self.word_page.apply_settings)
        self.dashboard_page.settings_updated.connect(self.compressor_page.apply_settings)
        self.dashboard_page.settings_updated.connect(self.splitter_page.apply_settings)
        self.dashboard_page.settings_updated.connect(self.merger_page.apply_settings)
        self.dashboard_page.settings_updated.connect(self.images_page.apply_settings)
        self.dashboard_page.settings_updated.connect(self.organize_page.apply_settings)
        self.dashboard_page.settings_updated.connect(self.lan_page.apply_settings)
        self.excel_page.history_changed.connect(self._refresh_views)
        self.excel_page.switch_to_word_requested.connect(lambda: self._navigate("word"))
        self.word_page.history_changed.connect(self._refresh_views)
        self.compressor_page.history_changed.connect(self._refresh_views)
        self.splitter_page.history_changed.connect(self._refresh_views)
        self.merger_page.history_changed.connect(self._refresh_views)
        self.images_page.history_changed.connect(self._refresh_views)
        self.organize_page.history_changed.connect(self._refresh_views)
        self.lan_page.history_changed.connect(self._refresh_views)
        self.history_page.history_cleared.connect(self._refresh_views)

        main_layout.addWidget(self.stack, 1)

        # Status bar
        status_bar = QStatusBar()
        status_bar.showMessage("Ready – Running completely offline. All processing stays on this PC.")
        self.setStatusBar(status_bar)

    def _navigate(self, key: str) -> None:
        idx = self._page_indices.get(key, 0)
        self.stack.setCurrentIndex(idx)
        for k, btn in self._nav_buttons.items():
            btn.setProperty("active", k == key)
            btn.style().unpolish(btn)
            btn.style().polish(btn)
        if key == "dashboard":
            self.dashboard_page.refresh()
        elif key == "history":
            self.history_page.refresh()

    def _refresh_views(self) -> None:
        self.dashboard_page.refresh()
        self.history_page.refresh()

    def closeEvent(self, event) -> None:
        # Gracefully stop any running background worker threads before exiting
        for page in (
            self.excel_page,
            self.word_page,
            self.compressor_page,
            self.splitter_page,
            self.merger_page,
        ):
            worker = getattr(page, "_worker", None)
            if worker is not None and worker.isRunning():
                if hasattr(worker, "cancel"):
                    worker.cancel()
                worker.wait(2000)
        upd_worker = getattr(self.dashboard_page, "_update_worker", None)
        if upd_worker is not None and upd_worker.isRunning():
            upd_worker.wait(1500)
        self.lan_page.shutdown_server()
        clear_app_caches()
        super().closeEvent(event)
