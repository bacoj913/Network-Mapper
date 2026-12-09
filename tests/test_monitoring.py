"""The Monitoring page (gui/monitoring.py): amplifiers by side and zone, and the tables."""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from dante_mapper import colorcode  # noqa: E402

APP = QApplication.instance() or QApplication([])

from dante_mapper.gui import monitoring  # noqa: E402

# A made-up naming convention: ZONE.SIDE CABLE.BOXES ("A.L1.1-2").
PROFILE = colorcode.load_profile(json.dumps({
    "zone_colors": {"B": "white", "SUB": "green"},
    "shapes": [{"pattern": r"^(?P<zone>A|B|SUB)\.(?P<side>[LR])(?P<cable>\d+)\."
                           r"(?P<boxes>\d+-\d+)$",
                "label": "{tape} {boxes}", "tape_from": "boxes"}]}))


def amp(name, health=None):
    """A made-up Powersoft amplifier."""
    return {"id": "id-" + name, "name": name, "kind": "amplifier", "model": "X4",
            "ips": ["192.0.2.%d" % (10 + len(name))], "unica": {"health": health or {}}}


def model():
    """Amplifiers on both sides, an intercom system, a Dante device and a switch (all
    made-up)."""
    amps = [amp(n) for n in ("A.L1.1-2", "A.L2.3-4", "B.L1.1-2", "A.R1.1-2", "B.R1.1-2",
                             "SUB.L1.1-2", "AMP-X")]
    return {"devices": amps + [
        {"id": "pack", "name": "PACK-BASE", "kind": "other", "comms": {"system": "Test"}},
        {"id": "dante1", "name": "STAGE-IO", "kind": "dante", "dante": True,
         "clock": {"role": "leader"}, "latency_ms": 1.0}],
        "switches": [{"id": "sw1", "name": "SW-101", "ip": "192.0.2.1",
                      "ports": [{"up": True}, {"up": False}]}],
        "flows": [], "issues": [{"severity": "error", "device": "dante1",
                                 "text": "STAGE-IO: clock not locked"}]}


class AmpGroupsTest(unittest.TestCase):
    """The amplifiers as the PA is seen from FOH."""

    def test_order(self):
        top, second = monitoring.amp_groups(model()["devices"][:7], PROFILE)
        # Arrays on top: one side outward-first, then the other center-first.
        self.assertEqual([g[0] for g in top], ["B  ·  SR", "A  ·  SR", "A  ·  SL", "B  ·  SL"])
        self.assertEqual([d["name"] for d in top[1][1]], ["A.L1.1-2", "A.L2.3-4"])
        # Other zones under their side; names the convention does not read last.
        self.assertEqual([g[0] for g in second], ["SUB  ·  SR", "Other"])

    def test_without_a_profile(self):
        top, second = monitoring.amp_groups(model()["devices"][:2], None)
        self.assertEqual(top, [])
        self.assertEqual([g[0] for g in second], ["Other"])


class PageTest(unittest.TestCase):
    """The page filled from a map, and its tabs."""

    def setUp(self):
        from dante_mapper.gui.wirelessmonitor import MonitorPage
        self.page = monitoring.MonitoringPage(MonitorPage())
        codes = {"id-A.L1.1-2": {"tape": ["#8b4513"], "label": "BRN 1&2"}}
        self.page.set_model(model(), PROFILE, codes)

    def tearDown(self):
        """Delete the page now (left to the interpreter's exit, Qt can crash there)."""
        from PySide6.QtCore import QCoreApplication, QEvent
        self.page._stop()
        self.page.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)

    def test_amplifiers(self):
        self.assertEqual(len(self.page.amps.tiles), 7)
        tile = self.page.amps.tiles["id-A.L1.1-2"]
        self.assertEqual((tile.label, tile.style), ("BRN 1&2", "split"))
        self.assertEqual(self.page.stack.currentIndex(), 0)

    def test_tape_style(self):
        self.page.set_model(model(), PROFILE, {}, "edge")
        self.assertEqual(self.page.amps.tiles["id-A.L1.1-2"].style, "edge")
        self.page.set_model(model(), PROFILE, {}, "unknown")
        self.assertEqual(self.page.style, "split")

    def test_amp_problem(self):
        tile = self.page.amps.tiles["id-A.L1.1-2"]
        tile.set_reading({"health": {"temps": [95.0], "faults": ["Thermal protection"]}})
        self.assertIn("95", tile.info.text())

    def test_tables_and_count(self):
        self.page.show_tab("Dante")
        self.assertEqual(self.page.stack.currentIndex(), 3 + 1)
        self.assertEqual(self.page.count.text(), "1 problem")
        self.page.show_box.setCurrentIndex(1)  # Problems Only
        self.assertEqual(len(self.page.amps.tiles), 7)  # (read, but only problems shown)
        self.assertEqual(self.page.stack.currentIndex(), 4)  # (the tab is kept)

    def test_temperature_kept_between_readings(self):
        """Meters come several times a second, health every few seconds: the temperature
        stays shown between them."""
        tile = self.page.amps.tiles["id-A.L1.1-2"]
        tile.set_reading({"health": {"temps": [52.0], "mains": 0}})
        self.assertIn("52", tile.info.text())
        self.assertIn("Mains OK", tile.info.text())
        tile.set_reading({"meters": {"outputs": [-20.0, -18.0, -60.0, -60.0]}})
        self.assertIn("52", tile.info.text())

    def test_meters_in_and_out(self):
        tile = self.page.amps.tiles["id-A.L1.1-2"]
        tile.set_reading({"meters": {"inputs": [-20.0, -30.0],
                                     "outputs": [-10.0, -12.0, -60.0, -60.0]}})
        self.assertEqual((len(tile.inputs.bars), len(tile.outputs.bars)), (2, 4))
        tile.set_reading({"outputs": [{"index": 1, "name": "Main L"}]})
        self.assertEqual(tile.outputs.bars[0].toolTip(), "Out 1 (Main L)")

    def test_same_amps_not_laid_out_again(self):
        """A new reading of the network with the same amplifiers keeps the tiles (and their
        readings): the page is not rebuilt, scaled again or its live readings restarted."""
        tile = self.page.amps.tiles["id-A.L1.1-2"]
        tile.set_reading({"health": {"temps": [52.0]}})
        fits, starts = [], []
        self.page.amps_view.changed = lambda: fits.append(1)
        self.page._start = lambda: starts.append(1)
        codes = {"id-A.L1.1-2": {"tape": ["#8b4513"], "label": "BRN 1&2"}}
        self.page.set_model(model(), PROFILE, codes)
        self.assertIs(self.page.amps.tiles["id-A.L1.1-2"], tile)
        self.assertIn("52", tile.info.text())
        self.assertEqual((fits, starts), ([], []))
        self.page.set_model(model(), PROFILE, {}, "edge")  # (a change: laid out again)
        self.assertEqual(fits, [1])
        self.assertIsNot(self.page.amps.tiles["id-A.L1.1-2"], tile)

    def test_click_opens_config(self):
        seen = []
        self.page.deviceActivated.connect(seen.append)
        self.page.amps.tiles["id-A.L1.1-2"].clicked.emit("id-A.L1.1-2")
        self.assertEqual(seen, ["id-A.L1.1-2"])

    def test_not_read_live_when_hidden(self):
        self.page.show_tab("Amplifiers")
        self.assertEqual(self.page.lives, [])

    def test_empty(self):
        self.page.set_model(None)
        self.assertEqual(self.page.stack.currentIndex(), 1)


class SettingsTest(unittest.TestCase):

    def test_default_tape_is_split(self):
        from dante_mapper.gui import settingsdialog
        self.assertEqual(settingsdialog.PREFS["monitor_tape"], "split")
        self.assertEqual(monitoring.TAPE_STYLES[0], ("split", "Split (Diagonal)"))


if __name__ == "__main__":
    unittest.main()
