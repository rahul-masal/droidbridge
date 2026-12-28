"""Thin, safe wrapper around the adb binary."""

from __future__ import annotations

import ipaddress
import re
import shlex
import subprocess
import time
from dataclasses import dataclass

from .util import log

ADB_PORT = 5555
AUTH_WAIT = 15  # seconds; long enough to tap "Allow" on the device

# Interfaces a computer can reach the device on, best first. Anything else, such as
# mobile data (rmnet*, ccmni*) or a VPN on the phone (tun*), is not a local address.
LAN_INTERFACES = ("wlan", "swlan", "softap", "ap", "wifi", "eth", "br")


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
        """The device's Wi-Fi, hotspot or Ethernet address, or None. Prefers one on
        this computer's own network: a phone can be on Wi-Fi and run a hotspot."""
        from .scan import primary_ipv4  # scan imports this module
        try:
            out = self.shell(serial, "ip -o -f inet addr show", timeout=15)
        except subprocess.TimeoutExpired:
            return None
        found = []
        for name, addr in re.findall(r"^\d+:\s+(\S+)\s+inet (\d+\.\d+\.\d+\.\d+/\d+)", out, re.M):
            kind = re.match(r"[a-z]*", name).group()
            if kind in LAN_INTERFACES:
                found.append((LAN_INTERFACES.index(kind), ipaddress.ip_interface(addr)))
        if not found:
            return None
        mine = primary_ipv4()
        near = [f for f in found if mine and ipaddress.ip_address(mine) in f[1].network]
        return str(min(near or found)[1].ip)

    # -- connectivity ------------------------------------------------------- #
    def tcpip(self, serial: str, port: int = ADB_PORT) -> bool:
        r = self.run("-s", serial, "tcpip", str(port), timeout=20)
        return r.returncode == 0

    def state(self, serial: str) -> str:
        """"device" when usable, "" when not connected, else "unauthorized", "offline"..."""
        return next((d.state for d in self.devices() if d.serial == serial), "")

    def wait_online(self, serial: str, timeout: float = AUTH_WAIT) -> str:
        """Wait while a connected device is still authorizing; return its final state."""
        state = self.state(serial)
        if state in ("", "device"):
            return state
        log(f"{serial}: waiting for the device to allow this computer "
            "(tap Allow on its screen if it asks)")
        deadline = time.monotonic() + timeout
        while state != "device" and time.monotonic() < deadline:
            time.sleep(0.3)
            state = self.state(serial)
        return state

    def connect(self, host: str, port: int = ADB_PORT, timeout: int = 15) -> str:
        target = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"  # bracket IPv6
        try:
            r = self.run("connect", target, timeout=timeout)
        except subprocess.TimeoutExpired:
            return f"timed out connecting to {target}"
        out = (r.stdout + r.stderr).strip()
        # adb reports "failed to authenticate" at once, but a device that already
        # trusts this computer usually accepts it a few seconds later.
        # A repeated connect says "already connected" even while it is still waiting.
        if "failed to authenticate" in out or "already connected" in out:
            state = self.wait_online(target)
            if state == "device":
                return f"connected to {target}"
            return (f"{target} has not allowed this computer (state: {state or 'disconnected'}); "
                    "accept the debugging prompt on the device, then connect again")
        return out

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
