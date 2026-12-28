#!/usr/bin/env python3
"""droidbridge launcher / PyInstaller entry point.

This thin shim keeps the historical `python droidbridge_launcher.py ...` invocation working
while all logic lives in the `droidbridge` package. When frozen by PyInstaller the
package is bundled, so this single file is the one-file entry point.
"""

from __future__ import annotations

import os
import sys

# When frozen, the package is inside the bundle; when run from source, make sure
# this directory is importable so `droidbridge` resolves.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from droidbridge.cli import main  # noqa: E402

if __name__ == "__main__":
    main()
