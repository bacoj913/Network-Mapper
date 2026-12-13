"""This computer's network interfaces: name, IPv4 address, netmask and MAC.

On Linux they are read directly from the kernel, and on macOS from `ifconfig`. On Windows they
are read from PowerShell, or else from `getmac` and `ipconfig`, which suffice to select an
interface and sweep its subnet.
"""

import ipaddress
import json
import os
import re
import socket
import struct
import subprocess
import sys
import threading
import time

# Linux ioctls that read an interface's address, netmask and hardware address. Each takes a
# struct ifreq: the 16-byte name, then a sockaddr whose bytes 4-8 hold an IPv4 address
# (so offset 20) or whose bytes 2-8 hold a MAC (offset 18).
SIOCGIFADDR = 0x8915
SIOCGIFNETMASK = 0x891B
SIOCGIFHWADDR = 0x8927


class Interface:
    """One network interface: name (or Windows NPF device), IPv4 address, netmask and MAC."""

    def __init__(self, name, ip, netmask="255.255.255.0", mac=None, wifi=False):
        self.name = name
        self.ip = ip
        self.netmask = netmask
        self.mac = mac
        self.wifi = wifi  # a Wi-Fi card (see wifi_names)
        self.virtual = False  # a bridge, tunnel or VM card: not a wired network card
        self.description = ""  # Windows: the adapter's description ("Npcap Loopback Adapter")
        self.title = ""  # Windows: the adapter's name ("Ethernet 2"); `name` is its NPF device

    @property
    def shown(self):
        """The card's name as shown: Windows' adapter name, not its NPF device."""
        return self.title or self.name

    @property
    def network(self):
        """The interface's subnet, as an ipaddress.IPv4Network."""
        return ipaddress.IPv4Network("%s/%s" % (self.ip, self.netmask), strict=False)

    def to_dict(self):
        """The interface as a plain dict (for JSON)."""
        return {"name": self.name, "ip": self.ip, "netmask": self.netmask, "mac": self.mac,
                "wifi": self.wifi}

    def __repr__(self):
        return "Interface(%r, %r, %r, %r)" % (self.name, self.ip, self.netmask, self.mac)


def _linux():
    """Interfaces read from the Linux kernel with ioctls."""
    import fcntl

    found = []
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        for _, name in socket.if_nameindex():
            packed = struct.pack("256s", name.encode()[:15])
            try:
                ip = socket.inet_ntoa(fcntl.ioctl(sock.fileno(), SIOCGIFADDR, packed)[20:24])
                mask = socket.inet_ntoa(
                    fcntl.ioctl(sock.fileno(), SIOCGIFNETMASK, packed)[20:24])
            except OSError:
                continue  # no IPv4 address
            mac = None
            try:
                raw = fcntl.ioctl(sock.fileno(), SIOCGIFHWADDR, packed)[18:24]
                if any(raw):
                    mac = ":".join("%02x" % b for b in raw)
            except OSError:
                pass
            found.append(Interface(name, ip, mask, mac))
    finally:
        sock.close()
    return found


def parse_ifconfig(text):
    """Interfaces from BSD/macOS `ifconfig` output."""
    found = []
    name = mac = None
    pending = []
    # An interface's addresses are collected in `pending` until the next header line, when
    # its MAC (which may come after them) is known.
    for line in text.splitlines():
        header = (re.match(r"^([A-Za-z0-9_.-]+):? ?flags", line) or
                  re.match(r"^([A-Za-z0-9]+): ", line))
        if header and not line.startswith(("\t", " ")):
            found.extend(Interface(name, ip, mask, mac) for ip, mask in pending)
            name, mac, pending = header.group(1), None, []
            continue
        m = re.search(r"\bether ([0-9a-fA-F:]{17})", line)
        if m:
            mac = m.group(1).lower()
        m = re.search(
            r"\binet (\d+\.\d+\.\d+\.\d+)\s+netmask (0x[0-9a-fA-F]+|\d+\.\d+\.\d+\.\d+)", line)
        if m:
            mask = m.group(2)
            # macOS writes the netmask in hex (0xffffff00).
            if mask.startswith("0x"):
                mask = socket.inet_ntoa(struct.pack(">I", int(mask, 16)))
            pending.append((m.group(1), mask))
    found.extend(Interface(name, ip, mask, mac) for ip, mask in pending)
    return found


def parse_windows(getmac_csv, ipconfig_text):
    """Interfaces from `getmac /v /fo csv` and `ipconfig`.

    ipconfig output is localized, so it is parsed by structure: an adapter heading, then IPv4
    addresses and masks in order. The adapter's MAC and NPF device name come from getmac,
    matched by name.
    """
    adapters = {}
    for line in getmac_csv.splitlines()[1:]:
        # Columns: connection name, adapter, MAC, transport name (holds the adapter's GUID).
        cells = [c.strip('"') for c in re.findall(r'"[^"]*"', line)]
        if len(cells) >= 4:
            guid = re.search(r"\{[0-9A-Fa-f-]+\}", cells[3])
            adapters[cells[0]] = {
                "mac": (cells[2].replace("-", ":").lower()
                        if re.match(r"[0-9A-F-]{17}", cells[2], re.I) else None),
                "device": "\\Device\\NPF_" + guid.group(0) if guid else cells[0],
            }
    found = []
    current = None
    ip = None
    for line in ipconfig_text.splitlines():
        if line and not line.startswith(" "):
            heading = line.strip().rstrip(":")
            current = next((n for n in adapters if heading.endswith(n)), heading)
            ip = None
            continue
        m = re.search(r"(\d+\.\d+\.\d+\.\d+)", line)
        if not m:
            continue
        value = m.group(1)
        # The first address after an IPv4 label is the IP; the next one starting 255. is
        # its mask (gateways and DNS servers come later and are ignored).
        if ip is None and ("IPv4" in line or re.search(r"IP.*Address", line)):
            ip = value
        elif ip and value.startswith("255."):
            info = adapters.get(current, {})
            card = Interface(info.get("device", current), ip, value, info.get("mac"))
            card.title = current if card.name != current else ""
            found.append(card)
            ip = None
    return found


# One PowerShell call that prints the adapters and their IPv4 addresses as JSON.
POWERSHELL = (
    "ConvertTo-Json -Compress -Depth 3 @{"
    "a=@(Get-NetAdapter | Select-Object ifIndex,InterfaceGuid,MacAddress,Name,"
    "PhysicalMediaType,Status,InterfaceDescription);"
    "i=@(Get-NetIPAddress -AddressFamily IPv4 | "
    "Select-Object InterfaceIndex,IPAddress,PrefixLength,AddressState)}"
)

# Windows adapters that are not a cable to a network, by their description.
VIRTUAL_WINDOWS = re.compile(r"loopback|virtual|hyper-v|vpn|tap-|wintun|wireguard|vmware|"
                             r"virtualbox|teredo|bluetooth|wan miniport", re.I)
# Get-NetIPAddress's AddressState: Invalid (0), Tentative (1) and Duplicate (2) are not
# usable. (Windows PowerShell writes the number, PowerShell 7 the name.)
UNUSABLE_STATES = {0, 1, 2, "Invalid", "Tentative", "Duplicate"}


def parse_powershell(text):
    """Interfaces from the POWERSHELL command's JSON (Get-NetAdapter + Get-NetIPAddress).
    Unlike ipconfig's, this output is the same in every Windows language."""
    try:
        data = json.loads(text)
    except ValueError:
        return []

    def items(value):
        """PowerShell's JSON list as a list (it writes a one-item list as the item alone)."""
        return value if isinstance(value, list) else [value] if value else []
    adapters = {a.get("ifIndex"): a for a in items(data.get("a"))}
    found = []
    for entry in items(data.get("i")):
        adapter = adapters.get(entry.get("InterfaceIndex"))
        ip = entry.get("IPAddress")
        if not adapter or not ip:
            continue  # loopback and tunnels have no adapter
        status = adapter.get("Status")
        if status not in (None, "", "Up") or entry.get("AddressState") in UNUSABLE_STATES:
            continue  # disconnected or disabled: Windows still lists a 169.254 address for it
        prefix = int(entry.get("PrefixLength") or 24)
        mask = str(ipaddress.IPv4Network("0.0.0.0/%d" % prefix).netmask)
        mac = (adapter.get("MacAddress") or "").replace("-", ":").lower() or None
        guid = adapter.get("InterfaceGuid")
        name = "\\Device\\NPF_" + guid if guid else adapter.get("Name")
        wifi = "802.11" in str(adapter.get("PhysicalMediaType") or "") or \
            _wifi_name(adapter.get("Name"))
        card = Interface(name, ip, mask, mac, wifi)
        card.description = adapter.get("InterfaceDescription") or ""
        card.title = adapter.get("Name") or ""
        found.append(card)
    return found


def hidden(gui=False):
    """Arguments for subprocess.run that keep a command's console window from opening on Windows
    (the app has no console, so each command would otherwise open its own window). `gui`: a
    program with windows of its own (an installer, the app itself), which are shown: only no
    console for it."""
    if not sys.platform.startswith("win"):
        return {}
    if gui:
        return {"creationflags": 0x00000008}  # DETACHED_PROCESS
    info = subprocess.STARTUPINFO()
    info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    info.wShowWindow = 0  # SW_HIDE
    return {"creationflags": 0x08000000, "startupinfo": info}  # CREATE_NO_WINDOW


def run_command(cmd, timeout=10):
    """A command's output, or "". Also tries /sbin and /usr/sbin, which sudo may omit from PATH."""
    for program in (cmd[0], "/sbin/" + cmd[0], "/usr/sbin/" + cmd[0]):
        try:
            return subprocess.run([program] + cmd[1:], capture_output=True, text=True,
                                  timeout=timeout, **hidden()).stdout
        except FileNotFoundError:
            continue
        except (OSError, subprocess.SubprocessError):
            return ""
    return ""


# On Windows the list comes from PowerShell, which takes a second or more to start: it is kept
# for a few seconds, so that one scan (which asks several times) starts it once.
_cache = {"at": 0.0, "found": None}
_cache_lock = threading.Lock()
CACHE_SECONDS = 5.0


def interfaces():
    """Every interface with an IPv4 address, excluding loopback."""
    if sys.platform != "win32":
        return _interfaces()
    with _cache_lock:
        if _cache["found"] is None or time.monotonic() - _cache["at"] > CACHE_SECONDS:
            _cache["found"] = _interfaces()
            _cache["at"] = time.monotonic()
        return list(_cache["found"])


def _wifi_name(name):
    """Whether a card's name says it is Wi-Fi (Windows names it "Wi-Fi" or "WLAN")."""
    return bool(re.search(r"wi-?fi|wlan|wireless|airport", name or "", re.I))


def parse_hardware_ports(text):
    """The device names of the Wi-Fi ports in macOS's `networksetup -listallhardwareports`."""
    found = set()
    port = None
    for line in text.splitlines():
        if line.startswith("Hardware Port:"):
            port = line.split(":", 1)[1].strip()
        elif line.startswith("Device:") and port and _wifi_name(port):
            found.add(line.split(":", 1)[1].strip())
    return found


def port_names(text):
    """{device: hardware port} from macOS's `networksetup -listallhardwareports`."""
    found, port = {}, None
    for line in text.splitlines():
        if line.startswith("Hardware Port:"):
            port = line.split(":", 1)[1].strip()
        elif line.startswith("Device:") and port:
            found[line.split(":", 1)[1].strip()] = port
    return found


_mac_wifi = None
_mac_ports = None  # macOS: card name -> its hardware port's name


def wifi_names():
    """The names of this computer's Wi-Fi cards (macOS and Linux; on Windows the card list
    says so itself)."""
    global _mac_wifi, _mac_ports
    if sys.platform == "darwin":
        if not _mac_ports:  # (read again until it answers)
            text = run_command(["networksetup", "-listallhardwareports"])
            _mac_wifi = parse_hardware_ports(text)
            _mac_ports = port_names(text)
        return _mac_wifi
    if sys.platform.startswith("linux"):
        try:
            return {n for n in os.listdir("/sys/class/net")
                    if os.path.exists("/sys/class/net/%s/wireless" % n) or
                    os.path.exists("/sys/class/net/%s/phy80211" % n)}
        except OSError:
            return set()
    return set()


# Cards that are not a cable to a network: bridges (macOS's Thunderbolt Bridge often has a
# 169.254 address of its own), VPN tunnels, virtual machines and containers, AirDrop.
VIRTUAL = re.compile(r"^(bridge|utun|tun|tap|gif|stf|awdl|llw|anpi|ap\d|vmnet|vboxnet|veth|"
                     r"docker|br-|virbr|lo)", re.I)


TRUNK_PREFIX = "NM-VLAN"  # (trunk.PREFIX: Trunk Mode's Windows VLAN cards, on a cable: wired)


def card_label(card):
    """A card as the Network card menu lists it: "en16  ·  192.0.2.10", with "(Wi-Fi)" or
    "(virtual)" (#92: a bridge, VPN tunnel or virtual machine's card) after it."""
    kind = ("  (Wi-Fi)" if card.wifi else
            "  (virtual)" if getattr(card, "virtual", False) else "")
    return "%s  ·  %s%s" % (getattr(card, "shown", card.name), card.ip, kind)


def _interfaces():
    found = _cards()
    names = wifi_names()
    for i in found:
        i.wifi = i.wifi or i.name in names
        i.virtual = not (i.name or "").startswith(TRUNK_PREFIX) and (
            bool(VIRTUAL.match(i.name or "")) or "Thunderbolt Bridge" in (
                _mac_ports or {}).get(i.name, "") or bool(
                VIRTUAL_WINDOWS.search(getattr(i, "description", "") or "")))
    return found


def _cards():
    if sys.platform.startswith("linux"):
        try:
            found = _linux()
        except (ImportError, OSError):
            found = []
    elif sys.platform == "win32":
        found = parse_powershell(run_command(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", POWERSHELL]))
        if not found:
            found = parse_windows(run_command(["getmac", "/v", "/fo", "csv"]),
                                  run_command(["ipconfig"]))
    else:
        found = parse_ifconfig(run_command(["ifconfig"]))
    return [i for i in found if not ipaddress.ip_address(i.ip).is_loopback]


_source_cache = {"at": 0.0, "cards": []}
_arp_cards = {}  # IP -> the card its ARP entry is on (from the last scan: remember_cards)


IP_BOUND_IF = 25  # (macOS: hold a socket to one card)


def remember_cards(cards):
    """The card each device's ARP entry is on ({ip: card name}), from a scan: source_for then
    sends to a device out of that card when two cards are on the same subnet."""
    _arp_cards.clear()
    _arp_cards.update(cards or {})


def source_for(target):
    """This computer's address on the card that `target` is on (the card of its ARP entry, else
    its subnet's, a wired card first), or None. Requests to a device are sent from it: macOS
    sends a socket's packets out of the card of the address it is bound to, and otherwise
    routes all 169.254 traffic through one card (often Wi-Fi), so a link-local device on
    another card would never be reached."""
    try:
        addr = ipaddress.ip_address(target)
    except ValueError:
        return None
    if time.monotonic() - _source_cache["at"] > 10:
        try:
            _source_cache["cards"] = interfaces()
        except Exception:  # unexpected output from a system tool: send as before
            _source_cache["cards"] = []
        _source_cache["at"] = time.monotonic()
    on = [i for i in _source_cache["cards"] if addr in i.network]
    on.sort(key=lambda i: (i.name != _arp_cards.get(target), i.wifi,
                           getattr(i, "virtual", False)))
    return on[0].ip if on else None


def network_of(ip):
    """The network `ip` is on, as text ("192.168.10.0/24"): the subnet of this computer's
    card that it is on, else its /24. None for an address that is not an IPv4 address."""
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return None
    source_for(ip)  # (the cards, read at most every 10 s)
    card = next((i for i in _source_cache["cards"] if addr in i.network), None)
    if card is not None:
        return str(card.network)
    return str(ipaddress.ip_network("%s/24" % ip, strict=False))


def link_local_sources(target):
    """For a link-local `target` (169.254), every card with a link-local address, as
    [(this computer's address on it, card name)], the card it answered on last first: each
    is the same network to the routing table, but a different cable. [] for any other
    address."""
    try:
        addr = ipaddress.ip_address(target)
    except ValueError:
        return []
    if not addr.is_link_local:
        return []
    source_for(target)  # (the cards, read at most every 10 s)
    on = [i for i in _source_cache["cards"] if addr in i.network]
    on.sort(key=lambda i: (i.name != _arp_cards.get(target), i.wifi,
                           getattr(i, "virtual", False)))
    return [(i.ip, i.name) for i in on]


def remember_card(target, card):
    """`target` answered on `card`: requests to it go from that card first."""
    if target and card:
        _arp_cards[target] = card


def card_sources(target):
    """[(this computer's address, card name)] for every card on `target`'s subnet: the card
    it answered on last first, then wired cards, then the others. Two VLANs can use one
    subnet (a card on each): the routing table sends everything out of one of them."""
    try:
        addr = ipaddress.ip_address(target)
    except ValueError:
        return []
    source_for(target)  # (the cards, read at most every 10 s)
    on = [i for i in _source_cache["cards"] if addr in i.network]
    on.sort(key=lambda i: (i.name != _arp_cards.get(target), i.wifi,
                           getattr(i, "virtual", False)))
    return [(i.ip, i.name) for i in on]


def connect(target, port, timeout=None):
    """A TCP connection to `target` from a card on its network: each card on its subnet in
    turn (card_sources) until one connects, that card remembered for the next time. On a Mac
    the socket is held to the card (IP_BOUND_IF), elsewhere bound to the card's address.
    Without a card on its subnet: as the routing table says. Raises OSError."""
    sources = card_sources(target)
    if not sources:
        return socket.create_connection((target, port), timeout=timeout)
    error = None
    for source, card in sources:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if sys.platform == "darwin":
                sock.setsockopt(socket.IPPROTO_IP, IP_BOUND_IF, socket.if_nametoindex(card))
            sock.bind((source, 0))
            sock.settimeout(timeout)
            sock.connect((target, port))
        except OSError as err:
            sock.close()
            error = err
            continue
        remember_card(target, card)
        return sock
    raise error


def source_address(target):
    """(this computer's address on `target`'s card, 0): for a TCP connection
    (socket.create_connection, http.client) to leave through that card, whatever the routing
    table says; or None (no card on its network: as the routing table says)."""
    source = source_for(target)
    return (source, 0) if source else None


def udp_socket(target, timeout=None, card=None):
    """A UDP socket for talking to `target` out of a card on its subnet: `card` (a pair from
    card_sources), else the first of card_sources. On a Mac the socket is held to the card
    (IP_BOUND_IF): bound to an address alone, a packet leaves through whichever card the
    routing table names, the wrong VLAN when two VLANs use one subnet."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    if card is None:
        card = next(iter(card_sources(target)), None)
    if card:
        source, name = card
        try:
            if sys.platform == "darwin" and name:
                sock.setsockopt(socket.IPPROTO_IP, IP_BOUND_IF, socket.if_nametoindex(name))
            sock.bind((source, 0))
        except OSError:
            pass  # (the card or its address went away: send as before)
    if timeout is not None:
        sock.settimeout(timeout)
    return sock


def udp_cards(target):
    """The cards to try a UDP request to `target` from, in turn: card_sources, or [None] (as
    the routing table says) without a card on its subnet."""
    return card_sources(target) or [None]


def find(ip_or_name):
    """The interface with this IP or name, or None."""
    for i in interfaces():
        if ip_or_name in (i.ip, i.name):
            return i
    return None


def join_group(sock, group, interface_ips=None):
    """Join a multicast group on each interface address given (a string, a list, or None for
    the system's default). Raises OSError only if no join succeeded."""
    if isinstance(interface_ips, str) or interface_ips is None:
        interface_ips = [interface_ips or "0.0.0.0"]
    error = None
    joined = 0
    for ip in interface_ips:
        try:
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                            socket.inet_aton(group) + socket.inet_aton(ip))
            joined += 1
        except OSError as err:
            error = err
    if not joined:
        raise error or OSError("no interface to join %s on" % group)


def rejoin_group(sock, group, interface_ips=None):
    """Join `group` again on each interface address given (as join_group, without raising):
    a card that went down and came back up, or a new card, has lost or never had the
    membership, and its multicast is no longer received. Joining where the membership is
    still held fails harmlessly."""
    if isinstance(interface_ips, str) or interface_ips is None:
        interface_ips = [interface_ips or "0.0.0.0"]
    for ip in interface_ips:
        try:
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                            socket.inet_aton(group) + socket.inet_aton(ip))
        except OSError:
            pass


def parse_proc_route(text):
    """Default gateways from Linux's /proc/net/route (addresses in little-endian hex)."""
    found = []
    for line in text.splitlines()[1:]:
        parts = line.split()
        # Columns: interface, destination, gateway, ...; destination 0 is the default route.
        if len(parts) > 2 and parts[1] == "00000000" and parts[2] != "00000000":
            try:
                found.append(socket.inet_ntoa(struct.pack("<I", int(parts[2], 16))))
            except (ValueError, struct.error):
                continue
    return found


def parse_route_table(text):
    """Default gateways from `netstat -rn` (macOS) or `route print -4` (Windows)."""
    found = []
    for line in text.splitlines():
        parts = line.split()
        # macOS: "default <gateway> ..."; Windows: "0.0.0.0 0.0.0.0 <gateway> ...".
        if len(parts) >= 2 and parts[0] in ("default", "0.0.0.0") and \
                (parts[0] == "default" or (len(parts) > 2 and parts[1] == "0.0.0.0")):
            gateway = parts[1] if parts[0] == "default" else parts[2]
            if re.fullmatch(r"\d+\.\d+\.\d+\.\d+", gateway) and gateway != "0.0.0.0":
                found.append(gateway)
    return found


def parse_windows_ipconfig(text):
    """{"routers": [...], "dhcp": [...]} from `ipconfig /all`: each adapter's Default Gateway
    and DHCP Server (IPv4). A value can continue on the next lines (an IPv6 gateway first,
    then the IPv4 one)."""
    found = {"routers": [], "dhcp": []}
    key = None
    for line in text.splitlines():
        labeled = re.match(r"^\s+(\S.*?)(?: \.)+ *: ?(.*)$", line)
        if labeled:
            name = labeled.group(1).lower()
            key = "routers" if name.startswith("default gateway") else \
                "dhcp" if name.startswith("dhcp server") else None
            value = labeled.group(2)
        elif key and line.startswith(" " * 8) and line.strip():
            value = line.strip()  # (a continuation of the value above)
        else:
            key = None
            continue
        address = re.fullmatch(r"\s*(\d+\.\d+\.\d+\.\d+)\s*", value)
        if key and address and address.group(1) != "0.0.0.0":
            found[key].append(address.group(1))
    return found


def card_routers(cards):
    """{"routers": [...], "dhcp": [...]}: the router and the DHCP server of each of these cards
    (names), as the system has them from DHCP. A card's router is not the computer's default
    gateway when the default route goes out another card (a show network's router)."""
    found = {"routers": [], "dhcp": []}
    if sys.platform == "darwin":
        for card in cards:
            for key, option in (("routers", "router"), ("dhcp", "server_identifier")):
                value = run_command(["ipconfig", "getoption", card, option], timeout=3).strip()
                if re.fullmatch(r"\d+\.\d+\.\d+\.\d+", value):
                    found[key].append(value)
    elif sys.platform == "win32":
        found = parse_windows_ipconfig(run_command(["ipconfig", "/all"]))
    else:
        for card in cards:
            text = run_command(["nmcli", "-t", "-f", "IP4.GATEWAY,DHCP4", "device", "show", card],
                               timeout=3)
            for line in text.splitlines():
                address = re.search(r"(\d+\.\d+\.\d+\.\d+)\s*$", line)
                if not address:
                    continue
                if line.startswith("IP4.GATEWAY"):
                    found["routers"].append(address.group(1))
                elif "dhcp_server_identifier" in line:
                    found["dhcp"].append(address.group(1))
    return {k: list(dict.fromkeys(v)) for k, v in found.items()}


def parse_route_get(text):
    """The interface in `route -n get` (macOS) or `ip route get` (Linux) output, or None."""
    m = re.search(r"^\s*interface:\s*(\S+)", text or "", re.M) or \
        re.search(r"\bdev\s+(\S+)", text or "")
    return m.group(1) if m else None


def linklocal_route():
    """The card that 169.254 traffic leaves through by the routing table, or None (Windows,
    or not known). A computer sends all of it out of one card; macOS puts it on its first
    network service, often Wi-Fi."""
    if sys.platform == "darwin":
        return parse_route_get(run_command(["route", "-n", "get", "169.254.1.1"]))
    if sys.platform.startswith("linux"):
        return parse_route_get(run_command(["ip", "route", "get", "169.254.1.1"]))
    return None


def default_gateways():
    """This computer's default gateways (its routers), IPv4."""
    if sys.platform.startswith("linux"):
        try:
            with open("/proc/net/route") as f:
                found = parse_proc_route(f.read())
        except OSError:
            found = []
    elif sys.platform == "win32":
        found = parse_route_table(run_command(["route", "print", "-4"]))
    else:
        found = parse_route_table(run_command(["netstat", "-rn", "-f", "inet"]))
    return list(dict.fromkeys(found))
