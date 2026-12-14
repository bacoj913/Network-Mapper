"""Names for devices that are not audio equipment: the best of all the names they advertise.

    mDNS        the friendly name in a service's TXT record (fn= on a Chromecast, n= on others),
                the service instance names, the host name
    SSDP/UPnP   friendlyName, manufacturer and model from the device description (TVs,
                speakers, routers, printers, game consoles, Amazon and Sonos devices, …)
    NetBIOS     the computer name of Windows PCs, NAS boxes and Samba servers
    DNS         the reverse DNS name

Names that are only an ID (a hex string, a UUID, Amazon's "amzn.dmgr:…") are used only when
no better name exists; the sleep-proxy numbers that macOS puts in front of a name are removed.
"""

import concurrent.futures
import re
import socket
import struct
import time
import urllib.request
import xml.etree.ElementTree as ET

SSDP_GROUP = ("239.255.255.250", 1900)
# An SSDP M-SEARCH for every kind of device and service (UPnP Device Architecture §1.3.2).
SEARCH = ("M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nMAN: \"ssdp:discover\"\r\n"
          "MX: 2\r\nST: ssdp:all\r\n\r\n").encode()
MAX_DESCRIPTION = 256 * 1024  # the maximum number of bytes read from a device description

# How much each source is trusted, best first.
WEIGHTS = {"friendly": 100, "upnp": 90, "instance": 70, "netbios": 60, "host": 55, "dns": 40}


def clean(name):
    """A name as a device advertises it, cleaned up: no sleep-proxy prefix ("70-35-60-63.1 Living
    Room"), no AirPlay MAC ("7035606A3B1C@Living Room"), no ".local"."""
    name = (name or "").strip()
    # macOS's sleep proxy (Bonjour Sleep Proxy) puts "a-b-c-d.e " in front of the name.
    name = re.sub(r"^\d+-\d+-\d+-\d+\.\d+\s+", "", name)
    if "@" in name and re.fullmatch(r"[0-9A-Fa-f]{6,}", name.split("@", 1)[0]):
        name = name.split("@", 1)[1]
    if name.lower().endswith(".local"):
        name = name[:-6]
    return name.strip(" .")


def is_id(name):
    """True if `name` is only an identifier, not a name a person would give the device."""
    text = (name or "").strip().lower()
    if not text:
        return True
    if text.startswith(("amzn.dmgr:", "uuid:")) or re.search(r"[0-9a-f]{12,}", text):
        return True
    if re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", text):
        return True
    # A short hex code (a station's default name, from its MAC or serial: "ff0814b9").
    if re.fullmatch(r"[0-9a-f]{6,11}", text) and re.search(r"\d", text) and \
            re.search(r"[a-f]", text):
        return True
    # An IPv4 address or a MAC.
    if (re.fullmatch(r"\d+\.\d+\.\d+\.\d+", text)
            or re.fullmatch(r"([0-9a-f]{2}[:-]){5}[0-9a-f]{2}", text)):
        return True
    return False


def best(candidates):
    """The best name of [(source, name)]: the most trusted that is not only an ID, else the
    most trusted ID, else None."""
    tidy = [(WEIGHTS.get(source, 10), clean(name)) for source, name in candidates if name]
    tidy = [(w, n) for w, n in tidy if n]
    if not tidy:
        return None
    named = [(w, n) for w, n in tidy if not is_id(n)]
    pool = named or tidy
    # Most trusted first; between equals, the shorter name.
    return max(pool, key=lambda wn: (wn[0], -len(wn[1])))[1]


# --- SSDP / UPnP --------------------------------------------------------------------------

def parse_ssdp_reply(data):
    """The headers of an SSDP reply, with lower-case keys."""
    headers = {}
    for line in data.decode("utf-8", "replace").split("\r\n")[1:]:
        key, _, value = line.partition(":")
        if key:
            headers[key.strip().lower()] = value.strip()
    return headers


def parse_description(xml_bytes):
    """friendlyName, manufacturer, modelName and modelDescription of a UPnP device
    description (the root device's), in any namespace."""
    root = ET.fromstring(xml_bytes)
    found = {}
    wanted = {"friendlyName": "friendly", "manufacturer": "manufacturer",
              "modelName": "model", "modelDescription": "description"}
    for element in root.iter():
        tag = element.tag.rsplit("}", 1)[-1]
        if tag in wanted and wanted[tag] not in found and (element.text or "").strip():
            found[wanted[tag]] = element.text.strip()
    return found


def _fetch(url):
    """Download a UPnP device description (no proxy, short timeout, size-capped)."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # bypass any proxy
    with opener.open(url, timeout=2.5) as response:
        return response.read(MAX_DESCRIPTION)


def ssdp(interface_ips=None, duration=2.5):
    """{ip: {"friendly", "manufacturer", "model", "description"}} for every UPnP device that
    answers an SSDP search on these network interfaces."""
    locations = {}
    socks = []
    for ip in interface_ips or [None]:
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
            if ip:
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(ip))
                sock.bind((ip, 0))
            sock.setblocking(False)
            for _ in range(2):
                sock.sendto(SEARCH, SSDP_GROUP)
            socks.append(sock)
        except OSError:
            continue
    deadline = time.monotonic() + duration
    while socks and time.monotonic() < deadline:
        for sock in socks:
            try:
                data, (source, _) = sock.recvfrom(4096)
            except (BlockingIOError, OSError):
                continue
            url = parse_ssdp_reply(data).get("location", "")
            # Accept only a description hosted on the device that answered, over plain HTTP.
            if url.startswith("http://%s:" % source) or url.startswith("http://%s/" % source):
                locations.setdefault(source, url)
        time.sleep(0.02)
    for sock in socks:
        sock.close()
    found = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
        futures = {pool.submit(_fetch, url): ip for ip, url in locations.items()}
        for future in concurrent.futures.as_completed(futures):
            try:
                info = parse_description(future.result())
            except Exception:  # an unreachable or nonconforming device: no UPnP name for it
                continue
            if info:
                found[futures[future]] = info
    return found


# --- NetBIOS ------------------------------------------------------------------------------

def nbstat_query(transaction=0x4E4D):
    """A NetBIOS node status request for "*": asks a computer for its names (RFC 1002
    §4.2.17), sent to UDP 137."""
    # NetBIOS "first-level" name encoding: the 16-byte name, each nibble as a letter A-P.
    encoded = b"".join(bytes([0x41 + (b >> 4), 0x41 + (b & 0xF)]) for b in b"*" + b"\0" * 15)
    # DNS-style header with one question; the name is one 32-byte label; type NBSTAT (0x21),
    # class IN.
    return struct.pack(">HHHHHH", transaction, 0, 1, 0, 0, 0) + b"\x20" + encoded + b"\0" + \
        struct.pack(">HH", 0x21, 1)


def parse_nbstat(data):
    """The computer name in a node status reply: the first unique name of type 0x00."""
    if len(data) < 57:
        return None
    # Skip the 12-byte header and the answer's name to reach its data.
    offset = 12
    if data[offset] & 0xC0 == 0xC0:  # a pointer to the name
        offset += 2
    else:
        while offset < len(data) and data[offset]:
            offset += data[offset] + 1
        offset += 1
    offset += 10  # type, class, TTL, data length
    if offset >= len(data):
        return None
    # The data: a name count, then 18-byte entries: a 15-character name, a suffix byte (0x00
    # is the workstation name) and 16 bits of flags, whose top bit marks a group name.
    count = data[offset]
    offset += 1
    for i in range(count):
        entry = data[offset + i * 18:offset + i * 18 + 18]
        if len(entry) < 18:
            break
        name = entry[:15].decode("ascii", "replace").strip()
        suffix, flags = entry[15], struct.unpack(">H", entry[16:18])[0]
        if suffix == 0x00 and not flags & 0x8000 and name:
            return name
    return None


def netbios(ips, timeout=1.5):
    """{ip: computer name} from every address that answers a NetBIOS node status request."""
    names = {}
    if not ips:
        return names
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setblocking(False)
    except OSError:
        return names
    query = nbstat_query()
    for ip in ips:
        try:
            sock.sendto(query, (ip, 137))
        except OSError:
            continue
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and len(names) < len(ips):
        try:
            data, (source, _) = sock.recvfrom(2048)
        except (BlockingIOError, OSError):
            time.sleep(0.02)
            continue
        name = parse_nbstat(data)
        if name and source in ips:
            names[source] = name
    sock.close()
    return names
