"""Functional tests for PDF table extraction, rotated LGD tables, OCR, Excel/CSV export,
PDF compression, processing history, and headless GUI startup.
"""

from __future__ import annotations

import csv
import os
from pathlib import Path

import fitz
import pytest
from openpyxl import load_workbook

from pdf_smart_utility.core.excel_exporter import export_tables_to_csv, export_tables_to_xlsx
from pdf_smart_utility.core.history import HistoryStore
from pdf_smart_utility.core.models import CompressionLevel, ExtractionOptions
from pdf_smart_utility.core.ocr_engine import get_tesseract_status
from pdf_smart_utility.core.pdf_compressor import compress_pdf, estimate_compressed_size
from pdf_smart_utility.core.pdf_extractor import extract_tables_from_pdf
from pdf_smart_utility.core.security import PasswordRequiredError


def test_normal_table_and_leading_zeros_in_excel_and_csv(
    sample_pdfs: dict[str, Path], tmp_path: Path
) -> None:
    tables, _ = extract_tables_from_pdf(sample_pdfs["normal"])
    assert len(tables) == 1
    tbl = tables[0]
    assert tbl.headers == ["SlNo.", "LGD_Code", "Beneficiary_Name", "Account_Number", "Amount"]
    assert len(tbl.rows) == 3

    xlsx_path = tmp_path / "normal_out.xlsx"
    export_tables_to_xlsx(tables, xlsx_path, preserve_leading_zeros=True)

    wb = load_workbook(str(xlsx_path))
    ws = wb.active
    # Leading zeros & 14-digit account numbers MUST stay exact strings
    assert ws["B2"].value == "0403007002"
    assert isinstance(ws["B2"].value, str)
    assert ws["D2"].value == "00123456789012"
    assert isinstance(ws["D2"].value, str)
    assert ws["B4"].value == "000123"
    # Formula injection neutralized
    assert str(ws["E4"].value).startswith("'")
    # Frozen header & autofilter present
    assert ws.freeze_panes == "A2"
    assert ws.auto_filter.ref is not None
    wb.close()

    csv_files = export_tables_to_csv(tables, tmp_path, "normal_out")
    assert len(csv_files) == 1
    with csv_files[0].open("r", encoding="utf-8-sig") as fh:
        rows = list(csv.reader(fh))
    assert rows[1][1] == "0403007002"
    assert rows[1][3] == "00123456789012"


def test_rotated_lgd_table_extraction(sample_pdfs: dict[str, Path], tmp_path: Path) -> None:
    tables, _ = extract_tables_from_pdf(
        sample_pdfs["rotated_lgd"],
        ExtractionOptions(page_selection="2", auto_rotate=True),
    )
    assert len(tables) == 1
    tbl = tables[0]
    assert "PANCHAYAT_CODE" in tbl.headers
    assert "PANCHAYAT_NAME" in tbl.headers
    assert len(tbl.rows) == 3

    codes = [r[7].value for r in tbl.rows]
    assert codes == ["0403007002", "0403007003", "0403007004"]

    xlsx_path = tmp_path / "bongaigaon_lgd.xlsx"
    export_tables_to_xlsx(tables, xlsx_path, preserve_leading_zeros=True)
    wb = load_workbook(str(xlsx_path))
    ws = wb.active
    assert ws["H2"].value == "0403007002"
    assert isinstance(ws["H2"].value, str)
    wb.close()


def test_landscape_multiple_tables_on_single_page(sample_pdfs: dict[str, Path]) -> None:
    tables, _ = extract_tables_from_pdf(sample_pdfs["multi_table"])
    assert len(tables) == 2
    assert tables[0].headers[0] == "Dept_Code"
    assert tables[1].headers[0] == "Scheme_Code"


def test_100_plus_pages_extraction(sample_pdfs: dict[str, Path]) -> None:
    tables, _ = extract_tables_from_pdf(
        sample_pdfs["pages_105"],
        ExtractionOptions(page_selection="1,51,105"),
    )
    assert len(tables) == 3
    assert [t.page_number for t in tables] == [1, 51, 105]


def test_encrypted_pdf_extraction(sample_pdfs: dict[str, Path]) -> None:
    with pytest.raises(PasswordRequiredError):
        extract_tables_from_pdf(sample_pdfs["encrypted"])

    tables, _ = extract_tables_from_pdf(
        sample_pdfs["encrypted"],
        ExtractionOptions(password="TestPass123!"),
    )
    assert len(tables) == 1
    assert tables[0].rows[0][0].value == "007"


def test_scanned_pdf_offline_ocr(sample_pdfs: dict[str, Path]) -> None:
    ok, _ = get_tesseract_status()
    if not ok:
        pytest.skip("Tesseract OCR not yet installed in test environment")

    tables, _ = extract_tables_from_pdf(
        sample_pdfs["scanned"],
        ExtractionOptions(auto_ocr_scans=True, auto_deskew=True),
    )
    assert len(tables) >= 1
    tbl = tables[0]
    assert tbl.extraction_method == "ocr"
    assert tbl.avg_confidence is not None
    all_text = " ".join(tbl.headers + [c.value for r in tbl.rows for c in r])
    assert "0403007002" in all_text or "Bongaigaon" in all_text


def test_pdf_compression_all_four_levels_and_no_overwrite(
    sample_pdfs: dict[str, Path], tmp_path: Path
) -> None:
    src = sample_pdfs["heavy"]
    orig_bytes = src.read_bytes()

    est_med = estimate_compressed_size(src, CompressionLevel.MEDIUM)
    assert 0 < est_med < len(orig_bytes)

    sizes: dict[CompressionLevel, int] = {}
    for level in (
        CompressionLevel.LOW,
        CompressionLevel.MEDIUM,
        CompressionLevel.HIGH,
        CompressionLevel.MAXIMUM,
    ):
        report = compress_pdf(src, output_dir=tmp_path, level=level)
        assert report.success, report.error_message
        assert report.verified_openable
        assert report.output_file is not None and report.output_file.is_file()
        assert report.output_file != src
        assert report.compressed_size_bytes < report.original_size_bytes
        assert report.reduction_percent > 20.0
        sizes[level] = report.compressed_size_bytes

        # Verify page count & dimensions preserved
        with fitz.open(str(report.output_file)) as doc:
            assert doc.page_count == 4

    # Original file must be byte-for-byte untouched
    assert src.read_bytes() == orig_bytes
    assert sizes[CompressionLevel.MAXIMUM] <= sizes[CompressionLevel.LOW]


def test_pdf_compression_to_user_target_size(
    sample_pdfs: dict[str, Path], tmp_path: Path
) -> None:
    src = sample_pdfs["heavy"]
    orig_size = src.stat().st_size

    # Choose a realistic target smaller than original (e.g. 25% of original size)
    target_bytes = max(30_000, orig_size // 4)
    report = compress_pdf(
        src,
        output_dir=tmp_path,
        level=CompressionLevel.TARGET_SIZE,
        target_size_bytes=target_bytes,
    )
    assert report.success, report.error_message
    assert report.verified_openable
    assert report.output_file is not None and report.output_file.is_file()
    assert report.target_size_bytes == target_bytes
    assert report.target_achieved is True
    assert report.compressed_size_bytes <= target_bytes

    # Already smaller than target should succeed without error
    large_target = orig_size * 2
    rep_ok = compress_pdf(
        src,
        output_dir=tmp_path,
        level=CompressionLevel.TARGET_SIZE,
        target_size_bytes=large_target,
    )
    assert rep_ok.success
    assert rep_ok.target_achieved is True
    assert rep_ok.compressed_size_bytes <= large_target


def test_non_tabular_pdf_flagged_and_not_forced_to_excel(tmp_path: Path) -> None:
    from pdf_smart_utility.core.pdf_extractor import assess_pdf_tabular_content

    letter_pdf = tmp_path / "official_letter.pdf"
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    paragraphs = [
        "OFFICE OF THE DIRECTORATE OF PANCHAYAT AND RURAL DEVELOPMENT",
        "Subject: General guidelines for quarterly administrative review meetings.",
        "Sir/Madam, With reference to the subject cited above, all district offices are "
        "requested to submit their narrative progress reports before the end of the month.",
        "Please ensure that all official correspondence is signed and dated properly. "
        "This circular is issued for immediate compliance by all concerned officers.",
        "Yours faithfully, State Program Executive.",
    ]
    y = 70
    for para in paragraphs:
        rect = fitz.Rect(50, y, 545, y + 70)
        page.insert_textbox(rect, para, fontsize=11, fontname="helv")
        y += 85
    doc.save(str(letter_pdf))
    doc.close()

    looks_tabular, msg = assess_pdf_tabular_content(letter_pdf)
    assert looks_tabular is False
    assert "PDF to Word" in msg

    tables, warnings = extract_tables_from_pdf(letter_pdf)
    assert tables == []
    assert any("tabular" in w.lower() for w in warnings)


def test_processing_history_metadata_only_and_clear(tmp_path: Path) -> None:
    db = tmp_path / "test_history.db"
    store = HistoryStore(db_path=db)

    store.add_record(
        file_name="C:/secret/path/report.pdf",
        original_size_bytes=10_000_000,
        output_size_bytes=2_500_000,
        processing_type="PDF Compress",
        status="Success",
        output_location=str(tmp_path / "out.pdf"),
    )
    store.add_record(
        file_name="lgd.pdf",
        original_size_bytes=500_000,
        output_size_bytes=120_000,
        processing_type="PDF to Excel",
        status="Success",
        output_location=str(tmp_path / "lgd.xlsx"),
    )

    records = store.list_records()
    assert len(records) == 2
    # Basename only stored
    assert records[1].file_name == "report.pdf"

    stats = store.get_dashboard_stats()
    assert stats.total_files_processed == 2
    assert stats.total_pdfs_converted == 1
    assert stats.total_pdfs_compressed == 1
    assert stats.total_storage_saved_bytes == 7_500_000

    store.clear_history()
    assert store.list_records() == []


def test_gui_main_window_instantiates_offscreen(tmp_path: Path) -> None:
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PySide6.QtWidgets import QApplication, QLabel

    from pdf_smart_utility.ui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    win = MainWindow(history=HistoryStore(db_path=tmp_path / "gui_hist.db"))
    assert win.windowTitle().startswith("PDF Smart Utility")
    assert win.stack.count() == 10

    # Verify offline badge and security guarantee footer are removed and developer info is present
    label_texts = [lbl.text() for lbl in win.findChildren(QLabel)]
    joined = "\n".join(label_texts)
    assert "100% OFFLINE • LOCAL ONLY" not in joined
    assert "Security Guarantee" not in joined
    assert "Samiran Bordoloi" in joined
    assert "State Program Executive" in joined
    assert "Panchayat and Rural Development" in joined

    # Verify Custom Target Size radio button exists on CompressorPage
    assert CompressionLevel.TARGET_SIZE in win.compressor_page.radio_map

    win.close()
    app.processEvents()


def test_gui_auto_detect_page_numbers_excel_and_word(
    sample_pdfs: dict[str, Path], tmp_path: Path
) -> None:
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PySide6.QtWidgets import QApplication

    from pdf_smart_utility.ui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    win = MainWindow(history=HistoryStore(db_path=tmp_path / "gui_pages.db"))

    # 4-page PDF -> auto-detects "1-4" in both Excel and Word pages
    win.excel_page._add_files([sample_pdfs["heavy"]])
    assert win.excel_page.pages_edit.text() == "1-4"
    assert "4 pages" in win.excel_page.page_count_lbl.text()
    win.excel_page._clear_files()
    assert win.excel_page.pages_edit.text() == "all"

    # 1-page PDF -> auto-detects "1"
    win.word_page._add_files([sample_pdfs["normal"]])
    assert win.word_page.pages_edit.text() == "1"
    assert "1 page" in win.word_page.page_count_lbl.text()
    win.word_page._clear_files()
    win.word_page._add_files([sample_pdfs["heavy"]])
    assert win.word_page.pages_edit.text() == "1-4"

    win.close()
    app.processEvents()


def test_pdf_splitter_all_modes(sample_pdfs: dict[str, Path], tmp_path: Path) -> None:
    from pdf_smart_utility.core.pdf_splitter import split_pdf

    src = sample_pdfs["heavy"]  # 4 pages

    # 1. Split every 2 pages -> 2 PDFs of 2 pages each
    rep_n = split_pdf(src, tmp_path / "every2", mode="every_n", every_n=2)
    assert rep_n.success
    assert len(rep_n.output_files) == 2
    for out_p in rep_n.output_files:
        with fitz.open(str(out_p)) as d:
            assert d.page_count == 2

    # 2. Split by custom ranges -> 2 PDFs (pages 1-2, page 4)
    rep_r = split_pdf(src, tmp_path / "ranges", mode="ranges", ranges_text="1-2, 4")
    assert rep_r.success
    assert len(rep_r.output_files) == 2
    with fitz.open(str(rep_r.output_files[0])) as d:
        assert d.page_count == 2
    with fitz.open(str(rep_r.output_files[1])) as d:
        assert d.page_count == 1

    # 3. Extract specific pages into a single PDF
    rep_e = split_pdf(src, tmp_path / "extract", mode="extract_single", ranges_text="1,3")
    assert rep_e.success
    assert len(rep_e.output_files) == 1
    with fitz.open(str(rep_e.output_files[0])) as d:
        assert d.page_count == 2


def test_pdf_merger_with_ranges_and_bookmarks(sample_pdfs: dict[str, Path], tmp_path: Path) -> None:
    from pdf_smart_utility.core.pdf_merger import merge_pdfs

    out_pdf = tmp_path / "merged.pdf"
    rep = merge_pdfs(
        [sample_pdfs["normal"], sample_pdfs["heavy"], sample_pdfs["multi_table"]],
        output_path=out_pdf,
        page_ranges={str(sample_pdfs["heavy"]): "1-2"},
        add_bookmarks=True,
    )
    assert rep.success
    assert rep.verified_openable
    assert rep.total_pages == 1 + 2 + 1
    with fitz.open(str(out_pdf)) as d:
        assert d.page_count == 4
        toc = d.get_toc()
        assert len(toc) == 3


def test_pdf_to_word_digital_and_scanned(sample_pdfs: dict[str, Path], tmp_path: Path) -> None:
    from docx import Document

    from pdf_smart_utility.core.pdf_to_word import convert_pdf_to_word

    out_docx = tmp_path / "normal.docx"
    rep = convert_pdf_to_word(sample_pdfs["normal"], out_docx)
    assert rep.success
    assert rep.verified_openable
    assert rep.tables_converted >= 1

    doc = Document(str(out_docx))
    assert len(doc.tables) >= 1
    all_cell_text = " ".join(
        cell.text for tbl in doc.tables for row in tbl.rows for cell in row.cells
    )
    assert "0403007002" in all_cell_text

    # Scanned PDF -> Word via offline Tesseract OCR
    out_scan_docx = tmp_path / "scanned.docx"
    rep_scan = convert_pdf_to_word(sample_pdfs["scanned"], out_scan_docx, auto_ocr_scans=True)
    assert rep_scan.success
    assert rep_scan.verified_openable
    assert rep_scan.ocr_pages_count == 1


def test_pdf_preview_widget_loads_and_paginates(sample_pdfs: dict[str, Path]) -> None:
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PySide6.QtWidgets import QApplication

    from pdf_smart_utility.ui.widgets import PdfPreviewWidget

    app = QApplication.instance() or QApplication([])
    preview = PdfPreviewWidget()
    preview.resize(500, 600)
    preview.load_pdf(sample_pdfs["heavy"])
    assert preview.total_lbl.text() == "/ 4"
    assert preview.current_page_number() == 1
    assert not preview.page_label.pixmap().isNull()

    preview.page_spin.setValue(2)
    assert preview.current_page_number() == 2
    preview.clear_preview()
    assert preview.total_lbl.text() == "/ 0"
    preview.close()
    app.processEvents()


def test_rotated_scanned_lgd_table_excel_and_word(tmp_path: Path) -> None:
    """Verify a 90°-clockwise rotated scanned 9-column LGD table extracts upright to both Excel and Word."""
    import io

    from docx import Document
    from docx.enum.section import WD_ORIENT
    from PIL import Image, ImageDraw, ImageFont

    from pdf_smart_utility.core.pdf_to_word import convert_pdf_to_word

    ok, _ = get_tesseract_status()
    if not ok:
        pytest.skip("Tesseract OCR not installed")

    # Draw a crisp 9-column LGD table upright, then rotate 90° CW (same as Bongaigaon LGD CODE Page 2)
    img = Image.new("RGB", (2200, 620), "white")
    draw = ImageDraw.Draw(img)
    col_x = [40, 140, 320, 520, 740, 1020, 1240, 1520, 1840, 2160]
    row_y = [60, 150, 240, 330, 420]
    for y in row_y:
        draw.line([(col_x[0], y), (col_x[-1], y)], fill="black", width=3)
    for x in col_x:
        draw.line([(x, row_y[0]), (x, row_y[-1])], fill="black", width=3)

    try:
        font = ImageFont.truetype("arial.ttf", 26)
    except OSError:
        font = ImageFont.load_default()

    data = [
        ["SlNo", "state_code", "state_name", "district_code", "district_name", "block_code", "block_name", "PANCHAYAT_CODE", "PANCHAYAT_NAME"],
        ["1", "04", "ASSAM", "0403", "BONGAIGAON", "0403007", "BOITAMARI", "0403007002", "TENGAGAON"],
        ["2", "04", "ASSAM", "0403", "BONGAIGAON", "0403007", "BOITAMARI", "0403007003", "BAMUNITILLA"],
        ["3", "04", "ASSAM", "0403", "BONGAIGAON", "0403007", "BOITAMARI", "0403007004", "MULAGAON"],
    ]
    for r_i, row in enumerate(data):
        for c_i, val in enumerate(row):
            draw.text((col_x[c_i] + 10, row_y[r_i] + 28), val, fill="black", font=font)

    # Rotate 90° clockwise (needs 270° CW / 90° CCW to restore upright)
    rotated_img = img.rotate(-90, expand=True)
    buf = io.BytesIO()
    rotated_img.save(buf, format="PNG")

    pdf_path = tmp_path / "rotated_scan_lgd.pdf"
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.insert_image(page.rect, stream=buf.getvalue())
    doc.save(str(pdf_path))
    doc.close()

    # 1. PDF to Excel
    tables, _ = extract_tables_from_pdf(
        pdf_path,
        ExtractionOptions(auto_ocr_scans=True, auto_rotate=True, auto_deskew=True),
    )
    assert len(tables) == 1
    tbl = tables[0]
    assert tbl.page_rotation_applied == 270
    assert tbl.num_cols == 9
    assert tbl.num_rows == 3

    xlsx_path = tmp_path / "rotated_scan_lgd.xlsx"
    export_tables_to_xlsx(tables, xlsx_path, preserve_leading_zeros=True)
    wb = load_workbook(str(xlsx_path))
    ws = wb.active
    all_excel_vals = " ".join(
        str(ws.cell(r, c).value or "") for r in range(1, 5) for c in range(1, 10)
    )
    assert "BONGAIGAON" in all_excel_vals
    assert "0403007002" in all_excel_vals
    wb.close()

    # 2. PDF to Word (should auto-rotate AND switch Word section to Landscape for 9 columns!)
    docx_path = tmp_path / "rotated_scan_lgd.docx"
    wrep = convert_pdf_to_word(pdf_path, docx_path, auto_ocr_scans=True)
    assert wrep.success
    assert wrep.tables_converted == 1
    wdoc = Document(str(docx_path))
    assert wdoc.sections[-1].orientation == WD_ORIENT.LANDSCAPE
    assert len(wdoc.tables) == 1
    assert len(wdoc.tables[0].columns) == 9
    all_word_vals = " ".join(
        cell.text for row in wdoc.tables[0].rows for cell in row.cells
    )
    assert "BONGAIGAON" in all_word_vals
    assert "0403007002" in all_word_vals


def test_lan_transfer_native_send_receive_approval_pin_and_sha256(tmp_path: Path) -> None:
    from pdf_smart_utility.core.lan_transfer import (
        LanDiscoveryService,
        LanTransferError,
        LanTransferReceiver,
        TransferOffer,
        compute_file_sha256,
        send_files_to_peer,
    )

    recv_dir = tmp_path / "receiver_inbox"
    file_a = tmp_path / "report_2mb.bin"
    file_b = tmp_path / "অসম_document.docx"
    payload_a = b"PDFSmartUtility-Native-WiFi-" * 80_000  # ~2.24 MB
    payload_b = b"PK\x03\x04" + (b"B" * 250_000)
    file_a.write_bytes(payload_a)
    file_b.write_bytes(payload_b)
    sha_a = compute_file_sha256(file_a)
    sha_b = compute_file_sha256(file_b)

    allow_flag = {"accept": False}
    seen_offers: list[TransferOffer] = []

    def _on_offer(offer: TransferOffer) -> bool:
        seen_offers.append(offer)
        return allow_flag["accept"]

    receiver = LanTransferReceiver(
        receive_dir=recv_dir,
        device_name="OFFICE-RECV-PC",
        port=0,
        bind_host="127.0.0.1",
        require_pin=True,
        pin="654321",
        require_approval=True,
        on_incoming_offer=_on_offer,
    )
    port = receiver.start()
    try:
        # Public internet host must be refused
        with pytest.raises(LanTransferError):
            send_files_to_peer("8.8.8.8", port, [file_a], sender_name="SENDER-PC", pin="654321")

        # Wrong PIN must be rejected
        with pytest.raises(LanTransferError, match="PIN"):
            send_files_to_peer("127.0.0.1", port, [file_a], sender_name="SENDER-PC", pin="000000")

        # Valid PIN but user declines transfer
        allow_flag["accept"] = False
        with pytest.raises(LanTransferError, match="declined"):
            send_files_to_peer("127.0.0.1", port, [file_a], sender_name="SENDER-PC", pin="654321")
        assert len(seen_offers) == 1
        assert seen_offers[0].sender_name == "SENDER-PC"
        assert not (recv_dir / file_a.name).exists()

        # Valid PIN and user accepts multi-file batch transfer (including Unicode filename)
        allow_flag["accept"] = True
        results = send_files_to_peer(
            "127.0.0.1",
            port,
            [file_a, file_b],
            sender_name="SENDER-PC",
            pin="654321",
        )
        assert len(results) == 2
        assert all(r.success for r in results)
        assert results[0].peer_name == "OFFICE-RECV-PC"

        saved_a = recv_dir / file_a.name
        saved_b = recv_dir / file_b.name
        assert saved_a.is_file() and saved_a.read_bytes() == payload_a
        assert saved_b.is_file() and saved_b.read_bytes() == payload_b
        assert compute_file_sha256(saved_a) == sha_a == results[0].sha256
        assert compute_file_sha256(saved_b) == sha_b == results[1].sha256

        # Discovery service starts and stops cleanly on a custom port
        disc = LanDiscoveryService(device_name="TEST-SCANNER", discovery_port=0)
        disc.start()
        disc.set_announce(True, port, True)
        disc.set_scanning(True)
        disc.stop()
    finally:
        receiver.stop()


def test_images_to_pdf_and_pdf_to_images(tmp_path: Path) -> None:
    from PIL import Image

    from pdf_smart_utility.core.image_pdf import images_to_pdf, pdf_to_images

    img1 = tmp_path / "page1.png"
    img2 = tmp_path / "page2.jpg"
    Image.new("RGB", (400, 300), "navy").save(str(img1))
    Image.new("RGB", (300, 500), "forestgreen").save(str(img2))

    out_pdf = tmp_path / "combined.pdf"
    rep_pdf = images_to_pdf([img1, img2], out_pdf, page_size="a4_portrait")
    assert rep_pdf.success
    assert rep_pdf.page_count == 2
    assert out_pdf.is_file()

    img_out_dir = tmp_path / "rendered"
    rep_imgs = pdf_to_images(out_pdf, img_out_dir, image_format="png", dpi=150, page_selection="1-2")
    assert rep_imgs.success
    assert len(rep_imgs.output_files) == 2
    assert all(p.is_file() and p.suffix == ".png" for p in rep_imgs.output_files)


def test_organize_rotate_delete_and_protect_pdf(sample_pdfs: dict[str, Path], tmp_path: Path) -> None:
    from pdf_smart_utility.core.pdf_organizer import PageTransform, organize_and_protect_pdf

    src = sample_pdfs["heavy"]  # 4 pages
    protected_pdf = tmp_path / "protected.pdf"
    rep = organize_and_protect_pdf(
        source_path=src,
        output_path=protected_pdf,
        page_plan=[
            PageTransform(source_index=2, extra_rotation=90),
            PageTransform(source_index=0, extra_rotation=180),
        ],
        new_password="Secret123",
    )
    assert rep.success
    assert rep.output_pages == 2
    assert rep.encrypted is True

    with fitz.open(str(protected_pdf)) as doc:
        assert doc.needs_pass
        assert doc.authenticate("Secret123")
        assert doc.page_count == 2
        assert doc[0].rotation == 90
        assert doc[1].rotation == 180

    # Unlock back into an unencrypted PDF
    unlocked_pdf = tmp_path / "unlocked.pdf"
    rep2 = organize_and_protect_pdf(
        source_path=protected_pdf,
        output_path=unlocked_pdf,
        source_password="Secret123",
        new_password=None,
    )
    assert rep2.success
    assert rep2.encrypted is False
    with fitz.open(str(unlocked_pdf)) as doc2:
        assert not doc2.needs_pass
        assert doc2.page_count == 2


