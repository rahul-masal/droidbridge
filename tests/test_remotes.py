"""Run with: python -m unittest discover -s tests   (no device or network needed)"""

import contextlib
import http.client
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from droidbridge import cli, remotes, webui  # noqa: E402
from droidbridge.core import Adb, Device  # noqa: E402

PUBLIC = "8.8.8.8"


class FakeAdb:
    def __init__(self, ip="192.168.1.9"):
        self.ip = ip
        self.calls = []

    def connect(self, host, port=5555):
        self.calls.append(("connect", host, port))
        return "connected"

    def disconnect(self, target=""):
        self.calls.append(("disconnect", target))
        return "disconnected"

    def tcpip(self, serial, port=5555):
        self.calls.append(("tcpip", serial, port))
        return True

    def device_ip(self, serial):
        return self.ip

    def wait_online(self, serial):
        return "device"

    def devices(self):
        return [Device("USB1", "device")]

    def model(self, serial):
        return "Test"


class TempConfig(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = mock.patch.dict(os.environ, {"DROIDBRIDGE_CONFIG_DIR": tmp.name})
        env.start()
        self.addCleanup(env.stop)


class ParseTests(unittest.TestCase):
    def test_valid(self):
        for text, want in {
            "192.168.1.5": ("192.168.1.5", 5555),
            "192.168.1.5:47021": ("192.168.1.5", 47021),
            "phone.example.net:1": ("phone.example.net", 1),
            "fd00::5": ("fd00::5", 5555),
            "[fd00::5]:6000": ("fd00::5", 6000),
            "[fd00::5]": ("fd00::5", 5555),
        }.items():
            with self.subTest(text):
                self.assertEqual(remotes.parse_target(text), want)

    def test_invalid(self):
        for text in ("", "host:", "host:abc", "host:0", "host:65536", "-s", "a b",
                     "[fd00::5", "[fd00::5]x", "[host]:5", "http://host", ":5555"):
            with self.subTest(text), self.assertRaises(remotes.RemoteError):
                remotes.parse_target(text)

    def test_port_override(self):
        self.assertEqual(remotes.parse_target("h", 7000), ("h", 7000))
        self.assertEqual(remotes.parse_target("h:7000", 7000), ("h", 7000))
        with self.assertRaises(remotes.RemoteError):
            remotes.parse_target("h:7000", 7001)


class GuardTests(unittest.TestCase):
    def test_private(self):
        for ip in ("192.168.1.5", "10.0.0.1", "172.16.0.1", "127.0.0.1", "169.254.1.1",
                   "100.64.0.1", "100.127.255.254", "fd00::1", "fe80::1", "::ffff:10.0.0.1"):
            with self.subTest(ip), mock.patch("socket.getaddrinfo", return_value=[(0, 0, 0, "", (ip, 0))]):
                self.assertIsNone(remotes.public_warning(ip, 5555))

    def test_public(self):
        for ip in (PUBLIC, "100.128.0.1", "2606:4700::1111", "::ffff:8.8.8.8"):
            with self.subTest(ip), mock.patch("socket.getaddrinfo", return_value=[(0, 0, 0, "", (ip, 0))]):
                self.assertIn("PUBLIC", remotes.public_warning(ip, 5555))

    def test_hostname_with_any_public_address(self):
        infos = [(0, 0, 0, "", (ip, 0)) for ip in ("10.0.0.1", PUBLIC)]
        with mock.patch("socket.getaddrinfo", return_value=infos):
            self.assertIn(PUBLIC, remotes.public_warning("phone.example", 5555))

    def test_unresolvable(self):
        with mock.patch("socket.getaddrinfo", side_effect=socket.gaierror("nope")):
            with self.assertRaises(remotes.RemoteError):
                remotes.public_warning("nope.invalid", 5555)


class StoreTests(TempConfig):
    def test_roundtrip_and_resolve(self):
        remotes.add_remote("Phone", "10.0.0.2:6000")
        remotes.add_remote("six", "fd00::5")
        self.assertEqual(remotes.load_remotes(), {"phone": ("10.0.0.2", 6000), "six": ("fd00::5", 5555)})
        self.assertEqual(remotes.resolve_target("PHONE"), ("10.0.0.2", 6000))
        self.assertEqual(remotes.resolve_target("phone", 7000), ("10.0.0.2", 7000))
        self.assertEqual(remotes.resolve_target("other"), ("other", 5555))
        remotes.remove_remote("phone")
        self.assertEqual(list(remotes.load_remotes()), ["six"])

    def test_no_silent_overwrite(self):
        remotes.add_remote("p", "10.0.0.2")
        with self.assertRaises(remotes.RemoteError):
            remotes.add_remote("p", "10.0.0.3")
        remotes.add_remote("p", "10.0.0.3", force=True)
        self.assertEqual(remotes.resolve_target("p")[0], "10.0.0.3")

    def test_bad_names(self):
        for name in ("", "1.2.3.4", "a:b", "-x", "a b"):
            with self.subTest(name), self.assertRaises(remotes.RemoteError):
                remotes.add_remote(name, "10.0.0.2")

    def test_corrupt_file_is_reported_and_kept(self):
        path = remotes.remotes_file()
        for bad in ("{oops", "[]", '{"p": 5}'):
            path.write_text(bad)
            with self.subTest(bad), self.assertRaises(remotes.RemoteError):
                remotes.add_remote("p", "10.0.0.2")
            self.assertEqual(path.read_text(), bad)


class CliTests(TempConfig):
    def run_cli(self, *argv, answer=EOFError, adb=None):
        adb = adb or FakeAdb()
        out = io.StringIO()
        code = 0
        with mock.patch.object(cli, "bootstrap", return_value=SimpleNamespace(adb=adb)), \
                mock.patch("builtins.input", side_effect=[answer] * 5), \
                mock.patch("time.sleep"), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                cli.main(list(argv))
            except SystemExit as e:
                code = e.code
        return code, out.getvalue(), adb.calls

    def test_connect_by_name(self):
        self.run_cli("remote", "add", "phone", "10.0.0.2:6000")
        self.assertIn("10.0.0.2:6000", self.run_cli("remote", "list")[1])
        self.assertEqual(self.run_cli("connect", "phone")[2], [("connect", "10.0.0.2", 6000)])
        self.assertEqual(self.run_cli("disconnect", "phone")[2], [("disconnect", "10.0.0.2:6000")])

    def test_connect_public(self):
        for argv, answer, connects in (
            ([], EOFError, False), ([], "n", False), ([], "", False),
            ([], "y", True), (["--allow-public"], EOFError, True),
        ):
            with self.subTest(argv=argv, answer=answer):
                code, _, calls = self.run_cli("connect", PUBLIC, *argv, answer=answer)
                self.assertEqual(calls, [("connect", PUBLIC, 5555)] if connects else [])
                self.assertEqual(code, 0 if connects else 1)

    def test_scan_connect_guarded(self):
        lan, pub = ("connect", "10.0.0.4", 5555), ("connect", PUBLIC, 5555)
        for flags, answer, want in (
            ([], EOFError, []), ([], "n", []), ([], "y", [lan, pub]),
            (["--yes"], EOFError, [lan]),  # --yes must not cover public addresses
            (["--allow-public"], EOFError, []),
            (["--yes", "--allow-public"], EOFError, [lan, pub]),
        ):
            with self.subTest(flags=flags, answer=answer), \
                    mock.patch.object(cli, "scan_subnet", return_value=["10.0.0.4", PUBLIC]):
                calls = self.run_cli("scan", "--subnet", "10.0.0.0/24", "--connect",
                                     *flags, answer=answer)[2]
                self.assertEqual(calls, want)

    def test_auto_does_not_open_port_on_public_ip(self):
        calls = self.run_cli("auto", "--no-mirror", adb=FakeAdb(ip=PUBLIC))[2]
        self.assertEqual(calls, [])

    def test_auto_yes_does_not_bypass_guard(self):
        with mock.patch.object(cli, "scan_subnet", return_value=[PUBLIC]):
            calls = self.run_cli("--no-mirror", "--scan", "--yes", "--subnet", "8.8.8.0/24")[2]
        self.assertNotIn(("connect", PUBLIC, 5555), calls)

    def test_errors_are_clean(self):
        code, out, _ = self.run_cli("connect", "10.0.0.2:99999")
        self.assertEqual(code, 1)
        self.assertIn("port out of range", out)

    def test_remote_help(self):
        both = self.run_cli("remote-help")[1]
        self.assertIn("Tailscale (", both)
        self.assertIn("WireGuard (", both)
        self.assertNotIn("WireGuard (", self.run_cli("remote-help", "tailscale")[1])


class WebTests(TempConfig):
    def setUp(self):
        super().setUp()
        self.adb = FakeAdb()
        webui.CTX = webui.Context(self.adb, "", {})
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), webui.Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)

    def request(self, method, path, body=None, **headers):
        c = http.client.HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=10)
        self.addCleanup(c.close)
        c.request(method, path, body, {k.replace("_", "-"): v for k, v in headers.items()})
        r = c.getresponse()
        r.read()
        return r

    def test_foreign_requests_blocked(self):
        port = self.httpd.server_port
        own = f"127.0.0.1:{port}"
        body = json.dumps({"host": "10.0.0.3", "allow_public": True})
        for headers in (
            {"Origin": "https://evil.example"},
            {"Origin": "null"},
            {"Origin": "http://127.0.0.1:1"},
            {"Origin": f"https://{own}"},
            {"Sec_Fetch_Site": "cross-site"},
            {"Host": f"evil.example:{port}", "Origin": f"http://evil.example:{port}"},
            {"Host": ""},
        ):
            with self.subTest(headers):
                self.assertEqual(self.request("POST", "/api/connect", body, **headers).status, 403)
        self.assertEqual(self.adb.calls, [])
        self.assertEqual(self.request("GET", "/api/devices", Host="evil.example").status, 403)

    def test_own_requests_allowed(self):
        port = self.httpd.server_port
        body = json.dumps({"host": "10.0.0.3"})
        for host in (f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"):
            with self.subTest(host):
                r = self.request("POST", "/api/connect", body, Host=host,
                                 Origin=f"http://{host}", Sec_Fetch_Site="same-origin")
                self.assertEqual(r.status, 200)
        r = self.request("GET", "/", Sec_Fetch_Site="cross-site")
        self.assertEqual((r.status, r.getheader("X-Frame-Options")), (200, "DENY"))

    def test_custom_bind_name(self):
        webui.CTX.bind_host = "MyPC"
        self.assertEqual(self.request("POST", "/api/disconnect", "{}", Host="mypc:1",
                                      Origin="http://mypc:1").status, 200)

    def post(self, path, body):
        c = http.client.HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=10)
        c.request("POST", path, json.dumps(body))
        r = c.getresponse()
        data = json.loads(r.read())
        c.close()
        return r.status, data

    def test_connect(self):
        remotes.add_remote("phone", "10.0.0.2:6000")
        self.assertEqual(self.post("/api/connect", {"host": "phone"})[0], 200)
        self.assertEqual(self.post("/api/connect", {"host": "10.0.0.3:6001"})[0], 200)
        self.assertEqual(self.post("/api/connect", {"host": "x:bad"})[0], 400)
        self.assertEqual(self.adb.calls, [("connect", "10.0.0.2", 6000), ("connect", "10.0.0.3", 6001)])

    def test_connect_public_needs_confirm(self):
        status, data = self.post("/api/connect", {"host": PUBLIC})
        self.assertEqual((status, data["needs_confirm"], self.adb.calls), (409, True, []))
        self.assertEqual(self.post("/api/connect", {"host": PUBLIC, "allow_public": True})[0], 200)
        self.assertEqual(self.adb.calls, [("connect", PUBLIC, 5555)])

    def test_tcpip_public_needs_confirm(self):
        self.adb.ip = PUBLIC
        self.assertEqual(self.post("/api/tcpip", {"serial": "USB1"})[0], 409)
        self.assertEqual(self.adb.calls, [])


class AdbConnectTests(unittest.TestCase):
    def test_ipv6_and_timeout(self):
        adb = Adb("adb")
        with mock.patch.object(adb, "run", return_value=SimpleNamespace(stdout="ok", stderr="")) as run:
            adb.connect("fd00::5", 6000)
            self.assertEqual(run.call_args[0], ("connect", "[fd00::5]:6000"))
        with mock.patch.object(adb, "run", side_effect=subprocess.TimeoutExpired("adb", 1)):
            self.assertIn("timed out", adb.connect("10.0.0.2"))


if __name__ == "__main__":
    unittest.main()
