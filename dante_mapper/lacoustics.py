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

import http.client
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


class _Connection(http.client.HTTPConnection):
    """An HTTP connection from this computer's card on the device's network, whatever the
    routing table says (netif.connect: two VLANs on one subnet)."""

    def connect(self):
        from . import netif
        timeout = self.timeout if isinstance(self.timeout, (int, float)) else None
        self.sock = netif.connect(self.host, self.port, timeout)


class _Handler(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(_Connection, req)


def get(ip, path="/api", login=None, timeout=TIMEOUT, port=PORT, body=None):
    """GET a path of the API as JSON (or, with `body`, POST that value as JSON: a change).
    `login`: (user, password) for Digest authentication. Raises LAcousticsError (status 401
    / 403: a login is needed or was refused)."""
    url = "http://%s:%d%s" % (ip, port, path) if port != PORT else "http://%s%s" % (ip, path)
    handlers = []
    if login:
        manager = urllib.request.HTTPPasswordMgrWithDefaultRealm()
        manager.add_password(None, url, login[0], login[1])
        handlers.append(urllib.request.HTTPDigestAuthHandler(manager))
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _Handler, *handlers)
    request = url if body is None else urllib.request.Request(
        url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"},
        method="POST")
    try:
        with opener.open(request, timeout=timeout) as answer:
            body = answer.read()
    except urllib.error.HTTPError as err:
        err.close()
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
        if (ports.get(str(index)) or {}).get("up") is False:
            continue  # (an entry left over from a link now down: not a neighbor)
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
    not running on a port where it hears an L-Acoustics device over LLDP (an AVB device: a
    computer, or a switch that is not AVB, runs no gPTP), RSTP blocking."""
    avb_ports = {str(n.get("local_if")) for n in sw.get("lldp") or []
                 if str(n.get("chassis") or "").lower().startswith(OUI)}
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
        if (p.get("gptp") or {}).get("capable") is False and str(key) in avb_ports:
            out.append(("warning", "%s: gPTP not running on this port (asCapable false): "
                                   "AVB streams cannot pass" % name))
        if (p.get("rstp") or {}).get("state") == "blocking":
            out.append(("info", "%s: blocked by RSTP (a loop or a redundant link)" % name))
    return out


# --- amplified controllers (LA7.16, LA12X, LA4X, LA-i, LA4 / LA8) and the P1 ---------------

OUTPUT_ERRORS = {"over_temp": "over temperature", "high_temp": "high temperature",
                 "short_circuit": "short circuit", "dc_event": "DC on the output",
                 "power": "power fault", "pwm": "PWM fault", "channel_error": "channel error",
                 "15v_no": "15 V missing", "hf": "HF fault", "init": "start-up fault"}
STREAM_ERRORS = {"TIMEOUT": "no data (timeout)", "CONNECTION": "connection fault",
                 "RESERVATION": "bandwidth reservation fault", "DATA": "bad data"}
HOT_STATES = ("high", "over")


def _peak(value):
    return round(float(value), 1) if isinstance(value, (int, float)) else None


def _stream(side):
    side = side or {}
    status = side.get("status") or {}
    return {"state": side.get("state"), "locked": side.get("locked"),
            "error": (status.get("error") or side.get("error") or "NONE")}


def amp_reading(ip, data):
    """An amplified controller's (or P1's) data model as a reading: identity, health,
    outputs (state, faults, clip, limit, temperature, and their settings), clock, streams,
    inputs, preset and layout, its built-in ports, and the meters."""
    info = data.get("info") or {}
    monitor = data.get("monitor") or {}
    power = data.get("power") or {}
    dsp = (data.get("control") or {}).get("dsp") or {}
    control = dict(_items(dsp.get("output")))
    levels = (data.get("level") or {}).get("dsp") or {}
    outputs = []
    for index, o in _items(monitor.get("output")):
        errors = o.get("errors") or {}
        c = control.get(index) or {}
        outputs.append({
            "index": index, "state": o.get("state"), "clip": o.get("clip"),
            "limit": o.get("limit"), "temperature_state": o.get("temperature_state"),
            "errors": [OUTPUT_ERRORS.get(k, k) for k, v in sorted(errors.items()) if v is True],
            "mute": c.get("mute"), "gain": c.get("gain"), "delay": c.get("delay"),
            "volume": c.get("volume"), "invert": c.get("invert")})
    for index, c in sorted(control.items()):  # (a P1: settings with no monitored output)
        if not any(o["index"] == index for o in outputs):
            outputs.append({"index": index, "mute": c.get("mute"), "gain": c.get("gain"),
                            "delay": c.get("delay"), "volume": c.get("volume"),
                            "invert": c.get("invert"), "errors": []})
    avb = (data.get("avb") or {}).get("input") or {}
    streams = [{"index": i, "status": s.get("status"),
                "primary": _stream(s.get("primary")), "secondary": _stream(s.get("secondary"))}
               for i, s in _items(avb.get("audio_stream"))]
    clock_stream = avb.get("clock_stream") or {}
    source = (data.get("clock") or {}).get("source") or {}
    ptp = data.get("ptp") or {}
    switch = ls10_switch(ip, dict(data, monitor={}, power={}), None) if \
        (data.get("bridge") or {}).get("port") else {"ports": {}, "lldp": []}
    return {
        "system": "lacoustics", "ip": ip, "model": model(data),
        "name": str(info.get("unit_name") or "").strip(),
        "firmware": info.get("firmware_version") or "", "serial": info.get("serial") or "",
        "mac": _mac(info.get("mac")), "entity_id": info.get("avdecc_entity_id") or "",
        "state": monitor.get("state"), "error": monitor.get("error"),
        "temperature": monitor.get("temperature"), "humidity": monitor.get("humidity"),
        "fuse_protect": monitor.get("fuse_protect"),
        "standby": power.get("standby"),
        "power": {k: v for k, v in (power.get("status") or {}).items() if isinstance(v, bool)},
        "outputs": outputs,
        "clock": {"type": source.get("type"), "status": source.get("status"),
                  "locked": source.get("locked"),
                  "grandmaster": {k: (ptp.get(k) or {}).get("gm_id")
                                  for k in ("primary", "secondary") if ptp.get(k)}},
        "redundancy": (((data.get("network") or {}).get("redundancy") or {}).get("active")),
        # Its address on each network (L-Acoustics' defaults: 192.168.1.x and 192.168.2.x).
        "addresses": {side: str(v.get("address") or "") for side, v in (
            (((data.get("network") or {}).get("ip") or {}).get("active") or {}).items())
            if isinstance(v, dict) and v.get("address") not in (None, "", "0.0.0.0")},
        "streams": streams,
        "clock_stream": {"status": clock_stream.get("status"),
                         "primary": _stream(clock_stream.get("primary")),
                         "secondary": _stream(clock_stream.get("secondary"))}
        if clock_stream else {},
        "aes": [{"index": i, "lock": a.get("lock"),
                 "report": (a.get("status") or {}).get("report")}
                for i, a in _items((data.get("aes") or {}).get("input"))],
        "fallback": [i for i, f in _items(((((data.get("input") or {}).get("fallback") or {})
                                            .get("network") or {}).get("channel")))
                     if f.get("active")],
        "preset": ((data.get("configuration") or {}).get("active") or {}).get("index"),
        "preset_name": ((data.get("configuration") or {}).get("active") or {}).get("name"),
        "preset_modified": ((data.get("configuration") or {}).get("active") or {}).get(
            "modified"),
        # Its stored presets: [{"index", "name", "used"}] (index 0 active: none loaded).
        "presets": [{"index": i, "name": str(c.get("name") or ""), "used": c.get("used")}
                    for i, c in _items((data.get("configuration") or {}).get("library"))],
        "layout": ((data.get("layout") or {}).get("active") or {}).get("name"),
        "ports": switch["ports"], "lldp": switch["lldp"],
        "meters": {"inputs": [_peak(x.get("peak")) for _, x in _items(levels.get("input"))],
                   "outputs": [_peak(x.get("peak")) for _, x in _items(levels.get("output"))]},
    }


def amp_problems(name, r):
    """[(severity, text)] about one amplifier's reading."""
    out = []
    state = str(r.get("state") or "")
    if state.upper() == "ERROR" or r.get("error") not in (None, "", "ok"):
        out.append(("error", "%s: in error (%s)" % (name, r.get("error") or state.lower())))
    elif state.upper() == "SHUTDOWN":
        out.append(("error", "%s: shut down" % name))
    if r.get("fuse_protect") == "limiting":
        out.append(("warning", "%s: fuse protection limiting (mains current)" % name))
    if r.get("power", {}).get("smps") is False and not r.get("standby"):
        # (in standby its power supply is off: not a fault)
        out.append(("error", "%s: power supply fault" % name))
    for o in r.get("outputs") or []:
        where = "%s output %d" % (name, o["index"])
        if o.get("errors"):
            out.append(("error", "%s: %s" % (where, ", ".join(o["errors"]))))
        elif o.get("state") in ("protected", "retry"):
            out.append(("error", "%s: %s" % (where, o["state"])))
        if o.get("temperature_state") in HOT_STATES and not any(
                "temperature" in str(e) for e in o.get("errors") or []):  # (said once)
            out.append(("warning" if o["temperature_state"] == "high" else "error",
                        "%s: temperature %s" % (where, o["temperature_state"])))
    clock = r.get("clock") or {}
    if clock.get("status") in ("fault", "freewheel", "holdover", "stopped"):
        out.append(("error" if clock["status"] == "fault" else "warning",
                    "%s: media clock %s" % (name, clock["status"])))
    for s in r.get("streams") or []:
        for side in ("primary", "secondary"):
            if side == "secondary" and r.get("redundancy") is False:
                continue
            err = (s.get(side) or {}).get("error")
            if err and err != "NONE":
                out.append(("warning", "%s: stream input %d %s: %s" % (
                    name, s["index"], side, STREAM_ERRORS.get(err, err.lower()))))
    for a in r.get("aes") or []:
        if a.get("report") in ("ERROR", "WARNING"):
            out.append(("warning", "%s: AES input %d %s" % (
                name, a["index"], "not locked" if a.get("lock") is False else
                a["report"].lower())))
    if r.get("fallback"):
        out.append(("warning", "%s: fallback input in use on channel %s" % (
            name, ", ".join(map(str, r["fallback"])))))
    return out


def amp_changes(name, old, new):
    """[(severity, text)] for the Log between two readings: problems that start or clear,
    standby, the preset loaded, an output muted or unmuted."""
    out = []
    before, now = set(amp_problems(name, old or {})), set(amp_problems(name, new or {}))
    out += sorted(now - before)
    out += [("info", "%s cleared" % text) for _, text in sorted(before - now)]
    if (old or {}).get("standby") is not None and old.get("standby") != new.get("standby"):
        out.append(("info", "%s: %s" % (name, "in standby" if new.get("standby") else "on")))
    if (old or {}).get("preset") not in (None, new.get("preset")):
        out.append(("info", "%s: preset %s loaded" % (name, new.get("preset"))))
    mutes = {o["index"]: o.get("mute") for o in (old or {}).get("outputs") or []}
    for o in new.get("outputs") or []:
        was = mutes.get(o["index"])
        if was is not None and o.get("mute") is not None and was != o["mute"]:
            out.append(("info", "%s: output %d %s" % (
                name, o["index"], "muted" if o["mute"] else "unmuted")))
    return out


# --- changes (the Controls page: Config → an amplifier) -----------------------------------

FIELDS = {"Gain": "gain", "Mute": "mute", "Polarity": "invert", "Delay": "delay",
          "Volume": "volume"}


def change(label, value):
    """A change as the API takes it: (path, JSON value). "Output 2 Gain", "-3 dB" ->
    ("/api/control/dsp/output/2/gain", -3.0); "Standby", "On" -> ("/api/power/standby",
    True); "Identify" -> ("/api/hmi/identify", True). Raises ValueError for anything else."""
    on = str(value).strip().lower() in ("on", "true", "1", "yes")
    if label == "Standby":
        return "/api/power/standby", on
    if label == "Identify":
        return "/api/hmi/identify", True
    match = re.match(r"Output (\d+) (%s)$" % "|".join(FIELDS), label)
    if not match:
        raise ValueError("not a setting of the Controls page: %s" % label)
    field = FIELDS[match.group(2)]
    if field in ("mute", "invert"):
        body = on
    else:
        number = re.search(r"-?\d+(\.\d+)?", str(value))
        if number is None:
            raise ValueError("not a number: %s" % value)
        body = float(number.group()) if field == "gain" else int(float(number.group()))
        low, high = {"gain": (-60.0, 15.0), "delay": (0, 96000), "volume": (0, 750)}[field]
        if not low <= body <= high:
            raise ValueError("%s out of range (%g to %g)" % (label, low, high))
    return "/api/control/dsp/output/%s/%s" % (match.group(1), field), body


def send(ip, label, value, logins=(), timeout=TIMEOUT, port=PORT):
    """Send one change, trying no login, then each of `logins` when it asks for one.
    Returns the login used. Raises LAcousticsError (or ValueError: not a change)."""
    path, body = change(label, value)
    return post(ip, path, body, logins, timeout, port)


def post(ip, path, body, logins=(), timeout=TIMEOUT, port=PORT):
    """POST `body` (JSON) to an API path ("/api/power/standby"): a setting or an action,
    trying no login, then each of `logins`. Returns the login used. Raises
    LAcousticsError."""
    refused = None
    for login in dict.fromkeys([None] + [tuple(x) for x in logins if x]):
        try:
            get(ip, path, login, timeout, port, body=body)
            return login
        except LAcousticsError as err:
            if err.status in (401, 403):
                refused = err
                continue
            raise
    raise LAcousticsError("login refused: set its user and password in Settings → Device "
                          "Logins (L-Acoustics)", getattr(refused, "status", 401))


def values(reading):
    """{label: value as the Controls page shows it}: what Undo Last Send puts back."""
    out = {}
    for o in (reading or {}).get("outputs") or []:
        n = "Output %d " % o["index"]
        if o.get("gain") is not None:
            out[n + "Gain"] = "%g dB" % (round(float(o["gain"]) * 2) / 2)
        for key, field in (("Mute", "mute"), ("Polarity", "invert")):
            if o.get(field) is not None:
                out[n + key] = "On" if o[field] else "Off"
        if o.get("delay") is not None:
            out[n + "Delay"] = "%d smp" % int(o["delay"])
        if o.get("volume") is not None:
            out[n + "Volume"] = "%d" % int(o["volume"])
    if (reading or {}).get("standby") is not None:
        out["Standby"] = "On" if reading["standby"] else "Off"
    return out


def change_text(label, before, value):
    """"Output 2 Gain: -3 dB → -6 dB" (or "Identify")."""
    if label == "Identify":
        return label
    return "%s: %s → %s" % (label, before or "?", value) if before else \
        "%s: %s" % (label, value)


class Live:
    """A device kept read while its Controls page is shown: its levels (meters) every
    `every` seconds, its whole data model every `full` seconds; `callback(reading)` with each
    reading. The API takes no more than one request each 50 ms: one request at a time."""

    def __init__(self, ip, logins, callback, every=0.25, full=2.0, port=PORT, raw=False):
        import threading
        self.ip, self.logins, self.callback = ip, list(logins or ()), callback
        self.every, self.full, self.port = max(every, 0.05), full, port
        self.raw = raw  # (the whole data model to the callback, not an amplifier reading)
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.login = None

    def start(self):
        self.thread.start()

    def stop(self):
        self.stop_event.set()

    def _run(self):
        import time
        data, last_full = None, 0.0
        while not self.stop_event.is_set():
            try:
                if data is None or time.monotonic() - last_full >= self.full:
                    data, self.login = read(self.ip, ([self.login] if self.login else []) +
                                            self.logins, port=self.port)
                    last_full = time.monotonic()
                else:
                    data = dict(data, level=get(self.ip, "/api/level", self.login,
                                                port=self.port))
                if not self.stop_event.is_set():
                    self.callback(data if self.raw else amp_reading(self.ip, data))
            except LAcousticsError:
                pass  # (no answer this time: the next try)
            self.stop_event.wait(self.every)


# --- every setting and action (the Settings and Actions pages) ----------------------------

AREAS = {"info": "Unit", "network": "Network", "hmi": "Front Panel", "ptp": "PTP",
         "bridge": "Ports", "input": "Inputs", "output": "Outputs", "routing": "Routing",
         "aes": "AES", "aes67": "AES67", "avb": "AVB", "power": "Power", "en54": "EN 54",
         "control": "Output Controls", "dsp": "DSP", "gpio": "GPIO", "clock": "Clock",
         "layout": "Layout", "configuration": "Presets", "siggen": "Signal Generator",
         "mpl": "MPL", "madi": "MADI", "fan": "Fans", "lldp": "LLDP", "avdecc": "AVDECC"}
WORDS = {"aes": "AES", "aes67": "AES67", "avb": "AVB", "ptp": "PTP", "hmi": "HMI",
         "ip": "IP", "gpio": "GPIO", "gpi": "GPI", "gpo": "GPO", "hf": "HF", "lf": "LF",
         "rstp": "RSTP", "gptp": "gPTP", "ptpv2": "PTPv2", "led": "LED", "xlr": "XLR",
         "ana": "Analog", "mic": "Mic", "dsp": "DSP", "crf": "CRF", "mpl": "MPL",
         "madi": "MADI", "en54": "EN 54", "hpf": "HPF", "48v": "48 V", "ab": "A/B",
         "cd": "C/D", "z": "Z", "id": "ID", "pdelay": "Peak Delay", "gm": "Grandmaster"}
# Settings and actions that can cut the device off the network or lose its setup: asked
# about first, with what can happen.
RISKY = (("/network/", "can cut the device off the network: it may not answer at its "
          "address afterwards"),
         ("/power/reboot", "restarts the device: its audio stops until it is back"),
         ("/configuration/clear", "erases stored presets"),
         ("/configuration/reset", "resets the device's settings"),
         ("/configuration/load", "replaces the device's settings with a preset"),
         ("/layout/", "replaces the device's layout"),
         ("/bridge/port/", "can cut the device off the network"))


def model_entries(data):
    """The table of writable settings and actions (lacoustics_model.MODELS) for the device's
    model, or []."""
    from . import lacoustics_model
    name = model(data).upper()
    for key, entries in lacoustics_model.MODELS.items():
        if key.upper() == name:
            return entries
    for key, entries in lacoustics_model.MODELS.items():  # ("LA12X II" -> "LA12X")
        if name.startswith(key.upper()):
            return entries
    return []


def _node(data, parts):
    node = data
    for part in parts:
        if isinstance(node, dict) and part in node:
            node = node[part]
        elif isinstance(node, list) and str(part).isdigit():
            node = dict(_items(node)).get(int(part))
            if node is None:
                return None, False
        else:
            return None, False
    return node, True


def expand(entry, data):
    """An entry's concrete paths on this device: [(path, value)], each "<i>" replaced by the
    indexes in the device's own data model (an action: [(path, None)] once, with "<i>" from
    its first item)."""
    path = entry[0]
    parts = [p for p in path.split("/") if p]
    found = [([], data)]
    for part in parts:
        nxt = []
        for done, node in found:
            if part == "<i>":
                for index, item in _items(node if isinstance(node, (list, dict)) else []):
                    nxt.append((done + [str(index)], item))
            elif isinstance(node, dict) and part in node:
                nxt.append((done + [part], node[part]))
            elif entry[1] == "action":
                nxt.append((done + [part], None))
        found = nxt
    return [("/" + "/".join(done), value) for done, value in found]


def label(path):
    """A setting's name from its path: "/input/settings/avb/3/gain" -> "Settings AVB 3
    Gain" (its area, Inputs, is the heading it is under)."""
    parts = [p for p in path.split("/") if p][1:]
    out = []
    for part in parts:
        for word in part.split("_"):
            out.append(WORDS.get(word.lower(), word.capitalize() if not word.isdigit()
                                 else word))
    if len(out) > 1 and out[-1] == "Select":  # ("Redundancy Select" -> "Redundancy")
        out.pop()
    return " ".join(out) or AREAS.get(path.strip("/").split("/")[0], path)


ACTION_WORDS = {"/configuration/load": ("Preset", "Load"),
                "/configuration/store": ("Preset", "Store"),
                "/configuration/clear": ("Preset", "Clear"),
                "/configuration/clear_all": ("All Presets", "Clear"),
                "/configuration/reset": ("Settings", "Reset"),
                "/layout/load_user_layout": ("User Layout", "Load"),
                "/layout/load_factory_layout": ("Factory Layout", "Load"),
                "/layout/save": ("User Layout", "Save"),
                "/power/reboot": ("Device", "Reboot"),
                "/network/ip/select": ("IP Addresses", "Set")}


def action_words(path):
    """An action's row: (what it acts on, its button): "/input/fallback/aes/clear" ->
    ("Fallback AES", "Clear")."""
    if path in ACTION_WORDS:
        return ACTION_WORDS[path]
    parent, _, last = path.rstrip("/").rpartition("/")
    verb = " ".join(WORDS.get(w, w.capitalize()) for w in last.split("_"))
    return (label(parent) if parent.count("/") > 1 else area(path)), verb


def area(path):
    first = path.strip("/").split("/")[0]
    return AREAS.get(first, first.capitalize())


def risk(path):
    """What can happen when this is changed or run, for a setting or action asked about
    first; else None."""
    return next((why for start, why in RISKY if path.startswith(start)), None)


def parse(entry, text):
    """A typed value as the API takes it (the entry's type and range), or ValueError."""
    _path, _kind, typ, rng, vals = entry
    typ = typ or ""
    text = str(text).strip()
    if typ == "boolean" or typ.startswith("type_bool"):
        if text.lower() in ("on", "true", "yes", "1"):
            return True
        if text.lower() in ("off", "false", "no", "0"):
            return False
        raise ValueError("not On or Off: %s" % text)
    if vals:
        match = next((v for v in vals if v.lower() == text.lower()), None)
        if match is None:
            raise ValueError("not one of %s" % ", ".join(vals))
        return match
    if typ in ("uint", "int") or typ.startswith("type_percent"):
        try:
            value = int(float(text))
        except ValueError:
            raise ValueError("not a whole number: %s" % text)
    elif typ in ("decimal64", "type_dB", "float", "double"):
        number = re.search(r"-?\d+(\.\d+)?", text)
        if number is None:
            raise ValueError("not a number: %s" % text)
        value = float(number.group())
    elif typ == "type_ip":
        if not re.match(r"^\d{1,3}(\.\d{1,3}){3}$", text) or \
                any(int(x) > 255 for x in text.split(".")):
            raise ValueError("not an IP address: %s" % text)
        return text
    elif typ == "type_hex":
        if not re.match(r"^0x[0-9A-Fa-f]+$", text):
            raise ValueError("not a hexadecimal number (0x…): %s" % text)
        return text.upper().replace("0X", "0x")
    else:
        return text
    if typ == "uint" and value < 0:
        raise ValueError("below 0")
    if rng and not rng[0] <= value <= rng[1]:
        raise ValueError("out of range (%g to %g)" % tuple(rng))
    return value


def shown(value):
    """A value as the Settings page shows it."""
    if isinstance(value, bool):
        return "On" if value else "Off"
    if value is None:
        return ""
    if isinstance(value, float):
        return "%g" % value
    if isinstance(value, (dict, list)):
        return json.dumps(value)
    return str(value)


def preset_text(reading):
    """The active preset as shown: "3 · KARA MAIN", "3 (modified)", "None loaded"."""
    index = (reading or {}).get("preset")
    if index is None:
        return ""
    if not index:
        return "None loaded"
    name = reading.get("preset_name") or next(
        (p["name"] for p in reading.get("presets") or [] if p.get("index") == index), "")
    text = "%s · %s" % (index, name) if name else str(index)
    return text + (" (modified)" if reading.get("preset_modified") else "")


def preset_choices(data):
    """The preset slots for Load, Store and Clear: [(index, "3 · KARA MAIN" or "3 (empty)")]
    from the device's library, else none."""
    out = []
    for index, c in _items(((data or {}).get("configuration") or {}).get("library")):
        name = str(c.get("name") or "")
        used = c.get("used")
        out.append((index, "%d · %s" % (index, name) if name and used is not False else
                    "%d (empty)" % index if used is False else str(index)))
    return out
