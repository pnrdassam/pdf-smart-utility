"""Core domain models for PDF Smart Utility."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path


class CompressionLevel(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    MAXIMUM = "maximum"
    TARGET_SIZE = "target_size"


@dataclass
class SecurityReport:
    """Result of validating an untrusted PDF before processing."""

    file_path: Path
    is_valid: bool
    is_encrypted: bool = False
    needs_password: bool = False
    page_count: int = 0
    file_size_bytes: int = 0
    has_javascript: bool = False
    has_embedded_files: bool = False
    has_external_links: bool = False
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


@dataclass
class TableCell:
    """Single cell inside an extracted table with optional OCR confidence metadata."""

    value: str
    confidence: float | None = None  # 0..100 for OCR cells; None for native digital PDF text
    row_span: int = 1
    col_span: int = 1
    is_merged_continuation: bool = False


@dataclass
class ExtractedTable:
    """Represents a single table extracted from a PDF page."""

    source_file: str
    page_number: int  # 1-based
    table_index: int  # 1-based within page
    headers: list[str]
    rows: list[list[TableCell]]
    extraction_method: str = "digital"  # "digital" or "ocr"
    page_rotation_applied: int = 0  # degrees: 0, 90, 180, 270
    bbox: tuple[float, float, float, float] | None = None  # (x0, y0, x1, y1)
    avg_confidence: float | None = None
    low_confidence_cells: int = 0
    sheet_name: str = ""

    @property
    def num_rows(self) -> int:
        return len(self.rows)

    @property
    def num_cols(self) -> int:
        if self.headers:
            return len(self.headers)
        return max((len(r) for r in self.rows), default=0)

    def recalculate_confidence(self, threshold: float = 70.0) -> None:
        confs: list[float] = []
        low = 0
        for row in self.rows:
            for cell in row:
                if cell.confidence is not None:
                    confs.append(cell.confidence)
                    if cell.confidence < threshold:
                        low += 1
        self.avg_confidence = (sum(confs) / len(confs)) if confs else None
        self.low_confidence_cells = low


@dataclass
class ExtractionOptions:
    """User-selectable options for PDF-to-Excel extraction."""

    page_selection: str = "all"  # e.g. "all", "1,3-5"
    mode: str = "auto"  # "auto", "lattice", "stream", "manual"
    header_row_index: int = 0  # 0-based index of header row; -1 means no header row
    force_ocr: bool = False
    auto_ocr_scans: bool = True
    auto_rotate: bool = True
    auto_deskew: bool = True
    ocr_dpi: int = 220
    low_confidence_threshold: float = 70.0
    preserve_leading_zeros: bool = True
    manual_bbox: tuple[float, float, float, float] | None = None  # normalized 0..1 (x0,y0,x1,y1)
    explicit_vertical_lines: list[float] = field(default_factory=list)  # normalized 0..1
    explicit_horizontal_lines: list[float] = field(default_factory=list)  # normalized 0..1
    password: str | None = None


@dataclass
class CompressionReport:
    """Outcome of compressing a single PDF file."""

    source_file: Path
    output_file: Path | None
    level: CompressionLevel
    original_size_bytes: int
    compressed_size_bytes: int
    processing_seconds: float
    verified_openable: bool
    page_count: int = 0
    engine_used: str = "pymupdf"
    success: bool = True
    error_message: str = ""
    warnings: list[str] = field(default_factory=list)
    target_size_bytes: int | None = None
    target_achieved: bool | None = None

    @property
    def space_saved_bytes(self) -> int:
        return max(0, self.original_size_bytes - self.compressed_size_bytes)

    @property
    def reduction_percent(self) -> float:
        if self.original_size_bytes <= 0:
            return 0.0
        return (
            (self.original_size_bytes - self.compressed_size_bytes)
            / self.original_size_bytes
            * 100.0
        )


@dataclass
class HistoryRecord:
    """Metadata-only processing history entry (never stores PDF content or extracted data)."""

    id: int | None
    file_name: str
    original_size_bytes: int
    output_size_bytes: int
    processing_type: str  # "PDF to Excel" or "PDF Compress"
    processed_at: str  # ISO-8601 local timestamp
    status: str  # "Success", "Failed", "Cancelled"
    output_location: str
    details: str = ""


@dataclass
class DashboardStats:
    """Aggregate statistics displayed on the Application Dashboard."""

    total_files_processed: int = 0
    total_pdfs_converted: int = 0
    total_pdfs_compressed: int = 0
    total_storage_saved_bytes: int = 0
