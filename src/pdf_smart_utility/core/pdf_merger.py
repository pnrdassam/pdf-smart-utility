"""Offline PDF Merger engine.

Combines multiple PDFs in user-defined order with optional per-file page ranges,
automatic bookmarks per merged source document, encryption respect, and post-merge verification.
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
class MergeReport:
    source_files: list[Path]
    output_file: Path | None
    total_pages: int
    total_input_bytes: int
    output_size_bytes: int
    processing_seconds: float
    verified_openable: bool
    success: bool = True
    error_message: str = ""
    warnings: list[str] = field(default_factory=list)


def merge_pdfs(
    pdf_paths: list[str | Path],
    output_path: str | Path,
    page_ranges: dict[str, str] | None = None,
    passwords: dict[str, str] | None = None,
    add_bookmarks: bool = True,
    progress_callback: Callable[[int, int, str], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> MergeReport:
    """Merge multiple PDF files into a single verified PDF."""
    start_ts = time.perf_counter()
    sources = [Path(p) for p in pdf_paths]
    if len(sources) < 2:
        raise ValueError("Please select at least 2 PDF files to merge.")

    pw_map = passwords or {}
    range_map = page_ranges or {}
    warnings: list[str] = []
    total_input_bytes = 0

    # Validate all inputs before merging
    for src in sources:
        sec = validate_pdf(src, password=pw_map.get(str(src)))
        if sec.needs_password:
            raise PasswordRequiredError(str(src))
        if not sec.is_valid:
            raise SecurityError(f"{src.name}: {'; '.join(sec.errors)}")
        total_input_bytes += sec.file_size_bytes
        for w in sec.warnings:
            warnings.append(f"{src.name}: {w}")

    target = Path(output_path)
    # Never overwrite any input PDF
    src_resolved = {s.resolve() for s in sources}
    if target.exists() and target.resolve() in src_resolved:
        target = resolve_safe_output_path(target.parent, f"{target.stem}_merged", ".pdf")
    else:
        target.parent.mkdir(parents=True, exist_ok=True)

    merged = fitz.open()
    toc_entries: list[list] = []
    total_files = len(sources)

    try:
        for idx, src in enumerate(sources, start=1):
            if cancel_check and cancel_check():
                warnings.append("Merge cancelled by user.")
                return MergeReport(
                    source_files=sources,
                    output_file=None,
                    total_pages=0,
                    total_input_bytes=total_input_bytes,
                    output_size_bytes=0,
                    processing_seconds=time.perf_counter() - start_ts,
                    verified_openable=False,
                    success=False,
                    error_message="Merge cancelled by user.",
                    warnings=warnings,
                )

            if progress_callback:
                progress_callback(idx - 1, total_files, f"Merging {src.name} ({idx}/{total_files})...")

            start_page_1based = merged.page_count + 1
            src_doc = fitz.open(str(src))
            try:
                if src_doc.needs_pass and pw_map.get(str(src)):
                    src_doc.authenticate(pw_map[str(src)])

                sel = range_map.get(str(src), "all")
                indices = parse_page_selection(sel, src_doc.page_count)
                if indices == list(range(src_doc.page_count)):
                    merged.insert_pdf(src_doc)
                else:
                    for p_idx in indices:
                        merged.insert_pdf(src_doc, from_page=p_idx, to_page=p_idx)
            finally:
                src_doc.close()

            if add_bookmarks:
                toc_entries.append([1, src.stem, start_page_1based])

            if progress_callback:
                progress_callback(idx, total_files, f"Added {src.name}")

        if add_bookmarks and toc_entries:
            try:
                merged.set_toc(toc_entries)
            except Exception:
                pass

        total_pages = merged.page_count
        merged.save(str(target), garbage=3, deflate=True)
    finally:
        merged.close()

    # Verify merged PDF opens cleanly
    verified = False
    try:
        with fitz.open(str(target)) as vdoc:
            verified = bool(vdoc.is_pdf and vdoc.page_count == total_pages)
    except Exception:
        verified = False

    if not verified:
        target.unlink(missing_ok=True)
        return MergeReport(
            source_files=sources,
            output_file=None,
            total_pages=0,
            total_input_bytes=total_input_bytes,
            output_size_bytes=0,
            processing_seconds=time.perf_counter() - start_ts,
            verified_openable=False,
            success=False,
            error_message="Merged PDF verification failed.",
            warnings=warnings,
        )

    return MergeReport(
        source_files=sources,
        output_file=target,
        total_pages=total_pages,
        total_input_bytes=total_input_bytes,
        output_size_bytes=target.stat().st_size,
        processing_seconds=time.perf_counter() - start_ts,
        verified_openable=True,
        success=True,
        warnings=warnings,
    )
