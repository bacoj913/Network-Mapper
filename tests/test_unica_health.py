"""Powersoft amplifiers' health (#97): the slow status update read over the amplifier's
socket.io WebSocket (against a stand-in), its issues and Log entries, and Config → Health."""

import importlib.util
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from dante_mapper import demo, topology, unica  # noqa: E402

SLOWS = {"ext_state": {"fan": 0, "mains": 0, "power_supply": 0, "generic_hw_fault": 0,
                       "moderate_over_temperature": 1, "high_over_temperature": 0,
                       "output_channels": [{"protection": False,
                                            "protection_thermal_limiting": True}, {}]},
         "ali": {"temp_trasf_pfc_peak": 61.25},
         "ampli": [{"temp_ch_a_peak": 70.0, "temp_ch_b_peak": 72.5}]}


class FakeSocket:
    """The amplifier's side of socket.io: open, a fast meter, a ping, then the slow meter."""

    def __init__(self, *args):
        self.args = args
        self.sent = []
        self.queue = ['0{"sid":"x","pingInterval":25000}', "40",
                      '42["status-update",{"payload":{"readings":{"meters":{}}}}]', "2",
                      '42["status-update",{"payload":{"readings":{"slows":%s}}}]'
                      % json.dumps(SLOWS)]

    def receive(self):
        return self.queue.pop(0)

    def send(self, text):
        self.sent.append(text)

    def settimeout(self, seconds):
        pass

    def close(self):
        pass


class HealthTest(unittest.TestCase):
    def test_read(self):
        made = []

        def connect(*args):
            made.append(FakeSocket(*args))
            return made[-1]
        health = unica.read_health("192.0.2.31", "powersoft", "pw", connect=connect)
        self.assertEqual(made[0].sent, ["40", "3"])
        _, port, _, path, headers = made[0].args
        self.assertEqual((port, path.split("?")[0]), (4843, "/socket.io/"))
        self.assertTrue(headers[0][1].startswith("Basic "))
        self.assertEqual((health["psu_temp"], health["temps"]), (61.2, [70.0, 72.5]))
        self.assertTrue(health["moderate"])
        self.assertTrue(health["outputs"][0]["thermal"])

    def test_problems_and_changes(self):
        health = unica.parse_slows(SLOWS)
        self.assertEqual(unica.problems("AMP-1", health), [
            ("warning", "AMP-1: near its maximum temperature (72.5 °C)"),
            ("warning", "AMP-1: Out 1 thermal limiter on")])
        cool = dict(health, moderate=False, outputs=[{}, {}])
        self.assertEqual(unica.changes("AMP-1", health, cool), [
            ("info", "AMP-1: cleared: near its maximum temperature (72.5 °C)"),
            ("info", "AMP-1: cleared: Out 1 thermal limiter on")])
        bad = dict(cool, fan=2, mains=6, hw_fault=True)
        self.assertEqual([s for s, _ in unica.problems("AMP-1", bad)],
                         ["error", "error", "error"])

    def test_map_issues(self):
        model = topology.build(demo.raw_for("comms"))
        texts = [i["text"] for i in model["issues"]]
        self.assertTrue(any("near its maximum temperature" in t for t in texts))

    @unittest.skipUnless(importlib.util.find_spec("PySide6"), "PySide6 not installed")
    def test_config_section(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from dante_mapper.gui import switches
        model = topology.build(demo.raw_for("comms"))
        amp = next(d for d in model["devices"] if (d.get("unica") or {}).get("health") and
                   d["unica"]["health"]["moderate"])
        health = next(s for s in switches.device_sections(amp, model) if s["name"] == "Health")
        self.assertEqual(health["rows"][0][0][0], "Power Supply")
        self.assertIn(("Thermal limiter on", "warn"), [r[2] for r in health["rows"]])


class MetersTest(unittest.TestCase):
    def test_parse_meters(self):
        """A fast meter: each input's selected source under full scale, each output under
        clip from its headroom, its limiter and clip, the DSP load."""
        meters = unica.parse_meters({
            "source_selection": [{"selected_backup": 1, "meter_peak_0": 0.0,
                                  "meter_peak_1": 0.7746 * 10 ** ((-12 + 24) / 20.0),
                                  "signal_clipping_active": False}],
            "output_process": [{"meter_headroom": 10.0, "signal_clipping": False,
                                "user_gain_reduction_total": 0.5, "signal_presence": True},
                               {"meter_headroom": 0.0}],
            "dsp_tskmgr": {"dsp_load_avg": 39.7}})
        self.assertAlmostEqual(meters["inputs"][0], -12.0, places=3)
        self.assertAlmostEqual(meters["outputs"][0], -20.0, places=3)
        self.assertIsNone(meters["outputs"][1])  # (no headroom given: nothing shown)
        self.assertEqual((meters["output"][0]["limit"], meters["output"][0]["reduction"]),
                         (True, -6.0))
        self.assertEqual(meters["dsp_load"], 40)


if __name__ == "__main__":
    unittest.main()
