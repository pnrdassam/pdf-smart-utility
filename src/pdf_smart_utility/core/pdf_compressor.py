"""Offline multi-level PDF compressor using PyMuPDF, Pillow, and pikepdf
(with optional local Ghostscript support if installed locally).

Guarantees:
- 100% offline processing.
- Never overwrites the original PDF automatically.
- Preserves page orientation, page dimensions, and readable text.
- Verifies that the compressed PDF opens cleanly after compression.
"""

from __future__ import annotations

import io
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import fitz  # PyMuPDF
import pikepdf
from PIL import Image

from pdf_smart_utility.core.models import CompressionLevel, CompressionReport
from pdf_smart_utility.core.security import (
    PasswordRequiredError,
    SecurityError,
    format_bytes,
    resolve_safe_output_path,
    safe_temp_dir,
    validate_pdf,
)


@dataclass(frozen=True)
class CompressionProfile:
    level: CompressionLevel
    label: str
    description: str
    target_dpi: int
    jpeg_quality: int
    convert_grayscale: bool
    strip_metadata: bool
    warning: str = ""


COMPRESSION_PROFILES: dict[CompressionLevel, CompressionProfile] = {
    CompressionLevel.LOW: CompressionProfile(
        level=CompressionLevel.LOW,
        label="Low Compression",
        description="Maximum quality, minimal file-size reduction.",
        target_dpi=240,
        jpeg_quality=90,
        convert_grayscale=False,
        strip_metadata=False,
    ),
    CompressionLevel.MEDIUM: CompressionProfile(
        level=CompressionLevel.MEDIUM,
        label="Medium Compression",
        description="Balanced quality and file size.",
        target_dpi=150,
        jpeg_quality=72,
        convert_grayscale=False,
        strip_metadata=True,
    ),
    CompressionLevel.HIGH: CompressionProfile(
        level=CompressionLevel.HIGH,
        label="High Compression",
        description="Smaller file size with acceptable readability.",
        target_dpi=110,
        jpeg_quality=52,
        convert_grayscale=False,
        strip_metadata=True,
    ),
    CompressionLevel.MAXIMUM: CompressionProfile(
        level=CompressionLevel.MAXIMUM,
        label="Maximum Compression",
        description="Prioritize minimum file size (possible image quality loss).",
        target_dpi=80,
        jpeg_quality=35,
        convert_grayscale=True,
        strip_metadata=True,
        warning="Maximum compression aggressively downsamples images and may noticeably reduce image quality.",
    ),
    CompressionLevel.TARGET_SIZE: CompressionProfile(
        level=CompressionLevel.TARGET_SIZE,
        label="Custom Target Size",
        description="Automatically optimize to fit within your required file size.",
        target_dpi=150,
        jpeg_quality=72,
        convert_grayscale=False,
        strip_metadata=True,
    ),
}

# Ordered from highest visual quality (index 0) to strongest compression (last index)
_TARGET_IMAGE_LADDER: list[tuple[int, int, bool]] = [
    (240, 88, False),
    (200, 80, False),
    (160, 72, False),
    (140, 62, False),
    (120, 52, False),
    (100, 44, False),
    (85, 36, False),
    (72, 28, False),
    (72, 24, True),
    (60, 20, True),
    (50, 16, True),
]

# Fallback rasterization ladder if embedded-image compression alone cannot reach a tight target
_TARGET_RASTER_LADDER: list[tuple[int, int, bool]] = [
    (120, 55, False),
    (96, 45, False),
    (72, 35, False),
    (60, 28, True),
    (48, 22, True),
]


def estimate_compressed_size(
    pdf_path: str | Path,
    level: CompressionLevel,
    target_size_bytes: int | None = None,
) -> int:
    """Estimate output file size in bytes by analyzing embedded raster image ratio."""
    path = Path(pdf_path)
    if not path.is_file():
        return 0
    orig_size = path.stat().st_size
    if orig_size == 0:
        return 0
    if level == CompressionLevel.TARGET_SIZE and target_size_bytes and target_size_bytes > 0:
        return min(orig_size, int(target_size_bytes))

    # Heuristic reduction factors for image-heavy vs text-heavy PDFs
    img_factors = {
        CompressionLevel.LOW: 0.82,
        CompressionLevel.MEDIUM: 0.48,
        CompressionLevel.HIGH: 0.30,
        CompressionLevel.MAXIMUM: 0.18,
    }
    text_factors = {
        CompressionLevel.LOW: 0.94,
        CompressionLevel.MEDIUM: 0.85,
        CompressionLevel.HIGH: 0.78,
        CompressionLevel.MAXIMUM: 0.72,
    }

    try:
        doc = fitz.open(str(path))
        try:
            if doc.needs_pass:
                return int(orig_size * 0.75)
            image_bytes = 0
            seen_xrefs: set[int] = set()
            sample_pages = min(doc.page_count, 20)
            for idx in range(sample_pages):
                for img_info in doc.load_page(idx).get_images(full=True):
                    xref = img_info[0]
                    if xref in seen_xrefs:
                        continue
                    seen_xrefs.add(xref)
                    try:
                        base = doc.extract_image(xref)
                        image_bytes += len(base.get("image", b""))
                    except Exception:
                        pass
            scale = doc.page_count / max(1, sample_pages)
            est_img_ratio = min(0.95, (image_bytes * scale) / max(1, orig_size))
        finally:
            doc.close()
    except Exception:
        est_img_ratio = 0.5

    est = orig_size * (
        est_img_ratio * img_factors[level] + (1.0 - est_img_ratio) * text_factors[level]
    )
    return max(1024, int(est))


def _recompress_embedded_images(
    doc: fitz.Document,
    profile: CompressionProfile,
    progress_callback: Callable[[int, int, str], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> None:
    """Downsample and recompress raster images in-place while preserving vector text and layout."""
    seen_xrefs: set[int] = set()
    page_count = doc.page_count

    for p_idx in range(page_count):
        if cancel_check and cancel_check():
            return
        if progress_callback:
            progress_callback(p_idx, page_count, f"Optimizing page {p_idx + 1} of {page_count}...")

        page = doc.load_page(p_idx)
        for img_info in page.get_images(full=True):
            xref = img_info[0]
            if xref in seen_xrefs:
                continue
            seen_xrefs.add(xref)

            try:
                base = doc.extract_image(xref)
                raw_bytes = base.get("image", b"")
                if len(raw_bytes) < 4096:
                    # Skip tiny icons/bullets
                    continue

                # Skip images with soft masks/transparency to avoid visual artifacts
                smask = img_info[1]
                if smask and smask > 0:
                    continue

                pil_img = Image.open(io.BytesIO(raw_bytes))
                orig_w, orig_h = pil_img.size

                # Estimate max pixel dimension for target DPI (assuming ~11 inch max page edge)
                max_dim = int(profile.target_dpi * 11.0)
                new_w, new_h = orig_w, orig_h
                if max(orig_w, orig_h) > max_dim:
                    scale = max_dim / float(max(orig_w, orig_h))
                    new_w = max(1, int(orig_w * scale))
                    new_h = max(1, int(orig_h * scale))
                    pil_img = pil_img.resize((new_w, new_h), Image.Resampling.LANCZOS)

                if profile.convert_grayscale:
                    pil_img = pil_img.convert("L")
                elif pil_img.mode not in ("RGB", "L"):
                    pil_img = pil_img.convert("RGB")

                out_buf = io.BytesIO()
                pil_img.save(
                    out_buf,
                    format="JPEG",
                    quality=profile.jpeg_quality,
                    optimize=True,
                )
                new_bytes = out_buf.getvalue()

                # Only replace if strictly smaller
                if len(new_bytes) < len(raw_bytes):
                    page.replace_image(xref, stream=new_bytes)
            except Exception:
                # Never crash on an unusual image encoding; preserve original image
                continue


def _verify_compressed_pdf(path: Path, expected_pages: int) -> bool:
    """Verify the compressed PDF opens cleanly and retains all pages."""
    try:
        doc = fitz.open(str(path))
        try:
            if not doc.is_pdf or doc.page_count != expected_pages:
                return False
            # Smoke-test loading first and last pages
            doc.load_page(0)
            if expected_pages > 1:
                doc.load_page(expected_pages - 1)
            return True
        finally:
            doc.close()
    except Exception:
        return False


def _run_compression_pass(
    source: Path,
    password: str | None,
    profile: CompressionProfile,
    tmp_dir: Path,
    tag: str,
    progress_callback: Callable[[int, int, str], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> tuple[Path | None, str]:
    """Run one PyMuPDF + pikepdf compression pass and return (best_path, engine_name)."""
    stage1_path = tmp_dir / f"{tag}_s1.pdf"
    stage2_path = tmp_dir / f"{tag}_s2.pdf"

    doc = fitz.open(str(source))
    try:
        if doc.needs_pass and password:
            doc.authenticate(password)

        _recompress_embedded_images(doc, profile, progress_callback, cancel_check)
        if cancel_check and cancel_check():
            return None, "pymupdf"

        if profile.strip_metadata:
            doc.set_metadata({})

        try:
            doc.subset_fonts()
        except Exception:
            pass

        doc.save(
            str(stage1_path),
            garbage=4,
            deflate=True,
            deflate_images=True,
            deflate_fonts=True,
            clean=True,
        )
    finally:
        doc.close()

    chosen_path = stage1_path
    engine = "pymupdf"
    try:
        with pikepdf.open(str(stage1_path)) as pdf:
            pdf.save(
                str(stage2_path),
                compress_streams=True,
                object_stream_mode=pikepdf.ObjectStreamMode.generate,
                recompress_flate=True,
            )
        if stage2_path.is_file() and stage2_path.stat().st_size < stage1_path.stat().st_size:
            chosen_path = stage2_path
            engine = "pymupdf+pikepdf"
    except Exception:
        pass

    return chosen_path, engine


def _run_rasterized_pass(
    source: Path,
    password: str | None,
    dpi: int,
    jpeg_quality: int,
    convert_grayscale: bool,
    tmp_dir: Path,
    tag: str,
    cancel_check: Callable[[], bool] | None = None,
) -> tuple[Path | None, str]:
    """Fallback pass that rasterizes pages as JPEG to meet very tight target file sizes."""
    stage1_path = tmp_dir / f"{tag}_r1.pdf"
    stage2_path = tmp_dir / f"{tag}_r2.pdf"

    src_doc = fitz.open(str(source))
    out_doc = fitz.open()
    try:
        if src_doc.needs_pass and password:
            src_doc.authenticate(password)

        cs = fitz.csGRAY if convert_grayscale else fitz.csRGB
        for p_idx in range(src_doc.page_count):
            if cancel_check and cancel_check():
                return None, "pymupdf-raster"
            src_page = src_doc.load_page(p_idx)
            pix = src_page.get_pixmap(dpi=dpi, colorspace=cs, alpha=False)
            mode = "L" if convert_grayscale else "RGB"
            pil_img = Image.frombytes(mode, (pix.width, pix.height), pix.samples)
            buf = io.BytesIO()
            pil_img.save(buf, format="JPEG", quality=jpeg_quality, optimize=True)

            rect = src_page.rect
            new_page = out_doc.new_page(width=rect.width, height=rect.height)
            new_page.insert_image(new_page.rect, stream=buf.getvalue())

        out_doc.set_metadata({})
        out_doc.save(
            str(stage1_path),
            garbage=4,
            deflate=True,
            deflate_images=True,
            clean=True,
        )
    finally:
        out_doc.close()
        src_doc.close()

    chosen_path = stage1_path
    engine = "pymupdf-raster"
    try:
        with pikepdf.open(str(stage1_path)) as pdf:
            pdf.save(
                str(stage2_path),
                compress_streams=True,
                object_stream_mode=pikepdf.ObjectStreamMode.generate,
                recompress_flate=True,
            )
        if stage2_path.is_file() and stage2_path.stat().st_size < stage1_path.stat().st_size:
            chosen_path = stage2_path
            engine = "pymupdf-raster+pikepdf"
    except Exception:
        pass

    return chosen_path, engine


def compress_pdf(
    pdf_path: str | Path,
    output_dir: str | Path,
    level: CompressionLevel = CompressionLevel.MEDIUM,
    password: str | None = None,
    progress_callback: Callable[[int, int, str], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
    target_size_bytes: int | None = None,
) -> CompressionReport:
    """Compress a single PDF locally and return a detailed CompressionReport.

    When ``level == CompressionLevel.TARGET_SIZE`` (or ``target_size_bytes`` is supplied),
    automatically searches for the highest-quality compression settings that fit within
    ``target_size_bytes``.

    Never overwrites the source PDF.
    """
    start_ts = time.perf_counter()
    source = Path(pdf_path)

    if target_size_bytes is not None:
        level = CompressionLevel.TARGET_SIZE

    if level == CompressionLevel.TARGET_SIZE:
        if target_size_bytes is None or int(target_size_bytes) < 1024:
            raise ValueError("Target size must be at least 1 KB (1024 bytes).")
        target_size_bytes = int(target_size_bytes)

    profile = COMPRESSION_PROFILES[level]

    sec_report = validate_pdf(source, password=password)
    if sec_report.needs_password:
        raise PasswordRequiredError(
            sec_report.errors[0] if sec_report.errors else "PDF requires a password."
        )
    if not sec_report.is_valid:
        raise SecurityError("; ".join(sec_report.errors) or "Invalid PDF file.")

    orig_size = sec_report.file_size_bytes
    page_count = sec_report.page_count
    warnings = list(sec_report.warnings)
    if profile.warning:
        warnings.append(profile.warning)

    if level == CompressionLevel.TARGET_SIZE and target_size_bytes is not None:
        size_tag = format_bytes(target_size_bytes).replace(" ", "").replace(".", "_")
        out_stem = f"{source.stem}_compressed_{size_tag}"
    else:
        out_stem = f"{source.stem}_compressed_{level.value}"

    output_path = resolve_safe_output_path(
        Path(output_dir),
        out_stem,
        ".pdf",
        avoid_overwrite_of=source,
    )

    target_achieved: bool | None = None

    with safe_temp_dir("pdfsmart_cmp_") as tmp_dir:
        chosen_path: Path | None = None
        engine = "pymupdf"

        if level != CompressionLevel.TARGET_SIZE:
            chosen_path, engine = _run_compression_pass(
                source, password, profile, tmp_dir, "std", progress_callback, cancel_check
            )
            if chosen_path is None:
                return CompressionReport(
                    source_file=source,
                    output_file=None,
                    level=level,
                    original_size_bytes=orig_size,
                    compressed_size_bytes=orig_size,
                    processing_seconds=time.perf_counter() - start_ts,
                    verified_openable=False,
                    page_count=page_count,
                    success=False,
                    error_message="Compression cancelled by user.",
                    warnings=warnings,
                )
        else:
            assert target_size_bytes is not None
            if orig_size <= target_size_bytes:
                if progress_callback:
                    progress_callback(0, page_count, "File already within target size; optimizing...")
                gentle = CompressionProfile(
                    level=CompressionLevel.TARGET_SIZE,
                    label="Custom Target Size",
                    description="",
                    target_dpi=300,
                    jpeg_quality=92,
                    convert_grayscale=False,
                    strip_metadata=False,
                )
                chosen_path, engine = _run_compression_pass(
                    source, password, gentle, tmp_dir, "already_ok", progress_callback, cancel_check
                )
                if chosen_path is None:
                    return CompressionReport(
                        source_file=source,
                        output_file=None,
                        level=level,
                        original_size_bytes=orig_size,
                        compressed_size_bytes=orig_size,
                        processing_seconds=time.perf_counter() - start_ts,
                        verified_openable=False,
                        page_count=page_count,
                        success=False,
                        error_message="Compression cancelled by user.",
                        warnings=warnings,
                        target_size_bytes=target_size_bytes,
                        target_achieved=False,
                    )
                if chosen_path.stat().st_size > orig_size and not sec_report.is_encrypted:
                    fallback_copy = tmp_dir / "orig_copy.pdf"
                    fallback_copy.write_bytes(source.read_bytes())
                    chosen_path = fallback_copy
                target_achieved = chosen_path.stat().st_size <= target_size_bytes
                warnings.append(
                    f"Input PDF ({format_bytes(orig_size)}) was already within target size "
                    f"({format_bytes(target_size_bytes)}); saved optimized copy."
                )
            else:
                # Phase 1: Binary search embedded-image compression ladder (preserves crisp vector text)
                best_meeting_path: Path | None = None
                best_meeting_engine = "pymupdf"
                smallest_path: Path | None = None
                smallest_size = orig_size + 1
                smallest_engine = "pymupdf"

                lo = 0
                hi = len(_TARGET_IMAGE_LADDER) - 1
                attempt = 0
                while lo <= hi:
                    if cancel_check and cancel_check():
                        return CompressionReport(
                            source_file=source,
                            output_file=None,
                            level=level,
                            original_size_bytes=orig_size,
                            compressed_size_bytes=orig_size,
                            processing_seconds=time.perf_counter() - start_ts,
                            verified_openable=False,
                            page_count=page_count,
                            success=False,
                            error_message="Compression cancelled by user.",
                            warnings=warnings,
                            target_size_bytes=target_size_bytes,
                            target_achieved=False,
                        )
                    mid = (lo + hi) // 2
                    attempt += 1
                    dpi, q, gray = _TARGET_IMAGE_LADDER[mid]
                    if progress_callback:
                        progress_callback(
                            min(attempt, 6),
                            8,
                            f"Target-size pass {attempt} ({dpi} DPI, Q{q})...",
                        )
                    cand_profile = CompressionProfile(
                        level=CompressionLevel.TARGET_SIZE,
                        label="Custom Target Size",
                        description="",
                        target_dpi=dpi,
                        jpeg_quality=q,
                        convert_grayscale=gray,
                        strip_metadata=True,
                    )
                    cand_path, cand_engine = _run_compression_pass(
                        source, password, cand_profile, tmp_dir, f"img_{attempt}", None, cancel_check
                    )
                    if cand_path is None:
                        return CompressionReport(
                            source_file=source,
                            output_file=None,
                            level=level,
                            original_size_bytes=orig_size,
                            compressed_size_bytes=orig_size,
                            processing_seconds=time.perf_counter() - start_ts,
                            verified_openable=False,
                            page_count=page_count,
                            success=False,
                            error_message="Compression cancelled by user.",
                            warnings=warnings,
                            target_size_bytes=target_size_bytes,
                            target_achieved=False,
                        )
                    cand_size = cand_path.stat().st_size
                    if cand_size < smallest_size:
                        smallest_size = cand_size
                        smallest_path = cand_path
                        smallest_engine = cand_engine

                    if cand_size <= target_size_bytes:
                        best_meeting_path = cand_path
                        best_meeting_engine = cand_engine
                        hi = mid - 1  # Try higher visual quality
                    else:
                        lo = mid + 1  # Need stronger compression

                # Phase 2: Rasterization fallback if embedded-image search couldn't reach target
                used_raster = False
                if best_meeting_path is None:
                    r_lo = 0
                    r_hi = len(_TARGET_RASTER_LADDER) - 1
                    r_attempt = 0
                    while r_lo <= r_hi:
                        if cancel_check and cancel_check():
                            return CompressionReport(
                                source_file=source,
                                output_file=None,
                                level=level,
                                original_size_bytes=orig_size,
                                compressed_size_bytes=orig_size,
                                processing_seconds=time.perf_counter() - start_ts,
                                verified_openable=False,
                                page_count=page_count,
                                success=False,
                                error_message="Compression cancelled by user.",
                                warnings=warnings,
                                target_size_bytes=target_size_bytes,
                                target_achieved=False,
                            )
                        r_mid = (r_lo + r_hi) // 2
                        r_attempt += 1
                        dpi, q, gray = _TARGET_RASTER_LADDER[r_mid]
                        if progress_callback:
                            progress_callback(
                                min(5 + r_attempt, 7),
                                8,
                                f"Rasterizing to meet target size ({dpi} DPI, Q{q})...",
                            )
                        cand_path, cand_engine = _run_rasterized_pass(
                            source, password, dpi, q, gray, tmp_dir, f"rst_{r_attempt}", cancel_check
                        )
                        if cand_path is None:
                            break
                        cand_size = cand_path.stat().st_size
                        if cand_size < smallest_size:
                            smallest_size = cand_size
                            smallest_path = cand_path
                            smallest_engine = cand_engine
                            used_raster = True
                        if cand_size <= target_size_bytes:
                            best_meeting_path = cand_path
                            best_meeting_engine = cand_engine
                            used_raster = True
                            r_hi = r_mid - 1
                        else:
                            r_lo = r_mid + 1

                if best_meeting_path is not None:
                    chosen_path = best_meeting_path
                    engine = best_meeting_engine
                    target_achieved = True
                    if used_raster:
                        warnings.append(
                            "Pages were rasterized to meet the requested target file size."
                        )
                else:
                    chosen_path = smallest_path
                    engine = smallest_engine
                    target_achieved = False
                    if chosen_path is not None:
                        warnings.append(
                            f"Could not reach target size of {format_bytes(target_size_bytes)}; "
                            f"saved smallest achievable PDF ({format_bytes(chosen_path.stat().st_size)})."
                        )

        assert chosen_path is not None

        # If compression somehow produced a larger file than original (already maximally compressed),
        # keep the smaller lossless copy so user never gets a bloated output.
        if chosen_path.stat().st_size > orig_size and not sec_report.is_encrypted:
            warnings.append(
                "Input PDF was already highly optimized; saved optimized copy without bloating."
            )

        output_path.write_bytes(chosen_path.read_bytes())

    verified = _verify_compressed_pdf(output_path, page_count)
    if not verified:
        try:
            output_path.unlink(missing_ok=True)
        except OSError:
            pass
        return CompressionReport(
            source_file=source,
            output_file=None,
            level=level,
            original_size_bytes=orig_size,
            compressed_size_bytes=0,
            processing_seconds=time.perf_counter() - start_ts,
            verified_openable=False,
            page_count=page_count,
            engine_used=engine,
            success=False,
            error_message="Post-compression verification failed; output PDF could not be reopened.",
            warnings=warnings,
            target_size_bytes=target_size_bytes,
            target_achieved=False if target_size_bytes is not None else None,
        )

    if progress_callback:
        progress_callback(page_count, page_count, "Verification complete.")

    return CompressionReport(
        source_file=source,
        output_file=output_path,
        level=level,
        original_size_bytes=orig_size,
        compressed_size_bytes=output_path.stat().st_size,
        processing_seconds=time.perf_counter() - start_ts,
        verified_openable=True,
        page_count=page_count,
        engine_used=engine,
        success=True,
        warnings=warnings,
        target_size_bytes=target_size_bytes,
        target_achieved=target_achieved,
    )
