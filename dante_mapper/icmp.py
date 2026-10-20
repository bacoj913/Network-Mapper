"""Many pings at once from one socket: which addresses answer, for detecting devices that go
offline.

macOS (and Linux, where the system allows it) lets any program send pings over an ICMP
"datagram" socket, without administrator rights. One echo request goes to each address; the replies
are matched by the address they come from. Where no such socket can be opened, each address
is pinged with the system's ping command instead.
"""

import concurrent.futures
import os
import select
import socket
import struct
import time

ECHO_REQUEST = 8
ECHO_REPLY = 0


def checksum(data):
    """The Internet checksum (RFC 1071) of `data`."""
    if len(data) % 2:
        data += b"\x00"
    total = sum(struct.unpack("!%dH" % (len(data) // 2), data))
    total = (total >> 16) + (total & 0xFFFF)
    total += total >> 16
    return ~total & 0xFFFF


def echo_request(ident, seq, payload=b"network-mapper"):
    """An ICMP echo request packet."""
    header = struct.pack("!BBHHH", ECHO_REQUEST, 0, 0, ident & 0xFFFF, seq & 0xFFFF)
    return struct.pack("!BBHHH", ECHO_REQUEST, 0, checksum(header + payload), ident & 0xFFFF,
                       seq & 0xFFFF) + payload


def is_reply(packet):
    """True if `packet` (with or without its IPv4 header, as systems differ) is an echo
    reply."""
    if packet and packet[0] >> 4 == 4:  # an IPv4 header first (macOS): skip it
        packet = packet[(packet[0] & 0x0F) * 4:]
    return bool(packet) and packet[0] == ECHO_REPLY


def open_socket():
    """An ICMP socket that needs no administrator rights, or None if the system refuses one."""
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_ICMP)
    except (OSError, AttributeError):
        try:  # running as root (or with that privilege) on a system that refuses the above
            sock = socket.socket(socket.AF_INET, socket.SOCK_RAW, socket.IPPROTO_ICMP)
        except (OSError, AttributeError):
            return None
    sock.setblocking(False)
    return sock


class Sweeper:
    """Pings a list of addresses once each, together; reuses one socket."""

    def __init__(self):
        """No socket yet; it is opened on the first sweep."""
        self.sock = None
        self.tried = False
        self.seq = 0
        self.ident = os.getpid()

    def sweep(self, ips, timeout=0.8):
        """The addresses among `ips` that answer within `timeout` seconds."""
        ips = list(dict.fromkeys(ips))
        if not ips:
            return set()
        if not self.tried:
            self.tried = True
            self.sock = open_socket()
        if self.sock is None:
            return self._with_command(ips, timeout)
        self.seq += 1
        packet = echo_request(self.ident, self.seq)
        for ip in ips:
            try:
                self.sock.sendto(packet, (ip, 0))
            except OSError:
                pass  # no route or an invalid address: treated as no answer
        answered = set()
        wanted = set(ips)
        deadline = time.monotonic() + timeout
        while wanted - answered:
            left = deadline - time.monotonic()
            if left <= 0:
                break
            ready, _, _ = select.select([self.sock], [], [], left)
            if not ready:
                break
            try:
                data, (ip, _) = self.sock.recvfrom(2048)
            except OSError:
                continue
            if ip in wanted and is_reply(data):
                answered.add(ip)
        return answered

    def _with_command(self, ips, timeout):
        """Without an ICMP socket: use the system's ping command, a few addresses at a time."""
        from . import engine
        with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
            results = pool.map(lambda ip: engine.ping(ip, count=1, timeout=timeout + 1)[0], ips)
            return {ip for ip, ok in zip(ips, results) if ok}

    def close(self):
        """Close the socket."""
        if self.sock is not None:
            self.sock.close()
            self.sock = None
