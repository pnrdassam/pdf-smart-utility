"""PDF to Word (.docx) Converter UI page with live PDF preview and manual download."""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

import fitz
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from pdf_smart_utility.config import AppSettings, load_settings
from pdf_smart_utility.core.history import HistoryStore
from pdf_smart_utility.core.pdf_to_word import WordConversionReport
from pdf_smart_utility.core.security import clear_app_caches, format_bytes, resolve_safe_output_path
from pdf_smart_utility.core.workers import PdfToWordWorker
from pdf_smart_utility.ui.widgets import (
    PasswordDialog,
    PdfDropZone,
    PdfPreviewWidget,
    TaskCompleteDialog,
)


class PdfToWordPage(QWidget):
    """Offline PDF to Word (.docx) converter with live preview and manual Download to Folder."""

    history_changed = Signal()

    def __init__(self, history: HistoryStore, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.history = history
        self.settings: AppSettings = load_settings()
        self.selected_files: list[Path] = []
        self.passwords: dict[str, str] = {}
        self._worker: PdfToWordWorker | None = None
        self._staging_dir: Path | None = None
        self._completed_reports: list[WordConversionReport] = []
        self._build_ui()

    def apply_settings(self, settings: AppSettings) -> None:
        self.settings = settings
        if settings.default_output_dir and not self.output_dir_edit.text().strip():
            self.output_dir_edit.setText(settings.default_output_dir)

    def _cleanup_staging(self) -> None:
        if self._staging_dir and self._staging_dir.exists():
            shutil.rmtree(self._staging_dir, ignore_errors=True)
        self._staging_dir = None
        self._completed_reports = []

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 22, 18)
        root.setSpacing(12)

        title = QLabel("PDF to Word (.docx)")
        title.setProperty("sectionTitle", True)
        subtitle = QLabel(
            "Convert digital or scanned PDFs into editable Word (.docx) documents offline, "
            "then manually download them into your selected folder."
        )
        subtitle.setProperty("sectionSubtitle", True)
        subtitle.setWordWrap(True)
        root.addWidget(title)
        root.addWidget(subtitle)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        # LEFT PANEL
        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 10, 0)
        left_layout.setSpacing(10)

        self.drop_zone = PdfDropZone(
            title="Drop PDF File(s) to Convert to Word (.docx)",
            subtitle="Supports batch conversion, tables, images, and offline OCR — click any row to preview",
        )
        self.drop_zone.files_selected.connect(self._add_files)
        left_layout.addWidget(self.drop_zone)

        opts_box = QGroupBox("Conversion Options")
        opts_layout = QVBoxLayout(opts_box)
        opts_layout.setSpacing(6)

        p_row = QHBoxLayout()
        p_row.addWidget(QLabel("Pages:"))
        self.pages_edit = QLineEdit("all")
        self.pages_edit.setPlaceholderText("Auto-detected (e.g. 1-5 or 1,3)")
        p_row.addWidget(self.pages_edit, 1)
        self.page_count_lbl = QLabel("")
        self.page_count_lbl.setStyleSheet("color: #1E3A8A; font-size: 11.5px; font-weight: 600;")
        p_row.addWidget(self.page_count_lbl)
        opts_layout.addLayout(p_row)

        self.include_images_chk = QCheckBox("Preserve embedded images in Word document")
        self.include_images_chk.setChecked(True)
        self.auto_ocr_chk = QCheckBox("Automatically run offline Tesseract OCR on scanned pages")
        self.auto_ocr_chk.setChecked(True)
        opts_layout.addWidget(self.include_images_chk)
        opts_layout.addWidget(self.auto_ocr_chk)
        left_layout.addWidget(opts_box)

        out_box = QGroupBox("Convert && Manual Download")
        out_layout = QVBoxLayout(out_box)
        out_layout.setSpacing(8)

        btn_row = QHBoxLayout()
        self.convert_btn = QPushButton("Convert to Word")
        self.convert_btn.setProperty("primary", True)
        self.convert_btn.setMinimumHeight(36)
        self.convert_btn.clicked.connect(self._start_conversion)

        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setProperty("danger", True)
        self.cancel_btn.setMinimumHeight(36)
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.clicked.connect(self._cancel_conversion)

        self.download_btn = QPushButton("Download to Folder...")
        self.download_btn.setProperty("success", True)
        self.download_btn.setMinimumHeight(36)
        self.download_btn.setEnabled(False)
        self.download_btn.clicked.connect(self._download_files)

        clear_btn = QPushButton("Clear")
        clear_btn.setMinimumHeight(36)
        clear_btn.clicked.connect(self._clear_files)

        btn_row.addWidget(self.convert_btn, 2)
        btn_row.addWidget(self.cancel_btn, 1)
        btn_row.addWidget(self.download_btn, 2)
        btn_row.addWidget(clear_btn, 1)
        out_layout.addLayout(btn_row)

        dir_row = QHBoxLayout()
        self.output_dir_edit = QLineEdit(self.settings.default_output_dir)
        self.output_dir_edit.setPlaceholderText("Select download folder (or choose when clicking Download)")
        browse_btn = QPushButton("Select Folder...")
        browse_btn.clicked.connect(self._browse_output_dir)
        dir_row.addWidget(self.output_dir_edit, 1)
        dir_row.addWidget(browse_btn)
        out_layout.addLayout(dir_row)

        self.progress_bar = QProgressBar()
        self.progress_bar.setValue(0)
        self.status_lbl = QLabel("Ready. Add one or more PDF files to preview and convert to Word.")
        self.status_lbl.setWordWrap(True)
        self.status_lbl.setStyleSheet("color: #475569; font-size: 12px;")
        out_layout.addWidget(self.progress_bar)
        out_layout.addWidget(self.status_lbl)
        left_layout.addWidget(out_box)
        left_layout.addStretch()

        # RIGHT PANEL: Tabbed Live PDF Preview + Conversion Results Table
        self.right_tabs = QTabWidget()
        self.right_tabs.setMinimumWidth(380)
        self.preview = PdfPreviewWidget()
        self.right_tabs.addTab(self.preview, "PDF Preview")

        self.report_table = QTableWidget(0, 6)
        self.report_table.setHorizontalHeaderLabels(
            ["File Name", "Size", "Pages", "Tables", "OCR", "Download Status"]
        )
        self.report_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.report_table.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        self.report_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.report_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.report_table.verticalHeader().setVisible(False)
        self.report_table.currentCellChanged.connect(self._on_row_selected)
        self.right_tabs.addTab(self.report_table, "Files && Results")

        left_scroll = QScrollArea()
        left_scroll.setWidgetResizable(True)
        left_scroll.setFrameShape(QFrame.Shape.NoFrame)
        left_scroll.setMinimumWidth(420)
        left_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        left_scroll.setWidget(left)

        splitter.addWidget(left_scroll)
        splitter.addWidget(self.right_tabs)
        splitter.setChildrenCollapsible(False)
        splitter.setStretchFactor(0, 5)
        splitter.setStretchFactor(1, 5)
        splitter.setSizes([460, 540])
        root.addWidget(splitter, 1)

    def _on_row_selected(self, row: int, *_args) -> None:
        if 0 <= row < len(self.selected_files):
            p = self.selected_files[row]
            self.preview.load_pdf(p, password=self.passwords.get(str(p)))

    def _browse_output_dir(self) -> None:
        folder = QFileDialog.getExistingDirectory(
            self, "Select Download Folder for Word Files", self.output_dir_edit.text().strip()
        )
        if folder:
            self.output_dir_edit.setText(folder)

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
                row = self.report_table.rowCount()
                self.report_table.insertRow(row)
                self.report_table.setItem(row, 0, QTableWidgetItem(p.name))
                self.report_table.setItem(row, 1, QTableWidgetItem(format_bytes(p.stat().st_size)))
                self.report_table.setItem(row, 2, QTableWidgetItem(str(pg) if pg > 0 else "Locked"))
                self.report_table.setItem(row, 3, QTableWidgetItem("-"))
                self.report_table.setItem(row, 4, QTableWidgetItem("-"))
                self.report_table.setItem(row, 5, QTableWidgetItem("Pending"))
        if self.selected_files:
            self.preview.load_pdf(self.selected_files[-1])
            self._update_auto_page_range(self.selected_files[-1])
        self.status_lbl.setText(f"{len(self.selected_files)} PDF file(s) queued for Word conversion.")

    def _clear_files(self) -> None:
        self._cleanup_staging()
        self.selected_files.clear()
        self.passwords.clear()
        self.report_table.setRowCount(0)
        self.progress_bar.setValue(0)
        self.download_btn.setEnabled(False)
        self.preview.clear_preview()
        self._update_auto_page_range()
        clear_app_caches()
        self.status_lbl.setText("Queue and temporary caches cleared.")

    def _start_conversion(self) -> None:
        if not self.selected_files:
            QMessageBox.warning(self, "No Files", "Please add at least one PDF file.")
            return

        self._cleanup_staging()
        self._staging_dir = Path(tempfile.mkdtemp(prefix="pdfsmart_word_stage_"))

        self.convert_btn.setEnabled(False)
        self.cancel_btn.setEnabled(True)
        self.download_btn.setEnabled(False)
        self.progress_bar.setValue(0)
        self.status_lbl.setText("Converting PDF(s) to Word locally...")

        self._worker = PdfToWordWorker(
            pdf_paths=list(self.selected_files),
            output_dir=self._staging_dir,
            page_selection=self.pages_edit.text().strip() or "all",
            include_images=self.include_images_chk.isChecked(),
            auto_ocr_scans=self.auto_ocr_chk.isChecked(),
            ocr_dpi=self.settings.ocr_dpi,
            passwords=self.passwords,
        )
        self._worker.progress.connect(
            lambda c, t, m: (self.progress_bar.setValue(int(c / max(1, t) * 100)), self.status_lbl.setText(m))
        )
        self._worker.file_completed.connect(self._on_file_completed)
        self._worker.all_finished.connect(self._on_all_finished)
        self._worker.password_required.connect(self._on_password_required)
        self._worker.start()

    def _cancel_conversion(self) -> None:
        if self._worker and self._worker.isRunning():
            self._worker.cancel()

    def _on_password_required(self, file_path: str) -> None:
        self.convert_btn.setEnabled(True)
        self.cancel_btn.setEnabled(False)
        dlg = PasswordDialog(Path(file_path).name, self)
        if dlg.exec():
            self.passwords[file_path] = dlg.password()
            self.preview.load_pdf(Path(file_path), password=self.passwords[file_path])
            self._start_conversion()

    def _on_file_completed(self, report: WordConversionReport) -> None:
        self._completed_reports.append(report)
        row_idx = -1
        for i, p in enumerate(self.selected_files):
            if p == report.source_file:
                row_idx = i
                break
        if row_idx < 0:
            return

        if report.success and report.output_file:
            self.report_table.setItem(row_idx, 2, QTableWidgetItem(str(report.pages_converted)))
            self.report_table.setItem(row_idx, 3, QTableWidgetItem(str(report.tables_converted)))
            self.report_table.setItem(row_idx, 4, QTableWidgetItem(str(report.ocr_pages_count)))
            self.report_table.setItem(row_idx, 5, QTableWidgetItem("Ready – click 'Download to Folder...'"))
        else:
            orig_sz = report.source_file.stat().st_size if report.source_file.is_file() else 0
            self.report_table.setItem(row_idx, 2, QTableWidgetItem("Failed"))
            self.report_table.setItem(row_idx, 5, QTableWidgetItem(report.error_message))
            self.history.add_record(
                file_name=report.source_file.name,
                original_size_bytes=orig_sz,
                output_size_bytes=0,
                processing_type="PDF to Word",
                status="Failed",
                details=report.error_message,
            )
            self.history_changed.emit()

    def _on_all_finished(self, reports: list[WordConversionReport]) -> None:
        self.convert_btn.setEnabled(True)
        self.cancel_btn.setEnabled(False)
        self.progress_bar.setValue(100)
        succeeded = [r for r in reports if r.success and r.output_file and r.output_file.is_file()]
        self.download_btn.setEnabled(len(succeeded) > 0)
        self.status_lbl.setText(
            f"Converted {len(succeeded)}/{len(reports)} file(s). Ready to download."
        )
        if succeeded:
            out_files = [r.output_file for r in succeeded if r.output_file is not None]

            def _record_saved(saved_paths: list[Path]) -> None:
                for rep, dest in zip(succeeded, saved_paths):
                    for row_idx, p in enumerate(self.selected_files):
                        if p == rep.source_file:
                            self.report_table.setItem(row_idx, 5, QTableWidgetItem(str(dest)))
                            break
                    orig_sz = rep.source_file.stat().st_size if rep.source_file.is_file() else 0
                    self.history.add_record(
                        file_name=rep.source_file.name,
                        original_size_bytes=orig_sz,
                        output_size_bytes=dest.stat().st_size if dest.is_file() else 0,
                        processing_type="PDF to Word",
                        status="Success",
                        output_location=str(dest),
                        details=f"{rep.pages_converted} pages, {rep.tables_converted} tables",
                    )
                self.history_changed.emit()

            TaskCompleteDialog(
                title="PDF to Word Completed",
                summary=f"Converted {len(succeeded)}/{len(reports)} PDF file(s) to editable Word (.docx).",
                files=out_files,
                already_saved=False,
                on_saved=_record_saved,
                parent=self,
            ).exec()

    def _download_files(self) -> None:
        succeeded = [
            r for r in self._completed_reports if r.success and r.output_file and r.output_file.is_file()
        ]
        if not succeeded:
            return

        target_dir_text = self.output_dir_edit.text().strip()
        if not target_dir_text:
            target_dir_text = QFileDialog.getExistingDirectory(
                self,
                "Select Folder to Download Word (.docx) File(s)",
                str(self.selected_files[0].parent) if self.selected_files else "",
            )
            if not target_dir_text:
                return
            self.output_dir_edit.setText(target_dir_text)

        target_dir = Path(target_dir_text)
        target_dir.mkdir(parents=True, exist_ok=True)
        saved_count = 0

        for rep in succeeded:
            assert rep.output_file is not None
            dest = resolve_safe_output_path(target_dir, rep.source_file.stem, ".docx")
            shutil.copy2(rep.output_file, dest)
            saved_count += 1

            for row_idx, p in enumerate(self.selected_files):
                if p == rep.source_file:
                    self.report_table.setItem(row_idx, 5, QTableWidgetItem(str(dest)))
                    break

            orig_sz = rep.source_file.stat().st_size if rep.source_file.is_file() else 0
            self.history.add_record(
                file_name=rep.source_file.name,
                original_size_bytes=orig_sz,
                output_size_bytes=dest.stat().st_size,
                processing_type="PDF to Word",
                status="Success",
                output_location=str(dest),
                details=f"{rep.pages_converted} pages, {rep.tables_converted} tables",
            )

        self.history_changed.emit()
        self.status_lbl.setText(f"Downloaded {saved_count} Word (.docx) file(s) to: {target_dir}")
        QMessageBox.information(
            self,
            "Download Complete",
            f"Saved {saved_count} Word (.docx) file(s) to:\n{target_dir}",
        )

    def closeEvent(self, event) -> None:
        self._cleanup_staging()
        super().closeEvent(event)
