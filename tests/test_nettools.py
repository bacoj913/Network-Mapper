"""Network Tools (nettools.py) and the Internet node's watch (wan.py)."""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from dante_mapper import demo, nettools, topology, wan  # noqa: E402


class PathTest(unittest.TestCase):
    """The path between two devices through the demo's switches."""
    def setUp(self):
        """Build the demo map, and look its devices' ids up by name."""
        self.model = topology.build(demo.raw())
        self.ids = {d["name"]: d["id"] for d in self.model["devices"]}

    def test_across_switches(self):
        """A path across three switches names each switch and the ports in and out."""
        hops = nettools.path(self.model, self.ids["FOH-CONSOLE"], self.ids["MON-DESK"])
        self.assertEqual(nettools.path_text(hops),
                         "FOH-CONSOLE → SW-FOH (Port 1 → Port 9) → SW-STAGE (Port 9 → Port 10)"
                         " → SW-MON (Port 10 → Port 1) → MON-DESK")

    def test_same_switch(self):
        """Two devices on the same switch: one switch between them, with both ports."""
        hops = nettools.path(self.model, self.ids["STAGEBOX-1"], self.ids["AMP-SUB"])
        self.assertEqual([h["name"] for h in hops], ["STAGEBOX-1", "SW-STAGE", "AMP-SUB"])
        self.assertEqual((hops[1]["in"], hops[1]["out"]), ("Port 1", "Port 5"))

    def test_secondary(self):
        """The secondary network's path runs through its own -B switches."""
        hops = nettools.path(self.model, self.ids["FOH-CONSOLE"], self.ids["AMP-SUB"],
                             "secondary")
        self.assertEqual([h["kind"] for h in hops][0::len(hops) - 1], ["device", "device"])
        self.assertTrue(all(h["name"].endswith("-B") for h in hops[1:-1]))

    def test_not_connected(self):
        """No path when the switches aren't linked or a device isn't on the map."""
        model = dict(self.model, links=[])  # switches that aren't linked
        self.assertIsNone(nettools.path(model, self.ids["FOH-CONSOLE"], self.ids["MON-DESK"]))
        self.assertIsNone(nettools.path(self.model, self.ids["FOH-CONSOLE"], "nobody"))


class TracerouteTest(unittest.TestCase):
    """Reading traceroute's output."""
    def test_parse(self):
        """traceroute, Windows tracert and Linux tracepath output all give the same hops."""
        self.assertEqual(nettools.parse_traceroute(
            "traceroute to 1.1.1.1 (1.1.1.1), 20 hops max\n 1  192.168.1.1  0.512 ms\n"
            " 2  *\n 3  10.20.0.1  8.1 ms\n"),
            [(1, "192.168.1.1", 0.512), (2, None, None), (3, "10.20.0.1", 8.1)])
        self.assertEqual(nettools.parse_traceroute(  # Windows
            "Tracing route to 1.1.1.1\n  1    <1 ms    <1 ms    <1 ms  192.168.1.1\n"
            "  2     *        *        *     Request timed out.\n"),
            [(1, "192.168.1.1", 0.5), (2, None, None)])
        self.assertEqual(nettools.parse_traceroute(  # Linux tracepath
            " 1?: [LOCALHOST]  pmtu 1500\n 1:  192.168.1.1  0.400ms\n"
            " 1:  192.168.1.1  0.380ms\n 2:  10.0.0.1  4.2ms reached\n"),
            [(1, "192.168.1.1", 0.4), (2, "10.0.0.1", 4.2)])


class WanTest(unittest.TestCase):
    """Watching the internet connection."""
    def test_down_and_back(self):
        """The internet going down (after DOWN_AFTER silent rounds) and back is logged once each."""
        answers = []
        w = wan.WanWatch(ping=lambda ip: answers[0], interval=10)
        answers.append(9.0)
        w.round()
        self.assertEqual((w.state()["ms"], w.state()["up"]), (9.0, True))
        answers[0] = None
        for _ in range(wan.DOWN_AFTER):
            w.round()
        self.assertFalse(w.state()["up"])
        answers[0] = 11.0
        w.round()
        self.assertEqual(w.take_events(), [
            ("error", "Internet down: no answer from 1.1.1.1 or 8.8.8.8 for 30 s"),
            ("ok", "Internet back (11 ms)")])
        self.assertEqual(w.take_events(), [])

    def test_public_info(self):
        """The public IP lookup drops the AS number, and gives {} when it fails."""
        info = wan.public_info(fetch=lambda: {"ip": "203.0.113.9", "org": "AS64500 Venue Fibre",
                                              "city": "Leeds", "country": "GB"})
        self.assertEqual(info, {"ip": "203.0.113.9", "isp": "Venue Fibre", "place": "Leeds, GB"})
        self.assertEqual(wan.public_info(fetch=lambda: 1 / 0), {})


if __name__ == "__main__":
    unittest.main()
