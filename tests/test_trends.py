"""Long-term trends: weekly aggregates, slow-change detection against the resident's own baseline."""
import os
import sys
import time
import unittest
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from carehub import trends                         # noqa: E402
from carehub.report import build_resident_report   # noqa: E402
from test_report import make_hub                   # noqa: E402


def fill(store, room, weeks=12, activity=lambda wk: 10.0, night_hr=lambda wk: 60.0, in_room=lambda wk: 0.6, sleep=lambda wk: 7.0):
    """Hourly roll-up rows (as if sensors reported every 15 s) + nightly sleep reports. The functions get the
    calendar-week index counted from the oldest week (Monday-based, like trends.weekly)."""
    now = time.time()
    start = now - weeks * 7 * 86400
    first_monday = (datetime.fromtimestamp(start) - timedelta(days=datetime.fromtimestamp(start).weekday())).date()
    last_wk = (datetime.fromtimestamp(now).date() - first_monday).days // 7
    cal = lambda dt: (dt.date() - first_monday).days // 7
    # callers think in "weeks before the end": shift so that the last 4 calendar weeks are indexes >= weeks - 4
    shift = weeks - 1 - last_wk
    rows = []
    for h in range(weeks * 7 * 24):
        ts = int((start + h * 3600) // 3600) * 3600
        wk = cal(datetime.fromtimestamp(ts)) + shift
        local_h = datetime.fromtimestamp(ts).hour
        hr = night_hr(wk) if local_h < 5 else 75.0
        n = 240
        rows.append((room, ts, n, hr * n, n, hr - 5, hr + 5, 15.0 * n, n, 12, 18, activity(wk) * n, n,
                     int(in_room(wk) * n), n))
    store._db.executemany("INSERT OR REPLACE INTO readings_hourly VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    for d in range(weeks * 7):
        nd = datetime.fromtimestamp(start) + timedelta(days=d)
        store.save_sleep_report(room, nd.strftime("%Y-%m-%d"), {"status": "ok", "asleep_hours": sleep(cal(nd) + shift), "score": 80})


class TrendsTest(unittest.TestCase):
    def setUp(self):
        self.hub = make_hub()

    def test_gradual_decline_is_found(self):
        st = self.hub.store
        # weeks 0-7 normal, last 4 weeks: 30 % less activity, 1.5 h less sleep, resting HR +8, more time in room
        fill(st, "101", activity=lambda w: 10.0 if w < 8 else 7.0, sleep=lambda w: 7.0 if w < 8 else 5.5,
             night_hr=lambda w: 60.0 if w < 8 else 68.0, in_room=lambda w: 0.55 if w < 8 else 0.75)
        w = trends.weekly(st, "101", 13)
        self.assertGreaterEqual(len(w), 12)
        ch = {c["metric"]: c for c in trends.slow_changes(w)}
        self.assertEqual(set(ch), {"activity", "sleep", "night_hr", "in_room"})
        self.assertIn("dropped 30%", ch["activity"]["text"])
        self.assertEqual(ch["sleep"]["level"], "concern")
        self.assertAlmostEqual(ch["night_hr"]["recent"], 68, delta=0.6)
        # it reaches the resident report and the analytics overview
        rep = build_resident_report(self.hub, self.hub.cfg.room("101"), 7)
        self.assertTrue(any("📉 Activity has slowly dropped" in o["text"] for o in rep["observations"]))
        self.assertEqual([x["room_id"] for x in trends.overview(self.hub)], ["101"])

    def test_stable_resident_stays_quiet(self):
        fill(self.hub.store, "102", activity=lambda w: 10.0 + (0.6 if w % 2 else -0.6))   # normal week-to-week noise
        self.assertEqual(trends.slow_changes(trends.weekly(self.hub.store, "102", 13)), [])

    def test_too_little_history_says_nothing(self):
        fill(self.hub.store, "103", weeks=5, activity=lambda w: 10.0 if w < 2 else 3.0)
        self.assertEqual(trends.slow_changes(trends.weekly(self.hub.store, "103", 13)), [])

    def test_new_resident_does_not_inherit_old_trend(self):
        st = self.hub.store
        fill(st, "104", activity=lambda w: 10.0 if w < 8 else 6.0)
        st.residency_start("104", "New Person")
        self.assertEqual(trends.weekly(st, "104", 13), [])


if __name__ == "__main__":
    unittest.main()
