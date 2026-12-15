"""Live scene: layouts, posture/position estimates, layout validation, API."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from carehub.config import load_config                                      # noqa: E402
from carehub.rules import RoomState                                         # noqa: E402
from carehub.scene import SceneTracker, anchors, default_layout, radar_to_room, validate_layout, zone_of  # noqa: E402
from carehub.sources import parse_pose                                      # noqa: E402

CFG = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tests", "demo-facility.json")


def rd(**kw):
    r = {"online": True, "present": True, "person_count": 1, "heart_bpm": 70, "breathing_bpm": 14, "motion": 3}
    r.update(kw)
    return r


class SceneTest(unittest.TestCase):
    def setUp(self):
        self.room = load_config(CFG).room("101")
        self.tr = SceneTracker()
        self.st = RoomState()

    def persons(self, alerts=(), **kw):
        return self.tr.update(self.room, self.st, rd(**kw), list(alerts))["persons"]

    def test_asleep_lies_in_bed(self):
        self.st.sleeping = True
        p = self.persons()[0]
        bed = anchors(default_layout())["bed"]
        self.assertEqual(p["posture"], "lying")
        self.assertEqual((p["x"], p["y"]), bed[:2])
        self.assertEqual(p["estimated"], "inferred")

    def test_resting_sits_in_chair_and_moving_walks(self):
        self.assertEqual(self.persons(motion=3)[0]["posture"], "sitting")
        self.assertEqual(self.persons(motion=50)[0]["posture"], "walking")
        self.assertEqual(self.persons(motion=15)[0]["posture"], "walking")      # hysteresis
        self.assertEqual(self.persons(motion=4)[0]["posture"], "sitting")

    def test_fall_on_floor_and_stays_put(self):
        self.persons(motion=50)
        a = [{"kind": "fall", "severity": "critical"}]
        p1 = self.persons(a, motion=1)[0]
        p2 = self.persons(a, motion=1)[0]
        self.assertEqual(p1["posture"], "fallen")
        self.assertEqual(p1["level"], "critical")
        self.assertEqual((p1["x"], p1["y"]), (p2["x"], p2["y"]))

    def test_away_offline_and_visitor(self):
        self.assertEqual(self.persons(present=False), [])
        self.assertTrue(self.tr.update(self.room, self.st, rd(online=False), [])["offline"])
        self.assertEqual(len(self.persons(person_count=2)), 2)

    def test_sensor_positions_win(self):
        p = self.persons(persons_raw=[{"x": 1.2, "y": 2.0, "posture": "standing"}])[0]
        self.assertEqual((p["x"], p["y"], p["estimated"]), (1.2, 2.0, "sensor"))

    def test_validate_layout(self):
        lay = validate_layout(default_layout())
        self.assertEqual(len(lay["objects"]), len(default_layout()["objects"]))
        with self.assertRaises(ValueError):
            validate_layout({"width": 4, "depth": 4, "objects": [{"type": "spaceship"}]})
        with self.assertRaises(ValueError):
            validate_layout({"width": 0.5, "depth": 4})
        clamp = validate_layout({"width": 4, "depth": 3, "objects": [{"type": "bed", "x": 99, "y": -5, "rot": 87}]})
        self.assertEqual((clamp["objects"][0]["x"], clamp["objects"][0]["y"], clamp["objects"][0]["rot"]), (4, 0, 90))

    def test_parse_ruview_pose(self):
        kps = [[i * 10, i * 5, 0.9] for i in range(17)]
        out = parse_pose({"persons": [{"keypoints": kps, "confidence": 0.4, "position": {"x": 1.0, "y": 2.0}}]})
        self.assertEqual(len(out[0]["keypoints"]), 17)
        self.assertEqual((out[0]["x"], out[0]["y"]), (1.0, 2.0))
        self.assertEqual(parse_pose(None), [])


class RadarTest(unittest.TestCase):
    def lay(self, rot=0, mirror=False):
        lay = default_layout()
        lay["objects"].append({"id": "radar", "type": "radar", "x": 2.0, "y": 0.05, "w": 0.1, "d": 0.05, "rot": rot, "mirror": mirror})
        return lay

    def test_transform_back_wall(self):
        p = radar_to_room(self.lay(), [{"x": 500, "y": 2000, "speed": 0}, {"x": 0, "y": 0, "speed": 0}])
        self.assertEqual(len(p), 1)                                       # empty slot dropped
        self.assertAlmostEqual(p[0]["x"], 2.5, places=2)
        self.assertAlmostEqual(p[0]["y"], 2.05, places=2)

    def test_rotation_mirror_and_walls(self):
        p = radar_to_room(self.lay(mirror=True), [{"x": 500, "y": 1000}])
        self.assertAlmostEqual(p[0]["x"], 1.5, places=2)
        self.assertEqual(radar_to_room(self.lay(), [{"x": 0, "y": 9000}]), [])   # behind the far wall
        side = default_layout()
        side["objects"].append({"id": "r", "type": "radar", "x": 0.05, "y": 1.8, "w": 0.1, "d": 0.05, "rot": 270})
        q = radar_to_room(side, [{"x": 0, "y": 1500}])                    # left wall facing +x
        self.assertAlmostEqual(q[0]["x"], 1.55, places=2)
        self.assertAlmostEqual(q[0]["y"], 1.8, places=2)

    def test_zones_and_posture_from_radar(self):
        lay = default_layout()
        self.assertEqual(zone_of(lay, 0.85, 1.35), "bed")
        self.assertEqual(zone_of(lay, 2.3, 2.55), "chair")
        self.assertEqual(zone_of(lay, 3.45, 0.85), "bathroom")
        self.assertEqual(zone_of(lay, 2.0, 1.8), "room")
        room = load_config(CFG).room("101")
        st, tr = RoomState(), SceneTracker()
        st.sleeping = True
        p = tr.update(room, st, rd(persons_raw=[{"x": 0.85, "y": 1.4, "speed": 0}]), [])["persons"][0]
        self.assertEqual((p["posture"], p["zone"], p["estimated"]), ("lying", "bed", "sensor"))
        st.sleeping = False
        p = tr.update(room, st, rd(persons_raw=[{"x": 2.0, "y": 1.8, "speed": 40}]), [])["persons"][0]
        self.assertEqual(p["posture"], "walking")
        p = tr.update(room, st, rd(persons_raw=[{"x": 2.3, "y": 2.5, "speed": 0}]), [])["persons"][0]
        self.assertEqual(p["posture"], "sitting")


if __name__ == "__main__":
    unittest.main()
