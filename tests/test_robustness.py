"""Failure handling, odd file names and downloads. No device or network needed."""

import contextlib
import io
import json
import re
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

from droidbridge import acquire, cli, scan, webui  # noqa: E402
from droidbridge.core import Adb  # noqa: E402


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
