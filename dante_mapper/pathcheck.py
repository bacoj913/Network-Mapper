"""Path checks, run after a scan: whether full-size packets get through, and whether other
programs reach each card's network through that card.

    MTU          a VLAN interface carries a 4-byte tag in its parent card's frames: its MTU
                 must be at most the parent's less 4 (macOS vlan1 on en17 at 1500: 1496), or
                 full-size packets are dropped
    Full size    a few devices on each card are pinged with full-size packets that may not be
                 split (1472 bytes of data: a 1500-byte packet); one that answers small pings
                 but not those has a smaller MTU somewhere on the way (a switch, a link)
    Routing      the card the routing table uses for each card's network: another card means
                 other programs (a browser) send to that network the wrong way, as when a
                 card's route is not there yet (macOS adds it once DHCP finishes)

Results go into the scan's raw results as "path_check"; topology.build reports them."""

import concurrent.futures
import ipaddress
import os
import re
import subprocess
import sys

FULL = 1472  # ICMP data in a 1500-byte packet (1500 - 20 IP - 8 ICMP)
TAGGED = 1468  # the same less a 4-byte VLAN tag
PER_CARD = 4  # devices tested with full-size packets on each card


def parse_ifconfig_links(text):
    """{interface: {"mtu", "vlan", "parent", "vlan_mtu"}} from macOS / BSD `ifconfig` output
    ("vlan_mtu": the card carries a VLAN tag on top of a full-size packet, VLAN_MTU)."""
    links, name = {}, None
    for line in text.splitlines():
        header = re.match(r"^([A-Za-z0-9_.-]+): flags=\S+.*?\bmtu (\d+)", line)
        if header:
            name = header.group(1)
            links[name] = {"mtu": int(header.group(2)), "vlan": None, "parent": None,
                           "vlan_mtu": False}
            continue
        if name and re.search(r"\boptions=\w+<[^>]*\bVLAN_MTU\b", line):
            links[name]["vlan_mtu"] = True
        vlan = re.search(r"\bvlan: (\d+) parent interface: ([A-Za-z0-9_.-]+)", line)
        if vlan and name:
            links[name].update(vlan=int(vlan.group(1)), parent=vlan.group(2))
    return links


def parse_linux_vlans(text):
    """{interface: (vlan, parent)} from /proc/net/vlan/config."""
    found = {}
    for line in text.splitlines():
        parts = [p.strip() for p in line.split("|")]
        if len(parts) == 3 and parts[1].isdigit():
            found[parts[0]] = (int(parts[1]), parts[2])
    return found


def links():
    """Every interface's MTU and, for a VLAN interface, its VLAN and parent card."""
    if sys.platform == "darwin" or sys.platform.startswith("freebsd"):
        try:
            return parse_ifconfig_links(_run(["ifconfig"]))
        except (OSError, subprocess.SubprocessError):
            return {}
    if sys.platform.startswith("linux"):
        found = {}
        try:
            names = os.listdir("/sys/class/net")
        except OSError:
            return {}
        try:
            with open("/proc/net/vlan/config") as f:
                vlans = parse_linux_vlans(f.read())
        except OSError:
            vlans = {}
        for name in names:
            try:
                with open("/sys/class/net/%s/mtu" % name) as f:
                    mtu = int(f.read().strip())
            except (OSError, ValueError):
                continue
            vlan, parent = vlans.get(name, (None, None))
            # (Linux: a VLAN interface's frames carry the tag on top of the parent's MTU)
            found[name] = {"mtu": mtu, "vlan": vlan, "parent": parent, "vlan_mtu": True}
        return found
    return {}  # (Windows: VLAN interfaces are the driver's, not shown this way)


def mtu_problems(found, in_use=None):
    """The VLAN interfaces whose MTU leaves no room for the tag in their parent's frames (a
    parent with VLAN_MTU carries the tag on top of a full-size packet: no problem):
    [{"card", "mtu", "vlan", "parent", "parent_mtu"}]. `in_use`: the names of the cards the
    scan uses (a VLAN interface with no address, not in use, is left out)."""
    out = []
    for name, link in sorted(found.items()):
        if in_use is not None and name not in in_use:
            continue
        parent = found.get(link.get("parent") or "")
        if parent and not parent.get("vlan_mtu") and link.get("mtu") and \
                link["mtu"] > parent["mtu"] - 4:
            out.append({"card": name, "mtu": link["mtu"], "vlan": link.get("vlan"),
                        "parent": link["parent"], "parent_mtu": parent["mtu"]})
    return out


def _run(command, timeout=5):
    from .netif import hidden
    return subprocess.run(command, capture_output=True, text=True, timeout=timeout,
                          **hidden()).stdout


def parse_route_get(text):
    """The interface in `route -n get` (macOS) or `ip route get` (Linux) output, or None."""
    found = re.search(r"^\s*interface:\s*(\S+)", text, re.M) or \
        re.search(r"\bdev (\S+)", text)
    return found.group(1) if found else None


def route_card(ip):
    """The card the routing table sends `ip` through (what other programs use), or None."""
    if sys.platform == "darwin":
        command = ["route", "-n", "get", ip]
    elif sys.platform.startswith("linux"):
        command = ["ip", "route", "get", ip]
    else:
        return None
    try:
        return parse_route_get(_run(command))
    except (OSError, subprocess.SubprocessError):
        return None


def _on(card, net):
    try:
        return ipaddress.ip_address(card.get("ip") or "") in net
    except ValueError:
        return False


def route_problems(cards, route=route_card):
    """The cards whose own network the routing table sends through another card:
    [{"card", "subnet", "used"}]. Link-local networks (one route for every card) and Wi-Fi
    are left out."""
    out = []
    for card in cards:
        try:
            net = ipaddress.ip_network("%s/%s" % (card["ip"], card["netmask"]), strict=False)
        except (KeyError, TypeError, ValueError):
            continue
        if net.is_link_local or net.prefixlen > 30 or card.get("wifi"):
            continue
        probe = next((str(h) for h in net.hosts() if str(h) != card["ip"]), None)
        used = route(probe) if probe else None
        if used and used != card.get("name"):
            # The card used also on this subnet: two cards on one network (two ports, or
            # two VLANs with the same subnet), not a route still missing.
            shared = any(c.get("name") == used and _on(c, net) for c in cards)
            out.append({"card": card.get("name"), "subnet": str(net), "used": used,
                        **({"shared": True} if shared else {})})
    return out


def ping(ip, size, source=None, timeout=1.5):
    """Whether `ip` answers one ping of `size` bytes of data that may not be split (the
    don't-fragment bit), sent from `source` (this computer's address on its card)."""
    if sys.platform == "darwin":
        command = ["ping", "-c", "1", "-D", "-s", str(size), "-W", str(int(timeout * 1000))]
        command += ["-S", source] if source else []
    elif sys.platform == "win32":
        command = ["ping", "-n", "1", "-f", "-l", str(size), "-w", str(int(timeout * 1000))]
        command += ["-S", source] if source else []
    else:
        command = ["ping", "-c", "1", "-M", "do", "-s", str(size), "-W",
                   str(max(1, int(timeout)))]
        command += ["-I", source] if source else []
    try:
        from .netif import hidden
        result = subprocess.run(command, capture_output=True, text=True,
                                timeout=timeout + 3, **hidden())
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def targets(model, cards):
    """The devices to test on each card: {card name: [(device name, ip, this computer's
    address on the card)]}, Dante and intercom first, PER_CARD at most each."""
    out = {}
    nets = []
    for card in cards:
        try:
            nets.append((ipaddress.ip_network("%s/%s" % (card["ip"], card["netmask"]),
                                              strict=False), card))
        except (KeyError, TypeError, ValueError):
            continue
    devices = sorted(model.get("devices") or [], key=lambda d: (
        not d.get("dante"), d.get("kind") != "intercom", d.get("name") or ""))
    for d in devices:
        if d.get("kind") in ("self", "network"):
            continue
        for ip in d.get("ips") or []:
            try:
                addr = ipaddress.ip_address(ip)
            except ValueError:
                continue
            card = next((c for net, c in nets if addr in net and not net.is_link_local), None)
            if card and len(out.setdefault(card["name"], [])) < PER_CARD:
                out[card["name"]].append((d["name"], ip, card["ip"]))
                break
    return out


def full_size(model, cards, ping_one=ping):
    """The devices that answer small pings but not full-size ones: [{"device", "ip", "card",
    "tagged"}] ("tagged": a packet 4 bytes smaller gets through, so a VLAN tag is what does
    not fit)."""
    jobs = [(card, name, ip, source) for card, found in targets(model, cards).items()
            for name, ip, source in found]
    out = []

    def test(job):
        card, name, ip, source = job
        if not ping_one(ip, 56, source):
            return None  # (it does not answer ping at all: nothing to learn)
        if ping_one(ip, FULL, source):
            return None
        return {"device": name, "ip": ip, "card": card,
                "tagged": ping_one(ip, TAGGED, source)}
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        for found in pool.map(test, jobs):
            if found:
                out.append(found)
    return out


def check(model, cards, found_links=None, route=route_card, ping_one=ping):
    """Every path check: {"mtu": [...], "routes": [...], "full_size": [...]}."""
    in_use = {c.get("name") for c in cards}
    return {"mtu": mtu_problems(links() if found_links is None else found_links, in_use),
            "routes": route_problems(cards, route),
            "full_size": full_size(model, cards, ping_one)}
