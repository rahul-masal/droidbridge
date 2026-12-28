"""Thin, safe wrapper around the adb binary."""

from __future__ import annotations

import re
import shlex
import subprocess
from dataclasses import dataclass

ADB_PORT = 5555


@dataclass
class Device:
    serial: str
    state: str  # "device", "unauthorized", "offline", ...

    @property
    def is_wireless(self) -> bool:
        return ":" in self.serial

    @property
    def online(self) -> bool:
        return self.state == "device"


class Adb:
    def __init__(self, adb_path: str):
        self.adb = adb_path

    # -- low level ---------------------------------------------------------- #
    def run(self, *args: str, timeout: int = 30, binary: bool = False) -> subprocess.CompletedProcess:
        # adb and Android speak UTF-8; the locale codec (cp1252 on Windows before
        # Python 3.15) fails on many file names.
        text = {} if binary else {"encoding": "utf-8", "errors": "replace"}
        return subprocess.run([self.adb, *args], capture_output=True, timeout=timeout, **text)

    def start_server(self) -> None:
        try:
            self.run("start-server", timeout=20)
        except Exception:  # noqa: BLE001
            pass

    # -- device shell (argument-safe) --------------------------------------- #
    def shell(self, serial: str, remote_cmd: str, timeout: int = 30) -> str:
        """Run a command on the device shell. `remote_cmd` is sent verbatim, so
        callers must quote untrusted parts with shlex.quote()."""
        return self.run("-s", serial, "shell", remote_cmd, timeout=timeout).stdout

    def exec_out(self, serial: str, remote_cmd: str, timeout: int = 120) -> bytes:
        return self.run("-s", serial, "exec-out", remote_cmd, timeout=timeout, binary=True).stdout

    # -- inventory ---------------------------------------------------------- #
    def devices(self):
        out = self.run("devices").stdout
        result = []
        for line in out.splitlines()[1:]:
            line = line.strip()
            if not line:
                continue
            parts = line.split()
            if len(parts) >= 2:
                result.append(Device(parts[0], parts[1]))
        return result

    def model(self, serial: str) -> str:
        return (self.shell(serial, "getprop ro.product.model", timeout=10).strip() or "unknown")

    def android_version(self, serial: str) -> str:
        return self.shell(serial, "getprop ro.build.version.release", timeout=10).strip()

    def device_ip(self, serial: str):
        for cmd in ("ip -o -f inet addr show wlan0", "ip -o -f inet addr show"):
            try:
                out = self.shell(serial, cmd, timeout=15)
            except subprocess.TimeoutExpired:
                continue
            for m in re.finditer(r"inet (\d+\.\d+\.\d+\.\d+)", out):
                ip = m.group(1)
                if not ip.startswith("127."):
                    return ip
        return None

    # -- connectivity ------------------------------------------------------- #
    def tcpip(self, serial: str, port: int = ADB_PORT) -> bool:
        r = self.run("-s", serial, "tcpip", str(port), timeout=20)
        return r.returncode == 0

    def connect(self, host: str, port: int = ADB_PORT, timeout: int = 15) -> str:
        target = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"  # bracket IPv6
        try:
            r = self.run("connect", target, timeout=timeout)
        except subprocess.TimeoutExpired:
            return f"timed out connecting to {target}"
        return (r.stdout + r.stderr).strip()

    def disconnect(self, target: str = "") -> str:
        args = ("disconnect",) if not target else ("disconnect", target)
        r = self.run(*args, timeout=10)
        return (r.stdout + r.stderr).strip()

    # -- files -------------------------------------------------------------- #
    def list_dir(self, serial: str, path: str):
        """Return (entries, error). Each entry: {name, is_dir}. Uses `ls -1ap`
        which reliably appends '/' to directories and handles odd names."""
        q = shlex.quote(path if path else "/")
        r = self.run("-s", serial, "shell", f"ls -1ap {q}", timeout=20)
        if r.returncode != 0:
            return [], (r.stderr.strip() or "cannot list directory")
        entries = []
        for name in r.stdout.splitlines():
            name = name.rstrip("\r")
            if not name or name in ("./", "../"):
                continue
            is_dir = name.endswith("/")
            entries.append({"name": name[:-1] if is_dir else name, "is_dir": is_dir})
        entries.sort(key=lambda e: (not e["is_dir"], e["name"].lower()))
        return entries, None

    def read_error(self, serial: str, path: str):
        """Why `path` can't be read as a file, or None if it can. Needed because
        exec-out reports neither the exit code nor errors separately."""
        q = shlex.quote(path)
        r = self.run("-s", serial, "shell", f"test -f {q} && test -r {q}", timeout=15)
        if r.returncode == 0:
            return None
        return r.stderr.strip() or f"cannot read {path}: missing, not a file, or no permission"

    def file_size(self, serial: str, path: str):
        q = shlex.quote(path)
        out = self.shell(serial, f"stat -c %s {q}", timeout=15).strip()
        try:
            return int(out)
        except ValueError:
            return None

    def find_images(self, serial: str, dirs, exts):
        name_tests = " -o ".join(f"-iname {shlex.quote('*.' + e)}" for e in exts)
        dir_args = " ".join(shlex.quote(d) for d in dirs)
        cmd = f"find {dir_args} -type f \\( {name_tests} \\) 2>/dev/null"
        out = self.shell(serial, cmd, timeout=60)
        return [ln.strip() for ln in out.splitlines() if ln.strip()]
