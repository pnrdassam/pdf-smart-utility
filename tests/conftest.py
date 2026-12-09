"""Shared pytest fixtures generating synthetic PDF test samples for every requirement."""

from __future__ import annotations

import io
import sys
from pathlib import Path

import fitz  # PyMuPDF
import pytest
from PIL import Image, ImageDraw, ImageFont

# Ensure src/ is importable
_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))


def _draw_bordered_table(
    page: fitz.Page,
    x0: float,
    y0: float,
    col_widths: list[float],
    row_height: float,
    rows: list[list[str]],
    fontsize: float = 8.5,
) -> None:
    """Draw a crisp bordered digital PDF table using PyMuPDF shapes & text."""
    shape = page.new_shape()
    total_w = sum(col_widths)
    total_h = row_height * len(rows)

    # Outer border + horizontal lines
    for r in range(len(rows) + 1):
        y = y0 + r * row_height
        shape.draw_line(fitz.Point(x0, y), fitz.Point(x0 + total_w, y))

    # Vertical lines
    cx = x0
    for w in col_widths:
        shape.draw_line(fitz.Point(cx, y0), fitz.Point(cx, y0 + total_h))
        cx += w
    shape.draw_line(fitz.Point(x0 + total_w, y0), fitz.Point(x0 + total_w, y0 + total_h))
    shape.finish(color=(0, 0, 0), width=0.8)
    shape.commit()

    # Cell text
    for r_idx, row in enumerate(rows):
        cx = x0
        for c_idx, val in enumerate(row):
            rect = fitz.Rect(
                cx + 3,
                y0 + r_idx * row_height + 2,
                cx + col_widths[c_idx] - 3,
                y0 + (r_idx + 1) * row_height - 2,
            )
            page.insert_textbox(rect, val, fontsize=fontsize, fontname="helv", color=(0, 0, 0))
            cx += col_widths[c_idx]


@pytest.fixture(scope="session")
def sample_pdfs(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    """Create a full suite of synthetic test PDFs locally."""
    d = tmp_path_factory.mktemp("pdf_samples")
    files: dict[str, Path] = {}

    # 1. Normal digital table PDF with leading-zero codes & account numbers
    normal_pdf = d / "normal_table.pdf"
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    _draw_bordered_table(
        page,
        40,
        60,
        [50, 110, 140, 120, 90],
        24,
        [
            ["SlNo.", "LGD_Code", "Beneficiary_Name", "Account_Number", "Amount"],
            ["1", "0403007002", "A. Rahman", "00123456789012", "12500.50"],
            ["2", "0403007003", "B. Das", "00987654321098", "8400.00"],
            ["3", "000123", "C. Devi", "00001122334455", "=1+1"],
        ],
    )
    doc.save(str(normal_pdf))
    doc.close()
    files["normal"] = normal_pdf

    # 2. Rotated table PDF (modeled on Bongaigaon LGD CODE.pdf: Page 1 normal, Page 2 rotated 90°)
    rotated_pdf = d / "Bongaigaon_LGD_CODE_synthetic.pdf"
    doc = fitz.open()
    p1 = doc.new_page(width=595, height=842)
    p1.insert_text((50, 80), "Cover Summary Page - Bongaigaon District LGD Directory", fontsize=14)
    # Build Page 2 in landscape first, then rotate page by 90° so it presents as portrait rotated table
    p2_src = fitz.open()
    p2 = p2_src.new_page(width=842, height=595)
    lgd_rows = [
        [
            "SlNo.",
            "State_code",
            "State_name",
            "district_code",
            "district_name",
            "block_code",
            "block_name",
            "PANCHAYAT_CODE",
            "PANCHAYAT_NAME",
        ],
        ["1", "18", "ASSAM", "294", "BONGAIGAON", "0403", "BOITAMARI", "0403007002", "CHALANTAPARA"],
        ["2", "18", "ASSAM", "294", "BONGAIGAON", "0403", "BOITAMARI", "0403007003", "DEWANGAON"],
        ["3", "18", "ASSAM", "294", "BONGAIGAON", "0403", "BOITAMARI", "0403007004", "JOGIGHOPA"],
    ]
    _draw_bordered_table(p2, 20, 60, [42, 68, 70, 78, 95, 72, 85, 115, 115], 26, lgd_rows, fontsize=7.5)
    p2.set_rotation(270)
    doc.insert_pdf(p2_src)
    p2_src.close()
    doc.save(str(rotated_pdf))
    doc.close()
    files["rotated_lgd"] = rotated_pdf

    # 3. Landscape PDF with multiple tables on one page
    multi_pdf = d / "landscape_multi_table.pdf"
    doc = fitz.open()
    page = doc.new_page(width=842, height=595)
    _draw_bordered_table(
        page,
        40,
        40,
        [100, 150, 120],
        24,
        [
            ["Dept_Code", "Department", "Staff_Count"],
            ["01", "Revenue", "45"],
            ["02", "Health", "120"],
        ],
    )
    _draw_bordered_table(
        page,
        40,
        240,
        [120, 150, 120],
        24,
        [
            ["Scheme_Code", "Scheme_Name", "Budget"],
            ["0091", "Rural Roads", "500000"],
            ["0092", "Clean Water", "350000"],
        ],
    )
    doc.save(str(multi_pdf))
    doc.close()
    files["multi_table"] = multi_pdf

    # 4. Scanned / image-based PDF (no embedded text layer, drawn as raster image)
    scanned_pdf = d / "scanned_table.pdf"
    img = Image.new("RGB", (1200, 600), "white")
    draw = ImageDraw.Draw(img)
    # Draw table grid
    cols = [60, 260, 620, 960, 1140]
    rows_y = [80, 160, 240, 320]
    for y in rows_y:
        draw.line([(cols[0], y), (cols[-1], y)], fill="black", width=3)
    for x in cols:
        draw.line([(x, rows_y[0]), (x, rows_y[-1])], fill="black", width=3)

    try:
        font = ImageFont.truetype("arial.ttf", 28)
    except OSError:
        font = ImageFont.load_default()

    scan_data = [
        ["SlNo", "Code", "District", "Total"],
        ["1", "0403007002", "Bongaigaon", "125"],
        ["2", "0403007003", "Goalpara", "240"],
    ]
    for r_i, row in enumerate(scan_data):
        for c_i, val in enumerate(row):
            draw.text((cols[c_i] + 15, rows_y[r_i] + 22), val, fill="black", font=font)

    img_buf = io.BytesIO()
    img.save(img_buf, format="PNG")
    doc = fitz.open()
    p = doc.new_page(width=600, height=300)
    p.insert_image(p.rect, stream=img_buf.getvalue())
    doc.save(str(scanned_pdf))
    doc.close()
    files["scanned"] = scanned_pdf

    # 5. Large image-heavy PDF for compression testing
    heavy_pdf = d / "heavy_images.pdf"
    doc = fitz.open()
    for i in range(4):
        p = doc.new_page(width=595, height=842)
        p.insert_text((40, 40), f"Scanned Report Page {i + 1}", fontsize=14)
        # Create a large uncompressed high-res RGB image (1800x2400)
        big_img = Image.new("RGB", (1800, 2400), (245, 248, 255))
        dr = ImageDraw.Draw(big_img)
        for k in range(0, 1800, 40):
            dr.rectangle([k, 100 + (k % 500), k + 30, 1800], fill=(30 + (k % 180), 90, 170))
        buf = io.BytesIO()
        big_img.save(buf, format="PNG")
        p.insert_image(fitz.Rect(40, 70, 555, 800), stream=buf.getvalue())
    doc.save(str(heavy_pdf))
    doc.close()
    files["heavy"] = heavy_pdf

    # 6. 105-page PDF
    many_pages_pdf = d / "pages_105.pdf"
    doc = fitz.open()
    for i in range(105):
        p = doc.new_page(width=595, height=842)
        p.insert_text((50, 60), f"Document Page {i + 1}", fontsize=12)
        if i in (0, 50, 104):
            _draw_bordered_table(
                p,
                50,
                100,
                [80, 150, 100],
                22,
                [["Page", "Code", "Value"], [str(i + 1), f"00{i + 1:04d}", str((i + 1) * 10)]],
            )
    doc.save(str(many_pages_pdf))
    doc.close()
    files["pages_105"] = many_pages_pdf

    # 7. Password-protected PDF
    encrypted_pdf = d / "encrypted.pdf"
    doc = fitz.open()
    p = doc.new_page()
    _draw_bordered_table(p, 50, 60, [80, 140], 24, [["ID", "Secret"], ["007", "Confidential"]])
    doc.save(
        str(encrypted_pdf),
        encryption=fitz.PDF_ENCRYPT_AES_256,
        user_pw="TestPass123!",
        owner_pw="OwnerPass123!",
    )
    doc.close()
    files["encrypted"] = encrypted_pdf

    # 8. Corrupted PDF
    corrupted_pdf = d / "corrupted.pdf"
    corrupted_pdf.write_bytes(b"%PDF-1.7\nThis is not valid PDF binary structure\x00\xff\xfe")
    files["corrupted"] = corrupted_pdf

    # 9. Fake non-PDF renamed to .pdf
    fake_pdf = d / "fake.pdf"
    fake_pdf.write_text("Hello, I am actually a plain text file.", encoding="utf-8")
    files["fake"] = fake_pdf

    # 10. PDF with external link & embedded attachment (security test)
    active_pdf = d / "active_content.pdf"
    doc = fitz.open()
    p = doc.new_page()
    p.insert_text((50, 80), "Click here", fontsize=12)
    p.insert_link({"kind": fitz.LINK_URI, "from": fitz.Rect(50, 65, 150, 90), "uri": "https://example.invalid/phish"})
    doc.embfile_add("payload.txt", b"do not auto open", filename="payload.txt")
    doc.save(str(active_pdf))
    doc.close()
    files["active_content"] = active_pdf

    return files
