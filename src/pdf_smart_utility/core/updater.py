"""Opt-in GitHub Releases Auto-Updater with strict HTTPS allowlist & SHA-256 verification.

Security design:
- Uses only Python standard library (urllib.request + ssl) — zero third-party HTTP libraries.
- Only contacts official HTTPS GitHub domains (github.com, api.github.com,
  objects.githubusercontent.com, release-assets.githubusercontent.com, raw.githubusercontent.com).
- Never runs automatically unless the user explicitly clicks "Check for Updates"
  or opts in via Settings.
- Verifies SHA-256 digest of the downloaded Windows installer before launching it.
"""

from __future__ import annotations

import hashlib
import json
import re
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from pdf_smart_utility import APP_VERSION
from pdf_smart_utility.config import get_app_data_dir
from pdf_smart_utility.core.security import format_bytes, sanitize_filename

ALLOWED_UPDATE_HOSTS = frozenset(
    {
        "github.com",
        "api.github.com",
        "objects.githubusercontent.com",
        "release-assets.githubusercontent.com",
        "raw.githubusercontent.com",
    }
)

_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_DOWNLOAD_CHUNK_SIZE = 1024 * 1024  # 1 MB
_MAX_INSTALLER_BYTES = 1024 * 1024 * 1024  # 1 GB safety cap
_DEFAULT_INSTALLER_NAME = "PDFSmartUtility_Setup.exe"


def _default_installer_name() -> str:
    return "PDFSmartUtility_macOS.dmg" if sys.platform == "darwin" else _DEFAULT_INSTALLER_NAME


class UpdateError(Exception):
    """Raised when checking, downloading, or verifying a GitHub Release update fails."""


@dataclass
class UpdateInfo:
    """Metadata describing the latest release available on GitHub."""

    current_version: str
    latest_version: str
    update_available: bool
    download_url: str
    sha256: str = ""
    size_bytes: int = 0
    release_notes: str = ""
    installer_name: str = _DEFAULT_INSTALLER_NAME


def validate_github_repo(repo: str) -> str:
    """Validate and normalize a GitHub repository slug ('owner/repo')."""
    cleaned = repo.strip()
    if cleaned.startswith("https://github.com/"):
        cleaned = cleaned[len("https://github.com/") :]
    elif cleaned.startswith("http://github.com/"):
        cleaned = cleaned[len("http://github.com/") :]
    cleaned = cleaned.strip("/")
    if cleaned.endswith(".git"):
        cleaned = cleaned[:-4]
    if not _REPO_RE.match(cleaned):
        raise UpdateError(
            "Invalid GitHub repository format. Use 'owner/repo' (e.g. 'username/pdf-smart-utility')."
        )
    return cleaned


def is_trusted_github_url(url: str) -> bool:
    """Return True only if url uses HTTPS and points to an allowed GitHub host."""
    try:
        parsed = urllib.parse.urlparse(url.strip())
    except ValueError:
        return False
    if parsed.scheme.lower() != "https":
        return False
    host = (parsed.hostname or "").lower()
    return host in ALLOWED_UPDATE_HOSTS


def parse_version_tuple(version_str: str) -> tuple[int, ...]:
    """Parse a semantic version string like 'v1.2.3' into a comparable int tuple (1, 2, 3)."""
    cleaned = version_str.strip().lstrip("vV")
    parts = re.findall(r"\d+", cleaned)
    if not parts:
        return (0,)
    return tuple(int(p) for p in parts[:4])


def is_newer_version(latest: str, current: str = APP_VERSION) -> bool:
    """Return True if latest version is strictly newer than current version."""
    a = list(parse_version_tuple(latest))
    b = list(parse_version_tuple(current))
    max_len = max(len(a), len(b))
    a.extend([0] * (max_len - len(a)))
    b.extend([0] * (max_len - len(b)))
    return tuple(a) > tuple(b)


class _StrictGitHubRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Ensure every redirect during GitHub Release download stays on trusted HTTPS hosts."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not is_trusted_github_url(newurl):
            raise UpdateError(f"Blocked redirect to untrusted URL: {newurl}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _build_opener() -> urllib.request.OpenerDirector:
    ctx = ssl.create_default_context()
    return urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=ctx),
        _StrictGitHubRedirectHandler(),
    )


def _fetch_json(url: str, timeout: float = 15.0) -> dict:
    if not is_trusted_github_url(url):
        raise UpdateError(f"Refused untrusted update URL: {url}")
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": f"PDFSmartUtility/{APP_VERSION}",
            "Accept": "application/json",
        },
    )
    opener = _build_opener()
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read(2 * 1024 * 1024)  # 2 MB cap
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise UpdateError(
                "No published GitHub Release was found yet for this repository. "
                "Publish a release (with PDFSmartUtility_Setup.exe & version.json) on GitHub first."
            ) from exc
        raise UpdateError(f"GitHub returned HTTP {exc.code} while checking for updates.") from exc
    except urllib.error.URLError as exc:
        raise UpdateError(f"Could not reach GitHub ({exc.reason}). Check your internet connection.") from exc
    except OSError as exc:
        raise UpdateError(f"Network error while checking for updates: {exc}") from exc

    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise UpdateError("Received invalid JSON manifest from GitHub.") from exc
    if not isinstance(data, dict):
        raise UpdateError("Unexpected release manifest format.")
    return data


def check_for_updates(
    repo: str,
    current_version: str = APP_VERSION,
    timeout: float = 15.0,
) -> UpdateInfo:
    """Check GitHub Releases for a newer version of PDF Smart Utility.

    First tries `releases/latest/download/version.json` (generated by build_release.ps1,
    which includes the SHA-256 digest). Falls back to GitHub's `/releases/latest` API.
    """
    slug = validate_github_repo(repo)
    manifest_url = f"https://github.com/{slug}/releases/latest/download/version.json"

    try:
        manifest = _fetch_json(manifest_url, timeout=timeout)
        latest_ver = str(manifest.get("version", "")).strip()
        if not latest_ver:
            raise UpdateError("version.json is missing the 'version' field.")

        platforms = manifest.get("platforms") if isinstance(manifest.get("platforms"), dict) else {}
        if sys.platform == "darwin":
            mac_info = platforms.get("darwin") if isinstance(platforms.get("darwin"), dict) else {}
            raw_name = mac_info.get("installer_name") or manifest.get("mac_installer_name") or ""
            raw_url = mac_info.get("download_url") or manifest.get("mac_download_url") or ""
            raw_sha = mac_info.get("sha256") or manifest.get("mac_sha256") or ""
            raw_size = mac_info.get("size_bytes") or manifest.get("mac_size_bytes") or 0
            if not raw_name and not raw_url:
                raise UpdateError("version.json does not list a macOS package; falling back to release assets.")
            installer_name = sanitize_filename(str(raw_name or _default_installer_name()))
            download_url = str(
                raw_url or f"https://github.com/{slug}/releases/latest/download/{installer_name}"
            ).strip()
        else:
            win_info = platforms.get("windows") if isinstance(platforms.get("windows"), dict) else {}
            installer_name = sanitize_filename(
                str(win_info.get("installer_name") or manifest.get("installer_name") or _DEFAULT_INSTALLER_NAME)
            )
            download_url = str(
                win_info.get("download_url")
                or manifest.get("download_url")
                or f"https://github.com/{slug}/releases/latest/download/{installer_name}"
            ).strip()
            raw_sha = win_info.get("sha256") or manifest.get("sha256") or ""
            raw_size = win_info.get("size_bytes") or manifest.get("size_bytes") or 0

        if not is_trusted_github_url(download_url):
            raise UpdateError(f"Manifest download URL is not a trusted GitHub URL: {download_url}")
        return UpdateInfo(
            current_version=current_version,
            latest_version=latest_ver,
            update_available=is_newer_version(latest_ver, current_version),
            download_url=download_url,
            sha256=str(raw_sha).strip().lower(),
            size_bytes=int(raw_size or 0),
            release_notes=str(manifest.get("release_notes", "")).strip(),
            installer_name=installer_name,
        )
    except UpdateError:
        # Fallback to GitHub Releases REST API if version.json wasn't uploaded
        api_url = f"https://api.github.com/repos/{slug}/releases/latest"
        rel = _fetch_json(api_url, timeout=timeout)
        latest_ver = str(rel.get("tag_name") or rel.get("name") or "").strip().lstrip("vV")
        if not latest_ver:
            raise UpdateError("No published GitHub Releases found in this repository.")

        assets = rel.get("assets", [])
        chosen_asset = None
        if sys.platform == "darwin":
            for asset in assets:
                name = str(asset.get("name", "")).lower()
                if name.endswith(".dmg") or name.endswith(".pkg") or (name.endswith(".zip") and "mac" in name):
                    chosen_asset = asset
                    if name.endswith(".dmg"):
                        break
            if not chosen_asset:
                raise UpdateError(
                    f"Release {latest_ver} does not contain a macOS installer (.dmg/.pkg) asset."
                )
        else:
            for asset in assets:
                name = str(asset.get("name", ""))
                if name.lower().endswith("_setup.exe") or name.lower().endswith(".exe"):
                    chosen_asset = asset
                    if "setup" in name.lower():
                        break
            if not chosen_asset:
                raise UpdateError(
                    f"Release {latest_ver} does not contain a Windows installer (.exe) asset."
                )

        dl_url = str(chosen_asset.get("browser_download_url", "")).strip()
        if not is_trusted_github_url(dl_url):
            raise UpdateError("Release asset URL is not a trusted GitHub URL.")

        return UpdateInfo(
            current_version=current_version,
            latest_version=latest_ver,
            update_available=is_newer_version(latest_ver, current_version),
            download_url=dl_url,
            sha256="",
            size_bytes=int(chosen_asset.get("size", 0) or 0),
            release_notes=str(rel.get("body", "")).strip(),
            installer_name=sanitize_filename(str(chosen_asset.get("name", _default_installer_name()))),
        )


def verify_file_sha256(file_path: Path, expected_sha256: str) -> str:
    """Compute SHA-256 of file_path and raise UpdateError if expected_sha256 doesn't match."""
    h = hashlib.sha256()
    with file_path.open("rb") as fh:
        while True:
            chunk = fh.read(_DOWNLOAD_CHUNK_SIZE)
            if not chunk:
                break
            h.update(chunk)
    actual = h.hexdigest().lower()
    expected = expected_sha256.strip().lower()
    if expected and actual != expected:
        raise UpdateError(
            f"SHA-256 integrity mismatch!\nExpected: {expected}\nActual:   {actual}\n"
            "The downloaded installer was discarded for your safety."
        )
    return actual


def download_and_verify_update(
    info: UpdateInfo,
    dest_dir: Path | None = None,
    progress_callback: Callable[[int, int, str], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
    timeout: float = 60.0,
) -> Path:
    """Download the GitHub Release installer, verify SHA-256, and return its local path."""
    if not is_trusted_github_url(info.download_url):
        raise UpdateError(f"Refused untrusted download URL: {info.download_url}")

    updates_dir = dest_dir or (get_app_data_dir() / "updates")
    updates_dir.mkdir(parents=True, exist_ok=True)

    safe_name = sanitize_filename(info.installer_name or _default_installer_name())
    suffix = Path(safe_name).suffix
    if not suffix:
        suffix = ".dmg" if sys.platform == "darwin" else ".exe"
        safe_name += suffix
    final_path = updates_dir / f"{Path(safe_name).stem}_v{sanitize_filename(info.latest_version)}{suffix}"
    part_path = final_path.with_suffix(f"{suffix}.part")

    req = urllib.request.Request(
        info.download_url,
        headers={"User-Agent": f"PDFSmartUtility/{APP_VERSION}"},
    )
    max_attempts = 3
    last_network_exc: Exception | None = None

    for attempt in range(1, max_attempts + 1):
        if cancel_check and cancel_check():
            raise UpdateError("Update download cancelled by user.")

        opener = _build_opener()
        hasher = hashlib.sha256()
        start_ts = time.perf_counter()

        try:
            with opener.open(req, timeout=timeout) as resp:
                total = int(resp.headers.get("Content-Length") or info.size_bytes or 0)
                if total > _MAX_INSTALLER_BYTES:
                    raise UpdateError("Remote installer exceeds 1 GB safety limit.")

                received = 0
                with part_path.open("wb") as out_fh:
                    while True:
                        if cancel_check and cancel_check():
                            raise UpdateError("Update download cancelled by user.")
                        chunk = resp.read(_DOWNLOAD_CHUNK_SIZE)
                        if not chunk:
                            break
                        received += len(chunk)
                        if received > _MAX_INSTALLER_BYTES:
                            raise UpdateError("Downloaded installer exceeded 1 GB safety limit.")
                        out_fh.write(chunk)
                        hasher.update(chunk)
                        if progress_callback:
                            elapsed = max(0.05, time.perf_counter() - start_ts)
                            speed_mb = (received / (1024 * 1024)) / elapsed
                            progress_callback(
                                received,
                                max(total, received, 1),
                                f"Downloading v{info.latest_version}: "
                                f"{format_bytes(received)} / {format_bytes(total or received)} "
                                f"({speed_mb:.1f} MB/s)",
                            )

            actual_sha = hasher.hexdigest().lower()
            if info.sha256 and actual_sha != info.sha256.lower():
                raise UpdateError(
                    f"SHA-256 verification failed for v{info.latest_version}.\n"
                    f"Expected: {info.sha256}\nActual:   {actual_sha}"
                )

            part_path.replace(final_path)
            return final_path
        except (urllib.error.URLError, TimeoutError, ssl.SSLError, OSError) as exc:
            last_network_exc = exc
            try:
                part_path.unlink(missing_ok=True)
            except OSError:
                pass
            if attempt < max_attempts:
                if progress_callback:
                    progress_callback(
                        0,
                        max(info.size_bytes, 1),
                        f"Connection timed out, retrying ({attempt + 1}/{max_attempts})...",
                    )
                time.sleep(1.5 * attempt)
                continue
        except Exception:
            try:
                part_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise

    reason = getattr(last_network_exc, "reason", None) or str(last_network_exc or "network timeout")
    raise UpdateError(
        f"Download timed out or failed after {max_attempts} attempts ({reason}).\n"
        f"Please check your internet/VPN/firewall connection or download manually from:\n"
        f"{info.download_url}"
    )


def launch_installer(installer_path: Path) -> None:
    """Launch the downloaded installer (Inno Setup on Windows, DMG/PKG via open on macOS)."""
    if not installer_path.is_file():
        raise UpdateError(f"Installer not found: {installer_path}")
    if sys.platform == "darwin":
        subprocess.Popen(["open", str(installer_path)], close_fds=True)
        return
    subprocess.Popen(
        [
            str(installer_path),
            "/SILENT",
            "/CLOSEAPPLICATIONS",
            "/RESTARTAPPLICATIONS",
        ],
        close_fds=True,
    )
