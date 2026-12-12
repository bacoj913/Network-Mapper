"""Map Overlays → Health: each device's and switch's state in a few words, and its color.

A device or switch with a problem: its worst problem ("error" or "warning"), in short. One
whose health or status is read and fine (an amplifier, a Dante, AVB, intercom, Yamaha or
DirectOut device): "ok", with its main reading (temperature, battery) or "OK". Anything
else (nothing read about its health): None, drawn plain."""

from . import units
import re

ORDER = {"error": 0, "warning": 1}


def short(text, name):
    """An issue's text in a few words: without the device's name before it, and without its
    explanation after a period, a colon or a parenthesis."""
    for prefix in (name + ": ", name + "'s ", name + " "):
        if name and text.startswith(prefix):
            text = text[len(prefix):]
            break
    text = re.split(r"\. |; | \(|: (?=[a-z])", text, maxsplit=1)[0]
    text = re.sub(r"^(is|are|has) (?=\w)", "", text)  # ("is on a 100 Mb/s port")
    return text[:1].upper() + text[1:]


def _worst(issues):
    found = [i for i in issues if i.get("severity") in ORDER]
    return min(found, key=lambda i: ORDER[i["severity"]]) if found else None


def device(d, issues):
    """(state, text) for a device on the map: state "error", "warning", "ok" or None."""
    worst = _worst(issues)
    if d.get("missing"):
        return "error", "Offline"
    if worst:
        return worst["severity"], short(worst["text"], d.get("name") or "")
    temps = []
    health = (d.get("unica") or {}).get("health")
    if health:
        temps += [t for t in (health.get("temps") or []) + [health.get("psu_temp")]
                  if t is not None]
    la = d.get("lacoustics") or {}
    if la.get("temperature") is not None:
        temps.append(la["temperature"])
    comms = d.get("comms") or {}
    if comms.get("error"):
        comms = {}
    if isinstance(comms.get("temperature"), (int, float)):  # (a Glensound unit)
        temps.append(comms["temperature"])
    temps += [h["value"] for h in comms.get("health") or []  # (an intercom station's sensors)
              if isinstance(h, dict) and h.get("kind") == "temperature"
              and isinstance(h.get("value"), (int, float))]
    if temps:
        return "ok", units.temp(max(temps))
    channels = (d.get("wireless") or {}).get("channels") or []
    batteries = [c.get("battery_percent") for c in channels if c.get("battery_percent")]
    if batteries:
        return "ok", "Battery %d %%" % min(batteries)
    if health or la or channels or comms or _read(d):
        return "ok", "OK"
    return None, ""


def _read(d):
    """Whether the device answered a status read: Dante (control or its status reports),
    AVB / Milan, Yamaha RCP or DirectOut."""
    if (d.get("rcp") or {}).get("error") not in (None, "", "none", "None"):
        return False
    return bool(d.get("dante") or d.get("clock_sync") is not None or d.get("link_speed") or
                d.get("avb") or d.get("rcp") or d.get("directout"))


def switch_temp(sw):
    """A switch's hottest temperature sensor as text ("51 °C"), "" with none read."""
    temps = [s["value"] for s in ((sw or {}).get("health") or {}).get("sensors") or []
             if s.get("kind") == "temperature" and isinstance(s.get("value"), (int, float))]
    return units.temp(max(temps)) if temps else ""


def switch(sw, issues):
    """(state, text) for a switch: its worst problem, else its hottest sensor or "OK"."""
    worst = _worst(issues)
    if worst:
        return worst["severity"], short(worst["text"], sw.get("name") or "")
    health = sw.get("health") or {}
    if switch_temp(sw):
        return "ok", switch_temp(sw)
    if health:
        return "ok", "OK"
    return None, ""
