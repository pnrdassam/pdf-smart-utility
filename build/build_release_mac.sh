#!/usr/bin/env bash
# Reproducible macOS Release Build Script
# Builds:
#   1. dist/PDFSmartUtility.app        (macOS Application Bundle)
#   2. dist/PDFSmartUtility_macOS.dmg  (Drag-and-drop macOS Disk Image)
#   3. dist/version_mac.json           (GitHub Releases manifest with SHA-256)

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

if [[ "$(uname -s)" != "Darwin" ]]; then
  echo "Error: build_release_mac.sh must be run on macOS." >&2
  exit 1
fi

PYTHON="${ROOT}/.venv/bin/python"
if [[ ! -x "$PYTHON" ]]; then
  PYTHON="$(command -v python3)"
fi

APP_VERSION="$("$PYTHON" -c '
import re, pathlib
text = pathlib.Path("src/pdf_smart_utility/__init__.py").read_text(encoding="utf-8")
m = re.search(r"APP_VERSION\s*=\s*\"([^\"]+)\"", text)
assert m, "APP_VERSION not found"
print(m.group(1))
')"
export APP_VERSION

echo "Building PDF Smart Utility v${APP_VERSION} for macOS ($(uname -m))..."

echo "[1/5] Running functional & security test suite..."
PYTHONPATH=src "$PYTHON" -m pytest -v

echo "[2/5] Generating macOS app_icon.icns from app_icon.png..."
PNG_ICON="src/pdf_smart_utility/assets/app_icon.png"
ICNS_ICON="src/pdf_smart_utility/assets/app_icon.icns"
if [[ -f "$PNG_ICON" && ! -f "$ICNS_ICON" ]]; then
  ICONSET_DIR="$(mktemp -d)/app_icon.iconset"
  mkdir -p "$ICONSET_DIR"
  sips -z 16 16     "$PNG_ICON" --out "${ICONSET_DIR}/icon_16x16.png"      >/dev/null
  sips -z 32 32     "$PNG_ICON" --out "${ICONSET_DIR}/icon_16x16@2x.png"   >/dev/null
  sips -z 32 32     "$PNG_ICON" --out "${ICONSET_DIR}/icon_32x32.png"      >/dev/null
  sips -z 64 64     "$PNG_ICON" --out "${ICONSET_DIR}/icon_32x32@2x.png"   >/dev/null
  sips -z 128 128   "$PNG_ICON" --out "${ICONSET_DIR}/icon_128x128.png"    >/dev/null
  sips -z 256 256   "$PNG_ICON" --out "${ICONSET_DIR}/icon_128x128@2x.png" >/dev/null
  sips -z 256 256   "$PNG_ICON" --out "${ICONSET_DIR}/icon_256x256.png"    >/dev/null
  sips -z 512 512   "$PNG_ICON" --out "${ICONSET_DIR}/icon_256x256@2x.png" >/dev/null
  sips -z 512 512   "$PNG_ICON" --out "${ICONSET_DIR}/icon_512x512.png"    >/dev/null
  cp "$PNG_ICON"                       "${ICONSET_DIR}/icon_512x512@2x.png"
  iconutil -c icns "$ICONSET_DIR" -o "$ICNS_ICON"
  rm -rf "$(dirname "$ICONSET_DIR")"
fi

echo "[3/5] Checking local Tesseract OCR for optional bundling..."
MAC_TESS_STAGE="third_party/tesseract_mac"
if command -v tesseract >/dev/null 2>&1; then
  rm -rf "$MAC_TESS_STAGE"
  mkdir -p "$MAC_TESS_STAGE"
  cp "$(command -v tesseract)" "$MAC_TESS_STAGE/tesseract"
  chmod +x "$MAC_TESS_STAGE/tesseract"
  if command -v dylibbundler >/dev/null 2>&1; then
    dylibbundler -od -b \
      -x "$MAC_TESS_STAGE/tesseract" \
      -d "$MAC_TESS_STAGE/libs" \
      -p "@executable_path/libs" >/dev/null
  else
    echo "Note: dylibbundler not installed; bundled app will also fall back to Homebrew tesseract if installed."
  fi
else
  echo "Note: tesseract not found on PATH; skipping tesseract binary bundling."
fi

echo "[4/5] Building PDFSmartUtility.app via PyInstaller..."
"$PYTHON" -m PyInstaller --clean --noconfirm build/pdf_smart_utility_mac.spec

echo "[5/5] Packaging dist/PDFSmartUtility_macOS.dmg..."
DMG_PATH="dist/PDFSmartUtility_macOS.dmg"
DMG_STAGE="$(mktemp -d)"
cp -R "dist/PDFSmartUtility.app" "$DMG_STAGE/"
ln -s /Applications "$DMG_STAGE/Applications"
rm -f "$DMG_PATH"
hdiutil create \
  -volname "PDF Smart Utility" \
  -srcfolder "$DMG_STAGE" \
  -ov \
  -format UDZO \
  "$DMG_PATH" >/dev/null
rm -rf "$DMG_STAGE"

SHA256="$(shasum -a 256 "$DMG_PATH" | awk '{print $1}')"
SIZE_BYTES="$(stat -f%z "$DMG_PATH")"

"$PYTHON" - "$APP_VERSION" "$SHA256" "$SIZE_BYTES" <<'PY'
import json, pathlib, sys
ver, sha, size = sys.argv[1], sys.argv[2], int(sys.argv[3])
manifest = {
    "version": ver,
    "mac_installer_name": "PDFSmartUtility_macOS.dmg",
    "mac_sha256": sha,
    "mac_size_bytes": size,
    "release_notes": f"PDF Smart Utility v{ver} macOS release.",
}
pathlib.Path("dist/version_mac.json").write_text(
    json.dumps(manifest, indent=2), encoding="utf-8"
)
PY

echo ""
echo "Build complete!"
ls -lh "dist/PDFSmartUtility_macOS.dmg" "dist/version_mac.json"
