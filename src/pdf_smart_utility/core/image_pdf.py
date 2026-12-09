"""Offline Images <-> PDF converter (JPG/PNG/BMP/TIFF/WEBP -> PDF and PDF -> PNG/JPG)."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import fitz  # PyMuPDF
from PIL import Image, ImageOps

from pdf_smart_utility.core.security import (
    parse_page_selection,
    resolve_safe_output_path,
    validate_pdf,
)

SUPPORTED_IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp"})


@dataclass
class ImagePdfReport:
    """Result of an Images -> PDF or PDF -> Images conversion."""

    mode: str  # "images_to_pdf" or "pdf_to_images"
    output_files: list[Path] = field(default_factory=list)
    page_count: int = 0
    processing_seconds: float = 0.0
    success: bool = True
    error_message: str = ""


def images_to_pdf(
    image_paths: list[Path],
    output_path: Path,
    page_size: str = "fit",  # "fit", "a4_portrait", "a4_landscape"
    margin_pt: float = 18.0,
    progress_callback: Callable[[int, int, str], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> ImagePdfReport:
    """Convert one or more local images into a single verified PDF offline."""
    start_ts = time.perf_counter()
    valid_paths = [Path(p) for p in image_paths if Path(p).is_file()]
    if not valid_paths:
        return ImagePdfReport(
            mode="images_to_pdf",
            success=False,
            error_message="No valid image files were provided.",
        )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    doc = fitz.open()
    total = len(valid_paths)
    try:
        for idx, img_path in enumerate(valid_paths, start=1):
            if cancel_check and cancel_check():
                doc.close()
                return ImagePdfReport(
                    mode="images_to_pdf",
                    success=False,
                    error_message="Cancelled by user.",
                )
            if progress_callback:
                progress_callback(idx - 1, total, f"Adding image {idx}/{total}: {img_path.name}")

            with Image.open(str(img_path)) as pil_img:
                fixed = ImageOps.exif_transpose(pil_img)
                if fixed.mode in {"RGBA", "LA", "P"}:
                    bg = Image.new("RGB", fixed.size, (255, 255, 255))
                    if fixed.mode == "P":
                        fixed = fixed.convert("RGBA")
                    bg.paste(fixed, mask=fixed.split()[-1] if "A" in fixed.mode else None)
                    fixed = bg
                elif fixed.mode != "RGB":
                    fixed = fixed.convert("RGB")

                iw, ih = fixed.size
                import io

                buf = io.BytesIO()
                fixed.save(buf, format="JPEG", quality=92)
                img_bytes = buf.getvalue()

            if page_size == "a4_portrait":
                pw, ph = 595.0, 842.0
            elif page_size == "a4_landscape":
                pw, ph = 842.0, 595.0
            else:
                # Fit page exactly to image at 72pt/96dpi scale (clamped to readable PDF bounds)
                scale = 72.0 / 96.0
                pw, ph = max(72.0, iw * scale), max(72.0, ih * scale)
                margin_pt = 0.0

            page = doc.new_page(width=pw, height=ph)
            avail_w = max(10.0, pw - 2 * margin_pt)
            avail_h = max(10.0, ph - 2 * margin_pt)
            ratio = min(avail_w / max(1, iw), avail_h / max(1, ih))
            draw_w = iw * ratio
            draw_h = ih * ratio
            x0 = (pw - draw_w) / 2.0
            y0 = (ph - draw_h) / 2.0
            page.insert_image(fitz.Rect(x0, y0, x0 + draw_w, y0 + draw_h), stream=img_bytes)

        doc.save(str(output_path), garbage=3, deflate=True)
        pages = doc.page_count
        doc.close()

        # Verify output PDF opens cleanly
        with fitz.open(str(output_path)) as check:
            if check.page_count != pages:
                raise RuntimeError("Generated PDF page count verification failed.")

        if progress_callback:
            progress_callback(total, total, f"Created PDF with {pages} page(s).")
        return ImagePdfReport(
            mode="images_to_pdf",
            output_files=[output_path],
            page_count=pages,
            processing_seconds=time.perf_counter() - start_ts,
            success=True,
        )
    except Exception as exc:
        try:
            doc.close()
        except Exception:
            pass
        return ImagePdfReport(
            mode="images_to_pdf",
            success=False,
            error_message=str(exc),
        )


def pdf_to_images(
    pdf_path: Path,
    output_dir: Path,
    image_format: str = "png",  # "png" or "jpg"
    dpi: int = 200,
    page_selection: str = "all",
    password: str | None = None,
    progress_callback: Callable[[int, int, str], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> ImagePdfReport:
    """Render selected PDF pages into PNG or JPG images offline."""
    start_ts = time.perf_counter()
    fmt = image_format.strip().lower()
    if fmt not in {"png", "jpg", "jpeg"}:
        fmt = "png"
    ext = ".jpg" if fmt in {"jpg", "jpeg"} else ".png"

    val = validate_pdf(pdf_path, password=password)
    if not val.is_valid:
        if val.needs_password:
            from pdf_smart_utility.core.security import PasswordRequiredError

            raise PasswordRequiredError(f"Password required for '{pdf_path.name}'.")
        return ImagePdfReport(
            mode="pdf_to_images",
            success=False,
            error_message="; ".join(val.errors) or "Invalid PDF file.",
        )

    output_dir.mkdir(parents=True, exist_ok=True)
    doc = fitz.open(str(pdf_path))
    if doc.needs_pass and password:
        doc.authenticate(password)

    try:
        indices = parse_page_selection(page_selection, doc.page_count)
        total = len(indices)
        zoom = max(72, min(300, int(dpi))) / 72.0
        mat = fitz.Matrix(zoom, zoom)
        outputs: list[Path] = []

        for step, page_idx in enumerate(indices, start=1):
            if cancel_check and cancel_check():
                return ImagePdfReport(
                    mode="pdf_to_images",
                    success=False,
                    error_message="Cancelled by user.",
                )
            if progress_callback:
                progress_callback(step - 1, total, f"Rendering page {page_idx + 1} ({step}/{total})...")
            page = doc[page_idx]
            pix = page.get_pixmap(matrix=mat, colorspace=fitz.csRGB, alpha=False)
            out_file = resolve_safe_output_path(
                output_dir,
                f"{pdf_path.stem}_page_{page_idx + 1:03d}",
                ext,
            )
            if ext == ".jpg":
                img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
                img.save(str(out_file), format="JPEG", quality=92)
            else:
                pix.save(str(out_file))
            outputs.append(out_file)

        if progress_callback:
            progress_callback(total, total, f"Rendered {len(outputs)} image(s).")
        return ImagePdfReport(
            mode="pdf_to_images",
            output_files=outputs,
            page_count=len(outputs),
            processing_seconds=time.perf_counter() - start_ts,
            success=True,
        )
    finally:
        doc.close()
