"""Intercom systems: which devices they are, how each is read, and what to report about them.

    System                         Read with                      Shown
    Clear-Com FreeSpeak II base,   CCM (ccm.py): HTTP; Arcadia    beltpacks, stations,
      HelixNet, LQ, Arcadia,         and Edge with a login (in      transceivers, channels,
      FreeSpeak Edge                 Settings → Device Logins)      roles (keys, settings),
                                                                    ports
    Clear-Com FreeSpeak II on an   (none: configured in EHX only)   what the map knows
      Eclipse frame (E-IPA)
    Riedel Artist (and Bolero in   RRCS (rrcs.py), on the gateway   ports, conferences
      integrated mode)               addresses set in Settings
    Riedel Artist, through its     SNMP (artistagent.py), on the   alarms, node and client
      Artist SNMP Agent              agent set in Settings →         card counts, connection
                                     Device Logins
    Riedel SmartPanel              WebSocket (smartpanel.py), on    panel type, firmware,
                                     every Riedel device not set     health, alarms, Artist
                                     as an RRCS gateway              connection, interfaces,
                                                                     PTP
    Riedel Bolero, standalone      Bonjour (its web page), SAP      antennas, AES67 streams,
                                     (its AES67 streams), PTP        web page
    RTS ODIN and OMNEO devices,     AES70 (aes70.py), on the port    model, serial number,
      any AES70 device               announced as _oca._tcp          firmware, state
    Green-GO                       OSC (greengo.py), with Green-    channels: talk, call, cue,
                                     GO's OSC remote script loaded   listen, levels
    Pliant CrewCom                 (none: no network interface)     what the map knows

Everything is read only. The results go into the raw scan as raw["comms"] ({ip: result}) and
raw["sap"] (the AES67 streams heard); topology.build() attaches each result to its device
and adds the issues below."""

from . import units
import concurrent.futures
import re
import socket
import struct
import time

from . import aes70, artistagent, ccm, glensound, greengo, logins as logins_, rrcs, \
    smartpanel

LOW_BATTERY = 20  # percent: a beltpack below it is reported
WEAK_LINK = 30  # link quality (percent) below which a beltpack's radio link is reported
SAP_SECONDS = 32  # SAP announcements repeat every 30 s

NAMES = {"ccm": "Clear-Com CCM", "eipa": "Clear-Com FreeSpeak II (Eclipse)",
         "rrcs": "Riedel Artist (RRCS)", "bolero": "Riedel Bolero", "aes70": "OMNEO (AES70)",
         "greengo": "Green-GO", "pliant": "Pliant CrewCom",
         "smartpanel": "Riedel SmartPanel", "artist": "Riedel Artist (SNMP Agent)",
         "glensound": "Glensound"}
# What cannot be read, and why: shown in the Config tab.
UNREADABLE = {
    "eipa": "FreeSpeak II on an Eclipse frame is configured in EHX only: it has no network "
            "interface to read beltpacks from. The frame and its transceivers are on the map.",
    "pliant": "Pliant CrewCom has no network interface to read: it is configured with "
              "CrewWare over USB. The control unit is on the map.",
}


DANTE_INTERFACE = ("This is the station's Dante interface: its CCM page is on the station's "
                   "management port, at another address, and is read there.")
OTHER_INTERFACE = ("This is %s's %s port: its CCM page is on the station's management port, "
                   "at another address, and is read there.")
PORT_NAMES = {"aes67": "AES67", "danteprim": "Dante primary", "dantesec": "Dante secondary",
              "dante": "Dante", "ivc": "IVC"}


def _text(device):
    return " ".join(str(device.get(k) or "") for k in (
        "manufacturer", "model", "name", "original_name", "host", "descr", "subtitle"))


def classify(device, mdns_host=None):
    """The intercom system a map device belongs to (a key of NAMES), or None."""
    text = _text(device)
    names = " ".join((mdns_host or {}).get("names") or [])
    services = set(device.get("services") or []) | set((mdns_host or {}).get("services") or [])
    # (a Divine reports its maker and service cut to 8 letters: "Glensoun")
    if re.search(r"glensoun", text + " " + names, re.I) or \
            any("glensoun" in str(x).lower() for x in services):
        return "glensound"
    if re.search(r"bolero", text + " " + names, re.I):
        return "bolero"
    if re.search(r"green-?go|\bggo\b", text, re.I):
        return "greengo"
    if re.search(r"pliant|crewcom", text, re.I):
        return "pliant"
    if re.search(r"clear[- ]?com|\bhme\b", text, re.I):
        if re.search(r"e-?ipa|eclipse", text, re.I):
            return "eipa"
        return "ccm"
    if "_oca" in services:
        return "aes70"
    if re.search(r"\brts\b|telex|omneo|\bodin\b", text, re.I):
        return "aes70"
    if re.search(r"riedel|\bartist\b", text, re.I):
        return "rrcs"
    return None


def candidates(model, raw):
    """[(ip, system, device id)] of the map's intercom devices."""
    hosts = {}
    for h in (raw.get("mdns_hosts") or {}).values():
        for ip in h.get("ips") or []:
            hosts[ip] = h
    out = []
    for d in model.get("devices") or []:
        ip = (d.get("ips") or [None])[0]
        if not ip:
            continue
        system = classify(d, hosts.get(ip))
        if not system and (d.get("dante") or d.get("kind") == "dante") and \
                may_be_glensound(d):
            system = PROBE_GLENSOUND  # (a Glensound device whose Dante name does not say so)
        if system:
            out.append((ip, system, d["id"]))
    return out


PROBE_GLENSOUND = "glensound?"  # a Dante device asked whether it is a Glensound device

# Makers a Dante device can name that are not Glensound (its model or name says so).
OTHER_MAKERS = re.compile(
    r"powersoft|powersft|l-acoustics|lacoustics|d&b|lab\.?gruppen|shure|sennheiser|yamaha|"
    r"focusrite|rednet|riedel|clear-?com|green-?go|meyer|digico|allen ?& ?heath|avid|"
    r"midas|behringer|bosch|rts|sound ?devices|qsc|biamp|symetrix|nexo|adamson", re.I)


def may_be_glensound(device):
    """True for a Dante device worth asking whether it is a Glensound device: its maker is
    not given, or is Audinate (the Dante module's maker) or Glensound. An amplifier, a
    wireless receiver, or a device another maker names is not asked."""
    if device.get("kind") == "amplifier" or device.get("unica") is not None or \
            device.get("lacoustics") or device.get("wireless"):
        return False
    maker = str(device.get("manufacturer") or "").strip().lower()
    if maker and not maker.startswith("audinate") and "glensoun" not in maker:
        return False
    return not OTHER_MAKERS.search(" ".join(str(device.get(k) or "") for k in (
        "model", "subtitle", "descr")))


def rrcs_servers(text_or_list):
    """RRCS gateways from the setting: "10.0.0.5, 10.0.0.6:8193" -> [(host, port)]."""
    items = text_or_list if isinstance(text_or_list, (list, tuple)) else \
        re.split(r"[\s,;]+", text_or_list or "")
    out = []
    for item in items:
        host, _, port = str(item).strip().partition(":")
        if host:
            out.append((host, int(port) if port.isdigit() else rrcs.PORT))
    return out


def artist_agents(logins):
    """The Artist SNMP Agents set in Settings → Device Logins: [(address, community)]."""
    out = []
    for login in logins or []:
        address = str(login.get("ip") or login.get("device") or "").strip()
        if login.get("kind") == "artist" and address:
            out.append((address, login.get("user") or "public"))
    return out


def read_one(ip, system, raw, greengo_port=greengo.PORT, timeout=3.0, logins=None,
             ccm_login=None, standard=()):
    """Read one intercom device: its result (with "system"), or {"system", "error"}.
    `logins`: Settings → Device Logins (a CCM station's own user and password); `ccm_login`:
    (user, password) for every CCM station without its own (else the factory login)."""
    try:
        if system == "ccm":
            # The standard logins (when Clear-Com stations are ticked), the factory login,
            # then the user's (the station's own, then the CCM default from Settings); the
            # next only when one is refused.
            mine = [{"user": ccm_login[0], "password": ccm_login[1]}] \
                if ccm_login and ccm_login[0] else []
            tries = logins_.candidates(logins, "ccm", ip, logins_.FACTORY_CCM_LOGIN,
                                       standard, mine)
            for i, credentials in enumerate(tries):
                try:
                    result = ccm.read(ip, timeout=timeout, credentials=credentials)
                except ccm.CcmError as err:
                    if "login refused" not in str(err) or i == len(tries) - 1:
                        raise
                    continue
                logins_.worked("ccm", ip, credentials)
                return result
        if system == "aes70":
            # Its announced port (_oca._tcp), else the one it announced earlier, else the
            # port AES70 devices commonly use (a V-ODIN does not always announce one).
            port = _oca_port(raw, ip) or _OCA_PORTS.get(ip)
            if port:
                _OCA_PORTS[ip] = port
                return aes70.read(ip, port, timeout=timeout)
            try:
                result = aes70.read(ip, OCA_DEFAULT_PORT, timeout=timeout)
            except (aes70.Aes70Error, OSError):
                return {"system": "aes70", "error": "no AES70 port announced (_oca._tcp), and "
                        "none answers on port %d" % OCA_DEFAULT_PORT}
            _OCA_PORTS[ip] = OCA_DEFAULT_PORT
            return result
        if system == "greengo":
            return greengo.read(ip, greengo_port, timeout=timeout)
        if system == "rrcs":
            host, _, port = ip.partition(":")
            return rrcs.read(host, int(port) if port else rrcs.PORT, timeout=timeout)
        if system == PROBE_GLENSOUND:  # (no answer to GetInfo: not a Glensound device)
            try:
                return glensound.read(ip, timeout=0.5, logins=logins)
            except (glensound.NotGlensound, glensound.GlensoundError, OSError):
                return None  # (only a guess: no answer is not a problem to show)
        if system == "glensound":
            return glensound.read(ip, timeout=min(timeout, 2.0), logins=logins)
        if system == "bolero":
            return {"system": "bolero", "web": "http://%s/" % ip}
        if system == "artist":
            host, _, port = ip.partition(":")
            community = dict(artist_agents(logins)).get(ip, "public")
            return artistagent.read(host, community, int(port) if port else 161, timeout)
        if system == "smartpanel":  # (a Riedel device with no WebSocket: not a panel)
            try:
                return smartpanel.read(ip, timeout=timeout)
            except (smartpanel.SmartPanelError, OSError):
                return None
        return {"system": system}  # identified only (UNREADABLE says why)
    except (ccm.CcmError, aes70.Aes70Error, greengo.GreenGoError, rrcs.RrcsError,
            artistagent.ArtistAgentError, glensound.GlensoundError, OSError) as err:
        return {"system": system, "error": str(err)}


def send_change(ip, reading, label, value, logins=None, ccm_login=None, standard=(),
                timeout=3.0, log_in=None):
    """Send one intercom change (intercomedit.py) to a Clear-Com station, logged in as its
    reading was (else with the logins its reading would try). Raises ccm.CcmError."""
    from . import intercomedit
    if (reading or {}).get("system") != "ccm":  # (RRCS and Green-GO's script ask no login)
        return intercomedit.send(ip, reading, label, value, None, timeout)
    log_in = log_in or ccm.login
    try:
        return intercomedit.send(ip, reading, label, value, ccm.token_for(ip), timeout)
    except ccm.CcmError as err:
        if err.status not in (401, 403):
            raise
    mine = [{"user": ccm_login[0], "password": ccm_login[1]}] if ccm_login and ccm_login[0] \
        else []
    tries = logins_.candidates(logins, "ccm", ip, logins_.FACTORY_CCM_LOGIN, standard, mine)
    for user, password in tries:
        try:
            token = log_in(ip, user, password, timeout)
        except ccm.CcmError:
            continue
        ccm._TOKENS[ip] = token
        logins_.worked("ccm", ip, (user, password))
        return intercomedit.send(ip, reading, label, value, token, timeout)
    raise ccm.CcmError("login refused: set the station's user and password in Settings → "
                       "Device Logins (Clear-Com CCM)", 401)


OCA_DEFAULT_PORT = 65000  # AES70 (OCP.1) where a device announces no port
_OCA_PORTS = {}  # {ip: the AES70 port it announced or answered on}: kept between scans


def _oca_port(raw, ip):
    for h in (raw.get("mdns_hosts") or {}).values():
        if ip in (h.get("ips") or []):
            port = (h.get("ports") or {}).get("_oca")
            if port:
                return port
    return None


def read_all(model, raw, servers=(), greengo_port=greengo.PORT, timeout=3.0, read=None,
             workers=8, logins=None, ccm_login=None, standard=()):
    """Read every intercom device on the map, and the RRCS gateways set in Settings:
    {ip: result}. `read(ip, system)`: for tests."""
    read = read or (lambda ip, system: read_one(ip, system, raw, greengo_port, timeout,
                                                logins, ccm_login, standard))
    jobs = {ip: system for ip, system, _ in candidates(model, raw)}
    for host, port in servers:
        jobs[host if port == rrcs.PORT else "%s:%d" % (host, port)] = "rrcs"
    # A Riedel device found on the map is read over RRCS only when it is a gateway in Settings;
    # otherwise as a SmartPanel, over its WebSocket (a device without one is left as it is).
    gateways = {h if p == rrcs.PORT else "%s:%d" % (h, p) for h, p in servers}
    jobs = {ip: s if s != "rrcs" or ip in gateways else "smartpanel"
            for ip, s in jobs.items()}
    for address, _ in artist_agents(logins):  # (the agent's computer is read as the agent)
        jobs[address] = "artist"
    if not jobs:
        return {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {ip: pool.submit(read, ip, system) for ip, system in jobs.items()}
    found = {ip: f.result() for ip, f in futures.items()}
    return {ip: r for ip, r in found.items() if r is not None}


def listen_sap(duration=SAP_SECONDS, interface_ip=None, sock=None):
    """AES67 streams announced over SAP (239.255.255.255:9875) while listening:
    {origin ip: [{"name", "multicast", "port", "rate", "channels", "ptp_clock", "domain"}]}."""
    from .bridge import aes67
    own = sock is None
    if own:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
            except OSError:
                pass
        sock.bind(("", aes67.SAP_PORT))
        group = socket.inet_aton(aes67.SAP_ADDRESS)
        local = socket.inet_aton(interface_ip or "0.0.0.0")
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                        struct.pack("4s4s", group, local))
    streams = {}
    deadline = time.monotonic() + duration
    try:
        sock.settimeout(0.5)
        while time.monotonic() < deadline:
            try:
                packet, _ = sock.recvfrom(4096)
            except (socket.timeout, ConnectionResetError):
                continue
            sap = aes67.parse_sap(packet)
            if not sap or sap["delete"] or "sdp" not in sap["type"]:
                continue
            sdp = aes67.parse_sdp(sap["sdp"])
            entry = {k: sdp.get(k) for k in ("name", "multicast", "port", "rate", "channels",
                                             "ptp_clock", "domain")}
            found = streams.setdefault(sdp.get("origin") or sap["origin"], [])
            if entry not in found:
                found.append(entry)
    finally:
        if own:
            sock.close()
    return streams


# --- the map -----------------------------------------------------------------------------

def attach(model, raw, issue):
    """Attach the intercom results to the map's devices (device["comms"]), list them in
    model["comms"], and report their problems with `issue(severity, text, **refs)`."""
    if "comms" not in raw:  # intercom systems not read (Settings → Beta): nothing to show
        model["comms"] = []
        return
    results = raw.get("comms") or {}
    sap = raw.get("sap") or {}
    hosts = {}
    for h in (raw.get("mdns_hosts") or {}).values():
        for ip in h.get("ips") or []:
            hosts[ip] = h
    by_ip = {ip: d for d in model["devices"] for ip in d.get("ips") or []}
    # The ports read stations report as their own, other than their management port (an
    # Arcadia's AES67 and Dante ports): {MAC: (station's address, port name)}.
    own_ports = {}
    for key, r in results.items():
        if r.get("system") == "ccm" and not r.get("error"):
            for i in r.get("interfaces") or []:
                if i.get("mac") and i.get("name") != "admin" and \
                        i.get("ip") != key.partition(":")[0]:
                    own_ports[i["mac"].lower()] = (key.partition(":")[0], i.get("name"))
    entries = []
    for d in model["devices"]:
        ip = (d.get("ips") or [None])[0]
        system = classify(d, hosts.get(ip)) if ip else None
        result = results.get(ip) if ip else None
        if result and result.get("system") == "artist":
            result = None  # (shown on the Artist frame, below: not on the agent's computer)
        if result:
            system = result.get("system") or system
        if not system:
            continue
        info = dict(result or {"system": system})
        # An intercom device is an intercom device, whatever else its names suggest (a
        # Clear-Com station with only a web page was "Other"); a CCM station's model from what
        # it reports, else from its host name (CC-ARC-…: an Arcadia).
        if d["kind"] == "other":
            d["role"] = "Intercom"
        if system == "ccm":
            named = info.get("model") or ccm.station_model(d.get("host"))
            generic = str(d.get("model") or "").strip().lower() in (
                "", "clear-com", "clearcom", (d.get("manufacturer") or "").lower())
            if named and generic:
                d["model"] = named
        if system == "aes70" and info.get("model") and (  # RTS / OMNEO: "V-ODIN"
                not d.get("model") or str(d["model"]).startswith("_") or
                str(d["model"]).strip().lower() == str(d.get("manufacturer") or "").lower()):
            d["model"] = info["model"]
        if system == "glensound" and info.get("model") and (
                str(d.get("model") or "").strip().lower().startswith(("glensoun", "_")) or
                not d.get("model")):
            d["model"] = info["model"]
        if system == "smartpanel":  # its panel type as its model ("RSP-2318")
            if info.get("panel_type") and str(d.get("model") or "").strip().lower() in (
                    "", "riedel", (d.get("manufacturer") or "").lower()):
                d["model"] = info["panel_type"]
        if system == "bolero":
            info.setdefault("web", "http://%s/" % ip)
            info["streams"] = sap.get(ip, [])
        if system in UNREADABLE:
            info["note"] = UNREADABLE[system]
        elif system == "rrcs" and not result:
            info["note"] = ("Artist is read through its RRCS gateway: add the gateway's "
                            "address in Settings → Beta → RRCS Gateways.")
        elif system == "ccm" and "refused" in str(info.get("error") or "") and \
                (d.get("dante") or "Dante" in (d.get("protocols") or [])):
            # A station's Dante interface (an Arcadia has its own Dante ports): its CCM page
            # is on the station's management port, at another address. Not a problem.
            info.pop("error")
            info["note"] = DANTE_INTERFACE
        elif system == "ccm" and info.get("error") and any(
                m.lower() in own_ports for m in d.get("macs") or []):
            # Another port of a station read at its management address: not a problem.
            station, port = next(own_ports[m.lower()] for m in d["macs"]
                                 if m.lower() in own_ports)
            info.pop("error")
            owner = by_ip.get(station)
            info["note"] = DANTE_INTERFACE if "dante" in str(port) else OTHER_INTERFACE % (
                owner["name"] if owner else station, PORT_NAMES.get(port, port))
        d["comms"] = info
        entries.append({"device": d["id"], "ip": ip, "name": d["name"], "system": system,
                        "title": NAMES.get(system, system)})
    _attach_artist(model, results, entries)
    for key, result in results.items():  # RRCS gateways not otherwise on the map
        if result.get("system") == "artist":
            continue
        host = key.partition(":")[0]
        if host in by_ip and by_ip[host].get("comms"):
            continue
        if host in by_ip:
            by_ip[host]["comms"] = result
            entries.append({"device": by_ip[host]["id"], "ip": key, "name": by_ip[host]["name"],
                            "system": result.get("system"),
                            "title": NAMES.get(result.get("system"), "")})
        elif result.get("system") == "rrcs":
            entries.append({"device": None, "ip": key, "name": "RRCS %s" % key,
                            "system": "rrcs", "title": NAMES["rrcs"], "data": result})
    model["comms"] = sorted(entries, key=lambda e: (e["title"], e["name"].lower()))
    for e in model["comms"]:
        data = e.get("data") or by_ip.get(e["ip"].partition(":")[0], {}).get("comms") or {}
        name = "Artist" if e["system"] == "artist" else e["name"]
        for severity, text in problems(name, data):
            issue(severity, text, **({"device": e["device"]} if e["device"] else {}))
    _bolero_clock(model, issue)


def _attach_artist(model, results, entries):
    """The Artist SNMP Agent's reading, on the Artist frame: its first controller (joined to
    the frame later), else a device already named an Artist frame, else listed on its own."""
    agents = [(key, r) for key, r in results.items() if r.get("system") == "artist"]
    if not agents:
        return
    devices = model["devices"]
    controllers = [d for d in devices if d.get("model") == "Artist controller"]
    frames = [d for d in devices if d.get("model") == "Artist frame"]
    target = (sorted(controllers, key=lambda d: d.get("controller") != "Primary") or
              frames or [None])[0]
    for n, (key, result) in enumerate(agents):
        mine = (target or {}).get("comms") or {}
        if n == 0 and target is not None and (not mine or mine.get("note") or
                                              mine.get("error") or not mine.get("system")):
            target["comms"] = dict(result)
            entries[:] = [e for e in entries if e["device"] != target["id"]]
            entries.append({"device": target["id"], "ip": key, "name": target["name"],
                            "system": "artist", "title": NAMES["artist"], "data": result})
        else:
            entries.append({"device": None, "ip": key, "name": "Artist SNMP Agent %s" % key,
                            "system": "artist", "title": NAMES["artist"], "data": result})


# A reader's error in plain words: the cause, not the request it happened in.
ERROR_WORDS = ((r"timed? ?out", "no answer in time; it is read again on the next scan"),
               (r"refused", "it refused the connection"),
               (r"no route to host|host is down|unreachable",
                "not reachable from this computer (no card on its network, or it is off)"),
               (r"name or service not known|nodename nor servname",
                "its name could not be looked up"))


def error_text(error):
    """A reading's error as shown: "/api/1/devices/1/liveStatus: timed out" -> "no answer in
    time; ...". An error with no plain wording is shown without the request's path."""
    text = re.sub(r"^\s*(GET |POST )?/\S*:\s*", "", str(error or ""))
    for pattern, words in ERROR_WORDS:
        if re.search(pattern, text, re.I):
            return words
    return text


TEMP_MARGIN = 5  # °C: a station's temperature this close to its limit is a warning


def problems(name, data):
    """[(severity, text)] about one intercom device's reading."""
    out = []
    system = data.get("system")
    if data.get("error") and system not in ("bolero",):
        out.append(("info", "%s (%s): not read: %s" % (
            name, NAMES.get(system, system), error_text(data["error"]))))
        return out
    if system == "ccm":
        for h in data.get("health") or []:
            if h["kind"] == "temperature" and h.get("value") is not None:
                if h.get("fault") or (h.get("limit") and h["value"] >= h["limit"]):
                    out.append(("error", "%s: %s over temperature (%s, limit %s)" % (
                        name, h["sensor"], units.temp(h["value"]), units.temp(h.get("limit")))))
                elif h.get("limit") and h["value"] >= h["limit"] - TEMP_MARGIN:
                    out.append(("warning", "%s: %s at %s, near its limit (%s)" % (
                        name, h["sensor"], units.temp(h["value"]), units.temp(h["limit"]))))
            elif h["kind"] == "fan" and h.get("fault"):
                out.append(("error", "%s: %s failed" % (name, h["sensor"])))
        for b in data.get("beltpacks") or []:
            who = b.get("label") or "Beltpack"
            if b.get("role"):
                who += " (%s)" % b["role"]
            if b.get("online") and isinstance(b.get("battery"), (int, float)) and \
                    b["battery"] < LOW_BATTERY:
                out.append(("warning", "%s: %s battery %d%%" % (name, who, b["battery"])))
            if b.get("online") and isinstance(b.get("link"), (int, float)) and \
                    b["link"] < WEAK_LINK:
                out.append(("warning", "%s: %s weak radio link (%d%%)" % (name, who, b["link"])))
        for t in data.get("transceivers") or []:
            if t.get("online") is False:
                out.append(("warning", "%s: transceiver %s offline" % (
                    name, t.get("label") or t.get("id"))))
    elif system == "rrcs":
        if data.get("connected") is False:
            out.append(("error", "%s: the RRCS gateway is not connected to Artist" % name))
    elif system == "artist":
        out += artistagent.problems(name, data)
    elif system == "glensound":
        out += glensound.problems(name, data)
    elif system == "aes70":
        state = str(data.get("state") or "")
        if state and state != "Operational":
            out.append(("warning", "%s: state %s" % (name, state)))
        if data.get("reset_cause") == "Internal error":
            out.append(("warning", "%s: restarted after an internal error" % name))
        if data.get("power") in ("Standby", "Off"):
            out.append(("info", "%s: power %s" % (name, data["power"].lower())))
    elif system == "smartpanel":
        if smartpanel.connected(data.get("artist_connection")) is False:
            out.append(("error", "%s: not connected to Artist (%s)" % (
                name, data["artist_connection"])))
        if smartpanel.healthy(data.get("health")) is False:
            out.append(("warning", "%s: health %s" % (name, data["health"])))
        for alarm in data.get("alarms") or []:
            out.append(("warning", "%s: alarm: %s" % (name, alarm)))
        for i in data.get("interfaces") or []:
            # (Media 1 only: Media 2 is unused on a panel without a redundant network)
            if i.get("name") == "Media 1" and i.get("link") and \
                    str(i["link"]).lower() not in ("up", "connected", "linkup", "link up"):
                out.append(("warning", "%s: %s link %s" % (name, i["name"], i["link"])))
    return out


def key_text(key, options=True):
    """A role's key as text: "Key 1: Production, Camera (Talk Mode: Latching)"; a reply key
    says so. Without `options`: "Key 1: Production, Camera"."""
    channels = ", ".join(key.get("channel_names") or [str(c) for c in key.get("channels") or []])
    options = ", ".join("%s: %s" % (n, v) for n, v in key.get("options") or [] if v != "") \
        if options else ""
    text = "Key %s: %s" % ("" if key.get("key") is None else key["key"],
                           channels or "No channel")
    if key.get("reply"):
        text += " (reply key)"
    return text + (" (%s)" % options if options else "")


def role_holders(data, role):
    """The beltpacks and stations that have a role (its label), by label."""
    return [e.get("label") or str(e.get("id"))
            for e in (data.get("beltpacks") or []) + (data.get("stations") or [])
            if role and e.get("role") == role]


def _bolero_clock(model, issue):
    """Bolero antennas carry AES67 (SMPTE 2110-30): they need a PTPv2 leader."""
    antennas = [d for d in model["devices"] if (d.get("comms") or {}).get("system") == "bolero"]
    leaders = (model.get("clock") or {}).get("leaders") or []
    if antennas and not any(lead.get("version") == 2 for lead in leaders):
        issue("warning", "Bolero: no PTPv2 clock leader heard (its antennas need one for "
              "AES67): %s" % ", ".join(d["name"] for d in antennas[:4]),
              device=antennas[0]["id"])


# --- between scans ------------------------------------------------------------------------

def changes(name, old, new):
    """[(severity, text)] for the Log: what changed between two readings of one device."""
    out = []
    if (old or {}).get("system") == "artist" and (new or {}).get("system") == "artist":
        return artistagent.changes(name, old, new)
    if (old or {}).get("system") == "glensound" and (new or {}).get("system") == "glensound":
        return glensound.changes(name, old, new)
    if (old or {}).get("system") != "ccm" or (new or {}).get("system") != "ccm":
        if (old or {}).get("connected") is True and (new or {}).get("connected") is False:
            out.append(("error", "%s: RRCS gateway lost Artist" % name))
        return out
    before = {b.get("id"): b for b in old.get("beltpacks") or []}
    for b in new.get("beltpacks") or []:
        was = before.get(b.get("id"))
        who = b.get("label") or "Beltpack"
        if b.get("role"):
            who += " (%s)" % b["role"]
        if was and was.get("online") and b.get("online") is False:
            out.append(("warning", "%s: beltpack offline: %s" % (name, who)))
        elif was and was.get("online") is False and b.get("online"):
            out.append(("info", "%s: beltpack back online: %s" % (name, who)))
        low_before = isinstance((was or {}).get("battery"), (int, float)) and \
            was["battery"] < LOW_BATTERY
        if b.get("online") and isinstance(b.get("battery"), (int, float)) and \
                b["battery"] < LOW_BATTERY and not low_before:
            out.append(("warning", "%s: low battery: %s %d%%" % (name, who, b["battery"])))
        if was and was.get("role") and b.get("role") and was["role"] != b["role"]:
            out.append(("info", "%s: %s now has role %s" % (name, b.get("label"), b["role"])))
    before = {e.get("id"): e for e in old.get("stations") or []}
    for e in new.get("stations") or []:
        was = before.get(e.get("id"))
        if was and was.get("online") and e.get("online") is False:
            out.append(("warning", "%s: station offline: %s" % (name, e.get("label"))))
        elif was and was.get("online") is False and e.get("online"):
            out.append(("info", "%s: station back online: %s" % (name, e.get("label"))))
        if was and was.get("role") and e.get("role") and was["role"] != e["role"]:
            out.append(("info", "%s: %s now has role %s" % (name, e.get("label"), e["role"])))
    before = {t.get("id"): t for t in old.get("transceivers") or []}
    for t in new.get("transceivers") or []:
        was = before.get(t.get("id"))
        if was and was.get("online") and t.get("online") is False:
            out.append(("warning", "%s: transceiver offline: %s" % (name, t.get("label"))))
        elif was and was.get("online") is False and t.get("online"):
            out.append(("info", "%s: transceiver back online: %s" % (name, t.get("label"))))
    return out


def live(result):
    """Whether a device is read again between scans (its live state changes): CCM stations,
    RRCS gateways, Artist SNMP Agents, Green-GO and Glensound devices that answered."""
    return result.get("system") in ("ccm", "rrcs", "greengo", "artist", "glensound") and \
        not result.get("error")
