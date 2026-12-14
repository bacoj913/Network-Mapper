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


class RestartTest(unittest.TestCase):
    """The timelines are kept through an app restart: saved, then loaded before the new
    session's readings, not read while the app was closed."""

    def setUp(self):
        sh.HISTORY.clear()
        sh.SEEN.clear()

    def test_dump_load(self):
        rows, cols = [("protection", "Protection")], ["Out 1"]
        sh.record("192.0.2.31", "alarms", rows, cols, {("protection", 0): ("OK", None)},
                  now=1000.0)
        sh.record("192.0.2.31", "alarms", rows, cols, {("protection", 0): ("On", "error")},
                  now=1100.0)
        import json
        saved = json.loads(json.dumps(sh.dump(now=1200.0)))
        sh.HISTORY.clear()
        sh.SEEN.clear()
        sh.load(saved, now=5000.0)
        points = sh.history("192.0.2.31", "alarms", "protection", "Out 1")
        self.assertEqual([p[1] for p in points], ["OK", "On", None])  # (closed: not read)
        self.assertEqual(points[-1][0], 1101.0)
        sh.load({"cells": [[["x", "y", "z", "w"], [[1.0, "OK", None]]]]}, now=1e9)
        self.assertNotIn(("x", "y", "z", "w"), sh.HISTORY)  # (older than KEEP_S)


READING = {"ip": "192.0.2.10",
           "health": {"power": {"volts": 230.4, "volts_peak": 325.0, "amps": 3.2},
                      "system": {"cpu": 31}, "loads": [{"ohms": 8.2}, {"ohms": None}]},
           "meters": {"dsp_load": 40, "slot_volts": [[0.5, 0.1, 0.0, 0.0]], "selected": [0],
                      "output": [{"volts_rms": 12.5, "volts": 30.0, "amps_rms": 1.5,
                                  "amps": 4.0, "ohms": 7.9, "headroom": 14.0},
                                 {"volts_rms": 0.0, "volts": 0.0}]}}


class ReadingsTest(unittest.TestCase):
    """The Status window's readings: rows under its grids, kept for their charts."""

    def setUp(self):
        sh.HISTORY.clear()
        sh.SEEN.clear()

    def test_rows_and_record(self):
        from dante_mapper.gui import statusview as sv
        rows, _, cells = sv.with_power(([], ["Amp"], {}), READING)
        self.assertEqual([r[1] for r in rows],
                         ["Mains Voltage", "Mains Current", "DSP Load", "CPU"])
        self.assertEqual(cells[("mains_volts", 0)][0], "230.4 V")
        rows, _, cells = sv.with_levels(([], ["Out 1", "Out 2"], {}), READING)
        self.assertEqual([r[1] for r in rows], ["Voltage", "Current", "Impedance", "Headroom"])
        self.assertEqual(cells[("out_amps", 1)][0], "—")
        rows, _, cells = sv.with_sources(([], ["In 1"], {}), READING)
        self.assertEqual(cells[("source_volts", 0)][0], "0.50 V")
        for grid, *table in sv.readings_record(READING, 2):
            sh.record("192.0.2.10", grid, *table, now=100)
        self.assertEqual(sh.history("192.0.2.10", "readings", "mains_volts", "Peak"),
                         [(100, "325", None)])
        self.assertEqual(sh.history("192.0.2.10", "outputs", "out_volts", "Out 1 Peak"),
                         [(100, "30", None)])
        self.assertEqual(sh.history("192.0.2.10", "outputs", "out_load", "Out 1"),
                         [(100, "8.2", None)])
        self.assertEqual(sh.history("192.0.2.10", "sources", "source_volts", "In 1 Src 2"),
                         [(100, "0.1", None)])
        _, unit, lines = sv.output_chart("out_ohms", 0)
        self.assertEqual((unit, [line[3] for line in lines]), ("Ω", ["Impedance", "Nominal"]))

    def test_every(self):
        """Meter readings: one kept each `every` seconds."""
        for t in (100, 102, 106):
            sh.record("192.0.2.10", "readings", [("cpu", "cpu")], ["Value"],
                      {("cpu", 0): ("%d" % t, None)}, now=t, every=5)
        self.assertEqual([p[0] for p in sh.history("192.0.2.10", "readings", "cpu", "Value")],
                         [100, 106])

    def test_chart_window(self):
        import os
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        QApplication.instance() or QApplication([])
        from dante_mapper.gui.statehistoryview import ReadingHistory
        import time
        now = time.time()
        for n, volts in enumerate((229.0, 231.5, 230.0)):
            sh.record("192.0.2.10", "readings", [("mains_volts", "")], ["Value"],
                      {("mains_volts", 0): ("%g" % volts, None)}, now=now - 60 + 20 * n)
        window = ReadingHistory("192.0.2.10", "AMP-1 Mains Voltage History", "V",
                                [("readings", "mains_volts", "Value", "RMS")])
        self.assertEqual(window.readout_text(window.graph.points()),
                         "Now 230.0 V · Highest 231.5 V · Lowest 229.0 V")
        window.close()


class SavedMapTest(unittest.TestCase):
    """Histories saved with a map, shown when it is opened offline: the graphs end when it
    was saved."""

    def test_round_trip(self):
        from dante_mapper import unica
        from dante_mapper.gui import window as W
        sh.HISTORY.clear()
        sh.SEEN.clear()
        unica.GR_HISTORY.clear()
        unica.LEVEL_HISTORY.clear()
        saved_at = 1000000.0
        sh.CLOCK[0] = saved_at
        try:
            sh.record("192.0.2.10", "readings", [("cpu", "")], ["Value"],
                      {("cpu", 0): ("31", None)}, now=saved_at - 30)
            sh.record("192.0.2.99", "readings", [("cpu", "")], ["Value"],
                      {("cpu", 0): ("50", None)}, now=saved_at - 30)
            unica.note_reductions("192.0.2.10", {"output": [{"limiters": {"total": -3.0}}]},
                                  now=saved_at - 20)
            unica.note_levels("192.0.2.10", {"inputs": [-20.0]}, now=saved_at - 20)
            saved = W.saved_histories({"devices": [{"ips": ["192.0.2.10"]}]})
            import json
            saved = json.loads(json.dumps(saved))
            sh.HISTORY.clear()
            sh.SEEN.clear()
            unica.GR_HISTORY.clear()
            unica.LEVEL_HISTORY.clear()
            sh.CLOCK[0] = None
            W.load_histories(saved)
            self.assertEqual(sh.now(), saved_at)
            self.assertEqual(sh.history("192.0.2.10", "readings", "cpu", "Value")[0][1:],
                             ("31", None))
            self.assertEqual(sh.history("192.0.2.99", "readings", "cpu", "Value"), [])
            self.assertEqual(unica.reduction_history("192.0.2.10", "total", 0),
                             [(saved_at - 20, -3.0)])
            self.assertEqual(unica.level_history("192.0.2.10", "in", 0)[0][1], -20.0)
        finally:
            sh.CLOCK[0] = None
