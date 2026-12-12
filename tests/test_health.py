"""Map Overlays → Health: each device's and switch's state in a few words."""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from dante_mapper import health  # noqa: E402


class HealthTest(unittest.TestCase):
    def test_device(self):
        """Its worst problem in short; a fine reading; nothing read: plain."""
        d = {"name": "AMP-1"}
        issues = [{"severity": "warning", "text": "AMP-1 is on a 100 Mb/s port (SW-1 Port 3). "
                   "Dante needs gigabit"},
                  {"severity": "error", "text": "AMP-1: Out 2 in protection, off"}]
        self.assertEqual(health.device(d, issues), ("error", "Out 2 in protection, off"))
        self.assertEqual(health.device(d, issues[:1]), ("warning", "On a 100 Mb/s port"))
        amp = dict(d, unica={"health": {"temps": [41.0, 48.5], "psu_temp": 40.0}})
        self.assertEqual(health.device(amp, []), ("ok", "48.5 °C"))
        self.assertEqual(health.device(d, []), (None, ""))
        self.assertEqual(health.device(dict(d, missing=True), []), ("error", "Offline"))

    def test_other_devices(self):
        """Devices other than amplifiers: a temperature when read, else "OK" once their
        status is read; nothing read: plain."""
        d = {"name": "DEV-1"}
        self.assertEqual(health.device(dict(d, dante={"rx_channels": []}), []), ("ok", "OK"))
        self.assertEqual(health.device(dict(d, clock_sync=True), []), ("ok", "OK"))
        self.assertEqual(health.device(dict(d, avb={"entity_id": "0x1"}), []), ("ok", "OK"))
        self.assertEqual(health.device(dict(d, rcp={"model": "RIO"}), []), ("ok", "OK"))
        self.assertEqual(health.device(dict(d, directout={"model": "PRODIGY"}), []),
                         ("ok", "OK"))
        self.assertEqual(health.device(dict(d, comms={"system": "glensound",
                                                      "temperature": 52.5}), []),
                         ("ok", "52.5 °C"))
        self.assertEqual(health.device(dict(d, comms={"system": "ccm", "health": [
            {"kind": "temperature", "value": 39.0}, {"kind": "fan", "value": 2000}]}), []),
            ("ok", "39 °C"))
        self.assertEqual(health.device(dict(d, comms={"system": "ccm", "error": "no answer"}),
                                       []), (None, ""))
        self.assertEqual(health.device(dict(d, rcp={"error": "timed out"}), []), (None, ""))

    def test_switch(self):
        """A switch: its problem, else its hottest sensor."""
        sw = {"name": "SW-1", "health": {"sensors": [
            {"kind": "temperature", "value": 44.0}, {"kind": "temperature", "value": 51.0},
            {"kind": "fan", "value": 3000}]}}
        self.assertEqual(health.switch(sw, []), ("ok", "51 °C"))
        self.assertEqual(health.switch(sw, [{"severity": "warning",
                                             "text": "SW-1's CPU is at 95%"}]),
                         ("warning", "CPU is at 95%"))
        self.assertEqual(health.switch({"name": "SW-2"}, []), (None, ""))
        self.assertEqual(health.switch_temp(sw), "51 °C")
        self.assertEqual(health.switch_temp({"name": "SW-2"}), "")


if __name__ == "__main__":
    unittest.main()
