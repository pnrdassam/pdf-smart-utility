"""Images <-> PDF Converter UI page (JPG/PNG to PDF & PDF to PNG/JPG)."""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import (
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
from pdf_smart_utility.core.history import HistoryStore
from pdf_smart_utility.core.image_pdf import (
    SUPPORTED_IMAGE_SUFFIXES,
    ImagePdfReport,
    images_to_pdf,
    pdf_to_images,
)
from pdf_smart_utility.core.security import PasswordRequiredError, format_bytes, resolve_safe_output_path
from pdf_smart_utility.ui.widgets import (
    PasswordDialog,
    PdfDropZone,
    PdfPreviewWidget,
    TaskCompleteDialog,
)


class _ImageDropZone(QFrame):
    """Drag-and-drop zone accepting JPG, PNG, BMP, TIFF, and WEBP images."""

    images_selected = Signal(list)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("DropZone")
        self.setAcceptDrops(True)
        self.setMinimumHeight(96)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(12)

        text_col = QVBoxLayout()
        t = QLabel("<b>Drop Images Here (JPG, PNG, BMP, TIFF, WEBP)</b>")
        t.setStyleSheet("color: #0F172A; font-size: 13.5px;")
        s = QLabel("Combine scanned photos, receipts, or screenshots into a single PDF offline")
        s.setStyleSheet("color: #64748B; font-size: 12px;")
        text_col.addWidget(t)
        text_col.addWidget(s)
        lay.addLayout(text_col, 1)

        browse = QPushButton("Browse Images...")
        browse.setProperty("primary", True)
        browse.setMinimumHeight(34)
        browse.clicked.connect(self._browse)
        lay.addWidget(browse)

    def _browse(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "Select Images to Combine into PDF",
            "",
            "Images (*.png *.jpg *.jpeg *.bmp *.tif *.tiff *.webp);;All Files (*.*)",
        )
        if files:
            self.images_selected.emit([Path(f) for f in files])

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:
        paths = []
        for url in event.mimeData().urls():
            p = Path(url.toLocalFile())
            if p.is_file() and p.suffix.lower() in SUPPORTED_IMAGE_SUFFIXES:
                paths.append(p)
        if paths:
            self.images_selected.emit(paths)
            event.acceptProposedAction()


class _ImagePdfWorker(QThread):
    progress = Signal(int, int, str)
    finished_report = Signal(object)
    password_required = Signal(str)
    error_occurred = Signal(str)

    def __init__(self, mode: str, **kwargs) -> None:
        super().__init__()
        self.mode = mode
        self.kwargs = kwargs
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    def run(self) -> None:
        try:
            if self.mode == "images_to_pdf":
                rep = images_to_pdf(
                    progress_callback=lambda c, t, m: self.progress.emit(c, max(1, t), m),
                    cancel_check=lambda: self._cancelled,
                    **self.kwargs,
                )
            else:
                rep = pdf_to_images(
                    progress_callback=lambda c, t, m: self.progress.emit(c, max(1, t), m),
                    cancel_check=lambda: self._cancelled,
                    **self.kwargs,
                )
            self.finished_report.emit(rep)
        except PasswordRequiredError:
            self.password_required.emit(str(self.kwargs.get("pdf_path", "")))
        except Exception as exc:
            self.error_occurred.emit(str(exc))


class ImagesPdfPage(QWidget):
    """Two-way Images <-> PDF converter (Images to PDF & PDF to PNG/JPG)."""

    history_changed = Signal()

    def __init__(self, history: HistoryStore, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.history = history
        self.settings: AppSettings = load_settings()
        self.image_files: list[Path] = []
        self.pdf_file: Path | None = None
        self.pdf_password: str | None = None
        self._worker: _ImagePdfWorker | None = None
        self._staging_dir: Path | None = None
        self._last_i2p_pdf: Path | None = None
        self._last_i2p_pages: int = 0
        self._last_p2i_files: list[Path] = []
        self._build_ui()

    def apply_settings(self, settings: AppSettings) -> None:
        self.settings = settings

    def _cleanup_staging(self) -> None:
        if self._staging_dir and self._staging_dir.exists():
            shutil.rmtree(self._staging_dir, ignore_errors=True)
        self._staging_dir = None

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(10)

        title = QLabel("Images ↔ PDF Converter")
        title.setProperty("sectionTitle", True)
        subtitle = QLabel(
            "Combine JPG/PNG/TIFF images into a clean PDF, or export PDF pages as high-resolution PNG/JPG images offline."
        )
        subtitle.setProperty("sectionSubtitle", True)
        subtitle.setWordWrap(True)
        root.addWidget(title)
        root.addWidget(subtitle)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_images_to_pdf_tab(), "  Images → PDF  ")
        self.tabs.addTab(self._build_pdf_to_images_tab(), "  PDF → Images (PNG / JPG)  ")
        root.addWidget(self.tabs, 1)

    def _build_images_to_pdf_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        left_scroll = QScrollArea()
        left_scroll.setWidgetResizable(True)
        left_scroll.setFrameShape(QFrame.Shape.NoFrame)
        left_scroll.setMinimumWidth(420)
        left_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")

        left = QWidget()
        l_lay = QVBoxLayout(left)
        l_lay.setContentsMargins(0, 0, 8, 0)
        l_lay.setSpacing(10)

        drop = _ImageDropZone()
        drop.images_selected.connect(self._add_images)
        l_lay.addWidget(drop)

        q_box = QGroupBox("Image Order (top to bottom)")
        q_lay = QVBoxLayout(q_box)
        self.img_list = QListWidget()
        self.img_list.setMinimumHeight(140)
        q_lay.addWidget(self.img_list, 1)

        order_row = QHBoxLayout()
        up_btn = QPushButton("Move Up")
        up_btn.clicked.connect(lambda: self._move_image(-1))
        dn_btn = QPushButton("Move Down")
        dn_btn.clicked.connect(lambda: self._move_image(1))
        rem_btn = QPushButton("Remove")
        rem_btn.clicked.connect(self._remove_image)
        clr_btn = QPushButton("Clear")
        clr_btn.clicked.connect(self._clear_images)
        order_row.addWidget(up_btn)
        order_row.addWidget(dn_btn)
        order_row.addWidget(rem_btn)
        order_row.addWidget(clr_btn)
        order_row.addStretch()
        q_lay.addLayout(order_row)
        l_lay.addWidget(q_box, 1)

        opts_box = QGroupBox("PDF Page Layout")
        o_lay = QHBoxLayout(opts_box)
        o_lay.addWidget(QLabel("Page Size:"))
        self.page_size_combo = QComboBox()
        self.page_size_combo.addItem("Fit Page to Each Image", "fit")
        self.page_size_combo.addItem("A4 Portrait", "a4_portrait")
        self.page_size_combo.addItem("A4 Landscape", "a4_landscape")
        o_lay.addWidget(self.page_size_combo, 1)
        l_lay.addWidget(opts_box)

        act_row = QHBoxLayout()
        self.i2p_btn = QPushButton("Create PDF from Images")
        self.i2p_btn.setProperty("primary", True)
        self.i2p_btn.setMinimumHeight(38)
        self.i2p_btn.clicked.connect(self._start_images_to_pdf)

        self.i2p_download_btn = QPushButton("Download PDF...")
        self.i2p_download_btn.setProperty("success", True)
        self.i2p_download_btn.setMinimumHeight(38)
        self.i2p_download_btn.setEnabled(False)
        self.i2p_download_btn.clicked.connect(self._download_i2p_pdf)

        act_row.addWidget(self.i2p_btn, 2)
        act_row.addWidget(self.i2p_download_btn, 2)
        l_lay.addLayout(act_row)

        self.i2p_prog = QProgressBar()
        self.i2p_prog.setValue(0)
        self.i2p_status = QLabel("Ready. Add one or more images to combine into a PDF.")
        self.i2p_status.setStyleSheet("color: #475569; font-size: 12px;")
        l_lay.addWidget(self.i2p_prog)
        l_lay.addWidget(self.i2p_status)

        left_scroll.setWidget(left)
        self.i2p_preview = PdfPreviewWidget()
        self.i2p_preview.setMinimumWidth(380)

        splitter.addWidget(left_scroll)
        splitter.addWidget(self.i2p_preview)
        splitter.setChildrenCollapsible(False)
        splitter.setStretchFactor(0, 5)
        splitter.setStretchFactor(1, 5)
        splitter.setSizes([460, 540])
        layout.addWidget(splitter, 1)
        return page

    def _build_pdf_to_images_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        left_scroll = QScrollArea()
        left_scroll.setWidgetResizable(True)
        left_scroll.setFrameShape(QFrame.Shape.NoFrame)
        left_scroll.setMinimumWidth(420)
        left_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")

        left = QWidget()
        l_lay = QVBoxLayout(left)
        l_lay.setContentsMargins(0, 0, 8, 0)
        l_lay.setSpacing(10)

        drop = PdfDropZone(
            title="Drop a PDF File to Export as Images",
            subtitle="Each selected page is exported as a crisp PNG or JPG image offline",
        )
        drop.files_selected.connect(self._set_pdf_source)
        l_lay.addWidget(drop)

        self.p2i_file_lbl = QLabel("Selected PDF: None")
        self.p2i_file_lbl.setStyleSheet("color: #1E3A8A; font-weight: 600;")
        l_lay.addWidget(self.p2i_file_lbl)

        opts = QGroupBox("Image Export Options")
        o_lay = QVBoxLayout(opts)
        row1 = QHBoxLayout()
        row1.addWidget(QLabel("Format:"))
        self.fmt_combo = QComboBox()
        self.fmt_combo.addItems(["PNG (Lossless)", "JPG (Smaller Size)"])
        row1.addWidget(self.fmt_combo)
        row1.addSpacing(12)
        row1.addWidget(QLabel("DPI:"))
        self.dpi_spin = QSpinBox()
        self.dpi_spin.setRange(72, 300)
        self.dpi_spin.setSingleStep(25)
        self.dpi_spin.setValue(200)
        row1.addWidget(self.dpi_spin)
        o_lay.addLayout(row1)

        row2 = QHBoxLayout()
        row2.addWidget(QLabel("Pages:"))
        self.p2i_pages_edit = QLineEdit("all")
        self.p2i_pages_edit.setPlaceholderText("all or e.g. 1-3, 5")
        row2.addWidget(self.p2i_pages_edit, 1)
        o_lay.addLayout(row2)
        l_lay.addWidget(opts)

        p2i_act_row = QHBoxLayout()
        self.p2i_btn = QPushButton("Export Pages as Images")
        self.p2i_btn.setProperty("primary", True)
        self.p2i_btn.setMinimumHeight(38)
        self.p2i_btn.clicked.connect(self._start_pdf_to_images)

        self.p2i_download_btn = QPushButton("Download Images...")
        self.p2i_download_btn.setProperty("success", True)
        self.p2i_download_btn.setMinimumHeight(38)
        self.p2i_download_btn.setEnabled(False)
        self.p2i_download_btn.clicked.connect(self._download_p2i_images)

        p2i_act_row.addWidget(self.p2i_btn, 2)
        p2i_act_row.addWidget(self.p2i_download_btn, 2)
        l_lay.addLayout(p2i_act_row)

        self.p2i_prog = QProgressBar()
        self.p2i_prog.setValue(0)
        self.p2i_status = QLabel("Ready. Drop a PDF file to export its pages as images.")
        self.p2i_status.setStyleSheet("color: #475569; font-size: 12px;")
        l_lay.addWidget(self.p2i_prog)
        l_lay.addWidget(self.p2i_status)
        l_lay.addStretch()

        left_scroll.setWidget(left)
        self.p2i_preview = PdfPreviewWidget()
        self.p2i_preview.setMinimumWidth(380)

        splitter.addWidget(left_scroll)
        splitter.addWidget(self.p2i_preview)
        splitter.setChildrenCollapsible(False)
        splitter.setStretchFactor(0, 5)
        splitter.setStretchFactor(1, 5)
        splitter.setSizes([460, 540])
        layout.addWidget(splitter, 1)
        return page

    # ---------- Images -> PDF ----------

    def _default_download_dir(self) -> Path:
        configured = self.settings.default_output_dir.strip() if self.settings.default_output_dir else ""
        if configured and Path(configured).is_dir():
            return Path(configured)
        dl = Path.home() / "Downloads"
        return dl if dl.is_dir() else Path.home()

    def _invalidate_i2p_output(self) -> None:
        self._last_i2p_pdf = None
        self._last_i2p_pages = 0
        self.i2p_download_btn.setEnabled(False)

    def _add_images(self, paths: list[Path]) -> None:
        for p in paths:
            if p.is_file() and p.suffix.lower() in SUPPORTED_IMAGE_SUFFIXES and p not in self.image_files:
                self.image_files.append(p)
        self._invalidate_i2p_output()
        self._refresh_img_list()

    def _refresh_img_list(self) -> None:
        self.img_list.clear()
        for p in self.image_files:
            sz = p.stat().st_size if p.is_file() else 0
            self.img_list.addItem(QListWidgetItem(f"{p.name}  ({format_bytes(sz)})"))

    def _move_image(self, delta: int) -> None:
        row = self.img_list.currentRow()
        if row < 0:
            return
        new_row = row + delta
        if 0 <= new_row < len(self.image_files):
            self.image_files[row], self.image_files[new_row] = self.image_files[new_row], self.image_files[row]
            self._invalidate_i2p_output()
            self._refresh_img_list()
            self.img_list.setCurrentRow(new_row)

    def _remove_image(self) -> None:
        row = self.img_list.currentRow()
        if 0 <= row < len(self.image_files):
            self.image_files.pop(row)
            self._invalidate_i2p_output()
            self._refresh_img_list()

    def _clear_images(self) -> None:
        self.image_files.clear()
        self._invalidate_i2p_output()
        self._refresh_img_list()

    def _start_images_to_pdf(self) -> None:
        if not self.image_files:
            QMessageBox.information(self, "No Images", "Please add at least one image first.")
            return
        self._cleanup_staging()
        self._invalidate_i2p_output()
        self._staging_dir = Path(tempfile.mkdtemp(prefix="pdfsmart_img2pdf_"))
        out_pdf = self._staging_dir / "images_combined.pdf"

        self.i2p_btn.setEnabled(False)
        self.i2p_prog.setValue(0)
        self._worker = _ImagePdfWorker(
            mode="images_to_pdf",
            image_paths=list(self.image_files),
            output_path=out_pdf,
            page_size=self.page_size_combo.currentData(),
        )
        self._worker.progress.connect(
            lambda c, t, m: (self.i2p_prog.setValue(int(c / max(1, t) * 100)), self.i2p_status.setText(m))
        )
        self._worker.finished_report.connect(self._on_i2p_finished)
        self._worker.error_occurred.connect(self._on_i2p_error)
        self._worker.start()

    def _record_i2p_saved(self, saved_paths: list[Path], page_count: int) -> None:
        if not saved_paths:
            return
        dest = saved_paths[0]
        orig_sz = sum(p.stat().st_size for p in self.image_files if p.is_file())
        self.history.add_record(
            file_name=f"{len(self.image_files)} images → {dest.name}",
            original_size_bytes=orig_sz,
            output_size_bytes=dest.stat().st_size if dest.is_file() else 0,
            processing_type="Images to PDF",
            status="Success",
            output_location=str(dest),
            details=f"{page_count} page(s)",
        )
        self.history_changed.emit()

    def _on_i2p_finished(self, rep: ImagePdfReport) -> None:
        self.i2p_btn.setEnabled(True)
        self.i2p_prog.setValue(100)
        if not rep.success or not rep.output_files:
            QMessageBox.critical(self, "Conversion Error", rep.error_message or "Failed to create PDF.")
            return

        out_pdf = rep.output_files[0]
        self._last_i2p_pdf = out_pdf
        self._last_i2p_pages = rep.page_count
        self.i2p_download_btn.setEnabled(out_pdf.is_file())
        self.i2p_preview.load_pdf(out_pdf)
        self.i2p_status.setText(f"Created {rep.page_count}-page PDF in {rep.processing_seconds:.2f}s. Ready to download.")

        TaskCompleteDialog(
            title="Images to PDF Completed",
            summary=f"Combined {len(self.image_files)} image(s) into a {rep.page_count}-page PDF.",
            files=[out_pdf],
            already_saved=False,
            on_saved=lambda saved: self._record_i2p_saved(saved, rep.page_count),
            parent=self,
        ).exec()

    def _download_i2p_pdf(self) -> None:
        if not self._last_i2p_pdf or not self._last_i2p_pdf.is_file():
            return
        default_dir = self._default_download_dir()
        out_path, _ = QFileDialog.getSaveFileName(
            self,
            "Save PDF As",
            str(default_dir / self._last_i2p_pdf.name),
            "PDF Files (*.pdf);;All Files (*.*)",
        )
        if not out_path:
            return
        dest = Path(out_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(self._last_i2p_pdf, dest)
        self._record_i2p_saved([dest], self._last_i2p_pages)
        self.i2p_status.setText(f"Downloaded PDF to: {dest}")
        QMessageBox.information(
            self,
            "Download Complete",
            f"Saved {self._last_i2p_pages}-page PDF to:\n{dest}",
        )

    def _on_i2p_error(self, msg: str) -> None:
        self.i2p_btn.setEnabled(True)
        QMessageBox.critical(self, "Error", msg)

    # ---------- PDF -> Images ----------

    def _set_pdf_source(self, paths: list[Path]) -> None:
        if not paths:
            return
        self.pdf_file = paths[0]
        self.pdf_password = None
        self._last_p2i_files = []
        self.p2i_download_btn.setEnabled(False)
        self.p2i_file_lbl.setText(f"Selected PDF: {self.pdf_file.name}")
        self.p2i_preview.load_pdf(self.pdf_file)

    def _start_pdf_to_images(self) -> None:
        if not self.pdf_file or not self.pdf_file.is_file():
            QMessageBox.information(self, "No PDF", "Please drop or browse a PDF file first.")
            return
        self._cleanup_staging()
        self._last_p2i_files = []
        self.p2i_download_btn.setEnabled(False)
        self._staging_dir = Path(tempfile.mkdtemp(prefix="pdfsmart_pdf2img_"))
        fmt = "jpg" if "JPG" in self.fmt_combo.currentText() else "png"

        self.p2i_btn.setEnabled(False)
        self.p2i_prog.setValue(0)
        self._worker = _ImagePdfWorker(
            mode="pdf_to_images",
            pdf_path=self.pdf_file,
            output_dir=self._staging_dir,
            image_format=fmt,
            dpi=self.dpi_spin.value(),
            page_selection=self.p2i_pages_edit.text().strip() or "all",
            password=self.pdf_password,
        )
        self._worker.progress.connect(
            lambda c, t, m: (self.p2i_prog.setValue(int(c / max(1, t) * 100)), self.p2i_status.setText(m))
        )
        self._worker.finished_report.connect(self._on_p2i_finished)
        self._worker.password_required.connect(self._on_p2i_password)
        self._worker.error_occurred.connect(self._on_p2i_error)
        self._worker.start()

    def _on_p2i_password(self, file_path: str) -> None:
        self.p2i_btn.setEnabled(True)
        dlg = PasswordDialog(Path(file_path).name, self)
        if dlg.exec():
            self.pdf_password = dlg.password()
            self.p2i_preview.load_pdf(Path(file_path), password=self.pdf_password)
            self._start_pdf_to_images()

    def _record_p2i_saved(self, saved_paths: list[Path]) -> None:
        if not saved_paths or not self.pdf_file:
            return
        orig_sz = self.pdf_file.stat().st_size if self.pdf_file.is_file() else 0
        out_sz = sum(p.stat().st_size for p in saved_paths if p.is_file())
        self.history.add_record(
            file_name=self.pdf_file.name,
            original_size_bytes=orig_sz,
            output_size_bytes=out_sz,
            processing_type="PDF to Images",
            status="Success",
            output_location=str(saved_paths[0].parent),
            details=f"{len(saved_paths)} image(s) exported",
        )
        self.history_changed.emit()

    def _on_p2i_finished(self, rep: ImagePdfReport) -> None:
        self.p2i_btn.setEnabled(True)
        self.p2i_prog.setValue(100)
        if not rep.success or not rep.output_files:
            QMessageBox.critical(self, "Export Error", rep.error_message or "Failed to export images.")
            return

        self._last_p2i_files = list(rep.output_files)
        self.p2i_download_btn.setEnabled(any(p.is_file() for p in self._last_p2i_files))
        self.p2i_status.setText(
            f"Exported {len(rep.output_files)} image(s) in {rep.processing_seconds:.2f}s. Ready to download."
        )

        TaskCompleteDialog(
            title="PDF to Images Completed",
            summary=f"Rendered {len(rep.output_files)} page(s) in {rep.processing_seconds:.2f}s.",
            files=rep.output_files,
            already_saved=False,
            on_saved=self._record_p2i_saved,
            parent=self,
        ).exec()

    def _download_p2i_images(self) -> None:
        valid_files = [p for p in self._last_p2i_files if p.is_file()]
        if not valid_files:
            return
        default_dir = self._default_download_dir()
        folder = QFileDialog.getExistingDirectory(
            self,
            "Select Folder to Download Exported Images",
            str(default_dir),
        )
        if not folder:
            return
        target_dir = Path(folder)
        target_dir.mkdir(parents=True, exist_ok=True)
        saved: list[Path] = []
        for src in valid_files:
            dest = resolve_safe_output_path(target_dir, src.stem, src.suffix)
            shutil.copy2(src, dest)
            saved.append(dest)
        self._record_p2i_saved(saved)
        self.p2i_status.setText(f"Downloaded {len(saved)} image(s) to: {target_dir}")
        QMessageBox.information(
            self,
            "Download Complete",
            f"Saved {len(saved)} image(s) to:\n{target_dir}",
        )

    def _on_p2i_error(self, msg: str) -> None:
        self.p2i_btn.setEnabled(True)
        QMessageBox.critical(self, "Error", msg)

    def closeEvent(self, event) -> None:
        self._cleanup_staging()
        super().closeEvent(event)
