"""Regression tests for the v1.6 security review."""
import http.client
import json
import os
import socket
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from carehub.app import CareHub                       # noqa: E402
from carehub.auth import hash_pin, valid_pin          # noqa: E402
from carehub.config import CORE_SECRETS, config_env, load_config   # noqa: E402
from carehub.esp32 import Esp32Hub                    # noqa: E402
from carehub.server import make_handler               # noqa: E402

CFG = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tests", "demo-facility.json")
ADMIN_TOKEN = "admin-token-for-tests-0123456789"
KIOSK_TOKEN = "kiosk-token-for-tests-0123456789"


class UnitSecurityTest(unittest.TestCase):
    def test_forged_node_ids_refused(self):
        h = Esp32Hub(0, os.devnull + "x")
        for bad in ("x');alert(1);//", "<img src=x onerror=alert(1)>", 'a"b', "a b"):
            h.ingest({"node": bad, "room": "101", "mode": "csi", "f": []}, "10.0.0.9")
        h.ingest({"node": "room101-a", "room": "101", "mode": "csi", "f": []}, "10.0.0.9")
        self.assertEqual(list(h.nodes), ["room101-a"])

    def test_room_ids_checked_in_config(self):
        raw = json.load(open(CFG))
        raw["rooms"][0]["id"] = '101"\r\nSet-Cookie: x=1'
        p = os.path.join(tempfile.mkdtemp(), "f.json")
        json.dump(raw, open(p, "w"))
        with self.assertRaises(ValueError):
            load_config(p)

    def test_config_cannot_read_core_secrets(self):
        os.environ["CAREHUB_ADMIN_TOKEN"] = ADMIN_TOKEN
        os.environ["HA_TOKEN"] = "ha-secret-value-123"
        try:
            self.assertIn("CAREHUB_ADMIN_TOKEN", CORE_SECRETS)
            self.assertEqual(config_env("CAREHUB_ADMIN_TOKEN"), "")
            self.assertEqual(config_env("../etc"), "")
            self.assertEqual(config_env("HA_TOKEN"), "ha-secret-value-123")
            from carehub.integrations import Integrations

            class FakeApp:                                   # render headers only, no network
                cfg = load_config(CFG)
            it = {"name": "x", "url": "http://127.0.0.1:9/", "headers": {"X-Leak": "env:CAREHUB_ADMIN_TOKEN"}}
            sent = {}

            def fake_urlopen(req, timeout=0):
                sent.update(dict(req.header_items()))
                raise OSError("stop")
            from unittest import mock
            with mock.patch("urllib.request.urlopen", fake_urlopen):
                ig = Integrations.__new__(Integrations)
                ig.app = FakeApp()
                ig.app.cfg.room = lambda rid: None
                ig.send(it, {}, "open", it["url"], None, retries=1)
            self.assertNotIn(ADMIN_TOKEN, json.dumps(sent))
        finally:
            os.environ.pop("CAREHUB_ADMIN_TOKEN", None)
            os.environ.pop("HA_TOKEN", None)

    def test_admin_passwords_are_longer(self):
        self.assertIsNone(valid_pin("4821"))                  # nurse PIN fine
        self.assertIsNotNone(valid_pin("4821", "admin"))
        self.assertIsNone(valid_pin("Head-4821", "admin"))


class HttpSecurityTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ["CAREHUB_ADMIN_TOKEN"] = ADMIN_TOKEN
        os.environ["CAREHUB_TOKEN"] = KIOSK_TOKEN
        d = tempfile.mkdtemp()
        raw = json.load(open(CFG))
        raw["server"].update({"database": os.path.join(d, "t.db"), "esp32_udp_port": 0})
        p = os.path.join(d, "facility.json")
        json.dump(raw, open(p, "w"))
        cls.hub = CareHub(p, simulate=True)
        cls.hub.store.save_user("nina", "Nina", "nurse", None, None, True, hash_pin("4821"))
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(cls.hub))
        cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.hub.stop()
        for k in ("CAREHUB_ADMIN_TOKEN", "CAREHUB_TOKEN"):
            os.environ.pop(k, None)

    def req(self, m, path, body=None, headers=None):
        r = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", method=m, headers=headers or {},
                                   data=json.dumps(body).encode() if body is not None else None)
        try:
            with urllib.request.urlopen(r) as x:
                return x.status, x.headers, x.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read()

    def test_token_in_query_string_not_accepted_for_people(self):
        self.assertEqual(self.req("GET", "/api/admin/users?token=" + ADMIN_TOKEN)[0], 401)
        self.assertEqual(self.req("GET", "/api/admin/users", headers={"Authorization": "Bearer " + ADMIN_TOKEN})[0], 200)

    def test_kiosk_token_becomes_httponly_cookie(self):
        st, h, _ = self.req("POST", "/api/kiosk", {"token": KIOSK_TOKEN}, {"Content-Type": "application/json"})
        self.assertEqual(st, 200)
        ck = h["Set-Cookie"]
        self.assertIn("HttpOnly", ck)
        self.assertIn("SameSite=Strict", ck)
        cookie = ck.split(";")[0]
        self.assertEqual(self.req("GET", "/api/rooms", headers={"Cookie": cookie})[0], 200)
        self.assertEqual(self.req("POST", "/api/kiosk", {"token": "wrong"})[0], 401)
        self.assertEqual(self.req("POST", "/api/kiosk", {"token": ADMIN_TOKEN})[0], 200)   # admin token is also a token
        st, h, _ = self.req("POST", "/api/kiosk", {"token": "nina-not-a-token"})
        self.assertEqual(st, 401)

    def test_negative_content_length_rejected(self):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        c.putrequest("POST", "/api/login")
        c.putheader("Content-Length", "-1")
        c.putheader("Content-Type", "application/json")
        c.endheaders()
        self.assertEqual(c.getresponse().status, 400)          # before the fix: thread blocked reading forever

    def test_errors_do_not_leak_internals(self):
        st, _, body = self.req("GET", "/api/rooms/101/history?hours=abc", headers={"Authorization": "Bearer " + ADMIN_TOKEN})
        self.assertNotIn(b"Traceback", body)
        self.assertNotIn(b"/Users/", body)

    def test_security_headers(self):
        st, h, _ = self.req("GET", "/login")
        self.assertEqual(h["X-Frame-Options"], "DENY")
        self.assertEqual(h["X-Content-Type-Options"], "nosniff")

    def test_idle_connection_closed(self):
        self.assertLessEqual(make_handler(self.hub).timeout, 120)


if __name__ == "__main__":
    unittest.main()


class WeakAdminPasswordTest(unittest.TestCase):
    """Admins created before the 8-character rule must change their password before using Admin."""
    def setUp(self):
        for k in ("CAREHUB_ADMIN_TOKEN", "CAREHUB_TOKEN"):
            os.environ.pop(k, None)
        d = tempfile.mkdtemp()
        raw = json.load(open(CFG))
        raw["server"].update({"database": os.path.join(d, "t.db"), "esp32_udp_port": 0, "show_staff_on_login": False})
        p = os.path.join(d, "facility.json")
        json.dump(raw, open(p, "w"))
        self.hub = CareHub(p, simulate=True)
        self.hub.store.save_user("old", "Old Admin", "admin", None, None, True, hash_pin("4821"))    # pre-rule
        self.hub.store.save_user("nina", "Nina", "nurse", None, None, True, hash_pin("4821"))
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.hub))
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.hub.stop()

    req = HttpSecurityTest.req

    def login(self, u, pw):
        st, h, b = self.req("POST", "/api/login", {"username": u, "pin": pw})
        return st, json.loads(b), {"Cookie": h["Set-Cookie"].split(";")[0]} if st == 200 else {}

    def test_short_admin_password_must_be_changed(self):
        st, d, ck = self.login("old", "4821")
        self.assertEqual(st, 200)
        self.assertTrue(d["change_password"])
        self.assertEqual(self.req("GET", "/api/rooms", headers=ck)[0], 200)          # alerts keep working
        st, _, body = self.req("GET", "/api/admin/users", headers=ck)
        self.assertEqual(st, 403)
        self.assertIn(b"change_password", body)
        self.assertEqual(self.req("POST", "/api/me/pin", {"old": "4821", "new": "short1"}, ck)[0], 400)
        self.assertEqual(self.req("POST", "/api/me/pin", {"old": "4821", "new": "Long-enough-1"}, ck)[0], 200)
        st, d, ck = self.login("old", "Long-enough-1")
        self.assertFalse(d["change_password"])
        self.assertEqual(self.req("GET", "/api/admin/users", headers=ck)[0], 200)

    def test_nurse_pin_unaffected(self):
        st, d, ck = self.login("nina", "4821")
        self.assertFalse(d["change_password"])

    def test_staff_names_only_for_signed_in_screens(self):
        st, _, body = self.req("GET", "/api/auth")
        self.assertEqual(json.loads(body)["staff"], [])
        self.assertEqual(self.req("GET", "/api/staff")[0], 401)
        st, d, ck = self.login("nina", "4821")
        st, _, body = self.req("GET", "/api/staff", headers=ck)
        self.assertEqual(sorted(x["username"] for x in json.loads(body)), ["nina", "old"])
