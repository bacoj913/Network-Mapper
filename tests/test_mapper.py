"""Tests for the network mapper's scanning, map building, routing and logs. From the project
folder (network-mapper): python -m unittest discover -s tests"""

import copy
import json
import os
import socket
import struct
import sys
import threading
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from dante_mapper import arc, comms, demo, eventlog, mdns, ptp, routes, snmp, topology, unica  # noqa: E402


# --- mDNS ------------------------------------------------------------------------------

def _rr(name_bytes, rtype, rdata, ttl=120):
    """One mDNS resource record: its name, type, class IN with cache-flush, TTL and data."""
    return name_bytes + struct.pack(">HHIH", rtype, 0x8001, ttl, len(rdata)) + rdata


def dante_reply():
    """A reply like a Dante device sends: PTR, SRV, TXT and A, using name compression."""
    header = struct.pack(">HHHHHH", 0, 0x8400, 0, 1, 0, 3)
    packet = bytearray(header)
    service_at = len(packet)  # the PTR record's own name, which the instance name points back to
    instance = bytes([8]) + b"AMP-MAIN" + struct.pack(">H", 0xC000 | service_at)
    packet += _rr(mdns.encode_name(mdns.SERVICE_ARC), mdns.TYPE_PTR, instance)
    ptr_rdata_at = len(packet) - len(instance)
    host = mdns.encode_name("AMP-MAIN.local")
    srv = struct.pack(">HHH", 0, 0, 4440) + host
    packet += _rr(struct.pack(">H", 0xC000 | ptr_rdata_at), mdns.TYPE_SRV, srv)
    host_at = len(packet) - len(host)
    txt = b"".join(bytes([len(e)]) + e for e in (b"mf=Powersoft", b"model=X8", b"arcp_vers=2.7"))
    packet += _rr(struct.pack(">H", 0xC000 | ptr_rdata_at), mdns.TYPE_TXT, txt)
    packet += _rr(struct.pack(">H", 0xC000 | host_at), mdns.TYPE_A, bytes([192, 168, 10, 31]))
    return bytes(packet)


class MdnsTest(unittest.TestCase):
    """Finding Dante devices by mDNS: queries, replies and the record cache."""
    def test_query_names(self):
        """A query asks once for each service, as a PTR question."""
        query = mdns.build_query([mdns.SERVICE_ARC])
        self.assertEqual(struct.unpack(">H", query[4:6])[0], 1)
        self.assertIn(b"\x0d_netaudio-arc\x04_udp\x05local\x00", query)
        self.assertEqual(query[-4:], struct.pack(">HH", mdns.TYPE_PTR, mdns.CLASS_IN))

    def test_parse_reply_with_compression(self):
        """A reply using name compression reads back its PTR, SRV, TXT and A records."""
        records = mdns.parse_packet(dante_reply())
        types = [r["type"] for r in records]
        self.assertEqual(types, [mdns.TYPE_PTR, mdns.TYPE_SRV, mdns.TYPE_TXT, mdns.TYPE_A])
        self.assertEqual(records[0]["data"], "AMP-MAIN._netaudio-arc._udp.local")
        self.assertEqual(records[1]["data"]["port"], 4440)
        self.assertEqual(records[1]["data"]["target"], "AMP-MAIN.local")
        self.assertEqual(records[2]["data"]["model"], "X8")
        self.assertEqual(records[3]["data"], "192.168.10.31")

    def test_cache_builds_device(self):
        """The cache turns a Dante device's records into one device with its name, IP and
        services."""
        cache = mdns.RecordCache()
        cache.add(mdns.parse_packet(dante_reply()), "192.168.10.31")
        devices = cache.devices()
        self.assertEqual(list(devices), ["amp-main.local"])
        device = devices["amp-main.local"]
        self.assertEqual(device["name"], "AMP-MAIN")
        self.assertEqual(device["ips"], ["192.168.10.31"])
        self.assertEqual(device["services"]["arc"]["txt"]["mf"], "Powersoft")

    def test_channel_records_name_the_device(self):
        """A device found only by its channel records gets its name and transmit channels from
        them."""
        cache = mdns.RecordCache()
        cache.ptr[mdns.SERVICE_CHAN.lower()] = {"01@STAGEBOX._netaudio-chan._udp.local",
                                                "02@STAGEBOX._netaudio-chan._udp.local"}
        for ch in ("01", "02"):
            key = ("%s@STAGEBOX._netaudio-chan._udp.local" % ch).lower()
            cache.srv[key] = {"port": 4455, "target": "stagebox.local"}
            cache.txt[key] = {"rate": "48000"}
        device = cache.devices()["stagebox.local"]
        self.assertEqual(device["name"], "STAGEBOX")
        self.assertEqual(device["tx_channels"], ["01", "02"])

    def test_relayed_records_are_not_the_relay(self):
        """A device that repeats other hosts' records (an AES67 card) is not their address:
        a host without an A record gets the sender's address only when the sender sent its
        records alone."""
        def srv(instance, service, target):
            return [{"type": mdns.TYPE_PTR, "name": service, "data": instance},
                    {"type": mdns.TYPE_SRV, "name": instance,
                     "data": {"port": 631, "target": target}}]
        cache = mdns.RecordCache()
        relay = "10.0.0.50"
        cache.add(srv("Printer @ Office Laptop._ipp._tcp.local", "_ipp._tcp.local",
                      "office-laptop.local") +
                  srv("Panel-1._http._tcp.local", "_http._tcp.local", "panel-1.local") +
                  [{"type": mdns.TYPE_A, "name": "panel-1.local", "data": "10.0.0.60"}], relay)
        cache.add(srv("Lone._http._tcp.local", "_http._tcp.local", "lone.local"), "10.0.0.70")
        found = cache.hosts()
        self.assertEqual(found["office-laptop.local"]["ips"], [])  # (relayed: no address)
        self.assertEqual(found["panel-1.local"]["ips"], ["10.0.0.60"])
        self.assertEqual(found["lone.local"]["ips"], ["10.0.0.70"])  # (its own records)

    def test_own_records_are_this_computer(self):
        """This computer's records, with the number macOS adds to a taken name, are this
        computer's; another computer's are not."""
        local = {"Office-Laptop", "Office Laptop"}
        self.assertTrue(mdns.is_own("Office-Laptop-4.local", [], local))
        self.assertTrue(mdns.is_own("x.local", ["HP Printer @ Office Laptop (2)"], local))
        self.assertTrue(mdns.is_own("x.local", ["72CB@Office Laptop (2)"], local))
        self.assertFalse(mdns.is_own("Stage-Laptop.local", ["Printer @ Stage Laptop"], local))
        self.assertFalse(mdns.is_own("Office-Laptop.local", [], set()))

    def test_ptp_sender_address(self):
        """A device known only from a switch's MAC table gets its address from the PTP
        messages it sends (no ARP entry: this computer has only a link-local address on
        its VLAN)."""
        raw = demo.raw()
        mac, ip = "02:00:00:00:aa:01", "10.0.99.5"
        raw["switches"][0]["fdb"][mac] = 1
        raw["clock"]["followers"][mac] = {"version": 2, "domain": 0, "ip": ip}
        device = next(d for d in topology.build(raw)["devices"] if mac in d["macs"])
        self.assertEqual(device["ips"], [ip])

    def test_compression_loop_is_an_error(self):
        """A compression pointer that points at itself is an error, not an endless loop."""
        packet = struct.pack(">HHHHHH", 0, 0, 0, 1, 0, 0) + b"\xc0\x0c"
        with self.assertRaises(ValueError):
            mdns.parse_packet(packet)


# --- ARC -------------------------------------------------------------------------------

def rx_page(message_id, channels, more=False):
    """A 0x3000 response. channels: (number, rx name, tx channel, tx device, status)."""
    body = bytearray([16, len(channels)])
    strings = bytearray()
    table_end = arc.HEADER_SIZE + 2 + 16 * arc.RX_RECORD_SIZE
    records = []
    for number, rx_name, tx_ch, tx_dev, status in channels:
        def put(text):
            """Add a string to the page's string area and return its offset (0 for none)."""
            if text is None:
                return 0
            offset = table_end + len(strings)
            strings.extend(text.encode() + b"\x00")
            return offset
        records.append(struct.pack(">HHHHHHHHHH", number, 0, 0, put(tx_ch), put(tx_dev),
                                   put(rx_name), 0, status, 0, 0))
    body += b"".join(records) + bytes(arc.RX_RECORD_SIZE * (16 - len(channels))) + strings
    result = arc.RESULT_MORE_PAGES if more else arc.RESULT_SUCCESS
    header = struct.pack(">HHHHH", arc.PROTOCOL_ID, 10 + len(body), message_id,
                         arc.OPCODE_RX_CHANNELS, result)
    return header + bytes(body)


class FakeDanteDevice:
    """Answers ARC requests on a localhost UDP port."""

    def __init__(self, name="AMP-MAIN", tx=8, rx=20, subscribed=None):
        """Start answering ARC on a free localhost port: `subscribed` is {rx channel: (tx channel,
        tx device, status)}."""
        self.name = name
        self.tx, self.rx = tx, rx
        self.subscribed = subscribed or {}
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.requests = []
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        """Answer device name, channel count and receive channel requests until closed."""
        while True:
            try:
                data, addr = self.sock.recvfrom(2048)
            except OSError:
                return
            _, _, message_id, opcode = struct.unpack(">HHHH", data[:8])
            self.requests.append((opcode, data[8:]))
            if opcode == arc.OPCODE_DEVICE_NAME:
                body = self.name.encode() + b"\x00"
            elif opcode == arc.OPCODE_CHANNEL_COUNT:
                body = struct.pack(">HHH", 0x0102, self.tx, self.rx) + bytes(10)
            elif opcode == arc.OPCODE_RX_CHANNELS:
                first = struct.unpack(">H", data[12:14])[0]
                last = min(self.rx, first + 15)
                chans = []
                for n in range(first, last + 1):
                    tx_ch, tx_dev, status = self.subscribed.get(n, (None, None, 0))
                    chans.append((n, "In %d" % n, tx_ch, tx_dev, status))
                self.sock.sendto(rx_page(message_id, chans, more=last < self.rx), addr)
                continue
            else:
                continue
            self.sock.sendto(struct.pack(">HHHHH", arc.PROTOCOL_ID, 10 + len(body), message_id,
                                         opcode, arc.RESULT_SUCCESS) + body, addr)

    def close(self):
        """Stop answering."""
        self.sock.close()


class ArcTest(unittest.TestCase):
    """Reading a Dante device over Dante control (ARC): requests, replies and the client."""
    def test_request_layout(self):
        """Device name and receive channel requests are byte for byte what Dante devices expect."""
        self.assertEqual(arc.device_name_request(0x0102).hex(), "27ff000a010210020000")
        self.assertEqual(arc.rx_channels_request(17, 5).hex(),
                         "27ff00100005300000000001" "00110000")

    def test_parse_rx_page(self):
        """A page of receive channels reads with each subscription's device, transport and
        status."""
        page = rx_page(1, [(1, "In 1", "L", "FOH", 0x0009), (2, "In 2", "02", ".", 0x0004),
                           (3, "In 3", None, None, 0), (4, "In 4", "X", "GONE", 0x0001)])
        channels, more = arc.parse_rx_page(page)
        self.assertFalse(more)
        self.assertEqual(channels[0]["tx_device"], "FOH")
        self.assertEqual(channels[0]["transport"], "unicast")
        self.assertTrue(channels[1]["self"])
        self.assertIsNone(channels[2]["tx_channel"])
        self.assertEqual(channels[3]["severity"], "warning")  # (unresolved: a warning)

    def test_wrong_opcode_is_rejected(self):
        """A reply to a different request is refused."""
        page = bytearray(rx_page(1, []))
        page[6:8] = b"\x10\x00"
        with self.assertRaises(arc.ArcError):
            arc.parse_rx_page(bytes(page))

    def test_client_reads_a_device(self):
        """The client reads a device's name, channel counts and all its receive channels (two
        pages)."""
        device = FakeDanteDevice(subscribed={1: ("L", "FOH", 0x0009), 18: ("SUB", "FOH", 0x000A)})
        try:
            info = arc.ArcClient("127.0.0.1", device.port, timeout=0.5).read_all()
        finally:
            device.close()
        self.assertEqual(info["arc_name"], "AMP-MAIN")
        self.assertEqual((info["tx_count"], info["rx_count"]), (8, 20))
        self.assertEqual(len(info["rx_channels"]), 20)  # two pages
        self.assertEqual(info["rx_channels"][17]["transport"], "multicast")
        self.assertEqual(info["errors"], [])

    def test_client_reports_silence(self):
        """A device that never answers gives errors, not a name."""
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind(("127.0.0.1", 0))
        try:
            info = arc.ArcClient("127.0.0.1", sock.getsockname()[1], timeout=0.05,
                                 retries=0).read_all()
        finally:
            sock.close()
        self.assertNotIn("arc_name", info)
        self.assertEqual(len(info["errors"]), 2)


# --- PTP -------------------------------------------------------------------------------

def v1_sync(source, grandmaster, boundary=False):
    """A PTPv1 Sync message from `source` (its MAC) naming `grandmaster`, as Dante devices send."""
    p = bytearray(124)
    p[0:2] = b"\x00\x01"
    p[2:4] = b"\x00\x01"
    p[4:9] = b"_DFLT"
    p[20] = 1
    p[22:28] = source
    p[32] = ptp.V1_SYNC
    p[54:60] = grandmaster
    p[67] = 2
    p[77] = 1
    p[79] = 1 if boundary else 0
    return bytes(p)


def v1_delay_req(source):
    """A PTPv1 Delay_Req message from `source`: what a clock follower sends."""
    p = bytearray(124)
    p[0:2] = b"\x00\x01"
    p[4:9] = b"_DFLT"
    p[22:28] = source
    p[32] = ptp.V1_DELAY_REQ
    return bytes(p)


class PtpTest(unittest.TestCase):
    """Reading PTP messages and finding the clock leader."""
    LEADER = bytes.fromhex("001dc1100010")
    FOLLOWER = bytes.fromhex("001dc1310001")

    def test_v1_sync(self):
        """A PTPv1 Sync reads with its domain, source and grandmaster."""
        msg = ptp.parse(v1_sync(self.LEADER, self.LEADER))
        self.assertEqual(msg["subdomain"], "_DFLT")
        self.assertEqual(msg["source"], "00:1d:c1:10:00:10")
        self.assertEqual(msg["grandmaster"], "00:1d:c1:10:00:10")
        self.assertTrue(msg["preferred"])

    def test_clock_map(self):
        """The clock map finds the one leader (sending Sync) and its followers (sending
        Delay_Req)."""
        clocks = ptp.ClockMap()
        clocks.add(ptp.parse(v1_sync(self.LEADER, self.LEADER)), "192.168.10.10")
        clocks.add(ptp.parse(v1_sync(self.LEADER, self.LEADER)), "192.168.10.10")
        clocks.add(ptp.parse(v1_delay_req(self.FOLLOWER)), "192.168.10.31")
        summary = clocks.summary()
        self.assertEqual(len(summary["leaders"]), 1)
        self.assertEqual(summary["leaders"][0]["ip"], "192.168.10.10")
        self.assertIn("00:1d:c1:31:00:01", summary["followers"])

    def test_v2_announce(self):
        """A PTPv2 Announce reads with its grandmaster and priority."""
        p = bytearray(64)
        p[0] = 0x0B
        p[1] = 0x02
        p[4] = 0
        p[20:28] = bytes.fromhex("001dc1fffe100010")
        p[47] = 128
        p[53:61] = bytes.fromhex("001dc1fffe100010")
        msg = ptp.parse(bytes(p))
        self.assertEqual(msg["grandmaster"], "00:1d:c1:10:00:10")
        self.assertEqual(msg["priority1"], 128)

    def test_garbage(self):
        """A packet too short to be PTP gives None."""
        self.assertIsNone(ptp.parse(b"\x00" * 10))


# --- SNMP ------------------------------------------------------------------------------

class FakeAgent:
    """An SNMP agent on localhost serving a sorted table of OIDs."""

    def __init__(self, table):
        """Serve `table` ({OID: value}) on a free localhost port, read with community "public"."""
        def key(oid):
            """An OID as a list of numbers, so OIDs sort in SNMP's order."""
            return [int(p) for p in oid.split(".")]
        self.table = sorted(table.items(), key=lambda kv: key(kv[0]))
        self.key = key
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._run, daemon=True).start()

    def _encode(self, oid, value):
        """One variable binding for a reply: the OID and its value, encoded by the value's type."""
        if isinstance(value, bytes):
            v = snmp.tlv(snmp.OCTET_STRING, value)
        elif isinstance(value, tuple):  # (tag, int)
            v = snmp.encode_int(value[1], value[0])
        elif value is None:
            v = snmp.tlv(snmp.END_OF_MIB_VIEW, b"")
        elif isinstance(value, str):  # an OBJECT IDENTIFIER
            v = snmp.encode_oid(value)
        else:
            v = snmp.encode_int(value)
        return snmp.tlv(snmp.SEQUENCE, snmp.encode_oid(oid) + v)

    def _run(self):
        """Answer GET, GETBULK and SET requests until closed."""
        while True:
            try:
                data, addr = self.sock.recvfrom(4096)
            except OSError:
                return
            _, message, _ = snmp.decode_tlv(data)
            _, _, o = snmp.decode_tlv(message, 0)
            _, community, o = snmp.decode_tlv(message, o)
            pdu_type, pdu, _ = snmp.decode_tlv(message, o)
            _, rid, p = snmp.decode_tlv(pdu, 0)
            _, _, p = snmp.decode_tlv(pdu, p)
            _, reps, p = snmp.decode_tlv(pdu, p)
            _, vbs, _ = snmp.decode_tlv(pdu, p)
            _, vb, _ = snmp.decode_tlv(vbs, 0)
            _, oid_raw, vo = snmp.decode_tlv(vb, 0)
            oid = snmp.decode_oid(oid_raw)
            error = 0
            out = []
            if pdu_type == snmp.SET:
                vtag, vraw, _ = snmp.decode_tlv(vb, vo)
                error = self.on_set(oid, snmp.decode_value(vtag, vraw), community)
            elif community != b"public":
                continue
            elif pdu_type == snmp.GET:  # every OID asked for, each answered or noSuchObject
                o = 0
                while o < len(vbs):
                    _, vb, o = snmp.decode_tlv(vbs, o)
                    _, oid_raw, _ = snmp.decode_tlv(vb, 0)
                    oid = snmp.decode_oid(oid_raw)
                    value = dict(self.table).get(oid)
                    out.append(self._encode(oid, value) if value is not None else
                               snmp.tlv(snmp.SEQUENCE, snmp.encode_oid(oid) +
                                        snmp.tlv(snmp.NO_SUCH_OBJECT, b"")))
            else:
                after = [kv for kv in self.table if self.key(kv[0]) > self.key(oid)]
                count = int.from_bytes(reps, "big")
                for k, v in after[:count]:
                    out.append(self._encode(k, v))
                if len(after) < count:
                    out.append(self._encode(oid, None))
            reply_pdu = snmp.tlv(snmp.RESPONSE, snmp.tlv(snmp.INTEGER, rid) +
                                 snmp.encode_int(error) + snmp.encode_int(0) +
                                 snmp.tlv(snmp.SEQUENCE, b"".join(out)))
            self.sock.sendto(snmp.tlv(snmp.SEQUENCE, snmp.encode_int(1) +
                                      snmp.tlv(snmp.OCTET_STRING, community) + reply_pdu), addr)

    def on_set(self, oid, value, community):
        """A SET: the SNMP error status to answer (0: done). Read-only by default."""
        return 17  # notWritable

    def close(self):
        """Stop answering."""
        self.sock.close()


def switch_table():
    """What a small switch answers over SNMP: its name, three ports (port 2 at 100 Mb/s with
    errors), two MACs it has learned, and an LLDP neighbor (SW-STAGE) on port 9."""
    mac = bytes.fromhex("001dc1310001")
    other = bytes.fromhex("001122000003")
    t = {
        snmp.SYS_NAME: b"SW-FOH",
        snmp.SYS_DESCR: b"Test switch",
        snmp.BRIDGE_ADDRESS: bytes.fromhex("001122000002"),
        # Something after our tables, so walks end on a different prefix.
        "1.3.6.1.2.1.99.1": 1,
    }
    for i in (1, 2, 9):
        t["%s.%d" % (snmp.IF_NAME, i)] = b"ge-0/0/%d" % i
        t["%s.%d" % (snmp.IF_HIGH_SPEED, i)] = (snmp.GAUGE32, 100 if i == 2 else 1000)
        t["%s.%d" % (snmp.IF_OPER_STATUS, i)] = 1
        t["%s.%d" % (snmp.IF_IN_ERRORS, i)] = (snmp.COUNTER32, 7 if i == 2 else 0)
        t["%s.%d" % (snmp.BASE_PORT_IFINDEX, i)] = i
    t["%s.10.%s" % (snmp.DOT1Q_FDB_PORT, ".".join(str(b) for b in mac))] = 2
    t["%s.10.%s" % (snmp.DOT1Q_FDB_PORT, ".".join(str(b) for b in other))] = 9
    t["%s.9" % snmp.LLDP_LOC_PORT_ID] = b"ge-0/0/9"
    t["%s.0.9.1" % snmp.LLDP_REM_CHASSIS_ID] = other
    t["%s.0.9.1" % snmp.LLDP_REM_PORT_ID] = b"ge-0/0/1"
    t["%s.0.9.1" % snmp.LLDP_REM_SYS_NAME] = b"SW-STAGE"
    t["%s.0.9.1.1.4.192.168.10.3" % snmp.LLDP_REM_MAN_ADDR] = 2
    return t


def m4250_table():
    """switch_table() plus what a Netgear M4250 reports about its configuration: VLAN 10 on
    ports 1-2 untagged, VLANs 10 and 20 tagged on port 9 (in LAG 1), IGMP snooping with this
    switch as querier on VLAN 10."""
    from dante_mapper import switchconfig as C
    t = switch_table()
    t[C.SYS_OBJECT_ID] = "1.3.6.1.4.1.4526.100.11.70"
    t[C.NG_MODEL] = b"M4250-10G2F-PoE+"
    t[C.NG_SOFTWARE] = b"13.0.5.16"
    t[C.SYS_UPTIME] = (snmp.TIMETICKS, 100 * (2 * 86400 + 3 * 3600 + 4 * 60))
    t[C.SYS_LOCATION] = b"FOH rack"
    t["%s.650" % snmp.IF_NAME] = b"lag 1"
    t["%s.650" % snmp.IF_OPER_STATUS] = 1
    for i in (1, 2, 9, 650):
        t["%s.%d" % (C.IF_ALIAS, i)] = b"Uplink" if i == 9 else b""
        t["%s.%d" % (C.IF_ADMIN_STATUS, i)] = 1
        t["%s.%d" % (C.DOT3_DUPLEX, i)] = 2 if i == 2 else 3
        t["%s.%d" % (C.LAG_ATTACHED_AGG, i)] = 650 if i == 9 else 0
    for bridge_port, pvid in ((1, 10), (2, 10), (9, 1)):
        t["%s.%d" % (C.PORT_PVID, bridge_port)] = (snmp.GAUGE32, pvid)
        t["%s.%d" % (C.NG_PORT_FLOW_CONTROL, bridge_port)] = 3
    t["%s.%d" % (C.IF_OUT_DISCARDS, 2)] = (snmp.COUNTER32, 55)
    for i, eee, trust in ((1, 0, 4), (2, 1, 2), (9, 2, 4)):
        t["%s.%d" % (C.NG_EEE, i)] = eee
        t["%s.%d" % (C.NG_TRUST, i)] = trust
    t["%s.2" % C.NG_DDISABLE_COMPONENTS] = b"Storm-Control"
    t["%s.2" % C.NG_DDISABLE_REASON] = 8
    t["%s.1" % C.NG_DDISABLE_COMPONENTS] = b""
    t["%s.9" % C.NG_LOOP] = 1
    t["%s.9" % C.NG_LOOP_COUNT] = (snmp.COUNTER32, 3)
    t["%s.1" % C.NG_LOOP] = 2
    t["%s.1" % C.VLAN_STATIC_NAME] = b"default"
    t["%s.10" % C.VLAN_STATIC_NAME] = b"DANTE"
    t["%s.20" % C.VLAN_STATIC_NAME] = b"CONTROL"
    t["%s.1" % C.VLAN_STATIC_EGRESS] = bytes([0b00000000, 0b10000000])
    t["%s.1" % C.VLAN_STATIC_UNTAGGED] = bytes([0b00000000, 0b10000000])
    t["%s.10" % C.VLAN_STATIC_EGRESS] = bytes([0b11000000, 0b10000000])
    t["%s.10" % C.VLAN_STATIC_UNTAGGED] = bytes([0b11000000, 0])
    t["%s.20" % C.VLAN_STATIC_EGRESS] = bytes([0, 0b10000000])
    t["%s.20" % C.VLAN_STATIC_UNTAGGED] = bytes([0, 0])
    t[C.NG_SNOOPING] = 1
    t[C.NG_QUERIER] = 1
    t[C.NG_QUERIER_ADDRESS] = bytes([192, 168, 10, 2])
    for vid, querier in ((10, 1), (20, 0)):
        t["%s.%d.1" % (C.NG_VLAN_SNOOPING, vid)] = 1
        t["%s.%d.1" % (C.NG_QV_ADMIN, vid)] = querier
        t["%s.%d.1" % (C.NG_QV_STATE, vid)] = 1 if querier else 0
        t["%s.%d.1" % (C.NG_QV_LAST_ADDRESS, vid)] = bytes([0, 0, 0, 0])
    t["%s.1.1" % C.PSE_PORT_ADMIN] = 1
    t["%s.1.1" % C.PSE_PORT_STATUS] = 3
    t["%s.1" % C.PSE_MAIN_POWER] = (snmp.GAUGE32, 125)
    t["%s.1" % C.PSE_MAIN_CONSUMPTION] = (snmp.GAUGE32, 12)
    # Statistics (port 2), CPU, a temperature and an optic's received light.
    for field, oid in C.STAT_TABLES:
        value = {"in_ucast": 1000, "in_mcast": 52000, "in_bcast": 30, "out_errors": 0}.get(field)
        if value is not None:
            t["%s.2" % oid] = (snmp.COUNTER32, value)
    t["%s.196608" % C.HR_PROCESSOR_LOAD] = 15
    for index, kind, scale, precision, value, units, name in (
            (1001, 8, 9, 1, 475, b"C", b"System"),
            (1009, 1, 9, 1, -156, b"dBm", b"Gi1/0/9 Rx Power")):
        t["%s.%d" % (C.SENSOR_TYPE, index)] = kind
        t["%s.%d" % (C.SENSOR_SCALE, index)] = scale
        t["%s.%d" % (C.SENSOR_PRECISION, index)] = precision
        t["%s.%d" % (C.SENSOR_VALUE, index)] = value
        t["%s.%d" % (C.SENSOR_STATUS, index)] = 1
        t["%s.%d" % (C.SENSOR_UNITS, index)] = units
        t["%s.%d" % (C.ENT_PHYSICAL_NAME, index)] = name
    return t


class SwitchArpTest(unittest.TestCase):
    """A switch's or router's ARP table (SNMP) gives the address of a device that this
    computer has not talked to (another VLAN, across the router)."""

    def test_read_arp(self):
        tables = {
            snmp.IP_NET_TO_MEDIA_PHYS: {
                "12.10.21.91.79": bytes.fromhex("d0699e0102ab"),
                "12.10.21.91.255": bytes.fromhex("ffffffffffff"),  # (broadcast: not a host)
                "12.10.21.91.80": bytes.fromhex("000000000000")}}
        self.assertEqual(snmp.read_arp(lambda oid: tables.get(oid, {})),
                         {"10.21.91.79": "d0:69:9e:01:02:ab"})
        newer = {snmp.IP_NET_TO_PHYSICAL_PHYS: {
            "5.1.4.10.0.0.7": bytes.fromhex("001dc1310004"),
            "5.2.16.254.128.0.0.0.0.0.0.0.0.0.0.0.0.0.1": bytes.fromhex("001dc1310004")}}
        self.assertEqual(snmp.read_arp(lambda oid: newer.get(oid, {})),
                         {"10.0.0.7": "00:1d:c1:31:00:04"})

    def test_address_from_switch_arp(self):
        raw = demo.raw_for("laptop")
        mac = "d8:80:39:00:00:42"  # a device known only from a switch's MAC table
        before = next(d for d in topology.build(raw)["devices"] if mac in d["macs"])
        self.assertEqual(before["ips"], [])
        raw["switches"][0]["arp"] = {"10.21.91.42": mac}
        after = next(d for d in topology.build(raw)["devices"] if mac in d["macs"])
        self.assertEqual(after["ips"], ["10.21.91.42"])


class ClockLeadersTest(unittest.TestCase):
    """Two leaders in one PTP domain is an error, unless they pass on the same grandmaster's
    time (a clock that relays another's time names it as its grandmaster)."""

    def leaders_issue(self, second_gm):
        raw = demo.raw()
        first = raw["clock"]["leaders"][0]
        raw["clock"]["leaders"] = [first, dict(
            first, mac="00:1d:c1:99:00:99", ip="192.168.10.99", grandmaster=second_gm,
            grandmaster_identity=None, boundary=False)]
        return [i for i in topology.build(raw)["issues"] if "clock leaders in" in i["text"]]

    def test_same_grandmaster(self):
        first = demo.raw()["clock"]["leaders"][0]
        self.assertEqual(self.leaders_issue(first.get("grandmaster") or first["mac"]), [])

    def test_two_grandmasters(self):
        self.assertEqual(len(self.leaders_issue("00:1d:c1:99:00:99")), 1)

    def test_leaders_on_two_vlans(self):
        """A leader on each of two VLANs (a Dante network and an intercom's AES67 network,
        each its own broadcast domain) is not an error."""
        raw = demo.raw()
        first = raw["clock"]["leaders"][0]
        raw["clock"]["leaders"] = [first, dict(  # (TALKBACK: on VLAN 20)
            first, mac="00:1d:c1:60:00:60", ip="192.168.10.60",
            grandmaster="00:1d:c1:60:00:60", grandmaster_identity=None, boundary=False)]
        issues = [i for i in topology.build(raw)["issues"] if "clock leaders in" in i["text"]]
        self.assertEqual(issues, [])

    def test_leader_by_its_address(self):
        """A leader whose clock identity's MAC is another device's (a sibling port on another
        VLAN) is the device at its address, on that device's VLAN."""
        raw = demo.raw()
        first = raw["clock"]["leaders"][0]
        model = topology.build(raw)
        talkback = next(d for d in model["devices"] if "192.168.10.60" in d["ips"])
        sibling = next(d for d in model["devices"] if d["macs"] and d["ips"] and
                       d["id"] != talkback["id"] and d["kind"] == "dante" and
                       first["mac"] not in d["macs"])
        raw["clock"]["leaders"] = [first, dict(
            first, mac=sibling["macs"][0], ip="192.168.10.60",
            grandmaster="00:1d:c1:60:00:60", grandmaster_identity=None, boundary=False)]
        issues = [i for i in topology.build(raw)["issues"] if "clock leaders in" in i["text"]]
        self.assertEqual(issues, [])

    def test_relay_is_a_follower(self):
        """A device that passes on another clock's time is not marked leader."""
        raw = demo.raw()
        leader = raw["clock"]["leaders"][0]
        device = next(d for d in topology.build(raw)["devices"]
                      if (d.get("clock") or {}).get("role") == "leader")
        leader["grandmaster"], leader["grandmaster_identity"] = "00:19:7c:14:77:17", None
        after = next(d for d in topology.build(raw)["devices"] if d["id"] == device["id"])
        self.assertEqual((after["clock"]["role"], after["clock"]["relays"]),
                         ("follower", "00:19:7c:14:77:17"))


class ForeignMdnsTest(unittest.TestCase):
    """A device known only from an mDNS answer at an address on none of the scanned cards'
    networks (a Mac's shared printer on another Wi-Fi network) is left off; one at a link-local
    address, or on a scanned network, stays."""

    def test_foreign_answer(self):
        raw = demo.raw()
        self.assertTrue(raw["interfaces"] and raw["interfaces"][0].get("netmask"))
        for host, ip in (("Office-Mac.local", "10.99.0.5"),
                         ("Riedel-NSA-002A-AA-BB-CC.local", "169.254.20.74")):
            raw["mdns_hosts"][host] = {"host": host, "ips": [ip], "services": ["_ipp"],
                                       "names": ["Printer @ Office Mac"]
                                       if "Office" in host else [], "txt": {}}
        hosts = {d.get("host") for d in topology.build(raw)["devices"]}
        self.assertNotIn("Office-Mac.local", hosts)
        self.assertIn("Riedel-NSA-002A-AA-BB-CC.local", hosts)


class MacSuffixTest(unittest.TestCase):
    """A device named with the end of its MAC ("Riedel-NSA-002A-14-4A-13", found over mDNS at
    a link-local address, no MAC) and the unnamed device with that MAC on a switch port: one
    device, by its name, on the port."""

    def test_one_device(self):
        raw = demo.raw_for("laptop")
        mac = "d8:80:39:00:00:42"  # known only from a switch's MAC table
        host = "Riedel-NSA-002A-00-00-42.local"
        raw["mdns_hosts"][host] = {"host": host, "ips": ["169.254.20.74"],
                                   "services": ["_http"], "names": [], "txt": {}}
        model = topology.build(raw)
        same = [d for d in model["devices"] if mac in d["macs"] or
                d.get("host") == host]
        self.assertEqual(len(same), 1)
        self.assertEqual(same[0]["ips"], ["169.254.20.74"])
        self.assertTrue(same[0]["attachments"])  # (on the MAC's switch port)
        self.assertIn("Riedel-NSA-002A-00-00-42", same[0]["name"])


class RoutedDanteTest(unittest.TestCase):
    """A Dante device across a router: its address from a switch's ARP table, read over Dante
    control, and on the map by name, on its switch port, once."""

    def test_routed_device(self):
        raw = demo.raw_for("laptop")
        mac = "d8:80:39:00:00:42"  # known only from a switch's MAC table
        raw["switches"][0]["arp"] = {"10.21.91.42": mac, "10.21.91.43": "d8:80:39:00:00:43"}
        asked = []

        def ask(ip):
            asked.append(ip)
            return {"arc_name": "STAGE-RIO", "tx_count": 8, "rx_count": 8, "errors": []} \
                if ip == "10.21.91.42" else None
        topology._routed_dante(raw, lambda ip: False, None, ask=ask)
        self.assertLessEqual({"10.21.91.42", "10.21.91.43"}, set(asked))
        dante = {ip for d in demo.raw_for("laptop")["devices"].values() for ip in d["ips"]}
        self.assertFalse(dante & set(asked))  # (found by Dante discovery: not asked)
        model = topology.build(raw)
        rio = [d for d in model["devices"] if mac in d["macs"]]
        self.assertEqual([d["name"] for d in rio], ["STAGE-RIO"])  # (once, by its name)
        self.assertEqual(rio[0]["ips"], ["10.21.91.42"])
        self.assertTrue(rio[0]["attachments"])  # (on its switch port)
        # Addresses already known are not asked again.
        asked.clear()
        topology._routed_dante(raw, lambda ip: False, None, ask=ask)
        self.assertIn("10.21.91.43", asked)
        self.assertNotIn("10.21.91.42", asked)

    def test_lost_mdns_answer(self):
        """A Dante device on this computer's own network whose mDNS answer was lost (known
        only from the ARP cache): asked directly, then on the map by its Dante name, on its
        switch port, once (not as "Powersoft (169.254...)")."""
        raw = demo.raw_for("laptop")
        ip, mac = "169.254.40.12", "00:00:5e:00:53:12"
        raw["arp"][ip] = mac
        raw["switches"][0]["fdb"][mac] = 3

        def ask(address):
            return {"arc_name": "AMP-SL-1", "tx_count": 0, "rx_count": 4, "errors": []} \
                if address == ip else None
        topology._routed_dante(raw, lambda address: False, None, ask=ask)
        self.assertFalse(raw["devices"]["routed-" + ip]["routed"])
        model = topology.build(raw)
        amp = [d for d in model["devices"] if mac in d["macs"]]
        self.assertEqual([d["name"] for d in amp], ["AMP-SL-1"])
        self.assertTrue(amp[0]["attachments"])


class SnmpTest(unittest.TestCase):
    """Reading switches over SNMP, from the BER encoding up."""
    def test_find_switches(self):
        """Switches found by asking: one with bridge ports is; one without is not, unless it is
        the router; a host that does not answer (or not to these communities) is not."""
        switch = FakeAgent(dict(switch_table(), **{snmp.BRIDGE_NUM_PORTS: 3}))
        router = FakeAgent({snmp.SYS_NAME: b"Router"})
        try:
            self.assertEqual(snmp.probe("127.0.0.1", ("private", "public"), 0.3, switch.port),
                             ("public", "SW-FOH", 3))
            self.assertIsNone(snmp.probe("127.0.0.1", ("private",), 0.3, switch.port))
            self.assertEqual(snmp.probe("127.0.0.1", ("public",), 0.3, router.port)[2], 0)
            self.assertEqual(snmp.find_switches(["127.0.0.1"], ("public",), timeout=0.3,
                                                port=switch.port), [("127.0.0.1", "public")])
            self.assertEqual(snmp.find_switches(["127.0.0.1"], ("public",), timeout=0.3,
                                                port=router.port), [])
            self.assertEqual(snmp.find_switches([], ("public",), gateways=["127.0.0.1"],
                                                timeout=0.3, port=router.port),
                             [("127.0.0.1", "public")])
        finally:
            switch.close()
            router.close()

    def test_oid_round_trip(self):
        """OIDs encode and decode back the same, big sub-identifiers too."""
        for oid in ("1.3.6.1.2.1.1.5.0", "1.0.8802.1.1.2.1.4.1.1.9", "1.3.6.1.4.1.99999.300"):
            _, raw, _ = snmp.decode_tlv(snmp.encode_oid(oid))
            self.assertEqual(snmp.decode_oid(raw), oid)

    def test_integers(self):
        """Integers encode and decode back the same, negative and multi-byte ones too."""
        for n in (0, 1, 127, 128, 255, 65535, 2 ** 31 - 1, -1):
            _, raw, _ = snmp.decode_tlv(snmp.encode_int(n))
            self.assertEqual(snmp.decode_value(snmp.INTEGER, raw), n)

    def test_long_length(self):
        """A value over 127 bytes long uses BER's long length form."""
        value = b"x" * 300
        tag, raw, end = snmp.decode_tlv(snmp.tlv(snmp.OCTET_STRING, value))
        self.assertEqual((tag, raw, end), (snmp.OCTET_STRING, value, 304))

    def test_read_switch(self):
        """A switch is read with its name, MAC, ports, learned MACs and LLDP neighbors."""
        agent = FakeAgent(switch_table())
        try:
            switch = snmp.read_switch(snmp.SnmpClient("127.0.0.1", port=agent.port, timeout=0.5))
        finally:
            agent.close()
        self.assertEqual(switch["name"], "SW-FOH")
        self.assertEqual(switch["mac"], "00:11:22:00:00:02")
        self.assertEqual(switch["ports"][2], {"name": "ge-0/0/2", "speed": 100, "up": True,
                                              "in_errors": 7})
        self.assertEqual(switch["fdb"]["00:1d:c1:31:00:01"], 2)
        self.assertEqual(switch["fdb_vlan"]["00:1d:c1:31:00:01"], 10)  # (learned on VLAN 10)
        self.assertEqual(switch["lldp"], [{"local_if": 9, "chassis": "00:11:22:00:00:03",
                                           "port": "ge-0/0/1", "sys_name": "SW-STAGE",
                                           "addresses": ["192.168.10.3"]}])

    def test_port_list(self):
        """A VLAN's port list bitmap gives port numbers (mapped to ifIndexes when asked)."""
        from dante_mapper.switchconfig import port_list
        self.assertEqual(port_list(bytes([0b10000001, 0b01000000]), {}), [1, 8, 10])
        self.assertEqual(port_list(bytes([0b11000000]), {1: 101, 2: 102}), [101, 102])
        self.assertEqual(port_list(None, {}), [])

    def test_read_m4250_box_services(self):
        """A Netgear switch without HOST-RESOURCES or ENTITY-SENSOR: its CPU, temperatures,
        fans and power supplies from Netgear's own MIBs, and a failed one as a problem."""
        from dante_mapper import switchconfig as C
        t = {k: v for k, v in m4250_table().items()
             if not k.startswith((C.HR_PROCESSOR_LOAD, C.SENSOR_TYPE.rsplit(".", 1)[0]))}
        t[C.NG_CPU] = b"    5 Secs (  6.3209%)   60 Secs (  9.6466%)  300 Secs (  5.5590%)"
        for (unit, index), state, value in (((1, 0), 1, 44), ((1, 1), 2, 61), ((1, 2), 5, 0)):
            t["%s.%d.%d" % (C.NG_TEMP_STATE, unit, index)] = state
            t["%s.%d.%d" % (C.NG_TEMP_VALUE, unit, index)] = value
        for index, state, speed in ((0, 2, b"4100"), (1, 3, b"0"), (2, 1, b"")):
            t["%s.1.%d" % (C.NG_FAN_STATE, index)] = state
            t["%s.1.%d" % (C.NG_FAN_SPEED, index)] = speed
        t["%s.1.0" % C.NG_PSU_STATE] = 2
        t["%s.1.1" % C.NG_PSU_STATE] = 5
        agent = FakeAgent(t)
        try:
            switch = snmp.read_switch(snmp.SnmpClient("127.0.0.1", port=agent.port, timeout=0.5))
        finally:
            agent.close()
        self.assertEqual(switch["health"]["cpu"], 10)
        self.assertEqual([(x["name"], x["value"], x["state"])
                          for x in switch["health"]["sensors"]],
                         [("Temperature 1", 44.0, "OK"), ("Temperature 2", 61.0, "Warning"),
                          ("Fan 1", 4100, "OK"), ("Fan 2", 0, "Failed"),
                          ("Power Supply 1", None, "OK"), ("Power Supply 2", None, "No power")])
        model = topology.build({"devices": {}, "switches": [switch]})
        texts = {i["text"]: i["severity"] for i in model["issues"]}
        self.assertEqual(texts.get("SW-FOH Temperature 2: warning (61 °C)"), "warning")
        self.assertEqual(texts.get("SW-FOH Fan 2: failed"), "error")
        self.assertEqual(texts.get("SW-FOH Power Supply 2: no power"), "warning")
        self.assertFalse(any("Temperature 1" in t or "Fan 1" in t for t in texts))

    def test_netgear_cpu_text(self):
        from dante_mapper.switchconfig import netgear_cpu
        self.assertEqual(netgear_cpu(b"5 Secs ( 6.32%) 60 Secs ( 5.64%) 300 Secs ( 5.5%)"), 6)
        self.assertEqual(netgear_cpu("Total ( 12.0%)"), 12)
        self.assertIsNone(netgear_cpu(None))

    def test_read_m4250_config(self):
        """A Netgear M4250's configuration reads in full (info, health, VLANs, IGMP, PoE) and is
        checked."""
        agent = FakeAgent(m4250_table())
        try:
            switch = snmp.read_switch(snmp.SnmpClient("127.0.0.1", port=agent.port, timeout=0.5))
        finally:
            agent.close()
        self.assertEqual(switch["info"], {
            "uptime": "2d 3h 4m", "uptime_s": 2 * 86400 + 3 * 3600 + 4 * 60,
            "location": "FOH rack", "contact": "", "vendor": "Netgear",
            "model": "M4250-10G2F-PoE+", "firmware": "13.0.5.16"})
        # Statistics and Health.
        self.assertEqual(switch["ports"][2]["stats"], {"in_ucast": 1000, "in_mcast": 52000,
                                                       "in_bcast": 30, "out_errors": 0})
        self.assertEqual(switch["health"]["cpu"], 15)
        self.assertEqual([(x["kind"], x["name"], x["value"], x["unit"])
                          for x in switch["health"]["sensors"]],
                         [("temperature", "System", 47.5, "°C"),
                          ("optic_rx", "Gi1/0/9 Rx Power", -15.6, "dBm")])
        ports = switch["ports"]
        self.assertEqual((ports[1]["pvid"], ports[1]["untagged"], ports[1]["tagged"]),
                         (10, [10], []))
        self.assertEqual((ports[9]["pvid"], ports[9]["untagged"], ports[9]["tagged"]),
                         (1, [1], [10, 20]))
        self.assertEqual(ports[9]["lag"], 650)
        self.assertNotIn("lag", ports[1])
        self.assertEqual(ports[9]["alias"], "Uplink")
        self.assertEqual((ports[2]["duplex"], ports[2]["out_discards"]), ("half", 55))
        self.assertEqual(ports[1]["flow_control"], "off")
        self.assertEqual([(ports[i].get("eee"), ports[i].get("qos_trust")) for i in (1, 2, 9)],
                         [(False, "DSCP"), (True, "802.1p"), (None, "DSCP")])
        self.assertEqual([ports[i].get("shut_down") for i in (1, 2)],
                         [None, "multicast storm control"])
        self.assertEqual((ports[9]["loop"], ports[9]["loop_count"], ports[1]["loop"]),
                         (True, 3, False))
        self.assertEqual(ports[1]["poe"], {"enabled": True, "status": "delivering power"})
        self.assertEqual(switch["poe"], {"power_w": 125, "used_w": 12})
        vlans = switch["vlans"]
        self.assertEqual(sorted(vlans), ["1", "10", "20"])
        self.assertEqual((vlans["10"]["name"], vlans["10"]["untagged"], vlans["10"]["tagged"]),
                         ("DANTE", [1, 2], [9]))
        self.assertEqual(vlans["10"]["igmp"]["querier_state"], "querier")
        self.assertEqual(vlans["20"]["igmp"]["querier_state"], "off")
        self.assertIsNone(vlans["20"]["igmp"]["last_querier"])
        self.assertEqual(switch["igmp"]["querier_address"], "192.168.10.2")

        model = topology.build({"devices": {}, "switches": [switch]})
        texts = [i["text"] for i in model["issues"]]
        self.assertTrue(any("VLAN 20 (CONTROL): IGMP snooping on" in t for t in texts))
        self.assertTrue(any("Port 2: half duplex" in t for t in texts))
        self.assertIn("SW-FOH Port 2: shut down by the switch (multicast storm control). Fix "
                      "the cause, then enable the port again", texts)
        self.assertTrue(any("Port 9: loop detected (3 times)" in t for t in texts))
        sw = model["switches"][0]
        self.assertEqual((sw["ports"]["9"]["mode"], sw["ports"]["1"]["mode"]),
                         ("trunk", "access"))

    def test_eee_and_qos_trust_warnings(self):
        """EEE on an audio port or a switch link, and a Dante port not trusting DSCP, warn."""
        ports = {"1": {"name": "Port 1", "eee": True, "qos_trust": "DSCP"},
                 "2": {"name": "Port 2", "eee": False, "qos_trust": "802.1p"},
                 "3": {"name": "Port 3", "eee": True, "link_to": "SW-2"},
                 "4": {"name": "Port 4", "eee": True, "qos_trust": "untrusted"}}
        sw = {"id": "sw-1", "name": "SW-1", "ports": ports, "vlans": {}}
        devices = [{"id": "d%d" % i, "name": "AMP-%d" % i, "kind": "dante", "dante": True,
                    "attachments": [{"switch": "sw-1", "if": i}]} for i in (1, 2)]
        devices.append({"id": "pc", "name": "PC", "kind": "other",
                        "attachments": [{"switch": "sw-1", "if": 4}]})
        issues = []
        topology._check_switch_config([sw], {}, {"sw-1": {}}, devices, issues)
        texts = [i["text"] for i in issues]
        self.assertIn("SW-1: Energy Efficient Ethernet (EEE) is on for Port 3, Port 1. Turn it "
                      "off on audio ports and switch links: it disturbs PTP clock sync", texts)
        self.assertIn("SW-1: Port 2 is set to trust 802.1p, not DSCP: Dante's clock and audio "
                      "priority is not used. Set QoS trust to DSCP on Dante ports", texts)
        self.assertFalse(any("Port 4" in t for t in texts))
        # An inbound service policy that classifies DSCP itself: no warning for 802.1p trust.
        ports["2"]["policy_in"] = "AUDIO_POLICY"
        issues = []
        topology._check_switch_config([sw], {}, {"sw-1": {}}, devices, issues)
        self.assertFalse(any("Port 2" in i["text"] for i in issues))

    def test_computer_on_two_vlans_is_not_a_split(self):
        """A computer with Dante on one card (VLAN 101) and another card on the management
        VLAN (99) is counted once, with the other Dante devices: no "Dante devices are on 2
        VLANs". Two Dante devices each on its own VLAN still warn."""
        ports = {str(i): {"name": "Port %d" % i, "mode": "access", "pvid": vid,
                          "untagged": [vid], "tagged": []}
                 for i, vid in ((2, 101), (11, 101), (25, 99), (5, 20))}
        sw = {"id": "sw-1", "name": "SW-1", "ports": ports, "vlans": {}}

        def dante(name, *ports_):
            return {"id": name, "name": name, "kind": "dante", "dante": True,
                    "attachments": [{"switch": "sw-1", "if": p} for p in ports_]}
        issues = []
        topology._check_switch_config([sw], {}, {"sw-1": {}},
                                      [dante("AMP-1", 2), dante("MAC-1", 11, 25)], issues)
        self.assertFalse([i for i in issues if "VLANs" in i["text"]])
        issues = []
        topology._check_switch_config([sw], {}, {"sw-1": {}},
                                      [dante("AMP-1", 2), dante("MAC-1", 11, 25),
                                       dante("TALK-1", 5)], issues)
        split = [i["text"] for i in issues if i["text"].startswith("Dante devices are on")]
        self.assertEqual(len(split), 1)
        self.assertIn("VLAN 101: AMP-1, MAC-1", split[0])
        self.assertIn("VLAN 20: TALK-1", split[0])

    def test_wrong_community_times_out(self):
        """A switch asked with the wrong community never answers: an error after the timeout."""
        agent = FakeAgent(switch_table())
        try:
            with self.assertRaises(snmp.SnmpError):
                snmp.SnmpClient("127.0.0.1", "secret", port=agent.port, timeout=0.1,
                                retries=0).get(snmp.SYS_NAME)
        finally:
            agent.close()


# --- Unica -----------------------------------------------------------------------------

class UnicaTest(unittest.TestCase):
    """Finding Powersoft amplifiers (Unica)."""
    def test_discovery_reply(self):
        """A discovery reply gives model, firmware and serial; anything else gives None."""
        self.assertEqual(unica.parse_discovery_reply(b"@?DX8\x1c1.6.2\x1cX8A001\x1cmore!"),
                         ("X8", "1.6.2", "X8A001"))
        self.assertIsNone(unica.parse_discovery_reply(b"hello"))

    def test_discovery_spread_out(self):
        """Discovery asks three times, spread over its time (replies that all arrive at once
        can be dropped); an amplifier that answers only the last request is still found."""
        import socket
        import threading
        import time as clock
        amp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        amp.bind(("127.0.0.1", unica.DISCOVERY_PORT))
        amp.settimeout(2.0)
        heard = []

        def answer():
            try:
                while len(heard) < 3:
                    data, sender = amp.recvfrom(2048)
                    heard.append(clock.monotonic())
                    if len(heard) == 3:  # (the first two replies lost)
                        amp.sendto(b"@?DX4L\x1c1.6.2\x1cX4L00099!", sender)
            except OSError:
                pass
        thread = threading.Thread(target=answer)
        thread.start()
        try:
            found = unica.discover(0.9, targets=["127.0.0.1"])
        finally:
            thread.join()
            amp.close()
        self.assertEqual(len(heard), 3)
        self.assertGreater(heard[2] - heard[0], 0.45)  # (not three at once)
        self.assertEqual(found["127.0.0.1"]["serial"], "X4L00099")

    def test_api_request(self):
        """The HTTPS API: a standby read against an amplifier with a self-signed
        certificate, logged in; a refusal (409, Dante Domain Manager) is raised."""
        import datetime
        import http.server
        import ssl
        import tempfile
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.x509.oid import NameOID
        key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "unica")])
        now = datetime.datetime.now(datetime.timezone.utc)
        cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
                .public_key(key.public_key()).serial_number(1)
                .not_valid_before(now).not_valid_after(now + datetime.timedelta(days=1))
                .sign(key, hashes.SHA256()))
        folder = tempfile.mkdtemp()
        cert_path, key_path = os.path.join(folder, "c.pem"), os.path.join(folder, "k.pem")
        with open(cert_path, "wb") as f:
            f.write(cert.public_bytes(serialization.Encoding.PEM))
        with open(key_path, "wb") as f:
            f.write(key.private_bytes(serialization.Encoding.PEM,
                                      serialization.PrivateFormat.PKCS8,
                                      serialization.NoEncryption()))
        seen = []

        class Amp(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                seen.append((self.path, self.headers["Authorization"], body))
                if body["clientId"] == "locked":
                    self.send_response(409)
                    self.end_headers()
                    return
                reply = json.dumps({"payload": {"action": {"values": [
                    {"data": {"boolValue": True}}]}}}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(reply)))
                self.end_headers()
                self.wfile.write(reply)

            def log_message(self, *args):
                pass
        server = http.server.HTTPServer(("127.0.0.1", 0), Amp)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert_path, key_path)
        server.socket = context.wrap_socket(server.socket, server_side=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        old_port = unica.PORT
        unica.PORT = server.server_address[1]
        try:
            self.assertTrue(unica.read_standby("127.0.0.1", "powersoft", "secret"))
            unica.set_standby("127.0.0.1", False, "powersoft", "secret")
            self.assertEqual(seen[-1][2]["payload"]["action"], {"type": "WRITE", "values": [
                {"id": unica.STANDBY_ID, "data": {"type": "BOOL", "boolValue": False}}]})
            path, login, body = seen[0]
            self.assertEqual(path, "/am")
            self.assertEqual(login, "Basic cG93ZXJzb2Z0OnNlY3JldA==")
            self.assertEqual(body["payload"]["action"]["type"], "READ")
            original = json.dumps
            try:
                json.dumps = lambda value: original(dict(value, clientId="locked"))
                with self.assertRaises(PermissionError) as caught:
                    unica.read_standby("127.0.0.1")
            finally:
                json.dumps = original
            self.assertIn("ArmoniaPlus", str(caught.exception))
        finally:
            unica.PORT = old_port
            server.shutdown()
            server.server_close()

    def test_one_amplifier_per_serial(self):
        """An amplifier answering from two addresses (and on two cards) is one device, matched
        to its Dante device by either address; Flash and power use the address it answered."""
        raw = demo.raw()
        raw["unica"] = {
            "10.0.9.5": {"model": "X8", "firmware": "1.6", "serial": "S1",
                         "addresses": ["10.0.9.5", "192.168.10.31"]},
            "10.0.8.5": {"model": "X8", "firmware": "1.6", "serial": "S1"}}
        model = topology.build(raw)
        amps = [d for d in model["devices"] if (d.get("unica") or {}).get("serial") == "S1"]
        self.assertEqual(len(amps), 1)
        self.assertEqual(amps[0]["name"], "AMP-MAIN-L")
        self.assertEqual(amps[0]["unica"]["ip"], "10.0.9.5")
        self.assertIn("10.0.8.5", amps[0]["unica"]["addresses"])

    def test_request_matches_the_button(self):
        """The discovery request is what the Armonia power button sends."""
        request = unica.discovery_request("armonia-button")
        self.assertTrue(request.startswith(b"@?\x1c\x1c-----BEGIN PUBLIC KEY-----\n"))
        self.assertTrue(request.endswith(b"\x1carmonia-button!"))


# --- Building the map ------------------------------------------------------------------

class TopologyTest(unittest.TestCase):
    """Building the map from the demo network's raw scan."""
    def setUp(self):
        """Build the demo map, its devices by name."""
        self.model = topology.build(demo.raw())
        self.devices = {d["name"]: d for d in self.model["devices"]}

    def test_switch_config_checks(self):
        """VLAN and IGMP problems on the switches are found, and ports know what they link to."""
        texts = [i["text"] for i in self.model["issues"]]
        self.assertIn("VLAN 99 (OFFICE) is tagged on SW-FOH Port 9 but not on SW-STAGE "
                      "Port 9: it does not cross that link", texts)
        self.assertTrue(any(t.startswith("VLAN 20 (CONTROL): IGMP snooping on") for t in texts))
        self.assertFalse(any(t.startswith("VLAN 10 (DANTE) has IGMP") for t in texts))
        self.assertTrue(any(t.startswith("Dante devices are on 2 VLANs") and "TALKBACK" in t
                            for t in texts))
        talkback = self.devices["TALKBACK"]["attachments"][0]
        self.assertEqual((talkback["vlan"], talkback["mode"]), (20, "access"))
        foh = next(s for s in self.model["switches"] if s["name"] == "SW-FOH")
        self.assertEqual(foh["ports"]["9"]["link_to"], "SW-STAGE")
        self.assertEqual(foh["ports"]["9"]["mode"], "trunk")

    def test_native_vlan_mismatch(self):
        """Two ends of a link with different untagged VLANs is a native VLAN mismatch."""
        raw = demo.raw()
        raw["switches"][1]["ports"][9]["pvid"] = 10
        texts = [i["text"] for i in topology.build(raw)["issues"]]
        self.assertTrue(any(t.startswith("Native VLAN mismatch") for t in texts))

    def test_mac_from_dante_id(self):
        """A Dante device id gives its MAC (with or without fffe in the middle); a zero id gives
        None."""
        self.assertEqual(topology.mac_from_dante_id("001dc1fffe500ab0"), "00:1d:c1:50:0a:b0")
        self.assertEqual(topology.mac_from_dante_id("001DC1500AB00000"), "00:1d:c1:50:0a:b0")
        self.assertIsNone(topology.mac_from_dante_id("0000000000000000"))
        self.assertIsNone(topology.mac_from_dante_id(None))

    def test_devices_on_edge_ports_not_uplinks(self):
        """Devices are placed on the ports they are plugged into, not the uplinks that also see
        them."""
        amp = self.devices["AMP-MAIN-L"]["attachments"]
        self.assertEqual([(a["switch"], a["if"]) for a in amp],
                         [("sw-192-168-10-3", 3), ("sw-172-31-10-3", 3)])
        console = self.devices["FOH-CONSOLE"]["attachments"]
        self.assertEqual([(a["switch"], a["if"]) for a in console],
                         [("sw-192-168-10-2", 1), ("sw-172-31-10-2", 1)])

    def test_one_switch_link_from_lldp(self):
        """Each switch link is found once from LLDP."""
        # FOH to STAGE on each network, and STAGE to MON on the primary.
        self.assertEqual(len(self.model["links"]), 3)
        for link in self.model["links"]:
            self.assertEqual(link["source"], "lldp")
        self.assertEqual(sorted((link["a"]["if"], link["b"]["if"]) for link in
                                self.model["links"]), [(9, 9), (9, 9), (10, 10)])

    def test_clock_and_unica(self):
        """The clock leader and followers, and the Unica amps' standby and DMD control."""
        self.assertEqual(self.devices["FOH-CONSOLE"]["clock"]["role"], "leader")
        self.assertEqual(self.devices["AMP-SUB"]["clock"]["role"], "follower")
        self.assertTrue(self.devices["AMP-SUB"]["unica"]["standby"])
        self.assertTrue(self.devices["AMP-FILL"]["unica"]["dmd"])
        self.assertEqual(self.devices["AMP-FILL"]["kind"], "amplifier")

    def test_flows(self):
        """Subscriptions become flows between devices, with their transport and worst status."""
        flows = {(f["tx_name"], f["rx_name"]): f for f in self.model["flows"]}
        self.assertEqual(len(flows[("STAGEBOX-1", "FOH-CONSOLE")]["channels"]), 16)
        self.assertEqual(flows[("STAGEBOX-1", "RECORD-PC")]["transport"], "multicast")
        self.assertEqual(flows[("FOH-CONSOLE", "AMP-FILL")]["severity"], "error")

    def test_issues(self):
        """The demo's planted problems are found, errors first."""
        text = " | ".join(i["text"] for i in self.model["issues"])
        self.assertIn("RECORD-PC is on a 100 Mb/s port", text)
        self.assertIn("Port 6: input errors (cable fault?)", text)
        self.assertIn("44100 Hz", text)
        self.assertEqual(self.model["issues"][0]["severity"], "error")

    def test_two_leaders_is_an_error(self):
        """Two clock leaders on one domain is an error."""
        raw = demo.raw()
        raw["clock"]["leaders"].append(dict(raw["clock"]["leaders"][0], mac="00:1d:c1:20:00:20",
                                            ip="192.168.10.20", grandmaster="00:1d:c1:20:00:20",
                                            grandmaster_identity=None))
        model = topology.build(raw)
        self.assertTrue(any("2 clock leaders" in i["text"] for i in model["issues"]))

    def test_unknown_leader_on_the_map(self):
        """A clock leader known from nothing else (heard on a card, in no MAC table) is put on
        the map, so the clock check names a device that can be found."""
        raw = demo.raw()
        raw["clock"]["leaders"].append({"version": 2, "domain": 0, "mac": "00:19:7c:14:77:17",
                                        "ip": "169.254.77.17"})
        model = topology.build(raw)
        found = [d for d in model["devices"] if "00:19:7c:14:77:17" in d["macs"]]
        self.assertEqual(len(found), 1)
        self.assertEqual((found[0]["ips"], found[0]["found_by"], found[0]["clock"]["role"]),
                         (["169.254.77.17"], "PTP clock", "leader"))

    def test_without_switches_everything_is_unplaced(self):
        """With no switches, no device is placed and there are no links."""
        raw = demo.raw()
        raw["switches"] = []
        model = topology.build(raw)
        self.assertTrue(all(not d["attachments"] for d in model["devices"]))
        self.assertEqual(model["links"], [])

    def test_link_from_mac_tables_without_lldp(self):
        """Without LLDP, the switch links are found from the switches' MAC tables."""
        raw = demo.raw()
        for s in raw["switches"]:
            s["lldp"] = []
        model = topology.build(raw)
        self.assertEqual([link["source"] for link in model["links"]], ["fdb"] * 3)
        # A chain (FOH -> STAGE -> MON): FOH learns both on one port, and is cabled to STAGE.
        names = {sw["id"]: sw["name"] for sw in model["switches"]}
        self.assertEqual(sorted(tuple(sorted((names[x["a"]["switch"]], names[x["b"]["switch"]])))
                                for x in model["links"]),
                         [("SW-FOH", "SW-STAGE"), ("SW-FOH-B", "SW-STAGE-B"),
                          ("SW-MON", "SW-STAGE")])
        console = {d["name"]: d for d in model["devices"]}["FOH-CONSOLE"]
        self.assertEqual([a["if"] for a in console["attachments"]], [1, 1])

    def test_switch_not_joined_through_an_uplink(self):
        """A MAC table missing an entry leaves no one switch nearest on a port: the guess
        (SW-MON on SW-FOH, learned through SW-STAGE) is dropped where the port is already
        cabled to another switch, and SW-MON stays under SW-STAGE."""
        raw = demo.raw()
        for s in raw["switches"]:
            s["lldp"] = []
        foh = next(s for s in raw["switches"] if s["name"] == "SW-FOH")
        mon = next(s for s in raw["switches"] if s["name"] == "SW-MON")
        del foh["fdb"][mon["mac"]]  # (aged out of SW-FOH's table)
        model = topology.build(raw)
        names = {sw["id"]: sw["name"] for sw in model["switches"]}
        self.assertEqual(sorted(tuple(sorted((names[x["a"]["switch"]], names[x["b"]["switch"]])))
                                for x in model["links"]),
                         [("SW-FOH", "SW-STAGE"), ("SW-FOH-B", "SW-STAGE-B"),
                          ("SW-MON", "SW-STAGE")])

    def test_stale_mac_table_entry(self):
        """SW-MON's table still has SW-FOH on a port it is no longer cabled to: that link would
        share SW-FOH's port with SW-STAGE. SW-STAGE, which sees SW-FOH's devices on its port
        back, is kept; SW-MON stays under SW-STAGE."""
        raw = demo.raw()
        for s in raw["switches"]:
            s["lldp"] = []
        foh = next(s for s in raw["switches"] if s["name"] == "SW-FOH")
        mon = next(s for s in raw["switches"] if s["name"] == "SW-MON")
        mon["fdb"][foh["mac"]] = 20  # (stale)
        model = topology.build(raw)
        names = {sw["id"]: sw["name"] for sw in model["switches"]}
        self.assertEqual(sorted(tuple(sorted((names[x["a"]["switch"]], names[x["b"]["switch"]])))
                                for x in model["links"]),
                         [("SW-FOH", "SW-STAGE"), ("SW-FOH-B", "SW-STAGE-B"),
                          ("SW-MON", "SW-STAGE")])

    def test_unknown_end_found_from_the_mac_tables(self):
        """SW-FOH has not learned SW-STAGE's MAC, and its table has SW-MON on its uplink (a
        stale entry): its end of the link to SW-STAGE is the port on which it sees what
        SW-STAGE has behind it, and the devices there are not put on SW-FOH."""
        raw = demo.raw()
        for s in raw["switches"]:
            s["lldp"] = []
        sw = {s["name"]: s for s in raw["switches"]}
        del sw["SW-FOH"]["fdb"][sw["SW-STAGE"]["mac"]]
        model = topology.build(raw)
        names = {x["id"]: x["name"] for x in model["switches"]}
        pair = {"SW-FOH", "SW-STAGE"}
        link = next(x for x in model["links"]
                    if {names[x["a"]["switch"]], names[x["b"]["switch"]]} == pair)
        foh_end = link["a"] if names[link["a"]["switch"]] == "SW-FOH" else link["b"]
        self.assertEqual(foh_end["if"], 9)
        on_foh_9 = [d["name"] for d in model["devices"] for a in d["attachments"]
                    if names.get(a["switch"]) == "SW-FOH" and a["if"] == 9]
        self.assertEqual(on_foh_9, [])

    def test_same_dante_device_at_two_addresses(self):
        """A Dante device found twice, by its name at one address and by an address alone at
        another (the same MAC), is one device with both addresses."""
        raw = demo.raw()
        box = next(d for d in raw["devices"].values() if d["name"] == "STAGEBOX-1")
        mac = next(d for d in topology.build(demo.raw())["devices"]
                   if d["name"] == "STAGEBOX-1")["macs"][0]
        raw["arp"]["192.0.2.15"] = mac
        raw["devices"]["192.0.2.15"] = {
            "host": "192.0.2.15", "name": None, "ips": ["192.0.2.15"], "services": {},
            "tx_channels": [], "arc": {"arc_name": "STAGEBOX-1", "tx_count": 16,
                                       "rx_count": 0}}
        model = topology.build(raw)
        boxes = [d for d in model["devices"] if d["name"] == "STAGEBOX-1"]
        self.assertEqual(len(boxes), 1)
        self.assertIn("192.0.2.15", boxes[0]["ips"])
        self.assertEqual(boxes[0]["host"], box["host"])

    def test_unit_ports_joined(self):
        """A device known only by its MAC on a Dante device's switch port, from its maker, is
        joined to it as another port (a Yamaha console's control port by the same MAC prefix,
        a Lynx's by the maker the Dante device reports); another maker's MAC is not."""
        def at(port):
            return [{"switch": "sw1", "if": port, "port": str(port)}]
        console = {"id": "c", "name": "CONSOLE", "kind": "dante", "dante": {"x": 1},
                   "macs": ["00:a0:de:00:00:01"], "manufacturer": "Yamaha",
                   "attachments": at(1)}
        lynx = {"id": "l", "name": "LYNX", "kind": "dante", "dante": {"x": 1},
                "macs": ["00:1d:c1:00:00:02"], "manufacturer": "Lynx Studio Technology",
                "attachments": at(2)}
        model = {"devices": [
            console, lynx,
            {"id": "m1", "name": "Yamaha device", "kind": "other", "manufacturer": "Yamaha",
             "macs": ["00:a0:de:00:00:99"], "attachments": at(1)},
            {"id": "m2", "name": "Lynx Studio Technology (192.0.2.5)", "kind": "other",
             "manufacturer": "Lynx Studio Technology", "ips": ["192.0.2.5"],
             "macs": ["00:19:e5:00:00:01"], "attachments": at(2)},
            {"id": "m3", "name": "Apple device", "kind": "other", "manufacturer": "Apple",
             "macs": ["00:1b:63:00:00:01"], "attachments": at(1)}]}
        self.assertIs(topology.join_devices(model), model)  # (off unless asked)
        joined = {d["id"]: d for d in topology.join_devices(model, units=True)["devices"]}
        self.assertEqual(sorted(joined), ["c", "l", "m3"])
        self.assertEqual(joined["c"]["macs"], ["00:a0:de:00:00:01", "00:a0:de:00:00:99"])
        self.assertEqual([p["what"] for p in joined["c"]["ports"]], ["Dante", "Control"])
        self.assertEqual(joined["l"]["ips"], ["192.0.2.5"])
        self.assertEqual(joined["c"]["name"], "CONSOLE")


class RolesTest(unittest.TestCase):
    """What other devices are (router, switch, printer...) and the network gear they need."""
    def test_classify(self):
        """Devices are classed by name, maker and services; the default gateway is the router."""
        from dante_mapper import roles
        cases = [
            ({"name": "docsis-gateway", "ips": ["10.0.0.1"]}, "Router"),
            ({"name": "anything", "ips": ["10.0.0.1"]}, "Router"),  # the default gateway
            ({"name": "gs308ep", "ips": ["10.0.0.179"]}, "Switch"),
            ({"name": "U6-Lite", "ips": ["10.0.0.6"]}, "Wi-Fi access point"),
            ({"name": "x", "ips": ["10.0.0.8"], "manufacturer": "Ruckus Wireless"},
             "Wi-Fi access point"),
            ({"name": "Pegher Printer", "services": ["_ipp._tcp"]}, "Printer"),
            # Apple's phones and tablets advertise _companion-link as Macs do: the name decides.
            ({"name": "Allan - iPad Pro", "services": ["_companion-link._tcp"],
              "manufacturer": "Apple"}, "Phone / tablet"),
            ({"name": "Ivy Chung 的iPhone", "services": ["_companion-link._tcp"]},
             "Phone / tablet"),
            ({"name": "iPad di Paolo", "services": ["_companion-link._tcp"]}, "Phone / tablet"),
            ({"name": "iPad (22)", "services": ["_companion-link._tcp"]}, "Phone / tablet"),
            ({"name": "Ty's Macbook Pro", "services": ["_companion-link._tcp"]}, "Computer"),
            # Macs advertise AirPlay (_raop) too: the name still makes it a computer.
            ({"name": "Steven’s MacBook Pro", "services": ["_raop._tcp", "_companion-link._tcp"]},
             "Computer"),
            ({"name": "Kitchen", "services": ["_raop._tcp"]}, "AirPlay receiver"),
            ({"name": "Office", "services": ["_raop._tcp", "_ssh._tcp"]}, "Computer"),
            ({"name": "Sonos-Move", "services": ["_raop._tcp", "_sonos._tcp"]}, "Speaker"),
            # Apple, and nothing else to go on: no guess.
            ({"name": "Apple (192.168.29.171)", "manufacturer": "Apple, Inc."}, None),
            ({"name": "Hue Bridge - 878F9C", "services": ["_hue._tcp"]}, "Smart home"),
            ({"name": "shelly1-ACF034"}, "Smart home"),
            ({"name": "Living room", "services": ["_googlecast._tcp"]}, "TV / streaming"),
            ({"name": "0e6d66388e380bae"}, None),
        ]
        for device, role in cases:
            with self.subTest(device["name"]):
                self.assertEqual(roles.classify(device, ["10.0.0.1"]), role)

    def test_audio_only_keeps_network_gear(self):
        """Audio only still shows the router and access point, but not the printer."""
        from dante_mapper import layout
        model = topology.build(demo.raw())
        kinds = {d["name"]: (d["kind"], d.get("role")) for d in model["devices"]}
        self.assertEqual(kinds["venue-gateway.venue.lan"], ("network", "Router"))
        self.assertEqual(kinds["u6-lite-foh.venue.lan"], ("network", "Wi-Fi access point"))
        self.assertEqual(kinds["office-printer.venue.lan"], ("other", "Printer"))
        lay = layout.build(model, show_other=False)
        names = {d["name"] for hub in lay.hubs for d, _ in hub.devices} | \
            {h.data["name"] for h in lay.hubs if h.gear is not None}  # gear: nodes of their own
        self.assertIn("venue-gateway.venue.lan", names)
        self.assertIn("u6-lite-foh.venue.lan", names)
        self.assertNotIn("office-printer.venue.lan", names)
        self.assertIn("AMP-MAIN-L", names)

    def test_default_gateways(self):
        """The default gateway is read from Linux, macOS and Windows route tables."""
        from dante_mapper import netif
        linux = ("Iface\tDestination\tGateway \tFlags\n"
                 "eth0\t00000000\t0100000A\t0003\n"
                 "eth0\t0000000A\t00000000\t0001\n")
        self.assertEqual(netif.parse_proc_route(linux), ["10.0.0.1"])
        mac = ("Routing tables\n\nInternet:\nDestination        Gateway            Flags\n"
               "default            10.0.0.1           UGScg          en0\n"
               "10.0.0/24          link#11            UCS            en0\n")
        self.assertEqual(netif.parse_route_table(mac), ["10.0.0.1"])
        windows = ("Network Destination        Netmask          Gateway       Interface  Metric\n"
                   "          0.0.0.0          0.0.0.0      192.168.1.1    192.168.1.50     25\n"
                   "        127.0.0.0        255.0.0.0         On-link         127.0.0.1    331\n")
        self.assertEqual(netif.parse_route_table(windows), ["192.168.1.1"])


class RedundancyTest(unittest.TestCase):
    """Primary and secondary (redundant) networks: the demo has both."""

    def texts(self, raw):
        """The issues of the map built from `raw`."""
        return [i["text"] for i in topology.build(raw)["issues"]]

    def test_networks(self):
        """Switches and devices are on the primary, secondary or both networks."""
        model = topology.build(demo.raw())
        nets = {s["name"]: s["network"] for s in model["switches"]}
        self.assertEqual(nets, {"SW-FOH": "primary", "SW-STAGE": "primary", "SW-MON": "primary",
                                "SW-FOH-B": "secondary", "SW-STAGE-B": "secondary"})
        devices = {d["name"]: d for d in model["devices"]}
        self.assertEqual(devices["AMP-MAIN-L"]["networks"], ["primary", "secondary"])
        self.assertEqual(devices["AMP-FILL"]["networks"], ["primary"])
        self.assertEqual([d["name"] for d in model["devices"]].count("MILAN-AMP-1"), 1)
        texts = [i["text"] for i in model["issues"]]
        self.assertTrue(any(t.startswith("Secondary link down: AMP-FILL") for t in texts))
        self.assertFalse(any("meet" in t or "cabled together" in t for t in texts))

    def test_secondary_card_chosen_in_settings(self):
        """The secondary network card can be chosen in Settings, outside Dante's 172.31 range."""
        raw = demo.raw()
        raw["interfaces"][1]["ip"] = "10.20.0.99"  # not Dante's 172.31 default
        raw["interfaces"][1]["netmask"] = "255.255.0.0"
        nets = topology.Networks(dict(raw, secondary_interface="en1"))
        self.assertEqual((nets.of("10.20.3.4"), nets.of("192.168.10.31")),
                         ("secondary", "primary"))
        self.assertEqual(topology.Networks(raw).of("10.20.3.4"), "primary")

    def test_cable_from_link_delay(self):
        """A Milan device's gPTP link delay is its cable's rough length, on the switch port it is
        on (interface 0 primary, 1 secondary); a switch's own cable test is kept over it."""
        from dante_mapper import demo
        self.assertEqual(topology.link_meters(61), 12)
        self.assertIsNone(topology.link_meters(0))
        self.assertIsNone(topology.link_meters(10 ** 6))  # far too long for a cable
        raw = demo.raw()
        amp = next(e for e in raw["avb"]["entities"] if e["entity_name"] == "MILAN-AMP-1")
        amp["link_delay_ns"] = {0: 61, 1: 255}
        for sw in raw["switches"]:
            sw["ports"].get(7, sw["ports"].get("7", {})).pop("cable", None)
        model = topology.build(raw)
        ports = {sw["id"]: sw["ports"]["7"] for sw in model["switches"]}
        self.assertEqual(topology.cable_text(ports["sw-192-168-10-3"]["cable"]), "≈ 12 m")
        self.assertEqual(topology.cable_text(ports["sw-172-31-10-3"]["cable"]), "≈ 50 m")
        # A switch's cable test on that port wins (it is measured, not estimated).
        sw = next(s for s in raw["switches"] if s["ip"] == "192.168.10.3")
        sw["ports"][7]["cable"] = {"status": "normal", "min_m": 9, "max_m": 11}
        model = topology.build(raw)
        port = next(s for s in model["switches"] if s["id"] == "sw-192-168-10-3")["ports"]["7"]
        self.assertEqual(topology.cable_text(port["cable"]), "9-11 m")

    def test_networks_cabled_together(self):
        """A cable between the primary and secondary networks is found."""
        raw = demo.raw()
        switches = {s["name"]: s for s in raw["switches"]}
        foh, foh_b = switches["SW-FOH"], switches["SW-FOH-B"]
        foh["lldp"].append({"local_if": 7, "chassis": foh_b["mac"], "port": "Gi1/0/10",
                            "sys_name": "SW-FOH-B", "addresses": []})
        self.assertTrue(any(t.startswith("Primary and secondary networks are cabled together")
                            for t in self.texts(raw)))

    def test_networks_meet_on_one_switch(self):
        """Both networks on one switch is a problem only when they share a VLAN."""
        raw = demo.raw()
        stage = raw["switches"][1]
        stage["fdb"]["00:1d:c1:31:01:03"] = 2  # AMP-SUB's secondary port on SW-STAGE ...
        stage["ports"][2]["pvid"] = 10  # ... on the primary's VLAN
        self.assertTrue(any(t.startswith("Primary and secondary networks meet on SW-STAGE")
                            for t in self.texts(raw)))
        stage["ports"][2]["pvid"] = 30  # ... on a VLAN of its own: fine
        self.assertFalse(any("meet on" in t for t in self.texts(raw)))

    def test_milan_seen_on_one_network(self):
        """A Milan device with redundancy seen on one network only is reported."""
        raw = demo.raw()
        raw["avb"]["entities"].pop()  # the Milan amp's secondary interface
        self.assertTrue(any(t.startswith("Redundancy lost: MILAN-AMP-1")
                            for t in self.texts(raw)))

    def test_map_shows_one_network(self):
        """The map can show just one network, or both."""
        model = topology.build(demo.raw())
        second = topology.network_model(model, "secondary")
        self.assertEqual(sorted(s["name"] for s in second["switches"]),
                         ["SW-FOH-B", "SW-STAGE-B"])
        names = {d["name"] for d in second["devices"]}
        self.assertIn("AMP-MAIN-L", names)
        self.assertNotIn("AMP-FILL", names)
        for d in second["devices"]:
            self.assertTrue(all(a["network"] == "secondary" for a in d["attachments"]))
        first = topology.network_model(model, "primary")
        self.assertEqual(sorted(s["name"] for s in first["switches"]),
                         ["SW-FOH", "SW-MON", "SW-STAGE"])
        self.assertIs(topology.network_model(model, "both"), model)


class NamesTest(unittest.TestCase):
    """Names for non-audio devices, from what they call themselves."""

    def test_clean(self):
        """Numbers and MAC-like prefixes are cleaned off what devices call themselves."""
        from dante_mapper import names
        self.assertEqual(names.clean("70-35-60-63.1 Living Room"), "Living Room")
        self.assertEqual(names.clean("7035606A3B1C@Kitchen"), "Kitchen")
        self.assertEqual(names.clean("iphone-20.local"), "iphone-20")

    def test_ids_are_not_names(self):
        """Ids, hashes, addresses and MACs are not taken for names; real names are."""
        from dante_mapper import names
        for text in ("0e6d66388e380bae", "D24f-F1-f97192b0ea96453e5740e3e1c5199116",
                     "amzn.dmgr:72D381055F22954CDA5", "10.0.0.22", "a4:83:e7:00:00:99",
                     "ab0123cd"):
            self.assertTrue(names.is_id(text), text)
        for text in ("Living Room", "MyQ-42C", "shelly1-AC5CF9", "Hue Bridge - 878F9C",
                     "decade", "CCArcadi-24946a"):
            self.assertFalse(names.is_id(text), text)

    def test_best_name(self):
        """The best name is a real one, whichever way it was found; an id only if nothing's
        better."""
        from dante_mapper import names
        self.assertEqual(names.best([("instance", "0e6d66388e380bae"), ("host", "Chromecast-1"),
                                     ("friendly", "Living Room TV")]), "Living Room TV")
        self.assertEqual(names.best([("instance", "amzn.dmgr:72D381055F22954CDA5"),
                                     ("upnp", "Kitchen Echo")]), "Kitchen Echo")
        self.assertEqual(names.best([("instance", "D24f-F1-f97192b0ea96453e5740e3e1c5199116")]),
                         "D24f-F1-f97192b0ea96453e5740e3e1c5199116")  # nothing better
        self.assertIsNone(names.best([("dns", None)]))

    def test_upnp_description(self):
        """A UPnP description gives the friendly name, maker and model; an SSDP reply its
        location."""
        from dante_mapper import names
        xml = (b'<?xml version="1.0"?><root xmlns="urn:schemas-upnp-org:device-1-0"><device>'
               b'<friendlyName>Living Room TV</friendlyName><manufacturer>Samsung Electronics'
               b'</manufacturer><modelName>QN65Q80</modelName></device></root>')
        self.assertEqual(names.parse_description(xml), {
            "friendly": "Living Room TV", "manufacturer": "Samsung Electronics",
            "model": "QN65Q80"})
        reply = (b"HTTP/1.1 200 OK\r\nLOCATION: http://10.0.0.5:8080/desc.xml\r\n"
                 b"ST: upnp:rootdevice\r\n\r\n")
        self.assertEqual(names.parse_ssdp_reply(reply)["location"],
                         "http://10.0.0.5:8080/desc.xml")

    def test_netbios_reply(self):
        """A NetBIOS name query's reply gives the computer's name."""
        from dante_mapper import names
        query = names.nbstat_query()
        self.assertEqual(len(query), 50)
        entries = (b"OFFICE-PC      \x00\x04\x00" + b"WORKGROUP      \x00\x84\x00")
        reply = query[:12] + query[12:46] + struct.pack(">HHIH", 0x21, 1, 0, 1 + len(entries)) + \
            b"\x02" + entries
        self.assertEqual(names.parse_nbstat(reply), "OFFICE-PC")

    def test_scan_picks_the_best_name(self):
        """The scan names devices from mDNS and UPnP, with their models and roles."""
        raw = demo.raw()
        raw["arp"]["192.168.10.80"] = "00:1a:11:00:00:80"
        raw["mdns_hosts"]["Chromecast-abc.local"] = {
            "host": "Chromecast-abc.local", "ips": ["192.168.10.80"],
            "services": ["_googlecast"], "names": ["0e6d66388e380bae"],
            "txt": {"fn": "Living Room TV", "md": "Chromecast Ultra"}}
        raw["upnp"] = {"192.168.10.81": {"friendly": "Kitchen Echo", "manufacturer": "Amazon",
                                         "model": "Echo Dot"}}
        raw["arp"]["192.168.10.81"] = "00:1a:11:00:00:81"
        devices = {d["ips"][0]: d for d in topology.build(raw)["devices"] if d["ips"]}
        tv, echo = devices["192.168.10.80"], devices["192.168.10.81"]
        self.assertEqual((tv["name"], tv["model"], tv["role"]),
                         ("Living Room TV", "Chromecast Ultra", "TV / streaming"))
        self.assertEqual((echo["name"], echo["manufacturer"], echo["model"]),
                         ("Kitchen Echo", "Amazon", "Echo Dot"))


class CableTestAgent(FakeAgent):
    """A switch with Netgear's cable tester: SET the port and start, then read the result.
    Only the write community "private" may SET."""

    RESULTS = {1: (1, 12, 15, 0), 2: (2, 0, 0, 7)}  # ifIndex: (status, min, max, fault)

    def __init__(self, table):
        """A switch whose cable tester is idle (status 4) until asked."""
        from dante_mapper import cable
        self.cable = cable
        self.port_under_test = None
        table = dict(table)
        table[cable.STATUS] = 4
        super().__init__(table)

    def on_set(self, oid, value, community):
        """Only "private" may SET: choose a port, then start the test, which finishes at once."""
        if community != b"private":
            return 16  # authorizationError
        c = self.cable
        if oid == c.IF_INDEX:
            self.port_under_test = value
        elif oid == c.STATUS and value == 1:
            status, low, high, fault = self.RESULTS.get(self.port_under_test, (4, 0, 0, 0))
            table = dict(self.table)
            table.update({c.STATUS: 2, c.CABLE_STATUS: status, c.LENGTH_MIN: (snmp.GAUGE32, low),
                          c.LENGTH_MAX: (snmp.GAUGE32, high),
                          c.FAULT_AT: (snmp.GAUGE32, fault)})
            self.table = sorted(table.items(), key=lambda kv: self.key(kv[0]))
        return 0


class CableTest(unittest.TestCase):
    """Measuring cable lengths with the switches' cable tester."""
    def test_measure_unused_ports(self):
        """Unused ports are measured (a good cable's length, an open one's fault); uplinks never."""
        from dante_mapper import cable
        table = switch_table()
        table["%s.1" % snmp.IF_OPER_STATUS] = 2  # ports 1 and 2 have no link
        table["%s.2" % snmp.IF_OPER_STATUS] = 2
        agent = CableTestAgent(table)
        try:
            client = snmp.SnmpClient("127.0.0.1", port=agent.port, timeout=0.5)
            switch = snmp.read_switch(client)
            cable._results.clear()
            cable.measure(client, switch, "private", "unused")
        finally:
            agent.close()
        self.assertEqual(switch["ports"][1]["cable"],
                         {"status": "normal", "min_m": 12, "max_m": 15, "fault_m": None})
        self.assertEqual(switch["ports"][2]["cable"]["status"], "open")
        self.assertNotIn("cable", switch["ports"][9])  # the link to the other switch: never
        self.assertEqual(topology.cable_text(switch["ports"][1]["cable"]), "12-15 m")
        self.assertEqual(topology.cable_text(switch["ports"][2]["cable"]), "open at 7 m")

    def test_wrong_write_community_is_reported(self):
        """A wrong write community leaves the cables untested and says why."""
        from dante_mapper import cable
        table = switch_table()
        table["%s.1" % snmp.IF_OPER_STATUS] = 2
        agent = CableTestAgent(table)
        said = []
        try:
            client = snmp.SnmpClient("127.0.0.1", port=agent.port, timeout=0.5, retries=0)
            switch = snmp.read_switch(client)
            cable._results.clear()
            cable.measure(client, switch, "wrong", "unused", log=said.append)
        finally:
            agent.close()
        self.assertNotIn("cable", switch["ports"][1])
        self.assertTrue(any("write community" in line for line in said), said)

    def test_ports_to_test(self):
        """"unused" tests only ports with no link; "all" adds edge ports, never links or LAGs."""
        from dante_mapper import cable
        switch = {"fdb": {"a": 9, "b": 9, "c": 9, "d": 9, "e": 3},
                  "lldp": [{"local_if": 7, "sys_name": "SW-B"}],
                  "ports": {3: {"up": True}, 5: {"up": False}, 7: {"up": False},
                            9: {"up": True}, 11: {"up": True, "lag": 650}}}
        self.assertEqual(cable.ports_to_test(switch, "unused"), [5])
        self.assertEqual(cable.ports_to_test(switch, "all"), [3, 5])

    def test_demo_cable_warning(self):
        """The demo's short cable is reported."""
        texts = [i["text"] for i in topology.build(demo.raw())["issues"]]
        self.assertIn("SW-STAGE Port 6: cable test found a short 23 m along", texts)


class CatalogTest(unittest.TestCase):
    """What a Dante / Milan device is, from its maker, model and name."""

    def test_common_gear(self):
        """Common Dante and Milan gear is recognized by maker and model (or name)."""
        from dante_mapper import catalog
        cases = [
            (("Yamaha", "CL5", "FOH"), ("Console", None)),
            (("Yamaha", "Rio3224-D2", "SB"), ("Stagebox / I/O", None)),
            (("Allen & Heath", "dLive S7000", "x"), ("Console", None)),
            (("DiGiCo", "SD12", "x"), ("Console", None)),
            (("Audinate", "DVS", "PC"), ("Computer", "Dante Virtual Soundcard")),
            (("Audinate", "AVIO USB", "x"), ("Adapter", "AVIO USB")),
            (("Powersoft", "X8", "x"), ("Amplifier", None)),
            (("L-Acoustics", "LA12X", "x"), ("Amplifier", None)),
            (("Shure", "ULXD4Q", "x"), ("Wireless receiver", None)),
            (("Shure", "MXA910", "x"), ("Microphone", None)),
            (("QSC", "Core 110f", "x"), ("DSP / processor", None)),
            (("Focusrite", "RedNet A16R", "x"), ("Stagebox / I/O", None)),
            # Yamaha, L-Acoustics, d&b and Focusrite, across what they make
            (("Yamaha", "RIVAGE PM10", "x"), ("Console", None)),
            (("Yamaha", "TF-RACK", "x"), ("Console", None)),
            (("Yamaha", "Tio1608-D2", "x"), ("Stagebox / I/O", None)),
            (("Yamaha", "RSio64-D", "x"), ("Stagebox / I/O", None)),
            (("Yamaha", "PC412-DI", "x"), ("Amplifier", None)),
            (("Yamaha", "XMV8280-D", "x"), ("Amplifier", None)),
            (("Yamaha", "MRX7-D", "x"), ("DSP / processor", None)),
            (("Yamaha", "RM-CG", "x"), ("Microphone", None)),
            (("Yamaha", "DZR315-D", "x"), ("Loudspeaker", None)),
            (("L-Acoustics", "LA7.16i", "x"), ("Amplifier", None)),
            (("L-Acoustics", "LA12X", "x"), ("Amplifier", None)),
            (("L-Acoustics", "LA2Xi", "x"), ("Amplifier", None)),
            (("L-Acoustics", "P1", "x"), ("DSP / processor", None)),
            (("L-Acoustics", "L-ISA Processor II", "x"), ("DSP / processor", None)),
            (("d&b audiotechnik", "D80", "x"), ("Amplifier", None)),
            (("d&b audiotechnik", "40D", "x"), ("Amplifier", None)),
            (("d&b audiotechnik", "DS100", "x"), ("DSP / processor", None)),
            (("d&b audiotechnik", "DS10", "x"), ("DSP / processor", None)),
            (("Focusrite", "RedNet D64R", "x"), ("Stagebox / I/O", None)),
            (("Focusrite", "RedNet PCIeNX", "x"), ("Audio interface", None)),
            (("Focusrite", "Red 16Line", "x"), ("Audio interface", None)),
            # Milan / AVB makers
            (("Meyer Sound", "Galaxy 816", "x"), ("DSP / processor", None)),
            (("Adamson", "CS10", "x"), ("Amplifier", None)),
            (("MOTU", "8A", "x"), ("Audio interface", None)),
            (("PreSonus", "StudioLive 32SX", "x"), ("Console", None)),
            (("PreSonus", "NSB 16.8", "x"), ("Stagebox / I/O", None)),
            (("RME", "M-32 AD Pro II", "x"), ("Audio interface", None)),
            (("Avid", "Stage 64", "x"), ("Stagebox / I/O", None)),
            (("Hermes Ltd", "Thing", "x"), (None, None)),  # "rme" inside a word: not RME
            (("Riedel", "Bolero", "x"), ("Intercom", None)),
            ((None, None, "MILAN-AMP-1"), ("Amplifier", None)),  # by its name
            (("Acme", "Widget", "THING"), (None, None)),
        ]
        for (maker, model, name), want in cases:
            with self.subTest(model or name):
                self.assertEqual(catalog.identify({"manufacturer": maker, "model": model,
                                                   "name": name}), want)

    def test_in_the_model(self):
        """The map's devices have their roles and full model names."""
        devices = {d["name"]: d for d in topology.build(demo.raw())["devices"]}
        self.assertEqual(devices["FOH-CONSOLE"]["role"], "Console")
        self.assertEqual((devices["RECORD-PC"]["role"], devices["RECORD-PC"]["model"],
                          devices["RECORD-PC"]["model_code"]),
                         ("Computer", "Dante Virtual Soundcard", "DVS"))


class EventLogTest(unittest.TestCase):
    """The event log: what changed from one scan to the next."""
    def setUp(self):
        """The demo map, as the scan before."""
        self.copy = copy.deepcopy
        self.before = topology.build(demo.raw())

    def test_switch_restarted(self):
        """A switch up for less time than before has restarted; the same uptime has not."""
        after = self.copy(self.before)
        sw = next(s for s in after["switches"] if s["name"] == "SW-STAGE")
        sw["info"]["uptime_s"] = 300
        entries = eventlog.changes(eventlog.compact(self.before), after)
        self.assertEqual([(e["source"], e["text"]) for e in entries if "Restarted" in e["text"]],
                         [("SW-STAGE", "Restarted (up 5 min; it was up 12d 4h)")])
        self.assertFalse([e for e in eventlog.changes(self.before, self.copy(self.before))
                          if "Restarted" in e["text"]])

    def test_health_warnings(self):
        """A weak SFP optic is a warning, on that switch only."""
        texts = [i["text"] for i in self.before["issues"]]
        self.assertIn("SW-STAGE SFP 1 Rx Power: weak light (-15.8 dBm received; dirty or "
                      "overlong fiber?)", texts)
        self.assertFalse([t for t in texts if "SW-FOH SFP" in t])

    def test_first_scan_lists_the_problems(self):
        """The first scan lists every device found and every problem."""
        entries = eventlog.changes(None, self.before)
        self.assertTrue(entries[0]["text"].startswith("Scanned: 37 devices"))
        found = [e for e in entries if e["text"].startswith("Found")]
        self.assertEqual(len(found), 35)  # every device but this computer
        self.assertIn("Found (Amplifier · 192.168.10.34)",
                      [e["text"] for e in found if e["source"] == "AMP-FILL"])
        self.assertIn("error", [e["severity"] for e in entries])

    def test_since_last_session(self):
        """A map saved with compact() compares with the next session's first scan."""
        # Kept between runs as compact(): the next session's first scan compares with it.
        saved = json.loads(json.dumps(eventlog.compact(self.before)))
        self.assertEqual(eventlog.changes(saved, self.copy(self.before)), [])
        after = self.copy(self.before)
        after["devices"] = [d for d in after["devices"] if d["name"] != "TALKBACK"]
        texts = [e["text"] for e in eventlog.changes(saved, after)]
        self.assertEqual(texts, ["Went offline (Adapter · 192.168.10.60)"])

    def test_same_device_under_another_id(self):
        """A switch found by its address (named by DNS), then merged with the same switch heard
        over LLDP under another id: not offline, not new. An offline entry kept without an
        address is matched by its DNS name."""
        after = self.copy(self.before)
        talk = next(d for d in after["devices"] if d["name"] == "TALKBACK")
        talk.update(id="lldp-sw-c1", name="SW-C1", host="sw-49-c1-sw.lan")
        self.assertEqual(eventlog.changes(self.before, after), [])
        self.assertTrue(eventlog.still_present({"name": "sw-49-c1-sw"}, after["devices"]))
        self.assertFalse(eventlog.still_present({"name": "OLD-AMP"}, after["devices"]))
        # A new address (DHCP, a router moved): the same MAC is the same device.
        moved = {"name": "GL-MT3000", "ips": ["192.168.8.1"], "macs": ["94:83:C4:81:30:42"]}
        self.assertTrue(eventlog.still_present(moved, [{"name": "GL-MT3000", "ips": [
            "10.20.0.1"], "macs": ["94:83:c4:81:30:42"]}]))
        self.assertFalse(eventlog.still_present(dict(moved, name="X"), [{"name": "Y", "ips": [
            "10.20.0.1"], "macs": ["94:83:c4:81:30:43"]}]))

    def test_scanner_warnings_once(self):
        """Each of the scanner's own warnings is logged once, not its progress lines."""
        seen = set()
        lines = ["Scanning on en0", "  Switch 10.0.0.2: no answer", "  Dante devices: 4",
                 "  AVB: en0: pcap: permission denied"]
        texts = [e["text"] for e in eventlog.scanner_entries(lines, seen)]
        self.assertEqual(texts, ["Switch 10.0.0.2: no answer",
                                 "AVB: en0: pcap: permission denied"])
        self.assertEqual(eventlog.scanner_entries(lines, seen), [])

    def test_nothing_changed_nothing_logged(self):
        """The same map twice logs nothing."""
        self.assertEqual(eventlog.changes(self.before, self.copy(self.before)), [])

    def test_changes(self):
        """A device gone, a problem cleared, port errors rising and a new clock leader are all
        logged."""
        after = self.copy(self.before)
        after["devices"] = [d for d in after["devices"] if d["name"] != "RECORD-PC"]
        stage = next(s for s in after["switches"] if s["name"] == "SW-STAGE")
        stage["ports"]["6"]["in_errors"] += 10
        fixed = after["issues"].pop(0)
        after["clock"]["leaders"] = [dict(after["clock"]["leaders"][0], device="dev-stagebox-1")]
        by_text = {e["text"]: e for e in eventlog.changes(self.before, after)}
        offline = next(t for t in by_text if t.startswith("Went offline"))
        self.assertEqual(by_text[offline]["source"], "RECORD-PC")
        self.assertEqual(by_text["Cleared: " + fixed["text"]]["severity"], "ok")
        port = next(t for t in by_text if "new input errors" in t)
        self.assertEqual(port, "10 new input errors (1352 in all) · AMP-FILL")
        self.assertEqual(by_text[port]["source"], "SW-STAGE Port 6")
        clock = next(t for t in by_text if t.startswith("Clock leader is now"))
        self.assertIn("STAGEBOX-1", clock)
        self.assertIn("was FOH-CONSOLE", clock)

    def test_counts_in_an_issue_dont_make_it_new(self):
        """An issue whose counts change is not a new problem."""
        after = self.copy(self.before)
        for issue in after["issues"]:
            issue["text"] = issue["text"].replace("1342", "1400")
        self.assertEqual(eventlog.changes(self.before, after), [])

    def test_csv(self):
        """The log saves as CSV with its headers."""
        text = eventlog.to_csv(eventlog.changes(None, self.before))
        self.assertTrue(text.startswith("Time,Severity,Source,Event"))
        self.assertIn(",Error,", text)

    def test_milan_counters(self):
        """A Milan device's own error counters going up are each logged, as error or warning."""
        after = self.copy(self.before)
        amp = next(d for d in after["devices"] if d["name"] == "MILAN-AMP-1")
        counters = amp["avb"]["counters"]
        counters["streams_in"]["0"]["media_unlocked"] += 2
        counters["streams_in"]["1"]["seq_num_mismatch"] += 6
        counters["interfaces"]["1"]["link_down"] += 1
        counters["clock"]["unlocked"] += 1
        entries = eventlog.changes(self.before, after)
        found = {e["text"]: e["severity"] for e in entries if e["source"] == "MILAN-AMP-1"}
        self.assertEqual(found, {
            "Stream in 0: lost media lock twice (2 in all)": "error",
            "Stream in 1: 6 packets lost (sequence number errors) (20 in all)": "warning",
            "Secondary link: went down once (1 in all)": "error",
            "Media clock: lost lock once (1 in all)": "error"})

    def test_milan_restart(self):
        """Error counters back at 0 mean the device restarted."""
        after = self.copy(self.before)
        amp = next(d for d in after["devices"] if d["name"] == "MILAN-AMP-1")
        for stream in amp["avb"]["counters"]["streams_in"].values():
            stream.update(frames_rx=10, seq_num_mismatch=0, late_timestamp=0)
        texts = [e["text"] for e in eventlog.changes(self.before, after)]
        self.assertEqual(texts, ["Restarted: its error counters started again from 0"])


class RoutesTest(unittest.TestCase):
    """Changing the routing: Dante subscriptions and AVB stream connections."""
    def setUp(self):
        """Build the demo map, its device ids by name."""
        self.model = topology.build(demo.raw())
        self.ids = {d["name"]: d["id"] for d in self.model["devices"]}

    def test_dante_packets_match_dante_controller(self):
        """Subscribe and unsubscribe packets are byte for byte what Dante Controller sends."""
        # The same bytes network-audio-controller's tests expect.
        packet = arc.subscribe_request([(1, "tx-a", "dev-a"), (2, "tx-b", "dev-b")], 0)
        self.assertEqual(packet[6:8], b"\x30\x10")
        self.assertEqual(packet[8:12], b"\x00\x00\x02\x02")
        self.assertEqual(packet[12:18], bytes([0, 1, 0, 52, 0, 57]))
        self.assertEqual(packet[18:24], bytes([0, 2, 0, 63, 0, 68]))
        self.assertEqual(packet[24:52], bytes(28))
        self.assertEqual(packet[52:], b"tx-a\x00dev-a\x00tx-b\x00dev-b\x00")
        self.assertEqual(arc.unsubscribe_request([3], 0)[6:],
                         bytes.fromhex("3014") + bytes.fromhex("00000001" "00000003"))
        with self.assertRaises(arc.ArcError):
            arc.subscribe_request([(257, "01", "dev")], 0)

    def test_dante_subscribe(self):
        """A Dante subscription is planned to the right device and channel and shows on the map."""
        action = routes.plan(self.model, self.ids["AMP-FILL"], "In 2", self.ids["FOH-CONSOLE"],
                             "L")
        self.assertEqual((action["kind"], action["ip"], action["rx_number"],
                          action["tx_channel"], action["tx_device"]),
                         ("dante", "192.168.10.34", 2, "L", "FOH-CONSOLE"))
        routes.apply(self.model, action)
        self.assertTrue(routes.connected(self.model, self.ids["AMP-FILL"], "In 2",
                                         self.ids["FOH-CONSOLE"], "L"))
        channel = next(d for d in self.model["devices"] if d["name"] == "AMP-FILL")[
            "rx_channels"][1]
        self.assertEqual((channel["tx_device"], channel["severity"]), ("FOH-CONSOLE", "ok"))

    def test_dante_resubscribe_and_clear(self):
        """Subscribing a channel again replaces what it had; clearing it removes it from the
        flows."""
        amp, foh = self.ids["AMP-FILL"], self.ids["FOH-CONSOLE"]
        routes.apply(self.model, routes.plan(self.model, amp, "In 1", foh, "L"))
        self.assertFalse(routes.connected(self.model, amp, "In 1", foh, "FILL"))  # replaced
        self.assertTrue(routes.connected(self.model, amp, "In 1", foh, "L"))
        routes.apply(self.model, routes.plan(self.model, amp, "In 1", None, None, on=False))
        self.assertFalse(any(f["rx"] == amp and any(c["rx"] == "In 1" for c in f["channels"])
                             for f in self.model["flows"]))

    def test_avb_connect(self):
        """An AVB connection is planned with the right entities and streams and shows on the map."""
        amp, box = self.ids["MILAN-AMP-1"], self.ids["AVB-STAGEBOX"]
        action = routes.plan(self.model, amp, "Stream in 1", box, "Stream out 0")
        self.assertEqual((action["kind"], action["listener"], action["listener_uid"],
                          action["talker"], action["talker_uid"]),
                         ("avb", "001b92fffe000071", 1, "001b92fffe000072", 0))
        routes.apply(self.model, action)
        self.assertTrue(routes.connected(self.model, amp, "Stream in 1", box, "Stream out 0"))
        self.assertFalse(routes.connected(self.model, amp, "Stream in 1", box, "Stream out 1"))

    def test_mixing_dante_and_avb_is_refused(self):
        """A Dante channel cannot take an AVB stream, nor the other way round."""
        with self.assertRaises(routes.RouteError):
            routes.plan(self.model, self.ids["MILAN-AMP-1"], "Stream in 0",
                        self.ids["FOH-CONSOLE"], "L")
        with self.assertRaises(routes.RouteError):
            routes.plan(self.model, self.ids["AMP-FILL"], "In 1", self.ids["AVB-STAGEBOX"],
                        "Stream out 0")

    def test_save_and_load_routing(self):
        """Routing saves and loads back, and loading puts a changed network back; bad files
        refused."""
        state = routes.snapshot(self.model, when=0)
        self.assertEqual(state["version"], 1)
        self.assertTrue(any(r["rx"] == "MILAN-AMP-1" and r["rx_entity"] == "001b92fffe000071"
                            for r in state["routes"]))
        self.assertEqual(routes.changes_to_load(self.model, state), ([], []))
        # The network changed since: loading puts it back.
        amp, foh = self.ids["AMP-FILL"], self.ids["FOH-CONSOLE"]
        routes.apply(self.model, routes.plan(self.model, amp, "In 2", foh, "L"))
        routes.apply(self.model, routes.plan(self.model, amp, "In 1", None, None, on=False))
        todo, missing = routes.changes_to_load(self.model, state)
        self.assertEqual(sorted(todo, key=str), sorted([
            (amp, "In 1", foh, "FILL", True), (amp, "In 2", None, None, False)], key=str))
        self.assertEqual(missing, [])
        with self.assertRaises(routes.RouteError):
            routes.changes_to_load(self.model, {"routes": []})


class MacAvbAccessTest(unittest.TestCase):
    """The one-time Milan / AVB setup on a Mac: what it asks macOS to run as administrator."""

    def test_setup_command(self):
        """The one password asks macOS to install the start-up job and join access_bpf."""
        from unittest import mock
        from dante_mapper import engine
        ran = []

        def fake_run(args, **_):
            """Stand in for subprocess.run: check the files to install exist, then cancel the
            dialog."""
            if not args or args[0] != "/usr/bin/osascript":
                # (another test's thread, a pinger, also running subprocess.run: not this)
                return mock.Mock(returncode=1, stdout="", stderr="")
            ran.append(args)
            # The files to install exist while the command runs.
            command = args[-1]
            for path in __import__("re").findall(r"install -o root -g wheel -m \d+ (\S+)",
                                                 command):
                self.assertTrue(os.path.exists(path.strip("'\\\\")), path)
            return mock.Mock(returncode=1)  # the password dialog canceled

        with mock.patch.object(engine.subprocess, "run", fake_run), \
                mock.patch("getpass.getuser", return_value="user1"):
            self.assertIsNone(engine.setup_mac_bpf())
        script = ran[0][-1]
        self.assertEqual(ran[0][:2], ["/usr/bin/osascript", "-e"])
        self.assertIn("with administrator privileges", script)
        for part in ("dseditgroup -o edit -a user1 -t user access_bpf",
                     engine.BPF_PLIST, "launchctl bootstrap system", "--helper",
                     "/bin/sh '/Library/Application Support/Network Mapper/ChmodBPF'"):
            self.assertIn(part, script.replace("\\\\", "").replace('\\"', '"'))
        self.assertIn("chgrp access_bpf /dev/bpf*", engine.CHMOD_BPF)
        self.assertIn("<string>%s</string>" % engine.BPF_SCRIPT, engine.BPF_DAEMON)

    def test_ready_needs_every_device_open_to_us(self):
        """Milan / AVB is ready without a password only if every packet filter device opens."""
        from unittest import mock
        from dante_mapper import engine
        with mock.patch("glob.glob", return_value=["/dev/bpf0", "/dev/bpf1"]), \
                mock.patch.object(engine.os, "access", side_effect=[True, False]):
            self.assertFalse(engine.bpf_ready())
        with mock.patch("glob.glob", return_value=["/dev/bpf0", "/dev/bpf1"]), \
                mock.patch.object(engine.os, "access", return_value=True):
            self.assertTrue(engine.bpf_ready())
        with mock.patch("glob.glob", return_value=[]):
            self.assertFalse(engine.bpf_ready())


class PortLabelTest(unittest.TestCase):
    """Switch port names, shown the way people say them."""
    def test_port_names_as_people_say_them(self):
        """Each switch maker's port names become "Port 6"; other names stay as they are."""
        for name, label in (("Gi1/0/6", "Port 6"), ("1/0/6", "Port 6"), ("g6", "Port 6"),
                            ("GigabitEthernet0/6", "Port 6"), ("ge-0/0/6", "Port 6"),
                            ("port6", "Port 6"), ("6", "Port 6"), ("2/0/6", "Port 2/6"),
                            ("Po1", "LAG 1"), ("lag 1", "LAG 1"), ("vlan 10", "vlan 10"),
                            ("Uplink FOH", "Uplink FOH"), ("mgmt0", "mgmt0"), ("", "Port 3")):
            self.assertEqual(topology.port_label(name, 3), label, name)

    def test_switch_keeps_its_own_name(self):
        """A switch's own port names are kept beside the labels, and LLDP still matches them."""
        model = topology.build(demo.raw())
        foh = next(s for s in model["switches"] if s["name"] == "SW-FOH")
        self.assertEqual((foh["ports"]["5"]["name"], foh["ports"]["5"]["ifname"]),
                         ("Port 5", "Gi1/0/5"))
        self.assertEqual(len(model["links"]), 3)  # LLDP still matches ports by their own name


class OfflineTest(unittest.TestCase):
    """Offline mode: virtual devices in a design, and the design beside the network."""

    def setUp(self):
        """The demo map as it is scanned, and a copy of it as the design."""
        import copy
        from dante_mapper import offline
        self.offline = offline
        self.live = topology.build(demo.raw())
        self.design = copy.deepcopy(self.live)
        self.ids = {d["name"]: d["id"] for d in self.design["devices"]}

    def test_virtual_devices(self):
        """Virtual devices are added, routed and removed like real ones."""
        mon = next(s for s in self.design["switches"] if s["name"] == "SW-MON")
        cl5 = self.offline.add_device(self.design, "CL5-MON", "Dante", "Yamaha", "CL5", 64, 64,
                                      mon["id"], 14)
        self.assertEqual((cl5["role"], cl5["attachments"][0]["port"], len(cl5["rx_channels"])),
                         ("Console", "Port 14", 64))
        self.assertTrue(cl5["macs"][0].startswith("02:"))  # locally administered
        la = self.offline.add_device(self.design, "LA2XI", "Milan", "L-Acoustics", "LA2Xi", 0, 2)
        self.assertEqual((la["role"], la["avb"]["listener_streams"]), ("Amplifier", 2))
        with self.assertRaises(ValueError):  # names are unique
            self.offline.add_device(self.design, "cl5-mon")
        # Routed like any device, though it has no IP address.
        routes.apply(self.design, routes.plan(self.design, cl5["id"], "01",
                                              self.ids["STAGEBOX-1"], "01"))
        routes.apply(self.design, routes.plan(self.design, la["id"], "Stream in 0",
                                              self.ids["P1-PROCESSOR"], "Stream out 0"))
        self.assertTrue(routes.connected(self.design, la["id"], "Stream in 0",
                                         self.ids["P1-PROCESSOR"], "Stream out 0"))
        # Taking a device out clears what others took from it.
        self.assertTrue(self.offline.remove_device(self.design, self.ids["FOH-CONSOLE"]))
        rio = next(d for d in self.design["devices"] if d["name"] == "RIO-SR")
        self.assertFalse(any(c["tx_device"] == "FOH-CONSOLE" for c in rio["rx_channels"]))
        self.assertFalse(any("dev-foh-console" in (f["rx"], f["tx"])
                             for f in self.design["flows"]))

    def test_compare(self):
        """Comparing a design with the network: missing, extra and different devices, routing to
        do."""
        self.offline.add_device(self.design, "CL5-MON", "Dante", "Yamaha", "CL5", 8, 8)
        self.offline.remove_device(self.design, self.ids["ULXD-RX"])
        rio = next(d for d in self.design["devices"] if d["name"] == "RIO-SR")
        rio["model"] = "Rio3224-D2"
        routes.apply(self.design, routes.plan(self.design, self.ids["RIO-SR"], "01",
                                              self.ids["FOH-CONSOLE"], "MON2"))
        result = self.offline.compare(self.design, self.live)
        self.assertEqual(result["missing"], ["CL5-MON"])
        self.assertEqual(result["extra"], ["ULXD-RX"])
        self.assertEqual(len(result["different"]), 1)
        self.assertIn("RIO-SR: Yamaha Rio3224-D2 in the design", result["different"][0])
        self.assertEqual(result["routing"],
                         [(self.ids["RIO-SR"], "01", self.ids["FOH-CONSOLE"], "MON2", True)])
        self.assertEqual(self.offline.compare(self.live, self.live)["routing"], [])
        self.assertEqual(self.offline.summary(self.offline.compare(self.live, self.live)),
                         ["The network matches the design."])

    def test_live_network_as_design(self):
        """Save as Offline Design: the live map, whole, marked as a design taken from the
        network at its scan time; the live map is not changed. Back online, it matches."""
        design = self.offline.as_design(self.live, now=2000.0)
        self.assertTrue(design["offline"])
        self.assertEqual((design["design_from"], design["generated"]),
                         (self.live.get("generated"), 2000.0))
        self.assertNotIn("offline", self.live)
        self.assertEqual([d["name"] for d in design["devices"]],
                         [d["name"] for d in self.live["devices"]])
        self.assertEqual(len(design["switches"]), len(self.live["switches"]))
        self.assertEqual(self.offline.compare(design, self.live)["routing"], [])

    def test_empty_design(self):
        """An empty design takes devices and lays out without problems."""
        design = self.offline.empty_design()
        self.assertEqual((design["devices"], design["switches"], design["offline"]),
                         ([], [], True))
        self.offline.add_device(design, "STAGEBOX", "AVB", tx=2, rx=2)
        from dante_mapper import layout
        self.assertEqual(layout.check(layout.build(design)), [])


class PingTest(unittest.TestCase):
    """Ping (right-click → Ping): the system's ping, its answers read back."""

    def run_with(self, output):
        """Run engine.ping with the system's ping answering `output`. Returns its answer."""
        import subprocess
        from types import SimpleNamespace
        from unittest import mock
        from dante_mapper import engine
        with mock.patch.object(subprocess, "run",
                               return_value=SimpleNamespace(stdout=output)) as run:
            answer = engine.ping("192.168.10.31")
        self.assertEqual(run.call_args[0][0][0], "ping")
        return answer

    def test_answers(self):
        """The ping output reads as answered count, average and slowest; no replies as no answer."""
        mac = ("PING 192.168.10.31 (192.168.10.31): 56 data bytes\n"
               "64 bytes from 192.168.10.31: icmp_seq=0 ttl=64 time=0.412 ms\n"
               "64 bytes from 192.168.10.31: icmp_seq=1 ttl=64 time=0.388 ms\n"
               "64 bytes from 192.168.10.31: icmp_seq=3 ttl=64 time=1.200 ms\n")
        self.assertEqual(self.run_with(mac),
                         (True, "3 of 4 answered · 0.7 ms average, 1.2 ms slowest"))
        self.assertEqual(self.run_with("Request timeout for icmp_seq 0\n"),
                         (False, "no answer (0 of 4)"))
        windows = "Reply from 192.168.10.31: bytes=32 time<1ms TTL=64\n"
        self.assertTrue(self.run_with(windows)[0])


class LoginsTest(unittest.TestCase):
    """Settings → Device Logins: defaults, and logins for particular devices."""

    def test_by_name_and_ip(self):
        """Logins by name or IP find their device; empty fields and other kinds take the
        defaults."""
        from dante_mapper import logins
        model = topology.build(demo.raw())
        given = [{"device": "AMP-SUB", "kind": "powersoft", "user": "admin", "password": "x"},
                 {"device": "SW-MON", "kind": "snmp", "user": "monread", "password": ""},
                 {"device": "10.9.9.9", "kind": "powersoft", "user": "", "password": "y"},
                 {"device": "NOT-HERE", "kind": "powersoft", "user": "a", "password": "b"}]
        resolved = logins.resolve(given, model)
        self.assertEqual([r.get("ip") for r in resolved],
                         ["192.168.10.33", "192.168.10.4", "10.9.9.9", None])
        self.assertEqual(logins.credentials(resolved, "powersoft", "192.168.10.33",
                                            "powersoft", "powersoft"), ("admin", "x"))
        # Empty fields take the default; another kind's login does not count.
        self.assertEqual(logins.credentials(resolved, "snmp", "192.168.10.4", "public",
                                            "private"), ("monread", "private"))
        self.assertEqual(logins.credentials(resolved, "powersoft", "10.9.9.9", "powersoft",
                                            "powersoft"), ("powersoft", "y"))
        self.assertEqual(logins.credentials(resolved, "snmp", "192.168.10.33", "public",
                                            "private"), ("public", "private"))


class ExportsTest(unittest.TestCase):
    """File → Export: the network as tables, to CSV and Excel."""

    def setUp(self):
        """The demo map."""
        from dante_mapper import exports
        self.exports = exports
        self.model = topology.build(demo.raw())

    def test_connectcad_cables(self):
        """ConnectCAD's circuit list: three header rows of 22 columns, then a device's
        Primary / Secondary port to its switch port, and the links between switches."""
        groups, rows = self.exports.connectcad_cables(self.model)
        self.assertEqual(len(groups), 22)
        self.assertEqual(rows[1][9:11], ["Src_Dev_Name", "Src_Skt_Name"])
        cables = rows[2:]
        self.assertTrue(cables and all(len(r) == 22 and r[12] == r[20] == "RJ45"
                                       for r in cables))
        self.assertIn("Secondary", {r[10] for r in cables})
        switches = {s["name"] for s in self.model["switches"]}
        self.assertTrue(any(r[9] in switches and r[17] in switches for r in cables))
        self.assertTrue(all(r[17] in switches for r in cables))

    def test_connectcad_devices(self):
        """ConnectCAD: Name, Make, Model and Quantity first; every row with a make and model
        (ConnectCAD skips a row without); both networks' addresses and ports; the switches."""
        headers, rows = self.exports.connectcad_devices(self.model)
        self.assertEqual(headers[:4], ["Name", "Make", "Model", "Quantity"])
        self.assertTrue(all(r[1] and r[2] for r in rows))
        amp = dict(zip(headers, next(r for r in rows if r[0] == "AMP-MAIN-L")))
        self.assertEqual((amp["IP Address"], amp["Switch"], amp["Switch Port"], amp["VLAN"]),
                         ("192.168.10.31", "SW-STAGE", "Port 3", 10))
        self.assertEqual((amp["Secondary IP Address"], amp["Secondary Switch"]),
                         ("172.31.10.31", "SW-STAGE-B"))
        switch = dict(zip(headers, next(r for r in rows if r[0] == "SW-STAGE")))
        self.assertEqual((switch["Make"], switch["Category"]), ("Netgear", "Network Switch"))
        self.assertTrue(all(len(r) == len(headers) for r in rows))
        fill = dict(zip(headers, next(r for r in rows if r[0] == "AMP-FILL")))
        self.assertIn("In 1 ← FOH-CONSOLE FILL", fill["Receives"])
        console = dict(zip(headers, next(r for r in rows if r[0] == "FOH-CONSOLE")))
        self.assertIn("AMP-FILL", console["Sends To"])

    def test_routing_table(self):
        """The routing table lists every receive channel, routed or not, in name and number
        order."""
        headers, rows = self.exports.routing(self.model)
        self.assertEqual(headers[:4], ["Receiver", "Receive Channel", "Transmitter",
                                       "Transmit Channel"])
        by = {(r[0], r[1]): r for r in rows}
        self.assertEqual(by[("AMP-FILL", "In 1")][2:7],
                         ["FOH-CONSOLE", "FILL", "Dante", "Receiver out of flows", "error"])
        self.assertEqual(by[("AMP-FILL", "In 3")][2:6], ["", "", "Dante", "Not subscribed"])
        self.assertEqual(by[("LA12X-SIDEFILL", "Stream in 0")][2:5],
                         ["AVB-STAGEBOX", "Stream out 0", "Milan / AVB"])
        # In name order, channels in number order.
        amp = [r[1] for r in rows if r[0] == "AMP-FILL"]
        self.assertEqual(amp, ["In 1", "In 2", "In 3", "In 4"])

    def test_tables(self):
        """Every table is built, with the right contents, and saves as CSV."""
        tables = dict(self.exports.all_tables(self.model))
        self.assertEqual(list(tables), list(self.exports.TABLES))
        ports = {(r[0], r[1]): r for r in tables["Switch Ports"][1]}
        self.assertEqual(ports[("SW-STAGE", "Port 9")][-1], "Switch: SW-FOH")
        self.assertIn("AMP-FILL", ports[("SW-STAGE", "Port 6")][-1])
        self.assertIn("short", ports[("SW-STAGE", "Port 6")][12])
        vlans = {(r[0], r[1]): r for r in tables["VLANs"][1]}
        self.assertEqual(vlans[("SW-FOH", 10)][3], "DANTE")  # (after Label)
        self.assertEqual(len(tables["Errors"][1]), len(self.model["issues"]))
        csv_text = self.exports.to_csv(*tables["Devices"])
        self.assertTrue(csv_text.startswith("Name,Type,Protocols,Maker,Model,"))

    def test_xlsx(self):
        """The Excel workbook opens as a zip with every sheet, a bold header row and filters."""
        import io
        import xml.etree.ElementTree as ET
        import zipfile
        data = self.exports.to_xlsx(self.exports.all_tables(self.model))
        z = zipfile.ZipFile(io.BytesIO(data))
        ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
        book = ET.fromstring(z.read("xl/workbook.xml"))
        self.assertEqual([s.get("name") for s in book.find("m:sheets", ns)],
                         list(self.exports.TABLES))
        sheet = ET.fromstring(z.read("xl/worksheets/sheet1.xml"))
        rows = sheet.find("m:sheetData", ns)
        first = ["".join(c.itertext()) for c in rows[0]]
        self.assertEqual(first[:2], ["Receiver", "Receive Channel"])
        self.assertEqual(rows[0][0].get("s"), "1")  # the header row's bold style
        cells = {c.get("r"): "".join(c.itertext()) for row in rows for c in row}
        self.assertEqual((cells["A2"], cells["B2"]), ("AMP-FILL", "In 1"))
        self.assertIsNotNone(sheet.find("m:autoFilter", ns))


if __name__ == "__main__":
    unittest.main()


class ArtistFrameTest(unittest.TestCase):
    """An Artist frame's Dante card and its controllers (primary and redundant) are one
    device on the map; with two Riedel Dante devices (two frames), they are left apart."""

    def test_one_frame(self):
        model = topology.build(demo.raw())
        card = next(d for d in model["devices"] if d.get("dante"))
        card["manufacturer"] = "Riedel"
        others = [d for d in model["devices"] if d["kind"] == "other" and not d.get("dante")]
        for c in others[:2]:
            c["model"] = "Artist controller"
        joined = topology.join_devices(model, auto=True)
        frame = next(d for d in joined["devices"] if d["id"] == card["id"])
        self.assertEqual((frame["model"], frame["role"]), ("Artist frame", "Intercom"))
        self.assertEqual(sorted(p["what"] for p in frame["ports"]),
                         ["Controller", "Controller", "Dante"])
        self.assertFalse({c["id"] for c in others[:2]} & {d["id"] for d in joined["devices"]})
        second = next(d for d in model["devices"] if d.get("dante") and d is not card)
        second["manufacturer"] = "Riedel"
        apart = topology.join_devices(model, auto=True)
        self.assertTrue({c["id"] for c in others[:2]} <= {d["id"] for d in apart["devices"]})


class StationInterfacesTest(unittest.TestCase):
    """A device with a MAC a Clear-Com station reports for one of its own interfaces (an
    Arcadia's AES67 port, named by its own mDNS name) is joined to the station."""

    def test_join_by_interface(self):
        model = topology.build(demo.raw_for("comms"))
        station = next(d for d in model["devices"] if d["name"] == "ARCADIA")
        port = next(d for d in model["devices"] if d["kind"] == "other" and d.get("macs")
                    and not d.get("comms"))
        port["host"] = "Station-AES67.local"  # (named: the MAC-block rule skips it)
        station["comms"] = dict(station["comms"], interfaces=[
            {"name": "aes67", "mac": port["macs"][0], "ip": None}])
        joined = topology.join_devices(model, auto=True)
        ids = {d["id"] for d in joined["devices"]}
        self.assertNotIn(port["id"], ids)
        kept = next(d for d in joined["devices"] if port["macs"][0] in d["macs"])
        self.assertEqual(kept["name"], "ARCADIA")

    def test_join_with_failed_read_and_two_stations(self):
        """The AES67 port answered no CCM (a failed read) and the map has another station:
        it is still joined by its MAC, and its failed read is a note, not an issue."""
        model = topology.build(demo.raw_for("comms"))
        station = next(d for d in model["devices"] if d["name"] == "ARCADIA")
        port = next(d for d in model["devices"] if d["kind"] == "other" and d.get("macs")
                    and not d.get("comms"))
        port["host"] = "Station-AES67.local"
        port["comms"] = {"system": "ccm", "error": "timed out"}
        other = next(d for d in model["devices"] if d is not station and d is not port
                     and not d.get("dante"))
        other["comms"] = {"system": "ccm"}  # (a second station, read)
        station["comms"] = dict(station["comms"], interfaces=[
            {"name": "aes67", "mac": port["macs"][0], "ip": None}])
        joined = topology.join_devices(model, auto=True)
        self.assertNotIn(port["id"], {d["id"] for d in joined["devices"]})

    def test_dante_card_on_the_station_port(self):
        """A station's Clear-Com Dante card behind the same switch port (an Arcadia) is joined
        to it, though the map has another station elsewhere."""
        model = {"devices": [
            {"id": "st", "name": "Station", "kind": "other", "macs": ["02:00:00:00:00:10"],
             "comms": {"system": "ccm"}, "attachments": [{"switch": "s1", "if": 7}]},
            {"id": "dn", "name": "CCArcadi-000001", "kind": "dante", "dante": {"x": 1},
             "macs": ["02:00:00:00:01:01"], "comms": {"system": "ccm", "error": "timed out"},
             "attachments": [{"switch": "s1", "if": 7}]},
            {"id": "lq", "name": "Other Station", "kind": "other",
             "macs": ["02:00:00:00:02:01"], "comms": {"system": "ccm"},
             "attachments": [{"switch": "s1", "if": 9}]}]}
        joined = topology.join_devices(model, auto=True)
        self.assertEqual(sorted(d["id"] for d in joined["devices"]), ["dn", "lq"])
        self.assertEqual(next(d for d in joined["devices"] if d["id"] == "dn")["name"],
                         "Station")

    def test_station_with_an_id_name_keeps_the_dante_name(self):
        """A station that calls itself by a hex code keeps its Dante name on the map."""
        model = {"devices": [
            {"id": "st", "name": "ab0123cd", "kind": "other", "macs": ["02:00:00:00:00:10"],
             "comms": {"system": "ccm"}, "attachments": [{"switch": "s1", "if": 7}]},
            {"id": "dn", "name": "CCArcadi-000001", "kind": "dante", "dante": {"x": 1},
             "macs": ["02:00:00:00:01:01"], "comms": {"system": "ccm", "error": "timed out"},
             "attachments": [{"switch": "s1", "if": 7}]}]}
        joined = topology.join_devices(model, auto=True)
        self.assertEqual([d["name"] for d in joined["devices"]], ["CCArcadi-000001"])

    def test_rts_unit_ports(self):
        """An RTS unit's MAC-only ports on its switch port (an RTS MAC, and its Dante MAC with
        the local bit set) are joined to its Dante device; another maker's MAC is not."""
        def dev(i, mac, **kw):
            return dict({"id": i, "name": mac, "kind": "other", "macs": [mac],
                         "attachments": [{"switch": "s1", "if": 8}]}, **kw)
        model = {"devices": [
            dev("odin", "00:1c:44:00:00:16", name="ODIN", kind="dante", dante={"x": 1},
                ips=["10.9.0.20"]),
            dev("local", "02:1c:44:00:00:12"),
            dev("telex", "00:0b:7c:00:00:01"),
            dev("other", "02:00:00:00:00:99")]}
        joined = topology.join_devices(model, auto=True)
        self.assertEqual(sorted(d["id"] for d in joined["devices"]), ["odin", "other"])

    def test_failed_read_on_a_station_port_is_a_note(self):
        model = {"devices": [
            {"id": "a", "name": "Station", "kind": "other", "ips": ["10.9.0.10"],
             "macs": ["02:00:00:00:00:10"]},
            {"id": "b", "name": "Station-AES67", "kind": "other", "ips": ["10.9.1.10"],
             "macs": ["02:00:00:00:00:11"]}]}
        raw = {"comms": {
            "10.9.0.10": {"system": "ccm", "interfaces": [
                {"name": "admin", "mac": "02:00:00:00:00:10", "ip": "10.9.0.10"},
                {"name": "aes67", "mac": "02:00:00:00:00:11", "ip": "10.9.1.10"}]},
            "10.9.1.10": {"system": "ccm", "error": "timed out"}}}
        issues = []
        comms.attach(model, raw, lambda *a, **k: issues.append(a))
        port = model["devices"][1]["comms"]
        self.assertNotIn("error", port)
        self.assertIn("Station's AES67 port", port["note"])
        self.assertFalse([i for i in issues if "not read" in i[1]])


class ArtistNodesTest(unittest.TestCase):
    """An Artist frame's Dante cards (named "...Node-<n>-Bay-<m>") are one device per node
    number; the controllers join when there is one frame, and stay apart with two."""

    def frame_model(self, names):
        model = topology.build(demo.raw())
        cards = [d for d in model["devices"] if d.get("dante")][:len(names)]
        for d, name in zip(cards, names):
            d.update(manufacturer="Riedel", name=name)
        others = [d for d in model["devices"] if d["kind"] == "other" and not d.get("dante")]
        for c in others[:2]:
            c["model"] = "Artist controller"
        return model, cards, others[:2]

    def test_one_frame_two_cards(self):
        model, cards, controllers = self.frame_model(["Artist-Node-1-Bay-6",
                                                      "Artist-Node-1-Bay-4"])
        joined = topology.join_devices(model, auto=True)
        ids = {d["id"] for d in joined["devices"]}
        self.assertIn(cards[1]["id"], ids)  # (bay 4: the one kept)
        self.assertNotIn(cards[0]["id"], ids)
        self.assertFalse({c["id"] for c in controllers} & ids)
        frame = next(d for d in joined["devices"] if d["id"] == cards[1]["id"])
        self.assertEqual(frame["model"], "Artist frame")

    def test_two_frames(self):
        model, cards, controllers = self.frame_model(["Artist-Node-1-Bay-4",
                                                      "Artist-Node-2-Bay-4"])
        joined = topology.join_devices(model, auto=True)
        ids = {d["id"] for d in joined["devices"]}
        self.assertTrue({cards[0]["id"], cards[1]["id"]} <= ids)  # (two frames)
        self.assertTrue({c["id"] for c in controllers} <= ids)  # (which frame: not known)


class MissingMacTest(unittest.TestCase):
    """A named device with no ARP entry (the app does not contact it) is pinged once, and its
    MAC address read from the ARP cache afterwards, so that it can be placed."""

    def test_ping_then_arp(self):
        from dante_mapper import netif
        card = netif.Interface("en5", "10.64.3.130", "255.252.0.0")
        raw = {"arp": {"10.64.3.1": "00:00:5e:00:53:01"},
               "devices": {"d": {"ips": ["10.64.3.1"]}}}
        hosts_ = {"Astral-1.local": {"ips": ["10.66.17.17"]},
                  "far.local": {"ips": ["192.0.2.40"]},  # (not on this computer's subnets)
                  "me.local": {"ips": ["10.64.3.130"]}}
        pinged, lines = [], []
        topology._missing_macs(
            raw, hosts_, [card], None, lambda ip: False, lines.append,
            sweep=pinged.extend,
            read_arp=lambda: {"10.64.3.1": "00:00:5e:00:53:01",
                              "10.66.17.17": "00:00:5e:00:53:33"})
        self.assertEqual(pinged, ["10.66.17.17"])
        self.assertEqual(raw["arp"]["10.66.17.17"], "00:00:5e:00:53:33")
        self.assertIn("pinged: 1, MAC address found: 1", lines[0])

    def test_nothing_missing(self):
        from dante_mapper import netif
        card = netif.Interface("en5", "10.64.3.130", "255.252.0.0")
        raw = {"arp": {"10.64.3.1": "00:00:5e:00:53:01"}, "devices": {}}
        lines = []
        topology._missing_macs(raw, {"a.local": {"ips": ["10.64.3.1"]}}, [card], None,
                               lambda ip: False, lines.append, sweep=self.fail)
        self.assertEqual(lines, [])


class SwappedNameTest(unittest.TestCase):
    def test_host_name_of_another_amp(self):
        """Two amplifiers whose Dante names are swapped: each host name is the other's Dante
        name; a factory host name is not compared."""
        def amp(i, name, host):
            return {"id": "d%d" % i, "kind": "amplifier", "name": name, "host": host}
        devices = [amp(1, "AMP-B1", "ampc1.local"), amp(2, "AMP-C1", "ampb1.local"),
                   amp(3, "AMP-D1", "ampd1.local"), amp(4, "AMP-E1", "powersoft-0a1b2c.local"),
                   {"id": "d5", "kind": "dante", "name": "AMP-F1", "host": "ampd1.local"}]
        issues = []
        topology.swapped_name_issues(devices, issues)
        self.assertEqual([(i["device"], i["text"]) for i in issues], [
            ("d1", "AMP-B1: host name ampc1.local matches the Dante name AMP-C1 (Dante names "
                   "swapped?)"),
            ("d2", "AMP-C1: host name ampb1.local matches the Dante name AMP-B1 (Dante names "
                   "swapped?)")])


class CrowdedPortTest(unittest.TestCase):
    """Several devices on one switch port, no switch or access point among them."""

    def test_crowded_ports(self):
        from dante_mapper import topology

        def dev(n, sw="sw1", port=4, kind="dante", more=()):
            mac = "02:00:00:00:00:%02x" % n
            atts = [{"switch": sw, "if": port}] + [{"switch": s, "if": p} for s, p in more]
            return {"id": "d%d" % n, "name": "DEV-%d" % n, "kind": kind, "macs": [mac],
                    "attachments": atts, "protocols": ["Dante"] if kind == "dante" else []}

        def switches(vlans=None, mode="access"):
            fdb_vlan = {"02:00:00:00:00:%02x" % n: v for n, v in (vlans or {}).items()}
            return [{"id": "sw1", "name": "SW-A", "ports": {"4": {"name": "Port 4", "mode": mode}},
                     "_raw": {"fdb_vlan": fdb_vlan}},
                    {"id": "sw2", "name": "SW-B", "ports": {}, "_raw": {}}]

        def check(devices, sws):
            issues = []
            topology._crowded_ports(sws, devices, issues)
            return [(i["severity"], i["text"]) for i in issues]

        three = [dev(n) for n in (1, 2, 3)]
        self.assertEqual(check(three[:2], switches()), [])  # (two: not crowded)
        self.assertEqual(check(three + [dev(9, kind="network")], switches()), [])  # (an AP)
        phones = [dict(dev(n, kind="host"), macs=["06:11:22:33:44:%02x" % n]) for n in (4, 5)]
        self.assertEqual(check(three[:1] + phones, switches({1: 10, 4: 20})), [])  # (Wi-Fi)
        me = [dict(dev(n), kind="self") for n in (6, 7, 8)]
        self.assertEqual(check(three[:1] + me, switches(mode="trunk")), [])  # (one computer)
        found = check(three, switches())
        self.assertEqual(found[0][0], "info")
        self.assertIn("unmanaged switch", found[0][1])
        found = check(three, switches({1: 10, 2: 20}))
        self.assertEqual(found[0][0], "warning")
        self.assertIn("VLAN 10, 20", found[0][1])
        self.assertIn("trunk port", check(three, switches(mode="trunk"))[0][1])
        found = check(three[:2] + [dev(3, more=[("sw2", 7)])], switches())
        self.assertIn("also on SW-B", found[0][1])
