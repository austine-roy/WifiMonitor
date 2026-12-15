"""Hourly roll-up: vitals_summary must equal a brute-force aggregate over raw readings (partial hours, move-ins)."""
import os
import random
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from carehub.store import Store       # noqa: E402


def brute(rows, since):
    out = {}
    for r in rows:
        if r["ts"] < since:
            continue
        o = out.setdefault(r["room_id"], {"hr": [], "br": [], "mo": [], "pres": 0, "onl": 0, "n": 0})
        o["n"] += 1
        o["pres"] += 1 if r["present"] else 0
        o["onl"] += 1 if r["online"] else 0
        for k, key in (("hr", "heart_bpm"), ("br", "breathing_bpm"), ("mo", "motion")):
            if r[key] is not None:
                o[k].append(r[key])
    return out


class RollupTest(unittest.TestCase):
    def setUp(self):
        self.st = Store(os.path.join(tempfile.mkdtemp(), "r.db"))
        rnd, now = random.Random(7), time.time()
        self.rows = []
        for room in ("101", "102", "103"):
            for i in range(600):                                # ~50 h at 5 min, random gaps and missing values
                ts = now - 50 * 3600 + i * 300 + rnd.uniform(0, 200)
                r = {"room_id": room, "ts": ts, "online": rnd.random() > .05, "present": rnd.random() > .2,
                     "heart_bpm": None if rnd.random() < .3 else rnd.uniform(50, 110),
                     "breathing_bpm": None if rnd.random() < .3 else rnd.uniform(8, 25),
                     "motion": None if rnd.random() < .1 else rnd.uniform(0, 60), "sleeping": False}
                self.rows.append(r)
                self.st.add_reading(r)

    def check(self, since):
        got = {v["room_id"]: v for v in self.st.vitals_summary(since)}
        exp = brute(self.rows, since)
        for k, room in [(k, v) for k, v in self.st.room_since.items()]:
            exp[k] = brute([r for r in self.rows if r["room_id"] == k], max(since, room)).get(k)
        exp = {k: v for k, v in exp.items() if v}
        self.assertEqual(sorted(got), sorted(exp))
        for room, e in exp.items():
            g = got[room]
            self.assertEqual(g["samples"], e["n"])
            for key, vals in (("hr", e["hr"]), ("br", e["br"]), ("motion", e["mo"])):
                if vals:
                    self.assertAlmostEqual(g[key + "_avg"], sum(vals) / len(vals), places=6)
            for key, vals in (("hr", e["hr"]), ("br", e["br"])):
                if vals:
                    self.assertAlmostEqual(g[key + "_min"], min(vals), places=6)
                    self.assertAlmostEqual(g[key + "_max"], max(vals), places=6)
            self.assertAlmostEqual(g["presence_ratio"], e["pres"] / e["n"], places=6)
            self.assertAlmostEqual(g["uptime_ratio"], e["onl"] / e["n"], places=6)

    def test_matches_raw_for_awkward_windows(self):
        now = time.time()
        for hours in (0.4, 1, 1.75, 12, 24.33, 49.9, 100):     # starts mid-hour and on whole hours
            self.check(now - hours * 3600)
        self.check(int((now - 7 * 3600) // 3600) * 3600)          # exactly on an hour boundary

    def test_move_in_mid_hour_respected(self):
        now = time.time()
        self.st.room_since["102"] = now - 5.5 * 3600              # new resident 5 h 30 min ago
        self.check(now - 24 * 3600)

    def test_backfill_for_existing_databases(self):
        path = os.path.join(tempfile.mkdtemp(), "old.db")
        st = Store(path)
        for r in self.rows:
            st.add_reading(r)
        st._x("DELETE FROM readings_hourly")                     # as if the db predates the roll-up
        st2 = Store(path)
        a = {v["room_id"]: v["samples"] for v in st2.vitals_summary(0)}
        self.assertEqual(a, {"101": 600, "102": 600, "103": 600})


if __name__ == "__main__":
    unittest.main()
