"""What Dante devices report about themselves on their status multicast (224.0.0.231:8702, the
group the monitor already listens to): their clock, network interfaces, sample rate and
encoding (current, and waiting for a reboot), AES67, and a Dante Domain Manager lock. Devices
send these when something changes and when asked (status_requests).

Layouts from the public-domain network-audio-controller project (netaudio-core). A status
message is a settings packet (protocol 0xffff, dantesettings.settings_packet) from the device:

    0      ffff, length, sequence, process
    8      the device's id (its MAC and two bytes)
    16     "Audinate"
    24     record: version (2), then the message type at 26, then its fields

    0x0020  clock: clock state, servo state, source, preferred leader, stratum, and each
            interface's PTP state (leader, follower, listening, faulty, ...)
    0x0011  interfaces: link speed, each interface's address (DHCP or static), redundancy, and
            whether a change waits for a reboot
    0x0080  sample rate; 0x0082 encoding: current, requested (after a reboot), available
    0x0040  statistics: each interface's transmit and receive rate, transmit and receive error
            counts (since the device started) and link speed
    0x1007  AES67: current, configured
    0x1009  lock: locked by Dante Domain Manager

parse() returns (kind, values) for any of these, or None.

Dante heartbeats (224.0.0.233:8708, sent by every device continuously) carry the same
interface counters without being asked: parse_heartbeat() reads them (record type 0x8000:
each interface's transmit and receive rate and error counts; no link speed).
"""

import ipaddress
import struct

from . import dantesettings as DS

MAGIC = b"Audinate"
RECORD = 24  # where a status message's record starts
KIND_CLOCK = "clock"
KIND_INTERFACES = "interfaces"
KIND_SAMPLE_RATE = "sample_rate"
KIND_ENCODING = "encoding"
KIND_AES67 = "aes67"
KIND_LOCK = "lock"
KIND_STATISTICS = "statistics"
OPCODES = {0x0020: KIND_CLOCK, 0x0011: KIND_INTERFACES, 0x0080: KIND_SAMPLE_RATE,
           0x0082: KIND_ENCODING, 0x1007: KIND_AES67, 0x1009: KIND_LOCK,
           0x0040: KIND_STATISTICS}

CLOCK_STATES = ("none", "passive", "undisciplined", "disciplined")
SERVO_STATES = ("faulty", "reset", "synchronizing", "synchronized", "unknown", "delay reset",
                "none")
PORT_STATES = ("startup", "initializing", "faulty", "disabled", "listening", "pre-leader",
               "leader", "passive", "uncalibrated", "follower", "passive")
SOURCES = {0: "internal", 1: "external word clock", 2: "AES"}


def _u16(data, at):
    return struct.unpack_from(">H", data, at)[0]


def _u32(data, at):
    return struct.unpack_from(">I", data, at)[0]


def _ip(data, at):
    return str(ipaddress.IPv4Address(data[at:at + 4]))


def _label(values, code):
    return values[code] if 0 <= code < len(values) else None


def opcode(data):
    """A status message's type, or None if `data` is not one."""
    if len(data) < 28 or _u16(data, 0) != 0xFFFF or _u16(data, 2) != len(data) or \
            data[16:24] != MAGIC:
        return None
    return _u16(data, 26)


def parse(data):
    """(kind, values) for a status message (see the module docstring), or None."""
    kind = OPCODES.get(opcode(data))
    if kind is None:
        return None
    try:
        values = PARSERS[kind](data)
    except (struct.error, IndexError, ValueError):
        return None
    return (kind, values) if values is not None else None


def parse_clock(data):
    """{"revision", "clock_state", "servo_state", "source", "preferred_leader", "stratum",
    "ports": [port state], "role": "leader" / "follower" / None, "synchronized"}."""
    r = data[RECORD:]
    revision = _u16(r, 0)
    out = {"revision": revision, "clock_state": _label(CLOCK_STATES, _u16(r, 8)),
           "servo_state": _label(SERVO_STATES, _u16(r, 10)),
           "source": SOURCES.get(_u16(r, 12)), "preferred_leader": {0: False, 1: True}.get(r[14]),
           "stratum": r[15], "ports": [], "role": None}
    if revision == 0x0100 or revision >= 0x0200:
        count_at, ports_at = (0x14, 0x18) if revision == 0x0100 else (0x2C, 0x30)
        count = _u16(r, count_at)
        for i in range(min(count, 8)):
            out["ports"].append(_label(PORT_STATES, _u16(r, ports_at + 4 * i)))
        first = out["ports"][0] if out["ports"] else None
        out["role"] = "leader" if first == "leader" else "follower" if first == "follower" \
            else None
    out["synchronized"] = out["servo_state"] == "synchronized" or out["role"] == "leader"
    return out


def parse_interfaces(data):
    """{"link_speed" (Mb/s), "interfaces": [{"interface", "mode", "mac", "ip", "netmask"}],
    "redundant", "redundant_configured", "reboot_required"}."""
    count = _u16(data, 0x20)
    if not 1 <= count <= 8:
        return None
    out = {"link_speed": _u32(data, 0x24), "interfaces": [], "redundant": None,
           "redundant_configured": None, "reboot_required": False}
    offset = 0x28
    fixed = True
    for index in range(count):
        mode_value = _u16(data, offset)
        known = mode_value <= 3
        if (index, mode_value) in ((1, 0),) or mode_value == 1:
            mode = "dhcp"
        elif mode_value == 3 or (index, mode_value) == (1, 2):
            mode = "static"
        else:
            mode = "unknown"
        mac = ":".join("%02x" % b for b in data[offset + 2:offset + 8])
        out["interfaces"].append({
            "interface": ("primary", "secondary")[index] if index < 2 else str(index + 1),
            "mode": mode, "mac": mac, "ip": _ip(data, offset + 8),
            "netmask": _ip(data, offset + 12)})
        offset += 28 if known else 20
        fixed &= known
    if fixed and len(data) > offset + 2:
        flags = _u16(data, offset)
        if not flags & ~3:
            out["redundant"] = bool(flags & 1)
            out["redundant_configured"] = bool(flags & 2)
            out["reboot_required"] = out["redundant"] != out["redundant_configured"]
        # Each interface's configuration as stored (applied at the next reboot).
        size, pointer = _u16(data, offset - 4), _u16(data, offset - 2)
        if size == 24 and pointer + RECORD == offset + 4:
            for i, entry in enumerate(out["interfaces"]):
                at = RECORD + pointer + i * size
                if at + 20 > len(data):
                    break
                stored = _u16(data, at)
                if stored == 0x0004 and entry["mode"] != "dhcp":
                    out["reboot_required"] = entry["pending"] = True
                elif stored == 0x0006 and (entry["mode"] != "static" or
                                           _ip(data, at + 4) != entry["ip"]):
                    out["reboot_required"] = entry["pending"] = True
    return out


def parse_configurable(data):
    """{"current", "requested", "available"}: sample rate or encoding."""
    body = data[RECORD:]
    vector_at, vector_count = _u16(body, 0x08), _u16(body, 0x0A)
    available = []
    if vector_count and vector_at % 4 == 0 and vector_at >= 0x18:
        for i in range(min(vector_count, 32)):
            available.append(_u32(body, vector_at + 4 * i))
    return {"current": _u32(body, 0x0C), "requested": _u32(body, 0x10),
            "available": available}


def parse_aes67(data):
    """{"current", "configured"} (configured differs until a reboot)."""
    if len(data) <= 0x21 or data[0x21] > 3:
        return None
    return {"current": bool(data[0x21] & 1), "configured": bool(data[0x21] & 2)}


def parse_lock(data):
    """{"locked": True / False}."""
    record = data[RECORD:]
    if len(record) < 24:
        return None
    state = _u16(record, 8)
    return {"locked": {0: False, 1: True}.get(state)}


def parse_statistics(data):
    """{"errors_supported", "ports": [{"interface", "tx_bps", "rx_bps", "tx_errors",
    "rx_errors", "speed"}]}: one entry per interface (primary, then secondary). Error counts
    run from the device's start; rates are bits per second; speed in Mb/s (0: no link)."""
    body = data[RECORD:]
    version = _u16(body, 0)
    groups = _u16(body, 0x08)
    if not 1 <= groups <= 8:
        return None
    pointers = [_u16(body, 0x0A + 2 * i) for i in range(groups)]
    header = _u16(body, 0x0A + 2 * groups)
    mask = _u32(body, header + 0x10) if version >= 0x0713 else 0x3
    ports = []
    for index, pointer in enumerate(pointers):
        count = _u16(body, pointer)
        if not 0 < count <= 16:
            continue
        chosen = None
        for i in range(count):
            at = _u16(body, pointer + 2 + 2 * i)
            if at + 24 > len(body):
                return None
            if _u32(body, at + 16) & 0xFFFF0000 == 0:
                chosen = at
                break
        if chosen is None:
            continue
        ports.append({"interface": ("primary", "secondary")[index] if index < 2 else
                      str(index + 1),
                      "tx_bps": _u32(body, chosen) * 8, "rx_bps": _u32(body, chosen + 4) * 8,
                      "tx_errors": _u32(body, chosen + 8), "rx_errors": _u32(body, chosen + 12),
                      "speed": _u32(body, chosen + 20)})
    return {"errors_supported": bool(mask & 2), "ports": ports}


PARSERS = {KIND_CLOCK: parse_clock, KIND_INTERFACES: parse_interfaces,
           KIND_SAMPLE_RATE: parse_configurable, KIND_ENCODING: parse_configurable,
           KIND_AES67: parse_aes67, KIND_LOCK: parse_lock, KIND_STATISTICS: parse_statistics}


# --- asking a device for its status -----------------------------------------------------

def status_requests(mac, first_id=1, clock_profile=0x073A):
    """The requests (to UDP 8700) that make a device send each kind of status, from this
    computer (`mac`: its MAC on the card that reaches the device)."""
    ids = iter(range(first_id, first_id + 16))
    system = DS.SUFFIX_SYSTEM
    out = [
        DS.settings_packet(next(ids), mac, system, struct.pack(">HIII", 0x0081, 100, 0, 0)),
        DS.settings_packet(next(ids), mac, system, struct.pack(">HIII", 0x0083, 100, 0, 0)),
        DS.settings_packet(next(ids), mac, system,
                           bytes([0x10, 0x06, 0, 0, 0, 0x64]) + bytes(4)),
        DS.settings_packet(next(ids), mac, system, struct.pack(">HI", 0x0013, 100) + bytes(8)),
        statistics_request(mac, next(ids)),
    ]
    record = bytearray(40 if clock_profile == 0x0734 else 68)
    struct.pack_into(">HHI", record, 0, clock_profile, 0x0021, 100)  # (no fields set: a query)
    body = b"\x00\x00" + bytes(mac)[:6] + b"\x00\x00" + MAGIC + bytes(record)
    out.append(struct.pack(">HHH", 0xFFFF, 6 + len(body), next(ids)) + body)
    return out


HEARTBEAT_PROTOCOL = 0xFFFE
HEARTBEAT_HEADER = 0x20
TRAFFIC_RECORD = 0x8000


def parse_heartbeat(data):
    """{"ports": [{"interface", "tx_bps", "rx_bps", "tx_errors", "rx_errors"}]} from a Dante
    heartbeat's interface traffic record, or None (no such record)."""
    if len(data) < HEARTBEAT_HEADER or _u16(data, 0) != HEARTBEAT_PROTOCOL or \
            _u16(data, 2) != len(data):
        return None
    offset = HEARTBEAT_HEADER
    while offset + 4 <= len(data):
        length = _u16(data, offset)
        if length < 4 or length % 4 or offset + length > len(data):
            return None
        if _u16(data, offset + 2) == TRAFFIC_RECORD and length >= 20:
            record = data[offset:offset + length]
            count, width = _u16(record, 16), _u16(record, 18)
            if _u16(record, 4) != 4 or _u16(record, 6) != 4 or width != 16 or \
                    20 + count * width != length:
                return None
            ports = []
            for i in range(count):
                at = 20 + i * 16
                ports.append({"interface": ("primary", "secondary")[i] if i < 2 else str(i + 1),
                              "tx_bps": _u32(record, at) * 8, "rx_bps": _u32(record, at + 4) * 8,
                              "tx_errors": _u32(record, at + 8),
                              "rx_errors": _u32(record, at + 12)})
            return {"ports": ports}
        offset += length
    return None


def statistics_request(mac, message_id=1):
    """The request (to UDP 8700) for a device's port statistics only."""
    return DS.settings_packet(message_id, mac, DS.SUFFIX_SYSTEM,
                              struct.pack(">H", 0x0041) + bytes(6))


def clock_profile(clock):
    """The clock settings layout a device takes, from its clock status revision: 0x073a for
    revision 0x073a and later, else 0x0734."""
    return 0x073A if (clock or {}).get("revision", 0x073A) >= 0x073A else 0x0734
