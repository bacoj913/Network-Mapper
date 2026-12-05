"""Read a Dante device's name, channel counts and receive subscriptions over ARC (UDP 4440).

Packet layout, as documented by the public-domain network-audio-controller project
(github.com/chris-ritsen/network-audio-controller):

    request   protocol(2) length(2) message_id(2) opcode(2) body...
    response  protocol(2) length(2) message_id(2) opcode(2) result(2) body...

All fields are big-endian. Result 1 is success; 0x8112 is success with more pages. Strings in a
response are NUL-terminated and referenced by 16-bit offsets from the start of the response.

    0x1002  device name           body 00 00 -> name
    0x1000  channel counts        body 00 00 -> tx count at byte 12, rx count at byte 14
    0x3000  receive channels      body 00 00 00 01 <first channel> 00 00, 16 channels per page
    0x3010  subscribe             body 00 00 02 <count>, then for each: 00 <rx channel>
                                  <tx channel name pointer> <tx device name pointer>, padded
                                  to 44 bytes, then the NUL-terminated names (pointers from
                                  the start of the packet)
    0x3014  unsubscribe           body <count (4 bytes)> <rx channel (4 bytes)>...

A receive channel record is 20 bytes: channel number, flags, -, tx channel name pointer,
tx device name pointer, rx channel name pointer, rx status, subscription status, ...
A tx device name of "." means the channel is subscribed to the device itself.

Identify (flash the device's panel LEDs) is a fixed "settings" packet to UDP 8700: protocol 0xFFFF,
then the vendor string "Audinate" and command 0x0731 with value 0x64. The device does not reply.
"""

import socket
import struct

from . import netif

ARC_PORT = 4440  # Dante's control protocol (names, channels, subscriptions)
SETTINGS_PORT = 8700  # Dante's "settings" port, used for identify
PROTOCOL_ID = 0x27FF  # the protocol word every ARC request starts with

OPCODE_CHANNEL_COUNT = 0x1000
OPCODE_DEVICE_NAME = 0x1002
OPCODE_RX_CHANNELS = 0x3000
OPCODE_SUBSCRIBE = 0x3010
OPCODE_UNSUBSCRIBE = 0x3014
SUBSCRIBE_RECORDS_SIZE = 44  # the records part of a subscribe body, before the names

RESULT_SUCCESS = 0x0001
RESULT_MORE_PAGES = 0x8112

RX_RECORD_SIZE = 20  # bytes in one receive channel record
RX_PER_PAGE = 16  # receive channels the device returns per 0x3000 request
HEADER_SIZE = 10  # a response header: protocol, length, message id, opcode, result

# Subscription status codes (receive channel record, byte 14).
SUBSCRIPTION_STATUS = {
    0x0000: ("none", "Not subscribed"),
    0x0001: ("warning", "Unresolved: transmitter not found"),
    0x0002: ("progress", "Resolved, setting up"),
    0x0003: ("error", "Resolve failed"),
    0x0004: ("ok", "Subscribed to itself"),
    0x0005: ("error", "Source channel not on the network"),
    0x0007: ("none", "Idle"),
    0x0008: ("progress", "Setting up the flow"),
    0x0009: ("ok", "Subscribed (unicast)"),
    0x000A: ("ok", "Subscribed (multicast)"),
    0x000E: ("ok", "Manually configured"),
    0x000F: ("error", "No connection to the transmitter"),
    0x0010: ("error", "Channel formats do not match"),
    0x0011: ("error", "Flow formats do not match"),
    0x0012: ("error", "Receiver out of flows"),
    0x0013: ("error", "Receiver could not set up the flow"),
    0x0014: ("error", "Transmitter out of flows"),
    0x0015: ("error", "Transmitter could not set up the flow"),
    0x0016: ("error", "Receiver bandwidth exceeded"),
    0x0017: ("error", "Transmitter bandwidth exceeded"),
    0x0018: ("error", "Transmitter rejected the address (possibly ARP)"),
    0x0019: ("error", "Transmitter rejected the request"),
    0x001A: ("error", "Latency too high for the receiver"),
    0x001B: ("error", "Different clock domains"),
    0x001C: ("error", "Unsupported feature"),
    0x001D: ("error", "Receiver link down"),
    0x001E: ("error", "Transmitter link down"),
    0x001F: ("error", "No suitable protocol"),
    0x0020: ("error", "No such channel"),
    0x0021: ("error", "Transmitter scheduler failure (possibly a 100 Mb/s link)"),
    0x0022: ("error", "Self-subscription not allowed"),
    0x0023: ("warning", "Transmitter not ready"),
    0x0024: ("warning", "Receiver not ready"),
    0x0025: ("error", "Transmitter unicast limit reached"),
    0x0026: ("error", "Encryption not supported"),
}
STATUS_UNICAST = 0x0009
STATUS_MULTICAST = 0x000A


class ArcError(Exception):
    """A device did not answer, or answered with an error or with data that cannot be parsed."""


def build_request(opcode, body, message_id, protocol_id=PROTOCOL_ID):
    """An ARC request: the 8-byte header (whose length includes the header), then the body."""
    length = 8 + len(body)
    return struct.pack(">HHHH", protocol_id, length, message_id, opcode) + body


def device_name_request(message_id):
    """Request 0x1002: the device's Dante name."""
    return build_request(OPCODE_DEVICE_NAME, b"\x00\x00", message_id)


def channel_count_request(message_id):
    """Request 0x1000: the device's numbers of transmit and receive channels."""
    return build_request(OPCODE_CHANNEL_COUNT, b"\x00\x00", message_id)


def rx_channels_request(first_channel, message_id):
    """Request 0x3000: one page of receive channels, starting at `first_channel`."""
    body = struct.pack(">HHHH", 0, 1, first_channel, 0)
    return build_request(OPCODE_RX_CHANNELS, body, message_id)


def subscribe_request(subscriptions, message_id):
    """Subscribe receive channels: [(rx channel number, tx channel name, tx device name)].
    A tx device name of "." is the device itself."""
    if not 1 <= len(subscriptions) <= 16:
        raise ArcError("between 1 and 16 channels can be subscribed at a time")
    # Body: a 4-byte head and a 6-byte record per channel (padded to at least 44 bytes),
    # then the names the records point to. Pointers count from the start of the packet,
    # so they also include the 8-byte request header.
    records_size = max(SUBSCRIBE_RECORDS_SIZE, 4 + 6 * len(subscriptions))
    names = b""
    records = b""
    for rx, tx_channel, tx_device in subscriptions:
        if not 1 <= rx <= 255:
            raise ArcError("receive channel %d cannot be subscribed this way" % rx)
        pointers = []
        for text in (tx_channel, tx_device):
            pointers.append(8 + records_size + len(names))
            names += text.encode("utf-8") + b"\x00"
        records += struct.pack(">BBHH", 0, rx, *pointers)
    body = struct.pack(">HBB", 0, 2, len(subscriptions)) + records
    body += bytes(records_size - len(body)) + names
    return build_request(OPCODE_SUBSCRIBE, body, message_id)


def unsubscribe_request(rx_channels, message_id):
    """Clear the subscriptions of these receive channels."""
    if not rx_channels:
        raise ArcError("no channels to unsubscribe")
    body = struct.pack(">I", len(rx_channels)) + b"".join(
        struct.pack(">I", rx) for rx in rx_channels)
    return build_request(OPCODE_UNSUBSCRIBE, body, message_id)


def parse_header(response):
    """(protocol, message_id, opcode, result) of a response."""
    if len(response) < HEADER_SIZE:
        raise ArcError("short response")
    protocol, length, message_id, opcode, result = struct.unpack(">HHHHH", response[:10])
    return protocol, message_id, opcode, result


def _check(response, opcode, results=(RESULT_SUCCESS,)):
    """Raise ArcError unless the response is for `opcode` and its result is acceptable."""
    _, _, got_opcode, result = parse_header(response)
    if got_opcode != opcode:
        raise ArcError("unexpected opcode 0x%04x" % got_opcode)
    if result not in results:
        raise ArcError("the device returned result 0x%04x" % result)


def string_at(response, pointer):
    """The NUL-terminated string at `pointer` (an offset into the response), or None."""
    if pointer == 0 or pointer >= len(response):
        return None
    end = response.find(b"\x00", pointer)
    if end < 0:
        end = len(response)
    return response[pointer:end].decode("utf-8", "replace")


def parse_device_name(response):
    """The device name from a 0x1002 response."""
    _check(response, OPCODE_DEVICE_NAME)
    return response[HEADER_SIZE:].split(b"\x00", 1)[0].decode("utf-8", "replace")


def parse_channel_count(response):
    """(tx count, rx count)."""
    _check(response, OPCODE_CHANNEL_COUNT)
    if len(response) < 16:
        raise ArcError("short channel count response")
    tx, rx = struct.unpack(">HH", response[12:16])
    return tx, rx


def parse_rx_page(response):
    """Receive channels in one page, as dicts, and whether more pages follow."""
    _check(response, OPCODE_RX_CHANNELS, (RESULT_SUCCESS, RESULT_MORE_PAGES))
    _, _, _, result = parse_header(response)
    body = response[HEADER_SIZE:]
    if len(body) < 2:
        raise ArcError("short receive channel page")
    # Body: one ignored byte, the record count, then 20-byte records.
    count = body[1]
    channels = []
    for i in range(count):
        start = 2 + i * RX_RECORD_SIZE
        record = body[start:start + RX_RECORD_SIZE]
        if len(record) < 16:
            raise ArcError("truncated receive channel record")
        # Bytes 0-4 number and flags, 4-6 unused, then four pointers/codes and the status.
        number, flags = struct.unpack(">HH", record[0:4])
        tx_channel_ptr, tx_device_ptr, rx_channel_ptr, rx_status, status = struct.unpack(
            ">HHHHH", record[6:16])
        tx_device = string_at(response, tx_device_ptr)
        severity, label = SUBSCRIPTION_STATUS.get(status, ("warning", "Status 0x%04x" % status))
        channels.append({
            "number": number,
            "name": string_at(response, rx_channel_ptr),
            "tx_channel": string_at(response, tx_channel_ptr),
            "tx_device": tx_device,
            "self": tx_device == "." or status == 0x0004,
            "status": status,
            "severity": severity,
            "status_text": label,
            "transport": ("unicast" if status == STATUS_UNICAST else
                          "multicast" if status == STATUS_MULTICAST else None),
        })
    return channels, result == RESULT_MORE_PAGES


def identify_request(message_id):
    """The identify packet for UDP 8700: protocol 0xFFFF, length, message id, then a fixed
    body with the vendor string "Audinate" and command 0x0731 carrying value 0x64."""
    body = (b"\x00\x00" + bytes(8) + b"Audinate" + b"\x07\x31" +
            b"\x00\x63\x00\x00\x00\x64")
    return struct.pack(">HHH", 0xFFFF, 6 + len(body), message_id) + body


def identify(ip, message_id=0x4D49):
    """Make a Dante device flash its identify LEDs (for a few seconds, as set by the device)."""
    sock = netif.udp_socket(ip)  # (out of the card the device is on)
    try:
        sock.sendto(identify_request(message_id), (ip, SETTINGS_PORT))
    finally:
        sock.close()


class ArcClient:
    """Communicates with one device. Each call sends one request and waits for its response."""

    def __init__(self, ip, port=ARC_PORT, timeout=1.0, retries=2):
        self.ip = ip
        self.port = port
        self.timeout = timeout
        self.retries = retries
        self._message_id = 0x4D00

    def _request(self, build):
        """Send the request that `build(message_id)` returns and return the matching response,
        retrying on timeout. Raises ArcError if the device never answers."""
        last = None
        for card in netif.udp_cards(self.ip):  # (each card on its subnet: two VLANs can share one)
            sock = netif.udp_socket(self.ip, self.timeout, card)
            try:
                for _ in range(self.retries + 1):
                    # A new 16-bit id for each attempt (never 0), so that late answers to an
                    # earlier attempt are ignored.
                    self._message_id = (self._message_id + 1) & 0xFFFF or 1
                    message_id = self._message_id
                    try:
                        sock.sendto(build(message_id), (self.ip, self.port))
                        while True:
                            data, _ = sock.recvfrom(4096)
                            if len(data) >= HEADER_SIZE and \
                                    parse_header(data)[1] == message_id:
                                netif.remember_card(self.ip, card and card[1])
                                return data
                    except (socket.timeout, OSError) as err:
                        # (Windows reports a refusal, ICMP port unreachable, as a reset.)
                        last = err
            finally:
                sock.close()
        raise ArcError("%s: no answer (%s)" % (self.ip, last))

    def device_name(self):
        """The device's Dante name."""
        return parse_device_name(self._request(device_name_request))

    def channel_count(self):
        """(tx count, rx count)."""
        return parse_channel_count(self._request(channel_count_request))

    def rx_channels(self, rx_count):
        """Every receive channel, as dicts, read 16 at a time."""
        channels = []
        first = 1
        while first <= rx_count:
            page, more = parse_rx_page(self._request(
                lambda mid, first=first: rx_channels_request(first, mid)))
            channels.extend(page)
            if not page:
                break
            first += RX_PER_PAGE
        return channels

    def subscribe(self, subscriptions):
        """Subscribe [(rx channel number, tx channel name, tx device name)], 16 at a time."""
        for i in range(0, len(subscriptions), 16):
            _check(self._request(lambda mid, part=subscriptions[i:i + 16]:
                                 subscribe_request(part, mid)), OPCODE_SUBSCRIBE)

    def unsubscribe(self, rx_channels):
        """Clear the subscriptions of these receive channel numbers, 64 at a time."""
        for i in range(0, len(rx_channels), 64):
            _check(self._request(lambda mid, part=rx_channels[i:i + 64]:
                                 unsubscribe_request(part, mid)), OPCODE_UNSUBSCRIBE)

    def read_all(self):
        """The name, tx/rx counts, receive channels, sample rate and latency; any part that
        cannot be read is omitted."""
        info = {"errors": []}
        for key, call in (("arc_name", self.device_name), ("counts", self.channel_count)):
            try:
                info[key] = call()
            except (ArcError, OSError) as err:
                info["errors"].append(str(err))
        try:  # its sample rate and latency (a device with no transmit channels announces none)
            if "arc_name" not in info and "counts" not in info:
                raise ArcError("not answering")  # (no wait for a device that is not there)
            from . import dantesettings
            for key, value in dantesettings.parse_settings(
                    self._request(dantesettings.settings_request)).items():
                if key in ("sample_rate", "latency_ms"):
                    info[key] = value
        except (ArcError, OSError, ValueError):
            pass  # (not every device answers it: no error to report)
        if "counts" in info:
            info["tx_count"], info["rx_count"] = info.pop("counts")
            if info["rx_count"]:
                try:
                    info["rx_channels"] = self.rx_channels(min(info["rx_count"], 1024))
                except (ArcError, OSError) as err:
                    info["errors"].append(str(err))
        return info
