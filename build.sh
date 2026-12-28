#!/usr/bin/env bash
# Build a standalone droidbridge binary (Linux / macOS). Output: dist/droidbridge
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$HERE"

PY="${PYTHON:-python3}"
"$PY" -m pip install --upgrade pyinstaller
"$PY" -m PyInstaller --noconfirm --clean droidbridge.spec

echo
echo "Built: $HERE/dist/droidbridge"
