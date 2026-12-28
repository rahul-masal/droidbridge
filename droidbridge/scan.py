"""Local-subnet discovery of hosts exposing adb on tcp/5555."""

from __future__ import annotations

import concurrent.futures
import ipaddress
import socket

from .core import ADB_PORT
from .util import log


def primary_ipv4():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))  # no packets sent for a UDP connect
        return s.getsockname()[0]
    except Exception:  # noqa: BLE001
        return None
    finally:
        s.close()


def default_subnet():
    ip = primary_ipv4()
    if not ip:
        return None
    return ipaddress.ip_network(f"{ip}/24", strict=False)


def parse_subnet(text: str):
    """Parse a user-supplied subnet; ValueError if it is invalid or unscannable."""
    net = ipaddress.ip_network(text.strip(), strict=False)
    if net.version == 6 and net.num_addresses > 65536:
        raise ValueError(f"{net} is too large to scan; use /112 or smaller")
    return net


def port_open(host: str, port: int, timeout: float = 0.4) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except Exception:  # noqa: BLE001
        return False


def scan_subnet(net, port: int = ADB_PORT, quiet: bool = False):
    hosts = [str(h) for h in net.hosts()]
    if not quiet:
        log(f"scanning {net} for tcp/{port} ({len(hosts)} hosts)...")
    found = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=128) as ex:
        futures = {ex.submit(port_open, h, port): h for h in hosts}
        for fut in concurrent.futures.as_completed(futures):
            if fut.result():
                found.append(futures[fut])
    found.sort(key=lambda x: ipaddress.ip_address(x))
    return found
