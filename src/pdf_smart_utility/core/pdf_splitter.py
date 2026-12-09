"""Offline PDF Separator (Split PDF) engine.

Supports:
- Split every N pages (e.g., N=1 splits every page into its own PDF)
- Split by custom page ranges (e.g., '1-3, 4-6, 7' -> one PDF per range)
- Extract specific pages into a single PDF

Security guarantees:
- Validates untrusted PDFs before processing
- Respects encryption (never bypasses passwords)
- Never overwrites original files
- Verifies every generated PDF opens cleanly
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import fitz  # PyMuPDF

from pdf_smart_utility.core.security import (
    PasswordRequiredError,
    SecurityError,
    parse_page_selection,
    resolve_safe_output_path,
    validate_pdf,
)


@dataclass
class SplitReport:
    source_file: Path
    output_files: list[Path]
    total_source_pages: int
    processing_seconds: float
    success: bool = True
    error_message: str = ""
    warnings: list[str] = field(default_factory=list)


def _parse_split_groups(
    mode: str,
    total_pages: int,
    every_n: int,
    ranges_text: str,
    merge_all: bool = False,
) -> list[tuple[str, list[int]]]:
    """Return list of (suffix_label, list_of_0_based_page_indices)."""
    if mode == "every_n":
        step = max(1, int(every_n))
        groups: list[tuple[str, list[int]]] = []
        for start in range(0, total_pages, step):
            end = min(total_pages, start + step)
            indices = list(range(start, end))
            label = f"p{start + 1}" if len(indices) == 1 else f"p{start + 1}-{end}"
            groups.append((label, indices))
        return groups

    if mode == "extract_single":
        indices = parse_page_selection(ranges_text, total_pages)
        return [("extracted", indices)]

    # mode == "ranges": each comma-separated range produces its own PDF (or one merged PDF if merge_all=True)
    raw = (ranges_text or "").strip()
    if not raw:
        raise ValueError("Please enter one or more page ranges (e.g. '1-3, 4-6, 7').")
    groups = []
    merged_indices: list[int] = []
    for idx, part in enumerate(raw.split(","), start=1):
        token = part.strip()
        if not token:
            continue
        indices = parse_page_selection(token, total_pages)
        if merge_all:
            merged_indices.extend(indices)
        else:
            safe_tok = token.replace(" ", "")
            groups.append((f"part{idx}_p{safe_tok}", indices))

    if merge_all:
        if not merged_indices:
            raise ValueError("No valid page ranges were specified.")
        return [("merged_ranges", merged_indices)]

    if not groups:
        raise ValueError("No valid page ranges were specified.")
    return groups


def split_pdf(
    pdf_path: str | Path,
    output_dir: str | Path,
    mode: str = "every_n",  # "every_n", "ranges", "extract_single", "max_size"
    every_n: int = 1,
    ranges_text: str = "",
    max_size_mb: float = 2.0,
    merge_all: bool = False,
    password: str | None = None,
    progress_callback: Callable[[int, int, str], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> SplitReport:
    """Split a PDF file locally according to the selected mode."""
    start_ts = time.perf_counter()
    source = Path(pdf_path)
    out_dir = Path(output_dir)

    sec = validate_pdf(source, password=password)
    if sec.needs_password:
        raise PasswordRequiredError(sec.errors[0] if sec.errors else "PDF requires a password.")
    if not sec.is_valid:
        raise SecurityError("; ".join(sec.errors) or "Invalid PDF file.")

    warnings = list(sec.warnings)
    created: list[Path] = []

    src_doc = fitz.open(str(source))
    try:
        if src_doc.needs_pass and password:
            src_doc.authenticate(password)

        if mode == "max_size":
            max_bytes = max(100_000, int(float(max_size_mb) * 1024 * 1024))
            total_pages = src_doc.page_count
            part_num = 1
            cur_start = 0
            while cur_start < total_pages:
                if cancel_check and cancel_check():
                    warnings.append("Split operation cancelled by user.")
                    break
                cur_end = cur_start
                out_path = resolve_safe_output_path(
                    out_dir, f"{source.stem}_size_part{part_num}", ".pdf", avoid_overwrite_of=source
                )
                # Grow chunk page-by-page while under max_bytes (always at least 1 page)
                chunk_doc = fitz.open()
                try:
                    while cur_end < total_pages:
                        if progress_callback:
                            progress_callback(cur_end, total_pages, f"Packing page {cur_end + 1}/{total_pages}...")
                        chunk_doc.insert_pdf(src_doc, from_page=cur_end, to_page=cur_end)
                        chunk_bytes = chunk_doc.tobytes(garbage=3, deflate=True)
                        if len(chunk_bytes) > max_bytes and chunk_doc.page_count > 1:
                            chunk_doc.delete_page(chunk_doc.page_count - 1)
                            break
                        cur_end += 1
                    chunk_doc.save(str(out_path), garbage=3, deflate=True)
                finally:
                    chunk_doc.close()

                created.append(out_path)
                cur_start = cur_end
                part_num += 1
            if progress_callback:
                progress_callback(total_pages, total_pages, f"Created {len(created)} file(s).")
            return SplitReport(
                source_file=source,
                output_files=created,
                total_source_pages=sec.page_count,
                processing_seconds=time.perf_counter() - start_ts,
                success=True,
                warnings=warnings,
            )

        groups = _parse_split_groups(mode, sec.page_count, every_n, ranges_text, merge_all=merge_all)
        total_groups = len(groups)

        for idx, (label, page_indices) in enumerate(groups, start=1):
            if cancel_check and cancel_check():
                warnings.append("Split operation cancelled by user.")
                break

            if progress_callback:
                progress_callback(idx - 1, total_groups, f"Writing split file {idx} of {total_groups}...")

            out_path = resolve_safe_output_path(
                out_dir,
                f"{source.stem}_{label}",
                ".pdf",
                avoid_overwrite_of=source,
            )

            new_doc = fitz.open()
            try:
                for p_idx in page_indices:
                    new_doc.insert_pdf(src_doc, from_page=p_idx, to_page=p_idx)
                new_doc.save(str(out_path), garbage=3, deflate=True)
            finally:
                new_doc.close()

            with fitz.open(str(out_path)) as verify_doc:
                if not verify_doc.is_pdf or verify_doc.page_count != len(page_indices):
                    raise IOError(f"Verification failed for split output: {out_path.name}")

            created.append(out_path)
            if progress_callback:
                progress_callback(idx, total_groups, f"Created {out_path.name}")
    finally:
        src_doc.close()

    return SplitReport(
        source_file=source,
        output_files=created,
        total_source_pages=sec.page_count,
        processing_seconds=time.perf_counter() - start_ts,
        success=True,
        warnings=warnings,
    )
