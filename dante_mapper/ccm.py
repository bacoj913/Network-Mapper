"""Clear-Com stations configured with the Core Configuration Manager (CCM), the web page
of a FreeSpeak II base (FSII-BASE-II), and of HelixNet, LQ and Arcadia stations.

The CCM page reads the station over HTTP on port 80, as JSON under /api/1/. No login is asked:
anyone who can reach the station can also change it, so this module only reads.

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

import json
import re
import urllib.error
import urllib.request

PORT = 80
NO_ROLE = 65535  # a beltpack's live role while it is offline
INTERFACES = range(5)  # the station's port interfaces (hardware index 0 to 4)


class CcmError(Exception):
    """The station did not answer, or its answer was not CCM's."""


def _get(ip, path, timeout):
    """GET a CCM path and parse its JSON."""
    url = "http://%s%s" % (ip, path)
    try:
        with urllib.request.urlopen(url, timeout=timeout) as reply:
            return json.loads(reply.read().decode("utf-8", "replace") or "null")
    except (urllib.error.URLError, OSError, ValueError) as err:
        raise CcmError("%s: %s" % (path, getattr(err, "reason", err))) from err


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


def read(ip, device_id=1, timeout=3.0, get=None):
    """Read a station: {"system": "ccm", "label", "firmware", "state", "uptime", "beltpacks",
    "transceivers", "stations", "roles", "channels", "ports", "gpio", "errors"}. Raises
    CcmError if the station does not answer at all. `get(ip, path, timeout)`: for tests."""
    get = get or _get
    status = get(ip, "/api/1/devices/%d/liveStatus" % device_id, timeout)
    if not isinstance(status, dict):
        raise CcmError("not a CCM station")
    out = {"system": "ccm", "label": status.get("label"), "firmware": status.get("version"),
           "state": status.get("state"), "uptime": status.get("uptime"), "beltpacks": [],
           "transceivers": [], "stations": [], "roles": [], "channels": [], "ports": [],
           "gpio": [], "errors": []}

    def part(path, default):
        try:
            value = get(ip, path, timeout)
            return value if value is not None else default
        except CcmError as err:
            out["errors"].append(str(err))
            return default

    roles = part("/api/1/roles", [])
    role_names = {r.get("id"): r.get("label") for r in _list(roles)}
    out["roles"] = [parse_role(r) for r in _list(roles)]
    for e in _list(part("/api/1/devices/%d/endpoints" % device_id, [])):
        out_entry = parse_endpoint(e, role_names)
        out[{"beltpack": "beltpacks", "transceiver": "transceivers"}.get(
            out_entry["kind"], "stations")].append(out_entry)
    channels = {c.get("id"): {"id": c.get("id"), "label": c.get("label"),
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
            state = str(p.get("joinState") or "")
            if state.lower().startswith("talk") or (p.get("events") or {}).get("talk"):
                channel["talking"].append(label)
            if (p.get("events") or {}).get("call"):
                channel["calling"] = True
    out["channels"] = sorted(channels.values(), key=lambda c: str(c["label"] or ""))
    names = {c["id"]: c["label"] for c in channels.values()}
    for r in out["roles"]:
        for k in r["keys"]:
            k["channel_names"] = [names.get(i) or str(i) for i in k["channels"]]
    for hw in INTERFACES:
        for p in _list(part("/api/1/devices/%d/interfaces/%d/ports" % (device_id, hw), [])):
            out["ports"].append(parse_port(p, names))
    out["gpio"] = [{"label": g.get("label"), "kind": "GPO" if g.get("type") == 1 else "GPI",
                    "on": (g.get("liveStatus") or {}).get("status")}
                   for g in _list(part("/api/1/devices/%d/gpio" % device_id, []))]
    # The interfaces a station does not have answer 404: not an error worth showing.
    out["errors"] = [e for e in out["errors"] if "/interfaces/" not in e]
    for t in out["transceivers"]:
        t["beltpacks"] = sum(1 for b in out["beltpacks"]
                             if b["online"] and b.get("antenna") == t.get("index"))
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
        for c in k.get("connections") or []:
            tail = str((c or {}).get("res") or "").rstrip("/").rpartition("/")[2]
            if tail.isdigit():
                ids.append(int(tail))
        keys.append({"key": k.get("keysetIndex"), "channels": ids,
                     "reply": bool(k.get("isReplyKey")),
                     "options": _settings(k, skip=("keysetIndex", "isReplyKey",
                                                   "connections"))})
    return keys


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


def parse_role(r):
    """A role from the roles list: {"id", "label", "type", "keys", "settings"}; settings are
    the role's settings other than its keys, [[name, value]]."""
    return {"id": r.get("id"), "label": r.get("label"), "type": r.get("type"),
            "keys": _role_keys(r),
            "settings": _settings(r.get("settings"), skip=("keysets",))}


def parse_endpoint(e, role_names=None):
    """A beltpack or transceiver from the endpoints list: {"kind", "id", "label", "type",
    "online", "firmware", ...}; a beltpack adds role, antenna, slot, battery (percent),
    time_left ("5 h 20 min"), rssi, link (link quality), frame_errors and talking (the keys
    keyed to talk)."""
    live = e.get("liveStatus") or {}
    kind_text = str(e.get("type") or "")
    upper = kind_text.upper()
    kind = "beltpack" if "BP" in upper or "BELT" in upper else \
        "transceiver" if "ANT" in upper or "TCVR" in upper or "TRANSCEIVER" in upper else "other"
    status = str(live.get("status") or "").lower()
    entry = {"kind": kind, "id": e.get("id"), "label": e.get("label"), "type": kind_text,
             "online": status == "online" if status else None,
             "firmware": e.get("versionSW")}
    if kind == "transceiver":
        entry["index"] = e.get("antennaIndex", live.get("antennaIndex", e.get("id")))
        return entry
    role = live.get("role")
    if role in (None, NO_ROLE):
        role = (e.get("role") or {}).get("id")
    entry["role"] = (role_names or {}).get(role) or (e.get("role") or {}).get("label")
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
    entry["rssi"] = live.get("RSSI")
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
              if (state or {}).get("connectionState")]
    return {"label": p.get("port_label") or p.get("port_desc") or str(p.get("port_id")),
            "type": p.get("audioInterfaceType_shortName") or p.get("port_config_type"),
            "online": (p.get("liveStatus") or {}).get("online"),
            "channels": sorted(str(c) for c in joined)}
