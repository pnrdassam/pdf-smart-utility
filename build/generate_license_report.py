"""Generate DEPENDENCIES_AND_LICENSES.md from installed environment metadata."""

from __future__ import annotations

import importlib.metadata as meta
from pathlib import Path


def _extract_license(dist: meta.Distribution) -> str:
    lic = dist.metadata.get("License-Expression") or dist.metadata.get("License")
    if lic and lic.strip() and lic.strip().upper() != "UNKNOWN":
        first = lic.strip().splitlines()[0].strip()
        if len(first) <= 80:
            return first
    classifiers = dist.metadata.get_all("Classifier") or []
    lic_cls = [c.split(" :: ")[-1] for c in classifiers if c.startswith("License ::")]
    if lic_cls:
        return ", ".join(lic_cls)
    return "See package metadata"


def main() -> None:
    pkgs = sorted(meta.distributions(), key=lambda d: (d.metadata["Name"] or "").lower())
    lines = [
        "# Dependencies & License Report",
        "",
        "Generated from the build environment for **PDF Smart Utility – Offline Desktop Edition v1.0.0**.",
        "",
        "## Bundled Native Third-Party Binaries",
        "",
        "| Component | Version | License | Purpose |",
        "|---|---|---|---|",
        "| Tesseract OCR (UB-Mannheim Win64) | 5.4.0 | Apache-2.0 | Local offline OCR engine (`tesseract.exe`, DLLs, `eng.traineddata`, `osd.traineddata`) |",
        "",
        "## Python Dependencies",
        "",
        "| Package | Version | License |",
        "|---|---|---|",
    ]
    for d in pkgs:
        name = d.metadata["Name"]
        lines.append(f"| {name} | {d.version} | {_extract_license(d)} |")

    lines.extend(
        [
            "",
            "## License Compliance Notes",
            "",
            "- **PyMuPDF (AGPL-3.0 / Commercial):** Used for local PDF reading, rendering, and optimization. "
            "If distributing outside AGPL-3.0 terms, obtain a commercial Artifex license.",
            "- **PySide6 (LGPL-3.0):** Qt 6 GUI bindings.",
            "- **Tesseract OCR (Apache-2.0):** Bundled for 100% offline OCR.",
            "- **pikepdf (MPL-2.0), pdfplumber (MIT), openpyxl (MIT), Pillow (MIT-CMU), OpenCV (Apache-2.0).**",
            "",
        ]
    )

    out = Path(__file__).resolve().parents[1] / "DEPENDENCIES_AND_LICENSES.md"
    out.write_text("\n".join(lines), encoding="utf-8")
    print(f"Wrote {out} ({len(pkgs)} Python packages)")


if __name__ == "__main__":
    main()
