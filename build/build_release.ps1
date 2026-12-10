# Reproducible Windows Release Build Script
# Builds:
#   1. dist\PDFSmartUtility.exe        (Standalone executable with bundled offline Tesseract OCR)
#   2. dist\PDFSmartUtility_Setup.exe  (Windows Installer via Inno Setup 6)
#   3. dist\version.json               (GitHub Releases auto-update manifest with SHA-256)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

# Read APP_VERSION from src\pdf_smart_utility\__init__.py
$InitText = Get-Content -Path "src\pdf_smart_utility\__init__.py" -Raw
if ($InitText -match 'APP_VERSION\s*=\s*"([^"]+)"') {
    $AppVersion = $Matches[1]
} else {
    throw "Could not read APP_VERSION from src\pdf_smart_utility\__init__.py"
}
Write-Host "Building PDF Smart Utility v$AppVersion..." -ForegroundColor Yellow

Write-Host "[1/4] Running functional & security test suite..." -ForegroundColor Cyan
.\.venv\Scripts\python.exe -m pytest -v
if ($LASTEXITCODE -ne 0) { throw "Test suite failed." }

Write-Host "[2/4] Building standalone PDFSmartUtility.exe..." -ForegroundColor Cyan
.\.venv\Scripts\python.exe -m PyInstaller --clean --noconfirm build\pdf_smart_utility.spec
if ($LASTEXITCODE -ne 0) { throw "PyInstaller build failed. Close any running PDFSmartUtility.exe and retry." }

Write-Host "[3/4] Compiling Windows Installer (PDFSmartUtility_Setup.exe)..." -ForegroundColor Cyan
$IsccCandidates = @(
    "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe",
    "C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
    "C:\Program Files\Inno Setup 6\ISCC.exe"
)
$Iscc = $IsccCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $Iscc) {
    throw "Inno Setup 6 (ISCC.exe) not found. Please install Inno Setup 6."
}
& $Iscc "/DMyAppVersion=$AppVersion" build\installer.iss
if ($LASTEXITCODE -ne 0) { throw "Inno Setup compilation failed." }

Write-Host "[4/4] Generating GitHub Releases manifest (dist\version.json)..." -ForegroundColor Cyan
$SetupPath = Join-Path $Root "dist\PDFSmartUtility_Setup.exe"
$Hash = (Get-FileHash -Path $SetupPath -Algorithm SHA256).Hash.ToLower()
$SizeBytes = (Get-Item -Path $SetupPath).Length

$Manifest = [ordered]@{
    version        = $AppVersion
    installer_name = "PDFSmartUtility_Setup.exe"
    sha256         = $Hash
    size_bytes     = $SizeBytes
    release_notes  = "PDF Smart Utility v$AppVersion release."
}
$ManifestJson = $Manifest | ConvertTo-Json -Depth 3
$ManifestPath = Join-Path $Root "dist\version.json"
[System.IO.File]::WriteAllText($ManifestPath, $ManifestJson, [System.Text.UTF8Encoding]::new($false))

Write-Host "`nBuild complete! Upload dist\PDFSmartUtility_Setup.exe and dist\version.json to your GitHub Release." -ForegroundColor Green
Get-ChildItem dist\* -File | Format-Table Name, @{Name="Size (MB)";Expression={[math]::Round($_.Length/1MB, 2)}}, LastWriteTime
