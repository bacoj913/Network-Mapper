"""A fake Milan entity on a raw socket, for the tests (Linux, root, loopback interface)."""

import socket
import struct
import threading

from dante_mapper import avb

STRINGS_BASE = 2  # where the fake entity's STRINGS descriptors start


class FakeEntity:
    """Answers ADP discover, READ_DESCRIPTOR(ENTITY), GET_MILAN_INFO, SET_CONTROL,
    GET_COUNTERS and ACMP GET_RX_STATE like a Milan amplifier with 1 talker and 2 listener
    streams. `counters` sets counter values: {(descriptor type, index): {bit: value}}."""

    def __init__(self, ifname="lo", entity_id="001b92fffe010203", mac="00:1b:92:01:02:03",
                 name="AMP-AVB", bound_to=None, milan=True, grandmaster="001b92fffe0000aa",
                 counters=None, vendor="L-Acoustics", model="LA7.16i", link_delay_ns=61):
        """Open a raw AVDECC socket on `ifname` and start answering in a background thread.
        `bound_to`: (talker entity id, talker stream) listener 0 is connected to, if any."""
        self.entity_id = bytes.fromhex(entity_id)
        self.mac = avb.mac_bytes(mac)
        self.name = name
        self.bound_to = bound_to  # (talker entity id hex, talker uid) for listener 0
        self.milan = milan
        self.grandmaster = bytes.fromhex(grandmaster)
        self.identify_values = []
        self.connects = []  # (connect?, listener uid) as asked
        self.counters = counters if counters is not None else {}
        self.registered = None  # (controller MAC, controller entity id) told of changes
        self.link_delay_ns = link_delay_ns  # gPTP's measured delay on its link (GET_AVB_INFO)
        self.commands = []  # every AEM command type received, in order
        self.vendor, self.model = vendor, model
        self.sock = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(avb.ETHERTYPE))
        self.sock.bind((ifname, avb.ETHERTYPE))
        self.sock.settimeout(0.2)
        self.running = True
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _send(self, dst, pdu):
        """Send one AVDECC message to `dst` in an Ethernet frame from this entity's MAC."""
        self.sock.send(avb.ethernet(dst, self.mac, pdu))

    def changed(self):
        """Tell the registered controller something changed: an unsolicited response (a
        SET_CONTROL, as if its front panel were used)."""
        if self.registered is None:
            return
        src, controller = self.registered
        body = struct.pack(">HHH", avb.CMD_SET_CONTROL | avb.UNSOLICITED, 0x001A, 0) + b"\x00"
        self._send(src, avb.control_header(avb.SUBTYPE_AECP, avb.AECP_AEM_RESPONSE, 0,
                                           10 + len(body), self.entity_id) + controller +
                   b"\x00\x00" + body)

    def adp_available(self):
        """This entity's ADP ENTITY_AVAILABLE advertisement: 1 talker and 2 listener streams."""
        # After the header: entity model id, capabilities (with AEM and Milan's bits), the
        # talker and listener streams and their capabilities, then the gPTP grandmaster.
        body = (b"\x00\x1b\x92\x00\x00\x00\x00\x01" + struct.pack(">I", 0x0000C588 | 0x4000) +
                struct.pack(">HHHH", 1, 0x4001, 2, 0x4001) + struct.pack(">II", 0, 7) +
                self.grandmaster + bytes([0, 0]) + struct.pack(">HHH", 0, 3, 0) + bytes(8) +
                bytes(4))
        return avb.control_header(avb.SUBTYPE_ADP, avb.ADP_AVAILABLE, 5, 56,
                                  self.entity_id) + body

    def entity_descriptor(self):
        """The ENTITY descriptor (312 bytes): its id, name, vendor and model strings, firmware and
        serial number."""
        d = bytearray(312)
        d[4:12] = self.entity_id
        d[48:48 + len(self.name)] = self.name.encode()
        d[112:116] = struct.pack(">HH", 0, 1)  # vendor: strings[0][0], model: strings[0][1]
        d[116:121] = b"2.1.0"
        d[244:250] = b"SN1234"
        d[308:310] = b"\x00\x01"
        return bytes(d)

    def descriptor(self, kind, index):
        """ENTITY, the one LOCALE (its strings from STRINGS 2) and STRINGS 2; else None. The
        strings do not start at 0, so a reader that ignores the locale's base_strings misses
        them."""
        if kind == avb.DESCRIPTOR_ENTITY:
            return self.entity_descriptor()
        if kind == avb.DESCRIPTOR_LOCALE and index == 0:
            # Type and index (4), locale_identifier (64), number_of_strings, base_strings.
            d = bytearray(72)
            d[0:2] = struct.pack(">H", kind)
            d[4:9] = b"en-US"
            d[68:72] = struct.pack(">HH", 1, STRINGS_BASE)
            return bytes(d)
        if kind == avb.DESCRIPTOR_STRINGS and index == STRINGS_BASE:
            d = bytearray(4 + 7 * 64)
            d[0:2] = struct.pack(">H", kind)
            for i, text in enumerate((self.vendor, self.model)):
                d[4 + i * 64:4 + i * 64 + len(text)] = text.encode()
            return bytes(d)
        return None

    def counters_body(self, head):
        """command type, descriptor type and index, counters_valid, 32 counters."""
        kind, index = struct.unpack(">HH", head[2:6])
        valid = {avb.DESCRIPTOR_STREAM_INPUT: avb.STREAM_INPUT_COUNTERS,
                 avb.DESCRIPTOR_AVB_INTERFACE: avb.AVB_INTERFACE_COUNTERS,
                 avb.DESCRIPTOR_CLOCK_DOMAIN: avb.CLOCK_DOMAIN_COUNTERS}.get(kind)
        if valid is None or (kind == avb.DESCRIPTOR_STREAM_INPUT and index > 1):
            return None
        values = [0] * 32
        for bit, value in self.counters.get((kind, index), {}).items():
            values[bit] = value
        mask = sum(1 << bit for bit in valid)
        return head + struct.pack(">I32I", mask, *values)

    def _run(self):
        """Answer whatever arrives addressed to this entity (or to everyone), until closed."""
        while self.running:
            try:
                frame = self.sock.recv(2048)
            except (socket.timeout, OSError):
                continue
            # The Ethernet header: destination (0-5), source (6-11), EtherType (12-13).
            src, pdu = frame[6:12], frame[14:]
            if not pdu:
                continue
            if pdu[0] == avb.SUBTYPE_ADP and pdu[1] & 0x0F == avb.ADP_DISCOVER:
                self._send(avb.ADP_ACMP_MULTICAST, self.adp_available())
            elif pdu[0] == avb.SUBTYPE_AECP and pdu[4:12] == self.entity_id:
                mtype = pdu[1] & 0x0F
                controller, seq = pdu[12:20], pdu[20:22]
                if mtype == avb.AECP_AEM_COMMAND:
                    command = struct.unpack(">H", pdu[22:24])[0]
                    self.commands.append(command)
                    if command == avb.CMD_READ_DESCRIPTOR:
                        kind, index = struct.unpack(">HH", pdu[28:32])
                        descriptor = self.descriptor(kind, index)
                        if descriptor is None:
                            continue
                        body = pdu[22:28] + descriptor
                    elif command == avb.CMD_GET_COUNTERS:
                        body = self.counters_body(pdu[22:28])
                        if body is None:
                            continue
                    elif command == avb.CMD_SET_CONTROL:
                        self.identify_values.append(pdu[28])
                        body = pdu[22:29]
                    elif command == avb.CMD_GET_AVB_INFO:
                        body = pdu[22:28] + self.grandmaster + struct.pack(
                            ">IBBH", self.link_delay_ns, 0, 0, 0)
                    elif command == avb.CMD_GET_AS_PATH:  # the grandmaster, then one switch
                        path = [self.grandmaster, bytes.fromhex("001b92fffe0000bb")]
                        body = pdu[22:26] + struct.pack(">H", len(path)) + b"".join(path)
                    elif command == avb.CMD_REGISTER_UNSOLICITED_NOTIFICATION:
                        self.registered = (src, controller)
                        body = pdu[22:24]
                    else:
                        continue
                    reply = avb.control_header(avb.SUBTYPE_AECP, avb.AECP_AEM_RESPONSE, 0,
                                               10 + len(body), self.entity_id) + controller + \
                        seq + body
                    self._send(src, reply)
                elif mtype == avb.AECP_VU_COMMAND and self.milan:
                    body = avb.MILAN_PROTOCOL + struct.pack(">HHIII", 0, 0, 1, 1, 0x01020000)
                    reply = avb.control_header(avb.SUBTYPE_AECP, avb.AECP_VU_RESPONSE, 0,
                                               10 + len(body), self.entity_id) + controller + \
                        seq + body
                    self._send(src, reply)
            elif pdu[0] == avb.SUBTYPE_ACMP and pdu[1] & 0x0F in (
                    avb.ACMP_CONNECT_RX_COMMAND, avb.ACMP_DISCONNECT_RX_COMMAND) \
                    and pdu[28:36] == self.entity_id:
                # A controller binding (or unbinding) one of our stream inputs.
                connect = pdu[1] & 0x0F == avb.ACMP_CONNECT_RX_COMMAND
                uid = struct.unpack(">H", pdu[38:40])[0]
                reply = bytearray(pdu[:56])
                reply[1] = avb.ACMP_CONNECT_RX_RESPONSE if connect else \
                    avb.ACMP_DISCONNECT_RX_RESPONSE
                if uid > 1:
                    reply[2] = (11 << 3) | (reply[2] & 0x07)  # no such stream input
                elif uid == 0:
                    self.bound_to = (pdu[20:28].hex(), struct.unpack(">H", pdu[36:38])[0]) \
                        if connect else None
                self.connects.append((connect, uid))
                self._send(avb.ADP_ACMP_MULTICAST, bytes(reply))
            elif pdu[0] == avb.SUBTYPE_ACMP and pdu[1] & 0x0F == avb.ACMP_GET_RX_STATE_COMMAND \
                    and pdu[28:36] == self.entity_id:
                reply = bytearray(pdu[:56])
                reply[1] = avb.ACMP_GET_RX_STATE_RESPONSE
                uid = struct.unpack(">H", pdu[38:40])[0]
                if uid == 0 and self.bound_to:
                    reply[20:28] = bytes.fromhex(self.bound_to[0])
                    reply[36:38] = struct.pack(">H", self.bound_to[1])
                    reply[46:48] = b"\x00\x01"
                self._send(avb.ADP_ACMP_MULTICAST, bytes(reply))

    def close(self):
        """Stop answering and close the socket."""
        self.running = False
        self.thread.join(1)
        self.sock.close()
