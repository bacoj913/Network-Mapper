"""AES70 (OCA), the control protocol of OMNEO devices (RTS intercom: ODIN, OMS, KP keypanels;
Bosch, Electro-Voice and Dynacord) and of others: the device's own description, read from its
Device Manager over OCP.1 (TCP).

A device announces its OCP.1 port over mDNS as _oca._tcp. Read only: the Device Manager
(object number 1) answers

    3.2  GetModelGUID         3.3  GetSerialNumber      3.4  GetDeviceName
    3.6  GetModelDescription  (manufacturer, model, version)
    3.7  GetDeviceRole        3.13 GetState             3.20 GetDeviceRevisionID

OCP.1 message: 0x3B, protocol version (uint16), size from the version on (uint32), type
(uint8: 1 = command that wants a response, 3 = response), count (uint16), then the PDUs. A
command: size (uint32, itself included), handle (uint32), target object (uint32), method
level and index (uint16 each), parameter count (uint8). A response: size, handle, status
(uint8, 0 = OK), parameter count, parameters. A string: its length in characters (uint16), then
UTF-8."""

import socket
import struct

from . import netif

SYNC = 0x3B
PROTOCOL_VERSION = 1  # (2015: what every OCP.1 device answers)
TYPE_COMMAND_RRQ = 1
TYPE_RESPONSE = 3
DEVICE_MANAGER = 1
STATES = {0: "Operational", 1: "Disabled", 2: "Error", 3: "Initializing", 4: "Updating"}


class Aes70Error(Exception):
    """The device did not answer, refused, or sent something that is not OCP.1."""


def command(handle, target, level, index):
    """An OCP.1 message holding one command (no parameters) that wants a response."""
    pdu = struct.pack(">IIIHHB", 17, handle, target, level, index, 0)
    body = struct.pack(">HIBH", PROTOCOL_VERSION, 9 + len(pdu), TYPE_COMMAND_RRQ, 1) + pdu
    return bytes([SYNC]) + body


def parse_responses(data):
    """Every response in a buffer of OCP.1 messages: ({handle: (status, parameters)}, the
    bytes left over, incomplete)."""
    out = {}
    pos = 0
    while len(data) - pos >= 10:
        if data[pos] != SYNC:
            raise Aes70Error("not an OCP.1 message")
        _, size, kind, count = struct.unpack_from(">HIBH", data, pos + 1)
        end = pos + 1 + size
        if size < 9 or end > len(data):
            break
        at = pos + 10
        if kind == TYPE_RESPONSE:
            for _ in range(count):
                length, handle, status, _ = struct.unpack_from(">IIBB", data, at)
                out[handle] = (status, data[at + 10:at + length])
                at += length
        pos = end
    return out, data[pos:]


def read_string(data, pos=0):
    """An OCP.1 string at `pos`: (text, the position after it). Its length counts characters,
    so the UTF-8 is walked character by character."""
    count = struct.unpack_from(">H", data, pos)[0]
    pos += 2
    start = pos
    for _ in range(count):
        if pos >= len(data):
            raise Aes70Error("string cut short")
        first = data[pos]
        pos += 1 if first < 0x80 else 2 if first < 0xE0 else 3 if first < 0xF0 else 4
    return data[start:pos].decode("utf-8", "replace"), pos


def parse_model_description(data):
    """(manufacturer, model, version) from GetModelDescription's answer."""
    manufacturer, pos = read_string(data, 0)
    model, pos = read_string(data, pos)
    version, _ = read_string(data, pos)
    return manufacturer, model, version


def parse_model_guid(data):
    """GetModelGUID: reserved byte, manufacturer code (3 bytes, its IEEE OUI), model code (4
    bytes), as hex: "00-1C-44 / 0000012A". (A newer device puts a length in front: skipped.)"""
    raw = data[-8:] if len(data) >= 8 else data
    if len(raw) < 8:
        return None
    return "%s / %s" % ("-".join("%02X" % b for b in raw[1:4]), raw[4:8].hex().upper())


CALLS = (("model", 3, 6), ("serial", 3, 3), ("name", 3, 4), ("role", 3, 7),
         ("state", 3, 13), ("revision", 3, 20), ("guid", 3, 2))


def read(ip, port, timeout=2.0, connect=None):
    """Read an AES70 device's description: {"system": "aes70", "manufacturer", "model",
    "version", "serial", "name", "role", "state", "revision", "guid"}; a value the device does not
    give is left out. Raises Aes70Error if it does not answer. `connect(address, timeout)`:
    for tests (socket.create_connection)."""
    # (From this computer's card on the device's network, whatever the routing table says.)
    connect = connect or (lambda address, wait: socket.create_connection(
        address, wait, source_address=netif.source_address(address[0])))
    try:
        sock = connect((ip, int(port)), timeout)
    except OSError as err:
        raise Aes70Error("%s:%s: %s" % (ip, port, err)) from err
    answers = {}
    try:
        sock.settimeout(timeout)
        sock.sendall(b"".join(command(n + 1, DEVICE_MANAGER, level, index)
                              for n, (_, level, index) in enumerate(CALLS)))
        buffer = b""
        while len(answers) < len(CALLS):
            chunk = sock.recv(65536)
            if not chunk:
                break
            found, buffer = parse_responses(buffer + chunk)
            answers.update(found)
    except socket.timeout:
        pass  # (what answered is kept)
    except OSError as err:
        raise Aes70Error("%s:%s: %s" % (ip, port, err)) from err
    finally:
        sock.close()
    if not answers:
        raise Aes70Error("%s:%s: no OCP.1 answer" % (ip, port))
    out = {"system": "aes70"}
    for n, (key, _, _) in enumerate(CALLS):
        status, data = answers.get(n + 1, (None, b""))
        if status != 0 or not data:
            continue
        try:
            if key == "model":
                out["manufacturer"], out["model"], out["version"] = \
                    parse_model_description(data)
            elif key == "state":
                bits = struct.unpack(">H", data[:2])[0]
                out["state"] = ", ".join(t for b, t in STATES.items()
                                         if bits & (1 << b)) or "Operational"
            elif key == "guid":
                out["guid"] = parse_model_guid(data)
            else:
                out[key] = read_string(data)[0]
        except (struct.error, Aes70Error, IndexError):
            continue  # one unreadable answer: the others still count
    return out
