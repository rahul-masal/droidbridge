"""Launch scrcpy screen mirroring."""

from __future__ import annotations

import subprocess

from .util import is_windows, log


def start_error(proc, seconds: float = 4):
    """Watch a new scrcpy briefly: an error message if it failed to start, else None."""
    try:
        code = proc.wait(timeout=seconds)
    except subprocess.TimeoutExpired:
        return None  # still running, so mirroring
    return f"scrcpy stopped right away (exit code {code})" if code else None


def launch_scrcpy(scrcpy_path: str, serial: str, env: dict, extra_args=None):
    log(f"launching scrcpy for {serial}")
    cmd = [scrcpy_path, "-s", serial, "--window-title", f"scrcpy {serial}"]
    if extra_args:
        cmd += list(extra_args)
    creationflags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0) if is_windows() else 0
    return subprocess.Popen(cmd, env=env, creationflags=creationflags)
