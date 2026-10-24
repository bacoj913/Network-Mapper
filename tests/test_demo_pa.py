"""The PA system demos (demo.pa_system): the built-in one and one described in a file."""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from dante_mapper import demo, topology  # noqa: E402


class PaDemoTest(unittest.TestCase):
    """The PA demos build into a map like a real scan."""

    def test_built_in_pa_system(self):
        """FOH, the two amp racks and a delay rack on both networks; every amplifier under
        its rack's switch on each, except the one whose secondary link is unplugged."""
        model = topology.build(demo.raw_for("pa"))
        names = {s["id"]: s["name"] for s in model["switches"]}
        self.assertEqual(sorted(names.values()), sorted(
            ["FOH-DRIVE-PRI", "SL-AMP-PRI", "SR-AMP-PRI", "DELAY-RACK-PRI",
             "FOH-DRIVE-SEC", "SL-AMP-SEC", "SR-AMP-SEC", "DELAY-RACK-SEC"]))
        on = {d["name"]: sorted(names[a["switch"]] for a in d["attachments"])
              for d in model["devices"]}
        self.assertEqual(on["LA12X SL 1"], ["SL-AMP-PRI", "SL-AMP-SEC"])
        self.assertEqual(on["LA12X SR 3"], ["SR-AMP-PRI"])
        self.assertEqual(on["LA4X DELAY 2"], ["DELAY-RACK-PRI", "DELAY-RACK-SEC"])
        self.assertEqual(sum(d["name"].startswith("LA12X") for d in model["devices"]), 12)

    def test_from_a_file(self):
        """A PA system described in a JSON file: Dante devices, one network."""
        spec = {"switches": [
            {"name": "FOH-PRI", "devices": [
                {"name": "CONSOLE", "mf": "Yamaha", "model": "CL5", "protocol": "dante"}]},
            {"name": "SL-AMP-PRI", "parent": "FOH-PRI", "devices": [
                {"name": "AMP-%d" % n, "protocol": "dante"} for n in (1, 2)]}]}
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump(spec, f)
        try:
            model = topology.build(demo.raw_for(f.name))
        finally:
            os.unlink(f.name)
        names = {s["id"]: s["name"] for s in model["switches"]}
        self.assertEqual(sorted(names.values()), ["FOH-PRI", "SL-AMP-PRI"])
        amp = next(d for d in model["devices"] if d["name"] == "AMP-2")
        self.assertEqual([names[a["switch"]] for a in amp["attachments"]], ["SL-AMP-PRI"])

    def test_show_network_unchanged(self):
        """--demo with no name is still the show network."""
        self.assertEqual(demo.raw_for(True)["switches"][0]["name"], "SW-FOH")


if __name__ == "__main__":
    unittest.main()
