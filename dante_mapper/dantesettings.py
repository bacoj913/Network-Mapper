"""Change a Dante device's settings, as Dante Controller's Device View does: its name, its
channel names, sample rate, encoding, latency, AES67, preferred leader, IP addresses,
redundancy, and reboot. Read its current sample rate and latency.

Packet layouts from the public-domain network-audio-controller project (netaudio-core,
github.com/chris-ritsen/network-audio-controller). Two kinds of packet:

    ARC (UDP 4440)       protocol(2) length(2) message_id(2) opcode(2) body; the device answers
                         with the same header and a result word (1: success)
        0x1001  device name: 00 00 <name> 00 (empty: reset to the default)
        0x2013  transmit channel name; 0x3001 receive channel name (0x3401 on ARC 2.8.9+)
        0x1100  device settings (read): sample rate, latency (configured, active, minimum,
                maximum, default), AES67 multicast prefix
        0x1101  device settings (write): latency

    Settings (UDP 8700)  ffff length(2) message_id(2) 00 00 <device id (8)> "Audinate" 07
                         <command> <tail>. The device id is this computer's MAC (the card
                         that reaches the device) and two zero bytes; the device does not
                         always answer.
        0x27  sample rate (0x0081), encoding (0x0083)
        0x34  AES67 on / off
        0x3a  system: reboot (0x0090), IP address (0x0013), redundancy (0x0013)
        clock record (no command byte): preferred leader

Channel names take one of two layouts. A channel status query in ARC 2.8.9 (0x3400 receive,
0x2400 transmit) tells which: an answer in 2.8.9 or later uses the newer layout (receive names
with 0x3401); "front end unavailable" (0x0030), or no answer, the older one (0x2729, or 0x27FF).
A device name is sent in ARC 2.8.9, else 0x27FF. Nothing is sent unless the user asks for it
(Settings → Beta → Change device settings).
"""

import ipaddress
import re
import struct

from . import arc, netif

SETTINGS_PROTOCOL = 0xFFFF
PROTOCOL_DEFAULT = 0x27FF
PROTOCOL_2729 = 0x2729
PROTOCOL_2809 = 0x2809
KNOWN_PROTOCOLS = (0x2729, 0x27FF, 0x2801, 0x2809, 0x280C, 0x280F)

OPCODE_SET_NAME = 0x1001
OPCODE_SETTINGS = 0x1100
OPCODE_SETTINGS_SET = 0x1101
OPCODE_TX_NAME = 0x2013
OPCODE_RX_NAME = 0x3001
OPCODE_RX_NAME_2809 = 0x3401

VENDOR = b"Audinate"
SUFFIX_AUDIO = 0x27
SUFFIX_AES67 = 0x34
SUFFIX_SYSTEM = 0x3A
AUDIO_PSEUDO_MAC = b"RT\x00\x00\x00\x00"

SAMPLE_RATES = (44100, 48000, 88200, 96000, 176400, 192000)
ENCODINGS = (16, 24, 32)
LATENCIES_MS = (0.25, 0.5, 1.0, 2.0, 5.0)
LATENCY_PREAMBLE = bytes([0x05, 0x04, 0x82, 0x05, 0x00, 0x20, 0x02, 0x11, 0x00, 0x04, 0x83,
                          0x01, 0x00, 0x24, 0x03, 0x10, 0x00, 0x04, 0x83, 0x02, 0x83, 0x06])
# Device settings (0x1100) value codes.
INFO_SAMPLE_RATE = 0x8020
INFO_AES67_PREFIX = 0x8060
INFO_DEFAULT_LATENCY = 0x8204
INFO_CONFIGURED_LATENCY = 0x8205
INFO_ACTIVE_LATENCY = 0x8301
INFO_MAX_LATENCY = 0x8302
INFO_MIN_LATENCY = 0x8306

NAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,29}[A-Za-z0-9])?")
CHANNEL_NAME = re.compile(r"[A-Za-z0-9_:](?:[A-Za-z0-9_:-]{0,29}[A-Za-z0-9_])?")


class SettingsError(Exception):
    """A setting that cannot be sent, or that the device refused."""


# --- the protocol version ---------------------------------------------------------------

def modern(protocol):
    """True for ARC 2.8.9 and later (its own receive channel name layout)."""
    return protocol >= PROTOCOL_2809


# --- names --------------------------------------------------------------------------------

def check_name(name):
    """A Dante device name: 1 to 31 letters, digits and hyphens, not starting or ending with a
    hyphen. Raises SettingsError otherwise."""
    if not NAME.fullmatch(name or ""):
        raise SettingsError("A device name has 1 to 31 letters, digits and hyphens, and does "
                            "not start or end with a hyphen")
    return name


def check_channel_name(name):
    """A Dante channel name: 1 to 31 letters, digits, hyphens, underscores and colons."""
    if not CHANNEL_NAME.fullmatch(name or ""):
        raise SettingsError("A channel name has 1 to 31 letters, digits, hyphens, underscores "
                            "and colons, and does not start or end with a hyphen")
    return name


def set_name_request(name, message_id, protocol=PROTOCOL_2809):
    """Rename the device ("" resets it to its default name, in 0x27FF)."""
    body = b"\x00\x00" + ((check_name(name).encode() + b"\x00") if name else b"")
    return arc.build_request(OPCODE_SET_NAME, body, message_id,
                             protocol if name else PROTOCOL_DEFAULT)


OPCODE_RX_STATUS = 0x3400
OPCODE_TX_STATUS = 0x2400
RESULT_FRONTEND_UNAVAILABLE = 0x0030


def channel_status_request(kind, message_id):
    """The ARC 2.8.9 channel status query (first page): its answer tells the layout of
    channel names (name_protocol)."""
    body = bytearray(24)
    struct.pack_into(">HHH", body, 6, 1, 1, 1)
    body[18:24] = bytes([0x83, 0x02, 0x83, 0x06, 0x03, 0x10])
    return arc.build_request(OPCODE_RX_STATUS if kind == "rx" else OPCODE_TX_STATUS,
                             b"\x00\x00" + bytes(body), message_id, PROTOCOL_2809)


def name_protocol(response):
    """The protocol for channel names from a channel_status_request answer (None: no
    answer): the answer's own protocol (2.8.9 or later), or 0x2729 when the device says its
    front end is unavailable."""
    if response is None or len(response) < arc.HEADER_SIZE:
        return PROTOCOL_DEFAULT
    protocol, _, _, _, result = struct.unpack_from(">HHHHH", response, 0)
    if result == RESULT_FRONTEND_UNAVAILABLE:
        return PROTOCOL_2729
    return protocol if modern(protocol) else PROTOCOL_DEFAULT


def channel_name_request(kind, number, name, message_id, protocol=PROTOCOL_DEFAULT):
    """Rename transmit ("tx") or receive ("rx") channel `number` (name None or "": reset to
    its default name). `protocol`: from name_protocol."""
    if not 1 <= number <= (65535 if kind == "rx" and modern(protocol) and name else 255):
        raise SettingsError("channel %d cannot be renamed this way" % number)
    if name:
        check_channel_name(name)
    if kind == "rx" and modern(protocol) and name:
        body = (b"\x00\x00" + bytes(6) + struct.pack(">HHHHH", 0x0600, 0x0101, number, 0x0003,
                                                     0x001A) + name.encode() + b"\x00")
        return arc.build_request(OPCODE_RX_NAME_2809, body, message_id, protocol)
    if kind == "rx":
        body = bytes([0, 0, 2, 1, 0, number]) + struct.pack(">H", 0x14) + bytes(4)
        opcode = OPCODE_RX_NAME
    else:
        body = bytes([0, 0, 2, 1, 0, 0, 0, number]) + struct.pack(">H", 0x18) + bytes(6)
        opcode = OPCODE_TX_NAME
    if name:
        body += name.encode() + b"\x00"
    use = protocol if name and protocol in (PROTOCOL_2729,) + KNOWN_PROTOCOLS[3:] \
        else PROTOCOL_DEFAULT
    return arc.build_request(opcode, body, message_id, use)


# --- latency and the device settings record ---------------------------------------------

def set_latency_request(milliseconds, message_id):
    """Set the device's receive latency."""
    if not 0 < milliseconds <= 4294:
        raise SettingsError("latency must be between 0 and 4294 ms")
    ns = struct.pack(">I", int(round(milliseconds * 1_000_000)))
    return arc.build_request(OPCODE_SETTINGS_SET, b"\x00\x00" + LATENCY_PREAMBLE + ns + ns,
                             message_id)


def settings_request(message_id):
    """Read the device settings record (sample rate, latency)."""
    return arc.build_request(OPCODE_SETTINGS, b"\x00\x00", message_id)


def parse_settings(response):
    """{"sample_rate", "latency_ms", "active_latency_ms", "min_latency_ms",
    "max_latency_ms", "default_latency_ms", "aes67_prefix"} from a 0x1100 response (each
    omitted when the device does not report it)."""
    arc._check(response, OPCODE_SETTINGS)
    body = response[arc.HEADER_SIZE:]
    if len(body) < 2:
        return {}
    capacity, live = body[0], body[1]
    if live > capacity or len(body) < 2 + 4 * capacity:
        return {}
    names = {INFO_SAMPLE_RATE: "sample_rate", INFO_CONFIGURED_LATENCY: "latency_ms",
             INFO_ACTIVE_LATENCY: "active_latency_ms", INFO_MIN_LATENCY: "min_latency_ms",
             INFO_MAX_LATENCY: "max_latency_ms", INFO_DEFAULT_LATENCY: "default_latency_ms",
             INFO_AES67_PREFIX: "aes67_prefix"}
    out = {}
    for i in range(live):
        code, pointer = struct.unpack_from(">HH", body, 2 + 4 * i)
        if code not in names or pointer + 4 > len(response) or pointer % 2:
            continue
        value = struct.unpack_from(">I", response, pointer)[0]
        if code == INFO_SAMPLE_RATE:
            out["sample_rate"] = value
        elif code == INFO_AES67_PREFIX:
            out["aes67_prefix"] = str(ipaddress.IPv4Address(value))
        else:
            out[names[code]] = value / 1_000_000
    return out


# --- settings packets (UDP 8700) ----------------------------------------------------------

def settings_packet(message_id, mac, suffix, tail):
    """A settings packet: header, the device id (`mac` and two zero bytes), "Audinate", the
    command byte and its tail."""
    if not message_id:
        raise SettingsError("message id 0 is not allowed")
    body = b"\x00\x00" + bytes(mac)[:6].ljust(8, b"\x00") + VENDOR + bytes([0x07, suffix]) + tail
    return struct.pack(">HHH", SETTINGS_PROTOCOL, 6 + len(body), message_id) + body


def sample_rate_request(rate, message_id):
    """Set the sample rate (Hz)."""
    if rate not in SAMPLE_RATES:
        raise SettingsError("sample rate must be one of %s" % ", ".join(map(str, SAMPLE_RATES)))
    return settings_packet(message_id, AUDIO_PSEUDO_MAC, SUFFIX_AUDIO,
                           struct.pack(">HIII", 0x0081, 100, 1, rate))


def encoding_request(bits, message_id):
    """Set the encoding (PCM bit depth)."""
    if bits not in ENCODINGS:
        raise SettingsError("encoding must be 16, 24 or 32 bit")
    return settings_packet(message_id, AUDIO_PSEUDO_MAC, SUFFIX_AUDIO,
                           struct.pack(">HIII", 0x0083, 100, 1, bits))


def aes67_request(on, mac, message_id):
    """Turn AES67 on or off (takes effect after a reboot)."""
    return settings_packet(message_id, mac, SUFFIX_AES67,
                           bytes([0x10, 0x06, 0, 0, 0, 0x64]) + struct.pack(">HH", 1, int(on)))


def reboot_request(mac, message_id):
    """Reboot the device."""
    return settings_packet(message_id, mac, SUFFIX_SYSTEM, struct.pack(">HIHH", 0x0090, 100, 1, 0))


def address_request(mac, message_id, interface="primary", static=None):
    """Set an interface's IP address: DHCP / link-local (static None), or static
    {"ip", "netmask", "dns", "gateway"} (takes effect after a reboot)."""
    selector = 1 if interface == "secondary" else 0
    body = struct.pack(">HI", 0x0013, 100) + bytes([0x01, 0x1C])
    body += struct.pack(">H", 0x0F10 if static else 0x0010) + bytes(4)
    body += struct.pack(">HH", selector, 2 if static else 0)
    if static:
        for key in ("ip", "netmask", "dns", "gateway"):
            value = static.get(key) or "0.0.0.0"
            try:
                body += ipaddress.IPv4Address(value).packed
            except ValueError:
                raise SettingsError("%s is not an IPv4 address" % value) from None
        if static["ip"] in ("", "0.0.0.0") or static.get("netmask") in (None, "", "0.0.0.0"):
            raise SettingsError("a static address needs an IP address and a subnet mask")
    else:
        body += bytes(16)
    body += bytes([0x00, 0x02, 0, 0, 0, 0, 0, 0])
    return settings_packet(message_id, mac, SUFFIX_SYSTEM, body)


def redundancy_request(redundant, mac, message_id):
    """Set the device's network mode: redundant (primary and secondary networks) or switched
    (both ports on one network); takes effect after a reboot."""
    return settings_packet(message_id, mac, SUFFIX_SYSTEM,
                           struct.pack(">HIIHH", 0x0013, 100, 0, 1, 1 if redundant else 0))


def preferred_leader_request(on, mac, message_id, profile=0x073A):
    """Set or clear Preferred Leader (the clock record, profile 0x073a: 68 bytes)."""
    record = bytearray(40 if profile == 0x0734 else 68)
    struct.pack_into(">HHI", record, 0, profile, 0x0021, 100)
    struct.pack_into(">H", record, 8, 0x0002)  # (the preferred-leader field is set)
    record[12] = 1 if on else 0
    body = b"\x00\x00" + bytes(mac)[:6] + b"\x00\x00" + VENDOR + bytes(record)
    return struct.pack(">HHH", SETTINGS_PROTOCOL, 6 + len(body), message_id) + body


# --- sending -------------------------------------------------------------------------------

class DeviceSettings:
    """Changes one device's settings. `mac`: this computer's MAC on the card that reaches it
    (found when None); the ports: for tests."""

    def __init__(self, ip, mac=None, timeout=1.0, arc_port=arc.ARC_PORT,
                 settings_port=arc.SETTINGS_PORT):
        self.ip = ip
        self.settings_port = settings_port
        self.client = arc.ArcClient(ip, arc_port, timeout=timeout)
        self.mac = mac
        self._message_id = 0x5300

    def _next(self):
        self._message_id = (self._message_id + 1) & 0xFFFF or 1
        return self._message_id

    def _arc(self, build, opcode):
        """Send an ARC request; raise SettingsError unless the device accepts it."""
        try:
            arc._check(self.client._request(build), opcode)
        except arc.ArcError as err:
            raise SettingsError(str(err)) from None

    def _settings(self, packet):
        """Send a settings packet to UDP 8700 (the device may not answer)."""
        sock = netif.udp_socket(self.ip)
        try:
            sock.sendto(packet, (self.ip, self.settings_port))
        except OSError as err:
            raise SettingsError("%s: %s" % (self.ip, err)) from None
        finally:
            sock.close()

    def _host_mac(self):
        """This computer's MAC on the card that reaches the device."""
        if self.mac:
            return self.mac
        source = netif.source_for(self.ip)
        for card in netif.interfaces():
            if card.ip == source and getattr(card, "mac", None):
                return bytes.fromhex(card.mac.replace(":", "").replace("-", ""))
        raise SettingsError("no network card with a MAC address reaches %s" % self.ip)

    def read(self):
        """The current sample rate and latency ({} if the device does not report them)."""
        try:
            return parse_settings(self.client._request(settings_request))
        except arc.ArcError as err:
            raise SettingsError(str(err)) from None

    def rename(self, name):
        """Rename the device ("" resets it): in ARC 2.8.9, else (no answer, or refused) in
        0x27FF."""
        try:
            self._arc(lambda mid: set_name_request(name, mid), OPCODE_SET_NAME)
        except SettingsError:
            if not name:
                raise
            self._arc(lambda mid: set_name_request(name, mid, PROTOCOL_DEFAULT),
                      OPCODE_SET_NAME)

    def name_protocol(self, kind):
        """The layout this device's channel names take (asked once per kind)."""
        cache = self.__dict__.setdefault("_name_protocols", {})
        if kind not in cache:
            try:
                response = self.client._request(lambda mid: channel_status_request(kind, mid))
            except arc.ArcError:
                response = None
            cache[kind] = name_protocol(response)
        return cache[kind]

    def rename_channel(self, kind, number, name):
        """Rename (or, with no name, reset) a transmit ("tx") or receive ("rx") channel."""
        protocol = self.name_protocol(kind) if name else PROTOCOL_DEFAULT
        if kind == "rx" and name and modern(protocol):
            opcode = OPCODE_RX_NAME_2809
        else:
            opcode = OPCODE_RX_NAME if kind == "rx" else OPCODE_TX_NAME
        self._arc(lambda mid: channel_name_request(kind, number, name, mid, protocol), opcode)

    def set_latency(self, milliseconds):
        self._arc(lambda mid: set_latency_request(milliseconds, mid), OPCODE_SETTINGS_SET)

    def set_sample_rate(self, rate):
        self._settings(sample_rate_request(rate, self._next()))

    def set_encoding(self, bits):
        self._settings(encoding_request(bits, self._next()))

    def set_aes67(self, on):
        self._settings(aes67_request(on, self._host_mac(), self._next()))

    def set_preferred_leader(self, on, profile=0x073A):
        """Set or clear Preferred Leader, in the clock layout the device reports (profile)."""
        self._settings(preferred_leader_request(on, self._host_mac(), self._next(), profile))

    def ask_status(self, clock_profile=0x073A):
        """Ask the device to send its status (dantestatus.py) to the status group."""
        from . import dantestatus
        for packet in dantestatus.status_requests(self._host_mac(), self._next(),
                                                  clock_profile):
            self._settings(packet)

    def set_address(self, interface="primary", static=None):
        self._settings(address_request(self._host_mac(), self._next(), interface, static))

    def set_redundancy(self, redundant):
        self._settings(redundancy_request(redundant, self._host_mac(), self._next()))

    def reboot(self):
        self._settings(reboot_request(self._host_mac(), self._next()))
