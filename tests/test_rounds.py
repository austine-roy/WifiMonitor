"""Room checks (rounds): overdue logic around the night start, API rules, notes, handover."""
import json
import os
import sys
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from carehub import rounds                  # noqa: E402
from carehub.auth import hash_pin           # noqa: E402
from carehub.report import build_report     # noqa: E402
from carehub.server import make_handler     # noqa: E402
from test_report import make_hub            # noqa: E402


def ts(h, m=0, day=1):
    return datetime(2026, 12, day, h, m).timestamp()


class RoundsLogicTest(unittest.TestCase):
    def setUp(self):
        self.cfg = make_hub().cfg                 # night 21:30-06:30, rounds default 120 min at night, 0 by day

    def test_not_overdue_right_after_night_starts(self):
        st = rounds.status(self.cfg, None, ts(22, 0))
        self.assertTrue(st["night"])
        self.assertFalse(st["overdue"])           # night began 30 min ago
        self.assertTrue(rounds.status(self.cfg, None, ts(23, 45))["overdue"])   # 2 h 15 min without a check

    def test_check_resets_and_day_has_no_rounds(self):
        last = {"ts": ts(23, 0)}
        self.assertFalse(rounds.status(self.cfg, last, ts(23, 59))["overdue"])
        self.assertTrue(rounds.status(self.cfg, last, ts(1, 30, day=2))["overdue"])
        day = rounds.status(self.cfg, None, ts(14, 0))
        self.assertEqual((day["night"], day["interval_minutes"], day["overdue"]), (False, 0, False))

    def test_check_from_yesterday_counts_from_tonight(self):
        st = rounds.status(self.cfg, {"ts": ts(5, 0)}, ts(22, 30))     # this morning's check, now evening
        self.assertFalse(st["overdue"])
        self.assertAlmostEqual(st["due_ts"], ts(21, 30) + 7200, delta=1)


class RoundsApiTest(unittest.TestCase):
    def test_record_checks(self):
        hub = make_hub()
        hub.store.save_user("asha", "Asha", "nurse", "1", None, True, hash_pin("4821"))
        srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(hub))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        tok = hub.auth.login("asha", "4821")[0]

        def req(m, path, body=None):
            r = urllib.request.Request(base + path, method=m, data=json.dumps(body).encode() if body is not None else None,
                                       headers={"Content-Type": "application/json", "Cookie": "carehub_session=" + tok})
            try:
                with urllib.request.urlopen(r) as x:
                    return x.status, json.loads(x.read())
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read())
        try:
            self.assertEqual(req("POST", "/api/rooms/101/checks", {"outcome": "maybe"})[0], 400)
            self.assertEqual(req("POST", "/api/rooms/101/checks", {"outcome": "ok"})[0], 200)
            self.assertEqual(req("POST", "/api/rooms/102/checks", {"outcome": "attention", "note": "knee pain"})[0], 200)
            st, r = req("GET", "/api/rounds")
            self.assertEqual(r["rooms"]["101"]["last"]["by_name"], "Asha")
            self.assertEqual(r["rooms"]["102"]["last"]["outcome"], "attention")
            self.assertIn("knee pain", hub.store.notes("102", 0)[0]["text"])     # also a note for the next shift
            rep = build_report(hub, None, 12)
            r102 = next(x for x in rep["residents"] if x["room"]["id"] == "102")
            self.assertEqual(len(r102["checks"]), 1)
            self.assertIn("Room check found something – see notes", r102["flags"])
            for page in ("/check?room=101", "/labels", "/qr.js"):
                with urllib.request.urlopen(base + page) as x:
                    self.assertEqual(x.status, 200)
        finally:
            srv.shutdown()


if __name__ == "__main__":
    unittest.main()
