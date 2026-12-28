"""APK install / uninstall / package listing."""

from __future__ import annotations

import os
import shlex
import shutil
import tempfile
import zipfile

from .core import Adb

BUNDLE_EXTS = (".xapk", ".apks", ".apkm", ".zip")


def list_packages(adb: Adb, serial: str, include_system: bool = False):
    flag = "" if include_system else "-3"
    r = adb.run("-s", serial, "shell", f"pm list packages {flag}".strip(), timeout=30)
    pkgs = []
    for line in r.stdout.splitlines():
        line = line.strip()
        if line.startswith("package:"):
            pkgs.append(line[len("package:"):])
    # Phones with several users can list packages and still report an error.
    if r.returncode != 0 and not pkgs:
        raise RuntimeError(r.stderr.strip() or "could not list packages")
    pkgs.sort()
    return pkgs


def install_apk(adb: Adb, serial: str, apk_path: str, reinstall: bool = True):
    args = ["-s", serial, "install"]
    if reinstall:
        args.append("-r")
    args.append(apk_path)
    r = adb.run(*args, timeout=300)
    out = (r.stdout + r.stderr).strip()
    ok = r.returncode == 0 and "Success" in out
    return ok, out


def install_multiple(adb: Adb, serial: str, apk_paths, reinstall: bool = True):
    """Install a base APK plus its split APKs atomically (`adb install-multiple`)."""
    args = ["-s", serial, "install-multiple"]
    if reinstall:
        args.append("-r")
    args += list(apk_paths)
    r = adb.run(*args, timeout=900)
    out = (r.stdout + r.stderr).strip()
    return (r.returncode == 0 and "Success" in out), out


def _extract_bundle(archive_path: str):
    """Extract .xapk/.apks/.apkm/.zip and return (tmpdir, [apk_paths])."""
    tmp = tempfile.mkdtemp(prefix="droidbridge-bundle-")
    collected = []  # (archive_member, extracted_path)
    with zipfile.ZipFile(archive_path) as z:
        for m in z.namelist():
            if m.endswith("/") or not m.lower().endswith(".apk"):
                continue
            base = os.path.basename(m)
            dest = os.path.join(tmp, base)
            i = 1
            while os.path.exists(dest):  # avoid collisions across sub-dirs
                dest = os.path.join(tmp, f"{i}_{base}")
                i += 1
            with z.open(m) as src, open(dest, "wb") as d:
                shutil.copyfileobj(src, d)
            collected.append((m.replace("\\", "/").lower(), dest))
    # bundletool .apks keep pre-Lollipop single-file builds under standalones/ —
    # skip those; we want the base + config splits.
    non_standalone = [d for (m, d) in collected if "standalones/" not in m]
    return tmp, (non_standalone or [d for (_, d) in collected])


def expand_inputs(paths):
    """Expand any bundle archives into their split APKs.
    Returns (apk_paths, tmpdirs_to_clean)."""
    apks, tmps = [], []
    for p in paths:
        low = p.lower()
        if low.endswith(BUNDLE_EXTS) and not low.endswith(".apk"):
            tmp, extracted = _extract_bundle(p)
            tmps.append(tmp)
            apks += extracted
        else:
            apks.append(p)
    return apks, tmps


def install_smart(adb: Adb, serial: str, paths, reinstall: bool = True):
    """Install from any of: a single APK, a bundle (.xapk/.apks/.apkm), or
    several loose split APKs. Picks install vs install-multiple automatically."""
    apks, tmps = expand_inputs(list(paths))
    try:
        if not apks:
            return False, "no .apk files found to install"
        if len(apks) == 1:
            ok, out = install_apk(adb, serial, apks[0], reinstall)
            if not ok and "MISSING_SPLIT" in out:
                out += ("\n\nThis APK is one split of an App Bundle. Install all the "
                        "split parts together, or give the full .xapk/.apks/.apkm bundle.")
            return ok, out
        return install_multiple(adb, serial, apks, reinstall)
    finally:
        for t in tmps:
            shutil.rmtree(t, ignore_errors=True)


def uninstall(adb: Adb, serial: str, package: str, keep_data: bool = False):
    args = ["-s", serial, "uninstall"]
    if keep_data:
        args.append("-k")
    args.append(package)
    r = adb.run(*args, timeout=120)
    out = (r.stdout + r.stderr).strip()
    ok = r.returncode == 0 and "Success" in out
    return ok, out


def app_label(adb: Adb, serial: str, package: str):
    """Best-effort human label for a package (falls back to the package name)."""
    q = shlex.quote(package)
    out = adb.shell(serial, f"cmd package list packages -f {q}", timeout=15)
    return out.strip() or package
