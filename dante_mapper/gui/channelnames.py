"""An amplifier's input and output names: a name edited in Config (kept on this computer by the
amplifier's MAC address), else the amplifier's own (its output names; its inputs' names from
its Dante receive channels).

Saved in QSettings "channel_names" as JSON: {MAC: {"in": {"1": name}, "out": {"1": name}}}."""

import json
import re

from PySide6.QtCore import QObject, QSettings, Signal

KEY = "channel_names"


class _Notifier(QObject):
    changed = Signal()  # a name was edited: the pages that show names show them again


notifier = _Notifier()


_cache = []  # [the saved names] (read once; again after a rename)


def _saved(settings=None):
    if settings is None and _cache:
        return _cache[0]
    try:
        data = json.loads((settings or QSettings()).value(KEY, "") or "{}")
    except (TypeError, ValueError):
        data = {}
    data = data if isinstance(data, dict) else {}
    if settings is None:
        _cache[:] = [data]
    return data


def edited(d, settings=None):
    """The names edited for device `d`: {"in": {n: name}, "out": {n: name}} (n from 1)."""
    data = _saved(settings)
    mine = next((data[m] for m in d.get("macs") or [] if m in data), {})
    return {kind: {int(n): str(name) for n, name in (mine.get(kind) or {}).items()
                   if str(n).isdigit() and name}
            for kind in ("in", "out")}


def amp_outputs(d):
    """The amplifier's own output names: {n: name}."""
    for key in ("unica", "lacoustics"):
        amp = d.get(key) or {}
        outputs = (amp.get("controls") or {}).get("outputs") or amp.get("outputs") or []
        names = {o["index"]: str(o.get("name") or "") for o in outputs
                 if isinstance(o, dict) and isinstance(o.get("index"), int) and o.get("name")}
        if names:
            return names
    return {}


def dante_inputs(d):
    """The inputs' names from the amplifier's Dante receive channels: {n: name}. A subscribed
    channel shows its source as Dante Controller does ("01@DANTE-TX"); else its own name."""
    out = {}
    for ch in d.get("rx_channels") or []:
        if not isinstance(ch.get("number"), int):
            continue
        device = ch.get("tx_device")
        if device == ".":  # (a channel of the amplifier itself)
            device = d.get("original_name") or d.get("name")
        name = "%s@%s" % (ch["tx_channel"], device) if ch.get("tx_channel") and device \
            else ch.get("name")
        if name:
            out[ch["number"]] = str(name)
    return out


def names(d, settings=None):
    """{"in": {n: name}, "out": {n: name}}: edited first, else the amplifier's own."""
    mine = edited(d, settings)
    return {"in": {**dante_inputs(d), **mine["in"]},
            "out": {**amp_outputs(d), **mine["out"]}}


def apply(d, reading, settings=None):
    """A Controls page's reading with the names to show: each output's "name", and
    "input_names" (a list, input 1 first)."""
    shown = names(d, settings)
    outputs = [dict(o, name=shown["out"].get(o.get("index"), o.get("name") or ""))
               for o in reading.get("outputs") or [] if isinstance(o, dict)]
    count = max([len((reading.get("meters") or {}).get("inputs") or [])] +
                list(shown["in"]))
    return dict(reading, outputs=outputs,
                input_names=[shown["in"].get(n, "") for n in range(1, count + 1)])


def rename(d, kind, number, name, settings=None):
    """Keep `name` for input or output `number` ("in" / "out") of device `d`, by its first
    MAC address; an empty name goes back to the amplifier's own."""
    macs = d.get("macs") or []
    if not macs:
        return False
    settings = settings or QSettings()
    data = json.loads(json.dumps(_saved(settings)))  # (a copy: the cache is not changed)
    mac = next((m for m in macs if m in data), macs[0])
    entry = data.setdefault(mac, {})
    names_ = entry.setdefault(kind, {})
    if name.strip():
        names_[str(number)] = name.strip()
    else:
        names_.pop(str(number), None)
    if not any(entry.get(k) for k in ("in", "out")):
        data.pop(mac, None)
    settings.setValue(KEY, json.dumps(data))
    _cache.clear()
    notifier.changed.emit()
    return True


def short_name(name):
    """A channel's name as drawn under its meter: a subscribed input's transmit channel,
    without its device ("PA LEFT@NET1" -> "PA LEFT"). The full name is in the tooltip."""
    return (name or "").split("@")[0].strip() or name or ""


def initials(name):
    """A name too long for its label: its first word, then the first letter of each other
    word, a word's digits kept ("PA LEFT" -> "PAL", "SUB ARRAY L2" -> "SUBAL2")."""
    words = [w for w in re.split(r"[\s_\-./]+", name) if w]
    if len(words) < 2:
        return name
    rest = [w if w.isdigit() else w[0] + "".join(ch for ch in w[1:] if ch.isdigit())
            for w in words[1:]]
    return words[0] + "".join(rest)
