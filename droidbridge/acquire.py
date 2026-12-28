"""Acquire and locate tooling: platform-tools (adb) and scrcpy, plus PATH setup."""

from __future__ import annotations

import hashlib
import http.client
import os
import platform
import re
import shutil
import sys
import tarfile
import urllib.request
import zipfile
from pathlib import Path

from .util import die, log, normalize_arch, warn

SCRCPY_VERSION = "v5.2"
RELEASE_BASE = f"https://github.com/Genymobile/scrcpy/releases/download/{SCRCPY_VERSION}"
SHA_URL = f"{RELEASE_BASE}/SHA256SUMS.txt"

# Exact asset names from the scrcpy v5.2 release.
SCRCPY_ASSETS = {
    ("Windows", "amd64"): "scrcpy-win64-v5.2.zip",
    ("Windows", "arm64"): "scrcpy-winarm64-v5.2.zip",
    ("Windows", "x86"): "scrcpy-win32-v5.2.zip",
    ("Darwin", "arm64"): "scrcpy-macos-aarch64-v5.2.tar.gz",
    ("Darwin", "x86_64"): "scrcpy-macos-x86_64-v5.2.tar.gz",
    ("Linux", "x86_64"): "scrcpy-linux-x86_64-v5.2.tar.gz",
}

# Official Google platform-tools (contains adb): OS-specific, arch-agnostic.
PT_BASE = "https://dl.google.com/android/repository"
PLATFORM_TOOLS = {
    "Windows": "platform-tools-latest-windows.zip",
    "Linux": "platform-tools-latest-linux.zip",
    "Darwin": "platform-tools-latest-darwin.zip",
}

RC_MARK_START = "# >>> droidbridge PATH >>>"
RC_MARK_END = "# <<< droidbridge PATH <<<"


def base_dir() -> Path:
    """Where to keep downloaded tools: next to the exe when frozen, else the repo root."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def vendor_dir() -> Path:
    return base_dir() / "vendor"


# --------------------------------------------------------------------------- #
# download / extract primitives
# --------------------------------------------------------------------------- #
def _download(url: str, dest: Path) -> None:
    log(f"downloading {url}")
    req = urllib.request.Request(url, headers={"User-Agent": "droidbridge"})
    # Only a complete download gets the final name, so an interrupted one is
    # never mistaken for the real archive on the next run.
    part = dest.with_name(dest.name + ".part")
    try:
        with urllib.request.urlopen(req, timeout=120) as r, open(part, "wb") as f:
            shutil.copyfileobj(r, f)
            want = r.headers.get("Content-Length")
            if want and f.tell() != int(want):
                raise OSError(f"connection closed after {f.tell()} of {want} bytes")
        os.replace(part, dest)
    except (OSError, http.client.HTTPException) as e:
        die(f"download failed: {e}")
    finally:
        part.unlink(missing_ok=True)


def _fetch(url: str, archive: Path) -> None:
    """Download `archive` unless a usable copy is already there."""
    if archive.suffix == ".zip" and archive.exists() and not zipfile.is_zipfile(archive):
        warn(f"{archive.name} is incomplete or damaged; downloading it again")
        archive.unlink()
    if not archive.exists():
        _download(url, archive)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _expected_sha(asset: str):
    try:
        req = urllib.request.Request(SHA_URL, headers={"User-Agent": "droidbridge"})
        with urllib.request.urlopen(req, timeout=30) as r:
            text = r.read().decode("utf-8", "replace")
    except Exception as e:  # noqa: BLE001
        warn(f"could not fetch checksums ({e}); skipping verification")
        return None
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1].lstrip("*") == asset:
            return parts[0].lower()
    return None


def _safe_join(base: Path, name: str) -> Path:
    target = (base / name).resolve()
    if not str(target).startswith(str(base.resolve())):
        die(f"unsafe path in archive: {name}")
    return target


def _extract_zip(archive: Path, dest: Path, strip_root: bool) -> None:
    with zipfile.ZipFile(archive) as z:
        members = [m for m in z.namelist() if not m.endswith("/")]
        strip = ""
        if strip_root:
            common = os.path.commonprefix(z.namelist())
            strip = common if common.endswith("/") else ""
        for m in members:
            rel = m[len(strip):] if strip else m
            out = _safe_join(dest, rel)
            out.parent.mkdir(parents=True, exist_ok=True)
            with z.open(m) as src, open(out, "wb") as dst:
                shutil.copyfileobj(src, dst)


def _extract_tar(archive: Path, dest: Path, strip_root: bool) -> None:
    with tarfile.open(archive, "r:gz") as t:
        members = [m for m in t.getmembers() if m.isfile()]
        strip = ""
        if strip_root:
            common = os.path.commonprefix([m.name for m in members])
            strip = common if common.endswith("/") else ""
        for m in members:
            rel = m.name[len(strip):] if strip else m.name
            out = _safe_join(dest, rel)
            out.parent.mkdir(parents=True, exist_ok=True)
            with t.extractfile(m) as src, open(out, "wb") as dst:  # type: ignore[arg-type]
                shutil.copyfileobj(src, dst)


# --------------------------------------------------------------------------- #
# scrcpy
# --------------------------------------------------------------------------- #
def scrcpy_dir() -> Path:
    return vendor_dir() / f"scrcpy-{SCRCPY_VERSION}"


def ensure_scrcpy():
    """Return the dir containing a usable scrcpy binary, or None if we should
    rely on a system install (e.g. Linux arm64 has no prebuilt)."""
    sysname = platform.system()
    arch = normalize_arch()
    sdir = scrcpy_dir()
    exe = "scrcpy.exe" if sysname == "Windows" else "scrcpy"

    if (sdir / exe).exists():
        return sdir
    if shutil.which("scrcpy"):
        log("using system scrcpy from PATH")
        return None

    asset = SCRCPY_ASSETS.get((sysname, arch))
    if not asset:
        warn(f"no prebuilt scrcpy {SCRCPY_VERSION} for {sysname}/{arch}; "
             "install it via your package manager (e.g. apt/brew install scrcpy)")
        return None

    vendor_dir().mkdir(parents=True, exist_ok=True)
    archive = vendor_dir() / asset
    _fetch(f"{RELEASE_BASE}/{asset}", archive)

    want = _expected_sha(asset)
    if want:
        got = _sha256(archive)
        if got != want:
            archive.unlink(missing_ok=True)
            die(f"checksum mismatch for {asset}\n expected {want}\n got      {got}")
        log("scrcpy checksum verified")

    log(f"extracting {asset}")
    sdir.mkdir(parents=True, exist_ok=True)
    if asset.endswith(".zip"):
        _extract_zip(archive, sdir, strip_root=True)
    else:
        _extract_tar(archive, sdir, strip_root=True)

    if sysname != "Windows":
        for p in sdir.rglob("*"):
            if p.is_file() and p.name in ("scrcpy", "adb"):
                p.chmod(0o755)

    if (sdir / exe).exists():
        return sdir
    for p in sdir.rglob(exe):
        return p.parent
    die("scrcpy extracted but binary not found")


# --------------------------------------------------------------------------- #
# platform-tools (adb)
# --------------------------------------------------------------------------- #
def platform_tools_dir() -> Path:
    return vendor_dir() / "platform-tools"


def ensure_platform_tools():
    sysname = platform.system()
    exe = "adb.exe" if sysname == "Windows" else "adb"
    ptdir = platform_tools_dir()
    if (ptdir / exe).exists():
        return ptdir

    asset = PLATFORM_TOOLS.get(sysname)
    if not asset:
        return None

    vendor_dir().mkdir(parents=True, exist_ok=True)
    archive = vendor_dir() / asset
    _fetch(f"{PT_BASE}/{asset}", archive)

    log("extracting platform-tools")
    _extract_zip(archive, vendor_dir(), strip_root=False)  # zip already roots at platform-tools/

    if sysname != "Windows":
        for p in ptdir.rglob("*"):
            if p.is_file() and p.name in ("adb", "fastboot", "etc1tool", "hprof-conv",
                                          "make_f2fs", "mke2fs", "sqlite3", "dmtracedump"):
                p.chmod(0o755)

    return ptdir if (ptdir / exe).exists() else None


# --------------------------------------------------------------------------- #
# resolution
# --------------------------------------------------------------------------- #
def find_adb(scrcpy_home):
    """PATH adb -> scrcpy-bundled adb (Windows) -> auto-downloaded platform-tools."""
    found = shutil.which("adb")
    if found:
        return found
    if scrcpy_home:
        for name in ("adb.exe", "adb"):
            cand = scrcpy_home / name
            if cand.exists():
                return str(cand)
    log("adb not found on PATH or alongside scrcpy; fetching platform-tools...")
    ptdir = ensure_platform_tools()
    if ptdir:
        exe = "adb.exe" if platform.system() == "Windows" else "adb"
        return str(ptdir / exe)
    die("adb not found and no platform-tools build is available for this OS; "
        "install it manually (apt install adb / brew install android-platform-tools)")


def find_scrcpy(scrcpy_home):
    if scrcpy_home:
        for name in ("scrcpy.exe", "scrcpy"):
            cand = scrcpy_home / name
            if cand.exists():
                return str(cand)
    found = shutil.which("scrcpy")
    if found:
        return found
    die("scrcpy binary not found")


def child_env(adb_path: str, scrcpy_home):
    """Env with adb + scrcpy dirs prepended to PATH so scrcpy finds a matching adb."""
    env = dict(os.environ)
    dirs = [str(Path(adb_path).parent)]
    if scrcpy_home:
        dirs.append(str(scrcpy_home))
    env["PATH"] = os.pathsep.join(dirs) + os.pathsep + env.get("PATH", "")
    env["ADB"] = adb_path
    return env


# --------------------------------------------------------------------------- #
# persistent PATH setup
# --------------------------------------------------------------------------- #
def _path_entries(value: str):
    return [p for p in value.split(os.pathsep) if p]


def _persist_windows(dirs):
    import winreg  # noqa: PLC0415
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0,
                        winreg.KEY_READ | winreg.KEY_SET_VALUE) as key:
        try:
            current, regtype = winreg.QueryValueEx(key, "Path")
        except FileNotFoundError:
            current, regtype = "", winreg.REG_EXPAND_SZ
        existing = {p.lower().rstrip("\\") for p in _path_entries(current)}
        to_add = [d for d in dirs if d.lower().rstrip("\\") not in existing]
        if not to_add:
            return False
        new_value = os.pathsep.join(_path_entries(current) + to_add)
        winreg.SetValueEx(key, "Path", 0, regtype or winreg.REG_EXPAND_SZ, new_value)
    try:
        import ctypes  # noqa: PLC0415
        ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x1A, 0, "Environment", 0x0002, 1000, None)
    except Exception:  # noqa: BLE001
        pass
    for d in to_add:
        log(f"added to user PATH (registry): {d}")
    return True


def _persist_unix(dirs):
    shell = os.environ.get("SHELL", "")
    home = Path.home()
    rc = home / (".zshrc" if "zsh" in shell else ".bashrc" if "bash" in shell else ".profile")
    text = rc.read_text() if rc.exists() else ""
    already = set(re.findall(r'PATH="?\$PATH:([^"\n]+)"?', text))
    to_add = [d for d in dirs if d not in already]
    if not to_add:
        return False
    block = [RC_MARK_START] + [f'export PATH="$PATH:{d}"' for d in to_add] + [RC_MARK_END, ""]
    with open(rc, "a", encoding="utf-8") as f:
        if text and not text.endswith("\n"):
            f.write("\n")
        f.write("\n".join(block) + "\n")
    for d in to_add:
        log(f"added to PATH in {rc}: {d}")
    log(f"run 'source {rc}' or open a new terminal for it to take effect")
    return True


def setup_persistent_path(dirs):
    live = {p.lower().rstrip("/\\") for p in _path_entries(os.environ.get("PATH", ""))}
    wanted = [d for d in dict.fromkeys(dirs) if d and d.lower().rstrip("/\\") not in live]
    if not wanted:
        log("PATH already contains the adb/scrcpy folders; nothing to set up")
        return
    try:
        changed = _persist_windows(wanted) if platform.system() == "Windows" else _persist_unix(wanted)
        if not changed:
            log("PATH already set up previously; nothing to change")
    except Exception as e:  # noqa: BLE001
        warn(f"could not persist PATH automatically ({e}); add manually: {os.pathsep.join(wanted)}")
