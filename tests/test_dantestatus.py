"""Dante devices' own status reports (dantestatus.py), the monitor's events from them, and the
map's checks against what it measured itself."""

import os
import struct
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from dante_mapper import dantestatus as S, monitor, topology  # noqa: E402

DEVICE_ID = bytes.fromhex("001dc1310004") + b"\x00\x00"


def message(opcode, record_tail, version=0x0100):
    """A status message: header, device id, "Audinate", the record (version, type, fields)."""
    body = b"\x00\x00" + DEVICE_ID + S.MAGIC + struct.pack(">HH", version, opcode) + record_tail
    return struct.pack(">HHH", 0xFFFF, 6 + len(body), 7) + body


def clock_message(servo=3, ports=(9,), preferred=0, revision=0x0100):
    record = bytearray(0x18 + 4 * len(ports))
    struct.pack_into(">HHHH", record, 4, 0, 0, 3, servo)  # (congestion), clock state, servo
    struct.pack_into(">HBB", record, 12, 0, preferred, 0)
    struct.pack_into(">H", record, 0x14, len(ports))
    for i, state in enumerate(ports):
        struct.pack_into(">H", record, 0x18 + 4 * i, state)
    return message(0x0020, bytes(record[4:]), revision)


def configurable(opcode, current, requested, available=(44100, 48000, 96000)):
    record = bytearray(0x18 + 4 * len(available))
    struct.pack_into(">HH", record, 8, 0x18, len(available))
    struct.pack_into(">II", record, 0x0C, current, requested)
    for i, value in enumerate(available):
        struct.pack_into(">I", record, 0x18 + 4 * i, value)
    return message(opcode, bytes(record[4:]))


def interfaces_message(speed=1000, redundancy_flags=3):
    data = bytearray(0x28 + 2 * 28 + 2 + 2 * 24)
    head = message(0x0011, b"")
    data[:len(head)] = head
    struct.pack_into(">H", data, 0x20, 2)
    struct.pack_into(">I", data, 0x24, speed)
    for i, (mode, ip) in enumerate(((1, "10.0.0.5"), (0, "0.0.0.0"))):
        at = 0x28 + 28 * i
        struct.pack_into(">H", data, at, mode)
        data[at + 2:at + 8] = bytes([0, 0x1D, 0xC1, 0x31, 0, 4 + i])
        data[at + 8:at + 12] = bytes(int(x) for x in ip.split("."))
    end = 0x28 + 2 * 28
    struct.pack_into(">HH", data, end - 4, 24, end + 4 - S.RECORD)  # stored configurations
    struct.pack_into(">H", data, end, redundancy_flags)
    struct.pack_into(">HH", data, 2, len(data), 0)
    return bytes(data)


def statistics_message(ports):
    """A statistics message (0x0040): `ports` [(rx errors, tx errors, speed)], one group
    each, its record chosen by a zero status word."""
    body = bytearray(0x40 + 64 * len(ports))
    struct.pack_into(">HH", body, 0, 0x0713, 0x0040)
    struct.pack_into(">H", body, 0x08, len(ports))
    header = 0x0A + 2 * len(ports) + 2
    struct.pack_into(">H", body, 0x0A + 2 * len(ports), header)
    struct.pack_into(">I", body, header + 0x10, 0x3)  # capabilities: rates and errors
    at = header + 0x14
    for i, (rx_errors, tx_errors, speed) in enumerate(ports):
        group, record = at, at + 4
        struct.pack_into(">H", body, 0x0A + 2 * i, group)
        struct.pack_into(">HH", body, group, 1, record)
        struct.pack_into(">IIIIII", body, record, 1000, 2000, tx_errors, rx_errors, 0, speed)
        at = record + 24
    body = bytes(body[:at])
    data = b"\x00\x00" + DEVICE_ID + S.MAGIC + body
    return struct.pack(">HHH", 0xFFFF, 6 + len(data), 7) + data


class ParseTest(unittest.TestCase):

    def test_statistics(self):
        kind, stats = S.parse(statistics_message([(0, 0, 1000), (5, 1, 100)]))
        self.assertEqual(kind, "statistics")
        self.assertTrue(stats["errors_supported"])
        self.assertEqual(stats["ports"][1], {"interface": "secondary", "tx_bps": 8000,
                                             "rx_bps": 16000, "tx_errors": 1, "rx_errors": 5,
                                             "speed": 100})

    def test_clock(self):
        kind, clock = S.parse(clock_message(servo=3, ports=(9, 4), preferred=1))
        self.assertEqual(kind, "clock")
        self.assertEqual((clock["servo_state"], clock["role"], clock["preferred_leader"],
                          clock["ports"], clock["synchronized"]),
                         ("synchronized", "follower", True, ["follower", "listening"], True))
        self.assertFalse(S.parse(clock_message(servo=2))[1]["synchronized"])
        self.assertTrue(S.parse(clock_message(servo=2, ports=(6,)))[1]["synchronized"])

    def test_sample_rate_and_encoding(self):
        kind, rate = S.parse(configurable(0x0080, 48000, 96000))
        self.assertEqual((kind, rate), ("sample_rate", {
            "current": 48000, "requested": 96000, "available": [44100, 48000, 96000]}))
        self.assertEqual(S.parse(configurable(0x0082, 24, 24, (16, 24, 32)))[1]["current"], 24)

    def test_aes67_and_lock(self):
        aes = bytearray(message(0x1007, bytes(8)))
        aes[0x21] = 0x02
        self.assertEqual(S.parse(bytes(aes)), ("aes67", {"current": False, "configured": True}))
        lock = message(0x1009, struct.pack(">IHH", 0, 1, 0) + bytes(12))
        self.assertEqual(S.parse(lock), ("lock", {"locked": True}))

    def test_interfaces(self):
        kind, net = S.parse(interfaces_message(speed=100, redundancy_flags=1))
        self.assertEqual(kind, "interfaces")
        self.assertEqual(net["link_speed"], 100)
        self.assertEqual([(i["interface"], i["mode"], i["ip"]) for i in net["interfaces"]],
                         [("primary", "dhcp", "10.0.0.5"), ("secondary", "dhcp", "0.0.0.0")])
        self.assertEqual((net["redundant"], net["redundant_configured"],
                          net["reboot_required"]), (True, False, True))

    def test_not_status(self):
        self.assertIsNone(S.parse(b"\x27\xff" + bytes(40)))
        self.assertIsNone(S.parse(message(0x7777, bytes(8))))

    def test_requests(self):
        packets = S.status_requests(bytes(6), 1)
        self.assertEqual(len(packets), 6)
        self.assertTrue(all(p[:2] == b"\xff\xff" and p[16:24] == S.MAGIC for p in packets))
        self.assertEqual(S.clock_profile({"revision": 0x0200}), 0x0734)
        self.assertEqual(S.clock_profile(None), 0x073A)


class MonitorTest(unittest.TestCase):

    def test_events(self):
        tracker = monitor.Tracker()
        tracker.know({"devices": [{"id": "d1", "name": "AMP-1", "ips": ["10.0.0.5"]}]})
        tracker.dante_status("10.0.0.5", *S.parse(clock_message(servo=3)))
        tracker.dante_status("10.0.0.5", *S.parse(clock_message(servo=2)))
        tracker.dante_status("10.0.0.5", *S.parse(clock_message(servo=3)))
        tracker.dante_status("10.0.0.5", *S.parse(configurable(0x0080, 48000, 96000)))
        tracker.dante_status("10.0.0.5", *S.parse(interfaces_message(speed=100)))
        texts = [(e["severity"], e["text"]) for e in tracker.events]
        self.assertEqual(texts, [
            ("warning", "Clock not synchronized (synchronizing)"),
            ("ok", "Clock synchronized again"),
            ("warning", "Sample rate change to 96000 waits for a reboot"),
            ("warning", "Linked at 100 Mb/s (the device's report)")])
        self.assertEqual(tracker.status["10.0.0.5"]["sample_rate"]["requested"], 96000)

    def test_port_errors_and_secondary_link(self):
        tracker = monitor.Tracker()
        tracker.know({"devices": [{"id": "d1", "name": "AMP-1", "ips": ["10.0.0.5"]}]})
        tracker.dante_status("10.0.0.5", *S.parse(interfaces_message(redundancy_flags=3)))
        tracker.events.clear()
        for ports in ([(0, 0, 1000), (2, 0, 1000)], [(4, 0, 1000), (2, 0, 0)],
                      [(4, 0, 1000), (2, 0, 1000)]):
            tracker.dante_status("10.0.0.5", *S.parse(statistics_message(ports)))
        self.assertEqual([e["text"] for e in tracker.events], [
            "4 new receive errors on its primary port (4 since it started)",
            "Secondary link down (the device's report)",
            "Secondary link up again (1000 Mb/s)"])


class AskTest(unittest.TestCase):
    """Asking devices for their status: statistics every second, everything every 30 s."""

    def test_rounds(self):
        sent = []

        class Sock:
            def sendto(self, packet, address):
                sent.append((packet, address))

            def close(self):
                pass
        mon = monitor.Monitor()
        mon._macs = {"10.0.0.5": (bytes(6), float("inf"))}
        old = monitor.netif.udp_socket
        monitor.netif.udp_socket = lambda ip, *a: Sock()
        try:
            mon._ask_status(["10.0.0.5"], statistics_only=True)
            self.assertEqual(len(sent), 1)
            self.assertEqual(sent[0][0][26:28], b"\x00\x41")  # the statistics request
            self.assertEqual(sent[0][1], ("10.0.0.5", 8700))
            sent.clear()
            mon._ask_status(["10.0.0.5"])
            self.assertEqual(len(sent), 6)
        finally:
            monitor.netif.udp_socket = old
        self.assertEqual(monitor.STATISTICS_SECONDS, 1.0)


class MapTest(unittest.TestCase):

    def test_both_sources(self):
        devices = [
            {"id": "d1", "name": "AMP-1", "ips": ["10.0.0.5"], "dante": True, "clock": None,
             "sample_rate": None, "attachments": [{"port": "Port 3", "speed": 1000}]},
            {"id": "d2", "name": "AMP-2", "ips": ["10.0.0.6"], "dante": True,
             "clock": {"role": "leader"}, "sample_rate": 48000, "attachments": []}]
        raw = {"dante_status": {
            "10.0.0.5": {"clock": S.parse(clock_message(servo=2, ports=(6,)))[1],
                         "interfaces": S.parse(interfaces_message(speed=100))[1],
                         "encoding": {"current": 24, "requested": 24, "available": []},
                         "lock": {"locked": True}},
            "10.0.0.6": {"clock": S.parse(clock_message(servo=3, ports=(9,)))[1]}}}
        issues = []
        topology._dante_status(devices, raw, issues)
        texts = [i["text"] for i in issues]
        self.assertIn("AMP-1: reports itself clock leader; the leader heard on the network is "
                      "AMP-2", texts)
        self.assertIn("AMP-1: reports a 100 Mb/s link; its switch port (Port 3) shows "
                      "1000 Mb/s", texts)
        self.assertIn("AMP-2: PTP shows it as clock leader, but it reports clock follower",
                      texts)
        self.assertTrue(any("locked by Dante Domain Manager" in t for t in texts))
        raw["dante_status"]["10.0.0.6"]["statistics"] = S.parse(
            statistics_message([(3, 0, 1000)]))[1]
        issues = []
        topology._dante_status(devices, raw, issues)
        self.assertIn("AMP-2: 3 receive errors on its primary port since it started (cable or "
                      "switch port?)", [i["text"] for i in issues])
        self.assertEqual(devices[1]["port_errors"], {"primary": 3})
        self.assertEqual((devices[0]["encoding"], devices[0]["clock_reported"],
                          devices[0]["ddm_locked"]), (24, "leader", True))
        self.assertIsNone(devices[0]["clock"])  # (PTP's view, kept apart from the report)


if __name__ == "__main__":
    unittest.main()
