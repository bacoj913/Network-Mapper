"""Riedel Artist SNMP Agent: the reader against a stand-in agent, the issues, the Log entries
between readings, the Config sections, and the reading on the Artist frame."""

import os
import struct
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))

from dante_mapper import artistagent, comms, logins, topology  # noqa: E402
from dante_mapper.gui import switches  # noqa: E402
from test_mapper import FakeAgent  # noqa: E402

B = artistagent.BASE


def when(year, month, day, hour, minute, second):
    return struct.pack(">HBBBBBB", year, month, day, hour, minute, second, 0)


def table(alarms=((1, 3, b"Fan failed", b"Node/1/Client/3/Port/2"),), cards=6, connection=1):
    t = {B + ".4.0": b"8.9.0", B + ".5.0": connection, B + ".20.0": 2, B + ".21.0": cards}
    for index, severity, text, path in alarms:
        for column, value in ((1, index), (2, when(2026, 1, 2, 3, 4, 5)),
                              (3, when(2026, 1, 2, 3, 5, 0)), (4, b"Hardware"), (5, text),
                              (6, severity), (7, path)):
            t["%s.11.1.%d.%d" % (B, column, index)] = value
    return t


class ReaderTest(unittest.TestCase):
    def read(self, t):
        agent = FakeAgent(t)
        try:
            return artistagent.read("127.0.0.1", "public", agent.port, timeout=1.0)
        finally:
            agent.close()

    def test_read(self):
        r = self.read(table())
        self.assertEqual(r["system"], "artist")
        self.assertEqual(r["version"], "8.9.0")
        self.assertTrue(r["connected"])
        self.assertEqual(r["connection"], "Connected")
        self.assertEqual((r["nodes"], r["client_cards"]), (2, 6))
        self.assertEqual(len(r["alarms"]), 1)
        a = r["alarms"][0]
        self.assertEqual(a["severity"], "Critical")
        self.assertEqual(a["description"], "Fan failed")
        self.assertEqual(a["type"], "Hardware")
        self.assertEqual(a["where"], "node 1, card 3, port 2")
        self.assertEqual(a["created"], "2026-01-02 03:04:05")

    def test_no_values(self):
        with self.assertRaises(artistagent.ArtistAgentError):
            self.read({"1.3.6.1.2.1.1.5.0": b"PC-1"})

    def test_words(self):
        self.assertEqual(artistagent.severity_name(4), "Down")
        self.assertEqual(artistagent.severity_name(9), "Severity 9")
        self.assertEqual(artistagent.severity_name(b"MAJOR"), "Major")
        self.assertFalse(artistagent.connected(b"Disconnected"))
        self.assertTrue(artistagent.connected(b"connected"))
        self.assertIsNone(artistagent.connected(b""))


class ReportTest(unittest.TestCase):
    def reading(self, **kw):
        return artistagent.parse({k[len(B) + 1:]: v for k, v in table(**kw).items()})

    def test_problems(self):
        out = artistagent.problems("Artist", self.reading())
        self.assertEqual(out, [("error", "Artist: Critical alarm: Fan failed "
                                         "(node 1, card 3, port 2)")])
        out = artistagent.problems("Artist", self.reading(alarms=(), connection=2))
        self.assertEqual(out[0][0], "error")
        self.assertIn("not connected to Artist", out[0][1])

    def test_changes(self):
        old = self.reading()
        new = self.reading(alarms=((2, 1, b"PSU 2 missing", b"Node/2"),), cards=5)
        out = comms.changes("Artist", old, new)
        self.assertIn(("warning", "Artist: new Minor alarm: PSU 2 missing (node 2)"), out)
        self.assertIn(("info", "Artist: cleared: Critical alarm: Fan failed "
                               "(node 1, card 3, port 2)"), out)
        self.assertIn(("warning", "Artist: client cards 6 → 5"), out)
        self.assertTrue(comms.live(new))

    def test_config_sections(self):
        d = {"comms": dict(self.reading(), agent="192.0.2.50")}
        sections = {s["name"]: s for s in switches.device_sections(d)}
        alarm = sections["Alarms"]["rows"][0]
        self.assertEqual(alarm[0], ("Critical", "bad"))
        self.assertEqual(alarm[1][0], "Fan failed")
        system = dict((r[0][0], r[1][0]) for r in sections["System"]["rows"])
        self.assertEqual(system["Client Cards"], "6")
        self.assertEqual(system["SNMP Agent"], "192.0.2.50")


class MapTest(unittest.TestCase):
    def test_on_the_frame(self):
        """The agent's reading goes on the primary controller (joined to the frame later), not
        on the agent's computer; its alarms are issues on that device."""
        reading = dict(ReportTest.reading(ReportTest()), agent="192.0.2.50")
        model = {"devices": [
            {"id": "pc", "name": "PC-1", "kind": "other", "ips": ["192.0.2.50"]},
            {"id": "c2", "name": "Artist controller (Redundant)", "kind": "other",
             "ips": ["192.0.2.12"], "model": "Artist controller", "controller": "Redundant"},
            {"id": "c1", "name": "Artist controller (Primary)", "kind": "other",
             "ips": ["192.0.2.11"], "model": "Artist controller", "controller": "Primary"}]}
        issues = []
        comms.attach(model, {"comms": {"192.0.2.50": reading}},
                     lambda severity, text, **refs: issues.append((severity, text, refs)))
        by_id = {d["id"]: d for d in model["devices"]}
        self.assertEqual(by_id["c1"]["comms"]["system"], "artist")
        self.assertNotIn("comms", by_id["pc"])
        self.assertIn(("error", "Artist: Critical alarm: Fan failed (node 1, card 3, port 2)",
                       {"device": "c1"}), issues)
        self.assertEqual([e["device"] for e in model["comms"] if e["system"] == "artist"],
                         ["c1"])

    def test_agents_from_logins(self):
        found = comms.artist_agents([{"device": "192.0.2.50", "kind": "artist", "user": "ro"},
                                     {"device": "192.0.2.9", "kind": "ccm", "user": "x"}])
        self.assertEqual(found, [("192.0.2.50", "ro")])
        self.assertIn("artist", logins.KINDS)

    def test_controller_ports(self):
        """The two controllers joined to the frame are its Primary and Redundant controllers."""
        model = {"devices": [
            {"id": "a", "name": "Artist-Node-1-Bay-1", "kind": "dante", "dante": True,
             "manufacturer": "Riedel", "ips": ["192.0.2.21"], "macs": []},
            {"id": "b", "name": "Artist-Node-1-Bay-2", "kind": "dante", "dante": True,
             "manufacturer": "Riedel", "ips": ["192.0.2.22"], "macs": []},
            {"id": "c1", "name": "Artist controller (Primary)", "kind": "other",
             "ips": ["192.0.2.11"], "model": "Artist controller", "controller": "Primary"},
            {"id": "c2", "name": "Artist controller (Redundant)", "kind": "other",
             "ips": ["192.0.2.12"], "model": "Artist controller", "controller": "Redundant"}],
            "links": [], "flows": [], "issues": [], "switches": []}
        model = topology.join_devices(model, auto=True)
        frame = next(d for d in model["devices"] if d["id"] == "a")
        self.assertEqual(frame["model"], "Artist frame")
        self.assertEqual(sorted(p["what"] for p in frame["ports"]),
                         ["Dante", "Dante", "Primary controller", "Redundant controller"])


if __name__ == "__main__":
    unittest.main()
