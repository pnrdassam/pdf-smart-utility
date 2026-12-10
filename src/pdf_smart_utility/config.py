"""Application configuration, offline resource resolution, and security limits."""

from __future__ import annotations

import json
import os
import shutil
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

from pdf_smart_utility import APP_NAME, APP_SHORT_NAME, APP_VERSION

# Security & reliability hard limits (configurable within safe bounds)
MAX_FILE_SIZE_MB = 250
MAX_FILE_SIZE_BYTES = MAX_FILE_SIZE_MB * 1024 * 1024
MAX_PAGE_COUNT = 2000
MAX_PROCESSING_SECONDS = 600
MAX_OCR_DPI = 300
DEFAULT_OCR_DPI = 220
LOW_OCR_CONFIDENCE_THRESHOLD = 70.0
# Set your GitHub repository ("owner/repo") before building a release to pre-configure auto-updates for all users
DEFAULT_GITHUB_REPO = "pnrdassam/pdf-smart-utility"


def get_base_dir() -> Path:
    """Return the application root directory (works in dev and PyInstaller frozen mode)."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS)
    return Path(__file__).resolve().parents[2]


def get_asset_path(filename: str) -> Path:
    """Resolve an application asset path in both dev and frozen PyInstaller builds."""
    candidates = [
        get_base_dir() / "assets" / filename,
        Path(__file__).resolve().parent / "assets" / filename,
    ]
    for path in candidates:
        if path.is_file():
            return path
    return candidates[-1]


def get_exe_dir() -> Path:
    """Return directory containing the running executable or project root."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def get_app_data_dir() -> Path:
    """Return per-user local application data directory (no admin privileges required)."""
    if sys.platform == "win32":
        local_app_data = os.environ.get("LOCALAPPDATA")
        if local_app_data:
            base = Path(local_app_data) / "PDFSmartUtility"
        else:
            base = Path.home() / ".pdf_smart_utility"
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support" / "PDFSmartUtility"
    else:
        xdg_data = os.environ.get("XDG_DATA_HOME")
        if xdg_data:
            base = Path(xdg_data) / "PDFSmartUtility"
        else:
            base = Path.home() / ".local" / "share" / "PDFSmartUtility"
    base.mkdir(parents=True, exist_ok=True)
    return base


def get_history_db_path() -> Path:
    return get_app_data_dir() / "history.db"


def get_settings_path() -> Path:
    return get_app_data_dir() / "settings.json"


def find_tesseract_executable() -> tuple[Path | None, Path | None]:
    """Locate bundled or locally installed Tesseract OCR executable and tessdata directory.

    Returns (tesseract_exe_path, tessdata_dir_path).
    Never accesses the network.
    """
    if sys.platform == "win32":
        candidates: list[Path] = [
            get_base_dir() / "third_party" / "tesseract" / "tesseract.exe",
            get_exe_dir() / "third_party" / "tesseract" / "tesseract.exe",
            get_exe_dir() / "tesseract" / "tesseract.exe",
            Path(r"C:\Program Files\Tesseract-OCR\tesseract.exe"),
            Path(r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe"),
        ]
        local_app = os.environ.get("LOCALAPPDATA")
        if local_app:
            candidates.append(Path(local_app) / "Programs" / "Tesseract-OCR" / "tesseract.exe")

        for exe in candidates:
            if exe.is_file():
                tessdata = exe.parent / "tessdata"
                return exe, (tessdata if tessdata.is_dir() else None)
        return None, None

    # macOS / POSIX
    candidates = [
        get_base_dir() / "third_party" / "tesseract" / "tesseract",
        get_exe_dir() / "third_party" / "tesseract" / "tesseract",
        get_exe_dir().parent / "Resources" / "third_party" / "tesseract" / "tesseract",
        get_exe_dir() / "tesseract" / "tesseract",
        Path("/opt/homebrew/bin/tesseract"),
        Path("/usr/local/bin/tesseract"),
        Path("/opt/local/bin/tesseract"),
        Path("/usr/bin/tesseract"),
    ]
    which_tess = shutil.which("tesseract")
    if which_tess:
        candidates.append(Path(which_tess))

    for exe in candidates:
        if exe.is_file():
            tessdata_candidates = [
                exe.parent / "tessdata",
                exe.parent.parent / "share" / "tessdata",
                Path("/opt/homebrew/share/tessdata"),
                Path("/usr/local/share/tessdata"),
                Path("/opt/local/share/tessdata"),
                Path("/usr/share/tesseract-ocr/5/tessdata"),
                Path("/usr/share/tessdata"),
            ]
            tessdata = next(
                (d for d in tessdata_candidates if d.is_dir() and (d / "eng.traineddata").is_file()),
                next((d for d in tessdata_candidates if d.is_dir()), None),
            )
            return exe, tessdata
    return None, None


def find_ghostscript_executable() -> Path | None:
    """Locate optional bundled or locally installed Ghostscript CLI."""
    if sys.platform == "win32":
        candidates: list[Path] = [
            get_base_dir() / "third_party" / "ghostscript" / "gswin64c.exe",
            get_exe_dir() / "third_party" / "ghostscript" / "gswin64c.exe",
        ]
        gs_root = Path(r"C:\Program Files\gs")
        if gs_root.is_dir():
            for sub in sorted(gs_root.glob("gs*"), reverse=True):
                candidates.append(sub / "bin" / "gswin64c.exe")
    else:
        candidates = [
            get_base_dir() / "third_party" / "ghostscript" / "gs",
            get_exe_dir() / "third_party" / "ghostscript" / "gs",
            get_exe_dir().parent / "Resources" / "third_party" / "ghostscript" / "gs",
            Path("/opt/homebrew/bin/gs"),
            Path("/usr/local/bin/gs"),
            Path("/opt/local/bin/gs"),
            Path("/usr/bin/gs"),
        ]
        which_gs = shutil.which("gs")
        if which_gs:
            candidates.append(Path(which_gs))

    for exe in candidates:
        if exe.is_file():
            return exe
    return None


@dataclass
class AppSettings:
    """User-configurable application settings stored locally in JSON."""

    default_output_dir: str = ""
    ocr_dpi: int = DEFAULT_OCR_DPI
    ocr_low_confidence_threshold: float = LOW_OCR_CONFIDENCE_THRESHOLD
    max_file_size_mb: int = MAX_FILE_SIZE_MB
    max_page_count: int = MAX_PAGE_COUNT
    preserve_leading_zeros: bool = True
    auto_deskew_scans: bool = True
    default_compression_level: str = "medium"
    github_update_repo: str = DEFAULT_GITHUB_REPO
    auto_check_updates: bool = True

    def sanitized(self) -> "AppSettings":
        """Clamp numeric settings to safe security bounds."""
        self.ocr_dpi = max(120, min(MAX_OCR_DPI, int(self.ocr_dpi)))
        self.ocr_low_confidence_threshold = max(
            10.0, min(99.0, float(self.ocr_low_confidence_threshold))
        )
        self.max_file_size_mb = max(1, min(MAX_FILE_SIZE_MB, int(self.max_file_size_mb)))
        self.max_page_count = max(1, min(MAX_PAGE_COUNT, int(self.max_page_count)))
        if self.default_compression_level not in {"low", "medium", "high", "maximum"}:
            self.default_compression_level = "medium"
        self.github_update_repo = str(self.github_update_repo or "").strip()
        self.auto_check_updates = bool(self.auto_check_updates)
        return self


def load_settings() -> AppSettings:
    path = get_settings_path()
    if not path.is_file():
        return AppSettings()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return AppSettings()
        valid_fields = {k: v for k, v in data.items() if k in AppSettings.__dataclass_fields__}
        return AppSettings(**valid_fields).sanitized()
    except (OSError, ValueError, TypeError):
        return AppSettings()


def save_settings(settings: AppSettings) -> None:
    settings = settings.sanitized()
    path = get_settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(".tmp")
    tmp_path.write_text(json.dumps(asdict(settings), indent=2), encoding="utf-8")
    tmp_path.replace(path)
