"""Change of resident: archive, family access ends, vacant rooms stay quiet, and NOTHING leaks to the next person."""
import json
import os
import sys
import tarfile
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from carehub import family as fam, residents             # noqa: E402
from carehub.fhir import build_bundle                    # noqa: E402
from carehub.report import build_report, build_resident_report   # noqa: E402
from carehub.rules import Finding                        # noqa: E402
from test_report import make_hub                         # noqa: E402

OLD = "KAMALA-SECRET"


class ResidentChangeTest(unittest.TestCase):
    def setUp(self):
        os.environ["CAREHUB_BACKUP_DIR"] = tempfile.mkdtemp()
        self.hub = make_hub()
        h, st, now = self.hub, self.hub.store, time.time()
        for i in range(48 * 6):                               # two days of Kamala's readings, every 10 min
            st.add_reading({"room_id": "101", "ts": now - 48 * 3600 + i * 600, "online": True, "present": True,
                            "heart_bpm": 72, "breathing_bpm": 14, "motion": 4, "sleeping": False})
        st.save_sleep_report("101", time.strftime("%Y-%m-%d", time.localtime(now - 86400)),
                             {"status": "ok", "asleep_hours": 6.0, "score": 80, "note": OLD,
                              "sleep_onset_ts": now - 30 * 3600, "final_wake_ts": now - 23 * 3600})
        self.alert = st.open_alert("101", "Kamala Devi", "fall", "critical", f"Fall {OLD}", None)
        st.add_note("101", "Priya", f"note about {OLD}")
        st.add_check("101", "Priya", "attention", f"check {OLD}")
        mid, code = fam.invite(st, "101", "Ravi", "son", "Sunita")
        self.member, self.fam_token = fam.claim(st, code)
        fam.post(st, "101", "family", "Ravi", f"message {OLD}", mid)

    def tearDown(self):
        os.environ.pop("CAREHUB_BACKUP_DIR", None)

    def test_move_out_archives_and_cleans_up(self):
        h = self.hub
        r = residents.move_out(h, h.cfg.room("101"), "moved", "Admin")
        self.assertEqual((r["alerts_closed"], r["family_access_removed"]), (1, 1))
        self.assertEqual(h.store.get_alert(self.alert)["status"], "resolved")
        self.assertIsNone(fam.member_for_session(h.store, self.fam_token))       # family signed out
        self.assertTrue(h.cfg.room("101").resident.get("vacant"))
        # the archive holds Kamala's records
        path = os.path.join(residents.archive_dir(h.cfg), r["archive"])
        self.assertEqual(oct(os.stat(path).st_mode & 0o777), "0o600")
        self.assertNotIn("Kamala", r["archive"])                                  # no names in file names
        with tarfile.open(path) as t:
            blob = {n: t.extractfile(n).read().decode() for n in t.getnames()}
        for f in ("alerts.json", "notes.json", "room_checks.json", "sleep_reports.json", "family_messages.json"):
            self.assertIn(OLD, blob[f], f)
        self.assertGreater(json.loads(blob["manifest.json"])["fhir_counts"]["heart_rate"], 20)
        # an empty room raises nothing (except "sensor offline")
        h._handle(h.cfg.room("101"), Finding("out_of_room_night", "warning", True, "out of room"), time.time())
        h._handle(h.cfg.room("101"), Finding("fall", "critical", True, "fall"), time.time())
        self.assertEqual([a for a in h.store.active_alerts() if a["room_id"] == "101"], [])

    def test_nothing_leaks_to_the_next_resident(self):
        h = self.hub
        residents.move_out(h, h.cfg.room("101"), "deceased", "Admin")
        time.sleep(0.01)
        residents.move_in(h, h.cfg.room("101"), {"name": "Mohan Rao", "age": 80}, "Admin")
        room = h.cfg.room("101")
        self.assertEqual(room.resident["name"], "Mohan Rao")
        st, since = h.store, 0
        views = {
            "history": st.history("101", since), "positions": st.positions("101", since),
            "alerts": st.alerts(since, "101", 1000), "notes": st.notes("101", since), "checks": st.checks("101", since),
            "sleep": st.sleep_reports("101", 100), "daily": st.daily("101", since), "hourly": st.hourly("101", since),
            "family": fam.messages(st, "101"), "family_members": fam.members(st, "101"),
            "last_check": st.last_checks().get("101"),
            "resident_report": build_resident_report(h, room, 30),
            "fhir": build_bundle(h, room, 30)[0],
            "handover": [x for x in build_report(h, None, 72)["residents"] if x["room"]["id"] == "101"],
            "vitals_summary": [v for v in st.vitals_summary(0) if v["room_id"] == "101"],
            "all_alerts": [a for a in st.alerts(0, None, 10000) if a["room_id"] == "101"],
            "all_notes": [n for n in st.notes(None, 0, 1000) if n["room_id"] == "101"],
            "all_sleep": [s for s in st.sleep_reports(None, 1000) if s["room_id"] == "101"],
            "family_unread": fam.unread_counts(st).get("101", 0),
        }
        for name, v in views.items():
            dump = json.dumps(v, default=str)
            self.assertNotIn(OLD, dump, f"{name} leaks the previous resident's data")
            self.assertNotIn("Kamala", dump, f"{name} mentions the previous resident")
        self.assertEqual(views["history"], [])
        self.assertEqual(views["vitals_summary"], [])
        self.assertFalse([e for e in views["fhir"]["entry"] if e["resource"]["resourceType"] == "Observation"])
        # the new resident's own data shows normally
        st.add_note("101", "Priya", "Mohan settled in well")
        self.assertEqual([n["text"] for n in st.notes("101", 0)], ["Mohan settled in well"])

    def test_old_room_without_records_and_api_roles(self):
        h = self.hub
        self.assertEqual(h.store.residencies("102"), [])                         # legacy room
        r = residents.move_out(h, h.cfg.room("102"), "hospital", "Admin")
        rows = h.store.residencies("102")
        self.assertEqual(rows[-1]["start_ts"], 0)                                 # stay recorded from the beginning
        self.assertEqual(rows[-1]["archive"], r["archive"])
        with self.assertRaises(ValueError):
            residents.move_in(h, h.cfg.room("102"), {"name": ""}, "Admin")


if __name__ == "__main__":
    unittest.main()
