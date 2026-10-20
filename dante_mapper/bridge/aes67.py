"""The bridge's Dante side: AES67, the open standard that Dante devices also support (with AES67
mode turned on in Dante Controller).

    SDP   a stream's description: its multicast address, L24 audio at 48 or 96 kHz, 1 ms
          packets, timed by PTPv2 (RFC 4566, AES67-2018 section 8)
    SAP   how a stream is announced, so Dante Controller lists it: the SDP, sent to
          239.255.255.255 port 9875 every 30 s (RFC 2974)
    RTP   the audio: 24-bit big-endian samples, channels interleaved, in RTP packets (RFC 3550,
          RFC 3190's L24)

These functions build and parse the packets. Sending and receiving them in time, against the
PTP clock, is the audio engine's task (not yet built; see docs/bridge.md).
"""

import ipaddress
import struct
import zlib

SAP_ADDRESS, SAP_PORT = "239.255.255.255", 9875  # where Dante listens for AES67 announcements
SAP_INTERVAL = 30  # seconds between announcements
PAYLOAD_TYPE = 96  # dynamic RTP payload type, described in the SDP
PTIME_MS = 1  # AES67's packet time (and Dante's)


def samples_per_packet(rate, ptime_ms=PTIME_MS):
    """Audio frames in one RTP packet: 48 at 48 kHz with AES67's 1 ms packets."""
    return int(rate * ptime_ms / 1000)


def sdp(name, origin_ip, multicast, port, rate, channels, ptp_clock, domain=0, session_id=None,
        version=1, channel_names=()):
    """A stream's SDP, as an AES67 sender (Dante included) writes it. `ptp_clock` is the PTP
    grandmaster's identity, "00-1D-C1-FF-FE-12-34-56" (the stream's reference clock)."""
    session_id = session_id if session_id is not None else zlib.crc32(name.encode()) & 0x7FFFFFFF
    lines = [
        "v=0",
        "o=- %d %d IN IP4 %s" % (session_id, version, origin_ip),
        "s=%s" % name,
        "c=IN IP4 %s/32" % multicast,
        "t=0 0",
        "a=clock-domain:PTPv2 %d" % domain,
        "m=audio %d RTP/AVP %d" % (port, PAYLOAD_TYPE),
        "c=IN IP4 %s/32" % multicast,
        "a=rtpmap:%d L24/%d/%d" % (PAYLOAD_TYPE, rate, channels),
        "a=sync-time:0",
        "a=framecount:%d" % samples_per_packet(rate),
        "a=ptime:%d" % PTIME_MS,
        "a=mediaclk:direct=0",
        "a=ts-refclk:ptp=IEEE1588-2008:%s:%d" % (ptp_clock.upper(), domain),
        "a=recvonly",
    ]
    if channel_names:
        lines.insert(7, "i=%s" % ", ".join(channel_names))
    return "\r\n".join(lines) + "\r\n"


def parse_sdp(text):
    """What a bridge needs of an SDP: {"name", "origin", "multicast", "port", "encoding",
    "rate", "channels", "ptime", "ptp_clock", "domain"} (None for any field that is missing)."""
    out = dict.fromkeys(("name", "origin", "multicast", "port", "encoding", "rate", "channels",
                         "ptime", "ptp_clock", "domain"))
    for line in text.replace("\r\n", "\n").split("\n"):
        key, _, value = line.partition("=")
        if key == "s":
            out["name"] = value
        elif key == "o":
            parts = value.split()
            out["origin"] = parts[-1] if parts else None
        elif key == "c":
            out["multicast"] = value.split()[-1].split("/")[0]
        elif key == "m" and value.startswith("audio"):
            out["port"] = int(value.split()[1])
        elif key == "a" and value.startswith("rtpmap:"):
            encoding = value.split(None, 1)[1].split("/")
            out["encoding"] = encoding[0]
            out["rate"] = int(encoding[1])
            out["channels"] = int(encoding[2]) if len(encoding) > 2 else 1
        elif key == "a" and value.startswith("ptime:"):
            out["ptime"] = float(value.split(":", 1)[1])
        elif key == "a" and value.startswith("ts-refclk:ptp="):
            parts = value.split("=", 1)[1].split(":")
            out["ptp_clock"] = parts[1] if len(parts) > 1 else None
            out["domain"] = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else None
    return out


def sap_packet(sdp_text, origin_ip, delete=False):
    """An SAP announcement (or deletion) of an SDP. The message ID hash is the SDP's own (the
    same stream, the same hash; a changed stream, a new one)."""
    msg_hash = zlib.crc32(sdp_text.encode()) & 0xFFFF
    flags = 0x20 | (0x04 if delete else 0)  # version 1, IPv4, announce (or delete)
    return (struct.pack(">BBH", flags, 0, msg_hash) +
            ipaddress.IPv4Address(origin_ip).packed + b"application/sdp\x00" +
            sdp_text.encode())


def parse_sap(packet):
    """{"delete", "hash", "origin", "type", "sdp"} of an SAP packet, or None."""
    if len(packet) < 8 or packet[0] >> 5 != 1 or packet[0] & 0x10:  # version 1, IPv4 only
        return None
    auth_len = packet[1] * 4
    body = packet[8 + auth_len:]
    kind, sdp_text = "application/sdp", body
    if not body.startswith(b"v=0"):
        kind_raw, _, sdp_text = body.partition(b"\x00")
        kind = kind_raw.decode(errors="replace")
    return {"delete": bool(packet[0] & 0x04), "hash": struct.unpack(">H", packet[2:4])[0],
            "origin": str(ipaddress.IPv4Address(packet[4:8])), "type": kind,
            "sdp": sdp_text.decode(errors="replace")}


def rtp_packet(sequence, timestamp, ssrc, payload, marker=False, payload_type=PAYLOAD_TYPE):
    """An RTP packet (version 2, no extensions) carrying `payload`; the sequence number and
    timestamp wrap around as RTP's do."""
    # 0x80: RTP version 2, no padding, extension or contributing sources.
    return struct.pack(">BBHII", 0x80, (0x80 if marker else 0) | payload_type,
                       sequence & 0xFFFF, timestamp & 0xFFFFFFFF, ssrc) + payload


def parse_rtp(packet):
    """{"sequence", "timestamp", "ssrc", "payload_type", "marker", "payload"}, or None."""
    if len(packet) < 12 or packet[0] >> 6 != 2:
        return None
    count = packet[0] & 0x0F  # CSRCs
    start = 12 + 4 * count
    if packet[0] & 0x10 and len(packet) >= start + 4:  # a header extension
        start += 4 + 4 * struct.unpack(">H", packet[start + 2:start + 4])[0]
    end = len(packet) - (packet[-1] if packet[0] & 0x20 else 0)  # padding
    _, second, seq, ts, ssrc = struct.unpack(">BBHII", packet[:12])
    return {"sequence": seq, "timestamp": ts, "ssrc": ssrc, "payload_type": second & 0x7F,
            "marker": bool(second & 0x80), "payload": packet[start:end]}


def l24_pack(frames):
    """Frames of samples (each a list of signed 24-bit ints, one per channel) to L24 bytes:
    big-endian, channels interleaved."""
    out = bytearray()
    for frame in frames:
        for sample in frame:
            out += (sample & 0xFFFFFF).to_bytes(3, "big")
    return bytes(out)


def l24_unpack(payload, channels):
    """L24 bytes to frames of signed ints (the reverse of l24_pack)."""
    frames, width = [], 3 * channels
    for start in range(0, len(payload) - width + 1, width):
        frame = []
        for i in range(channels):
            raw = int.from_bytes(payload[start + 3 * i:start + 3 * i + 3], "big")
            frame.append(raw - 0x1000000 if raw & 0x800000 else raw)
        frames.append(frame)
    return frames
