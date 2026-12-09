"""PDF Separator (Split PDF) UI page – visual Range-card canvas + right Split control drawer
with manual Download to Selected Folder.
"""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

import fitz  # PyMuPDF
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from pdf_smart_utility.config import AppSettings, load_settings
from pdf_smart_utility.core.history import HistoryStore
from pdf_smart_utility.core.pdf_splitter import SplitReport
from pdf_smart_utility.core.security import format_bytes, resolve_safe_output_path, validate_pdf
from pdf_smart_utility.core.workers import SplitWorker
from pdf_smart_utility.ui.widgets import PasswordDialog, PdfDropZone, TaskCompleteDialog


class _PageThumbCard(QFrame):
    """White rounded page thumbnail card with page number caption (optionally selectable)."""

    clicked = Signal(int)  # 1-based page number

    def __init__(
        self,
        page_num: int,
        pixmap: QPixmap,
        selectable: bool = False,
        selected: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.page_num = page_num
        self._selectable = selectable
        self._selected = selected
        self.setFixedSize(166, 224)
        if selectable:
            self.setCursor(Qt.CursorShape.PointingHandCursor)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 8)
        layout.setSpacing(6)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.img_lbl = QLabel()
        self.img_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.img_lbl.setFixedSize(142, 178)
        scaled = pixmap.scaled(
            140,
            176,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self.img_lbl.setPixmap(scaled)
        self.img_lbl.setStyleSheet("background-color: #FFFFFF; border: 1px solid #E2E8F0;")

        self.num_lbl = QLabel(str(page_num))
        self.num_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.num_lbl.setStyleSheet("font-size: 12px; font-weight: 600; color: #334155;")

        layout.addWidget(self.img_lbl)
        layout.addWidget(self.num_lbl)
        self._update_style()

    def set_selected(self, selected: bool) -> None:
        self._selected = selected
        self._update_style()

    def _update_style(self) -> None:
        if self._selectable and self._selected:
            self.setStyleSheet(
                "QFrame { background-color: #FFFFFF; border: 2px solid #22C55E; border-radius: 10px; }"
            )
            self.num_lbl.setText(f"✓  {self.page_num}")
            self.num_lbl.setStyleSheet("font-size: 12px; font-weight: 700; color: #16A34A; border: none;")
        else:
            self.setStyleSheet(
                "QFrame { background-color: #FFFFFF; border: 1px solid #E2E8F0; border-radius: 10px; }"
            )
            self.num_lbl.setText(str(self.page_num))
            self.num_lbl.setStyleSheet("font-size: 12px; font-weight: 600; color: #334155; border: none;")

    def mousePressEvent(self, event) -> None:
        if self._selectable and event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.page_num)
        super().mousePressEvent(event)


class _RangeRowWidget(QFrame):
    """Single Custom Range control row: Range N + [from page | spin] [to | spin]."""

    changed = Signal()
    remove_requested = Signal(object)

    def __init__(self, index: int, start: int, end: int, max_pages: int, removable: bool) -> None:
        super().__init__()
        self.setStyleSheet("background: transparent;")
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 2, 0, 6)
        root.setSpacing(6)

        hdr = QHBoxLayout()
        self.title_lbl = QLabel(f"Range {index}")
        self.title_lbl.setStyleSheet("font-weight: 700; color: #334155; font-size: 12px;")
        hdr.addWidget(self.title_lbl)
        hdr.addStretch()
        if removable:
            rm_btn = QPushButton("×")
            rm_btn.setProperty("compact", True)
            rm_btn.setFixedSize(24, 24)
            rm_btn.setToolTip("Remove this range")
            rm_btn.clicked.connect(lambda: self.remove_requested.emit(self))
            hdr.addWidget(rm_btn)
        root.addLayout(hdr)

        inputs = QHBoxLayout()
        inputs.setSpacing(8)

        # Boxed "from page" + spinbox
        from_box = QFrame()
        from_box.setStyleSheet(
            "QFrame { background-color: #FFFFFF; border: 1px solid #CBD5E1; border-radius: 6px; }"
        )
        fb_lay = QHBoxLayout(from_box)
        fb_lay.setContentsMargins(8, 2, 4, 2)
        fb_lay.setSpacing(6)
        lbl_from = QLabel("from page")
        lbl_from.setStyleSheet("color: #64748B; font-size: 11px; border: none;")
        self.from_spin = QSpinBox()
        self.from_spin.setRange(1, max(1, max_pages))
        self.from_spin.setValue(max(1, min(start, max_pages)))
        self.from_spin.setStyleSheet("border: none; padding: 2px;")
        self.from_spin.valueChanged.connect(self._on_from_changed)
        fb_lay.addWidget(lbl_from)
        fb_lay.addWidget(self.from_spin, 1)

        # Boxed "to" + spinbox
        to_box = QFrame()
        to_box.setStyleSheet(
            "QFrame { background-color: #FFFFFF; border: 1px solid #CBD5E1; border-radius: 6px; }"
        )
        tb_lay = QHBoxLayout(to_box)
        tb_lay.setContentsMargins(8, 2, 4, 2)
        tb_lay.setSpacing(6)
        lbl_to = QLabel("to")
        lbl_to.setStyleSheet("color: #64748B; font-size: 11px; border: none;")
        self.to_spin = QSpinBox()
        self.to_spin.setRange(1, max(1, max_pages))
        self.to_spin.setValue(max(1, min(end, max_pages)))
        self.to_spin.setStyleSheet("border: none; padding: 2px;")
        self.to_spin.valueChanged.connect(self._on_to_changed)
        tb_lay.addWidget(lbl_to)
        tb_lay.addWidget(self.to_spin, 1)

        inputs.addWidget(from_box, 3)
        inputs.addWidget(to_box, 2)
        root.addLayout(inputs)

    def _on_from_changed(self, val: int) -> None:
        if val > self.to_spin.value():
            self.to_spin.blockSignals(True)
            self.to_spin.setValue(val)
            self.to_spin.blockSignals(False)
        self.changed.emit()

    def _on_to_changed(self, val: int) -> None:
        if val < self.from_spin.value():
            self.from_spin.blockSignals(True)
            self.from_spin.setValue(val)
            self.from_spin.blockSignals(False)
        self.changed.emit()

    def set_index(self, index: int) -> None:
        self.title_lbl.setText(f"Range {index}")

    def range_tuple(self) -> tuple[int, int]:
        return self.from_spin.value(), self.to_spin.value()


class PdfSplitterPage(QWidget):
    """Visual Split PDF page: left thumbnail Range canvas + right Split drawer + manual Download."""

    history_changed = Signal()

    def __init__(self, history: HistoryStore, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.history = history
        self.settings: AppSettings = load_settings()
        self.selected_file: Path | None = None
        self.password: str | None = None
        self._page_count: int = 0
        self._thumb_cache: dict[int, QPixmap] = {}
        self._doc: fitz.Document | None = None

        self._active_tab: str = "range"  # "range", "pages", "size"
        self._range_submode: str = "custom"  # "custom", "fixed"
        self._extract_submode: str = "all"  # "all", "select"
        self._selected_pages: set[int] = set()
        self._range_rows: list[_RangeRowWidget] = []

        self._worker: SplitWorker | None = None
        self._staging_dir: Path | None = None
        self._staged_files: list[Path] = []
        self._last_report: SplitReport | None = None

        self._build_ui()

    def apply_settings(self, settings: AppSettings) -> None:
        self.settings = settings

    def _cleanup_doc(self) -> None:
        if self._doc is not None:
            try:
                self._doc.close()
            except Exception:
                pass
            self._doc = None
        self._thumb_cache.clear()

    def _cleanup_staging(self) -> None:
        if self._staging_dir and self._staging_dir.exists():
            shutil.rmtree(self._staging_dir, ignore_errors=True)
        self._staging_dir = None
        self._staged_files = []
        self._last_report = None

    def _build_ui(self) -> None:
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ================= LEFT VISUAL CANVAS =================
        left_wrap = QWidget()
        left_wrap.setObjectName("SplitCanvasWrap")
        left_wrap.setStyleSheet("QWidget#SplitCanvasWrap { background-color: #F4F5F9; }")
        left_layout = QVBoxLayout(left_wrap)
        left_layout.setContentsMargins(24, 18, 24, 18)
        left_layout.setSpacing(12)

        # Top file bar (shown when PDF is loaded)
        self.top_bar = QFrame()
        self.top_bar.setStyleSheet(
            "QFrame { background-color: #FFFFFF; border: 1px solid #E2E8F0; border-radius: 8px; }"
        )
        tb_lay = QHBoxLayout(self.top_bar)
        tb_lay.setContentsMargins(14, 8, 14, 8)
        self.file_info_lbl = QLabel("No PDF loaded")
        self.file_info_lbl.setStyleSheet("font-weight: 700; color: #1E3A8A; border: none;")
        change_btn = QPushButton("Change PDF...")
        change_btn.clicked.connect(self._browse_pdf)
        tb_lay.addWidget(self.file_info_lbl, 1)
        tb_lay.addWidget(change_btn)
        self.top_bar.setVisible(False)
        left_layout.addWidget(self.top_bar)

        # Upload DropZone (shown prominently when no PDF is loaded)
        self.drop_zone = PdfDropZone(
            title="Drop a PDF File to Split",
            subtitle="Visual range preview • Custom ranges, Fixed chunks, Extract pages, or Max Size (MB) — 100% offline",
        )
        self.drop_zone.files_selected.connect(self._on_file_selected)
        left_layout.addWidget(self.drop_zone)

        # Scrollable visual range / thumbnail canvas
        self.canvas_scroll = QScrollArea()
        self.canvas_scroll.setWidgetResizable(True)
        self.canvas_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self.canvas_inner = QWidget()
        self.canvas_inner.setStyleSheet("background: transparent;")
        self.canvas_layout = QVBoxLayout(self.canvas_inner)
        self.canvas_layout.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        self.canvas_layout.setSpacing(20)
        self.canvas_layout.setContentsMargins(8, 12, 8, 18)
        self.canvas_scroll.setWidget(self.canvas_inner)
        left_layout.addWidget(self.canvas_scroll, 1)

        root.addWidget(left_wrap, 1)

        # ================= RIGHT SPLIT CONTROL DRAWER =================
        drawer = QFrame()
        drawer.setFixedWidth(360)
        drawer.setStyleSheet(
            "QFrame#SplitDrawer { background-color: #FFFFFF; border-left: 1px solid #E2E8F0; }"
        )
        drawer.setObjectName("SplitDrawer")
        d_layout = QVBoxLayout(drawer)
        d_layout.setContentsMargins(0, 0, 0, 0)
        d_layout.setSpacing(0)

        # Header "Split"
        hdr_lbl = QLabel("Split")
        hdr_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hdr_lbl.setFixedHeight(54)
        hdr_lbl.setStyleSheet(
            "font-size: 20px; font-weight: 700; color: #1E293B; "
            "border-bottom: 1px solid #E2E8F0; background-color: #FFFFFF;"
        )
        d_layout.addWidget(hdr_lbl)

        # Top 3 Mode Tabs (Range | Pages | Size)
        tabs_row = QHBoxLayout()
        tabs_row.setContentsMargins(0, 0, 0, 0)
        tabs_row.setSpacing(0)
        self.tab_range_btn = QPushButton("✓  Range")
        self.tab_pages_btn = QPushButton("Pages")
        self.tab_size_btn = QPushButton("Size")
        for btn, key in (
            (self.tab_range_btn, "range"),
            (self.tab_pages_btn, "pages"),
            (self.tab_size_btn, "size"),
        ):
            btn.setFixedHeight(58)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _c=False, k=key: self._switch_main_tab(k))
            tabs_row.addWidget(btn, 1)
        d_layout.addLayout(tabs_row)

        # Body stack
        self.drawer_stack = QStackedWidget()
        self.drawer_stack.setStyleSheet("background-color: #FFFFFF;")

        # --- TAB 0: RANGE ---
        range_tab = QWidget()
        rt_lay = QVBoxLayout(range_tab)
        rt_lay.setContentsMargins(18, 16, 18, 12)
        rt_lay.setSpacing(12)

        rm_lbl = QLabel("Range mode:")
        rm_lbl.setStyleSheet("font-weight: 700; color: #334155;")
        rt_lay.addWidget(rm_lbl)

        pill_row = QHBoxLayout()
        pill_row.setSpacing(8)
        self.pill_custom = QPushButton("Custom")
        self.pill_fixed = QPushButton("Fixed")
        for b in (self.pill_custom, self.pill_fixed):
            b.setFixedHeight(38)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
        self.pill_custom.clicked.connect(lambda: self._set_range_submode("custom"))
        self.pill_fixed.clicked.connect(lambda: self._set_range_submode("fixed"))
        pill_row.addWidget(self.pill_custom, 1)
        pill_row.addWidget(self.pill_fixed, 1)
        rt_lay.addLayout(pill_row)

        # Custom ranges container (scrollable)
        self.custom_panel = QWidget()
        cp_lay = QVBoxLayout(self.custom_panel)
        cp_lay.setContentsMargins(0, 4, 0, 0)
        cp_lay.setSpacing(10)

        self.ranges_scroll = QScrollArea()
        self.ranges_scroll.setWidgetResizable(True)
        self.ranges_scroll.setStyleSheet("QScrollArea { border: none; background: transparent; }")
        self.ranges_container = QWidget()
        self.ranges_list_layout = QVBoxLayout(self.ranges_container)
        self.ranges_list_layout.setContentsMargins(0, 0, 4, 0)
        self.ranges_list_layout.setSpacing(8)
        self.ranges_list_layout.addStretch()
        self.ranges_scroll.setWidget(self.ranges_container)
        cp_lay.addWidget(self.ranges_scroll, 1)

        self.add_range_btn = QPushButton("+ Add Range")
        self.add_range_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.add_range_btn.setFixedHeight(36)
        self.add_range_btn.setStyleSheet(
            "QPushButton { background-color: #FFFFFF; color: #DC2626; border: 1.5px solid #DC2626; "
            "border-radius: 7px; font-weight: 700; }"
            "QPushButton:hover { background-color: #FEF2F2; }"
        )
        self.add_range_btn.clicked.connect(self._add_range_row)
        cp_lay.addWidget(self.add_range_btn)

        self.merge_ranges_chk = QCheckBox("Merge all ranges in one PDF file.")
        cp_lay.addWidget(self.merge_ranges_chk)
        rt_lay.addWidget(self.custom_panel, 1)

        # Fixed range container
        self.fixed_panel = QWidget()
        fp_lay = QVBoxLayout(self.fixed_panel)
        fp_lay.setContentsMargins(0, 8, 0, 0)
        fp_lay.setSpacing(10)
        fp_row = QHBoxLayout()
        fp_row.addWidget(QLabel("Split into ranges of:"))
        self.fixed_n_spin = QSpinBox()
        self.fixed_n_spin.setRange(1, 500)
        self.fixed_n_spin.setValue(1)
        self.fixed_n_spin.setSuffix(" page(s)")
        self.fixed_n_spin.valueChanged.connect(self._refresh_visual_canvas)
        fp_row.addWidget(self.fixed_n_spin, 1)
        fp_lay.addLayout(fp_row)
        self.fixed_info_lbl = QLabel("Each chunk will be saved as a separate PDF.")
        self.fixed_info_lbl.setWordWrap(True)
        self.fixed_info_lbl.setStyleSheet(
            "background-color: #EFF6FF; color: #1E40AF; border: 1px solid #BFDBFE; "
            "border-radius: 6px; padding: 10px; font-size: 12px;"
        )
        fp_lay.addWidget(self.fixed_info_lbl)
        fp_lay.addStretch()
        self.fixed_panel.setVisible(False)
        rt_lay.addWidget(self.fixed_panel, 1)

        self.drawer_stack.addWidget(range_tab)

        # --- TAB 1: PAGES ---
        pages_tab = QWidget()
        pt_lay = QVBoxLayout(pages_tab)
        pt_lay.setContentsMargins(18, 16, 18, 12)
        pt_lay.setSpacing(12)

        em_lbl = QLabel("Extract mode:")
        em_lbl.setStyleSheet("font-weight: 700; color: #334155;")
        pt_lay.addWidget(em_lbl)

        ep_row = QHBoxLayout()
        ep_row.setSpacing(8)
        self.pill_ext_all = QPushButton("Extract all pages")
        self.pill_ext_sel = QPushButton("Select pages")
        for b in (self.pill_ext_all, self.pill_ext_sel):
            b.setFixedHeight(38)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
        self.pill_ext_all.clicked.connect(lambda: self._set_extract_submode("all"))
        self.pill_ext_sel.clicked.connect(lambda: self._set_extract_submode("select"))
        ep_row.addWidget(self.pill_ext_all, 1)
        ep_row.addWidget(self.pill_ext_sel, 1)
        pt_lay.addLayout(ep_row)

        pt_lay.addWidget(QLabel("Pages to extract (or click thumbnails):"))
        self.extract_pages_edit = QLineEdit()
        self.extract_pages_edit.setPlaceholderText("e.g. 1, 3-5")
        self.extract_pages_edit.editingFinished.connect(self._sync_selection_from_text)
        pt_lay.addWidget(self.extract_pages_edit)

        self.merge_extracted_chk = QCheckBox("Merge extracted pages into one PDF file.")
        self.merge_extracted_chk.setChecked(True)
        pt_lay.addWidget(self.merge_extracted_chk)
        pt_lay.addStretch()
        self.drawer_stack.addWidget(pages_tab)

        # --- TAB 2: SIZE ---
        size_tab = QWidget()
        st_lay = QVBoxLayout(size_tab)
        st_lay.setContentsMargins(18, 16, 18, 12)
        st_lay.setSpacing(12)

        st_lbl = QLabel("Maximum size per split PDF:")
        st_lbl.setStyleSheet("font-weight: 700; color: #334155;")
        st_lay.addWidget(st_lbl)

        self.max_size_spin = QDoubleSpinBox()
        self.max_size_spin.setRange(0.2, 200.0)
        self.max_size_spin.setSingleStep(0.5)
        self.max_size_spin.setValue(2.0)
        self.max_size_spin.setSuffix(" MB")
        st_lay.addWidget(self.max_size_spin)

        size_hint = QLabel(
            "Automatically packs consecutive pages into separate PDF files so each file stays "
            "below your target size limit (100% offline)."
        )
        size_hint.setWordWrap(True)
        size_hint.setStyleSheet(
            "background-color: #EFF6FF; color: #1E40AF; border: 1px solid #BFDBFE; "
            "border-radius: 6px; padding: 10px; font-size: 12px;"
        )
        st_lay.addWidget(size_hint)
        st_lay.addStretch()
        self.drawer_stack.addWidget(size_tab)

        d_layout.addWidget(self.drawer_stack, 1)

        # Bottom CTA Area (Progress + Split PDF + Manual Download)
        cta_box = QFrame()
        cta_box.setStyleSheet(
            "QFrame { background-color: #FFFFFF; border-top: 1px solid #E2E8F0; }"
        )
        cta_lay = QVBoxLayout(cta_box)
        cta_lay.setContentsMargins(18, 12, 18, 16)
        cta_lay.setSpacing(8)

        self.progress_bar = QProgressBar()
        self.progress_bar.setValue(0)
        self.progress_bar.setVisible(False)
        self.status_lbl = QLabel("Upload a PDF to preview ranges and split.")
        self.status_lbl.setWordWrap(True)
        self.status_lbl.setStyleSheet("color: #64748B; font-size: 12px; border: none;")
        cta_lay.addWidget(self.progress_bar)
        cta_lay.addWidget(self.status_lbl)

        self.split_btn = QPushButton("Split PDF   →")
        self.split_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.split_btn.setFixedHeight(46)
        self.split_btn.setStyleSheet(
            "QPushButton { background-color: #E53935; color: #FFFFFF; border: none; "
            "border-radius: 8px; font-size: 15px; font-weight: 700; }"
            "QPushButton:hover { background-color: #C62828; }"
            "QPushButton:disabled { background-color: #FCA5A5; color: #FFFFFF; }"
        )
        self.split_btn.clicked.connect(self._start_split)
        cta_lay.addWidget(self.split_btn)

        self.download_btn = QPushButton("Download to Selected Folder...")
        self.download_btn.setProperty("success", True)
        self.download_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.download_btn.setFixedHeight(40)
        self.download_btn.setEnabled(False)
        self.download_btn.clicked.connect(self._download_files)
        cta_lay.addWidget(self.download_btn)

        d_layout.addWidget(cta_box)
        root.addWidget(drawer)

        # Initialize tab & pill visuals
        self._switch_main_tab("range")
        self._set_range_submode("custom")
        self._set_extract_submode("all")

    # ================= TAB & MODE STYLING =================

    def _switch_main_tab(self, tab_key: str) -> None:
        self._active_tab = tab_key
        idx_map = {"range": 0, "pages": 1, "size": 2}
        self.drawer_stack.setCurrentIndex(idx_map[tab_key])

        active_css = (
            "QPushButton { background-color: #FFFFFF; color: #0F172A; font-weight: 700; "
            "border: none; border-bottom: 2px solid #FFFFFF; border-right: 1px solid #E2E8F0; border-radius: 0px; }"
        )
        inactive_css = (
            "QPushButton { background-color: #F8FAFC; color: #64748B; font-weight: 600; "
            "border: none; border-bottom: 1px solid #E2E8F0; border-right: 1px solid #E2E8F0; border-radius: 0px; }"
            "QPushButton:hover { background-color: #F1F5F9; color: #1E293B; }"
        )
        self.tab_range_btn.setText("✓  Range" if tab_key == "range" else "Range")
        self.tab_pages_btn.setText("✓  Pages" if tab_key == "pages" else "Pages")
        self.tab_size_btn.setText("✓  Size" if tab_key == "size" else "Size")

        self.tab_range_btn.setStyleSheet(active_css if tab_key == "range" else inactive_css)
        self.tab_pages_btn.setStyleSheet(active_css if tab_key == "pages" else inactive_css)
        self.tab_size_btn.setStyleSheet(active_css if tab_key == "size" else inactive_css)
        self._refresh_visual_canvas()

    def _style_pill(self, btn: QPushButton, active: bool) -> None:
        if active:
            btn.setStyleSheet(
                "QPushButton { background-color: #FFFFFF; color: #DC2626; "
                "border: 1.5px solid #DC2626; border-radius: 7px; font-weight: 700; }"
            )
        else:
            btn.setStyleSheet(
                "QPushButton { background-color: #F1F5F9; color: #475569; "
                "border: 1px solid #E2E8F0; border-radius: 7px; font-weight: 600; }"
                "QPushButton:hover { background-color: #E2E8F0; }"
            )

    def _set_range_submode(self, submode: str) -> None:
        self._range_submode = submode
        self._style_pill(self.pill_custom, submode == "custom")
        self._style_pill(self.pill_fixed, submode == "fixed")
        self.custom_panel.setVisible(submode == "custom")
        self.fixed_panel.setVisible(submode == "fixed")
        self._refresh_visual_canvas()

    def _set_extract_submode(self, submode: str) -> None:
        self._extract_submode = submode
        self._style_pill(self.pill_ext_all, submode == "all")
        self._style_pill(self.pill_ext_sel, submode == "select")
        if submode == "all" and self._page_count > 0:
            self._selected_pages = set(range(1, self._page_count + 1))
            self.extract_pages_edit.setText(f"1-{self._page_count}" if self._page_count > 1 else "1")
            self.extract_pages_edit.setEnabled(False)
        else:
            self.extract_pages_edit.setEnabled(True)
        self._refresh_visual_canvas()

    # ================= PDF LOADING & THUMBNAILS =================

    def _browse_pdf(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(self, "Select PDF File", "", "PDF Documents (*.pdf)")
        if files:
            self._on_file_selected([Path(files[0])])

    def _on_file_selected(self, paths: list[Path]) -> None:
        if not paths:
            return
        self._cleanup_staging()
        self._cleanup_doc()
        self.download_btn.setEnabled(False)
        self.progress_bar.setVisible(False)

        self.selected_file = paths[0]
        self.password = None

        rep = validate_pdf(self.selected_file)
        if rep.needs_password:
            dlg = PasswordDialog(self.selected_file.name, self)
            if not dlg.exec():
                self.status_lbl.setText("Password required to open encrypted PDF.")
                return
            self.password = dlg.password()
            rep = validate_pdf(self.selected_file, password=self.password)

        if not rep.is_valid:
            QMessageBox.critical(self, "Invalid PDF", "; ".join(rep.errors))
            return

        self._doc = fitz.open(str(self.selected_file))
        if self._doc.needs_pass and self.password:
            self._doc.authenticate(self.password)
        self._page_count = self._doc.page_count

        self.top_bar.setVisible(True)
        self.drop_zone.setVisible(False)
        self.file_info_lbl.setText(
            f"{self.selected_file.name}  •  {format_bytes(rep.file_size_bytes)}  •  {self._page_count} page(s)"
        )

        # Reset custom ranges to Range 1: 1..N
        self._clear_range_rows()
        self._add_range_row(start=1, end=self._page_count)
        self.fixed_n_spin.setMaximum(max(1, self._page_count))
        self._selected_pages = set(range(1, self._page_count + 1))
        self.extract_pages_edit.setText(f"1-{self._page_count}" if self._page_count > 1 else "1")

        self.status_lbl.setText("Configure your split options and click 'Split PDF'.")
        self._refresh_visual_canvas()

    def _get_thumbnail(self, page_num: int) -> QPixmap:
        if page_num in self._thumb_cache:
            return self._thumb_cache[page_num]
        if self._doc is None or not (1 <= page_num <= self._page_count):
            return QPixmap()
        page = self._doc.load_page(page_num - 1)
        scale = min(1.0, 220.0 / max(1.0, max(page.rect.width, page.rect.height)))
        pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), colorspace=fitz.csRGB, alpha=False)
        pm = QPixmap()
        pm.loadFromData(pix.tobytes("png"), "PNG")
        self._thumb_cache[page_num] = pm
        return pm

    # ================= RANGE ROWS MANAGEMENT =================

    def _clear_range_rows(self) -> None:
        for row in self._range_rows:
            self.ranges_list_layout.removeWidget(row)
            row.deleteLater()
        self._range_rows.clear()

    def _add_range_row(self, start: int | None = None, end: int | None = None) -> None:
        max_p = max(1, self._page_count)
        if start is None or end is None:
            if self._range_rows:
                prev_end = self._range_rows[-1].range_tuple()[1]
                start = min(max_p, prev_end + 1)
                end = max_p
            else:
                start, end = 1, max_p
        idx = len(self._range_rows) + 1
        row = _RangeRowWidget(idx, start, end, max_p, removable=(idx > 1))
        row.changed.connect(self._refresh_visual_canvas)
        row.remove_requested.connect(self._remove_range_row)
        self._range_rows.append(row)
        # Insert before the trailing stretch
        self.ranges_list_layout.insertWidget(self.ranges_list_layout.count() - 1, row)
        self._refresh_visual_canvas()

    def _remove_range_row(self, row: _RangeRowWidget) -> None:
        if row in self._range_rows and len(self._range_rows) > 1:
            self._range_rows.remove(row)
            self.ranges_list_layout.removeWidget(row)
            row.deleteLater()
            for i, r in enumerate(self._range_rows, start=1):
                r.set_index(i)
            self._refresh_visual_canvas()

    # ================= VISUAL CANVAS RENDERING =================

    def _clear_canvas_widgets(self) -> None:
        while self.canvas_layout.count():
            item = self.canvas_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

    def _build_dashed_range_card(self, title: str, start_p: int, end_p: int) -> QWidget:
        wrapper = QWidget()
        wrapper.setStyleSheet("background: transparent;")
        w_lay = QVBoxLayout(wrapper)
        w_lay.setContentsMargins(0, 0, 0, 0)
        w_lay.setSpacing(6)
        w_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)

        lbl = QLabel(title)
        lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl.setStyleSheet("font-size: 13px; font-weight: 600; color: #334155;")
        w_lay.addWidget(lbl)

        dashed = QFrame()
        dashed.setStyleSheet(
            "QFrame { background-color: transparent; border: 1.5px dashed #94A3B8; border-radius: 10px; }"
        )
        d_lay = QHBoxLayout(dashed)
        d_lay.setContentsMargins(18, 16, 18, 16)
        d_lay.setSpacing(14)
        d_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)

        d_lay.addWidget(_PageThumbCard(start_p, self._get_thumbnail(start_p)))
        if end_p > start_p:
            if end_p - start_p >= 1:
                dots = QLabel("...")
                dots.setStyleSheet("font-size: 22px; font-weight: 700; color: #475569; border: none;")
                d_lay.addWidget(dots)
            d_lay.addWidget(_PageThumbCard(end_p, self._get_thumbnail(end_p)))

        w_lay.addWidget(dashed)
        return wrapper

    def _refresh_visual_canvas(self) -> None:
        self._clear_canvas_widgets()
        if self._doc is None or self._page_count <= 0:
            return

        if self._active_tab == "range":
            if self._range_submode == "custom":
                for idx, row in enumerate(self._range_rows, start=1):
                    s, e = row.range_tuple()
                    self.canvas_layout.addWidget(self._build_dashed_range_card(f"Range {idx}", s, e))
            else:
                step = max(1, self.fixed_n_spin.value())
                total_ranges = (self._page_count + step - 1) // step
                self.fixed_info_lbl.setText(
                    f"This PDF will be split into {total_ranges} file(s) of up to {step} page(s) each."
                )
                # Render up to 12 preview range cards to stay ultra-fast on 200-page PDFs
                preview_limit = min(total_ranges, 12)
                for idx in range(preview_limit):
                    s = idx * step + 1
                    e = min(self._page_count, (idx + 1) * step)
                    self.canvas_layout.addWidget(self._build_dashed_range_card(f"Range {idx + 1}", s, e))
                if total_ranges > preview_limit:
                    more = QLabel(f"+ {total_ranges - preview_limit} more range(s) will also be created")
                    more.setStyleSheet("color: #64748B; font-weight: 600;")
                    self.canvas_layout.addWidget(more)

        elif self._active_tab == "pages":
            grid_wrap = QWidget()
            grid = QGridLayout(grid_wrap)
            grid.setSpacing(14)
            # Show up to first 40 thumbnails cleanly
            show_count = min(self._page_count, 40)
            cols = 3
            for i in range(show_count):
                p_num = i + 1
                card = _PageThumbCard(
                    p_num,
                    self._get_thumbnail(p_num),
                    selectable=True,
                    selected=(p_num in self._selected_pages),
                )
                card.clicked.connect(self._toggle_page_thumbnail)
                grid.addWidget(card, i // cols, i % cols)
            self.canvas_layout.addWidget(grid_wrap)
            if self._page_count > show_count:
                note = QLabel(
                    f"Showing first {show_count} of {self._page_count} pages. "
                    "Use 'Pages to extract' on the right to select any page up to the end."
                )
                note.setStyleSheet("color: #64748B; font-size: 12px;")
                self.canvas_layout.addWidget(note)

        else:  # size mode
            self.canvas_layout.addWidget(
                self._build_dashed_range_card(
                    f"Split by Max Size ({self.max_size_spin.value():.1f} MB per PDF)",
                    1,
                    self._page_count,
                )
            )

    def _toggle_page_thumbnail(self, page_num: int) -> None:
        if self._extract_submode == "all":
            self._set_extract_submode("select")
        if page_num in self._selected_pages:
            self._selected_pages.discard(page_num)
        else:
            self._selected_pages.add(page_num)
        self.extract_pages_edit.setText(", ".join(str(p) for p in sorted(self._selected_pages)))
        self._refresh_visual_canvas()

    def _sync_selection_from_text(self) -> None:
        from pdf_smart_utility.core.security import parse_page_selection

        try:
            idxs = parse_page_selection(self.extract_pages_edit.text(), self._page_count)
            self._selected_pages = {i + 1 for i in idxs}
            self._refresh_visual_canvas()
        except ValueError:
            pass

    # ================= SPLIT EXECUTION & MANUAL DOWNLOAD =================

    def _start_split(self) -> None:
        if self.selected_file is None:
            QMessageBox.warning(self, "No PDF Selected", "Please upload a PDF file first.")
            return

        self._cleanup_staging()
        self._staging_dir = Path(tempfile.mkdtemp(prefix="pdfsmart_split_"))

        mode = "ranges"
        every_n = 1
        ranges_text = ""
        merge_all = False
        max_size_mb = float(self.max_size_spin.value())

        if self._active_tab == "range":
            if self._range_submode == "custom":
                mode = "ranges"
                parts = [f"{s}-{e}" if s != e else f"{s}" for s, e in (r.range_tuple() for r in self._range_rows)]
                ranges_text = ", ".join(parts)
                merge_all = self.merge_ranges_chk.isChecked()
            else:
                mode = "every_n"
                every_n = self.fixed_n_spin.value()
        elif self._active_tab == "pages":
            if self._extract_submode == "all":
                if self.merge_extracted_chk.isChecked():
                    mode = "extract_single"
                    ranges_text = "all"
                else:
                    mode = "every_n"
                    every_n = 1
            else:
                ranges_text = self.extract_pages_edit.text().strip()
                if not ranges_text:
                    QMessageBox.warning(self, "No Pages Selected", "Please select at least one page to extract.")
                    return
                mode = "extract_single" if self.merge_extracted_chk.isChecked() else "ranges"
        else:
            mode = "max_size"

        self.split_btn.setEnabled(False)
        self.download_btn.setEnabled(False)
        self.progress_bar.setVisible(True)
        self.progress_bar.setValue(0)
        self.status_lbl.setText("Splitting PDF locally...")

        self._worker = SplitWorker(
            pdf_path=self.selected_file,
            output_dir=self._staging_dir,
            mode=mode,
            every_n=every_n,
            ranges_text=ranges_text,
            max_size_mb=max_size_mb,
            merge_all=merge_all,
            password=self.password,
        )
        self._worker.progress.connect(
            lambda c, t, m: (self.progress_bar.setValue(int(c / max(1, t) * 100)), self.status_lbl.setText(m))
        )
        self._worker.finished_report.connect(self._on_finished)
        self._worker.password_required.connect(self._on_password_required)
        self._worker.error_occurred.connect(self._on_error)
        self._worker.start()

    def _on_password_required(self, file_path: str) -> None:
        self.split_btn.setEnabled(True)
        dlg = PasswordDialog(Path(file_path).name, self)
        if dlg.exec():
            self.password = dlg.password()
            self._start_split()

    def _on_error(self, message: str) -> None:
        self.split_btn.setEnabled(True)
        self.progress_bar.setVisible(False)
        self.status_lbl.setText(f"Error: {message}")
        QMessageBox.critical(self, "Split Error", message)

    def _on_finished(self, report: SplitReport) -> None:
        self.split_btn.setEnabled(True)
        self.progress_bar.setValue(100)
        self._last_report = report
        self._staged_files = list(report.output_files)
        self.download_btn.setEnabled(len(self._staged_files) > 0)
        self.status_lbl.setText(
            f"Ready! Prepared {len(self._staged_files)} verified PDF file(s) in {report.processing_seconds:.2f}s."
        )
        if self._staged_files:
            def _record_saved(saved_paths: list[Path]) -> None:
                if not saved_paths:
                    return
                total_out = sum(p.stat().st_size for p in saved_paths if p.is_file())
                self.history.add_record(
                    file_name=report.source_file.name,
                    original_size_bytes=(
                        report.source_file.stat().st_size if report.source_file.is_file() else 0
                    ),
                    output_size_bytes=total_out,
                    processing_type="PDF Split",
                    status="Success",
                    output_location=str(saved_paths[0].parent),
                    details=f"Downloaded {len(saved_paths)} split PDF(s)",
                )
                self.history_changed.emit()

            TaskCompleteDialog(
                title="PDF Split Completed",
                summary=f"Created {len(self._staged_files)} split PDF file(s) in {report.processing_seconds:.2f}s.",
                files=list(self._staged_files),
                already_saved=False,
                on_saved=_record_saved,
                parent=self,
            ).exec()

    def _download_files(self) -> None:
        if not self._staged_files or self._last_report is None:
            return
        start_dir = self.settings.default_output_dir or (
            str(self.selected_file.parent) if self.selected_file else ""
        )
        target_dir_text = QFileDialog.getExistingDirectory(
            self, "Select Folder to Download Split PDFs", start_dir
        )
        if not target_dir_text:
            return

        target_dir = Path(target_dir_text)
        target_dir.mkdir(parents=True, exist_ok=True)
        saved_paths: list[Path] = []
        total_out = 0

        for staged in self._staged_files:
            if not staged.is_file():
                continue
            dest = resolve_safe_output_path(
                target_dir,
                staged.stem,
                ".pdf",
                avoid_overwrite_of=self.selected_file,
            )
            shutil.copy2(staged, dest)
            saved_paths.append(dest)
            total_out += dest.stat().st_size

        self.history.add_record(
            file_name=self._last_report.source_file.name,
            original_size_bytes=(
                self._last_report.source_file.stat().st_size
                if self._last_report.source_file.is_file()
                else 0
            ),
            output_size_bytes=total_out,
            processing_type="PDF Split",
            status="Success",
            output_location=str(target_dir),
            details=f"Downloaded {len(saved_paths)} split PDF(s)",
        )
        self.history_changed.emit()
        self.status_lbl.setText(f"Saved {len(saved_paths)} PDF file(s) to: {target_dir}")
        QMessageBox.information(
            self,
            "Download Complete",
            f"Saved {len(saved_paths)} split PDF file(s) to:\n{target_dir}",
        )

    def closeEvent(self, event) -> None:
        self._cleanup_staging()
        self._cleanup_doc()
        super().closeEvent(event)
