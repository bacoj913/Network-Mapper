"""The bridge's Milan / AVB side: how it will appear on the network, and the packets it will send.

    entity      an ATDECC entity (IEEE 1722.1), named after the bridge, with a talker stream
                for every 8 channels going to Milan and a listener stream for every 8 coming
                from it, in Milan's base format (AAF, 8 channels, 32-bit samples carrying 24
                bits, at 48 or 96 kHz), clocked by gPTP
    ADP         its availability advertisement, sent to 91:e0:f0:01:00:00
    AAF         the audio: IEEE 1722 AAF packets, 6 samples a packet at 48 kHz (12 at 96),
                8000 packets a second (SR class A), each stamped with its presentation time

These functions build and parse the packets. Answering controllers (AECP), accepting connections
(ACMP), reserving bandwidth (MSRP) and sending in time against gPTP are not yet implemented (see
docs/bridge.md); until they are, nothing here is sent, because a partially implemented entity
would confuse Hive and Milan Manager.
"""

import struct

from .. import avb

SUBTYPE_AAF = 0x02
AAF_INT_32BIT = 0x02
NSR = {44100: 4, 48000: 5, 88200: 6, 96000: 7, 176400: 8, 192000: 9}  # nominal sample rate codes
CLASS_A_PACKETS = 8000  # per second
SR_CLASS_A_VLAN, SR_CLASS_A_PCP = 2, 3
MODEL_ID_LOW = 0x4E4D4252  # "NMBR": the bridge's entity model, under its maker's prefix
CAP_CLASS_A = 0x00000100
TALKER_IMPLEMENTED_AUDIO = 0x4001  # implemented, audio source / sink
ADP_VALID_TIME = 62  # seconds (sent in 2 s units)


def samples_per_packet(rate):
    """Audio frames in one AAF packet: class A sends 8000 packets a second (6 at 48 kHz)."""
    return rate // CLASS_A_PACKETS


def entity_id_for(mac):
    """An entity ID derived from the computer's MAC in the usual way: its EUI-64 (fffe inserted
    in the middle)."""
    raw = mac.replace(":", "").replace("-", "").lower()
    return raw[:6] + "fffe" + raw[6:]


def stream_id(entity_id, unique_id):
    """A talker stream's ID: the talker's MAC and the stream's own number."""
    mac = avb.eui64_to_mac(bytes.fromhex(entity_id)).replace(":", "")
    return bytes.fromhex(mac) + struct.pack(">H", unique_id)


def entity_model(config, mac):
    """The ATDECC entity that the bridge will present (as its descriptors will state), as a dict."""
    eid = entity_id_for(mac)
    fmt = "AAF %d ch, 32-bit (24-bit audio), %g kHz" % (8, config.rate / 1000)
    outs = [{"index": s["index"], "name": s["name"], "channels": s["channels"], "format": fmt}
            for s in config.streams("to_milan")]
    ins = [{"index": s["index"], "name": "%s In %d" % (config.name, s["index"] + 1),
            "channels": s["channels"], "format": fmt} for s in config.streams("to_dante")]
    return {
        "entity_id": eid,
        "entity_model_id": "%s%08x" % (eid[:6] + "00", MODEL_ID_LOW),
        "entity_name": config.name, "vendor": "Network Mapper", "model": "Dante–Milan Bridge",
        "configuration": "Bridge", "sample_rate": config.rate,
        "clock": "gPTP (domain 0), media clock from the stream or internal",
        "stream_outputs": outs, "stream_inputs": ins,
    }


def adp_available(entity_id, model_id, talkers, listeners, gptp_grandmaster="0" * 16,
                  available_index=0, domain=0, identify_index=0):
    """The ADP ENTITY_AVAILABLE advertisement (IEEE 1722.1 section 6.2.1)."""
    caps = avb.CAP_AEM_SUPPORTED | avb.CAP_GPTP_SUPPORTED | CAP_CLASS_A | \
        avb.CAP_IDENTIFY_CONTROL_INDEX_VALID
    body = (bytes.fromhex(model_id) + struct.pack(">I", caps) +
            struct.pack(">HHHH", talkers, TALKER_IMPLEMENTED_AUDIO if talkers else 0,
                        listeners, TALKER_IMPLEMENTED_AUDIO if listeners else 0) +
            struct.pack(">II", 0, available_index) + bytes.fromhex(gptp_grandmaster) +
            bytes([domain, 0]) + struct.pack(">HHH", 0, identify_index, 0) + bytes(8) +
            bytes(4))
    return avb.control_header(avb.SUBTYPE_ADP, avb.ADP_AVAILABLE, ADP_VALID_TIME // 2, 56,
                              bytes.fromhex(entity_id)) + body


def aaf_header(stream, sequence, timestamp, rate, channels, samples, bit_depth=24):
    """An AAF PCM stream header (IEEE 1722-2016 section 7.3), for `samples` frames of
    `channels` 32-bit samples. `stream` is the 8-byte stream ID."""
    if rate not in NSR:
        raise ValueError("no AAF code for %d Hz" % rate)
    length = channels * samples * 4
    return (bytes([SUBTYPE_AAF, 0x81, sequence & 0xFF, 0]) + stream +  # sv, tv set
            struct.pack(">I", timestamp & 0xFFFFFFFF) +
            bytes([AAF_INT_32BIT]) +
            struct.pack(">H", (NSR[rate] << 12) | (channels & 0x3FF)) +
            bytes([bit_depth]) + struct.pack(">H", length) + bytes([0x10, 0]))  # sp: sparse


def aaf_packet(stream, sequence, timestamp, rate, frames, bit_depth=24):
    """An AAF packet of `frames` (lists of signed 24-bit samples, one per channel): each
    sample in a 32-bit word, its 24 bits at the top, big-endian."""
    channels = len(frames[0]) if frames else 0
    payload = b"".join(struct.pack(">i", sample << 8) for frame in frames for sample in frame)
    return aaf_header(stream, sequence, timestamp, rate, channels, len(frames), bit_depth) + \
        payload


def parse_aaf(pdu):
    """{"stream", "sequence", "timestamp", "timestamp_valid", "rate", "channels", "bit_depth",
    "frames"} of an AAF packet, or None."""
    if len(pdu) < 24 or pdu[0] != SUBTYPE_AAF or pdu[16] != AAF_INT_32BIT:
        return None
    nsr_channels = struct.unpack(">H", pdu[17:19])[0]
    rate = next((r for r, code in NSR.items() if code == nsr_channels >> 12), None)
    channels = nsr_channels & 0x3FF
    length = struct.unpack(">H", pdu[20:22])[0]
    data = pdu[24:24 + length]
    frames = []
    if channels:
        for start in range(0, len(data) - 4 * channels + 1, 4 * channels):
            frames.append([struct.unpack(">i", data[start + 4 * i:start + 4 * i + 4])[0] >> 8
                           for i in range(channels)])
    return {"stream": pdu[4:12].hex(), "sequence": pdu[2],
            "timestamp": struct.unpack(">I", pdu[12:16])[0],
            "timestamp_valid": bool(pdu[1] & 0x01), "rate": rate, "channels": channels,
            "bit_depth": pdu[19], "frames": frames}


def vlan_frame(dst, src, payload):
    """An AVTP frame as streams travel: 802.1Q tagged for SR class A (VLAN 2, priority 3)."""
    tag = struct.pack(">HH", 0x8100, (SR_CLASS_A_PCP << 13) | SR_CLASS_A_VLAN)
    return dst + src + tag + struct.pack(">H", avb.ETHERTYPE) + payload
