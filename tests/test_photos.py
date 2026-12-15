"""Resident photos: staff-only, validated, owner-only on disk, tied to the stay, archived on move-out."""
import base64
import json
import os
import sys
import tarfile
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from carehub import family as fam, photos, residents   # noqa: E402
from carehub.auth import hash_pin                       # noqa: E402
from carehub.server import WEB, make_handler            # noqa: E402
from test_report import make_hub                        # noqa: E402

JPEG = b"\xff\xd8\xff\xe0" + b"\x00\x10JFIF" + os.urandom(2000) + b"\xff\xd9"


class PhotoTest(unittest.TestCase):
    def setUp(self):
        os.environ["CAREHUB_BACKUP_DIR"] = tempfile.mkdtemp()
        self.hub = make_hub()
        self.hub.store.save_user("nina", "Nina", "nurse", None, None, True, hash_pin("4821"))
        self.hub.store.save_user("sr", "Sunita", "senior", None, None, True, hash_pin("4821"))
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.hub))
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.ck = {u: "carehub_session=" + self.hub.auth.login(u, "4821")[0] for u in ("nina", "sr")}

    def tearDown(self):
        self.srv.shutdown()
        os.environ.pop("CAREHUB_BACKUP_DIR", None)

    def req(self, m, path, body=None, ck=None):
        r = urllib.request.Request(self.base + path, method=m, data=json.dumps(body).encode() if body is not None else None,
                                   headers={"Content-Type": "application/json", **({"Cookie": ck} if ck else {})})
        try:
            with urllib.request.urlopen(r) as x:
                return x.status, x.read(), x.headers
        except urllib.error.HTTPError as e:
            return e.code, e.read(), e.headers

    def put(self, data, who="sr"):
        return self.req("PUT", "/api/rooms/101/photo", {"jpeg": "data:image/jpeg;base64," + base64.b64encode(data).decode()}, self.ck[who])[0]

    def test_roles_and_access(self):
        self.assertEqual(self.put(JPEG, "nina"), 403)                     # nurses can't change photos
        self.assertEqual(self.put(JPEG), 200)
        st, body, h = self.req("GET", "/api/rooms/101/photo", ck=self.ck["nina"])
        self.assertEqual((st, body, h["Content-Type"]), (200, JPEG, "image/jpeg"))
        self.assertEqual(h["X-Content-Type-Options"], "nosniff")
        self.assertEqual(self.req("GET", "/api/rooms/101/photo")[0], 401)   # not signed in
        code = fam.invite(self.hub.store, "101", "Ravi", "son", "x")[1]
        tok = fam.claim(self.hub.store, code)[1]
        self.assertEqual(self.req("GET", "/api/rooms/101/photo", ck="carehub_family=" + tok)[0], 401)
        self.assertIsNotNone(self.hub.room_view(self.hub.cfg.room("101"))["photo"])
        self.assertEqual(self.req("DELETE", "/api/rooms/101/photo", ck=self.ck["sr"])[0], 200)
        self.assertEqual(self.req("GET", "/api/rooms/101/photo", ck=self.ck["nina"])[0], 404)

    def test_validation_and_storage(self):
        self.assertEqual(self.put(b"\x89PNG\r\n\x1a\n" + b"x" * 100), 400)               # not a JPEG
        self.assertEqual(self.put(b"\xff\xd8\xff" + b"x" * 400_000 + b"\xff\xd9"), 400)   # too big
        self.assertEqual(self.req("PUT", "/api/rooms/101/photo", {"jpeg": "%%%not base64"}, self.ck["sr"])[0], 400)
        self.assertEqual(self.put(JPEG), 200)
        p = photos.path(self.hub, "101")
        self.assertFalse(os.path.abspath(p).startswith(WEB))                             # never in the public folder
        self.assertEqual(oct(os.stat(p).st_mode & 0o777), "0o600")

    def test_new_resident_does_not_inherit_and_archive_keeps_it(self):
        self.assertEqual(self.put(JPEG), 200)
        out = residents.move_out(self.hub, self.hub.cfg.room("101"), "moved", "Admin")
        residents.move_in(self.hub, self.hub.cfg.room("101"), {"name": "Mohan"}, "Admin")
        self.assertEqual(self.req("GET", "/api/rooms/101/photo", ck=self.ck["nina"])[0], 404)
        with tarfile.open(os.path.join(residents.archive_dir(self.hub.cfg), out["archive"])) as t:
            self.assertEqual(t.extractfile("photo.jpg").read(), JPEG)


if __name__ == "__main__":
    unittest.main()
