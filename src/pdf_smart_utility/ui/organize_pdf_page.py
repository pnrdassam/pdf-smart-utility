"""Organize, Rotate, Delete Pages & Password Protect/Unlock PDF UI page."""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

import fitz  # PyMuPDF
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QPixmap, QTransform
from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from pdf_smart_utility.config import AppSettings, load_settings
from pdf_smart_utility.core.history import HistoryStore
from pdf_smart_utility.core.pdf_organizer import PageTransform, organize_and_protect_pdf
from pdf_smart_utility.core.security import PasswordRequiredError, validate_pdf
from pdf_smart_utility.ui.widgets import PasswordDialog, PdfDropZone, TaskCompleteDialog


class _OrgThumbCard(QFrame):
    """Clickable page thumbnail card with rotation preview."""

    clicked = Signal(int)  # slot index

    def __init__(
        self,
        slot_idx: int,
        orig_page_num: int,
        base_pixmap: QPixmap,
        rotation: int = 0,
        selected: bool = False,
    ) -> None:
        super().__init__()
        self.slot_idx = slot_idx
        self.setFixedSize(162, 224)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 10, 10, 8)
        lay.setSpacing(6)
        lay.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.img_lbl = QLabel()
        self.img_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.img_lbl.setFixedSize(140, 174)
        pix = base_pixmap
        if rotation % 360 != 0:
            pix = pix.transformed(QTransform().rotate(rotation % 360), Qt.TransformationMode.SmoothTransformation)
        self.img_lbl.setPixmap(
            pix.scaled(138, 172, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        )
        self.img_lbl.setStyleSheet("background-color: #FFFFFF; border: 1px solid #E2E8F0;")

        rot_tag = f" ({rotation}°)" if rotation % 360 else ""
        self.cap_lbl = QLabel(f"Page {orig_page_num}{rot_tag}")
        self.cap_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.img_lbl)
        lay.addWidget(self.cap_lbl)

        if selected:
            self.setStyleSheet(
                "QFrame { background-color: #EFF6FF; border: 2px solid #2563EB; border-radius: 10px; }"
            )
            self.cap_lbl.setStyleSheet("font-size: 12px; font-weight: 700; color: #1D4ED8; border: none;")
        else:
            self.setStyleSheet(
                "QFrame { background-color: #FFFFFF; border: 1px solid #E2E8F0; border-radius: 10px; }"
            )
            self.cap_lbl.setStyleSheet("font-size: 12px; font-weight: 600; color: #334155; border: none;")

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.slot_idx)
        super().mousePressEvent(event)


class OrganizePdfPage(QWidget):
    """Visual PDF page organizer: Rotate, Reorder, Delete pages & AES-256 Protect/Unlock."""

    history_changed = Signal()

    def __init__(self, history: HistoryStore, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.history = history
        self.settings: AppSettings = load_settings()
        self.source_file: Path | None = None
        self.source_password: str | None = None
        self._base_pixmaps: dict[int, QPixmap] = {}
        self._plan: list[PageTransform] = []
        self._selected_slot: int = -1
        self._staging_dir: Path | None = None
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

        title = QLabel("Organize, Rotate & Protect PDF")
        title.setProperty("sectionTitle", True)
        subtitle = QLabel(
            "Rotate individual or all pages, reorder or delete blank pages visually, and add or remove AES-256 PDF passwords offline."
        )
        subtitle.setProperty("sectionSubtitle", True)
        subtitle.setWordWrap(True)
        root.addWidget(title)
        root.addWidget(subtitle)

        self.drop_zone = PdfDropZone(
            title="Drop a PDF File to Organize, Rotate or Protect",
            subtitle="Click any page thumbnail to select, rotate, move, or delete it",
        )
        self.drop_zone.files_selected.connect(self._load_pdfs)
        root.addWidget(self.drop_zone)

        # Toolbar
        bar_card = QFrame()
        bar_card.setProperty("card", True)
        bar = QHBoxLayout(bar_card)
        bar.setContentsMargins(12, 8, 12, 8)
        bar.setSpacing(8)

        self.file_lbl = QLabel("No PDF loaded")
        self.file_lbl.setStyleSheet("color: #1E3A8A; font-weight: 700;")
        bar.addWidget(self.file_lbl, 1)

        self.rot_l_btn = QPushButton("↺ Rotate -90°")
        self.rot_l_btn.clicked.connect(lambda: self._rotate_selected(-90))
        self.rot_r_btn = QPushButton("↻ Rotate +90°")
        self.rot_r_btn.clicked.connect(lambda: self._rotate_selected(90))
        self.rot_all_btn = QPushButton("↻ Rotate All +90°")
        self.rot_all_btn.clicked.connect(self._rotate_all)
        self.move_l_btn = QPushButton("← Move Left")
        self.move_l_btn.clicked.connect(lambda: self._move_selected(-1))
        self.move_r_btn = QPushButton("Move Right →")
        self.move_r_btn.clicked.connect(lambda: self._move_selected(1))
        self.del_btn = QPushButton("✕ Delete Page")
        self.del_btn.setProperty("danger", True)
        self.del_btn.clicked.connect(self._delete_selected)

        for b in (
            self.rot_l_btn,
            self.rot_r_btn,
            self.rot_all_btn,
            self.move_l_btn,
            self.move_r_btn,
            self.del_btn,
        ):
            b.setEnabled(False)
            bar.addWidget(b)
        root.addWidget(bar_card)

        # Page Thumbnail Grid
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setStyleSheet("QScrollArea { background-color: #E2E8F0; border-radius: 10px; border: 1px solid #CBD5E1; }")
        self.grid_host = QWidget()
        self.grid_host.setStyleSheet("background: transparent;")
        self.grid = QGridLayout(self.grid_host)
        self.grid.setContentsMargins(14, 14, 14, 14)
        self.grid.setSpacing(12)
        self.grid.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.scroll.setWidget(self.grid_host)
        root.addWidget(self.scroll, 1)

        # Bottom Security & Save Bar
        sec_box = QGroupBox("Security & Save Final PDF")
        sec_lay = QHBoxLayout(sec_box)
        sec_lay.setSpacing(10)

        self.protect_chk = QCheckBox("Encrypt output PDF with password (AES-256):")
        self.protect_chk.toggled.connect(lambda ch: self.new_pw_edit.setEnabled(ch))
        sec_lay.addWidget(self.protect_chk)

        self.new_pw_edit = QLineEdit()
        self.new_pw_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.new_pw_edit.setPlaceholderText("Enter password (leave unchecked to save unlocked)")
        self.new_pw_edit.setEnabled(False)
        self.new_pw_edit.setFixedWidth(260)
        sec_lay.addWidget(self.new_pw_edit)
        sec_lay.addStretch()

        self.save_btn = QPushButton("Save Organized PDF")
        self.save_btn.setProperty("primary", True)
        self.save_btn.setMinimumHeight(38)
        self.save_btn.setEnabled(False)
        self.save_btn.clicked.connect(self._save_pdf)
        sec_lay.addWidget(self.save_btn)

        self.download_btn = QPushButton("Download Organized PDF...")
        self.download_btn.setProperty("success", True)
        self.download_btn.setMinimumHeight(38)
        self.download_btn.setEnabled(False)
        self.download_btn.clicked.connect(self._download_pdf)
        sec_lay.addWidget(self.download_btn)
        root.addWidget(sec_box)

    def _load_pdfs(self, paths: list[Path]) -> None:
        if not paths:
            return
        self._load_file(paths[0], password=None)

    def _load_file(self, path: Path, password: str | None) -> None:
        val = validate_pdf(path, password=password)
        if not val.is_valid:
            if val.needs_password:
                dlg = PasswordDialog(path.name, self)
                if dlg.exec():
                    self._load_file(path, dlg.password())
                return
            QMessageBox.warning(self, "Invalid PDF", "\n".join(val.errors) or "Could not open PDF.")
            return

        self.source_file = path
        self.source_password = password
        self._base_pixmaps.clear()
        self._plan.clear()
        self._selected_slot = -1

        doc = fitz.open(str(path))
        if doc.needs_pass and password:
            doc.authenticate(password)
        try:
            max_thumbs = min(doc.page_count, 80)
            for idx in range(doc.page_count):
                self._plan.append(PageTransform(source_index=idx, extra_rotation=0))
                if idx < max_thumbs:
                    pix = doc[idx].get_pixmap(matrix=fitz.Matrix(0.35, 0.35), colorspace=fitz.csRGB, alpha=False)
                    qpix = QPixmap()
                    qpix.loadFromData(pix.tobytes("png"), "PNG")
                    self._base_pixmaps[idx] = qpix
        finally:
            doc.close()

        self.file_lbl.setText(f"{path.name}  ({len(self._plan)} pages)")
        self._selected_slot = 0 if self._plan else -1
        for b in (
            self.rot_l_btn,
            self.rot_r_btn,
            self.rot_all_btn,
            self.move_l_btn,
            self.move_r_btn,
            self.del_btn,
            self.save_btn,
            self.download_btn,
        ):
            b.setEnabled(bool(self._plan))
        self._render_grid()

    def _render_grid(self) -> None:
        while self.grid.count():
            item = self.grid.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        cols = max(3, (self.scroll.viewport().width() - 36) // 176)
        for slot_idx, tr in enumerate(self._plan):
            pix = self._base_pixmaps.get(tr.source_index, QPixmap())
            card = _OrgThumbCard(
                slot_idx=slot_idx,
                orig_page_num=tr.source_index + 1,
                base_pixmap=pix,
                rotation=tr.extra_rotation,
                selected=(slot_idx == self._selected_slot),
            )
            card.clicked.connect(self._on_card_clicked)
            self.grid.addWidget(card, slot_idx // cols, slot_idx % cols)

    def _on_card_clicked(self, slot_idx: int) -> None:
        self._selected_slot = slot_idx
        self._render_grid()

    def _rotate_selected(self, delta: int) -> None:
        if 0 <= self._selected_slot < len(self._plan):
            self._plan[self._selected_slot].extra_rotation = (
                self._plan[self._selected_slot].extra_rotation + delta
            ) % 360
            self._render_grid()

    def _rotate_all(self) -> None:
        for tr in self._plan:
            tr.extra_rotation = (tr.extra_rotation + 90) % 360
        self._render_grid()

    def _move_selected(self, delta: int) -> None:
        idx = self._selected_slot
        new_idx = idx + delta
        if 0 <= idx < len(self._plan) and 0 <= new_idx < len(self._plan):
            self._plan[idx], self._plan[new_idx] = self._plan[new_idx], self._plan[idx]
            self._selected_slot = new_idx
            self._render_grid()

    def _delete_selected(self) -> None:
        if len(self._plan) <= 1:
            QMessageBox.information(self, "Cannot Delete", "A PDF must keep at least 1 page.")
            return
        if 0 <= self._selected_slot < len(self._plan):
            self._plan.pop(self._selected_slot)
            self._selected_slot = min(self._selected_slot, len(self._plan) - 1)
            self.file_lbl.setText(f"{self.source_file.name if self.source_file else ''}  ({len(self._plan)} pages)")
            self._render_grid()

    def _default_download_dir(self) -> Path:
        configured = self.settings.default_output_dir.strip() if self.settings.default_output_dir else ""
        if configured and Path(configured).is_dir():
            return Path(configured)
        dl = Path.home() / "Downloads"
        return dl if dl.is_dir() else Path.home()

    def _prepare_organized_pdf(self):
        if not self.source_file or not self._plan:
            return None
        new_pw = ""
        if self.protect_chk.isChecked():
            new_pw = self.new_pw_edit.text().strip()
            if len(new_pw) < 3:
                QMessageBox.warning(
                    self,
                    "Password Required",
                    "Enter a password (at least 3 characters) or uncheck encryption.",
                )
                return None

        self._cleanup_staging()
        self._staging_dir = Path(tempfile.mkdtemp(prefix="pdfsmart_org_"))
        staged_out = self._staging_dir / f"{self.source_file.stem}_organized.pdf"

        try:
            rep = organize_and_protect_pdf(
                source_path=self.source_file,
                output_path=staged_out,
                page_plan=self._plan,
                source_password=self.source_password,
                new_password=new_pw or None,
            )
        except PasswordRequiredError:
            QMessageBox.warning(self, "Password Required", "Source PDF password is required.")
            return None

        if not rep.success or not rep.output_file:
            QMessageBox.critical(self, "Save Error", rep.error_message or "Failed to save PDF.")
            return None
        return rep

    def _record_saved(self, saved_paths: list[Path], rep) -> None:
        if not saved_paths or not self.source_file:
            return
        dest = saved_paths[0]
        orig_sz = self.source_file.stat().st_size if self.source_file.is_file() else 0
        self.history.add_record(
            file_name=self.source_file.name,
            original_size_bytes=orig_sz,
            output_size_bytes=dest.stat().st_size if dest.is_file() else 0,
            processing_type="PDF Organize",
            status="Success",
            output_location=str(dest),
            details=f"{rep.output_pages} pages" + (" (AES-256 Encrypted)" if rep.encrypted else ""),
        )
        self.history_changed.emit()

    def _save_pdf(self) -> None:
        rep = self._prepare_organized_pdf()
        if not rep or not rep.output_file:
            return

        enc_note = " with AES-256 password protection" if rep.encrypted else ""
        TaskCompleteDialog(
            title="PDF Organized & Saved",
            summary=f"Prepared {rep.output_pages}-page PDF{enc_note} in {rep.processing_seconds:.2f}s.",
            files=[rep.output_file],
            already_saved=False,
            on_saved=lambda saved: self._record_saved(saved, rep),
            parent=self,
        ).exec()

    def _download_pdf(self) -> None:
        rep = self._prepare_organized_pdf()
        if not rep or not rep.output_file or not rep.output_file.is_file():
            return

        default_dir = self._default_download_dir()
        out_path, _ = QFileDialog.getSaveFileName(
            self,
            "Download Organized PDF As",
            str(default_dir / rep.output_file.name),
            "PDF Files (*.pdf);;All Files (*.*)",
        )
        if not out_path:
            return
        dest = Path(out_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(rep.output_file, dest)
        self._record_saved([dest], rep)
        QMessageBox.information(
            self,
            "Download Complete",
            f"Saved {rep.output_pages}-page organized PDF to:\n{dest}",
        )

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._plan:
            self._render_grid()

    def closeEvent(self, event) -> None:
        self._cleanup_staging()
        super().closeEvent(event)
