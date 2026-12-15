"""Automatic rooms for new ESP32 nodes + bulk room generation (v1.6)."""
import json
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from carehub.app import guess_floor     # noqa: E402
from carehub.esp32 import Node          # noqa: E402
from test_report import make_hub        # noqa: E402


def wait(cond, secs=5.0):
    end = time.time() + secs
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


class AutoRoomsTest(unittest.TestCase):
    def node(self, nid, room):
        n = Node(nid)
        n.room = room
        return n

    def test_guess_floor(self):
        self.assertEqual([guess_floor(x) for x in ("101", "215", "1203", "7", "A12", "099")], ["1", "2", "12", "1", "1", "1"])

    def test_new_node_creates_room(self):
        hub = make_hub()
        hub._node_seen(self.node("n-305", "305"))
        self.assertTrue(wait(lambda: hub.cfg.room("305") is not None))
        r = hub.cfg.room("305")
        self.assertEqual((r.source, r.floor), ("esp32", "3"))
        with open(hub.config_path) as f:                       # persisted, not only in memory
            self.assertIn("305", [x["id"] for x in json.load(f)["rooms"]])
        self.assertIn("305", hub.engine.state)

    def test_demo_room_switches_to_real_sensor(self):
        hub = make_hub()
        self.assertEqual(hub.cfg.room("101").source, "simulate")
        hub._node_seen(self.node("n-101", "101"))
        self.assertTrue(wait(lambda: hub.cfg.room("101").source == "esp32"))
        self.assertEqual(len(hub.cfg.rooms), 12)               # no duplicate

    def test_disabled_or_invalid(self):
        hub = make_hub()
        hub._node_seen(self.node("n-x", "bad room!"))
        hub.cfg.esp32_auto_rooms = False
        hub._node_seen(self.node("n-401", "401"))
        time.sleep(0.4)
        self.assertEqual(len(hub.cfg.rooms), 12)

    def test_generate_rooms(self):
        hub = make_hub()
        r = hub.generate_rooms([str(n) for n in range(104, 112)], None, "esp32", "test")
        self.assertEqual(r["created"], ["107", "108", "109", "110", "111"])   # 104-106 exist
        self.assertEqual(r["skipped"], ["104", "105", "106"])
        self.assertEqual(hub.cfg.room("111").floor, "1")
        self.assertEqual(len(hub.cfg.rooms), 17)


if __name__ == "__main__":
    unittest.main()
