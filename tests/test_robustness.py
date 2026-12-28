"""Failure handling, odd file names and downloads. No device or network needed."""

import contextlib
import io
import json
import re
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.request
import zipfile
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from urllib.error import HTTPError
from urllib.parse import quote, unquote

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from droidbridge import acquire, apps, cli, mirror, scan, webui  # noqa: E402
from droidbridge.core import Adb, Device  # noqa: E402


def run_cli(*argv):
    out, code = io.StringIO(), 0
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        try:
            cli.main(list(argv))
        except SystemExit as e:
            code = e.code
    return code, out.getvalue()


class EncodingTests(unittest.TestCase):
    def test_adb_output_is_utf8_in_any_locale(self):
        name = "\u5199\u771f\u010d.jpg"  # its UTF-8 bytes are not valid cp1252
        code = f"import sys; sys.stdout.buffer.write({name!a}.encode('utf-8') + b'\\xff')"
        self.assertEqual(Adb(sys.executable).run("-c", code).stdout, name + "\ufffd")


class InstallTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.apk = Path(tmp.name, "a.apk")
        self.apk.write_bytes(b"x")
        self.gone = str(Path(tmp.name, "gone.apk"))
        self.adb = mock.Mock()
        self.adb.wait_online.return_value = "device"
        tooling = SimpleNamespace(adb=self.adb)
        p = mock.patch.object(cli, "bootstrap", return_value=tooling)
        p.start()
        self.addCleanup(p.stop)

    def result(self, code, out):
        self.adb.run.return_value = SimpleNamespace(returncode=code, stdout=out, stderr="")

    def test_exit_codes(self):
        for argv in (["install", str(self.apk)], ["uninstall", "a.b"]):
            with self.subTest(argv[0]):
                self.result(0, "Success")
                self.assertEqual(run_cli(*argv, "--serial", "S")[0], 0)
                self.result(1, "Failure [X]")
                code, out = run_cli(*argv, "--serial", "S")
                self.assertEqual(code, 1)
                self.assertIn("Failure [X]", out)

    def test_missing_split_installs_nothing(self):
        code, out = run_cli("install", str(self.apk), self.gone, "--serial", "S")
        self.assertEqual(code, 1)
        self.assertIn("gone.apk", out)
        self.adb.run.assert_not_called()


class DeviceAddressTests(unittest.TestCase):
    CELL = "9: ccmni2    inet 100.64.0.20/8 scope global ccmni2"
    HOTSPOT = "12: ap0    inet 10.42.0.46/24 brd 10.42.0.255 scope global ap0"
    WIFI = "20: wlan0    inet 192.168.1.7/24 brd 192.168.1.255 scope global wlan0"
    LO = "1: lo    inet 127.0.0.1/8 scope host lo"

    def pick(self, *lines, pc="172.16.0.2"):
        adb = Adb("adb")
        with mock.patch.object(adb, "shell", return_value="\n".join(lines) + "\n"), \
                mock.patch.object(scan, "primary_ipv4", return_value=pc):
            return adb.device_ip("S")

    def test_mobile_data_is_never_used(self):
        self.assertIsNone(self.pick(self.LO, self.CELL))
        self.assertEqual(self.pick(self.LO, self.CELL, self.HOTSPOT), "10.42.0.46")
        self.assertEqual(self.pick(self.LO, self.CELL, self.WIFI), "192.168.1.7")

    def test_prefers_the_network_this_computer_is_on(self):
        self.assertEqual(self.pick(self.HOTSPOT, self.WIFI), "192.168.1.7")
        self.assertEqual(self.pick(self.HOTSPOT, self.WIFI, pc="10.42.0.214"), "10.42.0.46")
        self.assertEqual(self.pick(self.WIFI, pc=None), "192.168.1.7")


@mock.patch("droidbridge.core.time.sleep", mock.Mock())
@mock.patch("droidbridge.core.log", mock.Mock())
class AuthorizationTests(unittest.TestCase):
    TARGET = "10.0.0.2:5555"

    def connect(self, reply, *states):
        adb = Adb("adb")
        seq = [[Device(self.TARGET, s)] if s else [] for s in states]
        with mock.patch.object(adb, "run", return_value=SimpleNamespace(stdout=reply, stderr="")), \
                mock.patch.object(adb, "devices", side_effect=seq):
            return adb.connect("10.0.0.2")

    def test_waits_until_allowed(self):
        for reply in ("failed to authenticate to 10.0.0.2:5555", "already connected to 10.0.0.2:5555"):
            with self.subTest(reply):
                self.assertEqual(self.connect(reply, "unauthorized", "offline", "device"),
                                 "connected to 10.0.0.2:5555")

    def test_gives_up_with_advice(self):
        adb = Adb("adb")
        with mock.patch.object(adb, "devices", return_value=[Device("S", "unauthorized")]):
            self.assertEqual(adb.wait_online("S", timeout=0), "unauthorized")
        out = self.connect("failed to authenticate to 10.0.0.2:5555", "")
        self.assertIn("accept the debugging prompt", out)


class UnusableDeviceTests(unittest.TestCase):
    def run_with(self, *argv, state="device", **attrs):
        adb = mock.Mock(**attrs)
        adb.wait_online.return_value = state
        tooling = SimpleNamespace(adb=adb, scrcpy_path="x", env={})
        with mock.patch.object(cli, "bootstrap", return_value=tooling):
            return run_cli(*argv)

    def test_missing_or_unauthorized_serial_is_an_error(self):
        for state, text in (("", "not connected"), ("unauthorized", "unauthorized")):
            for cmd in (["apps"], ["mirror"], ["uninstall", "a.b"]):
                with self.subTest(cmd=cmd, state=state):
                    code, out = self.run_with(*cmd, "--serial", "S", state=state)
                    self.assertEqual(code, 1)
                    self.assertIn(text, out)

    def test_waits_when_no_serial_is_given(self):
        lists = [[Device("S", "unauthorized")], [Device("S", "device")]]
        adb = mock.Mock()
        adb.devices.side_effect = lists
        self.assertEqual(cli.pick_serial(adb), "S")
        adb.wait_online.assert_called_once_with("S")

    def test_package_list_errors(self):
        def packages(stdout):
            adb = mock.Mock()
            adb.run.return_value = SimpleNamespace(returncode=1, stdout=stdout, stderr="device offline")
            return apps.list_packages(adb, "S")
        with self.assertRaisesRegex(RuntimeError, "device offline"):
            packages("")
        self.assertEqual(packages("package:a.b\n"), ["a.b"])  # partial errors keep the list

    def test_scrcpy_that_dies_is_reported(self):
        def start(code, wait):
            return subprocess.Popen([sys.executable, "-c",
                                     f"import sys,time; time.sleep({wait}); sys.exit({code})"])
        self.assertIsNone(mirror.start_error(start(0, 0), 20))
        alive = start(0, 30)
        self.assertIsNone(mirror.start_error(alive, 0.2))
        alive.kill()
        alive.wait()
        with mock.patch.object(cli, "launch_scrcpy", return_value=start(3, 0)), \
                mock.patch.object(cli, "start_error", side_effect=lambda p: mirror.start_error(p, 20)):
            code, out = self.run_with("mirror", "--serial", "S")
        self.assertEqual(code, 1)
        self.assertIn("exit code 3", out)
        self.assertNotIn("launched", out)


class ScanTests(unittest.TestCase):
    def test_bad_subnet_is_a_clean_error(self):
        for bad in ("nonsense", "fd00::/64"):
            with self.subTest(bad), mock.patch.object(cli, "bootstrap") as boot:
                code, out = run_cli("scan", "--subnet", bad)
                self.assertEqual(code, 1)
                self.assertIn("invalid --subnet", out)
                boot.assert_not_called()

    def test_hosts_sorted_numerically_and_ipv6_allowed(self):
        with mock.patch.object(scan, "port_open", return_value=True):
            v4 = scan.scan_subnet(scan.parse_subnet("10.0.0.0/28"), quiet=True)
            v6 = scan.scan_subnet(scan.parse_subnet("fd00::/126"), quiet=True)
        self.assertEqual(v4[0], "10.0.0.1")
        self.assertEqual(v4[-1], "10.0.0.14")
        self.assertIn("fd00::1", v6)


class DownloadTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.archive = self.dir / "tools.zip"
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("adb", "x")
        self.good = buf.getvalue()

    def fetch(self, body, length):
        resp = io.BytesIO(body)
        resp.headers = Message()
        resp.headers["Content-Length"] = str(length)
        with mock.patch.object(urllib.request, "urlopen", return_value=resp) as urlopen, \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            acquire._fetch("https://example.invalid/tools.zip", self.archive)
        return urlopen.called

    def test_cut_off_download_leaves_nothing_behind(self):
        with self.assertRaises(SystemExit):
            self.fetch(self.good[:20], len(self.good))
        self.assertEqual(list(self.dir.iterdir()), [])

    def test_damaged_archive_is_replaced_and_good_one_reused(self):
        self.archive.write_bytes(self.good[:20])
        self.assertTrue(self.fetch(self.good, len(self.good)))
        self.assertEqual(self.archive.read_bytes(), self.good)
        self.assertFalse(self.fetch(b"", 0))


class PanelTests(unittest.TestCase):
    def setUp(self):
        self.adb = mock.Mock()
        self.adb.read_error.return_value = None
        self.adb.exec_out.return_value = b"DATA"
        ctx = mock.patch.object(webui, "CTX", webui.Context(self.adb, "x", {}), create=True)
        ctx.start()
        self.addCleanup(ctx.stop)
        self.httpd = webui.PanelServer(("127.0.0.1", 0), webui.Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.port = self.httpd.server_address[1]

    def open(self, path, data=None):
        return urllib.request.urlopen(f"http://127.0.0.1:{self.port}{path}", data, timeout=10)

    def test_download_keeps_any_file_name(self):
        for name in ("plain.jpg", "\u5199\u771f.jpg", 'a"b\r\nX: y.txt'):
            with self.subTest(name), self.open("/api/file?serial=S&download=1&path="
                                               + quote("/sdcard/" + name)) as r:
                self.assertEqual(r.read(), b"DATA")
                self.assertIsNone(r.headers["X"])
                sent = r.headers["Content-Disposition"].split("filename*=UTF-8''")[1]
                self.assertEqual(unquote(sent), name)

    def test_unreadable_file_is_an_error(self):
        self.adb.read_error.return_value = "cannot read it"
        with self.assertRaises(HTTPError) as cm:
            self.open("/api/file?serial=S&download=1&path=/sdcard/gone")
        with cm.exception as e:
            self.assertEqual(e.code, 404)
            self.assertEqual(json.load(e)["error"], "cannot read it")
        self.adb.exec_out.assert_not_called()

    def test_bad_subnet_is_a_client_error(self):
        with self.assertRaises(HTTPError) as cm:
            self.open("/api/scan", b'{"subnet":"nonsense"}')
        with cm.exception as e:
            self.assertEqual(e.code, 400)

    def test_port_in_use_is_refused(self):
        with contextlib.redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit):
            webui.serve(self.adb, "x", {}, port=self.port, open_browser=False)
        self.assertIn("--port", err.getvalue())

    def test_device_names_are_escaped(self):
        # Values the device controls must go through esc(), never into inline handlers.
        self.assertEqual(re.findall(r'onclick="[^"]*\$\{', webui.INDEX_HTML), [])
        for raw in ("${e.name}", "${p}", "${d.serial}", "${d.model", "${d.android", "${d.state}"):
            self.assertNotIn(raw, webui.INDEX_HTML)


if __name__ == "__main__":
    unittest.main()
