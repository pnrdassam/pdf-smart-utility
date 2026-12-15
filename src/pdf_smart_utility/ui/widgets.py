"""Reusable PySide6 UI widgets: DragDropZone, StatCard, PasswordDialog,
EditableTablePreviewWidget (with OCR confidence highlighting), and ManualTableSelectorDialog.
"""

from __future__ import annotations

from pathlib import Path

import fitz  # PyMuPDF
from PySide6.QtCore import QPoint, QRect, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QDragEnterEvent, QDropEvent, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from pdf_smart_utility.core.models import ExtractedTable, TableCell


class StatCard(QFrame):
    """Dashboard metric card showing a label and prominent value."""

    def __init__(self, label: str, value: str = "0", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setProperty("card", True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(6)

        self.title_lbl = QLabel(label)
        self.title_lbl.setProperty("cardLabel", True)
        self.value_lbl = QLabel(value)
        self.value_lbl.setProperty("cardValue", True)

        layout.addWidget(self.title_lbl)
        layout.addWidget(self.value_lbl)

    def set_value(self, value: str) -> None:
        self.value_lbl.setText(value)


class PdfDropZone(QFrame):
    """Drag-and-drop + browse area for selecting one or multiple PDF files."""

    files_selected = Signal(list)  # list[Path]

    def __init__(
        self,
        title: str = "Drag & Drop PDF Files Here",
        subtitle: str = "or click Browse to select one or multiple local PDF documents (100% offline)",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("DropZone")
        self.setAcceptDrops(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(82)
        self.setMaximumHeight(104)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(16, 10, 16, 10)
        layout.setSpacing(12)

        text_box = QVBoxLayout()
        text_box.setSpacing(3)

        title_lbl = QLabel(title)
        title_lbl.setStyleSheet(
            "font-size: 14px; font-weight: 700; color: #1E3A8A; background: transparent;"
        )

        sub_lbl = QLabel(subtitle)
        sub_lbl.setWordWrap(True)
        sub_lbl.setStyleSheet("font-size: 12px; color: #475569; background: transparent;")

        text_box.addWidget(title_lbl)
        text_box.addWidget(sub_lbl)
        layout.addLayout(text_box, 1)

        browse_btn = QPushButton("Browse PDF Files...")
        browse_btn.setProperty("primary", True)
        browse_btn.setStyleSheet(
            "QPushButton { background-color: #2563EB; color: #FFFFFF; border: none; "
            "border-radius: 7px; font-weight: 600; padding: 7px 14px; }"
            "QPushButton:hover { background-color: #1D4ED8; }"
        )
        browse_btn.setFixedWidth(165)
        browse_btn.setMinimumHeight(34)
        browse_btn.clicked.connect(self._browse)
        layout.addWidget(browse_btn, alignment=Qt.AlignmentFlag.AlignVCenter)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._browse()
        super().mousePressEvent(event)

    def _browse(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "Select PDF File(s)",
            "",
            "PDF Documents (*.pdf);;All Files (*.*)",
        )
        if files:
            self.files_selected.emit([Path(f) for f in files])

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            for url in event.mimeData().urls():
                if url.isLocalFile() and url.toLocalFile().lower().endswith(".pdf"):
                    event.acceptProposedAction()
                    return
        event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:
        paths: list[Path] = []
        for url in event.mimeData().urls():
            if url.isLocalFile():
                p = Path(url.toLocalFile())
                if p.is_file() and p.suffix.lower() == ".pdf":
                    paths.append(p)
        if paths:
            self.files_selected.emit(paths)
            event.acceptProposedAction()


class PasswordDialog(QDialog):
    """Secure password prompt for encrypted PDFs (password is never stored on disk)."""

    def __init__(self, file_name: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Encrypted PDF – Password Required")
        self.setModal(True)
        self.setMinimumWidth(380)

        layout = QVBoxLayout(self)
        info = QLabel(
            f"<b>{file_name}</b> is password-protected.<br>"
            "Enter the document password to open it locally. "
            "Passwords are kept in memory only and never saved to disk."
        )
        info.setWordWrap(True)

        self.password_edit = QLineEdit()
        self.password_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.password_edit.setPlaceholderText("Enter PDF password...")

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout.addWidget(info)
        layout.addWidget(self.password_edit)
        layout.addWidget(buttons)

    def password(self) -> str:
        return self.password_edit.text()


class EditableTablePreviewWidget(QTableWidget):
    """Interactive table preview and editor with low-confidence OCR cell highlighting."""

    table_edited = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._table: ExtractedTable | None = None
        self._low_conf_threshold: float = 70.0
        self._loading = False
        self.setAlternatingRowColors(True)
        self.itemChanged.connect(self._on_item_changed)

    def load_table(self, table: ExtractedTable, low_conf_threshold: float = 70.0) -> None:
        self._loading = True
        self._table = table
        self._low_conf_threshold = low_conf_threshold

        num_rows = len(table.rows)
        num_cols = max(len(table.headers), max((len(r) for r in table.rows), default=0))

        self.clear()
        self.setRowCount(num_rows)
        self.setColumnCount(num_cols)

        headers = list(table.headers)
        while len(headers) < num_cols:
            headers.append(f"Column_{len(headers) + 1}")
        self.setHorizontalHeaderLabels(headers)

        low_conf_brush = QBrush(QColor("#FEF3C7"))

        for r_idx, row in enumerate(table.rows):
            for c_idx in range(num_cols):
                cell = row[c_idx] if c_idx < len(row) else TableCell(value="")
                item = QTableWidgetItem(cell.value)
                if cell.confidence is not None:
                    item.setToolTip(f"OCR Confidence: {cell.confidence:.1f}%")
                    if cell.confidence < low_conf_threshold:
                        item.setBackground(low_conf_brush)
                        item.setToolTip(
                            f"Low OCR Confidence ({cell.confidence:.1f}%) – double-click to edit"
                        )
                self.setItem(r_idx, c_idx, item)

        self.resizeColumnsToContents()
        for c_idx in range(num_cols):
            if self.columnWidth(c_idx) > 280:
                self.setColumnWidth(c_idx, 280)
        self._loading = False

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        if self._loading or self._table is None:
            return
        r, c = item.row(), item.column()
        if 0 <= r < len(self._table.rows):
            row = self._table.rows[r]
            while len(row) <= c:
                row.append(TableCell(value=""))
            row[c].value = item.text()
            # Mark manually corrected OCR cell as verified (100% confidence)
            if row[c].confidence is not None:
                row[c].confidence = 100.0
                self._loading = True
                item.setBackground(QBrush(QColor("#DCFCE7")))
                item.setToolTip("Manually verified")
                self._loading = False
            self._table.recalculate_confidence(self._low_conf_threshold)
            self.table_edited.emit()


class _SelectablePageCanvas(QLabel):
    """Canvas allowing users to draw a table bounding box and place column/row separators."""

    def __init__(self, pixmap: QPixmap, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._base_pixmap = pixmap
        self.setPixmap(pixmap)
        self.setFixedSize(pixmap.size())

        self.mode = "bbox"  # "bbox", "vsep", "hsep"
        self._drag_start: QPoint | None = None
        self._drag_end: QPoint | None = None
        self.selection_rect: QRect | None = None
        self.v_lines: list[int] = []
        self.h_lines: list[int] = []

    def clear_annotations(self) -> None:
        self.selection_rect = None
        self.v_lines.clear()
        self.h_lines.clear()
        self.update()

    def mousePressEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return
        pos = event.position().toPoint()
        if self.mode == "bbox":
            self._drag_start = pos
            self._drag_end = pos
            self.selection_rect = QRect(pos, pos)
        elif self.mode == "vsep":
            self.v_lines.append(pos.x())
        elif self.mode == "hsep":
            self.h_lines.append(pos.y())
        self.update()

    def mouseMoveEvent(self, event) -> None:
        if self.mode == "bbox" and self._drag_start is not None:
            self._drag_end = event.position().toPoint()
            self.selection_rect = QRect(self._drag_start, self._drag_end).normalized()
            self.update()

    def mouseReleaseEvent(self, event) -> None:
        if self.mode == "bbox" and self._drag_start is not None:
            self._drag_end = event.position().toPoint()
            self.selection_rect = QRect(self._drag_start, self._drag_end).normalized()
            self._drag_start = None
            self.update()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        if self.selection_rect and self.selection_rect.width() > 5 and self.selection_rect.height() > 5:
            painter.setPen(QPen(QColor("#2563EB"), 2, Qt.PenStyle.SolidLine))
            painter.setBrush(QColor(37, 99, 235, 35))
            painter.drawRect(self.selection_rect)

        painter.setPen(QPen(QColor("#DC2626"), 2, Qt.PenStyle.DashLine))
        for x in self.v_lines:
            painter.drawLine(x, 0, x, self.height())

        painter.setPen(QPen(QColor("#16A34A"), 2, Qt.PenStyle.DashLine))
        for y in self.h_lines:
            painter.drawLine(0, y, self.width(), y)


class ManualTableSelectorDialog(QDialog):
    """Visual dialog for manual table region selection and column/row separator adjustment."""

    def __init__(
        self,
        pdf_path: Path,
        password: str | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Manual Table & Separator Selector – {pdf_path.name}")
        self.resize(860, 720)
        self.pdf_path = pdf_path
        self.password = password

        self._doc = fitz.open(str(pdf_path))
        if self._doc.needs_pass and password:
            self._doc.authenticate(password)

        layout = QVBoxLayout(self)

        # Toolbar
        bar = QHBoxLayout()
        bar.addWidget(QLabel("Page:"))
        self.page_spin = QSpinBox()
        self.page_spin.setRange(1, max(1, self._doc.page_count))
        self.page_spin.valueChanged.connect(self._render_page)
        bar.addWidget(self.page_spin)

        self.btn_bbox = QPushButton("Draw Table Area")
        self.btn_bbox.setProperty("primary", True)
        self.btn_vsep = QPushButton("Add Column Separator")
        self.btn_hsep = QPushButton("Add Row Boundary")
        self.btn_clear = QPushButton("Clear All")

        self.btn_bbox.clicked.connect(lambda: self._set_mode("bbox"))
        self.btn_vsep.clicked.connect(lambda: self._set_mode("vsep"))
        self.btn_hsep.clicked.connect(lambda: self._set_mode("hsep"))
        self.btn_clear.clicked.connect(self._clear)

        bar.addWidget(self.btn_bbox)
        bar.addWidget(self.btn_vsep)
        bar.addWidget(self.btn_hsep)
        bar.addWidget(self.btn_clear)
        bar.addStretch()
        layout.addLayout(bar)

        self.hint_lbl = QLabel(
            "Drag to select a table area, or click to place vertical column separators (red) and horizontal row boundaries (green)."
        )
        self.hint_lbl.setStyleSheet("color: #475569; font-size: 12px;")
        layout.addWidget(self.hint_lbl)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(False)
        self.scroll.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.scroll, 1)

        self.canvas: _SelectablePageCanvas | None = None
        self._render_page(1)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _render_page(self, page_num: int) -> None:
        page = self._doc.load_page(page_num - 1)
        pix = page.get_pixmap(dpi=120, colorspace=fitz.csRGB, alpha=False)
        pixmap = QPixmap()
        pixmap.loadFromData(pix.tobytes("png"), "PNG")
        self.canvas = _SelectablePageCanvas(pixmap)
        self.scroll.setWidget(self.canvas)

    def _set_mode(self, mode: str) -> None:
        if self.canvas:
            self.canvas.mode = mode

    def _clear(self) -> None:
        if self.canvas:
            self.canvas.clear_annotations()

    def get_normalized_selection(
        self,
    ) -> tuple[tuple[float, float, float, float] | None, list[float], list[float]]:
        if self.canvas is None:
            return None, [], []
        w = max(1, self.canvas.width())
        h = max(1, self.canvas.height())
        bbox = None
        if (
            self.canvas.selection_rect
            and self.canvas.selection_rect.width() > 10
            and self.canvas.selection_rect.height() > 10
        ):
            r = self.canvas.selection_rect
            bbox = (
                max(0.0, r.left() / w),
                max(0.0, r.top() / h),
                min(1.0, r.right() / w),
                min(1.0, r.bottom() / h),
            )
        v_lines = sorted({max(0.0, min(1.0, x / w)) for x in self.canvas.v_lines})
        h_lines = sorted({max(0.0, min(1.0, y / h)) for y in self.canvas.h_lines})
        return bbox, v_lines, h_lines

    def closeEvent(self, event) -> None:
        self._doc.close()
        super().closeEvent(event)


class PdfPreviewWidget(QFrame):
    """Live offline PDF page previewer with pagination, zoom, and fit-to-width controls."""

    page_changed = Signal(int)  # 1-based current page number

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("PreviewFrame")
        self._doc: fitz.Document | None = None
        self._pdf_path: Path | None = None
        self._zoom: float = 1.0
        self._fit_width: bool = True
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Toolbar
        toolbar = QFrame()
        toolbar.setObjectName("PreviewToolbar")
        tb_layout = QHBoxLayout(toolbar)
        tb_layout.setContentsMargins(10, 7, 10, 7)
        tb_layout.setSpacing(6)

        self.title_lbl = QLabel("PDF Preview")
        self.title_lbl.setStyleSheet("font-weight: 700; color: #1E3A8A; font-size: 12px;")
        tb_layout.addWidget(self.title_lbl, 1)

        self.prev_btn = QPushButton("<")
        self.prev_btn.setProperty("compact", True)
        self.prev_btn.setFixedWidth(32)
        self.prev_btn.setToolTip("Previous page")
        self.prev_btn.clicked.connect(self._prev_page)

        self.page_spin = QSpinBox()
        self.page_spin.setRange(1, 1)
        self.page_spin.setFixedWidth(64)
        self.page_spin.valueChanged.connect(self._on_page_spin_changed)

        self.total_lbl = QLabel("/ 0")
        self.total_lbl.setStyleSheet("color: #475569; font-weight: 600; font-size: 12px;")

        self.next_btn = QPushButton(">")
        self.next_btn.setProperty("compact", True)
        self.next_btn.setFixedWidth(32)
        self.next_btn.setToolTip("Next page")
        self.next_btn.clicked.connect(self._next_page)

        self.zoom_out_btn = QPushButton("-")
        self.zoom_out_btn.setProperty("compact", True)
        self.zoom_out_btn.setFixedWidth(30)
        self.zoom_out_btn.setToolTip("Zoom out")
        self.zoom_out_btn.clicked.connect(lambda: self._adjust_zoom(-0.2))

        self.zoom_lbl = QLabel("Fit")
        self.zoom_lbl.setFixedWidth(38)
        self.zoom_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.zoom_lbl.setStyleSheet("color: #475569; font-size: 11px; font-weight: 600;")

        self.zoom_in_btn = QPushButton("+")
        self.zoom_in_btn.setProperty("compact", True)
        self.zoom_in_btn.setFixedWidth(30)
        self.zoom_in_btn.setToolTip("Zoom in")
        self.zoom_in_btn.clicked.connect(lambda: self._adjust_zoom(0.2))

        self.fit_btn = QPushButton("Fit")
        self.fit_btn.setProperty("compact", True)
        self.fit_btn.setFixedWidth(44)
        self.fit_btn.setToolTip("Fit page to width")
        self.fit_btn.clicked.connect(self._reset_fit)

        for w in (
            self.prev_btn,
            self.page_spin,
            self.total_lbl,
            self.next_btn,
            self.zoom_out_btn,
            self.zoom_lbl,
            self.zoom_in_btn,
            self.fit_btn,
        ):
            tb_layout.addWidget(w)

        root.addWidget(toolbar)

        # Scrollable preview canvas
        self.scroll = QScrollArea()
        self.scroll.setObjectName("PreviewCanvasScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self._container = QWidget()
        self._container.setStyleSheet("background-color: #E2E8F0;")
        c_layout = QVBoxLayout(self._container)
        c_layout.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        c_layout.setContentsMargins(14, 14, 14, 14)

        self.page_label = QLabel("Upload or select a PDF file to preview its pages here.")
        self.page_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.page_label.setWordWrap(True)
        self.page_label.setStyleSheet(
            "color: #64748B; font-size: 13px; background: transparent; padding: 24px;"
        )
        c_layout.addWidget(self.page_label)
        self.scroll.setWidget(self._container)
        root.addWidget(self.scroll, 1)

        self._set_controls_enabled(False)

    def _set_controls_enabled(self, enabled: bool) -> None:
        for w in (
            self.prev_btn,
            self.page_spin,
            self.next_btn,
            self.zoom_out_btn,
            self.zoom_in_btn,
            self.fit_btn,
        ):
            w.setEnabled(enabled)

    def clear_preview(self, message: str = "Upload or select a PDF file to preview its pages here.") -> None:
        self._close_doc()
        self._pdf_path = None
        self.title_lbl.setText("PDF Preview")
        self.total_lbl.setText("/ 0")
        self.page_spin.blockSignals(True)
        self.page_spin.setRange(1, 1)
        self.page_spin.setValue(1)
        self.page_spin.blockSignals(False)
        self.page_label.setMinimumSize(0, 0)
        self.page_label.setMaximumSize(16777215, 16777215)
        self.page_label.setPixmap(QPixmap())
        self.page_label.setText(message)
        self.page_label.setStyleSheet(
            "color: #64748B; font-size: 13px; background: transparent; padding: 24px;"
        )
        self._set_controls_enabled(False)

    def _close_doc(self) -> None:
        if self._doc is not None:
            try:
                self._doc.close()
            except Exception:
                pass
            self._doc = None

    def load_pdf(self, pdf_path: Path | str, password: str | None = None) -> None:
        """Load a local PDF file and immediately render Page 1."""
        self._close_doc()
        path = Path(pdf_path)
        self._pdf_path = path

        if not path.is_file():
            self.clear_preview("File not found.")
            return

        try:
            doc = fitz.open(str(path))
            if not doc.is_pdf:
                doc.close()
                self.clear_preview(f"Cannot preview '{path.name}': not a valid PDF.")
                return
            if doc.needs_pass:
                if password and doc.authenticate(password):
                    pass
                else:
                    doc.close()
                    self.title_lbl.setText(path.name)
                    self.clear_preview(
                        f"'{path.name}' is password-protected.\n"
                        "Enter the password when processing to unlock preview."
                    )
                    return
            if doc.page_count <= 0:
                doc.close()
                self.clear_preview(f"'{path.name}' has 0 pages.")
                return

            self._doc = doc
            self._fit_width = True
            self._zoom = 1.0
            self.zoom_lbl.setText("Fit")

            short_name = path.name if len(path.name) <= 34 else f"{path.name[:31]}..."
            self.title_lbl.setText(short_name)
            self.title_lbl.setToolTip(str(path))
            self.total_lbl.setText(f"/ {doc.page_count}")

            self.page_spin.blockSignals(True)
            self.page_spin.setRange(1, doc.page_count)
            self.page_spin.setValue(1)
            self.page_spin.blockSignals(False)

            self._set_controls_enabled(True)
            self._render_current_page()
        except Exception as exc:
            self.clear_preview(f"Unable to preview '{path.name}':\n{exc}")

    def current_page_number(self) -> int:
        return self.page_spin.value()

    def _prev_page(self) -> None:
        if self.page_spin.value() > 1:
            self.page_spin.setValue(self.page_spin.value() - 1)

    def _next_page(self) -> None:
        if self._doc and self.page_spin.value() < self._doc.page_count:
            self.page_spin.setValue(self.page_spin.value() + 1)

    def _on_page_spin_changed(self, page_num: int) -> None:
        self._render_current_page()
        self.page_changed.emit(page_num)

    def _adjust_zoom(self, delta: float) -> None:
        self._fit_width = False
        self._zoom = max(0.4, min(3.0, round(self._zoom + delta, 2)))
        self.zoom_lbl.setText(f"{int(self._zoom * 100)}%")
        self._render_current_page()

    def _reset_fit(self) -> None:
        self._fit_width = True
        self._zoom = 1.0
        self.zoom_lbl.setText("Fit")
        self._render_current_page()

    def _render_current_page(self) -> None:
        if self._doc is None:
            return
        idx = max(0, min(self._doc.page_count - 1, self.page_spin.value() - 1))
        page = self._doc.load_page(idx)

        if self._fit_width:
            avail_w = max(320, self.scroll.viewport().width() - 36)
            scale = avail_w / max(1.0, page.rect.width)
            scale = max(0.35, min(2.2, scale))
        else:
            scale = self._zoom * 1.25

        mat = fitz.Matrix(scale, scale)
        pix = page.get_pixmap(matrix=mat, colorspace=fitz.csRGB, alpha=False)
        png_bytes = pix.tobytes("png")
        pixmap = QPixmap()
        if not pixmap.loadFromData(png_bytes, "PNG") or pixmap.isNull():
            self.page_label.setText("Unable to render page preview.")
            return

        self.page_label.setText("")
        self.page_label.setStyleSheet(
            "background-color: #FFFFFF; border: 1px solid #94A3B8; padding: 0px;"
        )
        self.page_label.setPixmap(pixmap)
        self.page_label.setFixedSize(pixmap.size())
        self._container.adjustSize()
        self.scroll.verticalScrollBar().setValue(0)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._doc is not None and self._fit_width:
            self._render_current_page()

    def closeEvent(self, event) -> None:
        self._close_doc()
        super().closeEvent(event)


class TaskCompleteDialog(QDialog):
    """Modern post-task completion & one-click file download/open dialog."""

    def __init__(
        self,
        title: str,
        summary: str,
        files: list[Path],
        already_saved: bool = False,
        on_saved: object | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._source_files = [Path(p) for p in files if Path(p).is_file()]
        self._saved_files: list[Path] = list(self._source_files) if already_saved else []
        self._already_saved = already_saved
        self._on_saved = on_saved

        self.setWindowTitle(title)
        self.setMinimumWidth(500)
        self.setStyleSheet("QDialog { background-color: #F8FAFC; }")
        self._build_ui(title, summary)

    def _build_ui(self, title: str, summary: str) -> None:
        from pdf_smart_utility.core.security import format_bytes

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 16)
        root.setSpacing(14)

        # Green success header banner
        banner = QFrame()
        banner.setStyleSheet(
            "QFrame { background: qlineargradient(x1:0, y1:0, x2:1, y2:0, "
            "stop:0 #065F46, stop:1 #16A34A); border: none; }"
        )
        b_lay = QVBoxLayout(banner)
        b_lay.setContentsMargins(20, 16, 20, 16)
        b_lay.setSpacing(4)

        hdr = QLabel(f"✓  {title}")
        hdr.setStyleSheet("color: #FFFFFF; font-size: 17px; font-weight: 700; background: transparent;")
        sub = QLabel(summary)
        sub.setWordWrap(True)
        sub.setStyleSheet("color: #DCFCE7; font-size: 12.5px; background: transparent;")
        b_lay.addWidget(hdr)
        b_lay.addWidget(sub)
        root.addWidget(banner)

        # Body content
        body = QWidget()
        body_lay = QVBoxLayout(body)
        body_lay.setContentsMargins(20, 0, 20, 0)
        body_lay.setSpacing(10)

        files_lbl = QLabel(f"<b>Ready Output File(s) ({len(self._source_files)}):</b>")
        files_lbl.setStyleSheet("color: #0F172A; font-size: 12.5px;")
        body_lay.addWidget(files_lbl)

        file_list = QTableWidget(len(self._source_files), 2)
        file_list.setHorizontalHeaderLabels(["File Name", "Size"])
        file_list.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        file_list.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        file_list.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        file_list.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        file_list.verticalHeader().setVisible(False)
        file_list.setMaximumHeight(140)
        for idx, p in enumerate(self._source_files):
            sz = p.stat().st_size if p.is_file() else 0
            file_list.setItem(idx, 0, QTableWidgetItem(p.name))
            file_list.setItem(idx, 1, QTableWidgetItem(format_bytes(sz)))
        body_lay.addWidget(file_list)

        self.saved_banner = QLabel("")
        self.saved_banner.setWordWrap(True)
        self.saved_banner.setStyleSheet(
            "color: #15803D; background-color: #DCFCE7; border: 1px solid #86EFAC; "
            "border-radius: 6px; padding: 8px 10px; font-size: 12px; font-weight: 600;"
        )
        if self._already_saved and self._saved_files:
            loc = self._saved_files[0] if len(self._saved_files) == 1 else self._saved_files[0].parent
            self.saved_banner.setText(f"✓ Saved to: {loc}")
            self.saved_banner.setVisible(True)
        else:
            self.saved_banner.setVisible(False)
        body_lay.addWidget(self.saved_banner)

        # Primary Download Actions (when files are staged)
        if not self._already_saved:
            dl_row = QHBoxLayout()
            dl_row.setSpacing(8)
            self.quick_dl_btn = QPushButton("⬇  Download to Downloads Folder")
            self.quick_dl_btn.setProperty("success", True)
            self.quick_dl_btn.setMinimumHeight(38)
            self.quick_dl_btn.clicked.connect(self._download_to_downloads)

            self.save_as_btn = QPushButton("Save As / Choose Folder...")
            self.save_as_btn.setProperty("primary", True)
            self.save_as_btn.setMinimumHeight(38)
            self.save_as_btn.clicked.connect(self._save_as_or_folder)

            dl_row.addWidget(self.quick_dl_btn, 2)
            dl_row.addWidget(self.save_as_btn, 2)
            body_lay.addLayout(dl_row)

        # Open File / Open Folder / Done Row
        foot_row = QHBoxLayout()
        foot_row.setSpacing(8)

        self.open_file_btn = QPushButton("Open File")
        self.open_file_btn.setEnabled(bool(self._saved_files))
        self.open_file_btn.clicked.connect(self._open_first_file)

        self.open_folder_btn = QPushButton("Open Folder")
        self.open_folder_btn.setEnabled(bool(self._saved_files))
        self.open_folder_btn.clicked.connect(self._open_folder)

        done_btn = QPushButton("Done")
        done_btn.clicked.connect(self.accept)

        foot_row.addWidget(self.open_file_btn)
        foot_row.addWidget(self.open_folder_btn)
        foot_row.addStretch()
        foot_row.addWidget(done_btn)
        body_lay.addLayout(foot_row)

        root.addWidget(body)

    def _copy_to_folder(self, target_dir: Path) -> None:
        import shutil
        from pdf_smart_utility.core.security import resolve_safe_output_path

        target_dir.mkdir(parents=True, exist_ok=True)
        saved: list[Path] = []
        for src in self._source_files:
            dest = resolve_safe_output_path(target_dir, src.stem, src.suffix)
            shutil.copy2(src, dest)
            saved.append(dest)
        self._mark_saved(saved)

    def _download_to_downloads(self) -> None:
        dl_dir = Path.home() / "Downloads"
        if not dl_dir.is_dir():
            dl_dir = Path.home()
        self._copy_to_folder(dl_dir)

    def _save_as_or_folder(self) -> None:
        import shutil

        if len(self._source_files) == 1:
            src = self._source_files[0]
            default_dir = Path.home() / "Downloads"
            if not default_dir.is_dir():
                default_dir = Path.home()
            ext = src.suffix.lstrip(".") or "*"
            out_path, _ = QFileDialog.getSaveFileName(
                self,
                "Save Final File As",
                str(default_dir / src.name),
                f"{ext.upper()} Files (*{src.suffix});;All Files (*.*)",
            )
            if not out_path:
                return
            dest = Path(out_path)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest)
            self._mark_saved([dest])
        else:
            folder = QFileDialog.getExistingDirectory(
                self,
                "Select Folder to Save Output Files",
                str(Path.home() / "Downloads"),
            )
            if not folder:
                return
            self._copy_to_folder(Path(folder))

    def _mark_saved(self, saved: list[Path]) -> None:
        self._saved_files = saved
        loc = saved[0] if len(saved) == 1 else saved[0].parent
        self.saved_banner.setText(f"✓ Saved {len(saved)} file(s) to: {loc}")
        self.saved_banner.setVisible(True)
        self.open_file_btn.setEnabled(True)
        self.open_folder_btn.setEnabled(True)
        if callable(self._on_saved):
            try:
                self._on_saved(saved)
            except Exception:
                pass

    def _open_first_file(self) -> None:
        import os
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices

        if not self._saved_files:
            return
        target = self._saved_files[0]
        if hasattr(os, "startfile"):
            try:
                os.startfile(str(target))  # type: ignore[attr-defined]
                return
            except OSError:
                pass
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))

    def _open_folder(self) -> None:
        import os
        import subprocess
        import sys
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices

        if not self._saved_files:
            return
        target = self._saved_files[0]
        folder = target.parent
        if hasattr(os, "startfile"):
            try:
                os.startfile(str(folder))  # type: ignore[attr-defined]
                return
            except OSError:
                pass
        if sys.platform == "darwin":
            try:
                subprocess.Popen(["open", "-R", str(target)], close_fds=True)
                return
            except OSError:
                pass
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))


