"""The network card chosen for a scan: only its ARP entries and devices; devices reached through
a card are under the switch that card is connected to; a device on another subnet is named
as such."""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from dante_mapper import netif, topology  # noqa: E402

MAC_ARP = """\
? (192.168.0.1) at a0:b1:c2:d3:e4:f5 on en0 ifscope [ethernet]
? (169.254.113.113) at 0:21:84:5:f2:95 on en16 [ethernet]
? (169.254.100.100) at 0:11:22:33:44:55 on en16 [ethernet]
"""

WINDOWS_ARP = """
Interface: 192.168.0.130 --- 0x5
  Internet Address      Physical Address      Type
  169.254.113.113       00-21-84-05-f2-95     dynamic

Interface: 10.0.0.5 --- 0x9
  Internet Address      Physical Address      Type
  10.0.0.1              a0-b1-c2-d3-e4-f5     dynamic
"""


class ArpTest(unittest.TestCase):

    def test_macos_by_card(self):
        self.assertEqual(sorted(topology.parse_arp(MAC_ARP, names={"en16"})),
                         ["169.254.100.100", "169.254.113.113"])
        self.assertEqual(len(topology.parse_arp(MAC_ARP)), 3)

    def test_windows_by_card(self):
        self.assertEqual(list(topology.parse_arp(WINDOWS_ARP, ips={"192.168.0.130"})),
                         ["169.254.113.113"])
        self.assertEqual(len(topology.parse_arp(WINDOWS_ARP)), 2)

    def test_elsewhere(self):
        chosen = [netif.Interface("en16", "192.168.0.130", "255.255.255.0")]
        others = [netif.Interface("en0", "10.0.0.5", "255.255.255.0")]
        self.assertTrue(topology.elsewhere("10.0.0.20", chosen, others))
        self.assertFalse(topology.elsewhere("192.168.0.20", chosen, others))
        self.assertFalse(topology.elsewhere("169.254.113.113", chosen, others))


def raw_with_switch_heard():
    """A Mac on en16 (192.168.0.130/24) plugged into an unmanaged switch heard over LLDP, and
    a Dante amplifier on 169.254.x that does not answer Dante control."""
    return {
        "interfaces": [{"name": "en16", "ip": "192.168.0.130", "netmask": "255.255.255.0",
                        "mac": "aa:aa:aa:aa:aa:01"}],
        "devices": {"amp": {"host": "p40f.local", "name": "P40F-1292394",
                            "ips": ["169.254.113.113"], "services": {}, "tx_channels": [],
                            "arc": {"errors": ["169.254.113.113: no answer (timed out)"]}}},
        "switches": [], "switch_errors": {}, "arp": {"169.254.113.113": "00:21:84:05:f2:95"},
        "neighbors": {"en16": {"protocol": "LLDP", "name": "switch",
                               "address": "169.254.100.100", "port": "Port 3"}},
        "unica": {}, "avb": {"entities": [], "errors": []}, "mdns_hosts": {}, "clock": {},
    }


class PlacementTest(unittest.TestCase):

    def test_device_under_the_switch_heard(self):
        model = topology.build(raw_with_switch_heard())
        switch = next(d for d in model["devices"] if d["name"] == "switch")
        amp = next(d for d in model["devices"] if d["name"] == "P40F-1292394")
        me = next(d for d in model["devices"] if d["kind"] == "self")
        self.assertEqual((me.get("behind"), amp.get("behind")), (switch["id"], switch["id"]))

    def test_two_addresses_on_one_card(self):
        """Dante link-local and switch management on 10.x/14, both on en16: one This computer
        with both addresses; the amplifier under the switch, and the switch not under itself."""
        raw = raw_with_switch_heard()
        raw["interfaces"] = [
            {"name": "en16", "ip": "169.254.185.102", "netmask": "255.255.0.0", "mac": "aa"},
            {"name": "en16", "ip": "10.1.0.50", "netmask": "255.252.0.0", "mac": "aa"}]
        raw["neighbors"]["en16"]["address"] = "10.1.0.2"
        model = topology.build(raw)
        mine = [d for d in model["devices"] if d["kind"] == "self"]
        self.assertEqual([(d["id"], d["name"], d["ips"]) for d in mine],
                         [("self", "This computer", ["169.254.185.102", "10.1.0.50"])])
        switch = next(d for d in model["devices"] if d["name"] == "switch")
        amp = next(d for d in model["devices"] if d["name"] == "P40F-1292394")
        self.assertEqual((amp.get("behind"), switch.get("behind")), (switch["id"], None))
        self.assertFalse([i for i in model["issues"] if "not on this computer's subnet"
                          in i["text"]])

    def test_switch_with_two_addresses_is_one(self):
        """The switch's VLAN 1 address (from mDNS / ARP) and its management address (LLDP) are
        one switch, and no subnet warning when one of them is reachable."""
        raw = raw_with_switch_heard()
        raw["interfaces"] = [
            {"name": "en16", "ip": "169.254.185.102", "netmask": "255.255.0.0", "mac": "aa"},
            {"name": "en16", "ip": "10.21.81.50", "netmask": "255.252.0.0", "mac": "aa"}]
        raw["arp"]["169.254.100.100"] = "00:11:22:33:44:55"
        raw["neighbors"]["en16"].update(address="10.21.81.44",
                                        addresses=["169.254.100.100", "10.21.81.44"],
                                        mgmt_vlan=4000)
        model = topology.build(raw)
        switches = [d for d in model["devices"] if "169.254.100.100" in d["ips"] or
                    "10.21.81.44" in d["ips"]]
        self.assertEqual([sorted(d["ips"]) for d in switches],
                         [["10.21.81.44", "169.254.100.100"]])
        self.assertFalse([i for i in model["issues"] if "management address" in i["text"]])

    def test_other_subnet_named(self):
        """The amplifier and the switch's management address: both out of reach, and why."""
        texts = [i["text"] for i in topology.build(raw_with_switch_heard())["issues"]]
        self.assertTrue(any("169.254.113.113 is not on this computer's subnet "
                            "(192.168.0.0/24)" in t for t in texts), texts)
        self.assertTrue(any(t.startswith("switch: management address 169.254.100.100 (a "
                                         "Netgear switch's address") for t in texts), texts)


class NotConnectedTest(unittest.TestCase):
    """A card chosen by name that has no IPv4 address now (unplugged, or renamed by macOS)."""

    def test_pick(self):
        from unittest import mock
        with mock.patch.object(netif, "interfaces", return_value=[
                netif.Interface("en16", "192.168.0.130", "255.255.255.0")]):
            self.assertEqual(topology.pick_interfaces("en17"), [])
            self.assertEqual(topology.pick_interfaces("en16")[0].ip, "192.168.0.130")
            self.assertEqual(topology.pick_interfaces("10.0.0.9")[0].ip, "10.0.0.9")

    def test_scan_says_so(self):
        """No crash, and no scan of the other cards: an empty map with an error."""
        from unittest import mock
        with mock.patch.object(netif, "interfaces", return_value=[]):
            raw = topology.scan(interface_ip="en17", log=lambda *_: None)
        model = topology.build(raw)
        self.assertEqual(model["devices"], [])
        self.assertTrue(model["issues"][0]["text"].startswith(
            "Network card en17 is not connected"))
        self.assertEqual(topology.arp_table([]), {})


class WiFiTest(unittest.TestCase):
    """Every card except Wi-Fi."""

    def test_macos_ports(self):
        text = ("Hardware Port: Ethernet Adapter (en16)\nDevice: en16\nEthernet Address: "
                "aa\n\nHardware Port: Wi-Fi\nDevice: en0\nEthernet Address: bb\n")
        self.assertEqual(netif.parse_hardware_ports(text), {"en0"})

    def test_windows_media_type(self):
        text = ('{"a": [{"ifIndex": 5, "InterfaceGuid": "{G1}", "MacAddress": "AA-AA-AA-AA-AA-AA",'
                ' "Name": "Wi-Fi", "PhysicalMediaType": "Native 802.11"}, {"ifIndex": 7, '
                '"InterfaceGuid": "{G2}", "MacAddress": "BB-BB-BB-BB-BB-BB", "Name": '
                '"Ethernet 2", "PhysicalMediaType": "802.3"}], "i": [{"InterfaceIndex": 5, '
                '"IPAddress": "10.0.0.5", "PrefixLength": 24}, {"InterfaceIndex": 7, '
                '"IPAddress": "192.168.0.130", "PrefixLength": 24}]}')
        cards = netif.parse_powershell(text)
        self.assertEqual([(c.ip, c.wifi) for c in cards],
                         [("10.0.0.5", True), ("192.168.0.130", False)])

    def test_windows_down_and_virtual(self):
        """Disconnected adapters are left out (Windows still lists a 169.254 address for them);
        loopback and Wi-Fi Direct adapters are marked virtual by their description."""
        from unittest import mock
        text = json.dumps({
            "a": [{"ifIndex": 4, "InterfaceGuid": "{G4}", "MacAddress": "02-00-00-00-00-04",
                   "Name": "Ethernet", "Status": "Up",
                   "InterfaceDescription": "Example Gigabit Network Adapter"},
                  {"ifIndex": 5, "InterfaceGuid": "{G5}", "MacAddress": "02-00-00-00-00-05",
                   "Name": "Ethernet 3", "Status": "Up",
                   "InterfaceDescription": "Npcap Loopback Adapter"},
                  {"ifIndex": 6, "InterfaceGuid": "{G6}", "MacAddress": "02-00-00-00-00-06",
                   "Name": "Local Area Connection* 9", "Status": "Disconnected",
                   "InterfaceDescription": "Microsoft Wi-Fi Direct Virtual Adapter"},
                  {"ifIndex": 8, "InterfaceGuid": "{G8}", "MacAddress": "02-00-00-00-00-08",
                   "Name": "Ethernet 4", "Status": "Up",
                   "InterfaceDescription": "Example USB Ethernet"}],
            "i": [{"InterfaceIndex": 4, "IPAddress": "169.254.10.20", "PrefixLength": 16,
                   "AddressState": 4},
                  {"InterfaceIndex": 5, "IPAddress": "169.254.10.21", "PrefixLength": 16,
                   "AddressState": "Preferred"},
                  {"InterfaceIndex": 6, "IPAddress": "169.254.10.22", "PrefixLength": 16,
                   "AddressState": 4},
                  {"InterfaceIndex": 8, "IPAddress": "169.254.10.23", "PrefixLength": 16,
                   "AddressState": 1}]})
        with mock.patch.object(netif, "_cards", return_value=netif.parse_powershell(text)), \
                mock.patch.object(netif, "wifi_names", return_value=set()):
            cards = netif._interfaces()
        self.assertEqual([(c.ip, c.virtual) for c in cards],
                         [("169.254.10.20", False), ("169.254.10.21", True)])
        self.assertTrue(netif.card_label(cards[1]).endswith("(virtual)"))

    def test_pick_wired(self):
        """Wi-Fi, and virtual cards (macOS's Thunderbolt Bridge with its own 169.254 address),
        are left out."""
        from unittest import mock
        bridge = netif.Interface("bridge0", "169.254.20.1", "255.255.0.0")
        bridge.virtual = True
        with mock.patch.object(netif, "interfaces", return_value=[
                netif.Interface("en0", "10.0.0.5", wifi=True), bridge,
                netif.Interface("en16", "192.168.0.130")]):
            self.assertEqual([i.name for i in topology.pick_interfaces(topology.WIRED)],
                             ["en16"])
        self.assertTrue(netif.VIRTUAL.match("bridge0") and netif.VIRTUAL.match("utun3"))
        self.assertFalse(netif.VIRTUAL.match("en16"))


class SourceTest(unittest.TestCase):
    """Requests leave from the card the device is on (macOS routes all 169.254 traffic through
    one card, often Wi-Fi, unless the socket is bound to the right card's address)."""

    def test_source_for(self):
        from unittest import mock
        cards = [netif.Interface("en0", "169.254.7.7", "255.255.0.0", wifi=True),
                 netif.Interface("en16", "169.254.185.102", "255.255.0.0"),
                 netif.Interface("en17", "10.20.1.50", "255.252.0.0")]
        with mock.patch.object(netif, "interfaces", return_value=cards):
            netif._source_cache["at"] = 0
            self.assertEqual(netif.source_for("169.254.100.100"), "169.254.185.102")
            self.assertEqual(netif.source_for("10.21.81.44"), "10.20.1.50")
            self.assertIsNone(netif.source_for("8.8.8.8"))
            # Two cards on one subnet: the card of the device's ARP entry.
            netif.remember_cards({"169.254.100.100": "en0"})
            try:
                self.assertEqual(netif.source_for("169.254.100.100"), "169.254.7.7")
                self.assertEqual(netif.source_for("169.254.100.101"), "169.254.185.102")
            finally:
                netif.remember_cards({})
        netif._source_cache["at"] = 0

    def test_connect_tries_each_card(self):
        """Two cards on one subnet (two VLANs): the first does not reach the device, the
        second does; that card is used, and tried first the next time."""
        import socket
        import threading
        from unittest import mock
        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen(4)
        port = server.getsockname()[1]
        threading.Thread(target=lambda: [server.accept() for _ in range(2)],
                         daemon=True).start()
        real = socket.socket

        class Only(real):  # (the card at 127.0.0.2 is on the other VLAN: no answer)
            def bind(self, address):  # (bound to 127.0.0.1: a Mac has no 127.0.0.2 or .3)
                self.card = address[0]
                return super().bind(("127.0.0.1", 0))

            def connect(self, address):
                if self.card == "127.0.0.2":
                    raise OSError("timed out")
                return super().connect(address)
        cards = [netif.Interface("vlan5", "127.0.0.2", "255.0.0.0"),
                 netif.Interface("vlan0", "127.0.0.3", "255.0.0.0")]
        try:
            with mock.patch.object(netif, "interfaces", return_value=cards), \
                    mock.patch.object(netif.socket, "socket", Only), \
                    mock.patch.object(netif.sys, "platform", "linux"):
                netif._source_cache["at"] = 0
                sock = netif.connect("127.0.0.1", port, 2)
                self.assertEqual(sock.card, "127.0.0.3")
                sock.close()
                self.assertEqual(netif.card_sources("127.0.0.1")[0][1], "vlan0")
        finally:
            netif.remember_cards({})
            netif._source_cache["at"] = 0
            server.close()


class CardLabelTest(unittest.TestCase):
    def test_virtual_marked(self):
        """#92: bridges, VPN tunnels and virtual machines' cards are marked "(virtual)"."""
        for name in ("bridge100", "bridge101", "utun3", "vmnet8", "vboxnet0"):
            self.assertTrue(netif.VIRTUAL.match(name), name)
        self.assertFalse(netif.VIRTUAL.match("en16"))
        card = netif.Interface("bridge100", "10.211.55.2", "255.255.255.0")
        card.virtual = True
        self.assertEqual(netif.card_label(card), "bridge100  ·  10.211.55.2  (virtual)")
        wifi = netif.Interface("en0", "192.0.2.5", "255.255.255.0", wifi=True)
        self.assertTrue(netif.card_label(wifi).endswith("(Wi-Fi)"))


class TxChannelsTest(unittest.TestCase):

    def test_filled_to_the_count(self):
        """Dante Virtual Soundcard announced 6 of its 64 transmit channels."""
        self.assertEqual(len(topology._tx_channels(["%02d" % i for i in range(1, 7)], 64)), 64)
        self.assertEqual(topology._tx_channels(["Mix L", "Mix R"], 4), ["Mix L", "Mix R"])

    def test_default_names_in_number_order(self):
        """Announced over mDNS as 02, 03, 01: listed 01, 02, 03, … however they arrived."""
        self.assertEqual(topology._tx_channels(["02", "03", "01", "02"], 4),
                         ["01", "02", "03", "04"])
        self.assertEqual(topology._tx_channels(["10", "9"], None), ["9", "10"])

    def test_more_than_99_channels(self):
        """A device with 100 or more channels (a V-ODIN): its default names stay two digits
        ("01" ... "99", "100"), not a second set "001", "002" beside those announced."""
        names = topology._tx_channels(["01", "03", "04"], 128)
        self.assertEqual(names[:4], ["01", "02", "03", "04"])
        self.assertEqual((len(names), len(set(int(n) for n in names)), names[-1]),
                         (128, 128, "128"))


class PruneTest(unittest.TestCase):

    def test_alive(self):
        """Only the addresses whose ping succeeds."""
        import subprocess
        from unittest import mock
        from dante_mapper import hosts

        def fake(command, **_):
            return subprocess.CompletedProcess(command, 0 if command[-1] == "10.0.0.2" else 1)
        with mock.patch.object(subprocess, "run", fake):
            self.assertEqual(hosts.alive(["10.0.0.2", "10.0.0.3"]), {"10.0.0.2"})


if __name__ == "__main__":
    unittest.main()
