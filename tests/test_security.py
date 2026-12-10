"""Security, validation, path traversal, temp cleanup, and offline compliance tests."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from pdf_smart_utility.core.security import (
    PasswordRequiredError,
    SecurityError,
    parse_page_selection,
    resolve_safe_output_path,
    safe_temp_dir,
    sanitize_filename,
    validate_pdf,
)


def test_corrupted_and_fake_pdfs_rejected(sample_pdfs: dict[str, Path]) -> None:
    rep_corrupt = validate_pdf(sample_pdfs["corrupted"])
    assert not rep_corrupt.is_valid
    assert rep_corrupt.errors

    rep_fake = validate_pdf(sample_pdfs["fake"])
    assert not rep_fake.is_valid
    assert any("%PDF-" in e for e in rep_fake.errors)


def test_encrypted_pdf_requires_password_and_never_bypasses(sample_pdfs: dict[str, Path]) -> None:
    rep_no_pw = validate_pdf(sample_pdfs["encrypted"])
    assert not rep_no_pw.is_valid
    assert rep_no_pw.needs_password

    rep_wrong_pw = validate_pdf(sample_pdfs["encrypted"], password="WrongPassword")
    assert not rep_wrong_pw.is_valid
    assert rep_wrong_pw.needs_password

    rep_ok = validate_pdf(sample_pdfs["encrypted"], password="TestPass123!")
    assert rep_ok.is_valid
    assert rep_ok.is_encrypted
    assert rep_ok.page_count == 1


def test_active_content_detected_and_warned(sample_pdfs: dict[str, Path]) -> None:
    rep = validate_pdf(sample_pdfs["active_content"])
    assert rep.is_valid
    assert rep.has_external_links
    assert rep.has_embedded_files
    assert len(rep.warnings) >= 2


def test_file_size_and_page_limits_enforced(sample_pdfs: dict[str, Path]) -> None:
    rep_size = validate_pdf(sample_pdfs["normal"], max_file_size_bytes=10)
    assert not rep_size.is_valid
    assert any("exceeds" in e.lower() for e in rep_size.errors)

    rep_pages = validate_pdf(sample_pdfs["pages_105"], max_page_count=50)
    assert not rep_pages.is_valid
    assert any("page count" in e.lower() for e in rep_pages.errors)


def test_path_traversal_and_reserved_names_sanitized(tmp_path: Path) -> None:
    assert ".." not in sanitize_filename("../../Windows/System32/evil.exe")
    assert sanitize_filename("CON.pdf").startswith("_")

    out = resolve_safe_output_path(tmp_path, "../../../etc/passwd", ".xlsx")
    assert out.parent == tmp_path.resolve()
    assert out.suffix == ".xlsx"


def test_safe_temp_dir_cleans_up() -> None:
    with safe_temp_dir("test_cleanup_") as td:
        f = td / "sensitive_temp.png"
        f.write_bytes(b"temporary image data")
        assert f.is_file()
        captured_path = td
    assert not captured_path.exists()


def test_clear_app_caches_removes_pdfsmart_temp_folders_only(tmp_path: Path) -> None:
    from pdf_smart_utility.core.security import clear_app_caches

    cache_a = tmp_path / "pdfsmart_word_stage_abc"
    cache_b = tmp_path / "pdfsmart_cmp_stage_xyz"
    unrelated = tmp_path / "other_app_folder"
    for d in (cache_a, cache_b, unrelated):
        d.mkdir()
        (d / "sample.bin").write_bytes(b"data")

    removed = clear_app_caches(temp_root=tmp_path)
    assert removed >= 2
    assert not cache_a.exists()
    assert not cache_b.exists()
    assert unrelated.exists()


def test_page_selection_parser() -> None:
    assert parse_page_selection("all", 5) == [0, 1, 2, 3, 4]
    assert parse_page_selection("1,3-5", 6) == [0, 2, 3, 4]
    with pytest.raises(ValueError):
        parse_page_selection("99", 5)


def test_no_network_libraries_imported_in_app_source() -> None:
    """Verify no third-party HTTP/telemetry libraries exist and stdlib sockets/urllib are isolated."""
    always_forbidden = {
        "requests",
        "urllib3",
        "httpx",
        "aiohttp",
        "ftplib",
        "smtplib",
        "xmlrpc",
    }
    isolated_allowed = {
        "lan_transfer.py": {"socket"},
        "updater.py": {"urllib"},
    }
    all_isolated = {"http", "socket", "urllib"}

    src_root = Path(__file__).resolve().parents[1] / "src" / "pdf_smart_utility"
    for py_file in src_root.rglob("*.py"):
        allowed_here = isolated_allowed.get(py_file.name, set())
        forbidden = always_forbidden | (all_isolated - allowed_here)
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    assert top not in forbidden, f"Forbidden network import '{top}' in {py_file}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                top = node.module.split(".")[0]
                assert top not in forbidden, f"Forbidden network import '{top}' in {py_file}"


def test_lan_transfer_rejects_public_internet_hosts() -> None:
    from pdf_smart_utility.core.lan_transfer import is_private_lan_host

    assert is_private_lan_host("192.168.1.25") is True
    assert is_private_lan_host("10.0.0.5") is True
    assert is_private_lan_host("172.16.4.12") is True
    assert is_private_lan_host("127.0.0.1") is True
    assert is_private_lan_host("8.8.8.8") is False
    assert is_private_lan_host("1.1.1.1") is False
    assert is_private_lan_host("example.com") is False


def test_github_updater_security_and_sha256_verification(tmp_path: Path) -> None:
    import hashlib

    from pdf_smart_utility.core.updater import (
        UpdateError,
        is_newer_version,
        is_trusted_github_url,
        validate_github_repo,
        verify_file_sha256,
    )

    # Repo slug validation
    assert validate_github_repo("owner/pdf-smart-utility") == "owner/pdf-smart-utility"
    assert validate_github_repo("https://github.com/owner/pdf-smart-utility.git") == "owner/pdf-smart-utility"
    with pytest.raises(UpdateError):
        validate_github_repo("invalid repo name")

    # Strict HTTPS GitHub host allowlist
    assert is_trusted_github_url("https://github.com/owner/repo/releases/latest/download/version.json") is True
    assert is_trusted_github_url("https://objects.githubusercontent.com/some/file.exe") is True
    assert is_trusted_github_url("http://github.com/owner/repo/releases/latest/download/version.json") is False
    assert is_trusted_github_url("https://evil.example.com/PDFSmartUtility_Setup.exe") is False

    # Semantic version comparison
    assert is_newer_version("1.0.1", "1.0.0") is True
    assert is_newer_version("v1.2.0", "1.0.9") is True
    assert is_newer_version("1.0.0", "1.0.0") is False
    assert is_newer_version("0.9.9", "1.0.0") is False

    # SHA-256 verification
    fake_setup = tmp_path / "PDFSmartUtility_Setup.exe"
    data = b"MZ-installer-payload" * 1000
    fake_setup.write_bytes(data)
    good_sha = hashlib.sha256(data).hexdigest()

    assert verify_file_sha256(fake_setup, good_sha) == good_sha
    with pytest.raises(UpdateError, match="SHA-256"):
        verify_file_sha256(fake_setup, "0" * 64)


def test_macos_platform_paths_and_updater(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify macOS app data path, Tesseract lookup, and .dmg updater behavior."""
    import sys

    from pdf_smart_utility import config
    from pdf_smart_utility.core import updater

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)

    app_dir = config.get_app_data_dir()
    assert app_dir == tmp_path / "Library" / "Application Support" / "PDFSmartUtility"
    assert app_dir.is_dir()

    assert updater._default_installer_name() == "PDFSmartUtility_macOS.dmg"

    fake_dmg = tmp_path / "PDFSmartUtility_macOS.dmg"
    fake_dmg.write_bytes(b"dmg-payload")
    launched: list[list[str]] = []

    def _fake_popen(cmd, **_kwargs):
        launched.append(cmd)
        return None

    monkeypatch.setattr(updater.subprocess, "Popen", _fake_popen)
    updater.launch_installer(fake_dmg)
    assert launched == [["open", str(fake_dmg)]]
