"""Naming network gear without SNMP (gear.py): LLDP and CDP announcements, Netgear's and
Ubiquiti's discovery, web page titles and SSH greetings; and how the map shows it."""

import re
import os
import socket
import struct
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from dante_mapper import cli, demo, engine, gear, netif, roles, topology  # noqa: E402


def lldp_frame(name="SW-STAGE", port="gi1/0/12", address="192.168.10.99",
               chassis="00:11:22:33:44:55"):
    """An LLDP frame as a switch sends it."""
    def tlv(kind, value):
        return struct.pack(">H", (kind << 9) | len(value)) + value
    mac = bytes.fromhex(chassis.replace(":", ""))
    body = (tlv(1, b"\x04" + mac) + tlv(2, b"\x05" + port.encode()) + tlv(3, b"\x00\x78") +
            tlv(5, name.encode()) + tlv(6, b"Cisco IOS Software, C2960X") +
            tlv(8, b"\x05\x01" + socket.inet_aton(address) + b"\x02\x00\x00\x00\x01\x00") +
            tlv(0, b""))
    return bytes.fromhex("0180c200000e") + mac + b"\x88\xcc" + body


def cdp_frame(name="SW-FOH", port="GigabitEthernet0/7", address="192.168.10.98"):
    """A CDP frame (802.3 with LLC / SNAP) as a Cisco switch sends it."""
    def tlv(kind, value):
        return struct.pack(">HH", kind, 4 + len(value)) + value
    addresses = struct.pack(">I", 1) + b"\x01\x01\xcc" + struct.pack(">H", 4) + \
        socket.inet_aton(address)
    body = b"\x02\xb4\x00\x00" + tlv(1, name.encode()) + tlv(2, addresses) + \
        tlv(3, port.encode()) + tlv(6, b"cisco WS-C2960X-24PS-L")
    payload = b"\xaa\xaa\x03\x00\x00\x0c\x20\x00" + body
    return bytes.fromhex("01000ccccccc") + bytes(6) + struct.pack(">H", len(payload)) + payload


class ParseTest(unittest.TestCase):
    """What gear says, read from the bytes it sends."""

    def test_lldp_addresses_per_vlan(self):
        """A Netgear M4250 announces 169.254.100.100 (VLAN 1, no DHCP) and its real management
        address on VLAN 99: both are kept, the real one is the address, and the management
        VLAN and port VLAN are read."""
        def tlv(kind, value):
            return struct.pack(">H", (kind << 9) | len(value)) + value

        def mgmt(ip):
            return tlv(8, b"\x05\x01" + socket.inet_aton(ip) + b"\x02\x00\x00\x00\x01\x00")
        body = (tlv(1, b"\x04" + bytes(6)) + tlv(2, b"\x05g1") + tlv(3, b"\x00\x78") +
                tlv(5, b"switch") + mgmt("169.254.100.100") + mgmt("10.21.81.44") +
                tlv(127, b"\x00\x80\xc2\x01\x00\x01") +
                tlv(127, b"\x00\x80\xc2\x06\x00\x63") + tlv(0, b""))
        info = gear.parse_lldp(body)
        self.assertEqual((info["address"], info["addresses"], info["pvid"], info["mgmt_vlan"]),
                         ("10.21.81.44", ["169.254.100.100", "10.21.81.44"], 1, 99))

    def test_lldp_reserved_address_family(self):
        """Netgear M4250 firmware that announces its IPv4 management address with address
        family 0 ("reserved" on its web page): the address is still read."""
        def tlv(kind, value):
            return struct.pack(">H", (kind << 9) | len(value)) + value
        body = (tlv(1, b"\x04" + bytes(6)) + tlv(2, b"\x05g2") + tlv(3, b"\x00\x78") +
                tlv(5, b"switch") +
                tlv(8, b"\x05\x00" + socket.inet_aton("192.168.0.239") +
                    b"\x02\x00\x00\x00\x01\x00") + tlv(0, b""))
        self.assertEqual(gear.parse_lldp(body)["address"], "192.168.0.239")

    def test_lldp(self):
        """An LLDP announcement: the switch's name, port, address and chassis MAC."""
        info = gear.parse_neighbor(lldp_frame())
        self.assertEqual((info["protocol"], info["name"], info["port"], info["address"],
                          info["chassis_mac"]),
                         ("LLDP", "SW-STAGE", "gi1/0/12", "192.168.10.99", "00:11:22:33:44:55"))

    def test_cdp(self):
        """A CDP announcement: the switch's name, port, address and platform."""
        info = gear.parse_neighbor(cdp_frame())
        self.assertEqual((info["protocol"], info["name"], info["port"], info["address"],
                          info["platform"]),
                         ("CDP", "SW-FOH", "GigabitEthernet0/7", "192.168.10.98",
                          "cisco WS-C2960X-24PS-L"))

    def test_nsdp(self):
        """A Netgear switch's NSDP answer: model, name, MAC, address, firmware."""
        request = gear.nsdp_request(bytes(6))
        self.assertEqual((len(request), request[24:28]), (32 + 5 * 4 + 4, b"NSDP"))

        def tlv(kind, value):
            return struct.pack(">HH", kind, len(value)) + value
        reply = bytearray(request[:32])
        reply[1] = 2
        reply += (tlv(1, b"GS308EP") + tlv(3, b"stage-left") +
                  tlv(4, bytes.fromhex("94a67e010203")) + tlv(6, socket.inet_aton("10.0.0.9")) +
                  tlv(13, b"1.0.0.8") + struct.pack(">HH", 0xFFFF, 0))
        info = gear.parse_nsdp(bytes(reply))
        self.assertEqual((info["model"], info["name"], info["mac"], info["ip"],
                          info["firmware"], info["maker"]),
                         ("GS308EP", "stage-left", "94:a6:7e:01:02:03", "10.0.0.9", "1.0.0.8",
                          "NETGEAR"))
        self.assertIsNone(gear.parse_nsdp(bytes(request)))  # a request, not an answer

    def test_ubiquiti(self):
        """A Ubiquiti device's discovery answer: model, name, address, firmware."""
        def tlv(kind, value):
            return bytes([kind]) + struct.pack(">H", len(value)) + value
        body = (tlv(0x02, bytes.fromhex("245a4c010203") + socket.inet_aton("10.0.0.20")) +
                tlv(0x03, b"UAP.6.5.62") + tlv(0x0B, b"ap-foh") + tlv(0x14, b"U6-Lite"))
        info = gear.parse_ubnt(b"\x01\x00" + struct.pack(">H", len(body)) + body)
        self.assertEqual((info["ip"], info["name"], info["model"], info["mac"], info["maker"]),
                         ("10.0.0.20", "ap-foh", "U6-Lite", "24:5a:4c:01:02:03", "Ubiquiti"))

    def test_title(self):
        """A web page's title, tidied."""
        self.assertEqual(gear._title(b"<html><TITLE>\n NETGEAR  GS308EP </title>"),
                         "NETGEAR GS308EP")
        self.assertIsNone(gear._title(b"<html>no title</html>"))


class IdentifyTest(unittest.TestCase):
    """A device's web page title and SSH greeting, from real (local) servers."""

    def setUp(self):
        """A web server and an SSH-like greeter on this computer, on free ports."""
        class Page(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Server", "lighttpd")
                self.end_headers()
                self.wfile.write(b"<html><title>NETGEAR GS308EP</title></html>")

            def log_message(self, *_):
                pass
        self.web = HTTPServer(("127.0.0.1", 0), Page)
        threading.Thread(target=self.web.serve_forever, daemon=True).start()
        self.ssh = socket.socket()
        self.ssh.bind(("127.0.0.1", 0))
        self.ssh.listen(1)

        def greet():
            conn, _ = self.ssh.accept()
            conn.sendall(b"SSH-2.0-Cisco-1.25\r\n")
            conn.close()
        threading.Thread(target=greet, daemon=True).start()
        self.saved = gear.WEB_PORTS, gear.SSH_PORT
        gear.WEB_PORTS = ((self.web.server_port, False),)
        gear.SSH_PORT = self.ssh.getsockname()[1]

    def tearDown(self):
        """Stop the servers and put the ports back."""
        gear.WEB_PORTS, gear.SSH_PORT = self.saved
        self.web.shutdown()
        self.web.server_close()
        self.ssh.close()

    def test_identify(self):
        """The page's title, its server, and the SSH greeting."""
        info = gear.identify("127.0.0.1")
        self.assertEqual((info["web_title"], info["ssh"]),
                         ("NETGEAR GS308EP", "SSH-2.0-Cisco-1.25"))
        self.assertIn("BaseHTTP", info["web_server"])  # (Python's own server says so first)


class MapTest(unittest.TestCase):
    """What gear said, on the map."""

    def test_named_and_typed(self):
        """A Netgear switch, a UniFi access point and a device whose web page names it are
        named and typed; the switch this computer hears over LLDP is a switch, with this
        computer under it."""
        raw = demo.raw()
        raw["switches"] = []
        raw["arp"]["10.0.0.9"] = "94:a6:7e:01:02:03"
        raw["arp"]["10.0.0.30"] = "00:11:22:aa:bb:cc"
        raw["gear"] = {
            "10.0.0.9": {"ip": "10.0.0.9", "model": "GS308EP", "name": "stage-left",
                         "mac": "94:a6:7e:01:02:03", "maker": "NETGEAR",
                         "source": "Netgear NSDP", "firmware": "1.0.0.8"},
            "10.0.0.20": {"ip": "10.0.0.20", "model": "U6-Lite", "name": "ap-foh",
                          "maker": "Ubiquiti", "source": "Ubiquiti discovery"}}
        raw["web"] = {"10.0.0.30": {"web_title": "Cisco CBS250-24P switch"}}
        raw["neighbors"] = {"en0": {"protocol": "LLDP", "name": "SW-STAGE",
                                    "port": "gi1/0/12", "address": "192.168.10.97"}}
        model = topology.build(raw)
        by_ip = {d["ips"][0]: d for d in model["devices"] if d.get("ips")}
        self.assertEqual((by_ip["10.0.0.9"]["name"], by_ip["10.0.0.9"]["role"],
                          by_ip["10.0.0.9"]["model"]), ("stage-left", "Switch", "GS308EP"))
        self.assertEqual((by_ip["10.0.0.20"]["name"], by_ip["10.0.0.20"]["role"]),
                         ("ap-foh", "Wi-Fi access point"))
        self.assertEqual(by_ip["10.0.0.30"]["role"], "Switch")
        stage = by_ip["192.168.10.97"]
        self.assertEqual((stage["name"], stage["role"], stage["kind"]),
                         ("SW-STAGE", "Switch", "network"))
        me = next(d for d in model["devices"] if d.get("card") == "en0")  # the card that heard it
        self.assertEqual(me["behind"], stage["id"])
        self.assertEqual(me["uplinks"][0]["port"], "gi1/0/12")

    def test_two_cards_on_one_subnet(self):
        """Wi-Fi and a cable to a switch, both on 192.168.0.0/24 but separate networks: the
        switch heard over LLDP on the cable is one node (with the address it announces), and
        the devices reached over Wi-Fi are not placed behind it."""
        from dante_mapper import layout
        raw = demo.raw()
        raw["switches"] = []
        raw["interfaces"] = [
            {"name": "en0", "ip": "192.168.0.20", "netmask": "255.255.255.0"},
            {"name": "en7", "ip": "192.168.0.50", "netmask": "255.255.255.0"}]
        raw["arp"] = {"192.168.0.30": "aa:00:00:00:00:30", "192.168.0.31": "aa:00:00:00:00:31",
                      "192.168.0.239": "28:94:01:00:02:39"}
        raw["arp_cards"] = {"192.168.0.30": "en0", "192.168.0.31": "en0",
                            "192.168.0.239": "en7"}
        raw["names"] = {"192.168.0.239": "sw-0-239.office.lan"}
        raw["neighbors"] = {"en7": {"protocol": "LLDP", "name": "SW-STAGE", "port": "0/2",
                                    "address": "192.168.0.239",
                                    "addresses": ["192.168.0.239"],
                                    "chassis_mac": "28:94:01:00:02:00"}}
        model = topology.build(raw)
        switch = [d for d in model["devices"] if "192.168.0.239" in (d.get("ips") or [])]
        self.assertEqual([d["name"] for d in switch], ["SW-STAGE"])
        laptops = [d for d in model["devices"] if (d.get("ips") or [""])[0] in
                   ("192.168.0.30", "192.168.0.31")]
        self.assertEqual([d.get("behind") for d in laptops], [None, None])
        self.assertEqual({d["via"] for d in laptops}, {"en0"})
        lay = layout.build(model)
        hub = next(h for h in lay.hubs if h.id == switch[0]["id"])
        self.assertIsNone(hub.parent)
        self.assertFalse([d for d, _ in hub.devices if d in laptops])
        self.assertEqual(layout.check(lay), [])

    def test_management_address_prefers_10(self):
        """Of a switch's announced addresses, a 10.x one is its management address; a factory
        default (192.168.0.239, 169.254.100.100) only when it has no other."""
        info = {}
        gear._addresses(info, ["192.168.0.239", "172.16.0.5", "10.21.0.53"])
        self.assertEqual(info["address"], "10.21.0.53")
        gear._addresses(info, ["192.168.0.239", "172.16.0.5"])
        self.assertEqual(info["address"], "172.16.0.5")
        gear._addresses(info, ["169.254.100.100", "192.168.0.239"])
        self.assertEqual(info["address"], "192.168.0.239")

    def test_switch_alternating_addresses_is_stable(self):
        """A Netgear M4250 alternates LLDP frames with its out-of-band address (off this
        computer's subnet) and its management address, heard on two cards: one map entry, the
        same whichever frame came last, with no "not on this computer's subnet" warning."""
        oob = {"protocol": "LLDP", "name": "SW-A", "port": "0/23", "chassis_mac":
               "28:94:01:00:00:01", "address": "192.168.0.239", "addresses": ["192.168.0.239"]}
        mgmt = dict(oob, address="10.21.0.53", addresses=["10.21.0.53"])
        record = gear.merge_neighbor(None, oob)
        record = gear.merge_neighbor(record, mgmt)
        self.assertEqual(record["addresses"], ["192.168.0.239", "10.21.0.53"])
        self.assertEqual(gear.merge_neighbor(record, dict(oob, name="SW-B",
                                                          chassis_mac="aa:00:00:00:00:02")
                                             )["addresses"], ["192.168.0.239"])

        def build(neighbors):
            raw = demo.raw()
            raw["switches"] = []
            raw["interfaces"] = [
                {"name": "en16", "ip": "10.21.0.130", "netmask": "255.252.0.0"},
                {"name": "en17", "ip": "169.254.1.2", "netmask": "255.255.0.0"}]
            raw["arp"]["10.21.0.53"] = "28:94:01:00:00:40"
            raw["names"] = {"10.21.0.53": "sw-a-dns"}
            raw["neighbors"] = neighbors
            model = topology.build(raw)
            found = [d for d in model["devices"] if "10.21.0.53" in (d.get("ips") or []) or
                     "192.168.0.239" in (d.get("ips") or [])]
            subnet = [i for i in model["issues"] if "subnet" in i["text"] and
                      "SW-A" in i["text"]]
            return [(d["id"], d["name"]) for d in found], subnet
        ids = {tuple(build({"en16": record})[0]),
               tuple(build({"en16": gear.merge_neighbor(None, mgmt)})[0]),
               tuple(build({"en16": record, "en17": oob})[0]),
               tuple(build({"en16": mgmt, "en17": oob})[0])}
        self.assertEqual(len(ids), 1)
        self.assertEqual(len(next(iter(ids))), 1)
        self.assertEqual(next(iter(ids))[0][1], "SW-A")
        self.assertEqual(build({"en16": record})[1], [])
        # Heard only at the OOB address: it is the one in use, so it is shown.
        self.assertIn("SW-A", [name for _, name in build({"en17": oob})[0]])

    def test_avb_switch_from_clock_path(self):
        """A Milan device's clock path names the AVB switch it is on: on the map, with the
        device under it, when no switch was read over SNMP."""
        raw = demo.raw()
        raw["switches"] = []
        amp = next(e for e in raw["avb"]["entities"] if e["entity_name"] == "MILAN-AMP-1")
        amp["as_path"] = ["0011220000ff0003", "001b92fffe00abcd"]
        model = topology.build(raw)
        bridge = next(d for d in model["devices"] if d["id"] == "avb-bridge-001b92fffe00abcd")
        self.assertEqual((bridge["role"], bridge["macs"]), ("Switch", ["00:1b:92:00:ab:cd"]))
        device = next(d for d in model["devices"] if d["name"] == "MILAN-AMP-1")
        self.assertEqual(device["behind"], bridge["id"])
        from dante_mapper import layout
        lay = layout.build(model)
        hub = next(h for h in lay.hubs if h.id == bridge["id"])
        self.assertIn("MILAN-AMP-1", [d["name"] for d, _ in hub.devices])

    def test_built_in_switch_is_the_device(self):
        """Amps with their own built-in AVB switch (LA7.16) report it last in the clock path:
        it is the amp itself, and both amps are under the one switch before it (an LS10)."""
        raw = demo.raw()
        raw["switches"] = []
        # (two different amps: the demo's MILAN-AMP-1 is one amp on two networks)
        amps = [e for e in raw["avb"]["entities"]
                if e["entity_name"] in ("LA12X-SIDEFILL", "LA7.16-FRONTFILL")]
        self.assertEqual(len(amps), 2)
        for amp in amps[:2]:
            raw_mac = amp["mac"].replace(":", "").lower()
            mine = "%s%04x" % (raw_mac[:8], int(raw_mac[8:], 16) + 1)  # (the next MAC)
            amp["as_path"] = ["0011220000ff0003", "001b92fffe00abcd",
                              mine[:6] + "fffe" + mine[6:]]
        model = topology.build(raw)
        bridges = [d for d in model["devices"] if d["id"].startswith("avb-bridge-")]
        self.assertEqual([b["id"] for b in bridges], ["avb-bridge-001b92fffe00abcd"])
        names = {d["name"]: d for d in model["devices"]}
        for amp in amps[:2]:
            self.assertEqual(names[amp["entity_name"]]["behind"], bridges[0]["id"])
        # The switch before them already on the map (an LS10 heard over LLDP, its chassis MAC
        # in the same block): the amps go under it, with no second switch for it.
        raw["neighbors"] = {"en0": {"protocol": "LLDP", "name": "LS10-A", "address":
                                    "192.0.2.53", "chassis_mac": "00:1b:92:00:ab:c0",
                                    "platform": "LS10", "port": "1"}}
        model = topology.build(raw)
        ls10 = next(d for d in model["devices"] if "00:1b:92:00:ab:c0" in d.get("macs", []))
        self.assertFalse([d for d in model["devices"] if d["id"].startswith("avb-bridge-")])
        names = {d["name"]: d for d in model["devices"]}
        for amp in amps[:2]:
            self.assertEqual(names[amp["entity_name"]]["behind"], ls10["id"])
        # An LS10 whose clock MAC is far from its management MAC: the only switch by that
        # maker on the map is that switch.
        raw["neighbors"]["en0"]["chassis_mac"] = "00:1b:92:00:9b:21"
        model = topology.build(raw)
        ls10 = next(d for d in model["devices"] if "00:1b:92:00:9b:21" in d.get("macs", []))
        self.assertFalse([d for d in model["devices"] if d["id"].startswith("avb-bridge-")])
        names = {d["name"]: d for d in model["devices"]}
        self.assertEqual(names[amps[0]["entity_name"]]["behind"], ls10["id"])
        # Two switches by that maker: not known which; the clock's switch stays its own.
        raw["neighbors"]["en1"] = dict(raw["neighbors"]["en0"], name="LS10-B",
                                       address="192.0.2.54", chassis_mac="00:1b:92:00:5a:01")
        model = topology.build(raw)
        self.assertTrue([d for d in model["devices"] if d["id"].startswith("avb-bridge-")])
        self.assertTrue(topology._own_clock("00:1b:92:01:02:04", ["00:1b:92:01:02:03"]))
        self.assertFalse(topology._own_clock("00:1b:92:01:ff:03", ["00:1b:92:01:02:03"]))
        self.assertFalse(topology._own_clock("00:1b:93:01:02:04", ["00:1b:92:01:02:03"]))


class ScannerTest(unittest.TestCase):
    """The scanner between scans: switches heard over LLDP, and devices identified by their
    web page, onto the map."""

    def setUp(self):
        """A scanner holding the demo's scan."""
        self.state = cli.State(engine.args_from({}))
        self.state.raw = demo.raw()
        self.state.model = topology.build(self.state.raw)

    def test_neighbors(self):
        """A switch heard over LLDP goes onto the map once; the same again changes nothing."""
        heard = {"en0": {"protocol": "LLDP", "name": "SW-EDGE", "address": "192.168.10.97",
                         "port": "Port 3"}}
        self.assertTrue(self.state.take_neighbors(heard))
        self.assertIn("SW-EDGE", [d["name"] for d in self.state.model["devices"]])
        self.assertFalse(self.state.take_neighbors(dict(heard)))

    def test_heard_switch_read_over_snmp(self):
        """A switch heard over LLDP is read over SNMP (here it answers); one that does not answer
        is in Errors, with what was tried."""
        heard = {"en0": {"protocol": "LLDP", "name": "M4250", "address": "169.254.100.100"}}
        self.state.raw["neighbors"] = heard
        self.state.heard_tried = set()
        switch = dict(self.state.raw["switches"][0], name="M4250", ip="169.254.100.100")
        self.assertEqual(self.state.read_heard(
            heard, probe=lambda ip, tries: ("public", "M4250", 10),
            read=lambda ip, credential: dict(switch)), ["M4250"])
        self.assertIn("M4250", [s["name"] for s in self.state.model["switches"]])

        self.state.raw["switches"] = [s for s in self.state.raw["switches"]
                                      if s["name"] != "M4250"]
        self.state.heard_tried = set()
        self.state.read_heard(heard, probe=lambda ip, tries: None)
        texts = [i["text"] for i in self.state.model["issues"]]
        self.assertTrue(any(t.startswith("Switch 169.254.100.100 did not answer SNMP: no answer "
                                         "at 169.254.100.100 (tried community public")
                            for t in texts), texts)

    def test_identify_gear(self):
        """Devices nothing typed are asked for their web page (and only those)."""
        asked = []

        unknown = next(d["ips"][0] for d in self.state.model["devices"]
                       if d["kind"] == "other" and not d.get("role") and d.get("ips"))

        def ask(ips):
            asked.extend(ips)
            return {unknown: {"web_title": "NETGEAR GS308EP"}}
        found = self.state.identify_gear(ask=ask)
        self.assertEqual(list(found), [unknown])
        self.assertIn(unknown, asked)
        typed = {d["ips"][0] for d in self.state.model["devices"] if d.get("ips") and
                 d["kind"] in ("dante", "amplifier", "avb")}
        self.assertFalse(typed & set(asked))
        device = next(d for d in self.state.model["devices"] if list(found)[0] in d["ips"])
        self.assertEqual(device["role"], "Switch")

    def test_identify_gear_logins(self):
        """A device's web page that asks for a login gets the login logic's order: the
        standard logins for its kind when ticked (here: other devices), then the user's."""
        from unittest import mock
        from dante_mapper import logins
        logins._WORKED.clear()
        self.state.args.standard_logins = [{"user": "std", "password": "s"}]
        self.state.args.standard_for = ["other"]
        unknown = next(d["ips"][0] for d in self.state.model["devices"]
                       if d["kind"] == "other" and not d.get("role") and d.get("ips"))
        seen = {}

        def identify_all(ips, tries_for=None, artist=()):
            seen["tries"] = tries_for(unknown)
            return {unknown: {"web_title": "Box", "web_login": "accepted",
                              "web_login_used": ("std", "s")}}
        with mock.patch.object(gear, "identify_all", identify_all):
            found = self.state.identify_gear()
        self.assertEqual(seen["tries"], [("std", "s")])
        self.assertNotIn("web_login_used", found[unknown])  # (not kept in the scan)
        self.assertEqual(logins.credentials([], "other", unknown, "", ""), ("std", "s"))
        logins._WORKED.clear()


if __name__ == "__main__":
    unittest.main()


class SwitchOnTwoCardsTest(unittest.TestCase):
    """A switch heard on two cards, announcing a different address on each (a Netgear M4250:
    its management address on a trunk, 192.168.0.239 on an access port): once both are heard,
    either card's frame alone gives the same map entry, with no "Online" / "Went offline"."""

    def test_stable_whichever_card_hears_it(self):
        import copy
        from dante_mapper import eventlog
        state = cli.State(engine.args_from({"find_switches": False}))
        raw = demo.raw()
        raw["switches"] = []
        raw["interfaces"] = [{"name": "en16", "ip": "10.21.0.130", "netmask": "255.252.0.0"},
                             {"name": "en17", "ip": "169.254.28.98", "netmask": "255.255.0.0"}]
        raw["arp"]["10.21.0.53"] = "28:94:01:00:00:30"
        raw["arp_cards"] = {"10.21.0.53": "en16"}
        raw["names"] = {"10.21.0.53": "sw-dns-name"}
        state.raw = raw
        state.model = topology.build(raw)
        trunk = {"protocol": "LLDP", "name": "SW-A", "port": "0/25", "address": "10.21.0.53",
                 "addresses": ["10.21.0.53"], "chassis_mac": "28:94:01:00:00:2e"}
        access = dict(trunk, port="0/1", address="192.168.0.239", addresses=["192.168.0.239"])
        state.take_neighbors(copy.deepcopy({"en16": trunk, "en17": access}))
        before = state.model
        for heard in ({"en17": access}, {"en16": trunk}, {"en16": trunk, "en17": access}):
            state.take_neighbors(copy.deepcopy(heard))
            ids = [(d["id"], d["name"]) for d in state.model["devices"]
                   if set(d.get("ips") or []) & {"10.21.0.53", "192.168.0.239"}]
            self.assertEqual(ids, [("host-10-21-0-53", "SW-A")])
            ips = next(d["ips"] for d in state.model["devices"] if d["name"] == "SW-A")
            self.assertEqual(ips, ["10.21.0.53"])  # (the OOB address only when it is in use)
            self.assertFalse([e for e in eventlog.changes(before, state.model)
                              if "Online" in e["text"] or "offline" in e["text"]])
            before = state.model


class VlanCardTest(unittest.TestCase):
    """A VLAN interface (vlan5 on en16: the same MAC) hears no LLDP of its own: "This computer
    (vlan5)" goes under the switch en16 heard, not under the network cloud."""

    def test_vlan_card_under_its_switch(self):
        raw = demo.raw()
        raw["switches"] = []
        raw["interfaces"] = [
            {"name": "en16", "ip": "10.66.244.10", "netmask": "255.255.255.0",
             "mac": "a4:83:e7:00:00:16"},
            {"name": "vlan5", "ip": "10.64.5.10", "netmask": "255.255.255.0",
             "mac": "a4:83:e7:00:00:16"},
            {"name": "en17", "ip": "192.0.2.10", "netmask": "255.255.255.0",
             "mac": "a4:83:e7:00:00:17"}]
        raw["neighbors"] = {"en16": {"protocol": "LLDP", "name": "LS10-A", "port": "1",
                                     "address": "10.66.244.53", "platform": "LS10",
                                     "chassis_mac": "00:1b:92:00:ab:c0"}}
        model = topology.build(raw)
        ls10 = next(d for d in model["devices"] if d["name"] == "LS10-A")
        mine = {d.get("card"): d for d in model["devices"] if d["kind"] == "self"}
        self.assertEqual(mine["en16"].get("behind"), ls10["id"])
        self.assertEqual(mine["vlan5"].get("behind"), ls10["id"])
        self.assertIsNone(mine["en17"].get("behind"))  # (another card: not on that switch)


class ThisComputerAgainTest(unittest.TestCase):
    """#93: this computer's card found again (its MAC at another address in the ARP table, an
    address it had earlier): part of This computer, not a device of its own."""

    def test_own_mac_and_address(self):
        raw = demo.raw()
        raw["interfaces"] = [{"name": "en16", "ip": "192.0.2.130", "netmask": "255.255.255.0",
                              "mac": "a4:83:e7:00:00:16"}]
        raw["arp"]["192.0.2.131"] = "a4:83:e7:00:00:16"  # (its MAC at another address)
        raw["own"] = [{"ip": "198.51.100.130", "mac": "a4:83:e7:00:00:99"}]
        raw["arp"]["198.51.100.130"] = "a4:83:e7:00:00:99"  # (an address of another card)
        # (both MACs in a read switch's table, on a trunk port)
        raw["switches"][0]["fdb"]["a4:83:e7:00:00:16"] = 2
        raw["switches"][0]["fdb"]["a4:83:e7:00:00:99"] = 2
        model = topology.build(raw)
        for ip in ("192.0.2.131", "198.51.100.130"):
            others = [d["name"] for d in model["devices"] if d["kind"] != "self" and
                      ip in (d.get("ips") or [])]
            self.assertEqual(others, [], ip)


class ScanTimingsTest(unittest.TestCase):
    """#70: how long each stage of a scan took, in the Log's Scanned line."""

    def test_timings(self):
        from dante_mapper import eventlog
        timings = [("mDNS", 4.0), ("Milan / AVB", 6.1), ("Finding switches", 0.0)]
        self.assertEqual(topology.stages_text(timings),
                         "10.1 s: mDNS 4.0 s, Milan / AVB 6.1 s")
        stages = topology._Stages()
        stages.mark("mDNS")
        self.assertEqual([n for n, _ in stages.done], ["mDNS"])
        raw = demo.raw()
        raw["timings"] = timings
        model = topology.build(raw)
        self.assertTrue(eventlog.summary(model).endswith(" in 10.1 s: mDNS 4.0 s, Milan / AVB "
                                                         "6.1 s"))


class OneEntryPerSwitchTest(unittest.TestCase):
    """A Netgear M4250 read over SSH at its management address, also found by Netgear discovery
    at its OOB address (192.168.0.239) and heard over LLDP on two cards: one switch on the map,
    no second entry, no errors for the OOB address, and its own VLAN interface is not a device
    on one of its ports."""

    def raw(self, read=True):
        raw = demo.raw()
        raw["switches"] = []
        raw["interfaces"] = [{"name": "en16", "ip": "10.21.0.130", "netmask": "255.252.0.0"},
                             {"name": "en17", "ip": "169.254.28.98", "netmask": "255.255.0.0"}]
        raw["arp"]["10.21.0.53"] = "28:94:01:00:00:31"  # its VLAN 99 interface
        raw["arp_cards"] = {"10.21.0.53": "en16"}
        raw["gear"] = {"192.168.0.239": {"ip": "192.168.0.239", "name": "SW-HOSTNAME-SW",
                                         "model": "M4250-26G4F-PoE+", "maker": "NETGEAR",
                                         "mac": "28:94:01:00:00:2e", "source": "Netgear NSDP"}}
        raw["switch_errors"] = {"192.168.0.239": "no answer at 192.168.0.239"}
        trunk = {"protocol": "LLDP", "name": "SW-A", "port": "0/25", "address": "10.21.0.53",
                 "addresses": ["10.21.0.53"], "chassis_mac": "28:94:01:00:00:2e"}
        access = dict(trunk, port="0/1", address="192.168.0.239", addresses=["192.168.0.239"])
        raw["neighbors"] = {"en16": trunk, "en17": access}
        if read:
            ports = {i: {"name": "0/%d" % i, "up": i in (2, 25), "speed": 1000}
                     for i in range(1, 27)}
            ports[1000] = {"name": "vlan 99", "up": True, "speed": 10}
            raw["switches"] = [{"ip": "10.21.0.53", "name": "SW-A", "descr": "M4250",
                                "mac": "28:94:01:00:00:2e", "ports": ports, "lldp": [],
                                "fdb": {"28:94:01:00:00:31": 1000}, "read_by": "cli"}]
        return raw

    @staticmethod
    def ours(d):
        """A map device that is (part of) this switch."""
        return bool(set(d.get("ips") or []) & {"10.21.0.53", "192.168.0.239"} or
                    any(m.startswith("28:94:01") for m in d.get("macs") or []) or
                    d["name"] in ("SW-A", "SW-HOSTNAME-SW"))

    def test_cdp_alone_on_a_second_card(self):
        """The switch's CDP alone (its hostname and OOB address, no MAC) heard on a card that
        the read switch has in its MAC table on the port the CDP names: the same switch."""
        raw = self.raw()
        raw["interfaces"][1]["mac"] = "4c:ea:41:00:00:df"
        raw["switches"][0]["fdb"]["4c:ea:41:00:00:df"] = 11
        raw["arp"]["192.168.0.239"] = "28:94:01:00:00:2f"  # (an answer at the OOB address)
        raw["neighbors"]["en17"] = {"protocol": "CDP", "name": "SW-HOSTNAME-SW", "port": "0/11",
                                    "address": "192.168.0.239", "addresses": ["192.168.0.239"]}
        model = topology.build(raw)
        self.assertEqual([d["name"] for d in model["devices"]
                          if d["name"] == "SW-HOSTNAME-SW"], [])
        self.assertFalse([i for i in model["issues"] if "192.168.0.239" in i["text"]])
        # Another port: not shown to be the same switch.
        self.assertFalse(topology.heard_from_read_switch(
            "4c:ea:41:00:00:df", dict(raw["neighbors"]["en17"], port="0/12"), raw["switches"]))

    def test_switch_read_again_is_not_new(self):
        """Not answering (a device on the map), then read (a switch): the Log says only that
        the switch answers, not that a device went offline and another came online."""
        from dante_mapper import eventlog
        unread, read = topology.build(self.raw(read=False)), topology.build(self.raw())
        for old, new in ((unread, read), (read, unread)):
            texts = [(e["source"], e["text"]) for e in eventlog.changes(old, new)]
            self.assertFalse([t for t in texts if t[0] in ("SW-A", "SW-HOSTNAME-SW") and
                              t[1].startswith(("Went offline", "Online"))], texts)

    def test_subnets_listed_once(self):
        nets = topology.Networks({"interfaces": [
            {"name": "en16", "ip": "10.64.0.5", "netmask": "255.252.0.0"},
            {"name": "vlan5", "ip": "10.64.0.6", "netmask": "255.252.0.0"}]})
        self.assertEqual(nets.off_subnet(["192.0.2.1"]), "10.64.0.0/14")

    def test_read_switch_is_the_only_entry(self):
        model = topology.build(self.raw())
        self.assertEqual([s["name"] for s in model["switches"]], ["SW-A"])
        extra = [d for d in model["devices"] if self.ours(d)]
        self.assertEqual(extra, [])  # (no unread copy, no device for its VLAN interface)
        texts = [i["text"] for i in model["issues"]]
        self.assertFalse([t for t in texts if "192.168.0.239" in t])

    def test_heard_switch_not_read_is_one_entry(self):
        model = topology.build(self.raw(read=False))
        found = [d for d in model["devices"] if self.ours(d)]
        self.assertEqual([(d["name"], d["ips"]) for d in found], [("SW-A", ["10.21.0.53"])])
        self.assertFalse([i for i in model["issues"] if "192.168.0.239" in i["text"]])
        self.assertEqual(found[0].get("model"), "M4250-26G4F-PoE+")

    def test_read_over_ssh_without_mac(self):
        """Read over SSH: no MAC and only its system name. Netgear discovery's entry (its
        hostname, at 192.168.0.239) is the same switch by its DNS name, or by the LLDP chassis
        MAC: no second entry, no error for 192.168.0.239."""
        for link in ("dns", "lldp"):
            raw = self.raw()
            raw["switches"][0]["mac"] = None
            if link == "dns":
                raw["neighbors"] = {}
                raw["names"] = {"10.21.0.53": "SW-HOSTNAME-SW"}
                raw["gear"]["192.168.0.239"]["mac"] = "28:94:01:00:00:99"
            model = topology.build(raw)
            extra = [d["name"] for d in model["devices"] if self.ours(d)]
            self.assertEqual((link, extra), (link, []))
            self.assertFalse([i for i in model["issues"] if "192.168.0.239" in i["text"]])

    def test_matched_by_hostname_or_mac_block(self):
        """Read over SSH with neither its MAC nor a DNS name: Netgear discovery's entry is
        still the same switch, by the hostname in its running configuration, or by a MAC in
        the same block as its chassis or interface MAC."""
        for link in ("hostname", "block"):
            raw = self.raw()
            raw["switches"][0]["mac"] = None
            raw["neighbors"] = {}
            raw["arp"].pop("10.21.0.53")
            if link == "hostname":
                raw["switches"][0]["running_config"] = 'hostname "SW-HOSTNAME-SW"\n'
                raw["gear"]["192.168.0.239"]["mac"] = "aa:bb:cc:00:00:01"
            else:
                raw["switches"][0]["mac"] = "28:94:01:00:00:2e"
                raw["gear"]["192.168.0.239"]["mac"] = "28:94:01:00:00:2f"
            model = topology.build(raw)
            self.assertEqual((link, [d["name"] for d in model["devices"] if self.ours(d)]),
                             (link, []))
        self.assertFalse(topology.same_switch_mac("28:94:01:00:00:2e", {"28:94:01:00:01:2e"}))
        self.assertTrue(topology.same_switch_mac("28:94:01:00:00:2e", {"28:94:01:00:00:31"}))


class UnresolvedTest(unittest.TestCase):
    """Hide Unresolved Devices: which devices count as not named."""

    def test_unresolved_names(self):
        def dev(name, kind="other", **kw):
            return dict({"name": name, "kind": kind, "ips": ["10.0.0.9"],
                         "manufacturer": "Microchip Technology"}, **kw)
        for name in ("10.0.0.9", "02:38:74:02:50:06", "Microchip Technology (10.0.0.9)",
                     "Microchip Technology device", "Microchip Technology"):
            self.assertTrue(topology.unresolved(dev(name)), name)
        for d in (dev("Office printer"), dev("10.0.0.9", kind="dante"),
                  dev("10.0.0.9", kind="network"), dev("10.0.0.9", kind="self"),
                  dev("Stage left rack", original_name="10.0.0.9")):
            self.assertFalse(topology.unresolved(d), d["name"])


class LldpAndCdpTest(unittest.TestCase):
    """A switch sending LLDP (system name, management address, chassis MAC) and CDP / ISDP
    (hostname, OOB address, no MAC) on the same port: one record per card, one switch."""

    LLDP = {"protocol": "LLDP", "name": "SW-A", "port": "0/25", "address": "10.21.0.53",
            "addresses": ["10.21.0.53"], "chassis_mac": "28:94:01:00:00:2e"}
    CDP = {"protocol": "CDP", "name": "SW-HOSTNAME-SW", "port": "0/25",
           "address": "192.168.0.239", "addresses": ["192.168.0.239"],
           "platform": "M4250-26G4F-PoE+"}

    def test_merged_whatever_the_order(self):
        for first, second in ((self.LLDP, self.CDP), (self.CDP, self.LLDP)):
            record = gear.merge_neighbor(gear.merge_neighbor(None, first), second)
            record = gear.merge_neighbor(record, first)  # (frames keep alternating)
            self.assertEqual((record["protocol"], record["name"], record["addresses"],
                              record["hostname"], record["cdp_addresses"]),
                             ("LLDP", "SW-A", ["10.21.0.53"], "SW-HOSTNAME-SW",
                              ["192.168.0.239"]))

    def test_one_switch_on_the_map(self):
        raw = OneEntryPerSwitchTest().raw()
        raw["switches"][0]["mac"] = None
        raw["gear"] = {}
        raw["switch_errors"] = {"192.168.0.239": "no answer at 192.168.0.239"}
        merged = gear.merge_neighbor(gear.merge_neighbor(None, self.LLDP), self.CDP)
        raw["neighbors"] = {"en16": merged, "en17": dict(self.CDP)}  # (en17: CDP only)
        model = topology.build(raw)
        self.assertEqual([d["name"] for d in model["devices"]
                          if OneEntryPerSwitchTest.ours(d)], [])
        self.assertFalse([i for i in model["issues"] if "192.168.0.239" in i["text"]])


class CardRouterTest(unittest.TestCase):
    """Each card's router and DHCP server: a show network's router is a router even when the
    default route goes out another card."""

    def test_windows_ipconfig(self):
        text = """
Ethernet adapter Show:

   Connection-specific DNS Suffix  . : lan
   IPv4 Address. . . . . . . . . . . : 10.20.0.40(Preferred)
   Subnet Mask . . . . . . . . . . . : 255.255.0.0
   Default Gateway . . . . . . . . . : fe80::1%12
                                       10.20.0.2
   DHCP Server . . . . . . . . . . . : 10.20.0.2
   DNS Servers . . . . . . . . . . . : 10.20.0.2

Ethernet adapter Office:

   Default Gateway . . . . . . . . . : 192.168.1.1
   DHCP Server . . . . . . . . . . . : 192.168.1.5
   Lease Obtained. . . . . . . . . . : Friday, 13 November 2026 14:01:22
"""
        self.assertEqual(netif.parse_windows_ipconfig(text),
                         {"routers": ["10.20.0.2", "192.168.1.1"],
                          "dhcp": ["10.20.0.2", "192.168.1.5"]})

    def test_card_router_is_a_router(self):
        raw = demo.raw()
        printer = next(ip for ip, mac in raw["arp"].items()
                       if ip.startswith("192.168.1.") and ip not in raw["gateways"])
        raw["gateways"] = raw["gateways"] + [printer]
        raw["dhcp_servers"] = [printer]
        model = topology.build(raw)
        device = next(d for d in model["devices"] if printer in d["ips"])
        self.assertEqual((device["role"], device["gateway"], device["dhcp_server"]),
                         ("Router", True, True))

    def test_gl_inet_is_a_router(self):
        self.assertEqual(roles.classify({"manufacturer": "GL Technologies (Hong Kong)",
                                         "ips": ["10.20.0.2"], "macs": ["94:83:c4:81:30:42"]}),
                         "Router")

    def test_luminex_gigacore_is_a_switch(self):
        for name in ("GigaCore 16Xt", "GIGACORE26i-1A2B", "GC-10", "Luminex Araneo"):
            self.assertEqual(roles.classify({"name": name, "manufacturer": "Luminex"}),
                             "Switch", name)
        self.assertEqual(roles.classify({"name": "gc", "model": "", "web": {
            "web_title": "Luminex GigaCore 30i"}}), "Switch")
        # A LumiNode is a DMX node, not a switch.
        self.assertIsNone(roles.classify({"name": "LumiNode 12", "manufacturer": "Luminex"}))
        # Not renamed (LUM and its serial number), or known only by its maker: a switch.
        for name in ("LUM0000001", "Luminex device"):
            self.assertEqual(roles.classify({"name": name, "manufacturer": "Luminex",
                                             "services": ["_luminex._tcp"]}), "Switch", name)


class MilanAddressTest(unittest.TestCase):
    """A Milan / AVB device (found over AVDECC, which carries no address) gets its address from
    the ARP cache: one entry, not a second device at that address."""

    def test_address_from_arp(self):
        raw = demo.raw()
        la12x = next(e for e in raw["avb"]["entities"] if e["entity_name"] == "LA12X-SIDEFILL")
        ip = next(ip for ip, mac in raw["arp"].items() if mac == la12x["mac"])
        model = topology.build(raw)
        at_ip = [d for d in model["devices"] if ip in d["ips"]]
        self.assertEqual([d["name"] for d in at_ip], ["LA12X-SIDEFILL"])


class CommsDeviceTest(unittest.TestCase):
    """Comms View: Clear-Com / HME, RTS / Telex, Riedel, Green-GO and Pliant devices, by maker,
    model or name."""

    def test_intercom_makers(self):
        for d in ({"manufacturer": "Clear-Com"}, {"manufacturer": "Clear Com", "name": "x"},
                  {"model": "HME DX410"}, {"manufacturer": "Riedel"},
                  {"name": "RTS-KP-5032"}, {"manufacturer": "Telex"},
                  {"manufacturer": "Bosch (RTS, EV, Dynacord)", "model": "OMNEO ODIN"},
                  {"manufacturer": "Bosch", "model": "KP-5032"},
                  {"manufacturer": "Green-GO"}, {"manufacturer": "Pliant Technologies"},
                  {"name": "x", "comms": {"system": "bolero"}}):
            self.assertTrue(topology.comms_device(d), d)

    def test_not_intercom(self):
        for d in ({"manufacturer": "Bosch", "model": "Dynacord IPX 10:8"},
                  {"manufacturer": "Bosch", "name": "EV amp rack"},
                  {"name": "PARTS-PC"}, {"name": "HMEX"},
                  {"name": "DSP", "comms": {"system": "aes70"}},
                  {"manufacturer": "Powersoft", "name": "AMP-1"}):
            self.assertFalse(topology.comms_device(d), d)


class LaptopDemoTest(unittest.TestCase):
    """--demo laptop: what the app found on a real two-card job, all in one map."""

    def test_laptop_demo(self):
        model = topology.build(demo.raw_for("laptop"))
        names = {d["name"]: d for d in model["devices"]}
        self.assertEqual([s["name"] for s in model["switches"]], ["SW-SHOW"])  # one switch
        dvs = names["LAPTOP"]  # on en5 (the card in its Dante ID), VLAN 30
        self.assertEqual((dvs["ips"], dvs["attachments"][0]["vlan"]), (["10.30.0.50"], 30))
        self.assertEqual(names["This computer (en6)"]["attachments"][0]["vlan"], 100)
        router = names["GL-MT3000.lan"]
        self.assertEqual((router["role"], router["gateway"], router["dhcp_server"]),
                         ("Router", True, True))
        self.assertEqual(names["AMP-1"]["sample_rate"], 96000)  # (no transmit channels)
        self.assertTrue(names["AMP-1"]["unica"]["standby"])
        self.assertTrue(topology.unresolved(names["Microchip Technology device"]))
        self.assertEqual(names["Stage-iPhone"]["role"], "Phone / tablet")
        self.assertEqual(model["issues"], [])  # (no OOB address error, no false VLAN warning)


class DanteAddressesTest(unittest.TestCase):
    """A computer running Dante Virtual Soundcard answers mDNS with every card's address: the
    Dante device has only its Dante card's (where its heartbeats come from), not the
    management card's."""

    def test_dvs_on_a_computer_with_two_cards(self):
        raw = demo.raw()
        dvs = next(d for d in raw["devices"].values() if d["name"] == "RECORD-PC")
        dante_ip = dvs["ips"][0]
        dvs["ips"] = ["10.21.0.130", dante_ip]  # (the management card's first, from mDNS)
        raw["arp"]["10.21.0.130"] = "4c:ea:41:00:00:df"
        raw["heartbeat"] = sorted(set(raw.get("heartbeat") or []) | {dante_ip})
        model = topology.build(raw)
        pc = next(d for d in model["devices"] if d["name"] == "RECORD-PC")
        self.assertEqual(pc["ips"], [dante_ip])
        self.assertNotIn("4c:ea:41:00:00:df", pc["macs"])

    def test_dvs_id_with_another_cards_mac(self):
        """Dante Virtual Soundcard's Dante ID carries one of the computer's cards, not
        necessarily the card it uses: that MAC does not put it on the other card's port."""
        raw = demo.raw()
        dvs = next(d for d in raw["devices"].values() if d["name"] == "RECORD-PC")
        services = dvs.setdefault("services", {})
        services.setdefault("cmc", {}).setdefault("txt", {})["id"] = "4cea41fffe0000df"
        for service in services.values():
            service.get("txt", {}).pop("model", None)
        services["cmc"]["txt"]["model"] = "Dante Virtual Soundcard"
        raw["arp"][dvs["ips"][0]] = "4c:ea:41:00:72:b4"  # (the card it answers at)
        model = topology.build(raw)
        pc = next(d for d in model["devices"] if d["name"] == "RECORD-PC")
        self.assertEqual(pc["macs"], ["4c:ea:41:00:72:b4"])

    def test_dvs_on_this_computer(self):
        """Dante Virtual Soundcard on this computer, with two cards: one Dante device on the
        card its Dante ID names, and This computer on the other, whichever card its heartbeats
        seem to come from (they come back over the computer's own loopback)."""
        for heard, cmc in (("10.21.0.130", "a4:83:e7:00:00:99"),
                           ("10.21.0.130", "a4:83:e7:00:02:99"),
                           ("192.168.10.99", "a4:83:e7:00:02:99")):
            raw = demo.raw()
            raw["interfaces"] = [
                {"name": "en16", "ip": "192.168.10.99", "netmask": "255.255.255.0",
                 "mac": "a4:83:e7:00:00:99"},
                {"name": "en17", "ip": "10.21.0.130", "netmask": "255.255.255.0",
                 "mac": "a4:83:e7:00:02:99"}]
            dvs = next(d for d in raw["devices"].values() if d["name"] == "RECORD-PC")
            # (its host name answers at both cards, or at the other card only)
            dvs["ips"] = ["10.21.0.130", "192.168.10.99"] if heard != "192.168.10.99" else \
                [i["ip"] for i in raw["interfaces"] if i["mac"] != cmc]
            digits = cmc.replace(":", "")
            dvs["services"]["cmc"]["txt"]["id"] = digits[:6] + "fffe" + digits[6:]
            dvs["services"].setdefault("arc", {}).setdefault("txt", {})["model"] = \
                "Dante Virtual Soundcard"
            raw["heartbeat"] = [heard]
            model = topology.build(raw)
            pc = next(d for d in model["devices"] if d["name"] == "RECORD-PC")
            mine = [d for d in model["devices"] if d["kind"] == "self"]
            card = next(i for i in raw["interfaces"] if i["mac"] == cmc)
            self.assertEqual((pc["ips"], pc["macs"]), ([card["ip"]], [cmc]), (heard, cmc))
            self.assertEqual([d["ips"] for d in mine],
                             [[i["ip"]] for i in raw["interfaces"] if i is not card])

    def test_sample_rate_from_arc(self):
        """A device with no transmit channels announces no sample rate: the one read over
        ARC (0x1100) is used."""
        raw = demo.raw()
        amp = next(d for d in raw["devices"].values() if d["name"] == "AMP-SUB")
        for service in amp["services"].values():
            service.get("txt", {}).pop("rate", None)
            service.get("txt", {}).pop("latency_ns", None)
        amp.setdefault("arc", {}).update(sample_rate=96000, latency_ms=2.0)
        device = next(d for d in topology.build(raw)["devices"] if d["name"] == "AMP-SUB")
        self.assertEqual((device["sample_rate"], device["latency_ms"]), (96000, 2.0))

    def test_dante_id_elsewhere(self):
        mine, other = "00:1d:c1:00:00:10", "4c:ea:41:00:00:df"
        self.assertFalse(topology.dante_id_elsewhere(mine, [mine], "Rio3224-D2"))
        self.assertFalse(topology.dante_id_elsewhere(other, [], "Dante Virtual Soundcard"))
        self.assertFalse(topology.dante_id_elsewhere(other, [mine], "Rio3224-D2"))
        self.assertTrue(topology.dante_id_elsewhere(other, [mine], "Dante Virtual Soundcard"))

    def test_redundant_device_keeps_its_secondary(self):
        class Nets:
            @staticmethod
            def of(ip):
                return "secondary" if ip.startswith("172.31.") else "primary"
        arp = {"192.168.10.10": "00:1d:c1:00:00:10", "172.31.10.10": "00:1d:c1:00:00:11",
               "10.0.0.5": "00:aa:00:00:00:05"}
        self.assertEqual(topology.dante_addresses(
            ["10.0.0.5", "172.31.10.10", "192.168.10.10"], "00:1d:c1:00:00:10", arp,
            {"192.168.10.10"}, Nets), ["192.168.10.10", "172.31.10.10"])
        # Nothing to tell them apart (no heartbeat heard, no Dante ID): every address.
        self.assertEqual(topology.dante_addresses(["10.0.0.5", "192.168.10.10"], None, arp,
                                                  set(), Nets), ["10.0.0.5", "192.168.10.10"])


class WebLoginTest(unittest.TestCase):
    """A device's web page that asks for a login (HTTP Basic or Digest) is read with the login
    logic's order; one that refuses them all is reported as before."""

    def serve(self, kind):
        import hashlib
        import http.server
        import threading

        class Page(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                auth = self.headers.get("Authorization", "")
                good = False
                if kind == "basic":
                    import base64
                    good = auth == "Basic " + base64.b64encode(b"admin:right").decode()
                elif auth.startswith("Digest "):
                    f = dict((k, v.strip('"')) for k, v in re.findall(
                        r'(\w+)=("[^"]*"|[^,\s]+)', auth[7:]))

                    def h(t):
                        return hashlib.md5(t.encode()).hexdigest()
                    ha1, ha2 = h("admin:Switch:right"), h("GET:%s" % f["uri"])
                    want = h("%s:%s:%s:%s:auth:%s" % (ha1, f["nonce"], f["nc"], f["cnonce"],
                                                      ha2))
                    good = f.get("response") == want
                if good:
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b"<title>Switch 16X</title>")
                    return
                self.send_response(401)
                self.send_header("WWW-Authenticate", 'Basic realm="Switch"' if kind == "basic"
                                 else 'Digest realm="Switch", nonce="abc123", qop="auth"')
                self.end_headers()
                self.wfile.write(b"<title>401 Unauthorized</title>")
        server = http.server.HTTPServer(("127.0.0.1", 0), Page)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_address[1]

    def read(self, port, tries):
        def get(ip, p, secure, headers=b"", path="/"):
            if secure:
                raise OSError("no https")
            return gear._get(ip, port, False, headers, path)
        return gear.identify("127.0.0.1", tries, get=get)

    def test_basic_and_digest(self):
        for kind in ("basic", "digest"):
            info = self.read(self.serve(kind), [("admin", "wrong"), ("admin", "right")])
            self.assertEqual((info["web_login"], info["web_title"]), ("accepted", "Switch 16X"),
                             kind)
            self.assertEqual(info["web_login_used"], ("admin", "right"))

    def test_refused_kept_as_before(self):
        info = self.read(self.serve("basic"), [("admin", "wrong")])
        self.assertEqual((info["web_login"], info["web_title"]), ("refused", "401 Unauthorized"))
        info = self.read(self.serve("basic"), [])
        self.assertEqual((info["web_login"], info["web_title"]), ("asked", "401 Unauthorized"))


class ArtistControllerTest(unittest.TestCase):
    """A Riedel device that takes a connection on the Artist controller port (Director's) is
    an Artist controller on the map; nothing is sent to it."""

    def test_artist(self):
        import socket as socket_
        from dante_mapper import demo, gear, topology
        server = socket_.socket()
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        port = server.getsockname()[1]
        old = gear.ARTIST_PORT
        gear.ARTIST_PORT = port
        try:
            self.assertTrue(gear.identify("127.0.0.1", get=lambda *a: (None, None, 404, None),
                                          artist=True).get("artist_controller"))
            self.assertNotIn("artist_controller", gear.identify(
                "127.0.0.1", get=lambda *a: (None, None, 404, None)))  # (not a Riedel device)
        finally:
            gear.ARTIST_PORT = old
            server.close()
        raw = demo.raw()
        mac, ip = "00:19:7c:00:00:10", "192.168.1.188"
        raw["arp"][ip] = mac
        raw["web"] = {ip: {"artist_controller": True}}
        d = next(d for d in topology.build(raw)["devices"] if mac in d["macs"])
        self.assertEqual((d["name"], d["model"], d["role"]),
                         ("Artist controller (%s)" % ip, "Artist controller", "Intercom"))

    def test_artist_tried_again_after_no_answer(self):
        import contextlib
        import socket as socket_
        from dante_mapper import gear
        answers = [socket_.timeout(), contextlib.nullcontext()]

        def connect(ip, port):
            a = answers.pop(0)
            if isinstance(a, Exception):
                raise a
            return a
        old = gear._connect
        gear._connect = connect
        try:
            self.assertTrue(gear._artist("10.9.0.1"))
            answers[:] = [ConnectionRefusedError(), contextlib.nullcontext()]
            self.assertFalse(gear._artist("10.9.0.1"))  # (refused: not tried again)
        finally:
            gear._connect = old
