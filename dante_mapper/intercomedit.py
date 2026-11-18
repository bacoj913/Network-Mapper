"""Intercom changes: the values that can be changed on an intercom device, named as the Offline
and Online window compares them (resolve.intercom_settings), the choices for each, a reading
with changes applied, and how each change is sent.

    "<beltpack or station> Role"   a role from the station's roles    Clear-Com: change_role
    "<role> Key <A-D or n>"        a channel, or Unassigned           Clear-Com (Arcadia): set_key
    "<port> Channels"              a channel, or None                 Clear-Com: join / leave

Changes are kept as {label: value} per device until they are sent (Review Changes… → Send…,
or Go Online… with Push)."""

import copy

from . import ccm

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
    if (reading or {}).get("system") != "ccm":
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


def writable(reading, label):
    """Whether a value can be changed from the app (and why not, as a note)."""
    found = values(reading).get(label)
    if not found:
        return False, ""
    kind, _, target = found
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
                       if c.get("label")}, key=str.lower)
    if found[0] == "role":
        return sorted({r.get("label") for r in reading.get("roles") or [] if r.get("label")},
                      key=str.lower)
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


def describe(label, old, new):
    """A change in words, for the Log and the confirm box: "BP-01 Role: Producer → Director"."""
    return "%s: %s → %s" % (label, old or "none", new or "none")


def send(ip, reading, label, value, token=None, timeout=3.0):
    """Send one change to a Clear-Com station (`reading`: its reading before the change).
    Raises ccm.CcmError (a 401 / 403 when it asks for a login)."""
    found = values(reading).get(label)
    if not found:
        raise ccm.CcmError("%s: not on this station" % label)
    kind, old, target = found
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
