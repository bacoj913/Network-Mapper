"""Find every device on the network, not only Dante devices.

    sweep()      send one small UDP packet to every address on each subnet (up to a /22), which
                 makes this computer ARP for them; every device that answers enters the ARP table
    heartbeat()  listen to Dante's heartbeat multicast (224.0.0.233:8708), which every Dante
                 device sends about once a second, even when its mDNS is not received
    vendor()     the manufacturer from the MAC prefix, using the system's OUI list if present
    dns_names()  reverse DNS names, looked up in parallel with a time limit

Nothing here requires root.
"""

import concurrent.futures
import ipaddress
import os
import socket
import time

from . import netif, pacing

HEARTBEAT_GROUP = "224.0.0.233"
HEARTBEAT_PORT = 8708
MAX_SWEEP = 256  # addresses in a /24: the largest subnet swept whole (a larger one: own /24)
# The sweep is paced: one packet every SWEEP_GAP seconds in all, the cards taken in turn. Each
# packet makes this computer broadcast an ARP request to every device on the network, and a
# burst of hundreds at once overruns small devices (an ESP32-based controller stops working).
SWEEP_GAP = 0.005

# Consulted before the system's OUI list (and used when there is none): the professional audio
# manufacturers' own MAC prefixes, from the IEEE registry, with their common names. (Some
# manufacturers, including RME and Allen & Heath, have no prefix of their own; their devices are
# identified by what they report.)
_BUILTIN_OUI = {
    "c0a8f0": "Adamson",
    "7c6c8f": "AMS Neve",
    "001ce2": "Attero Tech",
    "001dc1": "Audinate",
    "000a45": "Audio-Technica",
    "00a07e": "Avid",
    "001564": "Behringer",
    "784501": "Biamp",
    "000b7c": "Bosch (RTS, EV, Dynacord)",
    "000c8a": "Bose",
    "0452c7": "Bose",
    "08df1f": "Bose",
    "2811a5": "Bose",
    "2c41a1": "Bose",
    "4c875d": "Bose",
    "60abd2": "Bose",
    "782b64": "Bose",
    "acbf71": "Bose",
    "bc87fa": "Bose",
    "c87b23": "Bose",
    "000d07": "Calrec",
    "000e98": "Clear-Com",
    "00c068": "Clear-Com",
    "009079": "ClearOne",
    "00107f": "Crestron",
    "c44268": "Crestron",
    "3cc0c6": "d&b audiotechnik",
    "00d062": "Digigram",
    "00130e": "Focusrite",
    "08fae0": "Fohhn",
    "ac4723": "Genelec",
    "002203": "Glensound",
    "000fd4": "Harman (Soundcraft, BSS, Crown, JBL)",
    "000fd7": "Harman (Soundcraft, BSS, Crown, JBL)",
    "00165a": "Harman (Soundcraft, BSS, Crown, JBL)",
    "001b92": "L-Acoustics",
    "000b72": "Lawo",
    "002434": "Lectrosonics",
    "d0699e": "Luminex",
    "30d659": "Merging Technologies",
    "001cab": "Meyer Sound",
    "10c73f": "Midas",
    "0001f2": "MOTU",
    "002184": "Powersoft",
    "000a92": "PreSonus",
    "006074": "QSC",
    "58856e": "QSC",
    "d41c1c": "RCF",
    "00197c": "Riedel",
    "000f9b": "Ross Video",
    "001694": "Sennheiser",
    "001b66": "Sennheiser",
    "000edd": "Shure",
    "d834ee": "Shure",
    "d0a4b1": "Sonifex",
    "00121b": "Sound Devices",
    "000422": "Studio Technologies",
    "000cd0": "Symetrix",
    "00022e": "TASCAM",
    "fc4463": "Universal Audio",
    "00a0de": "Yamaha",
    "ac44f2": "Yamaha",
    "f4d580": "Yamaha",
}

_OUI_FILES = (
    "/usr/share/wireshark/manuf",
    "/usr/share/ieee-data/oui.txt",
    "/usr/share/misc/oui.txt",
    "/usr/share/nmap/nmap-mac-prefixes",
    "/opt/homebrew/share/wireshark/manuf",
    "/usr/local/share/wireshark/manuf",
    "/Applications/Wireshark.app/Contents/Resources/share/wireshark/manuf",
    r"C:\Program Files\Wireshark\manuf",
)
_oui = None


# Every manufacturer in the IEEE registry, shipped with the application (macOS and Windows have
# no list of their own): "prefix<TAB>manufacturer" lines, gzipped.
_BUNDLED_OUI = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "oui.txt.gz")


def _load_oui():
    """{6-hex-digit prefix: manufacturer}: the built-in professional audio list, then the bundled
    IEEE list, then the first system OUI file found (each adds only prefixes not yet known)."""
    table = dict(_BUILTIN_OUI)
    try:
        import gzip
        with gzip.open(_BUNDLED_OUI, "rt", encoding="utf-8") as f:
            for line in f:
                prefix, _, name = line.rstrip("\n").partition("\t")
                if name and not prefix.startswith("#"):
                    table.setdefault(prefix, name)
    except OSError:
        pass
    for path in _OUI_FILES:  # the system's list (which may have newer prefixes)
        if not os.path.exists(path):
            continue
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                for line in f:
                    if line.startswith("#") or not line.strip():
                        continue
                    if "(hex)" in line:  # IEEE oui.txt: "00-1D-C1   (hex)    Audinate Pty L"
                        prefix, _, name = line.partition("(hex)")
                        key = prefix.strip().replace("-", "").lower()
                    else:  # manuf: "00:1D:C1\tAudinate\tAudinate Pty L"; nmap: "001DC1 Audinate"
                        parts = line.split(None, 1) if "\t" not in line else line.split("\t")
                        if len(parts) < 2:
                            continue
                        key = parts[0].replace(":", "").replace("-", "").lower()
                        name = parts[-1] if len(parts) > 2 else parts[1]
                        if "/" in key:
                            continue  # longer prefixes (/28, /36)
                    # (The IEEE's own blocks are shared among many manufacturers: none is recorded.)
                    if len(key) == 6 and "registration authority" not in name.lower():
                        table.setdefault(key, name.strip())
        except OSError:
            continue
        break
    return table


def vendor(mac):
    """The manufacturer's name for a MAC, "Private (random) address", or None."""
    global _oui
    if not mac:
        return None
    digits = mac.replace(":", "").replace("-", "").lower()
    if len(digits) != 12:
        return None
    # The locally administered bit (second-lowest bit of the first byte): phones and
    # computers that randomize their MAC per network.
    if int(digits[1], 16) & 0x2:
        return "Private (random) address"
    if _oui is None:
        _oui = _load_oui()
    return _oui.get(digits[:6])


def sweep_targets(interfaces, known=()):
    """The addresses to sweep, as (source, target): each interface's subnet if it is a /24 or
    smaller, else its own /24 (a link-local 169.254/16 network, a /22). Addresses already in
    the ARP cache (`known`) are left out: they need no ARP request. The cards are taken in
    turn, so that no network receives a run of requests while another waits."""
    known = set(known)
    lists = []
    for i in interfaces:
        net = i.network
        if net.num_addresses > MAX_SWEEP:
            net = ipaddress.IPv4Network("%s/24" % i.ip, strict=False)
        lists.append([(i.ip, str(host)) for host in net.hosts()
                      if str(host) != i.ip and str(host) not in known])
    targets = []
    for n in range(max((len(t) for t in lists), default=0)):
        targets += [t[n] for t in lists if n < len(t)]
    return targets


def sweep(interfaces, settle=1.5):
    """Make this computer ARP for every address on its subnets not already in its ARP cache,
    one packet every SWEEP_GAP seconds; read the ARP table afterwards."""
    socks = {}
    try:
        from .topology import arp_table  # (the ARP cache now: those need no request)
        known = arp_table(interfaces)
    except Exception:
        known = {}
    try:
        for source, target in sweep_targets(interfaces, known):
            time.sleep(SWEEP_GAP)
            sock = socks.get(source)
            if sock is None:
                sock = socks[source] = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                try:
                    sock.bind((source, 0))
                except OSError:
                    pass
            try:
                sock.sendto(b"\x00", (target, 9))  # the discard port
            except OSError:
                pass
        time.sleep(settle)
    finally:
        for sock in socks.values():
            sock.close()


def alive(ips, timeout=1.0, workers=32):
    """The addresses among `ips` that answer one ping (the system's ping command, so no
    administrator rights are needed). Devices that block ping do not answer."""
    import subprocess
    import sys

    def answers(ip):
        if sys.platform.startswith("win"):
            command = ["ping", "-n", "1", "-w", str(int(timeout * 1000)), ip]
        else:
            command = ["ping", "-c", "1", "-W", str(int(timeout)) if sys.platform.startswith(
                "linux") else str(int(timeout * 1000)), ip]
        pacing.pace()
        try:
            return subprocess.run(command, capture_output=True, timeout=timeout + 2,
                                  **netif.hidden()).returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False
    ips = list(ips)
    if not ips:
        return set()
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        return {ip for ip, ok in zip(ips, pool.map(answers, ips)) if ok}


def heartbeat(duration=3.0, interface_ip=None):
    """The IPs that sent a Dante heartbeat while listening (interface_ip: one or a list)."""
    found = set()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        sock.bind(("", HEARTBEAT_PORT))
        netif.join_group(sock, HEARTBEAT_GROUP, interface_ip)
        deadline = time.monotonic() + duration
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            sock.settimeout(remaining)
            try:
                _, (ip, _) = sock.recvfrom(2048)
            except socket.timeout:
                break
            found.add(ip)
    except OSError:
        pass
    finally:
        sock.close()
    return found


def dns_names(ips, timeout=3.0):
    """{ip: name} from reverse DNS, abandoning lookups not answered within `timeout`."""
    names = {}
    if not ips:
        return names
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=32)
    futures = {pool.submit(socket.gethostbyaddr, ip): ip for ip in ips}
    done, _ = concurrent.futures.wait(futures, timeout=timeout)
    for future in done:
        try:
            names[futures[future]] = future.result()[0]
        except (OSError, UnicodeError):
            pass
    pool.shutdown(wait=False)
    return names
