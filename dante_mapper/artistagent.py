"""Riedel Artist SNMP Agent: Artist's alarms, node count and client card count, read over SNMP.

The agent (Artist SNMP Agent, on a Windows computer, Net-SNMP with AgentX) is set in Settings →
Device Logins (kind "Artist SNMP agent": its address and read community). MIB
1.3.6.1.4.1.23056.1:

    .4   version
    .5   connection (the agent's connection to Artist)
    .11  alarm table: index, creation time, update time, type, description, severity, path
         (Node/<node>/Client/<card>/Port/<port>)
    .20  node count
    .21  client card count

Read only."""

import re
import struct

from . import snmp

BASE = "1.3.6.1.4.1.23056.1"
VERSION, CONNECTION, ALARMS, NODES, CARDS = 4, 5, 11, 20, 21
# The alarm table's columns (entry .11.1.<column>.<index>).
COLUMNS = {1: "index", 2: "created", 3: "updated", 4: "type", 5: "description",
           6: "severity", 7: "path"}
# Alarm severities as the agent numbers them (to confirm against a running agent).
SEVERITIES = {1: "Minor", 2: "Major", 3: "Critical", 4: "Down"}
# How each severity is reported on the map.
ISSUE_SEVERITY = {"Minor": "warning", "Major": "warning", "Critical": "error", "Down": "error"}


class ArtistAgentError(Exception):
    pass


def _text(value):
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace").strip("\x00 ").strip()
    return "" if value is None else str(value)


def _time(value):
    """A time as text: a DateAndTime (8 or 11 bytes) as "2026-01-02 03:04:05", else as sent."""
    if isinstance(value, bytes) and len(value) in (8, 11):
        year, month, day, hour, minute, second = struct.unpack(">HBBBBB", value[:7])
        if 1990 <= year <= 2100 and 1 <= month <= 12 and 1 <= day <= 31:
            return "%04d-%02d-%02d %02d:%02d:%02d" % (year, month, day, hour, minute, second)
    if isinstance(value, int):  # TimeTicks (hundredths of a second since the agent started)
        seconds = value // 100
        return "%d:%02d:%02d" % (seconds // 3600, seconds // 60 % 60, seconds % 60)
    return _text(value)


def severity_name(value):
    """A severity as a word: 3 -> "Critical"; a word sent by the agent is kept."""
    if isinstance(value, int):
        return SEVERITIES.get(value, "Severity %d" % value)
    text = _text(value)
    return text[:1].upper() + text[1:].lower() if text else ""


def where(path):
    """An alarm's path in plain words: "Node/1/Client/3/Port/2" -> "node 1, card 3, port 2"."""
    words = {"node": "node", "client": "card", "port": "port"}
    parts = [p for p in re.split(r"[/\\]", _text(path)) if p]
    out = []
    for name, value in zip(parts[::2], parts[1::2]):
        out.append("%s %s" % (words.get(name.lower(), name.lower()), value))
    return ", ".join(out) or _text(path)


def connected(value):
    """Whether the agent reports itself connected to Artist (None: not known)."""
    if isinstance(value, int):
        return {1: True, 0: False, 2: False}.get(value)
    text = _text(value).lower()
    if not text:
        return None
    if re.search(r"\b(dis|not|no|lost|down|fail)", text):
        return False
    if re.search(r"connect|online|\bup\b|\bok\b", text):
        return True
    return None


def parse(rows):
    """A walk of BASE ({suffix: value}) as a reading."""
    scalars, alarms = {}, {}
    for suffix, value in rows.items():
        parts = [int(p) for p in suffix.split(".") if p.isdigit()]
        if not parts:
            continue
        if parts[0] == ALARMS and len(parts) >= 4 and parts[1] == 1:
            column, index = parts[2], ".".join(map(str, parts[3:]))
            if column in COLUMNS:
                alarms.setdefault(index, {})[COLUMNS[column]] = value
        elif parts[0] != ALARMS:
            scalars.setdefault(parts[0], value)  # (.N.0, or .N for an agent without .0)
    out = {"system": "artist", "version": _text(scalars.get(VERSION)),
           "connection": _connection_text(scalars.get(CONNECTION)),
           "connected": connected(scalars.get(CONNECTION)),
           "nodes": scalars.get(NODES) if isinstance(scalars.get(NODES), int) else None,
           "client_cards": scalars.get(CARDS) if isinstance(scalars.get(CARDS), int) else None,
           "alarms": []}
    for index in sorted(alarms, key=lambda i: [int(p) for p in i.split(".")]):
        a = alarms[index]
        out["alarms"].append({
            "index": a.get("index") if a.get("index") is not None else index,
            "created": _time(a.get("created")), "updated": _time(a.get("updated")),
            "type": _text(a.get("type")), "description": _text(a.get("description")),
            "severity": severity_name(a.get("severity")), "path": _text(a.get("path")),
            "where": where(a.get("path"))})
    return out


def _connection_text(value):
    if isinstance(value, int):
        state = connected(value)
        return "Connected" if state else "Not connected" if state is False else str(value)
    return _text(value)


def read(host, community="public", port=161, timeout=2.0, client=None):
    """Read the agent: {"system": "artist", "agent", "version", "connection", "connected",
    "nodes", "client_cards", "alarms": [{"index", "created", "updated", "type",
    "description", "severity", "path", "where"}]}. Raises ArtistAgentError."""
    client = client or snmp.SnmpClient(host, community or "public", port, timeout)
    try:
        rows = client.walk(BASE)
    except (snmp.SnmpError, OSError) as err:
        raise ArtistAgentError(str(err))
    if not rows:
        raise ArtistAgentError("no Artist values: the Artist SNMP Agent is not running, or "
                               "the community is wrong")
    out = parse(rows)
    out["agent"] = host if port == 161 else "%s:%d" % (host, port)
    return out


def alarm_text(alarm):
    """An alarm in plain words: "Critical alarm: Fan failed (node 1, card 3)"."""
    what = alarm.get("description") or alarm.get("type") or "Alarm"
    text = "%s alarm: %s" % (alarm.get("severity") or "Artist", what)
    return text + (" (%s)" % alarm["where"] if alarm.get("where") else "")


def alarm_key(alarm):
    """What identifies an alarm between readings (its index can be reused)."""
    return (alarm.get("index"), alarm.get("created"), alarm.get("description"),
            alarm.get("path"))


def problems(name, data):
    """[(severity, text)] about one reading."""
    out = []
    if data.get("connected") is False:
        out.append(("error", "%s: the Artist SNMP Agent is not connected to Artist (%s)" % (
            name, data.get("connection") or "no connection")))
    for alarm in data.get("alarms") or []:
        out.append((ISSUE_SEVERITY.get(alarm.get("severity"), "warning"),
                    "%s: %s" % (name, alarm_text(alarm))))
    return out


def changes(name, old, new):
    """[(severity, text)] for the Log: new and cleared alarms, card and node count changes,
    and the connection to Artist lost or back."""
    out = []
    if old.get("connected") is True and new.get("connected") is False:
        out.append(("error", "%s: Artist SNMP Agent lost Artist" % name))
    elif old.get("connected") is False and new.get("connected") is True:
        out.append(("info", "%s: Artist SNMP Agent connected to Artist again" % name))
    before = {alarm_key(a): a for a in old.get("alarms") or []}
    now = {alarm_key(a): a for a in new.get("alarms") or []}
    for key, alarm in now.items():
        if key not in before:
            out.append((ISSUE_SEVERITY.get(alarm.get("severity"), "warning"),
                        "%s: new %s" % (name, alarm_text(alarm))))
    for key, alarm in before.items():
        if key not in now:
            out.append(("info", "%s: cleared: %s" % (name, alarm_text(alarm))))
    for key, what in (("client_cards", "client cards"), ("nodes", "nodes")):
        a, b = old.get(key), new.get(key)
        if isinstance(a, int) and isinstance(b, int) and a != b:
            out.append(("warning" if b < a else "info",
                        "%s: %s %d → %d" % (name, what, a, b)))
    return out
