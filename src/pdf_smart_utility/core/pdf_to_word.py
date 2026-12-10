"""Offline PDF to Word (.docx) converter.

Uses PyMuPDF + python-docx + local table extraction + offline Tesseract OCR fallback
for scanned pages.
- Preserves portrait/landscape orientation
- Preserves headings, paragraphs, bold/italic styling, and font sizes
- Converts detected PDF tables into native editable Word tables
- Optionally embeds raster images from PDF pages
- Automatically runs offline Tesseract OCR on scanned pages
- Verifies the generated .docx opens cleanly
"""

from __future__ import annotations

import io
import re
import statistics
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import fitz  # PyMuPDF
from docx import Document
from docx.enum.section import WD_ORIENT
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls
from docx.shared import Inches, Pt, RGBColor
from PIL import Image

from pdf_smart_utility.config import find_tesseract_executable
from pdf_smart_utility.core.models import ExtractionOptions
from pdf_smart_utility.core.ocr_engine import (
    OCREngineError,
    _words_to_clustered_table,
    deskew_image,
    detect_best_scan_rotation,
    enhance_for_ocr,
    extract_scanned_page_content,
    rotate_image_90,
)
from pdf_smart_utility.core.pdf_extractor import (
    detect_text_rotation_delta,
    is_likely_tabular_matrix,
    is_scanned_page,
)
from pdf_smart_utility.core.security import (
    PasswordRequiredError,
    SecurityError,
    parse_page_selection,
    run_safe_subprocess,
    safe_temp_dir,
    validate_pdf,
)


@dataclass
class WordConversionReport:
    source_file: Path
    output_file: Path | None
    pages_converted: int
    tables_converted: int
    ocr_pages_count: int
    processing_seconds: float
    verified_openable: bool
    success: bool = True
    error_message: str = ""
    warnings: list[str] = field(default_factory=list)


def _rect_overlaps_any(rect: tuple[float, float, float, float], boxes: list[tuple[float, float, float, float]]) -> bool:
    x0, y0, x1, y1 = rect
    cx = (x0 + x1) / 2.0
    cy = (y0 + y1) / 2.0
    for bx0, by0, bx1, by1 in boxes:
        if bx0 - 4 <= cx <= bx1 + 4 and by0 - 4 <= cy <= by1 + 4:
            return True
    return False


def _ensure_landscape_for_wide_table(doc: Document, num_cols: int) -> None:
    """Switch current section to Landscape with 0.45-inch margins for wide tables (>= 7 columns)."""
    if num_cols < 7:
        return
    sec = doc.sections[-1]
    if sec.orientation != WD_ORIENT.LANDSCAPE:
        sec.orientation = WD_ORIENT.LANDSCAPE
        if sec.page_width < sec.page_height:
            sec.page_width, sec.page_height = sec.page_height, sec.page_width
        sec.left_margin = Inches(0.45)
        sec.right_margin = Inches(0.45)
        sec.top_margin = Inches(0.5)
        sec.bottom_margin = Inches(0.5)


def _add_word_table(
    doc: Document,
    rows_2d: list[list[str]],
    col_widths_px: list[int] | None = None,
) -> None:
    if not rows_2d:
        return
    max_cols = max(len(r) for r in rows_2d)
    if max_cols == 0:
        return

    _ensure_landscape_for_wide_table(doc, max_cols)

    tbl = doc.add_table(rows=len(rows_2d), cols=max_cols)
    tbl.style = "Table Grid"
    tbl.alignment = WD_TABLE_ALIGNMENT.CENTER

    col_widths_in: list[float] | None = None
    if col_widths_px and len(col_widths_px) == max_cols and sum(col_widths_px) > 0:
        sec = doc.sections[-1]
        usable_in = (sec.page_width - sec.left_margin - sec.right_margin) / 914400.0
        total_px = float(sum(col_widths_px))
        col_widths_in = [max(0.45, usable_in * (w / total_px)) for w in col_widths_px]
        tbl.autofit = False
    else:
        tbl.autofit = True

    font_pt = Pt(8.5) if max_cols >= 7 else Pt(9.5)

    for r_idx, row in enumerate(rows_2d):
        for c_idx in range(max_cols):
            val = row[c_idx] if c_idx < len(row) else ""
            cell = tbl.cell(r_idx, c_idx)
            if col_widths_in is not None:
                cell.width = Inches(col_widths_in[c_idx])
            cell.text = ""
            p = cell.paragraphs[0]
            p.paragraph_format.space_before = Pt(1)
            p.paragraph_format.space_after = Pt(1)
            run = p.add_run(val)
            run.font.size = font_pt
            if r_idx == 0:
                run.bold = True
                run.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
                try:
                    shading = parse_xml(f'<w:shd {nsdecls("w")} w:fill="1E3A8A"/>')
                    cell._tc.get_or_add_tcPr().append(shading)
                except Exception:
                    pass


def _ocr_plain_text(page: fitz.Page, dpi: int = 260, auto_deskew: bool = True) -> str:
    """Run offline Tesseract OCR on a scanned page (with 4-way auto-rotation) and return plain text."""
    import cv2
    import numpy as np

    exe, tessdata = find_tesseract_executable()
    if exe is None:
        raise OCREngineError("Offline Tesseract OCR not found.")

    pix = page.get_pixmap(dpi=max(220, min(300, dpi)), colorspace=fitz.csRGB, alpha=False)
    img_rgb = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    bgr = cv2.cvtColor(np.array(img_rgb), cv2.COLOR_RGB2BGR)

    with safe_temp_dir("pdfsmart_wocr_") as tmp_dir:
        best_rot = detect_best_scan_rotation(bgr, tmp_dir, exe, tessdata)
        if best_rot:
            bgr = rotate_image_90(bgr, best_rot)
        if auto_deskew:
            bgr, _ = deskew_image(bgr)
        enhanced = enhance_for_ocr(bgr)
        img_path = tmp_dir / "scan.png"
        cv2.imwrite(str(img_path), enhanced)
        env = None
        if tessdata is not None:
            import os

            env = os.environ.copy()
            env["TESSDATA_PREFIX"] = str(tessdata)
        proc = run_safe_subprocess(
            [str(exe), str(img_path), "stdout", "-l", "eng", "--psm", "3"],
            timeout_seconds=120,
            env=env,
        )
        if proc.returncode != 0:
            raise OCREngineError("Tesseract OCR failed on scanned page.")
        return proc.stdout.decode("utf-8", errors="ignore").strip()


_LIST_MARKER_RE = re.compile(r"^(?:[a-zA-Z]\)|[0-9]+[.)]|[-•●▪])\s+")
_HEADING_PREFIX_RE = re.compile(
    r"^(?:[A-Z]\.\s+|Sub:|Enclo:|Name of Department:|URGENT\b|Annexure[- ]?\d*|GOVERNMENT OF|OFFICE OF|DISPUR\b|U\.O\.\s*No|Date:|Sd/-|Additional Chief)",
    re.IGNORECASE,
)


def _group_ocr_words_to_paragraphs(
    words: list[dict],
    img_width: int,
) -> list[tuple[float, dict]]:
    """Group OCR words into visual lines and paragraphs with alignment, list indent, and font size."""
    if not words:
        return []

    heights = [float(w.get("h") or (w["y1"] - w["y0"])) for w in words if (w["y1"] - w["y0"]) > 4]
    median_h = statistics.median(heights) if heights else 24.0
    line_tol = max(8.0, median_h * 0.55)

    sorted_words = sorted(words, key=lambda w: (w["cy"], w["x0"]))
    lines: list[list[dict]] = []
    for w in sorted_words:
        if not lines:
            lines.append([w])
            continue
        prev_cy = statistics.mean(item["cy"] for item in lines[-1])
        if abs(w["cy"] - prev_cy) <= line_tol:
            lines[-1].append(w)
        else:
            lines.append([w])

    visual_lines: list[dict] = []
    for line_words in lines:
        line_words.sort(key=lambda w: w["x0"])
        text = " ".join(w["text"] for w in line_words).strip()
        if not text:
            continue
        x0 = min(w["x0"] for w in line_words)
        x1 = max(w["x1"] for w in line_words)
        y0 = min(w["y0"] for w in line_words)
        y1 = max(w["y1"] for w in line_words)
        line_h = statistics.median([float(w.get("h") or (w["y1"] - w["y0"])) for w in line_words])

        center = (x0 + x1) / 2.0
        width = x1 - x0
        if x0 > img_width * 0.45 and x1 > img_width * 0.68:
            align = WD_ALIGN_PARAGRAPH.RIGHT
        elif (
            abs(center - img_width / 2.0) < img_width * 0.08
            and x0 > img_width * 0.14
            and width < img_width * 0.72
        ):
            align = WD_ALIGN_PARAGRAPH.CENTER
        else:
            align = WD_ALIGN_PARAGRAPH.LEFT

        visual_lines.append(
            {
                "text": text,
                "x0": x0,
                "x1": x1,
                "y0": y0,
                "y1": y1,
                "h": line_h,
                "align": align,
            }
        )

    if not visual_lines:
        return []

    paragraphs: list[tuple[float, dict]] = []
    cur_group: list[dict] = [visual_lines[0]]

    def _flush(group: list[dict]) -> None:
        full_text = " ".join(ln["text"] for ln in group).strip()
        if not full_text:
            return
        avg_h = statistics.mean(ln["h"] for ln in group)
        font_pt = round(max(9.0, min(16.0, 11.0 * (avg_h / median_h))), 1)
        align = group[0]["align"]
        is_list = bool(_LIST_MARKER_RE.match(full_text))
        is_heading = (
            align == WD_ALIGN_PARAGRAPH.CENTER
            or bool(_HEADING_PREFIX_RE.match(full_text))
            or (len(group) == 1 and align == WD_ALIGN_PARAGRAPH.RIGHT)
        )
        paragraphs.append(
            (
                float(group[0]["y0"]),
                {
                    "text": full_text,
                    "align": align,
                    "font_pt": font_pt,
                    "bold": is_heading,
                    "indent": is_list,
                },
            )
        )

    for ln in visual_lines[1:]:
        prev = cur_group[-1]
        v_gap = ln["y0"] - prev["y1"]
        starts_new = (
            ln["align"] != prev["align"]
            or v_gap > median_h * 0.85
            or bool(_LIST_MARKER_RE.match(ln["text"]))
            or bool(_HEADING_PREFIX_RE.match(ln["text"]))
            or (prev["x1"] < img_width * 0.70 and v_gap > median_h * 0.25)
        )
        if starts_new:
            _flush(cur_group)
            cur_group = [ln]
        else:
            cur_group.append(ln)
    _flush(cur_group)
    return paragraphs


def _add_scanned_paragraph(word_doc: Document, p_info: dict) -> None:
    para = word_doc.add_paragraph()
    para.alignment = p_info["align"]
    para.paragraph_format.space_before = Pt(2)
    para.paragraph_format.space_after = Pt(4)
    if p_info["indent"]:
        para.paragraph_format.left_indent = Inches(0.35)
    run = para.add_run(p_info["text"])
    run.font.size = Pt(p_info["font_pt"])
    if p_info["bold"]:
        run.bold = True


def convert_pdf_to_word(
    pdf_path: str | Path,
    output_path: str | Path,
    page_selection: str = "all",
    include_images: bool = True,
    auto_ocr_scans: bool = True,
    ocr_dpi: int = 220,
    password: str | None = None,
    progress_callback: Callable[[int, int, str], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> WordConversionReport:
    """Convert a PDF document into an editable .docx Word file completely offline."""
    start_ts = time.perf_counter()
    source = Path(pdf_path)
    out_path = Path(output_path)

    sec = validate_pdf(source, password=password)
    if sec.needs_password:
        raise PasswordRequiredError(sec.errors[0] if sec.errors else "PDF requires a password.")
    if not sec.is_valid:
        raise SecurityError("; ".join(sec.errors) or "Invalid PDF file.")

    warnings = list(sec.warnings)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    word_doc = Document()
    # Set clean compact margins so 1-page letters fit without spilling onto page 2
    first_section = word_doc.sections[0]
    first_section.top_margin = Inches(0.55)
    first_section.bottom_margin = Inches(0.55)
    first_section.left_margin = Inches(0.7)
    first_section.right_margin = Inches(0.7)

    tables_converted = 0
    ocr_pages = 0
    pages_done = 0

    pdf_doc = fitz.open(str(source))
    try:
        if pdf_doc.needs_pass and password:
            pdf_doc.authenticate(password)

        page_indices = parse_page_selection(page_selection, pdf_doc.page_count)
        total = len(page_indices)

        # Match first page orientation
        if page_indices:
            p0 = pdf_doc.load_page(page_indices[0])
            if p0.rect.width > p0.rect.height:
                first_section.orientation = WD_ORIENT.LANDSCAPE
                first_section.page_width, first_section.page_height = (
                    first_section.page_height,
                    first_section.page_width,
                )

        for step, p_idx in enumerate(page_indices, start=1):
            if cancel_check and cancel_check():
                warnings.append("PDF to Word conversion cancelled by user.")
                break

            page_num = p_idx + 1
            if progress_callback:
                progress_callback(step - 1, total, f"Converting page {page_num} of {pdf_doc.page_count}...")

            if step > 1:
                word_doc.add_page_break()

            page = pdf_doc.load_page(p_idx)
            scanned = auto_ocr_scans and is_scanned_page(page)

            if scanned:
                ocr_pages += 1
                try:
                    content = extract_scanned_page_content(
                        page,
                        ocr_dpi=max(260, ocr_dpi),
                        auto_rotate=True,
                        auto_deskew=True,
                    )
                    scan_items: list[tuple[float, str, object]] = []

                    if content.tables:
                        for tbl_reg in content.tables:
                            matrix = [tbl_reg.headers] + [
                                [c.value for c in row] for row in tbl_reg.rows
                            ]
                            scan_items.append(
                                (float(tbl_reg.bbox[1]), "table", (matrix, tbl_reg.col_widths_px))
                            )
                        for y_pos, p_info in _group_ocr_words_to_paragraphs(
                            content.text_words, content.image_width
                        ):
                            scan_items.append((y_pos, "para", p_info))
                    else:
                        # Check if OCR output is gibberish due to non-English script (e.g. Assamese/Hindi without traineddata)
                        confs = [float(w["conf"]) for w in content.text_words if w.get("conf") is not None]
                        avg_conf = (sum(confs) / len(confs)) if confs else 0.0
                        if len(content.text_words) >= 8 and avg_conf < 48.0:
                            pix = page.get_pixmap(dpi=200, colorspace=fitz.csRGB, alpha=False)
                            png_bytes = pix.tobytes("png")
                            sec = word_doc.sections[-1]
                            usable_w = (sec.page_width - sec.left_margin - sec.right_margin) / 914400.0
                            p_img = word_doc.add_paragraph()
                            p_img.alignment = WD_ALIGN_PARAGRAPH.CENTER
                            p_img.add_run().add_picture(io.BytesIO(png_bytes), width=Inches(min(6.8, usable_w)))
                            warnings.append(
                                f"Page {page_num} has low-confidence OCR ({avg_conf:.0f}%, likely non-English script); "
                                "embedded upright page image instead of garbled text."
                            )
                            pages_done += 1
                            if progress_callback:
                                progress_callback(step, total, f"Embedded scanned page {page_num}")
                            continue

                        # No bordered tables: only treat as borderless table if clearly >= 3 columns of tabular data
                        clustered = _words_to_clustered_table(content.text_words)
                        raw_matrix = [[c.value for c in row] for row in clustered] if clustered else []
                        max_cols = max((len(r) for r in raw_matrix), default=0)
                        dense_rows = sum(
                            1 for r in raw_matrix if sum(1 for c in r if c.strip()) >= 3
                        )
                        if (
                            max_cols >= 3
                            and len(raw_matrix) >= 3
                            and dense_rows >= max(2, len(raw_matrix) // 2)
                            and is_likely_tabular_matrix(raw_matrix, has_grid_lines=False)
                        ):
                            scan_items.append((0.0, "table", (raw_matrix, None)))
                        else:
                            for y_pos, p_info in _group_ocr_words_to_paragraphs(
                                content.text_words, content.image_width
                            ):
                                scan_items.append((y_pos, "para", p_info))

                    scan_items.sort(key=lambda it: it[0])
                    for _y, kind, payload in scan_items:
                        if kind == "table":
                            matrix, col_widths_px = payload  # type: ignore[misc]
                            _add_word_table(word_doc, matrix, col_widths_px=col_widths_px)
                            tables_converted += 1
                        else:
                            _add_scanned_paragraph(word_doc, payload)  # type: ignore[arg-type]
                except OCREngineError as exc:
                    warnings.append(f"Page {page_num} OCR skipped: {exc}")
                pages_done += 1
                if progress_callback:
                    progress_callback(step, total, f"Converted scanned page {page_num}")
                continue

            # Digital page: detect tables first so we don't duplicate table text as plain paragraphs
            table_boxes: list[tuple[float, float, float, float]] = []
            items_by_y: list[tuple[float, str, object]] = []
            page_w = float(page.rect.width)
            sec = word_doc.sections[-1]
            left_margin_pt = (sec.left_margin / 914400.0) * 72.0

            try:
                finder = page.find_tables()
                for tbl in finder.tables:
                    raw = tbl.extract()
                    cleaned_rows = [
                        [("" if c is None else " ".join(str(c).splitlines()).strip()) for c in r]
                        for r in raw
                        if any(c is not None and str(c).strip() for c in r)
                    ]
                    if cleaned_rows and max(len(r) for r in cleaned_rows) >= 2:
                        bbox = tuple(tbl.bbox)
                        table_boxes.append(bbox)
                        items_by_y.append((bbox[1], "table", cleaned_rows))
            except Exception:
                pass

            # Extract text lines and image blocks outside table regions
            raw_lines: list[dict] = []
            text_dict = page.get_text("dict")
            for block in text_dict.get("blocks", []):
                b_type = block.get("type")
                bbox = tuple(block.get("bbox", (0, 0, 0, 0)))
                if b_type == 0:  # text block
                    if _rect_overlaps_any(bbox, table_boxes):
                        continue
                    for line in block.get("lines", []):
                        spans = [s for s in line.get("spans", []) if s.get("text", "")]
                        if not spans:
                            continue
                        lb = tuple(line.get("bbox", bbox))
                        raw_lines.append({"bbox": lb, "spans": spans})
                elif b_type == 1 and include_images:  # image block
                    img_bytes = block.get("image")
                    if img_bytes and len(img_bytes) > 64:
                        items_by_y.append((bbox[1], "image", bbox))

            # Group text lines that share the same horizontal row (e.g., "From :   Under Secretary...")
            raw_lines.sort(key=lambda ln: (ln["bbox"][1], ln["bbox"][0]))
            row_groups: list[list[dict]] = []
            for ln in raw_lines:
                if not row_groups:
                    row_groups.append([ln])
                    continue
                prev_y0 = row_groups[-1][0]["bbox"][1]
                if abs(ln["bbox"][1] - prev_y0) <= 4.5:
                    row_groups[-1].append(ln)
                else:
                    row_groups.append([ln])

            for rg in row_groups:
                rg.sort(key=lambda ln: ln["bbox"][0])
                items_by_y.append((rg[0]["bbox"][1], "text_row", rg))

            # Sort all page elements top-to-bottom in natural reading order
            items_by_y.sort(key=lambda it: it[0])

            def _add_spans_to_para(para, spans: list[dict]) -> None:
                for span in spans:
                    txt = span.get("text", "")
                    if not txt:
                        continue
                    run = para.add_run(txt)
                    size = float(span.get("size", 11.0))
                    run.font.size = Pt(max(7.0, min(36.0, size)))
                    flags = int(span.get("flags", 0))
                    if flags & 16:  # bold
                        run.bold = True
                    if flags & 2:  # italic
                        run.italic = True
                    color_int = span.get("color", 0)
                    if isinstance(color_int, int) and color_int > 0:
                        r = (color_int >> 16) & 0xFF
                        g = (color_int >> 8) & 0xFF
                        b = color_int & 0xFF
                        run.font.color.rgb = RGBColor(r, g, b)

            for _y, kind, payload in items_by_y:
                if kind == "table":
                    _add_word_table(word_doc, payload)  # type: ignore[arg-type]
                    tables_converted += 1
                elif kind == "text_row":
                    rg = payload  # type: ignore[assignment]
                    para = word_doc.add_paragraph()
                    para.paragraph_format.space_before = Pt(0)
                    para.paragraph_format.space_after = Pt(2)
                    first_bbox = rg[0]["bbox"]
                    x0, _y0, x1, _y1 = first_bbox
                    center = (x0 + x1) / 2.0
                    width = x1 - x0

                    if len(rg) == 1:
                        if (
                            abs(center - page_w / 2.0) <= page_w * 0.065
                            and x0 > page_w * 0.14
                            and width < page_w * 0.74
                        ):
                            para.alignment = WD_ALIGN_PARAGRAPH.CENTER
                        elif x0 > page_w * 0.45 and x1 > page_w * 0.75:
                            para.alignment = WD_ALIGN_PARAGRAPH.RIGHT
                        elif x0 > left_margin_pt + 10.0:
                            para.paragraph_format.left_indent = Inches((x0 - left_margin_pt) / 72.0)
                        _add_spans_to_para(para, rg[0]["spans"])
                    else:
                        if x0 > left_margin_pt + 10.0:
                            para.paragraph_format.left_indent = Inches((x0 - left_margin_pt) / 72.0)
                        for idx_ln, ln in enumerate(rg):
                            if idx_ln > 0:
                                tab_pos_in = max(0.2, (ln["bbox"][0] - left_margin_pt) / 72.0)
                                para.paragraph_format.tab_stops.add_tab_stop(Inches(tab_pos_in))
                                para.add_run("\t")
                            _add_spans_to_para(para, ln["spans"])
                elif kind == "image":
                    bbox = payload  # type: ignore[assignment]
                    try:
                        # Render clip via PyMuPDF so alpha/soft-masks composite cleanly on white (no black boxes)
                        clip_rect = fitz.Rect(bbox)
                        pix = page.get_pixmap(clip=clip_rect, dpi=200, colorspace=fitz.csRGB, alpha=False)
                        png_bytes = pix.tobytes("png")
                        width_in = min(6.2, max(0.35, (bbox[2] - bbox[0]) / 72.0))
                        p_img = word_doc.add_paragraph()
                        p_img.paragraph_format.space_before = Pt(1)
                        p_img.paragraph_format.space_after = Pt(2)
                        ix0, _, ix1, _ = bbox
                        icenter = (ix0 + ix1) / 2.0
                        if abs(icenter - page_w / 2.0) <= page_w * 0.08 and (ix1 - ix0) < page_w * 0.65:
                            p_img.alignment = WD_ALIGN_PARAGRAPH.CENTER
                        elif ix0 > page_w * 0.45:
                            p_img.paragraph_format.left_indent = Inches(max(0.0, (ix0 - left_margin_pt) / 72.0))
                        p_img.add_run().add_picture(io.BytesIO(png_bytes), width=Inches(width_in))
                    except Exception:
                        pass

            pages_done += 1
            if progress_callback:
                progress_callback(step, total, f"Converted page {page_num} of {pdf_doc.page_count}")
    finally:
        pdf_doc.close()

    word_doc.save(str(out_path))

    # Post-write integrity verification
    verified = False
    try:
        verify_doc = Document(str(out_path))
        _ = len(verify_doc.paragraphs)
        verified = True
    except Exception:
        verified = False

    if not verified:
        out_path.unlink(missing_ok=True)
        return WordConversionReport(
            source_file=source,
            output_file=None,
            pages_converted=0,
            tables_converted=0,
            ocr_pages_count=ocr_pages,
            processing_seconds=time.perf_counter() - start_ts,
            verified_openable=False,
            success=False,
            error_message="Generated Word document failed verification.",
            warnings=warnings,
        )

    return WordConversionReport(
        source_file=source,
        output_file=out_path,
        pages_converted=pages_done,
        tables_converted=tables_converted,
        ocr_pages_count=ocr_pages,
        processing_seconds=time.perf_counter() - start_ts,
        verified_openable=True,
        success=True,
        warnings=warnings,
    )
