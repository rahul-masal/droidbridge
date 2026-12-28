"""Remote targets: address parsing, saved remotes, and the public-IP guard."""

from __future__ import annotations

import ipaddress
import json
import os
import re
import socket
import tempfile
from pathlib import Path

from .core import ADB_PORT
from .util import is_windows

# No dots or colons, so a saved name can never shadow an IP address or FQDN.
_NAME_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,62}")
_HOST_RE = re.compile(r"[A-Za-z0-9_]([A-Za-z0-9_.-]{0,252})")


class RemoteError(ValueError):
    """A bad address, name, or remotes file; the message is shown to the user."""


# --------------------------------------------------------------------------- #
# addresses
# --------------------------------------------------------------------------- #
def check_port(port) -> int:
    try:
        n = int(port)
    except (TypeError, ValueError):
        raise RemoteError(f"invalid port: {port!r}") from None
    if not 1 <= n <= 65535:
        raise RemoteError(f"port out of range (1-65535): {n}")
    return n


def _is_ipv6(host: str) -> bool:
    try:
        ipaddress.IPv6Address(host.split("%", 1)[0])
        return True
    except ValueError:
        return False


def format_target(host: str, port: int) -> str:
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def parse_target(text: str, port=None, default_port: int = ADB_PORT):
    """Parse HOST, HOST:PORT, IPv6 or [IPv6]:PORT into (host, port).

    `port` is an explicit override (e.g. --port); it may not contradict a port
    already written in the address."""
    text = text.strip()
    inline = None
    if text.startswith("["):
        host, sep, rest = text[1:].partition("]")
        if not sep or not _is_ipv6(host) or (rest and not rest.startswith(":")):
            raise RemoteError(f"invalid address: {text!r}")
        if rest:
            inline = check_port(rest[1:])
    elif _is_ipv6(text):
        host = text
    else:
        host, sep, rest = text.partition(":")
        if sep:
            inline = check_port(rest)
        if not _HOST_RE.fullmatch(host):
            raise RemoteError(f"invalid address: {text!r}")
    if port is not None:
        port = check_port(port)
        if inline is not None and inline != port:
            raise RemoteError(f"conflicting ports: {text!r} and --port {port}")
        return host, port
    return host, inline if inline is not None else check_port(default_port)


# --------------------------------------------------------------------------- #
# public-IP guard
# --------------------------------------------------------------------------- #
def public_addresses(host: str):
    """Return the public IPs `host` refers to (empty if it is private-only).

    LAN, loopback, link-local and 100.64.0.0/10 (used by Tailscale) addresses
    are not public. A hostname counts as public if any of its addresses is."""
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as e:
        raise RemoteError(f"cannot resolve {host}: {e}") from None
    found = []
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%", 1)[0])
        ip = getattr(ip, "ipv4_mapped", None) or ip
        if ip.is_global and str(ip) not in found:
            found.append(str(ip))
    return found


def public_warning(host: str, port: int):
    """Warning text if connecting to host would cross the internet, else None."""
    ips = public_addresses(host)
    if not ips:
        return None
    where = format_target(host, port)
    if ips != [host]:
        where += f" ({', '.join(ips)})"
    return (f"{where} is a PUBLIC internet address. ADB traffic may be unencrypted, and an "
            "exposed adb port is a common attack target. A VPN is safer: "
            "see 'droidbridge remote-help'.")


# --------------------------------------------------------------------------- #
# saved remotes
# --------------------------------------------------------------------------- #
def remotes_file() -> Path:
    override = os.environ.get("DROIDBRIDGE_CONFIG_DIR")
    if override:
        return Path(override) / "remotes.json"
    if is_windows():
        base = os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming"
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(base) / "droidbridge" / "remotes.json"


def load_remotes() -> dict:
    """Return {name: (host, port)}."""
    path = remotes_file()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return {name: parse_target(target) for name, target in data.items()}
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, AttributeError) as e:
        raise RemoteError(f"cannot read saved remotes in {path}: {e}") from None


def _save_remotes(remotes: dict) -> None:
    path = remotes_file()
    data = {name: format_target(*target) for name, target in sorted(remotes.items())}
    tmp = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        # Write-then-rename, so an interrupted save can't destroy the old file.
        fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
            f.write("\n")
        os.replace(tmp, path)
    except OSError as e:
        if tmp and os.path.exists(tmp):
            os.unlink(tmp)
        raise RemoteError(f"cannot save remotes to {path}: {e}") from None


def add_remote(name: str, target: str, port=None, force: bool = False):
    key = name.strip().lower()
    if not _NAME_RE.fullmatch(key):
        raise RemoteError(f"invalid name {name!r}: use letters, digits, '-' and '_' (max 63)")
    parsed = parse_target(target, port)
    remotes = load_remotes()
    if key in remotes and not force:
        raise RemoteError(f"remote {key!r} already exists ({format_target(*remotes[key])}); "
                          "pass --force to replace it")
    remotes[key] = parsed
    _save_remotes(remotes)
    return parsed


def remove_remote(name: str) -> None:
    key = name.strip().lower()
    remotes = load_remotes()
    if key not in remotes:
        raise RemoteError(f"no saved remote named {name!r}")
    del remotes[key]
    _save_remotes(remotes)


def resolve_target(text: str, port=None, default_port: int = ADB_PORT):
    """Turn a saved name or a literal address into (host, port)."""
    key = text.strip().lower()
    if _NAME_RE.fullmatch(key):
        saved = load_remotes().get(key)
        if saved:
            return saved[0], check_port(port) if port is not None else saved[1]
    return parse_target(text, port, default_port)


# --------------------------------------------------------------------------- #
# help text
# --------------------------------------------------------------------------- #
HELP_INTRO = """\
Reaching a device from another network
======================================
Use a private VPN. Do not forward the adb port on your router: that exposes the
device to the whole internet.

First, with the phone on USB and this computer's key accepted, turn on adb over
TCP. This lasts until the phone reboots:

  droidbridge auto --no-mirror
"""

HELP_TAILSCALE = """\
Tailscale (easiest)
-------------------
  1. Install Tailscale on this computer and on the phone: https://tailscale.com/download
  2. Sign in to the same account on both, and switch the VPN on.
  3. Copy the phone's 100.x.y.z address from the Tailscale app.
  4. Save it and connect:

       droidbridge remote add phone 100.x.y.z
       droidbridge connect phone
"""

HELP_WIREGUARD = """\
WireGuard (self-hosted)
-----------------------
  1. Install WireGuard on this computer and on the phone: https://www.wireguard.com/install/
  2. Create a key pair on each side. Never share or commit the private keys.
  3. Configure this computer:

       [Interface]
       PrivateKey = <computer private key>
       Address = 10.8.0.1/24
       ListenPort = 51820

       [Peer]
       PublicKey = <phone public key>
       AllowedIPs = 10.8.0.2/32

  4. Configure the phone, in the WireGuard app:

       [Interface]
       PrivateKey = <phone private key>
       Address = 10.8.0.2/32

       [Peer]
       PublicKey = <computer public key>
       Endpoint = <your public address>:51820
       AllowedIPs = 10.8.0.1/32
       PersistentKeepalive = 25

  5. Allow UDP 51820 to this computer in its firewall and on your router.
     Forward only that port, never the adb port.
  6. Activate the tunnel on both sides, then save the phone and connect:

       droidbridge remote add phone 10.8.0.2
       droidbridge connect phone
"""


def help_text(topic=None) -> str:
    parts = [HELP_INTRO]
    if topic in (None, "tailscale"):
        parts.append(HELP_TAILSCALE)
    if topic in (None, "wireguard"):
        parts.append(HELP_WIREGUARD)
    return "\n".join(parts)
