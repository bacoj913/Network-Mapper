"""Find the Dante clock leader by listening to PTP.

Dante devices clock with PTP version 1 (IEEE 1588-2002) on 224.0.1.129, UDP 319 (event) and
320 (general). The leader multicasts Sync messages; each follower sends Delay_Req. Both carry the
sender's UUID, which is its MAC address. Dante with AES67, and Dante Domain Manager setups, also
use PTP version 2, where the leader sends Announce messages with its 8-byte clock identity.

Binding ports 319 and 320 needs root (or CAP_NET_BIND_SERVICE) on Linux and macOS, and fails if
a PTP daemon already holds them.
"""

import select
import socket
import struct
import time

PTP_GROUP = "224.0.1.129"
PTP_PORTS = (319, 320)

V1_SYNC = 0
V1_DELAY_REQ = 1
V1_FOLLOW_UP = 2
V2_ANNOUNCE = 0xB
V2_SYNC = 0x0


def mac_str(raw):
    return ":".join("%02x" % b for b in raw)


def clock_identity_to_mac(identity):
    """EUI-64 clock identity (8 bytes) to a MAC if it was made from one (ff:fe in the middle)."""
    if len(identity) == 8 and identity[3:5] == b"\xff\xfe":
        return mac_str(identity[:3] + identity[5:])
    return None


def parse(packet):
    """Describe a PTP packet as a dict, or None if it isn't one we understand."""
    if len(packet) < 34:
        return None
    version = packet[1] & 0x0F
    if packet[0] == 0 and version == 1 and len(packet) >= 40:
        subdomain = packet[4:20].split(b"\x00", 1)[0].decode("ascii", "replace")
        control = packet[32]
        msg = {
            "version": 1,
            "subdomain": subdomain,
            "control": control,
            "source": mac_str(packet[22:28]),
        }
        if control == V1_SYNC and len(packet) >= 124:
            msg.update({
                "grandmaster": mac_str(packet[54:60]),
                "stratum": packet[67],
                "clock_identifier": packet[68:72].split(b"\x00", 1)[0].decode("ascii", "replace"),
                "preferred": bool(packet[77]),
                "boundary": bool(packet[79]),
                "steps_removed": struct.unpack(">H", packet[90:92])[0],
                "parent": mac_str(packet[102:108]),
                "sync_interval": struct.unpack(">b", packet[83:84])[0],
            })
        return msg
    if version == 2:
        message_type = packet[0] & 0x0F
        msg = {
            "version": 2,
            "domain": packet[4],
            "message_type": message_type,
            "source_identity": packet[20:28].hex(),
            "source": clock_identity_to_mac(packet[20:28]),
        }
        if message_type == V2_ANNOUNCE and len(packet) >= 64:
            gm = packet[53:61]
            msg.update({
                "grandmaster_identity": gm.hex(),
                "grandmaster": clock_identity_to_mac(gm),
                "priority1": packet[47],
                "clock_class": packet[48],
                "priority2": packet[52],
                "steps_removed": struct.unpack(">H", packet[61:63])[0],
            })
        return msg
    return None


class ClockMap:
    """What was heard: leaders per (version, domain), and every clock that took part."""

    def __init__(self):
        self.leaders = {}  # key -> info
        self.followers = {}  # mac/identity -> {"domain": .., "version": ..}

    def add(self, msg, source_ip=None):
        if msg is None:
            return
        if msg["version"] == 1:
            key = "v1:" + (msg["subdomain"] or "_DFLT")
            if msg["control"] == V1_SYNC and "grandmaster" in msg:
                leader = self.leaders.setdefault(key + ":" + msg["source"], {
                    "version": 1, "domain": msg["subdomain"], "mac": msg["source"], "ip": source_ip,
                })
                leader.update({
                    "grandmaster": msg["grandmaster"],
                    "boundary": msg["boundary"],
                    "preferred": msg["preferred"],
                    "stratum": msg["stratum"],
                    "steps_removed": msg["steps_removed"],
                })
            elif msg["control"] == V1_DELAY_REQ:
                self.followers[msg["source"]] = {"version": 1, "domain": msg["subdomain"],
                                                 "ip": source_ip}
        elif msg["version"] == 2:
            key = "v2:%d" % msg["domain"]
            if msg["message_type"] == V2_ANNOUNCE and "grandmaster_identity" in msg:
                leader = self.leaders.setdefault(key + ":" + msg["source_identity"], {
                    "version": 2, "domain": msg["domain"], "mac": msg["source"],
                    "identity": msg["source_identity"], "ip": source_ip,
                })
                leader.update({
                    "grandmaster": msg["grandmaster"],
                    "grandmaster_identity": msg["grandmaster_identity"],
                    "priority1": msg["priority1"],
                    "priority2": msg["priority2"],
                    "clock_class": msg["clock_class"],
                    "steps_removed": msg["steps_removed"],
                })
            elif msg["message_type"] == 1 and msg["source"]:  # Delay_Req
                self.followers[msg["source"]] = {"version": 2, "domain": msg["domain"],
                                                 "ip": source_ip}

    def summary(self):
        return {"leaders": list(self.leaders.values()), "followers": self.followers}


def listen(duration=3.0, interface_ip=None, log=None):
    """Listen to PTP for `duration` seconds. Returns ClockMap.summary(), plus "error" if the
    ports couldn't be opened."""
    clocks = ClockMap()
    socks = []
    errors = []
    for port in PTP_PORTS:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
            except OSError:
                pass
        try:
            sock.bind(("", port))
            mreq = socket.inet_aton(PTP_GROUP) + socket.inet_aton(interface_ip or "0.0.0.0")
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
        except OSError as err:
            errors.append("PTP port %d: %s" % (port, err))
            sock.close()
            continue
        socks.append(sock)
    deadline = time.monotonic() + duration
    try:
        while socks:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            ready, _, _ = select.select(socks, [], [], remaining)
            for sock in ready:
                try:
                    data, (source, _) = sock.recvfrom(2048)
                except OSError:
                    continue
                clocks.add(parse(data), source)
    finally:
        for sock in socks:
            sock.close()
    result = clocks.summary()
    if errors:
        result["error"] = "; ".join(errors)
        if log:
            log(result["error"] + " (clock leader detection needs root)")
    return result
