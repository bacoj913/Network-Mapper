"""Changing a Dante device's settings (dantesettings.py): the packets, and a simulated device."""

import os
import socket
import struct
import sys
import threading
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from dante_mapper import arc, dantesettings as DS  # noqa: E402

MAC = bytes.fromhex("aabbccddeeff")


class PacketTest(unittest.TestCase):
    """Each request, field by field."""

    def test_sample_rate_and_encoding(self):
        packet = DS.sample_rate_request(48000, 1)
        self.assertEqual(packet.hex(), "ffff00280001" "0000" "5254000000000000"
                         + b"Audinate".hex() + "0727" "0081" "00000064" "00000001" "0000bb80")
        self.assertEqual(DS.encoding_request(24, 2)[-14:].hex(),
                         "0083" "00000064" "00000001" "00000018")
        for bad in (lambda: DS.sample_rate_request(47000, 1),
                    lambda: DS.encoding_request(20, 1)):
            with self.assertRaises(DS.SettingsError):
                bad()

    def test_settings_packets_carry_this_computers_mac(self):
        packet = DS.reboot_request(MAC, 3)
        self.assertEqual(packet[:6].hex(), "ffff%04x0003" % len(packet))
        self.assertEqual(packet[8:16], MAC + b"\x00\x00")
        self.assertEqual(packet[16:26], b"Audinate\x07\x3a")
        self.assertEqual(packet[26:].hex(), "0090" "00000064" "0001" "0000")
        self.assertEqual(DS.aes67_request(True, MAC, 4)[24:].hex(),
                         "0734" "100600000064" "0001" "0001")
        self.assertEqual(DS.redundancy_request(False, MAC, 5)[26:].hex(),
                         "0013" "00000064" "00000000" "0001" "0000")

    def test_address(self):
        static = {"ip": "10.0.0.5", "netmask": "255.255.255.0", "gateway": "10.0.0.1",
                  "dns": ""}
        packet = DS.address_request(MAC, 6, "secondary", static)
        tail = packet[26:]
        self.assertEqual(tail[:12].hex(), "0013" "00000064" "011c" "0f10" "0000")
        self.assertEqual(tail[12:16].hex(), "0000" "0001")  # (padding) interface 1
        self.assertEqual(tail[16:18].hex(), "0002")  # static
        self.assertEqual(tail[18:34], bytes([10, 0, 0, 5, 255, 255, 255, 0, 0, 0, 0, 0,
                                             10, 0, 0, 1]))
        dhcp = DS.address_request(MAC, 7)[26:]
        self.assertEqual(dhcp[8:10].hex(), "0010")
        self.assertEqual(dhcp[14:16].hex(), "0000")
        self.assertEqual(len(dhcp), len(tail))
        with self.assertRaises(DS.SettingsError):
            DS.address_request(MAC, 8, static={"ip": "10.0.0.300", "netmask": "255.0.0.0"})

    def test_names(self):
        self.assertEqual(DS.set_name_request("AMP-1", 2).hex(),
                         "28090010" "0002" "1001" "0000" + b"AMP-1\x00".hex())
        self.assertEqual(DS.set_name_request("", 2).hex(), "27ff000a000210010000")
        for bad in ("-AMP", "AMP-", "AMP 1", "x" * 32, ""):
            with self.assertRaises(DS.SettingsError):
                DS.check_name(bad)
        self.assertEqual(DS.channel_name_request("rx", 3, "Kick", 3, DS.PROTOCOL_2809).hex(),
                         "2809001f" "0003" "3401" "0000" "000000000000" "0600" "0101" "0003"
                         "0003" "001a" + b"Kick\x00".hex())
        self.assertEqual(DS.channel_name_request("tx", 2, "Out_2", 4, 0x2729).hex(),
                         "2729001e" "0004" "2013" "000002010000" "0002" "0018" "000000000000"
                         + b"Out_2\x00".hex())
        self.assertEqual(DS.channel_name_request("rx", 5, "", 5).hex(),
                         "27ff0014" "0005" "3001" "000002010005" "0014" "00000000")

    def test_latency_and_preferred_leader(self):
        packet = DS.set_latency_request(1, 5)
        self.assertEqual(packet[:8].hex(), "27ff0028" "0005" "1101")
        self.assertEqual(packet[8:10] + packet[10:32], b"\x00\x00" + DS.LATENCY_PREAMBLE)
        self.assertEqual(packet[32:].hex(), "000f4240" * 2)
        leader = DS.preferred_leader_request(True, MAC, 9)
        self.assertEqual(len(leader), 6 + 2 + 8 + 8 + 68)
        record = leader[24:]
        self.assertEqual(record[:12].hex(), "073a" "0021" "00000064" "0002" "0000")
        self.assertEqual(record[12], 1)

    def test_parse_settings(self):
        values = [(DS.INFO_SAMPLE_RATE, 48000), (DS.INFO_CONFIGURED_LATENCY, 1_000_000),
                  (DS.INFO_MIN_LATENCY, 250_000), (DS.INFO_MAX_LATENCY, 5_000_000)]
        records = b""
        data = b""
        start = arc.HEADER_SIZE + 2 + 4 * len(values)
        for i, (code, value) in enumerate(values):
            records += struct.pack(">HH", code, start + 4 * i)
            data += struct.pack(">I", value)
        body = bytes([len(values), len(values)]) + records + data
        response = struct.pack(">HHHHH", 0x27FF, 10 + len(body), 1, DS.OPCODE_SETTINGS,
                               1) + body
        self.assertEqual(DS.parse_settings(response), {
            "sample_rate": 48000, "latency_ms": 1.0, "min_latency_ms": 0.25,
            "max_latency_ms": 5.0})

    def test_name_protocol(self):
        def answer(protocol, result):
            return struct.pack(">HHHHH", protocol, 10, 1, DS.OPCODE_RX_STATUS, result)
        self.assertEqual(DS.name_protocol(answer(0x2809, 1)), 0x2809)
        self.assertEqual(DS.name_protocol(answer(0x2809, 0x0030)), DS.PROTOCOL_2729)
        self.assertEqual(DS.name_protocol(None), DS.PROTOCOL_DEFAULT)
        request = DS.channel_status_request("rx", 1)
        self.assertEqual(request[:8].hex(), "2809" "0022" "0001" "3400")
        self.assertEqual(request[8:].hex(), "0000" "000000000000" "0001" "0001" "0001" "0000"
                         "00000000" "830283060310")


class FakeDevice:
    """Answers ARC (rename, channel names, settings, latency) and records settings packets."""

    def __init__(self, modern=False):
        self.modern = modern
        self.arc = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.arc.bind(("127.0.0.1", 0))
        self.settings = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.settings.bind(("127.0.0.1", 0))
        self.requests, self.packets = [], []
        for target in (self._arc, self._settings):
            threading.Thread(target=target, daemon=True).start()

    def _arc(self):
        while True:
            try:
                data, addr = self.arc.recvfrom(2048)
            except OSError:
                return
            protocol, _, mid, opcode = struct.unpack(">HHHH", data[:8])
            self.requests.append((protocol, opcode, data[8:]))
            body = b""
            result = 1
            if opcode in (DS.OPCODE_RX_STATUS, DS.OPCODE_TX_STATUS):
                result = 1 if self.modern else 0x0030
                protocol = 0x2809
            elif opcode == DS.OPCODE_SETTINGS:
                start = arc.HEADER_SIZE + 2 + 4
                body = bytes([1, 1]) + struct.pack(">HHI", DS.INFO_SAMPLE_RATE, start, 96000)
            self.arc.sendto(struct.pack(">HHHHH", protocol, 10 + len(body), mid, opcode, result)
                            + body, addr)

    def _settings(self):
        while True:
            try:
                data, _ = self.settings.recvfrom(2048)
            except OSError:
                return
            self.packets.append(data)

    def client(self):
        return DS.DeviceSettings("127.0.0.1", mac=MAC, timeout=0.5,
                                 arc_port=self.arc.getsockname()[1],
                                 settings_port=self.settings.getsockname()[1])

    def close(self):
        self.arc.close()
        self.settings.close()


class DeviceTest(unittest.TestCase):
    """DeviceSettings against a simulated device."""

    def _wait(self, test):
        import time
        end = time.time() + 2
        while time.time() < end and not test():
            time.sleep(0.01)

    def test_settings_round_trip(self):
        device = FakeDevice()
        self.addCleanup(device.close)
        settings = device.client()
        self.assertEqual(settings.read(), {"sample_rate": 96000})
        settings.rename("AMP-2")
        settings.rename_channel("tx", 1, "Out1")
        settings.rename_channel("rx", 2, "In_Left")
        settings.set_latency(2)
        opcodes = [(p, o) for p, o, _ in device.requests]
        self.assertIn((0x2809, DS.OPCODE_SET_NAME), opcodes)
        # An older device: its channel names in 0x2729 (asked once per kind).
        self.assertIn((0x2729, DS.OPCODE_TX_NAME), opcodes)
        self.assertIn((0x2729, DS.OPCODE_RX_NAME), opcodes)
        self.assertEqual(opcodes.count((0x2809, DS.OPCODE_RX_STATUS)), 1)
        self.assertIn((0x27FF, DS.OPCODE_SETTINGS_SET), opcodes)
        settings.set_sample_rate(44100)
        settings.reboot()
        self._wait(lambda: len(device.packets) == 2)
        self.assertEqual(device.packets[0][-4:], struct.pack(">I", 44100))
        self.assertEqual(device.packets[1][8:14], MAC)

    def test_modern_receive_names(self):
        device = FakeDevice(modern=True)
        self.addCleanup(device.close)
        device.client().rename_channel("rx", 4, "Vox")
        self.assertIn((0x2809, DS.OPCODE_RX_NAME_2809),
                      [(p, o) for p, o, _ in device.requests])

    def test_refused(self):
        settings = DS.DeviceSettings("127.0.0.1", mac=MAC, timeout=0.1, arc_port=9)
        settings.client.retries = 0
        with self.assertRaises(DS.SettingsError):
            settings.set_latency(1)


if __name__ == "__main__":
    unittest.main()
