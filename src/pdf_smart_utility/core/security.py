"""Security validation, path sanitization, safe temp dirs, and safe subprocess execution.

All PDF files are treated as untrusted input.
No network calls, no JavaScript execution, no attachment auto-opening, no URI following.
"""

from __future__ import annotations

import contextlib
import gc
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Iterator
from pathlib import Path

import fitz  # PyMuPDF

from pdf_smart_utility.config import MAX_FILE_SIZE_BYTES, MAX_PAGE_COUNT, MAX_PROCESSING_SECONDS
from pdf_smart_utility.core.models import SecurityReport

PDF_MAGIC = b"%PDF-"
_INVALID_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED_WINDOWS_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


class SecurityError(Exception):
    """Raised when a file or path violates security policy."""


class PasswordRequiredError(SecurityError):
    """Raised when a PDF is encrypted and requires a valid password."""


def format_bytes(num_bytes: int) -> str:
    """Format byte counts into human-readable units."""
    if num_bytes < 0:
        return "0 B"
    units = ["B", "KB", "MB", "GB", "TB"]
    value = float(num_bytes)
    for unit in units:
        if value < 1024.0 or unit == units[-1]:
            if unit == "B":
                return f"{int(value)} B"
            return f"{value:.2f} {unit}"
        value /= 1024.0
    return f"{value:.2f} TB"


def sanitize_filename(name: str, fallback: str = "document") -> str:
    """Sanitize a filename against path traversal, control chars, and Windows reserved names."""
    # Strip any directory components first
    base = Path(name).name
    # Remove null bytes and illegal Windows filename characters
    cleaned = _INVALID_FILENAME_CHARS.sub("_", base).strip(" .")
    # Collapse repeated dots or spaces
    cleaned = re.sub(r"\.{2,}", ".", cleaned)
    if not cleaned:
        cleaned = fallback

    stem = Path(cleaned).stem.upper()
    if stem in _RESERVED_WINDOWS_NAMES:
        cleaned = f"_{cleaned}"

    # Limit filename length to keep paths safely below Windows MAX_PATH
    if len(cleaned) > 160:
        p = Path(cleaned)
        cleaned = f"{p.stem[:145]}{p.suffix[:15]}"
    return cleaned


def resolve_safe_output_path(
    output_dir: Path,
    filename: str,
    extension: str,
    avoid_overwrite_of: Path | None = None,
) -> Path:
    """Resolve an output file path guaranteed to stay inside output_dir and never overwrite source.

    Raises SecurityError on path traversal attempts.
    """
    out_dir_resolved = Path(output_dir).resolve()
    out_dir_resolved.mkdir(parents=True, exist_ok=True)

    ext = extension if extension.startswith(".") else f".{extension}"
    safe_base = sanitize_filename(Path(filename).stem)
    candidate = (out_dir_resolved / f"{safe_base}{ext}").resolve()

    # Verify candidate is strictly inside out_dir_resolved
    try:
        candidate.relative_to(out_dir_resolved)
    except ValueError as exc:
        raise SecurityError(f"Path traversal blocked for output filename: {filename}") from exc

    source_resolved = avoid_overwrite_of.resolve() if avoid_overwrite_of is not None else None

    counter = 1
    while candidate.exists() or (source_resolved is not None and candidate == source_resolved):
        candidate = (out_dir_resolved / f"{safe_base}_{counter}{ext}").resolve()
        candidate.relative_to(out_dir_resolved)
        counter += 1
        if counter > 9999:
            raise SecurityError("Too many conflicting output filenames in target directory.")

    return candidate


@contextlib.contextmanager
def safe_temp_dir(prefix: str = "pdfsmart_") -> Iterator[Path]:
    """Create a private temporary directory and guarantee cleanup on exit."""
    tmp_path = Path(tempfile.mkdtemp(prefix=prefix))
    try:
        yield tmp_path
    finally:
        shutil.rmtree(tmp_path, ignore_errors=True)


def clear_app_caches(
    extra_dirs: list[Path | None] | None = None,
    temp_root: Path | None = None,
) -> int:
    """Clear all temporary/staging cache folders created by PDF Smart Utility.

    Removes:
    - Any explicitly supplied staging directories (``extra_dirs``)
    - All ``pdfsmart_*`` temp/cache folders and files in the system temp folder
    - Any ``cache``/``tmp`` folders or ``*.tmp``/``*.part`` files inside local app data
    - PyMuPDF's in-memory render/document store cache

    Never touches user source PDFs, downloaded output files, ``settings.json``, or ``history.db``.
    Returns the number of cache files/folders removed.
    """
    removed = 0

    try:
        fitz.TOOLS.store_shrink(100)
    except Exception:
        pass
    gc.collect()

    seen: set[str] = set()

    def _remove_path(p: Path) -> None:
        nonlocal removed
        try:
            key = str(p.resolve())
        except OSError:
            key = str(p)
        if key in seen or not p.exists():
            return
        seen.add(key)
        try:
            if p.is_dir():
                shutil.rmtree(p, ignore_errors=True)
            else:
                p.unlink(missing_ok=True)
            if not p.exists():
                removed += 1
        except OSError:
            pass

    if extra_dirs:
        for d in extra_dirs:
            if d is not None:
                _remove_path(Path(d))

    t_root = Path(temp_root) if temp_root is not None else Path(tempfile.gettempdir())
    if t_root.is_dir():
        try:
            for entry in t_root.iterdir():
                if entry.name.startswith("pdfsmart_"):
                    _remove_path(entry)
        except OSError:
            pass

    try:
        from pdf_smart_utility.config import get_app_data_dir

        app_dir = get_app_data_dir()
        if app_dir.is_dir():
            for entry in app_dir.iterdir():
                lname = entry.name.lower()
                if entry.is_dir() and lname in {"cache", "caches", "tmp", "temp", "staging"}:
                    _remove_path(entry)
                elif entry.is_file() and (lname.endswith(".tmp") or lname.endswith(".part")):
                    _remove_path(entry)
    except Exception:
        pass

    return removed


def run_safe_subprocess(
    args: list[str],
    timeout_seconds: int = MAX_PROCESSING_SECONDS,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[bytes]:
    """Execute a local binary safely without shell interpolation or visible console windows."""
    if not isinstance(args, list) or not args or not all(isinstance(a, str) for a in args):
        raise SecurityError("Subprocess arguments must be a non-empty list of strings.")

    exe_path = Path(args[0])
    if not exe_path.is_file():
        raise SecurityError(f"Executable not found: {exe_path}")

    creation_flags = 0
    if os.name == "nt":
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

    return subprocess.run(
        args,
        shell=False,
        check=False,
        capture_output=True,
        timeout=min(timeout_seconds, MAX_PROCESSING_SECONDS),
        env=env,
        creationflags=creation_flags,
    )


def parse_page_selection(selection: str, total_pages: int) -> list[int]:
    """Parse a 1-based page selection string (e.g. 'all', '1,3-5') into sorted 0-based indices."""
    if total_pages <= 0:
        return []
    text = (selection or "all").strip().lower()
    if text in {"", "all", "*"}:
        return list(range(total_pages))

    indices: set[int] = set()
    for part in text.split(","):
        token = part.strip()
        if not token:
            continue
        if "-" in token:
            bounds = token.split("-", 1)
            try:
                start = int(bounds[0].strip())
                end = int(bounds[1].strip())
            except ValueError as exc:
                raise ValueError(f"Invalid page range: '{token}'") from exc
            if start > end:
                start, end = end, start
            for p in range(max(1, start), min(total_pages, end) + 1):
                indices.add(p - 1)
        else:
            try:
                p = int(token)
            except ValueError as exc:
                raise ValueError(f"Invalid page number: '{token}'") from exc
            if 1 <= p <= total_pages:
                indices.add(p - 1)

    if not indices:
        raise ValueError(
            f"No valid pages in selection '{selection}' for a {total_pages}-page document."
        )
    return sorted(indices)


def validate_pdf(
    file_path: str | Path,
    password: str | None = None,
    max_file_size_bytes: int = MAX_FILE_SIZE_BYTES,
    max_page_count: int = MAX_PAGE_COUNT,
) -> SecurityReport:
    """Validate an untrusted PDF file before any processing occurs.

    Checks:
    - Regular file existence and size limits
    - %PDF- header signature
    - Structural readability (corrupted/malformed detection)
    - Encryption status (never bypasses encryption)
    - Page count limits
    - Presence of embedded JavaScript, attachments, or external links (reported as warnings;
      never executed or followed)
    """
    path = Path(file_path)
    report = SecurityReport(file_path=path, is_valid=False)

    if not path.exists() or not path.is_file():
        report.errors.append("File does not exist or is not a regular file.")
        return report

    if path.suffix.lower() != ".pdf":
        report.warnings.append("File does not have a .pdf extension; validating header strictly.")

    try:
        file_size = path.stat().st_size
    except OSError as exc:
        report.errors.append(f"Unable to access file metadata: {exc}")
        return report

    report.file_size_bytes = file_size
    if file_size == 0:
        report.errors.append("PDF file is empty (0 bytes).")
        return report
    if file_size > max_file_size_bytes:
        report.errors.append(
            f"File size ({format_bytes(file_size)}) exceeds the security limit "
            f"of {format_bytes(max_file_size_bytes)}."
        )
        return report

    # Verify PDF magic bytes within first 1024 bytes (per PDF spec)
    try:
        with path.open("rb") as fh:
            header = fh.read(1024)
    except OSError as exc:
        report.errors.append(f"Cannot read file: {exc}")
        return report

    if PDF_MAGIC not in header:
        report.errors.append("Invalid PDF header: missing '%PDF-' signature.")
        return report

    doc: fitz.Document | None = None
    try:
        doc = fitz.open(str(path))
        if not doc.is_pdf:
            report.errors.append("File is not a valid PDF document.")
            return report

        report.is_encrypted = bool(doc.is_encrypted)
        if doc.needs_pass:
            if password:
                auth_result = doc.authenticate(password)
                if not auth_result:
                    report.needs_password = True
                    report.errors.append("Incorrect PDF password.")
                    return report
            else:
                report.needs_password = True
                report.errors.append("PDF is password-protected.")
                return report

        page_count = doc.page_count
        report.page_count = page_count
        if page_count <= 0:
            report.errors.append("PDF contains 0 pages.")
            return report
        if page_count > max_page_count:
            report.errors.append(
                f"Page count ({page_count}) exceeds the security limit of {max_page_count} pages."
            )
            return report

        # Static active-content inspection (read-only; nothing is executed)
        try:
            catalog_xref = doc.pdf_catalog()
            if catalog_xref:
                catalog_str = doc.xref_object(catalog_xref, compressed=False)
                if any(tok in catalog_str for tok in ("/JavaScript", "/JS", "/AA", "/Launch")):
                    report.has_javascript = True
                    report.warnings.append(
                        "PDF contains embedded JavaScript or auto-actions (blocked and never executed)."
                    )
        except Exception:
            pass

        try:
            if doc.embfile_count() > 0:
                report.has_embedded_files = True
                report.warnings.append(
                    f"PDF contains {doc.embfile_count()} embedded attachment(s) (ignored for safety)."
                )
        except Exception:
            pass

        # Sample up to first 25 pages for external links or page-level JS actions
        sample_pages = min(page_count, 25)
        for idx in range(sample_pages):
            page = doc.load_page(idx)
            for link in page.get_links():
                uri = link.get("uri")
                if uri:
                    report.has_external_links = True
                    break
            if report.has_external_links:
                report.warnings.append(
                    "PDF contains external hyperlinks (ignored; never followed)."
                )
                break

        report.is_valid = True
        return report

    except Exception as exc:
        report.errors.append(f"Corrupted or malformed PDF: {exc}")
        return report
    finally:
        if doc is not None:
            doc.close()
