"""Every device that answers SNMP describes itself (asked in the switch search's one request):
its description is kept, and its name names a device nothing else named (an RTS unit's
control port), which then joins the Dante device of that name."""

import importlib.util
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))

from dante_mapper import demo, snmp, topology  # noqa: E402
from test_mapper import FakeAgent  # noqa: E402


class ProbeTest(unittest.TestCase):
    def test_system(self):
        agent = FakeAgent({snmp.SYS_NAME: b"FOH-CONSOLE", snmp.SYS_DESCR: b"RTS ODIN\r\nv2.4",
                           snmp.SYS_OBJECT_ID: "1.3.6.1.4.1.99999.1",
                           snmp.SYS_UPTIME: (snmp.TIMETICKS, 360000)})
        try:
            system = {}
            answer = snmp.probe("127.0.0.1", ("public",), 0.5, agent.port, system)
            systems = {}
            found = snmp.find_switches(["127.0.0.1"], ("public",), timeout=0.5,
                                       port=agent.port, systems=systems)
        finally:
            agent.close()
        self.assertEqual(answer, ("public", "FOH-CONSOLE", 0))  # (as before: not a switch)
        self.assertEqual(system, {"name": "FOH-CONSOLE", "descr": "RTS ODIN v2.4",
                                  "object_id": "1.3.6.1.4.1.99999.1", "uptime": 3600})
        self.assertEqual(found, [])
        self.assertEqual(systems["127.0.0.1"]["name"], "FOH-CONSOLE")


class WalkTest(unittest.TestCase):
    def test_walk(self):
        agent = FakeAgent({snmp.SYS_NAME: b"V-ODIN", "1.3.6.1.4.1.99999.1.1.0": 42})
        try:
            lines = snmp.walk_text("127.0.0.1", "public", "1.3.6.1", agent.port, 0.5)
        finally:
            agent.close()
        self.assertEqual(lines, ["1.3.6.1.2.1.1.5.0 = V-ODIN", "1.3.6.1.4.1.99999.1.1.0 = 42"])


class MapTest(unittest.TestCase):
    def raw(self):
        raw = demo.raw_for("comms")
        ip = next(d["ips"][0] for d in topology.build(demo.raw_for("comms"))["devices"]
                  if topology.unresolved(d) and d["ips"])
        raw["snmp_system"] = {ip: {"name": "FOH-CONSOLE", "descr": "RTS ODIN v2.4"}}
        return raw, ip

    def test_named_and_joined(self):
        raw, ip = self.raw()
        model = topology.build(raw)
        port = next(d for d in model["devices"] if ip in d["ips"])
        self.assertEqual((port["name"], port["snmp_name"]), ("FOH-CONSOLE", "FOH-CONSOLE"))
        joined = topology.join_devices(model, auto=True)
        unit = next(d for d in joined["devices"] if ip in d["ips"])
        self.assertTrue(unit.get("dante"))
        self.assertIn("Control", [p["what"] for p in unit.get("ports") or []])
        self.assertEqual(unit["snmp"]["descr"], "RTS ODIN v2.4")

    def test_named_device_kept(self):
        """A device already named (a Dante device) keeps its name; its description is kept."""
        raw = demo.raw_for("comms")
        model = topology.build(raw)
        dante = next(d for d in model["devices"] if d.get("dante") and d["ips"])
        raw["snmp_system"] = {dante["ips"][0]: {"name": "SOMETHING-ELSE", "descr": "X"}}
        again = next(d for d in topology.build(raw)["devices"] if d["id"] == dante["id"])
        self.assertEqual(again["name"], dante["name"])
        self.assertEqual(again["snmp"]["descr"], "X")

    @unittest.skipUnless(importlib.util.find_spec("PySide6"), "PySide6 not installed")
    def test_config_section(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from dante_mapper.gui import switches
        d = {"id": "x", "name": "V-ODIN", "snmp": {"name": "V-ODIN", "descr": "RTS ODIN",
                                                   "uptime": 93784}}
        section = next(s for s in switches.device_sections(d) if s["name"] == "SNMP")
        rows = {r[0][0]: r[1][0] for r in section["rows"]}
        self.assertEqual(rows["Uptime"], "1 d 2 h 03 min")


if __name__ == "__main__":
    unittest.main()
