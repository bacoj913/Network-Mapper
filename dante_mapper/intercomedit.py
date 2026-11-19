"""Intercom changes: the values that can be changed on an intercom device, named as the Offline
and Online window compares them (resolve.intercom_settings), the choices for each, a reading
with changes applied, and how each change is sent.

    "<beltpack or station> Role"   a role from the station's roles    Clear-Com: change_role
    "<role> Key <A-D or n>"        a channel, or Unassigned           Clear-Com (Arcadia): set_key
    "<port> Channels"              a channel, or None                 Clear-Com: join / leave
    "<output port> Sources"        an input port, or None             Riedel (RRCS): SetXp / KillXp
    "Channel <n> Listen"           On or Off                          Green-GO (OSC script)
    "Channel <n> Level"            -40 dB to 12 dB                    Green-GO (OSC script)
    "Main Level", "Program Level"  -40 dB to 12 dB                    Green-GO (OSC script)
    a Glensound setting            its values (glensound.py)          Glensound (GS protocol)

Changes are kept as {label: value} per device until they are sent (Review Changes… → Send…,
or Go Online… with Push)."""

import copy

from . import ccm, glensound, greengo, rrcs

BELTPACK_KEYS = "ABCD"
UNASSIGNED = "Unassigned"
NONE = "None"


def is_beltpack(role):
    """Whether a role is for a beltpack (its keys are A to D and Reply)."""
    kind = str(role.get("type") or "").upper()
    return "BP" in kind or "BELTPACK" in kind


def key_name(role, key, position):
    """A key's name as the Roles page shows it: A to D on a beltpack, else its number."""
    if key.get("reply"):
        return "Reply"
    keys = [k for k in role.get("keys") or [] if not k.get("reply")]
    if is_beltpack(role):
        first = 0 if any(k.get("key") == 0 for k in keys) else 1
        index = (key.get("key") if key.get("key") is not None else position) - first
        return BELTPACK_KEYS[index] if 0 <= index < len(BELTPACK_KEYS) else str(index + 1)
    first = 1 if any(k.get("key") == 0 for k in keys) else 0
    return str((key.get("key") or 0) + first) if key.get("key") is not None else \
        str(position + 1)


def _channels_text(names):
    return ", ".join(names)


def values(reading):
    """{label: (kind, text, target)} for every value of a Clear-Com reading that is compared;
    kind "role", "key" or "port"; target what the value belongs to."""
    out = {}
    system = (reading or {}).get("system")
    if system == "rrcs":
        return _rrcs_values(reading)
    if system == "greengo":
        return _greengo_values(reading)
    if system == "glensound":
        return {label: ("gs", text, section)
                for label, (section, text) in glensound.values(reading).items()}
    if system != "ccm":
        return out
    for e in (reading.get("beltpacks") or []) + (reading.get("stations") or []):
        if isinstance(e, dict) and e.get("label"):
            out["%s Role" % e["label"]] = ("role", e.get("role") or "", e)
    for role in reading.get("roles") or []:
        if not isinstance(role, dict):
            continue
        for i, key in enumerate(role.get("keys") or []):
            if key.get("reply"):
                continue
            label = "%s Key %s" % (role.get("label") or role.get("id"), key_name(role, key, i))
            out[label] = ("key", _channels_text(key.get("channel_names") or []) or UNASSIGNED,
                          (role, key))
    for port in reading.get("ports") or []:
        if isinstance(port, dict) and port.get("label"):
            out["%s Channels" % port["label"]] = (
                "port", _channels_text(port.get("channels") or []) or NONE, port)
    return out


def port_name(port):
    """A Riedel port's name as the app shows it: its long name, else its label."""
    return port.get("name") or port.get("label") or port.get("address") or ""


def _rrcs_values(reading):
    names = {p.get("address"): port_name(p) for p in reading.get("ports") or []}
    out = {}
    for p in reading.get("ports") or []:
        if not p.get("output") or not p.get("address"):
            continue
        sources = [names.get(x["src"], x["src"]) for x in reading.get("crosspoints") or []
                   if x.get("dst") == p["address"]]
        out["%s Sources" % port_name(p)] = ("xp", _channels_text(sources) or NONE, p)
    return out


def _db(value):
    return "" if value is None else "%d dB" % round(value)


def _greengo_values(reading):
    out = {}
    for n, c in sorted((reading.get("channels") or {}).items(), key=lambda x: int(x[0])):
        if c.get("listen") is not None:
            out["Channel %s Listen" % n] = ("listen", "On" if c["listen"] else "Off", n)
        if c.get("level") is not None:
            out["Channel %s Level" % n] = ("level", _db(c["level"]), n)
    for key, label in (("level_main", "Main Level"), ("level_pgm", "Program Level")):
        if reading.get(key) is not None:
            out[label] = ("level", _db(reading[key]), key)
    return out


def writable(reading, label):
    """Whether a value can be changed from the app (and why not, as a note)."""
    found = values(reading).get(label)
    if not found:
        return False, ""
    kind, _, target = found
    if kind == "xp":
        return len(str(target.get("address")).split(".")) == 3, ""
    if kind in ("listen", "level"):
        return True, ""
    if kind == "gs":
        if reading.get("exclusive") and reading.get("access") is False:
            return False, "Another Glensound controller has exclusive access."
        return reading.get("password_ok") is not False, "" if reading.get(
            "password_ok") is not False else "Password refused: set it in Settings → Device " \
            "Logins (Glensound)."
    if kind == "role":
        return bool(target.get("id") is not None and reading.get("roles")), \
            "" if reading.get("roles") else "No roles read."
    if kind == "key":
        role, _ = target
        return bool(role.get("keysets")), "" if role.get("keysets") else \
            "Keys are set in CCM on this station."
    return bool(target.get("res")), "" if target.get("res") else \
        "This port is set in CCM on this station."


def choices(reading, label):
    """The values a label can take: the roles, or the channels (with Unassigned / None)."""
    found = values(reading).get(label)
    if not found:
        return []
    channels = sorted({c.get("label") for c in reading.get("channels") or []
                       if isinstance(c, dict) and c.get("label")}, key=str.lower)
    if found[0] == "role":
        return sorted({r.get("label") for r in reading.get("roles") or [] if r.get("label")},
                      key=str.lower)
    if found[0] == "xp":
        return [NONE] + sorted({port_name(p) for p in reading.get("ports") or []
                                if p.get("input") and p.get("address")}, key=str.lower)
    if found[0] == "listen":
        return ["On", "Off"]
    if found[0] == "level":
        return ["%d dB" % v for v in greengo.LEVELS]
    if found[0] == "gs":
        return glensound.choices(reading, label)
    return [UNASSIGNED if found[0] == "key" else NONE] + channels


def apply(reading, edits):
    """A copy of a reading with the changes ({label: value}) in it, as it will read once they
    are sent."""
    out = copy.deepcopy(reading)
    found = values(out)
    for label, value in (edits or {}).items():
        if label not in found:
            continue
        kind, _, target = found[label]
        if kind == "gs":
            for row in out.get("settings") or []:
                if row[1] == label:
                    row[2] = value
            continue
        if kind == "xp":
            by_name = {port_name(p): p.get("address") for p in out.get("ports") or []}
            out["crosspoints"] = [x for x in out.get("crosspoints") or []
                                  if x.get("dst") != target["address"]] + [
                {"src": by_name.get(n, n), "dst": target["address"]}
                for n in _names(value, NONE)]
            continue
        if kind == "listen":
            out["channels"][target]["listen"] = 1 if value == "On" else 0
            continue
        if kind == "level":
            db = _level(value)
            if isinstance(target, str):
                out[target] = db
            else:
                out["channels"][target]["level"] = db
            continue
        if kind == "role":
            target["role"] = value
        elif kind == "key":
            target[1]["channel_names"] = _names(value, UNASSIGNED)
        else:
            target["channels"] = _names(value, NONE)
    return out


def _names(value, empty):
    return [] if value in ("", empty, None) else [x.strip() for x in str(value).split(",")
                                                  if x.strip()]


def _level(value):
    """"-6 dB" -> -6."""
    try:
        return int(str(value).split()[0])
    except (ValueError, IndexError):
        raise ValueError("not a level: %s" % value)


def describe(label, old, new):
    """A change in words, for the Log and the confirm box: "BP-01 Role: Producer → Director"."""
    return "%s: %s → %s" % (label, old or "none", new or "none")


def send(ip, reading, label, value, token=None, timeout=3.0):
    """Send one change to an intercom device (`reading`: its reading before the change).
    Raises ccm.CcmError (a 401 / 403 when it asks for a login), rrcs.RrcsError, or
    glensound.GlensoundError."""
    found = values(reading).get(label)
    if not found:
        raise ccm.CcmError("%s: not on this station" % label)
    kind, old, target = found
    host, _, given = str(ip).partition(":")
    if kind == "gs":
        return glensound.send(host, reading, label, value, timeout=timeout)
    if kind == "xp":
        by_name = {port_name(p): p.get("address") for p in reading.get("ports") or []}
        now = _names(value, NONE)
        missing = [n for n in now if n not in by_name]
        if missing:
            raise rrcs.RrcsError("no port %s on this Artist" % ", ".join(missing))
        before = {x["src"] for x in reading.get("crosspoints") or []
                  if x.get("dst") == target["address"]}
        wanted = {by_name[n] for n in now}
        gateway = int(given) if given else reading.get("port") or rrcs.PORT
        for src in sorted(before - wanted):
            rrcs.set_xp(host, src, target["address"], False, gateway, timeout)
        for src in sorted(wanted - before):
            rrcs.set_xp(host, src, target["address"], True, gateway, timeout)
        return None
    if kind in ("listen", "level"):
        port = reading.get("port") or greengo.PORT
        if kind == "listen":
            greengo.send(host, "/ggo/cmd/channel/listen", 1 if value == "On" else 0,
                         int(target), port=port)
        elif isinstance(target, str):
            which = {"level_main": "main", "level_pgm": "pgm"}[target]
            greengo.send(host, "/ggo/cmd/level/" + which, _level(value), port=port)
        else:
            greengo.send(host, "/ggo/cmd/channel/level", _level(value), int(target), port=port)
        return None
    channels = {c.get("label"): c for c in reading.get("channels") or [] if c.get("label")}

    def channel_ids(names):
        missing = [n for n in names if n not in channels]
        if missing:
            raise ccm.CcmError("no channel %s on this station" % ", ".join(missing))
        return [channels[n]["id"] for n in names]
    if kind == "role":
        role = next((r for r in reading.get("roles") or [] if r.get("label") == value), None)
        if role is None:
            raise ccm.CcmError("no role %s on this station" % value)
        return ccm.change_role(ip, target, role, token=token, timeout=timeout)
    if kind == "key":
        role, key = target
        ids = channel_ids(_names(value, UNASSIGNED))
        return ccm.set_key(ip, role, key, ids, {c["id"]: c.get("gid") for c in channels.values()},
                           token=token, timeout=timeout)
    now = set(channel_ids(_names(value, NONE)))
    before = set(target.get("channel_ids") or [])
    for channel in sorted(before - now):
        ccm.join_port(ip, target, channel, join=False, token=token, timeout=timeout)
    for channel in sorted(now - before):
        ccm.join_port(ip, target, channel, token=token, timeout=timeout)
    return None
