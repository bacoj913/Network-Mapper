"""A Powersoft Unica amplifier's Controls page in the Config tab, laid out as the L-Acoustics
one: the input meters, then a strip per output (meter, gain fader, mute, polarity, delay, and
its state: clip, limiter, protection), then the amplifier's panel (standby, identify) and its
status.

Values come from a reading: {"meters": unica.parse_meters, "outputs": [{"index", "name",
"gain" (dB), "mute", "invert", "delay" (ms), "clip", "limit", "errors"}], "standby",
"standby_gpi", "health": unica.parse_slows}. Each change is emitted as changed(label, value):
"Output 2 Gain" -> "-3 dB", "Output 2 Mute" -> "On", "Output 2 Delay" -> "4 ms"."""

from PySide6.QtWidgets import QHBoxLayout, QWidget

from .. import unica
from .lacousticsview import LAcousticsPage
from .widgets import Segmented


CLIP_FROM_VOLTS = 1.0  # the least output voltage the voltage at clip is worked out from


def volts_text(volts):
    """A voltage for a scale mark or readout: 0.05, 2.2, 35."""
    return "%.2f" % volts if volts < 1 else "%.1f" % volts if volts < 10 else \
        "%d" % round(volts)


class PowersoftPage(LAcousticsPage):
    """One Unica amplifier: its meters, output strips and panel."""

    ROWS = [("Mute", "Mute", "check", 0, ""), ("Polarity", "Invert", "polarity", 0, ""),
            ("Delay", "Delay", "number", 100, " ms")]
    INFO = ("Temperature", "Mains", "Fan", "DSP Load", "Standby Control")
    unit_volts = False  # (the last unit chosen: a page made again opens in it)

    def __init__(self, reading, editable=True):
        self.volts = PowersoftPage.unit_volts  # (the scales in dB, or volts: dB | V)
        self.clip_volts = {}  # {output index: (peak V, V at clip) from its strongest signal}
        super().__init__(reading, editable)

    def _in_header(self):
        holder = QWidget()
        row = QHBoxLayout(holder)
        row.setContentsMargins(0, 0, 0, 0)
        switch = Segmented([("dB", "Levels in dB: inputs under full scale, outputs under "
                                   "clip"),
                            ("V", "Levels in volts: input and output voltage, output "
                                  "current")], 1 if self.volts else 0)
        switch.changed.connect(self._unit)
        row.addWidget(switch)
        self.unit_switch = switch
        return holder

    def _unit(self, index):
        self.volts = PowersoftPage.unit_volts = index == 1
        self.refresh(self.reading)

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
        self.reading = reading
        self._scales(states)

    def _scales(self, states):
        """The scales and readouts in the unit chosen: dB, or volts (an input's from its
        dB under full scale; an output's from its voltage at clip, once it has had signal)."""
        full = 0.7746 * 10 ** (unica.INPUT_FULL_DBU / 20)
        if self.scales["inputs"] is not None:
            self.scales["inputs"].set_text(
                (lambda db: volts_text(full * 10 ** (db / 20.0))) if self.volts else str)
        for n, (scale, readout) in enumerate(zip(self.scales["outputs"], self.readouts)):
            state = states[n] if n < len(states) else {}
            # (The voltage at clip is worked out from the signal: from a near-silent output it
            # changes with each reading, so the scale holds the one from the strongest signal.)
            v = state.get("volts") or 0.0
            if state.get("clip_volts") and v >= CLIP_FROM_VOLTS and \
                    v > self.clip_volts.get(n, (0.0, None))[0]:
                self.clip_volts[n] = (v, state["clip_volts"])
            top = self.clip_volts.get(n, (0.0, None))[1]
            scale.set_text((lambda db, top=top: volts_text(top * 10 ** (db / 20.0)))
                           if self.volts and top else str)
            readout.setVisible(self.volts)
            if self.volts:
                v, a = state.get("volts"), state.get("amps")
                readout.setText("%s V · %.1f A" % (volts_text(v or 0.0), a or 0.0)
                                if v is not None else "—")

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
