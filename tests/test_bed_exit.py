"""Falls prevention: 'getting up at night' alert for high-risk residents."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from carehub.config import load_config      # noqa: E402
from carehub.rules import RuleEngine        # noqa: E402
from test_rules import CFG, DAY, NIGHT, reading   # noqa: E402


class BedExitTest(unittest.TestCase):
    def setUp(self):
        self.cfg = load_config(CFG, force_simulate=True)
        self.room = self.cfg.room("101")
        self.room.thresholds["bed_exit_alert"] = 1
        self.eng = RuleEngine(self.cfg)

    def step(self, ts, **kw):
        fs = self.eng.evaluate(self.room, reading(ts, **kw), ts)
        return {f.kind for f in fs if f.active}

    def sleep(self, start, minutes):
        for i in range(0, minutes * 60 + 1, 15):
            self.step(start + i, motion=1, breathing_bpm=13)
        return start + minutes * 60 + 15

    def test_wakes_and_gets_up(self):
        t = self.sleep(NIGHT, 20)
        self.assertTrue(self.eng.state["101"].sleeping)
        self.assertIn("getting_up", self.step(t, motion=45, breathing_bpm=None))
        self.assertIn("getting_up", self.step(t + 60, motion=20, breathing_bpm=None))     # still within the window
        self.assertNotIn("getting_up", self.step(t + 200, motion=20, breathing_bpm=None))  # window over

    def test_settles_back_or_leaves(self):
        t = self.sleep(NIGHT, 20)
        self.step(t, motion=45, breathing_bpm=None)
        self.assertNotIn("getting_up", self.step(t + 30, present=False, motion=0, breathing_bpm=None))  # left: own alert

    def test_quiet_cases(self):
        self.room.thresholds["bed_exit_alert"] = 0                           # not a high-risk resident
        t = self.sleep(NIGHT, 20)
        self.assertNotIn("getting_up", self.step(t, motion=45, breathing_bpm=None))
        self.room.thresholds["bed_exit_alert"] = 1
        self.eng = RuleEngine(self.cfg)
        t = self.sleep(NIGHT, 5)                                             # only dozed 5 min
        self.assertNotIn("getting_up", self.step(t, motion=45, breathing_bpm=None))
        self.eng = RuleEngine(self.cfg)
        t = self.sleep(DAY, 20)                                              # daytime nap
        self.assertNotIn("getting_up", self.step(t, motion=45, breathing_bpm=None))
        self.eng = RuleEngine(self.cfg)
        t = self.sleep(NIGHT, 20)
        self.assertNotIn("getting_up", self.step(t, motion=15, breathing_bpm=13))   # turning in sleep


if __name__ == "__main__":
    unittest.main()
