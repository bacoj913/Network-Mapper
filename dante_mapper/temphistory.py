"""Temperatures over time: each amplifier's and switch's sensors, kept while the scanner runs,
for the temperature history windows and the Log.

The scanner engine keeps them (cli.State.temps), so that the helper engine, which runs in a
process of its own, has them too: the window asks for one device's (engine temp_history).
Points come from each scan and map update, and from the amplifiers' health read between scans
(about every 30 s). The Log notes the hottest sensor of a device each time it moves LOG_STEP_C
from the last one noted."""

import collections
import threading
import time

from . import units

KEEP_S = 24 * 3600  # s: the points kept for each sensor
MIN_GAP_S = 10.0  # s: at most a point this often for a sensor (the same reading again: none)
LOG_STEP_C = 5.0  # °C (9 °F): the hottest sensor moved this far since the last Log line


def sensors(device):
    """{sensor name: °C} of a map device or switch: a Powersoft amplifier's power supply and
    amplifier modules, an L-Acoustics amplifier's temperature, a switch's sensors."""
    out = {}
    health = (device.get("unica") or {}).get("health") or {}
    out.update(powersoft(health))
    temp = (device.get("lacoustics") or {}).get("temperature") \
        if isinstance(device.get("lacoustics"), dict) else None
    if _number(temp):
        out["Amplifier"] = float(temp)
    for n, s in enumerate((device.get("health") or {}).get("sensors") or [], 1):
        if s.get("kind") == "temperature" and _number(s.get("value")) and \
                (s.get("unit") or "°C") == "°C":
            out[s.get("name") or "Sensor %d" % n] = float(s["value"])
    return out


def powersoft(health):
    """{sensor name: °C} from a Powersoft amplifier's health (unica.parse_slows): its power
    supply, then each amplifier module's sides A and B."""
    out = {}
    if _number((health or {}).get("psu_temp")):
        out["Power Supply"] = float(health["psu_temp"])
    for n, temp in enumerate((health or {}).get("temps") or []):
        if _number(temp):
            out["Module %d %s" % (n // 2 + 1, "AB"[n % 2])] = float(temp)
    return out


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


class History:
    """Every device's temperatures, by its map id: {id: {"name", "sensors": {name: deque of
    (time, °C)}}}; safe to use from several threads."""

    def __init__(self):
        self.lock = threading.Lock()
        self.devices = {}
        self.logged = {}  # (id: the hottest °C last noted in the Log, or the first read)

    def note(self, source, name, readings, now=None):
        """Add a device's `readings` ({sensor: °C}). Returns a Log line when its hottest sensor
        moved LOG_STEP_C since the last one noted ("Temperature 158 °F, up from 149 °F"),
        else None (the first reading: none)."""
        if not source or not readings:
            return None
        now = time.time() if now is None else now
        with self.lock:
            entry = self.devices.setdefault(source, {"name": name, "sensors": {}})
            entry["name"] = name or entry["name"]
            for sensor, celsius in readings.items():
                points = entry["sensors"].setdefault(sensor, collections.deque())
                if points and (now - points[-1][0] < MIN_GAP_S or
                               (points[-1][1] == celsius and now - points[-1][0] < 60)):
                    continue  # (too soon, or the same reading again within a minute)
                points.append((now, celsius))
                while points and points[0][0] < now - KEEP_S:
                    points.popleft()
            hottest = max(readings.values())
            before = self.logged.get(source)
            if before is None or abs(hottest - before) >= LOG_STEP_C:
                self.logged[source] = hottest
            if before is None or abs(hottest - before) < LOG_STEP_C:
                return None
        return "Temperature %s, %s from %s" % (units.temp(hottest), "up" if hottest > before
                                               else "down", units.temp(before))

    def note_model(self, model, now=None):
        """Add every amplifier's and switch's temperatures from a map. Returns [(id, name,
        Log line)] for each device whose hottest sensor moved LOG_STEP_C."""
        out = []
        for item in list((model or {}).get("devices") or []) + \
                list((model or {}).get("switches") or []):
            line = self.note(item.get("id"), item.get("name") or "", sensors(item), now)
            if line:
                out.append((item.get("id"), item.get("name") or "", line))
        return out

    def get(self, source):
        """One device's history as plain lists: {"name", "sensors": {name: [[time, °C]]}}
        ({} if none was read)."""
        with self.lock:
            entry = self.devices.get(source)
            if entry is None:
                return {}
            return {"name": entry["name"],
                    "sensors": {k: [list(p) for p in v] for k, v in entry["sensors"].items()}}
