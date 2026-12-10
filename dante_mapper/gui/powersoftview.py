"""A Powersoft Unica amplifier's Controls page in the Config tab, laid out as the L-Acoustics
one: the input meters, then a strip per output (meter, gain fader, mute, polarity, delay, and
its state: clip, limiter, protection), then the amplifier's panel (standby, identify) and its
status.

Values come from a reading: {"meters": unica.parse_meters, "outputs": [{"index", "name",
"gain" (dB), "mute", "invert", "delay" (ms), "clip", "limit", "errors"}], "standby",
"standby_gpi", "health": unica.parse_slows}. Each change is emitted as changed(label, value):
"Output 2 Gain" -> "-3 dB", "Output 2 Mute" -> "On", "Output 2 Delay" -> "4 ms"."""

from .. import units
import math

from PySide6.QtWidgets import QHBoxLayout, QWidget

from .. import unica
from .lacousticsview import LAcousticsPage
from .widgets import Segmented


# The output meters in volts: a fixed scale, the same on every amplifier, from TOP_VOLTS at
# the top; the meter's height is the output's peak voltage, its color how close it is to clip.
TOP_VOLTS = 200.0
VOLT_MARKS = (200, 100, 50, 20, 10, 3, 1)


def volts_db(volts):
    """A voltage as a level on the volts scale (dB under TOP_VOLTS); None for none read."""
    if volts is None:
        return None
    return 20 * math.log10(volts / TOP_VOLTS) if volts > 0 else -200.0


def volts_text(volts):
    """A voltage for a scale mark or readout: 0.05, 2.2, 35."""
    return "%.2f" % volts if volts < 1 else "%.1f" % volts if volts < 10 else \
        "%d" % round(volts)


class PowersoftPage(LAcousticsPage):
    """One Unica amplifier: its meters, output strips and panel."""

    ROWS = [("Mute", "Mute", "check", 0, ""), ("Polarity", "Invert", "polarity", 0, ""),
            ("Delay", "Delay", "number", 100, " ms"),
            ("Speaker Gain", "Speaker", "gain", 0, "")]
    INFO = ("Temperature", "Mains", "Fan", "DSP Load", "Standby Control")
    unit_volts = False  # (the last unit chosen: a page made again opens in it)

    def __init__(self, reading, editable=True):
        self.volts = PowersoftPage.unit_volts  # (the scales in dB, or volts: dB | V)
        self.ROWS = [row if row[0] != "Delay" else row[:3] + (int(unica.MAX_DELAY_MS),) +
                     row[4:] for row in PowersoftPage.ROWS]  # (the delay's range: the block's)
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
        for o in reading.get("outputs") or []:  # (the inputs the matrix sends to each)
            self.set_fed(o["index"], o.get("sources"), reading.get("input_names") or [])
        if self.input_names is not None:  # (the source each input is on: P1, P2..)
            self.input_names.set_sources(unica.input_sources(reading))
        self._scales(states)

    def _scales(self, states):
        """The scales, meters and readouts in the unit chosen: dB, or volts (an input's from
        its dB under full scale; an output's a fixed volts scale, its meter the voltage)."""
        full = 0.7746 * 10 ** (unica.INPUT_FULL_DBU / 20)
        if self.scales["inputs"] is not None:
            self.scales["inputs"].set_text(
                (lambda db: volts_text(full * 10 ** (db / 20.0))) if self.volts else str)
        marks = [(volts_db(v), "%g" % v) for v in VOLT_MARKS] if self.volts else None
        levels = (self.reading.get("meters") or {}).get("outputs") or []
        for n, (scale, meter, readout) in enumerate(zip(
                self.scales["outputs"], self.meters["outputs"], self.readouts)):
            state = states[n] if n < len(states) else {}
            scale.set_marks(marks)
            meter.set_marks([db for db, _ in marks] if marks else None)
            readout.setVisible(self.volts)
            if self.volts:
                v, a = state.get("volts"), state.get("amps")
                meter.set_level(volts_db(v), heat=levels[n] if n < len(levels) else None)
                readout.setText("%s V · %.1f A" % (volts_text(v or 0.0), a or 0.0)
                                if v is not None else "—")

    def info_text(self, reading):
        health = reading.get("health") or {}
        temps = [t for t in (health.get("temps") or []) + [health.get("psu_temp")]
                 if t is not None]
        mains = unica.MAINS.get(health.get("mains"))
        load = (reading.get("meters") or {}).get("dsp_load")
        gpi = reading.get("standby_gpi")
        return {"Temperature": units.temp(max(temps)) if temps else "",
                "Mains": mains[1].capitalize() if mains else "OK" if health else "",
                "Fan": (unica.FANS[health["fan"]].capitalize() if health.get("fan") in unica.FANS
                        else "OK") if health else "",
                "DSP Load": "" if load is None else "%d %%" % load,
                "Standby Control": "" if gpi is None else "Network" if gpi < 0 else
                "GPI %d" % (gpi + 1)}
