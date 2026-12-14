"""Tests for AVB/Milan, finding every device, and identify. From the project folder
(network-mapper): python -m unittest discover -s tests"""

import ctypes.util
import json
import os
import socket
import struct
import sys
import threading
import time
import unittest
from unittest import mock
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))

from dante_mapper import cli as app  # noqa: E402
from dante_mapper import engine  # noqa: E402
from dante_mapper import arc, avb, demo, hosts, mdns, netif, topology, unica  # noqa: E402

CAN_RAW = sys.platform.startswith("linux") and hasattr(os, "geteuid") and os.geteuid() == 0


# --- AVB / Milan frames ----------------------------------------------------------------

class AvbFrameTest(unittest.TestCase):
    """The AVDECC packets the controller sends, byte by byte, and reading replies."""
    CONTROLLER = bytes.fromhex("0200fe4d00000001")
    TARGET = bytes.fromhex("001b92fffe010203")

    def test_discover(self):
        """An ADP ENTITY_DISCOVER is 68 bytes with the right header."""
        pdu = avb.adp_discover()
        self.assertEqual(len(pdu), 68)
        self.assertEqual(pdu[:4].hex(), "fa020038")  # ADP, ENTITY_DISCOVER, cdl 56

    def test_read_descriptor_layout(self):
        """READ_DESCRIPTOR(ENTITY) has the AECP header, both entity ids and the descriptor asked
        for."""
        pdu = avb.read_descriptor_command(self.TARGET, self.CONTROLLER, 7, avb.DESCRIPTOR_ENTITY)
        self.assertEqual(pdu[:4].hex(), "fb000014")  # AECP AEM command, cdl 20
        self.assertEqual(pdu[4:12], self.TARGET)
        self.assertEqual(pdu[12:20], self.CONTROLLER)
        self.assertEqual(pdu[20:24].hex(), "00070004")
        self.assertEqual(len(pdu), 12 + 20)

    def test_identify_layout(self):
        """SET_CONTROL for identify sets the identify control to 255 (on)."""
        pdu = avb.set_control_command(self.TARGET, self.CONTROLLER, 1, 3, avb.IDENTIFY_ON)
        self.assertEqual(pdu[22:24].hex(), "0018")  # SET_CONTROL
        self.assertEqual(pdu[24:29].hex(), "001a0003ff")  # CONTROL 3 = 255

    def test_milan_info_layout(self):
        """GET_MILAN_INFO is a vendor-unique command carrying Milan's protocol id and the right
        length."""
        pdu = avb.milan_info_command(self.TARGET, self.CONTROLLER, 9)
        self.assertEqual(pdu[1], avb.AECP_VU_COMMAND)
        self.assertEqual(pdu[22:28], avb.MILAN_PROTOCOL)
        self.assertEqual(struct.unpack(">H", pdu[2:4])[0] & 0x7FF, len(pdu) - 12)

    def test_parse_milan_info(self):
        """A Milan info reply gives the certification version and redundancy; garbage gives None."""
        body = avb.MILAN_PROTOCOL + struct.pack(">HHIII", 0, 0, 1, 1, 0x01020000)
        info = avb.parse_milan_info(body)
        self.assertEqual(info["certification"], "1.2.0.0")
        self.assertTrue(info["redundancy"])
        self.assertIsNone(avb.parse_milan_info(b"\x00" * 22))

    def test_parse_adp(self):
        """An ADP advertisement (the fake entity's) reads back with its streams and gPTP
        grandmaster."""
        from fake_avb import FakeEntity
        pdu = FakeEntity.adp_available(FakeEntityStub())
        adp = avb.parse_adp(pdu)
        self.assertEqual(adp["entity_id"], "001b92fffe010203")
        self.assertEqual((adp["talker_streams"], adp["listener_streams"]), (1, 2))
        self.assertEqual(adp["identify_control_index"], 3)
        self.assertEqual(adp["gptp_grandmaster_mac"], "00:1b:92:00:00:aa")
        self.assertEqual(adp["valid_time"], 10)

    def test_get_rx_state_layout(self):
        """ACMP GET_RX_STATE is 56 bytes and reads back with its listener, stream and sequence."""
        pdu = avb.acmp_get_rx_state(self.CONTROLLER, self.TARGET, 1, 5)
        self.assertEqual(len(pdu), 56)
        parsed = avb.parse_acmp(pdu)
        self.assertEqual(parsed["listener"], self.TARGET.hex())
        self.assertEqual((parsed["listener_unique_id"], parsed["sequence"]), (1, 5))


class FakeEntityStub:
    """Just the attributes FakeEntity.adp_available needs, without opening a raw socket."""
    entity_id = bytes.fromhex("001b92fffe010203")
    grandmaster = bytes.fromhex("001b92fffe0000aa")


class AvbSendFailsTest(unittest.TestCase):
    """A card that cannot send: no raw socket needed (the transport is a stand-in)."""

    def test_send_failure_is_an_error_not_a_crash(self):
        """A card pcap cannot send on (down, no link): that card's AVB error, and the scan
        goes on."""
        class Dead:
            mac = bytes.fromhex("020000000001")
            closed = False

            def send(self, frame):
                raise avb.AvbError("pcap: send failed: Network is down")

            def recv(self, timeout):
                return None

            def close(self):
                Dead.closed = True
        card = netif.Interface("en9", "192.0.2.9", "255.255.255.0", "02:00:00:00:00:01")
        with mock.patch.object(avb, "open_transport", lambda *a, **k: Dead()):
            result = avb.scan(card, duration=0.1)
        self.assertEqual(result, {"entities": [],
                                  "error": "pcap: send failed: Network is down"})
        self.assertTrue(Dead.closed)


@unittest.skipUnless(CAN_RAW, "needs Linux and root for raw sockets on the loopback interface")
class AvbLoopbackTest(unittest.TestCase):
    """The real controller against fake entities, over raw frames on 'lo'."""

    LO = netif.Interface("lo", "127.0.0.1", "255.0.0.0", "02:00:00:00:00:99")

    def setUp(self):
        """A Milan amp (listener 0 bound to the stagebox, with some error counters) and an AVB
        stagebox."""
        from fake_avb import FakeEntity
        self.talker = FakeEntity(entity_id="001b92fffe0a0b0c", mac="00:1b:92:0a:0b:0c",
                                 name="STAGEBOX-AVB", milan=False)
        self.listener = FakeEntity(bound_to=("001b92fffe0a0b0c", 0), counters={
            (avb.DESCRIPTOR_STREAM_INPUT, 1): {0: 2, 1: 1, 3: 14, 11: 96000},
            (avb.DESCRIPTOR_AVB_INTERFACE, 0): {0: 3, 1: 2},
            (avb.DESCRIPTOR_CLOCK_DOMAIN, 0): {0: 2, 1: 1}})

    def tearDown(self):
        """Stop both fake entities."""
        self.talker.close()
        self.listener.close()

    def test_scan(self):
        """A scan finds both entities, with Milan info, maker, model, firmware and stream
        bindings."""
        result = avb.scan(self.LO, duration=0.6, link_delay=True)
        self.assertIsNone(result["error"])
        entities = {e["entity_name"]: e for e in result["entities"]}
        self.assertEqual(set(entities), {"AMP-AVB", "STAGEBOX-AVB"})
        amp = entities["AMP-AVB"]
        self.assertEqual(amp["milan"]["certification"], "1.2.0.0")
        self.assertIsNone(entities["STAGEBOX-AVB"]["milan"])
        self.assertEqual((amp["firmware_version"], amp["serial_number"]), ("2.1.0", "SN1234"))
        # Its maker and model, from its localized strings (LOCALE, then STRINGS).
        self.assertEqual((amp["vendor_name"], amp["model_name"]), ("L-Acoustics", "LA7.16i"))
        self.assertEqual(amp["rx_streams"][0]["talker"], "001b92fffe0a0b0c")
        self.assertTrue(amp["rx_streams"][0]["connected"])
        self.assertIsNone(amp["rx_streams"][1]["talker"])
        # gPTP's measured delay on each link (redundant: two), for its cables (61 ns: ~12 m).
        self.assertEqual(amp["link_delay_ns"], {0: 61, 1: 61})

    def test_hears_lldp(self):
        """The background monitor's neighbor capture receives a switch's LLDP announcement
        over raw Ethernet and reads it."""
        from dante_mapper import gear
        from test_gear import lldp_frame
        transport = avb.open_transport(self.LO, "neighbors")
        sender = socket.socket(socket.AF_PACKET, socket.SOCK_RAW)
        sender.bind(("lo", 0))
        try:
            sender.send(lldp_frame(name="SW-EDGE"))
            heard = None
            deadline = time.monotonic() + 2
            while heard is None and time.monotonic() < deadline:
                frame = transport.recv(0.2)
                heard = frame and gear.parse_neighbor(frame)
        finally:
            sender.close()
            transport.close()
        self.assertEqual((heard["name"], heard["address"]), ("SW-EDGE", "192.168.10.99"))

    def test_clock_path(self):
        """Finding switches, a Milan device is asked for its clock's path: the grandmaster,
        then each AVB switch on the way."""
        result = avb.scan(self.LO, duration=0.6, as_path=True)
        amp = next(e for e in result["entities"] if e["entity_name"] == "AMP-AVB")
        self.assertEqual(amp["as_path"], ["001b92fffe0000aa", "001b92fffe0000bb"])
        plain = avb.scan(self.LO, duration=0.6)
        self.assertEqual(next(e for e in plain["entities"]
                              if e["entity_name"] == "AMP-AVB")["as_path"], [])

    def test_link_delay_only_when_asked(self):
        """Without Beta's cable lengths, a device is never asked for its link delay: nothing
        from that feature reaches the network."""
        result = avb.scan(self.LO, duration=0.6)
        amp = next(e for e in result["entities"] if e["entity_name"] == "AMP-AVB")
        self.assertEqual(amp["link_delay_ns"], {})
        self.assertNotIn(avb.CMD_GET_AVB_INFO, self.listener.commands)
        avb.reread(self.LO, [amp])
        self.assertNotIn(avb.CMD_GET_AVB_INFO, self.listener.commands)
        avb.reread(self.LO, [amp], link_delay=True)
        self.assertIn(avb.CMD_GET_AVB_INFO, self.listener.commands)

    def test_change_notifications(self):
        """A scan asks each entity to report its changes; one that changes says so (an
        unsolicited response), the monitor marks it, and reading it again gets it afresh."""
        from dante_mapper import monitor
        result = avb.scan(self.LO, duration=0.6)
        amp = next(e for e in result["entities"] if e["entity_name"] == "AMP-AVB")
        self.assertTrue(amp["notifies"])
        self.assertIsNotNone(self.listener.registered)
        watch = monitor.Monitor()
        transport = avb.open_transport(self.LO)
        try:
            self.listener.changed()
            deadline = time.monotonic() + 2
            while not watch.tracker.changed and time.monotonic() < deadline:
                frame = transport.recv(0.2)
                if frame and frame[12:14] == b"\x22\xf0":
                    watch.handle_avb(frame[14:], time.monotonic())
        finally:
            transport.close()
        self.assertEqual(watch.tracker.take_changed(), {("avb", "001b92fffe010203")})
        fresh = avb.reread(self.LO, [amp])
        self.assertEqual([e["entity_name"] for e in fresh], ["AMP-AVB"])

    def test_connect_and_disconnect(self):
        """Connecting and disconnecting a stream reaches the listener; a bad stream number is
        refused."""
        talker = "001b92fffe0a0b0c"
        avb.connect(self.LO, talker, 0, "001b92fffe010203", 0, on=False)
        self.assertIsNone(self.listener.bound_to)
        avb.connect(self.LO, talker, 1, "001b92fffe010203", 0)
        self.assertEqual(self.listener.bound_to, (talker, 1))
        self.assertEqual(self.listener.connects, [(False, 0), (True, 0)])
        with self.assertRaisesRegex(avb.AvbError, "no such connection"):
            avb.connect(self.LO, talker, 0, "001b92fffe010203", 5)

    def test_counters(self):
        """A scan reads each entity's counters: streams in, both network links and the media
        clock."""
        result = avb.scan(self.LO, duration=0.6)
        amp = next(e for e in result["entities"] if e["entity_name"] == "AMP-AVB")
        counters = amp["counters"]
        self.assertEqual(sorted(counters["streams_in"]), [0, 1])
        self.assertEqual(counters["streams_in"][0]["media_unlocked"], 0)
        stream = counters["streams_in"][1]
        self.assertEqual((stream["media_locked"], stream["media_unlocked"],
                          stream["seq_num_mismatch"], stream["frames_rx"]), (2, 1, 14, 96000))
        self.assertNotIn("frames_tx", stream)  # not a counter a stream in keeps
        self.assertEqual(sorted(counters["interfaces"]), [0, 1])  # redundant: both links
        self.assertEqual(counters["interfaces"][0]["link_down"], 2)
        self.assertEqual(counters["clock"], {"locked": 2, "unlocked": 1})

    @unittest.skipUnless(ctypes.util.find_library("pcap"), "no libpcap")
    def test_scan_through_libpcap(self):
        """The macOS / Windows path: the same controller over libpcap instead of AF_PACKET."""
        transport = avb.PcapTransport("lo", self.LO.mac)
        try:
            controller = avb.Controller(transport)
            found = controller.discover(0.6)
            self.assertEqual(set(found), {"001b92fffe010203", "001b92fffe0a0b0c"})
            amp = found["001b92fffe010203"]
            self.assertEqual(controller.read_entity(amp)["entity_name"], "AMP-AVB")
            self.assertEqual(controller.milan_info(amp)["certification"], "1.2.0.0")
            controller.identify(amp, True)
            self.assertEqual(self.listener.identify_values, [avb.IDENTIFY_ON])
            # Nothing to read: returns promptly instead of blocking.
            started = time.monotonic()
            while transport.recv(0.2) is not None:
                pass
            self.assertLess(time.monotonic() - started, 2)
        finally:
            transport.close()

    def test_identify_on_then_off(self):
        """Identify switches the device's identify control on, then off after the time given."""
        entity = {"entity_id": "001b92fffe010203", "mac": "00:1b:92:01:02:03",
                  "identify_control_index": 3}
        avb.identify(self.LO, entity, seconds=0.05)
        self.assertEqual(self.listener.identify_values, [avb.IDENTIFY_ON, avb.IDENTIFY_OFF])


# --- Every device ----------------------------------------------------------------------

class HostsTest(unittest.TestCase):
    """Finding every device: makers from MACs, the addresses to sweep, Dante heartbeats."""
    def test_vendor(self):
        """A MAC's maker comes from its prefix; a random (locally administered) address says so."""
        self.assertEqual(hosts.vendor("00:1D:C1:12:34:56"), "Audinate")
        self.assertEqual(hosts.vendor("02:00:00:00:00:01"), "Private (random) address")
        self.assertIsNone(hosts.vendor(None))

    def test_sweep_targets(self):
        """A sweep covers the card's own /24 except itself, even on a big link-local network."""
        small = netif.Interface("en0", "192.168.10.99", "255.255.255.0")
        targets = hosts.sweep_targets([small])
        self.assertEqual(len(targets), 253)
        self.assertNotIn(("192.168.10.99", "192.168.10.99"), targets)
        link_local = netif.Interface("en1", "169.254.7.8", "255.255.0.0")
        self.assertEqual(len(hosts.sweep_targets([link_local])), 253)  # own /24 only
        wide = netif.Interface("en2", "10.0.4.9", "255.255.252.0")
        self.assertEqual(len(hosts.sweep_targets([wide])), 253)  # a /22: own /24 only

    def test_sweep_paced_and_known_skipped(self):
        """Addresses in the ARP cache are not swept; two cards are taken in turn; the packets
        are paced (no burst of ARP requests)."""
        a = netif.Interface("en0", "192.168.10.99", "255.255.255.0")
        b = netif.Interface("en1", "10.0.0.5", "255.255.255.0")
        targets = hosts.sweep_targets([a, b], known={"192.168.10.1", "10.0.0.1"})
        self.assertNotIn(("192.168.10.99", "192.168.10.1"), targets)
        self.assertEqual(len(targets), 2 * 252)
        self.assertEqual([t[0] for t in targets[:4]],
                         ["192.168.10.99", "10.0.0.5", "192.168.10.99", "10.0.0.5"])
        self.assertGreaterEqual(hosts.SWEEP_GAP, 0.005)

    def test_heartbeat_on_loopback(self):
        """Listening for heartbeats returns only real addresses (multicast loopback may not work
        here)."""
        def send():
            """Send a few heartbeats to Dante's heartbeat group, looped back to this computer."""
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, 1)
            for _ in range(5):
                try:
                    sock.sendto(b"heartbeat", (hosts.HEARTBEAT_GROUP, hosts.HEARTBEAT_PORT))
                except OSError:
                    pass
                threading.Event().wait(0.05)
            sock.close()
        threading.Timer(0.1, send).start()
        found = hosts.heartbeat(0.6)
        # Multicast loopback depends on the machine's routes; only check what came back is sane.
        for ip in found:
            socket.inet_aton(ip)


class NetifTest(unittest.TestCase):
    """Reading this computer's network cards from ifconfig (macOS, Linux) and Windows tools."""
    def test_ifconfig(self):
        """The network cards in ifconfig's output: address, netmask and MAC."""
        text = (
            "lo0: flags=8049<UP,LOOPBACK,RUNNING,MULTICAST> mtu 16384\n"
            "\tinet 127.0.0.1 netmask 0xff000000\n"
            "en0: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500\n"
            "\tether a4:83:e7:00:00:99\n"
            "\tinet 192.168.10.99 netmask 0xffffff00 broadcast 192.168.10.255\n"
        )
        found = netif.parse_ifconfig(text)
        en0 = [i for i in found if i.name == "en0"][0]
        self.assertEqual((en0.ip, en0.netmask, en0.mac),
                         ("192.168.10.99", "255.255.255.0", "a4:83:e7:00:00:99"))

    def test_windows(self):
        """On Windows, getmac and ipconfig together give the card's pcap name, MAC and network."""
        getmac = ('"Connection Name","Network Adapter","Physical Address","Transport Name"\n'
                  '"Ethernet","Intel(R) Ethernet","A4-83-E7-00-00-99",'
                  '"\\Device\\Tcpip_{1234ABCD-0000-0000-0000-000000000000}"\n')
        ipconfig = ("Ethernet adapter Ethernet:\n\n"
                    "   IPv4 Address. . . . . . . . . . . : 192.168.10.99\n"
                    "   Subnet Mask . . . . . . . . . . . : 255.255.255.0\n"
                    "   Default Gateway . . . . . . . . . : 192.168.10.1\n")
        found = netif.parse_windows(getmac, ipconfig)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].name, "\\Device\\NPF_{1234ABCD-0000-0000-0000-000000000000}")
        self.assertEqual(found[0].mac, "a4:83:e7:00:00:99")
        self.assertEqual(found[0].network.prefixlen, 24)
        self.assertEqual(found[0].shown, "Ethernet")


class MacTest(unittest.TestCase):
    """Output from a real macOS, as the mapper reads it there."""

    IFCONFIG = (
        "lo0: flags=8049<UP,LOOPBACK,RUNNING,MULTICAST> mtu 16384\n"
        "\toptions=1203<RXCSUM,TXCSUM,TXSTATUS,SW_TIMESTAMP>\n"
        "\tinet 127.0.0.1 netmask 0xff000000\n"
        "\tinet6 ::1 prefixlen 128 \n"
        "en0: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500\n"
        "\toptions=6460<TSO4,TSO6,CHANNEL_IO,PARTIAL_CSUM,ZEROINVERT_CSUM>\n"
        "\tether 3c:22:fb:12:34:56\n"
        "\tinet6 fe80::1c2b:3d4e:5f60:7182%en0 prefixlen 64 secured scopeid 0xb \n"
        "\tinet 192.168.1.40 netmask 0xffffff00 broadcast 192.168.1.255\n"
        "\tnd6 options=201<PERFORMNUD,DAD>\n"
        "\tmedia: autoselect\n"
        "\tstatus: active\n"
        "en7: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500\n"
        "\tether 00:e0:4c:68:00:01\n"
        "\tinet 169.254.20.30 netmask 0xffff0000 broadcast 169.254.255.255\n"
        "\tmedia: autoselect (1000baseT <full-duplex>)\n"
        "awdl0: flags=8863<UP,BROADCAST,SMART,RUNNING,PROMISC,SIMPLEX,MULTICAST> mtu 1500\n"
        "\tether 9e:4f:00:00:00:01\n"
        "\tinet6 fe80::9c4f:ff:fe00:1%awdl0 prefixlen 64 scopeid 0xc \n"
        "utun0: flags=8051<UP,POINTOPOINT,RUNNING,MULTICAST> mtu 1380\n"
        "\tinet6 fe80::ce81:b1c:bd2c:69e%utun0 prefixlen 64 scopeid 0xd \n"
    )
    ARP = (
        "? (192.168.1.1) at 0:11:22:33:44:55 on en0 ifscope [ethernet]\n"
        "? (192.168.1.12) at (incomplete) on en0 ifscope [ethernet]\n"
        "? (192.168.1.255) at ff:ff:ff:ff:ff:ff on en0 ifscope [ethernet]\n"
        "? (169.254.20.31) at 0:1d:c1:a:b:c on en7 [ethernet]\n"
        "? (224.0.0.251) at 1:0:5e:0:0:fb on en0 ifscope permanent [ethernet]\n"
    )

    def test_ifconfig(self):
        """Only cards with IPv4 are kept, with their addresses, netmasks and MACs."""
        found = {i.name: i for i in netif.parse_ifconfig(self.IFCONFIG)}
        self.assertEqual(set(found), {"lo0", "en0", "en7"})  # only cards with IPv4
        self.assertEqual((found["en0"].ip, found["en0"].netmask, found["en0"].mac),
                         ("192.168.1.40", "255.255.255.0", "3c:22:fb:12:34:56"))
        self.assertEqual((found["en7"].ip, found["en7"].network.prefixlen, found["en7"].mac),
                         ("169.254.20.30", 16, "00:e0:4c:68:00:01"))

    def test_arp(self):
        """macOS's arp output: incomplete, broadcast and multicast entries are left out."""
        self.assertEqual(topology.parse_arp(self.ARP), {
            "192.168.1.1": "00:11:22:33:44:55",
            "169.254.20.31": "00:1d:c1:0a:0b:0c",
        })

    def test_arp_cards(self):
        """The card of each entry: macOS's "on en7", Windows' "Interface:" heading."""
        cards = {}
        topology.parse_arp(self.ARP, cards=cards)
        self.assertEqual(cards, {"192.168.1.1": "en0", "169.254.20.31": "en7"})
        cards = {}
        topology.parse_arp("Interface: 192.168.1.40 --- 0x7\n"
                           "  192.168.1.1           00-11-22-33-44-55     dynamic\n",
                           cards=cards)
        self.assertEqual(cards, {"192.168.1.1": "192.168.1.40"})

    def test_windows_arp(self):
        """Windows' arp output: dashes become colons, broadcast entries are left out."""
        out = ("Interface: 192.168.1.40 --- 0x7\n"
               "  Internet Address      Physical Address      Type\n"
               "  192.168.1.1           00-11-22-33-44-55     dynamic\n"
               "  192.168.1.255         ff-ff-ff-ff-ff-ff     static\n")
        self.assertEqual(topology.parse_arp(out), {"192.168.1.1": "00:11:22:33:44:55"})


class WindowsPowershellTest(unittest.TestCase):
    """Reading network cards from PowerShell's JSON on Windows."""
    def test_parse(self):
        """A card with an IPv4 address and a MAC is found with its pcap name; others are left
        out."""
        text = json.dumps({
            "a": [{"ifIndex": 7, "InterfaceGuid": "{1234ABCD-0000-0000-0000-000000000000}",
                   "MacAddress": "A4-83-E7-00-00-99", "Name": "Ethernet 2"},
                  {"ifIndex": 9, "InterfaceGuid": "{99}", "MacAddress": "", "Name": "VPN"}],
            "i": [{"InterfaceIndex": 7, "IPAddress": "169.254.20.30", "PrefixLength": 16},
                  {"InterfaceIndex": 1, "IPAddress": "127.0.0.1", "PrefixLength": 8}],
        })
        found = netif.parse_powershell(text)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].name, "\\Device\\NPF_{1234ABCD-0000-0000-0000-000000000000}")
        self.assertEqual((found[0].ip, found[0].netmask, found[0].mac),
                         ("169.254.20.30", "255.255.0.0", "a4:83:e7:00:00:99"))
        # Shown by its adapter name, not its NPF device.
        self.assertEqual(found[0].shown, "Ethernet 2")
        self.assertTrue(netif.card_label(found[0]).startswith("Ethernet 2  ·  169.254.20.30"))

    def test_single_items_and_garbage(self):
        """A lone card (an object, not a list) still reads; text that is not JSON gives nothing."""
        # ConvertTo-Json writes a lone item as an object, not a list.
        text = json.dumps({"a": {"ifIndex": 3, "InterfaceGuid": "{G}",
                                 "MacAddress": "00-11-22-33-44-55", "Name": "Ethernet"},
                           "i": {"InterfaceIndex": 3, "IPAddress": "10.0.0.5", "PrefixLength": 24}})
        self.assertEqual([i.ip for i in netif.parse_powershell(text)], ["10.0.0.5"])
        self.assertEqual(netif.parse_powershell("not json"), [])


class MdnsHostsTest(unittest.TestCase):
    """Other devices found by mDNS."""
    def test_hosts_and_types(self):
        """The mDNS cache gives the service types, each host's names and services, and reverse
        names."""
        cache = mdns.RecordCache()
        cache.add([
            {"name": mdns.SERVICE_TYPES, "type": mdns.TYPE_PTR, "ttl": 1,
             "data": "_http._tcp.local"},
            {"name": "_http._tcp.local", "type": mdns.TYPE_PTR, "ttl": 1,
             "data": "LIGHTING-DESK._http._tcp.local"},
            {"name": "LIGHTING-DESK._http._tcp.local", "type": mdns.TYPE_SRV, "ttl": 1,
             "data": {"priority": 0, "weight": 0, "port": 80, "target": "desk.local"}},
            {"name": "desk.local", "type": mdns.TYPE_A, "ttl": 1, "data": "192.168.10.70"},
            {"name": "70.10.168.192.in-addr.arpa", "type": mdns.TYPE_PTR, "ttl": 1,
             "data": "desk.local"},
        ])
        self.assertEqual(cache.service_types(), ["_http._tcp.local"])
        self.assertEqual(cache.hosts()["desk.local"]["names"], ["LIGHTING-DESK"])
        self.assertEqual(cache.hosts()["desk.local"]["services"], ["_http"])
        self.assertEqual(cache.reverse_names(), {"192.168.10.70": "desk.local"})
        self.assertEqual(mdns.reverse_name("192.168.10.70"), "70.10.168.192.in-addr.arpa")


# --- Identify --------------------------------------------------------------------------

class IdentifyTest(unittest.TestCase):
    """Flashing a device's lights, for each kind of device."""
    def test_dante_packet_matches_capture(self):
        """Dante's identify packet is byte for byte what Dante Controller sends."""
        # The identify packet as captured by network-audio-controller.
        self.assertEqual(arc.identify_request(0x0BC9).hex(),
                         "ffff00200bc900000000000000000000417564696e6174650731006300000064")

    def test_dante_identify_sends_to_8700(self):
        """Dante identify goes to the device's settings port (8700) as a Dante packet."""
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind(("127.0.0.1", 0))
        sock.settimeout(1)
        original = arc.SETTINGS_PORT
        arc.SETTINGS_PORT = sock.getsockname()[1]
        try:
            arc.identify("127.0.0.1")
            data, _ = sock.recvfrom(100)
        finally:
            arc.SETTINGS_PORT = original
            sock.close()
        self.assertEqual(data[:2], b"\xff\xff")
        self.assertIn(b"Audinate\x07\x31", data)

    def test_unica_blink_payload(self):
        """Unica blink and blink-off are DEVICE_MANAGEMENT special actions."""
        sent = []
        original = unica._post
        unica._post = lambda ip, payload, *rest: sent.append((ip, payload))
        try:
            unica.blink("10.0.0.5", True)
            unica.blink("10.0.0.5", False)
        finally:
            unica._post = original
        kinds = [p["specialAction"]["deviceManagement"]["type"] for _, p in sent]
        self.assertEqual(kinds, ["BLINK", "BLINK_OFF"])
        self.assertEqual(sent[0][1]["specialAction"]["type"], "DEVICE_MANAGEMENT")


class HelperTest(unittest.TestCase):
    """The scanner helper the macOS app starts as root, through the app's own HelperEngine."""

    TOKEN = "k" * 32

    def setUp(self):
        """Start a helper on a free port with the demo network, and a HelperEngine to talk to it."""
        self.state = app.State(engine.args_from({"demo": True}))
        self.state.say = lambda line: None
        self.server = ThreadingHTTPServer(("127.0.0.1", 0),
                                          app.make_handler(self.state, self.TOKEN))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.port = self.server.server_address[1]
        self.helper = engine.HelperEngine(self.port, self.TOKEN)

    def tearDown(self):
        """Stop the helper's web server."""
        self.server.shutdown()
        self.server.server_close()

    def scanned(self):
        """Ask for a scan and wait (up to 5 s) for the map. Returns the status with it."""
        self.helper.scan({"demo": True})
        for _ in range(100):
            status = self.helper.status()
            if status["model"] and not status["scanning"]:
                return status
            time.sleep(0.05)
        self.fail("no map")

    def test_scan_and_status(self):
        """The helper answers, scans the demo, and counts it as the first map."""
        self.assertTrue(self.helper.alive())
        status = self.scanned()
        self.assertEqual(len(status["model"]["devices"]), 37)  # (with the RMP-D8 and PRODIGY)
        self.assertEqual(status["generation"], 1)

    def test_settings_reach_the_scanner(self):
        """The app's scan settings reach the helper's scanner."""
        self.helper.scan({"demo": True, "switches": ["10.0.0.2@secret"], "avb": False})
        self.assertEqual(self.state.args.switch, ["10.0.0.2@secret"])
        self.assertTrue(self.state.args.no_avb)

    def test_identify(self):
        """Identify works through the helper, and a device that cannot flash gives an error."""
        self.scanned()
        self.assertIn("MILAN-AMP-1", self.helper.identify("avb-milan-amp-1"))
        with self.assertRaises(ValueError):
            self.helper.identify("host-192-168-10-70")  # nothing to flash

    def test_wrong_key_is_refused(self):
        """A request without the right key is refused (403)."""
        other = engine.HelperEngine(self.port, "wrong")
        self.assertFalse(other.alive())
        with self.assertRaises(urllib.error.HTTPError) as caught:
            other.scan({"demo": True})
        self.assertEqual(caught.exception.code, 403)

    def test_json_only(self):
        """A request that is not JSON is refused (415), so a web page cannot send one."""
        request = urllib.request.Request(
            "http://127.0.0.1:%d/api/quit" % self.port, data=b"{}", method="POST",
            headers={"Content-Type": "text/plain", "X-Token": self.TOKEN})
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(request, timeout=3)
        self.assertEqual(caught.exception.code, 415)


class MacHelperStartTest(unittest.TestCase):
    """The administrator password step, with the macOS dialog faked."""

    def run_with(self, returncode, alive=True):
        """Start the helper with the macOS dialog faked: `returncode` 0 is the password given,
        `alive` whether the helper answers. Returns (the helper or None, the command run)."""
        from unittest import mock
        with mock.patch.object(engine, "LOG", os.devnull), \
                mock.patch.object(engine.subprocess, "run") as run, \
                mock.patch.object(engine.HelperEngine, "alive", lambda self: alive):
            run.return_value.returncode = returncode
            result = engine.start_mac_helper(timeout=0.3)
        return result, run.call_args[0][0]

    def test_password_given(self):
        """With the password, the helper runs as root in the background with its port and key."""
        helper, command = self.run_with(0)
        self.assertIsInstance(helper, engine.HelperEngine)
        script = command[2]
        self.assertEqual(command[:2], ["/usr/bin/osascript", "-e"])
        self.assertIn("with administrator privileges", script)
        self.assertIn("--helper --port %d" % int(helper.base.split(":")[2].split("/")[0]),
                      script)
        self.assertIn("NM_TOKEN=%s" % helper.token, script)
        self.assertIn("2>&1 &", script)  # in the background, so the dialog returns at once
        # Run from the source code: Python with the package, from the project folder.
        self.assertIn("-m dante_mapper --helper", script)

    def test_canceled(self):
        """Canceling the dialog gives no helper."""
        self.assertIsNone(self.run_with(1)[0])

    def test_helper_never_answers(self):
        """A helper that never answers gives no helper."""
        self.assertIsNone(self.run_with(0, alive=False)[0])

    def test_applescript_quoting(self):
        """AppleScript strings escape quotes and backslashes."""
        self.assertEqual(engine.applescript_string('a "b" \\c'), '"a \\"b\\" \\\\c"')


# --- The map ---------------------------------------------------------------------------

class TopologyAvbTest(unittest.TestCase):
    """AVB / Milan devices, clocks and every other device on the demo map."""
    def setUp(self):
        """Build the demo map, its devices by id."""
        self.model = topology.build(demo.raw())
        self.devices = {d["id"]: d for d in self.model["devices"]}

    def test_avb_devices_and_stream(self):
        """A Milan amp with redundancy is one device on both networks, with its AVB stream in."""
        amp = self.devices["avb-milan-amp-1"]
        self.assertEqual(amp["protocols"], ["Milan"])
        self.assertEqual(amp["identify"], ["avb"])
        # Milan redundancy: one device, on each network's switch.
        self.assertEqual([(a["switch"], a["if"], a["network"]) for a in amp["attachments"]],
                         [("sw-192-168-10-3", 7, "primary"), ("sw-172-31-10-3", 7, "secondary")])
        flow = [f for f in self.model["flows"] if f["transport"] == "avb"][0]
        self.assertEqual((flow["tx_name"], flow["rx_name"], len(flow["channels"])),
                         ("AVB-STAGEBOX", "MILAN-AMP-1", 2))

    def test_gptp_grandmaster_is_the_avb_switch(self):
        """The gPTP grandmaster is found to be the AVB switch, SW-STAGE."""
        gm = self.model["clock"]["gptp"][0]
        self.assertTrue(gm["is_switch"])
        stage = [s for s in self.model["switches"] if s["name"] == "SW-STAGE"][0]
        self.assertTrue(stage["gptp_grandmaster"])

    def test_two_gptp_islands_is_an_error(self):
        """Two AVB devices with different gPTP grandmasters is an error."""
        raw = demo.raw()
        raw["avb"]["entities"][1]["gptp_grandmaster"] = "001b92fffe0000ff"
        model = topology.build(raw)
        self.assertTrue(any("gPTP grandmasters in domain" in i["text"] for i in model["issues"]))

    def test_other_devices_and_this_computer(self):
        """Devices that are not audio are named from mDNS, and this computer is shown once per
        card, each on the switch port its card is plugged into."""
        desk = self.devices["host-192-168-10-70"]
        self.assertEqual((desk["kind"], desk["name"]), ("other", "LIGHTING-DESK"))
        self.assertEqual(desk["services"], ["_http", "_osc"])
        primary, secondary = self.devices["self"], self.devices["self-en1"]
        self.assertEqual((primary["name"], primary["ips"], primary["card"]),
                         ("This computer (en0)", ["192.168.10.99"], "en0"))
        self.assertEqual((secondary["name"], secondary["ips"]),
                         ("This computer (en1)", ["172.31.10.99"]))
        self.assertEqual([(a["network"], a["if"]) for a in primary["attachments"]],
                         [("primary", 2)])
        self.assertEqual([(a["network"], a["if"]) for a in secondary["attachments"]],
                         [("secondary", 2)])

    def test_every_device_is_shown_on_its_own(self):
        """Seven office devices behind one switch port are each shown, not grouped."""
        # The venue's office network behind port 8: seven devices, each with its own row.
        behind = [d for d in self.devices.values()
                  if any(a["switch"] == "sw-192-168-10-2" and a["if"] == 8
                         for a in d["attachments"])]
        self.assertEqual(len(behind), 7)
        self.assertIn("office-printer.venue.lan", [d["name"] for d in behind])
        self.assertFalse([d for d in self.devices.values() if d["kind"] == "group"])

    def test_dante_and_unica_identify(self):
        """Each device can be flashed every way it supports: Dante and Unica, or just Dante."""
        self.assertEqual(self.devices["dev-amp-main-l"]["identify"], ["dante", "unica"])
        self.assertEqual(self.devices["dev-foh-console"]["identify"], ["dante"])

    def test_avb_entity_with_same_mac_joins_the_dante_device(self):
        """An AVB entity with a Dante device's MAC is the same device, with both protocols."""
        raw = demo.raw()
        raw["avb"]["entities"][0]["mac"] = "00:1d:c1:10:00:10"  # FOH-CONSOLE's MAC
        model = topology.build(raw)
        console = [d for d in model["devices"] if d["name"] == "FOH-CONSOLE"][0]
        self.assertEqual(console["protocols"], ["Dante", "Milan"])
        self.assertEqual(console["identify"], ["dante", "avb"])


if __name__ == "__main__":
    unittest.main()


class MdnsAddressGoneTest(unittest.TestCase):
    def test_browse_skips_an_address_that_cannot_be_used(self):
        """An interface address that went away (Errno 49) is logged and skipped."""
        lines = []
        with mock.patch.object(mdns, "_socket",
                               side_effect=OSError(49, "Can't assign requested address")):
            cache = mdns.browse_cache(0.1, "192.0.2.7", [], log=lines.append)
        self.assertEqual(cache.devices(), {})
        self.assertIn("192.0.2.7", lines[0])
