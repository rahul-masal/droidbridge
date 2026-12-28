"""Local web UI: browse device files + photo gallery, install/uninstall APKs,
connect/scan/mirror -- all over adb. Bound to localhost only.
"""

from __future__ import annotations

import ipaddress
import json
import mimetypes
import os
import shutil
import socket
import tempfile
import threading
import webbrowser
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlparse

from . import apps as apps_mod, remotes
from .core import ADB_PORT, Adb
from .mirror import launch_scrcpy, start_error
from .scan import default_subnet, parse_subnet, scan_subnet
from .util import die, is_windows, log

GALLERY_DIRS = ["/sdcard/DCIM", "/sdcard/Pictures", "/sdcard/Download", "/sdcard/Movies"]
IMAGE_EXTS = ["jpg", "jpeg", "png", "gif", "webp", "bmp", "heic"]


@dataclass
class Context:
    adb: Adb
    scrcpy_path: str
    env: dict
    port: int = ADB_PORT
    bind_host: str = "127.0.0.1"


CTX: Context  # set by serve()
STAGE = {}  # upload session id -> temp dir holding its parts


def _trusted_host(header: str) -> bool:
    """True if a Host header names this server by IP, localhost or --host."""
    try:
        name = urlparse(f"//{header}").hostname or ""
        if name in ("localhost", CTX.bind_host.lower()):
            return True
        ipaddress.ip_address(name)
        return True
    except ValueError:
        return False


class PanelServer(ThreadingHTTPServer):
    """Refuses a port that is in use. On Windows SO_REUSEADDR, the http.server
    default, would let two servers share it silently."""
    allow_reuse_address = not is_windows()
    allow_reuse_port = False

    def server_bind(self):
        if is_windows():
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def _attachment(filename: str) -> str:
    """Content-Disposition value; headers are Latin-1, so other names need RFC 6266."""
    plain = "".join(c if " " <= c <= "~" and c not in '"\\' else "_" for c in filename)
    return f"attachment; filename=\"{plain}\"; filename*=UTF-8''{quote(filename, safe='')}"


class Handler(BaseHTTPRequestHandler):
    server_version = "droidbridge"

    # -- plumbing ----------------------------------------------------------- #
    def log_message(self, fmt, *args):  # quieter console
        pass

    def _send_json(self, obj, status=200):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_bytes(self, data: bytes, content_type: str, filename=None):
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        if filename:
            self.send_header("Content-Disposition", _attachment(filename))
        self.end_headers()
        self.wfile.write(data)

    def _read_body(self) -> bytes:
        length = int(self.headers.get("Content-Length", 0) or 0)
        return self.rfile.read(length) if length else b""

    def _json_body(self):
        raw = self._read_body()
        return json.loads(raw.decode("utf-8")) if raw else {}

    def _query(self):
        return {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}

    def _reject_foreign(self) -> bool:
        """Refuse requests that other websites make through the user's browser.

        Host must be an IP literal, localhost or --host, which defeats DNS
        rebinding (that needs a domain name). Browsers attach Origin to every
        cross-site POST, so when present it must be this panel's own. Clients
        that send no Origin, such as curl, are local programs, not websites."""
        host = self.headers.get("Host", "")
        origin = self.headers.get("Origin")
        if (_trusted_host(host) and origin in (None, f"http://{host}")
                and self.headers.get("Sec-Fetch-Site") != "cross-site"):
            return False
        # Drain a small body so closing the socket doesn't discard the reply.
        self.rfile.read(min(max(int(self.headers.get("Content-Length") or 0), 0), 65536))
        self._send_json({"error": "request blocked: it did not come from this panel"}, 403)
        return True

    # -- GET ---------------------------------------------------------------- #
    def do_GET(self):
        path = urlparse(self.path).path
        try:
            # "/" stays reachable from links on other sites; it holds no data.
            if path != "/" and self._reject_foreign():
                return
            if path == "/":
                body = INDEX_HTML.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("X-Frame-Options", "DENY")  # no clickjacking
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif path == "/favicon.ico":
                self.send_response(204)
                self.end_headers()
            elif path == "/api/devices":
                self._send_json({"devices": self._devices()})
            elif path == "/api/apps":
                self._api_apps()
            elif path == "/api/ls":
                self._api_ls()
            elif path == "/api/gallery":
                self._api_gallery()
            elif path == "/api/file":
                self._api_file()
            else:
                self._send_json({"error": "not found"}, 404)
        except BrokenPipeError:
            pass
        except Exception as e:  # noqa: BLE001
            self._send_json({"error": str(e)}, 500)

    # -- POST --------------------------------------------------------------- #
    def do_POST(self):
        path = urlparse(self.path).path
        try:
            if self._reject_foreign():
                return
            if path == "/api/connect":
                self._api_connect()
            elif path == "/api/disconnect":
                self._api_disconnect()
            elif path == "/api/tcpip":
                self._api_tcpip()
            elif path == "/api/scan":
                self._api_scan()
            elif path == "/api/mirror":
                self._api_mirror()
            elif path == "/api/uninstall":
                self._api_uninstall()
            elif path == "/api/install":
                self._api_install()
            elif path == "/api/stage":
                self._api_stage()
            elif path == "/api/install-staged":
                self._api_install_staged()
            else:
                self._send_json({"error": "not found"}, 404)
        except BrokenPipeError:
            pass
        except Exception as e:  # noqa: BLE001
            self._send_json({"error": str(e)}, 500)

    # -- handlers ----------------------------------------------------------- #
    def _public_blocked(self, body, host, port) -> bool:
        """Public-IP guard: ask the browser to confirm; it retries with allow_public."""
        if body.get("allow_public") is True:
            return False
        warning = remotes.public_warning(host, port)
        if warning:
            self._send_json({"error": warning, "needs_confirm": True}, 409)
        return bool(warning)

    def _devices(self):
        out = []
        for d in CTX.adb.devices():
            info = {"serial": d.serial, "state": d.state, "wireless": d.is_wireless,
                    "model": "", "android": ""}
            if d.online:
                try:
                    info["model"] = CTX.adb.model(d.serial)
                    info["android"] = CTX.adb.android_version(d.serial)
                except Exception:  # noqa: BLE001
                    pass
            out.append(info)
        return out

    def _api_connect(self):
        b = self._json_body()
        host = b.get("host", "").strip()
        if not host:
            return self._send_json({"error": "host required"}, 400)
        try:
            host, port = remotes.resolve_target(host, b.get("port"), CTX.port)
            if self._public_blocked(b, host, port):
                return
        except remotes.RemoteError as e:
            return self._send_json({"error": str(e)}, 400)
        self._send_json({"output": CTX.adb.connect(host, port)})

    def _api_disconnect(self):
        b = self._json_body()
        self._send_json({"output": CTX.adb.disconnect(b.get("serial", ""))})

    def _api_tcpip(self):
        b = self._json_body()
        serial = b.get("serial", "")
        port = int(b.get("port", CTX.port))
        # Checked before tcpip: that is the step that opens the port.
        ip = CTX.adb.device_ip(serial)
        if ip and self._public_blocked(b, ip, port):
            return
        ok = CTX.adb.tcpip(serial, port)
        connected = ""
        if ok and ip:
            import time
            time.sleep(2)
            connected = CTX.adb.connect(ip, port)
            CTX.adb.wait_online(serial)  # switching makes USB authorize again too
        self._send_json({"ok": ok, "ip": ip, "connected": connected})

    def _api_scan(self):
        b = self._json_body()
        subnet = b.get("subnet", "").strip()
        try:
            net = parse_subnet(subnet) if subnet else default_subnet()
        except ValueError as e:
            return self._send_json({"error": f"invalid subnet: {e}"}, 400)
        if not net:
            return self._send_json({"error": "could not determine subnet"}, 400)
        self._send_json({"hosts": scan_subnet(net, CTX.port, quiet=True)})

    def _api_mirror(self):
        b = self._json_body()
        serial = b.get("serial", "")
        if not serial:
            return self._send_json({"error": "serial required"}, 400)
        err = start_error(launch_scrcpy(CTX.scrcpy_path, serial, CTX.env))
        if err:
            return self._send_json({"error": err}, 500)
        self._send_json({"ok": True})

    def _api_apps(self):
        q = self._query()
        serial = q.get("serial", "")
        system = q.get("system", "0") == "1"
        self._send_json({"packages": apps_mod.list_packages(CTX.adb, serial, system)})

    def _api_uninstall(self):
        b = self._json_body()
        ok, output = apps_mod.uninstall(CTX.adb, b.get("serial", ""), b.get("package", ""))
        self._send_json({"ok": ok, "output": output})

    def _api_install(self):
        q = self._query()
        serial = q.get("serial", "")
        name = os.path.basename(q.get("name", "upload.apk")) or "upload.apk"
        data = self._read_body()
        if not data:
            return self._send_json({"error": "empty upload"}, 400)
        tmpdir = tempfile.mkdtemp(prefix="droidbridge-apk-")
        apk = os.path.join(tmpdir, name)
        with open(apk, "wb") as f:
            f.write(data)
        try:
            # install_smart handles a single .apk and bundle files (.xapk/.apks/.apkm)
            ok, output = apps_mod.install_smart(CTX.adb, serial, [apk])
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)
        self._send_json({"ok": ok, "output": output})

    def _api_stage(self):
        q = self._query()
        sid = q.get("session", "")
        name = os.path.basename(q.get("name", "part.apk")) or "part.apk"
        if not sid:
            return self._send_json({"error": "session required"}, 400)
        d = STAGE.get(sid)
        if not d:
            d = tempfile.mkdtemp(prefix="droidbridge-stage-")
            STAGE[sid] = d
        data = self._read_body()
        if not data:
            return self._send_json({"error": "empty part"}, 400)
        with open(os.path.join(d, name), "wb") as f:
            f.write(data)
        self._send_json({"ok": True})

    def _api_install_staged(self):
        b = self._json_body()
        serial = b.get("serial", "")
        sid = b.get("session", "")
        d = STAGE.pop(sid, None)
        if not d or not os.path.isdir(d):
            return self._send_json({"error": "no staged upload for this session"}, 400)
        paths = [os.path.join(d, n) for n in sorted(os.listdir(d))]
        try:
            ok, output = apps_mod.install_smart(CTX.adb, serial, paths)
        finally:
            shutil.rmtree(d, ignore_errors=True)
        self._send_json({"ok": ok, "output": output})

    def _api_ls(self):
        q = self._query()
        serial = q.get("serial", "")
        path = q.get("path", "/sdcard")
        entries, err = CTX.adb.list_dir(serial, path)
        if err:
            return self._send_json({"error": err, "path": path}, 400)
        self._send_json({"path": path, "entries": entries})

    def _api_gallery(self):
        q = self._query()
        serial = q.get("serial", "")
        images = CTX.adb.find_images(serial, GALLERY_DIRS, IMAGE_EXTS)
        self._send_json({"images": images})

    def _api_file(self):
        import shlex
        q = self._query()
        serial = q.get("serial", "")
        path = q.get("path", "")
        download = q.get("download", "0") == "1"
        if not path:
            return self._send_json({"error": "path required"}, 400)
        err = CTX.adb.read_error(serial, path)
        if err:
            return self._send_json({"error": err}, 404)
        data = CTX.adb.exec_out(serial, f"cat {shlex.quote(path)}", timeout=300)
        ctype = mimetypes.guess_type(path)[0] or "application/octet-stream"
        self._send_bytes(data, ctype, filename=os.path.basename(path) if download else None)


def serve(adb: Adb, scrcpy_path: str, env: dict, host: str = "127.0.0.1",
          port: int = 8765, adb_port: int = ADB_PORT, open_browser: bool = True):
    global CTX
    CTX = Context(adb=adb, scrcpy_path=scrcpy_path, env=env, port=adb_port, bind_host=host)
    try:
        httpd = PanelServer((host, port), Handler)
    except OSError as e:
        die(f"cannot listen on {host}:{port} ({e}); is a panel already running? "
            "Try another --port")
    url = f"http://{host}:{port}/"
    log(f"web UI running at {url}  (Ctrl+C to stop)")
    if open_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        log("stopping web UI")
    finally:
        httpd.shutdown()


# --------------------------------------------------------------------------- #
# embedded single-page frontend
# --------------------------------------------------------------------------- #
INDEX_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>droidbridge control panel</title>
<style>
  :root{--bg:#0d1117;--panel:#161b22;--border:#30363d;--fg:#e6edf3;--muted:#8b949e;
        --accent:#2f81f7;--good:#3fb950;--bad:#f85149;--chip:#21262d;}
  *{box-sizing:border-box}
  body{margin:0;font:14px/1.5 system-ui,Segoe UI,Roboto,sans-serif;background:var(--bg);color:var(--fg)}
  header{display:flex;align-items:center;gap:12px;padding:14px 20px;border-bottom:1px solid var(--border);background:var(--panel)}
  header h1{font-size:16px;margin:0;font-weight:600}
  header .sub{color:var(--muted);font-size:12px}
  .wrap{display:flex;min-height:calc(100vh - 53px)}
  nav{width:190px;border-right:1px solid var(--border);padding:12px 8px;background:var(--panel)}
  nav button{display:block;width:100%;text-align:left;background:none;border:0;color:var(--fg);
        padding:9px 12px;border-radius:7px;cursor:pointer;font-size:14px}
  nav button:hover{background:var(--chip)}
  nav button.active{background:var(--accent);color:#fff}
  main{flex:1;padding:20px;overflow:auto}
  .row{display:flex;gap:10px;flex-wrap:wrap;align-items:center;margin-bottom:14px}
  select,input[type=text]{background:var(--chip);border:1px solid var(--border);color:var(--fg);
        padding:8px 10px;border-radius:7px;font-size:14px}
  button.btn{background:var(--accent);border:0;color:#fff;padding:8px 14px;border-radius:7px;cursor:pointer;font-size:14px}
  button.btn.ghost{background:var(--chip);border:1px solid var(--border);color:var(--fg)}
  button.btn.danger{background:var(--bad)}
  button.btn:hover{opacity:.9}
  .card{background:var(--panel);border:1px solid var(--border);border-radius:10px;padding:14px;margin-bottom:14px}
  table{width:100%;border-collapse:collapse}
  th,td{text-align:left;padding:8px 10px;border-bottom:1px solid var(--border);font-size:13px}
  th{color:var(--muted);font-weight:600}
  .chip{display:inline-block;padding:2px 8px;border-radius:20px;background:var(--chip);font-size:12px}
  .chip.good{color:var(--good)} .chip.bad{color:var(--bad)}
  .muted{color:var(--muted)}
  .crumbs{display:flex;gap:6px;flex-wrap:wrap;margin-bottom:10px}
  .crumbs a{color:var(--accent);cursor:pointer;text-decoration:none}
  .files .item{display:flex;align-items:center;gap:10px;padding:8px 10px;border-bottom:1px solid var(--border);cursor:pointer}
  .files .item:hover{background:var(--chip)}
  .files .ic{width:20px;text-align:center}
  .gallery{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:10px}
  .gallery figure{margin:0;background:var(--panel);border:1px solid var(--border);border-radius:8px;overflow:hidden}
  .gallery img{width:100%;height:150px;object-fit:cover;display:block;background:#000}
  .gallery figcaption{padding:6px 8px;font-size:11px;color:var(--muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  #toast{position:fixed;bottom:18px;right:18px;max-width:380px;background:var(--panel);border:1px solid var(--border);
        border-left:4px solid var(--accent);border-radius:8px;padding:12px 14px;opacity:0;transform:translateY(10px);
        transition:.25s;white-space:pre-wrap;font-size:13px}
  #toast.show{opacity:1;transform:none}
  #toast.err{border-left-color:var(--bad)} #toast.ok{border-left-color:var(--good)}
  .hint{color:var(--muted);font-size:12px;margin-top:4px}
  .overlay{position:fixed;inset:0;background:rgba(0,0,0,.85);display:none;align-items:center;justify-content:center;z-index:50}
  .overlay.show{display:flex} .overlay img{max-width:92vw;max-height:88vh}
  .overlay .close{position:absolute;top:16px;right:22px;font-size:28px;color:#fff;cursor:pointer}
  .drop{border:2px dashed var(--border);border-radius:10px;padding:26px;text-align:center;color:var(--muted)}
  .drop.hover{border-color:var(--accent);color:var(--fg)}
  .spin{display:inline-block;width:14px;height:14px;border:2px solid var(--muted);border-top-color:var(--accent);
        border-radius:50%;animation:s .7s linear infinite;vertical-align:-2px}
  @keyframes s{to{transform:rotate(360deg)}}
</style>
</head>
<body>
<header>
  <h1>droidbridge</h1><span class="sub">device control panel</span>
  <span style="flex:1"></span>
  <span class="muted" id="devcount"></span>
</header>
<div class="wrap">
  <nav>
    <button data-tab="devices" class="active">Devices</button>
    <button data-tab="files">Files</button>
    <button data-tab="gallery">Gallery</button>
    <button data-tab="apps">Apps</button>
  </nav>
  <main>
    <div class="row">
      <label class="muted">Device</label>
      <select id="device"></select>
      <button class="btn ghost" onclick="refreshDevices()">&#8635; Refresh</button>
      <button class="btn ghost" onclick="mirror()">&#128250; Mirror</button>
    </div>

    <section id="tab-devices">
      <div class="card">
        <table><thead><tr><th>Serial</th><th>Model</th><th>Android</th><th>Link</th><th>State</th><th></th></tr></thead>
        <tbody id="devtable"></tbody></table>
      </div>
      <div class="card">
        <div class="row">
          <input type="text" id="connhost" placeholder="saved name, ip or host:port">
          <button class="btn" onclick="connectHost()">adb connect</button>
          <button class="btn ghost" onclick="enableTcpip()">Enable Wi-Fi (tcpip 5555) on selected USB device</button>
        </div>
        <div class="row">
          <input type="text" id="subnet" placeholder="auto /24 — or 192.168.1.0/24">
          <button class="btn ghost" onclick="scanNet()">Scan network for :5555</button>
          <span id="scanout" class="muted"></span>
        </div>
        <p class="hint">Only connect to devices you own or are authorized to test. ADB still requires the device to have accepted this machine's key.</p>
      </div>
    </section>

    <section id="tab-files" style="display:none">
      <div class="card">
        <div class="crumbs" id="crumbs"></div>
        <div class="files" id="filelist"></div>
      </div>
    </section>

    <section id="tab-gallery" style="display:none">
      <div class="row"><button class="btn" onclick="loadGallery()">Load photos</button><span id="galinfo" class="muted"></span></div>
      <div class="gallery" id="gallery"></div>
    </section>

    <section id="tab-apps" style="display:none">
      <div class="card">
        <div id="drop" class="drop">Drop an <b>.apk</b>, an app bundle (<b>.xapk / .apks / .apkm</b>), or <b>multiple split APKs</b> here &mdash;
          or <label style="color:var(--accent);cursor:pointer">browse files<input type="file" id="apkfile" accept=".apk,.xapk,.apks,.apkm" multiple hidden></label>
          &middot; <label style="color:var(--accent);cursor:pointer">select a folder of splits<input type="file" id="apkdir" webkitdirectory hidden></label></div>
      </div>
      <div class="card">
        <div class="row">
          <button class="btn ghost" onclick="loadApps()">List apps</button>
          <label class="muted"><input type="checkbox" id="sysapps"> include system apps</label>
          <input type="text" id="appfilter" placeholder="filter..." oninput="renderApps()">
        </div>
        <table><thead><tr><th>Package</th><th></th></tr></thead><tbody id="apptable"></tbody></table>
      </div>
    </section>
  </main>
</div>

<div id="toast"></div>
<div class="overlay" id="overlay" onclick="this.classList.remove('show')">
  <span class="close">&times;</span><img id="overlayimg" src="">
</div>

<script>
const $=s=>document.querySelector(s);
// Names come from the device, so escape them in HTML and never put them in inline handlers.
const esc=s=>String(s).replace(/[&<>"']/g,c=>'&#'+c.charCodeAt(0)+';');
let APPS=[];
function dev(){return $('#device').value;}
function toast(msg,kind){const t=$('#toast');t.textContent=msg;t.className='show '+(kind||'');setTimeout(()=>t.classList.remove('show'),4200);}
async function api(path,opts){const r=await fetch(path,opts);const j=await r.json().catch(()=>({}));if(!r.ok||j.error){throw new Error(j.error||('HTTP '+r.status));}return j;}
// POST JSON; if the server's public-IP guard objects, ask, then retry with consent.
async function guardedPost(path,body){
  const send=async b=>{const r=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(b)});
    return {r,j:await r.json().catch(()=>({}))};};
  let {r,j}=await send(body);
  if(j.needs_confirm){if(!confirm(j.error+'\n\nContinue anyway?'))throw new Error('cancelled');
    ({r,j}=await send({...body,allow_public:true}));}
  if(!r.ok||j.error)throw new Error(j.error||('HTTP '+r.status));
  return j;}

document.querySelectorAll('nav button').forEach(b=>b.onclick=()=>{
  document.querySelectorAll('nav button').forEach(x=>x.classList.remove('active'));
  b.classList.add('active');
  ['devices','files','gallery','apps'].forEach(t=>$('#tab-'+t).style.display=(t===b.dataset.tab?'':'none'));
  if(b.dataset.tab==='files')browse('/sdcard');
});

async function refreshDevices(){
  try{
    const {devices}=await api('/api/devices');
    const sel=$('#device'),prev=sel.value;sel.innerHTML='';
    devices.filter(d=>d.state==='device').forEach(d=>{
      const o=document.createElement('option');o.value=d.serial;
      o.textContent=d.serial+(d.model?'  ('+d.model+')':'');sel.appendChild(o);});
    if([...sel.options].some(o=>o.value===prev))sel.value=prev;
    $('#devcount').textContent=devices.length+' device(s)';
    const tb=$('#devtable');tb.innerHTML='';
    devices.forEach(d=>{
      const tr=document.createElement('tr');
      tr.innerHTML=`<td>${esc(d.serial)}</td><td>${esc(d.model||'-')}</td><td>${esc(d.android||'-')}</td>
        <td><span class="chip">${d.wireless?'Wi-Fi':'USB'}</span></td>
        <td><span class="chip ${d.state==='device'?'good':'bad'}">${esc(d.state)}</span></td>
        <td>${d.wireless?'<button class="btn ghost">disconnect</button>':''}</td>`;
      if(d.wireless)tr.querySelector('button').onclick=()=>disconnect(d.serial);
      tb.appendChild(tr);});
  }catch(e){toast(e.message,'err');}
}
async function connectHost(){const host=$('#connhost').value.trim();if(!host)return;
  try{const j=await guardedPost('/api/connect',{host});
    toast(j.output,'ok');refreshDevices();}catch(e){toast(e.message,'err');}}
async function disconnect(serial){try{const j=await api('/api/disconnect',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({serial})});toast(j.output||'disconnected','ok');refreshDevices();}catch(e){toast(e.message,'err');}}
async function enableTcpip(){const serial=dev();if(!serial)return toast('select a device','err');
  toast('enabling tcpip...');try{const j=await guardedPost('/api/tcpip',{serial});
    toast(j.ok?('Wi-Fi debugging enabled; '+(j.connected||('ip '+j.ip))):'tcpip failed',j.ok?'ok':'err');refreshDevices();}catch(e){toast(e.message,'err');}}
async function scanNet(){const subnet=$('#subnet').value.trim();$('#scanout').innerHTML='<span class="spin"></span> scanning...';
  try{const j=await api('/api/scan',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({subnet})});
    if(!j.hosts.length){$('#scanout').textContent='no hosts with :5555 found';return;}
    $('#scanout').innerHTML='<span class="spin"></span> found '+j.hosts.length+' host(s)';
    const results=[];
    for(const h of j.hosts){
      if(!confirm('Connect to '+h+'? Only connect to devices you own or are authorized to test.'))continue;
      try{const c=await guardedPost('/api/connect',{host:h});results.push(c.output||(h+': connected'));}
      catch(e){results.push(h+': '+e.message);}
    }
    $('#scanout').textContent='open :5555 -> '+j.hosts.join(', ');
    if(results.length)toast(results.join('\n'),'ok');
    await refreshDevices();
  }catch(e){$('#scanout').textContent='';toast(e.message,'err');}}
async function mirror(){const serial=dev();if(!serial)return toast('select a device','err');
  toast('starting scrcpy...');try{await api('/api/mirror',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({serial})});toast('scrcpy launched','ok');}catch(e){toast(e.message,'err');}}

// ---- files ----
async function browse(path){const serial=dev();if(!serial)return;
  try{const j=await api('/api/ls?serial='+encodeURIComponent(serial)+'&path='+encodeURIComponent(path));
    const parts=j.path.split('/').filter(Boolean);let acc='';const cr=$('#crumbs');
    const crumb=(label,to)=>{const a=document.createElement('a');a.textContent=label;a.onclick=()=>browse(to);cr.append(a);};
    cr.innerHTML='';crumb('/','/');
    parts.forEach(p=>{acc+='/'+p;crumb(p,acc);cr.append(' /');});
    const fl=$('#filelist');fl.innerHTML='';
    j.entries.forEach(e=>{const full=(j.path.endsWith('/')?j.path:j.path+'/')+e.name;
      const row=document.createElement('div');row.className='item';
      row.innerHTML=`<span class="ic">${e.is_dir?'&#128193;':'&#128196;'}</span><span style="flex:1">${esc(e.name)}</span>`+
        (e.is_dir?'':'<button class="btn ghost">download</button>');
      if(!e.is_dir)row.querySelector('button').onclick=ev=>{ev.stopPropagation();dl(full);};
      row.onclick=()=>{if(e.is_dir)browse(full);else view(full);};
      fl.appendChild(row);});
  }catch(e){toast(e.message,'err');}}
function fileUrl(path,dl){return '/api/file?serial='+encodeURIComponent(dev())+'&path='+encodeURIComponent(path)+(dl?'&download=1':'');}
function dl(path){window.open(fileUrl(path,true),'_blank');}
function view(path){if(/\.(jpg|jpeg|png|gif|webp|bmp)$/i.test(path)){$('#overlayimg').src=fileUrl(path,false);$('#overlay').classList.add('show');}else{dl(path);}}

// ---- gallery ----
async function loadGallery(){const serial=dev();if(!serial)return toast('select a device','err');
  $('#galinfo').innerHTML='<span class="spin"></span> searching DCIM/Pictures/Download...';
  try{const j=await api('/api/gallery?serial='+encodeURIComponent(serial));
    const g=$('#gallery');g.innerHTML='';$('#galinfo').textContent=j.images.length+' image(s)';
    j.images.forEach(p=>{const fig=document.createElement('figure');
      fig.innerHTML=`<img loading="lazy" src="${esc(fileUrl(p,false))}" onclick="$('#overlayimg').src=this.src;$('#overlay').classList.add('show')"><figcaption>${esc(p.split('/').pop())}</figcaption>`;
      g.appendChild(fig);});
  }catch(e){$('#galinfo').textContent='';toast(e.message,'err');}}

// ---- apps ----
async function loadApps(){const serial=dev();if(!serial)return toast('select a device','err');
  try{const j=await api('/api/apps?serial='+encodeURIComponent(serial)+'&system='+($('#sysapps').checked?'1':'0'));APPS=j.packages;renderApps();}catch(e){toast(e.message,'err');}}
function renderApps(){const f=$('#appfilter').value.toLowerCase();const tb=$('#apptable');tb.innerHTML='';
  APPS.filter(p=>p.toLowerCase().includes(f)).forEach(p=>{const tr=document.createElement('tr');
    tr.innerHTML=`<td>${esc(p)}</td><td style="text-align:right"><button class="btn danger">uninstall</button></td>`;
    tr.querySelector('button').onclick=()=>uninstall(p);tb.appendChild(tr);});}
async function uninstall(pkg){if(!confirm('Uninstall '+pkg+' ?'))return;
  try{const j=await api('/api/uninstall',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({serial:dev(),package:pkg})});
    toast(j.output,j.ok?'ok':'err');if(j.ok)loadApps();}catch(e){toast(e.message,'err');}}
function newSession(){return Math.random().toString(36).slice(2)+Date.now().toString(36);}
async function installFiles(fileList){const serial=dev();if(!serial)return toast('select a device','err');
  const files=[...fileList];if(!files.length)return;
  if(files.length===1){const f=files[0];toast('installing '+f.name+' ...');
    try{const r=await fetch('/api/install?serial='+encodeURIComponent(serial)+'&name='+encodeURIComponent(f.name),
      {method:'POST',headers:{'Content-Type':'application/octet-stream'},body:f});
      const j=await r.json();toast(j.output||j.error,j.ok?'ok':'err');if(j.ok)loadApps();}catch(e){toast(e.message,'err');}
    return;}
  // multiple split APKs -> stage each, then install together
  const session=newSession();toast('uploading '+files.length+' parts...');
  try{for(const f of files){
      await fetch('/api/stage?session='+encodeURIComponent(session)+'&name='+encodeURIComponent(f.name),
        {method:'POST',headers:{'Content-Type':'application/octet-stream'},body:f});}
    toast('installing '+files.length+' split APKs...');
    const j=await api('/api/install-staged',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({serial,session})});
    toast(j.output||'done',j.ok?'ok':'err');if(j.ok)loadApps();}catch(e){toast(e.message,'err');}}
const drop=$('#drop');
['dragover','dragenter'].forEach(ev=>drop.addEventListener(ev,e=>{e.preventDefault();drop.classList.add('hover');}));
['dragleave','drop'].forEach(ev=>drop.addEventListener(ev,e=>{e.preventDefault();drop.classList.remove('hover');}));
drop.addEventListener('drop',e=>{if(e.dataTransfer.files.length)installFiles(e.dataTransfer.files);});
$('#apkfile').addEventListener('change',e=>{if(e.target.files.length)installFiles(e.target.files);});
$('#apkdir').addEventListener('change',e=>{
  const picked=[...e.target.files].filter(f=>/\.(apk|xapk|apks|apkm)$/i.test(f.name));
  if(!picked.length)return toast('no .apk / bundle files found in that folder','err');
  installFiles(picked);});

refreshDevices();
</script>
</body>
</html>
"""
