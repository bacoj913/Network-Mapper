"""The Dante <-> Milan bridge's groundwork: settings, packets on both sides, the checklist."""

import os
import struct
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from dante_mapper import avb, demo, topology  # noqa: E402
from dante_mapper.bridge import (  # noqa: E402
    Bridge, BridgeConfig, BridgeNotReady, aes67, milan, readiness)


class ConfigTest(unittest.TestCase):
    """The bridge's settings."""
    def test_streams_in_eights(self):
        """Channels are grouped into streams of eight, and the settings save and load unchanged."""
        config = BridgeConfig(name="FOH-BRIDGE", to_milan=20, to_dante=8,
                              multicast="239.69.10.1")
        self.assertEqual([s["channels"] for s in config.streams("to_milan")], [8, 8, 4])
        self.assertEqual([s["multicast"] for s in config.streams("to_dante")], ["239.69.10.1"])
        rows = config.channel_map()
        self.assertEqual(len(rows), 28)
        self.assertEqual(rows[9], ("to_milan", 10, "AES67 in 10 (from Dante)",
                                   "Stream out 1, channel 2"))
        self.assertEqual(rows[-1][3], "FOH-BRIDGE 08 (AES67, to Dante)")
        self.assertEqual(config.problems(), [])
        self.assertEqual(BridgeConfig.from_dict(config.to_dict()).to_dict(), config.to_dict())

    def test_problems(self):
        """Bad settings are reported: rate, name, no channels, multicast outside Dante's range."""
        self.assertTrue(BridgeConfig(rate=44100).problems())
        self.assertTrue(BridgeConfig(name="has space").problems())
        self.assertTrue(BridgeConfig(to_milan=0, to_dante=0).problems())
        self.assertTrue(BridgeConfig(multicast="239.1.1.1").problems())  # not Dante's range
        # The last stream's address must stay in the range too.
        self.assertTrue(BridgeConfig(multicast="239.69.255.255", to_dante=16).problems())


class Aes67Test(unittest.TestCase):
    """The Dante side's packets: SDP, SAP and RTP with L24 audio."""
    def test_sdp_round_trip(self):
        """An SDP description has what Dante needs and reads back the same."""
        text = aes67.sdp("NM-BRIDGE 1", "192.168.10.99", "239.69.83.1", 5004, 96000, 8,
                         "00-1d-c1-ff-fe-10-00-10")
        self.assertIn("a=rtpmap:96 L24/96000/8\r\n", text)
        self.assertIn("a=ptime:1\r\n", text)
        self.assertIn("a=framecount:96\r\n", text)  # 1 ms at 96 kHz
        self.assertIn("a=ts-refclk:ptp=IEEE1588-2008:00-1D-C1-FF-FE-10-00-10:0\r\n", text)
        parsed = aes67.parse_sdp(text)
        self.assertEqual((parsed["multicast"], parsed["port"], parsed["encoding"], parsed["rate"],
                          parsed["channels"], parsed["ptime"], parsed["domain"]),
                         ("239.69.83.1", 5004, "L24", 96000, 8, 1.0, 0))

    def test_sap(self):
        """A SAP announcement (and deletion) reads back, with the same hash for the same stream."""
        text = aes67.sdp("X", "10.0.0.5", "239.69.1.1", 5004, 48000, 2, "00-00-00-ff-fe-00-00-01")
        packet = aes67.sap_packet(text, "10.0.0.5")
        self.assertEqual(packet[0], 0x20)  # SAP version 1, IPv4, an announcement
        parsed = aes67.parse_sap(packet)
        self.assertEqual((parsed["origin"], parsed["type"], parsed["sdp"], parsed["delete"]),
                         ("10.0.0.5", "application/sdp", text, False))
        self.assertTrue(aes67.parse_sap(aes67.sap_packet(text, "10.0.0.5", delete=True))
                        ["delete"])
        self.assertEqual(aes67.parse_sap(packet)["hash"], aes67.parse_sap(
            aes67.sap_packet(text, "10.0.0.5"))["hash"])  # the same stream, the same hash

    def test_rtp_l24(self):
        """L24 audio packs into 3 bytes a sample, and RTP's sequence and timestamp wrap round."""
        frames = [[0, 1, -1, 0x7FFFFF, -0x800000, 12345]] * 48
        payload = aes67.l24_pack(frames)
        self.assertEqual(len(payload), 48 * 6 * 3)
        self.assertEqual(payload[3:6], b"\x00\x00\x01")
        self.assertEqual(payload[6:9], b"\xff\xff\xff")
        packet = aes67.rtp_packet(65535, 2 ** 32 + 7, 0xABCDEF01, payload)
        self.assertEqual(packet[:2], b"\x80\x60")  # RTP v2, payload type 96
        parsed = aes67.parse_rtp(packet)
        self.assertEqual((parsed["sequence"], parsed["timestamp"], parsed["ssrc"]),
                         (65535, 7, 0xABCDEF01))
        self.assertEqual(aes67.l24_unpack(parsed["payload"], 6), frames)


class MilanTest(unittest.TestCase):
    """The Milan side's packets: AAF audio, ADP, VLAN-tagged frames."""
    def test_aaf_round_trip(self):
        """An AAF packet has the right header fields and reads back the same."""
        stream = milan.stream_id(milan.entity_id_for("a4:83:e7:00:00:99"), 1)
        self.assertEqual(stream.hex(), "a483e70000990001")
        frames = [[i * 1000 - 3000 for i in range(8)]] * milan.samples_per_packet(48000)
        pdu = milan.aaf_packet(stream, 300, 123456, 48000, frames)
        self.assertEqual(len(frames), 6)  # 6 samples a packet at 48 kHz (class A)
        self.assertEqual(len(pdu), 24 + 6 * 8 * 4)
        self.assertEqual(pdu[0], 0x02)  # AAF
        self.assertEqual(pdu[16], 0x02)  # INT_32BIT
        self.assertEqual(struct.unpack(">H", pdu[17:19])[0], (5 << 12) | 8)  # 48 kHz, 8 ch
        self.assertEqual(pdu[19], 24)
        parsed = milan.parse_aaf(pdu)
        self.assertEqual((parsed["stream"], parsed["sequence"], parsed["timestamp"],
                          parsed["rate"], parsed["channels"], parsed["frames"]),
                         (stream.hex(), 300 & 0xFF, 123456, 48000, 8, frames))
        self.assertEqual(milan.samples_per_packet(96000), 12)

    def test_adp_advertisement(self):
        """The bridge's ADP advertisement reads back as the app reads every entity."""
        config = BridgeConfig(to_milan=16, to_dante=8)
        entity = milan.entity_model(config, "a4:83:e7:00:00:99")
        self.assertEqual((len(entity["stream_outputs"]), len(entity["stream_inputs"])), (2, 1))
        pdu = milan.adp_available(entity["entity_id"], entity["entity_model_id"], 2, 1,
                                  gptp_grandmaster="001122fffe000003", available_index=4)
        parsed = avb.parse_adp(pdu)  # read back as the app reads every entity
        self.assertEqual((parsed["entity_id"], parsed["entity_model_id"],
                          parsed["talker_streams"], parsed["listener_streams"],
                          parsed["gptp_grandmaster"], parsed["available_index"],
                          parsed["valid_time"], parsed["message_type"]),
                         ("a483e7fffe000099", entity["entity_model_id"], 2, 1,
                          "001122fffe000003", 4, 62, avb.ADP_AVAILABLE))
        self.assertTrue(parsed["capabilities"] & avb.CAP_AEM_SUPPORTED)

    def test_vlan_frame(self):
        """Frames go out tagged for AVB class A: VLAN 2, priority 3."""
        frame = milan.vlan_frame(b"\x91\xe0\xf0\x00\x00\x01", b"\xa4\x83\xe7\x00\x00\x99", b"x")
        self.assertEqual(frame[12:18], bytes.fromhex("81006002" + "22f0"))  # VLAN 2, PCP 3


class ReadinessTest(unittest.TestCase):
    """The bridge's checklist against the demo network."""
    def setUp(self):
        """Build the demo map."""
        self.model = topology.build(demo.raw())

    def states(self, results):
        """The checklist as {key: state}."""
        return {c["key"]: c["state"] for c in results}

    def test_demo(self):
        """On the demo, everything that is built is ready, with a warning for TALKBACK's
        44.1 kHz."""
        states = self.states(readiness.checks(BridgeConfig(rate=96000), self.model, True,
                                              raw_ok=True))
        for key in ("changes", "config", "dante", "ptp", "milan", "gptp", "raw"):
            self.assertEqual(states[key], "ok", key)
        self.assertEqual(states["rate"], "warning")  # TALKBACK at 44.1
        self.assertEqual({states[k] for k in ("clocks", "entity", "engine")}, {"todo"})

    def test_locked_and_wrong_rate(self):
        """Not allowed to make changes, no raw Ethernet and a rate the network is not at: all
        blocked."""
        states = self.states(readiness.checks(BridgeConfig(rate=48000), self.model, False,
                                              raw_ok=False))
        self.assertEqual((states["changes"], states["rate"], states["raw"]),
                         ("blocked", "blocked", "blocked"))

    def test_start_refuses(self):
        """Starting the bridge refuses, saying the audio engine is not built yet."""
        with self.assertRaises(BridgeNotReady) as caught:
            Bridge(BridgeConfig(rate=96000)).start(self.model, True)
        self.assertIn("Audio engine", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
