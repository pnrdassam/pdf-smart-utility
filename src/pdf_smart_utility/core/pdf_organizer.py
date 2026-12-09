"""Offline PDF Page Organizer (Reorder, Rotate, Delete) & AES-256 Password Protect/Unlock."""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path

import fitz  # PyMuPDF

from pdf_smart_utility.core.security import PasswordRequiredError, validate_pdf


@dataclass
class PageTransform:
    """Represents one kept page in the output PDF."""

    source_index: int  # 0-based index in source PDF
    extra_rotation: int = 0  # 0, 90, 180, 270 clockwise


@dataclass
class OrganizeReport:
    """Result of an Organize / Rotate / Protect PDF operation."""

    output_file: Path | None
    output_pages: int = 0
    encrypted: bool = False
    processing_seconds: float = 0.0
    success: bool = True
    error_message: str = ""


def organize_and_protect_pdf(
    source_path: Path,
    output_path: Path,
    page_plan: list[PageTransform] | None = None,
    source_password: str | None = None,
    new_password: str | None = None,
) -> OrganizeReport:
    """Reorder, rotate, delete pages, and optionally AES-256 encrypt or unlock a PDF offline."""
    start_ts = time.perf_counter()
    val = validate_pdf(source_path, password=source_password)
    if not val.is_valid:
        if val.needs_password:
            raise PasswordRequiredError(f"Password required for '{source_path.name}'.")
        return OrganizeReport(
            output_file=None,
            success=False,
            error_message="; ".join(val.errors) or "Invalid PDF file.",
        )

    src = fitz.open(str(source_path))
    if src.needs_pass and source_password:
        src.authenticate(source_password)

    try:
        plan = page_plan if page_plan is not None else [PageTransform(i, 0) for i in range(src.page_count)]
        if not plan:
            return OrganizeReport(
                output_file=None,
                success=False,
                error_message="Cannot save a PDF with zero pages.",
            )

        out = fitz.open()
        for item in plan:
            if not (0 <= item.source_index < src.page_count):
                continue
            out.insert_pdf(src, from_page=item.source_index, to_page=item.source_index)
            if item.extra_rotation % 360 != 0:
                page = out[-1]
                page.set_rotation((page.rotation + item.extra_rotation) % 360)

        output_path.parent.mkdir(parents=True, exist_ok=True)
        clean_pw = (new_password or "").strip()
        if clean_pw:
            out.save(
                str(output_path),
                encryption=fitz.PDF_ENCRYPT_AES_256,
                user_pw=clean_pw,
                owner_pw=clean_pw,
                garbage=3,
                deflate=True,
            )
        else:
            out.save(str(output_path), garbage=3, deflate=True)

        pages = out.page_count
        out.close()

        # Verify output opens cleanly (with new password if encrypted)
        with fitz.open(str(output_path)) as chk:
            if clean_pw:
                if not chk.needs_pass or not chk.authenticate(clean_pw):
                    raise RuntimeError("Password protection verification failed.")
            if chk.page_count != pages:
                raise RuntimeError("Output page count verification failed.")

        return OrganizeReport(
            output_file=output_path,
            output_pages=pages,
            encrypted=bool(clean_pw),
            processing_seconds=time.perf_counter() - start_ts,
            success=True,
        )
    except Exception as exc:
        return OrganizeReport(
            output_file=None,
            success=False,
            error_message=str(exc),
        )
    finally:
        src.close()
