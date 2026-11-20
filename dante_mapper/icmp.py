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
import sys
import time

from . import pacing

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
    """Pings a list of addresses once each, together, each from the card it is on (one socket
    per card, bound to that card's address: macOS otherwise sends every 169.254 ping out of
    one card, often not the device's, and it would never answer)."""

    def __init__(self, source_for=None, link_local_sources=None, remember=None):
        """No socket yet; one is opened per card on the first sweep. `source_for(ip)`: this
        computer's address on `ip`'s card (netif.source_for), or None. A link-local address
        (169.254) is pinged from every card with one (`link_local_sources(ip)`: [(address,
        card)]), each socket held to its card: they are one network to the routing table but
        different cables. The card that answers is remembered (`remember(ip, card)`)."""
        self.sock = None  # (the socket for addresses with no particular card)
        self.socks = {}  # this computer's address -> its socket
        self.tried = False
        self.seq = 0
        self.ident = os.getpid()
        from . import netif
        self.source_for = source_for or netif.source_for
        self.link_local_sources = link_local_sources or (
            netif.link_local_sources if source_for is None else (lambda ip: []))
        self.remember = remember or (netif.remember_card if source_for is None else
                                     (lambda ip, card: None))
        self.card_of = {}  # socket -> its card's name

    def _socket(self, source, card=None):
        """The socket for pings from `source` (None: any card), held to `card` when given
        (macOS: IP_BOUND_IF), opened once."""
        if source is None:
            return self.sock
        if source not in self.socks:
            sock = open_socket()
            if sock is not None:
                try:
                    if card and sys.platform == "darwin":
                        sock.setsockopt(socket.IPPROTO_IP, 25,  # IP_BOUND_IF
                                        socket.if_nametoindex(card))
                    sock.bind((source, 0))
                except OSError:
                    sock.close()
                    sock = None
            self.socks[source] = sock or self.sock
            if sock is not None and card:
                self.card_of[sock] = card
        return self.socks[source]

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
        used = set()
        for ip in ips:
            try:
                sources = self.link_local_sources(ip) or [(self.source_for(ip), None)]
            except Exception:  # (the cards could not be read: any card)
                sources = [(None, None)]
            for source, card in sources:
                sock = self._socket(source, card)
                used.add(sock)
                pacing.pace()
                try:
                    sock.sendto(packet, (ip, 0))
                except OSError:
                    pass  # no route or an invalid address: treated as no answer
        answered = set()
        wanted = set(ips)
        deadline = time.monotonic() + timeout
        while wanted - answered:
            left = deadline - time.monotonic()
            if left <= 0:
                break
            ready, _, _ = select.select(list(used), [], [], left)
            if not ready:
                break
            for sock in ready:
                try:
                    data, (ip, _) = sock.recvfrom(2048)
                except OSError:
                    continue
                if ip in wanted and is_reply(data):
                    answered.add(ip)
                    if self.card_of.get(sock):  # (link-local: the card it answered on)
                        self.remember(ip, self.card_of[sock])
        return answered

    def _with_command(self, ips, timeout):
        """Without an ICMP socket: use the system's ping command, a few addresses at a time."""
        from . import engine
        with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
            results = pool.map(lambda ip: (pacing.pace(), engine.ping(
                ip, count=1, timeout=timeout + 1)[0])[1], ips)
            return {ip for ip, ok in zip(ips, results) if ok}

    def close(self):
        """Close the sockets."""
        for sock in set(self.socks.values()) | {self.sock}:
            if sock is not None:
                sock.close()
        self.sock, self.socks = None, {}
