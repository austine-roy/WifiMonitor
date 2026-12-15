"""Unit tests for the rules engine, sleep analysis and alert lifecycle.  Run:  python3 -m unittest -v"""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from carehub.app import CareHub                     # noqa: E402
from carehub.config import load_config              # noqa: E402
from carehub.rules import RuleEngine, analyze_sleep  # noqa: E402

CFG = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tests", "demo-facility.json")
DAY = datetime(2026, 11, 30, 14, 0).timestamp()     # 14:00 – daytime
NIGHT = datetime(2026, 11, 30, 2, 0).timestamp()    # 02:00 – night


def reading(ts, **kw):
    r = {"room_id": "101", "ts": ts, "online": True, "present": True, "person_count": 1,
         "heart_bpm": 70.0, "breathing_bpm": 15.0, "heart_conf": 0.9, "breathing_conf": 0.9,
         "motion": 30.0, "fall": False, "distress": False, "sleeping_hint": None}
    r.update(kw)
    return r


def active(findings):
    return {f.kind: f.severity for f in findings if f.active}


class RulesTest(unittest.TestCase):
    def setUp(self):
        self.cfg = load_config(CFG, force_simulate=True)
        self.room = self.cfg.room("101")
        self.eng = RuleEngine(self.cfg)

    def run_series(self, start, secs, step=5, **kw):
        out = {}
        for i in range(0, secs + 1, step):
            out = active(self.eng.evaluate(self.room, reading(start + i, **kw), start + i))
        return out

    def test_normal_has_no_alerts(self):
        self.assertEqual(self.run_series(DAY, 600), {})

    def test_high_hr_needs_sustain(self):
        self.assertNotIn("hr_high", self.run_series(DAY, 30, heart_bpm=140))
        self.assertEqual(self.run_series(DAY + 31, 30, heart_bpm=140).get("hr_high"), "critical")

    def test_warning_level_hr(self):
        self.assertEqual(self.run_series(DAY, 130, heart_bpm=115).get("hr_high"), "warning")

    def test_low_confidence_ignored(self):
        self.assertNotIn("hr_high", self.run_series(DAY, 300, heart_bpm=150, heart_conf=0.2))

    def test_bradycardia(self):
        self.assertEqual(self.run_series(DAY, 60, heart_bpm=35).get("hr_low"), "critical")

    def test_apnea(self):
        res = self.run_series(NIGHT, 25, breathing_bpm=0.5, motion=0.5)
        self.assertEqual(res.get("apnea"), "critical")

    def test_tachypnea(self):
        self.assertEqual(self.run_series(DAY, 60, breathing_bpm=34).get("br_high"), "critical")

    def test_fall_event(self):
        res = active(self.eng.evaluate(self.room, reading(DAY, fall=True), DAY))
        self.assertEqual(res.get("fall"), "critical")

    def test_suspected_fall_heuristic(self):
        self.run_series(DAY, 60, motion=30)                   # walking around
        self.run_series(DAY + 65, 5, motion=85)               # sudden spike
        res = self.run_series(DAY + 75, 35, motion=1)         # then lying still
        self.assertEqual(res.get("suspected_fall"), "critical")

    def test_no_movement_after_fall(self):
        self.eng.evaluate(self.room, reading(DAY, fall=True, motion=1), DAY)
        res = self.run_series(DAY + 5, 125, motion=1)
        self.assertEqual(res.get("fall_no_movement"), "critical")

    def test_sitting_still_is_not_fall(self):
        self.assertNotIn("suspected_fall", self.run_series(DAY, 300, motion=1))

    def test_wandering_at_night(self):
        kw = dict(present=False, heart_bpm=None, breathing_bpm=None, motion=0)
        self.assertNotIn("out_of_room_night", self.run_series(NIGHT, 16 * 60, step=30, **kw))  # 101: 30 min
        self.room = self.cfg.room("103")                                                         # dementia: 15 min
        self.assertEqual(self.run_series(NIGHT, 16 * 60, step=30, **kw).get("out_of_room_night"), "warning")

    def test_offline(self):
        self.eng.evaluate(self.room, reading(DAY), DAY)
        res = self.run_series(DAY + 5, 125, online=False)
        self.assertIn("offline", res)

    def test_sleep_detected(self):
        self.run_series(NIGHT, 320, motion=1, breathing_bpm=13)
        self.assertTrue(self.eng.state["101"].sleeping)
        self.assertEqual(self.eng.state["101"].status, "asleep")

    def test_sleep_from_stillness_without_breathing(self):
        """ESP32 in RSSI mode: no breathing at all – 15 min of stillness in the room at night = asleep."""
        kw = dict(motion=1, heart_bpm=None, breathing_bpm=None, heart_conf=None, breathing_conf=None)
        self.run_series(NIGHT, 10 * 60, step=15, **kw)
        self.assertFalse(self.eng.state["101"].sleeping)
        self.run_series(NIGHT + 10 * 60 + 15, 6 * 60, step=15, **kw)
        self.assertTrue(self.eng.state["101"].sleeping)
        self.run_series(NIGHT + 17 * 60, 30, step=15, motion=40, heart_bpm=None, breathing_bpm=None)
        self.assertFalse(self.eng.state["101"].sleeping)

    def test_stillness_by_day_is_not_sleep_without_breathing(self):
        self.run_series(DAY, 20 * 60, step=15, motion=1, heart_bpm=None, breathing_bpm=None)
        self.assertFalse(self.eng.state["101"].sleeping)

    def test_two_people_pause_vitals(self):
        self.assertNotIn("hr_high", self.run_series(DAY, 200, heart_bpm=150, person_count=2))


class SleepTest(unittest.TestCase):
    def setUp(self):
        self.th = load_config(CFG).room("101").thresholds

    def night(self, asleep_frac=0.95, awakenings=0, apnea=0):
        rows, t, n = [], NIGHT, int(9 * 3600 / 15)
        for i in range(n):
            sl = i < n * asleep_frac
            if awakenings and i % (n // (awakenings + 1)) < 12 and i > 20:
                sl = False
            br = 0.5 if (apnea and sl and i % (n // max(apnea, 1)) == 0) else 14
            rows.append({"ts": t + i * 15, "online": 1, "present": 1, "sleeping": 1 if sl else 0,
                         "heart_bpm": 60, "breathing_bpm": br, "motion": 1 if sl else 30})
        return rows

    def test_good_night(self):
        r = analyze_sleep(self.night(), self.th, 15)
        self.assertFalse(r["poor"], r)
        self.assertGreater(r["score"], 70)

    def test_poor_night(self):
        r = analyze_sleep(self.night(asleep_frac=0.4, awakenings=10), self.th, 15)
        self.assertTrue(r["poor"], r)

    def test_movement_only_night(self):
        rows = [{"ts": NIGHT + i * 15, "online": 1, "present": 1, "sleeping": 1 if i > 40 else 0,
                 "heart_bpm": None, "breathing_bpm": None, "motion": 1} for i in range(int(8 * 3600 / 15))]
        r = analyze_sleep(rows, self.th, 15)
        self.assertEqual(r["sleep_method"], "movement")
        self.assertIsNone(r["apnea_per_hour"])
        self.assertEqual(r["status"], "ok")
        self.assertGreater(r["asleep_hours"], 7.5)

    def test_presence_unknown_is_not_poor_sleep(self):
        """Uncalibrated ESP32: presence None all night must not become 'only 0 h asleep'."""
        rows = [{"ts": NIGHT + i * 15, "online": 1, "present": None, "sleeping": 0,
                 "heart_bpm": None, "breathing_bpm": None, "motion": 0} for i in range(int(8 * 3600 / 15))]
        r = analyze_sleep(rows, self.th, 15)
        self.assertEqual(r["status"], "no_presence_data")
        self.assertFalse(r["poor"])

    def test_timing_and_restlessness(self):
        rows = []
        for i in range(int(8 * 3600 / 15)):
            sl = i >= 120                                   # awake in bed for 30 min first
            mo = 40 if (sl and i % 240 == 0) else (1 if sl else 20)   # a movement burst every hour
            rows.append({"ts": NIGHT + i * 15, "online": 1, "present": 1, "sleeping": 1 if sl else 0,
                         "heart_bpm": 58, "breathing_bpm": 13, "motion": mo})
        r = analyze_sleep(rows, self.th, 15)
        self.assertEqual(r["latency_min"], 30)
        self.assertEqual(r["sleep_onset_ts"], NIGHT + 120 * 15)
        self.assertAlmostEqual(r["longest_sleep_min"], 450, delta=1)
        self.assertAlmostEqual(r["movements_per_hour"], 1.0, delta=0.2)


class LifecycleTest(unittest.TestCase):
    def test_alert_open_upgrade_ack_resolve(self):
        with open(CFG) as f:
            raw = json.load(f)
        d = tempfile.mkdtemp()
        raw["server"]["database"] = os.path.join(d, "t.db")
        p = os.path.join(d, "facility.json")
        with open(p, "w") as f:
            json.dump(raw, f)
        hub = CareHub(p, simulate=True)
        room = hub.cfg.room("101")
        t = DAY
        for i in range(0, 130, 5):
            for f in hub.engine.evaluate(room, reading(t + i, heart_bpm=115), t + i):
                hub._handle(room, f, t + i)
        a = hub.store.find_active("101", "hr_high")
        self.assertEqual(a["severity"], "warning")
        for i in range(130, 200, 5):
            for f in hub.engine.evaluate(room, reading(t + i, heart_bpm=140), t + i):
                hub._handle(room, f, t + i)
        a = hub.store.find_active("101", "hr_high")
        self.assertEqual(a["severity"], "critical")
        hub.escalator.tick(a["opened_ts"] + 1)
        self.assertEqual(hub.store.get_alert(a["id"])["escalation_level"], 0)
        hub.store.ack_alert(a["id"], "nurse")
        hub.store.resolve_alert(a["id"], "nurse", "checked, resident anxious")
        self.assertIsNone(hub.store.find_active("101", "hr_high"))

    def test_warning_auto_clears(self):
        d = tempfile.mkdtemp()
        with open(CFG) as f:
            raw = json.load(f)
        raw["server"]["database"] = os.path.join(d, "t.db")
        p = os.path.join(d, "facility.json")
        with open(p, "w") as f:
            json.dump(raw, f)
        hub = CareHub(p, simulate=True)
        room = hub.cfg.room("101")
        for i in range(0, 130, 5):
            for f in hub.engine.evaluate(room, reading(DAY + i, heart_bpm=115), DAY + i):
                hub._handle(room, f, DAY + i)
        self.assertIsNotNone(hub.store.find_active("101", "hr_high"))
        for i in range(130, 260, 5):
            for f in hub.engine.evaluate(room, reading(DAY + i), DAY + i):
                hub._handle(room, f, DAY + i)
        self.assertIsNone(hub.store.find_active("101", "hr_high"))


if __name__ == "__main__":
    unittest.main()
