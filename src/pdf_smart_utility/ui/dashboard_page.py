"""Module 3 – Application Dashboard & Settings page."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from pdf_smart_utility import APP_VERSION
from pdf_smart_utility.config import AppSettings, load_settings, save_settings
from pdf_smart_utility.core.history import HistoryStore
from pdf_smart_utility.core.ocr_engine import get_tesseract_status
from pdf_smart_utility.core.security import format_bytes
from pdf_smart_utility.core.updater import UpdateInfo
from pdf_smart_utility.core.workers import UpdateCheckWorker
from pdf_smart_utility.ui.update_dialog import UpdateDialog
from pdf_smart_utility.ui.widgets import StatCard


class DashboardPage(QWidget):
    """Overview dashboard showing stats, recent activities, quick actions, and settings."""

    navigate_requested = Signal(str)  # "excel", "compress", "history"
    settings_updated = Signal(object)  # AppSettings

    def __init__(self, history: HistoryStore, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.history = history
        self.settings = load_settings()
        self._update_worker: UpdateCheckWorker | None = None
        self._silent_update_check = False
        self._build_ui()
        self.refresh()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(18)

        # Header
        header_row = QHBoxLayout()
        title_box = QVBoxLayout()
        title_row = QHBoxLayout()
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
        subtitle = QLabel(
            "100% offline local PDF processing with direct in-app Wi-Fi transfer and optional GitHub updates."
        )
        subtitle.setProperty("sectionSubtitle", True)
        title_box.addLayout(title_row)
        title_box.addWidget(subtitle)
        header_row.addLayout(title_box)
        header_row.addStretch()

        quick_excel = QPushButton("PDF to Excel")
        quick_excel.setProperty("primary", True)
        quick_excel.clicked.connect(lambda: self.navigate_requested.emit("excel"))
        quick_word = QPushButton("PDF to Word")
        quick_word.clicked.connect(lambda: self.navigate_requested.emit("word"))
        quick_compress = QPushButton("Compress PDF")
        quick_compress.clicked.connect(lambda: self.navigate_requested.emit("compress"))
        quick_split = QPushButton("Split PDF")
        quick_split.clicked.connect(lambda: self.navigate_requested.emit("split"))
        quick_merge = QPushButton("Merge PDF")
        quick_merge.clicked.connect(lambda: self.navigate_requested.emit("merge"))
        quick_lan = QPushButton("Wi-Fi Transfer")
        quick_lan.clicked.connect(lambda: self.navigate_requested.emit("lan"))
        header_row.addWidget(quick_excel)
        header_row.addWidget(quick_word)
        header_row.addWidget(quick_compress)
        header_row.addWidget(quick_split)
        header_row.addWidget(quick_merge)
        header_row.addWidget(quick_lan)
        root.addLayout(header_row)

        # Stat Cards
        cards_row = QHBoxLayout()
        cards_row.setSpacing(14)
        self.card_total = StatCard("Total Files Processed", "0")
        self.card_converted = StatCard("Total PDFs Converted", "0")
        self.card_compressed = StatCard("Total PDFs Compressed", "0")
        self.card_saved = StatCard("Total Storage Saved", "0 B")
        cards_row.addWidget(self.card_total)
        cards_row.addWidget(self.card_converted)
        cards_row.addWidget(self.card_compressed)
        cards_row.addWidget(self.card_saved)
        root.addLayout(cards_row)

        # Middle split: Recent Activities + Settings
        split = QHBoxLayout()
        split.setSpacing(16)

        # Recent activities
        recent_box = QGroupBox("Recent Activities")
        recent_layout = QVBoxLayout(recent_box)
        self.recent_table = QTableWidget(0, 5)
        self.recent_table.setHorizontalHeaderLabels(
            ["File Name", "Type", "Original Size", "Status", "Date & Time"]
        )
        self.recent_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.recent_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.recent_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.recent_table.verticalHeader().setVisible(False)
        recent_layout.addWidget(self.recent_table)

        view_all_btn = QPushButton("View Full Processing History")
        view_all_btn.clicked.connect(lambda: self.navigate_requested.emit("history"))
        recent_layout.addWidget(view_all_btn, alignment=Qt.AlignmentFlag.AlignRight)
        split.addWidget(recent_box, 3)

        # Application Settings
        settings_box = QGroupBox("Application Settings")
        settings_layout = QVBoxLayout(settings_box)

        form = QFormLayout()
        form.setSpacing(10)

        out_row = QHBoxLayout()
        self.default_dir_edit = QLineEdit(self.settings.default_output_dir)
        self.default_dir_edit.setPlaceholderText("Ask each time (default)")
        browse_dir_btn = QPushButton("Browse")
        browse_dir_btn.clicked.connect(self._browse_default_dir)
        out_row.addWidget(self.default_dir_edit)
        out_row.addWidget(browse_dir_btn)
        form.addRow("Default Output Folder:", out_row)

        self.ocr_dpi_spin = QSpinBox()
        self.ocr_dpi_spin.setRange(150, 300)
        self.ocr_dpi_spin.setSingleStep(10)
        self.ocr_dpi_spin.setValue(self.settings.ocr_dpi)
        form.addRow("OCR Render DPI:", self.ocr_dpi_spin)

        self.conf_spin = QSpinBox()
        self.conf_spin.setRange(30, 95)
        self.conf_spin.setSuffix("%")
        self.conf_spin.setValue(int(self.settings.ocr_low_confidence_threshold))
        form.addRow("Low OCR Alert Below:", self.conf_spin)

        self.max_mb_spin = QSpinBox()
        self.max_mb_spin.setRange(10, 250)
        self.max_mb_spin.setSuffix(" MB")
        self.max_mb_spin.setValue(self.settings.max_file_size_mb)
        form.addRow("Max PDF Size Limit:", self.max_mb_spin)

        self.default_comp_combo = QComboBox()
        self.default_comp_combo.addItems(["low", "medium", "high", "maximum"])
        self.default_comp_combo.setCurrentText(self.settings.default_compression_level)
        form.addRow("Default Compression:", self.default_comp_combo)

        self.preserve_zeros_chk = QCheckBox("Preserve leading zeros && LGD/account codes as text")
        self.preserve_zeros_chk.setChecked(self.settings.preserve_leading_zeros)
        form.addRow(self.preserve_zeros_chk)

        self.auto_deskew_chk = QCheckBox("Automatically deskew scanned PDF pages")
        self.auto_deskew_chk.setChecked(self.settings.auto_deskew_scans)
        form.addRow(self.auto_deskew_chk)

        self.github_repo_edit = QLineEdit(self.settings.github_update_repo)
        self.github_repo_edit.setPlaceholderText("owner/repo (e.g. username/pdf-smart-utility)")
        form.addRow("GitHub Update Repo:", self.github_repo_edit)

        self.auto_update_chk = QCheckBox("Check GitHub Releases for updates on startup")
        self.auto_update_chk.setChecked(self.settings.auto_check_updates)
        form.addRow(self.auto_update_chk)

        settings_layout.addLayout(form)

        # Offline Engine Status
        status_frame = QFrame()
        status_frame.setStyleSheet(
            "background-color: #F8FAFC; border: 1px solid #CBD5E1; border-radius: 6px; padding: 8px;"
        )
        sf_layout = QVBoxLayout(status_frame)
        self.ocr_status_lbl = QLabel()
        self.ocr_status_lbl.setWordWrap(True)
        sf_layout.addWidget(self.ocr_status_lbl)
        settings_layout.addWidget(status_frame)

        btn_row = QHBoxLayout()
        self.check_update_btn = QPushButton("Check for Updates")
        self.check_update_btn.clicked.connect(lambda: self.check_for_updates(silent=False))
        save_btn = QPushButton("Save Settings")
        save_btn.setProperty("primary", True)
        save_btn.clicked.connect(self._save_settings)
        btn_row.addWidget(self.check_update_btn)
        btn_row.addStretch()
        btn_row.addWidget(save_btn)
        settings_layout.addLayout(btn_row)
        settings_layout.addStretch()

        split.addWidget(settings_box, 2)
        root.addLayout(split, 1)

    def _browse_default_dir(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Select Default Output Folder")
        if folder:
            self.default_dir_edit.setText(folder)

    def _save_settings(self) -> None:
        self.settings = AppSettings(
            default_output_dir=self.default_dir_edit.text().strip(),
            ocr_dpi=self.ocr_dpi_spin.value(),
            ocr_low_confidence_threshold=float(self.conf_spin.value()),
            max_file_size_mb=self.max_mb_spin.value(),
            preserve_leading_zeros=self.preserve_zeros_chk.isChecked(),
            auto_deskew_scans=self.auto_deskew_chk.isChecked(),
            default_compression_level=self.default_comp_combo.currentText(),
            github_update_repo=self.github_repo_edit.text().strip(),
            auto_check_updates=self.auto_update_chk.isChecked(),
        ).sanitized()
        save_settings(self.settings)
        self.settings_updated.emit(self.settings)
        QMessageBox.information(self, "Settings Saved", "Application settings have been saved locally.")

    def check_for_updates(self, silent: bool = False) -> None:
        """Check GitHub Releases for a newer version of PDF Smart Utility."""
        repo = self.github_repo_edit.text().strip() or self.settings.github_update_repo
        if not repo:
            if not silent:
                QMessageBox.information(
                    self,
                    "GitHub Repository Not Set",
                    "Enter your GitHub repository (e.g. 'username/pdf-smart-utility') in "
                    "'GitHub Update Repo' under Application Settings and click Save Settings.",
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
        self.check_update_btn.setText("Check for Updates")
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
        self.check_update_btn.setText("Check for Updates")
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
            f"<b style='color:{color};'>Offline OCR Engine:</b> {ocr_msg}<br>"
            f"<span style='color:#475569; font-size:11px;'>Installed Version: <b>v{APP_VERSION}</b> • "
            "Telemetry: Disabled (GitHub update check is opt-in)</span>"
        )

        records = self.history.list_records(limit=12)
        self.recent_table.setRowCount(len(records))
        for r_idx, rec in enumerate(records):
            self.recent_table.setItem(r_idx, 0, QTableWidgetItem(rec.file_name))
            self.recent_table.setItem(r_idx, 1, QTableWidgetItem(rec.processing_type))
            self.recent_table.setItem(r_idx, 2, QTableWidgetItem(format_bytes(rec.original_size_bytes)))
            self.recent_table.setItem(r_idx, 3, QTableWidgetItem(rec.status))
            self.recent_table.setItem(r_idx, 4, QTableWidgetItem(rec.processed_at))
