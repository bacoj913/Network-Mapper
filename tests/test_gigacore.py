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
        self.assertEqual(ports[1]["poe"], {"enabled": True, "sourcing": True,
                                           "status": "delivering power"})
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


# A first-generation GigaCore 14R's pages (made-up values, in the module's formats).
GEN1 = {
    "config/switchlegend": "GC%2014R%20FOH,Front%20of%20house,x,G1-0001,x,x,00-00-00-00-20-01",
    "config/portlegend": "Desk/Amp%20rack/" + "/" * 11,
    "config/ports": "x|" + "|".join(
        "%d/a/%d/x/x/x/x/%s/x/%s" % (n, 0 if n == 3 else 1, "1Gfdx" if n != 2 else "100hdx",
                                     "Up" if n in (1, 2, 13) else "Down")
        for n in range(1, 15)),
    "config/groups": "0/ISL/ISL/13,14//#999999/0/1/0/0/0/0|"
                     "1/Management/Management///#325197/0/1/1/1/1/0|"
                     "2/Normal/Dante/1,2,3//#ff0000/0/1331/1/1/1/0|"
                     "3/Normal/Control/4,5/6/#00ff00/0/1341/1/0/1/0|"
                     "4/Normal/Group04///#aaaaaa/0/400/1/0/1/0",
    "config/poe_config": "1|x|x|1/x/x/2,2/x/x/0",
    "stat/poe_status": "x1/a/b/c/d/PoE turned ON/f/g|2/a/b/c/d/PoE turned OFF/f/g",
    "config/profile_name": "'Show%20A'",
    "config/group_igmp": json.dumps([
        {"group": 1, "snooping": True, "querier": True, "querier_ip_mode": "default",
         "querier_ip": "0.0.0.0"},
        {"group": 2, "snooping": True, "querier": True, "querier_ip_mode": "custom",
         "querier_ip": "10.0.0.50"},
        {"group": 3, "snooping": True, "querier": False, "querier_ip_mode": "default",
         "querier_ip": "0.0.0.0"}]),
    "stat/ipmc_querier_ips": json.dumps({"default": "10.0.0.8", "primary": "10.0.0.8",
                                         "secondary": "0.0.0.0"}),
    "config/group_avb": "3",
    "api/groups": json.dumps([{"group_id": 2, "ptp_clock_mode": "transparent"},
                              {"group_id": 3, "ptp_clock_mode": "boundary"}]),
    "stat/ports": "1/100/200/3000/4000/0/0/0/0/0|5/10/20/30/40/7/0/0/0/0",
}


def gen1_stand_in(password="", requests=None):
    """A first-generation GigaCore: no /api/ (404), its pages with basic auth as admin."""
    import base64

    def get(url, headers, timeout):
        if requests is not None:
            requests.append(url)
        if not url.startswith("http://"):
            raise OSError("refused")
        path = url.split("/", 3)[3]
        if path.startswith("api/") and path not in GEN1:  # (no api/device: not a Gen2)
            return 404, b""
        good = "Basic " + base64.b64encode(("admin:%s" % password).encode()).decode()
        if headers.get("Authorization") != good:
            return 401, b""
        return (200, GEN1[path].encode()) if path in GEN1 else (404, b"")
    return get


class Gen1Test(unittest.TestCase):
    def test_read(self):
        requests = []
        switch = gigacore.read("10.0.0.8", [("admin", "wrong"), ("admin", "")],
                               get=gen1_stand_in(requests=requests))
        self.assertEqual(switch["login"], ("admin", ""))
        self.assertEqual((switch["name"], switch["model"], switch["mac"], switch["serial"]),
                         ("GC 14R FOH", "GigaCore 14R", "00:00:00:00:20:01", "G1-0001"))
        self.assertEqual((switch["read_by"], switch["profile"]), ("gigacore-gen1", "Show A"))
        ports = switch["ports"]
        self.assertEqual(sorted(ports), list(range(1, 15)))
        self.assertEqual((ports[1]["up"], ports[1]["speed"], ports[1]["duplex"]),
                         (True, 1000, "full"))
        self.assertEqual((ports[2]["speed"], ports[2]["duplex"]), (100, "half"))
        self.assertEqual((ports[4]["up"], ports[4]["speed"]), (False, None))
        self.assertFalse(ports[3]["enabled"])
        self.assertEqual((ports[1]["alias"], ports[2]["alias"]), ("Desk", "Amp rack"))
        # Groups by their VLAN ID (1331), not their number (2).
        self.assertEqual((ports[1]["group"], ports[1]["untagged"]), ("Dante", [1331]))
        self.assertEqual((ports[13]["trunk"], ports[13]["tagged"]),
                         ("ISL", [1, 400, 1331, 1341]))
        self.assertEqual(switch["vlans"]["1331"]["untagged"], [1, 2, 3])
        self.assertEqual(switch["vlans"]["1341"]["tagged"], [6, 13, 14])
        self.assertEqual(switch["vlans"]["1"]["name"], "Management")
        # IGMP from config/group_igmp, with the querier's address; AVB; PTP clock mode.
        dante, control = switch["vlans"]["1331"], switch["vlans"]["1341"]
        self.assertEqual((dante["igmp"]["snooping"], dante["igmp"]["querier"],
                          dante["igmp"]["querier_address"], dante["avb"], dante["ptp_mode"]),
                         (True, True, "10.0.0.50", False, "transparent"))
        self.assertEqual((control["igmp"]["querier"], control["avb"], control["ptp_mode"]),
                         (False, True, "boundary"))
        self.assertEqual(switch["vlans"]["1"]["igmp"]["querier_address"], "10.0.0.8")
        self.assertTrue(switch["igmp"]["querier"])
        # A group's tagged ports (field 4); the ISL settings (fields 6 and 11).
        self.assertEqual((control["tagged"][0], ports[6]["tagged"]), (6, [1341]))
        self.assertEqual(switch["isl"], {"multilinkx": False, "tagged_management": False})
        # Input errors from stat/ports.
        self.assertEqual((ports[1]["in_errors"], ports[5]["in_errors"]), (0, 7))
        self.assertEqual(ports[1]["poe"]["status"], "delivering power")
        self.assertEqual(ports[2]["poe"]["status"], "disabled")
        # Read only: no page that changes a setting.
        self.assertFalse(any("group_port" in u or "?" in u for u in requests))
        model = topology.build(dict(demo.raw(), switches=demo.raw()["switches"] +
                                    [dict(switch, login=None)]))
        self.assertIn("GC 14R FOH", [s["name"] for s in model["switches"]])

    def test_devices_behind_it(self):
        """A GigaCore has no MAC table: what its neighbor learns on the port facing it is
        placed under the GigaCore (port unknown), not dropped."""
        gc = gigacore.parse_gen1("10.0.0.8", GEN1)
        ports = {i: {"name": "Port %d" % i, "ifname": "0/%d" % i, "up": True, "speed": 1000,
                     "duplex": "full", "alias": "", "in_errors": None} for i in range(1, 6)}
        sw = {"ip": "10.0.0.2", "name": "SW-FOH", "descr": "", "mac": "00:00:00:00:30:01",
              "ports": ports, "lldp": [], "read_by": "cli",
              "fdb": {"00:00:00:00:20:01": 5, "00:00:00:00:20:0d": 5,
                      "00:00:00:00:40:01": 5, "00:00:00:00:40:02": 2}}
        model = topology.build({"devices": {}, "switches": [sw, gc]})
        ids = {s["name"]: s["id"] for s in model["switches"]}
        behind = [d for d in model["devices"] if "00:00:00:00:40:01" in d["macs"]]
        self.assertEqual([(a["switch"], a["if"], a["port"]) for a in behind[0]["attachments"]],
                         [(ids["GC 14R FOH"], None, "Port unknown")])
        # Another of the GigaCore's own MACs (same block) is the GigaCore, not a device.
        self.assertFalse([d for d in model["devices"] if "00:00:00:00:20:0d" in d["macs"]])
        on_port = [d for d in model["devices"] if "00:00:00:00:40:02" in d["macs"]]
        self.assertEqual(on_port[0]["attachments"][0]["if"], 2)
        out = layout.build(model)
        self.assertTrue(out)

    def test_vlan_from_subnet(self):
        """A device behind the GigaCore (port not known) gets the VLAN its subnet is on, from
        the devices on that subnet whose port is known."""
        gc = gigacore.parse_gen1("10.0.0.8", GEN1)
        ports = {i: {"name": "Port %d" % i, "ifname": "0/%d" % i, "up": True, "speed": 1000,
                     "duplex": "full", "alias": "", "in_errors": None,
                     "untagged": [1331] if i == 2 else [], "tagged": [] if i == 2 else [1331],
                     "pvid": 1331 if i == 2 else 1} for i in range(1, 6)}
        sw = {"ip": "10.0.0.2", "name": "SW-FOH", "descr": "", "mac": "00:00:00:00:30:01",
              "ports": ports, "lldp": [], "read_by": "cli",
              "vlans": {"1331": {"name": "Dante", "untagged": [2], "tagged": [5]}},
              "fdb": {"00:00:00:00:20:01": 5, "00:00:00:00:40:01": 5,
                      "00:00:00:00:40:02": 2}}
        raw = {"devices": {}, "switches": [sw, gc],
               "arp": {"10.0.0.21": "00:00:00:00:40:02", "10.0.0.22": "00:00:00:00:40:01"},
               "interfaces": [{"name": "en0", "ip": "10.0.0.100",
                               "netmask": "255.255.255.0"}]}
        model = topology.build(raw)
        on_port = next(d for d in model["devices"] if "00:00:00:00:40:02" in d["macs"])
        behind = next(d for d in model["devices"] if "00:00:00:00:40:01" in d["macs"])
        self.assertEqual(on_port["attachments"][0]["vlan"], 1331)
        self.assertEqual((behind["attachments"][0]["vlan"],
                          behind["attachments"][0].get("vlan_from")), (1331, "subnet"))
        # Its port: VLAN 1331 is the Dante group (ports 1, 2, 3); 1 and 2 have a link.
        self.assertEqual((behind["attachments"][0]["if"], behind["attachments"][0]["port"]),
                         (None, "Port 1 or 2"))
        # The VLAN the neighbor learned it on comes first, and the only port with a link in
        # that VLAN's group (Control, 1341: ports 4 and 5, only 5 up) is its port.
        sw["fdb_vlan"] = {"00:00:00:00:40:01": 1341}
        gc["ports"][5]["up"] = True
        gc["ports"][5]["speed"] = 1000
        behind = next(d for d in topology.build(raw)["devices"]
                      if "00:00:00:00:40:01" in d["macs"])
        a = behind["attachments"][0]
        self.assertEqual((a["vlan"], a["vlan_from"], a["if"], a["port"], a["speed"]),
                         (1341, "learned", 5, "Port 5", 1000))

    def test_named_by_lldp(self):
        """A device the map knows only from a switch's MAC table (on a VLAN this computer has
        no address on) takes the name and address its LLDP entry gives: a Bolero antenna."""
        from dante_mapper import comms
        ports = {i: {"name": "Port %d" % i, "ifname": "0/%d" % i, "up": True, "speed": 1000,
                     "duplex": "full", "alias": "", "in_errors": None} for i in range(1, 6)}
        sw = {"ip": "10.0.0.2", "name": "SW-FOH", "descr": "", "mac": "00:00:00:00:30:01",
              "ports": ports, "read_by": "cli", "fdb": {"00:19:7c:00:9d:98": 3},
              "lldp": [{"local_if": 3, "chassis": "00:19:7c:00:9d:98", "port": "eth0",
                        "sys_name": "BOLERO-ANT-1", "addresses": ["192.168.50.11"]}]}
        model = topology.build({"devices": {}, "switches": [sw]})
        antenna = next(d for d in model["devices"] if "00:19:7c:00:9d:98" in d["macs"])
        self.assertEqual((antenna["name"], antenna["ips"], antenna["attachments"][0]["if"]),
                         ("BOLERO-ANT-1", ["192.168.50.11"], 3))
        self.assertIn("bolero", [s for _, s, _ in comms.candidates(model, {})])

    def test_querier_check(self):
        """IGMP: a group whose querier is on has one; an unused group (only on the ISL) is not
        checked; a group in use with no querier is an error."""
        gc = gigacore.parse_gen1("10.0.0.8", GEN1)
        texts = [i["text"] for i in topology.build({"devices": {}, "switches": [gc]})["issues"]
                 if "no querier" in i["text"]]
        self.assertEqual(len(texts), 1, texts)
        self.assertIn("1341", texts[0])

    def test_refused(self):
        with self.assertRaises(gigacore.GigaCoreError) as caught:
            gigacore.read("10.0.0.8", [("admin", "wrong")], get=gen1_stand_in("secret"))
        self.assertIn("login refused", str(caught.exception))

    def test_structure(self):
        lines = []
        gigacore.structure("10.0.0.8", [("admin", "")], get=gen1_stand_in(),
                           say=lines.append)
        text = "\n".join(lines)
        self.assertIn("first-generation GigaCore, logged in as admin (no password)", text)
        self.assertIn("config/ports:", text)
        self.assertIn("stat/dyna_mac: not answered", text)
        for value in ("FOH", "Dante", "Show", "G1-0001"):
            self.assertNotIn(value, text.replace("10.0.0.8", ""))


if __name__ == "__main__":
    unittest.main()
