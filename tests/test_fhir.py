"""FHIR R4 export: structure, codes/units, references, ESP32 heart rate policy, stable ids, transaction form.
(Full schema validation against HL7 models was done with fhir.resources – see CHANGELOG; not a runtime dependency.)"""
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from carehub.fhir import build_bundle    # noqa: E402
from test_report import make_hub         # noqa: E402


def seed(hub, room="101", hours=48):
    now = time.time()
    for i in range(hours * 4):
        hub.store.add_reading({"room_id": room, "ts": now - hours * 3600 + i * 900, "online": True, "present": True,
                               "heart_bpm": 70 + i % 5, "breathing_bpm": 15, "motion": 3, "sleeping": False})
    hub.store.save_sleep_report(room, time.strftime("%Y-%m-%d", time.localtime(now - 86400)), {
        "status": "ok", "asleep_hours": 6.5, "score": 80, "wake_episodes": 2, "apnea_per_hour": 1.0,
        "sleep_onset_ts": now - 30 * 3600, "final_wake_ts": now - 22 * 3600, "sleep_method": "breathing"})


def by_code(b, code):
    return [e["resource"] for e in b["entry"] if e["resource"].get("code", {}).get("coding", [{}])[0].get("code") == code]


class FhirTest(unittest.TestCase):
    def test_bundle_contents(self):
        hub = make_hub()
        seed(hub)
        b, counts = build_bundle(hub, hub.cfg.room("101"), 7)
        self.assertEqual((b["resourceType"], b["type"]), ("Bundle", "collection"))
        types = [e["resource"]["resourceType"] for e in b["entry"]]
        self.assertEqual(types[:2], ["Patient", "Device"])
        self.assertIn("Condition", types)
        p = b["entry"][0]["resource"]
        self.assertEqual(p["name"][0], {"use": "usual", "text": "Kamala Devi", "family": "Devi", "given": ["Kamala"]})
        hr, br, sl = by_code(b, "8867-4"), by_code(b, "9279-1"), by_code(b, "93832-4")
        self.assertGreaterEqual(len(hr), 47)
        self.assertEqual(len(hr), len(br))
        self.assertEqual(len(sl), 1)
        self.assertEqual(hr[0]["valueQuantity"]["code"], "/min")
        self.assertEqual(hr[0]["category"][0]["coding"][0]["code"], "vital-signs")
        self.assertEqual(sl[0]["valueQuantity"], {"value": 6.5, "unit": "h", "system": "http://unitsofmeasure.org", "code": "h"})
        self.assertTrue(hr[0]["effectivePeriod"]["start"].endswith(":00:00" + hr[0]["effectivePeriod"]["start"][-6:]))  # whole local hours
        urls = {e["fullUrl"] for e in b["entry"]}
        for e in b["entry"]:
            for k in ("subject", "device"):
                if k in e["resource"]:
                    self.assertIn(e["resource"][k]["reference"], urls)
        self.assertIn("Not a medical device", b["entry"][1]["resource"]["note"][0]["text"])
        self.assertEqual(counts["sleep"], 1)

    def test_esp32_heart_rate_left_out_unless_asked(self):
        hub = make_hub()
        room = hub.cfg.room("101")
        room.source = "esp32"
        seed(hub)
        b, c = build_bundle(hub, room, 7)
        self.assertEqual(by_code(b, "8867-4"), [])
        self.assertGreater(len(by_code(b, "9279-1")), 0)
        self.assertIn("experimental", b["entry"][1]["resource"]["note"][0]["text"])
        b2, c2 = build_bundle(hub, room, 7, experimental=True)
        self.assertGreater(len(by_code(b2, "8867-4")), 0)

    def test_transaction_and_stable_ids(self):
        hub = make_hub()
        seed(hub, hours=6)
        b1, _ = build_bundle(hub, hub.cfg.room("101"), 7, "transaction")
        b2, _ = build_bundle(hub, hub.cfg.room("101"), 7, "transaction")
        self.assertTrue(all(e["request"]["method"] == "POST" and e["request"]["url"] == e["resource"]["resourceType"]
                            for e in b1["entry"]))
        self.assertEqual([e["fullUrl"] for e in b1["entry"]], [e["fullUrl"] for e in b2["entry"]])   # same data, same ids

    def test_empty_room_still_valid_bundle(self):
        hub = make_hub()
        b, c = build_bundle(hub, hub.cfg.room("102"), 7)
        self.assertEqual([e["resource"]["resourceType"] for e in b["entry"]][:2], ["Patient", "Device"])
        self.assertEqual(c["heart_rate"] + c["respiratory_rate"] + c["sleep"], 0)


if __name__ == "__main__":
    unittest.main()
