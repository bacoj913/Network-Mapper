"""AES70 (OCA), the control protocol of OMNEO devices (RTS intercom: ODIN, OMS, KP keypanels;
Bosch, Electro-Voice and Dynacord) and of others: the device's own description, read from its
Device Manager over OCP.1 (TCP).

A device announces its OCP.1 port over mDNS as _oca._tcp. Read only, from the managers every
AES70 device has at fixed object numbers:

    Device Manager (1)
    3.1  GetOcaVersion        3.2  GetModelGUID         3.3  GetSerialNumber
    3.4  GetDeviceName        3.6  GetModelDescription  (manufacturer, model, version)
    3.7  GetDeviceRole        3.9  GetUserInventoryCode 3.13 GetState
    3.15 GetResetCause        3.17 GetMessage           3.20 GetDeviceRevisionID
    Firmware Manager (3)
    3.1  GetComponentVersions (major, minor, build, component, for each component)
    Power Manager (5)
    3.1  GetState             (none, working, standby, off)

A device's own objects (an ODIN's ports, a keypanel's keys) are not in the standard: not read.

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
FIRMWARE_MANAGER = 3
POWER_MANAGER = 5
STATES = {0: "Operational", 1: "Disabled", 2: "Error", 3: "Initializing", 4: "Updating"}
RESET_CAUSES = {0: "Power on", 1: "Internal error", 2: "Upgrade", 3: "External request"}
POWER_STATES = {0: "None", 1: "Working", 2: "Standby", 3: "Off"}
# Firmware components (AES70's OcaComponent): 0 the boot loader, then the device's own.
COMPONENTS = {0: "Boot Loader"}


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


# (key, object number, method level, method index)
CALLS = (("model", DEVICE_MANAGER, 3, 6), ("serial", DEVICE_MANAGER, 3, 3),
         ("name", DEVICE_MANAGER, 3, 4), ("role", DEVICE_MANAGER, 3, 7),
         ("state", DEVICE_MANAGER, 3, 13), ("revision", DEVICE_MANAGER, 3, 20),
         ("guid", DEVICE_MANAGER, 3, 2), ("oca_version", DEVICE_MANAGER, 3, 1),
         ("inventory", DEVICE_MANAGER, 3, 9), ("reset_cause", DEVICE_MANAGER, 3, 15),
         ("message", DEVICE_MANAGER, 3, 17), ("firmware", FIRMWARE_MANAGER, 3, 1),
         ("power", POWER_MANAGER, 3, 1))


def parse_versions(data):
    """GetComponentVersions: [{"component", "version"}] ("Boot Loader", "1.2.345")."""
    count = struct.unpack_from(">H", data, 0)[0]
    out = []
    for n in range(count):
        major, minor, build, component = struct.unpack_from(">IIIH", data, 2 + 14 * n)
        out.append({"component": COMPONENTS.get(component, "Component %d" % component),
                    "version": "%d.%d.%d" % (major, minor, build)})
    return out


def read(ip, port, timeout=2.0, connect=None):
    """Read an AES70 device's description: {"system": "aes70", "manufacturer", "model",
    "version", "serial", "name", "role", "state", "revision", "guid", "oca_version",
    "inventory", "reset_cause", "message", "firmware": [{"component", "version"}], "power"}; a
    value the device does not give is left out. Raises Aes70Error if it does not answer.
    `connect(address, timeout)`: for tests (socket.create_connection)."""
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
        sock.sendall(b"".join(command(n + 1, target, level, index)
                              for n, (_, target, level, index) in enumerate(CALLS)))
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
    for n, (key, _, _, _) in enumerate(CALLS):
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
            elif key == "oca_version":
                out[key] = str(struct.unpack(">H", data[:2])[0])
            elif key == "reset_cause":
                out[key] = RESET_CAUSES.get(data[0], str(data[0]))
            elif key == "power":
                out[key] = POWER_STATES.get(data[0], str(data[0]))
            elif key == "firmware":
                out[key] = parse_versions(data)
            else:
                out[key] = read_string(data)[0]
        except (struct.error, Aes70Error, IndexError):
            continue  # one unreadable answer: the others still count
    return out


# --- the object tree (python -m dante_mapper.aes70 ADDRESS [PORT] --tree) ------------------

ROOT_BLOCK = 100  # every device's root block
# Class names (AES70 class IDs) for the list; others are shown by ID.
CLASSES = {"1": "Root", "1.1": "Worker", "1.1.1": "Actuator", "1.1.2": "Sensor",
           "1.1.3": "Block", "1.1.2.1": "Basic Sensor", "1.1.2.2": "Level Sensor",
           "1.1.2.3": "Audio Level Sensor", "1.1.2.4": "Time Interval Sensor",
           "1.1.2.5": "Frequency Sensor", "1.1.2.6": "Temperature Sensor",
           "1.1.2.7": "Identification Sensor", "1.1.2.8": "Voltage Sensor",
           "1.1.2.9": "Current Sensor", "1.1.2.10": "Impedance Sensor",
           "1.1.2.11": "Gain Sensor", "1.2": "Agent", "1.3": "Manager"}


def parse_members(data, recursive=True):
    """GetMembersRecursive (an OcaBlockMember each: the object's number, its class ID and
    version, then its container's number), or GetMembers (no container): [(object number,
    class ID "1.1.2.6", container or None)]."""
    count = struct.unpack_from(">H", data, 0)[0]
    pos, out = 2, []
    for _ in range(count):
        number, fields = struct.unpack_from(">IH", data, pos)
        pos += 6
        class_id = ".".join(str(x) for x in struct.unpack_from(">%dH" % fields, data, pos))
        pos += 2 * fields + 2  # (and the class version)
        container = None
        if recursive:
            container = struct.unpack_from(">I", data, pos)[0]
            pos += 4
        out.append((number, class_id, container))
    return out


def _calls(sock, commands, timeout):
    """Send commands [(target, level, index)] and collect the answers: [(status, data)] in
    their order (status None: not answered in time)."""
    sock.sendall(b"".join(command(n + 1, target, level, index)
                          for n, (target, level, index) in enumerate(commands)))
    answers, buffer = {}, b""
    sock.settimeout(timeout)
    try:
        while len(answers) < len(commands):
            chunk = sock.recv(65536)
            if not chunk:
                break
            found, buffer = parse_responses(buffer + chunk)
            answers.update(found)
    except socket.timeout:
        pass
    return [answers.get(n + 1, (None, b"")) for n in range(len(commands))]


def tree(ip, port, timeout=5.0, connect=None):
    """Every object in the device: [(object number, class ID, class name, container, role)],
    from its root block (GetMembersRecursive, 3.6; else GetMembers, 3.5, block by block)
    and each object's role (GetRole, 1.5). No values are read."""
    connect = connect or (lambda address, wait: socket.create_connection(
        address, wait, source_address=netif.source_address(address[0])))
    try:
        sock = connect((ip, int(port)), timeout)
    except OSError as err:
        raise Aes70Error("%s:%s: %s" % (ip, port, err)) from err
    try:
        (status, data), = _calls(sock, [(ROOT_BLOCK, 3, 6)], timeout)
        if status == 0:
            members = parse_members(data)
        else:  # (no GetMembersRecursive: each block's members in turn)
            members, blocks = [], [ROOT_BLOCK]
            while blocks:
                block = blocks.pop(0)
                (status, data), = _calls(sock, [(block, 3, 5)], timeout)
                if status != 0:
                    continue
                for number, class_id, _ in parse_members(data, recursive=False):
                    members.append((number, class_id, block))
                    if class_id.startswith("1.1.3"):
                        blocks.append(number)
        roles = _calls(sock, [(number, 1, 5) for number, _, _ in members], timeout) \
            if members else []
    except OSError as err:
        raise Aes70Error("%s:%s: %s" % (ip, port, err)) from err
    finally:
        sock.close()
    out = []
    for (number, class_id, container), (status, data) in zip(members, roles):
        name = next((CLASSES[c] for c in sorted(CLASSES, key=len, reverse=True)
                     if class_id == c), "")
        role = read_string(data)[0] if status == 0 and data else ""
        out.append((number, class_id, name, container, role))
    return out


if __name__ == "__main__":
    import sys
    args = [a for a in sys.argv[1:] if a != "--tree"]
    if "--tree" not in sys.argv[1:] or not 1 <= len(args) <= 2:
        print("List an AES70 device's objects (class and role, no values):\n"
              "  python -m dante_mapper.aes70 ADDRESS [PORT] --tree\n"
              "PORT: the one it announces as _oca._tcp (default 65000).")
        sys.exit(2)
    try:
        objects = tree(args[0], args[1] if len(args) > 1 else 65000)
    except Aes70Error as err:
        print(err)
        sys.exit(1)
    print("%d objects" % len(objects))
    print("%-10s %-10s %-14s %-22s %s" % ("Object", "Container", "Class", "Class Name", "Role"))
    for number, class_id, name, container, role in objects:
        print("%-10d %-10s %-14s %-22s %s" % (number, "" if container is None else container,
                                              class_id, name, role))
