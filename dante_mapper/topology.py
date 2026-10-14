"""Run every discovery and merge the results into one topology model.

The model is plain JSON, read by the web view (web/index.html):

    devices   Dante devices, with their switch port(s), clock role, and Unica details
    switches  managed switches read over SNMP, with their ports
    links     switch-to-switch links (from LLDP, or from where each switch sees the other)
    flows     audio subscriptions, grouped transmitter -> receiver
    clock     PTP leaders heard on the network
    issues    things worth a look: slow links, errors, two clock leaders, failed subscriptions
"""

import concurrent.futures
import ipaddress
import re
import socket
import subprocess
import time

from . import arc, mdns, ptp, snmp, unica

GIGABIT = 1000
UNICAST_FANOUT_WARNING = 4


def mac_from_dante_id(value):
    """MAC from the _netaudio-cmc "id" TXT value (an EUI-64 like 001dc1fffe500ab0)."""
    digits = re.sub(r"[^0-9a-fA-F]", "", value or "").lower()
    if len(digits) == 16 and digits[6:10] == "fffe":
        digits = digits[:6] + digits[10:]
    elif len(digits) == 16 and digits.endswith("0000"):
        digits = digits[:12]
    if len(digits) != 12 or digits == "0" * 12:
        return None
    return ":".join(digits[i:i + 2] for i in range(0, 12, 2))


def normalise_mac(value):
    digits = re.sub(r"[^0-9a-fA-F]", "", value or "").lower()
    if len(digits) != 12:
        return None
    return ":".join(digits[i:i + 2] for i in range(0, 12, 2))


def arp_table():
    """{ip: mac} from the computer's ARP cache."""
    table = {}
    try:
        with open("/proc/net/arp") as f:
            next(f)
            for line in f:
                parts = line.split()
                if len(parts) >= 4 and parts[2] != "0x0":
                    mac = normalise_mac(parts[3])
                    if mac:
                        table[parts[0]] = mac
        return table
    except OSError:
        pass
    try:
        out = subprocess.run(["arp", "-an"], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return table
    for match in re.finditer(r"\((\d+\.\d+\.\d+\.\d+)\) at ([0-9a-fA-F:.-]+)", out):
        parts = re.split(r"[:.-]", match.group(2))
        if len(parts) == 6:
            mac = normalise_mac("".join(p.zfill(2) for p in parts))
            if mac:
                table[match.group(1)] = mac
    return table


def local_ip(target="224.0.0.251"):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect((target, 5353))
        return sock.getsockname()[0]
    except OSError:
        return None
    finally:
        sock.close()


# --- Scanning --------------------------------------------------------------------------

def scan(interface_ip=None, switches=(), duration=4.0, unica_user="powersoft",
         unica_password="powersoft", read_unica_state=True, log=print):
    """Discover everything and return the raw results for build()."""
    started = time.time()
    raw = {"interface": interface_ip or local_ip(), "started": started}
    with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
        log("Searching for Dante devices (mDNS), PTP clocks and Unica amplifiers")
        f_mdns = pool.submit(mdns.browse, duration, interface_ip, log=log)
        f_ptp = pool.submit(ptp.listen, duration + 1.0, interface_ip, log=log)
        f_unica = pool.submit(unica.discover, min(duration, 3.0), interface_ip)
        f_switches = {}
        for entry in switches:
            host, _, community = entry.partition("@")
            client = snmp.SnmpClient(host, community or "public")
            f_switches[host] = pool.submit(snmp.read_switch, client, log)

        devices = f_mdns.result()
        log("  Dante devices: %d" % len(devices))
        f_arc = {}
        for key, device in devices.items():
            if device["ips"]:
                port = device["services"].get("arc", {}).get("port", arc.ARC_PORT)
                f_arc[key] = pool.submit(arc.ArcClient(device["ips"][0], port).read_all)
        for key, future in f_arc.items():
            devices[key]["arc"] = future.result()
        raw["devices"] = devices

        raw["unica"] = f_unica.result()
        log("  Unica amplifiers: %d" % len(raw["unica"]))
        if read_unica_state:
            f_state = {ip: pool.submit(unica.read_standby, ip, unica_user, unica_password)
                       for ip in raw["unica"]}
            for ip, future in f_state.items():
                try:
                    raw["unica"][ip]["standby"] = future.result()
                except Exception as err:  # HTTP, TLS and JSON errors all just mean "unknown"
                    raw["unica"][ip]["state_error"] = str(err)

        raw["switches"] = []
        raw["switch_errors"] = {}
        for host, future in f_switches.items():
            try:
                raw["switches"].append(future.result())
            except (snmp.SnmpError, OSError) as err:
                raw["switch_errors"][host] = str(err)
                log("  Switch %s: %s" % (host, err))
        raw["clock"] = f_ptp.result()
    raw["arp"] = arp_table()
    raw["finished"] = time.time()
    return raw


# --- Building the model ----------------------------------------------------------------

def _issue(issues, severity, text, **refs):
    entry = {"severity": severity, "text": text}
    entry.update(refs)
    issues.append(entry)


def _slug(text):
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-") or "x"


def build(raw):
    issues = []
    arp = raw.get("arp", {})
    unica_found = dict(raw.get("unica", {}))

    # Devices -----------------------------------------------------------------------------
    devices = []
    by_name = {}
    used_ids = set()
    for d in sorted(raw.get("devices", {}).values(), key=lambda d: d["name"] or d["host"]):
        arc_info = d.get("arc", {})
        name = arc_info.get("arc_name") or d["name"] or d["host"]
        device_id = "dev-" + _slug(name)
        while device_id in used_ids:
            device_id += "-2"
        used_ids.add(device_id)
        txt = {}
        for service in ("chan", "dbc", "cmc", "arc"):
            txt.update(d["services"].get(service, {}).get("txt", {}))
        macs = []
        cmc_mac = mac_from_dante_id(d["services"].get("cmc", {}).get("txt", {}).get("id"))
        if cmc_mac:
            macs.append(cmc_mac)
        for ip in d["ips"]:
            mac = arp.get(ip)
            if mac and mac not in macs:
                macs.append(mac)
        device = {
            "id": device_id,
            "name": name,
            "host": d["host"],
            "ips": d["ips"],
            "macs": macs,
            "manufacturer": txt.get("mf"),
            "model": txt.get("model"),
            "sample_rate": int(txt["rate"]) if txt.get("rate", "").isdigit() else None,
            "latency_ms": (int(txt["latency_ns"]) / 1e6
                           if txt.get("latency_ns", "").isdigit() else None),
            "tx_count": arc_info.get("tx_count"),
            "rx_count": arc_info.get("rx_count"),
            "tx_channels": d.get("tx_channels", []),
            "rx_channels": arc_info.get("rx_channels", []),
            "attachments": [],
            "clock": None,
            "unica": None,
            "errors": arc_info.get("errors", []),
        }
        for ip in d["ips"]:
            if ip in unica_found:
                device["unica"] = unica_found.pop(ip)
        if device["unica"] or (device["manufacturer"] or "").lower().startswith("powersoft"):
            device["kind"] = "amplifier"
        else:
            device["kind"] = "device"
        devices.append(device)
        by_name[name.lower()] = device
        if d["name"]:
            by_name.setdefault(d["name"].lower(), device)
        if device["errors"]:
            _issue(issues, "warning", "%s doesn't answer Dante control: %s"
                   % (name, "; ".join(device["errors"])), device=device_id)

    # Unica amplifiers that answered discovery but not Dante mDNS (e.g. Dante on another
    # interface or VLAN, or a model without Dante).
    for ip, info in sorted(unica_found.items()):
        device_id = "amp-" + _slug(info.get("serial") or ip)
        mac = arp.get(ip)
        devices.append({
            "id": device_id, "name": "%s %s" % (info.get("model", "Unica"), ip), "host": None,
            "ips": [ip], "macs": [mac] if mac else [], "manufacturer": "Powersoft",
            "model": info.get("model"), "sample_rate": None, "latency_ms": None,
            "tx_count": None, "rx_count": None, "tx_channels": [], "rx_channels": [],
            "attachments": [], "clock": None, "unica": info, "errors": [],
            "kind": "amplifier", "dante": False,
        })
        _issue(issues, "info", "Unica at %s answered, but no Dante device has that address "
               "(its Dante port may be on another network)" % ip, device=device_id)
    for device in devices:
        device.setdefault("dante", True)
        u = device["unica"]
        if u and u.get("state_error") and "409" in u["state_error"]:
            u["dmd"] = True

    by_mac = {}
    by_ip = {}
    for device in devices:
        for mac in device["macs"]:
            by_mac[mac] = device
        for ip in device["ips"]:
            by_ip[ip] = device

    # Clock -------------------------------------------------------------------------------
    clock = raw.get("clock", {}) or {}
    leaders = clock.get("leaders", [])
    for leader in leaders:
        device = by_mac.get(leader.get("mac")) or by_ip.get(leader.get("ip"))
        if device:
            leader["device"] = device["id"]
            device["clock"] = {"role": "leader", "version": leader["version"],
                               "domain": leader["domain"], "boundary": leader.get("boundary")}
    for mac, info in (clock.get("followers") or {}).items():
        device = by_mac.get(mac) or by_ip.get(info.get("ip"))
        if device and not device["clock"]:
            device["clock"] = {"role": "follower", "version": info["version"],
                               "domain": info["domain"]}
    domains = {}
    for leader in leaders:
        if not leader.get("boundary"):
            domains.setdefault((leader["version"], leader["domain"]), []).append(leader)
    for (version, domain), group in domains.items():
        if len(group) > 1:
            names = [by_id_name(devices, leader.get("device")) or leader.get("mac") or "?"
                     for leader in group]
            _issue(issues, "error", "%d clock leaders in PTPv%d domain %s: %s. Check the "
                   "network is one broadcast domain, or the devices are split on purpose"
                   % (len(group), version, domain or "_DFLT", ", ".join(names)))
    if clock.get("error"):
        _issue(issues, "info", "Clock leader not detected: %s. Run as root/administrator to "
               "listen to PTP" % clock["error"])
    elif not leaders and devices:
        _issue(issues, "warning", "No PTP clock leader heard")

    rates = {}
    for device in devices:
        if device["sample_rate"]:
            rates.setdefault(device["sample_rate"], []).append(device["name"])
    if len(rates) > 1:
        common = max(rates, key=lambda r: len(rates[r]))
        for rate, names in rates.items():
            if rate != common:
                _issue(issues, "warning", "%s at %d Hz, the rest at %d Hz"
                       % (", ".join(names), rate, common))

    # Switches and links ------------------------------------------------------------------
    switches = []
    for s in raw.get("switches", []):
        switches.append({
            "id": "sw-" + _slug(s["ip"]),
            "ip": s["ip"],
            "name": s["name"],
            "descr": s["descr"],
            "mac": s.get("mac"),
            "ports": {str(k): v for k, v in sorted(s["ports"].items())},
            "_raw": s,
        })
    for host, error in raw.get("switch_errors", {}).items():
        _issue(issues, "warning", "Switch %s didn't answer SNMP: %s" % (host, error))

    def find_switch(neighbor):
        for sw in switches:
            if neighbor.get("chassis") and neighbor["chassis"] == sw["mac"]:
                return sw
            if neighbor.get("sys_name") and neighbor["sys_name"] == sw["name"]:
                return sw
            if sw["ip"] in neighbor.get("addresses", []):
                return sw
        return None

    uplinks = {sw["id"]: {} for sw in switches}  # switch id -> {ifIndex: other switch id}
    links = {}

    def add_link(a, a_if, b, b_if, source):
        """One link per pair of switches; LLDP beats a guess from the MAC tables."""
        key = tuple(sorted((a["id"], b["id"])))
        existing = links.get(key)
        if existing and (existing["source"] == "lldp" or source != "lldp"):
            return
        ends = {a["id"]: (a, a_if), b["id"]: (b, b_if)}
        sides = []
        for switch_id in key:
            sw, index = ends[switch_id]
            port = sw["ports"].get(str(index), {}) if index is not None else {}
            sides.append(({"switch": switch_id, "if": index, "port": port.get("name")},
                          port.get("speed")))
        speeds = [speed for _, speed in sides if speed]
        links[key] = {"a": sides[0][0], "b": sides[1][0],
                      "speed": min(speeds) if speeds else None, "source": source}

    direct = {}  # device id -> (switch, ifIndex) from LLDP
    for sw in switches:
        for n in sw["_raw"]["lldp"]:
            other = find_switch(n)
            if other and other is not sw:
                uplinks[sw["id"]][n["local_if"]] = other["id"]
                other_if = None
                for m in other["_raw"]["lldp"]:
                    if find_switch(m) is sw:
                        other_if = m["local_if"]
                        if n.get("port") and other["ports"].get(str(other_if), {}).get(
                                "name") == n["port"]:
                            break
                add_link(sw, n["local_if"], other, other_if, "lldp")
            else:
                device = by_mac.get(normalise_mac(n.get("chassis") or ""))
                if not device:
                    for addr in n.get("addresses", []):
                        device = device or by_ip.get(addr)
                if device:
                    direct.setdefault(device["id"], []).append((sw, n["local_if"]))
    # Without LLDP: a port where this switch has learned another switch's MAC leads to it.
    for sw in switches:
        for other in switches:
            if other is sw or not other["mac"]:
                continue
            port = sw["_raw"]["fdb"].get(other["mac"])
            if port is not None and port not in uplinks[sw["id"]]:
                uplinks[sw["id"]][port] = other["id"]
                back = other["_raw"]["fdb"].get(sw["mac"]) if sw["mac"] else None
                add_link(sw, port, other, back, "fdb")

    # Devices onto switch ports ------------------------------------------------------------
    for device in devices:
        spots = list(direct.get(device["id"], []))
        if not spots:
            for mac in device["macs"]:
                for sw in switches:
                    port = sw["_raw"]["fdb"].get(mac)
                    if port is not None and port not in uplinks[sw["id"]]:
                        spots.append((sw, port))
        seen = set()
        for sw, port in spots:
            if (sw["id"], port) in seen:
                continue
            seen.add((sw["id"], port))
            info = sw["ports"].get(str(port), {})
            device["attachments"].append({
                "switch": sw["id"], "if": port, "port": info.get("name") or str(port),
                "speed": info.get("speed"), "up": info.get("up"),
                "in_errors": info.get("in_errors"),
            })
            if info.get("speed") and info["speed"] < GIGABIT:
                _issue(issues, "warning", "%s is on a %d Mb/s port (%s %s). Dante wants "
                       "gigabit, especially for the clock leader"
                       % (device["name"], info["speed"], sw["name"], info.get("name") or port),
                       device=device["id"])
            if info.get("in_errors"):
                _issue(issues, "warning", "%s %s has %d input errors (cable?)"
                       % (sw["name"], info.get("name") or port, info["in_errors"]),
                       device=device["id"])
    for link in links.values():
        if link["speed"] and link["speed"] < GIGABIT:
            _issue(issues, "warning", "Switch link %s - %s runs at %d Mb/s"
                   % (by_id_name(switches, link["a"]["switch"]),
                      by_id_name(switches, link["b"]["switch"]), link["speed"]))
    if switches:
        unplaced = [d["name"] for d in devices if not d["attachments"]]
        if unplaced:
            _issue(issues, "info", "Not found on any switch port: %s (unmanaged switch, or "
                   "its MAC unknown)" % ", ".join(unplaced))

    # Flows -------------------------------------------------------------------------------
    flows = {}
    for device in devices:
        for ch in device["rx_channels"]:
            if not ch.get("tx_device") or ch.get("self"):
                continue
            tx = by_name.get(ch["tx_device"].lower())
            tx_id = tx["id"] if tx else "missing-" + _slug(ch["tx_device"])
            flow = flows.setdefault((tx_id, device["id"]), {
                "tx": tx_id, "tx_name": tx["name"] if tx else ch["tx_device"],
                "rx": device["id"], "rx_name": device["name"],
                "channels": [], "transport": None, "severity": "ok",
            })
            flow["channels"].append({"rx": ch["name"], "rx_number": ch["number"],
                                     "tx": ch["tx_channel"], "status": ch["status_text"],
                                     "severity": ch["severity"]})
            if ch["transport"] == "multicast" or flow["transport"] is None:
                flow["transport"] = ch["transport"] or flow["transport"]
            rank = {"ok": 0, "none": 0, "progress": 1, "warning": 2, "error": 3}
            if rank.get(ch["severity"], 2) > rank.get(flow["severity"], 0):
                flow["severity"] = ch["severity"]
            if ch["severity"] == "error":
                _issue(issues, "error", "%s ch %s <- %s@%s: %s"
                       % (device["name"], ch["name"], ch["tx_channel"], ch["tx_device"],
                          ch["status_text"]), device=device["id"])
    fanout = {}
    for flow in flows.values():
        if flow["transport"] == "unicast":
            fanout.setdefault(flow["tx"], []).append(flow["rx_name"])
    for tx_id, receivers in fanout.items():
        if len(receivers) > UNICAST_FANOUT_WARNING:
            _issue(issues, "info", "%s sends %d unicast flows (%s). A multicast flow would "
                   "use one stream for all of them" % (by_id_name(devices, tx_id) or tx_id,
                                                       len(receivers), ", ".join(receivers)),
                   device=tx_id)

    for sw in switches:
        del sw["_raw"]
    order = {"error": 0, "warning": 1, "info": 2}
    issues.sort(key=lambda i: order.get(i["severity"], 3))
    return {
        "generated": raw.get("finished", time.time()),
        "interface": raw.get("interface"),
        "devices": devices,
        "switches": switches,
        "links": list(links.values()),
        "flows": list(flows.values()),
        "clock": {"leaders": leaders, "error": clock.get("error")},
        "issues": issues,
    }


def by_id_name(items, item_id):
    for item in items:
        if item["id"] == item_id:
            return item["name"]
    return None


def interfaces():
    """IPv4 addresses on this computer, for the --interface hint."""
    found = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.add(info[4][0])
    except OSError:
        pass
    ip = local_ip()
    if ip:
        found.add(ip)
    return sorted(a for a in found if not ipaddress.ip_address(a).is_loopback)

