"""Find every device on the network, not just Dante ones.

    sweep()      send one small UDP packet to every address on each subnet (up to a /22), which
                 makes this computer ARP for them; whatever answers lands in the ARP table
    heartbeat()  listen to Dante's heartbeat multicast (224.0.0.233:8708), which every Dante
                 device sends about once a second, even when its mDNS goes unheard
    vendor()     the manufacturer from the MAC prefix, from the system's OUI list if there is one
    dns_names()  reverse DNS names, looked up in parallel with a time limit

Nothing here needs root.
"""

import concurrent.futures
import ipaddress
import os
import socket
import time

from . import netif

HEARTBEAT_GROUP = "224.0.0.233"
HEARTBEAT_PORT = 8708
MAX_SWEEP = 1024

# Used when the system has no OUI list. Only prefixes registered to pro-audio makers.
_BUILTIN_OUI = {
    "001dc1": "Audinate",
    "00a0de": "Yamaha",
    "000edd": "Shure",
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


def _load_oui():
    table = dict(_BUILTIN_OUI)
    for path in _OUI_FILES:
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
                    if len(key) == 6:
                        table.setdefault(key, name.strip())
        except OSError:
            continue
        break
    return table


def vendor(mac):
    """The maker's name for a MAC, "Private (random) address", or None."""
    global _oui
    if not mac:
        return None
    digits = mac.replace(":", "").replace("-", "").lower()
    if len(digits) != 12:
        return None
    if int(digits[1], 16) & 0x2:
        return "Private (random) address"
    if _oui is None:
        _oui = _load_oui()
    return _oui.get(digits[:6])


def sweep_targets(interfaces):
    """The addresses to sweep: each interface's subnet, if it's /22 or smaller."""
    targets = []
    for i in interfaces:
        net = i.network
        if net.num_addresses > MAX_SWEEP:
            # A big network (a 169.254/16 link-local one, say): only our own /24 of it.
            net = ipaddress.IPv4Network("%s/24" % i.ip, strict=False)
        targets.extend((i.ip, str(host)) for host in net.hosts() if str(host) != i.ip)
    return targets


def sweep(interfaces, settle=1.5):
    """Make this computer ARP for every address on its subnets. Read the ARP table after."""
    socks = {}
    try:
        for source, target in sweep_targets(interfaces):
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


def heartbeat(duration=3.0, interface_ip=None):
    """IPs that sent a Dante heartbeat while we listened. interface_ip: one or a list."""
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
    """{ip: name} from reverse DNS, giving up on whatever hasn't answered within `timeout`."""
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
