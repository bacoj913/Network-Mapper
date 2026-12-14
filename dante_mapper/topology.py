"""Run every discovery and merge the results into one topology model.

The model is plain JSON, read by the PySide6 window (dante_mapper/gui/window.py) through the
engine (dante_mapper/engine.py):

    devices   Dante devices, with their switch port(s), clock role, and Unica details
    switches  managed switches read over SNMP, with their ports
    links     switch-to-switch links (from LLDP, or from where each switch sees the other)
    flows     audio subscriptions, grouped transmitter -> receiver
    clock     PTP leaders received on the network
    issues    problems to review: slow links, errors, two clock leaders, failed subscriptions

scan() does the discovery (mDNS, heartbeats, ARC, PTP, Unica, AVB, SNMP, ARP and the naming
lookups, all in parallel) and returns the raw results; build() turns those into the model:
matching each device to the switch port it is behind, the links between switches, the audio
flows, and the issues.
"""

from . import units
import concurrent.futures
import copy
import ipaddress
import re
import socket
import sys
import time

from . import (arc, avb, cable, catalog, comms, gear, hosts, logins, mdns, names as naming,
               netif, ptp, roles, snmp, unica, usm)

GIGABIT = 1000  # Mb/s: Dante requires gigabit links between switches
UNICAST_FANOUT_WARNING = 4  # unicast flows from one transmitter before multicast is suggested


def mac_from_dante_id(value):
    """The MAC from the _netaudio-cmc "id" TXT value (an EUI-64 such as 001dc1fffe500ab0)."""
    digits = re.sub(r"[^0-9a-fA-F]", "", value or "").lower()
    # EUI-64 from a MAC (ff:fe in the middle), or a MAC padded with two zero bytes.
    if len(digits) == 16 and digits[6:10] == "fffe":
        digits = digits[:6] + digits[10:]
    elif len(digits) == 16 and digits.endswith("0000"):
        digits = digits[:12]
    if len(digits) != 12 or digits == "0" * 12:
        return None
    return ":".join(digits[i:i + 2] for i in range(0, 12, 2))


def normalize_mac(value):
    """Any notation of a MAC as "aa:bb:cc:dd:ee:ff", or None if it is not 12 hex digits."""
    digits = re.sub(r"[^0-9a-fA-F]", "", value or "").lower()
    if len(digits) != 12:
        return None
    return ":".join(digits[i:i + 2] for i in range(0, 12, 2))


def arp_table(interfaces=None, cards=None):
    """{ip: mac} from the computer's ARP cache: every entry, or with `interfaces` (the cards
    chosen for the scan) only theirs. `cards`, when given, receives {ip: the name of the card
    the entry is on} (so that two cards on the same subnet are told apart)."""
    names = {i.name for i in interfaces} if interfaces is not None else None
    ips = {i.ip for i in interfaces} if interfaces is not None else None
    table = {}
    try:
        with open("/proc/net/arp") as f:
            next(f)
            for line in f:
                # Columns: IP, HW type, flags, MAC, mask, device; flags 0x0 is incomplete.
                parts = line.split()
                if len(parts) >= 4 and parts[2] != "0x0":
                    mac = normalize_mac(parts[3])
                    if mac and (names is None or parts[-1] in names):
                        table[parts[0]] = mac
                        if cards is not None:
                            cards[parts[0]] = parts[-1]
        return table
    except OSError:
        pass
    command = ["arp", "-a"] if sys.platform == "win32" else ["arp", "-an"]
    found = {}
    table.update(parse_arp(netif.run_command(command), names, ips, found))
    if cards is not None and found:
        try:  # (Windows names each card by its address)
            by_ip = {i.ip: i.name for i in (interfaces or netif.interfaces())}
        except Exception:
            by_ip = {}
        cards.update({ip: by_ip.get(card, card) for ip, card in found.items()})
    return table


def parse_arp(out, names=None, ips=None, cards=None):
    """{ip: mac} from `arp -an` (macOS, BSD) or `arp -a` (Windows) output. `names` / `ips`:
    only the entries of these cards (macOS writes "on en16" on each line; Windows heads each
    card's entries "Interface: 192.168.0.130 --- 0x5"). `cards`, when given, receives {ip:
    the card's name (macOS) or address (Windows)}."""
    table = {}
    card_ip = None  # Windows: the card of the entries that follow
    for line in out.splitlines():
        heading = re.match(r"\s*\S+:\s+(\d+\.\d+\.\d+\.\d+)\s+---", line)
        if heading:
            card_ip = heading.group(1)
            continue
        match = re.search(r"\(?(\d+\.\d+\.\d+\.\d+)\)?\s+(?:at\s+)?"
                          r"([0-9a-fA-F]{1,2}(?:[:-][0-9a-fA-F]{1,2}){5})\b", line)
        if not match:
            continue
        card = re.search(r"\bon\s+(\S+)", line)
        if names is not None and card and card.group(1) not in names:
            continue
        if ips is not None and card_ip and card_ip not in ips:
            continue
        parts = re.split(r"[:-]", match.group(2))
        mac = normalize_mac("".join(p.zfill(2) for p in parts))
        # Omit broadcast and multicast entries (low bit of the first byte set).
        if mac and mac != "ff:ff:ff:ff:ff:ff" and not int(mac[:2], 16) & 1:
            table[match.group(1)] = mac
            if cards is not None and (card or card_ip):
                cards[match.group(1)] = card.group(1) if card else card_ip
    return table


def elsewhere(ip, chosen, others):
    """Whether an address belongs to another card than those chosen for the scan: it is in the
    subnet of a card not chosen and in no chosen card's subnet. (An address in no card's
    subnet is kept: a device on the chosen cable with a wrong address is still shown.)"""
    try:
        addr = ipaddress.ip_address(ip)
    except (TypeError, ValueError):
        return False
    return any(addr in i.network for i in others) and not any(addr in i.network for i in chosen)


def local_ip(target="224.0.0.251"):
    """The address this computer would send from to reach `target` (mDNS by default), or
    None. Connecting a UDP socket sends nothing; it only picks the route."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect((target, 5353))
        return sock.getsockname()[0]
    except OSError:
        return None
    finally:
        sock.close()


# --- Scanning --------------------------------------------------------------------------

def _read_switch(client, log, cable_test="off", write_community="private"):
    """Read a switch, and measure its cables if requested (cable.py)."""
    switch = snmp.read_switch(client, log)
    if cable_test in ("unused", "all"):
        try:
            cable.measure(client, switch, write_community, cable_test, log)
        except Exception as err:  # the cable test is supplementary: keep the switch regardless
            log("  %s: cable test failed: %s" % (switch["name"], err))
    return switch


def _unica_missed(found, devices, away, log, duration=1.5):
    """Powersoft amplifiers in the Dante records (their maker) that did not answer the
    discovery broadcast (a reply lost, or the amplifier busy): asked again at their own
    addresses. One that still does not answer is kept in `found` by its Dante address, marked
    as not answering, so that its Powersoft details show the problem and Monitoring keeps
    trying it; with its model from the last time it answered (unica.KNOWN), when it did."""
    answered = {a for info in found.values() for a in info.get("addresses") or [info["ip"]]}
    missed = {}
    for d in devices.values():
        txt = {}
        for service in d.get("services", {}).values():
            txt.update(service.get("txt", {}))
        ips = [ip for ip in d.get("ips") or [] if not away(ip)]
        if ips and unica.is_powersoft(txt.get("mf")) and not set(ips) & answered:
            missed[ips[0]] = ips
    if not missed:
        return
    again = unica.discover(duration, targets=[ip for ips in missed.values() for ip in ips])
    found.update(again)
    answered |= {a for info in again.values() for a in info["addresses"]}
    still = [ip for ip, ips in sorted(missed.items()) if not set(ips) & answered]
    for ip in still:
        # (its model, firmware and serial from the last time it answered, when it did)
        known = next((unica.KNOWN[a] for a in missed[ip] if a in unica.KNOWN), {})
        found[ip] = dict(known, ip=ip, addresses=list(missed[ip]),
                         state_error="Not answering Powersoft discovery")
    log("  Unica amplifiers asked directly: %d answered, %d not answering%s" % (
        len(missed) - len(still), len(still), " (%s)" % ", ".join(still) if still else ""))


def _read_standby(ip, device_logins, user, password, standard=()):
    """A Powersoft amplifier's power state, with the logins to try in order (logins.candidates:
    the standard logins when amplifiers are ticked, the factory login, then the user's); the
    next only when one is refused. The login it accepts is remembered."""
    mine = [{"user": user, "password": password}] if user else []
    tries = logins.candidates(device_logins, "powersoft", ip, logins.FACTORY_POWERSOFT_LOGIN,
                              standard, mine)
    for i, login in enumerate(tries):
        try:
            standby = unica.read_standby(ip, *login)
        except PermissionError as err:
            if "login refused" not in str(err) or i == len(tries) - 1:
                raise
            continue
        logins.worked("powersoft", ip, login)
        return standby


def _read_gigacores(raw, mdns_hosts, device_logins, switch_cli, log):
    """Luminex GigaCore switches (they do not answer SNMP): every Luminex device found (its
    mDNS service, or its MAC's maker) not already read as a switch, and not a LumiNode, read
    over its REST API, or a first-generation one's pages (gigacore.py), with the switch logins
    in their order (the standard logins when switches are ticked, the factory login, then the
    user's)."""
    from . import gigacore
    found = {}
    for key, h in (mdns_hosts or {}).items():
        services = " ".join(str(x) for x in h.get("services") or []).lower()
        if "luminex" in services:
            for ip in h.get("ips") or []:
                found[ip] = str(key)
    for ip, mac in (raw.get("arp") or {}).items():
        if "luminex" in str(hosts.vendor(mac) or "").lower():
            found.setdefault(ip, "")
    done = {s.get("ip") for s in raw.get("switches") or []}
    for ip in sorted(found):
        if ip in done or "luminode" in found[ip].lower():
            continue
        tries = logins.cli_candidates(device_logins, ip, (switch_cli or {}).get("logins"),
                                      (switch_cli or {}).get("standard"))
        try:
            switch = gigacore.read(ip, tries)
        except gigacore.GigaCoreError as err:
            if "login refused" in str(err):
                raw.setdefault("switch_errors", {})[ip] = (
                    "GigaCore: login refused (set its password as a switch login: Settings → "
                    "Device Logins, or the company profile's standard logins)")
                log("  Switch %s: GigaCore login refused" % ip)
            continue  # (neither generation's pages: a LumiNode, or not a GigaCore)
        except OSError:
            continue
        logins.worked("switch", ip, switch.pop("login"))
        raw.setdefault("switches", []).append(switch)
        log("  Switch %s (%s): read as a %s, %d ports" % (
            switch["name"], ip, switch.get("model") or "GigaCore", len(switch["ports"])))


def lacoustics_logins(device_logins, ip, standard=()):
    """The logins to try on an L-Acoustics device's HTTP API: the factory logins, then the
    standard logins (when L-Acoustics devices are ticked) and its own (Device Logins)."""
    from . import lacoustics
    return list(dict.fromkeys(list(lacoustics.FACTORY_LOGINS) + logins.candidates(
        device_logins, "lacoustics", ip, None, standard)))


def read_lacoustics_device(ip, device_logins, log, standard=(), timeout=2.0):
    """An L-Acoustics device read over its HTTP API: (switch record, None) for an LS10, else
    (None, amplifier reading). Raises lacoustics.LAcousticsError (no answer, or every login
    refused)."""
    from . import lacoustics
    data, login = lacoustics.read(ip, lacoustics_logins(device_logins, ip, standard), timeout)
    if login:
        logins.worked("lacoustics", ip, login)
    if not lacoustics.is_switch(data):
        return None, lacoustics.amp_reading(ip, data)
    return _ls10(ip, data, log), None


def read_lacoustics_switch(ip, device_logins, log, standard=(), timeout=2.0):
    """An L-Acoustics LS10 read over its HTTP API as a switch record, or None when the device
    at `ip` is not an LS10 (another L-Acoustics device, or none). Raises
    lacoustics.LAcousticsError when it answers but refuses every login."""
    return read_lacoustics_device(ip, device_logins, log, standard, timeout)[0]


def _ls10(ip, data, log):
    from . import lacoustics
    switch = lacoustics.ls10_switch(ip, data, link_meters)
    log("  Switch %s (%s): read as an %s over its HTTP API, %d ports" % (
        switch["name"], ip, lacoustics.model(data), len(switch["ports"])))
    return switch


def _lacoustics_candidates(raw):
    """Addresses that can be L-Acoustics devices: an L-Acoustics MAC in the ARP table, and
    an L-Acoustics neighbor (by chassis MAC or name) in a read switch's LLDP table or heard
    by this computer's cards."""
    from . import lacoustics

    def theirs(mac, *names):
        text = " ".join(str(n or "") for n in names).lower()
        return str(mac or "").lower().startswith(lacoustics.OUI) or \
            "l-acoustics" in text or "ls10" in text
    found = [ip for ip, mac in sorted((raw.get("arp") or {}).items()) if theirs(mac)]
    for sw in raw.get("switches") or []:
        for n in sw.get("lldp") or []:
            if theirs(n.get("chassis"), n.get("sys_name")):
                found += [a for a in n.get("addresses") or [] if a]
    for n in (raw.get("neighbors") or {}).values():
        if theirs(n.get("chassis_mac"), n.get("platform"), n.get("descr"), n.get("name")):
            found += [a for a in n.get("addresses") or [n.get("address")] if a]
    return list(dict.fromkeys(found))


def _read_wireless(raw, log, read=None):
    """#68: wireless receivers (Shure by its MAC: ULX-D, QLX-D, SLX-D, Axient Digital;
    Sennheiser EW-DX), each asked over its maker's protocol; one that does not answer is noted
    (an EW-DX: turn on Legacy Mode in WSM). A Sound Devices Astral (by mDNS) is listed, not
    asked. `read`: for tests."""
    from . import wireless
    read = read or wireless.read
    found = {}
    for ip, mac in (raw.get("arp") or {}).items():
        mac = str(mac or "").lower()
        system = "shure" if mac.startswith(wireless.SHURE_OUI) else \
            "sennheiser" if mac.startswith(wireless.SENNHEISER_OUI) else None
        if system:
            found[ip] = (system, ())
    # Sound Devices Astral: by its mDNS service or name. Listed on the Wireless tab, never
    # contacted by a scan (the experimental reader stopped an Astral's web app).
    for key, h in (raw.get("mdns_hosts") or {}).items():
        if (audio_product({"name": key, "host": h.get("host"),
                           "services": h.get("services")}) or ("",))[0] == "Sound Devices":
            for ip in h.get("ips") or []:
                raw.setdefault("wireless_errors", {})[ip] = ("astral", wireless.ASTRAL_NOTE)
    for ip in sorted(found):
        system, ports = found[ip]
        try:
            reading = read(ip, system)
        except wireless.WirelessError as err:
            log("  Wireless %s: %s" % (ip, err))
            raw.setdefault("wireless_errors", {})[ip] = (system, str(err))
            continue
        if reading.get("channels"):
            raw.setdefault("wireless", {})[ip] = reading
            wireless.HISTORY.add(ip, reading)  # (the Timeline)
            log("  %s (%s): %d channels read" % (
                reading.get("model") or system, ip, len(reading["channels"])))


def _read_rcp(raw, log, read=None):
    """Yamaha preamps (RMP-D8, Rio, Tio), by their Dante model or name or their RCP mDNS
    service, each asked over Yamaha RCP. `read(ip, model)`: for tests."""
    from concurrent.futures import ThreadPoolExecutor
    from . import yamaharcp
    read = read or (lambda ip, model: yamaharcp.read(ip, model))
    found = {}
    for d in (raw.get("devices") or {}).values():
        txt = {}
        for service in ("chan", "dbc", "cmc", "arc"):
            txt.update(((d.get("services") or {}).get(service) or {}).get("txt") or {})
        name = (d.get("arc") or {}).get("arc_name") or d.get("name") or d.get("host")
        if yamaharcp.is_preamp(txt.get("model"), name) and d.get("ips"):
            found[d["ips"][0]] = txt.get("model")
    for h in (raw.get("mdns_hosts") or {}).values():
        services = {s.split(".")[0].lower() for s in h.get("services") or []}
        if "_ypa-scp" in services:
            for ip in (h.get("ips") or [])[:1]:
                found.setdefault(ip, None)
    if not found:
        return
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = {ip: pool.submit(read, ip, model) for ip, model in found.items()}
    for ip, future in sorted(futures.items()):
        try:
            reading = future.result()
        except yamaharcp.RcpError as err:
            log("  Yamaha RCP %s: %s" % (ip, err))
            raw.setdefault("rcp_errors", {})[ip] = str(err)
            continue
        raw.setdefault("rcp", {})[ip] = reading
        log("  %s (%s): %d inputs read" % (reading.get("model") or "Preamp", ip,
                                           reading.get("inputs") or 0))


def directout_hosts(text):
    """The DirectOut addresses typed in Settings ("192.0.2.30, 192.0.2.31"): valid IPv4 ones."""
    out = []
    for part in re.split(r"[,\s;]+", text or ""):
        try:
            out.append(str(ipaddress.IPv4Address(part.strip())))
        except ValueError:
            continue
    return out


def _read_directout(raw, log, hosts="", read=None):
    """DirectOut processors (PRODIGY, MAVEN): the addresses typed in Settings, and the
    devices whose Dante model, name or host name says DirectOut, each asked on TCP 5003.
    One found by name that does not answer is left out quietly (its Dante card's address is
    often not its control address); one typed in that does not answer is logged."""
    from concurrent.futures import ThreadPoolExecutor
    from . import directout
    read = read or (lambda ip: directout.read(ip))
    typed = directout_hosts(hosts)
    found = {ip: True for ip in typed}
    for d in (raw.get("devices") or {}).values():
        txt = {}
        for service in ("chan", "dbc", "cmc", "arc"):
            txt.update(((d.get("services") or {}).get(service) or {}).get("txt") or {})
        if directout.is_directout(txt.get("model"), txt.get("mf"), d.get("name"),
                                  d.get("host")) and d.get("ips"):
            for ip in d["ips"]:
                found.setdefault(ip, False)
    for h in (raw.get("mdns_hosts") or {}).values():
        if directout.is_directout(h.get("host"), h.get("name")):
            for ip in h.get("ips") or []:
                found.setdefault(ip, False)
    if not found:
        return
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = {ip: pool.submit(read, ip) for ip in found}
    for ip, future in sorted(futures.items()):
        try:
            reading = future.result()
        except directout.DirectOutError as err:
            if found[ip]:
                log("  DirectOut %s: %s" % (ip, err))
                raw.setdefault("directout_errors", {})[ip] = str(err)
            continue
        raw.setdefault("directout", {})[ip] = reading
        log("  %s (%s): read" % (reading.get("model") or "DirectOut", ip))


def _read_lacoustics(raw, device_logins, log, standard=(), read=None, known=()):
    """L-Acoustics LS10 switches (no SNMP) and amplifiers: each candidate address
    (_lacoustics_candidates) not already read, asked over the HTTP API; an LS10 is read as a
    switch, and its LLDP table gives more addresses (the next LS10s and amplifiers). A device
    that does not answer is noted in the scan log; a refused login is listed in Errors.
    `known`: addresses read in earlier scans (asked too: a scan from another address of this
    computer finds them in no table). `read`: for tests."""
    from . import lacoustics
    read = read or (lambda ip: read_lacoustics_device(ip, device_logins, log, standard,
                                                      timeout=1.0))
    tried = {s.get("ip") for s in raw.get("switches") or []} | \
        set(raw.get("lacoustics") or {})
    for _ in range(64):  # (each pass: the addresses the last pass's LS10s added)
        todo = [ip for ip in _lacoustics_candidates(raw) + list(known or ())
                if ip not in tried]
        if not todo:
            break
        for ip in todo:
            tried.add(ip)
            try:
                switch, amp = read(ip)
            except lacoustics.LAcousticsError as err:
                log("  L-Acoustics %s: HTTP API: %s" % (ip, err))
                raw.setdefault("lacoustics_failed", {})[ip] = str(err)
                if err.status in (401, 403):
                    raw.setdefault("lacoustics_errors", {})[ip] = str(err)
                continue
            if amp is not None:  # an amplifier or P1: its reading (health, outputs, streams…)
                raw.setdefault("lacoustics", {})[ip] = amp
                log("  %s (%s): read over its HTTP API" % (amp["name"] or amp["model"], ip))
            if switch is not None:
                raw.setdefault("switches", []).append(switch)
                raw.setdefault("switch_errors", {}).pop(ip, None)


def read_cli(host, device_logins, switch_cli, log):
    """Read a switch over its command line (switchcli.py) with the logins to try for it.
    Returns the switch record; raises switchcli.CliError."""
    from . import switchcli
    tries = logins.cli_candidates(device_logins, host, switch_cli.get("logins"),
                                  switch_cli.get("standard"))
    switch, user = switchcli.read_switch(host, tries, bool(switch_cli.get("telnet")), log)
    logins.worked("switch", host, next((t for t in tries if t[0] == user), None))
    switch["cli_user"] = user
    log("  Switch %s (%s): read over its command line as %s" % (switch["name"], host, user))
    return switch


def _cli_fallback(raw, host, error, device_logins, switch_cli, log, quiet=False):
    """After SNMP failed (`error`): read the switch over its command line when allowed. True
    if read. Otherwise the switch's entry in switch_errors says what was tried (`quiet`: only
    when a login was refused, for a device that may have no command line at all)."""
    from . import switchcli
    if switch_cli:
        try:
            raw["switches"].append(read_cli(host, device_logins, switch_cli, log))
            raw["switch_errors"].pop(host, None)
            return True
        except switchcli.CliError as err:
            log("  Switch %s, command line: %s" % (host, err))
            if quiet and "refused for user" not in str(err):
                return False
            error = "%s. SSH%s: %s" % (error, " / Telnet" if switch_cli.get("telnet") else "",
                                       err)
    raw["switch_errors"][host] = error
    return False


WIRED = "*wired"  # the network card choice "Every card except Wi-Fi"


def card_label(interface):
    """A network card choice as text: its name, or "every card except Wi-Fi"."""
    return "every card except Wi-Fi" if interface == WIRED else "network card %s" % interface


def pick_interfaces(interface=None):
    """The interfaces to scan: the one requested (by IP or name), else every one with IPv4. A
    card requested by name that has no IPv4 address now (unplugged, or still waiting for an
    address) gives []."""
    found = netif.interfaces()
    if interface == WIRED:
        return [i for i in found if not i.wifi and not getattr(i, "virtual", False)]
    if interface:
        chosen = [i for i in found if interface in (i.ip, i.name)]
        if chosen:
            return chosen
        try:  # an address typed in: scan from it
            ipaddress.IPv4Address(interface)
        except ValueError:
            return []
        return [netif.Interface(interface, interface)]
    if found:
        return found
    ip = local_ip()
    return [netif.Interface("default", ip)] if ip else []


def _browse_all(interface, duration, log, cache=None):
    """mDNS on one interface: list every service type, then query all of them. `cache`: the
    RecordCache to fill (read while it fills, to show devices as they answer)."""
    ip = interface.ip if interface.name != "default" else None
    cache = mdns.browse_cache(1.5, ip, [mdns.SERVICE_TYPES], log, cache=cache)
    services = list(mdns.DANTE_SERVICES) + [
        t for t in cache.service_types()[:60] if t.lower() not in
        [d.lower() for d in mdns.DANTE_SERVICES]]
    return mdns.browse_cache(duration, ip, services, log, cache=cache)


def _read_named(host, candidates, log, cable_test, write):
    """Read a switch listed in the settings: with the first of `candidates` that it answers
    (the first one when it answers none, so that its error is reported). Returns (switch,
    credential)."""
    credential = candidates[0]
    if len(candidates) > 1:
        answer = snmp.probe(host, candidates, timeout=1.0)
        if answer:
            credential = answer[0]
    return _read_switch(snmp.SnmpClient(host, credential), log, cable_test, write), credential


def _find_switches(raw, named, device_logins, write_community, cable_test, mdns_hosts, log,
                   pool, read_community="public", snmp_v3=None, chosen=None):
    """The switches not listed in the settings: every address this computer knows of (the ARP
    table after the sweep, mDNS, the routers) queried over SNMP with the configured SNMPv3
    user and read communities, then the neighbors those switches report over LLDP. Each switch
    found is read in the same way as a listed one."""
    # Also tried everywhere: any community given as "host@community".
    extra = [c for _, c in (h.partition("@")[::2] for h in named) if c]

    def candidates(host):
        return list(dict.fromkeys(logins.snmp_candidates(device_logins, host, read_community,
                                                         snmp_v3) + extra))
    done = {h.partition("@")[0] for h in named} | set(raw["switch_errors"])
    candidates_ips = list(arp_table(chosen)) + [ip for h in mdns_hosts.values()
                                                for ip in h["ips"]]
    gateways = list(raw.get("gateways") or [])
    found_names = []
    for _round in range(2):  # the addresses found, then their LLDP neighbors
        todo = [ip for ip in dict.fromkeys(gateways + candidates_ips) if ip not in done]
        if not todo:
            break
        done.update(todo)
        found = snmp.find_switches(todo, candidates, gateways=gateways,
                                   systems=raw.setdefault("snmp_system", {}))
        futures = {}
        for host, credential in found:
            _, write = logins.credentials(device_logins, "snmp", host, None, write_community)
            futures[host] = pool.submit(_read_switch, snmp.SnmpClient(host, credential), log,
                                        cable_test, write)
        candidates_ips = []
        for host, future in futures.items():
            try:
                switch = future.result()
            except (snmp.SnmpError, OSError):
                continue  # answered the probe but not the read: omit it from the map
            switch.update(logins.stored(dict(found)[host]))
            raw["switches"].append(switch)
            found_names.append(switch["name"])
            candidates_ips += [a for n in switch.get("lldp", []) for a in n.get("addresses", [])]
    raw["found_switches"] = found_names
    tried = candidates("")
    log("  Switches found automatically (SNMP): %d%s" % (
        len(found_names), " (%s)" % ", ".join(found_names[:6]) if found_names else
        " (none answered SNMP: %s)" % ", ".join(
            str(c) if isinstance(c, usm.User) else "community %s" % c for c in tried)))


class _Stages:
    """How long each stage of a scan took: mark(name) at the end of each."""

    def __init__(self):
        self.start = self.last = time.monotonic()
        self.done = []  # [(stage, seconds)]

    def mark(self, name):
        now = time.monotonic()
        self.done.append((name, round(now - self.last, 1)))
        self.last = now


def stages_text(timings):
    """"34.2 s: mDNS 4.0 s, Milan / AVB 6.1 s, …" (the stages of 0.1 s or more)."""
    total = sum(t for _, t in timings)
    shown = ", ".join("%s %.1f s" % (n, t) for n, t in timings if t >= 0.1)
    return "%.1f s: %s" % (total, shown or "every stage under 0.1 s")


def scan(interface_ip=None, switches=(), duration=4.0, unica_user="powersoft",
         unica_password="powersoft", read_unica_state=True, find_avb=True, sweep=True,
         log=print, secondary=None, cable_test="off", write_community="private",
         device_logins=(), find_switches=True, read_community="public", link_delay=False,
         snmp_v3=None, prune=False, switch_cli=None, progress=None, powersoft_standard=(),
         lacoustics_known=(), directout_hosts=""):
    """Discover everything and return the raw results for build(). `progress(raw)`: called
    with the results so far as devices answer (at most twice a second), so that each device
    is shown as soon as it is found, as Dante Controller does. `device_logins`: logins for
    particular devices (see logins.py), overriding the given defaults. `find_switches`: ask
    every address found whether it is a switch (SNMP), in addition to the `switches` named.
    `snmp_v3`: the default SNMPv3 user (see logins.v3_user). `prune`: the computer's ARP cache
    keeps unplugged devices for minutes; ping those known only from it, and leave out the ones
    that do not answer. `switch_cli`: read a switch that does not answer SNMP over its command
    line (engine.switch_cli), or None. `directout_hosts`: DirectOut control addresses to read
    ("192.0.2.30, 192.0.2.31"), besides those found by name."""
    started = time.time()
    ifaces = pick_interfaces(interface_ip)
    if interface_ip and not ifaces:
        # The chosen card is not connected: an empty map that says so, not every other card.
        text = ("No wired network card is connected. Plug one in, or choose another card"
                if interface_ip == WIRED else
                "Network card %s is not connected (no IPv4 address). Plug it in, or choose "
                "another card" % interface_ip)
        log(text)
        return {"interface": "", "interfaces": [], "started": started, "gateways": [],
                "secondary_interface": secondary, "own": [], "devices": {}, "mdns_hosts": {},
                "heartbeat": [], "unica": {}, "avb": {"entities": [], "errors": []},
                "switches": [], "switch_errors": {}, "clock": {}, "gear": {}, "upnp": {},
                "arp": {}, "names": {}, "netbios": {}, "scan_error": text}
    ips = [i.ip for i in ifaces if i.name != "default"] or None
    # A card chosen in the settings: what other cards see stays off the map (multicast and
    # broadcast replies can arrive from every card; the ARP table holds every card's).
    chosen = ifaces if interface_ip else None
    others = [i for i in netif.interfaces() if chosen and i.name not in
              {c.name for c in chosen}]

    def away(ip):
        return bool(chosen) and elsewhere(ip, chosen, others)
    stages = _Stages()  # (#70: how long each stage of the scan took, for the Log)
    raw = {"interface": ", ".join(i.ip for i in ifaces),
           "interfaces": [i.to_dict() for i in ifaces], "started": started,
           # Every card of this computer, scanned or not: its own addresses are never
           # another device.
           "own": [i.to_dict() for i in netif.interfaces()],
           "gateways": netif.default_gateways(), "secondary_interface": secondary,
           "linklocal_route": netif.linklocal_route()}
    # Each card's own router and DHCP server (a show network's router, when the default route
    # goes out another card): routers too.
    served = netif.card_routers([i.name for i in ifaces if i.name != "default"])
    raw["gateways"] = list(dict.fromkeys(raw["gateways"] + served["routers"]))
    raw["dhcp_servers"] = served["dhcp"]
    log("Scanning on %s" % (", ".join("%s (%s)" % (i.name, i.ip) for i in ifaces) or "the "
                            "default interface"))
    if (snmp_v3 or {}).get("user") and (snmp_v3 or {}).get("priv"):
        try:
            usm._ciphers()
        except snmp.SnmpError as err:  # the user's switches cannot be read until it is installed
            log("  %s" % err)
            raw["scan_notes"] = [str(err)]
    with concurrent.futures.ThreadPoolExecutor(max_workers=24) as pool:
        log("Searching: mDNS, Dante heartbeats, PTP clocks, Unica amplifiers%s%s" % (
            ", Milan / AVB" if find_avb else "", ", every address" if sweep else ""))
        # Everything that only listens or sends a single query starts now, in parallel.
        filling = [mdns.RecordCache() for _ in ifaces]  # (read while they fill)
        f_mdns = [pool.submit(_browse_all, i, duration, log, c) for i, c in zip(ifaces, filling)]
        f_ptp = pool.submit(ptp.listen, duration + 1.5, ips, log=log)
        f_beat = pool.submit(hosts.heartbeat, duration + 1.5, ips)
        f_unica = [pool.submit(unica.discover, min(duration, 3.0),
                               i.ip if i.name != "default" else None,
                               str(i.network.broadcast_address),
                               i.name if i.name != "default" else None) for i in ifaces]
        f_avb = [(i, pool.submit(avb.scan, i, min(duration, 3.0), log, link_delay,
                                 find_switches))
                 for i in ifaces if find_avb and i.mac]
        # Network equipment that answers without SNMP: Netgear smart switches, Ubiquiti devices.
        f_gear = []
        if find_switches:
            # Each card's own broadcast (one 255.255.255.255 would leave through one card).
            cards = list({i.name: i for i in ifaces if i.name != "default"}.values())
            f_gear = [pool.submit(gear.nsdp, i.ip, avb.mac_bytes(i.mac), min(duration, 2.0),
                                  i.name) for i in cards if i.mac]
            f_gear += [pool.submit(gear.ubnt, min(duration, 2.0), i.name, i.ip)
                       for i in cards] or [pool.submit(gear.ubnt, min(duration, 2.0))]
        f_sweep = pool.submit(hosts.sweep, ifaces) if sweep else None
        f_ssdp = pool.submit(naming.ssdp, ips, min(duration, 3.0))
        f_switches = {}
        for entry in switches:
            host, _, community = entry.partition("@")
            _, write = logins.credentials(device_logins, "snmp", host, None, write_community)
            tries = [community] if community else logins.snmp_candidates(
                device_logins, host, read_community, snmp_v3)
            f_switches[host] = pool.submit(_read_named, host, tries, log, cable_test, write)

        def ready_switches():
            out = []
            for future in f_switches.values():
                if future.done() and not future.exception():
                    switch, credential = future.result()
                    out.append(dict(switch, **logins.stored(credential)))
            return out

        def so_far(found):
            if progress:
                progress(dict(raw, devices=found, switches=ready_switches()))

        # Until mDNS ends: each device as it answers (its mDNS name; its details follow).
        shown = set()
        while progress and not all(f.done() for f in f_mdns):
            time.sleep(0.5)
            found = {}
            for cache in filling:
                try:
                    found.update(cache.devices())
                except RuntimeError:  # (changed while read: next time)
                    pass
            found = {k: d for k, d in found.items()
                     if not d["ips"] or not all(away(ip) for ip in d["ips"])}
            if set(found) - shown:
                shown |= set(found)
                so_far(copy.deepcopy(found))
        caches = [f.result() for f in f_mdns]
        devices = {}
        mdns_hosts = {}
        names = {}
        for cache in caches:
            devices.update(cache.devices())
            mdns_hosts.update(cache.hosts())
            names.update(cache.reverse_names())
        stages.mark("mDNS")
        devices = {k: d for k, d in devices.items() if not all(away(ip) for ip in d["ips"])
                   or not d["ips"]}
        mdns_hosts = {k: h for k, h in mdns_hosts.items()
                      if not h["ips"] or not all(away(ip) for ip in h["ips"])}
        # This computer's own records (its shared printer, AirPlay), relayed back by a
        # device that repeats what it hears: this computer is on the map already.
        local = mdns.local_names()
        mdns_hosts = {k: h for k, h in mdns_hosts.items()
                      if not mdns.is_own(h["host"], h["names"], local)}

        # Dante devices detected by heartbeat but not by mDNS: query them directly.
        heard = {ip for ip in f_beat.result() if not away(ip)}
        known_ips = {ip for d in devices.values() for ip in d["ips"]}
        for ip in sorted(heard - known_ips):
            devices["heartbeat-" + ip] = {"host": ip, "name": None, "ips": [ip],
                                          "services": {}, "tx_channels": [], "heartbeat": True}
        log("  Dante devices: %d%s" % (len(devices), " (%d by heartbeat only)" % len(
            heard - known_ips) if heard - known_ips else ""))
        if sys.platform == "win32" and not devices and not mdns_hosts:
            # Nothing heard at all: on Windows, most often the firewall dropping the replies.
            log("  Nothing answered mDNS or sent a Dante heartbeat. If devices are on this "
                "network, allow Network Mapper in Windows Firewall (Private networks) and run "
                "it as administrator.")
        # Query each one over ARC for its name, channel counts and subscriptions.
        f_arc = {}
        for key, device in devices.items():
            if device["ips"]:
                port = device["services"].get("arc", {}).get("port", arc.ARC_PORT)
                f_arc[key] = pool.submit(arc.ArcClient(device["ips"][0], port).read_all)
        last = time.monotonic()
        for future in concurrent.futures.as_completed(list(f_arc.values())):
            key = next(k for k, f in f_arc.items() if f is future)
            devices[key]["arc"] = future.result()
            if progress and time.monotonic() - last >= 0.5:  # (its Dante name and details)
                last = time.monotonic()
                so_far(copy.deepcopy({k: d for k, d in devices.items()
                                      if not d.get("heartbeat") or "arc" in d}))
        # A heartbeat-only address that does not answer Dante control is not a Dante device.
        for key in [k for k, d in devices.items()
                    if d.get("heartbeat") and "arc_name" not in d.get("arc", {})]:
            del devices[key]
        raw["devices"] = devices
        raw["mdns_hosts"] = mdns_hosts
        raw["heartbeat"] = sorted(heard)

        raw["unica"] = {}
        for f in f_unica:
            raw["unica"].update({ip: v for ip, v in f.result().items() if not away(ip)})
        log("  Unica amplifiers: %d" % len(raw["unica"]))
        _unica_missed(raw["unica"], devices, away, log)
        if read_unica_state:
            f_state = {ip: pool.submit(_read_standby, ip, device_logins, unica_user,
                                       unica_password, powersoft_standard)
                       for ip in raw["unica"]}
            for ip, future in f_state.items():
                try:
                    raw["unica"][ip]["standby"] = future.result()
                    raw["unica"][ip].pop("state_error", None)  # (answering after all)
                except Exception as err:  # HTTP, TLS and JSON errors all mean "unknown"
                    raw["unica"][ip]["state_error"] = str(err)
            # Their health (temperatures, fans, protection), with the login each accepted.
            f_health = {ip: pool.submit(unica.read_health, ip, *logins.credentials(
                device_logins, "powersoft", ip, unica_user, unica_password))
                for ip, info in raw["unica"].items() if info.get("standby") is not None}
            for ip, future in f_health.items():
                try:
                    raw["unica"][ip]["health"] = future.result()
                except Exception as err:  # (an older firmware without its events: no health)
                    raw["unica"][ip]["health_error"] = str(err)
            # The source each input is on (an input on a backup: Dante lost, on Analog).
            f_sources = {ip: pool.submit(unica.read_sources, ip, unica.model_outputs(
                info.get("model")) or 8, *logins.credentials(
                    device_logins, "powersoft", ip, unica_user, unica_password))
                for ip, info in raw["unica"].items() if "health" in info}
            for ip, future in f_sources.items():
                try:
                    raw["unica"][ip]["sources"] = future.result()
                except Exception as err:  # (not read: no source shown)
                    raw["unica"][ip]["sources_error"] = str(err)
            # Their speakers (names, type) and each output's load checks.
            f_speakers = {ip: pool.submit(unica.read_speakers, ip, unica.model_outputs(
                info.get("model")) or 8, *logins.credentials(
                    device_logins, "powersoft", ip, unica_user, unica_password))
                for ip, info in raw["unica"].items() if "health" in info}
            for ip, future in f_speakers.items():
                try:
                    raw["unica"][ip]["speakers"] = future.result()
                except Exception as err:  # (not read: no speakers shown)
                    raw["unica"][ip]["speakers_error"] = str(err)

        stages.mark("Dante and Unica devices")
        raw["avb"] = {"entities": [], "errors": []}
        for interface, future in f_avb:
            result = future.result()
            for entity in result["entities"]:
                entity["interface"] = interface.name
            raw["avb"]["entities"].extend(result["entities"])
            if result["error"]:
                raw["avb"]["errors"].append("%s: %s" % (interface.name, result["error"]))
        if raw["avb"]["errors"] and log:
            log("  AVB: " + "; ".join(raw["avb"]["errors"]))

        stages.mark("Milan / AVB")
        raw["switches"] = []
        raw["switch_errors"] = {}
        for host, future in f_switches.items():
            try:
                switch, credential = future.result()
                raw["switches"].append(dict(switch, **logins.stored(credential)))
            except (snmp.SnmpError, OSError) as err:
                log("  Switch %s: %s" % (host, err))
                _cli_fallback(raw, host, str(err), device_logins, switch_cli, log)
        if f_sweep:
            f_sweep.result()
        stages.mark("Switches named, address sweep")
        if find_switches:
            _find_switches(raw, switches, device_logins, write_community, cable_test,
                           mdns_hosts, log, pool, read_community, snmp_v3, chosen)
            stages.mark("Finding switches")
        if progress:
            progress(dict(raw))  # (the switches: each device under its switch port)
        raw["clock"] = f_ptp.result()
        raw["gear"] = {}
        for future in f_gear:
            try:
                raw["gear"].update({ip: v for ip, v in future.result().items()
                                    if not away(ip)})
            except OSError as err:
                log("  Netgear / Ubiquiti discovery: %s" % err)
        if f_gear:
            log("  Devices answering Netgear / Ubiquiti discovery: %d" % len(raw["gear"]))
        # Netgear switches that answered discovery but not SNMP: their command line.
        read = {s.get("ip") for s in raw["switches"]} | set(raw["switch_errors"])
        for ip, info in raw["gear"].items():
            if switch_cli and info.get("source") == "Netgear NSDP" and ip not in read:
                _cli_fallback(raw, ip, "no answer over SNMP", device_logins, switch_cli, log,
                              quiet=True)
        try:
            raw["upnp"] = {ip: v for ip, v in f_ssdp.result().items() if not away(ip)}
        except Exception as err:  # names are supplementary: never fail the scan for them
            raw["upnp"] = {}
            log("  UPnP names: %s" % err)
    stages.mark("PTP, Netgear / Ubiquiti, UPnP")
    # After the sweep, the ARP table holds every device that answered. Find names for those
    # that mDNS did not name: mDNS reverse lookups, then ordinary reverse DNS, then NetBIOS.
    arp_cards = {}
    raw["arp"] = {ip: mac for ip, mac in arp_table(chosen, arp_cards).items() if not away(ip)}
    raw["arp_cards"] = {ip: card for ip, card in arp_cards.items() if ip in raw["arp"]}
    netif.remember_cards(raw["arp_cards"])
    _routed_dante(raw, away, log)
    if find_switches:
        _read_gigacores(raw, mdns_hosts, device_logins, switch_cli, log)
        _read_lacoustics(raw, device_logins, log, known=lacoustics_known)
    _read_wireless(raw, log)
    _read_rcp(raw, log)
    _read_directout(raw, log, directout_hosts)
    stages.mark("GigaCore, L-Acoustics")
    if prune:
        # Present: whatever answered something itself in this scan (and this computer). The
        # others are pinged, each from its card: an address known only from this computer's
        # ARP cache (kept for minutes after a device leaves), or only from mDNS (a sleep proxy,
        # an Apple TV for one, answers for devices that are asleep or gone).
        answered = {ip for d in raw["devices"].values() for ip in d["ips"]}
        answered |= set(raw["unica"]) | set(raw["gear"]) | set(raw.get("upnp") or {})
        answered |= {s.get("ip") for s in raw["switches"]} | {i.ip for i in ifaces}
        answered |= set(raw.get("gateways") or [])
        mdns_only = {ip for h in mdns_hosts.values() for ip in h["ips"]} - answered
        check = sorted((set(raw["arp"]) | mdns_only) - answered)
        from . import icmp
        sweeper = icmp.Sweeper()
        try:
            alive = set()
            for _ in range(2):  # (twice: one lost ping does not remove a device)
                alive |= sweeper.sweep([ip for ip in check if ip not in alive], timeout=1.0)
        finally:
            sweeper.close()
        gone = set(check) - alive
        for ip in gone:
            raw["arp"].pop(ip, None)
        for host in [k for k, h in mdns_hosts.items() if h["ips"] and set(h["ips"]) <= gone]:
            del mdns_hosts[host]
        log("  Not answering (removed): %d of %d known only from the ARP cache or mDNS" % (
            len(gone), len(check)))
    _missing_macs(raw, mdns_hosts, ifaces, chosen, away, log)
    named = {ip for h in mdns_hosts.values() for ip in h["ips"]} | set(names)
    unnamed = sorted(set(raw["arp"]) - named)
    if unnamed:
        for i in ifaces:
            if i.name != "default":
                names.update(mdns.browse_cache(1.0, i.ip, [], reverse_ips=unnamed)
                             .reverse_names())
        names.update(hosts.dns_names([ip for ip in unnamed if ip not in names]))
    raw["names"] = names
    try:
        raw["netbios"] = naming.netbios(
            [ip for ip in raw["arp"] if ip not in raw.get("upnp", {})])
    except Exception:
        raw["netbios"] = {}
    log("  Other devices answering: %d" % len(set(raw["arp"]) | {
        ip for h in mdns_hosts.values() for ip in h["ips"]}))
    stages.mark("Pinging, names")
    raw["timings"] = stages.done
    log("Scan took %s" % stages_text(stages.done))
    raw["finished"] = time.time()
    return raw


def _drop_foreign_mdns(raw, devices):
    """A device known only from an mDNS answer (no MAC: not in this computer's ARP cache, nor
    in a switch's MAC table) at an address on none of the scanned cards' networks: not on this
    network. The answer came from elsewhere (another card, or the computer's own cache): a
    printer shared by a Mac on another Wi-Fi network, for one. Link-local addresses (169.254)
    are kept: they are always on the wire itself. A device seen on the wire keeps its place
    whatever its address (a device with a wrong address is still shown)."""
    nets = []
    for card in raw.get("interfaces") or []:
        try:
            nets.append(ipaddress.ip_network("%s/%s" % (card["ip"], card["netmask"]),
                                             strict=False))
        except (KeyError, TypeError, ValueError):
            pass
    if not nets:
        return

    def on_wire(ip):
        try:
            addr = ipaddress.ip_address(ip)
        except (TypeError, ValueError):
            return True
        return addr.is_link_local or any(addr in net for net in nets)
    for d in list(devices):
        if d["kind"] == "other" and not d["macs"] and not d["attachments"] and \
                d.get("ips") and d.get("host") and not d.get("virtual") and \
                not any(on_wire(ip) for ip in d["ips"]):
            devices.remove(d)


def _merge_same_dante(devices):
    """Dante devices with a MAC in common, as one: the one with the most it reports (a model,
    services, a host name that is not an address) kept, with the other's addresses, MACs and
    whatever it lacks. Returns {removed id: kept device}."""
    def score(d):
        host = str(d.get("host") or "")
        return (bool(d.get("model")), not d.get("errors"), bool(d.get("services")),
                bool(host) and not re.match(r"^\d+\.\d+\.\d+\.\d+$", host),
                len(d.get("tx_channels") or []) + len(d.get("rx_channels") or []))
    gone = {}
    by_mac = {}
    for d in list(devices):
        if not d.get("dante"):
            continue
        other = next((by_mac[m] for m in d["macs"] if m in by_mac), None)
        if other is None:
            for m in d["macs"]:
                by_mac[m] = d
            continue
        keep, drop = (other, d) if score(other) >= score(d) else (d, other)
        for key in ("ips", "macs"):
            keep[key] = keep[key] + [x for x in drop[key] if x not in keep[key]]
        for key, value in drop.items():
            if value and not keep.get(key):
                keep[key] = value
        if not drop.get("errors"):
            keep["errors"] = []  # (it answered at one of its addresses)
        devices.remove(drop)
        gone[drop["id"]] = keep
        for gid, kept in gone.items():
            if kept is drop:
                gone[gid] = keep
        for m in keep["macs"]:
            by_mac[m] = keep
    return gone


def _same_by_mac_suffix(devices):
    """A device known only by name (mDNS, at an address with no MAC: a link-local address)
    whose name ends in the last three bytes of a MAC ("Riedel-NSA-002A-14-4A-13") and a device
    known only by that MAC, unnamed (from a switch's MAC table): one device. The named one
    takes the MAC, so it is on its switch port; the other goes."""
    unnamed = {}
    for d in devices:
        if d["kind"] == "other" and d["id"].startswith("mac-") and len(d["macs"]) == 1:
            suffix = d["macs"][0].replace(":", "")[-6:].lower()
            unnamed.setdefault(suffix, []).append(d)
    for d in list(devices):
        if d["macs"] or d["id"].startswith("mac-"):
            continue
        suffix = None
        for text in (d.get("host"), d.get("name")):
            match = re.search(r"[-_ ]([0-9a-f]{2})[-:_]?([0-9a-f]{2})[-:_]?([0-9a-f]{2})$",
                              str(text or "").split(".")[0].lower())
            if match:
                suffix = "".join(match.groups())
                break
        twins = unnamed.get(suffix) if suffix else None
        if not twins or len(twins) != 1:
            continue  # (no match, or more than one: not sure)
        twin = twins[0]
        d["macs"] = list(twin["macs"])
        if not d.get("manufacturer"):
            d["manufacturer"] = twin.get("manufacturer")
        devices.remove(twin)
        unnamed.pop(suffix, None)


ROUTED_LIMIT = 512  # addresses asked at most, from the switches' and routers' ARP tables


MISSING_LIMIT = 256  # the most named devices pinged for their MAC address in one scan


def _missing_macs(raw, mdns_hosts, ifaces, chosen, away, log, sweep=None, read_arp=None):
    """Named devices (mDNS, Dante) on this computer's own subnets that have no ARP entry:
    without a MAC address they cannot be placed on a switch port. An ARP entry is made only
    by traffic, and the app does not contact some devices (an Astral), so each is pinged once:
    the ping's ARP request fills the cache even when the device does not answer the ping.
    Their MACs are then added to raw["arp"]. `sweep(ips)` and `read_arp()`: for tests."""
    nets = [i.network for i in ifaces if i.name != "default"]
    mine = {i.ip for i in ifaces}
    known = set(raw.get("arp") or {})
    named = {ip for h in mdns_hosts.values() for ip in h.get("ips") or []}
    named |= {ip for d in (raw.get("devices") or {}).values() for ip in d.get("ips") or []}
    missing = []
    for ip in sorted(named - known - mine):
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            continue
        if addr.version == 4 and not away(ip) and any(addr in n for n in nets):
            missing.append(ip)
    missing = missing[:MISSING_LIMIT]
    if not missing:
        return
    if sweep is None:
        from . import icmp
        sweeper = icmp.Sweeper()
        try:
            sweeper.sweep(missing, timeout=1.0)
        finally:
            sweeper.close()
    else:
        sweep(missing)
    cards = {}
    table = read_arp() if read_arp else arp_table(chosen, cards)
    found = {ip: table[ip] for ip in missing if table.get(ip)}
    raw["arp"].update(found)
    raw.setdefault("arp_cards", {}).update({ip: cards[ip] for ip in found if ip in cards})
    log("  Named devices with no MAC address pinged: %d, MAC address found: %d"
        % (len(missing), len(found)))


def _routed_dante(raw, away, log, ask=None, workers=32):
    """Dante devices that Dante discovery did not find: across a router (or on another VLAN)
    mDNS and heartbeats do not reach, but Dante control does; and on this computer's own
    network an mDNS answer can be lost (a device then known only by its address and MAC).
    Each address in this computer's ARP cache and the switches' and routers' ARP tables
    (SNMP) that Dante discovery did not find is asked its Dante name, one small UDP packet;
    those that answer are read like the others and added to raw["devices"]. `ask(ip)`: its
    ARC reading (with "arc_name") or None; for tests."""
    dante = {ip for d in raw.get("devices", {}).values() for ip in d.get("ips") or []}
    switches = {s.get("ip") for s in raw.get("switches") or []}
    mine = {i.get("ip") for i in raw.get("interfaces") or []}
    local = set(raw.get("arp") or {})
    candidates = local | {ip for s in raw.get("switches") or [] for ip in (s.get("arp") or {})}
    remote = sorted(ip for ip in candidates
                    if ip not in dante | switches | mine and not away(ip))[:ROUTED_LIMIT]
    if not remote:
        return

    def default_ask(ip):
        client = arc.ArcClient(ip, timeout=0.5, retries=1)
        try:
            client.device_name()
        except (arc.ArcError, OSError):
            return None  # (not a Dante device, or not reachable)
        client.timeout, client.retries = 1.0, 2
        return client.read_all()
    import concurrent.futures
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        answers = dict(zip(remote, pool.map(ask or default_ask, remote)))
    found = 0
    for ip, info in answers.items():
        if info and info.get("arc_name"):
            raw["devices"]["routed-" + ip] = {"host": ip, "name": None, "ips": [ip],
                                              "services": {}, "tx_channels": [],
                                              "arc": info, "routed": ip not in local}
            found += 1
    if log:
        log("  Dante devices asked directly (not found by Dante discovery): %d of %d "
            "addresses" % (found, len(remote)))


# --- Building the model ----------------------------------------------------------------

def linklocal_route_issue(raw, devices, issues):
    """A note: 169.254 traffic leaves through a card with no 169.254 address (macOS puts the
    route on its first network service, often Wi-Fi) while other cards have one. Network
    Mapper sends from each device's card and still reaches them; other apps (a web browser,
    ping, the maker's software) follow the route and do not."""
    card = raw.get("linklocal_route")
    own = raw.get("own") or []
    linklocal = [i["name"] for i in own if str(i.get("ip") or "").startswith("169.254.")]
    if not card or not linklocal or card in linklocal:
        return
    if not any(str(ip).startswith("169.254.") for d in devices for ip in d.get("ips") or []):
        return
    wifi = any(i["name"] == card and i.get("wifi") for i in own)
    _issue(issues, "info", "Other apps send 169.254 traffic through %s%s, not %s: a web browser, "
           "ping or the maker's software may not reach devices on 169.254 (Network Mapper is "
           "not affected). Put the wired network above Wi-Fi in the network service order"
           % (card, " (Wi-Fi)" if wifi else "", " or ".join(dict.fromkeys(linklocal))))


def _plain(name):
    """A name without case and punctuation, to compare a Dante name with a host name
    ("C-L1-1-2" and "cl112.local")."""
    return re.sub(r"[^0-9a-z]", "", str(name or "").lower().split(".")[0])


def swapped_name_issues(devices, issues):
    """An amplifier whose host name is another amplifier's Dante name: the Dante name was set on
    the other amplifier (names swapped between two amplifiers). Host names that match no
    device (factory host names) are not compared."""
    amps = [d for d in devices if d.get("kind") == "amplifier" and d.get("host")]
    by_name = {}
    for d in amps:
        by_name.setdefault(_plain(d["name"]), d)
    for d in amps:
        host = _plain(d["host"])
        other = by_name.get(host)
        if host and host != _plain(d["name"]) and other is not None and other is not d:
            _issue(issues, "warning", "%s: host name %s matches the Dante name %s (Dante names "
                   "swapped?)" % (d["name"], d["host"], other["name"]), device=d["id"])


def _issue(issues, severity, text, **refs):
    """Add an issue: severity ("error", "warning", "info"), text, and its subject (device=,
    switch=, ...) so that the map can highlight it."""
    entry = {"severity": severity, "text": text}
    entry.update(refs)
    issues.append(entry)


# Netgear M4250 factory addresses, used when DHCP gives the switch none (Installation Guide).
NETGEAR_DEFAULTS = {
    "169.254.100.100": " (a Netgear switch's address on its network ports when DHCP gives it none)",
    "192.168.0.239": " (a Netgear switch's address on its OOB port when DHCP gives it none)",
}

HOT_C = 70  # °C: a switch sensor above this is too hot
WEAK_RX_DBM = -14.0  # dBm: an SFP receiving less light than this is near its limit
BUSY_CPU = 90  # percent


def _check_health(sw, issues):
    """The warnings of Switches → Health: overheating, a stopped fan or failed sensor, an
    optic's weak light, a busy CPU."""
    health = sw.get("health") or {}
    if (health.get("cpu") or 0) >= BUSY_CPU:
        _issue(issues, "warning", "%s's CPU is at %d%%" % (sw["name"], health["cpu"]),
               switch=sw["id"])
    for s in health.get("sensors") or []:
        what = "%s %s" % (sw["name"], s["name"])
        if s.get("severity"):  # (a state the switch reports: "Failed", "Critical")
            _issue(issues, s["severity"], "%s: %s%s" % (
                what, s["state"].lower(), " (%s)" % units.temp(s["value"])
                if s["kind"] == "temperature" else ""), switch=sw["id"])
        elif not s.get("ok", True) and s.get("text"):  # (a state: "Mains Power: Off")
            _issue(issues, "error" if s["kind"] == "power" else "warning",
                   "%s: %s" % (what, s["text"]), switch=sw["id"])
        elif not s.get("ok", True):
            _issue(issues, "warning", "%s: the sensor reports a fault" % what, switch=sw["id"])
        elif s["kind"] == "temperature" and s["value"] > HOT_C:
            _issue(issues, "warning", "%s is at %s" % (what, units.temp(s["value"])),
                   switch=sw["id"])
        elif s["kind"] == "fan" and s["value"] == 0:
            _issue(issues, "warning", "%s has stopped" % what, switch=sw["id"])
        elif s["kind"] == "optic_rx" and s["value"] < WEAK_RX_DBM:
            _issue(issues, "warning", "%s: weak light (%g dBm received; dirty or overlong "
                   "fiber?)" % (what, s["value"]), switch=sw["id"])


def few(names, limit=5):
    """'A, B, C' or 'A, B, C, D, E and 12 more'."""
    names = list(names)
    if len(names) <= limit:
        return ", ".join(names)
    return "%s and %d more" % (", ".join(names[:limit]), len(names) - limit)


def _slug(text):
    """Text as a lower-case id fragment: "SW Core 1" -> "sw-core-1"."""
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-") or "x"


def unnamed(maker, ip=None, mac=None):
    """A name for a device that reports none: "Ubiquiti (192.168.1.23)" from its MAC's
    manufacturer and its address, "Ubiquiti device" without an address, else the address or
    MAC alone."""
    if maker and "random" not in maker.lower():
        return "%s (%s)" % (maker, ip) if ip else "%s device" % maker
    return ip or mac


def _blank(device_id, name, kind, **fields):
    """A new device for the model with every field present (empty), then `fields`."""
    device = {
        "id": device_id, "name": name, "kind": kind, "host": None, "ips": [], "macs": [],
        "manufacturer": None, "model": None, "sample_rate": None, "latency_ms": None,
        "tx_count": None, "rx_count": None, "tx_channels": [], "rx_channels": [],
        "attachments": [], "clock": None, "unica": None, "avb": None, "errors": [],
        "protocols": [], "services": [], "dante": False,
    }
    device.update(fields)
    return device


DANTE_SECONDARY = ipaddress.ip_network("172.31.0.0/16")  # Dante's default secondary range


class Networks:
    """Which network an address is on: "primary", "secondary" (the redundant one) or None.

    The networks are the subnets of this computer's network interfaces. The secondary is the
    interface named in the settings, else one on 172.31.x (Dante's default secondary range);
    every other interface is on the primary. For addresses outside them, 172.31.x is the
    secondary and others are unknown (or the primary, when no interface's subnet is known)."""

    def __init__(self, raw):
        chosen = raw.get("secondary_interface")
        self.subnets = []
        for i in raw.get("interfaces") or []:
            try:
                net = ipaddress.ip_network("%s/%s" % (i["ip"], i.get("netmask") or "24"),
                                           strict=False)
            except ValueError:
                continue
            second = chosen in (i.get("name"), i.get("ip")) if chosen else \
                net.subnet_of(DANTE_SECONDARY) or DANTE_SECONDARY.subnet_of(net)
            self.subnets.append((net, "secondary" if second else "primary"))

    def off_subnet(self, ips):
        """When none of a device's addresses is in a subnet of this computer's cards: those
        subnets as text ("192.168.0.0/24"), else None."""
        if not self.subnets or not ips:
            return None
        for ip in ips:
            try:
                addr = ipaddress.ip_address(ip)
            except ValueError:
                continue
            if any(addr in net for net, _ in self.subnets):
                return None
        return ", ".join(dict.fromkeys(str(net) for net, _ in self.subnets))

    def of(self, ip):
        """"primary", "secondary" or None for an address."""
        try:
            addr = ipaddress.ip_address(ip)
        except (TypeError, ValueError):
            return None
        for net, role in self.subnets:
            if addr in net:
                return role
        if addr in DANTE_SECONDARY:
            return "secondary"
        return None if self.subnets else "primary"


def _avb_counters(counters):
    """A Milan device's GET_COUNTERS, with string keys (as JSON keeps them), or None."""
    if not counters:
        return None

    def keyed(part):
        """One part of the counters with its keys as strings."""
        return {str(k): dict(v) for k, v in (counters.get(part) or {}).items()}

    return {"streams_in": keyed("streams_in"), "interfaces": keyed("interfaces"),
            "clock": dict(counters["clock"]) if counters.get("clock") else None}


# A port name: an optional word ("Gi", "port", "ge-"), any "unit/slot/" path, then the
# port number.
PORT_NAME = re.compile(r"(?i)\s*([a-z][a-z \-]*?)?[\s\-]*((?:\d+[/:])*)(\d+)\s*")
LAG_PREFIXES = ("po", "port-channel", "portchannel", "lag", "ch", "trk", "ae", "bond")


def port_label(name, index=None):
    """A switch port in common notation: "Port 6" for Gi1/0/6, 1/0/6, g6, GigabitEthernet0/6,
    ge-0/0/6, port6 or 6; "Port 2/6" for unit 2 of a stack; "LAG 1" for Po1, lag 1, ae1.
    Anything else (a VLAN interface, a user-assigned name) is kept as the switch reports it."""
    text = (name or "").strip()
    m = PORT_NAME.fullmatch(text)
    if not m:
        return text or ("Port %s" % index if index is not None else "")
    prefix = (m.group(1) or "").strip().lower()
    path = [p for p in re.split(r"[/:]", m.group(2)) if p]
    number = m.group(3)
    if prefix.startswith(("vlan", "loopback", "mgmt", "management", "cpu")) or prefix == "lo":
        return text
    if prefix in LAG_PREFIXES:
        return "LAG %s" % number
    # A stack's unit is the first number of the path when it is not 0 or 1 (the usual
    # "first unit / first module" numbers), as in Gi2/0/6.
    unit = next((p for p in path if p not in ("0", "1")), None)
    if unit and path and path[0] not in ("0", "1"):
        return "Port %s/%s" % (int(path[0]), int(number))
    return "Port %d" % int(number)


def _tx_channels(announced, count):
    """A Dante device's transmit channels: those it announced over mDNS (a few seconds of
    listening may not hear them all), then, up to the count it reports over Dante control, the
    rest under Dante's default names ("01", "02", ...), in number order (mDNS announcements
    arrive in any order). Only when every name announced is a default one: a renamed channel's
    number is not announced, so others' names are unknown."""
    channels = list(dict.fromkeys(announced))
    if not all(c.isdigit() for c in channels):
        return channels  # (mDNS order: the device's own order is not known)
    if count and len(channels) < count:
        # Dante's default names have two digits at least ("01" ... "99", "100"): a channel
        # announced as "1" or "001" is the same channel.
        have = {int(c) for c in channels}
        channels += ["%02d" % i for i in range(1, count + 1)
                     if i not in have][:count - len(channels)]
    return sorted(channels, key=int)  # default names in channel order, however announced


def build(raw):
    """Turn scan()'s raw results into the map model: devices (Dante, Milan / AVB, Unica and
    everything else found), switches, links, flows, clock and issues."""
    issues = []
    # One record per switch address (a switch read twice in one scan, by the scan and by the
    # read of the switches heard after it): the last read.
    by_address = {}
    for sw in raw.get("switches") or []:
        by_address.pop(sw.get("ip"), None)
        by_address[sw.get("ip")] = sw
    if len(by_address) != len(raw.get("switches") or []):
        raw = dict(raw, switches=list(by_address.values()))
    if raw.get("scan_error"):  # the scan could not run (the chosen card is not connected)
        _issue(issues, "error", raw["scan_error"])
    for note in raw.get("scan_notes") or []:  # something missing on this computer
        _issue(issues, "warning", note)
    nets = Networks(raw)
    arp = raw.get("arp", {})
    # Unica amplifiers: one per serial (an amplifier can answer from more than one address,
    # and on more than one card), with every address it answered from.
    unica_found = {}
    serials = {}
    for ip, info in (raw.get("unica") or {}).items():
        info = dict(info, ip=info.get("ip") or ip,
                    addresses=list(info.get("addresses") or [ip]))
        known = serials.get(info.get("serial")) if info.get("serial") else None
        if known is not None:
            known["addresses"] += [a for a in info["addresses"] if a not in known["addresses"]]
            continue
        unica_found[ip] = info
        if info.get("serial"):
            serials[info["serial"]] = info

    # Devices -----------------------------------------------------------------------------
    heard = set(raw.get("heartbeat") or [])  # the addresses Dante heartbeats came from
    # (Heartbeats from this computer's own addresses come back over its loopback: the address
    # they seem to come from does not tell which card Dante Virtual Soundcard uses.)
    own_ips = {i["ip"] for i in raw.get("interfaces") or [] if i.get("ip")}
    own_card_ips = {}  # this computer's card MAC -> its addresses
    for i in raw.get("interfaces") or []:
        if i.get("mac") and i.get("ip"):
            own_card_ips.setdefault(i["mac"].lower(), []).append(i["ip"])
    # Each address's MAC: from the ARP cache, and this computer's own cards (not in the ARP
    # cache: Dante Virtual Soundcard on this computer answers at one of them).
    mac_of = dict(arp)
    mac_of.update({i["ip"]: i["mac"].lower() for i in raw.get("interfaces") or []
                   if i.get("ip") and i.get("mac")})
    # Then the switches' and routers' ARP tables (a device across a router).
    for sw in raw.get("switches") or []:
        for ip, mac in (sw.get("arp") or {}).items():
            mac_of.setdefault(ip, mac)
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
        # TXT values from every Dante service, with the ARC service's taking precedence.
        txt = {}
        for service in ("chan", "dbc", "cmc", "arc"):
            txt.update(d["services"].get(service, {}).get("txt", {}))
        cmc_mac = mac_from_dante_id(d["services"].get("cmc", {}).get("txt", {}).get("id"))
        ips = dante_addresses(d["ips"], cmc_mac, mac_of, heard - own_ips, nets)
        if cmc_mac in own_card_ips:  # Dante Virtual Soundcard on this computer, on that card
            ips = own_card_ips[cmc_mac]  # (its name answers at whichever card mDNS used)
        macs = [cmc_mac] if cmc_mac else []
        for ip in ips:
            mac = mac_of.get(ip)
            if mac and mac not in macs:
                macs.append(mac)
        if dante_id_elsewhere(cmc_mac, [mac_of[ip] for ip in ips if mac_of.get(ip)],
                              txt.get("model")):
            macs.remove(cmc_mac)  # (not its card: not its switch port nor its VLAN)
        device = {
            "id": device_id,
            "name": name,
            "host": d["host"],
            "ips": ips,
            "macs": macs,
            "manufacturer": txt.get("mf"),
            # (Some makers announce an internal ID, "_00197c0037", not a model name: kept as
            # the model ID, not shown as the model.)
            "model": None if str(txt.get("model") or "").startswith("_") else txt.get("model"),
            "model_id": txt.get("model") if str(txt.get("model") or "").startswith("_")
            else None,
            "sample_rate": int(txt["rate"]) if txt.get("rate", "").isdigit() else
            arc_info.get("sample_rate"),
            "latency_ms": (int(txt["latency_ns"]) / 1e6
                           if txt.get("latency_ns", "").isdigit() else arc_info.get("latency_ms")),
            "tx_count": arc_info.get("tx_count"),
            "rx_count": arc_info.get("rx_count"),
            "tx_channels": _tx_channels(d.get("tx_channels", []), arc_info.get("tx_count")),
            "rx_channels": arc_info.get("rx_channels", []),
            "attachments": [],
            "clock": None,
            "unica": None,
            "avb": None,
            "errors": arc_info.get("errors", []),
            "protocols": ["Dante"],
            "services": [],
            "dante": True,
        }
        for key, info in list(unica_found.items()):  # (by any address it answered from)
            if set(info["addresses"]) & set(d["ips"]):
                device["unica"] = unica_found.pop(key)
                break
        if device["unica"] or unica.is_powersoft(device["manufacturer"]):
            device["kind"] = "amplifier"
        else:
            device["kind"] = "dante"
        if device["unica"]:
            device["protocols"].append("Unica")
        devices.append(device)
        by_name[name.lower()] = device
        if d["name"]:
            by_name.setdefault(d["name"].lower(), device)
        if device["errors"]:
            off = nets.off_subnet(d["ips"])
            if off:  # the usual cause: no route to it from this computer's card
                _issue(issues, "warning", "%s does not answer Dante control: %s is not on "
                       "this computer's subnet (%s). Put both on the same subnet"
                       % (name, d["ips"][0], off), device=device_id)
            else:
                _issue(issues, "warning", "%s does not answer Dante control: %s"
                       % (name, "; ".join(device["errors"])), device=device_id)

    # One Dante device found twice (at two addresses: its mDNS name at one, an address alone
    # at another): the same MAC is one device.
    gone = _merge_same_dante(devices)
    if gone:
        answered = {d["id"] for d in gone.values() if not d.get("errors")}
        issues[:] = [i for i in issues if i.get("device") not in gone and not (
            i.get("device") in answered and "does not answer Dante control" in i["text"])]
        for key, device in list(by_name.items()):
            if device["id"] in gone:
                by_name[key] = gone[device["id"]]

    # Unica amplifiers that answered discovery but not Dante mDNS (for example, Dante on another
    # interface or VLAN, or a model without Dante).
    for ip, info in sorted(unica_found.items()):
        device_id = "amp-" + _slug(info.get("serial") or ip)
        mac = arp.get(ip)
        devices.append(_blank(device_id, "%s %s" % (info.get("model", "Unica"), ip),
                              "amplifier", ips=list(info["addresses"]),
                              macs=[mac] if mac else [],
                              manufacturer="Powersoft", model=info.get("model"), unica=info,
                              protocols=["Unica"]))
        _issue(issues, "info", "Unica at %s answered, but no Dante device has that address (Dante "
                               "port on another network?)" % ip, device=device_id)
    for device in devices:
        u = device["unica"]
        # HTTP 409 from a Unica means Dante Domain Manager has it locked.
        if u and u.get("state_error") and "409" in u["state_error"]:
            u["dmd"] = True

    by_mac = {}
    by_ip = {}

    def index(device):
        """Index a device by its MACs and IPs (the first device to claim one keeps it)."""
        for mac in device["macs"]:
            by_mac.setdefault(mac, device)
        for ip in device["ips"]:
            by_ip.setdefault(ip, device)

    for device in devices:
        index(device)
    ip_of_mac = {}
    for ip, mac in arp.items():
        ip_of_mac.setdefault(mac, ip)
    # Then the switches' and routers' ARP tables (SNMP): the addresses of devices this
    # computer has not talked to (another VLAN, across a router). This computer's own ARP cache
    # comes first.
    for sw in raw.get("switches") or []:
        for ip, mac in sorted((sw.get("arp") or {}).items()):
            ip_of_mac.setdefault(mac, ip)
    # Then the senders of PTP messages: a device on a VLAN where this computer has only a
    # link-local address (no ARP entry for it anywhere) still sends from its own address.
    clock_raw = raw.get("clock") or {}
    for mac, ip in [(c.get("mac"), c.get("ip")) for c in clock_raw.get("leaders") or []] + \
            [(m, (f or {}).get("ip")) for m, f in (clock_raw.get("followers") or {}).items()]:
        if mac and ip:
            ip_of_mac.setdefault(normalize_mac(mac), ip)

    # Milan / AVB entities ----------------------------------------------------------------
    by_entity = {}
    for e in raw.get("avb", {}).get("entities", []):
        mac = e.get("mac")
        info = {
            "entity_id": e["entity_id"], "entity_model_id": e.get("entity_model_id"),
            "interface": e.get("interface"), "mac": mac,
            "firmware": e.get("firmware_version"), "serial": e.get("serial_number"),
            "group": e.get("group_name"), "milan": e.get("milan"),
            "talker_streams": e.get("talker_streams", 0),
            "listener_streams": e.get("listener_streams", 0),
            "gptp_grandmaster": e.get("gptp_grandmaster"),
            "gptp_grandmaster_mac": e.get("gptp_grandmaster_mac"),
            "gptp_domain": e.get("gptp_domain"),
            "identify_control_index": e.get("identify_control_index"),
            "counters": _avb_counters(e.get("counters")),
            "link_delay_ns": e.get("link_delay_ns") or {},
            "as_path": e.get("as_path") or [],
        }
        protocol = "Milan" if e.get("milan") else "AVB"
        side = {0: "primary", 1: "secondary"}.get(e.get("interface_index"))
        seen = by_entity.get(e["entity_id"])
        if seen:
            if mac and side:
                seen.setdefault("mac_networks", {})[mac] = side
            # The same entity on another network interface: a Milan device's second
            # (redundant) interface. One device, with both MACs.
            seen["avb"].setdefault("interfaces", []).append(
                {"mac": mac, "interface": e.get("interface")})
            if mac and mac not in seen["macs"]:
                seen["macs"].append(mac)
                ip = ip_of_mac.get(mac)
                if ip and ip not in seen["ips"]:
                    seen["ips"].append(ip)
                index(seen)
            continue
        info["interfaces"] = [{"mac": mac, "interface": e.get("interface")}]
        device = by_mac.get(mac)
        if device:
            device["avb"] = info
            device["protocols"].append(protocol)
        else:
            name = e.get("entity_name") or "AVB %s" % e["entity_id"]
            device_id = "avb-" + _slug(e.get("entity_name") or e["entity_id"])
            while device_id in used_ids:
                device_id += "-2"
            used_ids.add(device_id)
            ip = ip_of_mac.get(mac)
            # Its manufacturer: as it reports itself, else the owner of its model ID's prefix
            # (the ID's first 3 bytes are the manufacturer's OUI), else its MAC's owner.
            model_oui = (e.get("entity_model_id") or "")[:6]
            maker = e.get("vendor_name") or (
                hosts.vendor(":".join(model_oui[i:i + 2] for i in (0, 2, 4)))
                if len(model_oui) == 6 and int(model_oui, 16) else None) or hosts.vendor(mac)
            device = _blank(device_id, name, "avb", macs=[mac] if mac else [],
                            ips=[ip] if ip else [], manufacturer=maker,
                            model=e.get("model_name"), avb=info,
                            protocols=[protocol], tx_count=info["talker_streams"],
                            rx_count=info["listener_streams"], errors=e.get("errors", []))
            devices.append(device)
            index(device)
        device["avb_rx"] = e.get("rx_streams", [])
        if mac and side:
            device.setdefault("mac_networks", {})[mac] = side
        by_entity[e["entity_id"]] = device
    for err in raw.get("avb", {}).get("errors", []):
        _issue(issues, "info", "Milan / AVB devices not searched: %s" % err)

    # gPTP: which grandmaster each AVB entity follows.
    gm_groups = {}
    for device in by_entity.values():
        info = device["avb"]
        if info["gptp_grandmaster"] and int(info["gptp_grandmaster"], 16):
            gm_groups.setdefault((info["gptp_domain"], info["gptp_grandmaster"]),
                                 []).append(device)
    switch_macs = {s.get("mac") for s in raw.get("switches", []) if s.get("mac")}
    gptp = []
    for (domain, gm), members in sorted(gm_groups.items(), key=lambda kv: -len(kv[1])):
        gm_mac = members[0]["avb"]["gptp_grandmaster_mac"]
        gm_device = by_mac.get(gm_mac)
        gptp.append({"domain": domain, "grandmaster": gm, "mac": gm_mac,
                     "device": gm_device["id"] if gm_device else None,
                     "is_switch": gm_mac in switch_macs,
                     "followers": [m["id"] for m in members]})
        for m in members:
            if not m["clock"]:
                m["clock"] = {"role": "leader" if m is gm_device else "follower",
                              "version": "gPTP", "domain": domain}
        if gm_device:
            gm_device["clock"] = {"role": "leader", "version": "gPTP", "domain": domain}
    # More than one grandmaster in a domain: the gPTP network is split.
    domains_seen = {}
    for g in gptp:
        domains_seen.setdefault(g["domain"], []).append(g)
    for domain, groups in domains_seen.items():
        if len(groups) > 1:
            _issue(issues, "error", "AVB devices follow %d gPTP grandmasters in domain %d: %s. "
                   "A non-AVB switch or link may be splitting gPTP" % (
                       len(groups), domain, "; ".join(
                           "%s (%d devices)" % (g["mac"] or g["grandmaster"],
                                                len(g["followers"]))
                           for g in groups)))

    # Every other device: any address in the ARP table or advertising over mDNS ----------
    own = {i["ip"]: i for i in raw.get("interfaces", [])}
    # This computer's other cards (not scanned): their addresses and MACs are this computer.
    own_elsewhere_ips = {i["ip"] for i in raw.get("own") or []} - set(own)
    own_elsewhere_macs = {i.get("mac") for i in raw.get("own") or [] if i["ip"] not in own}
    own_elsewhere_macs.discard(None)
    switch_ips = {s["ip"] for s in raw.get("switches", [])}
    # The switches read (SNMP or SSH), by every name and MAC they have: network equipment heard
    # or discovered again (LLDP, Netgear discovery) is one of these, not another switch.
    read_names = {(s.get("name") or "").lower() for s in raw.get("switches", [])} - {""}
    read_macs = {s.get("mac") for s in raw.get("switches", []) if s.get("mac")}
    dns = raw.get("names", {})  # reverse names by IP
    # Also by the names and MACs it has elsewhere: its DNS host name (Netgear discovery
    # reports the hostname, SSH and LLDP the system name), the MAC its address has in the ARP
    # cache, and the chassis MAC of an LLDP record for it.
    for s in raw.get("switches", []):
        # Read over SSH: the hostname in its running configuration (Netgear discovery's name).
        host = re.search(r'(?m)^\s*hostname\s+"?([^"\s]+)', s.get("running_config") or "")
        if host:
            read_names.add(host.group(1).lower())
    for ip in switch_ips:
        hosts_ = [h.get("host") for h in (raw.get("mdns_hosts") or {}).values()
                  if ip in (h.get("ips") or [])]
        for host in [dns.get(ip)] + hosts_:
            host = (host or "").lower()
            read_names |= {host, host.split(".")[0]} - {""}
        if raw.get("arp", {}).get(ip):
            read_macs.add(raw["arp"][ip])
    for heard in (raw.get("neighbors") or {}).values():
        heard_ips = set(heard.get("addresses") or []) | {heard.get("address")}
        if heard_ips & switch_ips or (heard.get("name") or "").lower() in read_names:
            if heard.get("chassis_mac"):
                read_macs.add(heard["chassis_mac"])
            if heard.get("hostname"):  # (its CDP name: what Netgear discovery reports too)
                read_names.add(heard["hostname"].lower())
    mdns_by_ip = {}
    for h in raw.get("mdns_hosts", {}).values():
        for ip in h["ips"]:
            mdns_by_ip.setdefault(ip, h)
    # This computer: one entry per card scanned (each placed where its card is plugged in),
    # with every address that card has; the first card's is "self" (the app's own).
    cards = {}
    for i in raw.get("interfaces") or []:
        cards.setdefault(i.get("name") or i["ip"], []).append(i)
    for n, (card, entries) in enumerate(cards.items()):
        ips = [e["ip"] for e in entries if e["ip"] not in by_ip]
        if not ips:
            continue
        label = entries[0]["ip"] if card.startswith("\\") else card  # (Windows: a device path)
        me = _blank("self" if n == 0 else "self-" + _slug(card),
                    "This computer (%s)" % label if len(cards) > 1 else "This computer", "self",
                    ips=ips, macs=list(dict.fromkeys(e["mac"] for e in entries if e.get("mac"))),
                    host=dns.get(ips[0]), manufacturer=hosts.vendor(entries[0].get("mac")),
                    services=(mdns_by_ip.get(ips[0]) or {}).get("services") or [])
        me["card"] = card
        devices.append(me)
        index(me)
    candidates = set(arp) | set(mdns_by_ip) | set(raw.get("upnp", {}))
    for ip in sorted(candidates, key=lambda a: tuple(int(p) for p in a.split("."))):
        if ip in by_ip or ip in switch_ips:
            if ip in by_ip and ip in mdns_by_ip:
                by_ip[ip]["services"] = mdns_by_ip[ip]["services"]
            continue
        mac = arp.get(ip) or (own[ip]["mac"] if ip in own else None)
        if mac and mac in by_mac:
            known = by_mac[mac]
            if not known.get("ips") and known["kind"] != "self":
                # A device found without an address (a Milan / AVB device, over AVDECC): its
                # address from the ARP cache (an LA12X answers at one, for its control).
                known["ips"] = [ip]
                by_ip[ip] = known
                if ip in mdns_by_ip and not known.get("services"):
                    known["services"] = mdns_by_ip[ip]["services"]
            continue
        if ip in own_elsewhere_ips or (mac and mac in own_elsewhere_macs):
            continue  # this computer, on a card not scanned
        h = mdns_by_ip.get(ip)
        upnp = raw.get("upnp", {}).get(ip, {})
        txt = (h or {}).get("txt", {})
        # Every name it uses, tagged with its source; naming.best chooses one.
        called = [("friendly", txt.get("fn")), ("friendly", txt.get("n")),
                  ("upnp", upnp.get("friendly"))]
        called += [("instance", n) for n in (h["names"] if h else [])]
        called += [("netbios", raw.get("netbios", {}).get(ip)), ("host", h and h["host"]),
                   ("dns", dns.get(ip))]
        name = naming.best(called)
        txt = (h or {}).get("txt", {})
        maker = upnp.get("manufacturer") or txt.get("usb_mfg") or txt.get("manufacturer") or \
            hosts.vendor(mac)
        if not name:  # it reports no name: use its manufacturer (from its MAC) and address
            name = unnamed(maker, ip)
        model = upnp.get("model") or txt.get("md") or txt.get("am") or txt.get("model") or \
            txt.get("usb_mdl") or txt.get("ty") or txt.get("product")
        device = _blank("host-" + _slug(ip), name, "other",
                        ips=[ip], macs=[mac] if mac else [],
                        host=(h["host"] if h else dns.get(ip)), manufacturer=maker, model=model,
                        services=h["services"] if h else [])
        devices.append(device)
        index(device)

    # Network equipment that identified itself without SNMP (gear.py) --------------------
    def gear_device(ip, mac, name, maker=None, model=None):
        """The device at `ip` (or with `mac`), created if the map has none; None for a managed
        switch (read over SNMP, so already on the map as a switch)."""
        if ip in switch_ips or (not ip and same_switch_mac(mac, read_macs)):
            return None
        device = by_ip.get(ip) or by_mac.get(mac)
        if device is not None and device["kind"] == "self":
            return None  # this computer itself: never treated as network equipment
        if device is None:
            device = _blank("host-" + _slug(ip or mac or name), name or ip or mac, "other",
                            ips=[ip] if ip else [], macs=[mac] if mac else [],
                            manufacturer=maker, model=model)
            devices.append(device)
            index(device)
        return device

    def named_by(device, name, maker, model, how, own=False):
        """Apply what a network device reports about itself to its map device: its own name where
        the map had only an address (`own`: always, for the system name a switch announces over
        LLDP / CDP, ahead of a DNS or DHCP host name), and its manufacturer and model."""
        if device["kind"] not in ("other", "network"):
            return
        ips = device.get("ips") or []
        if name and (own or not device["name"] or any(ip in device["name"] for ip in ips) or
                     naming.is_id(device["name"])):
            device["name"] = name
        if model and not device.get("model"):
            device["model"] = model
        if maker:
            device["manufacturer"] = maker
        device["found_by"] = how

    # Addresses this computer actually reached a device at (ARP, mDNS): a factory default
    # address that Netgear discovery or LLDP only reports is not in use.
    in_use = set(arp) | set(mdns_by_ip)

    def absorb(device, twin):
        """Merge `twin` (another map entry for the same switch: found by Netgear discovery, by
        its address, …) into `device`. A factory default address of the twin's (Netgear's OOB
        address) is kept only when a device was found at it or it is the only one."""
        if twin is device or twin not in devices:
            return
        devices.remove(twin)
        for mac in twin["macs"]:
            if mac not in device["macs"]:
                device["macs"].append(mac)
            by_mac[mac] = device
        for ip in twin["ips"]:
            by_ip[ip] = device  # (every address of the twin now finds this device)
            if ip not in device["ips"] and (ip not in gear.FACTORY_ADDRESSES or
                                            ip in in_use or not device["ips"]):
                device["ips"].append(ip)
        for key in ("model", "firmware", "manufacturer", "host"):
            device[key] = device.get(key) or twin.get(key)

    for ip, info in (raw.get("gear") or {}).items():  # Netgear NSDP, Ubiquiti discovery
        if ip in switch_ips or same_switch_mac(info.get("mac"), read_macs) or \
                (info.get("name") or "").lower() in read_names:
            continue  # a switch read over SNMP or SSH: already on the map
        device = gear_device(ip, info.get("mac"), info.get("name") or info.get("model"),
                             info.get("maker"), info.get("model"))
        if device:
            named_by(device, info.get("name"), info.get("maker"), info.get("model"),
                     info.get("source"))
            device["firmware"] = device.get("firmware") or info.get("firmware")
            if info.get("source") == "Netgear NSDP":
                device["gear_role"] = "Switch"  # (only Netgear switches answer it)
    # What devices other than switches said of themselves over SNMP (asked in the switch
    # search): their description, and their name where nothing else named them.
    for ip, info in (raw.get("snmp_system") or {}).items():
        device = by_ip.get(ip)
        if device is None:
            continue
        device["snmp"] = info
        product = gear.from_description(info.get("descr"))
        if product:  # (a UniFi device: its maker and model, where discovery did not reach it)
            named_by(device, None, product["maker"], product["model"], "SNMP")
            device["firmware"] = device.get("firmware") or product["firmware"]
            device["gear_role"] = device.get("gear_role") or product["role"]
        name = str(info.get("name") or "").strip()
        if name and name.lower() not in ("localhost", "(none)", "none") and \
                unresolved(device):
            device["snmp_name"] = name
            device["name"] = name
    for ip, info in (raw.get("web") or {}).items():  # web page titles, SSH greetings
        device = by_ip.get(ip)
        if device and device["kind"] in ("other", "network"):
            device["web"] = info
            if info.get("artist_controller"):  # (a Riedel Artist frame's controller)
                device["model"] = "Artist controller"
                device["role"] = "Intercom"
                if device["name"].startswith("Riedel ("):  # (not named by anything else)
                    device["name"] = "Artist controller (%s)" % ip
    # A frame's two controllers: Primary (the lower address) and Redundant.
    controllers = sorted((d for d in devices if d.get("model") == "Artist controller"),
                         key=lambda d: [int(p) if p.isdigit() else 0 for p in
                                        str((d.get("ips") or [""])[0]).split(".")])
    if len(controllers) == 2:
        for d, which in zip(controllers, ("Primary", "Redundant")):
            d["controller"] = which
            if d["name"].startswith("Artist controller ("):
                d["name"] = "Artist controller (%s)" % which
    me = next((d for d in devices if d["kind"] == "self"), None)
    card_macs = {i.get("name"): (i.get("mac") or "").lower()
                 for i in raw.get("interfaces") or [] if i.get("name")}
    read_addresses = set()  # addresses a switch read over SNMP or SSH announced
    # This computer found again as another device (#93): its card's MAC in a switch's tables,
    # an address it has (or had, on another card): one of its cards, not a device of its own.
    mine_by_mac = {card_macs.get(d.get("card")): d for d in devices
                   if d["kind"] == "self" and card_macs.get(d.get("card"))}
    own_ips = set(own) | own_elsewhere_ips
    for d in [d for d in devices if d["kind"] == "other"]:
        mine = next((mine_by_mac[str(m).lower()] for m in d.get("macs") or []
                     if str(m).lower() in mine_by_mac), None)
        if mine is None and set(d.get("ips") or []) & own_ips:
            mine = next((x for x in devices if x["kind"] == "self" and
                         set(x.get("ips") or []) & set(d["ips"])), me)
        if mine is not None:
            absorb(mine, d)
    heard_on = {}  # card -> the map id of the switch heard on it
    for card, heard in sorted((raw.get("neighbors") or {}).items()):  # LLDP / CDP
        addresses = heard.get("addresses") or ([heard["address"]] if heard.get("address")
                                               else [])
        # The address this computer can reach first, then a 10.x address, then any but a factory
        # default or link-local one: the switch's map entry is the same whichever of its
        # addresses was announced first.
        addresses = sorted(addresses, key=lambda a: (nets.off_subnet([a]) is not None,) +
                           gear.address_rank(a))
        # A factory default (Netgear's 192.168.0.239 on the OOB port, 169.254.100.100) is left
        # out when the switch has another address, unless a device was found at it: shown only
        # when it is the one in use.
        addresses = [a for a in addresses
                     if a not in gear.FACTORY_ADDRESSES or a in in_use] or addresses
        ip = addresses[0] if addresses else None
        name = heard.get("name") or ip
        port = heard.get("port_descr") or heard.get("port")
        # The "This computer" of the card that heard it (else the first).
        mine = next((d for d in devices if d["kind"] == "self" and d.get("card") == card), me)
        if mine is not None:
            mine.setdefault("uplinks", []).append(
                {"card": card, "switch": name, "port": port, "protocol": heard["protocol"]})
        model = heard.get("platform") or (heard.get("descr") or "").split(",")[0][:60] or None
        chassis = heard.get("chassis_mac")
        if any(a in switch_ips for a in addresses) or same_switch_mac(chassis, read_macs) or \
                (heard.get("name") or "").lower() in read_names or \
                (heard.get("hostname") or "").lower() in read_names or \
                heard_from_read_switch(card_macs.get(card), heard, raw.get("switches") or []):
            # Read over SNMP or SSH: already on the map as a managed switch. The addresses it
            # announced are its own (its OOB port's too).
            read_addresses.update(list(heard.get("addresses") or []) + [heard.get("address")] +
                                  list(heard.get("cdp_addresses") or []))
            if mine is not None:
                _heard_port(mine, card_macs.get(card), heard, addresses, chassis,
                            raw.get("switches") or [])
            continue
        device = gear_device(ip, chassis, name, model=model)
        if device is None:
            continue
        if chassis:  # (the same switch heard on another card, or found by Netgear discovery)
            if by_mac.get(chassis) not in (None, device) and \
                    by_mac[chassis]["kind"] in ("other", "network"):
                absorb(device, by_mac[chassis])
            if chassis not in device["macs"]:
                device["macs"].append(chassis)
            by_mac[chassis] = device
        # Every management address it announced is this switch (one per VLAN): a device the
        # map made for another of them (from mDNS or the ARP cache) is the same switch.
        for other in addresses:
            if other in device["ips"]:
                continue
            twin = by_ip.get(other)
            if twin is not None and twin is not device and twin["kind"] in ("other", "network"):
                devices.remove(twin)
                for mac in twin["macs"]:
                    if mac not in device["macs"]:
                        device["macs"].append(mac)
                    by_mac[mac] = device
            by_ip[other] = device
            if other not in gear.FACTORY_ADDRESSES or other in in_use or not device["ips"]:
                device["ips"].append(other)  # (a factory default address: only when in use)
        device["mgmt_vlan"] = heard.get("mgmt_vlan")
        named_by(device, heard.get("name"), None, model, heard["protocol"], own=True)
        device["gear_role"] = device.get("gear_role") or "Switch"
        device["descr"] = heard.get("descr")
        if mine is not None and not mine["attachments"]:
            mine["behind"] = device["id"]  # this computer: under the switch it is plugged into
        heard_on[card] = device["id"]
        if ip:
            # (out of reach only when none of the switch's addresses is reachable)
            off = nets.off_subnet(list(device["ips"]) + addresses)
            if off:  # heard, but out of reach: SNMP to it goes nowhere
                note = NETGEAR_DEFAULTS.get(ip, "")
                _issue(issues, "warning", "%s: management address %s%s is not on this "
                       "computer's subnet (%s), so its ports cannot be read. Give the switch an "
                       "address on that subnet, or give this computer one on the switch's"
                       % (name, ip, note, off), device=device["id"])
    # A VLAN interface (vlan5 on en16) hears no LLDP of its own: it is on the switch its
    # physical card heard, the card with the same MAC.
    for mine in [d for d in devices if d["kind"] == "self" and d.get("card") not in heard_on
                 and not d["attachments"] and not d.get("behind")]:
        mac = card_macs.get(mine.get("card"))
        twin = next((card for card in heard_on if mac and card_macs.get(card) == mac), None)
        if twin is not None:
            mine["behind"] = heard_on[twin]
            continue
        # (its physical card on a read switch's port: on that port too)
        placed = next((d for d in devices if d is not mine and d["kind"] == "self" and
                       d["attachments"] and mac and card_macs.get(d.get("card")) == mac), None)
        if placed is not None:
            mine["attachments"] = [dict(a) for a in placed["attachments"]]
    # Every device reached through a card is behind the switch that card is connected to: a
    # device on no switch read over SNMP goes under it (by its card's subnet; a link-local or
    # other address, when only one card heard a switch). A card on a read switch's port whose
    # tables do not list the device (an LS10's lists only its LLDP neighbors): on that switch,
    # its port unknown.
    reached = dict(heard_on)  # card -> the map id of the switch heard on it, or "sw:<id>"
    for mine in devices:
        if mine["kind"] == "self" and mine.get("card") and mine.get("card") not in reached:
            on = {a["switch"] for a in mine["attachments"] if a.get("switch")}
            if len(on) == 1:
                reached[mine["card"]] = "sw:" + on.pop()
    if reached:
        heard_on = reached
        _card_subnets(raw, devices)  # (each device's card, where it is known)
        card_nets = {}  # card -> its subnets (a card can have more than one address)
        for i in raw.get("interfaces") or []:
            try:
                card_nets.setdefault(i["name"], []).append(ipaddress.ip_network(
                    "%s/%s" % (i["ip"], i.get("netmask") or "24"), strict=False))
            except (KeyError, ValueError):
                continue
        for d in devices:
            if d["kind"] in ("self", "network") or d["attachments"] or d.get("behind") or \
                    d["id"] in heard_on.values():
                continue
            addrs = []
            for ip in d.get("ips") or []:
                try:
                    addrs.append(ipaddress.ip_address(ip))
                except ValueError:
                    continue
            # The cards the device can be on: the one its ARP entry is on, else every card with
            # its subnet. Behind the switch heard only when every such card heard it (a card
            # on the same subnet that heard nothing can be a separate network).
            via = [d["via"]] if d.get("via") else \
                [card for card, nets_ in card_nets.items()
                 if any(a in net for a in addrs for net in nets_)]
            on = {heard_on[card] for card in via if card in heard_on}
            if via and not all(card in heard_on for card in via):
                on = set()
            if not on and len(heard_on) == 1 and not via and not any(
                    a in net for a in addrs for nets_ in card_nets.values() for net in nets_):
                on = set(heard_on.values())
            if len(on) == 1:
                target = on.pop()
                if target.startswith("sw:"):
                    # (kept for the end: a read switch's LLDP table or the clock's path may
                    # place it exactly first)
                    d["card_switch"] = target[3:]
                else:
                    d["behind"] = target

    # Clock -------------------------------------------------------------------------------
    clock = raw.get("clock", {}) or {}
    leaders = clock.get("leaders", [])
    for leader in leaders:
        # (by the address the packet came from first: a PTPv2 clock identity's MAC can be a
        # sibling port's, on another VLAN, as on an intercom station's AES67 port)
        device = by_ip.get(leader.get("ip")) or by_mac.get(leader.get("mac"))
        mac = normalize_mac(leader.get("mac") or "")
        if device is None and mac and not same_switch_mac(mac, read_macs):
            # A clock leader heard and known from nothing else (on a cable through no switch
            # read, a VLAN with no other answer): on the map all the same.
            ip = leader.get("ip")
            label = hosts.vendor(mac)
            device = _blank("mac-" + mac.replace(":", ""), unnamed(label, ip, mac), "other",
                            macs=[mac], ips=[ip] if ip else [], manufacturer=label)
            device["found_by"] = "PTP clock"
            devices.append(device)
            index(device)
        if device:
            leader["device"] = device["id"]
            # A clock that names another clock as its grandmaster passes on that clock's time:
            # it follows it (a boundary clock, or a device relaying the time to its own side).
            gm = leader.get("grandmaster")
            relays = bool(gm and leader.get("mac") and gm.lower() != leader["mac"].lower()
                          and not leader.get("boundary"))
            device["clock"] = {"role": "follower" if relays else "leader",
                               "version": leader["version"], "domain": leader["domain"],
                               "boundary": leader.get("boundary")}
            if relays:
                device["clock"]["relays"] = gm
    for mac, info in (clock.get("followers") or {}).items():
        device = by_mac.get(mac) or by_ip.get(info.get("ip"))
        if device and not device["clock"]:
            device["clock"] = {"role": "follower", "version": info["version"],
                               "domain": info["domain"]}
    _path_issues(raw.get("path_check") or {}, devices, issues)
    if clock.get("error"):
        _issue(issues, "info", "Clock leader not detected: %s. Run as root / administrator to "
               "receive PTP" % clock["error"])
    elif not leaders and any(d["dante"] for d in devices):
        _issue(issues, "warning", "No PTP clock leader detected")

    # Sample rates: name the devices that differ from the most common one.
    rates = {}
    for device in devices:
        if device["sample_rate"]:
            rates.setdefault(device["sample_rate"], []).append(device["name"])
    if len(rates) > 1:
        common = max(rates, key=lambda r: len(rates[r]))
        for rate, names in rates.items():
            if rate != common:
                _issue(issues, "warning", "%s at %d Hz; all other devices at %d Hz"
                       % (few(names), rate, common))

    # Switches and links ------------------------------------------------------------------
    # An answer at an address a read switch announced, from a MAC in the switch's own block
    # (its OOB port): the switch itself, not a device of its own.
    read_addresses.discard(None)
    devices[:] = [d for d in devices if not (
        d["kind"] in ("other", "network") and d.get("ips") and
        set(d["ips"]) <= read_addresses and
        all(same_switch_mac(m, read_macs) for m in d.get("macs") or []))]
    switches = []
    for s in raw.get("switches", []):
        switches.append({
            "id": "sw-" + _slug(s["ip"]),
            "ip": s["ip"],
            "name": s["name"],
            "descr": s["descr"],
            "mac": s.get("mac"),
            "ports": {str(k): dict(v, ifname=v.get("name"), name=port_label(v.get("name"), k))
                      for k, v in sorted(s["ports"].items(), key=lambda kv: int(kv[0]))},
            "info": s.get("info") or {},
            "vlans": s.get("vlans") or {},
            "igmp": s.get("igmp"),
            "poe": s.get("poe"),
            "health": s.get("health") or {},
            # Read over SSH / Telnet: its running configuration (passwords left out).
            "read_over": s.get("read_over") or (
                "command line" if s.get("cli_user") else "SNMP"),
            "running_config": hide_passwords(s.get("running_config") or ""),
            "_raw": s,
        })
    shown_ips = {ip for d in devices for ip in d.get("ips") or []} | switch_ips
    for host, error in raw.get("switch_errors", {}).items():
        if host in gear.FACTORY_ADDRESSES and host not in shown_ips:
            continue  # a factory default address not in use (Netgear's OOB port)
        if host in read_addresses:
            continue  # another address of a switch read at its management address
        if str(error).startswith("HTTP API"):  # (an L-Acoustics LS10: no SNMP)
            _issue(issues, "warning", "Switch %s: %s" % (host, error))
            continue
        _issue(issues, "warning", "Switch %s did not answer SNMP: %s" % (host, error))
    for sw in switches:
        _check_health(sw, issues)
        if sw.get("read_over") == "HTTP API":
            from . import lacoustics
            for severity, text in lacoustics.port_problems(sw):
                _issue(issues, severity, text, switch=sw["id"])

    def find_switch(neighbor):
        """The switch an LLDP neighbor is, by chassis MAC, system name or address."""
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
        """One link per pair of switches; LLDP takes precedence over an inference from the MAC
        tables."""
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
                # The other end: the port on which `other` sees this switch, preferring
                # the one whose name matches the port LLDP reported.
                other_if = None
                for m in other["_raw"]["lldp"]:
                    if find_switch(m) is sw:
                        other_if = m["local_if"]
                        if n.get("port") and other["ports"].get(str(other_if), {}).get(
                                "ifname") == n["port"]:
                            break
                add_link(sw, n["local_if"], other, other_if, "lldp")
            else:
                device = by_mac.get(normalize_mac(n.get("chassis") or ""))
                if not device:
                    for addr in n.get("addresses", []):
                        device = device or by_ip.get(addr)
                if device:
                    direct.setdefault(device["id"], []).append((sw, n["local_if"]))
                    # Its name from LLDP, when nothing else named it (an RTS unit's control
                    # port, known only by its address: its unit's name or host name).
                    name = (n.get("sys_name") or "").strip()
                    if name and unresolved(device):
                        device["lldp_name"] = name
                        device["name"] = name
    # Without LLDP: a port on which this switch has learned another switch's MAC leads to it. A
    # port can lead to several (in a chain FOH -> STAGE -> MON, FOH learns both on its uplink):
    # it is cabled to the nearest, which has the others on ports facing away from this switch.
    guessed = set()  # (the links below that are a guess)
    for sw in switches:
        behind = {}  # port -> switches learned on it
        for other in switches:
            if other is not sw and other["mac"]:
                port = sw["_raw"]["fdb"].get(other["mac"])
                if port is not None:
                    behind.setdefault(port, []).append(other)
        for port, others in sorted(behind.items()):
            if port in uplinks[sw["id"]]:
                continue

            def toward_sw(candidate):
                """The port on `candidate` that leads back to sw."""
                return candidate["_raw"]["fdb"].get(sw["mac"]) if sw["mac"] else None

            # The nearest is the one that sees each of the others on a port other than its
            # port back to sw (so they are beyond it, not between).
            nearest = [c for c in others
                       if all(d is c or toward_sw(c) is None or
                              c["_raw"]["fdb"].get(d["mac"]) != toward_sw(c) for d in others)]
            other = nearest[0] if len(nearest) == 1 else others[0]
            uplinks[sw["id"]][port] = other["id"]
            key = tuple(sorted((sw["id"], other["id"])))
            if key not in links and len(nearest) != 1:
                guessed.add(key)
            add_link(sw, port, other, toward_sw(other), "fdb")

    # Two switches on one port: a port is cabled to one switch, so one of the links is wrong
    # (a stale entry in a MAC table: a switch learned on a port it is no longer on). Kept: an
    # LLDP link, else the nearest (it sees the others beyond it, on another port than its port
    # back), else the one whose far switch sees, on its port back, what this switch has on its
    # other ports (its devices are behind that port), else one not guessed.

    def support(sw, port, other):
        """How many of the MACs `sw` learned on its other ports `other` learned on its port
        back to `sw`."""
        back = other["_raw"]["fdb"].get(sw["mac"]) if sw["mac"] else None
        if back is None:
            return 0
        seen = other["_raw"]["fdb"]
        return sum(1 for mac, p in sw["_raw"]["fdb"].items() if p != port and
                   seen.get(mac) == back)

    by_switch_id = {sw["id"]: sw for sw in switches}
    on_port = {}
    for key, link in links.items():
        for end, far in ((link["a"], link["b"]), (link["b"], link["a"])):
            if end["if"] is not None:
                on_port.setdefault((end["switch"], end["if"]), []).append((key, far["switch"]))
    for (switch_id, port), found in sorted(on_port.items()):
        found = [(key, far) for key, far in found if key in links]
        if len(found) < 2:
            continue
        sw = by_switch_id[switch_id]
        rivals = [by_switch_id[far] for _, far in found]

        def between(other, sw=sw, rivals=rivals):
            """How many of the other switches on the port `other` sees on a port other than
            its port back to `sw` (they are beyond it: it is the one cabled to `sw`)."""
            fdb = other["_raw"]["fdb"]
            back = fdb.get(sw["mac"]) if sw["mac"] else None
            return sum(1 for r in rivals if r is not other and r["mac"] and
                       fdb.get(r["mac"]) is not None and fdb.get(r["mac"]) != back)
        ranked = sorted(found, key=lambda kf: (
            links[kf[0]]["source"] != "lldp", -between(by_switch_id[kf[1]]),
            -support(sw, port, by_switch_id[kf[1]]), kf[0] in guessed))
        for key, far in ranked[1:]:
            if links[key]["source"] == "lldp":
                continue
            link = links.pop(key)
            for end, other in ((link["a"], link["b"]), (link["b"], link["a"])):
                if uplinks[end["switch"]].get(end["if"]) == other["switch"]:
                    del uplinks[end["switch"]][end["if"]]

    # A link with one end's port unknown (that switch has not learned the other's MAC): the
    # port on which it learned most of what the other switch has behind its own end, when no
    # other link uses it (an uplink, so its MACs are not taken for devices on it).
    taken = {(end["switch"], end["if"]) for link in links.values()
             for end in (link["a"], link["b"]) if end["if"] is not None}
    for link in links.values():
        for end, far in ((link["a"], link["b"]), (link["b"], link["a"])):
            if end["if"] is not None or far["if"] is None:
                continue
            sw, other = by_switch_id[end["switch"]], by_switch_id[far["switch"]]
            votes = {}
            for mac, port in other["_raw"]["fdb"].items():
                mine = sw["_raw"]["fdb"].get(mac)
                if port != far["if"] and mine is not None:
                    votes[mine] = votes.get(mine, 0) + 1
            if not votes:
                continue
            port = max(votes, key=votes.get)
            if (sw["id"], port) in taken:
                continue
            taken.add((sw["id"], port))
            info = sw["ports"].get(str(port), {})
            end["if"], end["port"] = port, info.get("name")
            if info.get("speed"):
                link["speed"] = min(x for x in (link["speed"], info["speed"]) if x)
            uplinks[sw["id"]][port] = other["id"]

    # Switches read without a MAC address table (a GigaCore): what a neighbor learns on its
    # port facing one is behind it (or beyond it, where the next switch's table places it).
    blind = {sw["id"]: sw for sw in switches if not sw["_raw"]["fdb"]}

    def toward_blind(sw, port):
        """The switch without a MAC table that `sw`'s `port` leads to, or None."""
        return blind.get(uplinks[sw["id"]].get(port))

    # A neighbor in a switch's LLDP table that is a device already on the map, announced with
    # another of its MACs (an L-Acoustics amp's built-in switch port, next to its own MAC):
    # that MAC is the device's, by the address it announced or by its MAC block.
    for sw in switches:
        for n in sw["_raw"]["lldp"]:
            mac = normalize_mac(n.get("chassis") or "")
            if not mac or mac in by_mac or find_switch(n):
                continue
            owner = next((by_ip[a] for a in n.get("addresses") or [] if a in by_ip), None)
            near = None
            if owner is None:
                owner, near = _nearest_mac_owner(mac, devices)
            if owner is not None and owner["kind"] != "self":
                owner["macs"].append(mac)
                by_mac[mac] = owner
                side = (owner.get("mac_networks") or {}).get(near)
                if side:  # (next to its secondary interface's MAC: on the secondary)
                    owner["mac_networks"][mac] = side

    # What the switches' LLDP tables say of neighbors the map does not know yet (a device on
    # a VLAN this computer has no address on: its name and management address, by its MAC).
    lldp_of = {}
    for sw in switches:
        for n in sw["_raw"]["lldp"]:
            mac = normalize_mac(n.get("chassis") or "")
            if mac and mac not in by_mac and not find_switch(n):
                lldp_of.setdefault(mac, n)

    # MACs that the switches learned on edge ports and that nothing else accounts for.
    known_macs = set(by_mac) | {sw["mac"] for sw in switches if sw["mac"]}
    mine_macs = {m for m in list(card_macs.values()) + list(own_elsewhere_macs) if m}
    for sw in switches:
        for mac, port in sorted(sw["_raw"]["fdb"].items()):
            # Skip uplinks (those MACs are behind another switch) and multicast MACs.
            if (port in uplinks[sw["id"]] and not toward_blind(sw, port)) or \
                    mac in known_macs or int(mac[:2], 16) & 1 or \
                    _virtual_port(sw, port) or ip_of_mac.get(mac) in switch_ips or \
                    same_switch_mac(mac, read_macs):  # (another of a switch's own MACs)
                continue  # (a switch's own VLAN interface: the switch itself)
            if mac in mine_macs or ip_of_mac.get(mac) in own_ips:
                continue  # (#93: this computer, on a card it has: not a device of its own)
            known_macs.add(mac)
            heard = lldp_of.get(mac) or {}
            ip = ip_of_mac.get(mac) or next(iter(heard.get("addresses") or []), None)
            label = hosts.vendor(mac)
            device = _blank("mac-" + mac.replace(":", ""),
                            (heard.get("sys_name") or "").strip() or dns.get(ip) or
                            unnamed(label, ip, mac), "other",
                            macs=[mac], ips=[ip] if ip else [], manufacturer=label)
            if heard:
                device["found_by"] = "LLDP (%s)" % sw["name"]
                device["lldp_port"] = heard.get("port") or None
            devices.append(device)
            index(device)

    _same_by_mac_suffix(devices)
    _drop_foreign_mdns(raw, devices)

    # Devices onto switch ports ------------------------------------------------------------
    for device in devices:
        # Its location: reported directly by LLDP; else every switch port (not an uplink) whose
        # MAC table has one of its MACs. A device with two network ports can be in two places.
        spots = list(direct.get(device["id"], []))
        if not spots:
            for mac in device["macs"]:
                for sw in switches:
                    port = sw["_raw"]["fdb"].get(mac)
                    if port is not None and port not in uplinks[sw["id"]] and \
                            not _virtual_port(sw, port):
                        spots.append((sw, port, mac))
        if not spots:  # (port unknown: on a switch without a MAC table, by its neighbor's)
            for mac in device["macs"]:
                for sw in switches:
                    port = sw["_raw"]["fdb"].get(mac)
                    there = toward_blind(sw, port) if port is not None else None
                    if there is not None and there is not sw and \
                            not any(s[0] is there for s in spots):
                        # (with the VLAN the neighbor learned it on, where it says)
                        spots.append((there, None, mac,
                                      (sw["_raw"].get("fdb_vlan") or {}).get(mac)))
        seen = set()
        for spot in spots:
            sw, port = spot[0], spot[1]
            mac = spot[2] if len(spot) > 2 else None
            if (sw["id"], port) in seen:
                continue
            seen.add((sw["id"], port))
            info = sw["ports"].get(str(port), {}) if port is not None else {}
            device["attachments"].append({
                "switch": sw["id"], "if": port,
                "port": info.get("name") or (str(port) if port is not None else "Port unknown"),
                "speed": info.get("speed"), "up": info.get("up"),
                "in_errors": info.get("in_errors"), "mac": mac,
                "network": (nets.of(ip_of_mac.get(mac)) or
                            (device.get("mac_networks") or {}).get(mac)) if mac else None,
            })
            if port is None and len(spot) > 3 and spot[3]:
                device["attachments"][-1]["learned_vlan"] = spot[3]
            if device["kind"] in ("other", "self"):
                continue
            if info.get("speed") and info["speed"] < GIGABIT:
                _issue(issues, "warning", "%s is on a %d Mb/s port (%s %s). Dante needs gigabit, "
                                          "especially the clock leader"
                       % (device["name"], info["speed"], sw["name"], info.get("name") or port),
                       device=device["id"])
            if info.get("in_errors"):
                _issue(issues, "warning", "%s %s: input errors (cable fault?)"
                       % (sw["name"], info.get("name") or port),
                       device=device["id"], counter={
                           "key": "%s:%s:in_errors" % (sw["id"], port),
                           "value": info["in_errors"]})
    _attach_lacoustics(raw, devices, by_ip, by_mac)
    _networks(nets, switches, links, devices, issues)
    _check_switch_config(switches, links, uplinks, devices, issues)
    _crowded_ports(switches, devices, issues)
    _dante_status(devices, raw, issues)
    for link in links.values():
        if link["speed"] and link["speed"] < GIGABIT:
            _issue(issues, "warning", "Switch link %s ↔ %s runs at %d Mb/s"
                   % (by_id_name(switches, link["a"]["switch"]),
                      by_id_name(switches, link["b"]["switch"]), link["speed"]))
    if switches:
        unplaced = [d["name"] for d in devices
                    if not d["attachments"] and d["kind"] not in ("other", "self")]
        if unplaced:
            _issue(issues, "info", "Not on any switch port: %s (behind an unmanaged switch, or "
                                   "MAC unknown)" % few(unplaced))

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
            # A flow is multicast if any of its channels is; its severity is its worst channel's.
            if ch["transport"] == "multicast" or flow["transport"] is None:
                flow["transport"] = ch["transport"] or flow["transport"]
            rank = {"ok": 0, "none": 0, "progress": 1, "warning": 2, "error": 3}
            if rank.get(ch["severity"], 2) > rank.get(flow["severity"], 0):
                flow["severity"] = ch["severity"]
            if ch["severity"] == "error":
                _issue(issues, "error", "%s %s ← %s@%s: %s"
                       % (device["name"], ch["name"], ch["tx_channel"], ch["tx_device"],
                          ch["status_text"]), device=device["id"])
    # A transmitter with many unicast receivers sends the same audio many times.
    fanout = {}
    for flow in flows.values():
        if flow["transport"] == "unicast":
            fanout.setdefault(flow["tx"], []).append(flow["rx_name"])
    for tx_id, receivers in fanout.items():
        if len(receivers) > UNICAST_FANOUT_WARNING:
            _issue(issues, "info", "%s sends %d unicast flows (%s). One multicast flow would "
                   "serve all of them" % (by_id_name(devices, tx_id) or tx_id, len(receivers),
                                          few(receivers)),
                   device=tx_id)

    # AVB stream connections ---------------------------------------------------------------
    for device in by_entity.values():
        for rx in device.get("avb_rx", []):
            if not rx["talker"]:
                continue
            tx = by_entity.get(rx["talker"])
            tx_id = tx["id"] if tx else "missing-" + rx["talker"]
            flow = flows.setdefault((tx_id, device["id"]), {
                "tx": tx_id, "tx_name": tx["name"] if tx else "AVB " + rx["talker"],
                "rx": device["id"], "rx_name": device["name"],
                "channels": [], "transport": "avb", "severity": "ok",
            })
            status = "Connected" if rx["connected"] else "Bound, not connected"
            flow["channels"].append({"rx": "Stream in %d" % rx["listener_unique_id"],
                                     "rx_number": rx["listener_unique_id"],
                                     "tx": "Stream out %d" % rx["talker_unique_id"],
                                     "status": status,
                                     "severity": "ok" if rx["connected"] else "warning"})
            if not rx["connected"]:
                flow["severity"] = "warning"
            if not tx:
                _issue(issues, "warning", "%s Stream in %d is bound to an AVB talker that "
                       "is not on the network (%s)"
                       % (device["name"], rx["listener_unique_id"], rx["talker"]),
                       device=device["id"])
        device.pop("avb_rx", None)

    # AVB switches from the clock's path (Milan GET_AS_PATH): each switch the clock passes
    # through to a device, by its clock identity (usually its MAC with ff:fe in the middle).
    # The last one before a device is the switch it is connected to; one not read over SNMP
    # is added to the map, with the devices behind it placed under it.
    managed_macs = {(s.get("mac") or "").lower() for s in raw.get("switches", [])}
    own_macs = {m for d in devices if d.get("avb") for m in d["macs"]}
    paths = []
    for device in [d for d in devices if (d.get("avb") or {}).get("as_path")]:
        bridges = [c for c in device["avb"]["as_path"]
                   if (_clock_mac(c) or c) not in own_macs]
        # A device with its own built-in AVB switch (an L-Acoustics LA7.16's two daisy-chain
        # ports) reports that switch last: it is the device itself, not the switch it is on.
        while bridges and _own_clock(_clock_mac(bridges[-1]), device["macs"]):
            bridges.pop()
        if bridges:
            paths.append((device, bridges))
    # A device on a read switch (an LS10's LLDP placed it on its port) says which switch its
    # last clock identity is; another device with the same last clock identity and no port is
    # on that switch too, its port unknown. Exact with any number of LS10s.
    clock_switch = {}
    for device, bridges in paths:
        on = [a["switch"] for a in device["attachments"] if a.get("network") != "secondary"]
        if on:
            clock_switch.setdefault(_clock_mac(bridges[-1]) or bridges[-1], on[0])
    by_switch_id = {sw["id"]: sw for sw in switches}
    # A device placed by a read switch's MAC table on a port where that switch hears another
    # neighbor over LLDP (an LS10 not read: no address this computer reaches) is behind that
    # neighbor: the AVB switch on its clock's path goes on that port, the device under it.
    uplinks = {}  # device id -> [the attachments it is behind]
    for device, bridges in paths:
        behind = [a for a in device["attachments"] if _behind_neighbor(
            by_switch_id.get(a.get("switch")), a, device)]
        mac = _clock_mac(bridges[-1])
        if behind and not (mac in managed_macs or same_switch_mac(mac, managed_macs)):
            uplinks[device["id"]] = behind
            device["attachments"] = [a for a in device["attachments"] if a not in behind]
            for (key, sw) in list(clock_switch.items()):
                if any(a["switch"] == sw for a in behind):
                    clock_switch.pop(key)
    # The neighbor heard on that port (an LS10, by its management MAC) is the AVB switch on
    # the clock paths through the port, when they hold only one.
    alias = {}  # clock MAC -> the neighbor device that is that switch
    # (Only when the clock paths through the port hold one AVB switch in all: a path starts
    # at the grandmaster, not at the switch on the port, so with more it is not known which.)
    firsts = {}  # (switch id, port) -> {every AVB switch on the clock paths through it}
    for device, bridges in paths:
        found = {b for b in bridges if not (
            _clock_mac(b) in managed_macs or same_switch_mac(_clock_mac(b), managed_macs))}
        for a in uplinks.get(device["id"]) or []:
            firsts.setdefault((a["switch"], str(a["if"])), set()).update(found)
    for (sw_id, port), seen in firsts.items():
        raw_sw = (by_switch_id.get(sw_id) or {}).get("_raw") or {}
        heard = [n for n in raw_sw.get("lldp") or [] if str(n.get("local_if")) == port]
        neighbor = by_mac.get(str(heard[0].get("chassis") or "").lower()) \
            if len(heard) == 1 else None
        if len(seen) == 1 and None not in seen and neighbor is not None and \
                neighbor["kind"] in ("other", "network"):
            alias[_clock_mac(next(iter(seen))) or next(iter(seen))] = neighbor
    for device, bridges in paths:
        mac = _clock_mac(bridges[-1])
        known = clock_switch.get(mac or bridges[-1])
        if known and not device["attachments"] and known in by_switch_id:
            device["attachments"].append({
                "switch": known, "if": None, "port": "Port unknown", "speed": None,
                "up": None, "in_errors": None, "mac": None, "network": None})
        if known or device["attachments"]:
            continue  # (on a read switch: no AVB switch of its own on the map)
        if mac in managed_macs or same_switch_mac(mac, managed_macs):
            continue  # read over SNMP: the switch is on the map, the device on its port
        bridge = alias.get(mac or bridges[-1]) or by_mac.get(mac) or next(
            (d for d in devices if d is not device and d.get("gear_role") == "Switch" and
             _own_clock(mac, d.get("macs"))), None)  # (an LS10 heard over LLDP, by its block)
        if bridge is None and mac:
            # An L-Acoustics LS10 announces its clock with another MAC than its management
            # one (far apart): the only switch on the map by the same maker is that switch.
            makers = [d for d in devices if d is not device and d.get("gear_role") == "Switch"
                      and not d["id"].startswith("avb-bridge-") and
                      any(str(m).lower()[:8] == mac[:8] for m in d.get("macs") or [])]
            bridge = makers[0] if len(makers) == 1 else None
        if bridge is None:
            bridge = _blank("avb-bridge-" + bridges[-1], "AVB switch %s" % (mac or bridges[-1]),
                            "other", macs=[mac] if mac else [],
                            manufacturer=hosts.vendor(mac) if mac else None)
            devices.append(bridge)
            index(bridge)
        if bridge["kind"] in ("other", "network"):
            bridge["gear_role"] = "Switch"
            bridge["found_by"] = bridge.get("found_by") or "Milan clock path"
            if not device["attachments"]:
                device["behind"] = bridge["id"]
            for a in uplinks.get(device["id"]) or []:
                if not any(b["switch"] == a["switch"] for b in bridge["attachments"]):
                    bridge["attachments"].append(dict(a, mac=None))

    # A device reached through a card on a read switch that nothing else placed: on that
    # switch, its port unknown.
    for d in devices:
        sw_id = d.pop("card_switch", None)
        if sw_id and not d["attachments"] and not d.get("behind"):
            d["attachments"].append({"switch": sw_id, "if": None, "port": "Port unknown",
                                     "speed": None, "up": None, "in_errors": None,
                                     "mac": None, "network": None})

    # Cable lengths from gPTP: an AVB device's measured link delay gives its cable to the switch
    # port it is on (interface 0 on the primary network, 1 on the secondary), where the
    # switch has not tested that cable itself.
    switches_by_id = {s["id"]: s for s in switches}
    for device in devices:
        delays = (device.get("avb") or {}).get("link_delay_ns") or {}
        for a in device["attachments"]:
            delay = delays.get(1 if a.get("network") == "secondary" else 0) or \
                delays.get(str(1 if a.get("network") == "secondary" else 0))
            sw = switches_by_id.get(a.get("switch"))
            port = sw and (sw["ports"].get(a.get("if")) or sw["ports"].get(str(a.get("if"))))
            meters = link_meters(delay)
            if port is not None and meters is not None and not port.get("cable"):
                port["cable"] = {"status": "normal", "min_m": meters, "max_m": meters,
                                 "source": "gptp"}

    # The type of each audio device (console, stagebox, amplifier, wireless, …), from its
    # manufacturer and model; Audinate's own products also receive their product name.
    for device in devices:
        if device["kind"] in AUDIO_KINDS:
            kind, product = catalog.identify(device)
            if kind:
                device["role"] = kind
            if product:
                device["model_code"] = device.get("model")
                device["model"] = product

    # The type of each other device: router, access point, switch, printer, … Network equipment
    # (routers, access points, switches) becomes kind "network", shown even when others are
    # hidden.
    for device in devices:
        if device["kind"] == "other":
            product = audio_product(device)
            if product:  # (audio equipment found by its mDNS service or name, not as Dante)
                maker, model, role = product
                device["manufacturer"] = device.get("manufacturer") or maker
                device["model"] = device.get("model") or model
                device["role"] = role
            else:
                device["role"] = roles.classify(device, raw.get("gateways") or []) or \
                    device.get("gear_role")
            # The default gateway (the router for off-network traffic): noted beside its role.
            device["gateway"] = bool(set(device["ips"]) & set(raw.get("gateways") or []))
            device["dhcp_server"] = bool(set(device["ips"]) & set(raw.get("dhcp_servers") or []))
            if device["role"] in roles.NETWORK_ROLES:
                device["kind"] = "network"

    # The methods by which each device can be made to flash its lights.
    for device in devices:
        ways = []
        if device["dante"] and device["ips"]:
            ways.append("dante")
        if device["unica"] and device["ips"]:
            ways.append("unica")
        if device["avb"] and device["avb"].get("interface"):
            ways.append("avb")
        device["identify"] = ways

    for sw in switches:
        del sw["_raw"]
        # (or its own reading says so: an LS10 whose grandmaster is its own clock identity)
        own = _clock_mac(_gm((sw.get("info") or {}).get("gptp_grandmaster")))
        sw["gptp_grandmaster"] = any(g["is_switch"] and g["mac"] == sw["mac"] for g in gptp) \
            or bool(own and own == str(sw.get("mac") or "").lower())
    subnets = _card_subnets(raw, devices)
    _vlan_by_subnet(devices, switches)
    _clock_leader_issues(leaders, devices, issues)  # (once each device's VLAN is known)
    model = {
        "subnets": subnets,
        "generated": raw.get("finished", time.time()),
        "timings": raw.get("timings") or [],  # (#70: each stage of the scan, for the Log)
        "interface": raw.get("interface"),
        "devices": devices,
        "switches": switches,
        "links": list(links.values()),
        "flows": list(flows.values()),
        "clock": {"leaders": leaders, "error": clock.get("error"), "gptp": gptp},
        "issues": issues,
    }
    # L-Acoustics amplifiers and P1s read over their HTTP API (lacoustics.py): the reading on
    # its device (by address, MAC or AVB entity ID), and its problems.
    from . import lacoustics
    for d in devices:
        if d.get("lacoustics"):
            for severity, text in lacoustics.amp_problems(d["name"], d["lacoustics"]):
                _issue(issues, severity, text, device=d["id"])
    for ip, error in (raw.get("lacoustics_errors") or {}).items():
        d = by_ip.get(ip)
        _issue(issues, "info", "%s: L-Acoustics HTTP API: %s" % (d["name"] if d else ip, error),
               **({"device": d["id"]} if d else {}))
    read_ips = {s["ip"] for s in switches}
    for d in devices:
        if not d.get("lacoustics") and not set(d.get("ips") or []) & read_ips and \
                is_lacoustics(d):
            d["lacoustics_unread"] = lacoustics_unread(d, raw, nets)
    # Wireless receivers (#68): their channels on their devices, and their problems.
    from . import wireless
    for ip, reading in (raw.get("wireless") or {}).items():
        d = by_ip.get(ip)
        if d is None:
            continue
        d["wireless"] = reading
        for severity, text in wireless.problems(d["name"], reading):
            _issue(issues, severity, text, device=d["id"])
    for ip, (system, error) in (raw.get("wireless_errors") or {}).items():
        d = by_ip.get(ip)
        if d is not None and system == "sennheiser" and wireless.is_receiver(d):
            _issue(issues, "info", "%s: %s" % (d["name"], wireless.LEGACY_NOTE),
                   device=d["id"])
        elif d is not None and system == "astral" and not d.get("wireless"):
            # Listed on the Wireless tab all the same, with why it has no channels.
            d["wireless"] = {"system": "astral", "model": "Astral", "firmware": None,
                             "band": None, "experimental": True, "channels": [],
                             "note": wireless.ASTRAL_NOTE}
            _issue(issues, "info", "%s: Astral channels not read: its protocol is not "
                   "published" % d["name"], device=d["id"])
    # Yamaha preamps (RMP-D8, Rio, Tio) read over RCP: the reading on its device.
    from . import yamaharcp
    for ip, reading in (raw.get("rcp") or {}).items():
        d = by_ip.get(ip)
        if d is None:
            continue
        d["rcp"] = reading
        if "Yamaha RCP" not in (d.get("protocols") or []):
            d["protocols"] = list(d.get("protocols") or []) + ["Yamaha RCP"]
        for severity, text in yamaharcp.problems(d["name"], reading):
            _issue(issues, severity, text, device=d["id"])
    # DirectOut processors (PRODIGY, MAVEN) read on TCP 5003: the reading on its device.
    from . import directout
    for ip, reading in (raw.get("directout") or {}).items():
        d = by_ip.get(ip)
        if d is None:
            continue
        d["directout"] = reading
        if "DirectOut" not in (d.get("protocols") or []):
            d["protocols"] = list(d.get("protocols") or []) + ["DirectOut"]
        if reading.get("model") and not d.get("model"):
            d["model"] = reading["model"]
        for severity, text in directout.problems(d["name"], reading):
            _issue(issues, severity, text, device=d["id"])
    for ip, error in (raw.get("directout_errors") or {}).items():
        d = by_ip.get(ip)
        _issue(issues, "warning", "DirectOut %s: not read (%s)" % (
            d["name"] if d else ip, error), device=d["id"] if d else None)
    linklocal_route_issue(raw, devices, issues)
    # Powersoft amplifiers' health: temperatures, fans, mains, protection (unica.py).
    for d in devices:
        info = d.get("unica") or {}
        read = {"read": info["health_read"]} if info.get("health_read") else {}
        for severity, text in unica.problems(d["name"], info.get("health"),
                                             unica.model_outputs(info.get("model"))):
            # (from = "health": replaced by the Monitoring tile's live reading while it is open)
            _issue(issues, severity, text, device=d["id"], **{"from": "health"}, **read)
        for severity, text in unica.source_problems(d["name"], info.get("sources")):
            _issue(issues, severity, text, device=d["id"], **read)
        if info.get("state_error") and not info.get("dmd"):  # (not read: Monitoring and
            # Config show nothing from it)
            _issue(issues, "error", "%s: Powersoft API not answering (%s)"
                   % (d["name"], info["state_error"]), device=d["id"])
    swapped_name_issues(devices, issues)
    # Intercom systems: their readings on their devices, and their problems (comms.py).
    comms.attach(model, raw, lambda severity, text, **refs: _issue(issues, severity, text,
                                                                   **refs))
    model["management"] = management_check(raw, switches, devices)
    m = model["management"]
    if m:
        _issue(issues, "warning", management_text(m))
    order = {"error": 0, "warning": 1, "info": 2}
    issues.sort(key=lambda i: order.get(i["severity"], 3))
    return model


def _vlan_card(name):
    """Whether a card is a VLAN interface on another card (vlan5 on a Mac, eth0.101)."""
    return bool(re.match(r"(?i)^vlan\d", name or "")) or "." in (name or "")


def management_check(raw, switches, devices):
    """Whether this computer's wired cards (not its VLAN interfaces) have an address on the
    switches' management network: switches often answer SNMP only there. None when they do
    (or there is nothing to compare); else {"cards": [(card, address)], "network": the
    switches' subnet, "via": a VLAN card on it or None, "switches": [addresses]}."""
    addresses = [s["ip"] for s in switches if s.get("ip")] + [
        ip for d in devices if d.get("role") == "Switch" and d["kind"] == "network" and
        not d["id"].startswith("avb-bridge-") for ip in (d.get("ips") or [])[:1]]
    try:
        found = [ipaddress.ip_address(a) for a in addresses]
    except ValueError:
        return None
    found = [a for a in found if not a.is_link_local]
    cards = []  # (name, network, address)
    for i in raw.get("interfaces") or []:
        try:
            net = ipaddress.ip_network("%s/%s" % (i["ip"], i.get("netmask") or "24"),
                                       strict=False)
        except (KeyError, ValueError):
            continue
        if not net.is_loopback and not net.is_link_local:
            cards.append((i.get("name") or i["ip"], net, i["ip"], bool(i.get("wifi"))))
    wired = [c for c in cards if not c[3] and not _vlan_card(c[0])]
    if not found or not wired:
        return None
    if any(a in net for _, net, _, _ in wired for a in found):
        return None  # (a wired card is on it)
    on = next(((name, net) for name, net, _, _ in cards if any(a in net for a in found)), None)
    network = str(on[1]) if on else str(ipaddress.ip_network("%s/24" % found[0],
                                                             strict=False))
    return {"cards": [(name, ip) for name, _, ip, _ in wired], "network": network,
            "via": on[0] if on else None, "switches": sorted({str(a) for a in found})}


def management_text(m):
    """The warning: which card is not on the switch management network."""
    cards = ", ".join("%s (%s)" % c for c in m["cards"])
    return ("%s %s not on the switch management network (%s%s). Switches may not answer SNMP "
            "from it: give %s an address on %s" % (
                cards, "is" if len(m["cards"]) == 1 else "are", m["network"],
                ", reached through %s" % m["via"] if m["via"] else "",
                m["cards"][0][0], m["network"]))


VIRTUAL_PORT = re.compile(r"(?i)^\s*(vlan|cpu|loopback|tunnel|management|mgmt)\b")


def _virtual_port(sw, port):
    """Whether a switch's port is not a physical one: its VLAN routing interface ("vlan 99"),
    its CPU, a loopback or tunnel. A MAC there is the switch itself, not a device on a port."""
    info = (sw.get("ports") or {}).get(str(port)) or {}
    return bool(VIRTUAL_PORT.match(str(info.get("ifname") or info.get("name") or port)))


def hide_passwords(config):
    """A switch configuration with the value of each password, secret and community left out
    (a map is saved and shared; a password hash is still a secret)."""
    return re.sub(r'(?im)\b(password|secret|community|key)(\s+)("[^"]*"|\S+)',
                  lambda m: m.group(1) + m.group(2) + "****", config)


def _card_subnets(raw, devices):
    """The subnet of each of this computer's cards, [{"subnet": "192.168.0.0/24", "card":
    "en0"}], and the card each device is reached through ("via": its ARP entry's card; a
    Milan / AVB device's card; this computer's own card; else the only card on its subnet;
    else None) with that card's subnet ("subnet"). Separate networks reached through separate
    cards are drawn apart on the map, even two on the same subnet."""
    nets = []  # (subnet, card)
    for i in raw.get("interfaces") or []:
        try:
            net = ipaddress.ip_network("%s/%s" % (i["ip"], i.get("netmask") or "24"),
                                       strict=False)
        except (KeyError, ValueError):
            continue
        card = i.get("name") or i["ip"]
        if net.is_loopback or net.is_link_local or any(c == card for _, c in nets):
            continue
        nets.append((net, card))
    subnet_of = {c: str(n) for n, c in nets}
    arp_cards = raw.get("arp_cards") or {}
    for d in devices:
        via = next((arp_cards[ip] for ip in d.get("ips") or [] if ip in arp_cards), None) or \
            (d.get("avb") or {}).get("interface") or \
            (d.get("card") if d["kind"] == "self" else None)
        if via not in subnet_of:
            via = None
            for ip in d.get("ips") or []:
                try:
                    addr = ipaddress.ip_address(ip)
                except ValueError:
                    continue
                on = [c for n, c in nets if addr in n]
                if on:
                    via = on[0] if len(on) == 1 else None
                    break
        d["via"] = via
        d["subnet"] = subnet_of.get(via)
    return [{"subnet": str(net), "card": card} for net, card in nets]


def _path_issues(found, devices, issues):
    """The path checks after a scan (pathcheck.py): a VLAN interface's MTU, full-size packets
    that do not reach a device, a card's network routed through another card."""
    for m in found.get("mtu") or []:
        text = "%s: MTU %d on %s (MTU %d). Full-size packets are dropped. Set %s's MTU to %d" % (
            m["card"], m["mtu"], m["parent"], m["parent_mtu"], m["card"], m["parent_mtu"] - 4)
        _issue(issues, "warning", text)
    by_name = {d["name"]: d["id"] for d in devices}
    for f in found.get("full_size") or []:
        _issue(issues, "warning", "Full-size packets do not reach %s from %s (%s). Check the MTU "
                                  "of the switches and links on the way"
               % (f["device"], f["card"], "a packet 4 bytes smaller does: a VLAN tag does not "
                                          "fit" if f.get("tagged") else "smaller packets do"),
               device=by_name.get(f["device"]))
    for r in found.get("routes") or []:
        if r.get("shared"):  # (two cards with an address on one subnet)
            _issue(issues, "info", "%s and %s both have an address on %s: other programs send "
                                   "to it through %s only. Devices reached only through %s "
                                   "(another port or VLAN) are reached by this app, not by "
                                   "other programs" % (r["used"], r["card"], r["subnet"],
                                                       r["used"], r["card"]))
            continue
        _issue(issues, "warning", "Other programs reach %s through %s, not %s: %s's route is "
                                  "missing (DHCP may still be running). Rescan once it has its "
                                  "address" % (r["subnet"], r["used"], r["card"], r["card"]))


def _clock_leader_issues(leaders, devices, issues):
    """Two clock leaders in one PTP domain on one network is a problem. Each VLAN is a
    network of its own (a Dante network on one, an intercom's AES67 network on another, each
    with its own leader), so leaders on different VLANs are not compared. A boundary clock
    leads its own segment, so it does not count. Nor does a clock that passes on another's
    time: it names that clock as its grandmaster, so senders that name the same grandmaster
    are one clock."""
    def vlan_of(leader):
        d = next((x for x in devices if x["id"] == leader.get("device")), None)
        return next((a.get("vlan") or a.get("learned_vlan")
                     for a in (d or {}).get("attachments") or []
                     if a.get("vlan") or a.get("learned_vlan")), None)
    domains = {}
    for leader in leaders:
        if not leader.get("boundary"):
            key = (leader["version"], leader["domain"], vlan_of(leader))
            domains.setdefault(key, []).append(leader)
    for (version, domain, _vlan), group in domains.items():
        clocks = {}
        for leader in group:
            gm = leader.get("grandmaster_identity") or leader.get("grandmaster") or \
                leader.get("mac")
            if gm not in clocks or leader.get("mac") == leader.get("grandmaster"):
                clocks[gm] = leader  # (the grandmaster itself, where it is heard)
        group = list(clocks.values())
        if len(group) > 1:
            names = [by_id_name(devices, leader.get("device")) or leader.get("mac") or "?"
                     for leader in group]
            _issue(issues, "error", "%d clock leaders in PTPv%d domain %s: %s. Check the network "
                                    "is one broadcast domain, unless split on purpose"
                   % (len(group), version, "_DFLT" if domain in (None, "") else domain,
                      few(names)))


def _vlan_by_subnet(devices, switches):
    """A device on a switch whose port is not known (a switch read without a MAC table, a
    GigaCore): its VLAN, the one its neighbor learned its MAC on, else the one its subnet is on
    (from the devices on that subnet whose port is known, the most of them), when the switch
    carries it; then its port: that VLAN's access port with a link, when only one has one
    (else those ports, "Port 1 or 3")."""
    on_subnet = {}
    for d in devices:
        for a in d["attachments"]:
            if a.get("if") is not None and a.get("vlan") and d.get("subnet"):
                counts = on_subnet.setdefault((d["subnet"], a.get("network")), {})
                counts[a["vlan"]] = counts.get(a["vlan"], 0) + 1
    by_id = {sw["id"]: sw for sw in switches}
    for d in devices:
        for a in d["attachments"]:
            sw = by_id.get(a["switch"])
            if a.get("if") is not None or a.get("vlan") or sw is None:
                continue
            vlans = {str(v) for v in sw.get("vlans") or {}}
            vlan, how = a.get("learned_vlan"), "learned"
            if str(vlan) not in vlans:
                counts = on_subnet.get((d.get("subnet"), a.get("network"))) or {}
                vlan = max(sorted(counts), key=lambda v: counts[v]) if counts else None
                how = "subnet"
            if vlan is None or str(vlan) not in vlans:
                continue
            a.update(vlan=vlan, tagged=[], mode="access", vlan_from=how)
            up = [(int(i), p) for i, p in sw["ports"].items()
                  if p.get("up") and p.get("member_type") != "trunk" and
                  (p.get("untagged") or []) == [vlan]]
            if len(up) == 1:  # (the only port with a link in that VLAN: it is on that one)
                index, port = up[0]
                a.update({"if": index, "port": port.get("name") or str(index),
                          "speed": port.get("speed"), "up": True,
                          "in_errors": port.get("in_errors"), "port_from": "group"})
            elif up:
                nums = [(p.get("name") or str(i)).replace("Port ", "") for i, p in sorted(up)]
                a["port"] = "Port %s or %s" % (", ".join(nums[:-1]), nums[-1])
                a["port_candidates"] = [i for i, _ in sorted(up)]


def _unit_part(device, unit):
    """Whether a device known only by its MAC (maybe with an address, no name of its own) is
    another port of the Dante device `unit` on its switch port: a MAC from the same maker as
    one of the unit's (the first three bytes: a Yamaha console's or an NTP AXCore's control
    port), or made by the maker the unit reports (a Lynx's own MAC next to its Dante card's
    Audinate MAC)."""
    macs = [str(m).lower() for m in device.get("macs") or []]
    if len(macs) != 1 or device.get("kind") != "other" or device.get("host") or \
            device.get("dante") or device.get("comms") or device.get("lldp_name") or \
            device.get("snmp_name") or not unresolved(device):
        return False
    mac = macs[0]
    if any(str(m).lower()[:8] == mac[:8] for m in unit.get("macs") or []):
        return True
    maker = _maker_word(hosts.vendor(mac))
    return bool(maker) and maker == _maker_word(unit.get("manufacturer"))


def _maker_word(name):
    """A maker's first word, lower case, to compare names ("Lynx Studio Technology" and
    "Lynx" -> "lynx"), or None."""
    words = re.findall(r"[a-z0-9&]+", (name or "").lower())
    return words[0] if words and len(words[0]) >= 3 else None


def _nearest_mac_owner(mac, devices):
    """(the device with a MAC in the same block as `mac` (same_switch_mac) and nearest to it,
    that MAC); (None, None) when there is none, or two are as near (amps with consecutive
    MACs: not known)."""
    found = []
    for d in devices:
        if d["kind"] in ("self", "group", "network"):
            continue
        for own in d.get("macs") or []:
            own = str(own).lower()
            if own != mac and same_switch_mac(mac, [own]):
                found.append((abs(int(own[-2:], 16) - int(mac[-2:], 16)), d["id"], d, own))
    found.sort(key=lambda x: x[:2])
    if not found or (len(found) > 1 and found[0][0] == found[1][0] and
                     found[0][1] != found[1][1]):
        return None, None
    return found[0][2], found[0][3]


def _own_clock(mac, device_macs):
    """Whether a clock identity's MAC is a device's own: its built-in switch, whose MAC is in
    the same block as the device's (same_switch_mac)."""
    return same_switch_mac(mac, [str(m).lower() for m in device_macs or []])


def _clock_mac(clock_id):
    """The MAC in a gPTP clock identity derived from one (its first and last three bytes, with
    "ff:fe" between them), or None."""
    if len(clock_id or "") == 16 and clock_id[6:10].lower() == "fffe":
        raw = clock_id[:6] + clock_id[10:]
        return ":".join(raw[i:i + 2] for i in range(0, 12, 2)).lower()
    return None


NS_PER_METER = 5.1  # a signal's propagation time along one meter of Ethernet cable (~0.65 c)


def link_meters(delay_ns):
    """A cable's approximate length from gPTP's measured link delay (nanoseconds): within about
    ±8 m, owing to the timestamp resolution. None for no delay, or one too long for a cable."""
    if not delay_ns or delay_ns > 2000 * NS_PER_METER:
        return None
    return max(1, int(round(delay_ns / NS_PER_METER)))


def cable_text(cable):
    """A cable test result, briefly: "12-15 m", "open at 3 m", "short", "test failed"."""
    if not cable:
        return ""
    status = cable.get("status")
    if cable.get("source") == "gptp":  # from the link delay: approximate only
        return "≈ " + units.length(cable["min_m"])
    if status in ("open", "short"):
        if cable.get("fault_m"):
            return "%s at %s" % (status, units.length(cable["fault_m"]))
        return status
    low, high = cable.get("min_m"), cable.get("max_m")
    if low and high and low != high:
        return units.length_range(low, high)
    if low or high:
        return units.length(low or high)
    return {"failed": "test failed", "unknown": "unknown"}.get(status, status or "")


def port_mode(port):
    """"trunk" (carries tagged VLANs), "access" (one untagged VLAN), or None (not known)."""
    if "tagged" not in port:
        return None
    return "trunk" if port["tagged"] else "access"


# Comms View: intercom devices by their maker, model or name: Clear-Com (and HME), RTS (and
# Telex), Riedel, Green-GO and Pliant. RTS is a Bosch brand, so a Bosch device counts only as an
# RTS product (Bosch also makes Electro-Voice and Dynacord loudspeakers and amplifiers).
COMMS_MAKERS = re.compile(r"clear[- ]?com|\bhme\b|\brts\b|telex|riedel|green-?go|pliant|"
                          r"crewcom", re.I)
RTS_PRODUCTS = re.compile(r"\b(omneo|odin|roameo|d?kp[- ]?\d+|keypanel|ads ?\d*)\b", re.I)


# How far apart two MACs of one unit can be (its ports' MACs are in one block).
SAME_UNIT_MACS = 7
CLEARCOM_OUI = "00:0e:98"


def _mac_value(mac):
    """A Clear-Com MAC as a number, or None (another maker's)."""
    mac = str(mac or "").lower()
    if not mac.startswith(CLEARCOM_OUI):
        return None
    try:
        return int(mac.replace(":", "").replace("-", ""), 16)
    except ValueError:
        return None


def _mac_number(device):
    """A device known only by its one Clear-Com MAC (no name of its own): the MAC as a
    number, else None."""
    macs = device.get("macs") or []
    return _mac_value(macs[0]) if len(macs) == 1 else None


RTS_OUIS = ("00:1c:44", "00:0b:7c")  # (Bosch, Telex: RTS ODIN, OMS, keypanels)


def _mac_int(mac):
    try:
        return int(str(mac).lower().replace(":", "").replace("-", ""), 16)
    except ValueError:
        return None


def _rts_part(device, dante):
    """Whether a device known only by its MAC is another port of the RTS Dante device on its
    switch port: an RTS (Bosch, Telex) MAC, or the Dante MAC with the locally administered
    bit set (02:1c:44:...) and close to it."""
    macs = [str(m).lower() for m in device.get("macs") or []]
    if len(macs) != 1 or device.get("ips") or device.get("host") or device.get("dante") or \
            device.get("comms"):
        return False
    mac = macs[0]
    if mac.startswith(RTS_OUIS):
        return True
    first = _mac_int(mac)
    if first is None or not (first >> 40) & 0x02:
        return False
    plain = first & ~(0x02 << 40)
    theirs = [_mac_int(m) for m in (str(x).lower() for x in dante.get("macs") or [])
              if m.startswith(RTS_OUIS)]
    return any(m is not None and abs(m - plain) <= SAME_UNIT_MACS * 2 for m in theirs)


def join_devices(model, pairs=(), auto=False, units=False):
    """The map with devices that are one device shown as one: two network ports of one unit
    (an intercom station's management port and its Dante port). `pairs`: [(MAC, MAC)] the user
    joined (Same Device As…). `auto`: also join, when the map has exactly one of each, a
    Clear-Com Dante interface whose address does not answer CCM with the Clear-Com station read
    at another address. The device kept is the Dante one (its name is what flows and
    subscriptions use); it takes the other's addresses, MACs, switch ports, intercom reading
    and model, and names it as its station ("joined": its id, name and MACs, to separate
    them). `units`: also join a Dante device's other ports known only by their MAC, on its
    switch port and from its maker (_unit_part: a Yamaha console's, an AXCore's or a Lynx's
    control port). Returns a new model; the one given is left as it is."""
    devices = [dict(d) for d in model.get("devices") or []]

    def port_of(device):
        a = primary_attachment(device) if device.get("attachments") else {}
        return (a.get("switch"), str(a.get("if"))) if a.get("switch") else None
    by_mac = {mac: d for d in devices for mac in d.get("macs") or []}
    joins = []
    for a, b in pairs or ():
        one, two = by_mac.get(str(a).lower()), by_mac.get(str(b).lower())
        if one is not None and two is not None and one is not two:
            joins.append((one, two))
    if auto:
        from . import comms
        dante_ports = [d for d in devices
                       if (d.get("comms") or {}).get("note") == comms.DANTE_INTERFACE]
        # (Read at this address: not a station's other port, nor a read that failed.)
        stations = [d for d in devices if (d.get("comms") or {}).get("system") == "ccm"
                    and not d["comms"].get("error") and not d["comms"].get("note")
                    and not d.get("dante") and d not in dante_ports]
        if len(dante_ports) == 1 and len(stations) == 1 and not any(
                set(j) & {dante_ports[0]["id"], stations[0]["id"]}
                for j in [(x["id"], y["id"]) for x, y in joins]):
            joins.append((dante_ports[0], stations[0]))
        # A station's other ports by the MACs it reports for its own interfaces (an
        # Arcadia's AES67 port, named by its own mDNS name).
        for st in stations + dante_ports:
            macs = {i["mac"] for i in (st.get("comms") or {}).get("interfaces") or []
                    if i.get("mac")}
            for d in devices:
                c = d.get("comms") or {}
                if d is not st and (not c or c.get("note") or c.get("error")) and \
                        macs & {m.lower() for m in d.get("macs") or []} and \
                        not any(d in j for j in joins):
                    joins.append((st, d))
        # A station's own Dante card on the station's switch port (an Arcadia's internal
        # switch: both behind one port), when that port has one station.
        on_port = {}
        for st in stations:
            if port_of(st):
                on_port.setdefault(port_of(st), []).append(st)
        for d in devices:
            if not d.get("dante") or any(d in j for j in joins) or \
                    (d.get("comms") or {}).get("system") != "ccm":
                continue
            here = on_port.get(port_of(d)) if port_of(d) else None
            if here and len(here) == 1 and here[0] is not d:
                joins.append((here[0], d))
        # An RTS unit's other ports (ODIN, OMS, keypanels): MAC-only devices on the same
        # switch port as one RTS Dante device.
        rts = {}
        for d in devices:
            if d.get("dante") and port_of(d) and any(
                    str(m).lower().startswith(RTS_OUIS) for m in d.get("macs") or []):
                rts.setdefault(port_of(d), []).append(d)
        for d in devices:
            here = rts.get(port_of(d)) if port_of(d) else None
            if here and len(here) == 1 and not any(d in j for j in joins) and \
                    _rts_part(d, here[0]):
                joins.append((here[0], d))
        # A device named over LLDP or by its own SNMP with a Dante device's name or host name
        # (an RTS unit's control port): another port of that unit.
        by_name = {}
        for d in devices:
            if d.get("dante"):
                for x in (d["name"], d.get("original_name"),
                          str(d.get("host") or "").split(".")[0]):
                    if x:
                        by_name.setdefault(x.lower(), d)
        for d in devices:
            unit = by_name.get(str(d.get("lldp_name") or d.get("snmp_name") or "").lower())
            if unit is not None and unit is not d and not any(d in j for j in joins):
                joins.append((unit, d))
        # Artist frames: a frame's Dante cards, named by Riedel "...Node-<n>-Bay-<m>...",
        # are one device per node number (the first bay's card kept); its controllers (one,
        # or two with a redundant one) are joined to it when the map has one frame (with
        # several, which frame each controller is in is not known). Cards renamed (no node
        # number): the frame is joined only when the map has one Riedel Dante device.
        controllers = [d for d in devices if d.get("model") == "Artist controller"]
        riedel_dante = [d for d in devices if d.get("dante") and "riedel" in str(
            d.get("manufacturer") or "").lower()]
        frames = {}
        for d in riedel_dante:
            found = re.search(r"node[-_ ]?(\d+)[-_ ]?bay[-_ ]?(\d+)",
                              str(d.get("original_name") or d["name"]), re.I)
            if found:
                frames.setdefault(int(found.group(1)), []).append((int(found.group(2)), d))
        for cards in frames.values():
            cards.sort(key=lambda c: c[0])
            if len(cards) > 1:
                cards[0][1].update(model="Artist frame", role="Intercom")
            for _, card in cards[1:]:
                joins.append((cards[0][1], card))
        anchor = next(iter(frames.values()))[0][1] if len(frames) == 1 else \
            riedel_dante[0] if not frames and len(riedel_dante) == 1 else None
        if anchor is not None and 0 < len(controllers) <= 2:
            for c in controllers:
                if not any(c in j for j in joins):
                    joins.append((anchor, c))
        # A station's other ports (an Arcadia's AES67 port): a Clear-Com device known only by
        # its MAC, whose MAC is next to one of a station's (a unit's MACs are in one block).
        for d in devices:
            mac = _mac_number(d)
            if mac is None or d.get("host") or d.get("dante") or d.get("comms") or \
                    any(d in j for j in joins):
                continue
            near = [s_ for s_ in stations + dante_ports
                    if any(m is not None and abs(m - mac) <= SAME_UNIT_MACS
                           for m in map(_mac_value, s_.get("macs") or []))]
            if len(near) == 1:
                joins.append((near[0], d))
    if units:
        # Any Dante unit's other ports (a console's control port): MAC-only devices on the
        # switch port of one Dante device, from its maker.
        dante_on = {}
        for d in devices:
            if d.get("dante") and port_of(d):
                dante_on.setdefault(port_of(d), []).append(d)
        for d in devices:
            here = dante_on.get(port_of(d)) if port_of(d) else None
            if here and len(here) == 1 and here[0] is not d and \
                    not any(d in j for j in joins) and _unit_part(d, here[0]):
                d["unit_port"] = True
                joins.append((here[0], d))
    moved, renamed = {}, {}
    by_id = {d["id"]: d for d in devices}

    def kept(device):
        while device["id"] in moved:
            device = by_id[moved[device["id"]]]
        return device
    from . import comms as comms_

    def managed(device):  # a station read at this address (its management port)
        c = device.get("comms") or {}
        return c.get("system") and not c.get("note") and not c.get("error")

    def port_entry(device):
        what = "Management" if managed(device) else "Dante" if device.get("dante") else \
            "%s controller" % device["controller"] if device.get("controller") else \
            "Control" if device.get("lldp_name") or device.get("snmp_name") or \
            device.get("unit_port") else \
            "Controller" if device.get("model") == "Artist controller" else \
            "AES67" if (device.get("comms") or {}).get("note") != comms_.DANTE_INTERFACE and \
            _mac_number(device) is not None else "Port"
        a = primary_attachment(device) if device.get("attachments") else None
        return {"name": device["name"], "what": what, "ips": list(device.get("ips") or []),
                "macs": list(device.get("macs") or []), "attachment": a}
    for one, two in joins:
        one, two = kept(one), kept(two)
        if one is two:
            continue  # (already joined)
        keep, other = (two, one) if two.get("dante") and not one.get("dante") else (one, two)
        # Its ports (shown under it on the map), the management port first; its name, the
        # station's (from its management address; the Dante name is its Original Name).
        ports = (keep.get("ports") or [port_entry(keep)]) + \
            (other.get("ports") or [port_entry(other)])
        keep["ports"] = sorted(ports, key=lambda p: p["what"] != "Management")
        if managed(other) and not managed(keep) and other["name"] != keep["name"] and \
                not naming.is_id(other["name"]):
            keep["original_name"] = keep.get("original_name") or keep["name"]
            keep["name"] = other["name"]
            renamed[keep["id"]] = keep["name"]
        for key in ("ips", "macs"):
            keep[key] = list(keep.get(key) or []) + [x for x in other.get(key) or []
                                                     if x not in (keep.get(key) or [])]
        keep["attachments"] = list(keep.get("attachments") or []) + \
            list(other.get("attachments") or [])
        keep["host"] = keep.get("host") or other.get("host")
        keep["snmp"] = keep.get("snmp") or other.get("snmp")  # (its control port's SNMP)
        theirs, mine = other.get("comms") or {}, keep.get("comms") or {}
        if theirs and (not mine or mine.get("note") or mine.get("error")):
            keep["comms"] = theirs  # (the station's reading, from its management address)
        if other.get("model") and other.get("role") == "Intercom" and \
                "arcadia" in str(other.get("model")).lower():
            keep["model"] = other["model"]
        if other.get("model") == "Artist controller":
            keep["model"] = "Artist frame"
            keep["role"] = "Intercom"
        keep["role"] = keep.get("role") or other.get("role")
        before = keep.get("joined")
        keep["joined"] = {"id": other["id"],
                          "name": ", ".join(x for x in ((before or {}).get("name"),
                                                        other["name"]) if x),
                          "macs": list((before or {}).get("macs") or []) +
                          list(other.get("macs") or [])}
        moved[other["id"]] = keep["id"]
    if not moved:
        return model
    devices = [d for d in devices if d["id"] not in moved]

    def remap(value):
        return moved.get(value, value)
    issues = [dict(i, device=remap(i.get("device"))) if i.get("device") in moved else i
              for i in model.get("issues") or []]
    entries, seen = [], set()
    for e in model.get("comms") or []:
        e = dict(e, device=remap(e.get("device"))) if e.get("device") in moved else e
        if e.get("device") and e["device"] in seen:
            continue
        seen.add(e.get("device"))
        entries.append(e)
    flows = [dict(f, tx=remap(f.get("tx")), rx=remap(f.get("rx")))
             if f.get("tx") in moved or f.get("rx") in moved else f
             for f in model.get("flows") or []]
    flows = [dict(f, tx_name=renamed.get(f.get("tx"), f.get("tx_name")),
                  rx_name=renamed.get(f.get("rx"), f.get("rx_name")))
             if f.get("tx") in renamed or f.get("rx") in renamed else f for f in flows]
    return dict(model, devices=devices, issues=issues, comms=entries, flows=flows)


def comms_device(device):
    """True for an intercom device: Clear-Com / HME, RTS / Telex, Riedel, Green-GO or Pliant (or
    one read as an intercom device, see comms.py)."""
    if (device.get("comms") or {}).get("system") in ("ccm", "eipa", "rrcs", "bolero",
                                                     "greengo", "pliant"):
        return True
    fields = ("manufacturer", "model", "name", "original_name", "descr", "subtitle")
    text = " ".join(str(device.get(k) or "") for k in fields)
    if COMMS_MAKERS.search(text):
        return True
    return bool(re.search(r"\bbosch\b", text, re.I) and RTS_PRODUCTS.search(text))


def dante_addresses(ips, dante_mac, arp, heard, nets):
    """A Dante device's own addresses among those its mDNS host name has. A computer running
    Dante Virtual Soundcard answers for its name with every card's address (its management
    card too): only the Dante card's count, the one its heartbeats come from (else the one
    whose MAC is in its Dante ID), with the address on the secondary Dante network when it is
    redundant; that card's address first. With nothing to tell them apart, every address."""
    # (The heartbeats' address first: Dante Virtual Soundcard's ID can name another card.)
    dante = [ip for ip in ips if ip in heard] or \
        [ip for ip in ips if dante_mac and arp.get(ip) == dante_mac]
    if not dante or len(dante) == len(ips):
        return list(ips)
    dante.sort(key=lambda ip: not (dante_mac and arp.get(ip) == dante_mac))
    return dante + [ip for ip in ips if ip not in dante and nets.of(ip) == "secondary"]


SOFTWARE_DANTE = re.compile(r"virtual soundcard|dante via|\bdvs\b", re.I)


def dante_id_elsewhere(dante_mac, address_macs, model):
    """Whether the MAC in a Dante device's ID belongs to another card than the one it answers
    at: true for Dante Virtual Soundcard and Dante Via on another computer, answering at a
    card other than the one in their ID. A hardware device's ID is its Dante card's MAC. (On
    this computer, the card in the ID is the one it uses: see build.)"""
    if not dante_mac or not address_macs or dante_mac in address_macs:
        return False
    return bool(SOFTWARE_DANTE.search(model or ""))


def _port_number(text):
    """The port's number from its name ("Port 11", "g11", "1/0/11", "11"), or None."""
    found = re.findall(r"\d+", str(text or ""))
    return int(found[-1]) if found else None


def heard_from_read_switch(card_mac, heard, switches):
    """Whether an LLDP / CDP record heard on a card is from a switch read over SNMP or SSH:
    neither crosses a switch, so a card hears only the switch it is plugged into. That switch
    has the card's MAC in its MAC table on the port the record names. (A Netgear M4250's CDP
    alone, heard on a second card, carries only its hostname and OOB address.)"""
    want = _port_number(heard.get("port")) or _port_number(heard.get("port_descr"))
    if not card_mac or want is None:
        return False
    for s in switches:
        index = (s.get("fdb") or {}).get(card_mac)
        if index is None:
            continue
        port = (s.get("ports") or {}).get(str(index)) or {}
        if want in {_port_number(port.get("name")), _port_number(port.get("ifname")),
                    _port_number(index)}:
            return True
    return False


def same_switch_mac(mac, macs):
    """Whether `mac` is one of a switch's `macs` or in the same block: a switch's MACs are
    consecutive (its chassis, each port, its VLAN interfaces: …:2e, …:30, …:31), so one within
    32 of a known MAC with the same first five bytes is the same switch."""
    if not mac:
        return False
    for known in macs:
        if not known:
            continue
        if known == mac:
            return True
        if known[:14] == mac[:14]:
            try:
                if abs(int(known[15:17], 16) - int(mac[15:17], 16)) < 32:
                    return True
            except ValueError:
                continue
    return False


def in_standby(device):
    """True for a Powersoft amplifier that reports it is in standby."""
    return (device.get("unica") or {}).get("standby") is True


def unresolved(device):
    """True for a device that could not be named: one known only by its address or MAC, or by
    its manufacturer and address ("Netgear (10.21.0.53)", "Microchip Technology device").
    Audio devices, network equipment, this computer and devices given a label are never
    unresolved."""
    if device.get("kind") != "other" or device.get("original_name"):
        return False
    name = (device.get("name") or "").strip()
    maker = (device.get("manufacturer") or "").strip()
    ips = device.get("ips") or []
    return bool(naming.is_id(name) or name in ips or
                any(name.endswith("(%s)" % ip) for ip in ips) or
                (maker and name in (maker, "%s device" % maker)))


def native_vlan(port):
    """The VLAN of the port's untagged frames: its PVID, else its single untagged VLAN."""
    if port.get("pvid"):
        return port["pvid"]
    untagged = port.get("untagged") or []
    return untagged[0] if len(untagged) == 1 else None


AUDIO_KINDS = ("dante", "amplifier", "avb")

# Audio equipment known by its mDNS service, or else its name: (service, name pattern, maker,
# model, type). Sound Devices Astral advertises _astral and is named Astral_<serial number>.
AUDIO_PRODUCTS = [
    ("_astral", r"^astral[_-]", "Sound Devices", "Astral", "Wireless receiver"),
]


def audio_product(device):
    """(maker, model, type) of an audio device that the scan did not read as Dante or AVB,
    from its mDNS service or its name; or None."""
    services = {s.split(".")[0].lower().lstrip("_") for s in device.get("services") or []}
    names = [str(x).lower() for x in (device.get("name"), device.get("host")) if x]
    for service, pattern, maker, model, kind in AUDIO_PRODUCTS:
        if service.lstrip("_") in services or any(re.search(pattern, n) for n in names):
            return maker, model, kind
    return None


def _attach_lacoustics(raw, devices, by_ip, by_mac):
    """Each L-Acoustics amplifier's (or P1's) HTTP API reading on its device: by address, by
    MAC, or by its AVB entity ID."""
    for ip, reading in (raw.get("lacoustics") or {}).items():
        entity = _gm(reading.get("entity_id"))
        d = by_ip.get(ip) or by_mac.get(reading.get("mac") or "") or next(
            (x for x in devices if entity and _gm((x.get("avb") or {}).get("entity_id")) ==
             entity), None)
        if d is not None:
            d["lacoustics"] = reading
            if entity and "Milan" not in (d.get("protocols") or []):
                # (an AVB entity ID in its reading: a Milan device, though its AVB
                # announcement did not arrive while this scan listened)
                d["protocols"] = list(d.get("protocols") or []) + ["Milan"]
            plain = unresolved(d) or (d["kind"] in ("other", "network") and reading.get(
                "model") and d["name"].strip().lower() == str(reading["model"]).lower())
            if plain and (reading.get("name") or reading.get("model")):
                # (named only by its maker and address, or by its model alone over LLDP: its
                # own name and model from its API)
                d["name"] = reading.get("name") or reading["model"]
                d["model"] = d.get("model") or reading.get("model")
                d["manufacturer"] = "L-Acoustics"
                d["kind"] = "amplifier"


def _behind_neighbor(sw, a, device):
    """True when switch record `sw` hears an LLDP neighbor on attachment `a`'s port that is
    not `device` itself (another switch between them)."""
    if sw is None or a.get("if") is None:
        return False
    macs = {str(m).lower() for m in device.get("macs") or []}
    ips = set(device.get("ips") or [])
    for n in (sw.get("_raw") or sw).get("lldp") or []:
        if str(n.get("local_if")) != str(a["if"]):
            continue
        if str(n.get("chassis") or "").lower() in macs or ips & set(n.get("addresses") or []):
            continue
        return True
    return False


def is_lacoustics(d):
    """An L-Acoustics device (by its MAC or its maker), not this computer."""
    from . import lacoustics
    return d.get("kind") != "self" and (
        any(str(m).lower().startswith(lacoustics.OUI) for m in d.get("macs") or []) or
        "l-acoustics" in str(d.get("manufacturer") or "").lower())


def lacoustics_unread(d, raw, nets):
    """Why an L-Acoustics device was not read over its HTTP API: one sentence."""
    failed = raw.get("lacoustics_failed") or {}
    tried = [ip for ip in d.get("ips") or [] if ip in failed]
    if tried:
        return "No answer over the HTTP API at %s: %s." % (tried[0], failed[tried[0]])
    if not d.get("ips"):
        return ("Its address is not known: it was found only by its MAC address or over "
                "AVB, and no switch's LLDP table gives its address.")
    off = nets.off_subnet(d["ips"])
    if off:
        return ("Its address (%s) is not on this computer's subnet (%s), so its HTTP API "
                "cannot be reached." % (", ".join(d["ips"]), off))
    return ("Not asked in this scan: its address was not in this computer's ARP table or a "
            "read switch's LLDP table when the HTTP API reads ran (a quick rescan does not "
            "read switches or amplifiers). A full scan asks it.")


def _heard_port(mine, mac, heard, addresses, chassis, switches):
    """This computer's card heard a read switch over LLDP, on `heard["port"]`: when that
    switch's MAC table does not list the card (an LS10's table holds only its LLDP neighbors,
    and macOS sends no LLDP), the card is on that port."""
    sw = next((s for s in switches if s.get("ip") in addresses or
               (chassis and same_switch_mac(chassis, {str(s.get("mac") or "").lower()}))),
              None)
    # (its port ID, else its description: an LS10 may send its port number in either)
    names = [str(heard.get(k) or "").strip() for k in ("port", "port_descr")]
    names = [n for n in names if n]
    if sw is None or not names or (mac and mac.lower() in
                                   {str(m).lower() for m in sw.get("fdb") or {}}):
        return
    sw_id = "sw-" + _slug(sw["ip"])
    if any(a.get("switch") == sw_id for a in mine["attachments"]):
        return
    key = port = None
    for port in names:
        key = next((str(k) for k, p in (sw.get("ports") or {}).items()
                    if port.lower() in (str(k), str(p.get("name") or "").lower(),
                                        str(p.get("alias") or "").lower()) or
                    str(p.get("name") or "").lower() == "port %s" % port.lower()), None)
        if key is not None:
            break
    if key is None:
        return
    p = sw["ports"].get(key) or sw["ports"].get(int(key)) or {}
    mine["attachments"].append({"switch": sw_id, "if": int(key) if key.isdigit() else key,
                                "port": p.get("name") or port, "speed": p.get("speed"),
                                "up": p.get("up"), "in_errors": p.get("in_errors"),
                                "mac": mac, "network": None})


def _gm(text):
    """A gPTP clock identity as plain lower-case hex ("0x001B92FFFE000001" ->
    "001b92fffe000001")."""
    return str(text or "").lower().replace("0x", "").replace(":", "").replace("-", "")


def _avb_switch_networks(switches, devices):
    """{switch id: "primary" or "secondary"} for AVB switches whose network their address
    cannot tell (an L-Acoustics show: primary and secondary LS10s on one management subnet),
    from the amplifiers read over their HTTP API and their AVB interfaces:
    1. the gPTP grandmaster the switch follows: the amplifiers' primary or secondary one;
    2. the amplifiers' own ports (1 primary, 2 secondary) in their LLDP tables;
    3. the devices on it by the interface whose MAC is on its port."""
    votes = {}
    primary_gm, secondary_gm = set(), set()
    for d in devices:
        gm = ((d.get("lacoustics") or {}).get("clock") or {}).get("grandmaster") or {}
        if gm.get("primary"):
            primary_gm.add(_gm(gm["primary"]))
        if gm.get("secondary"):
            secondary_gm.add(_gm(gm["secondary"]))
    for sw in switches:
        gm = _gm((sw.get("info") or {}).get("gptp_grandmaster"))
        if gm and gm in secondary_gm - primary_gm:
            votes.setdefault(sw["id"], []).extend(["secondary"] * 3)
        elif gm and gm in primary_gm - secondary_gm:
            votes.setdefault(sw["id"], []).extend(["primary"] * 3)
    by_mac = {str(m).lower(): sw for sw in switches for m in [sw.get("mac")] if m}
    by_ip = {sw["ip"]: sw for sw in switches if sw.get("ip")}
    for d in devices:
        for n in (d.get("lacoustics") or {}).get("lldp") or []:
            side = {1: "primary", 2: "secondary"}.get(n.get("local_if"))
            sw = next((by_ip[a] for a in n.get("addresses") or [] if a in by_ip), None) or \
                by_mac.get(str(n.get("chassis") or "").lower())
            if side and sw is not None:
                votes.setdefault(sw["id"], []).append(side)
        for a in d["attachments"]:
            side = (d.get("mac_networks") or {}).get(a.get("mac"))
            if side and a.get("switch"):
                votes.setdefault(a["switch"], []).append(side)
    out = {}
    for sw_id, seen in votes.items():
        top = max(set(seen), key=seen.count)
        if seen.count(top) > len(seen) / 2:
            out[sw_id] = top
    return out


def _networks(nets, switches, links, devices, issues):
    """Primary and secondary (redundant) networks: the network of each switch, port and device,
    and any problems with the redundancy."""
    by_id = {sw["id"]: sw for sw in switches}
    hints = _avb_switch_networks(switches, devices)
    for sw in switches:
        sw["network"] = hints.get(sw["id"]) or nets.of(sw["ip"])
    # A switch whose own address is inconclusive (a management VLAN): judged by the devices
    # connected to it.
    for sw in switches:
        if sw["network"] is None:
            seen = [a["network"] for d in devices for a in d["attachments"]
                    if a["switch"] == sw["id"] and a.get("network")]
            if seen:
                sw["network"] = max(set(seen), key=seen.count)
    for d in devices:
        for a in d["attachments"]:
            if not a.get("network"):
                a["network"] = by_id[a["switch"]]["network"]
        found = {nets.of(ip) for ip in d["ips"]} | {a["network"] for a in d["attachments"]}
        d["networks"] = [n for n in ("primary", "secondary") if n in found]
    if not any("secondary" in d["networks"] for d in devices) and \
            not any(sw["network"] == "secondary" for sw in switches):
        return  # no secondary network here

    # The two networks must never meet: a cable between them, or one switch carrying both
    # (unless on separate VLANs), merges them and removes the redundancy.
    for link in links.values():
        a, b = by_id[link["a"]["switch"]], by_id[link["b"]["switch"]]
        if {a["network"], b["network"]} == {"primary", "secondary"}:
            _issue(issues, "error", "Primary and secondary networks are cabled together: %s "
                   "(%s) to %s (%s)" % (a["name"], a["network"], b["name"], b["network"]),
                   switch=a["id"])
    for sw in switches:
        on = {"primary": [], "secondary": []}
        vlans = {"primary": set(), "secondary": set()}
        for d in devices:
            if d["kind"] not in AUDIO_KINDS:
                continue
            for a in d["attachments"]:
                if a["switch"] == sw["id"] and a["network"] in on:
                    on[a["network"]].append(d["name"])
                    port = sw["ports"].get(str(a["if"]), {})
                    vlans[a["network"]].add(port.get("pvid"))
        # Separate only if every port's VLAN is known and none is shared by both networks.
        separate = None not in vlans["primary"] | vlans["secondary"] and \
            not vlans["primary"] & vlans["secondary"]
        if on["primary"] and on["secondary"] and not separate:
            _issue(issues, "error", "Primary and secondary networks meet on %s: primary %s; "
                   "secondary %s. Keep them on separate switches (or separate VLANs)"
                   % (sw["name"], few(on["primary"], 3), few(on["secondary"], 3)),
                   switch=sw["id"])

    # Redundant devices with one side missing.
    audio = [d for d in devices if d["kind"] in AUDIO_KINDS]
    milan_one = [d["name"] for d in audio if ((d.get("avb") or {}).get("milan") or {})
                 .get("redundancy") and len(d["networks"]) < 2]
    if milan_one:
        _issue(issues, "warning", "Redundancy lost: %s (one network link down)" % few(milan_one))
    secondary_only = [d["name"] for d in audio if d["networks"] == ["secondary"]]
    if secondary_only:
        _issue(issues, "warning", "Primary link down: %s" % few(secondary_only))
    primary_only = [d["name"] for d in audio if d["networks"] == ["primary"] and
                    d["name"] not in milan_one]
    if primary_only:
        _issue(issues, "warning", "Secondary link down: %s" % few(primary_only))


def _dante_status(devices, raw, issues):
    """Each Dante device's own status report (dantestatus.py, kept by the monitor), beside
    what the map measured itself: its clock against the PTP heard, its link speed against its
    switch port, and settings waiting for a reboot. Each device gets "dante_status" (the
    report) and, from it, "encoding", "aes67", "preferred_leader", "link_speed", "ddm_locked",
    "clock_sync", "clock_reported" (its own clock role) and "port_errors" (each port's receive
    and transmit errors since it started). "clock" stays what PTP showed."""
    reports = raw.get("dante_status") or {}
    leaders = [d for d in devices if (d.get("clock") or {}).get("role") == "leader"]
    for d in devices:
        status = next((reports[ip] for ip in d.get("ips") or [] if ip in reports), None)
        if not d.get("dante") or not status:
            continue
        d["dante_status"] = status
        name = d["name"]

        def add(severity, text):
            _issue(issues, severity, "%s: %s" % (name, text), device=d["id"])
        clock = status.get("clock")
        if clock:
            d["preferred_leader"] = clock.get("preferred_leader")
            d["clock_sync"] = clock.get("synchronized")
            measured = (d.get("clock") or {}).get("role")
            reported = clock.get("role")
            d["clock_reported"] = reported
            if measured and reported and measured != reported:
                add("warning", "PTP shows it as clock %s, but it reports clock %s"
                    % (measured, reported))
            if reported == "leader" and leaders and d not in leaders:
                add("warning", "reports itself clock leader; the leader heard on the network "
                    "is %s" % few([x["name"] for x in leaders], 3))
            if not clock.get("synchronized"):
                servo = clock.get("servo_state") or "state unknown"
                add("warning", "clock not synchronized (%s)" % servo)
            for i, state in enumerate(clock.get("ports") or []):
                if state == "faulty":
                    add("warning", "clock faulty on its %s port" % ("primary", "secondary")[
                        min(i, 1)])
        net = status.get("interfaces")
        if net:
            speed = net.get("link_speed")
            d["link_speed"] = speed
            port = next((a for a in d.get("attachments") or [] if a.get("speed")), None)
            if speed and port and port["speed"] != speed:
                add("warning", "reports a %d Mb/s link; its switch port (%s) shows %d Mb/s"
                    % (speed, port.get("port"), port["speed"]))
            elif speed and speed < GIGABIT and not port:
                add("warning", "reports a %d Mb/s link. Dante needs gigabit" % speed)
            if net.get("reboot_required"):
                add("info", "network settings changed; they apply after a reboot")
        stats = status.get("statistics")
        for port in (stats or {}).get("ports") or []:
            errors = [("%d receive" % port["rx_errors"]) if port["rx_errors"] else "",
                      ("%d transmit" % port["tx_errors"]) if port["tx_errors"] else ""]
            errors = [e for e in errors if e]
            if errors:
                add("warning", "%s errors on its %s port since it started (cable or switch "
                    "port?)" % (" and ".join(errors), port["interface"]))
            # Its speed against the switch port on the same network.
            switch_port = next((a for a in d.get("attachments") or [] if a.get("speed") and
                                (a.get("network") or "primary") == port["interface"]), None)
            if port["speed"] and switch_port and switch_port["speed"] != port["speed"] and \
                    port["speed"] != (net or {}).get("link_speed"):
                add("warning", "its %s port reports %d Mb/s; its switch port (%s) shows %d Mb/s"
                    % (port["interface"], port["speed"], switch_port.get("port"),
                       switch_port["speed"]))
        if stats:
            d["port_errors"] = {p["interface"]: p["rx_errors"] + p["tx_errors"]
                                for p in stats.get("ports") or []}
        for kind, label in (("sample_rate", "sample rate"), ("encoding", "encoding")):
            value = status.get(kind)
            if not value:
                continue
            if kind == "encoding":
                d["encoding"] = value.get("current")
            elif not d.get("sample_rate"):
                d["sample_rate"] = value.get("current")
            if value.get("requested") and value["requested"] != value.get("current"):
                add("info", "%s change to %s waits for a reboot" % (label, value["requested"]))
        aes67 = status.get("aes67")
        if aes67:
            d["aes67"] = aes67.get("current")
            if aes67.get("configured") != aes67.get("current"):
                add("info", "AES67 turns %s after a reboot" % ("on" if aes67.get("configured")
                                                               else "off"))
        lock = status.get("lock")
        if lock and lock.get("locked"):
            d["ddm_locked"] = True
            add("info", "locked by Dante Domain Manager: changes from this application are "
                "refused")


CROWDED_PORT = 3  # devices on one switch port, none of them a switch or access point


def _random_mac(mac):
    """A locally administered (random) MAC: a phone or computer on Wi-Fi."""
    digits = str(mac).replace(":", "").replace("-", "")
    return len(digits) == 12 and bool(int(digits[1], 16) & 0x2)


def _crowded_ports(switches, devices, issues):
    """A switch port with several devices on it and no switch, access point or router among
    them: the same devices on another read switch's port (a switch link not seen as one), on
    more than one VLAN or a trunk port (a VLAN-aware switch not read), else an unmanaged
    switch or a trunk to a switch not read."""
    by_id = {sw["id"]: sw for sw in switches}
    on_port = {}  # (switch id, port index) -> devices on it
    for device in devices:
        if device["kind"] == "group":
            continue
        for att in device["attachments"]:
            if att.get("if") is not None and att["switch"] in by_id:
                on_port.setdefault((att["switch"], att["if"]), []).append(device)
    for (sw_id, index), here in sorted(on_port.items(), key=lambda kv: str(kv[0])):
        hosts_ = len([d for d in here if d["kind"] != "self"]) + any(
            d["kind"] == "self" for d in here)  # (this computer's cards and VLANs: one host)
        wireless = [d for d in here if not d.get("protocols") and not d.get("dante") and
                    any(_random_mac(m) for m in d.get("macs") or [])]
        if hosts_ < CROWDED_PORT or any(
                d["kind"] == "network" or d.get("gear_role") == "Switch" for d in here) or \
                2 * len(wireless) >= len(here):  # (Wi-Fi clients: an access point)
            continue
        sw = by_id[sw_id]
        port = sw["ports"].get(str(index), {})
        where = "%s %s" % (sw["name"], port.get("name") or index)
        names = few(sorted(d["name"] for d in here), 3)
        elsewhere = sorted({by_id[a["switch"]]["name"] for d in here for a in d["attachments"]
                            if a["switch"] != sw_id and a["switch"] in by_id and
                            a.get("if") is not None})
        learned = (sw["_raw"].get("fdb_vlan") or {}) if sw.get("_raw") else {}
        vlans = sorted({str(learned[m]) for d in here for m in d["macs"] if learned.get(m)},
                       key=lambda v: (len(v), v))
        if elsewhere:
            _issue(issues, "warning", "%s: %d devices on one port (%s) are also on %s. The "
                   "link between the switches is not seen as a switch link: check the trunk and "
                   "LLDP on both ports" % (where, len(here), names, few(elsewhere, 2)),
                   switch=sw_id)
        elif len(vlans) > 1 or port.get("mode") == "trunk":
            _issue(issues, "warning", "%s: %d devices on one port (%s)%s, no switch found. A "
                   "VLAN-aware switch not read is behind it: add it, or check the trunk"
                   % (where, len(here), names, " on VLAN %s" % ", ".join(vlans)
                      if len(vlans) > 1 else ", a trunk port"), switch=sw_id)
        else:
            _issue(issues, "info", "%s: %d devices on one port (%s), no switch or access point "
                   "found. An unmanaged switch, or a trunk to a switch not read"
                   % (where, len(here), names), switch=sw_id)


def _check_switch_config(switches, links, uplinks, devices, issues):
    """Mark each port's role, give each device attachment its VLAN, and check for VLAN, trunk
    and multicast settings that break an audio network."""
    by_id = {sw["id"]: sw for sw in switches}
    for sw in switches:
        for index, other in uplinks[sw["id"]].items():
            port = sw["ports"].get(str(index))
            if port is not None:
                port["link_to"] = by_id[other]["name"]
        for port in sw["ports"].values():
            port["mode"] = port_mode(port)
            if port.get("shut_down"):
                _issue(issues, "error", "%s %s: shut down by the switch (%s). Fix the cause, then "
                       "enable the port again" % (sw["name"], port.get("name"), port["shut_down"]),
                       switch=sw["id"])
            if port.get("loop"):
                count = port.get("loop_count") or 0
                _issue(issues, "error", "%s %s: loop detected%s. Check for a cable plugged back "
                       "into the network" % (sw["name"], port.get("name"),
                                             " (%d times)" % count if count > 1 else ""),
                       switch=sw["id"])
            if port.get("duplex") == "half" and port.get("up"):
                _issue(issues, "warning", "%s %s: half duplex (auto-negotiation mismatch?)"
                       % (sw["name"], port.get("name")))
            cable = port.get("cable") or {}
            if cable.get("status") in ("open", "short") and (port.get("up") or
                                                             port.get("link_to")):
                where = "%s along" % units.length(cable["fault_m"]) \
                    if cable.get("fault_m") else "in the cable"
                _issue(issues, "warning", "%s %s: cable test found %s %s" % (
                    sw["name"], port.get("name"), "an open" if cable["status"] == "open"
                    else "a short", where), switch=sw["id"])
            # (Not from gPTP's link delay, which gives only an approximate length, ±8 m.)
            if (cable.get("max_m") or 0) > 90 and cable.get("source") != "gptp":
                _issue(issues, "warning", "%s %s: cable about %s long (Ethernet's limit is "
                       "100 m)" % (sw["name"], port.get("name"), cable_text(cable)),
                       switch=sw["id"])

    def where(sw, port):
        """"SW-CORE Port 6", for messages."""
        return "%s %s" % (sw["name"], port.get("name"))

    def vlan_name(sw, vid):
        """"VLAN 10 (Dante)", or "VLAN 10" when the switch reports no name."""
        name = sw["vlans"].get(str(vid), {}).get("name")
        return "VLAN %s%s" % (vid, " (%s)" % name if name else "")

    # Both ends of a switch link must carry the same VLANs, tagged in the same way.
    for link in links.values():
        a_sw, b_sw = by_id[link["a"]["switch"]], by_id[link["b"]["switch"]]
        a = a_sw["ports"].get(str(link["a"]["if"]))
        b = b_sw["ports"].get(str(link["b"]["if"]))
        if not a or not b or a.get("mode") is None or b.get("mode") is None:
            continue
        for vid in sorted(set(a["tagged"]) ^ set(b["tagged"])):
            has, lacks = ((a_sw, a), (b_sw, b)) if vid in a["tagged"] else ((b_sw, b), (a_sw, a))
            _issue(issues, "error", "%s is tagged on %s but not on %s: it does not cross that "
                   "link" % (vlan_name(has[0], vid), where(*has), where(*lacks)),
                   switch=has[0]["id"])
        # Untagged frames must belong to the same VLAN at both ends.
        if native_vlan(a) and native_vlan(b) and native_vlan(a) != native_vlan(b):
            _issue(issues, "error", "Native VLAN mismatch on the link %s ↔ %s: VLAN %s and VLAN %s"
                   % (where(a_sw, a), where(b_sw, b), native_vlan(a), native_vlan(b)),
                   switch=a_sw["id"])
        if a.get("lag") and not b.get("lag") or b.get("lag") and not a.get("lag"):
            _issue(issues, "warning", "Link %s ↔ %s is in a LAG at one end only"
                   % (where(a_sw, a), where(b_sw, b)), switch=a_sw["id"])

    # Each device's VLAN, from the port it is on.
    dante_vlans = {}
    eee_on, untrusted = {}, {}  # switch id -> {port name: device name}
    for device in devices:
        for att in device["attachments"]:
            sw = by_id[att["switch"]]
            port = sw["ports"].get(str(att["if"]), {})
            if device["kind"] not in ("other", "self", "group"):
                if port.get("eee"):
                    eee_on.setdefault(sw["id"], {})[port.get("name")] = device["name"]
                # (An inbound service policy can classify Dante's DSCP values itself.)
                if device.get("dante") and port.get("qos_trust") not in (None, "DSCP") and \
                        not port.get("policy_in"):
                    untrusted.setdefault(sw["id"], {})[port.get("name")] = device["name"]
            if port.get("mode") is None:
                continue
            att["vlan"] = native_vlan(port)
            att["tagged"] = port["tagged"]
            att["mode"] = port["mode"]
            att["lag"] = port.get("lag")  # (a LAG member port: its group)
            if device["kind"] in ("other", "self", "group") or not device.get("dante"):
                continue
            if att["vlan"] and att.get("network") != "secondary":
                on = dante_vlans.setdefault(device["id"], (device["name"], []))[1]
                if att["vlan"] not in on:
                    on.append(att["vlan"])
            if port.get("out_discards"):
                _issue(issues, "warning", "%s drops outbound frames to %s (QoS or overload?)"
                       % (where(sw, port), device["name"]),
                       device=device["id"], counter={
                           "key": "%s:%s:out_discards" % (sw["id"], port.get("name")),
                           "value": port["out_discards"]})
    # Energy Efficient Ethernet sleeps the link between frames: PTP timing suffers.
    for sw in switches:
        ports = list(dict.fromkeys([p.get("name") for p in sw["ports"].values()
                                    if p.get("eee") and p.get("link_to")] +
                                   list(eee_on.get(sw["id"], {}))))
        if ports:
            _issue(issues, "warning", "%s: Energy Efficient Ethernet (EEE) is on for %s. Turn it "
                   "off on audio ports and switch links: it disturbs PTP clock sync"
                   % (sw["name"], few(ports, 4)), switch=sw["id"])
        trust = {}  # trust mode -> Dante ports with it
        for name in untrusted.get(sw["id"], {}):
            mode = next(p.get("qos_trust") for p in sw["ports"].values() if p.get("name") == name)
            trust.setdefault(mode, []).append(name)
        for mode, ports in sorted(trust.items()):
            _issue(issues, "warning", "%s: %s %s %s, not DSCP: Dante's clock and audio priority "
                   "is not used. Set QoS trust to DSCP on Dante ports"
                   % (sw["name"], few(ports, 4), "is" if len(ports) == 1 else "are",
                      mode if mode == "untrusted" else "set to trust " + mode),
                   switch=sw["id"])
    # A device on several VLANs (a computer with Dante on one card and another card on the
    # management network) counts once: on the VLAN of the other Dante devices.
    single = {}
    for name, vids in dante_vlans.values():
        if len(vids) == 1:
            single[vids[0]] = single.get(vids[0], 0) + 1
    by_vlan = {}
    for name, vids in dante_vlans.values():
        vid = max(vids, key=lambda v: (single.get(v, 0), -vids.index(v)))
        by_vlan.setdefault(vid, []).append(name)
    if len(by_vlan) > 1:
        _issue(issues, "warning", "Dante devices are on %d VLANs: %s. Devices only see each "
               "other within a VLAN" % (len(by_vlan), "; ".join(
                   "VLAN %s: %s" % (vid, few(names, 3))
                   for vid, names in sorted(by_vlan.items(), key=lambda kv: -len(kv[1])))))

    # IGMP snooping requires one querier per VLAN, or multicast streams stop after a few minutes.
    # A VLAN counts on a switch with ports in it other than its links to other switches and a
    # GigaCore's ISL ports (which carry every group: its unused groups are only there).
    snooped = {}
    for sw in switches:
        links_here = {str(i) for i in uplinks.get(sw["id"], {})} | \
            {str(i) for i, p in sw["ports"].items() if p.get("member_type") == "trunk"}
        for vid, vlan in sw["vlans"].items():
            igmp = vlan.get("igmp")
            members = {str(i) for i in (vlan.get("untagged") or []) + (vlan.get("tagged") or [])}
            if not members - links_here:
                continue
            if igmp and igmp["snooping"]:
                entry = snooped.setdefault(vid, {"switches": [], "queriers": set()})
                entry["switches"].append(sw)
                # Elected (SNMP), or turned on where the switch gives no state (command line,
                # GigaCore): a querier.
                if igmp.get("querier_state") == "querier" or \
                        (igmp.get("querier_state") is None and igmp.get("querier")):
                    entry["queriers"].add(igmp.get("querier_address") or sw["name"])
                if igmp.get("last_querier"):
                    entry["queriers"].add(igmp["last_querier"])
    for vid, entry in sorted(snooped.items(), key=lambda kv: int(kv[0])):
        if not entry["queriers"]:
            sw = entry["switches"][0]
            _issue(issues, "error", "%s: IGMP snooping on (%s) with no querier. Multicast will "
                                    "stop. Enable the querier on one switch"
                   % (vlan_name(sw, vid), few([s["name"] for s in entry["switches"]], 3)),
                   switch=sw["id"])
    # PoE: warn above 90% of the budget.
    for sw in switches:
        poe = sw.get("poe")
        if poe and poe.get("power_w") and poe.get("used_w", 0) > 0.9 * poe["power_w"]:
            _issue(issues, "warning", "%s uses %d W of its %d W PoE budget"
                   % (sw["name"], poe["used_w"], poe["power_w"]), switch=sw["id"])


def has_secondary(model):
    """True if the network has a secondary (redundant) network."""
    return bool(model) and (any(s.get("network") == "secondary" for s in model["switches"]) or
                            any("secondary" in (d.get("networks") or [])
                                for d in model["devices"]))


def network_model(model, network):
    """The model as the map shows it for one network ("primary" or "secondary"): that
    network's switches and links, and the devices on it with their ports there. For "both",
    or a network without a secondary, the whole model."""
    if not model or network not in ("primary", "secondary") or not has_secondary(model):
        return model
    keep = {s["id"] for s in model["switches"] if s.get("network") in (network, None)}
    out = dict(model)
    out["switches"] = [s for s in model["switches"] if s["id"] in keep]
    out["links"] = [k for k in model["links"]
                    if k["a"]["switch"] in keep and k["b"]["switch"] in keep]
    devices = []
    for d in model["devices"]:
        nets = d.get("networks") or []
        if (nets and network not in nets) or (not nets and network == "secondary"):
            continue
        devices.append(dict(d, attachments=[a for a in d["attachments"] if a["switch"] in keep
                                            and a.get("network") in (network, None)]))
    out["devices"] = devices
    return out


def primary_attachment(device):
    """The port a device is on, on the primary network (or its first port, if unknown)."""
    atts = device.get("attachments") or []
    return next((a for a in atts if a.get("network") != "secondary"), atts[0] if atts else {})


def by_id_name(items, item_id):
    """The name of the device or switch with this id, or None."""
    for item in items:
        if item["id"] == item_id:
            return item["name"]
    return None
