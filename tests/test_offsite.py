"""Encrypted off-site backups: format, tamper/truncation detection, WebDAV + folder targets, retention, restore."""
import base64
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from carehub import backup, offsite      # noqa: E402
from test_report import make_hub         # noqa: E402

PW = "correct horse battery staple"


class DavServer:
    """Minimal WebDAV (MKCOL/PUT/PROPFIND/DELETE) with Basic auth, like Nextcloud for these calls."""
    def __init__(self, user="nurse", pw="app-pass-123"):
        self.files, self.auth = {}, "Basic " + base64.b64encode(f"{user}:{pw}".encode()).decode()
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a): pass

            def _ok(self):
                if self.headers.get("Authorization") != outer.auth:
                    self.send_response(401); self.send_header("Content-Length", "0"); self.end_headers(); return False
                return True

            def do_MKCOL(self):
                if self._ok(): self.send_response(405 if outer.files is not None else 201); self.send_header("Content-Length", "0"); self.end_headers()

            def do_PUT(self):
                if not self._ok(): return
                outer.files[self.path.rsplit("/", 1)[-1]] = self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(201); self.send_header("Content-Length", "0"); self.end_headers()

            def do_DELETE(self):
                if not self._ok(): return
                outer.files.pop(self.path.rsplit("/", 1)[-1], None)
                self.send_response(204); self.end_headers()

            def do_PROPFIND(self):
                if not self._ok(): return
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                body = ('<?xml version="1.0"?><d:multistatus xmlns:d="DAV:"><d:response><d:href>/dav/backups/</d:href></d:response>'
                        + "".join(f"<d:response><d:href>/dav/backups/{n}</d:href></d:response>" for n in outer.files)
                        + "</d:multistatus>").encode()
                self.send_response(207); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}/dav/backups/"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()


@unittest.skipUnless(offsite.AVAILABLE, "cryptography not installed")
class OffsiteTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        os.environ.update({"CAREHUB_BACKUP_DIR": self.tmp, "CAREHUB_BACKUP_PASSPHRASE": PW,
                           "CAREHUB_OFFSITE_USER": "nurse", "CAREHUB_OFFSITE_PASSWORD": "app-pass-123"})

    def tearDown(self):
        for k in ("CAREHUB_BACKUP_DIR", "CAREHUB_BACKUP_PASSPHRASE", "CAREHUB_OFFSITE_USER", "CAREHUB_OFFSITE_PASSWORD"):
            os.environ.pop(k, None)

    def test_encrypt_round_trip_multi_chunk(self):
        src, enc, out = (os.path.join(self.tmp, n) for n in ("a", "a.enc", "a.out"))
        data = os.urandom(offsite.CHUNK * 2 + 1234)
        open(src, "wb").write(data)
        offsite.encrypt_file(src, enc, PW)
        blob = open(enc, "rb").read()
        self.assertNotIn(data[:64], blob)
        self.assertEqual(oct(os.stat(enc).st_mode & 0o777), "0o600")
        offsite.decrypt_file(enc, out, PW)
        self.assertEqual(open(out, "rb").read(), data)
        with self.assertRaises(ValueError):
            offsite.decrypt_file(enc, out, "wrong passphrase here")
        bad = bytearray(blob); bad[100] ^= 1                                   # tampered byte
        open(enc, "wb").write(bad)
        with self.assertRaises(ValueError):
            offsite.decrypt_file(enc, out, PW)
        cut = blob[:len(blob) - (len(blob) - 32) // 3]                         # chunks cut off at the end
        open(enc, "wb").write(cut)
        with self.assertRaises(ValueError):
            offsite.decrypt_file(enc, out, PW)
        with self.assertRaises(ValueError):
            offsite.encrypt_file(src, enc, "short")

    def test_webdav_and_folder_upload_prune_restore(self):
        dav, usb = DavServer(), tempfile.mkdtemp()
        hub = make_hub()
        hub.cfg.raw["server"]["offsite"] = {"webdav_url": dav.url, "dir": usb, "keep": 2}
        for i in range(3):
            dav.files[f"carehub-2026010{i + 1}-030000.tar.gz.enc"] = b"old"
        hub.store.add_note("101", "Priya", "in the off-site copy")
        b = backup.create_backup(hub, "test")
        res = offsite.copy_offsite(hub, os.path.join(self.tmp, b["name"]))
        self.assertTrue(all(r["ok"] for r in res), res)
        name = b["name"] + ".enc"
        self.assertEqual(sorted(dav.files), sorted(["carehub-20260103-030000.tar.gz.enc", name]))   # kept 2
        self.assertIn(name, os.listdir(usb))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, name)))         # no plaintext/enc left behind
        self.assertEqual(hub.health()["last_offsite_hours"], 0.0)
        # restore straight from the encrypted off-site copy
        enc = os.path.join(usb, name)
        hub.store._db.close()
        r = backup.restore(enc, hub.config_path, hub.cfg.database, PW)
        self.assertIn("carehub.db", r["restored"])
        import sqlite3
        self.assertIn("in the off-site copy", [x[0] for x in sqlite3.connect(hub.cfg.database).execute("SELECT text FROM care_notes")])

    def test_failures_are_reported(self):
        hub = make_hub()
        dav = DavServer(pw="other")                                             # wrong credentials -> 401
        hub.cfg.raw["server"]["offsite"] = {"webdav_url": dav.url, "dir": "/nonexistent/usb"}
        b = backup.create_backup(hub, "test")
        res = {r["target"]: r for r in offsite.copy_offsite(hub, os.path.join(self.tmp, b["name"]))}
        self.assertEqual(res["webdav"]["detail"], "HTTP 401")
        self.assertIn("mounted", res["folder"]["detail"])
        os.environ["CAREHUB_BACKUP_PASSPHRASE"] = ""
        res = offsite.copy_offsite(hub, os.path.join(self.tmp, b["name"]))
        self.assertTrue(all(not r["ok"] and "PASSPHRASE" in r["detail"] for r in res))


if __name__ == "__main__":
    unittest.main()
