"""Temperatures and lengths in metric or imperial units (units.py)."""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from dante_mapper import topology, units  # noqa: E402


class UnitsTest(unittest.TestCase):
    def tearDown(self):
        units.set_system("metric")

    def test_metric(self):
        """Metric, the default: °C and meters."""
        self.assertEqual(units.temp(45.5), "45.5 °C")
        self.assertEqual(units.length(12.4), "12 m")
        self.assertEqual(units.length_range(12, 15), "12-15 m")

    def test_imperial(self):
        """Imperial: °F and feet, whole numbers."""
        units.set_system("imperial")
        self.assertEqual(units.temp(45), "113 °F")
        self.assertEqual(units.temp(0), "32 °F")
        self.assertEqual(units.length(12), "39 ft")
        self.assertEqual(units.length_range(12, 15), "39-49 ft")

    def test_cable_text(self):
        """A cable test result in the units set."""
        cable = {"status": "open", "fault_m": 3}
        self.assertEqual(topology.cable_text(cable), "open at 3 m")
        units.set_system("imperial")
        self.assertEqual(topology.cable_text(cable), "open at 10 ft")
        self.assertEqual(topology.cable_text({"status": "normal", "min_m": 30, "max_m": 33}),
                         "98-108 ft")

    def test_unknown_system_is_metric(self):
        units.set_system("bogus")
        self.assertEqual(units.temp(20), "20 °C")


if __name__ == "__main__":
    unittest.main()
