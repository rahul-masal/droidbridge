# Build a standalone droidbridge.exe (Windows). Output: dist\droidbridge.exe
$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $here

python -m pip install --upgrade pyinstaller
python -m PyInstaller --noconfirm --clean "droidbridge.spec"

Write-Host ""
Write-Host "Built: $here\dist\droidbridge.exe" -ForegroundColor Green
