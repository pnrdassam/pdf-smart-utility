"""Module 4 – Local Processing History UI page."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Signal, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QComboBox,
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

from pdf_smart_utility.core.history import HistoryStore
from pdf_smart_utility.core.security import clear_app_caches, format_bytes


class HistoryPage(QWidget):
    """Displays local metadata-only processing history with filter and clear controls."""

    history_cleared = Signal()

    def __init__(self, history: HistoryStore, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.history = history
        self._build_ui()
        self.refresh()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(14)

        top = QHBoxLayout()
        tbox = QVBoxLayout()
        title = QLabel("Processing History")
        title.setProperty("sectionTitle", True)
        subtitle = QLabel(
            "Local metadata log only – PDF contents, passwords, and extracted data are never stored."
        )
        subtitle.setProperty("sectionSubtitle", True)
        tbox.addWidget(title)
        tbox.addWidget(subtitle)
        top.addLayout(tbox)
        top.addStretch()

        top.addWidget(QLabel("Filter:"))
        self.filter_combo = QComboBox()
        self.filter_combo.addItems(
            [
                "All",
                "PDF to Excel",
                "PDF to Word",
                "PDF Compress",
                "PDF Split",
                "PDF Merge",
                "Images to PDF",
                "PDF to Images",
                "PDF Organize",
                "LAN Send",
                "LAN Receive",
            ]
        )
        self.filter_combo.currentTextChanged.connect(self.refresh)
        top.addWidget(self.filter_combo)

        open_dir_btn = QPushButton("Open Output Folder")
        open_dir_btn.clicked.connect(self._open_selected_folder)
        top.addWidget(open_dir_btn)

        refresh_btn = QPushButton("Refresh")
        refresh_btn.clicked.connect(self.refresh)
        top.addWidget(refresh_btn)

        clear_btn = QPushButton("Clear History")
        clear_btn.setProperty("danger", True)
        clear_btn.clicked.connect(self._clear_history)
        top.addWidget(clear_btn)
        root.addLayout(top)

        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(
            [
                "File Name",
                "Original Size",
                "Processing Type",
                "Date & Time",
                "Status",
                "Output Location",
                "Details",
            ]
        )
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(6, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.verticalHeader().setVisible(False)
        self.table.cellDoubleClicked.connect(lambda _r, _c: self._open_selected_folder())
        root.addWidget(self.table, 1)

    def refresh(self) -> None:
        selected = self.filter_combo.currentText()
        records = self.history.list_records(limit=500, processing_type=selected)
        self.table.setRowCount(len(records))
        for r_idx, rec in enumerate(records):
            self.table.setItem(r_idx, 0, QTableWidgetItem(rec.file_name))
            self.table.setItem(r_idx, 1, QTableWidgetItem(format_bytes(rec.original_size_bytes)))
            self.table.setItem(r_idx, 2, QTableWidgetItem(rec.processing_type))
            self.table.setItem(r_idx, 3, QTableWidgetItem(rec.processed_at))
            self.table.setItem(r_idx, 4, QTableWidgetItem(rec.status))
            self.table.setItem(r_idx, 5, QTableWidgetItem(rec.output_location))
            self.table.setItem(r_idx, 6, QTableWidgetItem(rec.details))

    def _open_selected_folder(self) -> None:
        row = self.table.currentRow()
        if row < 0:
            QMessageBox.information(self, "Select Row", "Select a history record first to open its output folder.")
            return
        item = self.table.item(row, 5)
        loc = item.text().strip() if item else ""
        if not loc:
            QMessageBox.information(self, "No Output Path", "No output folder was recorded for this entry.")
            return
        target = Path(loc)
        folder = target if target.is_dir() else target.parent
        if not folder.exists():
            QMessageBox.warning(self, "Folder Not Found", f"Folder no longer exists:\n{folder}")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def _clear_history(self) -> None:
        resp = QMessageBox.question(
            self,
            "Clear Processing History",
            "Permanently clear all local processing history records?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if resp == QMessageBox.StandardButton.Yes:
            self.history.clear_history()
            clear_app_caches()
            self.refresh()
            self.history_cleared.emit()
