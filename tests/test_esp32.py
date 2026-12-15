"""ESP32 CSI pipeline tests with synthetic signals.  python3 -m unittest -v"""
import math
import os
import random
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from carehub.config import load_config   # noqa: E402
from carehub.esp32 import Esp32Hub       # noqa: E402

CFG = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tests", "demo-facility.json")


class Esp32Test(unittest.TestCase):
    def setUp(self):
        self.room = load_config(CFG).room("101")
        self.room.esp32 = {}

    def feed(self, hub, start, secs, br_hz=0.25, hr_hz=1.2, move=0.0, present=True, seed=1, t_off=0, node="n1"):
        rng = random.Random(seed)
        frames = []
        for i in range(int(secs * 20)):
            t = t_off + i / 20.0
            g = []
            for k in range(8):
                v = 40 + 2 * k + rng.gauss(0, 0.25)
                if present:
                    v += (1.5 + 0.2 * k) * math.sin(2 * math.pi * br_hz * t) + 0.25 * math.sin(2 * math.pi * hr_hz * t + k)
                    v += rng.gauss(0, move)
                g.append(round(v, 2))
            frames.append([int(t * 1000), -50] + g)
        for j in range(0, len(frames), 10):
            last = frames[min(j + 9, len(frames) - 1)][0] / 1000
            hub.ingest({"node": node, "room": "101", "mode": "csi", "f": frames[j:j + 10]}, "", now=start + last)

    def read_at(self, hub, ts):
        real = time.time
        time.time = lambda: ts
        try:
            return hub.read(self.room)
        finally:
            time.time = real

    def hub(self):
        h = Esp32Hub(calib_path=os.devnull + "x")
        h.calib = {}
        return h

    def test_breathing_and_heart(self):
        h, s = self.hub(), time.time() - 100
        self.feed(h, s, 65)
        r = self.read_at(h, s + 65)
        self.assertTrue(r["present"])
        self.assertAlmostEqual(r["breathing_bpm"], 15, delta=1.5)
        self.assertAlmostEqual(r["heart_bpm"], 72, delta=4)

    def test_vitals_reject_gaps_and_incomplete_frames(self):
        h = self.hub()
        self.feed(h, 0, 45)
        frames = list(h.nodes["n1"].frames)
        for sample in ([], frames[:200], frames[:300] + frames[400:],
                       frames[:-1] + [(45, -50, [])]):
            self.assertEqual(h._vitals(sample, "csi"), {})
        self.assertEqual(h._vitals(frames, "rssi"), {})

    def test_one_oscillating_group_is_insufficient(self):
        frames = [(i / 20, -50, [100 + 10 * math.sin(i * .08)] + [100] * 7)
                  for i in range(900)]
        self.assertNotIn("breathing_bpm", Esp32Hub._vitals(frames, "csi"))

    def test_no_cached_vitals_after_data_dropout(self):
        h = self.hub()
        self.feed(h, 0, 45)
        self.assertIsNotNone(self.read_at(h, 45)["heart_bpm"])
        stale = self.read_at(h, 49)
        self.assertIsNone(stale["heart_bpm"])
        self.assertIsNone(stale["breathing_bpm"])

    def test_slow_breathing(self):
        h, s = self.hub(), time.time() - 100
        self.feed(h, s, 65, br_hz=0.15, hr_hz=0.9)
        self.assertAlmostEqual(self.read_at(h, s + 65)["breathing_bpm"], 9, delta=1.5)

    def test_empty_room_no_fake_vitals(self):
        h, s = self.hub(), time.time() - 100
        self.feed(h, s, 65, present=False)
        r = self.read_at(h, s + 65)
        self.assertIsNone(r["breathing_bpm"])
        self.assertNotEqual(r["present"], True)

    def test_walking_is_motion(self):
        h, s = self.hub(), time.time() - 100
        self.feed(h, s, 65, move=3)
        self.assertGreater(self.read_at(h, s + 65)["motion"], 30)

    def test_calibrated_motion_rejects_common_gain_but_tracks_shape(self):
        h = self.hub()
        h.calib = {"101": {"nodes": {"n1": {"motion": 28, "mean": [100]*8, "std": [30]*8}}}}
        for moving in (False, True, False):
            start = h.nodes["n1"].frames[-1][0] + .05 if h.nodes else 1000
            frames = []
            for i in range(100):
                gain = 100 + 12 * (-1)**i
                shift = 0.08 * math.sin(i * .28) if moving else 0
                groups = [gain * (1 + (-1)**k * shift) for k in range(8)]
                frames.append([int(round(start * 1000)) + i * 50, -40, *groups])
            h.ingest({"node": "n1", "room": "101", "mode": "csi", "f": frames}, now=start+4.95)
            score = self.read_at(h, start+5)["motion"]
            if moving:
                self.assertGreater(score, 25)
            else:
                self.assertLess(score, 8)

    def test_offline_when_silent(self):
        h, s = self.hub(), time.time() - 200
        self.feed(h, s, 30)
        self.assertFalse(self.read_at(h, s + 60)["online"])

    # ---- several nodes in one room (v1.6) ----
    def test_two_nodes_fused(self):
        h, s = self.hub(), time.time() - 100
        self.feed(h, s, 65, node="n1", seed=1)
        self.feed(h, s, 65, node="n2", seed=2)
        r = self.read_at(h, s + 65)
        self.assertEqual(r["nodes_used"], 2)
        self.assertTrue(r["present"])
        self.assertAlmostEqual(r["breathing_bpm"], 15, delta=1.5)

    def test_commands_go_to_reported_ip(self):
        """Behind Docker Desktop / NAT the UDP source is a proxy; send to the IP the node reports."""
        h = self.hub()
        sent = []

        class Sock:
            def sendto(self, data, addr):
                sent.append(addr)
        h.sock = Sock()
        h.ingest({"node": "n9", "room": "101", "mode": "csi", "stat": {"ip": "192.168.1.50"}, "f": []}, "172.17.0.1")
        self.assertTrue(h.send_cmd("n9", "identify"))
        self.assertEqual(sent[-1], ("192.168.1.50", 5601))
        h.ingest({"node": "n8", "room": "101", "mode": "csi", "f": []}, "10.0.0.8")
        h.send_cmd("n8", "identify")
        self.assertEqual(sent[-1], ("10.0.0.8", 5601))

    def test_fuse_rules(self):
        f = Esp32Hub._fuse
        a = {"q": 1, "present": True, "motion": 2, "breathing_bpm": 15.0, "breathing_conf": 0.8,
             "heart_bpm": 70.0, "heart_conf": 0.6}
        b = {"q": 1, "present": None, "motion": 40, "breathing_bpm": 16.0, "breathing_conf": 0.6}
        r = f([a, b])
        self.assertEqual(r["motion"], 40)                       # movement seen by any node
        self.assertTrue(r["present"])
        self.assertAlmostEqual(r["breathing_bpm"], 15.4, delta=0.1)   # weighted by confidence
        self.assertEqual(r["breathing_conf"], 0.9)               # two nodes agree -> more confident
        self.assertEqual(r["heart_bpm"], 70.0)
        # one node lost the rhythm (reports 0), the other clearly sees breathing: not apnea
        apnea = dict(b, motion=1, breathing_bpm=0.0, breathing_conf=0.7)
        self.assertEqual(f([a, apnea])["breathing_bpm"], 15.0)
        # all nodes agree breathing stopped: apnea stands
        self.assertEqual(f([dict(a, breathing_bpm=0.0, breathing_conf=0.7), apnea])["breathing_bpm"], 0.0)
        # confident disagreement lowers confidence
        self.assertLess(f([a, dict(b, breathing_bpm=24.0, breathing_conf=0.7)])["breathing_conf"], 0.8)
        # empty only when no node sees anyone
        self.assertFalse(f([dict(a, present=False), dict(b, present=None)])["present"])
        self.assertIsNone(f([dict(a, present=None), dict(b, present=None)])["present"])
        # heart rate stays capped as experimental
        self.assertLessEqual(f([a, dict(a, heart_conf=0.7)])["heart_conf"], 0.7)


if __name__ == "__main__":
    unittest.main()
