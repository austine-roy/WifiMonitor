"""Repositioning reminders (pressure-sore prevention)."""
import json
import os
import sys
import threading
import time
import unittest
import urllib.request
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from carehub.auth import hash_pin            # noqa: E402
from carehub.server import make_handler      # noqa: E402
from test_report import make_hub             # noqa: E402
from test_rules import NIGHT, reading        # noqa: E402


class RepositionTest(unittest.TestCase):
    def setUp(self):
        self.hub = make_hub()
        self.room = self.hub.cfg.room("101")
        self.room.thresholds["reposition_minutes"] = 120

    def run_still(self, start, minutes, motion=2, **kw):
        found = {}
        for i in range(0, minutes * 60 + 1, 60):
            fs = self.hub.engine.evaluate(self.room, reading(start + i, motion=motion, breathing_bpm=13, **kw), start + i)
            found = {f.kind: f for f in fs if f.active}
        return found

    def test_due_after_interval_not_before(self):
        self.assertNotIn("reposition_due", self.run_still(NIGHT, 119))
        f = self.run_still(NIGHT + 119 * 60 + 60, 2)
        self.assertIn("reposition_due", f)
        self.assertIn("Not repositioned for 2 h", f["reposition_due"].message)

    def test_own_movement_or_leaving_resets(self):
        self.run_still(NIGHT, 100)
        self.run_still(NIGHT + 100 * 60 + 60, 0, motion=40)            # turned over by themselves
        self.assertNotIn("reposition_due", self.run_still(NIGHT + 101 * 60 + 60, 100))
        self.run_still(NIGHT + 300 * 60, 0, present=False, motion=0)     # out of the room
        self.assertNotIn("reposition_due", self.run_still(NIGHT + 301 * 60, 60))

    def test_off_means_never(self):
        self.room.thresholds["reposition_minutes"] = 0
        self.assertNotIn("reposition_due", self.run_still(NIGHT, 600))

    def test_staff_record_closes_alert_and_restarts_clock(self):
        h = self.hub
        h.store.save_user("asha", "Asha", "nurse", None, None, True, hash_pin("4821"))
        start = time.time() - 3 * 3600
        for i in range(0, 3 * 3600, 60):
            for f in h.engine.evaluate(self.room, reading(start + i, motion=2, breathing_bpm=13), start + i):
                h._handle(self.room, f, start + i)
        self.assertIsNotNone(h.store.find_active("101", "reposition_due"))
        view = h.room_view(self.room)
        self.assertLess(view["reposition"]["due_ts"], time.time())          # overdue
        srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(h))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            tok = h.auth.login("asha", "4821")[0]
            r = urllib.request.Request(f"http://127.0.0.1:{srv.server_address[1]}/api/rooms/101/checks", method="POST",
                                       data=json.dumps({"outcome": "repositioned"}).encode(),
                                       headers={"Content-Type": "application/json", "Cookie": "carehub_session=" + tok})
            self.assertEqual(urllib.request.urlopen(r).status, 200)
        finally:
            srv.shutdown()
        self.assertIsNone(h.store.find_active("101", "reposition_due"))
        due = h.room_view(self.room)["reposition"]["due_ts"]
        self.assertAlmostEqual(due - time.time(), 120 * 60, delta=5)          # new countdown: 2 h
        self.assertEqual(h.store.checks("101", 0)[0]["outcome"], "repositioned")


if __name__ == "__main__":
    unittest.main()
