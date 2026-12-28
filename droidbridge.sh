#!/usr/bin/env bash
# droidbridge launcher (Linux / macOS / Git-Bash)
# Prefers a built binary in dist/, else runs the Python package.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [[ -x "$HERE/dist/droidbridge" ]]; then
  exec "$HERE/dist/droidbridge" "$@"
fi

PY="${PYTHON:-}"
if [[ -z "$PY" ]]; then
  if command -v python3 >/dev/null 2>&1; then PY=python3
  elif command -v python  >/dev/null 2>&1; then PY=python
  else echo "droidbridge: python 3 not found; install Python 3.8+" >&2; exit 1
  fi
fi
export PYTHONPATH="$HERE${PYTHONPATH:+:$PYTHONPATH}"
exec "$PY" -m droidbridge "$@"
