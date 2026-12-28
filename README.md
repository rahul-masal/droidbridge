# DroidBridge

**DroidBridge** is a cross-platform (Windows / Linux / macOS) toolkit for driving
**Android devices you own or are authorized to test** over **ADB + scrcpy**. It
gives you a command-line tool, a local web control panel, and a one-file
executable build — with adb and scrcpy downloaded and verified automatically, so
there is nothing to install by hand.

```text
droidbridge devices            list connected devices
droidbridge                    USB -> enable Wi-Fi debugging -> mirror (default)
droidbridge web                open the browser control panel
droidbridge install app.apk    install an APK
droidbridge mirror             scrcpy screen mirroring
```

> On Windows, type `.\droidbridge.cmd` (or `.\droidbridge.ps1`) instead of
> `droidbridge`. On Linux/macOS, type `./droidbridge.sh` — or use
> `python -m droidbridge` on any OS. See **[Install & run](#install--run)**.

---

## Table of contents

- [What it does](#what-it-does)
- [Authorization — read this first](#authorization--read-this-first)
- [Requirements](#requirements)
- [Install & run](#install--run)
- [Quickstart](#quickstart)
- [Command reference](#command-reference)
- [The web control panel](#the-web-control-panel)
- [Using it across networks](#using-it-across-networks)
- [PATH setup](#path-setup)
- [Building a standalone executable](#building-a-standalone-executable)
- [How the automatic flow works](#how-the-automatic-flow-works)
- [Troubleshooting](#troubleshooting)
- [Project layout](#project-layout)
- [License](#license)

---

## What it does

- **Zero manual setup.** Downloads **scrcpy v5.2** (checksum-verified) and,
  if no adb is available, Google's official **platform-tools** (over HTTPS;
  incomplete downloads are rejected), then adds them to your `PATH`.
- **USB → wireless.** Enables `adb tcpip 5555`, reads the device's Wi-Fi IP, and
  connects — so you can unplug the cable and keep working.
- **Network discovery.** Scans your local subnet for hosts exposing adb on
  `:5555`, and (with your confirmation) connects to them.
- **scrcpy mirroring.** Launches a screen-mirroring window per device.
- **APK management.** Installs and uninstalls apps, including **split App
  Bundles**: drop a `.xapk` / `.apks` / `.apkm`, or several split `.apk` parts,
  and DroidBridge runs `install-multiple` for you (this is what fixes
  `INSTALL_FAILED_MISSING_SPLIT`).
- **Web control panel.** Browse the device filesystem, download files, view a
  **photo gallery** (DCIM / Pictures / Download / Movies), manage apps, connect,
  scan, and mirror — all from your browser. It binds to `127.0.0.1` only.

---

## Authorization — read this first

ADB only controls a device that has **accepted this machine's RSA key** — the
*"Allow USB debugging?"* prompt the device shows on first USB connection. That
on-device prompt is the consent gate. **DroidBridge does not bypass it**, and a
host on `:5555` that has never trusted your machine will refuse to connect.

- Use this **only** on devices you own or have explicit permission to test.
- The network scan **asks before each connection** for exactly this reason.
- ADB-over-TCP traffic is **unencrypted**. Treat the key prompt as your real
  security boundary, and see [Using it across networks](#using-it-across-networks)
  before exposing a device beyond your LAN.

---

## Requirements

- **Python 3.8 or newer** (only needed to run from source — the standalone
  executable bundles it).
- An internet connection on first run, so adb and scrcpy can be downloaded.
- A USB cable for the initial pairing (the device must show, and you must accept,
  the "Allow USB debugging?" prompt once).
- **Developer options → USB debugging** enabled on the Android device.

No separate adb or scrcpy install is required — DroidBridge fetches both.

---

## Install & run

Clone or download this repository, then run from inside the folder.

### Windows (cmd or PowerShell)

```powershell
.\droidbridge.cmd setup        # download adb + scrcpy, fix PATH
.\droidbridge.cmd web          # open the control panel
```

> **PowerShell note:** running `.\droidbridge.ps1` may fail with *"running
> scripts is disabled on this system"*. That is Windows' default execution
> policy, not a bug. Either use `.\droidbridge.cmd` (not affected) or
> `python -m droidbridge`, or enable scripts once for your user:
>
> ```powershell
> Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
> ```

### Linux / macOS / Git-Bash

```bash
chmod +x ./droidbridge.sh      # first time only
./droidbridge.sh setup         # download adb + scrcpy, fix PATH
./droidbridge.sh web
```

### Any OS, directly

```bash
python -m droidbridge <command>
```

The `.cmd` / `.ps1` / `.sh` launchers each prefer a built binary in `dist/` when
one exists, and otherwise fall back to running the Python package. They work from
any directory.

---

## Quickstart

1. **One-time setup** — download the tools and add them to your PATH:

   ```bash
   droidbridge setup
   ```

2. **Plug the phone in over USB** and **accept the "Allow USB debugging?"
   prompt** on its screen.

3. **Go wireless and mirror in one step** — just run the tool with no command:

   ```bash
   droidbridge
   ```

   This enables Wi-Fi debugging, connects over the network, and opens a scrcpy
   window. You can now unplug the cable.

4. **Or open the browser panel** for a point-and-click UI:

   ```bash
   droidbridge web
   ```

---

## Command reference

Run `droidbridge <command> -h` for the flags of any single command.

| Command | What it does |
|---|---|
| `setup` | Download adb + scrcpy and add them to `PATH`. |
| *(no command)* / `auto` | USB → enable Wi-Fi debugging → mirror. The default. |
| `devices` | List adb devices with model / state / link type (USB or Wi-Fi). |
| `connect TARGET [--port] [--allow-public]` | Connect to a saved remote, `HOST`, `HOST:PORT` or `[IPv6]:PORT` (default port `5555`). |
| `disconnect [SERIAL]` | Disconnect one device or saved remote, or all if omitted. |
| `remote add NAME TARGET [--port] [--force]` | Save an address under a name. |
| `remote list` / `remote remove NAME` | Show or delete saved remotes. |
| `remote-help [tailscale\|wireguard]` | Print VPN setup steps. |
| `scan [--subnet] [--port] [--connect] [--yes] [--allow-public]` | Scan the local subnet for open `:5555`. `--connect` asks before each host; `--yes` skips that. |
| `mirror [--serial]` | Launch scrcpy (prefers the wireless device). |
| `apps [--serial] [--system]` | List installed packages. |
| `install APK... [--serial]` | Install an APK, a bundle, or split APKs together. Installs nothing if a file is missing; exits 1 on failure. |
| `uninstall PKG... [--serial]` | Uninstall one or more packages. Exits 1 if any fails. |
| `web [--host] [--port] [--adb-port] [--no-browser]` | Launch the web control panel. |

> When exactly **one** device is connected, `--serial` is optional everywhere.
> With more than one, pass `--serial <id>` (as shown by `droidbridge devices`).

### Examples

```bash
# Set up once, then list what's connected
droidbridge setup
droidbridge devices

# Default flow: USB -> wireless -> mirror
droidbridge

# Default flow, but also scan the subnet and ask before each connect,
# and don't open a scrcpy window
droidbridge auto --scan --no-mirror

# Connect to a device that's already in wireless-debugging mode
droidbridge connect 192.168.1.50
droidbridge connect 192.168.1.50:5556

# Mirror a specific device
droidbridge mirror --serial 192.168.1.50:5555

# Discover devices on another subnet and connect to each (with prompts)
droidbridge scan --subnet 10.0.0.0/24 --connect

# Install a single APK
droidbridge install app.apk

# Install a split App Bundle (fixes INSTALL_FAILED_MISSING_SPLIT)
droidbridge install app.xapk
droidbridge install base.apk split_config.en.apk split_config.arm64_v8a.apk

# Remove apps
droidbridge uninstall com.example.one com.example.two

# List only third-party apps (omit --system)
droidbridge apps

# Disconnect everything
droidbridge disconnect
```

### Flags for the default / `auto` flow

| Flag | Effect |
|---|---|
| `--scan` | After going wireless, also scan the subnet for `:5555` hosts. |
| `--subnet CIDR` | Scan this network instead of the auto-detected one. |
| `--allow ip,ip` | Only connect to these IPs from the scan results. |
| `--yes` | Don't prompt before connecting to scanned hosts (own devices only). |
| `--allow-public` | Don't ask before using a public internet address (`--yes` does not cover this). |
| `--no-mirror` | Set up connectivity but don't launch scrcpy. |
| `--no-path-setup` | Don't modify your `PATH`. |
| `--port N` | Use a wireless debugging port other than `5555`. |

---

## The web control panel

```bash
droidbridge web                 # opens http://127.0.0.1:8765 in your browser
```

Useful flags:

| Flag | Default | Meaning |
|---|---|---|
| `--port N` | `8765` | Port for the web server. |
| `--host ADDR` | `127.0.0.1` | Bind address. Leave this as localhost. |
| `--adb-port N` | `5555` | Default port used by the panel's connect actions. |
| `--no-browser` | off | Start the server but don't open a browser tab. |

**Tabs:**

- **Devices** — connect to a saved remote or `host:port`, scan the network, enable Wi-Fi debugging on a
  selected USB device, disconnect, and launch mirroring.
- **Files** — navigate the device filesystem, download files, and preview images.
- **Gallery** — photo thumbnails pulled on demand from DCIM / Pictures / Download
  / Movies.
- **Apps** — drag-and-drop APK install, a filter box, and uninstall.

The panel rejects requests that other websites try to send it through your
browser. It has no login, though, so anyone who can reach its port can use it.

The server binds to **localhost only** and talks to your local adb. It is a
control surface for your own machine, so don't put it behind a public address
or reverse-proxy it to the internet.

---

## Using it across networks

DroidBridge's `connect` command accepts **any** host and port, so the same tool
works whether the device is on your LAN or reachable through some tunnel you've
set up:

```bash
# Same network (LAN)
droidbridge connect 192.168.1.50

# Any reachable address/port (e.g. a VPN address, or a forwarded port)
droidbridge connect 100.100.20.30            # a private VPN address
droidbridge connect myphone.example.net:47021

# Save an address once, then use its name
droidbridge remote add phone 100.100.20.30
droidbridge connect phone
droidbridge disconnect phone
```

Saved remotes live in `%APPDATA%\droidbridge\remotes.json` on Windows and
`~/.config/droidbridge/remotes.json` elsewhere (`XDG_CONFIG_HOME` is respected;
`DROIDBRIDGE_CONFIG_DIR` overrides both).

**Public-IP guard.** Before connecting to a public internet address, or to a
hostname that resolves to one, DroidBridge warns and asks for confirmation. This
covers `connect`, `scan --connect`, the `auto` flow and the web panel. With no
terminal to answer, it refuses. Pass `--allow-public` to skip the question. LAN
addresses and Tailscale's `100.64.0.0/10` range don't trigger it. The guard is a
safety net against mistakes; it does not secure the connection.

**Before you expose a device beyond your LAN, understand the trade-offs:**

- **ADB-over-TCP is unencrypted.** Anyone on the network path can read or inject
  into the session. The on-device key prompt stops *unknown* machines from
  connecting, but it does not encrypt traffic.
- **Port forwarding puts a device on the public internet.** Port `5555` is
  actively scanned by bots (the ADB.Miner worm targeted exactly this). Using a
  non-standard external port reduces drive-by noise but is **not** security.
- **A private VPN (e.g. Tailscale / WireGuard) is the safer way to reach a
  device from anywhere** — each endpoint gets a stable private address, nothing
  is exposed publicly, and the tunnel is encrypted. With one running, you just
  `droidbridge connect <vpn-address>`. Run `droidbridge remote-help` for setup steps.
- **The port closes on reboot.** `adb tcpip` lasts until the device reboots or
  you run `adb usb`; after a reboot you normally need USB once to re-enable it.

---

## PATH setup

By default, `setup` and the default flow persist the adb + scrcpy folders to your
`PATH`:

- **Windows** → the user `Path` in the registry (`HKCU\Environment`). It takes
  effect in **new** terminals.
- **Linux / macOS** → a clearly marked block in `~/.zshrc`, `~/.bashrc`, or
  `~/.profile`.

The change is **idempotent** (re-running does nothing new) and easy to undo —
delete the marked block, or the registry entry. Opt out with `--no-path-setup`.

---

## Building a standalone executable

Produces a single file with no Python required on the target machine afterwards.

```powershell
# Windows
.\build.ps1          # -> dist\droidbridge.exe
```

```bash
# Linux / macOS
./build.sh           # -> dist/droidbridge
```

This uses **PyInstaller** (`droidbridge.spec`). The launchers automatically
prefer `dist/droidbridge` when it is present. scrcpy and adb are still downloaded
on first run into a `vendor/` folder next to the executable.

---

## How the automatic flow works

Running `droidbridge` with no command (or `droidbridge auto`) does this:

1. For each **authorized USB device**, read its Wi-Fi or hotspot IP, preferring
   one on this computer's network. Mobile-data addresses are never used.
2. Enable wireless debugging with `adb tcpip 5555`.
3. `adb connect <ip>:5555` and wait up to 15 seconds for the phone to allow this
   computer, so the device stays reachable without the cable.
4. *(optional, with `--scan`)* scan the subnet and — after asking — connect to
   other `:5555` hosts.
5. Launch scrcpy, preferring the wireless connection over the USB one.

An **unauthorized** device (you haven't accepted the prompt yet) is reported and
skipped, not forced.

---

## Troubleshooting

**"UNAUTHORIZED" next to my device.**
The device hasn't trusted this machine yet. Reconnect over USB, watch the phone,
and tap **Allow** on the "Allow USB debugging?" dialog (tick *always allow* to
avoid repeats). Then re-run.

**PowerShell says scripts are disabled.**
That's the execution policy, not DroidBridge. Use `.\droidbridge.cmd`, or
`python -m droidbridge`, or run
`Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once.

**"no Wi-Fi or hotspot IP found; leaving on USB".**
The phone isn't on Wi-Fi and isn't sharing a hotspot. Connect the phone to the
same Wi-Fi as your computer, or the computer to the phone's hotspot, and try again.

**"has not allowed this computer".**
Unlock the phone, tap **Allow** on the debugging prompt, then connect again.

**"scrcpy stopped right away".**
Run the `scrcpy -s <serial>` command shown in the message to see scrcpy's own error.

**Wireless connection stopped working after I rebooted the phone.**
`adb tcpip` doesn't survive a reboot. Replug over USB and re-run `droidbridge`
(or `droidbridge auto`) to re-enable it.

**`INSTALL_FAILED_MISSING_SPLIT`.**
You installed only part of a split app. Pass the bundle (`.xapk` / `.apks` /
`.apkm`) or **all** the split `.apk` parts together in one `install` command;
DroidBridge will run `install-multiple`.

**"multiple devices connected; pass --serial".**
More than one device is online. Run `droidbridge devices` and pass
`--serial <id>`.

**scrcpy won't start on Linux arm64.**
There is no prebuilt scrcpy v5.2 for Linux arm64. Install the system package
(`sudo apt install scrcpy`); DroidBridge will then use the system binary.

**A host on `:5555` refuses to connect.**
It has never trusted this machine's key. There is no way around the on-device
consent prompt — pair it once over USB.

---

## Project layout

```text
droidbridge/              package
  cli.py                  argparse dispatch + the auto flow
  acquire.py              scrcpy / platform-tools download, PATH setup
  core.py                 Adb wrapper (devices, shell, files)
  apps.py                 install / uninstall / list
  remotes.py              saved remotes, address parsing, public-IP guard
  scan.py                 subnet discovery
  mirror.py               scrcpy launcher
  webui.py                http.server web UI (embedded frontend)
droidbridge_launcher.py   launcher / PyInstaller entry point
droidbridge.sh            bash launcher (Linux / macOS / Git-Bash)
droidbridge.cmd           cmd launcher (Windows)
droidbridge.ps1           PowerShell launcher (Windows)
droidbridge.spec          PyInstaller build spec
build.sh / build.ps1      one-shot executable builds
tests/                    unit tests (python -m unittest discover -s tests)
```

---

## License

MIT — see [LICENSE](LICENSE).
