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
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import fitz  # PyMuPDF
from docx import Document
from docx.enum.section import WD_ORIENT
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls
from docx.shared import Inches, Pt, RGBColor
from PIL import Image

from pdf_smart_utility.config import find_tesseract_executable
from pdf_smart_utility.core.models import ExtractionOptions
from pdf_smart_utility.core.ocr_engine import (
    OCREngineError,
    deskew_image,
    detect_best_scan_rotation,
    enhance_for_ocr,
    extract_table_via_ocr,
    rotate_image_90,
)
from pdf_smart_utility.core.pdf_extractor import (
    detect_text_rotation_delta,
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
    """Switch current section to Landscape with 0.5-inch margins for wide tables (>= 6 columns)."""
    if num_cols < 6:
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


def _add_word_table(doc: Document, rows_2d: list[list[str]]) -> None:
    if not rows_2d:
        return
    max_cols = max(len(r) for r in rows_2d)
    if max_cols == 0:
        return

    _ensure_landscape_for_wide_table(doc, max_cols)

    tbl = doc.add_table(rows=len(rows_2d), cols=max_cols)
    tbl.style = "Table Grid"
    tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    tbl.autofit = True

    font_pt = Pt(8.0) if max_cols >= 7 else Pt(9.5)

    for r_idx, row in enumerate(rows_2d):
        for c_idx in range(max_cols):
            val = row[c_idx] if c_idx < len(row) else ""
            cell = tbl.cell(r_idx, c_idx)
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
    # Set clean default margins
    first_section = word_doc.sections[0]
    first_section.top_margin = Inches(0.75)
    first_section.bottom_margin = Inches(0.75)
    first_section.left_margin = Inches(0.75)
    first_section.right_margin = Inches(0.75)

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
                    ocr_tables = extract_table_via_ocr(
                        page,
                        source.name,
                        page_num,
                        ExtractionOptions(
                            ocr_dpi=max(260, ocr_dpi),
                            auto_rotate=True,
                            auto_deskew=True,
                        ),
                    )
                    if ocr_tables and any(t.num_cols >= 2 and t.num_rows >= 1 for t in ocr_tables):
                        for t in ocr_tables:
                            matrix = [t.headers] + [[c.value for c in row] for row in t.rows]
                            _add_word_table(word_doc, matrix)
                            tables_converted += 1
                    else:
                        plain = _ocr_plain_text(page, dpi=ocr_dpi)
                        for para in [p.strip() for p in plain.split("\n\n") if p.strip()]:
                            word_doc.add_paragraph(para)
                except OCREngineError as exc:
                    warnings.append(f"Page {page_num} OCR skipped: {exc}")
                pages_done += 1
                if progress_callback:
                    progress_callback(step, total, f"Converted scanned page {page_num}")
                continue

            # Digital page: detect tables first so we don't duplicate table text as plain paragraphs
            table_boxes: list[tuple[float, float, float, float]] = []
            items_by_y: list[tuple[float, str, object]] = []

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

            # Extract text blocks outside table regions
            text_dict = page.get_text("dict")
            for block in text_dict.get("blocks", []):
                b_type = block.get("type")
                bbox = tuple(block.get("bbox", (0, 0, 0, 0)))
                if b_type == 0:  # text block
                    if _rect_overlaps_any(bbox, table_boxes):
                        continue
                    items_by_y.append((bbox[1], "text", block))
                elif b_type == 1 and include_images:  # image block
                    img_bytes = block.get("image")
                    if img_bytes and len(img_bytes) > 512:
                        items_by_y.append((bbox[1], "image", (img_bytes, bbox)))

            # Sort all page elements top-to-bottom in natural reading order
            items_by_y.sort(key=lambda it: it[0])

            for _y, kind, payload in items_by_y:
                if kind == "table":
                    _add_word_table(word_doc, payload)  # type: ignore[arg-type]
                    tables_converted += 1
                elif kind == "text":
                    block_dict = payload  # type: ignore[assignment]
                    para = word_doc.add_paragraph()
                    for line_idx, line in enumerate(block_dict.get("lines", [])):
                        if line_idx > 0:
                            para.add_run(" ")
                        for span in line.get("spans", []):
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
                elif kind == "image":
                    img_bytes, bbox = payload  # type: ignore[misc]
                    try:
                        pil_img = Image.open(io.BytesIO(img_bytes))
                        png_buf = io.BytesIO()
                        pil_img.save(png_buf, format="PNG")
                        png_buf.seek(0)
                        width_in = min(6.2, max(0.8, (bbox[2] - bbox[0]) / 72.0))
                        word_doc.add_picture(png_buf, width=Inches(width_in))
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
