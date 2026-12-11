"""Trunk Mode (Settings → Beta): addresses on the VLANs of a trunk port.

A computer on a switch's trunk port receives every VLAN tagged. Trunk Mode adds a VLAN interface
on the physical interface for each VLAN in the address list, and gives it an address, so this
app, a browser and every other app reach the devices on each VLAN.

Each row of the list is one address:

    {"on": True, "vlan": 101, "name": "Dante Primary", "type": "Dante Primary",
     "interface": "en7", "configure": "dhcp" | "dhcp_manual" | "auto" | "manual" | "off",
     "ip": "192.0.2.250", "mask": "255.255.255.0", "router": "", "dns": [], "search": [],
     "mtu": 0}

A VLAN can have more than one row (a DHCP or self-assigned address and a manual one).

Adding and removing interfaces needs administrator rights. One elevated run (the macOS
password dialog, pkexec on Linux, the Windows UAC prompt) does every step of a change and
also starts a small cleanup task, which waits for this app to end, then removes everything
it added. So the addresses are always removed when the app quits, even after a crash, with no
second prompt.

    macOS     ifconfig vlanN create / vlan TAG vlandev enX; ipconfig set (DHCP, INFORM, MANUAL);
              ifconfig alias for a second address; scutil for DNS
    Linux     ip link add ... type vlan; ip addr; dhclient, dhcpcd or udhcpc; resolvectl
    Windows   Intel PROSet (Add-IntelNetVLAN) on an Intel card where installed, else Hyper-V
              (a switch on the card and one host card per VLAN; Windows Pro, Enterprise or
              Education). Windows Home with another card: not possible, and the app says so.

Nothing here changes the default route: a router is kept for the VLAN's own use (it is
pinged for the status) and never replaces the computer's internet route.
"""

import ipaddress
import json
import os
import posixpath
import re
import shlex
import subprocess
import sys
import tempfile
import time

CONFIGURE = (("dhcp", "Using DHCP"), ("dhcp_manual", "Using DHCP with manual address"),
             ("auto", "Automatically from scan"), ("manual", "Manually"), ("off", "Off"))
CONFIGURE_TEXT = dict(CONFIGURE)
MANUAL_KINDS = ("dhcp_manual", "auto", "manual")  # rows with an address of their own
DHCP_KINDS = ("dhcp", "dhcp_manual")

# The Type menu: what is on the VLAN, grouped as QLab groups its network patch types.
TYPES = (
    ("Audio", ("Dante Primary", "Dante Secondary", "AES67", "Milan / AVB", "Ravenna",
               "Amplifier Control", "Allen & Heath", "Avid VENUE", "Behringer / Midas",
               "d&b DS100", "DiGiCo", "L-Acoustics L-ISA", "Lawo", "Meyer GALAXY",
               "Shure Wireless", "Sennheiser Wireless", "Yamaha")),
    ("Automation", ("Creative Conners Spikemark", "Kinesys", "zactrack")),
    ("Communications", ("Bitfocus Companion", "Clear-Com", "Green-GO", "Riedel", "RTS")),
    ("Lighting", ("Art-Net", "sACN", "ChamSys MagicQ", "ETC Eos family", "grandMA3",
                  "High End Hog 4", "ZerOS")),
    ("Video", ("Blackmagic Videohub", "disguise", "NDI", "PJLink", "VISCA over IP")),
    ("Network", ("Management", "Internet / Uplink")),
)
# A VLAN's label or usage → its type (the first pattern that matches).
TYPE_WORDS = (
    (r"dante.*(sec|\bb\b|red)|secondary|\bsec\b", "Dante Secondary"),
    (r"dante|primary|\bpri\b|audio net", "Dante Primary"),
    (r"aes67", "AES67"), (r"milan|avb", "Milan / AVB"), (r"ravenna", "Ravenna"),
    (r"\bamp|amplifier|powersoft|lake|armonia|la ?network|r1\b", "Amplifier Control"),
    (r"wireless|\brf\b|\bwwb\b|shure|axient|ulx", "Shure Wireless"),
    (r"sennheiser|\bew\b", "Sennheiser Wireless"),
    (r"clear-?com|freespeak|helix|intercom|comms?\b|\bcom\b|partyline", "Clear-Com"),
    (r"riedel|artist|bolero", "Riedel"), (r"green-?go", "Green-GO"), (r"\brts\b|omneo", "RTS"),
    (r"companion|stream ?deck", "Bitfocus Companion"),
    (r"art-?net", "Art-Net"), (r"sacn|lighting|\blx\b|\blights?\b|dmx", "sACN"),
    (r"grandma|\bma3?\b", "grandMA3"), (r"\beos\b|\betc\b", "ETC Eos family"),
    (r"\bhog\b", "High End Hog 4"), (r"magicq|chamsys", "ChamSys MagicQ"),
    (r"\bndi\b", "NDI"), (r"disguise|\bd3\b", "disguise"), (r"videohub", "Blackmagic Videohub"),
    (r"projector|pjlink", "PJLink"), (r"visca|ptz|camera", "VISCA over IP"),
    (r"automation|spikemark|kinesys|zactrack|rigging", "Creative Conners Spikemark"),
    (r"digico", "DiGiCo"), (r"yamaha|rio\b|tio\b", "Yamaha"), (r"lawo", "Lawo"),
    (r"avid|venue|s6l", "Avid VENUE"), (r"allen|heath|dlive", "Allen & Heath"),
    (r"midas|behringer|wing", "Behringer / Midas"), (r"galaxy|meyer", "Meyer GALAXY"),
    (r"l-?isa", "L-Acoustics L-ISA"), (r"ds100|soundscape", "d&b DS100"),
    (r"internet|uplink|\bwan\b|guest", "Internet / Uplink"),
    (r"mgmt|management|manage|\bnet\b|network|switch|infra|\boob\b", "Management"),
)


def guess_type(*texts):
    """The Type a VLAN's label or usage names ("Dante Pri" → Dante Primary), or ""."""
    text = " ".join(t for t in texts if t).lower()
    for pattern, kind in TYPE_WORDS:
        if re.search(pattern, text):
            return kind
    return ""


NETWORKS = ("Primary", "Secondary", "Other")  # a physical interface's network (a label)

PREFIX = "NM-VLAN"  # Windows: the name of each VLAN card the app adds
WIN_SWITCH = "NM-Trunk"  # Windows: the Hyper-V switch the app adds (one per interface)
MTU_RANGE = (1280, 9000)


def new_address(**fields):
    """A row with every field present, then `fields`."""
    row = {"on": True, "vlan": 0, "name": "", "type": "", "interface": "",
           "configure": "dhcp", "ip": "", "mask": "255.255.255.0", "router": "", "dns": [],
           "search": [], "mtu": 0}
    row.update(fields)
    return row


def clean(rows):
    """The saved rows as rows (missing fields filled in; anything else dropped)."""
    out = []
    for r in rows or []:
        if isinstance(r, dict):
            row = new_address()
            row.update({k: r[k] for k in row if k in r})
            if row["configure"] not in CONFIGURE_TEXT:
                row["configure"] = "off"
            out.append(row)
    return out


# --- Addresses ---------------------------------------------------------------------------------

def split_slash(text, mask=""):
    """"192.0.2.250/24" → ("192.0.2.250", "255.255.255.0"); text without a slash keeps `mask`.
    Raises ValueError for a prefix that is not 0-32."""
    text = (text or "").strip()
    if "/" not in text:
        return text, mask
    ip, _, prefix = text.partition("/")
    return ip.strip(), mask_text(prefix)


def mask_text(text):
    """A subnet mask from "255.255.255.0", "/24" or "24". Raises ValueError."""
    text = (text or "").strip().lstrip("/")
    if text.isdigit():
        n = int(text)
        if not 0 <= n <= 32:
            raise ValueError("A prefix is 0 to 32")
        return str(ipaddress.IPv4Network("0.0.0.0/%d" % n).netmask)
    return str(ipaddress.IPv4Network("0.0.0.0/%s" % text).netmask)


def prefix_of(mask):
    """255.255.255.0 → 24. Raises ValueError for a mask that is not contiguous."""
    return ipaddress.IPv4Network("0.0.0.0/%s" % mask).prefixlen


def row_key(row):
    """What identifies a row between changes: its interface, VLAN, method and address."""
    return (row.get("interface"), str(row.get("vlan")), row.get("configure"), row.get("ip"))


def network_of(row):
    """The row's subnet (IPv4Network), or None when it has no valid address."""
    try:
        return ipaddress.IPv4Network("%s/%s" % (row["ip"], row["mask"]), strict=False)
    except (ValueError, KeyError, TypeError):
        return None


def _ip(text):
    try:
        return ipaddress.IPv4Address(str(text).strip())
    except ValueError:
        return None


def vlan_of(row):
    """The row's VLAN ID as an int, or None when it is not 1-4094."""
    try:
        v = int(str(row.get("vlan")).strip())
    except (TypeError, ValueError):
        return None
    return v if 1 <= v <= 4094 else None


def check(rows, interfaces, known=None, cards=None, platform=None, subnets=None):
    """Problems with the list before it is applied: [(severity, row index or None, text)].
    Errors ("error") stop Apply and OK; warnings ("warning") are confirmed first.

    interfaces: the physical interfaces in use ([{"name", "network"}]); known: {ip: (device
    name, MAC)} from the map; cards: this computer's other cards ([netif.Interface]);
    platform: sys.platform (for what each system can do)."""
    platform = platform or sys.platform
    known = known or {}
    out = []

    def add(severity, index, text):
        out.append((severity, index, text))
    names = [p.get("name") for p in interfaces or []]
    # (the list's own addresses, on this computer once applied, are not another card)
    own = {(r.get("ip") or "").split("/")[0].strip() for r in rows if r.get("ip")}
    for name in sorted({n for n in names if names.count(n) > 1}):
        add("error", None, "%s is in the interface list twice" % name)
    active = [(i, r) for i, r in enumerate(rows) if r.get("on") and r["configure"] != "off"]
    seen_ip, subnet_vlan, linklocal_vlans, dhcp_on = {}, {}, set(), {}
    for i, r in active:
        vlan = vlan_of(r)
        label = "VLAN %s" % (r.get("vlan") or "?")
        if vlan is None:
            add("error", i, "%s: a VLAN ID is 1 to 4094" % label)
        if not r.get("interface"):
            add("error", i, "%s: choose its physical interface" % label)
        elif r["interface"] not in names:
            add("error", i, "%s: %s is not in the interface list" % (label, r["interface"]))
        mtu = int(r.get("mtu") or 0)
        if mtu and not MTU_RANGE[0] <= mtu <= MTU_RANGE[1]:
            add("error", i, "%s: MTU is %d to %d" % ((label,) + MTU_RANGE))
        for server in r.get("dns") or []:
            if _ip(server) is None:
                add("error", i, "%s: DNS server %s is not an IPv4 address" % (label, server))
        if r["configure"] in DHCP_KINDS:
            key = (r.get("interface"), vlan)
            if key in dhcp_on:
                add("error", i, "%s: only one DHCP address per VLAN" % label)
            dhcp_on[key] = i
            if r["configure"] == "dhcp":
                linklocal_vlans.add(vlan)
        if r["configure"] == "dhcp_manual" and platform == "win32":
            add("warning", i, "%s: Windows has no DHCP with a manual address: it is added "
                              "Manually" % label)
        if r["configure"] not in MANUAL_KINDS or r["configure"] == "auto" and not r.get("ip"):
            continue
        ip, net = _ip(r.get("ip")), network_of(r)
        try:
            prefix_of(r.get("mask"))
        except ValueError:
            add("error", i, "%s: %s is not a subnet mask" % (label, r.get("mask")))
            continue
        if ip is None or net is None:
            add("error", i, "%s: %s is not an IPv4 address" % (label, r.get("ip") or "(empty)"))
            continue
        if net.prefixlen < 31 and ip in (net.network_address, net.broadcast_address):
            add("error", i, "%s: %s is the %s address of %s" % (
                label, ip, "network" if ip == net.network_address else "broadcast", net))
        if ip.is_loopback or ip.is_multicast or ip.is_unspecified:
            add("error", i, "%s: %s cannot be a computer's address" % (label, ip))
        sub = company_subnet(r, subnets)
        if sub is not None and ip not in sub["subnet"]:
            add("warning", i, "%s: %s is outside the company subnet %s (%s)" % (
                label, ip, sub["name"], sub["subnet"]))
        elif sub is not None and any(a <= ip <= b for a, b in sub["reserved"]):
            add("warning", i, "%s: %s is in a range the company profile reserves" % (
                label, ip))
        if str(ip) in seen_ip:
            add("error", i, "%s: %s is also on row %d" % (label, ip, seen_ip[str(ip)] + 1))
        seen_ip[str(ip)] = i
        if ip.is_link_local:
            linklocal_vlans.add(vlan)
        else:
            other = subnet_vlan.get(net)
            if other is not None and other != vlan:
                add("error", i, "%s: %s is also on VLAN %s. Each VLAN needs its own subnet"
                    % (label, net, other))
            subnet_vlan.setdefault(net, vlan)
        router = (r.get("router") or "").strip()
        if router:
            gw = _ip(router)
            if gw is None:
                add("error", i, "%s: router %s is not an IPv4 address" % (label, router))
            elif gw not in net:
                add("warning", i, "%s: router %s is outside %s" % (label, router, net))
        if str(ip) in known:
            name, mac = known[str(ip)]
            add("warning", i, "%s: %s is in use by %s%s" % (
                label, ip, name, " (%s)" % mac if mac else ""))
        for card in cards or []:
            try:
                theirs = card.network
            except ValueError:
                continue
            if card.name not in names and card.ip not in own and not ip.is_link_local and \
                    net.overlaps(theirs):
                add("warning", i, "%s: %s is also on %s (%s). Traffic can leave the wrong "
                                  "interface" % (label, net, card.name, theirs))
    linklocal_vlans.discard(None)
    if len(linklocal_vlans) > 1:
        vlans = ", ".join(str(v) for v in sorted(linklocal_vlans))
        add("warning", None, "Self-assigned (169.254) addresses can be on VLANs %s. A computer "
                             "reaches 169.254 devices on one interface only: give the others "
                             "a manual address" % vlans)
    return out


# --- Automatically from scan -----------------------------------------------------------------

def vlan_devices(model, vlan):
    """The devices the map places on a VLAN: [(name, ip, mac, subnet)] (subnet may be None)."""
    found = []
    for d in (model or {}).get("devices") or []:
        if d.get("kind") in ("self", "group", "network"):
            continue
        on = any(str(a.get("vlan") or a.get("learned_vlan")) == str(vlan)
                 for a in d.get("attachments") or [])
        if not on:
            continue
        macs = d.get("macs") or []
        for ip in d.get("ips") or []:
            found.append((d.get("name") or ip, ip, macs[0] if macs else None, d.get("subnet")))
    return found


def networks_seen(model, vlan):
    """The subnets seen on a VLAN, most devices first: [(IPv4Network, count)]. A device's own
    subnet where the map knows it, else its /24 (169.254 is /16)."""
    counts = {}
    for _name, ip, _mac, subnet in vlan_devices(model, vlan):
        addr = _ip(ip)
        if addr is None:
            continue
        try:
            net = ipaddress.IPv4Network(subnet, strict=False) if subnet else None
        except ValueError:
            net = None
        if net is None or addr not in net:
            net = ipaddress.IPv4Network("%s/%d" % (addr, 16 if addr.is_link_local else 24),
                                        strict=False)
        counts[net] = counts.get(net, 0) + 1
    return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))


def used_addresses(model):
    """{ip: (name, mac)} of every device on the map."""
    used = {}
    for d in (model or {}).get("devices") or []:
        if d.get("kind") in ("self", "group", "network"):
            continue
        macs = d.get("macs") or []
        for ip in d.get("ips") or []:
            used[ip] = (d.get("name") or ip, macs[0] if macs else None)
    return used


def free_addresses(network, used, count=None):
    """The free addresses of a subnet, highest first (the top of a range is where a computer
    is usually put, away from DHCP pools and devices)."""
    used = {str(u) for u in used}
    out = []
    if network.prefixlen >= 31 or network.is_link_local:
        return out
    top = int(network.broadcast_address) - 1
    bottom = max(int(network.network_address) + 1, top - 1022)
    for n in range(top, bottom - 1, -1):
        ip = str(ipaddress.IPv4Address(n))
        if ip not in used:
            out.append(ip)
            if count and len(out) >= count:
                break
    return out


def free_range(network, used):
    """The top free run as text: "192.0.2.240 – 192.0.2.254", or ""."""
    free = free_addresses(network, used, 64)
    if not free:
        return ""
    run = [free[0]]
    for ip in free[1:]:
        if int(ipaddress.IPv4Address(ip)) == int(ipaddress.IPv4Address(run[-1])) - 1:
            run.append(ip)
        else:
            break
    return run[0] if len(run) == 1 else "%s – %s" % (run[-1], run[0])


def company_subnet(row, subnets):
    """The company profile's subnet for a row (company.subnets entries), or None: one on the
    row's VLAN for its type first, then one on its VLAN for any type, then one for its type
    on any VLAN."""
    vid, kind = vlan_of(row), row.get("type") or ""
    ranked = []
    for n, e in enumerate(subnets or []):
        on_vlan, for_type = vid in e["vlans"], kind in e["types"]
        if on_vlan and for_type:
            rank = 0
        elif on_vlan and not e["types"]:
            rank = 1
        elif for_type and not e["vlans"]:
            rank = 2
        else:
            continue
        ranked.append((rank, n, e))
    return min(ranked, key=lambda x: x[:2])[2] if ranked else None


def _top_free(first, last, used, reserved=(), limit=65536):
    """The highest address from `last` down to `first` that is not used, not reserved, and
    not its subnet's network or broadcast address (checked by the caller): or None."""
    n, low = int(last), max(int(first), int(last) - limit)
    while n >= low:
        ip = ipaddress.IPv4Address(n)
        if str(ip) not in used and not any(a <= ip <= b for a, b in reserved):
            return ip
        n -= 1
    return None


def choose(row, model, taken=(), subnets=None):
    """Fill an "Automatically" row's address: from the company profile's range for this
    computer on the row's VLAN (the top free address, none reserved or seen on the map),
    else from the map: the top free address of the subnet with the most devices on its
    VLAN. Returns (row copy, None) or (row, reason)."""
    used = set(used_addresses(model)) | set(taken)
    sub = company_subnet(row, subnets)
    if sub is not None:
        net = sub["subnet"]
        if not sub["computer"]:
            return row, "The company profile gives this computer no range in %s (%s): set " \
                        "the address Manually" % (sub["name"], net)
        used |= {str(net.network_address), str(net.broadcast_address)}
        for first, last in sub["computer"]:
            ip = _top_free(first, last, used, sub["reserved"])
            if ip is not None:
                out = dict(row)
                out["ip"], out["mask"] = str(ip), str(net.netmask)
                return out, None
        return row, "No free address in %s's range for this computer" % sub["name"]
    seen = [net for net, _n in networks_seen(model, row.get("vlan"))
            if not net.is_link_local]
    if not seen:
        return row, "No devices seen on VLAN %s yet: scan first, or set the address " \
                    "Manually" % row.get("vlan")
    free = free_addresses(seen[0], used, 1)
    if not free:
        return row, "No free address on %s" % seen[0]
    out = dict(row)
    out["ip"], out["mask"] = free[0], str(seen[0].netmask)
    return out, None


def trunk_vlans(model):
    """The VLANs tagged on the switch port this computer is on: [(vlan, name)]."""
    found = {}
    by_id = {s.get("id"): s for s in (model or {}).get("switches") or []}
    for d in (model or {}).get("devices") or []:
        if d.get("kind") != "self":
            continue
        for a in d.get("attachments") or []:
            names = (by_id.get(a.get("switch")) or {}).get("vlans") or {}
            for v in a.get("tagged") or []:
                found[int(v)] = (names.get(str(v)) or {}).get("name") or ""
    return sorted(found.items())


# --- Physical interfaces ---------------------------------------------------------------------

def _run(cmd, timeout=10):
    from . import netif
    return netif.run_command(cmd, timeout)


def parse_mac_ifconfig(text):
    """{name: {"mac", "up", "vlan": (tag, parent) or None, "ips": [(ip, mask)], "mtu",
    "vlan_mtu" (it carries a full frame plus a VLAN tag)}} from macOS's `ifconfig -a`."""
    found, cur = {}, None
    for line in text.splitlines():
        m = re.match(r"^([A-Za-z0-9]+): flags=\S*(?:.*\bmtu (\d+))?", line)
        if m:
            cur = found.setdefault(m.group(1), {"mac": None, "up": False, "vlan": None,
                                                "ips": [], "vlan_mtu": False})
            cur["mtu"] = int(m.group(2)) if m.group(2) else None
            continue
        if cur is None:
            continue
        s = line.strip()
        if s.startswith("options="):
            cur["vlan_mtu"] = "VLAN_MTU" in s
        elif s.startswith("ether "):
            cur["mac"] = s.split()[1]
        elif s.startswith("status:"):
            cur["up"] = s.endswith("active")
        elif s.startswith("vlan:"):
            m = re.match(r"vlan:\s*(\d+)\s+parent interface:\s*(\S+)", s)
            if m:
                cur["vlan"] = (int(m.group(1)), m.group(2))
        elif s.startswith("inet "):
            parts = s.split()
            mask = parts[3] if len(parts) > 3 and parts[2] == "netmask" else ""
            if mask.startswith("0x"):
                mask = str(ipaddress.IPv4Address(int(mask, 16)))
            cur["ips"].append((parts[1], mask))
    return found


def parse_ip_addr(text):
    """{name: {"mac", "up", "vlan": (tag, parent) or None, "ips": [(ip, mask)]}} from Linux's
    `ip -d -o link` and `ip -o -4 addr` (both outputs, one after the other)."""
    found = {}
    for line in text.splitlines():
        m = re.match(r"^\d+:\s+([^:@\s]+)(?:@(\S+))?:\s+<([^>]*)>", line)
        if m:
            cur = found.setdefault(m.group(1), {"mac": None, "up": False, "vlan": None,
                                                "ips": []})
            cur["up"] = "LOWER_UP" in m.group(3).split(",")
            mac = re.search(r"link/ether\s+(\S+)", line)
            if mac:
                cur["mac"] = mac.group(1)
            tag = re.search(r"\bvlan protocol \S+ id (\d+)", line)
            if tag and m.group(2):
                cur["vlan"] = (int(tag.group(1)), m.group(2))
            continue
        m = re.match(r"^\d+:\s+(\S+)\s+inet\s+([\d.]+)/(\d+)", line)
        if m:
            cur = found.setdefault(m.group(1), {"mac": None, "up": False, "vlan": None,
                                                "ips": []})
            cur["ips"].append((m.group(2), str(ipaddress.IPv4Network(
                "0.0.0.0/%s" % m.group(3)).netmask)))
    return found


WIN_LIST = ("Get-NetAdapter | Select-Object Name, InterfaceDescription, Status, MacAddress, "
            "ifIndex, Virtual | ConvertTo-Json -Compress")
WIN_ADDRESSES = ("Get-NetIPAddress -AddressFamily IPv4 | Select-Object InterfaceAlias, "
                 "IPAddress, PrefixLength, AddressState | ConvertTo-Json -Compress")


def _json_list(text):
    try:
        data = json.loads(text or "null")
    except ValueError:
        return []
    return data if isinstance(data, list) else [data] if data else []


def parse_windows(adapters_json, addresses_json):
    """The same dict as parse_ip_addr from Windows's Get-NetAdapter and Get-NetIPAddress (as
    JSON). "duplicate" lists the addresses Windows found in use by another device."""
    found = {}
    for a in _json_list(adapters_json):
        name = a.get("Name")
        if name:
            found[name] = {"mac": (a.get("MacAddress") or "").replace("-", ":").lower() or None,
                           "up": a.get("Status") in ("Up", 2), "vlan": None, "ips": [],
                           "description": a.get("InterfaceDescription") or "",
                           "virtual": bool(a.get("Virtual")), "duplicate": []}
    for e in _json_list(addresses_json):
        cur = found.get(e.get("InterfaceAlias"))
        if cur is None or not e.get("IPAddress"):
            continue
        mask = str(ipaddress.IPv4Network("0.0.0.0/%d" % int(e.get("PrefixLength") or 24))
                   .netmask)
        if e.get("AddressState") in (2, "Duplicate"):
            cur["duplicate"].append(e["IPAddress"])
        else:
            cur["ips"].append((e["IPAddress"], mask))
    return found


def read_links(platform=None):
    """This computer's interfaces now, as parse_mac_ifconfig gives them (any system)."""
    platform = platform or sys.platform
    if platform == "darwin":
        return parse_mac_ifconfig(_run(["ifconfig", "-a"]))
    if platform.startswith("linux"):
        return parse_ip_addr(_run(["ip", "-d", "-o", "link"]) + "\n" +
                             _run(["ip", "-o", "-4", "addr"]))
    if platform == "win32":
        ps = ["powershell", "-NoProfile", "-NonInteractive", "-Command"]
        return parse_windows(_run(ps + [WIN_LIST], 20), _run(ps + [WIN_ADDRESSES], 20))
    return {}


_SKIP = re.compile(r"^(lo|bridge|utun|tun|tap|gif|stf|awdl|llw|anpi|ap\d|vmnet|vboxnet|veth|"
                   r"docker|br-|virbr|vlan|bond|team|wg|p2p)", re.I)


def physical_interfaces(platform=None, links=None):
    """The wired interfaces that can carry a trunk: [{"name", "label", "mac", "up"}]."""
    platform = platform or sys.platform
    links = read_links(platform) if links is None else links
    out = []
    if platform == "darwin":
        from . import netif
        text = _run(["networksetup", "-listallhardwareports"])
        ports = netif.port_names(text)
        wifi = netif.parse_hardware_ports(text)
        for name, info in sorted(links.items()):
            if name in wifi or _SKIP.match(name) or info.get("vlan") or not info.get("mac"):
                continue
            port = ports.get(name, "")
            if "Thunderbolt Bridge" in port or "Bluetooth" in port:
                continue
            out.append({"name": name, "label": "%s  %s" % (name, port) if port else name,
                        "mac": info.get("mac"), "up": info.get("up")})
    elif platform.startswith("linux"):
        for name, info in sorted(links.items()):
            wireless = os.path.exists("/sys/class/net/%s/wireless" % name)
            if _SKIP.match(name) or info.get("vlan") or wireless or "." in name or \
                    not info.get("mac"):
                continue
            out.append({"name": name, "label": name, "mac": info.get("mac"),
                        "up": info.get("up")})
    elif platform == "win32":
        for name, info in sorted(links.items()):
            desc = info.get("description") or ""
            if info.get("virtual") or name.startswith((PREFIX, "vEthernet")) or re.search(
                    r"wi-?fi|wireless|802\.11|bluetooth|loopback|vpn|hyper-v|wan miniport",
                    name + " " + desc, re.I):
                continue
            out.append({"name": name, "label": "%s  (%s)" % (name, desc) if desc else name,
                        "mac": info.get("mac"), "up": info.get("up")})
    return out


# --- The plan: interface names and the steps for each system ---------------------------------

def mac_vlan_mtu(link):
    """The MTU for a VLAN on a macOS card set to Automatically: 4 bytes under the card's
    when the card cannot carry a full frame plus the VLAN tag (no VLAN_MTU, as on many USB
    and Thunderbolt adapters), else None (macOS's own). At 1500 on such a card, large
    packets are lost: small ones (discovery, Dante control) still pass, but a TLS handshake
    (a Powersoft amp's API) times out."""
    if not link or link.get("vlan_mtu", True):
        return None
    return (link.get("mtu") or 1500) - 4


def vlan_interface(platform, parent, vlan, links=None):
    """(name, existing): the VLAN interface for this parent and tag. An interface already set
    up for it (in System Settings, by NetworkManager) is used and never removed."""
    for name, info in (links or {}).items():
        if info.get("vlan") == (vlan, parent):
            return name, True
    if platform == "darwin":
        return "vlan%d" % vlan, False
    if platform.startswith("linux"):
        tail = ".%d" % vlan
        return parent[:15 - len(tail)] + tail, False
    return "%s%d" % (PREFIX, vlan), False


class Step:
    """One command of a change: `text` for the log, `cmd` (a shell or PowerShell line),
    `stdin` (text for it), `optional` (a failure is a warning, not an error)."""

    def __init__(self, text, cmd, optional=False, stdin=None):
        self.text, self.cmd, self.optional, self.stdin = text, cmd, optional, stdin

    def __repr__(self):
        return "Step(%r, %r)" % (self.text, self.cmd)


def _q(text):
    return shlex.quote(str(text))


def _ps(text):
    """A PowerShell single-quoted string."""
    return "'" + str(text).replace("'", "''") + "'"


def linklocal_for(vlan, mac):
    """A self-assigned address for a VLAN (macOS and Linux, when DHCP does not answer): the
    same each time for this computer and VLAN, in 169.254.1.0 – 169.254.254.255."""
    seed = sum((i + 1) * int(b, 16) for i, b in enumerate((mac or "0").split(":"))) + vlan * 7
    return "169.254.%d.%d" % (1 + seed % 254, (seed // 254) % 256)


def plan(rows, interfaces, platform=None, links=None, state_dir=None):
    """The steps to add the list's addresses, and the steps to remove them again:
    (up [Step], down [Step], placed {row index: VLAN interface name}, notes [text]).
    Rows that are off, or have problems, are expected to be filtered first (check())."""
    platform = platform or sys.platform
    links = links or {}
    state_dir = state_dir or STATE_DIR.get(_family(platform), "")
    up, down, placed, notes = [], [], {}, []
    groups = {}  # (parent, vlan) -> [(index, row)]
    for i, r in enumerate(rows):
        if r.get("on") and r["configure"] != "off" and vlan_of(r):
            groups.setdefault((r["interface"], vlan_of(r)), []).append((i, r))
    if platform == "win32":
        return _plan_windows(groups, interfaces, links, state_dir)
    linux = platform.startswith("linux")
    for (parent, vlan), members in sorted(groups.items()):
        iface, existing = vlan_interface(platform, parent, vlan, links)
        for i, _r in members:
            placed[i] = iface
        mtu = max(int(r.get("mtu") or 0) for _i, r in members)
        if existing:
            notes.append("VLAN %d on %s: %s is set up already, so its own setting is kept and "
                         "only manual addresses are added" % (vlan, parent, iface))
            want = mac_vlan_mtu((links or {}).get(parent)) if platform == "darwin" else None
            have = ((links or {}).get(iface) or {}).get("mtu")
            if want and have and have > want:
                notes.append("%s: MTU %d, but %s needs %d for a VLAN: set it in System "
                             "Settings → Network → %s → Details → Hardware (large packets are "
                             "lost, and Powersoft amps are not read)" % (
                                 iface, have, parent, want, iface))
        elif linux:
            up.append(Step("Add VLAN %d on %s (%s)" % (vlan, parent, iface),
                           "ip link add link %s name %s type vlan id %d" % (
                               _q(parent), _q(iface), vlan)))
            up.append(Step("Keep NetworkManager off %s" % iface,
                           "command -v nmcli >/dev/null 2>&1 && nmcli device set %s managed no"
                           " || true" % _q(iface), optional=True))
            if mtu:
                up.append(Step("MTU %d on %s" % (mtu, iface),
                               "ip link set %s mtu %d" % (_q(iface), mtu)))
            up.append(Step("Turn on %s" % iface, "ip link set %s up" % _q(iface)))
            down.append(Step("Remove %s" % iface, "ip link del %s" % _q(iface), optional=True))
        else:
            up.append(Step("Add VLAN %d on %s (%s)" % (vlan, parent, iface),
                           "ifconfig %s create && ifconfig %s vlan %d vlandev %s" % (
                               _q(iface), _q(iface), vlan, _q(parent))))
            mtu = mtu or mac_vlan_mtu((links or {}).get(parent))
            if mtu:
                up.append(Step("MTU %d on %s" % (mtu, iface),
                               "ifconfig %s mtu %d" % (_q(iface), mtu)))
            up.append(Step("Turn on %s" % iface, "ifconfig %s up" % _q(iface)))
            down.append(Step("Remove %s" % iface, "ipconfig set %s NONE 2>/dev/null; "
                                                  "ifconfig %s destroy" % (_q(iface), _q(iface)),
                             optional=True))
        first = not existing
        mac = (links.get(parent) or {}).get("mac")
        for i, r in members:
            kind = r["configure"]
            label = "VLAN %d" % vlan
            if kind in DHCP_KINDS and existing:
                notes.append("%s: DHCP is left to %s's own setting" % (label, iface))
                if kind == "dhcp":
                    # No address from its own setting in 15 s: a self-assigned one, removed
                    # again at the end.
                    ll = linklocal_for(vlan, mac)
                    up.append(Step("Self-assigned address on %s if DHCP does not answer" % iface,
                                   _FALLBACK % {"if": _q(iface), "ll": ll, "check": (
                                       _LINUX_HAS % _q(iface) if linux else
                                       "ipconfig getifaddr %s 2>/dev/null" % _q(iface)),
                                       "add": ("ip addr add %s/16 dev %s" % (ll, _q(iface))
                                               if linux else "ifconfig %s inet %s netmask "
                                               "255.255.0.0 alias" % (_q(iface), ll))},
                                   optional=True))
                    down.append(Step("Remove %s from %s" % (ll, iface), (
                        "ip addr del %s/16 dev %s" % (ll, _q(iface)) if linux else
                        "ifconfig %s -alias %s" % (_q(iface), ll)) + " 2>/dev/null; true",
                        optional=True))
                    continue
                kind = "manual"
            prefix = prefix_of(r["mask"]) if kind in MANUAL_KINDS else 0
            if linux:
                if kind in MANUAL_KINDS:
                    if kind == "dhcp_manual":
                        notes.append("%s: Linux has no DHCP with a manual address: %s is "
                                     "added Manually" % (label, r["ip"]))
                    up.append(Step("Check %s is free on %s" % (r["ip"], iface),
                                   "if command -v arping >/dev/null 2>&1; then arping -D -q -c 2"
                                   " -I %s %s || { echo 'Address in use: %s'; exit 3; }; "
                                   "else echo 'arping not installed: not checked'; fi" % (
                                       _q(iface), _q(r["ip"]), r["ip"])))
                    up.append(Step("Add %s/%d on %s" % (r["ip"], prefix, iface),
                                   "ip addr add %s/%d dev %s" % (r["ip"], prefix, _q(iface))))
                    if existing:
                        down.append(Step("Remove %s from %s" % (r["ip"], iface),
                                         "ip addr del %s/%d dev %s" % (r["ip"], prefix,
                                                                       _q(iface)),
                                         optional=True))
                else:
                    ll = linklocal_for(vlan, mac)
                    pid = "%s/%s.dhcp.pid" % (state_dir, iface)
                    up.append(Step("DHCP on %s" % iface, _LINUX_DHCP % {
                        "if": _q(iface), "pid": _q(pid), "ll": ll}))
                    down.append(Step("Stop DHCP on %s" % iface, _LINUX_DHCP_STOP % {
                        "if": _q(iface), "pid": _q(pid)}, optional=True))
            else:
                if kind == "dhcp" and first:
                    # A VLAN card made with ifconfig is not a service in Network Settings:
                    # macOS gives it no self-assigned address when DHCP does not answer.
                    up.append(Step("DHCP on %s" % iface, _MAC_DHCP % {
                        "if": _q(iface), "ll": linklocal_for(vlan, mac)}))
                elif kind == "dhcp_manual" and first:
                    up.append(Step("DHCP with manual address %s on %s" % (r["ip"], iface),
                                   "ipconfig set %s INFORM %s" % (_q(iface), _q(r["ip"]))))
                elif kind in MANUAL_KINDS and first:
                    up.append(Step("Add %s/%d on %s" % (r["ip"], prefix, iface),
                                   "ipconfig set %s MANUAL %s %s" % (_q(iface), _q(r["ip"]),
                                                                     _q(r["mask"]))))
                elif kind in MANUAL_KINDS:
                    up.append(Step("Add %s/%d on %s (second address)" % (r["ip"], prefix, iface),
                                   "ifconfig %s inet %s netmask %s alias" % (
                                       _q(iface), _q(r["ip"]), _q(r["mask"]))))
                    if existing:
                        down.append(Step("Remove %s from %s" % (r["ip"], iface),
                                         "ifconfig %s -alias %s" % (_q(iface), _q(r["ip"])),
                                         optional=True))
                else:
                    notes.append("%s: one DHCP address per VLAN" % label)
                    continue
                first = False
            if r.get("dns") or r.get("search"):
                up.append(_dns_step(platform, iface, r))
                down.append(_dns_remove(platform, iface))
    route = linklocal_route_steps(rows, placed, platform, state_dir)
    if route:
        up.append(route[0])
        down.append(route[1])  # (runs first: down is reversed)
    down.reverse()
    return up, down, placed, notes


def dante_linklocal_row(rows):
    """The index of the row whose VLAN interface should carry 169.254 traffic: the first row
    that is on, of type Dante Primary, with a self-assigned address (DHCP, or a manual
    169.254 address). None when there is none."""
    for i, r in enumerate(rows):
        if not r.get("on") or r.get("type") != "Dante Primary":
            continue
        ip = _ip((r.get("ip") or "").split("/")[0])
        if r["configure"] == "dhcp" or ip is not None and ip.is_link_local:
            return i
    return None


def linklocal_route_steps(rows, placed, platform, state_dir):
    """(up Step, down Step) that send 169.254 traffic out the Dante Primary row's VLAN
    interface, and put the route back where it was afterward. A computer reaches 169.254
    devices on one interface only, and macOS puts that route on its first network service
    (often Wi-Fi). None when no row needs it."""
    i = dante_linklocal_row(rows)
    iface = placed.get(i) if i is not None else None
    if not iface:
        return None
    if platform.startswith("linux"):
        return (Step("169.254 traffic out %s" % iface,
                     "if ip -4 -o addr show dev %(if)s | grep -q ' 169\\.254\\.'; then "
                     "ip route replace 169.254.0.0/16 dev %(if)s metric 0; else echo '%(if)s "
                     "has a DHCP address: 169.254 route left as it is'; fi" % {"if": _q(iface)},
                     optional=True),
                Step("169.254 route back", "ip route del 169.254.0.0/16 dev %s metric 0 "
                     "2>/dev/null; true" % _q(iface), optional=True))
    saved = _q(os.path.join(state_dir, "ll_route"))
    return (Step("169.254 traffic out %s" % iface, (
        "if ! ifconfig %(if)s | grep -q 'inet 169\\.254\\.'; then echo '%(if)s has a DHCP "
        "address: 169.254 route left as it is'; else "
        "o=$(route -n get 169.254.1.1 2>/dev/null | awk '/interface:/{print $2}'); "
        "if [ \"$o\" = %(if)s ]; then echo \"169.254 already on $o\"; else "
        "echo \"$o\" > %(saved)s; route -n delete -net 169.254.0.0/16 >/dev/null 2>&1; "
        "route -n add -net 169.254.0.0/16 -interface %(if)s; fi; fi") % {
            "if": _q(iface), "saved": saved},
        optional=True),
        Step("169.254 route back", (
            "if [ -f %(saved)s ]; then o=$(cat %(saved)s); rm -f %(saved)s; "
            "route -n delete -net 169.254.0.0/16 >/dev/null 2>&1; "
            "[ -n \"$o\" ] && route -n add -net 169.254.0.0/16 -interface \"$o\" "
            ">/dev/null 2>&1; "
            "fi; true") % {"saved": saved}, optional=True))


_LINUX_DHCP = (
    "if command -v dhclient >/dev/null 2>&1; then dhclient -1 -4 -pf %(pid)s %(if)s; "
    "elif command -v dhcpcd >/dev/null 2>&1; then dhcpcd -1 -4 -t 10 %(if)s; "
    "elif command -v udhcpc >/dev/null 2>&1; then udhcpc -i %(if)s -n -q -t 4 -p %(pid)s; "
    "else echo 'No DHCP client installed (dhclient, dhcpcd or udhcpc)'; false; fi "
    "|| { echo 'No DHCP answer: self-assigned %(ll)s'; ip addr add %(ll)s/16 dev %(if)s; }")
_MAC_DHCP = (  # DHCP, then up to 15 s for an answer, else a self-assigned address
    "ipconfig set %(if)s DHCP; n=0; while [ $n -lt 15 ]; do "
    "a=$(ipconfig getifaddr %(if)s 2>/dev/null); [ -n \"$a\" ] && break; "
    "sleep 1; n=$((n+1)); done; "
    "if [ -n \"$a\" ]; then echo \"DHCP address $a\"; else "
    "echo 'No DHCP answer: self-assigned %(ll)s'; "
    "ifconfig %(if)s inet %(ll)s netmask 255.255.0.0 alias; fi")
_FALLBACK = (  # an interface set up already, on DHCP: its address, else a self-assigned one
    "n=0; while [ $n -lt 15 ]; do a=$(%(check)s); [ -n \"$a\" ] && break; "
    "sleep 1; n=$((n+1)); done; "
    "if [ -n \"$a\" ]; then echo \"Address $a\"; else "
    "echo 'No DHCP answer: self-assigned %(ll)s'; %(add)s; fi")
_LINUX_HAS = "ip -4 -o addr show dev %s 2>/dev/null | awk '{print $4}' | head -n 1"
_LINUX_DHCP_STOP = (
    "if [ -f %(pid)s ]; then kill $(cat %(pid)s) 2>/dev/null; rm -f %(pid)s; fi; "
    "command -v dhcpcd >/dev/null 2>&1 && dhcpcd -k %(if)s >/dev/null 2>&1; true")


def _dns_step(platform, iface, row):
    servers, domains = list(row.get("dns") or []), list(row.get("search") or [])
    if platform.startswith("linux"):
        cmd = "command -v resolvectl >/dev/null 2>&1 || { echo 'resolvectl not installed: " \
              "DNS not set'; exit 5; }"
        if servers:
            cmd += "; resolvectl dns %s %s" % (_q(iface), " ".join(_q(s) for s in servers))
        if domains:
            cmd += "; resolvectl domain %s %s" % (_q(iface), " ".join(_q(d) for d in domains))
        return Step("DNS on %s" % iface, cmd, optional=True)
    lines = ["d.init"]
    if servers:
        lines.append("d.add ServerAddresses * %s" % " ".join(servers))
    if domains:
        lines.append("d.add SearchDomains * %s" % " ".join(domains))
        lines.append("d.add SupplementalMatchDomains * %s" % " ".join(domains))
    lines.append("d.add InterfaceName %s" % iface)
    lines.append("set State:/Network/Service/nm-trunk-%s/DNS" % iface)
    return Step("DNS on %s" % iface, "scutil", optional=True, stdin="\n".join(lines) + "\n")


def _dns_remove(platform, iface):
    if platform.startswith("linux"):
        return Step("DNS off %s" % iface, "command -v resolvectl >/dev/null 2>&1 && "
                                          "resolvectl revert %s; true" % _q(iface), optional=True)
    return Step("DNS off %s" % iface, "scutil", optional=True,
                stdin="remove State:/Network/Service/nm-trunk-%s/DNS\n" % iface)


def _plan_windows(groups, interfaces, links, state_dir):
    """Windows: Intel PROSet where the card has it, else Hyper-V. The choice is made in the
    elevated script (it needs administrator rights to look), per physical interface."""
    up, down, placed, notes = [], [], {}, []
    by_parent = {}
    for (parent, vlan), members in sorted(groups.items()):
        by_parent.setdefault(parent, []).append((vlan, members))
    for n, (parent, vlans) in enumerate(sorted(by_parent.items())):
        switch = "%s-%d" % (WIN_SWITCH, n + 1)
        up.append(Step("Choose Intel PROSet or Hyper-V for %s" % parent, _WIN_METHOD % {
            "parent": _ps(parent), "switch": _ps(switch)}))
        for vlan, members in vlans:
            name = "%s%d" % (PREFIX, vlan)
            for i, _r in members:
                placed[i] = name
            mtu = max(int(r.get("mtu") or 0) for _i, r in members)
            up.append(Step("Add VLAN %d on %s (%s)" % (vlan, parent, name), _WIN_ADD % {
                "parent": _ps(parent), "switch": _ps(switch), "vlan": vlan, "name": _ps(name)}))
            alias = "$global:nmAlias[%s]" % _ps(name)
            if mtu:
                up.append(Step("MTU %d on %s" % (mtu, name),
                               "Set-NetIPInterface -InterfaceAlias %s -AddressFamily IPv4 "
                               "-NlMtuBytes %d" % (alias, mtu)))
            dhcp = [r for _i, r in members if r["configure"] == "dhcp"]
            manual = [r for _i, r in members if r["configure"] in MANUAL_KINDS]
            if dhcp and manual:
                notes.append("VLAN %d: Windows cannot have DHCP and a manual address on one "
                             "card: the manual address is used" % vlan)
            if manual:
                up.append(Step("DHCP off on %s" % name,
                               "Set-NetIPInterface -InterfaceAlias %s -AddressFamily IPv4 "
                               "-Dhcp Disabled" % alias))
                for r in manual:
                    up.append(Step("Add %s/%d on %s" % (r["ip"], prefix_of(r["mask"]), name),
                                   _WIN_IP % {"alias": alias, "ip": _ps(r["ip"]),
                                              "prefix": prefix_of(r["mask"])}))
            elif dhcp:
                up.append(Step("DHCP on %s" % name,
                               "Set-NetIPInterface -InterfaceAlias %s -AddressFamily IPv4 "
                               "-Dhcp Enabled" % alias))
            row = (manual or dhcp)[0]
            if row.get("dns"):
                up.append(Step("DNS on %s" % name,
                               "Set-DnsClientServerAddress -InterfaceAlias %s -ServerAddresses "
                               "@(%s)" % (alias, ",".join(_ps(s) for s in row["dns"])),
                               optional=True))
            if row.get("search"):
                up.append(Step("Search domain on %s" % name,
                               "Set-DnsClient -InterfaceAlias %s -ConnectionSpecificSuffix %s"
                               % (alias, _ps(row["search"][0])), optional=True))
            down.append(Step("Remove %s" % name, _WIN_REMOVE % {
                "parent": _ps(parent), "vlan": vlan, "name": _ps(name)}, optional=True))
        down.append(Step("Remove the Hyper-V switch on %s" % parent, _WIN_REMOVE_SWITCH % {
            "switch": _ps(switch)}, optional=True))
    return up, down, placed, notes


_WIN_METHOD = r"""
if (-not $global:nmMethod) { $global:nmMethod = @{}; $global:nmAlias = @{} }
$a = Get-NetAdapter -Name %(parent)s -ErrorAction Stop
$intel = (Get-Command Add-IntelNetVLAN -ErrorAction SilentlyContinue) -and
  ($a.InterfaceDescription -match 'Intel')
if ($intel) {
  $global:nmMethod[%(parent)s] = 'intel'
  Write-Output ('Intel PROSet on ' + $a.InterfaceDescription)
} elseif (Get-Command New-VMSwitch -ErrorAction SilentlyContinue) {
  $global:nmMethod[%(parent)s] = 'hyperv'
  $s = Get-VMSwitch -SwitchType External -ErrorAction SilentlyContinue |
    Where-Object { $_.NetAdapterInterfaceDescription -eq $a.InterfaceDescription } |
    Select-Object -First 1
  if ($s) {
    $global:nmSwitch = $s.Name
    Write-Output ('Hyper-V: using the switch ' + $s.Name + ' (kept at quit)')
  } else {
    Write-Output 'Hyper-V: adding a switch on the interface (its link drops for a few seconds)'
    New-VMSwitch -Name %(switch)s -NetAdapterName %(parent)s -AllowManagementOS $true `
      -ErrorAction Stop | Out-Null
    $global:nmSwitch = %(switch)s
    New-Item -ItemType File -Force -Path (Join-Path $nmState (%(switch)s + '.ours')) |
      Out-Null
  }
} else {
  throw ('This computer cannot add VLANs: it needs Hyper-V (Windows Pro, Enterprise or ' +
    'Education: Turn Windows features on or off, Hyper-V) or an Intel network card with ' +
    'Intel PROSet')
}
"""
_WIN_ADD = r"""
if ($global:nmMethod[%(parent)s] -eq 'intel') {
  $a = Get-NetAdapter -Name %(parent)s
  Add-IntelNetVLAN -ParentName $a.InterfaceDescription -VLANID %(vlan)d -ErrorAction Stop |
    Out-Null
  Start-Sleep -Seconds 3
  $v = Get-NetAdapter |
    Where-Object { $_.InterfaceDescription -match 'VLAN.*\b%(vlan)d\b' } |
    Where-Object { $_.Name -notlike 'vEthernet*' } | Select-Object -First 1
  if (-not $v) { throw 'Intel PROSet added VLAN %(vlan)d, but its card was not found' }
  Rename-NetAdapter -Name $v.Name -NewName %(name)s -ErrorAction SilentlyContinue
  $global:nmAlias[%(name)s] = %(name)s
} else {
  Add-VMNetworkAdapter -ManagementOS -SwitchName $global:nmSwitch -Name %(name)s `
    -ErrorAction Stop
  Set-VMNetworkAdapterVlan -ManagementOS -VMNetworkAdapterName %(name)s -Access `
    -VlanId %(vlan)d -ErrorAction Stop
  $global:nmAlias[%(name)s] = 'vEthernet (' + %(name)s + ')'
}
"""
_WIN_IP = r"""
New-NetIPAddress -InterfaceAlias %(alias)s -IPAddress %(ip)s -PrefixLength %(prefix)d `
  -ErrorAction Stop | Out-Null
Start-Sleep -Seconds 2
$st = (Get-NetIPAddress -InterfaceAlias %(alias)s -IPAddress %(ip)s `
  -ErrorAction SilentlyContinue).AddressState
if ("$st" -eq 'Duplicate' -or "$st" -eq '2') { throw ('Address in use: ' + %(ip)s) }
"""
_WIN_REMOVE = r"""
if (Get-Command Get-IntelNetVLAN -ErrorAction SilentlyContinue) {
  $a = Get-NetAdapter -Name %(parent)s -ErrorAction SilentlyContinue
  if ($a) {
    Remove-IntelNetVLAN -ParentName $a.InterfaceDescription -VLANID %(vlan)d `
      -ErrorAction SilentlyContinue
  }
}
if (Get-Command Remove-VMNetworkAdapter -ErrorAction SilentlyContinue) {
  Remove-VMNetworkAdapter -ManagementOS -Name %(name)s -ErrorAction SilentlyContinue
}
"""
_WIN_REMOVE_SWITCH = r"""
$mark = Join-Path $nmState (%(switch)s + '.ours')
if ((Test-Path $mark) -and (Get-Command Remove-VMSwitch -ErrorAction SilentlyContinue)) {
  Remove-VMSwitch -Name %(switch)s -Force -ErrorAction SilentlyContinue; Remove-Item $mark -Force
}
"""


# --- Running a change with administrator rights ----------------------------------------------

def _family(platform):
    return "linux" if platform.startswith("linux") else platform


STATE_DIR = {"darwin": "/var/run/network-mapper-trunk", "linux": "/run/network-mapper-trunk",
             "win32": os.path.join(os.environ.get("ProgramData", r"C:\ProgramData"),
                                   "Network Mapper", "Trunk")}
MARK = "@@NM"  # the start of each result line in a script's output


WATCH_LABEL = "network-mapper.trunk-cleanup"
# The cleanup task: wait while the app runs (the same process while its start time is the
# same: a new process given the same number later does not keep the addresses), then remove
# them. A launchd job is started again when it ends, so it removes itself.
_WATCH = ("#!/bin/sh\n# Network Mapper Trunk Mode: remove the VLAN addresses when the app "
          "ends.\n"
          "while [ -n \"$1\" ] && [ \"$(LC_ALL=C ps -o lstart= -p %(pid)d 2>/dev/null)\" = "
          "\"$1\" ]; do "
          "sleep 2; done\n"
          "[ -f %(d)s/down.sh ] && sh %(d)s/down.sh >/dev/null 2>&1\n"
          "rm -f %(d)s/watch.pid\n"
          "command -v launchctl >/dev/null 2>&1 && launchctl remove %(label)s 2>/dev/null\n"
          "exit 0\n")
_STOP_WATCH = ("if [ -f %(d)s/watch.pid ]; then w=$(cat %(d)s/watch.pid); "
               "if [ \"$w\" = launchd ]; then launchctl remove " + WATCH_LABEL +
               " 2>/dev/null; else kill \"$w\" 2>/dev/null; fi; fi")


def shell_script(up, down, state_dir, app_pid):
    """The elevated sh script for macOS and Linux: remove what an earlier change added, write
    the new cleanup script, run each step (stopping at the first failed one and removing what
    was added), then start the cleanup task that waits for the app to end."""
    def body(steps, stop):
        out = []
        for n, s in enumerate(steps):
            run = "( %s ) 2>&1" % s.cmd
            if s.stdin is not None:
                run = "%s <<'NM_EOF'\n%sNM_EOF" % (run, s.stdin)
            out.append("echo '%s step %d'\n%s\nrc=$?\necho \"%s rc %d $rc\"" % (
                MARK, n, run, MARK, n))
            if stop and not s.optional:
                out.append("if [ $rc -ne 0 ]; then sh %s/down.sh >/dev/null 2>&1; "
                           "echo '%s failed'; exit 1; fi" % (_q(state_dir), MARK))
        return "\n".join(out)
    down_text = "#!/bin/sh\n# Network Mapper Trunk Mode: remove the VLAN addresses.\n" + \
        "\n".join("( %s ) >/dev/null 2>&1%s" % (
            s.cmd, " <<'NM_EOF'\n%sNM_EOF" % s.stdin if s.stdin is not None else "")
            for s in down) + "\nrm -f %s/down.sh %s/watch.pid\n" % (
            _q(state_dir), _q(state_dir))
    return "\n".join((
        # (readable, so the app sees what an earlier session left; only root can change it)
        "umask 022",
        "mkdir -p %s && chmod 755 %s" % (_q(state_dir), _q(state_dir)),
        # (an earlier change: stop its cleanup task and remove what it added)
        _STOP_WATCH % {"d": _q(state_dir)},
        "if [ -f %s/down.sh ]; then sh %s/down.sh >/dev/null 2>&1; echo '%s cleared'; fi" % (
            _q(state_dir), _q(state_dir), MARK),
        "cat > %s/down.sh <<'NM_DOWN'\n%sNM_DOWN" % (_q(state_dir), down_text),
        body(up, True),
        # (in one language: the cleanup task compares it with what ps says there)
        "nm_start=$(LC_ALL=C ps -o lstart= -p %d 2>/dev/null)" % app_pid,
        "cat > %s/watch.sh <<'NM_WATCH'\n%sNM_WATCH" % (_q(state_dir), _WATCH % {
            "pid": app_pid, "d": _q(state_dir), "label": WATCH_LABEL}),
        # macOS: a launchd job, so that it outlives however the app and this script end
        # (a background process of the administrator prompt's script can be stopped with
        # it); elsewhere, and if launchd refuses: a background process.
        "if command -v launchctl >/dev/null 2>&1 && launchctl submit -l %s -- /bin/sh "
        "%s/watch.sh \"$nm_start\" 2>/dev/null; then echo launchd > %s/watch.pid; else "
        "nohup sh %s/watch.sh \"$nm_start\" >/dev/null 2>&1 </dev/null & echo $! > "
        "%s/watch.pid; fi" % (WATCH_LABEL, _q(state_dir), _q(state_dir), _q(state_dir),
                              _q(state_dir)),
        "echo '%s done'" % MARK,
    )) + "\n"


def clear_script(state_dir):
    """The elevated sh script that removes everything now (Trunk Mode turned off)."""
    return (_STOP_WATCH % {"d": _q(state_dir)} + "\n"
            "if [ -f %(d)s/down.sh ]; then sh %(d)s/down.sh >/dev/null 2>&1; fi\n"
            "echo '%(m)s done'\n" % {"d": _q(state_dir), "m": MARK})


def powershell_script(up, down, state_dir, app_pid, result):
    """The elevated PowerShell script for Windows (as shell_script); results go to the file
    `result`, which the app reads, because an elevated window's output cannot be read."""
    def block(steps, stop):
        out = []
        for n, s in enumerate(steps):
            out.append("Log '%s step %d'\ntry {\n%s\n  Log '%s rc %d 0'\n} catch {\n"
                       "  Log ($_.Exception.Message)\n  Log '%s rc %d 1'\n%s}" % (
                           MARK, n, s.cmd.strip(), MARK, n, MARK, n,
                           "  & $nmDown; Log '%s failed'; exit 1\n" % MARK
                           if stop and not s.optional else ""))
        return "\n".join(out)
    down_body = "\n".join("try {\n%s\n} catch { }" % s.cmd.strip() for s in down)
    down_file = ("param([int]$WaitPid = 0)\n$nmState = %s\n"
                 "if ($WaitPid) { Wait-Process -Id $WaitPid -ErrorAction SilentlyContinue }\n"
                 "%s\nRemove-Item (Join-Path $nmState 'down.ps1') -Force "
                 "-ErrorAction SilentlyContinue\n" % (_ps(state_dir), down_body))
    return "\n".join((
        "$ErrorActionPreference = 'Stop'",
        "$nmState = %s" % _ps(state_dir),
        "function Log($t) { Add-Content -LiteralPath %s -Value $t }" % _ps(result),
        "New-Item -ItemType Directory -Force -Path $nmState | Out-Null",
        "icacls $nmState /inheritance:r /grant:r 'Administrators:(OI)(CI)F' "
        "'SYSTEM:(OI)(CI)F' 'Users:(OI)(CI)RX' | Out-Null",
        "Get-CimInstance Win32_Process -Filter \"Name='powershell.exe'\" | Where-Object "
        "{ $_.CommandLine -like '*down.ps1*-WaitPid*' } | ForEach-Object "
        "{ Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }",
        "$old = Join-Path $nmState 'down.ps1'",
        "if (Test-Path $old) { & powershell -NoProfile -ExecutionPolicy Bypass -File $old; "
        "Log '%s cleared' }" % MARK,
        "Set-Content -LiteralPath $old -Value %s" % _ps(down_file),
        "$nmDown = { & powershell -NoProfile -ExecutionPolicy Bypass -File $old }",
        block(up, True),
        "Start-Process powershell -WindowStyle Hidden -ArgumentList @('-NoProfile', "
        "'-ExecutionPolicy', 'Bypass', '-File', $old, '-WaitPid', '%d')" % app_pid,
        "Log '%s done'" % MARK,
    )) + "\n"


def parse_results(text, steps):
    """[(step, ok, output)] and the overall result ("done", "failed", "canceled" or "") from a
    script's output."""
    out, current, lines, overall = [], None, [], ""
    for line in (text or "").splitlines():
        m = re.match(r"^%s (step|rc) (\d+)(?: (\d+))?" % MARK, line)
        if m and m.group(1) == "step":
            current, lines = int(m.group(2)), []
        elif m and current is not None and int(m.group(2)) == current:
            if current < len(steps):
                out.append((steps[current], m.group(3) == "0", "\n".join(lines).strip()))
            current = None
        elif line.startswith(MARK + " "):
            word = line.split()[1]
            if word in ("done", "failed"):
                overall = word
        elif current is not None:
            lines.append(line)
    return out, overall


class ElevationError(Exception):
    """The change could not start: the prompt was canceled, or no way to get rights."""


def run_elevated(script, platform=None, prompt="", timeout=300):
    """Run an sh script (macOS, Linux) or PowerShell script (Windows) with administrator
    rights. Returns its output (for Windows, the caller reads the result file). Raises
    ElevationError when it cannot start."""
    platform = platform or sys.platform
    from . import netif
    if platform == "win32":
        folder = tempfile.mkdtemp(prefix="nm-trunk-")
        path = os.path.join(folder, "change.ps1")
        with open(path, "w", encoding="utf-8-sig") as f:
            f.write(script)
        launch = ("$p = Start-Process powershell -Verb RunAs -Wait -PassThru -WindowStyle Hidden "
                  "-ArgumentList @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', %s); "
                  "exit $p.ExitCode" % _ps(path))
        try:
            done = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                                   launch], capture_output=True, text=True, timeout=timeout,
                                  **netif.hidden())
        except (OSError, subprocess.SubprocessError) as err:
            raise ElevationError("PowerShell did not start: %s" % err) from None
        finally:
            try:
                os.remove(path)
                os.rmdir(folder)
            except OSError:
                pass
        if "canceled by the user" in (done.stderr or "") or "cancelled" in (done.stderr or ""):
            raise ElevationError("The administrator prompt was canceled")
        return done.stdout
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        cmd = ["/bin/sh", "-c", script]
    elif platform == "darwin":
        from .engine import applescript_string
        cmd = ["/usr/bin/osascript", "-e", "do shell script %s with prompt %s with "
               "administrator privileges" % (applescript_string(script),
                                             applescript_string(prompt))]
    else:
        import shutil
        if not shutil.which("pkexec"):
            raise ElevationError("Trunk Mode needs administrator rights: install pkexec "
                                 "(polkit), or start the app as root")
        cmd = ["pkexec", "/bin/sh", "-c", script]
    try:
        from . import netif
        done = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                              **netif.hidden())
    except (OSError, subprocess.SubprocessError) as err:
        raise ElevationError("The change did not start: %s" % err) from None
    if platform == "darwin" and done.returncode != 0 and "-128" in (done.stderr or ""):
        raise ElevationError("The administrator password dialog was canceled")
    if platform.startswith("linux") and done.returncode in (126, 127) and \
            MARK not in done.stdout:
        raise ElevationError("The administrator prompt was canceled")
    if MARK not in done.stdout and done.returncode != 0:
        raise ElevationError((done.stderr or "").strip() or "The change did not run (exit %d)"
                             % done.returncode)
    return done.stdout


def absent_cards(rows, links, platform=None):
    """The cards of the rows that are on but not on this computer now (a USB adapter
    unplugged): macOS and Linux fail the whole change on them. None known: none left out."""
    if (platform or sys.platform) == "win32" or not links:
        return []
    return sorted({r["interface"] for r in rows if r.get("on") and r.get("interface") and
                   r["interface"] not in links})


def apply(rows, interfaces, platform=None, links=None, app_pid=None, log=None, run=None):
    """Add the list's addresses (removing what an earlier change added first).
    Returns (ok, placed {row index: interface}, [(severity, text)] for the log).

    log(severity, text) is called for each line as it is known; run(script) replaces
    run_elevated (for the tests)."""
    platform = platform or sys.platform
    log = log or (lambda severity, text: None)
    links = read_links(platform) if links is None else links
    state_dir = STATE_DIR[_family(platform)]
    entries = []

    def say(severity, text):
        entries.append((severity, text))
        log(severity, text)
        write_log("%s: %s" % (severity.upper(), text))
    missing = absent_cards(rows, links, platform)
    for card in missing:
        say("warning", "%s is not connected: its Trunk Mode rows are left out" % card)
    rows = [dict(r, on=False) if r.get("interface") in missing else r for r in rows]
    up, down, placed, notes = plan(rows, interfaces, platform, links, state_dir)
    for note in notes:
        say("info", note)
    if not up:
        say("info", "Nothing to add: no row is on")
        return True, placed, entries
    say("info", "Applying %d steps (administrator rights)" % len(up))
    for s in up:
        write_log("  step: %s\n    %s" % (s.text, s.cmd.strip().replace("\n", "\n    ")))
    pid = app_pid or os.getpid()
    result = None
    if platform == "win32":
        result = os.path.join(tempfile.mkdtemp(prefix="nm-trunk-"), "result.txt")
        script = powershell_script(up, down, state_dir, pid, result)
    else:
        script = shell_script(up, down, state_dir, pid)
    try:
        text = (run or (lambda s: run_elevated(
            s, platform, "Network Mapper requires your password to add the VLAN addresses "
                         "(Trunk Mode).")))(script)
        if result:
            try:
                with open(result, encoding="utf-8-sig", errors="replace") as f:
                    text = f.read()
            except OSError:
                pass
    except ElevationError as err:
        say("error", "Trunk Mode not applied: %s" % err)
        return False, {}, entries
    finally:
        if result:
            try:
                os.remove(result)
                os.rmdir(os.path.dirname(result))
            except OSError:
                pass
    results, overall = parse_results(text, up)
    for step, ok, output in results:
        detail = (": " + output.splitlines()[-1]) if output else ""
        if ok:
            say("info", "%s%s" % (step.text, detail))
        else:
            say("warning" if step.optional else "error", "%s failed%s" % (step.text, detail))
        if output:
            write_log("    output: %s" % output.replace("\n", "\n            "))
    if overall != "done":
        if overall != "failed" and not results:
            say("error", "Trunk Mode not applied: the change gave no result")
        else:
            say("error", "Trunk Mode not applied: what was added was removed again")
        return False, {}, entries
    say("info", "Trunk Mode applied. The addresses are removed when the app quits")
    return True, placed, entries


def clear(platform=None, log=None, run=None):
    """Remove everything Trunk Mode added, now. Returns True on success."""
    platform = platform or sys.platform
    log = log or (lambda severity, text: None)
    state_dir = STATE_DIR[_family(platform)]
    if platform == "win32":
        script = ("$old = Join-Path %s 'down.ps1'\nGet-CimInstance Win32_Process -Filter "
                  "\"Name='powershell.exe'\" | Where-Object { $_.CommandLine -like "
                  "'*down.ps1*-WaitPid*' } | ForEach-Object { Stop-Process -Id $_.ProcessId "
                  "-Force -ErrorAction SilentlyContinue }\nif (Test-Path $old) { & powershell "
                  "-NoProfile -ExecutionPolicy Bypass -File $old }\n" % _ps(state_dir))
    else:
        script = clear_script(state_dir)
    try:
        (run or (lambda s: run_elevated(s, platform, "Network Mapper requires your password "
                                                     "to remove the VLAN addresses.")))(script)
    except ElevationError as err:
        log("error", "Trunk Mode addresses not removed: %s" % err)
        write_log("ERROR: not removed: %s" % err)
        return False
    log("info", "Trunk Mode addresses removed")
    write_log("INFO: removed")
    return True


def cleanup_running(platform=None, state_dir=None):
    """Whether the cleanup task of this session's change is waiting (it removes the addresses
    when the app ends, with no password prompt)."""
    platform = platform or sys.platform
    if platform == "win32":
        ps = ["powershell", "-NoProfile", "-NonInteractive", "-Command",
              "(Get-CimInstance Win32_Process -Filter \"Name='powershell.exe'\" | Where-Object "
              "{ $_.ProcessId -ne $PID -and $_.CommandLine -like '*down.ps1*-WaitPid*' } | "
              "Measure-Object).Count"]
        return _run(ps, 20).strip() not in ("", "0")
    path = posixpath.join(state_dir or STATE_DIR[_family(platform)], "watch.sh")
    return path in _run(["ps", "ax", "-o", "command"])


def leftovers(platform=None, links=None, state_dir=None):
    """What an earlier session left on this computer: Windows keeps Hyper-V cards across a
    restart; on macOS and Linux, the cleanup script is still there when its cleanup task did
    not run (the app ended while it could not). Their names ("vlan5", "192.0.2.4 on vlan0")."""
    platform = platform or sys.platform
    if platform != "win32":
        path = os.path.join(state_dir or STATE_DIR[_family(platform)], "down.sh")
        try:
            with open(path, encoding="utf-8") as f:
                text = f.read()
        except OSError:
            return []
        out = []
        for m in re.finditer(r"ifconfig (\S+) destroy|ip link del (\S+)|ifconfig (\S+) -alias "
                             r"(\S+)|ip addr del (\S+?)(?:/\d+)? dev (\S+)", text):
            a, b, c, d, e, f_ = (x and x.strip("'") for x in m.groups())
            name = a or b or ("%s on %s" % (d, c) if c else "%s on %s" % (e, f_))
            if name not in out:
                out.append(name)
        return out or ["Trunk Mode addresses"]
    links = read_links(platform) if links is None else links
    return sorted(n for n in links if n.startswith(PREFIX) or n.startswith(
        "vEthernet (%s" % PREFIX))


# --- Status ------------------------------------------------------------------------------------

def arp_table(platform=None):
    """{ip: mac} from this computer's ARP cache."""
    platform = platform or sys.platform
    if platform == "win32":
        text = _run(["arp", "-a"])
        pairs = re.findall(r"(\d+\.\d+\.\d+\.\d+)\s+([0-9a-f]{2}(?:-[0-9a-f]{2}){5})", text, re.I)
        return {ip: mac.replace("-", ":").lower() for ip, mac in pairs}
    text = _run(["arp", "-an"])
    pairs = re.findall(r"\((\d+\.\d+\.\d+\.\d+)\) at ([0-9a-f:]+)", text, re.I)
    return {ip: mac.lower() for ip, mac in pairs}


def status(rows, placed, links, arp=None, applied=True):
    """Each row's status now: [(severity, text)] in row order. severity: "ok", "info",
    "warning" or "error" (the table shows a problem as colored text)."""
    out = []
    arp = arp or {}
    linklocal = []
    manual = {r.get("ip") for r in rows if r.get("configure") in MANUAL_KINDS and r.get("ip")}
    for i, r in enumerate(rows):
        if not r.get("on") or r["configure"] == "off":
            out.append(("info", "Off"))
            continue
        iface = placed.get(i)
        info = links.get(iface) if iface else None
        if info is None and iface and iface.startswith(PREFIX):
            info = links.get("vEthernet (%s)" % iface)
        if not applied or iface is None:
            out.append(("info", "Not applied"))
            continue
        if info is None:
            out.append(("error", "Not added"))
            continue
        if not info.get("up"):
            out.append(("error", "No link"))
            continue
        ips = [ip for ip, _m in info.get("ips") or []]
        mine_mac = (info.get("mac") or "").lower()
        if r["configure"] in MANUAL_KINDS and r.get("ip"):
            if r["ip"] in (info.get("duplicate") or []):
                out.append(("error", "Address in use"))
            elif r["ip"] not in ips:
                out.append(("error", "Address not added"))
            elif arp.get(r["ip"]) and arp[r["ip"]] != mine_mac:
                out.append(("error", "Address in use (%s)" % arp[r["ip"]]))
            else:
                out.append(("ok", "Connected"))
            continue
        ll = [ip for ip in ips if ip.startswith("169.254.")]
        # (another row's manual address on the same interface is not this row's DHCP answer)
        other = [ip for ip in ips if not ip.startswith("169.254.") and ip not in manual]
        if other:
            out.append(("ok", "Connected"))
        elif ll:
            linklocal.append(i)
            out.append(("warning", "Self-assigned (no DHCP)"))
        else:
            out.append(("warning", "Waiting for DHCP"))
    if len(linklocal) > 1:
        for i in linklocal[1:]:
            out[i] = ("warning", "Self-assigned on another VLAN too")
    return out


def row_address(i, row, placed, links):
    """The address a row has now (for DHCP rows, the one the interface got): (ip, mask)."""
    if row["configure"] in MANUAL_KINDS and row.get("ip"):
        return row["ip"], row.get("mask") or ""
    info = links.get(placed.get(i) or "") or links.get("vEthernet (%s)" % placed.get(i)) or {}
    ips = info.get("ips") or []
    return ips[0] if ips else ("", "")


# --- The log file ------------------------------------------------------------------------------

def log_path(platform=None):
    """Where Trunk Mode writes each step and its output."""
    platform = platform or sys.platform
    if platform == "darwin":
        return os.path.expanduser("~/Library/Logs/Network Mapper Trunk.log")
    if platform == "win32":
        return os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")),
                            "Network Mapper", "Trunk.log")
    return os.path.join(os.environ.get("XDG_STATE_HOME", os.path.expanduser("~/.local/state")),
                        "network-mapper", "trunk.log")


def write_log(text, path=None):
    """Add a line to the Trunk Mode log file (kept under 1 MB)."""
    path = path or log_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if os.path.exists(path) and os.path.getsize(path) > 1 << 20:
            os.replace(path, path + ".1")
        with open(path, "a", encoding="utf-8") as f:
            f.write("%s  %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), text))
    except OSError:
        pass


def export_text(interfaces, rows):
    """The list as JSON text, for Export…"""
    return json.dumps({"format": "network-mapper-trunk", "version": 1,
                       "interfaces": interfaces, "addresses": rows}, indent=2)


def import_text(text):
    """(interfaces, rows) from Export's JSON. Raises ValueError."""
    data = json.loads(text)
    if not isinstance(data, dict) or data.get("format") != "network-mapper-trunk":
        raise ValueError("Not a Network Mapper address list")
    interfaces = [{"name": str(p.get("name") or ""), "network": p.get("network") or "Primary"}
                  for p in data.get("interfaces") or [] if isinstance(p, dict)]
    return interfaces, clean(data.get("addresses"))
