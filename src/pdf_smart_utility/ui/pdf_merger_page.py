"""Merge PDF UI page with live PDF preview and manual download."""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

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
    QVBoxLayout,
    QWidget,
)

from pdf_smart_utility.config import AppSettings, load_settings
from pdf_smart_utility.core.history import HistoryStore
from pdf_smart_utility.core.pdf_merger import MergeReport
from pdf_smart_utility.core.security import clear_app_caches, format_bytes, resolve_safe_output_path, validate_pdf
from pdf_smart_utility.core.workers import MergeWorker
from pdf_smart_utility.ui.widgets import (
    PasswordDialog,
    PdfDropZone,
    PdfPreviewWidget,
    TaskCompleteDialog,
)


class PdfMergerPage(QWidget):
    """Offline PDF Merger with live preview, file reordering, and manual Download to Folder."""

    history_changed = Signal()

    def __init__(self, history: HistoryStore, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.history = history
        self.settings: AppSettings = load_settings()
        self.files: list[Path] = []
        self.passwords: dict[str, str] = {}
        self._worker: MergeWorker | None = None
        self._staging_dir: Path | None = None
        self._last_report: MergeReport | None = None
        self._build_ui()

    def apply_settings(self, settings: AppSettings) -> None:
        self.settings = settings
        if settings.default_output_dir and not self.output_dir_edit.text().strip():
            self.output_dir_edit.setText(settings.default_output_dir)

    def _cleanup_staging(self) -> None:
        if self._staging_dir and self._staging_dir.exists():
            shutil.rmtree(self._staging_dir, ignore_errors=True)
        self._staging_dir = None
        self._last_report = None

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 22, 18)
        root.setSpacing(12)

        title = QLabel("Merge PDF")
        title.setProperty("sectionTitle", True)
        subtitle = QLabel(
            "Combine multiple PDF files in your chosen order, preview the merged result, "
            "and manually download it into your selected folder — 100% offline."
        )
        subtitle.setProperty("sectionSubtitle", True)
        root.addWidget(title)
        root.addWidget(subtitle)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        # LEFT PANEL
        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 10, 0)
        left_layout.setSpacing(10)

        self.drop_zone = PdfDropZone(
            title="Drop Multiple PDF Files to Merge",
            subtitle="Click any file in the list to preview; reorder using Move Up / Move Down",
        )
        self.drop_zone.files_selected.connect(self._add_files)
        left_layout.addWidget(self.drop_zone)

        queue_box = QGroupBox("Merge Order (double-click 'Pages' column to specify a range like 1-3)")
        q_layout = QVBoxLayout(queue_box)

        self.file_table = QTableWidget(0, 4)
        self.file_table.setHorizontalHeaderLabels(["File Name", "Pages", "Size", "Pages to Include"])
        self.file_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.file_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.file_table.verticalHeader().setVisible(False)
        self.file_table.currentCellChanged.connect(self._on_row_selected)
        q_layout.addWidget(self.file_table, 1)

        ctrl_row = QHBoxLayout()
        btn_up = QPushButton("Move Up")
        btn_down = QPushButton("Move Down")
        btn_remove = QPushButton("Remove")
        btn_clear = QPushButton("Clear All")

        btn_up.clicked.connect(lambda: self._move_selected(-1))
        btn_down.clicked.connect(lambda: self._move_selected(1))
        btn_remove.clicked.connect(self._remove_selected)
        btn_clear.clicked.connect(self._clear_all)

        ctrl_row.addWidget(btn_up)
        ctrl_row.addWidget(btn_down)
        ctrl_row.addWidget(btn_remove)
        ctrl_row.addWidget(btn_clear)
        ctrl_row.addStretch()
        q_layout.addLayout(ctrl_row)

        self.bookmarks_chk = QCheckBox("Add bookmark for each merged file")
        self.bookmarks_chk.setChecked(True)
        q_layout.addWidget(self.bookmarks_chk)

        left_layout.addWidget(queue_box, 1)

        out_box = QGroupBox("Merge && Manual Download")
        out_layout = QVBoxLayout(out_box)
        out_layout.setSpacing(8)

        action_row = QHBoxLayout()
        self.merge_btn = QPushButton("Merge PDFs")
        self.merge_btn.setProperty("primary", True)
        self.merge_btn.setMinimumHeight(36)
        self.merge_btn.clicked.connect(self._start_merge)

        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setProperty("danger", True)
        self.cancel_btn.setMinimumHeight(36)
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.clicked.connect(self._cancel_merge)

        self.download_btn = QPushButton("Download Merged PDF...")
        self.download_btn.setProperty("success", True)
        self.download_btn.setMinimumHeight(36)
        self.download_btn.setEnabled(False)
        self.download_btn.clicked.connect(self._download_merged)

        action_row.addWidget(self.merge_btn, 2)
        action_row.addWidget(self.cancel_btn, 1)
        action_row.addWidget(self.download_btn, 2)
        out_layout.addLayout(action_row)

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
        self.status_lbl = QLabel("Ready. Add at least 2 PDF files to merge.")
        self.status_lbl.setWordWrap(True)
        self.status_lbl.setStyleSheet("color: #475569; font-size: 12px;")
        out_layout.addWidget(self.progress_bar)
        out_layout.addWidget(self.status_lbl)
        left_layout.addWidget(out_box)

        # RIGHT PANEL: Live PDF Preview
        self.preview = PdfPreviewWidget()
        self.preview.setMinimumWidth(380)

        left_scroll = QScrollArea()
        left_scroll.setWidgetResizable(True)
        left_scroll.setFrameShape(QFrame.Shape.NoFrame)
        left_scroll.setMinimumWidth(420)
        left_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        left_scroll.setWidget(left)

        splitter.addWidget(left_scroll)
        splitter.addWidget(self.preview)
        splitter.setChildrenCollapsible(False)
        splitter.setStretchFactor(0, 5)
        splitter.setStretchFactor(1, 4)
        splitter.setSizes([470, 500])
        root.addWidget(splitter, 1)

    def _browse_output_dir(self) -> None:
        folder = QFileDialog.getExistingDirectory(
            self, "Select Download Folder for Merged PDF", self.output_dir_edit.text().strip()
        )
        if folder:
            self.output_dir_edit.setText(folder)

    def _on_row_selected(self, row: int, *_args) -> None:
        if 0 <= row < len(self.files):
            p = self.files[row]
            self.preview.load_pdf(p, password=self.passwords.get(str(p)))

    def _add_files(self, paths: list[Path]) -> None:
        for p in paths:
            if not p.is_file():
                continue
            self.files.append(p)
            rep = validate_pdf(p)
            page_txt = str(rep.page_count) if rep.is_valid else ("Encrypted" if rep.needs_password else "Invalid")

            row = self.file_table.rowCount()
            self.file_table.insertRow(row)
            name_item = QTableWidgetItem(p.name)
            name_item.setFlags(name_item.flags() & ~name_item.flags().ItemIsEditable)
            pages_item = QTableWidgetItem(page_txt)
            pages_item.setFlags(pages_item.flags() & ~pages_item.flags().ItemIsEditable)
            size_item = QTableWidgetItem(format_bytes(p.stat().st_size))
            size_item.setFlags(size_item.flags() & ~size_item.flags().ItemIsEditable)
            range_item = QTableWidgetItem("all")

            self.file_table.setItem(row, 0, name_item)
            self.file_table.setItem(row, 1, pages_item)
            self.file_table.setItem(row, 2, size_item)
            self.file_table.setItem(row, 3, range_item)
        if self.files:
            self.preview.load_pdf(self.files[-1])
        self.status_lbl.setText(f"{len(self.files)} PDF file(s) queued for merging.")

    def _move_selected(self, delta: int) -> None:
        row = self.file_table.currentRow()
        new_row = row + delta
        if row < 0 or not (0 <= new_row < len(self.files)):
            return
        self.files[row], self.files[new_row] = self.files[new_row], self.files[row]
        for col in range(4):
            item_a = self.file_table.takeItem(row, col)
            item_b = self.file_table.takeItem(new_row, col)
            self.file_table.setItem(row, col, item_b)
            self.file_table.setItem(new_row, col, item_a)
        self.file_table.selectRow(new_row)

    def _remove_selected(self) -> None:
        row = self.file_table.currentRow()
        if 0 <= row < len(self.files):
            self.files.pop(row)
            self.file_table.removeRow(row)
            if not self.files:
                self.preview.clear_preview()
            self.status_lbl.setText(f"{len(self.files)} PDF file(s) queued.")

    def _clear_all(self) -> None:
        self._cleanup_staging()
        self.files.clear()
        self.passwords.clear()
        self.file_table.setRowCount(0)
        self.progress_bar.setValue(0)
        self.download_btn.setEnabled(False)
        self.preview.clear_preview()
        clear_app_caches()
        self.status_lbl.setText("Merge queue and temporary caches cleared.")

    def _start_merge(self) -> None:
        if len(self.files) < 2:
            QMessageBox.warning(self, "Need More Files", "Please add at least 2 PDF files to merge.")
            return

        self._cleanup_staging()
        self._staging_dir = Path(tempfile.mkdtemp(prefix="pdfsmart_merge_stage_"))
        staged_out = self._staging_dir / "merged_document.pdf"
        self._run_merge(staged_out)

    def _run_merge(self, staged_path: Path) -> None:
        self._pending_staged_output = staged_path
        page_ranges: dict[str, str] = {}
        for row, p in enumerate(self.files):
            item = self.file_table.item(row, 3)
            page_ranges[str(p)] = (item.text().strip() if item else "all") or "all"

        self.merge_btn.setEnabled(False)
        self.cancel_btn.setEnabled(True)
        self.download_btn.setEnabled(False)
        self.progress_bar.setValue(0)
        self.status_lbl.setText("Merging PDFs locally...")

        self._worker = MergeWorker(
            pdf_paths=list(self.files),
            output_path=staged_path,
            page_ranges=page_ranges,
            passwords=self.passwords,
            add_bookmarks=self.bookmarks_chk.isChecked(),
        )
        self._worker.progress.connect(
            lambda c, t, m: (self.progress_bar.setValue(int(c / max(1, t) * 100)), self.status_lbl.setText(m))
        )
        self._worker.finished_report.connect(self._on_finished)
        self._worker.password_required.connect(self._on_password_required)
        self._worker.error_occurred.connect(self._on_error)
        self._worker.start()

    def _cancel_merge(self) -> None:
        if self._worker and self._worker.isRunning():
            self._worker.cancel()

    def _on_password_required(self, file_path: str) -> None:
        self.merge_btn.setEnabled(True)
        self.cancel_btn.setEnabled(False)
        dlg = PasswordDialog(Path(file_path).name, self)
        if dlg.exec():
            self.passwords[file_path] = dlg.password()
            self.preview.load_pdf(Path(file_path), password=self.passwords[file_path])
            self._run_merge(self._pending_staged_output)

    def _on_error(self, message: str) -> None:
        self.merge_btn.setEnabled(True)
        self.cancel_btn.setEnabled(False)
        self.status_lbl.setText(f"Error: {message}")
        QMessageBox.critical(self, "Merge Error", message)

    def _on_finished(self, report: MergeReport) -> None:
        self.merge_btn.setEnabled(True)
        self.cancel_btn.setEnabled(False)
        self.progress_bar.setValue(100)
        self._last_report = report

        if report.success and report.output_file and report.output_file.is_file():
            self.preview.load_pdf(report.output_file)
            self.download_btn.setEnabled(True)
            self.status_lbl.setText(
                f"Merged {len(report.source_files)} PDFs ({report.total_pages} pages, "
                f"{format_bytes(report.output_size_bytes)}) in {report.processing_seconds:.2f}s. "
                "Preview ready."
            )

            def _record_saved(saved_paths: list[Path]) -> None:
                if not saved_paths:
                    return
                dest = saved_paths[0]
                self.history.add_record(
                    file_name=f"{len(report.source_files)} files → {dest.name}",
                    original_size_bytes=report.total_input_bytes,
                    output_size_bytes=dest.stat().st_size if dest.is_file() else report.output_size_bytes,
                    processing_type="PDF Merge",
                    status="Success",
                    output_location=str(dest),
                    details=f"{report.total_pages} total pages",
                )
                self.history_changed.emit()

            TaskCompleteDialog(
                title="PDF Merge Completed",
                summary=(
                    f"Merged {len(report.source_files)} PDFs into 1 file "
                    f"({report.total_pages} pages, {format_bytes(report.output_size_bytes)})."
                ),
                files=[report.output_file],
                already_saved=False,
                on_saved=_record_saved,
                parent=self,
            ).exec()
        else:
            self.status_lbl.setText(report.error_message or "Merge did not complete.")

    def _download_merged(self) -> None:
        if not self._last_report or not self._last_report.output_file or not self._last_report.output_file.is_file():
            return

        target_dir_text = self.output_dir_edit.text().strip()
        if not target_dir_text:
            target_dir_text = QFileDialog.getExistingDirectory(
                self,
                "Select Folder to Download Merged PDF",
                str(self.files[0].parent) if self.files else "",
            )
            if not target_dir_text:
                return
            self.output_dir_edit.setText(target_dir_text)

        target_dir = Path(target_dir_text)
        target_dir.mkdir(parents=True, exist_ok=True)
        dest = resolve_safe_output_path(target_dir, "merged_document", ".pdf")
        shutil.copy2(self._last_report.output_file, dest)

        self.history.add_record(
            file_name=f"{len(self._last_report.source_files)} files → {dest.name}",
            original_size_bytes=self._last_report.total_input_bytes,
            output_size_bytes=dest.stat().st_size,
            processing_type="PDF Merge",
            status="Success",
            output_location=str(dest),
            details=f"{self._last_report.total_pages} total pages",
        )
        self.history_changed.emit()
        self.status_lbl.setText(f"Downloaded merged PDF to: {dest}")
        QMessageBox.information(
            self,
            "Download Complete",
            f"Saved merged PDF ({self._last_report.total_pages} pages) to:\n{dest}",
        )

    def closeEvent(self, event) -> None:
        self._cleanup_staging()
        super().closeEvent(event)
