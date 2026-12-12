"""statehistory: Status grid cells over time."""

import unittest

from dante_mapper import statehistory as sh

ROWS = [("load_detect", "Load Detect")]
COLS = ["Out 1", "Out 2"]


class StateHistoryTest(unittest.TestCase):
    def setUp(self):
        sh.HISTORY.clear()
        sh.SEEN.clear()

    def read(self, t, one, two=("OK", None)):
        sh.record("192.0.2.10", "alarms", ROWS, COLS,
                  {("load_detect", 0): one, ("load_detect", 1): two}, now=t)

    def test_changes_only(self):
        self.read(100, ("OK", None))
        self.read(130, ("OK", None))
        self.read(160, ("Out", "warning"))
        self.read(190, ("OK", None))
        points = sh.history("192.0.2.10", "alarms", "load_detect", "Out 1")
        self.assertEqual(points, [(100, "OK", None), (160, "Out", "warning"), (190, "OK", None)])
        self.assertEqual(len(sh.history("192.0.2.10", "alarms", "load_detect", "Out 2")), 1)

    def test_since_keeps_the_state_in_force(self):
        self.read(100, ("OK", None))
        self.read(160, ("Out", "warning"))
        self.assertEqual(sh.history("192.0.2.10", "alarms", "load_detect", "Out 1", 150),
                         [(100, "OK", None), (160, "Out", "warning")])
        self.assertEqual(sh.history("192.0.2.10", "alarms", "load_detect", "Out 1", 170),
                         [(160, "Out", "warning")])

    def test_gap_is_not_read(self):
        self.read(100, ("OK", None))
        self.read(100 + sh.GAP_S + 50, ("OK", None))
        points = sh.history("192.0.2.10", "alarms", "load_detect", "Out 1")
        self.assertEqual([p[1] for p in points], ["OK", None, "OK"])

    def test_changes_for_csv(self):
        self.read(100, ("OK", None))
        self.read(160, ("Out", "warning"), ("Out", "warning"))
        self.assertEqual(sh.changes("192.0.2.10", "alarms", "load_detect", COLS),
                         [(100, {"Out 1": "OK", "Out 2": "OK"}),
                          (160, {"Out 1": "Out", "Out 2": "Out"})])

    def test_old_points_dropped(self):
        self.read(100, ("OK", None))
        self.read(200, ("Out", "warning"))
        self.read(250, ("OK", None))
        self.read(240 + sh.KEEP_S, ("Out", "warning"))
        points = sh.history("192.0.2.10", "alarms", "load_detect", "Out 1")
        self.assertEqual(points[0][:2], (200, "Out"))  # (in force at the cutoff)


if __name__ == "__main__":
    unittest.main()
