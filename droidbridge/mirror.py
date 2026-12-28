"""Launch scrcpy screen mirroring."""

from __future__ import annotations

import subprocess

from .util import is_windows, log


def launch_scrcpy(scrcpy_path: str, serial: str, env: dict, extra_args=None):
    log(f"launching scrcpy for {serial}")
    cmd = [scrcpy_path, "-s", serial, "--window-title", f"scrcpy {serial}"]
    if extra_args:
        cmd += list(extra_args)
    creationflags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0) if is_windows() else 0
    return subprocess.Popen(cmd, env=env, creationflags=creationflags)
