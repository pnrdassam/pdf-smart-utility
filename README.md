# PDF Smart Utility – Offline Desktop Edition

**Version:** 1.1.0  
**Platforms:** Windows 10 & Windows 11 (64-bit) · macOS 11+ (Apple Silicon & Intel)  
**Operation Mode:** 100% Offline / Local Processing Only

---

## Overview

**PDF Smart Utility – Offline Desktop Edition** is a standalone Windows desktop application designed for secure, completely offline PDF processing. It provides:

1. **PDF to Excel Converter**
   - Drag-and-drop or browse one or multiple PDF files simultaneously.
   - Extracts tables from both digitally generated PDFs and scanned/image-based PDFs.
   - Automatically detects and corrects rotated pages and sideways/landscape tables.
   - Handles multiple tables on a single page, page ranges (`all` or e.g. `1,2,4-6`), manual table region selection, and column/row separator adjustment.
   - Built-in **offline Tesseract OCR** with image deskewing, denoising, contrast enhancement, per-cell OCR confidence scores, and yellow highlighting for low-confidence cells.
   - Interactive inline table preview and editor before export.
   - Exports formatted multi-worksheet **XLSX** workbooks (bold headers, auto-sized columns, AutoFilter, frozen header row, borders, proper alignment) and UTF-8 **CSV** files.
   - **Preserves leading zeros and identifier codes** (such as LGD codes like `0403007002` and bank account numbers) as text without numeric truncation.

2. **PDF Compressor**
   - Supports single and batch compression of digital and scanned PDFs.
   - Four compression levels: **Low**, **Medium**, **High**, and **Maximum** (with quality-loss warning).
   - Shows original size and estimated compressed size before processing.
   - Preserves page orientation, page dimensions, and readable text.
   - Never overwrites the original PDF automatically.
   - Verifies that every compressed PDF reopens cleanly and reports Original Size, Compressed Size, Space Saved, Reduction %, Processing Time, and Output Location.

3. **PDF to Word (`.docx`) Converter**
   - Converts digital and scanned PDFs into editable Microsoft Word (`.docx`) documents offline.
   - Preserves headings, paragraphs, bold/italic formatting, native Word tables, embedded images, and portrait/landscape orientation.
   - Automatically runs offline Tesseract OCR on scanned pages.

4. **PDF Separator (Split PDF)**
   - Split every N pages (e.g., 1 page per PDF or N-page chunks), split by custom page ranges (`1-3, 4-6, 7`), or extract selected pages into a single PDF.
   - Never overwrites originals and verifies every generated PDF opens cleanly.

5. **Merge PDF**
   - Combine multiple PDFs in user-defined order (Move Up / Move Down) with optional per-file page ranges and automatic bookmarks for each source document.

6. **Application Dashboard**
   - Displays Total Files Processed, Total PDFs Converted, Total PDFs Compressed, Total Storage Saved, Recent Activities, and Application Settings.

7. **Processing History**
   - Local SQLite log storing operational metadata only (file name, sizes, type, timestamp, status, output location).
   - Never stores PDF contents, passwords, or extracted table data.
   - One-click **Clear History** with SQLite `VACUUM`.

---

## Installation (Windows 10 / 11)

### Option A: Windows Installer (`PDFSmartUtility_Setup.exe`)
1. Download or copy `dist\PDFSmartUtility_Setup.exe` to your Windows PC.
2. Double-click `PDFSmartUtility_Setup.exe`.
   > **Important Code-Signing Disclosure:** This installer is **unsigned** (no commercial Authenticode certificate was used to sign it). Windows SmartScreen may display an *"Unknown publisher"* warning. Click **More info → Run anyway** only if you trust the build source.
3. Follow the installer wizard:
   - Default install folder: `C:\Program Files\PDF Smart Utility` (or per-user install if you choose non-admin mode).
   - Creates Start Menu shortcuts and an optional Desktop shortcut.
   - Requires **no separate Python installation** and **no internet connection**.

### Option B: Standalone Portable Executable (`PDFSmartUtility.exe`)
- Copy `dist\PDFSmartUtility.exe` anywhere on your PC and double-click to launch directly.

### Uninstallation
- Open **Windows Settings → Apps → Installed apps**, find **PDF Smart Utility – Offline Desktop Edition**, and click **Uninstall**, or run **Uninstall PDF Smart Utility** from the Start Menu.
- Uninstallation cleanly removes the installed binaries and per-user history/settings under `%LOCALAPPDATA%\PDFSmartUtility`. No background services, firewall changes, or registry modifications are left behind.

---

## Running From Source (Developers)

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py
```

### Running Tests
```powershell
.\.venv\Scripts\python.exe -m pytest -v
```

### Building the Standalone EXE & Installer
```powershell
.\.venv\Scripts\python.exe -m PyInstaller --clean --noconfirm build\pdf_smart_utility.spec
& "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe" build\installer.iss
```

---

## macOS Support (Apple Silicon & Intel)

### Running From Source (macOS)
```bash
# Optional: install offline Tesseract OCR (and dylibbundler if building a self-contained .dmg)
brew install tesseract

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python main.py
```

### Building the macOS `.app` Bundle & `.dmg` Installer
Run on a Mac:
```bash
chmod +x build/build_release_mac.sh
./build/build_release_mac.sh
```
This produces `dist/PDFSmartUtility.app`, `dist/PDFSmartUtility_macOS.dmg`, and `dist/version_mac.json`.

> **macOS Gatekeeper Note (Unsigned App):** If you distribute an unsigned `.app`/`.dmg`, macOS may warn that the developer cannot be verified. Users can right-click **PDFSmartUtility.app → Open**, or run `xattr -cr /Applications/PDFSmartUtility.app`.

Per-user settings and history on macOS are stored in `~/Library/Application Support/PDFSmartUtility`.
