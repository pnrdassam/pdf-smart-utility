"""Module 3 – Clean, Responsive Application Dashboard."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from pdf_smart_utility import APP_VERSION
from pdf_smart_utility.config import DEFAULT_GITHUB_REPO, AppSettings, load_settings
from pdf_smart_utility.core.history import HistoryStore
from pdf_smart_utility.core.ocr_engine import get_tesseract_status
from pdf_smart_utility.core.security import format_bytes
from pdf_smart_utility.core.updater import UpdateInfo
from pdf_smart_utility.core.workers import UpdateCheckWorker
from pdf_smart_utility.ui.update_dialog import UpdateDialog
from pdf_smart_utility.ui.widgets import StatCard


class DashboardPage(QWidget):
    """Clean overview dashboard with quick tools, stats, recent activities, and update check."""

    navigate_requested = Signal(str)
    settings_updated = Signal(object)  # AppSettings

    def __init__(self, history: HistoryStore, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.history = history
        self.settings: AppSettings = load_settings()
        self._update_worker: UpdateCheckWorker | None = None
        self._silent_update_check = False
        self._build_ui()
        self.refresh()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 22, 16)
        root.setSpacing(14)

        # Header (dedicated row so title/subtitle never collide with action buttons)
        title_row = QHBoxLayout()
        title_row.setSpacing(10)
        title = QLabel("Application Dashboard")
        title.setProperty("sectionTitle", True)
        ver_badge = QLabel(f"v{APP_VERSION}")
        ver_badge.setStyleSheet(
            "color: #1D4ED8; background-color: #DBEAFE; border: 1px solid #93C5FD; "
            "border-radius: 10px; padding: 2px 10px; font-size: 11.5px; font-weight: 700;"
        )
        title_row.addWidget(title)
        title_row.addWidget(ver_badge)
        title_row.addStretch()

        self.check_update_btn = QPushButton("↻  Check for Updates")
        self.check_update_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.check_update_btn.clicked.connect(lambda: self.check_for_updates(silent=False))
        title_row.addWidget(self.check_update_btn)
        root.addLayout(title_row)

        subtitle = QLabel(
            "100% offline local PDF workspace — extract tables, convert to Word, compress, split, merge, "
            "and transfer files over local Wi-Fi."
        )
        subtitle.setProperty("sectionSubtitle", True)
        subtitle.setWordWrap(True)
        root.addWidget(subtitle)

        # Quick Launch Bar (clean 2x4 grid so buttons never clip on smaller screens)
        quick_card = QFrame()
        quick_card.setProperty("card", True)
        quick_lay = QGridLayout(quick_card)
        quick_lay.setContentsMargins(12, 10, 12, 10)
        quick_lay.setSpacing(8)

        quick_actions = [
            ("excel", "▦  PDF to Excel", True),
            ("word", "▤  PDF to Word", False),
            ("compress", "⇣  Compress PDF", False),
            ("split", "✂  Split PDF", False),
            ("merge", "⊕  Merge PDF", False),
            ("images", "▣  Images ↔ PDF", False),
            ("organize", "⚙  Organize & Protect", False),
            ("lan", "⇄  Wi-Fi Transfer", False),
        ]
        for idx, (key, text, is_primary) in enumerate(quick_actions):
            btn = QPushButton(text)
            btn.setMinimumHeight(34)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            if is_primary:
                btn.setProperty("primary", True)
            btn.clicked.connect(lambda _checked=False, k=key: self.navigate_requested.emit(k))
            quick_lay.addWidget(btn, idx // 4, idx % 4)
        root.addWidget(quick_card)

        # Stat Cards
        cards_row = QHBoxLayout()
        cards_row.setSpacing(12)
        self.card_total = StatCard("Total Files Processed", "0")
        self.card_converted = StatCard("Total PDFs Converted", "0")
        self.card_compressed = StatCard("Total PDFs Compressed", "0")
        self.card_saved = StatCard("Total Storage Saved", "0 B")
        cards_row.addWidget(self.card_total)
        cards_row.addWidget(self.card_converted)
        cards_row.addWidget(self.card_compressed)
        cards_row.addWidget(self.card_saved)
        root.addLayout(cards_row)

        # Recent Activities (full width, clean & spacious)
        recent_box = QGroupBox("Recent Activities")
        recent_layout = QVBoxLayout(recent_box)
        recent_layout.setSpacing(8)
        self.recent_table = QTableWidget(0, 5)
        self.recent_table.setHorizontalHeaderLabels(
            ["File Name", "Type", "Original Size", "Status", "Date & Time"]
        )
        self.recent_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.recent_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.recent_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.recent_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.recent_table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self.recent_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.recent_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.recent_table.verticalHeader().setVisible(False)
        recent_layout.addWidget(self.recent_table, 1)

        footer_row = QHBoxLayout()
        self.ocr_status_lbl = QLabel()
        self.ocr_status_lbl.setStyleSheet("color: #475569; font-size: 12px;")
        footer_row.addWidget(self.ocr_status_lbl, 1)

        view_all_btn = QPushButton("View Full Processing History")
        view_all_btn.clicked.connect(lambda: self.navigate_requested.emit("history"))
        footer_row.addWidget(view_all_btn)
        recent_layout.addLayout(footer_row)

        root.addWidget(recent_box, 1)

    def check_for_updates(self, silent: bool = False) -> None:
        """Check GitHub Releases for a newer version of PDF Smart Utility."""
        repo = (self.settings.github_update_repo or DEFAULT_GITHUB_REPO).strip()
        if not repo:
            if not silent:
                QMessageBox.information(
                    self,
                    "Updates Not Configured",
                    "No update repository is configured for this build.",
                )
            return
        if self._update_worker and self._update_worker.isRunning():
            return

        self._silent_update_check = silent
        self.check_update_btn.setEnabled(False)
        self.check_update_btn.setText("Checking...")
        self._update_worker = UpdateCheckWorker(repo=repo, current_version=APP_VERSION)
        self._update_worker.update_found.connect(self._on_update_check_done)
        self._update_worker.error_occurred.connect(self._on_update_check_error)
        self._update_worker.start()

    def _on_update_check_done(self, info: UpdateInfo) -> None:
        self.check_update_btn.setEnabled(True)
        self.check_update_btn.setText("↻  Check for Updates")
        if info.update_available:
            dlg = UpdateDialog(info, parent=self)
            dlg.exec()
        elif not self._silent_update_check:
            QMessageBox.information(
                self,
                "Up to Date",
                f"You are already running the latest version (v{info.current_version}).",
            )

    def _on_update_check_error(self, message: str) -> None:
        self.check_update_btn.setEnabled(True)
        self.check_update_btn.setText("↻  Check for Updates")
        if not self._silent_update_check:
            QMessageBox.warning(self, "Update Check Failed", message)

    def refresh(self) -> None:
        stats = self.history.get_dashboard_stats()
        self.card_total.set_value(str(stats.total_files_processed))
        self.card_converted.set_value(str(stats.total_pdfs_converted))
        self.card_compressed.set_value(str(stats.total_pdfs_compressed))
        self.card_saved.set_value(format_bytes(stats.total_storage_saved_bytes))

        ok, ocr_msg = get_tesseract_status()
        color = "#15803D" if ok else "#B45309"
        self.ocr_status_lbl.setText(
            f"<b style='color:{color};'>● Offline OCR:</b> {ocr_msg}  •  "
            f"<b>Version:</b> v{APP_VERSION}"
        )

        records = self.history.list_records(limit=15)
        self.recent_table.setRowCount(len(records))
        for r_idx, rec in enumerate(records):
            self.recent_table.setItem(r_idx, 0, QTableWidgetItem(rec.file_name))
            self.recent_table.setItem(r_idx, 1, QTableWidgetItem(rec.processing_type))
            self.recent_table.setItem(r_idx, 2, QTableWidgetItem(format_bytes(rec.original_size_bytes)))
            self.recent_table.setItem(r_idx, 3, QTableWidgetItem(rec.status))
            self.recent_table.setItem(r_idx, 4, QTableWidgetItem(rec.processed_at))
