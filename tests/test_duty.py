"""On-duty shifts: start/end/switch, 14 h auto-end, @duty escalation recipients, API rules, handover listing."""
import json
import os
import sys
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from carehub.auth import hash_pin          # noqa: E402
from carehub.report import build_report    # noqa: E402
from carehub.server import make_handler    # noqa: E402
from test_report import make_hub           # noqa: E402


class DutyTest(unittest.TestCase):
    def setUp(self):
        self.hub = make_hub()
        s = self.hub.store
        s.save_user("asha", "Asha", "nurse", "1", "+911111111111", True, hash_pin("4821"))
        s.save_user("ben", "Ben", "senior", None, "+912222222222", True, hash_pin("4821"))
        s.save_user("cara", "Cara", "nurse", "2", None, True, hash_pin("4821"))       # no phone

    def test_start_switch_end_and_auto_end(self):
        s = self.hub.store
        s.duty_start("asha", "1")
        s.duty_start("asha", "2")                                   # switching floor = one open shift
        self.assertEqual([(d["username"], d["floor"]) for d in s.on_duty()], [("asha", "2")])
        self.assertTrue(s.duty_end("asha"))
        self.assertFalse(s.duty_end("asha"))
        self.assertEqual(s.on_duty(), [])
        s.duty_start("ben", None)
        s._x("UPDATE duty SET start_ts=? WHERE username='ben'", (time.time() - 15 * 3600,))   # forgot to end
        self.assertEqual(s.on_duty(), [])
        ben = [x for x in s.duty_history(time.time() - 20 * 3600) if x["username"] == "ben"][0]
        self.assertEqual(ben["ended_by"], "auto (14 h)")
        self.assertAlmostEqual(ben["end_ts"] - ben["start_ts"], 14 * 3600, delta=1)

    def test_disabled_staff_not_on_duty(self):
        s = self.hub.store
        s.duty_start("cara", "2")
        s.save_user("cara", "Cara", "nurse", "2", None, False, None)
        self.assertEqual(s.on_duty(), [])

    def test_duty_recipients(self):
        s, n = self.hub.store, self.hub.notifier
        a = {"room_id": "201"}                                      # floor 2
        self.assertEqual(n.recipients(a, ["@duty"]), [])            # nobody on shift
        s.duty_start("asha", "1")
        s.duty_start("ben", None)                                   # all floors
        s.duty_start("cara", "2")                                   # on floor 2 but no phone
        got = n.recipients(a, ["@duty"])
        self.assertEqual([x[0] for x in got], ["duty:ben"])         # floor-2-capable with a phone
        self.assertEqual(got[0][1]["phone"], "+912222222222")
        s.duty_end("ben")
        self.assertEqual([x[0] for x in n.recipients(a, ["@duty"])], ["duty:asha"])   # nobody local: anyone on duty

    def test_api_and_handover(self):
        hub = self.hub
        srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(hub))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"

        def req(m, path, body=None, ck=None):
            r = urllib.request.Request(base + path, method=m, headers={"Content-Type": "application/json", **({"Cookie": ck} if ck else {})},
                                       data=json.dumps(body).encode() if body is not None else None)
            try:
                with urllib.request.urlopen(r) as x:
                    return x.status, json.loads(x.read() or b"{}"), x.headers
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read() or b"{}"), e.headers
        try:
            st, d, h = req("POST", "/api/login", {"username": "asha", "pin": "4821"})
            ck = h["Set-Cookie"].split(";")[0]
            self.assertEqual(req("POST", "/api/duty/start", {"floor": "9"}, ck)[0], 400)      # unknown floor
            self.assertEqual(req("POST", "/api/duty/start", {"floor": "1"}, ck)[0], 200)
            st, d, _ = req("GET", "/api/duty", ck=ck)
            self.assertEqual([(x["name"], x["floor"]) for x in d["on_duty"]], [("Asha", "1")])
            self.assertEqual(req("POST", "/api/duty/end", {}, ck)[1]["ended"], True)
            rep = build_report(hub, None, 12)
            self.assertEqual([(x["name"], x["floor"]) for x in rep["shifts"]], [("Asha", "1")])
            self.assertEqual(build_report(hub, "2", 12)["shifts"], [])                     # floor view filters
        finally:
            srv.shutdown()


if __name__ == "__main__":
    unittest.main()
