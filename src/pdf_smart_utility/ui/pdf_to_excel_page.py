"""Module 1 – PDF to Excel Converter UI page."""

from __future__ import annotations

from pathlib import Path

import fitz
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from pdf_smart_utility.config import AppSettings, load_settings
from pdf_smart_utility.core.excel_exporter import export_tables_to_csv, export_tables_to_xlsx
from pdf_smart_utility.core.history import HistoryStore
from pdf_smart_utility.core.models import ExtractedTable, ExtractionOptions
from pdf_smart_utility.core.pdf_extractor import assess_pdf_tabular_content
from pdf_smart_utility.core.security import clear_app_caches, format_bytes, resolve_safe_output_path
from pdf_smart_utility.core.workers import ExtractionWorker
from pdf_smart_utility.ui.widgets import (
    EditableTablePreviewWidget,
    ManualTableSelectorDialog,
    PasswordDialog,
    PdfDropZone,
    PdfPreviewWidget,
    TaskCompleteDialog,
)


class PdfToExcelPage(QWidget):
    """Full PDF-to-Excel converter with batch upload, auto/manual extraction, OCR, preview/edit, and export."""

    history_changed = Signal()
    switch_to_word_requested = Signal()

    def __init__(self, history: HistoryStore, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.history = history
        self.settings: AppSettings = load_settings()
        self.selected_files: list[Path] = []
        self.passwords: dict[str, str] = {}
        self.extracted_tables: list[ExtractedTable] = []
        self.manual_bbox: tuple[float, float, float, float] | None = None
        self.manual_vlines: list[float] = []
        self.manual_hlines: list[float] = []
        self._worker: ExtractionWorker | None = None
        self._build_ui()

    def apply_settings(self, settings: AppSettings) -> None:
        self.settings = settings
        self.preserve_zeros_chk.setChecked(settings.preserve_leading_zeros)
        self.auto_deskew_chk.setChecked(settings.auto_deskew_scans)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 14, 18, 14)
        root.setSpacing(10)

        # Title
        title = QLabel("PDF to Excel Converter")
        title.setProperty("sectionTitle", True)
        subtitle = QLabel(
            "Extract structured tables from digital or scanned PDFs (including rotated/landscape tables), "
            "edit cells inline, and export to XLSX or CSV while preserving leading zeros."
        )
        subtitle.setProperty("sectionSubtitle", True)
        subtitle.setWordWrap(True)
        root.addWidget(title)
        root.addWidget(subtitle)

        best_practice_lbl = QLabel(
            "<b>Best Practice:</b> Use PDF to Excel only for PDFs containing structured tabular data "
            "(registers, LGD lists, financial tables). Converting letters, circulars, or non-tabular PDFs "
            "to Excel is not recommended — use <b>PDF to Word</b> for narrative documents."
        )
        best_practice_lbl.setWordWrap(True)
        best_practice_lbl.setStyleSheet(
            "color: #1E3A8A; background-color: #EFF6FF; border: 1px solid #BFDBFE; "
            "border-radius: 6px; padding: 7px 10px; font-size: 12px;"
        )
        root.addWidget(best_practice_lbl)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        # LEFT PANEL: Upload + Options (wrapped in scroll area so controls never clip on smaller screens)
        left_scroll = QScrollArea()
        left_scroll.setWidgetResizable(True)
        left_scroll.setFrameShape(QFrame.Shape.NoFrame)
        left_scroll.setMinimumWidth(420)
        left_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")

        left_panel = QWidget()
        left_panel.setObjectName("LeftScrollContent")
        left_panel.setStyleSheet("#LeftScrollContent { background: transparent; }")
        left_layout = QVBoxLayout(left_panel)
        left_layout.setContentsMargins(0, 0, 8, 0)
        left_layout.setSpacing(10)

        self.drop_zone = PdfDropZone(
            title="Drop PDF File(s) for Table Extraction",
            subtitle="Supports multiple PDFs, portrait & landscape, rotated tables, and scanned documents",
        )
        self.drop_zone.files_selected.connect(self._add_files)
        left_layout.addWidget(self.drop_zone)

        # Selected files list
        files_bar = QHBoxLayout()
        files_bar.addWidget(QLabel("<b>Queued PDF Files:</b>"))
        files_bar.addStretch()
        clear_files_btn = QPushButton("Clear List")
        clear_files_btn.clicked.connect(self._clear_files)
        files_bar.addWidget(clear_files_btn)
        left_layout.addLayout(files_bar)

        self.file_list = QListWidget()
        self.file_list.setMaximumHeight(82)
        self.file_list.currentRowChanged.connect(self._on_file_row_selected)
        left_layout.addWidget(self.file_list)

        self.non_tabular_warn_lbl = QLabel("")
        self.non_tabular_warn_lbl.setWordWrap(True)
        self.non_tabular_warn_lbl.setStyleSheet(
            "color: #92400E; background-color: #FFFBEB; border: 1px solid #FDE68A; "
            "border-radius: 6px; padding: 6px 8px; font-size: 11.5px; font-weight: 600;"
        )
        self.non_tabular_warn_lbl.setVisible(False)
        left_layout.addWidget(self.non_tabular_warn_lbl)

        # Extraction options
        opts_box = QGroupBox("Extraction && OCR Options")
        opts_layout = QVBoxLayout(opts_box)
        opts_layout.setSpacing(8)

        row1 = QHBoxLayout()
        row1.addWidget(QLabel("Pages:"))
        self.pages_edit = QLineEdit("all")
        self.pages_edit.setPlaceholderText("Auto-detected (e.g. 1-5 or 1,3)")
        row1.addWidget(self.pages_edit, 1)

        self.page_count_lbl = QLabel("")
        self.page_count_lbl.setStyleSheet("color: #1E3A8A; font-size: 11.5px; font-weight: 600;")
        row1.addWidget(self.page_count_lbl)

        row1.addWidget(QLabel("Mode:"))
        self.mode_combo = QComboBox()
        self.mode_combo.addItems(["auto", "lattice", "stream", "manual"])
        row1.addWidget(self.mode_combo)
        opts_layout.addLayout(row1)

        row2 = QHBoxLayout()
        row2.addWidget(QLabel("Header Row (0=first, -1=none):"))
        self.header_row_spin = QSpinBox()
        self.header_row_spin.setRange(-1, 20)
        self.header_row_spin.setValue(0)
        row2.addWidget(self.header_row_spin)

        self.manual_sel_btn = QPushButton("Manual Area / Separators...")
        self.manual_sel_btn.setMinimumHeight(30)
        self.manual_sel_btn.clicked.connect(self._open_manual_selector)
        row2.addWidget(self.manual_sel_btn)
        opts_layout.addLayout(row2)

        self.manual_status_lbl = QLabel("Manual region: None (automatic full-page detection)")
        self.manual_status_lbl.setStyleSheet("color: #64748B; font-size: 11px;")
        opts_layout.addWidget(self.manual_status_lbl)

        self.auto_rotate_chk = QCheckBox("Auto-detect && correct rotated pages and tables")
        self.auto_rotate_chk.setChecked(True)
        self.auto_ocr_chk = QCheckBox("Auto-detect scanned pages and run offline Tesseract OCR")
        self.auto_ocr_chk.setChecked(True)
        self.force_ocr_chk = QCheckBox("Force OCR on all selected pages")
        self.force_ocr_chk.setChecked(False)
        self.auto_deskew_chk = QCheckBox("Deskew && enhance scanned images before OCR")
        self.auto_deskew_chk.setChecked(self.settings.auto_deskew_scans)
        self.preserve_zeros_chk = QCheckBox("Preserve leading zeros && LGD/account codes as text")
        self.preserve_zeros_chk.setChecked(self.settings.preserve_leading_zeros)

        for chk in (
            self.auto_rotate_chk,
            self.auto_ocr_chk,
            self.force_ocr_chk,
            self.auto_deskew_chk,
            self.preserve_zeros_chk,
        ):
            opts_layout.addWidget(chk)

        left_layout.addWidget(opts_box)

        # Action buttons
        action_row = QHBoxLayout()
        self.extract_btn = QPushButton("Extract Tables")
        self.extract_btn.setProperty("primary", True)
        self.extract_btn.setMinimumHeight(38)
        self.extract_btn.clicked.connect(self._start_extraction)

        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setProperty("danger", True)
        self.cancel_btn.setMinimumHeight(38)
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.clicked.connect(self._cancel_extraction)

        action_row.addWidget(self.extract_btn, 2)
        action_row.addWidget(self.cancel_btn, 1)
        left_layout.addLayout(action_row)

        self.progress_bar = QProgressBar()
        self.progress_bar.setValue(0)
        self.status_lbl = QLabel("Ready. Drop or browse PDF files to begin.")
        self.status_lbl.setWordWrap(True)
        self.status_lbl.setStyleSheet("color: #475569; font-size: 12px;")
        left_layout.addWidget(self.progress_bar)
        left_layout.addWidget(self.status_lbl)
        left_layout.addStretch()

        # RIGHT PANEL: Tabbed PDF Preview + Extracted Tables Editor
        right_panel = QWidget()
        right_layout = QVBoxLayout(right_panel)
        right_layout.setContentsMargins(8, 0, 0, 0)
        right_layout.setSpacing(8)

        preview_header = QHBoxLayout()
        self.preview_info_lbl = QLabel("<b>PDF Preview &amp; Extracted Tables</b>")
        preview_header.addWidget(self.preview_info_lbl)
        preview_header.addStretch()

        self.export_xlsx_btn = QPushButton("Export to Excel (.xlsx)")
        self.export_xlsx_btn.setProperty("success", True)
        self.export_xlsx_btn.setEnabled(False)
        self.export_xlsx_btn.clicked.connect(self._export_xlsx)

        self.export_csv_btn = QPushButton("Export to CSV (.csv)")
        self.export_csv_btn.setEnabled(False)
        self.export_csv_btn.clicked.connect(self._export_csv)

        preview_header.addWidget(self.export_xlsx_btn)
        preview_header.addWidget(self.export_csv_btn)
        right_layout.addLayout(preview_header)

        self.right_tabs = QTabWidget()

        # Tab 1: Live PDF Preview
        self.pdf_preview = PdfPreviewWidget()
        self.right_tabs.addTab(self.pdf_preview, "PDF Preview")

        # Tab 2: Extracted Tables Editor
        tables_container = QWidget()
        tc_layout = QVBoxLayout(tables_container)
        tc_layout.setContentsMargins(6, 6, 6, 6)
        self.ocr_legend_lbl = QLabel(
            "Double-click any cell to edit  |  Yellow = Low OCR confidence  |  Green = Manually verified"
        )
        self.ocr_legend_lbl.setStyleSheet("color: #64748B; font-size: 11px;")
        tc_layout.addWidget(self.ocr_legend_lbl)
        self.table_tabs = QTabWidget()
        tc_layout.addWidget(self.table_tabs, 1)
        self.right_tabs.addTab(tables_container, "Extracted Tables")

        right_layout.addWidget(self.right_tabs, 1)

        left_scroll.setWidget(left_panel)
        right_panel.setMinimumWidth(380)
        splitter.addWidget(left_scroll)
        splitter.addWidget(right_panel)
        splitter.setChildrenCollapsible(False)
        splitter.setStretchFactor(0, 4)
        splitter.setStretchFactor(1, 5)
        splitter.setSizes([450, 560])
        root.addWidget(splitter, 1)

    def _detect_page_count(self, path: Path) -> int:
        try:
            doc = fitz.open(str(path))
            try:
                if doc.needs_pass:
                    pw = self.passwords.get(str(path))
                    if not pw or not doc.authenticate(pw):
                        return 0
                return int(doc.page_count)
            finally:
                doc.close()
        except Exception:
            return 0

    def _update_auto_page_range(self, active_path: Path | None = None) -> None:
        if not self.selected_files:
            self.pages_edit.setText("all")
            self.page_count_lbl.setText("")
            return

        if len(self.selected_files) == 1:
            target = active_path or self.selected_files[0]
            count = self._detect_page_count(target)
            if count == 1:
                self.pages_edit.setText("1")
                self.page_count_lbl.setText("(1 page)")
            elif count > 1:
                self.pages_edit.setText(f"1-{count}")
                self.page_count_lbl.setText(f"({count} pages)")
            else:
                self.pages_edit.setText("all")
                self.page_count_lbl.setText("(Locked)")
        else:
            counts = [self._detect_page_count(p) for p in self.selected_files]
            valid_counts = [c for c in counts if c > 0]
            if valid_counts and len(set(valid_counts)) == 1 and len(valid_counts) == len(self.selected_files):
                c = valid_counts[0]
                self.pages_edit.setText("1" if c == 1 else f"1-{c}")
            else:
                self.pages_edit.setText("all")
            total = sum(valid_counts)
            self.page_count_lbl.setText(
                f"({total} pages / {len(self.selected_files)} files)" if total > 0 else ""
            )

    def _add_files(self, paths: list[Path]) -> None:
        existing = {str(p.resolve()) for p in self.selected_files}
        for p in paths:
            rp = str(p.resolve())
            if rp not in existing and p.is_file():
                self.selected_files.append(p)
                existing.add(rp)
                pg = self._detect_page_count(p)
                pg_txt = f", {pg} pg" if pg > 0 else ""
                item = QListWidgetItem(f"{p.name}  ({format_bytes(p.stat().st_size)}{pg_txt})")
                item.setToolTip(str(p))
                self.file_list.addItem(item)
        if self.selected_files:
            self.file_list.setCurrentRow(len(self.selected_files) - 1)
            self.pdf_preview.load_pdf(self.selected_files[-1])
            self.right_tabs.setCurrentIndex(0)
            self._update_auto_page_range(self.selected_files[-1])
        self._update_tabular_warning()
        self.status_lbl.setText(f"{len(self.selected_files)} PDF file(s) ready for extraction.")

    def _update_tabular_warning(self) -> None:
        flagged: list[str] = []
        for p in self.selected_files:
            ok, _msg = assess_pdf_tabular_content(p, password=self.passwords.get(str(p)))
            if not ok:
                flagged.append(p.name)
        if flagged:
            names = ", ".join(flagged[:3])
            if len(flagged) > 3:
                names += f" (+{len(flagged) - 3} more)"
            self.non_tabular_warn_lbl.setText(
                f"Caution: {names} does not appear to contain structured tables. "
                "Converting non-tabular PDFs to Excel is not best practice — consider PDF to Word."
            )
            self.non_tabular_warn_lbl.setVisible(True)
        else:
            self.non_tabular_warn_lbl.setText("")
            self.non_tabular_warn_lbl.setVisible(False)

    def _on_file_row_selected(self, row: int) -> None:
        if 0 <= row < len(self.selected_files):
            p = self.selected_files[row]
            self.pdf_preview.load_pdf(p, password=self.passwords.get(str(p)))

    def _clear_files(self) -> None:
        self.selected_files.clear()
        self.passwords.clear()
        self.extracted_tables.clear()
        self.file_list.clear()
        self.table_tabs.clear()
        self.export_xlsx_btn.setEnabled(False)
        self.export_csv_btn.setEnabled(False)
        self.progress_bar.setValue(0)
        self.pdf_preview.clear_preview()
        self.manual_bbox = None
        self.manual_vlines.clear()
        self.manual_hlines.clear()
        self.manual_status_lbl.setText("Manual region: None (automatic full-page detection)")
        self.non_tabular_warn_lbl.setText("")
        self.non_tabular_warn_lbl.setVisible(False)
        self._update_auto_page_range()
        clear_app_caches()
        self.status_lbl.setText("File queue and temporary caches cleared.")

    def _open_manual_selector(self) -> None:
        if not self.selected_files:
            QMessageBox.information(self, "No PDF Selected", "Please add at least one PDF file first.")
            return
        target = self.selected_files[0]
        dlg = ManualTableSelectorDialog(target, password=self.passwords.get(str(target)), parent=self)
        if dlg.exec():
            bbox, vlines, hlines = dlg.get_normalized_selection()
            self.manual_bbox = bbox
            self.manual_vlines = vlines
            self.manual_hlines = hlines
            self.mode_combo.setCurrentText("manual")
            self.manual_status_lbl.setText(
                f"Manual selection active: area={'Yes' if bbox else 'Full'}, "
                f"col seps={len(vlines)}, row seps={len(hlines)}"
            )

    def _start_extraction(self) -> None:
        if not self.selected_files:
            QMessageBox.warning(self, "No Files", "Please select at least one PDF file.")
            return

        opts = ExtractionOptions(
            page_selection=self.pages_edit.text().strip() or "all",
            mode=self.mode_combo.currentText(),
            header_row_index=self.header_row_spin.value(),
            force_ocr=self.force_ocr_chk.isChecked(),
            auto_ocr_scans=self.auto_ocr_chk.isChecked(),
            auto_rotate=self.auto_rotate_chk.isChecked(),
            auto_deskew=self.auto_deskew_chk.isChecked(),
            ocr_dpi=self.settings.ocr_dpi,
            low_confidence_threshold=self.settings.ocr_low_confidence_threshold,
            preserve_leading_zeros=self.preserve_zeros_chk.isChecked(),
            manual_bbox=self.manual_bbox,
            explicit_vertical_lines=list(self.manual_vlines),
            explicit_horizontal_lines=list(self.manual_hlines),
        )

        self.extract_btn.setEnabled(False)
        self.cancel_btn.setEnabled(True)
        self.export_xlsx_btn.setEnabled(False)
        self.export_csv_btn.setEnabled(False)
        self.progress_bar.setValue(0)
        self.status_lbl.setText("Starting offline extraction...")

        self._worker = ExtractionWorker(self.selected_files, opts, passwords=self.passwords)
        self._worker.progress.connect(self._on_progress)
        self._worker.finished_tables.connect(self._on_finished)
        self._worker.password_required.connect(self._on_password_required)
        self._worker.error_occurred.connect(self._on_error)
        self._worker.start()

    def _cancel_extraction(self) -> None:
        if self._worker and self._worker.isRunning():
            self._worker.cancel()
            self.status_lbl.setText("Cancelling extraction...")

    def _on_progress(self, current: int, total: int, message: str) -> None:
        pct = int((current / max(1, total)) * 100)
        self.progress_bar.setValue(pct)
        self.status_lbl.setText(message)

    def _on_password_required(self, file_path: str) -> None:
        self.extract_btn.setEnabled(True)
        self.cancel_btn.setEnabled(False)
        dlg = PasswordDialog(Path(file_path).name, self)
        if dlg.exec():
            self.passwords[file_path] = dlg.password()
            self._update_auto_page_range(Path(file_path))
            self._start_extraction()
        else:
            self.status_lbl.setText("Extraction cancelled: password not provided.")

    def _on_error(self, message: str) -> None:
        self.extract_btn.setEnabled(True)
        self.cancel_btn.setEnabled(False)
        self.status_lbl.setText(f"Error: {message}")
        QMessageBox.critical(self, "Extraction Error", message)
        for p in self.selected_files:
            self.history.add_record(
                file_name=p.name,
                original_size_bytes=p.stat().st_size if p.is_file() else 0,
                processing_type="PDF to Excel",
                status="Failed",
                details=message,
            )
        self.history_changed.emit()

    def _on_finished(self, tables: list[ExtractedTable], warnings: list[str]) -> None:
        self.extract_btn.setEnabled(True)
        self.cancel_btn.setEnabled(False)
        self.progress_bar.setValue(100)
        self.extracted_tables = tables

        self.table_tabs.clear()
        for idx, tbl in enumerate(tables):
            tab_widget = QWidget()
            vlay = QVBoxLayout(tab_widget)
            vlay.setContentsMargins(6, 6, 6, 6)

            meta_parts = [
                f"File: {tbl.source_file}",
                f"Page: {tbl.page_number}",
                f"Rows: {tbl.num_rows}",
                f"Cols: {tbl.num_cols}",
                f"Method: {tbl.extraction_method.upper()}",
            ]
            if tbl.page_rotation_applied:
                meta_parts.append(f"Auto-Rotated: {tbl.page_rotation_applied}°")
            if tbl.avg_confidence is not None:
                meta_parts.append(
                    f"OCR Confidence: {tbl.avg_confidence:.1f}% (Low cells: {tbl.low_confidence_cells})"
                )

            meta_lbl = QLabel("  |  ".join(meta_parts))
            meta_lbl.setStyleSheet("color: #1E3A8A; font-weight: 600; font-size: 12px;")
            vlay.addWidget(meta_lbl)

            editor = EditableTablePreviewWidget()
            editor.load_table(tbl, self.settings.ocr_low_confidence_threshold)
            vlay.addWidget(editor, 1)

            tab_title = tbl.sheet_name or f"Table {idx + 1}"
            self.table_tabs.addTab(tab_widget, tab_title)

        has_tables = len(tables) > 0
        self.export_xlsx_btn.setEnabled(has_tables)
        self.export_csv_btn.setEnabled(has_tables)
        if has_tables:
            self.right_tabs.setCurrentIndex(1)

        warn_suffix = f" ({len(warnings)} warning(s))" if warnings else ""
        self.status_lbl.setText(
            f"Extracted {len(tables)} table(s) from {len(self.selected_files)} file(s).{warn_suffix}"
        )
        if not has_tables:
            msg_box = QMessageBox(self)
            msg_box.setIcon(QMessageBox.Icon.Warning)
            msg_box.setWindowTitle("No Structured Tabular Data Detected")
            msg_box.setText(
                "No structured tables were detected in the selected PDF file(s).\n\n"
                "Converting PDFs without tabular data (such as letters, circulars, or narrative reports) "
                "to Excel is not a best practice and produces fragmented spreadsheets."
            )
            msg_box.setInformativeText(
                "Recommendation: Use 'PDF to Word' for non-tabular documents. "
                "If this PDF genuinely contains a borderless table, try 'Manual Area / Separators' "
                "or switch Mode to 'stream'."
            )
            word_btn = msg_box.addButton("Open PDF to Word", QMessageBox.ButtonRole.AcceptRole)
            msg_box.addButton(QMessageBox.StandardButton.Close)
            msg_box.exec()
            if msg_box.clickedButton() == word_btn:
                self.switch_to_word_requested.emit()
        elif warnings:
            QMessageBox.information(
                self,
                "Extraction Notices",
                "\n".join(f"• {w}" for w in warnings),
            )

    def _export_xlsx(self) -> None:
        if not self.extracted_tables:
            return
        default_dir = self.settings.default_output_dir or str(self.selected_files[0].parent)
        default_name = f"{self.selected_files[0].stem}_extracted.xlsx"
        file_path, _ = QFileDialog.getSaveFileName(
            self,
            "Save Excel Workbook",
            str(Path(default_dir) / default_name),
            "Excel Workbook (*.xlsx)",
        )
        if not file_path:
            return

        try:
            out_path = export_tables_to_xlsx(
                self.extracted_tables,
                file_path,
                preserve_leading_zeros=self.preserve_zeros_chk.isChecked(),
                low_confidence_threshold=self.settings.ocr_low_confidence_threshold,
            )
            total_orig = sum(p.stat().st_size for p in self.selected_files if p.is_file())
            self.history.add_record(
                file_name=", ".join(p.name for p in self.selected_files[:3]),
                original_size_bytes=total_orig,
                output_size_bytes=out_path.stat().st_size,
                processing_type="PDF to Excel",
                status="Success",
                output_location=str(out_path),
                details=f"{len(self.extracted_tables)} table(s) exported to XLSX",
            )
            self.history_changed.emit()
            TaskCompleteDialog(
                title="Excel Export Completed",
                summary=f"Saved formatted Excel workbook with {len(self.extracted_tables)} worksheet(s).",
                files=[out_path],
                already_saved=True,
                parent=self,
            ).exec()
        except Exception as exc:
            QMessageBox.critical(self, "Export Error", f"Failed to export Excel file:\n{exc}")

    def _export_csv(self) -> None:
        if not self.extracted_tables:
            return
        default_dir = self.settings.default_output_dir or str(self.selected_files[0].parent)
        folder = QFileDialog.getExistingDirectory(self, "Select Output Folder for CSV File(s)", default_dir)
        if not folder:
            return

        try:
            files = export_tables_to_csv(
                self.extracted_tables,
                folder,
                base_name=self.selected_files[0].stem,
            )
            total_orig = sum(p.stat().st_size for p in self.selected_files if p.is_file())
            total_out = sum(f.stat().st_size for f in files if f.is_file())
            self.history.add_record(
                file_name=", ".join(p.name for p in self.selected_files[:3]),
                original_size_bytes=total_orig,
                output_size_bytes=total_out,
                processing_type="PDF to Excel",
                status="Success",
                output_location=str(folder),
                details=f"{len(files)} CSV file(s) exported",
            )
            self.history_changed.emit()
            TaskCompleteDialog(
                title="CSV Export Completed",
                summary=f"Exported {len(files)} CSV file(s) successfully.",
                files=list(files),
                already_saved=True,
                parent=self,
            ).exec()
        except Exception as exc:
            QMessageBox.critical(self, "Export Error", f"Failed to export CSV:\n{exc}")
