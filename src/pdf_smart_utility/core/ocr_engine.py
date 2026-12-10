"""Offline Tesseract OCR, 4-way orientation detection, deskewing, and high-accuracy scanned table extraction."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import cv2
import fitz  # PyMuPDF
import numpy as np
from PIL import Image

from pdf_smart_utility.config import find_tesseract_executable
from pdf_smart_utility.core.models import ExtractedTable, ExtractionOptions, TableCell
from pdf_smart_utility.core.security import run_safe_subprocess, safe_temp_dir


class OCREngineError(Exception):
    """Raised when local OCR cannot be executed."""


def get_tesseract_status() -> tuple[bool, str]:
    """Return (is_available, status_message) for bundled/local Tesseract OCR."""
    exe, tessdata = find_tesseract_executable()
    if exe is None:
        return False, "Tesseract OCR not found locally."
    if tessdata is None or not (tessdata / "eng.traineddata").is_file():
        return False, f"Tesseract found at {exe}, but eng.traineddata is missing."
    return True, f"Offline Tesseract ready ({exe.parent.name})"


def _tesseract_env(tessdata_dir: Path | None) -> dict[str, str]:
    env = os.environ.copy()
    if tessdata_dir is not None:
        env["TESSDATA_PREFIX"] = str(tessdata_dir)
    return env


def rotate_image_90(image: np.ndarray, degrees_cw: int) -> np.ndarray:
    deg = degrees_cw % 360
    if deg == 90:
        return cv2.rotate(image, cv2.ROTATE_90_CLOCKWISE)
    if deg == 180:
        return cv2.rotate(image, cv2.ROTATE_180)
    if deg == 270:
        return cv2.rotate(image, cv2.ROTATE_90_COUNTERCLOCKWISE)
    return image


def deskew_image(bgr_image: np.ndarray) -> tuple[np.ndarray, float]:
    """Detect and correct small skew angles (-15° to +15°) in scanned document images."""
    gray = cv2.cvtColor(bgr_image, cv2.COLOR_BGR2GRAY)
    gray_inv = cv2.bitwise_not(gray)
    _, thresh = cv2.threshold(gray_inv, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)

    edges = cv2.Canny(gray, 50, 150, apertureSize=3)
    lines = cv2.HoughLinesP(
        edges,
        rho=1,
        theta=np.pi / 180.0,
        threshold=100,
        minLineLength=max(40, bgr_image.shape[1] // 8),
        maxLineGap=15,
    )
    angles: list[float] = []
    if lines is not None and len(lines) > 0:
        for line in lines.reshape(-1, 4):
            x1, y1, x2, y2 = line
            dx = x2 - x1
            dy = y2 - y1
            if abs(dx) > abs(dy) and abs(dx) > 20:
                angle = float(np.degrees(np.arctan2(dy, dx)))
                if -15.0 <= angle <= 15.0:
                    angles.append(angle)

    if angles:
        skew_angle = float(np.median(angles))
    else:
        coords = np.column_stack(np.where(thresh > 0))
        if len(coords) < 50:
            return bgr_image, 0.0
        rect = cv2.minAreaRect(coords)
        raw_angle = rect[-1]
        if raw_angle < -45:
            skew_angle = -(90 + raw_angle)
        elif raw_angle > 45:
            skew_angle = 90 - raw_angle
        else:
            skew_angle = -raw_angle
        if abs(skew_angle) > 15.0:
            return bgr_image, 0.0

    if abs(skew_angle) < 0.35:
        return bgr_image, 0.0

    h, w = bgr_image.shape[:2]
    center = (w // 2, h // 2)
    rot_mat = cv2.getRotationMatrix2D(center, skew_angle, 1.0)
    rotated = cv2.warpAffine(
        bgr_image,
        rot_mat,
        (w, h),
        flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=(255, 255, 255),
    )
    return rotated, skew_angle


def enhance_for_ocr(bgr_image: np.ndarray) -> np.ndarray:
    """Improve readability of scanned documents via grayscale, light denoising, and contrast."""
    gray = cv2.cvtColor(bgr_image, cv2.COLOR_BGR2GRAY)
    clahe = cv2.createCLAHE(clipLimit=1.8, tileGridSize=(8, 8))
    enhanced = clahe.apply(gray)
    return enhanced


def _run_tesseract_tsv(
    image_path: Path,
    tesseract_exe: Path,
    tessdata_dir: Path | None,
    lang: str = "eng",
    psm: int = 6,
) -> list[dict[str, Any]]:
    """Run local Tesseract CLI safely and parse TSV word boxes with confidence scores."""
    args = [
        str(tesseract_exe),
        str(image_path),
        "stdout",
        "-l",
        lang,
        "--psm",
        str(psm),
        "tsv",
    ]
    proc = run_safe_subprocess(args, timeout_seconds=120, env=_tesseract_env(tessdata_dir))
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="ignore").strip()
        raise OCREngineError(f"Tesseract OCR failed: {err or 'unknown error'}")

    text = proc.stdout.decode("utf-8", errors="ignore")
    lines = text.splitlines()
    if len(lines) < 2:
        return []

    words: list[dict[str, Any]] = []
    for line in lines[1:]:
        parts = line.split("\t")
        if len(parts) < 12:
            continue
        word_text = parts[11].strip()
        if not word_text:
            continue
        try:
            conf = float(parts[10])
            left = int(parts[6])
            top = int(parts[7])
            width = int(parts[8])
            height = int(parts[9])
        except ValueError:
            continue
        if conf < 0:
            continue
        words.append(
            {
                "text": word_text,
                "conf": conf,
                "x0": left,
                "y0": top,
                "x1": left + width,
                "y1": top + height,
                "w": width,
                "h": height,
                "cx": left + width / 2.0,
                "cy": top + height / 2.0,
            }
        )
    return words


def _score_orientation_words(words: list[dict[str, Any]]) -> float:
    """Score an orientation candidate by meaningful multi-char alphanumeric tokens * confidence."""
    score = 0.0
    for w in words:
        txt = re.sub(r"[^A-Za-z0-9]", "", w["text"])
        if len(txt) >= 2 and w["conf"] >= 35.0:
            # Reward longer clean words/codes (e.g. ASSAM, 0403007002, BONGAIGAON)
            score += w["conf"] * min(len(txt), 10)
    return score


def detect_best_scan_rotation(
    bgr_image: np.ndarray,
    tmp_dir: Path,
    tesseract_exe: Path,
    tessdata_dir: Path | None,
) -> int:
    """Robustly detect 0/90/180/270 degree CW rotation needed to make a scanned page upright.

    1. First tries Tesseract OSD (--psm 0) on a line-cleaned image.
    2. Verifies / falls back to 4-way OCR scoring (0°, 90°, 180°, 270°) on a fast downscaled copy
       so dense bordered tables rotated sideways (90° or 270°) are ALWAYS corrected accurately.
    """
    # Downscale to ~1200px max edge for fast orientation scoring
    h, w = bgr_image.shape[:2]
    scale = min(1.0, 1200.0 / max(h, w))
    small = (
        cv2.resize(bgr_image, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
        if scale < 1.0
        else bgr_image
    )
    gray = enhance_for_ocr(small)
    x_l, y_l, mask = _detect_grid_lines(gray)
    cleaned = gray.copy()
    if len(x_l) >= 2 or len(y_l) >= 2:
        cleaned[cv2.dilate(mask, np.ones((3, 3), np.uint8), iterations=1) > 0] = 255

    # Fast OSD check first
    osd_hint: int | None = None
    if tessdata_dir is not None and (tessdata_dir / "osd.traineddata").is_file():
        osd_path = tmp_dir / "osd_probe.png"
        cv2.imwrite(str(osd_path), cleaned)
        try:
            proc = run_safe_subprocess(
                [str(tesseract_exe), str(osd_path), "stdout", "--psm", "0"],
                timeout_seconds=25,
                env=_tesseract_env(tessdata_dir),
            )
            out = (proc.stdout + proc.stderr).decode("utf-8", errors="ignore")
            m_rot = re.search(r"Rotate:\s*(\d+)", out)
            m_conf = re.search(r"Orientation confidence:\s*([\d.]+)", out)
            if m_rot:
                rot_val = int(m_rot.group(1))
                conf_val = float(m_conf.group(1)) if m_conf else 0.0
                if rot_val in {0, 90, 180, 270} and conf_val >= 4.0:
                    return rot_val
                if rot_val in {0, 90, 180, 270}:
                    osd_hint = rot_val
        except Exception:
            pass

    # 4-way confidence scoring (completely immune to OSD failures on dense tables)
    best_rot = 0
    best_score = -1.0
    scores: dict[int, float] = {}

    for deg in (0, 270, 90, 180):
        cand = rotate_image_90(cleaned, deg)
        cand_path = tmp_dir / f"orient_{deg}.png"
        cv2.imwrite(str(cand_path), cand)
        try:
            words = _run_tesseract_tsv(cand_path, tesseract_exe, tessdata_dir, lang="eng", psm=11)
        except Exception:
            words = []
        sc = _score_orientation_words(words)
        scores[deg] = sc
        if sc > best_score:
            best_score = sc
            best_rot = deg

    # Require a meaningful improvement over 0° before rotating (avoid unnecessary rotation on clean upright pages)
    if best_rot != 0 and scores.get(0, 0.0) > 0:
        if best_score < scores[0] * 1.35:
            return 0
    if best_score <= 0 and osd_hint is not None:
        return osd_hint
    return best_rot


def _cluster_line_positions(proj: np.ndarray, min_len: int, min_gap: int = 10) -> list[int]:
    """Cluster 1D line-projection indices into sorted line center coordinates."""
    idxs = np.where(proj >= min_len)[0]
    if len(idxs) == 0:
        return []
    clusters: list[list[int]] = [[int(idxs[0])]]
    for pos in idxs[1:]:
        if int(pos) - clusters[-1][-1] <= min_gap:
            clusters[-1].append(int(pos))
        else:
            clusters.append([int(pos)])
    return [int(np.mean(c)) for c in clusters]


def _extract_morph_lines(gray: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Extract horizontal, vertical, and combined table grid line masks from a grayscale image."""
    h, w = gray.shape[:2]
    inv = cv2.adaptiveThreshold(
        cv2.bitwise_not(gray),
        255,
        cv2.ADAPTIVE_THRESH_MEAN_C,
        cv2.THRESH_BINARY,
        15,
        -2,
    )

    h_kernel_len = max(25, w // 22)
    v_kernel_len = max(25, h // 22)

    h_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (h_kernel_len, 1))
    v_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (1, v_kernel_len))

    h_lines_img = cv2.dilate(cv2.erode(inv, h_kernel, iterations=1), h_kernel, iterations=1)
    v_lines_img = cv2.dilate(cv2.erode(inv, v_kernel, iterations=1), v_kernel, iterations=1)
    lines_mask = cv2.bitwise_or(h_lines_img, v_lines_img)
    return h_lines_img, v_lines_img, lines_mask


def detect_table_regions(
    gray: np.ndarray,
) -> tuple[list[tuple[tuple[int, int, int, int], list[int], list[int]]], np.ndarray]:
    """Detect independent bordered table regions and their local (x_lines, y_lines) grids.

    Returns (regions, lines_mask) where each region is ((tx0, ty0, tx1, ty1), x_lines, y_lines)
    sorted top-to-bottom.
    """
    h, w = gray.shape[:2]
    h_lines_img, v_lines_img, lines_mask = _extract_morph_lines(gray)

    # Connect slight corner gaps so each distinct table forms one external contour
    connected = cv2.dilate(lines_mask, np.ones((7, 7), np.uint8), iterations=1)
    contours, _ = cv2.findContours(connected, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

    regions: list[tuple[tuple[int, int, int, int], list[int], list[int]]] = []
    min_w = max(60, int(w * 0.22))
    min_h = 40

    for cnt in contours:
        tx, ty, tw, th = cv2.boundingRect(cnt)
        if tw < min_w or th < min_h:
            continue

        h_crop = h_lines_img[ty : ty + th, tx : tx + tw]
        v_crop = v_lines_img[ty : ty + th, tx : tx + tw]

        h_proj = np.sum(h_crop > 0, axis=1)
        v_proj = np.sum(v_crop > 0, axis=0)

        local_y = _cluster_line_positions(h_proj, max(30, int(tw * 0.40)))
        local_x = _cluster_line_positions(v_proj, max(25, int(th * 0.35)))

        if len(local_x) >= 3 and len(local_y) >= 3:
            x_lines = [tx + x for x in local_x]
            y_lines = [ty + y for y in local_y]
            regions.append(((tx, ty, tx + tw, ty + th), x_lines, y_lines))

    regions.sort(key=lambda item: item[0][1])
    return regions, lines_mask


def _detect_grid_lines(gray: np.ndarray) -> tuple[list[int], list[int], np.ndarray]:
    """Detect horizontal and vertical table grid line coordinates and return their combined mask."""
    h, w = gray.shape[:2]
    h_lines_img, v_lines_img, lines_mask = _extract_morph_lines(gray)
    h_proj = np.sum(h_lines_img > 0, axis=1)
    v_proj = np.sum(v_lines_img > 0, axis=0)
    y_lines = _cluster_line_positions(h_proj, max(40, int(w * 0.22)))
    x_lines = _cluster_line_positions(v_proj, max(40, int(h * 0.14)))
    return x_lines, y_lines, lines_mask


def _ocr_single_cell_crop(
    ocr_input: np.ndarray,
    x0: int,
    y0: int,
    x1: int,
    y1: int,
    tmp_dir: Path,
    tesseract_exe: Path,
    tessdata_dir: Path | None,
) -> tuple[str, float | None]:
    """High-accuracy single-cell OCR fallback (--psm 7 on 2x upscaled padded crop)."""
    pad_in = 2
    cx0 = max(0, x0 + pad_in)
    cy0 = max(0, y0 + pad_in)
    cx1 = min(ocr_input.shape[1], x1 - pad_in)
    cy1 = min(ocr_input.shape[0], y1 - pad_in)
    if cx1 - cx0 < 6 or cy1 - cy0 < 6:
        return "", None

    crop = ocr_input[cy0:cy1, cx0:cx1]
    # Skip mostly blank white cells to stay fast
    if float(np.mean(crop)) > 251.5:
        return "", None

    # Upscale 2x with white border for crisp single-line recognition
    up = cv2.resize(crop, (crop.shape[1] * 2, crop.shape[0] * 2), interpolation=cv2.INTER_CUBIC)
    bordered = cv2.copyMakeBorder(up, 12, 12, 12, 12, cv2.BORDER_CONSTANT, value=255)
    cell_path = tmp_dir / "cell_crop.png"
    cv2.imwrite(str(cell_path), bordered)
    try:
        words = _run_tesseract_tsv(cell_path, tesseract_exe, tessdata_dir, lang="eng", psm=7)
    except Exception:
        return "", None
    if not words:
        return "", None
    val = " ".join(w["text"] for w in sorted(words, key=lambda item: item["x0"])).strip()
    conf = round(sum(w["conf"] for w in words) / len(words), 1)
    return val, conf


def _words_to_grid_table(
    words: list[dict[str, Any]],
    x_lines: list[int],
    y_lines: list[int],
    ocr_input: np.ndarray | None = None,
    tmp_dir: Path | None = None,
    tesseract_exe: Path | None = None,
    tessdata_dir: Path | None = None,
) -> list[list[TableCell]]:
    """Map OCR words into detected grid cells, with per-cell fallback for missed/low-conf cells."""
    n_rows = len(y_lines) - 1
    n_cols = len(x_lines) - 1
    buckets: list[list[list[dict[str, Any]]]] = [
        [[] for _ in range(n_cols)] for _ in range(n_rows)
    ]

    for w in words:
        cx, cy = w["cx"], w["cy"]
        r_idx = -1
        for r in range(n_rows):
            if y_lines[r] - 3 <= cy <= y_lines[r + 1] + 3:
                r_idx = r
                break
        c_idx = -1
        for c in range(n_cols):
            if x_lines[c] - 3 <= cx <= x_lines[c + 1] + 3:
                c_idx = c
                break
        if r_idx >= 0 and c_idx >= 0:
            buckets[r_idx][c_idx].append(w)

    table_rows: list[list[TableCell]] = []
    fallback_budget = 60  # Cap per-cell fallbacks so large tables remain responsive

    for r in range(n_rows):
        row_cells: list[TableCell] = []
        row_has_content = False
        for c in range(n_cols):
            cell_words = sorted(buckets[r][c], key=lambda item: (item["y0"] // 12, item["x0"]))
            if cell_words:
                row_has_content = True
                val = " ".join(item["text"] for item in cell_words).strip()
                avg_conf = round(sum(item["conf"] for item in cell_words) / len(cell_words), 1)
                if (
                    avg_conf < 65.0
                    and fallback_budget > 0
                    and ocr_input is not None
                    and tmp_dir is not None
                    and tesseract_exe is not None
                ):
                    fb_val, fb_conf = _ocr_single_cell_crop(
                        ocr_input,
                        x_lines[c],
                        y_lines[r],
                        x_lines[c + 1],
                        y_lines[r + 1],
                        tmp_dir,
                        tesseract_exe,
                        tessdata_dir,
                    )
                    fallback_budget -= 1
                    if fb_val and (fb_conf or 0.0) > avg_conf:
                        val, avg_conf = fb_val, fb_conf or avg_conf
                row_cells.append(TableCell(value=val, confidence=avg_conf))
            else:
                # Check if cell has ink that full-page OCR missed
                val = ""
                conf: float | None = None
                if (
                    fallback_budget > 0
                    and ocr_input is not None
                    and tmp_dir is not None
                    and tesseract_exe is not None
                ):
                    fb_val, fb_conf = _ocr_single_cell_crop(
                        ocr_input,
                        x_lines[c],
                        y_lines[r],
                        x_lines[c + 1],
                        y_lines[r + 1],
                        tmp_dir,
                        tesseract_exe,
                        tessdata_dir,
                    )
                    if fb_val:
                        fallback_budget -= 1
                        val, conf = fb_val, fb_conf
                        row_has_content = True
                row_cells.append(TableCell(value=val, confidence=conf))
        if row_has_content:
            table_rows.append(row_cells)
    return table_rows


def _words_to_clustered_table(words: list[dict[str, Any]]) -> list[list[TableCell]]:
    """Cluster OCR words into rows and columns when no grid borders are present."""
    if not words:
        return []

    heights = [w["y1"] - w["y0"] for w in words if w["y1"] > w["y0"]]
    median_h = float(np.median(heights)) if heights else 18.0
    row_tol = max(8.0, median_h * 0.65)

    sorted_words = sorted(words, key=lambda w: (w["cy"], w["x0"]))
    rows_raw: list[list[dict[str, Any]]] = []
    row_centers: list[float] = []

    for w in sorted_words:
        placed = False
        for idx, rc in enumerate(row_centers):
            if abs(w["cy"] - rc) <= row_tol:
                rows_raw[idx].append(w)
                row_centers[idx] = sum(item["cy"] for item in rows_raw[idx]) / len(rows_raw[idx])
                placed = True
                break
        if not placed:
            rows_raw.append([w])
            row_centers.append(w["cy"])

    all_x0 = sorted(w["x0"] for w in words)
    col_tol = max(24.0, median_h * 1.4)
    col_clusters: list[list[int]] = [[all_x0[0]]]
    for x in all_x0[1:]:
        if x - col_clusters[-1][-1] <= col_tol:
            col_clusters[-1].append(x)
        else:
            col_clusters.append([x])
    col_anchors = [float(np.min(c)) for c in col_clusters]
    n_cols = max(1, len(col_anchors))

    table_rows: list[list[TableCell]] = []
    for row_words in rows_raw:
        row_words.sort(key=lambda w: w["x0"])
        col_buckets: list[list[dict[str, Any]]] = [[] for _ in range(n_cols)]
        for w in row_words:
            best_c = 0
            best_dist = float("inf")
            for c_idx, anchor in enumerate(col_anchors):
                dist = abs(w["x0"] - anchor)
                if dist < best_dist:
                    best_dist = dist
                    best_c = c_idx
            col_buckets[best_c].append(w)

        cells: list[TableCell] = []
        for bucket in col_buckets:
            if bucket:
                val = " ".join(item["text"] for item in bucket).strip()
                avg_conf = sum(item["conf"] for item in bucket) / len(bucket)
                cells.append(TableCell(value=val, confidence=round(avg_conf, 1)))
            else:
                cells.append(TableCell(value="", confidence=None))
        table_rows.append(cells)

    return table_rows


@dataclass
class ScannedTableRegion:
    bbox: tuple[int, int, int, int]
    headers: list[str]
    rows: list[list[TableCell]]
    col_widths_px: list[int]


@dataclass
class ScannedPageContent:
    image_width: int
    image_height: int
    rotation_applied: int
    tables: list[ScannedTableRegion]
    text_words: list[dict[str, Any]]


def _build_extracted_table(
    grid_rows: list[list[TableCell]],
    source_file: str,
    page_number: int,
    table_index: int,
    applied_rot: int,
    options: ExtractionOptions,
) -> ExtractedTable:
    max_cols = max(len(r) for r in grid_rows)
    for row in grid_rows:
        while len(row) < max_cols:
            row.append(TableCell(value="", confidence=None))

    if 0 <= options.header_row_index < len(grid_rows):
        hdr_cells = grid_rows[options.header_row_index]
        headers = [
            cell.value if cell.value else f"Column_{i + 1}" for i, cell in enumerate(hdr_cells)
        ]
        data_rows = grid_rows[options.header_row_index + 1 :]
    else:
        headers = [f"Column_{i + 1}" for i in range(max_cols)]
        data_rows = grid_rows

    table = ExtractedTable(
        source_file=Path(source_file).name,
        page_number=page_number,
        table_index=table_index,
        headers=headers,
        rows=data_rows,
        extraction_method="ocr",
        page_rotation_applied=applied_rot,
    )
    table.recalculate_confidence(options.low_confidence_threshold)
    return table


def extract_scanned_page_content(
    page: fitz.Page,
    ocr_dpi: int = 260,
    auto_rotate: bool = True,
    auto_deskew: bool = True,
) -> ScannedPageContent:
    """Extract all bordered tables and non-table OCR words from a scanned PDF page."""
    tesseract_exe, tessdata_dir = find_tesseract_executable()
    if tesseract_exe is None:
        raise OCREngineError(
            "Offline Tesseract OCR executable was not found. "
            "Please reinstall PDF Smart Utility or install Tesseract OCR locally."
        )

    dpi = max(240, min(300, int(ocr_dpi)))
    pix = page.get_pixmap(dpi=dpi, colorspace=fitz.csRGB, alpha=False)
    img_rgb = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    bgr = cv2.cvtColor(np.array(img_rgb), cv2.COLOR_RGB2BGR)

    applied_rot = 0
    with safe_temp_dir("pdfsmart_ocr_") as tmp_dir:
        if auto_rotate:
            best_rot = detect_best_scan_rotation(bgr, tmp_dir, tesseract_exe, tessdata_dir)
            if best_rot:
                bgr = rotate_image_90(bgr, best_rot)
                applied_rot = best_rot

        if auto_deskew:
            bgr, _ = deskew_image(bgr)

        enhanced = enhance_for_ocr(bgr)
        img_h, img_w = enhanced.shape[:2]
        regions, lines_mask = detect_table_regions(enhanced)

        ocr_input = enhanced.copy()
        if regions:
            dilated_mask = cv2.dilate(lines_mask, np.ones((3, 3), np.uint8), iterations=1)
            ocr_input[dilated_mask > 0] = 255

        proc_path = tmp_dir / "page_proc.png"
        cv2.imwrite(str(proc_path), ocr_input)

        # Use psm 3 for text-only pages (better paragraph/layout), psm 6 when tables exist
        primary_psm = 6 if regions else 3
        words = _run_tesseract_tsv(proc_path, tesseract_exe, tessdata_dir, lang="eng", psm=primary_psm)
        if not words or len(words) < 5:
            alt_psm = 3 if primary_psm == 6 else 6
            alt_words = _run_tesseract_tsv(proc_path, tesseract_exe, tessdata_dir, lang="eng", psm=alt_psm)
            if len(alt_words) > len(words):
                words = alt_words
        if not words or len(words) < 5:
            words_11 = _run_tesseract_tsv(proc_path, tesseract_exe, tessdata_dir, lang="eng", psm=11)
            if len(words_11) > len(words):
                words = words_11

        tables: list[ScannedTableRegion] = []
        table_bboxes: list[tuple[int, int, int, int]] = []

        for bbox, x_lines, y_lines in regions:
            tx0, ty0, tx1, ty1 = bbox
            region_words = [
                w
                for w in words
                if (tx0 - 6) <= w["cx"] <= (tx1 + 6) and (ty0 - 6) <= w["cy"] <= (ty1 + 6)
            ]
            grid_rows = _words_to_grid_table(
                region_words,
                x_lines,
                y_lines,
                ocr_input=ocr_input,
                tmp_dir=tmp_dir,
                tesseract_exe=tesseract_exe,
                tessdata_dir=tessdata_dir,
            )
            if not grid_rows:
                continue
            max_cols = max(len(r) for r in grid_rows)
            for r in grid_rows:
                while len(r) < max_cols:
                    r.append(TableCell(value="", confidence=None))
            headers = [c.value for c in grid_rows[0]]
            data_rows = grid_rows[1:]
            col_widths_px = [x_lines[i + 1] - x_lines[i] for i in range(len(x_lines) - 1)]
            tables.append(
                ScannedTableRegion(
                    bbox=bbox,
                    headers=headers,
                    rows=data_rows,
                    col_widths_px=col_widths_px,
                )
            )
            table_bboxes.append(bbox)

        outside_words = [
            w
            for w in words
            if not any(
                (bx0 - 6) <= w["cx"] <= (bx1 + 6) and (by0 - 6) <= w["cy"] <= (by1 + 6)
                for bx0, by0, bx1, by1 in table_bboxes
            )
        ]

    return ScannedPageContent(
        image_width=img_w,
        image_height=img_h,
        rotation_applied=applied_rot,
        tables=tables,
        text_words=outside_words,
    )


def extract_table_via_ocr(
    page: fitz.Page,
    source_file: str,
    page_number: int,
    options: ExtractionOptions,
) -> list[ExtractedTable]:
    """Render a PDF page, auto-rotate (4-way), deskew, erase borders, and extract tables via local Tesseract."""
    tesseract_exe, tessdata_dir = find_tesseract_executable()
    if tesseract_exe is None:
        raise OCREngineError(
            "Offline Tesseract OCR executable was not found. "
            "Please reinstall PDF Smart Utility or install Tesseract OCR locally."
        )

    # Render at high DPI (at least 260 DPI) for dense small-font scanned tables
    dpi = max(260, min(300, int(options.ocr_dpi)))
    clip = None
    if options.manual_bbox is not None:
        rect = page.rect
        x0, y0, x1, y1 = options.manual_bbox
        clip = fitz.Rect(
            rect.x0 + x0 * rect.width,
            rect.y0 + y0 * rect.height,
            rect.x0 + x1 * rect.width,
            rect.y0 + y1 * rect.height,
        )

    pix = page.get_pixmap(dpi=dpi, clip=clip, colorspace=fitz.csRGB, alpha=False)
    img_rgb = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    bgr = cv2.cvtColor(np.array(img_rgb), cv2.COLOR_RGB2BGR)

    applied_rot = 0
    with safe_temp_dir("pdfsmart_ocr_") as tmp_dir:
        if options.auto_rotate:
            best_rot = detect_best_scan_rotation(bgr, tmp_dir, tesseract_exe, tessdata_dir)
            if best_rot:
                bgr = rotate_image_90(bgr, best_rot)
                applied_rot = best_rot

        if options.auto_deskew:
            bgr, _ = deskew_image(bgr)

        enhanced = enhance_for_ocr(bgr)
        regions, lines_mask = detect_table_regions(enhanced)

        # Erase detected table grid lines before OCR so borders never interfere with Tesseract
        ocr_input = enhanced.copy()
        if regions:
            dilated_mask = cv2.dilate(lines_mask, np.ones((3, 3), np.uint8), iterations=1)
            ocr_input[dilated_mask > 0] = 255

        proc_path = tmp_dir / "page_proc.png"
        cv2.imwrite(str(proc_path), ocr_input)

        words = _run_tesseract_tsv(proc_path, tesseract_exe, tessdata_dir, lang="eng", psm=6)
        if not words or len(words) < 5:
            words_11 = _run_tesseract_tsv(proc_path, tesseract_exe, tessdata_dir, lang="eng", psm=11)
            if len(words_11) > len(words):
                words = words_11
        if not words:
            words = _run_tesseract_tsv(proc_path, tesseract_exe, tessdata_dir, lang="eng", psm=3)
        if not words:
            return []

        extracted_tables: list[ExtractedTable] = []
        for idx, (bbox, x_lines, y_lines) in enumerate(regions, start=1):
            tx0, ty0, tx1, ty1 = bbox
            region_words = [
                w
                for w in words
                if (tx0 - 6) <= w["cx"] <= (tx1 + 6) and (ty0 - 6) <= w["cy"] <= (ty1 + 6)
            ]
            grid_rows = _words_to_grid_table(
                region_words,
                x_lines,
                y_lines,
                ocr_input=ocr_input,
                tmp_dir=tmp_dir,
                tesseract_exe=tesseract_exe,
                tessdata_dir=tessdata_dir,
            )
            if grid_rows:
                extracted_tables.append(
                    _build_extracted_table(
                        grid_rows, source_file, page_number, idx, applied_rot, options
                    )
                )

        if extracted_tables:
            return extracted_tables

        # Fallback: borderless table clustering
        clustered = _words_to_clustered_table(words)
        grid_rows = []
        if clustered:
            if options.mode == "manual":
                grid_rows = clustered
            else:
                from pdf_smart_utility.core.pdf_extractor import is_likely_tabular_matrix

                raw_matrix = [[c.value for c in row] for row in clustered]
                if is_likely_tabular_matrix(raw_matrix, has_grid_lines=False):
                    grid_rows = clustered

        if not grid_rows:
            return []

        return [
            _build_extracted_table(
                grid_rows, source_file, page_number, 1, applied_rot, options
            )
        ]
