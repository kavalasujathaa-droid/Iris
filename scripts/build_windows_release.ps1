<#
.SYNOPSIS
  Build IRIS Windows standalone release artifacts:
    - release/IRIS/IRIS.exe
    - release/IRIS-Windows-x64.zip
    - release/SHA256SUMS.txt
  Uses PyInstaller (--onedir --windowed) for fast startup and low RAM overhead.
  Note: Locally built artifacts are unsigned (no commercial Authenticode cert).
#>
param(
    [string]$PythonExe = ".venv\Scripts\python.exe",
    [switch]$SkipClean
)

$ErrorActionPreference = "Stop"
$RepoRoot = Resolve-Path (Join-Path $PSScriptRoot "..")
Set-Location $RepoRoot

$ReleaseDir = Join-Path $RepoRoot "release"
$BuildDir = Join-Path $RepoRoot "build\pyinstaller"

if (-not $SkipClean) {
    Remove-Item -Recurse -Force $ReleaseDir, $BuildDir -ErrorAction SilentlyContinue
}
New-Item -ItemType Directory -Force -Path $ReleaseDir, $BuildDir | Out-Null

Write-Host "Building IRIS.exe with PyInstaller..." -ForegroundColor Cyan

$IconPath = Join-Path $RepoRoot "assets\iris\iris.ico"
$UiSrc = Join-Path $RepoRoot "src\iris\ui"
$AssetsSrc = Join-Path $RepoRoot "assets\iris"

$ModelSrc = Join-Path $RepoRoot "assets\iris\models\vosk-model-small-en-in-0.4"
if (-not (Test-Path $ModelSrc)) {
    Write-Host "Downloading offline Vosk EN-IN wake-word model..." -ForegroundColor Yellow
    & $PythonExe "$RepoRoot\scripts\download_vosk_model.py" en-in
}

& $PythonExe -m PyInstaller `
    --noconfirm `
    --clean `
    --onedir `
    --windowed `
    --name "IRIS" `
    --icon "$IconPath" `
    --distpath "$ReleaseDir" `
    --workpath "$BuildDir" `
    --specpath "$BuildDir" `
    --paths "$RepoRoot\src" `
    --collect-all "vosk" `
    --add-data "$UiSrc;iris/ui" `
    --add-data "$AssetsSrc;assets/iris" `
    --hidden-import "uvicorn.logging" `
    --hidden-import "uvicorn.loops.auto" `
    --hidden-import "uvicorn.protocols.http.auto" `
    --hidden-import "uvicorn.protocols.websockets.auto" `
    --hidden-import "uvicorn.lifespan.on" `
    --hidden-import "edge_tts" `
    --hidden-import "sounddevice" `
    --hidden-import "vosk" `
    --hidden-import "webview" `
    --hidden-import "win32gui" `
    --hidden-import "win32con" `
    --hidden-import "win32api" `
    --hidden-import "iris.server" `
    --hidden-import "iris.app" `
    --hidden-import "iris.gemini" `
    --hidden-import "iris.voice" `
    --hidden-import "iris.stt" `
    --hidden-import "iris.automation" `
    --hidden-import "iris.tray" `
    --hidden-import "freefall.redact" `
    "$RepoRoot\scripts\iris_launcher.py"

if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller build failed with exit code $LASTEXITCODE"
}

$ExePath = Join-Path $ReleaseDir "IRIS\IRIS.exe"
if (-not (Test-Path $ExePath)) {
    throw "Expected executable missing: $ExePath"
}

# Copy LICENSE and docs alongside portable bundle
Copy-Item "$RepoRoot\LICENSE" "$ReleaseDir\IRIS\LICENSE.txt" -Force
Copy-Item "$RepoRoot\THIRD_PARTY_NOTICES.md" "$ReleaseDir\IRIS\THIRD_PARTY_NOTICES.md" -Force
Copy-Item "$RepoRoot\README.md" "$ReleaseDir\IRIS\README.md" -Force

# Also generate portable launcher convenience batch
@"
@echo off
start "" "%~dp0IRIS.exe"
"@ | Set-Content -Path "$ReleaseDir\IRIS\Launch-IRIS.cmd" -Encoding ASCII

# Package portable ZIP
$ZipPath = Join-Path $ReleaseDir "IRIS-Windows-x64.zip"
if (Test-Path $ZipPath) { Remove-Item $ZipPath -Force }
Compress-Archive -Path "$ReleaseDir\IRIS\*" -DestinationPath $ZipPath -CompressionLevel Optimal

# Generate SHA-256 checksums
$SumsPath = Join-Path $ReleaseDir "SHA256SUMS.txt"
$Entries = @($ExePath, $ZipPath) | ForEach-Object {
    $hash = (Get-FileHash -Path $_ -Algorithm SHA256).Hash.ToLower()
    $name = Split-Path $_ -Leaf
    "$hash  $name"
}
$Entries | Set-Content -Path $SumsPath -Encoding ASCII

Write-Host "`nRelease build complete:" -ForegroundColor Green
Write-Host "  Executable: $ExePath"
Write-Host "  ZIP Bundle: $ZipPath"
Write-Host "  Checksums:  $SumsPath"
Write-Host "  Note: Unsigned build (no commercial Authenticode certificate)." -ForegroundColor Yellow
