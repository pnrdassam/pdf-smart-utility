"""Excel (XLSX) and CSV exporter with leading-zero preservation, code protection,
professional formatting, and integrity verification.
"""

from __future__ import annotations

import csv
import re
from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from pdf_smart_utility.core.models import ExtractedTable
from pdf_smart_utility.core.security import resolve_safe_output_path, sanitize_filename

_CODE_HEADER_PATTERN = re.compile(
    r"(code|lgd|account|acct|ifsc|pin|zip|phone|mobile|tel|aadhaar|aadhar|"
    r"pan|gst|ssn|tin|id$|_id\b|ref|serial|reg|udise|epic|roll|emp)",
    re.IGNORECASE,
)
_NUMERIC_PATTERN = re.compile(r"^-?\d{1,9}(\.\d+)?$")
_LEADING_ZERO_PATTERN = re.compile(r"^0\d+$")
_INVALID_SHEET_CHARS = re.compile(r"[\\/*?:\[\]]")


def _sanitize_sheet_title(name: str, used: set[str]) -> str:
    cleaned = _INVALID_SHEET_CHARS.sub("_", (name or "Table").strip())[:31] or "Table"
    candidate = cleaned
    counter = 1
    while candidate in used:
        suffix = f"_{counter}"
        candidate = f"{cleaned[: 31 - len(suffix)]}{suffix}"
        counter += 1
    used.add(candidate)
    return candidate


def _is_code_column(header: str) -> bool:
    return bool(_CODE_HEADER_PATTERN.search(header or ""))


def _convert_cell_value(
    raw_text: str,
    header: str,
    preserve_leading_zeros: bool,
) -> tuple[str | int | float, str]:
    """Return (typed_value, excel_number_format).

    Guarantees:
    - Leading zeros (e.g. '0403007002') are ALWAYS preserved as text ('@').
    - Columns with code/identifier headers are ALWAYS preserved as text ('@').
    - Pure digit strings >= 10 digits (account numbers, phone numbers, LGD codes) are ALWAYS text ('@').
    - Formula-injection strings starting with '=' are neutralized as literal text.
    """
    text = raw_text if raw_text is not None else ""
    stripped = text.strip()
    if stripped == "":
        return "", "@"

    # Neutralize potential Excel formula injection from untrusted PDFs
    if stripped.startswith("="):
        return f"'{stripped}", "@"

    if preserve_leading_zeros:
        if _LEADING_ZERO_PATTERN.match(stripped):
            return stripped, "@"
        if _is_code_column(header):
            return stripped, "@"
        # Long digit strings (10+ digits) must stay text to prevent scientific notation / precision loss
        if stripped.isdigit() and len(stripped) >= 10:
            return stripped, "@"

    # Safe numeric conversion for genuine numbers (e.g., quantities, amounts, SlNo)
    normalized_num = stripped.replace(",", "")
    if _NUMERIC_PATTERN.match(normalized_num):
        if preserve_leading_zeros and _LEADING_ZERO_PATTERN.match(normalized_num.lstrip("-")):
            return stripped, "@"
        try:
            if "." in normalized_num:
                return float(normalized_num), "#,##0.00"
            return int(normalized_num), "0"
        except ValueError:
            return stripped, "@"

    return stripped, "@"


def export_tables_to_xlsx(
    tables: list[ExtractedTable],
    output_path: str | Path,
    preserve_leading_zeros: bool = True,
    low_confidence_threshold: float = 70.0,
) -> Path:
    """Export one or more ExtractedTable objects to a formatted multi-sheet XLSX workbook.

    Verifies that the generated workbook opens cleanly before returning.
    """
    if not tables:
        raise ValueError("No tables available to export.")

    out_path = Path(output_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    wb = Workbook()
    # Remove default blank sheet
    default_ws = wb.active
    wb.remove(default_ws)

    header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    header_fill = PatternFill(start_color="1E3A8A", end_color="1E3A8A", fill_type="solid")
    data_font = Font(name="Calibri", size=10, color="111827")
    zebra_fill = PatternFill(start_color="F8FAFC", end_color="F8FAFC", fill_type="solid")
    low_conf_fill = PatternFill(start_color="FEF3C7", end_color="FEF3C7", fill_type="solid")
    thin_side = Side(style="thin", color="CBD5E1")
    cell_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)

    used_sheet_names: set[str] = set()

    for idx, table in enumerate(tables, start=1):
        title_hint = table.sheet_name or f"P{table.page_number}_T{table.table_index}_{idx}"
        sheet_title = _sanitize_sheet_title(title_hint, used_sheet_names)
        ws = wb.create_sheet(title=sheet_title)

        num_cols = max(len(table.headers), max((len(r) for r in table.rows), default=0))
        headers = list(table.headers)
        while len(headers) < num_cols:
            headers.append(f"Column_{len(headers) + 1}")

        col_widths = [max(10, len(str(h)) + 4) for h in headers]

        # Write header row (Row 1)
        for c_idx, h_text in enumerate(headers, start=1):
            cell = ws.cell(row=1, column=c_idx, value=str(h_text))
            cell.font = header_font
            cell.fill = header_fill
            cell.border = cell_border
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            cell.number_format = "@"
        ws.row_dimensions[1].height = 26

        # Write data rows without discarding any row or column
        for r_offset, row_cells in enumerate(table.rows, start=2):
            is_zebra = (r_offset % 2) == 1
            for c_idx in range(1, num_cols + 1):
                t_cell = row_cells[c_idx - 1] if (c_idx - 1) < len(row_cells) else None
                raw_val = t_cell.value if t_cell is not None else ""
                conf = t_cell.confidence if t_cell is not None else None
                header_name = headers[c_idx - 1]

                typed_val, num_fmt = _convert_cell_value(
                    raw_val, header_name, preserve_leading_zeros
                )
                xl_cell = ws.cell(row=r_offset, column=c_idx, value=typed_val)
                xl_cell.font = data_font
                xl_cell.border = cell_border
                xl_cell.number_format = num_fmt

                if isinstance(typed_val, (int, float)):
                    xl_cell.alignment = Alignment(horizontal="right", vertical="center")
                else:
                    xl_cell.alignment = Alignment(
                        horizontal="left", vertical="center", wrap_text=True
                    )

                if conf is not None and conf < low_confidence_threshold:
                    xl_cell.fill = low_conf_fill
                elif is_zebra:
                    xl_cell.fill = zebra_fill

                display_len = len(str(typed_val)) + 3
                if display_len > col_widths[c_idx - 1]:
                    col_widths[c_idx - 1] = min(55, display_len)

        # Apply column widths, freeze header row, and enable AutoFilter
        for c_idx, width in enumerate(col_widths, start=1):
            ws.column_dimensions[get_column_letter(c_idx)].width = max(10, min(55, width))

        ws.freeze_panes = "A2"
        if num_cols > 0:
            last_col_letter = get_column_letter(num_cols)
            last_row = max(1, len(table.rows) + 1)
            ws.auto_filter.ref = f"A1:{last_col_letter}{last_row}"

    wb.save(str(out_path))

    # Post-write integrity verification
    verify_wb = load_workbook(str(out_path), read_only=True)
    try:
        if len(verify_wb.sheetnames) != len(tables):
            raise IOError("Excel verification failed: worksheet count mismatch.")
    finally:
        verify_wb.close()

    return out_path


def export_tables_to_csv(
    tables: list[ExtractedTable],
    output_dir: str | Path,
    base_name: str,
) -> list[Path]:
    """Export extracted tables to UTF-8 (with BOM) CSV file(s), preserving exact string values."""
    if not tables:
        raise ValueError("No tables available to export.")

    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    safe_stem = sanitize_filename(Path(base_name).stem)
    created_files: list[Path] = []

    for idx, table in enumerate(tables, start=1):
        suffix = f"_{table.sheet_name or f'table_{idx}'}" if len(tables) > 1 else ""
        csv_path = resolve_safe_output_path(out_dir, f"{safe_stem}{suffix}", ".csv")

        num_cols = max(len(table.headers), max((len(r) for r in table.rows), default=0))
        headers = list(table.headers)
        while len(headers) < num_cols:
            headers.append(f"Column_{len(headers) + 1}")

        with csv_path.open("w", encoding="utf-8-sig", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(headers)
            for row in table.rows:
                row_vals = [
                    (row[c].value if c < len(row) else "") for c in range(num_cols)
                ]
                writer.writerow(row_vals)
        created_files.append(csv_path)

    return created_files
