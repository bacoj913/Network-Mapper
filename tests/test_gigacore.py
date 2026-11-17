"""Luminex GigaCore (second generation) read over its REST API, and shown as a switch."""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from dante_mapper import demo, gigacore, layout, topology  # noqa: E402

API = {
    "device": {"name": "GC-STAGE", "description": "Stage", "serial": "S0001",
               "mac_address": "00:00:00:00:10:01", "model": "GigaCore 16i"},
    "ports/port": [
        {"port_number": 1, "legend": "FOH", "enabled": True, "protected": False,
         "link_state": "up_1G", "member_of": {"id": 1, "type": "group"}},
        {"port_number": 2, "legend": "", "enabled": True, "protected": True,
         "link_state": "down", "member_of": {"id": 2, "type": "group"}},
        {"port_number": 15, "legend": "ISL", "enabled": True, "protected": False,
         "link_state": "up_10G", "member_of": {"id": 1, "type": "trunk"}}],
    "groups/group": [{"group_id": 1, "name": "Dante", "color": "#ff0000"},
                     {"group_id": 2, "name": "Control", "color": "#00ff00"}],
    "trunks/trunk": [{"trunk_id": 1, "name": "ISL", "color": "#0000ff"}],
    "poe/capable": True,
    "poe/ports": [{"port_number": 1, "enabled": True, "indication": "sourcing"}],
    "config/name": "Show A",
}


def stand_in(password="secret", requests=None):
    """A GigaCore's API: answers with API when the login matches (or no password is set)."""
    import base64

    def get(url, headers, timeout):
        if requests is not None:
            requests.append(url)
        if not url.startswith("http://"):
            raise OSError("refused")
        auth = headers.get("Authorization", "")
        good = "Basic " + base64.b64encode(("admin:%s" % password).encode()).decode()
        if password and auth != good:
            return 401, b""
        path = url.split("/api/", 1)[1]
        if path not in API:
            return 404, b""
        return 200, json.dumps(API[path]).encode()
    return get


class GigaCoreTest(unittest.TestCase):
    def test_read(self):
        requests = []
        switch = gigacore.read("10.0.0.9", [("admin", ""), ("admin", "secret")],
                               get=stand_in(requests=requests))
        self.assertEqual(switch["login"], ("admin", "secret"))  # (the factory login refused)
        self.assertEqual((switch["name"], switch["model"], switch["mac"]),
                         ("GC-STAGE", "GigaCore 16i", "00:00:00:00:10:01"))
        self.assertEqual(switch["read_by"], "gigacore")
        ports = switch["ports"]
        self.assertTrue(ports[1]["up"])
        self.assertEqual((ports[1]["speed"], ports[15]["speed"], ports[2]["speed"]),
                         (1000, 10000, None))
        self.assertEqual(gigacore.link_speed("up_100M"), 100)
        self.assertFalse(ports[2]["up"])
        self.assertEqual((ports[1]["alias"], ports[1]["group"]), ("FOH", "Dante"))
        self.assertEqual(ports[1]["poe"], {"enabled": True, "sourcing": True})
        self.assertEqual(ports[15]["trunk"], "ISL")
        self.assertEqual(switch["vlans"]["1"]["untagged"], [1])
        self.assertEqual(switch["vlans"]["1"]["tagged"], [15])
        self.assertEqual(switch["profile"], "Show A")
        self.assertTrue(all("/api/" in u and "?" not in u for u in requests))  # (GET only)

    def test_refused_and_absent(self):
        with self.assertRaises(gigacore.GigaCoreError) as caught:
            gigacore.read("10.0.0.9", [("admin", "wrong")], get=stand_in())
        self.assertIn("login refused", str(caught.exception))

        def nothing(url, headers, timeout):
            return 404, b""
        with self.assertRaises(gigacore.GigaCoreError) as caught:
            gigacore.read("10.0.0.9", get=nothing)
        self.assertIn("no GigaCore API", str(caught.exception))

    def test_on_the_map(self):
        """A GigaCore read this way is a switch on the map, its groups as VLANs."""
        raw = demo.raw()
        switch = gigacore.read("10.0.0.9", [("admin", "secret")], get=stand_in())
        switch.pop("login")
        raw["switches"].append(switch)
        model = topology.build(raw)
        self.assertIn("GC-STAGE", [s["name"] for s in model["switches"]])
        layout.build(model)

    def test_structure(self):
        lines = []
        gigacore.structure("10.0.0.9", [("admin", "secret")], get=stand_in(), say=lines.append)
        text = "\n".join(lines)
        self.assertIn("logged in as admin (with a password)", text)
        self.assertIn("ports/port: 3 records; fields", text)
        self.assertIn("lldp: not answered", text)
        for value in ("GC-STAGE", "FOH", "secret", "Show A"):
            self.assertNotIn(value, text)


if __name__ == "__main__":
    unittest.main()
