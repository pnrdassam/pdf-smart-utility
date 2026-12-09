"""Module 2 – PDF Compressor UI page with live PDF preview and manual download."""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QDoubleSpinBox,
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
    QRadioButton,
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
from pdf_smart_utility.core.models import CompressionLevel, CompressionReport
from pdf_smart_utility.core.pdf_compressor import COMPRESSION_PROFILES, estimate_compressed_size
from pdf_smart_utility.core.security import clear_app_caches, format_bytes, resolve_safe_output_path
from pdf_smart_utility.core.workers import CompressionWorker
from pdf_smart_utility.ui.widgets import (
    PasswordDialog,
    PdfDropZone,
    PdfPreviewWidget,
    TaskCompleteDialog,
)


class CompressorPage(QWidget):
    """Dedicated offline PDF compressor with live preview and manual Download to Selected Folder."""

    history_changed = Signal()

    def __init__(self, history: HistoryStore, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.history = history
        self.settings: AppSettings = load_settings()
        self.selected_files: list[Path] = []
        self.passwords: dict[str, str] = {}
        self._worker: CompressionWorker | None = None
        self._staging_dir: Path | None = None
        self._completed_reports: list[CompressionReport] = []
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

        title = QLabel("PDF Compressor")
        title.setProperty("sectionTitle", True)
        subtitle = QLabel(
            "Compress one or multiple PDFs offline, review space saved, and manually download "
            "into your selected folder. Original files are never overwritten."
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
            title="Drop PDF File(s) to Compress",
            subtitle="Supports batch compression and scanned PDFs — click any queued file to preview",
        )
        self.drop_zone.files_selected.connect(self._add_files)
        left_layout.addWidget(self.drop_zone)

        level_box = QGroupBox("Compression Level")
        level_layout = QVBoxLayout(level_box)
        level_layout.setSpacing(4)
        self.level_group = QButtonGroup(self)
        self.radio_map: dict[CompressionLevel, QRadioButton] = {}

        for level in (
            CompressionLevel.LOW,
            CompressionLevel.MEDIUM,
            CompressionLevel.HIGH,
            CompressionLevel.MAXIMUM,
            CompressionLevel.TARGET_SIZE,
        ):
            prof = COMPRESSION_PROFILES[level]
            rb = QRadioButton(f"{prof.label} – {prof.description}")
            if level.value == self.settings.default_compression_level:
                rb.setChecked(True)
            rb.toggled.connect(self._on_level_changed)
            self.level_group.addButton(rb)
            self.radio_map[level] = rb
            level_layout.addWidget(rb)

        target_row = QHBoxLayout()
        target_row.setContentsMargins(24, 2, 0, 2)
        self.target_size_lbl = QLabel("Required Maximum Size:")
        self.target_size_spin = QDoubleSpinBox()
        self.target_size_spin.setRange(10.0, 250000.0)
        self.target_size_spin.setDecimals(1)
        self.target_size_spin.setSingleStep(50.0)
        self.target_size_spin.setValue(500.0)
        self.target_size_spin.valueChanged.connect(self._refresh_estimates)

        self.target_unit_combo = QComboBox()
        self.target_unit_combo.addItems(["KB", "MB"])
        self.target_unit_combo.setFixedWidth(72)
        self.target_unit_combo.currentTextChanged.connect(self._on_target_unit_changed)

        target_row.addWidget(self.target_size_lbl)
        target_row.addWidget(self.target_size_spin)
        target_row.addWidget(self.target_unit_combo)
        target_row.addStretch()
        level_layout.addLayout(target_row)

        is_target_default = self.settings.default_compression_level == CompressionLevel.TARGET_SIZE.value
        self.target_size_lbl.setEnabled(is_target_default)
        self.target_size_spin.setEnabled(is_target_default)
        self.target_unit_combo.setEnabled(is_target_default)

        self.max_warning_lbl = QLabel(
            "Warning: Maximum Compression aggressively downsamples images and may reduce visual quality."
        )
        self.max_warning_lbl.setWordWrap(True)
        self.max_warning_lbl.setStyleSheet(
            "color: #B91C1C; background-color: #FEF2F2; border: 1px solid #FECACA; "
            "border-radius: 6px; padding: 6px; font-weight: 600;"
        )
        self.max_warning_lbl.setVisible(
            self.settings.default_compression_level == CompressionLevel.MAXIMUM.value
        )
        level_layout.addWidget(self.max_warning_lbl)
        left_layout.addWidget(level_box)

        out_box = QGroupBox("Compress && Manual Download")
        out_layout = QVBoxLayout(out_box)
        out_layout.setSpacing(8)

        btn_row = QHBoxLayout()
        self.compress_btn = QPushButton("Compress PDF(s)")
        self.compress_btn.setProperty("primary", True)
        self.compress_btn.setMinimumHeight(36)
        self.compress_btn.clicked.connect(self._start_compression)

        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setProperty("danger", True)
        self.cancel_btn.setMinimumHeight(36)
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.clicked.connect(self._cancel_compression)

        self.download_btn = QPushButton("Download to Folder...")
        self.download_btn.setProperty("success", True)
        self.download_btn.setMinimumHeight(36)
        self.download_btn.setEnabled(False)
        self.download_btn.clicked.connect(self._download_files)

        clear_btn = QPushButton("Clear")
        clear_btn.setMinimumHeight(36)
        clear_btn.clicked.connect(self._clear_files)

        btn_row.addWidget(self.compress_btn, 2)
        btn_row.addWidget(self.cancel_btn, 1)
        btn_row.addWidget(self.download_btn, 2)
        btn_row.addWidget(clear_btn, 1)
        out_layout.addLayout(btn_row)

        dir_row = QHBoxLayout()
        self.output_dir_edit = QLineEdit(self.settings.default_output_dir)
        self.output_dir_edit.setPlaceholderText("Select download folder (or choose when clicking Download)")
        browse_out_btn = QPushButton("Select Folder...")
        browse_out_btn.clicked.connect(self._browse_output_dir)
        dir_row.addWidget(self.output_dir_edit, 1)
        dir_row.addWidget(browse_out_btn)
        out_layout.addLayout(dir_row)

        self.progress_bar = QProgressBar()
        self.progress_bar.setValue(0)
        self.status_lbl = QLabel("Ready. Add PDF files to preview and see estimated output sizes.")
        self.status_lbl.setWordWrap(True)
        self.status_lbl.setStyleSheet("color: #475569; font-size: 12px;")
        out_layout.addWidget(self.progress_bar)
        out_layout.addWidget(self.status_lbl)
        left_layout.addWidget(out_box)
        left_layout.addStretch()

        # RIGHT PANEL: Tabbed Live PDF Preview + Compression Results Table
        self.right_tabs = QTabWidget()
        self.right_tabs.setMinimumWidth(380)
        self.preview = PdfPreviewWidget()
        self.right_tabs.addTab(self.preview, "PDF Preview")

        self.report_table = QTableWidget(0, 7)
        self.report_table.setHorizontalHeaderLabels(
            ["File Name", "Original", "Est. / Output", "Saved", "Reduction", "Verified", "Download Status"]
        )
        self.report_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.report_table.horizontalHeader().setSectionResizeMode(6, QHeaderView.ResizeMode.Stretch)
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

    def _current_level(self) -> CompressionLevel:
        for level, rb in self.radio_map.items():
            if rb.isChecked():
                return level
        return CompressionLevel.MEDIUM

    def _current_target_size_bytes(self) -> int | None:
        if self._current_level() != CompressionLevel.TARGET_SIZE:
            return None
        val = self.target_size_spin.value()
        unit = self.target_unit_combo.currentText()
        if unit == "MB":
            return max(1024, int(val * 1024 * 1024))
        return max(1024, int(val * 1024))

    def _on_target_unit_changed(self, unit: str) -> None:
        self.target_size_spin.blockSignals(True)
        if unit == "MB":
            self.target_size_spin.setRange(0.1, 250.0)
            self.target_size_spin.setDecimals(2)
            self.target_size_spin.setSingleStep(0.5)
            self.target_size_spin.setValue(1.0)
        else:
            self.target_size_spin.setRange(10.0, 250000.0)
            self.target_size_spin.setDecimals(1)
            self.target_size_spin.setSingleStep(50.0)
            self.target_size_spin.setValue(500.0)
        self.target_size_spin.blockSignals(False)
        self._refresh_estimates()

    def _on_level_changed(self) -> None:
        level = self._current_level()
        self.max_warning_lbl.setVisible(level == CompressionLevel.MAXIMUM)
        is_target = level == CompressionLevel.TARGET_SIZE
        self.target_size_lbl.setEnabled(is_target)
        self.target_size_spin.setEnabled(is_target)
        self.target_unit_combo.setEnabled(is_target)
        self._refresh_estimates()

    def _browse_output_dir(self) -> None:
        folder = QFileDialog.getExistingDirectory(
            self, "Select Download Folder for Compressed PDFs", self.output_dir_edit.text().strip()
        )
        if folder:
            self.output_dir_edit.setText(folder)

    def _add_files(self, paths: list[Path]) -> None:
        existing = {str(p.resolve()) for p in self.selected_files}
        for p in paths:
            rp = str(p.resolve())
            if rp not in existing and p.is_file():
                self.selected_files.append(p)
                existing.add(rp)
        self._refresh_estimates()
        if self.selected_files:
            self.preview.load_pdf(self.selected_files[-1])

    def _refresh_estimates(self) -> None:
        level = self._current_level()
        target_bytes = self._current_target_size_bytes()
        self.report_table.setRowCount(len(self.selected_files))
        for idx, p in enumerate(self.selected_files):
            orig = p.stat().st_size if p.is_file() else 0
            est = estimate_compressed_size(p, level, target_size_bytes=target_bytes)
            est_text = (
                f"≤ {format_bytes(target_bytes)}"
                if level == CompressionLevel.TARGET_SIZE and target_bytes
                else f"~{format_bytes(est)}"
            )
            self.report_table.setItem(idx, 0, QTableWidgetItem(p.name))
            self.report_table.setItem(idx, 1, QTableWidgetItem(format_bytes(orig)))
            self.report_table.setItem(idx, 2, QTableWidgetItem(est_text))
            self.report_table.setItem(idx, 3, QTableWidgetItem("Pending"))
            self.report_table.setItem(idx, 4, QTableWidgetItem("-"))
            self.report_table.setItem(idx, 5, QTableWidgetItem("-"))
            self.report_table.setItem(idx, 6, QTableWidgetItem("Pending"))
        if level == CompressionLevel.TARGET_SIZE and target_bytes:
            self.status_lbl.setText(
                f"{len(self.selected_files)} PDF file(s) queued for Custom Target Size "
                f"(≤ {format_bytes(target_bytes)})."
            )
        else:
            self.status_lbl.setText(
                f"{len(self.selected_files)} PDF file(s) queued for {COMPRESSION_PROFILES[level].label}."
            )

    def _clear_files(self) -> None:
        self._cleanup_staging()
        self.selected_files.clear()
        self.passwords.clear()
        self.report_table.setRowCount(0)
        self.progress_bar.setValue(0)
        self.download_btn.setEnabled(False)
        self.preview.clear_preview()
        clear_app_caches()
        self.status_lbl.setText("Compression queue and temporary caches cleared.")

    def _start_compression(self) -> None:
        if not self.selected_files:
            QMessageBox.warning(self, "No Files", "Please add at least one PDF file to compress.")
            return

        level = self._current_level()
        if level == CompressionLevel.MAXIMUM:
            resp = QMessageBox.question(
                self,
                "Confirm Maximum Compression",
                "Maximum Compression prioritizes minimum file size and may noticeably reduce image quality.\n\n"
                "Original PDFs will NOT be overwritten. Proceed?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if resp != QMessageBox.StandardButton.Yes:
                return

        self._cleanup_staging()
        self._staging_dir = Path(tempfile.mkdtemp(prefix="pdfsmart_cmp_stage_"))

        self.compress_btn.setEnabled(False)
        self.cancel_btn.setEnabled(True)
        self.download_btn.setEnabled(False)
        self.progress_bar.setValue(0)
        self.status_lbl.setText("Compressing PDF(s) locally...")

        target_bytes = self._current_target_size_bytes()
        self._worker = CompressionWorker(
            self.selected_files,
            output_dir=self._staging_dir,
            level=level,
            passwords=self.passwords,
            target_size_bytes=target_bytes,
        )
        self._worker.progress.connect(self._on_progress)
        self._worker.file_completed.connect(self._on_file_completed)
        self._worker.all_finished.connect(self._on_all_finished)
        self._worker.password_required.connect(self._on_password_required)
        self._worker.start()

    def _cancel_compression(self) -> None:
        if self._worker and self._worker.isRunning():
            self._worker.cancel()
            self.status_lbl.setText("Cancelling compression...")

    def _on_progress(self, current: int, total: int, message: str) -> None:
        self.progress_bar.setValue(int((current / max(1, total)) * 100))
        self.status_lbl.setText(message)

    def _on_password_required(self, file_path: str) -> None:
        self.compress_btn.setEnabled(True)
        self.cancel_btn.setEnabled(False)
        dlg = PasswordDialog(Path(file_path).name, self)
        if dlg.exec():
            self.passwords[file_path] = dlg.password()
            self.preview.load_pdf(Path(file_path), password=self.passwords[file_path])
            self._start_compression()
        else:
            self.status_lbl.setText("Compression cancelled: password not provided.")

    def _on_file_completed(self, report: CompressionReport) -> None:
        self._completed_reports.append(report)
        row_idx = -1
        for i, p in enumerate(self.selected_files):
            if p == report.source_file:
                row_idx = i
                break
        if row_idx < 0:
            return

        if report.success:
            self.report_table.setItem(row_idx, 1, QTableWidgetItem(format_bytes(report.original_size_bytes)))
            self.report_table.setItem(row_idx, 2, QTableWidgetItem(format_bytes(report.compressed_size_bytes)))
            self.report_table.setItem(row_idx, 3, QTableWidgetItem(format_bytes(report.space_saved_bytes)))
            self.report_table.setItem(row_idx, 4, QTableWidgetItem(f"{report.reduction_percent:.1f}% ({report.processing_seconds:.1f}s)"))
            self.report_table.setItem(
                row_idx, 5, QTableWidgetItem("OK" if report.verified_openable else "Failed")
            )
            if report.target_size_bytes is not None:
                if report.target_achieved:
                    dl_status = f"Ready (≤ {format_bytes(report.target_size_bytes)} met) – click 'Download...'"
                else:
                    dl_status = (
                        f"Ready (Smallest possible; above {format_bytes(report.target_size_bytes)}) – click 'Download...'"
                    )
            else:
                dl_status = "Ready – click 'Download to Folder...'"
            self.report_table.setItem(row_idx, 6, QTableWidgetItem(dl_status))
        else:
            self.report_table.setItem(row_idx, 2, QTableWidgetItem("Failed"))
            self.report_table.setItem(row_idx, 6, QTableWidgetItem(report.error_message))
            self.history.add_record(
                file_name=report.source_file.name,
                original_size_bytes=report.original_size_bytes,
                output_size_bytes=0,
                processing_type="PDF Compress",
                status="Failed",
                details=report.error_message,
            )
            self.history_changed.emit()

    def _on_all_finished(self, reports: list[CompressionReport]) -> None:
        self.compress_btn.setEnabled(True)
        self.cancel_btn.setEnabled(False)
        self.progress_bar.setValue(100)

        succeeded = [r for r in reports if r.success and r.output_file and r.output_file.is_file()]
        self.download_btn.setEnabled(len(succeeded) > 0)

        total_orig = sum(r.original_size_bytes for r in succeeded)
        total_comp = sum(r.compressed_size_bytes for r in succeeded)
        total_saved = max(0, total_orig - total_comp)
        pct = (total_saved / total_orig * 100.0) if total_orig > 0 else 0.0

        self.status_lbl.setText(
            f"Compressed {len(succeeded)}/{len(reports)} file(s): "
            f"{format_bytes(total_orig)} → {format_bytes(total_comp)} "
            f"(Saved {format_bytes(total_saved)}, {pct:.2f}%). Ready to download."
        )
        if succeeded:
            out_files = [r.output_file for r in succeeded if r.output_file is not None]

            def _record_saved(saved_paths: list[Path]) -> None:
                for rep, dest in zip(succeeded, saved_paths):
                    for row_idx, p in enumerate(self.selected_files):
                        if p == rep.source_file:
                            self.report_table.setItem(row_idx, 6, QTableWidgetItem(str(dest)))
                            break
                    detail_str = (
                        f"Target ≤ {format_bytes(rep.target_size_bytes)} "
                        f"({'Met' if rep.target_achieved else 'Best effort'}, {rep.reduction_percent:.1f}% saved)"
                        if rep.target_size_bytes is not None
                        else f"{rep.level.value.title()} ({rep.reduction_percent:.1f}% saved)"
                    )
                    self.history.add_record(
                        file_name=rep.source_file.name,
                        original_size_bytes=rep.original_size_bytes,
                        output_size_bytes=dest.stat().st_size if dest.is_file() else rep.compressed_size_bytes,
                        processing_type="PDF Compress",
                        status="Success",
                        output_location=str(dest),
                        details=detail_str,
                    )
                self.history_changed.emit()

            TaskCompleteDialog(
                title="PDF Compression Completed",
                summary=(
                    f"Compressed {len(succeeded)}/{len(reports)} file(s): "
                    f"{format_bytes(total_orig)} → {format_bytes(total_comp)} "
                    f"(Saved {format_bytes(total_saved)}, {pct:.1f}%)."
                ),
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
                "Select Folder to Download Compressed PDF(s)",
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
            dest = resolve_safe_output_path(
                target_dir,
                rep.output_file.stem,
                ".pdf",
                avoid_overwrite_of=rep.source_file,
            )
            shutil.copy2(rep.output_file, dest)
            saved_count += 1

            for row_idx, p in enumerate(self.selected_files):
                if p == rep.source_file:
                    self.report_table.setItem(row_idx, 6, QTableWidgetItem(str(dest)))
                    break

            if rep.target_size_bytes is not None:
                detail_str = (
                    f"Target ≤ {format_bytes(rep.target_size_bytes)} "
                    f"({'Met' if rep.target_achieved else 'Best effort'}, {rep.reduction_percent:.1f}% saved)"
                )
            else:
                detail_str = f"{rep.level.value.title()} ({rep.reduction_percent:.1f}% saved)"
            self.history.add_record(
                file_name=rep.source_file.name,
                original_size_bytes=rep.original_size_bytes,
                output_size_bytes=dest.stat().st_size,
                processing_type="PDF Compress",
                status="Success",
                output_location=str(dest),
                details=detail_str,
            )

        self.history_changed.emit()
        self.status_lbl.setText(f"Downloaded {saved_count} compressed PDF(s) to: {target_dir}")
        QMessageBox.information(
            self,
            "Download Complete",
            f"Saved {saved_count} compressed PDF file(s) to:\n{target_dir}",
        )

    def closeEvent(self, event) -> None:
        self._cleanup_staging()
        super().closeEvent(event)
