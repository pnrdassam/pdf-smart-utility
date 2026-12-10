"""PDF table extraction engine supporting digital PDFs, rotated pages/tables,
portrait/landscape layouts, multiple tables per page, merged cells, manual selection,
and automatic fallback to offline OCR for scanned pages.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from pathlib import Path

import fitz  # PyMuPDF
import pdfplumber

from pdf_smart_utility.core.models import ExtractedTable, ExtractionOptions, TableCell
from pdf_smart_utility.core.ocr_engine import OCREngineError, extract_table_via_ocr
from pdf_smart_utility.core.security import (
    PasswordRequiredError,
    SecurityError,
    parse_page_selection,
    safe_temp_dir,
    validate_pdf,
)


def detect_text_rotation_delta(page: fitz.Page) -> int:
    """Detect whether text on a page is predominantly rotated sideways or upside-down.

    Returns clockwise rotation degrees (0, 90, 180, 270) needed to make text upright.
    This handles PDFs where a landscape table is drawn sideways on a portrait page
    without setting the PDF /Rotate flag.
    """
    counts = {0: 0, 90: 0, 180: 0, 270: 0}
    try:
        text_dict = page.get_text("dict")
    except Exception:
        return 0

    for block in text_dict.get("blocks", []):
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            dx, dy = line.get("dir", (1.0, 0.0))
            angle = math.degrees(math.atan2(dy, dx))
            # Weight by number of non-whitespace characters in the line
            char_weight = sum(
                len(span.get("text", "").strip()) for span in line.get("spans", [])
            )
            if char_weight <= 0:
                continue

            # Map writing direction to CW rotation needed to make text horizontal left-to-right
            if -45 <= angle <= 45:
                counts[0] += char_weight
            elif -135 <= angle < -45:
                # Text reads bottom-to-top (dir ≈ (0, -1)) -> rotate 90° CW
                counts[90] += char_weight
            elif 45 < angle <= 135:
                # Text reads top-to-bottom (dir ≈ (0, 1)) -> rotate 270° CW
                counts[270] += char_weight
            else:
                # Upside-down text -> rotate 180°
                counts[180] += char_weight

    total = sum(counts.values())
    if total < 10:
        return 0

    best_rot, best_count = max(counts.items(), key=lambda kv: kv[1])
    if best_rot != 0 and (best_count / total) >= 0.55:
        return best_rot
    return 0


def is_scanned_page(page: fitz.Page) -> bool:
    """Heuristically determine whether a PDF page is a scanned/image-only (or OCR-overlaid scan) page."""
    text = (page.get_text("text") or "").strip()
    images = page.get_images(full=False)
    if len(text) < 25:
        return len(images) > 0 or len(text) == 0

    if not images:
        return False

    page_area = float(page.rect.width * page.rect.height)
    if page_area <= 0:
        return False

    max_img_ratio = 0.0
    for info in page.get_image_info(xrefs=False):
        bbox = info.get("bbox")
        if not bbox or len(bbox) < 4:
            continue
        iw = max(0.0, float(bbox[2]) - float(bbox[0]))
        ih = max(0.0, float(bbox[3]) - float(bbox[1]))
        max_img_ratio = max(max_img_ratio, (iw * ih) / page_area)

    if max_img_ratio < 0.65:
        return False

    # Searchable scanned PDFs embed invisible OCR text (render mode 3 / GlyphLessFont) over a full-page scan
    try:
        traces = page.get_texttrace()
        if traces:
            invisible_count = sum(
                1
                for t in traces
                if t.get("type") == 3 or "glyphless" in str(t.get("font", "")).lower()
            )
            if invisible_count / len(traces) >= 0.70:
                return True
    except Exception:
        pass

    # Full-page scan image (>= 80% of page area) with zero vector drawings (e.g. no vector table borders)
    if max_img_ratio >= 0.80 and len(page.get_drawings()) == 0:
        return True

    return False


def _clean_cell_text(val: str | None) -> str:
    """Clean cell text while strictly preserving leading zeros, codes, and exact characters."""
    if val is None:
        return ""
    # Replace internal newlines with single spaces, strip outer whitespace only
    lines = [ln.strip() for ln in str(val).splitlines() if ln.strip()]
    return " ".join(lines)


def is_likely_tabular_matrix(
    raw_rows: list[list[str | None]],
    has_grid_lines: bool = False,
) -> bool:
    """Validate whether an extracted 2D matrix represents genuine tabular data rather than prose.

    Prevents non-tabular PDFs (letters, notifications, narrative paragraphs) from being
    incorrectly converted into fragmented Excel spreadsheets.
    """
    if not raw_rows:
        return False

    cleaned_rows: list[list[str]] = []
    for r in raw_rows:
        vals = [_clean_cell_text(c) for c in r]
        if any(vals):
            cleaned_rows.append(vals)

    if len(cleaned_rows) < 2:
        return False

    max_cols = max(len(r) for r in cleaned_rows)
    if max_cols < 2:
        return False

    populated_cols = {
        c_idx
        for r in cleaned_rows
        for c_idx, val in enumerate(r)
        if val
    }
    if len(populated_cols) < 2:
        return False

    if has_grid_lines:
        return True

    # Stricter heuristics for borderless ("text"/stream) extractions to reject plain prose
    rows_with_multi_cells = sum(1 for r in cleaned_rows if sum(1 for v in r if v) >= 2)
    if rows_with_multi_cells < 2 or (rows_with_multi_cells / len(cleaned_rows)) < 0.5:
        return False

    non_empty_cells = [v for r in cleaned_rows for v in r if v]
    if not non_empty_cells:
        return False

    total_slots = len(cleaned_rows) * max_cols
    fill_ratio = len(non_empty_cells) / max(1, total_slots)
    avg_words = sum(len(c.split()) for c in non_empty_cells) / len(non_empty_cells)
    avg_len = sum(len(c) for c in non_empty_cells) / len(non_empty_cells)

    sentence_cells = sum(
        1 for c in non_empty_cells if len(c.split()) >= 6 and c.rstrip().endswith((".", "?", "!"))
    )
    numeric_or_code_cells = sum(1 for c in non_empty_cells if re.search(r"\d", c))
    num_ratio = numeric_or_code_cells / len(non_empty_cells)

    if avg_words > 8.0:
        return False
    if (sentence_cells / len(non_empty_cells)) >= 0.35 and num_ratio < 0.25:
        return False
    if max_cols >= 4 and fill_ratio < 0.45 and num_ratio < 0.20:
        return False
    if avg_len > 55.0 and max_cols <= 2 and num_ratio < 0.20:
        return False

    return True


def assess_pdf_tabular_content(
    pdf_path: str | Path,
    password: str | None = None,
    max_sample_pages: int = 5,
) -> tuple[bool, str]:
    """Quickly assess whether a digital PDF appears to contain structured tabular data.

    Returns (looks_tabular_or_needs_ocr, warning_message).
    Scanned or password-protected PDFs return (True, "") so they are not prematurely flagged.
    """
    path = Path(pdf_path)
    if not path.is_file():
        return True, ""

    try:
        doc = fitz.open(str(path))
    except Exception:
        return True, ""

    try:
        if doc.needs_pass:
            if not password or not doc.authenticate(password):
                return True, ""

        sample_count = min(doc.page_count, max_sample_pages)
        if sample_count == 0:
            return False, f"'{path.name}' contains no pages."

        for idx in range(sample_count):
            page = doc.load_page(idx)
            if is_scanned_page(page):
                # Scanned pages require OCR/grid inspection during extraction
                return True, ""

            try:
                finder = page.find_tables()
                for tbl in finder.tables:
                    raw = tbl.extract()
                    if is_likely_tabular_matrix(raw, has_grid_lines=False):
                        return True, ""
            except Exception:
                pass

            # Check for drawn horizontal & vertical grid lines (tables drawn with vector paths)
            try:
                drawings = page.get_drawings()
                h_lines = 0
                v_lines = 0
                for d in drawings:
                    rect = d.get("rect")
                    if rect is None:
                        continue
                    w = abs(rect.width)
                    h = abs(rect.height)
                    if w >= 40 and h <= 3:
                        h_lines += 1
                    elif h >= 20 and w <= 3:
                        v_lines += 1
                    elif w >= 40 and h >= 14:
                        h_lines += 2
                        v_lines += 2
                if h_lines >= 3 and v_lines >= 2:
                    return True, ""
            except Exception:
                pass

        return (
            False,
            f"'{path.name}' does not appear to contain structured tabular data. "
            "Converting non-tabular PDFs to Excel is not recommended; consider using PDF to Word instead.",
        )
    finally:
        doc.close()


def _normalize_raw_matrix(
    raw_rows: list[list[str | None]],
    header_row_index: int,
) -> tuple[list[str], list[list[TableCell]]] | None:
    """Convert raw extracted 2D matrix into headers + TableCell rows without dropping columns/rows."""
    if not raw_rows:
        return None

    # Filter out completely empty rows (where every cell is None or whitespace)
    non_empty_rows = [
        r for r in raw_rows if any((c is not None and str(c).strip() != "") for c in r)
    ]
    if not non_empty_rows:
        return None

    max_cols = max(len(r) for r in non_empty_rows)
    if max_cols == 0:
        return None

    normalized_cells: list[list[TableCell]] = []
    for raw_r in non_empty_rows:
        row_cells: list[TableCell] = []
        for c_idx in range(max_cols):
            val = raw_r[c_idx] if c_idx < len(raw_r) else None
            is_merged_cont = val is None
            row_cells.append(
                TableCell(
                    value=_clean_cell_text(val),
                    confidence=None,
                    is_merged_continuation=is_merged_cont,
                )
            )
        normalized_cells.append(row_cells)

    if 0 <= header_row_index < len(normalized_cells):
        hdr_row = normalized_cells[header_row_index]
        headers = [
            cell.value if cell.value else f"Column_{i + 1}" for i, cell in enumerate(hdr_row)
        ]
        data_rows = normalized_cells[header_row_index + 1 :]
    else:
        headers = [f"Column_{i + 1}" for i in range(max_cols)]
        data_rows = normalized_cells

    return headers, data_rows


def _build_plumber_settings(
    page_width: float,
    page_height: float,
    options: ExtractionOptions,
    strategy: str,
) -> dict:
    settings: dict = {
        "vertical_strategy": strategy,
        "horizontal_strategy": strategy,
        "snap_tolerance": 3,
        "join_tolerance": 3,
        "edge_min_length": 15,
        "intersection_tolerance": 5,
    }
    if options.explicit_vertical_lines:
        settings["vertical_strategy"] = "explicit"
        settings["explicit_vertical_lines"] = [
            x * page_width for x in sorted(options.explicit_vertical_lines)
        ]
    if options.explicit_horizontal_lines:
        settings["horizontal_strategy"] = "explicit"
        settings["explicit_horizontal_lines"] = [
            y * page_height for y in sorted(options.explicit_horizontal_lines)
        ]
    return settings


def _extract_tables_from_single_page_pdf(
    single_page_pdf: Path,
    source_file_name: str,
    page_number: int,
    applied_rotation: int,
    options: ExtractionOptions,
) -> list[ExtractedTable]:
    """Extract all tables from an upright single-page PDF using pdfplumber + PyMuPDF."""
    extracted: list[ExtractedTable] = []

    with pdfplumber.open(str(single_page_pdf)) as pdf:
        if not pdf.pages:
            return []
        plumber_page = pdf.pages[0]

        target_page = plumber_page
        if options.manual_bbox is not None:
            x0, y0, x1, y1 = options.manual_bbox
            crop_box = (
                x0 * plumber_page.width,
                y0 * plumber_page.height,
                x1 * plumber_page.width,
                y1 * plumber_page.height,
            )
            target_page = plumber_page.crop(crop_box)

        strategies: list[str]
        if options.mode == "lattice":
            strategies = ["lines"]
        elif options.mode == "stream":
            strategies = ["text"]
        elif options.mode == "manual":
            strategies = ["lines", "text"]
        else:
            strategies = ["lines", "lines_strict", "text"]

        best_tables: list[tuple[list[list[str | None]], tuple[float, float, float, float] | None]] = []

        is_manual = options.mode == "manual" and (
            options.manual_bbox is not None
            or bool(options.explicit_vertical_lines)
            or bool(options.explicit_horizontal_lines)
        )

        for strat in strategies:
            settings = _build_plumber_settings(
                target_page.width, target_page.height, options, strat
            )
            try:
                found = target_page.find_tables(table_settings=settings)
            except Exception:
                found = []

            has_grid = strat in ("lines", "lines_strict") or is_manual
            candidate_tables: list[
                tuple[list[list[str | None]], tuple[float, float, float, float] | None]
            ] = []
            for tbl in found:
                raw = tbl.extract()
                if not raw:
                    continue
                if is_manual or is_likely_tabular_matrix(raw, has_grid_lines=has_grid):
                    candidate_tables.append((raw, tuple(tbl.bbox)))

            if candidate_tables:
                best_tables = candidate_tables
                break

        for idx, (raw_matrix, bbox) in enumerate(best_tables, start=1):
            norm = _normalize_raw_matrix(raw_matrix, options.header_row_index)
            if norm is None:
                continue
            headers, data_rows = norm
            extracted.append(
                ExtractedTable(
                    source_file=source_file_name,
                    page_number=page_number,
                    table_index=idx,
                    headers=headers,
                    rows=data_rows,
                    extraction_method="digital",
                    page_rotation_applied=applied_rotation,
                    bbox=bbox,
                )
            )

    # Fallback to PyMuPDF's native find_tables if pdfplumber returned nothing
    if not extracted:
        with fitz.open(str(single_page_pdf)) as doc:
            page = doc.load_page(0)
            clip = None
            if options.manual_bbox is not None:
                rect = page.rect
                x0, y0, x1, y1 = options.manual_bbox
                clip = fitz.Rect(
                    rect.x0 + x0 * rect.width,
                    rect.y0 + y0 * rect.height,
                    rect.x0 + x1 * rect.width,
                    rect.y0 + y1 * rect.height,
                )
            try:
                finder = page.find_tables(clip=clip)
                for idx, tbl in enumerate(finder.tables, start=1):
                    raw = tbl.extract()
                    if not (
                        options.mode == "manual"
                        or is_likely_tabular_matrix(raw, has_grid_lines=False)
                    ):
                        continue
                    norm = _normalize_raw_matrix(raw, options.header_row_index)
                    if norm is None:
                        continue
                    headers, data_rows = norm
                    extracted.append(
                        ExtractedTable(
                            source_file=source_file_name,
                            page_number=page_number,
                            table_index=idx,
                            headers=headers,
                            rows=data_rows,
                            extraction_method="digital",
                            page_rotation_applied=applied_rotation,
                            bbox=tuple(tbl.bbox),
                        )
                    )
            except Exception:
                pass

    return extracted


def extract_tables_from_pdf(
    pdf_path: str | Path,
    options: ExtractionOptions | None = None,
    progress_callback: Callable[[int, int, str], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> tuple[list[ExtractedTable], list[str]]:
    """Extract tables from a PDF file with security validation, auto-rotation, and OCR fallback.

    Returns (extracted_tables, warnings).
    """
    opts = options or ExtractionOptions()
    path = Path(pdf_path)

    sec_report = validate_pdf(path, password=opts.password)
    if sec_report.needs_password:
        raise PasswordRequiredError(
            sec_report.errors[0] if sec_report.errors else "PDF requires a password."
        )
    if not sec_report.is_valid:
        raise SecurityError("; ".join(sec_report.errors) or "Invalid PDF file.")

    warnings = list(sec_report.warnings)
    all_tables: list[ExtractedTable] = []

    doc = fitz.open(str(path))
    try:
        if doc.needs_pass and opts.password:
            doc.authenticate(opts.password)

        page_indices = parse_page_selection(opts.page_selection, doc.page_count)
        total = len(page_indices)

        with safe_temp_dir("pdfsmart_ext_") as tmp_dir:
            for step, p_idx in enumerate(page_indices, start=1):
                if cancel_check and cancel_check():
                    warnings.append("Extraction cancelled by user.")
                    break

                page_num = p_idx + 1
                if progress_callback:
                    progress_callback(
                        step - 1, total, f"Analyzing page {page_num} of {doc.page_count}..."
                    )

                page = doc.load_page(p_idx)
                scanned = opts.force_ocr or (opts.auto_ocr_scans and is_scanned_page(page))

                if scanned:
                    if progress_callback:
                        progress_callback(
                            step - 1, total, f"Running offline OCR on page {page_num}..."
                        )
                    try:
                        ocr_tables = extract_table_via_ocr(page, path.name, page_num, opts)
                        all_tables.extend(ocr_tables)
                    except OCREngineError as exc:
                        warnings.append(f"Page {page_num} OCR skipped: {exc}")
                else:
                    orig_rot = page.rotation % 360
                    target_rot = detect_text_rotation_delta(page) if opts.auto_rotate else orig_rot
                    applied_rot = (target_rot - orig_rot) % 360

                    # Materialize an upright single-page temp PDF so pdfplumber sees exact upright coordinates
                    single_doc = fitz.open()
                    try:
                        single_doc.insert_pdf(doc, from_page=p_idx, to_page=p_idx)
                        single_page = single_doc.load_page(0)
                        if opts.auto_rotate and single_page.rotation % 360 != target_rot:
                            single_page.set_rotation(target_rot)
                        single_pdf_path = tmp_dir / f"page_{page_num}.pdf"
                        single_doc.save(str(single_pdf_path))
                    finally:
                        single_doc.close()

                    page_tables = _extract_tables_from_single_page_pdf(
                        single_pdf_path,
                        path.name,
                        page_num,
                        applied_rot,
                        opts,
                    )
                    if not page_tables and opts.auto_ocr_scans:
                        # If digital extraction found nothing on a page with images, try OCR fallback
                        if page.get_images(full=False):
                            try:
                                page_tables = extract_table_via_ocr(page, path.name, page_num, opts)
                            except OCREngineError as exc:
                                warnings.append(f"Page {page_num} OCR fallback unavailable: {exc}")
                    all_tables.extend(page_tables)

                if progress_callback:
                    progress_callback(step, total, f"Completed page {page_num} of {doc.page_count}")

    finally:
        doc.close()

    # Assign unique, Excel-safe worksheet names
    used_names: set[str] = set()
    for tbl in all_tables:
        base = f"P{tbl.page_number}_T{tbl.table_index}"
        name = base[:31]
        counter = 1
        while name in used_names:
            name = f"{base[:27]}_{counter}"
            counter += 1
        used_names.add(name)
        tbl.sheet_name = name

    if not all_tables and not (cancel_check and cancel_check()):
        warnings.append(
            "No structured tabular data was detected in this PDF. Converting non-tabular "
            "documents to Excel is not recommended — consider using PDF to Word instead."
        )

    return all_tables, warnings
