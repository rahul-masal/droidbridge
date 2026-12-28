# droidbridge launcher (Windows PowerShell)
# Prefers a built exe in dist\, else runs the Python package.
$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$env:PYTHONPATH = "$here;$($env:PYTHONPATH)"

$exe = Join-Path $here "dist\droidbridge.exe"
if (Test-Path $exe) {
    & $exe @args
    exit $LASTEXITCODE
}

$py = $null
foreach ($c in @("python", "py", "python3")) {
    if (Get-Command $c -ErrorAction SilentlyContinue) { $py = $c; break }
}
if (-not $py) { Write-Error "Python 3.8+ not found. Install it from python.org."; exit 1 }

if ($py -eq "py") { & $py -3 -m droidbridge @args } else { & $py -m droidbridge @args }
exit $LASTEXITCODE
