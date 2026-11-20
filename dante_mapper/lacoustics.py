"""L-Acoustics devices over their HTTP API (L-Acoustics Drive System HTTP API, firmware 2.13
or later): the LS10 AVB switch read like a managed switch, and the amplified controllers
(LA7.16, LA12X, LA4X, LA-i, LA4 / LA8) and P1 identified.

    GET http://<device>/api            the whole data model, as JSON
    GET http://<device>/api/info       name (the model), firmware, serial, MAC, unit name

HTTP only, port 80. A device may ask for a login (HTTP Digest authentication): the logins
for kind "lacoustics" (Settings → Device Logins, the company profile), after the factory
logins. At most 10 requests at once per device; this module makes one at a time.

LS10 (its data model under /api):
    bridge.port[i]: link (state, speed, duplex), status (report, error, warning),
                    rstp (state, role), gptp (capable, pdelay), bandwidth (max, used),
                    enable, error_count
    lldp.port[i]:   the neighbor on port i: chassis_id, ip, system_desc, port_desc
    power.status:   mains, inp24v, out24v, internal; power.backup
    monitor:        state, error;  bridge.error;  bridge.gptp.gm_id"""

import json
import re
import urllib.error
import urllib.request

PORT = 80
TIMEOUT = 2.0
# The factory logins (the guide's defaults): authentication on for LA7.16, LA12X, LA4X, LA4
# and LA8 (admin / rest), off for the others (admin / admin).
FACTORY_LOGINS = (("admin", "rest"), ("admin", "admin"))
MAKER = "L-Acoustics"
OUI = "00:1b:92"  # L-Acoustics' MAC prefix
SWITCHES = ("LS10",)
OK_STATES = ("IDLE", "READY", "STARTUP")  # (monitor.state: no fault)


class LAcousticsError(Exception):
    def __init__(self, text, status=None):
        super().__init__(text)
        self.status = status


def get(ip, path="/api", login=None, timeout=TIMEOUT, port=PORT):
    """GET a path of the API as JSON. `login`: (user, password) for Digest authentication.
    Raises LAcousticsError (status 401 / 403: a login is needed or was refused)."""
    url = "http://%s:%d%s" % (ip, port, path) if port != PORT else "http://%s%s" % (ip, path)
    handlers = []
    if login:
        manager = urllib.request.HTTPPasswordMgrWithDefaultRealm()
        manager.add_password(None, url, login[0], login[1])
        handlers.append(urllib.request.HTTPDigestAuthHandler(manager))
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), *handlers)
    try:
        with opener.open(url, timeout=timeout) as answer:
            body = answer.read()
    except urllib.error.HTTPError as err:
        raise LAcousticsError("HTTP %d" % err.code, err.code)
    except (urllib.error.URLError, OSError) as err:
        raise LAcousticsError(str(getattr(err, "reason", err)))
    try:
        return json.loads(body.decode("utf-8", "replace"))
    except ValueError:
        raise LAcousticsError("not an L-Acoustics HTTP API answer")


def read(ip, logins=(), timeout=TIMEOUT, port=PORT):
    """The device's whole data model, trying no login, then each of `logins` when it asks
    for one: (data, login used or None). Raises LAcousticsError."""
    tries = [None] + [tuple(x) for x in logins if x]
    refused = None
    for login in dict.fromkeys(tries):
        try:
            data = get(ip, "/api", login, timeout, port)
        except LAcousticsError as err:
            if err.status in (401, 403):
                refused = err
                continue
            raise
        if not isinstance(data, dict) or not isinstance(data.get("info"), dict):
            raise LAcousticsError("not an L-Acoustics HTTP API answer")
        return data, login
    raise LAcousticsError("login refused: set its user and password in Settings → Device "
                          "Logins (L-Acoustics)", getattr(refused, "status", 401))


def model(data):
    """The device's model ("LS10", "LA7.16i"), from info.name."""
    return str(((data or {}).get("info") or {}).get("name") or "").strip()


def is_switch(data):
    return model(data).upper() in SWITCHES


def _items(value):
    """An array of the data model as [(index, item)]: a list (each item's "index", else its
    position from 1) or an object keyed by index."""
    if isinstance(value, dict):
        out = []
        for key, item in value.items():
            if isinstance(item, dict) and str(key).isdigit():
                out.append((int(key), item))
        return sorted(out)
    out = []
    for n, item in enumerate(value or [], 1):
        if isinstance(item, dict):
            index = item.get("index")
            out.append((int(index) if isinstance(index, int) else n, item))
    return out


def _mac(text):
    """A MAC address in any common form ("00:1B:92:12:34:EF", "001b921234ef"), else None."""
    raw = re.sub(r"[^0-9a-fA-F]", "", str(text or ""))
    if len(raw) != 12 or not re.fullmatch(r"[0-9a-fA-F:\-. ]+", str(text or "").strip()):
        return None
    return ":".join(raw[i:i + 2] for i in range(0, 12, 2)).lower()


def _speed(link):
    try:
        return int(str(link.get("speed") or "").strip())
    except ValueError:
        return None


def ls10_switch(ip, data, link_meters=None):
    """An LS10's data model as a switch record, as the map takes switches read over SNMP:
    name, ip, mac, info, ports (with link, status, RSTP, gPTP and AVB bandwidth), lldp,
    fdb (the neighbors' MACs on their ports) and health. `link_meters(pdelay ns)`: a cable
    length from gPTP's peer delay."""
    info = data.get("info") or {}
    bridge = data.get("bridge") or {}
    mac = _mac(info.get("mac"))
    name = str(info.get("unit_name") or "").strip() or "%s %s" % (
        model(data) or "LS10", ip)
    ports = {}
    for index, p in _items(bridge.get("port")):
        link = p.get("link") or {}
        status = p.get("status") or {}
        gptp = p.get("gptp") or {}
        up = str(link.get("state") or "").lower() == "up"
        port = {"name": "Port %d" % index, "alias": "", "up": up,
                "admin_up": p.get("enable") is not False,
                "speed": _speed(link) if up else None,
                "duplex": link.get("duplex") if up else None,
                "in_errors": p.get("error_count") or 0,
                "status": {k: status.get(k) for k in ("report", "error", "warning")
                           if status.get(k) is not None},
                "rstp": {k: (p.get("rstp") or {}).get(k) for k in ("state", "role")
                         if (p.get("rstp") or {}).get(k) is not None},
                "gptp": {k: gptp.get(k) for k in ("capable", "pdelay") if gptp.get(k)
                         is not None},
                "avb_bandwidth": {k: (p.get("bandwidth") or {}).get(k) for k in ("max", "used")
                                  if (p.get("bandwidth") or {}).get(k) is not None}}
        pdelay = gptp.get("pdelay")
        if up and link_meters and isinstance(pdelay, (int, float)) and pdelay > 0:
            meters = link_meters(pdelay)
            if meters is not None:
                port["cable"] = {"status": "normal", "min_m": meters, "max_m": meters,
                                 "source": "gptp"}
        ports[str(index)] = port
    lldp, fdb = [], {}
    for index, n in _items((data.get("lldp") or {}).get("port")):
        chassis = str(n.get("chassis_id") or "").strip()
        address = str(n.get("ip") or "").strip()
        if address == "0.0.0.0":  # (an empty slot: no neighbor on this port)
            address = ""
        if not chassis and not address:
            continue
        lldp.append({"local_if": index, "chassis": _mac(chassis) or chassis,
                     "port": n.get("port_desc") or "", "sys_name": n.get("system_desc") or "",
                     "addresses": [address] if address else []})
        if _mac(chassis):
            fdb[_mac(chassis)] = index
    power = data.get("power") or {}
    sensors = []
    for key, label in (("mains", "Mains Power"), ("inp24v", "24 V Input"),
                       ("out24v", "24 V Output"), ("internal", "Internal Power")):
        value = (power.get("status") or {}).get(key)
        if isinstance(value, bool):
            sensors.append({"kind": "power", "name": label, "value": None,
                            "text": "On" if value else "Off",
                            # (24 V in is a backup supply: off is not a fault)
                            "ok": value or key == "inp24v"})
    monitor = data.get("monitor") or {}
    state = str(monitor.get("state") or "")
    if state:
        error = str(monitor.get("error") or "ok")
        sensors.append({"kind": "status", "name": "Device State", "value": None,
                        "text": state.capitalize() + ("" if error in ("", "ok") else
                                                      " (%s error)" % error),
                        "ok": state.upper() in OK_STATES and error in ("", "ok")})
    if isinstance(bridge.get("error"), bool):
        sensors.append({"kind": "status", "name": "Switch", "value": None,
                        "text": "Error" if bridge["error"] else "OK",
                        "ok": not bridge["error"]})
    gptp = bridge.get("gptp") or {}
    return {"name": name, "ip": ip, "mac": mac, "descr": "%s %s" % (MAKER, model(data)),
            "info": {"vendor": MAKER, "model": model(data),
                     "firmware": info.get("firmware_version") or "",
                     "serial": info.get("serial") or "",
                     "gptp_grandmaster": gptp.get("gm_id") or ""},
            "ports": ports, "lldp": lldp, "fdb": fdb, "vlans": {},
            "health": {"sensors": sensors}, "read_over": "HTTP API"}


def port_problems(sw):
    """[(severity, text)] for an LS10's ports: an error or warning the switch reports, gPTP
    not running on a port that is up, RSTP blocking."""
    out = []
    for key, p in sorted(sw.get("ports", {}).items(), key=lambda x: int(x[0])):
        if not p.get("up"):
            continue
        name = "%s %s" % (sw["name"], p["name"])
        status = p.get("status") or {}
        failed = status.get("error") not in (None, "none", "down")
        if status.get("report") == "error" and failed:
            out.append(("error", "%s: port error (%s)" % (name, {
                "pdelay": "gPTP peer delay too long: cable too long, or a non-AVB switch "
                          "between", "internal": "internal error"}.get(
                status["error"], status["error"]))))
        elif status.get("report") == "warning" and status.get("warning") not in (None,
                                                                                 "none"):
            out.append(("warning", "%s: %s" % (name, {
                "speed": "link slower than 1 Gb/s", "duplex": "half duplex"}.get(
                status["warning"], status["warning"]))))
        if (p.get("gptp") or {}).get("capable") is False:
            out.append(("warning", "%s: gPTP not running on this port (asCapable false): "
                                   "AVB streams cannot pass" % name))
        if (p.get("rstp") or {}).get("state") == "blocking":
            out.append(("info", "%s: blocked by RSTP (a loop or a redundant link)" % name))
    return out
