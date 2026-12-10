"""Finding and naming network equipment without SNMP: switches, routers and access points that
identify themselves, or that can be queried without a password.

    LLDP and CDP     a managed switch announces itself on every port every 30 to 60 s: its
                     name, model, management address, and the port this computer is plugged
                     into (received by the background monitor; requires raw Ethernet, as AVB
                     does)
    Netgear NSDP     Netgear's "Plus" and smart switches (GS305E, GS308E, GS308EP, …) answer a
                     broadcast with their model, name, address, MAC and firmware
    Ubiquiti         UniFi switches, access points and gateways answer a discovery packet on
                     UDP 10001 with their model, name, address and firmware
    Web and SSH      a device that nothing else identifies is asked for its web page's title
                     (port 80, then 443) and its SSH greeting (port 22), which often give the
                     model ("NETGEAR GS308EP", "Cisco CBS250"); one connection each, sending
                     nothing but a plain request for the page

None of this changes anything on a device. It is enabled in Settings → Switches.
"""

import concurrent.futures
import functools
import re
import select
import socket
import ssl
import struct
import sys
import time

NSDP_PORTS = ((63321, 63322), (63323, 63324))  # (local, switch): older, newer firmware
UBNT_PORT = 10001
WEB_TIMEOUT = 1.2
WEB_PORTS = ((80, False), (443, True))  # (port, HTTPS?) tried for a web page's title
SSH_PORT = 22


def _text(raw):
    """Bytes as text, without trailing NULs or spaces."""
    return raw.decode("utf-8", "replace").rstrip("\x00 ").strip()


def _mac(raw):
    """Six bytes as "aa:bb:cc:dd:ee:ff"."""
    return ":".join("%02x" % b for b in raw[:6])


# --- LLDP and CDP (neighbor announcements) ------------------------------------------------

def parse_lldp(payload):
    """An LLDP frame's payload (after the Ethernet header) as {"protocol", "name", "descr",
    "port", "port_descr", "chassis_mac", "address", "addresses", "pvid", "mgmt_vlan"}, or None.
    A switch can announce a management address per VLAN (a Netgear M4250: 169.254.100.100 on
    VLAN 1 with no DHCP, and its real one on the management VLAN): all are in "addresses", and
    "address" is the one to use (address_rank: a 10.x address first, never a factory default
    when there is another)."""
    info = {"protocol": "LLDP"}
    addresses = []
    i = 0
    while i + 2 <= len(payload):
        header = struct.unpack(">H", payload[i:i + 2])[0]
        kind, length = header >> 9, header & 0x1FF
        value = payload[i + 2:i + 2 + length]
        i += 2 + length
        if kind == 0:
            break
        if kind == 1 and value and value[0] == 4 and len(value) >= 7:  # chassis ID: a MAC
            info["chassis_mac"] = _mac(value[1:7])
        elif kind == 2 and value:  # port ID: its name (5, 7) or MAC (3)
            info["port"] = _mac(value[1:7]) if value[0] == 3 else _text(value[1:])
        elif kind == 4:
            info["port_descr"] = _text(value)
        elif kind == 5:
            info["name"] = _text(value)
        elif kind == 6:
            info["descr"] = _text(value)
        elif kind == 8 and len(value) >= 6 and (value[1] == 1 and value[0] >= 5 or
                                                value[1] == 0 and value[0] == 5):
            # IPv4 (address family 1). Some Netgear M4250 firmware sends family 0
            # ("reserved") with a 4-byte address: that is IPv4 too.
            addresses.append(socket.inet_ntoa(value[2:6]))
        elif kind == 127 and len(value) >= 6 and value[:3] == b"\x00\x80\xc2":  # IEEE 802.1
            if value[3] == 1:  # Port VLAN ID: the port's untagged VLAN
                info["pvid"] = struct.unpack(">H", value[4:6])[0]
            elif value[3] == 6:  # Management VID: the VLAN its management address is on
                info["mgmt_vlan"] = struct.unpack(">H", value[4:6])[0]
    _addresses(info, addresses)
    return info if len(info) > 1 else None


def merge_neighbor(old, new):
    """A card's LLDP / CDP record after frame `new`: the same switch (same chassis MAC, else
    same name) keeps every address it has announced, since some switches (a Netgear M4250)
    alternate frames that each carry a different management address; another switch replaces
    the record. LLDP and CDP from one card are the same switch (neither crosses a switch: a
    card hears only the switch it is plugged into), which some switches send both of (a
    Netgear M4250: LLDP with its system name and management address, CDP / ISDP with its
    hostname and its OOB port's address): the LLDP record is kept, with the CDP name as its
    "hostname" and the CDP addresses as "cdp_addresses" (not tried: often the OOB port)."""
    if old and old.get("protocol") != new.get("protocol"):
        lldp, cdp = (old, new) if old.get("protocol") == "LLDP" else (new, old)
        merged = dict(lldp)
        merged["hostname"] = cdp.get("name") or old.get("hostname")
        merged["cdp_addresses"] = cdp.get("addresses") or \
            ([cdp["address"]] if cdp.get("address") else old.get("cdp_addresses") or [])
        merged["platform"] = lldp.get("platform") or cdp.get("platform")
        return merged
    if not old or (old.get("chassis_mac") or old.get("name")) != \
            (new.get("chassis_mac") or new.get("name")):
        return dict(new)
    merged = dict(old)
    merged.update({k: v for k, v in new.items() if v not in (None, "", [])})
    _addresses(merged, list(old.get("addresses") or []) + list(new.get("addresses") or []))
    return merged


FACTORY_ADDRESSES = ("169.254.100.100", "192.168.0.239")  # a Netgear switch with no DHCP


def address_rank(address):
    """How to choose among a switch's management addresses (lower first): a 10.x address, then
    any other but a factory default (Netgear's 192.168.0.239 on the OOB port, 169.254.100.100)
    or link-local."""
    return (not address.startswith("10."), address in FACTORY_ADDRESSES,
            address.startswith("169.254."))


def _addresses(info, addresses):
    """Put the announced management addresses in `info`: "addresses" (all, in order) and
    "address" (the first that is not link-local, else the first)."""
    addresses = list(dict.fromkeys(addresses))
    if addresses:
        info["addresses"] = addresses
        info["address"] = min(addresses, key=address_rank)


def parse_cdp(payload):
    """A CDP frame's payload (after the 802.3 header: LLC/SNAP, then CDP) in the same form as
    parse_lldp's, or None."""
    if len(payload) < 12 or payload[:8] != b"\xaa\xaa\x03\x00\x00\x0c\x20\x00":
        return None
    info = {"protocol": "CDP"}
    addresses = []
    data = payload[8 + 4:]  # past the SNAP header and CDP's version, TTL and checksum
    i = 0
    while i + 4 <= len(data):
        kind, length = struct.unpack(">HH", data[i:i + 4])
        if length < 4:
            break
        value = data[i + 4:i + length]
        i += length
        if kind == 0x0001:
            info["name"] = _text(value)
        elif kind == 0x0003:
            info["port"] = _text(value)
        elif kind == 0x0005:
            info["descr"] = _text(value)
        elif kind == 0x0006:
            info["platform"] = _text(value)
        elif kind == 0x0002 and len(value) >= 4:  # addresses: the IPv4 ones
            j = 4
            for _ in range(struct.unpack(">I", value[:4])[0]):
                if j + 2 > len(value):
                    break
                proto_len = value[j + 1]
                proto = value[j + 2:j + 2 + proto_len]
                j += 2 + proto_len
                addr_len = struct.unpack(">H", value[j:j + 2])[0]
                addr = value[j + 2:j + 2 + addr_len]
                j += 2 + addr_len
                if proto == b"\xcc" and addr_len == 4:
                    addresses.append(socket.inet_ntoa(addr))
    _addresses(info, addresses)
    return info if len(info) > 1 else None


def parse_neighbor(frame):
    """An Ethernet frame received as LLDP or CDP, as parse_lldp's dict, or None."""
    if len(frame) < 22:
        return None
    if frame[12:14] == b"\x88\xcc":
        return parse_lldp(frame[14:])
    if frame[:6] == bytes.fromhex("01000ccccccc"):
        return parse_cdp(frame[14:])
    return None


# --- Netgear NSDP -----------------------------------------------------------------------

NSDP_MODEL, NSDP_NAME, NSDP_MAC, NSDP_IP, NSDP_FIRMWARE = 0x0001, 0x0003, 0x0004, 0x0006, 0x000D


def nsdp_request(our_mac, sequence=1):
    """An NSDP read request to every switch for its model, name, MAC, address and firmware."""
    header = struct.pack(">BBHI6s6sHH4sI", 1, 1, 0, 0, our_mac, b"\x00" * 6, 0, sequence,
                         b"NSDP", 0)
    tlvs = b"".join(struct.pack(">HH", kind, 0) for kind in (
        NSDP_MODEL, NSDP_NAME, NSDP_MAC, NSDP_IP, NSDP_FIRMWARE))
    return header + tlvs + struct.pack(">HH", 0xFFFF, 0)


def parse_nsdp(packet):
    """An NSDP read response as {"name", "model", "mac", "ip", "firmware", "maker"}, or
    None."""
    if len(packet) < 32 or packet[24:28] != b"NSDP" or packet[1] != 2:
        return None
    info = {"maker": "NETGEAR", "source": "Netgear NSDP"}
    i = 32
    while i + 4 <= len(packet):
        kind, length = struct.unpack(">HH", packet[i:i + 4])
        value = packet[i + 4:i + 4 + length]
        i += 4 + length
        if kind == 0xFFFF:
            break
        if kind == NSDP_MODEL:
            info["model"] = _text(value)
        elif kind == NSDP_NAME:
            info["name"] = _text(value)
        elif kind == NSDP_MAC and length >= 6:
            info["mac"] = _mac(value)
        elif kind == NSDP_IP and length == 4:
            info["ip"] = socket.inet_ntoa(value)
        elif kind == NSDP_FIRMWARE:
            info["firmware"] = _text(value)
    return info if info.get("ip") else None


def broadcast_socket(port=0, card=None, card_ip=None):
    """A UDP socket for broadcasts that go out of one card. 255.255.255.255 otherwise leaves
    through one card only (on macOS usually Wi-Fi), so devices on the others never hear it.
    macOS: IP_BOUND_IF; Linux: SO_BINDTODEVICE (needs root; ignored without); Windows: bound
    to the card's address."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if hasattr(socket, "SO_REUSEPORT"):  # (the same port on each card at once)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    if card and sys.platform == "darwin":
        try:
            sock.setsockopt(socket.IPPROTO_IP, 25, socket.if_nametoindex(card))  # IP_BOUND_IF
        except (OSError, AttributeError):
            pass
    elif card and sys.platform.startswith("linux"):
        try:
            sock.setsockopt(socket.SOL_SOCKET, 25, card.encode())  # SO_BINDTODEVICE
        except OSError:
            pass
    sock.bind((card_ip if card_ip and sys.platform == "win32" else "", port))
    return sock


def nsdp(interface_ip, our_mac, duration=1.5, card=None):
    """Query every Netgear smart switch on the network (on one card): {IP: info}."""
    found = {}
    socks = []
    for ours, theirs in NSDP_PORTS:
        try:
            sock = broadcast_socket(ours, card, interface_ip)
            sock.sendto(nsdp_request(our_mac), ("255.255.255.255", theirs))
            socks.append(sock)
        except OSError:
            continue  # the port is in use (perhaps by Netgear's own tool) or broadcast failed
    _collect(socks, duration, parse_nsdp, found)
    return found


# --- Ubiquiti discovery -----------------------------------------------------------------

UBNT_REQUEST = b"\x01\x00\x00\x00"


def parse_ubnt(packet):
    """A Ubiquiti discovery reply as {"name", "model", "mac", "ip", "firmware", "maker"}, or
    None."""
    if len(packet) < 4 or packet[0] != 1:
        return None
    info = {"maker": "Ubiquiti", "source": "Ubiquiti discovery"}
    i = 4
    while i + 3 <= len(packet):
        kind, length = packet[i], struct.unpack(">H", packet[i + 1:i + 3])[0]
        value = packet[i + 3:i + 3 + length]
        i += 3 + length
        if kind == 0x01 and length >= 6:
            info.setdefault("mac", _mac(value))
        elif kind == 0x02 and length >= 10:  # MAC and IPv4
            info.setdefault("mac", _mac(value))
            info.setdefault("ip", socket.inet_ntoa(value[6:10]))
        elif kind == 0x03:
            info["firmware"] = _text(value)
        elif kind == 0x0B:
            info["name"] = _text(value)
        elif kind in (0x14, 0x0C, 0x15):  # long model name first, else the short one
            info.setdefault("model", _text(value))
    return info if info.get("ip") else None


# UniFi model codes, as a UniFi device's SNMP description starts ("UAP-AC-Mesh 6.8.2.15592"):
# access points (UAP, U6, U7, UAL, UMA), switches (USW, US), gateways (UDM, UXG, USG, UCG).
UNIFI = re.compile(r"^(?P<model>(?P<kind>UAP|U6|U7|UAL|UMA|USW|US|UDM|UDR|UXG|USG|UCG)"
                   r"(-[\w-]+)?)(\s+v?(?P<firmware>\d+(\.\d+)+))?\b")
UNIFI_ROLES = {"UAP": "Wi-Fi access point", "U6": "Wi-Fi access point",
               "U7": "Wi-Fi access point", "UAL": "Wi-Fi access point",
               "UMA": "Wi-Fi access point", "USW": "Switch", "US": "Switch",
               "UDM": "Router", "UDR": "Router", "UXG": "Router", "USG": "Router",
               "UCG": "Router"}


def from_description(descr):
    """What a device's SNMP description says it is: {"maker", "model", "firmware", "role"},
    or None. Only UniFi descriptions are read ("UAP-AC-Mesh 6.8.2.15592")."""
    found = UNIFI.match(str(descr or "").strip())
    if not found:
        return None
    return {"maker": "Ubiquiti", "model": found.group("model"),
            "firmware": found.group("firmware"), "role": UNIFI_ROLES[found.group("kind")]}


def ubnt(duration=1.5, card=None, card_ip=None):
    """Query every Ubiquiti device on the network (on one card): {IP: info}."""
    found = {}
    try:
        sock = broadcast_socket(0, card, card_ip)
        sock.sendto(UBNT_REQUEST, ("255.255.255.255", UBNT_PORT))
    except OSError:
        return found
    _collect([sock], duration, parse_ubnt, found)
    return found


def _collect(socks, duration, parse, found):
    """Read replies on `socks` for `duration` seconds into `found` ({IP: parse(reply)}), then
    close them."""
    deadline = time.monotonic() + duration
    try:
        while socks:
            left = deadline - time.monotonic()
            if left <= 0:
                break
            ready, _, _ = select.select(socks, [], [], left)
            for sock in ready:
                try:
                    packet, _ = sock.recvfrom(4096)
                except OSError:
                    continue
                info = parse(packet)
                if info:
                    found[info["ip"]] = info
    finally:
        for sock in socks:
            sock.close()


# --- Web page titles and SSH greetings ----------------------------------------------------

def _title(html):
    """A web page's <title>, with whitespace normalized, or None."""
    match = re.search(rb"<title[^>]*>(.*?)</title>", html, re.I | re.S)
    if not match:
        return None
    title = re.sub(r"\s+", " ", match.group(1).decode("utf-8", "replace")).strip()
    return title[:80] or None


def _connect(ip, port):
    """A TCP connection to a device from this computer's card on its network (as the other
    readers send): with two cards on one subnet (two VLANs), the routing table would send it
    out of the wrong one. On a Mac the socket is held to the card (IP_BOUND_IF), as the
    pings are; elsewhere it is bound to the card's address."""
    from . import netif
    return netif.connect(ip, port, WEB_TIMEOUT)


@functools.lru_cache(maxsize=None)  # (made once: making one takes 20 ms)
def _tls():
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE  # (the devices' own certificates)
    return context


def _get(ip, port, secure, headers=b"", path="/"):
    """GET a page from a device's web server: (title, Server header, status, the login it
    asks for: its WWW-Authenticate header or None). HTTPS certificates are not verified (only
    a title is read, and these devices' certificates are self-signed)."""
    raw = _connect(ip, port)
    try:
        sock = raw
        if secure:
            sock = _tls().wrap_socket(raw, server_hostname=ip)
        sock.settimeout(WEB_TIMEOUT)
        sock.sendall(b"GET %s HTTP/1.0\r\nHost: %s\r\nUser-Agent: Network Mapper\r\n%s\r\n"
                     % (path.encode(), ip.encode(), headers))
        data = b""
        while len(data) < 32768:
            chunk = sock.recv(4096)
            if not chunk:
                break
            data += chunk
            if b"</title>" in data.lower():
                break
    finally:
        raw.close()
    head, _, body = data.partition(b"\r\n\r\n")
    server = re.search(rb"^server:\s*(.+)$", head, re.I | re.M)
    status = re.match(rb"HTTP/\d(?:\.\d)?\s+(\d{3})", head)
    challenge = re.search(rb"^www-authenticate:\s*(.+)$", head, re.I | re.M)
    return (_title(body), server and _text(server.group(1)),
            int(status.group(1)) if status else None,
            challenge.group(1).decode("latin-1").strip() if challenge else None)


def auth_header(challenge, user, password, path="/"):
    """The Authorization header answering a page's login challenge (Basic or Digest, MD5 or
    SHA-256), or None for another kind (a page's own login form)."""
    import base64
    import hashlib
    import os
    kind, _, params = challenge.partition(" ")
    kind = kind.lower()
    if kind == "basic":
        return "Basic " + base64.b64encode(("%s:%s" % (user, password)).encode()).decode()
    if kind != "digest":
        return None
    fields = dict((k.lower(), v.strip('"')) for k, v in re.findall(
        r'(\w+)=("[^"]*"|[^,\s]+)', params))
    algorithm = fields.get("algorithm", "MD5").upper()
    digest = {"MD5": hashlib.md5, "SHA-256": hashlib.sha256}.get(algorithm.replace("-SESS", ""))
    if digest is None or "nonce" not in fields:
        return None

    def h(text):
        return digest(text.encode()).hexdigest()
    realm, nonce = fields.get("realm", ""), fields["nonce"]
    ha1 = h("%s:%s:%s" % (user, realm, password))
    cnonce = os.urandom(8).hex()
    if algorithm.endswith("-SESS"):
        ha1 = h("%s:%s:%s" % (ha1, nonce, cnonce))
    ha2 = h("GET:%s" % path)
    qop = "auth" if "auth" in fields.get("qop", "").split(",") else None
    if qop:
        response = h("%s:%s:00000001:%s:%s:%s" % (ha1, nonce, cnonce, qop, ha2))
    else:
        response = h("%s:%s:%s" % (ha1, nonce, ha2))
    parts = ['username="%s"' % user, 'realm="%s"' % realm, 'nonce="%s"' % nonce,
             'uri="%s"' % path, 'response="%s"' % response, "algorithm=%s" % algorithm]
    if qop:
        parts += ["qop=auth", "nc=00000001", 'cnonce="%s"' % cnonce]
    if fields.get("opaque"):
        parts.append('opaque="%s"' % fields["opaque"])
    return "Digest " + ", ".join(parts)


def _ssh(ip):
    """A device's SSH greeting ("SSH-2.0-Cisco-1.25"), or None."""
    with _connect(ip, SSH_PORT) as sock:
        sock.settimeout(WEB_TIMEOUT)
        line = sock.recv(256).split(b"\r\n")[0].split(b"\n")[0]
    return _text(line) if line.startswith(b"SSH-") else None


# A Riedel Artist frame's controllers take Director's connections on this port (TCP). A
# connection is opened and closed, nothing sent: enough to know it is an Artist controller.
ARTIST_PORT = 8192
RIEDEL_OUI = "00:19:7c"


def _artist(ip, tries=3):
    """Whether `ip` takes a connection on the Artist controller port. A controller on a slow or
    busy link can miss one try: tried again when there is no answer (not when refused)."""
    for _ in range(tries):
        try:
            with _connect(ip, ARTIST_PORT):
                return True
        except socket.timeout:
            continue
        except OSError:
            return False
    return False


def identify(ip, tries=(), get=None, artist=False):
    """What a device's web page and SSH greeting report: {"web_title", "web_server",
    "ssh"} (each only if present); with `artist` (a Riedel device), "artist_controller" when
    it takes a connection on ARTIST_PORT. A page that asks for a login (HTTP Basic or
    Digest) is read with `tries` ([(user, password)], logins.candidates' order);
    "web_login": "accepted" (with "web_user"), "refused" or "asked" (a page's own login form,
    or no login to try). When no login is accepted, the page is reported as before (its
    title included)."""
    get = get or _get
    info = {}
    for port, secure in WEB_PORTS:
        try:
            title, server, status, challenge = get(ip, port, secure)
        except (OSError, ssl.SSLError, ValueError):
            continue
        if server:
            info.setdefault("web_server", server)
        if status in (401, 403):
            info["web_login"] = "asked"
            for user, password in tries if challenge else ():
                header = auth_header(challenge, user, password)
                if header is None:
                    break  # (not a login the app can answer)
                try:
                    inside, _, status, _ = get(ip, port, secure,
                                               b"Authorization: %s\r\n" % header.encode())
                except (OSError, ssl.SSLError, ValueError):
                    break
                if status not in (401, 403):
                    info["web_login"] = "accepted"
                    info["web_user"] = user
                    info["web_login_used"] = (user, password)
                    title = inside or title  # (the page behind the login)
                    break
                info["web_login"] = "refused"
        if title:
            info["web_title"] = title
        if title or info.get("web_login") == "accepted":
            break
    try:
        banner = _ssh(ip)
        if banner:
            info["ssh"] = banner
    except OSError:
        pass
    if artist and _artist(ip):
        info["artist_controller"] = True
    return info


def identify_all(ips, workers=32, tries_for=None, artist=()):
    """identify() for each of `ips`, a few at a time: {IP: info} for those that returned
    anything. `tries_for(ip)`: the logins to try on a page that asks for one. `artist`: the
    addresses also tried as an Artist controller (Riedel devices only)."""
    ips = list(ips)
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        found = pool.map(lambda ip: identify(ip, tries_for(ip) if tries_for else (),
                                             artist=ip in artist), ips)
        return {ip: info for ip, info in zip(ips, found) if info}
