"""Temperature history: what is kept, what the Log notes, and the window's series."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from dante_mapper import cli, engine, temphistory, units  # noqa: E402


class HistoryTest(unittest.TestCase):
    def setUp(self):
        units.SYSTEM = "metric"
        self.history = temphistory.History()

    def test_log_steps(self):
        """The first reading sets the baseline; a move of LOG_STEP_C is a Log line."""
        h = self.history
        self.assertIsNone(h.note("amp-1", "AMP-1", {"Power Supply": 40.0}, now=0))
        self.assertIsNone(h.note("amp-1", "AMP-1", {"Power Supply": 43.0}, now=20))
        self.assertEqual(h.note("amp-1", "AMP-1", {"Power Supply": 46.0}, now=40),
                         "Temperature 46 °C, up from 40 °C")
        self.assertEqual(h.note("amp-1", "AMP-1", {"Power Supply": 40.0}, now=60),
                         "Temperature 40 °C, down from 46 °C")

    def test_points_kept(self):
        """Points too close together are dropped; points older than KEEP_S are let go."""
        h = self.history
        h.note("amp-1", "AMP-1", {"Module 1 A": 30.0}, now=0)
        h.note("amp-1", "AMP-1", {"Module 1 A": 31.0}, now=2)  # (too soon)
        h.note("amp-1", "AMP-1", {"Module 1 A": 32.0}, now=temphistory.KEEP_S + 5)
        self.assertEqual(h.get("amp-1"), {"name": "AMP-1", "sensors": {
            "Module 1 A": [[temphistory.KEEP_S + 5, 32.0]]}})
        self.assertEqual(h.get("other"), {})

    def test_sensors(self):
        """An amplifier's power supply and modules, and a switch's temperature sensors."""
        amp = {"unica": {"health": {"psu_temp": 41.5, "temps": [30, 31, None, 35]}}}
        self.assertEqual(temphistory.sensors(amp), {
            "Power Supply": 41.5, "Module 1 A": 30.0, "Module 1 B": 31.0,
            "Module 2 B": 35.0})
        switch = {"health": {"sensors": [
            {"kind": "temperature", "name": "CPU", "value": 52, "unit": "°C"},
            {"kind": "fan", "name": "Fan 1", "value": 4000, "unit": "rpm"}]}}
        self.assertEqual(temphistory.sensors(switch), {"CPU": 52.0})

    def test_model(self):
        """A map's devices and switches are noted by their map ids."""
        model = {"devices": [{"id": "d1", "name": "AMP-1",
                              "unica": {"health": {"psu_temp": 40}}}],
                 "switches": [{"id": "s1", "name": "SW-1", "health": {"sensors": [
                     {"kind": "temperature", "name": "CPU", "value": 50}]}}]}
        self.assertEqual(self.history.note_model(model, now=0), [])
        model["devices"][0]["unica"]["health"]["psu_temp"] = 50
        self.assertEqual(self.history.note_model(model, now=30),
                         [("d1", "AMP-1", "Temperature 50 °C, up from 40 °C")])
        self.assertEqual(set(self.history.devices), {"d1", "s1"})


class EngineTest(unittest.TestCase):
    def test_local_and_helper(self):
        """Both engines give a device's history (the helper over /api/temps)."""
        import threading
        from http.server import ThreadingHTTPServer
        state = cli.State(engine.args_from({"demo": True}))
        state.temps.note("amp-1", "AMP-1", {"Power Supply": 40.0}, now=100)
        local = engine.LocalEngine.__new__(engine.LocalEngine)
        local.state = state
        want = {"name": "AMP-1", "sensors": {"Power Supply": [[100, 40.0]]}}
        self.assertEqual(local.temp_history("amp-1"), want)
        server = ThreadingHTTPServer(("127.0.0.1", 0), cli.make_handler(state, "k" * 32))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            helper = engine.HelperEngine(server.server_address[1], "k" * 32)
            self.assertEqual(helper.temp_history("amp-1"), want)
            self.assertEqual(helper.temp_history("none"), {})
        finally:
            server.shutdown()
            server.server_close()


class SeriesTest(unittest.TestCase):
    def test_series(self):
        """The power supply, then the hottest module at each reading."""
        from dante_mapper.gui import tempview
        history = {"sensors": {"Power Supply": [[0, 40.0]],
                               "Module 1 A": [[0, 30.0], [20, 33.0]],
                               "Module 1 B": [[0, 35.0], [20, 31.0]]}}
        self.assertEqual(tempview.series(history), [
            ("Power Supply", [[0, 40.0]], "info"),
            ("Hottest Module", [[0, 35.0], [20, 33.0]], "ok")])


if __name__ == "__main__":
    unittest.main()
