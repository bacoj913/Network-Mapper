"""L-Acoustics HTTP API (lacoustics.py): an LS10 read as a switch (ports, LLDP neighbors,
health), the reader against a stand-in device, the LLDP hook, and the map: amps placed on
their LS10 by its LLDP, and the amps' clock path tied to that LS10 (any number of LS10s)."""

import http.server
import json
import os
import sys
import threading
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from dante_mapper import cli, demo, engine, lacoustics, topology  # noqa: E402


def ls10_data(name="LS10-A", mac="00:1B:92:00:5A:10", neighbors=None, mains=True):
    """A made-up LS10 data model: port 3 up (an amp heard over LLDP), port 9 up with a gPTP
    error, the others down."""
    ports = []
    for n in range(1, 11):
        up = n in (3, 9)
        ports.append({"index": n, "enable": True, "error_count": 2 if n == 9 else 0,
                      "link": {"state": "up" if up else "down", "speed": "1000",
                               "duplex": "full"},
                      "status": {"report": "error" if n == 9 else ("ok" if up else "idle"),
                                 "error": "pdelay" if n == 9 else "none", "warning": "none"},
                      "rstp": {"state": "forwarding", "role": "designated"},
                      "gptp": {"capable": n != 9, "pdelay": 510 if up else 0},
                      "bandwidth": {"max": 750000, "used": 6000 if n == 3 else 0}})
    lldp = [{"chassis_id": "", "ip": "0.0.0.0", "system_desc": "", "port_desc": ""}
            for _ in range(10)]
    for port, (chassis, ip) in (neighbors or {}).items():
        lldp[port - 1] = {"chassis_id": chassis, "ip": ip, "system_desc": "LA7.16",
                          "port_desc": "AVB 1"}
    return {"info": {"name": "LS10", "firmware_version": "2.17.0.8", "serial": "1700000001",
                     "mac": mac, "unit_name": name},
            "bridge": {"port": ports, "error": False, "gptp": {"gm_id": "0x001B92FFFE000001"}},
            "lldp": {"port": lldp},
            "power": {"status": {"mains": mains, "inp24v": False, "out24v": True,
                                 "internal": True}},
            "monitor": {"state": "READY", "error": "ok"}}


class ParseTest(unittest.TestCase):
    def test_switch(self):
        sw = lacoustics.ls10_switch("192.0.2.53", ls10_data(neighbors={
            3: ("00:1B:92:00:10:01", "192.0.2.61")}), topology.link_meters)
        self.assertEqual((sw["name"], sw["mac"], sw["read_over"]),
                         ("LS10-A", "00:1b:92:00:5a:10", "HTTP API"))
        self.assertEqual(len(sw["ports"]), 10)
        p3 = sw["ports"]["3"]
        self.assertTrue(p3["up"])
        self.assertEqual((p3["speed"], p3["duplex"]), (1000, "full"))
        self.assertEqual(p3["cable"]["source"], "gptp")
        self.assertFalse(sw["ports"]["1"]["up"])
        self.assertEqual(sw["fdb"], {"00:1b:92:00:10:01": 3})
        self.assertEqual(sw["lldp"][0]["addresses"], ["192.0.2.61"])
        sensors = {s["name"]: s for s in sw["health"]["sensors"]}
        self.assertTrue(sensors["Mains Power"]["ok"])
        self.assertTrue(sensors["24 V Input"]["ok"])  # (a backup supply: off is not a fault)
        self.assertEqual(sensors["Device State"]["text"], "Ready")

    def test_problems(self):
        sw = lacoustics.ls10_switch("192.0.2.53", ls10_data(mains=False))
        out = lacoustics.port_problems(sw)
        self.assertIn(("error", "LS10-A Port 9: port error (gPTP peer delay too long: cable "
                                "too long, or a non-AVB switch between)"), out)
        self.assertTrue(any("gPTP not running" in t for _, t in out))
        issues = []
        topology._check_health(dict(sw, id="ls10"), issues)
        self.assertTrue(any("Mains Power: Off" in i["text"] for i in issues))


class _Handler(http.server.BaseHTTPRequestHandler):
    data = {}
    refuse = False

    def do_GET(self):
        if self.refuse:
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Digest realm="api", nonce="abc", qop="auth"')
            self.end_headers()
            return
        node = self.data
        for part in [p for p in self.path.split("/")[2:] if p]:
            node = node[part]
        body = json.dumps(node).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass


class ReaderTest(unittest.TestCase):
    def serve(self, refuse=False):
        handler = type("H", (_Handler,), {"data": ls10_data(), "refuse": refuse})
        server = http.server.HTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_address[1]

    def test_read(self):
        port = self.serve()
        data, login = lacoustics.read("127.0.0.1", lacoustics.FACTORY_LOGINS, port=port)
        self.assertIsNone(login)  # (authentication off: no login needed)
        self.assertTrue(lacoustics.is_switch(data))
        self.assertEqual(lacoustics.get("127.0.0.1", "/api/info/name", port=port), "LS10")

    def test_refused(self):
        port = self.serve(refuse=True)
        with self.assertRaises(lacoustics.LAcousticsError) as err:
            lacoustics.read("127.0.0.1", [("admin", "wrong")], timeout=1.0, port=port)
        self.assertIn("login refused", str(err.exception))

    def test_logins(self):
        tries = topology.lacoustics_logins(
            [{"kind": "lacoustics", "ip": "192.0.2.53", "user": "tech",
              "password": "made-up"}], "192.0.2.53")
        self.assertEqual(tries[:2], list(lacoustics.FACTORY_LOGINS))
        self.assertIn(("tech", "made-up"), tries)
        from dante_mapper import company, logins
        self.assertIn("lacoustics", logins.KINDS)
        self.assertIn("lacoustics", company.LOGIN_KINDS)


class HeardTest(unittest.TestCase):
    def test_ls10_heard_over_lldp(self):
        state = cli.State(engine.args_from({}))
        raw = {"switches": [], "switch_errors": {"192.0.2.53": "no answer"}}
        heard = {"chassis_mac": "00:1b:92:00:5a:10", "platform": "LS10"}

        def read(ip):
            return lacoustics.ls10_switch(ip, ls10_data())
        self.assertTrue(state._heard_lacoustics(raw, heard, ["192.0.2.53"], read))
        self.assertEqual(raw["switches"][0]["name"], "LS10-A")
        self.assertNotIn("192.0.2.53", raw["switch_errors"])
        self.assertFalse(state._heard_lacoustics(raw, {"chassis_mac": "28:94:01:00:00:01",
                                                       "platform": "M4250"}, ["192.0.2.9"]))


class RereadTest(unittest.TestCase):
    def test_reread_after_scan(self):
        """After a scan, the switches last heard over LLDP are read again."""
        state = cli.State(engine.args_from({}))
        raw = {"neighbors": {"en16": {"address": "192.0.2.53", "chassis_mac":
                                      "00:1b:92:00:5a:10"}}}
        state.raw, state.scanning = raw, False
        seen = []
        state.read_heard = lambda heard: seen.append(heard)
        state._reread_heard(raw)
        self.assertEqual(seen, [raw["neighbors"]])


class MapTest(unittest.TestCase):
    def raw(self, two=False):
        raw = demo.raw()
        raw["switches"] = []
        # (two different amps: the demo's MILAN-AMP-1 is one amp on two networks)
        amps = [e for e in raw["avb"]["entities"]
                if e["entity_name"] in ("LA12X-SIDEFILL", "LA7.16-FRONTFILL")]
        clock = {}
        for n, amp in enumerate(amps[:2]):
            ls10 = "001b92fffe00abc%d" % (n if two else 0)  # (each LS10's own clock identity)
            amp["as_path"] = ["0011220000ff0003", ls10]
            clock[amp["entity_name"]] = ls10
        a, b = amps[0], amps[1]
        if two:  # two LS10s, each with one amp heard over LLDP
            raw["switches"].append(lacoustics.ls10_switch("192.0.2.53", ls10_data(
                "LS10-A", "00:1b:92:00:5a:10", {3: (a["mac"], "")})))
            raw["switches"].append(lacoustics.ls10_switch("192.0.2.54", ls10_data(
                "LS10-B", "00:1b:92:00:8b:10", {3: (b["mac"], "")})))
        else:  # one LS10, only amp A heard over LLDP; B (no LLDP) has the same clock path
            raw["switches"].append(lacoustics.ls10_switch("192.0.2.53", ls10_data(
                "LS10-A", "00:1b:92:00:5a:10", {3: (a["mac"], "")})))
        return raw, a, b

    def switch_of(self, model, name):
        d = next(d for d in model["devices"] if d["name"] == name)
        sw = {s["id"]: s["name"] for s in model["switches"]}
        return [(sw.get(a["switch"]), a.get("if")) for a in d["attachments"]]

    def test_one_ls10(self):
        raw, a, b = self.raw()
        model = topology.build(raw)
        self.assertEqual(self.switch_of(model, a["entity_name"]), [("LS10-A", 3)])
        self.assertEqual(self.switch_of(model, b["entity_name"]), [("LS10-A", None)])
        self.assertFalse([d for d in model["devices"] if d["id"].startswith("avb-bridge-")])

    def test_port_mac_is_the_amp(self):
        """The LS10's LLDP names the amp by its built-in switch port's MAC (next to its own) and
        its model only: that is the amp already on the map, on that port, with no second
        "LA12X" device."""
        raw, a, b = self.raw()
        # (the demo's amps have consecutive MACs: these two are apart, as real amps are)
        a["mac"], b["mac"] = "00:1b:92:00:40:10", "00:1b:92:00:60:20"
        port_mac = "00:1b:92:00:40:12"  # (amp A's built-in switch port)
        raw["switches"][0] = lacoustics.ls10_switch("192.0.2.53", ls10_data(
            "LS10-A", "00:1b:92:00:5a:10", {3: (port_mac, "")}))
        model = topology.build(raw)
        self.assertEqual(self.switch_of(model, a["entity_name"]), [("LS10-A", 3)])
        self.assertEqual(self.switch_of(model, b["entity_name"]), [("LS10-A", None)])
        self.assertFalse([d for d in model["devices"] if d["name"] == "LA7.16"])
        self.assertFalse([d for d in model["devices"] if d["id"] == "mac-" + port_mac.replace(
            ":", "")])

    def test_two_ls10s(self):
        raw, a, b = self.raw(two=True)
        model = topology.build(raw)
        self.assertEqual(self.switch_of(model, a["entity_name"]), [("LS10-A", 3)])
        self.assertEqual(self.switch_of(model, b["entity_name"]), [("LS10-B", 3)])
        self.assertFalse([d for d in model["devices"] if d["id"].startswith("avb-bridge-")])


if __name__ == "__main__":
    unittest.main()
