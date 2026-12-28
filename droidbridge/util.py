"""Shared helpers: logging and platform detection."""

from __future__ import annotations

import platform
import sys


def log(msg: str) -> None:
    print(f"[droidbridge] {msg}", flush=True)


def warn(msg: str) -> None:
    print(f"[droidbridge][warn] {msg}", file=sys.stderr, flush=True)


def die(msg: str, code: int = 1):
    print(f"[droidbridge][error] {msg}", file=sys.stderr, flush=True)
    sys.exit(code)


def normalize_arch() -> str:
    m = platform.machine().lower()
    if m in ("amd64", "x86_64", "x64"):
        return "amd64" if platform.system() == "Windows" else "x86_64"
    if m in ("arm64", "aarch64"):
        return "arm64"
    if m in ("i386", "i686", "x86"):
        return "x86"
    return m


def is_windows() -> bool:
    return platform.system() == "Windows"
