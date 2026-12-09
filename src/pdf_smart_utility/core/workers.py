"""Background QThread workers for non-blocking PDF extraction and compression."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QThread, Signal

from pdf_smart_utility.core.models import (
    CompressionLevel,
    CompressionReport,
    ExtractedTable,
    ExtractionOptions,
)
from pdf_smart_utility.core.pdf_compressor import compress_pdf
from pdf_smart_utility.core.pdf_extractor import extract_tables_from_pdf
from pdf_smart_utility.core.pdf_merger import MergeReport, merge_pdfs
from pdf_smart_utility.core.pdf_splitter import SplitReport, split_pdf
from pdf_smart_utility.core.pdf_to_word import WordConversionReport, convert_pdf_to_word
from pdf_smart_utility.core.security import PasswordRequiredError, resolve_safe_output_path


class ExtractionWorker(QThread):
    """Runs PDF table extraction (and optional OCR) in a background thread."""

    progress = Signal(int, int, str)  # current, total, status_text
    finished_tables = Signal(list, list)  # list[ExtractedTable], list[str] warnings
    password_required = Signal(str)  # file_path
    error_occurred = Signal(str)

    def __init__(
        self,
        pdf_paths: list[Path],
        options: ExtractionOptions,
        passwords: dict[str, str] | None = None,
    ) -> None:
        super().__init__()
        self.pdf_paths = pdf_paths
        self.options = options
        self.passwords = passwords or {}
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    def is_cancelled(self) -> bool:
        return self._cancelled

    def run(self) -> None:
        all_tables: list[ExtractedTable] = []
        all_warnings: list[str] = []
        total_files = len(self.pdf_paths)

        for file_idx, pdf_path in enumerate(self.pdf_paths, start=1):
            if self._cancelled:
                all_warnings.append("Batch extraction cancelled.")
                break

            file_opts = ExtractionOptions(
                page_selection=self.options.page_selection,
                mode=self.options.mode,
                header_row_index=self.options.header_row_index,
                force_ocr=self.options.force_ocr,
                auto_ocr_scans=self.options.auto_ocr_scans,
                auto_rotate=self.options.auto_rotate,
                auto_deskew=self.options.auto_deskew,
                ocr_dpi=self.options.ocr_dpi,
                low_confidence_threshold=self.options.low_confidence_threshold,
                preserve_leading_zeros=self.options.preserve_leading_zeros,
                manual_bbox=self.options.manual_bbox,
                explicit_vertical_lines=list(self.options.explicit_vertical_lines),
                explicit_horizontal_lines=list(self.options.explicit_horizontal_lines),
                password=self.passwords.get(str(pdf_path), self.options.password),
            )

            def _on_progress(cur: int, tot: int, msg: str) -> None:
                prefix = f"[{file_idx}/{total_files}] {pdf_path.name}: " if total_files > 1 else ""
                self.progress.emit(cur, max(1, tot), f"{prefix}{msg}")

            try:
                tables, warnings = extract_tables_from_pdf(
                    pdf_path,
                    options=file_opts,
                    progress_callback=_on_progress,
                    cancel_check=self.is_cancelled,
                )
                all_tables.extend(tables)
                all_warnings.extend(warnings)
            except PasswordRequiredError:
                self.password_required.emit(str(pdf_path))
                return
            except Exception as exc:
                self.error_occurred.emit(f"{pdf_path.name}: {exc}")
                return

        self.finished_tables.emit(all_tables, all_warnings)


class CompressionWorker(QThread):
    """Runs batch PDF compression in a background thread."""

    progress = Signal(int, int, str)
    file_completed = Signal(object)  # CompressionReport
    all_finished = Signal(list)  # list[CompressionReport]
    password_required = Signal(str)
    error_occurred = Signal(str)

    def __init__(
        self,
        pdf_paths: list[Path],
        output_dir: Path,
        level: CompressionLevel,
        passwords: dict[str, str] | None = None,
        target_size_bytes: int | None = None,
    ) -> None:
        super().__init__()
        self.pdf_paths = pdf_paths
        self.output_dir = output_dir
        self.level = level
        self.passwords = passwords or {}
        self.target_size_bytes = target_size_bytes
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    def is_cancelled(self) -> bool:
        return self._cancelled

    def run(self) -> None:
        reports: list[CompressionReport] = []
        total_files = len(self.pdf_paths)

        for idx, pdf_path in enumerate(self.pdf_paths, start=1):
            if self._cancelled:
                break

            def _on_progress(cur: int, tot: int, msg: str) -> None:
                prefix = f"[{idx}/{total_files}] {pdf_path.name}: "
                self.progress.emit(cur, max(1, tot), f"{prefix}{msg}")

            try:
                report = compress_pdf(
                    pdf_path,
                    output_dir=self.output_dir,
                    level=self.level,
                    password=self.passwords.get(str(pdf_path)),
                    progress_callback=_on_progress,
                    cancel_check=self.is_cancelled,
                    target_size_bytes=self.target_size_bytes,
                )
                reports.append(report)
                self.file_completed.emit(report)
            except PasswordRequiredError:
                self.password_required.emit(str(pdf_path))
                return
            except Exception as exc:
                failed = CompressionReport(
                    source_file=pdf_path,
                    output_file=None,
                    level=self.level,
                    original_size_bytes=pdf_path.stat().st_size if pdf_path.is_file() else 0,
                    compressed_size_bytes=0,
                    processing_seconds=0.0,
                    verified_openable=False,
                    success=False,
                    error_message=str(exc),
                )
                reports.append(failed)
                self.file_completed.emit(failed)

        self.all_finished.emit(reports)


class SplitWorker(QThread):
    """Runs PDF Separator (Split PDF) in a background thread."""

    progress = Signal(int, int, str)
    finished_report = Signal(object)  # SplitReport
    password_required = Signal(str)
    error_occurred = Signal(str)

    def __init__(
        self,
        pdf_path: Path,
        output_dir: Path,
        mode: str,
        every_n: int,
        ranges_text: str,
        max_size_mb: float = 2.0,
        merge_all: bool = False,
        password: str | None = None,
    ) -> None:
        super().__init__()
        self.pdf_path = pdf_path
        self.output_dir = output_dir
        self.mode = mode
        self.every_n = every_n
        self.ranges_text = ranges_text
        self.max_size_mb = max_size_mb
        self.merge_all = merge_all
        self.password = password
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    def run(self) -> None:
        try:
            report = split_pdf(
                self.pdf_path,
                output_dir=self.output_dir,
                mode=self.mode,
                every_n=self.every_n,
                ranges_text=self.ranges_text,
                max_size_mb=self.max_size_mb,
                merge_all=self.merge_all,
                password=self.password,
                progress_callback=lambda c, t, m: self.progress.emit(c, max(1, t), m),
                cancel_check=lambda: self._cancelled,
            )
            self.finished_report.emit(report)
        except PasswordRequiredError:
            self.password_required.emit(str(self.pdf_path))
        except Exception as exc:
            self.error_occurred.emit(str(exc))


class MergeWorker(QThread):
    """Runs PDF Merger in a background thread."""

    progress = Signal(int, int, str)
    finished_report = Signal(object)  # MergeReport
    password_required = Signal(str)
    error_occurred = Signal(str)

    def __init__(
        self,
        pdf_paths: list[Path],
        output_path: Path,
        page_ranges: dict[str, str] | None = None,
        passwords: dict[str, str] | None = None,
        add_bookmarks: bool = True,
    ) -> None:
        super().__init__()
        self.pdf_paths = pdf_paths
        self.output_path = output_path
        self.page_ranges = page_ranges or {}
        self.passwords = passwords or {}
        self.add_bookmarks = add_bookmarks
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    def run(self) -> None:
        try:
            report = merge_pdfs(
                self.pdf_paths,
                output_path=self.output_path,
                page_ranges=self.page_ranges,
                passwords=self.passwords,
                add_bookmarks=self.add_bookmarks,
                progress_callback=lambda c, t, m: self.progress.emit(c, max(1, t), m),
                cancel_check=lambda: self._cancelled,
            )
            self.finished_report.emit(report)
        except PasswordRequiredError as exc:
            self.password_required.emit(str(exc))
        except Exception as exc:
            self.error_occurred.emit(str(exc))


class PdfToWordWorker(QThread):
    """Runs batch PDF to Word (.docx) conversion in a background thread."""

    progress = Signal(int, int, str)
    file_completed = Signal(object)  # WordConversionReport
    all_finished = Signal(list)  # list[WordConversionReport]
    password_required = Signal(str)

    def __init__(
        self,
        pdf_paths: list[Path],
        output_dir: Path,
        page_selection: str = "all",
        include_images: bool = True,
        auto_ocr_scans: bool = True,
        ocr_dpi: int = 220,
        passwords: dict[str, str] | None = None,
    ) -> None:
        super().__init__()
        self.pdf_paths = pdf_paths
        self.output_dir = output_dir
        self.page_selection = page_selection
        self.include_images = include_images
        self.auto_ocr_scans = auto_ocr_scans
        self.ocr_dpi = ocr_dpi
        self.passwords = passwords or {}
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    def run(self) -> None:
        reports: list[WordConversionReport] = []
        total_files = len(self.pdf_paths)

        for idx, pdf_path in enumerate(self.pdf_paths, start=1):
            if self._cancelled:
                break

            def _on_progress(cur: int, tot: int, msg: str) -> None:
                prefix = f"[{idx}/{total_files}] {pdf_path.name}: "
                self.progress.emit(cur, max(1, tot), f"{prefix}{msg}")

            try:
                out_docx = resolve_safe_output_path(self.output_dir, pdf_path.stem, ".docx")
                report = convert_pdf_to_word(
                    pdf_path,
                    output_path=out_docx,
                    page_selection=self.page_selection,
                    include_images=self.include_images,
                    auto_ocr_scans=self.auto_ocr_scans,
                    ocr_dpi=self.ocr_dpi,
                    password=self.passwords.get(str(pdf_path)),
                    progress_callback=_on_progress,
                    cancel_check=lambda: self._cancelled,
                )
                reports.append(report)
                self.file_completed.emit(report)
            except PasswordRequiredError:
                self.password_required.emit(str(pdf_path))
                return
            except Exception as exc:
                failed = WordConversionReport(
                    source_file=pdf_path,
                    output_file=None,
                    pages_converted=0,
                    tables_converted=0,
                    ocr_pages_count=0,
                    processing_seconds=0.0,
                    verified_openable=False,
                    success=False,
                    error_message=str(exc),
                )
                reports.append(failed)
                self.file_completed.emit(failed)

        self.all_finished.emit(reports)


class LanSendWorker(QThread):
    """Streams one or more local files directly to a nearby PC over native TCP."""

    progress = Signal(int, int, str)  # scaled 0..1000, 1000, status
    finished_results = Signal(list)  # list[TransferResult]
    error_occurred = Signal(str)

    def __init__(
        self,
        host: str,
        port: int,
        file_paths: list[Path],
        sender_name: str = "",
        pin: str = "",
    ) -> None:
        super().__init__()
        self.host = host
        self.port = port
        self.file_paths = file_paths
        self.sender_name = sender_name
        self.pin = pin
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    def run(self) -> None:
        from pdf_smart_utility.core.lan_transfer import send_files_to_peer

        def _on_prog(cur: int, tot: int, msg: str) -> None:
            pct_milli = int((cur / max(1, tot)) * 1000)
            self.progress.emit(pct_milli, 1000, msg)

        try:
            results = send_files_to_peer(
                host=self.host,
                port=self.port,
                file_paths=self.file_paths,
                sender_name=self.sender_name,
                pin=self.pin,
                progress_callback=_on_prog,
                cancel_check=lambda: self._cancelled,
            )
            self.finished_results.emit(results)
        except Exception as exc:
            self.error_occurred.emit(str(exc))


class UpdateCheckWorker(QThread):
    """Checks GitHub Releases for a newer version in a background thread."""

    update_found = Signal(object)  # UpdateInfo
    error_occurred = Signal(str)

    def __init__(self, repo: str, current_version: str) -> None:
        super().__init__()
        self.repo = repo
        self.current_version = current_version

    def run(self) -> None:
        from pdf_smart_utility.core.updater import check_for_updates

        try:
            info = check_for_updates(self.repo, current_version=self.current_version)
            self.update_found.emit(info)
        except Exception as exc:
            self.error_occurred.emit(str(exc))


class UpdateDownloadWorker(QThread):
    """Downloads and SHA-256 verifies a GitHub Release installer in a background thread."""

    progress = Signal(int, int, str)  # scaled 0..1000, 1000, status
    finished_path = Signal(object)  # Path
    error_occurred = Signal(str)

    def __init__(self, update_info) -> None:
        super().__init__()
        self.update_info = update_info
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    def run(self) -> None:
        from pdf_smart_utility.core.updater import download_and_verify_update

        def _on_prog(cur: int, tot: int, msg: str) -> None:
            pct_milli = int((cur / max(1, tot)) * 1000)
            self.progress.emit(pct_milli, 1000, msg)

        try:
            path = download_and_verify_update(
                self.update_info,
                progress_callback=_on_prog,
                cancel_check=lambda: self._cancelled,
            )
            self.finished_path.emit(path)
        except Exception as exc:
            self.error_occurred.emit(str(exc))


