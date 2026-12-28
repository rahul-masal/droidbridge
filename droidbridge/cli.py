"""Command-line interface for droidbridge."""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from . import acquire, apps as apps_mod, remotes
from .core import ADB_PORT, Adb
from .mirror import launch_scrcpy, start_error
from .scan import default_subnet, parse_subnet, scan_subnet
from .util import die, log, warn

try:  # package execution vs. frozen
    from . import __version__
except Exception:  # noqa: BLE001
    __version__ = "1.0.0"


class Tooling:
    def __init__(self, adb: Adb, scrcpy_home, scrcpy_path, env):
        self.adb = adb
        self.scrcpy_home = scrcpy_home
        self.scrcpy_path = scrcpy_path
        self.env = env


def bootstrap(need_scrcpy: bool, path_setup: bool = False) -> Tooling:
    scrcpy_home = acquire.ensure_scrcpy() if need_scrcpy else None
    adb_path = acquire.find_adb(scrcpy_home)
    scrcpy_path = acquire.find_scrcpy(scrcpy_home) if need_scrcpy else None
    env = acquire.child_env(adb_path, scrcpy_home)
    adb = Adb(adb_path)
    adb.start_server()
    log(f"using adb: {adb_path}")
    if path_setup:
        dirs = [str(Path(adb_path).parent)]
        if scrcpy_home:
            dirs.append(str(scrcpy_home))
        acquire.setup_persistent_path(dirs)
    return Tooling(adb, scrcpy_home, scrcpy_path, env)


def pick_serial(adb: Adb, requested: str = "", prefer_wireless: bool = False) -> str:
    if requested:
        state = adb.wait_online(requested)
        if state != "device":
            die(f"{requested} is {state or 'not connected'}; run 'droidbridge devices' to check")
        return requested
    devs = adb.devices()
    if devs and not any(d.online for d in devs):
        adb.wait_online(devs[0].serial)
        devs = adb.devices()
    online = [d for d in devs if d.online]
    if not online:
        die("no authorized devices connected")
    if prefer_wireless:
        wl = [d for d in online if d.is_wireless]
        if wl:
            return wl[0].serial
    if len(online) == 1:
        return online[0].serial
    listing = "\n".join(f"  {d.serial}  ({d.state})" for d in online)
    die(f"multiple devices connected; pass --serial. Online:\n{listing}")


def scan_target(subnet):
    """The network to scan: --subnet if given, else the local /24 (None if unknown)."""
    try:
        return parse_subnet(subnet) if subnet else default_subnet()
    except ValueError as e:
        die(f"invalid --subnet: {e}")


def confirm_scanned(host: str, port: int, assume_yes: bool = False) -> bool:
    """Ask before connecting to a host that a scan turned up."""
    if assume_yes:
        return True
    try:
        ans = input(f"Connect to {host}:{port}? (own/authorized only) [y/N] ").strip().lower()
    except EOFError:
        print()
        warn(f"skipping {host}: no answer available; pass --yes to connect without asking")
        return False
    return ans in ("y", "yes")


def confirm_public(host: str, port: int, allow: bool = False) -> bool:
    """Public-IP guard: True if it is OK to connect. Asks before a public address."""
    if allow:
        return True
    warning = remotes.public_warning(host, port)
    if not warning:
        return True
    warn(warning)
    try:
        ans = input("Connect anyway? [y/N] ").strip().lower()
    except EOFError:
        print()
        warn("no answer available; pass --allow-public to connect without asking")
        return False
    return ans in ("y", "yes")


def print_devices(adb: Adb) -> None:
    devs = adb.devices()
    if not devs:
        print("  (no devices)")
        return
    for d in devs:
        extra = f"  {adb.model(d.serial)}" if d.online else ""
        link = "Wi-Fi" if d.is_wireless else "USB"
        print(f"  {d.serial:26} {d.state:14} {link}{extra}")


# --------------------------------------------------------------------------- #
# commands
# --------------------------------------------------------------------------- #
def cmd_setup(args):
    bootstrap(need_scrcpy=True, path_setup=not args.no_path_setup)
    log("setup complete.")


def cmd_devices(args):
    t = bootstrap(need_scrcpy=False)
    print_devices(t.adb)


def cmd_connect(args):
    host, port = remotes.resolve_target(args.host, args.port)
    if not confirm_public(host, port, args.allow_public):
        die("not connected")
    t = bootstrap(need_scrcpy=False)
    log(t.adb.connect(host, port))


def cmd_disconnect(args):
    serial = args.serial or ""
    saved = remotes.load_remotes().get(serial.lower()) if serial else None
    if saved:
        serial = remotes.format_target(*saved)
    t = bootstrap(need_scrcpy=False)
    log(t.adb.disconnect(serial))


def cmd_remote_add(args):
    host, port = remotes.add_remote(args.name, args.target, args.port, args.force)
    log(f"saved {args.name.lower()} -> {remotes.format_target(host, port)}")


def cmd_remote_list(args):
    saved = remotes.load_remotes()
    if not saved:
        print("  (no saved remotes)")
    for name, target in sorted(saved.items()):
        print(f"  {name:20} {remotes.format_target(*target)}")


def cmd_remote_remove(args):
    remotes.remove_remote(args.name)
    log(f"removed {args.name.lower()}")


def cmd_remote_help(args):
    print(remotes.help_text(args.topic))


def cmd_scan(args):
    net = scan_target(args.subnet)
    if not net:
        die("could not determine local subnet; pass --subnet")
    t = bootstrap(need_scrcpy=False)
    hosts = scan_subnet(net, args.port)
    log(f"hosts with tcp/{args.port} open: {hosts or '(none)'}")
    if args.connect:
        for h in hosts:
            if not (confirm_scanned(h, args.port, args.yes)
                    and confirm_public(h, args.port, args.allow_public)):
                continue
            log(t.adb.connect(h, args.port))


def cmd_mirror(args):
    t = bootstrap(need_scrcpy=True)
    serial = pick_serial(t.adb, args.serial, prefer_wireless=True)
    err = start_error(launch_scrcpy(t.scrcpy_path, serial, t.env))
    if err:
        die(f"{serial}: {err}; run 'scrcpy -s {serial}' to see why")
    log(f"scrcpy launched for {serial}")


def cmd_apps(args):
    t = bootstrap(need_scrcpy=False)
    serial = pick_serial(t.adb, args.serial)
    try:
        packages = apps_mod.list_packages(t.adb, serial, args.system)
    except RuntimeError as e:
        die(str(e))
    for p in packages:
        print(f"  {p}")


def cmd_install(args):
    # All or nothing: installing the splits that do exist gives a broken app.
    missing = [a for a in args.apk if not Path(a).is_file()]
    if missing:
        die("nothing installed; not found: " + ", ".join(missing))
    t = bootstrap(need_scrcpy=False)
    serial = pick_serial(t.adb, args.serial)
    # Multiple files are treated as split APKs of one app; a single .xapk/.apks/
    # .apkm bundle is expanded automatically. Use `install-multiple` under the hood.
    ok, out = apps_mod.install_smart(t.adb, serial, args.apk)
    if not ok:
        die(out or "install failed")
    log(out)


def cmd_uninstall(args):
    t = bootstrap(need_scrcpy=False)
    serial = pick_serial(t.adb, args.serial)
    failed = False
    for pkg in args.package:
        ok, out = apps_mod.uninstall(t.adb, serial, pkg)
        (log if ok else warn)(f"{pkg}: {out}")
        failed = failed or not ok
    if failed:
        sys.exit(1)


def cmd_web(args):
    from . import webui
    t = bootstrap(need_scrcpy=True, path_setup=False)
    webui.serve(t.adb, t.scrcpy_path, t.env, host=args.host, port=args.port,
                adb_port=args.adb_port, open_browser=not args.no_browser)


def cmd_auto(args):
    """USB -> enable wireless -> (optional scan) -> mirror. The original flow."""
    net = scan_target(args.subnet) if args.scan else None
    t = bootstrap(need_scrcpy=not args.no_mirror, path_setup=not args.no_path_setup)
    adb = t.adb

    for d in adb.devices():
        if d.is_wireless:
            continue
        if d.state == "unauthorized":
            warn(f"{d.serial}: UNAUTHORIZED — accept the 'Allow USB debugging' prompt, then re-run.")
            continue
        if not d.online:
            continue
        log(f"USB device {d.serial} ({adb.model(d.serial)}) authorized")
        ip = adb.device_ip(d.serial)
        if not ip:
            warn(f"{d.serial}: no Wi-Fi or hotspot IP found; leaving on USB")
            continue
        # Checked before tcpip: that is the step that opens the port.
        if not confirm_public(ip, args.port, args.allow_public):
            warn(f"{d.serial}: leaving on USB")
            continue
        log(f"{d.serial}: enabling adb tcpip {args.port}")
        if not adb.tcpip(d.serial, args.port):
            warn(f"{d.serial}: 'adb tcpip' failed")
            continue
        time.sleep(2)
        log(f"{d.serial}: {adb.connect(ip, args.port)}")
        adb.wait_online(d.serial)  # switching makes USB authorize again too

    if args.scan:
        if net:
            allow = {x.strip() for x in args.allow.split(",")} if args.allow else None
            for host in scan_subnet(net, args.port):
                if allow is not None and host not in allow:
                    continue
                if not (confirm_scanned(host, args.port, args.yes)
                        and confirm_public(host, args.port, args.allow_public)):
                    continue
                log(f"{host}: {adb.connect(host, args.port)}")

    log("current devices:")
    online = [d for d in adb.devices() if d.online]
    for d in adb.devices():
        print(f"  {d.serial:26} {d.state}")

    if args.no_mirror:
        return
    serials = [d.serial for d in online]
    wireless = [s for s in serials if ":" in s]
    if wireless:
        dropped = [s for s in serials if ":" not in s]
        if dropped:
            log(f"preferring wireless; not mirroring USB serial(s): {', '.join(dropped)}")
        serials = wireless
    if not serials:
        warn("no authorized devices to mirror")
        return
    procs = [launch_scrcpy(t.scrcpy_path, s, t.env) for s in serials]
    failed = 0
    for s, proc in zip(serials, procs):
        err = start_error(proc)
        if err:
            failed += 1
            warn(f"{s}: {err}; run 'scrcpy -s {s}' to see why")
    log(f"launched {len(procs) - failed} scrcpy window(s)")
    if failed:
        sys.exit(1)


# --------------------------------------------------------------------------- #
# parser
# --------------------------------------------------------------------------- #
def build_parser():
    p = argparse.ArgumentParser(
        prog="droidbridge",
        description="Cross-platform ADB + scrcpy toolkit for your own Android test devices.")
    p.add_argument("--version", action="version", version=f"droidbridge {__version__}")
    sub = p.add_subparsers(dest="cmd")

    sp = sub.add_parser("setup", help="install adb + scrcpy and add them to PATH")
    sp.add_argument("--no-path-setup", action="store_true")
    sp.set_defaults(func=cmd_setup)

    sp = sub.add_parser("devices", help="list adb devices")
    sp.set_defaults(func=cmd_devices)

    sp = sub.add_parser("connect", help="adb connect to a saved remote or host[:port]")
    sp.add_argument("host", help="saved remote name, HOST, HOST:PORT or [IPv6]:PORT")
    sp.add_argument("--port", type=int, help=f"port (default: the saved one, or {ADB_PORT})")
    _add_allow_public(sp)
    sp.set_defaults(func=cmd_connect)

    sp = sub.add_parser("disconnect", help="adb disconnect [serial or saved remote] (all if omitted)")
    sp.add_argument("serial", nargs="?")
    sp.set_defaults(func=cmd_disconnect)

    sp = sub.add_parser("remote", help="manage saved remotes (add / list / remove)")
    rsub = sp.add_subparsers(dest="remote_cmd", metavar="{add,list,remove}")
    rsub.required = True
    rp = rsub.add_parser("add", help="save an address under a name")
    rp.add_argument("name")
    rp.add_argument("target", help="HOST, HOST:PORT or [IPv6]:PORT")
    rp.add_argument("--port", type=int, help=f"port (default: {ADB_PORT})")
    rp.add_argument("--force", action="store_true", help="replace an existing remote")
    rp.set_defaults(func=cmd_remote_add)
    rp = rsub.add_parser("list", help="show saved remotes")
    rp.set_defaults(func=cmd_remote_list)
    rp = rsub.add_parser("remove", help="delete a saved remote")
    rp.add_argument("name")
    rp.set_defaults(func=cmd_remote_remove)

    sp = sub.add_parser("remote-help", help="how to reach a device safely over a VPN")
    sp.add_argument("topic", nargs="?", choices=["tailscale", "wireguard"])
    sp.set_defaults(func=cmd_remote_help)

    sp = sub.add_parser("scan", help="scan the local subnet for hosts on tcp/5555")
    sp.add_argument("--subnet")
    sp.add_argument("--port", type=int, default=ADB_PORT)
    sp.add_argument("--connect", action="store_true", help="offer to adb connect to each host found")
    sp.add_argument("--yes", action="store_true", help="connect without asking (own devices only)")
    _add_allow_public(sp)
    sp.set_defaults(func=cmd_scan)

    sp = sub.add_parser("mirror", help="launch scrcpy for a device")
    sp.add_argument("--serial")
    sp.set_defaults(func=cmd_mirror)

    sp = sub.add_parser("apps", help="list installed packages")
    sp.add_argument("--serial")
    sp.add_argument("--system", action="store_true", help="include system apps")
    sp.set_defaults(func=cmd_apps)

    sp = sub.add_parser("install", help="install an APK, a bundle (.xapk/.apks/.apkm), or several split APKs")
    sp.add_argument("apk", nargs="+", help="one .apk, one bundle file, or all split .apk parts together")
    sp.add_argument("--serial")
    sp.set_defaults(func=cmd_install)

    sp = sub.add_parser("uninstall", help="uninstall one or more packages")
    sp.add_argument("package", nargs="+")
    sp.add_argument("--serial")
    sp.set_defaults(func=cmd_uninstall)

    sp = sub.add_parser("web", help="launch the local web control panel")
    sp.add_argument("--host", default="127.0.0.1")
    sp.add_argument("--port", type=int, default=8765)
    sp.add_argument("--adb-port", type=int, default=ADB_PORT)
    sp.add_argument("--no-browser", action="store_true")
    sp.set_defaults(func=cmd_web)

    sp = sub.add_parser("auto", help="USB -> wireless -> mirror (default)")
    _add_auto_args(sp)
    sp.set_defaults(func=cmd_auto)

    return p


def _add_allow_public(sp):
    sp.add_argument("--allow-public", action="store_true",
                    help="connect to public internet addresses without asking")


def _add_auto_args(sp):
    _add_allow_public(sp)
    sp.add_argument("--scan", action="store_true")
    sp.add_argument("--subnet")
    sp.add_argument("--allow")
    sp.add_argument("--yes", action="store_true")
    sp.add_argument("--no-mirror", action="store_true")
    sp.add_argument("--no-path-setup", action="store_true")
    sp.add_argument("--port", type=int, default=ADB_PORT)


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):  # device text may not fit the locale codec
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    # default to 'auto' when no subcommand is given
    known = {"setup", "devices", "connect", "disconnect", "scan", "mirror",
             "apps", "install", "uninstall", "web", "auto", "remote", "remote-help", "-h", "--help", "--version"}
    if not argv or argv[0] not in known:
        argv = ["auto"] + argv
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return
    try:
        args.func(args)
    except remotes.RemoteError as e:
        die(str(e))
    except KeyboardInterrupt:
        print()
        sys.exit(130)


if __name__ == "__main__":
    main()
