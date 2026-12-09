# Security Architecture & Audit Report – PDF Smart Utility

**Application:** PDF Smart Utility – Offline Desktop Edition v1.0.0  
**Scope:** Windows 10 / 11 Local Desktop Application  
**Threat Profile:** Processing confidential official/government PDF documents from untrusted or semi-trusted sources on a personal Windows PC.

---

## 1. Security Architecture & Core Guarantees

### A. Strictly Offline Operation
- **Zero Network Libraries:** Automated AST security tests (`tests/test_security.py`) verify that the application source code (`src/pdf_smart_utility/`) imports **no** network, HTTP, socket, telemetry, or cloud SDK libraries (`requests`, `urllib`, `http`, `socket`, `httpx`, `aiohttp`, etc.).
- **Local OCR Only:** Scanned PDFs are processed exclusively through locally bundled Tesseract OCR (`tesseract.exe` + local `tessdata/eng.traineddata`).
- **Zero Telemetry / Analytics:** No usage statistics, crash reports, update checks, or document metadata ever leave the computer.

### B. Untrusted PDF Defense-in-Depth
Every input PDF is treated as potentially malicious and validated by `core/security.py::validate_pdf()` before extraction or compression:
- **File Signature Verification:** Strictly verifies regular file existence, non-zero length, and the `%PDF-` magic header within the first 1,024 bytes.
- **Resource & DoS Limits:** Enforces configurable hard caps on file size (default 250 MB), page count (default 2,000 pages), OCR DPI (max 300 DPI), and subprocess timeout (max 600s).
- **Malformed / Corrupted PDF Handling:** Safely catches parser exceptions without crashing the GUI.
- **No Active Content Execution:**
  - Embedded JavaScript (`/JavaScript`, `/JS`, `/AA`, `/Launch`) is detected, reported as a warning, and **never executed**.
  - Embedded file attachments are detected, reported, and **never extracted or opened**.
  - External hyperlinks (`/URI`) are detected, reported, and **never followed**.
- **Encryption Respect:** Encrypted PDFs trigger a masked in-memory password dialog (`PasswordDialog`). Passwords are **never** written to disk, logs, or SQLite. The application never attempts to bypass PDF encryption or permissions.

### C. Application & Output Security
- **Path Traversal Protection:** `sanitize_filename()` and `resolve_safe_output_path()` strip directory components, remove illegal/control characters, neutralize Windows reserved device names (`CON`, `NUL`, `PRN`, `COM1`–`COM9`, `LPT1`–`LPT9`), and verify resolved paths stay strictly inside the target output directory.
- **No Original Overwrite:** Output paths are guaranteed never to overwrite the source PDF.
- **Excel Formula Injection Defense:** Extracted cell values beginning with `=` are neutralized as literal text strings before writing to `.xlsx`, preventing malicious PDF text from executing formulas in Microsoft Excel.
- **Safe Subprocess Execution:** Local binary invocations (`run_safe_subprocess`) require an explicit `list[str]` argument vector, force `shell=False`, hide console windows (`CREATE_NO_WINDOW`), and enforce strict timeouts.
- **Temporary File Hygiene:** All intermediate rendered images and single-page PDFs are created inside private temporary directories (`safe_temp_dir`) and automatically deleted in `finally` blocks immediately after processing.
- **Privacy-Preserving History:** The local SQLite database (`%LOCALAPPDATA%\PDFSmartUtility\history.db`) stores **only** file basename, byte sizes, processing type, timestamp, status, and output path. It **never** stores PDF contents, passwords, or extracted cell data. Clearing history executes `DELETE` followed by `VACUUM`.

### D. Windows Platform Security
- Does **not** install any Windows background services or scheduled tasks.
- Does **not** modify Windows Firewall rules, Windows Defender exclusions, or unnecessary registry keys.
- Runs under standard user privileges at runtime (does not require administrator rights to run).
- Includes a clean uninstaller via Inno Setup.

---

## 2. Pre-Release Security Audit Results

| # | Audit Check | Result | Verification Method |
|---|---|---|---|
| 1 | No hardcoded passwords, API keys, or secrets | **PASS** | Full source review |
| 2 | Zero network/HTTP/telemetry imports in app source | **PASS** | Automated AST test (`test_no_network_libraries_imported_in_app_source`) |
| 3 | Corrupted & spoofed non-PDF files rejected | **PASS** | Automated test (`test_corrupted_and_fake_pdfs_rejected`) |
| 4 | Encrypted PDFs require password & never bypass | **PASS** | Automated test (`test_encrypted_pdf_requires_password_and_never_bypasses`) |
| 5 | Embedded attachments & external links detected, never opened | **PASS** | Automated test (`test_active_content_detected_and_warned`) |
| 6 | File size & page count limits enforced | **PASS** | Automated test (`test_file_size_and_page_limits_enforced`) |
| 7 | Path traversal & reserved Windows filenames blocked | **PASS** | Automated test (`test_path_traversal_and_reserved_names_sanitized`) |
| 8 | Temporary files deleted after processing | **PASS** | Automated test (`test_safe_temp_dir_cleans_up`) |
| 9 | Safe subprocess execution (`shell=False`, list args) | **PASS** | Code audit of `core/security.py` & `core/ocr_engine.py` |
| 10 | No sensitive PDF content written to history DB or logs | **PASS** | Code audit & `test_processing_history_metadata_only_and_clear` |
| 11 | Excel formula injection (`=...`) neutralized | **PASS** | Automated test (`test_normal_table_and_leading_zeros_in_excel_and_csv`) |

---

## 3. Known Risks & Limitations

1. **Unsigned Windows Binaries:** `PDFSmartUtility.exe` and `PDFSmartUtility_Setup.exe` are **unsigned** because no Authenticode code-signing certificate is configured in this build environment. Windows SmartScreen may warn on first run.
2. **Native C/C++ Parser Surface:** PDF parsing and image decoding rely on native C/C++ libraries (MuPDF, QPDF/pikepdf, OpenCV, Pillow, Tesseract/Leptonica). Keeping dependencies updated is essential to mitigate memory-safety vulnerabilities in upstream native parsers.
3. **Local Filesystem Confidentiality:** Output `.xlsx`, `.csv`, and compressed `.pdf` files are written unencrypted to the user-selected destination folder; users handling confidential government records should store outputs on BitLocker-encrypted drives.
4. **OCR Accuracy on Low-Quality Scans:** Heavily skewed, blurred, or handwritten scans may produce OCR recognition errors. Always review yellow-highlighted low-confidence cells before exporting.
