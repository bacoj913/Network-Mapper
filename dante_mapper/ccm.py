"""Clear-Com stations configured with the Core Configuration Manager (CCM), the web page
of a FreeSpeak II base (FSII-BASE-II), and of HelixNet, LQ and Arcadia stations.

The CCM page reads the station over HTTP on port 80 (HTTPS on port 443 for a station that
refuses HTTP), as JSON under /api/1/. A FreeSpeak II base asks no login: anyone who can reach
it can also change it. An Arcadia or FreeSpeak Edge (and newer firmware) asks for one: the
login form, posted to /auth/local/login, answers with the CCM page, which holds the token
(JWT) in <meta name="data-ccmjwt">; other firmware answers JSON {"jwt"}. The token is sent as
"Authorization: Bearer". Changes (role, key and port writes, below) are sent only when the
user applies them in the Config tab.

    /api/1/devices/<id>/liveStatus          the station: label, firmware, state, uptime
    /api/1/devices/<id>/endpoints           beltpacks, transceivers and stations (remote and
                                            speaker stations, panels), with their live status
    /api/1/roles                            roles (the configuration a beltpack or station
                                            takes): keys and settings
    /api/1/connections                      channels (partylines and groups)
    /api/1/connections/liveStatus           each channel's members, talking and calling
    /api/1/devices/<id>/interfaces/<n>/ports  2-wire, 4-wire and station ports
    /api/1/devices/<id>/gpio                GPI and GPO

Not documented by Clear-Com: the paths and fields are those the CCM page itself uses."""

import functools
import http.client
import json
import re
import ssl
import urllib.error
import urllib.parse
import urllib.request

from . import netif

PORT = 80
# A channel participant that is a port: its joinState is its setting, not talking.
PORT_TYPES = {"2W", "4W", "SA", "PGM", "AES67", "DANTE", "IVC", "HLI"}
NO_ROLE = 65535  # a beltpack's live role while it is offline
INTERFACES = range(5)  # the station's port interfaces (hardware index 0 to 4)


# The login a station has as it leaves the factory, tried when Settings → Device Logins has
# none for it.
DEFAULT_LOGIN = ("admin", "admin")
# Where a login asks to come back to: an app page (as the CCM page's own login does). The
# station fills in the token (<meta name="data-ccmjwt">) only on its app pages; "/" is served
# as a plain file, with a placeholder.
LOGIN_ORIGIN = "/view/configure/channels"
_TOKENS = {}  # {ip: the token of the last login}: kept between readings
_SCHEMES = {}  # {ip: "https"}: the stations that refused HTTP


class CcmError(Exception):
    """The station did not answer, or its answer was not CCM's. `status`: the HTTP status
    (401 or 403: it asks for a login), or None."""

    def __init__(self, text, status=None):
        super().__init__(text)
        self.status = status


@functools.lru_cache(maxsize=None)  # (made once: making one takes 20 ms)
def _tls():
    """For a station's HTTPS: it presents its own certificate, signed by no authority this
    computer knows, so the certificate cannot be checked (as in a browser, which asks)."""
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return context


def _open(ip, req, timeout):
    """Send a request to a station from this computer's card on the station's network (as
    the Dante requests are sent), whatever the routing table says; HTTPS with the station's own
    certificate. Redirects (the login's) leave from the same card."""
    context = _tls()
    source = netif.source_address(ip)
    if not source:
        return urllib.request.urlopen(req, timeout=timeout, context=context)

    class Http(urllib.request.HTTPHandler):
        def http_open(self, request):
            return self.do_open(functools.partial(http.client.HTTPConnection,
                                                  source_address=source), request)

    class Https(urllib.request.HTTPSHandler):
        def https_open(self, request):
            return self.do_open(functools.partial(http.client.HTTPSConnection,
                                                  source_address=source), request,
                                context=context)
    return urllib.request.build_opener(Http, Https).open(req, timeout=timeout)


def _exchange(ip, path, timeout, token=None, body=None, form=False, method=None):
    """GET a CCM path (POST `body` as JSON, or as a web form with `form`): (the answer's
    text, its headers). A station that refuses HTTP (newer firmware: HTTPS only) is asked over
    HTTPS, and remembered."""
    # (Asked for JSON, else a station may answer with its web page; a form's answer is one.)
    headers = {"Accept": "text/html" if form else "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    data = None
    if body is not None and form:
        data = urllib.parse.urlencode(body).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    elif body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    scheme = _SCHEMES.get(ip, "http")
    req = urllib.request.Request("%s://%s%s" % (scheme, ip, path), data=data, headers=headers,
                                 method=method)
    try:
        with _open(ip, req, timeout) as reply:
            headers = reply.headers
            # (Where the answer came from, after redirects: a login lands on ?authcode=…)
            headers["X-Final-URL"] = reply.geturl()
            return reply.read().decode("utf-8", "replace"), headers
    except urllib.error.HTTPError as err:
        err.close()
        raise CcmError("%s: %s" % (path, err.reason), err.code) from err
    except (urllib.error.URLError, OSError) as err:
        reason = getattr(err, "reason", err)
        if scheme == "http" and isinstance(reason, ConnectionRefusedError):
            _SCHEMES[ip] = "https"
            return _exchange(ip, path, timeout, token, body, form, method)
        raise CcmError("%s: %s" % (path, reason)) from err


def _json(path, text):
    """An answer's JSON; a CcmError naming what came instead (a web page, nothing)."""
    try:
        return json.loads(text or "null")
    except ValueError as err:
        start = " ".join(text.split())[:60]
        raise CcmError("%s: the answer is not JSON (%s)" % (
            path, "empty" if not start else "it starts: %s" % start)) from err


def _request(ip, path, timeout, token=None, body=None):
    """GET a CCM path (POST `body` as JSON) and parse its JSON; with `token`, logged in."""
    return _json(path, _exchange(ip, path, timeout, token, body)[0])


def _get(ip, path, timeout, token=None):
    """GET a CCM path and parse its JSON."""
    return _request(ip, path, timeout, token)


def login(ip, user, password, timeout=3.0):
    """Log in to a station that asks for it (Arcadia, FreeSpeak Edge, newer firmware): its
    token. Raises CcmError if the login is refused."""
    path = "/auth/local/login"
    refused = ("login refused: set the station's user and password in Settings → Device "
               "Logins (Clear-Com CCM)")
    # The CCM page's own login (Arcadia 4.x): a web form; a login that works is redirected
    # to the page with a login code (…?authcode=…), and that page holds the token in
    # <meta name="data-ccmjwt" content="...">. Any other answer is no login: the CCM page is
    # a web app, whose every page (its login page too) holds a token that opens nothing.
    form_note = None
    try:
        page, headers = _exchange(ip, path, timeout, form=True, body={
            "logemail": user, "logpassword": password, "origin": LOGIN_ORIGIN})
        final = str((headers or {}).get("X-Final-URL") or "")
        match = re.search(r'name="data-ccmjwt"\s+content="([^"]+)"', page or "")
        if "authcode=" in final and match:
            return match.group(1)
        where = urllib.parse.urlsplit(final).path or path
        form_note = "the login form was answered from %s, with no login code" % where
    except CcmError as err:
        if err.status in (400, 401, 403):
            raise CcmError(refused, err.status) from err
        form_note = str(err)
    # LQ (and other firmware without the page's login form): POST /api/1/auth/login with
    # JSON {"username", "password"}, answered "204 No Content" with the token in its
    # Authorization header ("Bearer …").
    try:
        _, headers = _exchange(ip, "/api/1/auth/login", timeout,
                               body={"username": user, "password": password})
        bearer = str((headers or {}).get("Authorization") or "")
        match = re.match(r"Bearer\s+(\S+)", bearer)
        if match:
            return match.group(1)
    except CcmError as err:
        if err.status in (400, 401, 403):
            raise CcmError(refused, err.status) from err
    # Else a login answered with JSON {"jwt"} (other firmware), or a cookie holding the token.
    try:
        text, headers = _exchange(ip, path, timeout,
                                  body={"logemail": user, "logpassword": password})
    except CcmError as err:
        status = err.status if err.status in (400, 401, 403) else 401
        raise CcmError("%s (%s)" % (refused, form_note), status) from err
    # The token: "jwt" in the JSON answer, or a cookie holding one (a JWT: three parts).
    cookies = " ".join(headers.get_all("Set-Cookie") or []) if headers else ""
    match = re.search(r"=(ey[\w-]+\.[\w-]+\.[\w-]+)", cookies)
    if match:
        return match.group(1)
    try:
        answer = _json(path, text)
    except CcmError:
        answer = None
    token = answer.get("jwt") or answer.get("token") if isinstance(answer, dict) else None
    if not token:
        raise CcmError("%s (%s)" % (refused, form_note), 401)
    return token


# A station's model by its type (as the station reports it) or by the start of its host name,
# as Clear-Com names them: (pattern, model).
MODELS = ((r"arcadia|^cc-arc", "Arcadia Central Station"),
          (r"edge|^cc-fse", "FreeSpeak Edge Base Station"),
          (r"fsii-base|^cc-fsii|^fs-?ii", "FreeSpeak II Base Station"),
          (r"hms|^cc-hms", "HelixNet Main Station"),
          (r"lq|^cc-lq", "LQ Series"))


# The stations whose web page asks for a login (Arcadia, FreeSpeak Edge): their root page has
# no login token in it, so a browser sent there after logging in is sent straight back to the
# login (redirectReason=1). Their web page is opened at LOGIN_ORIGIN instead.
LOGIN_PAGES = ("Arcadia", "FreeSpeak Edge")


def web_page(ip, model=None):
    """The address of a station's web page: a station that asks for a login at LOGIN_ORIGIN
    (see LOGIN_PAGES), others at their root; HTTPS when the station refused HTTP."""
    scheme = _SCHEMES.get(ip, "http")
    named = station_model(model) or str(model or "")
    path = LOGIN_ORIGIN if any(m in named for m in LOGIN_PAGES) else "/"
    return "%s://%s%s" % (scheme, ip, path)


def station_model(text):
    """A station's model from its reported type or its host name ("NEP-ARCADIA",
    "CC-ARC-0000A1B2.local" -> "Arcadia Central Station"), or None."""
    text = str(text or "").lower()
    for pattern, model in MODELS:
        if text and re.search(pattern, text):
            return model
    return None


def probe(ip, device_id=1, timeout=2.0, get=None):
    """The station's live status if `ip` answers as a CCM station, else None."""
    get = get or _get
    try:
        status = get(ip, "/api/1/devices/%d/liveStatus" % device_id, timeout)
    except CcmError:
        return None
    if isinstance(status, dict) and ("version" in status or "label" in status):
        return status
    return None


def read(ip, device_id=1, timeout=3.0, get=None, credentials=None, log_in=None):
    """Read a station: {"system": "ccm", "label", "firmware", "state", "uptime", "beltpacks",
    "transceivers", "stations", "roles", "channels", "ports", "gpio", "errors"}. Raises
    CcmError if the station does not answer at all, or refuses the login.

    A FreeSpeak II base answers without a login. A station that asks for one (Arcadia,
    FreeSpeak Edge, newer firmware) is logged in to with `credentials` ((user, password),
    else DEFAULT_LOGIN), and read where those stations have their data: the device at
    /api/1/devices/<id>, every endpoint at /api/1/devices/endpoints, the roles as rolesets
    and keysets (/api/2/), the ports at /api/1/devices/interfaces/ports.
    `get(ip, path, timeout[, token])`, `log_in(ip, user, password, timeout)`: for tests."""
    get = get or _get
    log_in = log_in or login
    token = _TOKENS.get(ip)

    def fetch(path):
        return get(ip, path, timeout, token) if token else get(ip, path, timeout)

    def sign_in():
        nonlocal token
        token = log_in(ip, *(credentials or DEFAULT_LOGIN), timeout)
        _TOKENS[ip] = token

    status = None
    if not token:  # (with a token from an earlier reading: a station that asks for a login)
        try:
            status = fetch("/api/1/devices/%d/liveStatus" % device_id)
        except CcmError as err:
            if err.status not in (401, 403, 404):  # (404: not a FreeSpeak II base's paths)
                raise
            sign_in()
    signed_in = bool(token)
    if signed_in:
        def station():
            # The stations list (Arcadia 4.x: the station itself is "isHost"), else the
            # device on its own.
            try:
                listed = [d for d in _list(fetch("/api/2/devices"))]
                if listed:
                    return next((d for d in listed if d.get("isHost")), listed[0])
            except CcmError as err:
                if err.status in (401, 403):
                    raise
            return fetch("/api/1/devices/%d" % device_id)
        try:
            device = station()
        except CcmError as err:
            if err.status not in (401, 403):
                raise
            sign_in()  # (the token has expired)
            try:
                device = station()
            except CcmError as again:
                if again.status in (401, 403):  # (a new token, refused too: the login)
                    _TOKENS.pop(ip, None)
                    raise CcmError("login refused: the station did not accept the login. "
                                   "Check its user and password in Settings → Device "
                                   "Logins (Clear-Com CCM)", again.status) from again
                raise
        device = device if isinstance(device, dict) else {}
        health = device_health(device.get("device_liveStatus") or {})
        cards = station_interfaces(device)
        status = {"label": device.get("device_label") or device.get("label"),
                  "version": device.get("versionSW") or device.get("device_versionSW"),
                  "state": (device.get("device_liveStatus") or {}).get("state"),
                  "uptime": device.get("uptime"),
                  "type": device.get("deviceType_name")}  # ("NEP-ARCADIA")
    if not isinstance(status, dict):
        raise CcmError("not a CCM station")
    out = {"system": "ccm", "label": status.get("label"), "firmware": status.get("version"),
           "model": station_model(status.get("type") or status.get("deviceType_name")),
           "state": status.get("state"), "uptime": status.get("uptime"), "beltpacks": [],
           "transceivers": [], "stations": [], "roles": [], "channels": [], "ports": [],
           "gpio": [], "errors": [],
           "health": health if signed_in else device_health(status),
           "interfaces": cards if signed_in else []}

    def part(path, default):
        try:
            value = fetch(path)
            return value if value is not None else default
        except CcmError as err:
            out["errors"].append(str(err))
            return default

    if signed_in:
        try:  # (Arcadia: role sets and key sets; LQ: roles, as a FreeSpeak II base has)
            rolesets = fetch("/api/2/rolesets")
        except CcmError as err:
            if err.status in (401, 403):
                raise
            rolesets = None
        if rolesets is not None:
            roles = parse_rolesets(_list(rolesets), _list(part("/api/2/keysets", [])))
        else:
            roles = [parse_role(r) for r in _list(part("/api/1/roles", []))]
        endpoints = part("/api/1/devices/endpoints", [])
    else:
        roles = [parse_role(r) for r in _list(part("/api/1/roles", []))]
        endpoints = part("/api/1/devices/%d/endpoints" % device_id, [])
    out["roles"] = roles
    role_names = {r["id"]: r["label"] for r in roles}
    role_gids = {r["gid"]: r["label"] for r in roles if r.get("gid")}
    for e in _list(endpoints):
        out_entry = parse_endpoint(e, role_names, role_gids)
        out[{"beltpack": "beltpacks", "transceiver": "transceivers"}.get(
            out_entry["kind"], "stations")].append(out_entry)
    channels = {c.get("id"): {"id": c.get("id"), "gid": c.get("gid"), "label": c.get("label"),
                              "type": c.get("type"), "members": [], "talking": [],
                              "calling": False}
                for c in _list(part("/api/1/connections", []))}
    for live in _list(part("/api/1/connections/liveStatus", [])):
        channel = channels.setdefault(live.get("id"), {
            "id": live.get("id"), "label": live.get("label"), "type": None, "members": [],
            "talking": [], "calling": False})
        for p in _list(live.get("participants")):
            label = p.get("label") or str(p.get("id"))
            channel["members"].append(label)
            # A beltpack's joinState is live ("Talk", "Talk-Listen" while it talks); a port's
            # (2W, 4W, SA, PGM) is its fixed setting, not talking (as the FreeSpeak II
            # Companion module has it). events.talk where a station sets it.
            state = str(p.get("joinState") or "")
            port = str(p.get("type") or "").upper() in PORT_TYPES
            if (state.lower().startswith("talk") and not port) or \
                    (p.get("events") or {}).get("talk"):
                channel["talking"].append(label)
            if (p.get("events") or {}).get("call"):
                channel["calling"] = True
    out["channels"] = sorted(channels.values(), key=lambda c: str(c["label"] or ""))
    names = {c["id"]: c["label"] for c in channels.values()}
    for r in out["roles"]:
        for k in r["keys"]:
            k["channel_names"] = [names.get(i) or str(i) for i in k["channels"]]
    raw_ports = []
    if signed_in:
        raw_ports = _list(part("/api/1/devices/interfaces/ports", []))
    for hw in INTERFACES if not signed_in else ():
        raw_ports += _list(part("/api/1/devices/%d/interfaces/%d/ports" % (device_id, hw), []))
    for p in raw_ports:
        port = parse_port(p, names)
        # A 2-wire port: its auto nulling ({res}/nulling), when the station answers it.
        if port["type"] == "2W" and p.get("res"):
            try:
                port["nulling"] = nulling_text(fetch(str(p["res"]).rstrip("/") + "/nulling"))
            except CcmError:
                pass
        out["ports"].append(port)
    out["gpio"] = [{"label": g.get("label"), "kind": "GPO" if g.get("type") == 1 else "GPI",
                    "on": (g.get("liveStatus") or {}).get("status")}
                   for g in _list(part("/api/1/devices/%d/gpio" % device_id, []))]
    # The interfaces and GPIO a station does not have answer 404: not errors worth showing.
    out["errors"] = [e for e in out["errors"] if "/interfaces/" not in e and
                     not ("/gpio" in e and ("404" in e or "Not Found" in e))]
    for t in out["transceivers"]:
        t["beltpacks"] = sum(1 for b in out["beltpacks"]
                             if b["online"] and b.get("antenna") == t.get("index"))
    return out


def station_interfaces(device):
    """A station's own network interfaces as it reports them: [{"name" (admin, aes67,
    danteprim, ...), "mac", "ip"}], the live addresses first. Its other ports on the map (an
    Arcadia's AES67 port) are joined to it by these MACs."""
    out, seen = [], set()
    live = (device.get("device_liveStatus") or {}).get("network") or []
    configured = (device.get("device_settings") or {}).get("network") or []
    for n in list(live) + (configured if isinstance(configured, list) else []):
        if not isinstance(n, dict):
            continue
        mac = str(n.get("mac") or "").lower()
        if not mac or mac == "00:00:00:00:00:00" or (n.get("interface"), mac) in seen:
            continue
        seen.add((n.get("interface"), mac))
        ip = n.get("ip") or n.get("staticIP")
        out.append({"name": n.get("interface"), "mac": mac,
                    "ip": ip if ip and ip != "255.255.255.255" else None})
    return out


def device_health(live):
    """A station's temperatures and fans from its live status: [{"sensor", "kind"
    ("temperature" or "fan"), "value", "limit", "fault"}]."""
    out = []
    for t in live.get("temperatureSensors") or []:
        if isinstance(t, dict):
            out.append({"sensor": t.get("sensorName") or "Temperature", "kind": "temperature",
                        "value": t.get("temperatureCentigrade"),
                        "limit": t.get("overTempThreshold"),
                        "fault": bool(t.get("overTempDetected"))})
    for f in live.get("fanStatus") or []:
        if isinstance(f, dict):
            out.append({"sensor": "Fan %s" % (f.get("Name") or ""), "kind": "fan",
                        "value": f.get("RPM"), "percent": f.get("SpeedPercentageOfMax"),
                        "limit": None, "fault": bool(f.get("FaultDetected"))})
    return out


def _list(value):
    """A JSON list, or the list inside a {"data": [...]}-style wrapper, or []."""
    if isinstance(value, list):
        return [v for v in value if isinstance(v, dict)]
    if isinstance(value, dict):
        for key in ("data", "items", "results"):
            if isinstance(value.get(key), list):
                return _list(value[key])
    return []


def _role_keys(role):
    """A role's keys: [{"key": 1, "channels": [connection ids], "reply": bool, "options":
    [[name, value]]}], the options being the key's other settings (talk mode, latching, ...)
    as they are named in CCM."""
    keys = []
    for k in ((role.get("settings") or {}).get("keysets") or []):
        if not isinstance(k, dict):
            continue
        ids = []
        for c in (k.get("connections") or []) + (k.get("entities") or []):
            tail = str((c or {}).get("res") or "").rstrip("/").rpartition("/")[2]
            if tail.isdigit():
                ids.append(int(tail))
        keys.append({"key": k.get("keysetIndex"), "channels": ids,
                     "reply": bool(k.get("isReplyKey")),
                     "options": _settings(k, skip=("keysetIndex", "isReplyKey",
                                                   "connections", "entities")) +
                     headset_keys(k.get("keys"))})
    return keys


# An LQ client's headset keys, by keyIndex, as its Roles page names them.
HEADSET_KEYS = {1: "Primary Left Key", 0: "Primary Right Key", 3: "Secondary Left Key",
                2: "Secondary Right Key"}


def headset_keys(keys):
    """An LQ keyset's headset keys ([{"keyIndex", "type", "isLatchable"}]) as [[name, value]]:
    "Primary Left Key": "Call", "Not set" for None; " (latching)" when it latches."""
    out = []
    for k in sorted((k for k in keys or [] if isinstance(k, dict)),
                    key=lambda k: [1, 0, 3, 2].index(k.get("keyIndex"))
                    if k.get("keyIndex") in (0, 1, 2, 3) else 9):
        name = HEADSET_KEYS.get(k.get("keyIndex"), "Key %s" % k.get("keyIndex"))
        kind = k.get("type") or "None"
        out.append([name, "Not set" if kind == "None" else
                    kind + (" (latching)" if k.get("isLatchable") else "")])
    return out


def setting_name(key):
    """A CCM setting's name in words: "sidetoneLevel" -> "Sidetone Level"."""
    words = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", str(key)).replace("_", " ").split()
    return " ".join(w[:1].upper() + w[1:] for w in words)


def setting_value(value):
    """A setting's value as text: On / Off for true / false."""
    if isinstance(value, bool):
        return "On" if value else "Off"
    return "" if value is None else str(value)


def _settings(values, skip=(), prefix=""):
    """The scalar settings in a CCM settings object, as [[name, value]] in words; a nested
    object's settings are named after it ("Headset Mic Gain"). Lists are left out."""
    out = []
    for key, value in (values or {}).items():
        if key in skip or isinstance(value, list):
            continue
        name = (prefix + " " + setting_name(key)).strip()
        if isinstance(value, dict):
            out += _settings(value, prefix=name)
        else:
            out.append([name, setting_value(value)])
    return out


def parse_rolesets(rolesets, keysets):
    """The roles of a station that holds them as rolesets (Arcadia): each roleset names a
    keyset per device type (FreeSpeak beltpack, HelixNet beltpack, remote station, ...), and
    the keysets hold the keys and settings. As parse_role gives them, with "gid"; a role with
    keysets for several device types names the type on each key and setting."""
    by_id = {k.get("id"): k for k in keysets}
    roles = []
    for rs in rolesets:
        sessions = rs.get("sessions") or {}
        sessions = sessions.values() if isinstance(sessions, dict) else sessions
        refs = [(((x or {}).get("data") or {}).get("settings") or {}).get("defaultRole")
                for x in sessions] + [(k or {}).get("id") for k in rs.get("keysets") or []]
        found = [by_id[i] for i in dict.fromkeys(refs) if i in by_id]
        many = len(found) > 1
        keys, settings, types = [], [], []
        for ks in found:
            kind = ks.get("type") or ""
            types.append(kind)
            role = parse_role(ks)
            for k in role["keys"]:
                k["keyset"] = ks.get("id")
                if many:
                    k["options"].insert(0, ["Device Type", kind])
                keys.append(k)
            settings += [["%s: %s" % (kind, n) if many else n, v] for n, v in role["settings"]]
        roles.append({"id": rs.get("id"), "gid": rs.get("gid"),
                      "keysets": [{"id": ks.get("id"), "type": ks.get("type"),
                                   "slots": (ks.get("settings") or {}).get("keysets") or []}
                                  for ks in found],
                      "label": rs.get("label") or rs.get("name") or "Role %s" % rs.get("id"),
                      "type": ", ".join(t for t in types if t), "keys": keys,
                      "settings": settings})
    return roles


def parse_role(r):
    """A role from the roles list: {"id", "label", "type", "keys", "settings"}; settings are
    the role's settings other than its keys, [[name, value]]."""
    return {"id": r.get("id"), "label": r.get("label"), "type": r.get("type"),
            "keys": _role_keys(r),
            "settings": _settings(r.get("settings"), skip=("keysets",))}


def parse_endpoint(e, role_names=None, role_gids=None):
    """A beltpack or transceiver from the endpoints list: {"kind", "id", "label", "type",
    "online", "firmware", ...}; a beltpack adds role, antenna, slot, battery (percent),
    time_left ("5 h 20 min"), rssi, link (link quality), frame_errors and talking (the keys
    keyed to talk)."""
    live = e.get("liveStatus") or {}
    kind_text = str(e.get("type") or "")
    upper = kind_text.upper()
    kind = "transceiver" if e.get("isGateway") is True else \
        "beltpack" if "BP" in upper or "BELT" in upper else \
        "transceiver" if "ANT" in upper or "TCVR" in upper or "TRANSCEIVER" in upper else "other"
    status = str(live.get("status") or "").lower()
    # (Arcadia: an empty live status is an endpoint that is offline.)
    offline = isinstance(e.get("liveStatus"), dict) and not e["liveStatus"]
    entry = {"kind": kind, "id": e.get("id"), "res": e.get("res"), "gid": e.get("gid"),
             "label": e.get("label"), "type": kind_text,
             "online": status == "online" if status else (False if offline else None),
             "firmware": e.get("versionSW")}
    if kind == "transceiver":
        entry["index"] = e.get("antennaIndex", live.get("antennaIndex", e.get("id")))
        return entry
    # Arcadia: the roleset the endpoint is associated with (by id, or by gid on 4.2.83).
    online = status == "online"
    gid = (live.get("rolesetAssociation") if online else None) or \
        (e.get("settings") or {}).get("rolesetAssociation") or live.get("rolesetAssociation")
    assoc = (live.get("association") or {}).get("dpId")
    if assoc is None:
        assoc = (e.get("association") or {}).get("dpId")
    role = live.get("role")
    if role in (None, NO_ROLE):  # (offline: its assigned role, or its default role)
        role = (e.get("role") or {}).get("id")
        if role is None:
            role = (e.get("settings") or {}).get("default_role")
    entry["role"] = (role_gids or {}).get(gid) or (role_names or {}).get(assoc) or \
        (role_names or {}).get(role) or (e.get("role") or {}).get("label")
    if kind == "other":  # a station: HelixNet remote or speaker station, a panel, ...
        entry["kind"] = "station"
        return entry
    entry["antenna"] = live.get("antennaIndex")
    entry["slot"] = live.get("antennaSlot")
    entry["battery"] = live.get("batteryLevel")
    entry["battery_type"] = live.get("batteryType")
    left = live.get("longevity") or {}
    entry["time_left"] = ("%d h %02d min" % (left.get("hours") or 0, left.get("minutes") or 0)
                          if left else None)
    entry["rssi"] = live.get("RSSI", live.get("rssi"))
    entry["link"] = live.get("linkQuality")
    entry["frame_errors"] = live.get("frameErrorRate")
    entry["talking"] = [k.get("keysetIndex") for k in live.get("keyState") or []
                        if "talk" in str(k.get("currentState") or "").lower()]
    entry["calling"] = bool(live.get("callState"))
    return entry


def parse_port(p, channel_names=None):
    """A station port: {"label", "type" (2W, 4W, SA, PGM, …), "online", "channels"}."""
    joined = [(channel_names or {}).get(int(c) if str(c).isdigit() else c, str(c))
              for c, state in (p.get("port_connections") or {}).items()
              # (FreeSpeak II base: connectionState; Arcadia: joinMode, "Talk-Listen" or so)
              if (state or {}).get("connectionState") or (state or {}).get("joinMode")]
    return {"label": p.get("port_label") or p.get("label") or p.get("port_desc") or
            str(p.get("port_id")), "res": p.get("res"),
            "channel_ids": sorted(int(c) for c, state in (p.get("port_connections") or {}).items()
                                  if str(c).isdigit() and ((state or {}).get("connectionState")
                                                           or (state or {}).get("joinMode"))),
            "desc": p.get("port_desc") if p.get("port_desc") != p.get("label") else None,
            "type": p.get("audioInterfaceType_shortName") or p.get("port_config_type"),
            "online": (p.get("liveStatus") or {}).get("online"),
            "channels": sorted(str(c) for c in joined),
            "settings": port_settings(p.get("port_settings") or {})}


def _db(value):
    return "%g dB" % value if isinstance(value, (int, float)) else str(value)


def port_settings(s):
    """A port's settings in words, [[name, value]]: gains, termination, VOX, pinout, silence
    suppression, network quality."""
    out = []
    if "inputGain" in s:
        out.append(["Input Gain", _db(s["inputGain"])])
    if "outputGain" in s:
        out.append(["Output Gain", _db(s["outputGain"])])
    if "termination" in s:
        out.append(["Termination", "On" if s["termination"] else "Off"])
    vox = s.get("vox") or {}
    if vox.get("state"):
        out.append(["VOX", "Off" if vox["state"] == "disabled" else "%s, %s, %s ms" % (
            str(vox["state"]).capitalize(), _db(vox.get("threshold")), vox.get("delay"))])
    if s.get("pinout"):
        out.append(["Pinout", str(s["pinout"]).capitalize()])
    if "silenceSupp" in s:
        out.append(["Silence Suppression", "On" if s["silenceSupp"] else "Off"])
    quality = s.get("networkQuality") or {}
    if quality.get("bitrate"):
        out.append(["Network Quality", "%s kb/s, %s ms packets" % (
            quality["bitrate"], quality.get("packetSize"))])
    return out


def nulling_text(answer):
    """A 2-wire port's nulling ({"nulling": …}) as shown: "Nulled", "Nulling", "Not nulled",
    or the station's own word; "" when not given."""
    value = (answer or {}).get("nulling") if isinstance(answer, dict) else answer
    if value is None or value == "":
        return ""
    if value is True:
        return "Nulled"
    if value is False:
        return "Not nulled"
    text = str(value).replace("_", " ").strip()
    known = {"done": "Nulled", "nulled": "Nulled", "complete": "Nulled", "completed": "Nulled",
             "in progress": "Nulling", "inprogress": "Nulling", "running": "Nulling",
             "nulling": "Nulling", "none": "Not nulled", "idle": "Not nulled",
             "failed": "Failed", "fail": "Failed", "error": "Failed"}
    return known.get(text.lower(), text[:1].upper() + text[1:])


# --- changes (sent from the Config tab) --------------------------------------------------

def _write(ip, path, body, timeout, token, method="POST"):
    """Send one change; a station that asks for a login answers 401 / 403 without `token`."""
    text, _ = _exchange(ip, path, timeout, token, body, method=method)
    return _json(path, text) if text.strip() else None


def change_role(ip, beltpack, role, token=None, timeout=3.0, device_id=1):
    """Give a beltpack or station (an endpoint from read()) a role. Arcadia: the endpoint's
    roleset association; FreeSpeak II base and LQ: its role."""
    if role.get("gid") and beltpack.get("res") and beltpack.get("gid"):
        return _write(ip, str(beltpack["res"]).rstrip("/") + "/changeassociation",
                      {"gid": beltpack["gid"], "association": {"gid": role["gid"]}},
                      timeout, token)
    return _write(ip, "/api/1/devices/%d/endpoints/%s/changerole" % (device_id, beltpack["id"]),
                  {"id": role["id"]}, timeout, token)


def set_key(ip, role, key, channel_ids, channel_gids=None, token=None, timeout=3.0):
    """Set the channels of one key of a role (a role from read(), a key of its "keys"). Only a
    station that keeps its roles as keysets (Arcadia) takes this; raises CcmError otherwise."""
    keyset = next((k for k in role.get("keysets") or [] if k["id"] == key.get("keyset")), None)
    if keyset is None:
        raise CcmError("this station's keys are set in CCM only")
    slots = []
    for slot in keyset["slots"]:
        slot = dict(slot)
        if slot.get("keysetIndex") == key.get("key"):
            slot["entities"] = [dict({"res": "/api/1/connections/%s" % c, "type": 0},
                                     **({"gid": (channel_gids or {})[c]}
                                        if (channel_gids or {}).get(c) else {}))
                                for c in channel_ids]
            slot.pop("connections", None)
        slots.append(slot)
    return _write(ip, "/api/2/keysets", {str(keyset["id"]): {
        "type": keyset["type"], "settings": {"keysets": slots}}}, timeout, token, "PUT")


def join_port(ip, port, channel_id, join=True, token=None, timeout=3.0):
    """Join a port (2-wire, 4-wire, …: a port from read()) to a channel, or take it out."""
    if not port.get("res"):
        raise CcmError("this port cannot be changed from here")
    return _write(ip, "%s/%s" % (str(port["res"]).rstrip("/"), "join" if join else "leave"),
                  {"target": "/api/1/connections/%s" % channel_id}, timeout, token)


def token_for(ip):
    """The login token kept from the last reading of a station (None: it asks no login)."""
    return _TOKENS.get(ip)


def check(ip, user, password, timeout=5.0, say=print):
    """Check a station's login the way the app logs in, for a login that fails (python -m
    dante_mapper.ccm ADDRESS): the login, then the device list asked with its token. Never
    prints the password or the token."""
    source = netif.source_address(ip)
    say("Station %s, sent from %s" % (ip, source[0] if source else "the default route"))
    try:
        token = login(ip, user, password, timeout)
    except CcmError as err:
        say("1. Login: %s" % err)
        return
    say("1. Login: accepted (a token of %d characters, starts %s)" % (len(token), token[:6]))
    try:
        listed = _list(_request(ip, "/api/2/devices", timeout, token))
        say("2. Device list with the token: read (%d device%s)" % (
            len(listed), "" if len(listed) == 1 else "s"))
    except CcmError as err:
        say("2. Device list with the token: %s" % (err.status or err))


# The lists --dump saves: everything read() asks for, on every kind of station.
DUMP_PATHS = ("/api/2/devices", "/api/1/devices/1", "/api/2/rolesets", "/api/2/keysets",
              "/api/1/roles", "/api/1/connections", "/api/1/connections/liveStatus",
              "/api/1/devices/endpoints", "/api/1/devices/1/endpoints",
              "/api/1/devices/interfaces/ports", "/api/1/devices/1/gpio")
SECRET = re.compile(r"pass|token|secret|credential|psk|auth|cert|private|pin$", re.I)


def redact(value):
    """`value` with every field whose name looks like a password, token or secret replaced
    by "(removed)"."""
    if isinstance(value, dict):
        return {k: "(removed)" if SECRET.search(str(k)) else redact(v) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v) for v in value]
    return value


def dump(ip, user, password, path, timeout=5.0, say=print, get=None, log_in=None):
    """Save what a station answers to each of DUMP_PATHS, passwords and tokens removed, to
    `path` as JSON (python -m dante_mapper.ccm ADDRESS --dump): to see where a station keeps
    a setting the app does not show yet. Never prints or saves the password or the token."""
    import json
    get = get or _get
    try:
        token = (log_in or login)(ip, user, password, timeout)
    except CcmError as err:
        say("Login: %s" % err)
        return None
    out = {}
    for item in DUMP_PATHS:
        try:
            out[item] = redact(get(ip, item, timeout, token))
        except CcmError as err:
            out[item] = {"error": str(err.status or err)}
    with open(path, "w") as f:
        json.dump(out, f, indent=1, default=str)
    say("Saved %s (%d lists; passwords and tokens removed)" % (path, len(out)))
    return path


if __name__ == "__main__":
    import getpass
    import sys
    args = [a for a in sys.argv[1:] if a != "--dump"]
    if len(args) != 1:
        print("Check a Clear-Com station's login: python -m dante_mapper.ccm ADDRESS\n"
              "Save what it answers (passwords removed): python -m dante_mapper.ccm ADDRESS "
              "--dump")
        sys.exit(2)
    user, password = input("User: ").strip(), getpass.getpass("Password (not shown): ")
    if "--dump" in sys.argv:
        dump(args[0], user, password, "ccm-%s.json" % args[0].replace(":", "-"))
    else:
        check(args[0], user, password)
