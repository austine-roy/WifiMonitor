"""Handover report, digest, notes, escalation reminders, health."""
import json
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from carehub.app import CareHub                       # noqa: E402
from carehub.report import build_report, build_resident_report, digest_text  # noqa: E402

CFG = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tests", "demo-facility.json")


def make_hub():
    d = tempfile.mkdtemp()
    with open(CFG) as f:
        raw = json.load(f)
    raw["server"]["database"] = os.path.join(d, "t.db")
    raw["server"]["esp32_udp_port"] = 0
    p = os.path.join(d, "facility.json")
    with open(p, "w") as f:
        json.dump(raw, f)
    return CareHub(p, simulate=True)


class ResidentReportTest(unittest.TestCase):
    def test_weekly_report_compares_periods(self):
        hub = make_hub()
        room = hub.cfg.room("101")
        now = time.time()
        for h in range(14 * 24):                     # two weeks, hourly; HR 12 bpm higher this week
            ts = now - (14 * 24 - h) * 3600 + 60
            this_week = ts >= now - 7 * 86400
            hub.store.add_reading({"room_id": "101", "ts": ts, "online": True, "present": True,
                                   "heart_bpm": 80 if this_week else 68, "breathing_bpm": 15,
                                   "motion": 5, "sleeping": False})
        for d in range(1, 15):                       # nights: 7 h last week, 4 h this week, more breathing pauses
            night = time.strftime("%Y-%m-%d", time.localtime(now - d * 86400))
            short = d <= 7
            hub.store.save_sleep_report("101", night, {
                "status": "ok", "score": 55 if short else 85, "asleep_hours": 4.0 if short else 7.0,
                "efficiency": 0.7, "wake_episodes": 3, "apnea_per_hour": 9.0 if short else 1.0,
                "movements_per_hour": 2.0, "latency_min": 15, "sleep_hr_avg": 60, "sleep_br_avg": 14,
                "poor": short})
        hub.store.open_alert("101", "Kamala Devi", "fall", "critical", "Fall detected", None)
        rep = build_resident_report(hub, room, 7)
        self.assertEqual(rep["sleep"]["asleep_hours"], 4.0)
        self.assertEqual(rep["prev_sleep"]["asleep_hours"], 7.0)
        self.assertAlmostEqual(rep["vitals"]["hr_avg"], 80, delta=0.5)
        self.assertAlmostEqual(rep["prev_vitals"]["hr_avg"], 68, delta=0.5)
        txt = " | ".join(o["text"] for o in rep["observations"])
        self.assertEqual(rep["observations"][0]["level"], "concern")
        self.assertIn("fall-related", txt)
        self.assertIn("Short sleep", txt)
        self.assertIn("3.0 h less", txt)
        self.assertIn("breathing pauses", txt)
        self.assertIn("heart rate up 12", txt)
        self.assertEqual(rep["alerts_by_kind"], {"Fall detected": 1})

    def test_esp32_room_hides_experimental_heart_rate(self):
        hub = make_hub()
        room = hub.cfg.room("101")
        room.source = "esp32"
        from carehub.esp32 import Esp32Hub
        hub.esp32 = hub.esp32 or Esp32Hub(0, os.path.join(os.path.dirname(hub.cfg.database), "cal.json"))
        now = time.time()
        for h in range(14 * 24):
            ts = now - (14 * 24 - h) * 3600 + 60
            hub.store.add_reading({"room_id": "101", "ts": ts, "online": True, "present": True,
                                   "heart_bpm": 95 if ts >= now - 7 * 86400 else 65, "breathing_bpm": 15,
                                   "motion": 5, "sleeping": False})
        rep = build_resident_report(hub, room, 7)
        self.assertFalse(rep["sensing"]["hr_reliable"])
        self.assertTrue(rep["sensing"]["notes"])
        self.assertNotIn("heart rate", " ".join(o["text"] for o in rep["observations"]).lower())

    def test_low_confidence_vitals_not_stored(self):
        from carehub.app import _trusted
        r = _trusted({"heart_bpm": 88, "heart_conf": 0.3, "breathing_bpm": 14, "breathing_conf": 0.8}, 0.5)
        self.assertIsNone(r["heart_bpm"])
        self.assertEqual(r["breathing_bpm"], 14)

    def test_quiet_week_is_good(self):
        hub = make_hub()
        rep = build_resident_report(hub, hub.cfg.room("102"), 7)
        levels = {o["level"] for o in rep["observations"]}
        self.assertNotIn("concern", levels)


class ReportTest(unittest.TestCase):
    def test_report_and_digest(self):
        hub = make_hub()
        hub.poll_once()
        a = hub.store.open_alert("206", "Krishnan Das", "fall", "critical", "Fall detected", None)
        hub.store.ack_alert(a, "Priya N")
        hub.store.add_note("206", "Priya N", "Bruise on left arm, doctor to review")
        hub.store.open_alert("104", "Joseph Fernandes", "apnea", "critical", "No breathing", 0)
        rep = build_report(hub, None, 12)
        self.assertEqual(rep["totals"]["residents"], 12)
        self.assertEqual(rep["totals"]["critical"], 2)
        self.assertEqual(rep["totals"]["unresolved"], 2)
        top = [r["room"]["id"] for r in rep["residents"][:2]]
        self.assertEqual(sorted(top), ["104", "206"])                 # critical rooms first
        r206 = next(r for r in rep["residents"] if r["room"]["id"] == "206")
        self.assertEqual(r206["notes"][0]["text"], "Bruise on left arm, doctor to review")
        self.assertEqual(len(build_report(hub, "2", 12)["residents"]), 6)
        txt = digest_text(rep)
        self.assertIn("2 critical", txt)
        self.assertIn("Room 206", txt)

    def test_repeat_reminder_for_unacknowledged_critical(self):
        hub = make_hub()
        sent = []
        hub.notifier.dispatch = lambda a, level, tier: sent.append(level)
        aid = hub.store.open_alert("101", "Kamala Devi", "fall", "critical", "Fall", None)
        t0 = hub.store.get_alert(aid)["opened_ts"]
        hub.escalator.tick(t0 + 1)          # tier 0
        hub.escalator.tick(t0 + 130)        # tier 1 (120 s)
        hub.escalator.tick(t0 + 310)        # tier 2 (300 s)
        self.assertEqual(sent, [0, 1, 2])
        hub.escalator.tick(t0 + 400)        # < 300 s since last tier: nothing
        hub.escalator.tick(t0 + 620)        # reminder repeats last tier
        hub.escalator.tick(t0 + 930)
        self.assertEqual(sent, [0, 1, 2, 2, 2])
        hub.store.ack_alert(aid, "x")
        hub.escalator.tick(t0 + 1300)
        self.assertEqual(len(sent), 5)

    def test_activity_zones_and_heatmap(self):
        hub = make_hub()
        room = hub.cfg.room("101")
        t0 = time.time() - 3600
        for i in range(40):                          # 40 samples x 15 s in bed, then 20 in the chair, 10 out
            hub.store.add_position("101", t0 + i * 15, 0.85, 1.35, "lying", "bed", "inferred")
        for i in range(40, 60):
            hub.store.add_position("101", t0 + i * 15, 2.3, 2.55, "sitting", "chair", "sensor")
        for i in range(60, 70):
            hub.store.add_position("101", t0 + i * 15, None, None, None, "out", None)
        a = hub.activity(room, 24)
        self.assertEqual(a["zones"]["bed"], 600)
        self.assertEqual(a["zones"]["chair"], 300)
        self.assertEqual(a["zones"]["out"], 150)
        self.assertEqual(sum(a["heat"]["counts"]), 60)
        self.assertAlmostEqual(a["measured_ratio"], 20 / 60, places=2)

    def test_health(self):
        hub = make_hub()
        h = hub.health()
        self.assertTrue(h["ok"])
        hub.poll_once()
        self.assertTrue(hub.health()["ok"])
        hub.last_poll_ts = time.time() - 600
        self.assertFalse(hub.health()["ok"])


if __name__ == "__main__":
    unittest.main()
