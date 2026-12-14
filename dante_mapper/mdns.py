"""A small mDNS / DNS-SD browser, sufficient for finding Dante devices.

Dante devices announce themselves with these DNS-SD service types:

    _netaudio-arc._udp   the control protocol (ARC), usually port 4440
    _netaudio-cmc._udp   connection management; TXT "id" is the device's MAC as an EUI-64
    _netaudio-dbc._udp   device browsing
    _netaudio-chan._udp  one record per transmit channel; TXT "rate", "latency_ns"

The queries go out from an ordinary UDP port, so they are "legacy unicast" queries (RFC 6762
section 6.7): every responder answers directly to that port. There is no need to bind port
5353, which another mDNS daemon usually holds.
"""

import re
import select
import socket
import struct
import sys
import time

from . import netif

MDNS_GROUP = "224.0.0.251"
MDNS_PORT = 5353

SERVICE_ARC = "_netaudio-arc._udp.local"
SERVICE_CMC = "_netaudio-cmc._udp.local"
SERVICE_DBC = "_netaudio-dbc._udp.local"
SERVICE_CHAN = "_netaudio-chan._udp.local"
DANTE_SERVICES = (SERVICE_ARC, SERVICE_CMC, SERVICE_DBC, SERVICE_CHAN)
SERVICE_TYPES = "_services._dns-sd._udp.local"  # a query for this lists every service type

# DNS record types and class (RFC 1035, RFC 2782 for SRV, RFC 3596 for AAAA).
TYPE_A = 1
TYPE_PTR = 12
TYPE_TXT = 16
TYPE_AAAA = 28
TYPE_SRV = 33
TYPE_ANY = 255
CLASS_IN = 1


def encode_name(name):
    """A DNS name in wire format: each label prefixed by its length, ending in a zero byte."""
    out = b""
    for label in name.rstrip(".").split("."):
        raw = label.encode()
        if len(raw) > 63:
            raise ValueError("DNS label too long: %r" % label)
        out += bytes([len(raw)]) + raw
    return out + b"\x00"


def build_query(names, qtype=TYPE_PTR, query_id=0):
    """A DNS query packet asking for every name in `names`."""
    # Header: id, flags 0 (a standard query), question count, no answers or other records.
    header = struct.pack(">HHHHHH", query_id, 0, len(names), 0, 0, 0)
    questions = b"".join(encode_name(n) + struct.pack(">HH", qtype, CLASS_IN) for n in names)
    return header + questions


def read_name(packet, offset):
    """Return (name, offset after the name), following compression pointers."""
    labels = []
    end = None
    jumps = 0
    while True:
        if offset >= len(packet):
            raise ValueError("name runs past the packet")
        length = packet[offset]
        # Top two bits set: a compression pointer, 14 bits of offset to the rest of the name
        # (RFC 1035 4.1.4). The name ends 2 bytes after the first pointer.
        if length & 0xC0 == 0xC0:
            if offset + 1 >= len(packet):
                raise ValueError("truncated compression pointer")
            if end is None:
                end = offset + 2
            offset = ((length & 0x3F) << 8) | packet[offset + 1]
            jumps += 1
            if jumps > 64:
                raise ValueError("compression loop")
            continue
        if length == 0:
            offset += 1
            break
        offset += 1
        labels.append(packet[offset:offset + length].decode("utf-8", "replace"))
        offset += length
    return ".".join(labels), (end if end is not None else offset)


# TXT keys that give a device's name or type: Google Cast fn (friendly name) and md (model),
# AirPlay am / model, printers' ty / usb_MFG / usb_MDL / product, and the generic ones.
TXT_ABOUT = ("fn", "n", "md", "am", "model", "ty", "usb_mfg", "usb_mdl", "product",
             "manufacturer", "mf", "vendor")


def parse_txt(rdata):
    """TXT record data as a dict. Keys are lower case; a key with no '=' maps to ''."""
    props = {}
    i = 0
    # TXT data is a sequence of strings, each a length byte followed by that many bytes.
    while i < len(rdata):
        length = rdata[i]
        entry = rdata[i + 1:i + 1 + length].decode("utf-8", "replace")
        i += 1 + length
        if not entry:
            continue
        key, _, value = entry.partition("=")
        props.setdefault(key.lower(), value)
    return props


def parse_packet(packet):
    """Every resource record in a DNS packet as dicts: name, type, ttl, data."""
    if len(packet) < 12:
        raise ValueError("short DNS packet")
    # 12-byte header: id, flags, then counts of questions, answers, authority, additional.
    _, flags, qd, an, ns, ar = struct.unpack(">HHHHHH", packet[:12])
    offset = 12
    # Skip the questions: a name then type and class (4 bytes).
    for _ in range(qd):
        _, offset = read_name(packet, offset)
        offset += 4
    records = []
    for _ in range(an + ns + ar):
        name, offset = read_name(packet, offset)
        if offset + 10 > len(packet):
            raise ValueError("truncated record")
        # Type, class, TTL, data length, then the record data.
        rtype, _, ttl, rdlength = struct.unpack(">HHIH", packet[offset:offset + 10])
        offset += 10
        rdata_start = offset
        rdata = packet[offset:offset + rdlength]
        offset += rdlength
        # Names inside PTR and SRV data may use compression, so read them from the packet.
        data = None
        if rtype == TYPE_PTR:
            data, _ = read_name(packet, rdata_start)
        elif rtype == TYPE_SRV and rdlength >= 7:
            priority, weight, port = struct.unpack(">HHH", rdata[:6])
            target, _ = read_name(packet, rdata_start + 6)
            data = {"priority": priority, "weight": weight, "port": port, "target": target}
        elif rtype == TYPE_TXT:
            data = parse_txt(rdata)
        elif rtype == TYPE_A and rdlength == 4:
            data = socket.inet_ntoa(rdata)
        elif rtype == TYPE_AAAA and rdlength == 16:
            data = socket.inet_ntop(socket.AF_INET6, rdata)
        records.append({"name": name, "type": rtype, "ttl": ttl, "data": data})
    return records


class RecordCache:
    """Collects records from many replies and turns them into Dante devices."""

    def __init__(self):
        self.ptr = {}  # service type -> set of instance names
        self.srv = {}  # instance -> srv dict
        self.txt = {}  # instance -> props
        self.addr = {}  # host name -> set of IPv4 addresses
        self.sources = {}  # host name -> set of IPs the replies came from
        self.sent = {}  # IP -> the host names whose SRV records it sent

    def add(self, records, source_ip=None):
        """Store parsed records. `source_ip` is their sender, kept per SRV target as a fallback
        address for hosts whose A record is never received."""
        for r in records:
            name = r["name"].lower()
            if r["data"] is None:
                continue
            if r["type"] == TYPE_PTR:
                self.ptr.setdefault(name, set()).add(r["data"])
            elif r["type"] == TYPE_SRV:
                self.srv[name] = r["data"]
                if source_ip:
                    self.sources.setdefault(r["data"]["target"].lower(), set()).add(source_ip)
                    self.sent.setdefault(source_ip, set()).add(r["data"]["target"].lower())
            elif r["type"] == TYPE_TXT:
                self.txt[name] = r["data"]
            elif r["type"] == TYPE_A:
                self.addr.setdefault(name, set()).add(r["data"])

    def fallback(self, host):
        """The senders of `host`'s SRV records, as its address when no A record came. Not a
        sender that relays records for other hosts too (an AES67 card that repeats every
        record it hears) or that is another host's address."""
        bare = host.lower().rstrip(".")
        owned = {ip for name, ips in self.addr.items() if name.rstrip(".") != bare
                 for ip in ips}
        senders = set(self.sources.get(bare, ())) | set(self.sources.get(bare + ".", ()))
        return sorted(ip for ip in senders
                      if len(self.sent.get(ip, ())) == 1 and ip not in owned)

    def missing(self):
        """Instance names lacking SRV/TXT, and host names lacking an address."""
        instances = [i for key, found in self.ptr.items()
                     if key != SERVICE_TYPES and not key.endswith(".arpa") for i in found]
        need = [i for i in instances if i.lower() not in self.srv or i.lower() not in self.txt]
        hosts = [s["target"] for s in self.srv.values() if s["target"].lower() not in self.addr]
        return need, hosts

    def devices(self):
        """Dante devices keyed by mDNS host name.

        Each has: name (the Dante name), host, ips, services {type: {port, txt}}, and the
        transmit channel names from _netaudio-chan.
        """
        devices = {}
        for service in DANTE_SERVICES:
            for instance in self.ptr.get(service.lower(), ()):
                key = instance.lower()
                srv = self.srv.get(key)
                if not srv:
                    continue
                host = srv["target"].lower()
                txt = self.txt.get(key, {})
                # The instance name without ".<service>" is the label chosen by the device.
                label = instance[:-(len(service) + 1)] if instance.lower().endswith(
                    "." + service.lower()) else instance
                device = devices.setdefault(host, {
                    "host": srv["target"].rstrip("."),
                    "name": None,
                    "ips": sorted(self.addr.get(host, ())),
                    "services": {},
                    "tx_channels": [],
                })
                short = service.split(".")[0].replace("_netaudio-", "")
                if service == SERVICE_CHAN:
                    # Instance name is "<channel>@<device>".
                    channel, _, dev = label.rpartition("@")
                    if channel:
                        device["tx_channels"].append(channel)
                    if dev and not device["name"]:
                        device["name"] = dev
                    device["services"].setdefault(short, {"port": srv["port"], "txt": txt})
                else:
                    device["services"][short] = {"port": srv["port"], "txt": txt}
                    if not device["name"] or service == SERVICE_ARC:
                        device["name"] = label
        for device in devices.values():
            device["tx_channels"].sort()
            if not device["ips"]:
                device["ips"] = self.fallback(device["host"])
        return devices

    def service_types(self):
        """Every service type seen in answers to the _services._dns-sd._udp query."""
        return sorted(t for t in self.ptr.get(SERVICE_TYPES, ()) if t.lower().endswith(".local"))

    def hosts(self):
        """Every host that advertised any service: {host: {"ips", "services", "names"}}."""
        hosts = {}
        for service, instances in self.ptr.items():
            if service == SERVICE_TYPES or service.endswith(".arpa"):
                continue
            short = service.split(".")[0]
            for instance in instances:
                srv = self.srv.get(instance.lower())
                if not srv:
                    continue
                host = srv["target"].lower().rstrip(".")
                entry = hosts.setdefault(host, {
                    "host": srv["target"].rstrip("."),
                    "ips": sorted(self.addr.get(host, ())) or self.fallback(host),
                    "services": set(), "names": set(), "txt": {}, "ports": {}})
                if entry["host"].islower() and not srv["target"].islower():
                    # (the device's own capitals: a cache may answer in lower case)
                    entry["host"] = srv["target"].rstrip(".")
                entry["services"].add(short)
                entry["ports"].setdefault(short, srv.get("port"))  # (an OCP.1 port, for one)
                # What the device reports about itself: its friendly name (fn= on a Chromecast),
                # model and manufacturer.
                for key, value in (self.txt.get(instance.lower()) or {}).items():
                    if key in TXT_ABOUT and value and key not in entry["txt"]:
                        entry["txt"][key] = value
                label = instance[:-(len(service) + 1)] if instance.lower().endswith(
                    "." + service) else instance
                if service != SERVICE_CHAN.lower():
                    entry["names"].add(label)
        for entry in hosts.values():
            entry["services"] = sorted(entry["services"])
            entry["names"] = sorted(entry["names"])
        return hosts

    def reverse_names(self):
        """{ip: name} from answered reverse (in-addr.arpa) queries."""
        names = {}
        for key, found in self.ptr.items():
            if key.endswith(".in-addr.arpa") and found:
                # "4.3.2.1.in-addr.arpa" -> "1.2.3.4"
                parts = key.split(".")[:4]
                names[".".join(reversed(parts))] = sorted(found)[0].rstrip(".")
        return names


def local_names():
    """This computer's names: its host name and, on a Mac, its computer and local host
    names (System Settings → General → Sharing)."""
    names = {socket.gethostname()}
    if sys.platform == "darwin":
        import subprocess
        for key in ("ComputerName", "LocalHostName"):
            try:
                names.add(subprocess.run(["scutil", "--get", key], capture_output=True,
                                         text=True, timeout=3, **netif.hidden()).stdout.strip())
            except (OSError, subprocess.SubprocessError):
                pass
    return {n for n in names if n}


def is_own(host, names, local):
    """Whether an mDNS host is this computer: its host name or its computer name ("Office
    Laptop" in "Printer @ Office Laptop"), with or without the number macOS adds
    when the name is taken ("-4", " (2)"). `local`: this computer's names."""
    def base(text):
        text = (text or "").lower().replace("\u2019", "'").strip().rstrip(".")
        text = re.sub(r"\.local$", "", text)
        return re.sub(r"(-\d+| \(\d+\))$", "", text)
    own = {base(n) for n in local if n}
    if not own:
        return False
    if base(host) in own:
        return True
    return any(base(n.rpartition(" @ ")[2] if " @ " in n else n.rpartition("@")[2]) in own
               for n in names or ())


def reverse_name(ip):
    """The in-addr.arpa name to query for an IPv4 address's reverse (PTR) lookup."""
    return ".".join(reversed(ip.split("."))) + ".in-addr.arpa"


def _socket(interface_ip=None):
    """A UDP socket on a random port for sending queries (and receiving legacy unicast
    answers), on `interface_ip`'s interface if given."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    try:
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 255)
        if interface_ip:
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF,
                            socket.inet_aton(interface_ip))
            sock.bind((interface_ip, 0))
        else:
            sock.bind(("", 0))
    except OSError:
        sock.close()
        raise
    return sock


def _listener(interface_ip=None):
    """A socket on port 5353 in the mDNS group, for devices that answer by multicast only.
    Best effort: None if the port cannot be shared (another mDNS daemon without SO_REUSEPORT)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        sock.bind(("", MDNS_PORT))
        netif.join_group(sock, MDNS_GROUP, interface_ip)
        return sock
    except OSError:
        sock.close()
        return None


def browse(duration=3.0, interface_ip=None, services=DANTE_SERVICES, log=None):
    """Query for Dante services for `duration` seconds; return RecordCache.devices()."""
    return browse_cache(duration, interface_ip, services, log).devices()


def browse_cache(duration=3.0, interface_ip=None, services=DANTE_SERVICES, log=None,
                 reverse_ips=(), cache=None):
    """Query for `services` (and the reverse names of `reverse_ips`) for `duration` seconds.
    Returns the RecordCache."""
    cache = cache or RecordCache()
    services = list(services)
    reverse = [reverse_name(ip) for ip in reverse_ips]
    try:
        sock = _socket(interface_ip)
    except OSError as e:  # (the address went away or is not up yet: a VLAN interface down)
        if log:
            log("  mDNS: cannot send from %s: %s" % (interface_ip, e.strerror or e))
        return cache
    listener = _listener(interface_ip)
    socks = [s for s in (sock, listener) if s]
    try:
        deadline = time.monotonic() + duration
        next_send = 0.0
        rounds = 0
        while True:
            now = time.monotonic()
            if now >= deadline:
                break
            if now >= next_send:
                # Each round queries the services (15 per packet); in the first two rounds, the
                # reverse names; then whatever earlier answers omitted (SRV/TXT for the
                # instances, A for the hosts). Distinct query ids keep the rounds separate.
                packets = [build_query(services[i:i + 15], TYPE_PTR, query_id=rounds + 1)
                           for i in range(0, len(services), 15)]
                if rounds < 2:
                    packets += [build_query(reverse[i:i + 20], TYPE_PTR, query_id=0x300 + i)
                                for i in range(0, len(reverse), 20)]
                need, hosts = cache.missing()
                if need:
                    packets.append(build_query(need[:20], TYPE_ANY, query_id=0x100 + rounds))
                if hosts:
                    packets.append(build_query(hosts[:20], TYPE_A, query_id=0x200 + rounds))
                for p in packets:
                    try:
                        sock.sendto(p, (MDNS_GROUP, MDNS_PORT))
                    except OSError as err:
                        if log:
                            log("mDNS send failed: %s" % err)
                rounds += 1
                # Query rapidly at first, then once per second.
                next_send = now + (0.5 if rounds < 3 else 1.0)
            wait = max(0.05, min(next_send, deadline) - time.monotonic())
            ready, _, _ = select.select(socks, [], [], wait)
            for s in ready:
                try:
                    data, (source, _) = s.recvfrom(9000)
                    cache.add(parse_packet(data), source)
                except (OSError, ValueError, IndexError, struct.error):
                    continue
    finally:
        for s in socks:
            s.close()
    return cache
