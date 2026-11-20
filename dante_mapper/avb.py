"""Find Milan / AVB devices (IEEE 1722.1 / ATDECC), read their details, and flash them.

AVB devices do not use IP: they communicate in raw Ethernet frames, EtherType 0x22F0.

    ADP   ENTITY_DISCOVER to 91:e0:f0:01:00:00; every entity answers ENTITY_AVAILABLE with its
          entity ID, stream counts, gPTP grandmaster and identify control index
    AECP  commands to one entity's MAC: READ_DESCRIPTOR (name, firmware, serial), SET_CONTROL
          on the IDENTIFY control (flash the front panel), and Milan's vendor-unique
          GET_MILAN_INFO (protocol 00:1b:c5:0a:c1:00), which only Milan devices answer
    ACMP  GET_RX_STATE for each listener stream: the talker stream to which it is bound

Sending raw frames requires root on Linux and macOS. Linux uses an AF_PACKET socket; macOS and
Windows use libpcap (built into macOS; Npcap on Windows): through the native core
(rust/nm_core) when it is installed, else through ctypes.
"""

import ctypes
import ctypes.util
import os
import random
import socket
import struct
import sys
import time

ETHERTYPE = 0x22F0  # IEEE 1722 (AVTP) frames
# ADP and ACMP are sent to this multicast address, so that every entity receives them.
ADP_ACMP_MULTICAST = bytes.fromhex("91e0f0010000")
# Where switches send LLDP and Cisco's CDP (neighbor announcements, read by gear.py).
LLDP_MULTICAST = bytes.fromhex("0180c200000e")
CDP_MULTICAST = bytes.fromhex("01000ccccccc")

# The AVTP control subtypes (first byte of the PDU).
SUBTYPE_ADP = 0xFA
SUBTYPE_AECP = 0xFB
SUBTYPE_ACMP = 0xFC

# Message types (low 4 bits of the PDU's second byte).
ADP_AVAILABLE, ADP_DEPARTING, ADP_DISCOVER = 0, 1, 2
AECP_AEM_COMMAND, AECP_AEM_RESPONSE = 0, 1
AECP_VU_COMMAND, AECP_VU_RESPONSE = 6, 7
ACMP_CONNECT_RX_COMMAND, ACMP_CONNECT_RX_RESPONSE = 6, 7
ACMP_DISCONNECT_RX_COMMAND, ACMP_DISCONNECT_RX_RESPONSE = 8, 9
ACMP_GET_RX_STATE_COMMAND, ACMP_GET_RX_STATE_RESPONSE = 14, 15
ACMP_CONNECT_TIMEOUT = 4.5  # the listener contacts the talker first (IEEE 1722.1: 4500 ms)
# ACMP status codes (IEEE 1722.1 §8.2), for error messages.
ACMP_STATUS = {0: "success", 1: "listener unknown", 2: "talker unknown",
               3: "talker destination MAC fail", 4: "talker has no stream index",
               5: "talker no bandwidth", 6: "talker exclusive", 7: "listener talker timeout",
               8: "listener exclusive", 9: "state unavailable", 10: "not connected",
               11: "no such connection", 12: "could not send message",
               13: "talker misbehaving", 14: "listener misbehaving",
               16: "controller not authorized", 17: "incompatible request",
               18: "listener invalid connection", 19: "listener can only listen once",
               31: "not supported"}

# AEM command and descriptor types (IEEE 1722.1 §7.4 and §7.2).
CMD_READ_DESCRIPTOR = 0x0004
CMD_SET_CONTROL = 0x0018
CMD_GET_COUNTERS = 0x0029
CMD_REGISTER_UNSOLICITED_NOTIFICATION = 0x0024
CMD_GET_AVB_INFO = 0x0027
CMD_GET_AS_PATH = 0x0028
UNSOLICITED = 0x8000  # the "u" bit on an AEM response's command type: unsolicited (a change)
DESCRIPTOR_ENTITY = 0x0000
DESCRIPTOR_STREAM_INPUT = 0x0005
DESCRIPTOR_LOCALE = 0x000B
DESCRIPTOR_STRINGS = 0x000C
NO_STRING = 0xFFFF  # a localized string reference that names no string
DESCRIPTOR_AVB_INTERFACE = 0x0009
DESCRIPTOR_CONTROL = 0x001A
DESCRIPTOR_CLOCK_DOMAIN = 0x0024

# GET_COUNTERS: the counters each descriptor keeps (IEEE 1722.1 and Milan), by their bit in
# counters_valid, which is also their position in the 32 counters that follow.
STREAM_INPUT_COUNTERS = {0: "media_locked", 1: "media_unlocked", 2: "stream_interrupted",
                         3: "seq_num_mismatch", 4: "media_reset", 5: "timestamp_uncertain",
                         8: "unsupported_format", 9: "late_timestamp", 10: "early_timestamp",
                         11: "frames_rx"}
AVB_INTERFACE_COUNTERS = {0: "link_up", 1: "link_down", 4: "rx_crc_error", 5: "gptp_gm_changed"}
CLOCK_DOMAIN_COUNTERS = {0: "locked", 1: "unlocked"}

# AEM status codes (IEEE 1722.1 §7.4). IN_PROGRESS means that the entity is still working.
STATUS_SUCCESS = 0
STATUS_IN_PROGRESS = 9
AECP_STATUS = {0: "success", 1: "not implemented", 2: "no such descriptor", 3: "entity locked",
               4: "entity acquired", 5: "not authenticated", 6: "authentication disabled",
               7: "bad arguments", 8: "no resources", 9: "in progress", 10: "misbehaving",
               11: "not supported", 12: "stream is running"}

# Bits in ADP's entity_capabilities field (IEEE 1722.1 §6.2.1.10).
CAP_AEM_SUPPORTED = 0x00000008
CAP_VENDOR_UNIQUE = 0x00000080
CAP_GPTP_SUPPORTED = 0x00000400
CAP_IDENTIFY_CONTROL_INDEX_VALID = 0x00004000

# Milan's vendor-unique AECP protocol ID, its GET_MILAN_INFO command and feature bits.
MILAN_PROTOCOL = bytes.fromhex("001bc50ac100")
MILAN_GET_MILAN_INFO = 0x0000
MILAN_FEATURE_REDUNDANCY = 0x00000001

# Values written to the IDENTIFY control (Milan: 0xFF flashes, 0x00 stops).
IDENTIFY_ON = 0xFF
IDENTIFY_OFF = 0x00


class AvbError(Exception):
    """Communication with an AVB entity failed (no answer, an error status, or no access)."""


def mac_str(raw):
    """Six raw bytes as "aa:bb:cc:dd:ee:ff"."""
    return ":".join("%02x" % b for b in raw)


def mac_bytes(text):
    """A "aa:bb:cc:dd:ee:ff" MAC as six raw bytes."""
    return bytes(int(p, 16) for p in text.split(":"))


def eui64_to_mac(eid):
    """The MAC from an EUI-64 derived from one (ff:fe inserted in the middle), else None."""
    if len(eid) == 8 and eid[3:5] == b"\xff\xfe":
        return mac_str(eid[:3] + eid[5:])
    return None


def _text(raw):
    """A fixed-size, NUL-padded descriptor string field as text."""
    return raw.split(b"\x00", 1)[0].decode("utf-8", "replace").strip()


# --- Frames ----------------------------------------------------------------------------

def ethernet(dst, src, payload):
    """An Ethernet frame carrying an AVTP payload, padded to the 60-byte minimum."""
    frame = dst + src + struct.pack(">H", ETHERTYPE) + payload
    return frame + bytes(max(0, 60 - len(frame)))


def control_header(subtype, message_type, status, cdl, stream_id):
    """The 12-byte AVTP control header (IEEE 1722 §4.4.4): subtype, message type, then a
    16-bit word holding the 5-bit status above the 11-bit control data length, then the
    8-byte stream (or entity) ID."""
    return struct.pack(">BBH", subtype, message_type & 0x0F, (status << 11) | cdl) + stream_id


def adp_discover():
    """An ADP ENTITY_DISCOVER PDU (IEEE 1722.1 §6.2) asking every entity to announce itself."""
    return control_header(SUBTYPE_ADP, ADP_DISCOVER, 0, 56, bytes(8)) + bytes(56)


def parse_adp(pdu):
    """An ADP message (IEEE 1722.1 §6.2.1) as a dict, or None if it is not one. Offsets are
    from the start of the AVTP PDU, so the entity ID occupies the header's stream_id field."""
    if len(pdu) < 68 or pdu[0] != SUBTYPE_ADP:
        return None
    caps = struct.unpack(">I", pdu[20:24])[0]
    entity = {
        "message_type": pdu[1] & 0x0F,
        # valid_time occupies the status field, in units of 2 seconds.
        "valid_time": (pdu[2] >> 3) * 2,
        "entity_id": pdu[4:12].hex(),
        "entity_model_id": pdu[12:20].hex(),
        "capabilities": caps,
        "talker_streams": struct.unpack(">H", pdu[24:26])[0],
        "listener_streams": struct.unpack(">H", pdu[28:30])[0],
        "controller": struct.unpack(">I", pdu[32:36])[0] != 0,
        "available_index": struct.unpack(">I", pdu[36:40])[0],
        "gptp_grandmaster": pdu[40:48].hex(),
        "gptp_grandmaster_mac": eui64_to_mac(pdu[40:48]),
        "gptp_domain": pdu[48],
        "identify_control_index": (struct.unpack(">H", pdu[52:54])[0]
                                   if caps & CAP_IDENTIFY_CONTROL_INDEX_VALID else None),
        "association_id": pdu[56:64].hex(),
    }
    return entity


def aem_command(target, controller, sequence, command_type, payload):
    """An AECP AEM_COMMAND PDU (IEEE 1722.1 §9.2.1.2) for the target entity."""
    # Control data length counts the controller ID (8), sequence (2) and command type (2).
    cdl = 12 + len(payload)
    return (control_header(SUBTYPE_AECP, AECP_AEM_COMMAND, 0, cdl, target) + controller +
            struct.pack(">HH", sequence, command_type & 0x7FFF) + payload)


def read_descriptor_command(target, controller, sequence, descriptor_type, index=0,
                            configuration=0):
    """An AEM READ_DESCRIPTOR command (IEEE 1722.1 §7.4.5) for one descriptor."""
    payload = struct.pack(">HHHH", configuration, 0, descriptor_type, index)
    return aem_command(target, controller, sequence, CMD_READ_DESCRIPTOR, payload)


def set_control_command(target, controller, sequence, index, value):
    """An AEM SET_CONTROL command (IEEE 1722.1 §7.4.25) writing one byte to a CONTROL."""
    payload = struct.pack(">HHB", DESCRIPTOR_CONTROL, index, value)
    return aem_command(target, controller, sequence, CMD_SET_CONTROL, payload)


def get_counters_command(target, controller, sequence, descriptor_type, index=0):
    """An AEM GET_COUNTERS command (IEEE 1722.1 §7.4.42) for one descriptor."""
    payload = struct.pack(">HH", descriptor_type, index)
    return aem_command(target, controller, sequence, CMD_GET_COUNTERS, payload)


def parse_counters(body, names):
    """{name: value} of the valid counters in a GET_COUNTERS response body (what follows the
    sequence id: command type, descriptor type and index, counters_valid, 32 counters)."""
    if len(body) < 10 + 128:
        raise AvbError("short GET_COUNTERS response")
    valid = struct.unpack(">I", body[6:10])[0]
    values = struct.unpack(">32I", body[10:138])
    return {name: values[bit] for bit, name in names.items() if valid & (1 << bit)}


def milan_info_command(target, controller, sequence):
    """A Milan GET_MILAN_INFO command: an AECP vendor-unique PDU carrying Milan's protocol ID."""
    payload = MILAN_PROTOCOL + struct.pack(">HH", MILAN_GET_MILAN_INFO, 0)
    # Vendor-unique PDUs have no command type of their own: controller ID (8) + sequence (2).
    cdl = 10 + len(payload)
    return (control_header(SUBTYPE_AECP, AECP_VU_COMMAND, 0, cdl, target) + controller +
            struct.pack(">H", sequence) + payload)


def parse_aecp(pdu):
    """Split an AECP PDU into (message_type, status, target, controller, sequence, body
    after the sequence id), or None if it is not AECP."""
    if len(pdu) < 22 or pdu[0] != SUBTYPE_AECP:
        return None
    return (pdu[1] & 0x0F, pdu[2] >> 3, pdu[4:12], pdu[12:20],
            struct.unpack(">H", pdu[20:22])[0], pdu[22:])


def is_unsolicited(body):
    """True if an AEM response's body (from parse_aecp) is unsolicited: the entity informing
    its registered controllers of a change."""
    return len(body) >= 2 and bool(struct.unpack(">H", body[:2])[0] & UNSOLICITED)


def parse_entity_descriptor(descriptor):
    """The useful parts of an ENTITY descriptor (as returned after the 4-byte read header)."""
    if len(descriptor) < 312:
        raise AvbError("short ENTITY descriptor")
    # Field offsets follow IEEE 1722.1 §7.2.1 (64-byte strings, 16-bit counts).
    return {
        "entity_name": _text(descriptor[48:112]),
        # The manufacturer's and model's names are references into the STRINGS descriptors.
        "vendor_name_ref": struct.unpack(">H", descriptor[112:114])[0],
        "model_name_ref": struct.unpack(">H", descriptor[114:116])[0],
        "firmware_version": _text(descriptor[116:180]),
        "group_name": _text(descriptor[180:244]),
        "serial_number": _text(descriptor[244:308]),
        "configurations": struct.unpack(">H", descriptor[308:310])[0],
        "current_configuration": struct.unpack(">H", descriptor[310:312])[0],
    }


def parse_milan_info(body):
    """(protocol_version, features, certification "a.b.c.d") from a GET_MILAN_INFO response
    body (what follows the sequence id)."""
    if len(body) < 22 or body[:6] != MILAN_PROTOCOL:
        return None
    command = struct.unpack(">H", body[6:8])[0] & 0x7FFF
    if command != MILAN_GET_MILAN_INFO:
        return None
    # Body: protocol ID (6), command type (2), reserved (2), then three 32-bit fields.
    version, features, cert = struct.unpack(">III", body[10:22])
    return {
        "protocol_version": version,
        "features": features,
        "redundancy": bool(features & MILAN_FEATURE_REDUNDANCY),
        "certification": ".".join(str((cert >> s) & 0xFF) for s in (24, 16, 8, 0)),
    }


def acmp_command(message_type, controller, talker, talker_uid, listener, listener_uid,
                 sequence):
    """An ACMP PDU (IEEE 1722.1 §8.2.1): controller, talker and listener IDs and unique IDs,
    then dest MAC (zeros), connection count, sequence, flags, VLAN (all zero here)."""
    body = (controller + talker + listener + struct.pack(">HH", talker_uid, listener_uid) +
            bytes(6) + struct.pack(">HHHHH", 0, sequence, 0, 0, 0))
    return control_header(SUBTYPE_ACMP, message_type, 0, 44, bytes(8)) + body


def acmp_get_rx_state(controller, listener, listener_uid, sequence):
    """An ACMP GET_RX_STATE command: ask a listener which talker one of its inputs is bound to."""
    return acmp_command(ACMP_GET_RX_STATE_COMMAND, controller, bytes(8), 0, listener,
                        listener_uid, sequence)


def parse_acmp(pdu):
    """An ACMP message (IEEE 1722.1 §8.2.1) as a dict, or None if it is not one."""
    if len(pdu) < 56 or pdu[0] != SUBTYPE_ACMP:
        return None
    talker_uid, listener_uid = struct.unpack(">HH", pdu[36:40])
    count, sequence, flags = struct.unpack(">HHH", pdu[46:52])
    return {
        "message_type": pdu[1] & 0x0F,
        "status": pdu[2] >> 3,
        "stream_id": pdu[4:12].hex(),
        "controller": pdu[12:20],
        "talker": pdu[20:28].hex(),
        "listener": pdu[28:36].hex(),
        "talker_unique_id": talker_uid,
        "listener_unique_id": listener_uid,
        "dest_mac": mac_str(pdu[40:46]),
        "connection_count": count,
        "sequence": sequence,
        "flags": flags,
    }


# --- Transports ------------------------------------------------------------------------

ETH_P_ALL = 0x0003  # every frame (CDP has no EtherType of its own)


class LinuxTransport:
    """AF_PACKET socket on one interface: AVTP frames, or (`ethertype` ETH_P_ALL) every frame,
    with the multicast MACs in `groups` admitted."""

    def __init__(self, ifname, mac, ethertype=ETHERTYPE, groups=(ADP_ACMP_MULTICAST,)):
        self.mac = mac_bytes(mac)
        self.sock = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(ethertype))
        self.sock.bind((ifname, ethertype))
        ifindex = socket.if_nametoindex(ifname)
        for group in groups:
            # struct packet_mreq: ifindex, type 0 (PACKET_MR_MULTICAST), length 6, address.
            mreq = struct.pack("iHH8s", ifindex, 0, 6, group)
            try:
                self.sock.setsockopt(263, 1, mreq)  # SOL_PACKET, PACKET_ADD_MEMBERSHIP
            except OSError:
                pass

    def send(self, frame):
        """Send one raw Ethernet frame."""
        self.sock.send(frame)

    def recv(self, timeout):
        """The next frame received, or None if none came within `timeout` seconds."""
        self.sock.settimeout(max(0.001, timeout))
        try:
            frame = self.sock.recv(2048)
        except (socket.timeout, BlockingIOError):
            return None
        return frame

    def close(self):
        """Close the socket."""
        self.sock.close()


class _PcapPkthdr(ctypes.Structure):
    """libpcap's struct pcap_pkthdr: capture time and captured/real lengths."""
    _fields_ = [("tv_sec", ctypes.c_long), ("tv_usec", ctypes.c_long),
                ("caplen", ctypes.c_uint32), ("len", ctypes.c_uint32)]


class _BpfProgram(ctypes.Structure):
    """libpcap's struct bpf_program: a compiled capture filter."""
    _fields_ = [("bf_len", ctypes.c_uint), ("bf_insns", ctypes.c_void_p)]


def _load_pcap():
    """Load libpcap (or Npcap's wpcap.dll on Windows) and declare the functions used here."""
    if sys.platform == "win32":
        npcap = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "Npcap")
        if os.path.isdir(npcap) and hasattr(os, "add_dll_directory"):
            os.add_dll_directory(npcap)
        name = "wpcap"
    else:
        name = "pcap"
    path = ctypes.util.find_library(name)
    if not path and sys.platform == "darwin":
        # Older Python versions cannot find libraries in macOS's shared cache, but dlopen can.
        path = "/usr/lib/libpcap.A.dylib"
    if not path:
        raise AvbError("libpcap not found (Windows: install Npcap)")
    try:
        lib = ctypes.CDLL(path)
    except OSError as err:
        raise AvbError("libpcap: %s" % err) from None
    lib.pcap_create.restype = ctypes.c_void_p
    lib.pcap_create.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
    for name in ("pcap_set_snaplen", "pcap_set_promisc", "pcap_set_timeout",
                 "pcap_set_immediate_mode"):
        if hasattr(lib, name):
            getattr(lib, name).argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.pcap_activate.argtypes = [ctypes.c_void_p]
    lib.pcap_geterr.restype = ctypes.c_char_p
    lib.pcap_geterr.argtypes = [ctypes.c_void_p]
    lib.pcap_setnonblock.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_char_p]
    lib.pcap_compile.argtypes = [ctypes.c_void_p, ctypes.POINTER(_BpfProgram), ctypes.c_char_p,
                                 ctypes.c_int, ctypes.c_uint32]
    lib.pcap_setfilter.argtypes = [ctypes.c_void_p, ctypes.POINTER(_BpfProgram)]
    lib.pcap_sendpacket.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
    lib.pcap_next_ex.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.POINTER(_PcapPkthdr)),
                                 ctypes.POINTER(ctypes.POINTER(ctypes.c_ubyte))]
    lib.pcap_close.argtypes = [ctypes.c_void_p]
    return lib


class PcapTransport:
    """libpcap on one device (macOS: en0; Windows: \\Device\\NPF_{GUID})."""

    def __init__(self, device, mac, capture=b"ether proto 0x22f0"):
        """`capture`: a pcap filter for the frames to receive (AVTP's by default)."""
        self.mac = mac_bytes(mac)
        self.lib = _load_pcap()
        lib = self.lib
        errbuf = ctypes.create_string_buffer(256)
        self.handle = lib.pcap_create(device.encode(), errbuf)
        if not self.handle:
            raise AvbError("pcap: %s" % errbuf.value.decode(errors="replace"))
        lib.pcap_set_snaplen(self.handle, 2048)
        lib.pcap_set_promisc(self.handle, 1)
        lib.pcap_set_timeout(self.handle, 10)
        # Deliver each frame as it arrives (macOS's BPF otherwise holds them in its buffer).
        if hasattr(lib, "pcap_set_immediate_mode"):
            lib.pcap_set_immediate_mode(self.handle, 1)
        status = lib.pcap_activate(self.handle)
        if status < 0:
            message = (lib.pcap_geterr(self.handle) or b"").decode(errors="replace")
            lib.pcap_close(self.handle)
            raise AvbError("pcap: %s (run with sudo / as administrator)" % (
                message or "cannot open %s" % device))
        # Never block in pcap_next_ex: on some systems its timeout starts only when a frame
        # arrives, so a quiet network would stall the scan. recv() polls instead.
        lib.pcap_setnonblock(self.handle, 1, errbuf)
        program = _BpfProgram()
        if self.lib.pcap_compile(self.handle, ctypes.byref(program), capture, 1, 0) == 0:
            self.lib.pcap_setfilter(self.handle, ctypes.byref(program))

    def send(self, frame):
        """Send one raw Ethernet frame."""
        if self.lib.pcap_sendpacket(self.handle, frame, len(frame)) != 0:
            raise AvbError("pcap: send failed")

    def recv(self, timeout):
        """The next frame received, or None if none came within `timeout` seconds."""
        deadline = time.monotonic() + timeout
        header = ctypes.POINTER(_PcapPkthdr)()
        data = ctypes.POINTER(ctypes.c_ubyte)()
        while True:
            result = self.lib.pcap_next_ex(self.handle, ctypes.byref(header), ctypes.byref(data))
            if result == 1:
                return ctypes.string_at(data, header.contents.caplen)
            if result < 0 or time.monotonic() >= deadline:
                return None
            time.sleep(0.002)

    def close(self):
        """Close the pcap handle."""
        self.lib.pcap_close(self.handle)


class NativeTransport:
    """libpcap through the native core (rust/nm_core's Pcap): as PcapTransport."""

    def __init__(self, device, mac, capture=b"ether proto 0x22f0"):
        import nm_core
        self.mac = mac_bytes(mac)
        try:
            self.pcap = nm_core.Pcap(device, capture.decode())
        except OSError as err:
            raise AvbError(str(err)) from None

    def send(self, frame):
        """Send one raw Ethernet frame."""
        try:
            self.pcap.send(frame)
        except OSError as err:
            raise AvbError(str(err)) from None

    def recv(self, timeout):
        """The next frame received, or None if none came within `timeout` seconds."""
        try:
            return self.pcap.recv(max(0.0, timeout))
        except OSError:
            return None

    def close(self):
        """Close the capture."""
        self.pcap.close()


def native_capture():
    """Whether the native core's libpcap capture is installed."""
    try:
        import nm_core
    except ImportError:
        return False
    return hasattr(nm_core, "Pcap")


def open_transport(interface, frames="avtp"):
    """A raw transport on a netif.Interface: AF_PACKET where the OS supports it, libpcap
    elsewhere. `frames`: "avtp" (Milan / AVB), or "neighbors" (LLDP and CDP: switches
    identifying themselves; see gear.py)."""
    if not interface.mac:
        raise AvbError("%s has no MAC address" % interface.name)
    if frames == "neighbors":
        linux = {"ethertype": ETH_P_ALL, "groups": (LLDP_MULTICAST, CDP_MULTICAST)}
        capture = b"ether proto 0x88cc or ether dst 01:00:0c:cc:cc:cc"
    else:
        linux, capture = {}, b"ether proto 0x22f0"
    if hasattr(socket, "AF_PACKET"):
        try:
            return LinuxTransport(interface.name, interface.mac, **linux)
        except PermissionError:
            raise AvbError("raw Ethernet requires root (run with sudo)") from None
    if native_capture():
        return NativeTransport(interface.name, interface.mac, capture)
    try:
        return PcapTransport(interface.name, interface.mac, capture)
    except OSError as err:
        raise AvbError("pcap: %s (run with sudo / as administrator)" % err) from None


# --- Controller ------------------------------------------------------------------------

class Controller:
    """An ATDECC controller over one transport."""

    def __init__(self, transport, timeout=0.4):
        self.transport = transport
        mac = transport.mac
        # A controller entity ID derived from this computer's MAC, marked so that it cannot clash
        # with a real entity.
        self.entity_id = mac[:3] + b"\xfe\x4d" + mac[3:6]
        self.timeout = timeout
        self._sequence = random.randrange(0x10000)

    def _next(self):
        """The next 16-bit sequence ID, used to match responses to this controller's commands."""
        self._sequence = (self._sequence + 1) & 0xFFFF
        return self._sequence

    def _frames(self, deadline):
        """Yield (source MAC, AVTP PDU) for each AVTP frame received until `deadline`."""
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            frame = self.transport.recv(remaining)
            if frame is None:
                continue
            if len(frame) < 14:
                continue
            # EtherType follows the two MACs, or the 4-byte 802.1Q tag if there is one.
            offset = 12
            ethertype = struct.unpack(">H", frame[12:14])[0]
            if ethertype == 0x8100:  # VLAN tag
                offset = 16
                ethertype = struct.unpack(">H", frame[16:18])[0]
            if ethertype != ETHERTYPE:
                continue
            yield frame[6:12], frame[offset + 2:]

    def discover(self, duration=3.0):
        """{entity_id: ADP info + "mac"} for every entity that answers or announces itself."""
        entities = {}
        self.transport.send(ethernet(ADP_ACMP_MULTICAST, self.transport.mac, adp_discover()))
        deadline = time.monotonic() + duration
        resent = False
        for src, pdu in self._frames(deadline):
            adp = parse_adp(pdu)
            # Omit pure controllers (Milan Manager, Hive, ...): keep only devices with streams.
            if adp and adp["message_type"] == ADP_AVAILABLE and (
                    adp["talker_streams"] or adp["listener_streams"] or not adp["controller"]):
                adp["mac"] = mac_str(src)
                entities[adp["entity_id"]] = adp
            # Repeat halfway through, in case the first DISCOVER was lost.
            if not resent and time.monotonic() > deadline - duration / 2:
                self.transport.send(ethernet(ADP_ACMP_MULTICAST, self.transport.mac,
                                             adp_discover()))
                resent = True
        return entities

    def _aecp(self, entity, frame_for, response_type, sequence):
        """Send an AECP command to the entity and wait for its response: (status, body).
        Raises AvbError if no matching response arrives in time."""
        dst = mac_bytes(entity["mac"])
        self.transport.send(ethernet(dst, self.transport.mac, frame_for))
        deadline = time.monotonic() + self.timeout
        for _, pdu in self._frames(deadline):
            parsed = parse_aecp(pdu)
            if not parsed:
                continue
            mtype, status, target, controller, seq, body = parsed
            if (mtype == response_type and controller == self.entity_id and seq == sequence
                    and target.hex() == entity["entity_id"]):
                # IN_PROGRESS: the entity is still working, so allow it another second.
                if status == STATUS_IN_PROGRESS:
                    deadline = time.monotonic() + 1.0
                    continue
                return status, body
        raise AvbError("%s: no answer" % (entity.get("name") or entity["entity_id"]))

    def read_entity(self, entity):
        """Read the entity's ENTITY descriptor: name, firmware, serial number, group and so on."""
        seq = self._next()
        status, body = self._aecp(entity, read_descriptor_command(
            bytes.fromhex(entity["entity_id"]), self.entity_id, seq, DESCRIPTOR_ENTITY),
            AECP_AEM_RESPONSE, seq)
        if status != STATUS_SUCCESS:
            raise AvbError("READ_DESCRIPTOR: %s" % AECP_STATUS.get(status, status))
        # body: command_type(2) configuration(2) reserved(2) descriptor...
        return parse_entity_descriptor(body[6:])

    def read_descriptor(self, entity, descriptor_type, index=0, configuration=0):
        """A descriptor's bytes (after the read header), or None if the entity has none."""
        seq = self._next()
        status, body = self._aecp(entity, read_descriptor_command(
            bytes.fromhex(entity["entity_id"]), self.entity_id, seq, descriptor_type, index,
            configuration), AECP_AEM_RESPONSE, seq)
        return body[6:] if status == STATUS_SUCCESS else None

    def read_string(self, entity, ref, configuration=0, base=None):
        """A localized string (IEEE 1722.1 7.3.6): its reference picks one of the 7 strings in
        a STRINGS descriptor, counted from the first locale's base. None if there is none."""
        # The reference's top 13 bits pick the STRINGS descriptor, the low 3 bits the string.
        if ref is None or ref == NO_STRING:
            return None
        if base is None:
            # LOCALE descriptor: type and index (4), locale_identifier (64), number_of_strings
            # (2), then base_strings (2): the first STRINGS descriptor of this locale.
            locale = self.read_descriptor(entity, DESCRIPTOR_LOCALE, 0, configuration)
            base = struct.unpack(">H", locale[70:72])[0] if locale and len(locale) >= 72 \
                else 0
        strings = self.read_descriptor(entity, DESCRIPTOR_STRINGS, base + (ref >> 3),
                                       configuration)
        # STRINGS descriptor: type and index (4), then seven 64-byte strings.
        offset = 4 + (ref & 7) * 64
        if not strings or len(strings) < offset + 64:
            return None
        return _text(strings[offset:offset + 64]) or None

    def read_names(self, entity):
        """The manufacturer and model names that the entity reports: {"vendor_name",
        "model_name"} (either may be None)."""
        configuration = entity.get("current_configuration", 0)
        out = {}
        for key, ref in (("vendor_name", entity.get("vendor_name_ref")),
                         ("model_name", entity.get("model_name_ref"))):
            try:
                out[key] = self.read_string(entity, ref, configuration)
            except AvbError:
                out[key] = None
        return out

    def milan_info(self, entity):
        """Send GET_MILAN_INFO: the Milan version, features and certification, or None if the
        entity is not a Milan device."""
        seq = self._next()
        status, body = self._aecp(entity, milan_info_command(
            bytes.fromhex(entity["entity_id"]), self.entity_id, seq), AECP_VU_RESPONSE, seq)
        if status != STATUS_SUCCESS:
            return None
        return parse_milan_info(body)

    def avb_info(self, entity, index=0):
        """GET_AVB_INFO for one of its network interfaces (IEEE 1722.1 7.4.40): the clock
        grandmaster it follows, and the delay gPTP measures on its link to the switch, in
        nanoseconds (from the peer-delay packets every AVB link exchanges). None if it does not
        report them."""
        seq = self._next()
        payload = struct.pack(">HH", DESCRIPTOR_AVB_INTERFACE, index)
        status, body = self._aecp(entity, aem_command(
            bytes.fromhex(entity["entity_id"]), self.entity_id, seq, CMD_GET_AVB_INFO, payload),
            AECP_AEM_RESPONSE, seq)
        # body: command type (2), descriptor type and index (4), grandmaster ID (8),
        # propagation delay (4), domain (1), flags (1), MSRP mappings…
        if status != STATUS_SUCCESS or len(body) < 20:
            return None
        return {"grandmaster": body[6:14].hex(),
                "link_delay_ns": struct.unpack(">I", body[14:18])[0],
                "domain": body[18], "flags": body[19]}

    def as_path(self, entity, index=0):
        """GET_AS_PATH (IEEE 1722.1 7.4.41): the clock identities on the clock's path to this
        entity, from the grandmaster through each AVB switch, in order. [] if it does not
        report them."""
        seq = self._next()
        status, body = self._aecp(entity, aem_command(
            bytes.fromhex(entity["entity_id"]), self.entity_id, seq, CMD_GET_AS_PATH,
            struct.pack(">HH", index, 0)), AECP_AEM_RESPONSE, seq)
        # body: command type (2), descriptor index (2), count (2), then each 8-byte ID.
        if status != STATUS_SUCCESS or len(body) < 6:
            return []
        count = struct.unpack(">H", body[4:6])[0]
        return [body[6 + 8 * i:14 + 8 * i].hex() for i in range(count)
                if len(body) >= 14 + 8 * i]

    def register_unsolicited(self, entity):
        """Ask the entity to notify this controller whenever something about it changes (its
        name, sample rate, stream connections…), as Milan Manager and Hive do. True if it
        accepted."""
        seq = self._next()
        status, _ = self._aecp(entity, aem_command(
            bytes.fromhex(entity["entity_id"]), self.entity_id, seq,
            CMD_REGISTER_UNSOLICITED_NOTIFICATION, b""), AECP_AEM_RESPONSE, seq)
        return status == STATUS_SUCCESS

    def identify(self, entity, on=True):
        """Turn the entity's IDENTIFY control on or off (flashes its front panel)."""
        index = entity.get("identify_control_index")
        if index is None:
            index = 0
        seq = self._next()
        status, _ = self._aecp(entity, set_control_command(
            bytes.fromhex(entity["entity_id"]), self.entity_id, seq, index,
            IDENTIFY_ON if on else IDENTIFY_OFF), AECP_AEM_RESPONSE, seq)
        if status != STATUS_SUCCESS:
            raise AvbError("identify: %s" % AECP_STATUS.get(status, status))

    def counters(self, entity, descriptor_type, index, names):
        """{name: value} from GET_COUNTERS, or None if the entity does not keep them."""
        seq = self._next()
        status, body = self._aecp(entity, get_counters_command(
            bytes.fromhex(entity["entity_id"]), self.entity_id, seq, descriptor_type, index),
            AECP_AEM_RESPONSE, seq)
        if status != STATUS_SUCCESS:
            return None
        return parse_counters(body, names)

    def read_counters(self, entity):
        """The counters a Milan device keeps on its own errors: each listener stream's (lost
        media lock, interruptions, lost packets, late or early timestamps), its network
        interfaces' (link down, CRC errors, grandmaster changes) and its clock domain's
        (lost lock). {"streams_in": {uid: {...}}, "interfaces": {index: {...}},
        "clock": {...} or None}; anything it does not answer is omitted."""
        out = {"streams_in": {}, "interfaces": {}, "clock": None}
        try:
            for uid in range(min(entity["listener_streams"], 64)):
                found = self.counters(entity, DESCRIPTOR_STREAM_INPUT, uid,
                                      STREAM_INPUT_COUNTERS)
                if found is None:
                    if uid == 0:
                        break  # no counters on this entity: do not query every stream
                    continue
                out["streams_in"][uid] = found
            redundant = bool((entity.get("milan") or {}).get("redundancy"))
            for index in range(2 if redundant else 1):
                found = self.counters(entity, DESCRIPTOR_AVB_INTERFACE, index,
                                      AVB_INTERFACE_COUNTERS)
                if found is not None:
                    out["interfaces"][index] = found
            out["clock"] = self.counters(entity, DESCRIPTOR_CLOCK_DOMAIN, 0,
                                         CLOCK_DOMAIN_COUNTERS)
        except AvbError:
            pass  # stopped answering: keep what it reported
        return out

    def _acmp(self, frame, response_type, sequence, timeout):
        """Multicast an ACMP command and return the matching response (a dict), or None."""
        self.transport.send(ethernet(ADP_ACMP_MULTICAST, self.transport.mac, frame))
        for _, pdu in self._frames(time.monotonic() + timeout):
            acmp = parse_acmp(pdu)
            if (acmp and acmp["message_type"] == response_type
                    and acmp["controller"] == self.entity_id and acmp["sequence"] == sequence):
                return acmp
        return None

    def connect(self, talker_id, talker_uid, listener_id, listener_uid, on=True):
        """Bind a listener's stream input to a talker's stream output (or unbind it), as
        Milan Manager and Hive do: ACMP CONNECT_RX / DISCONNECT_RX to the listener."""
        seq = self._next()
        command, response = (ACMP_CONNECT_RX_COMMAND, ACMP_CONNECT_RX_RESPONSE) if on else \
            (ACMP_DISCONNECT_RX_COMMAND, ACMP_DISCONNECT_RX_RESPONSE)
        answer = self._acmp(acmp_command(command, self.entity_id, bytes.fromhex(talker_id),
                                         talker_uid, bytes.fromhex(listener_id), listener_uid,
                                         seq), response, seq, ACMP_CONNECT_TIMEOUT)
        if answer is None:
            raise AvbError("%s: no answer" % ("connect" if on else "disconnect"))
        if answer["status"]:
            raise AvbError("%s: %s" % ("connect" if on else "disconnect",
                                       ACMP_STATUS.get(answer["status"], answer["status"])))

    def rx_state(self, entity, listener_uid):
        """ACMP GET_RX_STATE for one listener stream: its parsed response, or None."""
        seq = self._next()
        return self._acmp(acmp_get_rx_state(self.entity_id, bytes.fromhex(entity["entity_id"]),
                                            listener_uid, seq),
                          ACMP_GET_RX_STATE_RESPONSE, seq, self.timeout)


def read_full(controller, entity, link_delay=False, as_path=False):
    """Read everything about one discovered entity (its ADP info, as discover() returns it):
    names, Milan info, stream inputs and counters; and ask it to report its changes. Only with
    `link_delay` (Beta cable lengths) is its measured link delay also read; otherwise that
    command is never sent. With `as_path` (finding switches), also the clock's path to it
    through the AVB switches. Fills in and returns `entity`."""
    entity["errors"] = []
    if entity["capabilities"] & CAP_AEM_SUPPORTED:
        try:
            entity.update(controller.read_entity(entity))
            entity.update(controller.read_names(entity))
        except AvbError as err:
            entity["errors"].append(str(err))
    try:
        entity["milan"] = controller.milan_info(entity)
    except AvbError:
        entity["milan"] = None
    entity["rx_streams"] = []
    for uid in range(min(entity["listener_streams"], 64)):
        state = controller.rx_state(entity, uid)
        if state is None:
            continue
        # An all-zero talker ID means that the input is not bound.
        entity["rx_streams"].append({
            "listener_unique_id": uid,
            "talker": state["talker"] if int(state["talker"], 16) else None,
            "talker_unique_id": state["talker_unique_id"],
            "connected": state["connection_count"] > 0,
            "status": state["status"],
        })
    entity["counters"] = controller.read_counters(entity) \
        if entity["capabilities"] & CAP_AEM_SUPPORTED else None
    # Each network interface's measured link delay: approximately the cable to its switch.
    entity["link_delay_ns"] = {}
    if link_delay and entity["capabilities"] & CAP_AEM_SUPPORTED:
        redundant = bool((entity.get("milan") or {}).get("redundancy"))
        for index in range(2 if redundant else 1):
            try:
                info = controller.avb_info(entity, index)
            except AvbError:
                break
            if info and info["link_delay_ns"]:
                entity["link_delay_ns"][index] = info["link_delay_ns"]
    entity["as_path"] = []
    if as_path and entity["capabilities"] & CAP_AEM_SUPPORTED:
        try:
            entity["as_path"] = controller.as_path(entity)
        except AvbError:
            pass
    if entity["capabilities"] & CAP_AEM_SUPPORTED:
        try:
            entity["notifies"] = controller.register_unsolicited(entity)
        except AvbError:
            entity["notifies"] = False
    return entity


def scan(interface, duration=3.0, log=None, link_delay=False, as_path=False):
    """Discover AVB entities on a netif.Interface and read each one (for `link_delay`, see
    read_full). Returns {"entities": [...], "error": str or None}."""
    try:
        transport = open_transport(interface)
    except (AvbError, OSError) as err:
        return {"entities": [], "error": str(err)}
    try:
        controller = Controller(transport)
        found = controller.discover(duration)
        entities = [read_full(controller, entity, link_delay, as_path)
                    for entity in found.values()]
        if log:
            log("  AVB entities: %d (%d Milan)" % (
                len(entities), sum(1 for e in entities if e.get("milan"))))
        return {"entities": entities, "error": None}
    finally:
        transport.close()


# The parts of an entity known from discover() (its ADP advertisement), kept to read it again.
ADP_KEYS = ("entity_id", "entity_model_id", "capabilities", "talker_streams",
            "listener_streams", "controller", "available_index", "valid_time", "gptp_domain",
            "gptp_grandmaster", "gptp_grandmaster_mac", "identify_control_index",
            "association_id", "mac", "interface")


def reread(interface, entities, link_delay=False, as_path=False):
    """Read these entities again (as the last scan found them: ADP info and MAC), for the
    map without a rescan. Returns the fresh copies; an entity that does not answer is omitted."""
    import copy
    transport = open_transport(interface)
    try:
        controller = Controller(transport)
        fresh = []
        for entity in entities:
            adp = {k: v for k, v in entity.items() if k in ADP_KEYS}
            try:
                fresh.append(read_full(controller, copy.deepcopy(adp), link_delay, as_path))
            except AvbError:
                continue
        return fresh
    finally:
        transport.close()


def connect(interface, talker_id, talker_uid, listener_id, listener_uid, on=True):
    """Connect (or disconnect) one Milan / AVB stream on a netif.Interface."""
    transport = open_transport(interface)
    try:
        Controller(transport, timeout=1.0).connect(talker_id, talker_uid, listener_id,
                                                   listener_uid, on)
    finally:
        transport.close()


def identify(interface, entity, seconds=10.0):
    """Flash an entity's identify light for `seconds`, then turn it off. The transport is
    closed while waiting, so that the interface is not held open."""
    transport = open_transport(interface)
    try:
        controller = Controller(transport, timeout=1.0)
        controller.identify(entity, True)
    finally:
        transport.close()
    time.sleep(seconds)
    transport = open_transport(interface)
    try:
        Controller(transport, timeout=1.0).identify(entity, False)
    finally:
        transport.close()
