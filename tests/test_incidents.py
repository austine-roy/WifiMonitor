"""Incident reports: pre-fill, editing rules, submit/review workflow and roles, handover, falls patterns, scoping."""
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import datetime
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from carehub import incidents as inc, residents    # noqa: E402
from carehub.auth import hash_pin                  # noqa: E402
from carehub.report import build_report            # noqa: E402
from carehub.server import make_handler            # noqa: E402
from test_report import make_hub                   # noqa: E402

COMPLETE = {"event": {"description": "Found on the floor by the bed", "witnessed": "no", "location": "bed"},
            "injuries": {"none": True, "head_injury": False, "conscious": True},
            "actions": {"hospital": False}, "causes": {"list": ["Getting up at night / toileting"]}}


class IncidentTest(unittest.TestCase):
    def setUp(self):
        os.environ["CAREHUB_BACKUP_DIR"] = tempfile.mkdtemp()
        self.hub = make_hub()
        st, now = self.hub.store, time.time()
        for i in range(120):                                  # readings around the fall: HR 70 before, 95 after
            ts = now - 1800 + i * 30
            st.add_reading({"room_id": "101", "ts": ts, "online": True, "present": True, "motion": 3, "sleeping": False,
                            "heart_bpm": 70 if ts < now - 300 else 95, "breathing_bpm": 15})
        st.add_position("101", now - 310, 1.0, 1.0, "fallen", "floor", "sensor")
        st.add_position("101", now - 320, 1.0, 1.0, "standing", "bathroom", "sensor")
        self.aid = st.open_alert("101", "Kamala Devi", "fall", "critical", "Fall detected by room sensor", None)
        st._x("UPDATE alerts SET opened_ts=? WHERE id=?", (now - 300, self.aid))
        st.ack_alert(self.aid, "Priya")
        st._x("UPDATE alerts SET acked_ts=? WHERE id=?", (now - 230, self.aid))
        st.resolve_alert(self.aid, "Priya", "Helped up – no injury")

    def tearDown(self):
        os.environ.pop("CAREHUB_BACKUP_DIR", None)

    def test_prefill_and_one_report_per_alert(self):
        h = self.hub
        a = h.store.get_alert(self.aid)
        iid = inc.create(h, h.cfg.room("101"), a, "Priya")
        self.assertEqual(inc.create(h, h.cfg.room("101"), a, "Priya"), iid)
        d = inc.get(h.store, iid)["data"]
        self.assertEqual(d["event"]["kind"], "fall")
        self.assertEqual(d["auto"]["response_secs"], 70)
        self.assertEqual(d["auto"]["acknowledged_by"], "Priya")
        self.assertEqual(d["auto"]["closed_note"], "Helped up – no injury")
        self.assertEqual(d["auto"]["sensor_posture"], "fallen")
        self.assertAlmostEqual(d["auto"]["vitals_30min_before"]["heart_bpm"], 70, delta=1)
        self.assertAlmostEqual(d["auto"]["vitals_30min_after"]["heart_bpm"], 95, delta=1)
        self.assertEqual(d["event"]["position_found"], "floor")

    def test_edit_rules_submit_and_review(self):
        h = self.hub
        iid = inc.create(h, h.cfg.room("101"), h.store.get_alert(self.aid), "Priya")
        it = inc.get(h.store, iid)
        inc.update(h.store, it, {"auto": {"response_secs": 1}, "event": {"kind": "nonsense"}})
        it = inc.get(h.store, iid)
        self.assertEqual(it["data"]["auto"]["response_secs"], 70)          # what CareHub recorded can't be edited
        self.assertEqual(it["data"]["event"]["kind"], "fall")
        with self.assertRaises(ValueError) as e:
            inc.submit(h.store, it, "Priya")
        self.assertIn("What happened", str(e.exception))
        inc.update(h.store, it, COMPLETE)
        it = inc.get(h.store, iid)
        self.assertEqual(inc.missing(it["data"]), [])
        with self.assertRaises(ValueError):
            inc.review(h.store, it, "Sunita", "ok")                       # not submitted yet
        inc.submit(h.store, it, "Priya")
        inc.review(h.store, inc.get(h.store, iid), "Sunita", "Risk assessment updated, night light fitted")
        it = inc.get(h.store, iid)
        self.assertEqual((it["status"], it["reviewed_by"]), ("reviewed", "Sunita"))
        with self.assertRaises(ValueError):
            inc.update(h.store, it, {"event": {"description": "changed later"}})

    def test_handover_flag_and_falls_summary(self):
        h = self.hub
        iid = inc.create(h, h.cfg.room("101"), h.store.get_alert(self.aid), "Priya")
        r101 = next(x for x in build_report(h, None, 12)["residents"] if x["room"]["id"] == "101")
        self.assertTrue(any("Incident report not finished" in f for f in r101["flags"]))
        inc.update(h.store, inc.get(h.store, iid), COMPLETE)
        second = inc.create(h, h.cfg.room("101"), None, "Priya")
        inc.update(h.store, inc.get(h.store, second), {"event": {"kind": "fall", "location": "bathroom"}})
        f = inc.falls_summary(h, 90)
        self.assertEqual(f["total"], 2)
        self.assertEqual([x["room_id"] for x in f["repeat_fallers"]], ["101"])
        self.assertEqual(f["by_place"], {"bed": 1, "bathroom": 1})
        self.assertEqual(sum(f["by_hour"]), 2)
        self.assertEqual(f["by_hour"][datetime.fromtimestamp(time.time() - 300).hour] >= 1, True)

    def test_next_resident_does_not_see_old_incidents_but_archive_does(self):
        h = self.hub
        inc.create(h, h.cfg.room("101"), h.store.get_alert(self.aid), "Priya")
        out = residents.move_out(h, h.cfg.room("101"), "moved", "Admin")
        residents.move_in(h, h.cfg.room("101"), {"name": "Mohan"}, "Admin")
        self.assertEqual(inc.listing(h.store, "101"), [])
        self.assertEqual(inc.falls_summary(h)["total"], 0)
        import tarfile
        with tarfile.open(os.path.join(residents.archive_dir(h.cfg), out["archive"])) as t:
            self.assertEqual(len(json.loads(t.extractfile("incidents.json").read())), 1)

    def test_api_roles(self):
        h = self.hub
        h.store.save_user("nina", "Nina", "nurse", None, None, True, hash_pin("4821"))
        h.store.save_user("sr", "Sunita", "senior", None, None, True, hash_pin("4821"))
        srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(h))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        ck = {u: "carehub_session=" + h.auth.login(u, "4821")[0] for u in ("nina", "sr")}

        def req(m, path, body=None, who="nina"):
            r = urllib.request.Request(base + path, method=m, data=json.dumps(body).encode() if body is not None else None,
                                       headers={"Content-Type": "application/json", "Cookie": ck[who]})
            try:
                with urllib.request.urlopen(r) as x:
                    return x.status, json.loads(x.read())
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read())
        try:
            st, d = req("POST", "/api/incidents", {"alert_id": self.aid})
            iid = d["id"]
            self.assertEqual(req("GET", f"/api/incidents/{iid}")[1]["data"]["auto"]["acknowledged_by"], "Priya")
            self.assertEqual(req("POST", f"/api/incidents/{iid}/submit", {})[0], 400)          # incomplete
            self.assertEqual(req("POST", f"/api/incidents/{iid}/submit", {"data": COMPLETE})[0], 200)
            self.assertEqual(req("POST", f"/api/incidents/{iid}/review", {"comment": "x"})[0], 403)   # nurse
            self.assertEqual(req("POST", f"/api/incidents/{iid}/review", {"comment": "ok"}, "sr")[0], 200)
            self.assertEqual(req("GET", "/api/incidents?room=101")[1][0]["status"], "reviewed")
            with urllib.request.urlopen(base + "/incident") as x:
                self.assertEqual(x.status, 200)
        finally:
            srv.shutdown()


if __name__ == "__main__":
    unittest.main()
