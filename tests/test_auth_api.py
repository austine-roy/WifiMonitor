"""Accounts, roles, sessions and HTTP API integration.  python3 -m unittest -v"""
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from carehub.app import CareHub                      # noqa: E402
from carehub.auth import hash_pin, valid_pin, verify_pin  # noqa: E402
from carehub.server import make_handler              # noqa: E402

CFG = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tests", "demo-facility.json")


class PinTest(unittest.TestCase):
    def test_hash_roundtrip(self):
        h = hash_pin("4821")
        self.assertTrue(verify_pin("4821", h))
        self.assertFalse(verify_pin("4822", h))
        self.assertNotEqual(h, hash_pin("4821"))           # salted

    def test_weak_pins(self):
        self.assertIsNotNone(valid_pin("12"))
        self.assertIsNotNone(valid_pin("1111"))
        self.assertIsNotNone(valid_pin("1234"))
        self.assertIsNone(valid_pin("4821"))


class ApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        for k in ("CAREHUB_TOKEN", "CAREHUB_ADMIN_TOKEN", "CAREHUB_INGEST_TOKEN"):
            os.environ.pop(k, None)
        d = tempfile.mkdtemp()
        with open(CFG) as f:
            raw = json.load(f)
        raw["server"]["database"] = os.path.join(d, "t.db")
        raw["server"]["esp32_udp_port"] = 0
        cls.cfgp = os.path.join(d, "facility.json")
        with open(cls.cfgp, "w") as f:
            json.dump(raw, f)
        cls.hub = CareHub(cls.cfgp, simulate=True)
        cls.hub.poll_once()
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(cls.hub))
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.hub.stop()
        os.environ.pop("CAREHUB_TOKEN", None)

    def req(self, m, path, body=None, token=None, cookie=None):
        r = urllib.request.Request(self.base + path, method=m,
                                   data=json.dumps(body).encode() if body is not None else None,
                                   headers={"Content-Type": "application/json"})
        if token:
            r.add_header("Authorization", "Bearer " + token)
        if cookie:
            r.add_header("Cookie", cookie)
        try:
            with urllib.request.urlopen(r) as resp:
                return resp.status, json.loads(resp.read() or b"{}"), resp.headers
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}"), e.headers

    def test_flow(self):
        # 1. setup mode: open, everyone admin
        st, a, _ = self.req("GET", "/api/auth")
        self.assertTrue(a["setup_mode"])
        self.assertEqual(self.req("GET", "/api/rooms")[0], 200)
        self.assertEqual(self.req("PUT", "/api/admin/users/boss", {"name": "Head Admin", "role": "admin"})[0], 400)  # PIN needed
        self.assertEqual(self.req("PUT", "/api/admin/users/boss", {"name": "Head Admin", "role": "admin", "pin": "1111"})[0], 400)
        self.assertEqual(self.req("PUT", "/api/admin/users/boss", {"name": "Head Admin", "role": "admin", "pin": "7392"})[0], 400)  # admin: 8+
        self.assertEqual(self.req("PUT", "/api/admin/users/boss", {"name": "Head Admin", "role": "admin", "pin": "Head-7392"})[0], 200)

        # 2. now locked
        self.assertEqual(self.req("GET", "/api/rooms")[0], 401)
        self.assertEqual(self.req("GET", "/health")[0], 200)          # liveness stays public
        st, d, h = self.req("POST", "/api/login", {"username": "boss", "pin": "Head-7392"})
        self.assertEqual(st, 200)
        cookie = h["Set-Cookie"].split(";")[0]
        self.assertIn("HttpOnly", h["Set-Cookie"])
        self.assertEqual(self.req("GET", "/api/rooms", cookie=cookie)[0], 200)
        self.assertEqual(self.req("GET", "/api/rooms", token=d["token"])[0], 200)
        self.assertEqual(self.req("PUT", "/api/admin/users/priya", {"name": "Priya N", "role": "nurse", "pin": "5820"},
                                  cookie=cookie)[0], 200)

        # 3. nurse role: monitor yes, admin no, ack records her name
        st, d2, h2 = self.req("POST", "/api/login", {"username": "Priya", "pin": "5820"})
        nurse = h2["Set-Cookie"].split(";")[0]
        self.assertEqual(self.req("GET", "/api/admin/config", cookie=nurse)[0], 403)
        self.assertEqual(self.req("POST", "/api/simulate", {"room": "101", "scenario": "fall"}, cookie=nurse)[0], 403)
        aid = self.hub.store.open_alert("101", "Kamala Devi", "fall", "critical", "Fall detected", None)
        st, a, _ = self.req("POST", f"/api/alerts/{aid}/ack", {"by": "Someone Else"}, cookie=nurse)
        self.assertEqual((st, a["acked_by"]), (200, "Priya N"))

        # 4. shared kiosk token: must identify with username + PIN
        os.environ["CAREHUB_TOKEN"] = "kiosk-token-xyz"
        st, me, _ = self.req("GET", "/api/me", token="kiosk-token-xyz")
        self.assertEqual(me["kind"], "token")
        self.assertEqual(self.req("POST", f"/api/alerts/{aid}/resolve", {"note": "ok"}, token="kiosk-token-xyz")[0], 428)
        self.assertEqual(self.req("POST", f"/api/alerts/{aid}/resolve", {"note": "ok", "username": "priya", "pin": "0000"},
                                  token="kiosk-token-xyz")[0], 403)
        st, a, _ = self.req("POST", f"/api/alerts/{aid}/resolve", {"note": "helped up", "username": "priya", "pin": "5820"},
                            token="kiosk-token-xyz")
        self.assertEqual((st, a["resolved_by"]), (200, "Priya N"))
        self.assertEqual(self.req("GET", "/api/admin/config", token="kiosk-token-xyz")[0], 403)

        # 5. lockout after 5 wrong PINs
        for _ in range(5):
            self.req("POST", "/api/login", {"username": "priya", "pin": "9999"})
        st, d, _ = self.req("POST", "/api/login", {"username": "priya", "pin": "5820"})
        self.assertEqual(st, 401)
        self.assertIn("Too many", d["error"])

        # 6. cannot remove the last admin; logout kills the session
        self.assertEqual(self.req("PUT", "/api/admin/users/boss", {"name": "Head Admin", "role": "nurse"}, cookie=cookie)[0], 400)
        self.assertEqual(self.req("POST", "/api/logout", cookie=cookie)[0], 200)
        self.assertEqual(self.req("GET", "/api/rooms", cookie=cookie)[0], 401)

        # 7. audit names real people
        acts = {(x["actor"], x["action"]) for x in self.hub.store.audit_log()}
        self.assertIn(("Priya N", "alert_resolve"), acts)
        self.assertIn(("Head Admin", "save_user"), acts)


if __name__ == "__main__":
    unittest.main()
