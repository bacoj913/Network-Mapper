"""A Powersoft Unica amplifier's Controls page in the Config tab, laid out as the L-Acoustics
one: the input meters, then a strip per output (meter, gain fader, mute, polarity, delay, and
its state: clip, limiter, protection), then the amplifier's panel (standby, identify) and its
status.

Values come from a reading: {"meters": unica.parse_meters, "outputs": [{"index", "name",
"gain" (dB), "mute", "invert", "delay" (ms), "clip", "limit", "errors"}], "standby",
"standby_gpi", "health": unica.parse_slows}. Each change is emitted as changed(label, value):
"Output 2 Gain" -> "-3 dB", "Output 2 Mute" -> "On", "Output 2 Delay" -> "4 ms"."""

from .. import unica
from .lacousticsview import LAcousticsPage


class PowersoftPage(LAcousticsPage):
    """One Unica amplifier: its meters, output strips and panel."""

    ROWS = [("Mute", "Mute", "check", 0, ""), ("Polarity", "Invert", "polarity", 0, ""),
            ("Delay", "Delay", "number", 100, " ms")]
    INFO = ("Temperature", "Mains", "Fan", "DSP Load", "Standby Control")

    def refresh(self, reading):
        meters = reading.get("meters") or {}
        states = meters.get("output") or []
        outputs = []
        for o in reading.get("outputs") or []:  # (its state from the meters and health)
            o = dict(o)
            state = states[o["index"] - 1] if o["index"] - 1 < len(states) else {}
            o["clip"] = state.get("clip")
            o["limit"] = state.get("limit")
            health = reading.get("health") or {}
            out = (health.get("outputs") or [])[o["index"] - 1:o["index"]]
            if out and (out[0].get("protection") or out[0].get("unrecoverable")):
                o["errors"] = ["Protection"]
            elif out and out[0].get("thermal"):
                o["temperature_state"] = "high"
            outputs.append(o)
        super().refresh(dict(reading, outputs=outputs))

    def info_text(self, reading):
        health = reading.get("health") or {}
        temps = [t for t in (health.get("temps") or []) + [health.get("psu_temp")]
                 if t is not None]
        mains = unica.MAINS.get(health.get("mains"))
        load = (reading.get("meters") or {}).get("dsp_load")
        gpi = reading.get("standby_gpi")
        return {"Temperature": "%g °C" % max(temps) if temps else "",
                "Mains": mains[1].capitalize() if mains else "OK" if health else "",
                "Fan": (unica.FANS[health["fan"]].capitalize() if health.get("fan") in unica.FANS
                        else "OK") if health else "",
                "DSP Load": "" if load is None else "%d %%" % load,
                "Standby Control": "" if gpi is None else "Network" if gpi < 0 else
                "GPI %d" % (gpi + 1)}
