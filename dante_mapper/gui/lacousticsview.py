"""An L-Acoustics amplifier's Controls page in the Config tab, drawn like the Glensound page:
the input meters, then a strip per output (meter, gain fader, mute, polarity, delay, volume,
and its state: temperature, clip, limit, faults), then the amplifier's own panel (standby,
identify, preset, layout, clock).

Values come from a reading (lacoustics.amp_reading); each change is emitted as
changed(label, value): "Output 2 Gain" -> "-3 dB", "Output 2 Mute" -> "On", "Standby" ->
"On", "Identify" -> "On"."""

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import (QCheckBox, QGridLayout, QHBoxLayout, QLabel, QPushButton,
                               QSlider, QSpinBox, QVBoxLayout, QWidget)

from .. import units
from .. import lacoustics
from . import theme
from .glensoundview import Meter, Panel, Scale, Strips, choice_box
from .settingsdialog import _heading
from .widgets import number_box

GAINS = ["%g dB" % (x / 2) for x in range(-120, 31)]  # -60 to +15 dB, 0.5 dB steps
STRIP = 96  # px


def polarity_button(tip="Polarity: inverted when lit"):
    """A polarity switch as a console has it: a button marked Ø, lit (accent) when the
    polarity is inverted."""
    c = theme.colors(theme.is_dark())
    button = QPushButton("Ø")
    button.setCheckable(True)
    button.setFixedSize(36, 24)
    button.setToolTip(tip)
    button.setStyleSheet("QPushButton { padding: 0px; font-weight: 600; } "
                         "QPushButton:checked { background: %s; border-color: %s; "
                         "color: #ffffff; }" % (c["accent"].name(), c["accent"].name()))
    return button


def gain_text(value):
    return "%g dB" % (round(float(value) * 2) / 2) if value is not None else ""


class LAcousticsPage(QWidget):
    """One amplifier: its meters, output strips and panel."""

    changed = Signal(str, str)
    selectedChanged = Signal(str)  # (a section view's signal: nothing is selected here)
    # Each output's rows under its gain: (label, row name, kind, top, suffix).
    ROWS = [("Mute", "Mute", "check", 0, ""), ("Polarity", "Invert", "polarity", 0, ""),
            ("Delay", "Delay", "number", 96000, " smp"), ("Volume", "Volume", "number", 750, "")]
    INFO = ("Preset", "Layout", "Clock", "Temperature", "Redundancy")  # (the Status panel)

    def __init__(self, reading, editable=True):
        super().__init__()
        self.reading = reading
        self.controls = {}  # {label: widget}
        self.faders = {}  # {label: QSlider}
        self.shown = {}  # {label: the value last read into its control}
        self.meters = {"inputs": [], "outputs": []}
        self.scales = {"inputs": None, "outputs": []}
        self.readouts = []  # (under each output meter: shown by a page that has values)
        self.marks = {}  # {output index: QLabel} (its state)
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 4, 0, 0)
        box.setSpacing(10)
        self._strips(box)
        self._panel(box)
        box.addStretch(1)
        self.refresh(reading)
        self.set_editable(editable)

    # --- building blocks ----------------------------------------------------------------

    def _check(self, label, text="", box=None):
        box = box if box is not None else QCheckBox(text)
        box.toggled.connect(lambda on, label=label: self.changed.emit(label, "On" if on
                                                                      else "Off"))
        self.controls[label] = box
        return box

    def _number(self, label, top, suffix):
        box = number_box(QSpinBox(), STRIP)
        box.setRange(0, top)
        box.setSuffix(suffix)
        box.setKeyboardTracking(False)
        box.valueChanged.connect(lambda v, label=label, suffix=suffix: self.changed.emit(
            label, "%d%s" % (v, suffix)))
        self.controls[label] = box
        return box

    def _gain(self, label):
        combo = choice_box(GAINS, "", STRIP)

        def chosen(_=None, combo=combo, label=label):
            text = combo.currentText().strip()
            if text in GAINS:
                self._show_gain(label, text)
                self.changed.emit(label, text)
        combo.activated.connect(chosen)
        combo.lineEdit().editingFinished.connect(chosen)
        self.controls[label] = combo
        fader = QSlider(Qt.Vertical)
        fader.setRange(0, len(GAINS) - 1)
        fader.setFixedHeight(Meter().height())
        fader.setToolTip(label)
        fader.valueChanged.connect(lambda v, combo=combo: combo.setEditText(GAINS[v]))
        fader.sliderReleased.connect(lambda label=label, fader=fader: self.changed.emit(
            label, GAINS[fader.value()]))
        self.faders[label] = fader
        return combo, fader

    def _may_show(self, label, now, value):
        """Whether a value read from the device may replace what its control shows: not while
        the user is typing a change there (focused, with a value not yet read back). A control
        that only keeps the focus (clicked, or a change already sent) still follows changes
        made elsewhere (ArmoníaPlus, LA Network Manager)."""
        widget = self.controls.get(label)
        if widget is None or now == value or now == self.shown.get(label):
            return True
        edit = widget.lineEdit() if hasattr(widget, "lineEdit") else None
        return not (widget.hasFocus() or (edit is not None and edit.hasFocus()))

    def _show_gain(self, label, text):
        combo, fader = self.controls.get(label), self.faders.get(label)
        text = "0 dB" if text == "-0 dB" else text
        if combo is not None and self._may_show(label, combo.currentText(), text):
            combo.blockSignals(True)
            combo.setEditText(text)
            combo.blockSignals(False)
            self.shown[label] = text
        if fader is not None and text in GAINS and not fader.isSliderDown():
            fader.blockSignals(True)
            fader.setValue(GAINS.index(text))
            fader.blockSignals(False)

    def _strips(self, box):
        r = self.reading
        inputs = len((r.get("meters") or {}).get("inputs") or [])
        outputs = r.get("outputs") or []
        frame = Strips()
        grid = QGridLayout(frame)
        grid.setContentsMargins(6, 6, 4, 6)  # (room for the first strip's rounded edge)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(4)
        col = 1
        if inputs:  # (one strip for the input meters, side by side)
            grid.addWidget(QLabel("<b>In</b>"), 0, col, Qt.AlignHCenter)
            grid.addWidget(self._in_header(), 1, col, Qt.AlignHCenter)
            row = QHBoxLayout()
            row.setSpacing(4)
            row.addStretch(1)
            self.scales["inputs"] = Scale()
            row.addWidget(self.scales["inputs"])  # (the dB scale in the strip, by its meters)
            row.addSpacing(2)
            for _ in range(inputs):
                meter = Meter()
                self.meters["inputs"].append(meter)
                row.addWidget(meter)
            row.addStretch(1)
            grid.addLayout(row, 2, col)
            col += 1
        # The rows' names: in the In strip, under its meters (else beside the scale).
        labels = col - 1 if inputs else 0
        for o in outputs:
            n = o["index"]
            grid.addWidget(QLabel("<b>Out %d</b>" % n), 0, col, Qt.AlignHCenter)
            mark = QLabel()
            mark.setAlignment(Qt.AlignCenter)
            mark.setFixedWidth(STRIP)
            self.marks[n] = mark
            grid.addWidget(mark, 1, col, Qt.AlignHCenter)
            meter = Meter()
            self.meters["outputs"].append(meter)
            combo, fader = self._gain("Output %d Gain" % n)
            pair = QHBoxLayout()
            pair.setSpacing(8)
            pair.addStretch(1)
            scale = Scale()
            self.scales["outputs"].append(scale)
            pair.addWidget(scale)  # (its own dB marks, beside its meter)
            pair.addWidget(meter)
            pair.addWidget(fader)
            pair.addStretch(1)
            grid.addLayout(pair, 2, col)
            readout = QLabel()
            readout.setObjectName("emptyDetail")
            readout.setAlignment(Qt.AlignCenter)
            readout.hide()
            self.readouts.append(readout)
            grid.addWidget(readout, 3, col, Qt.AlignHCenter)
            grid.addWidget(combo, 4, col, Qt.AlignHCenter)
            for r_, (label, _, kind, top, suffix) in enumerate(self.ROWS, 5):
                label = "Output %d %s" % (n, label)
                widget = self._check(label) if kind == "check" else \
                    self._check(label, box=polarity_button()) if kind == "polarity" else \
                    self._number(label, top, suffix)
                grid.addWidget(widget, r_, col, Qt.AlignHCenter)
            col += 1
        for r_, title in enumerate(["Gain"] + [row[1] for row in self.ROWS], 4):
            text = QLabel(title)
            text.setObjectName("emptyDetail")
            grid.addWidget(text, r_, labels, Qt.AlignRight | Qt.AlignVCenter)
        grid.setColumnStretch(col, 1)
        box.addWidget(frame)

    def _in_header(self):
        """Under "In": what the strip holds."""
        sub = QLabel("Inputs")
        sub.setObjectName("emptyDetail")
        return sub

    def _panel(self, box):
        row = QHBoxLayout()
        row.setContentsMargins(0, 6, 0, 0)
        row.setSpacing(12)
        group = Panel()
        lay = QVBoxLayout(group)
        lay.setContentsMargins(12, 8, 12, 12)
        lay.setSpacing(6)
        lay.addWidget(_heading("Amplifier"))
        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(6)
        grid.addWidget(QLabel("Standby"), 0, 0)
        grid.addWidget(self._check("Standby"), 0, 1, Qt.AlignLeft)
        identify = QPushButton("Identify")
        identify.setToolTip("Flash the amplifier's front panel")
        identify.clicked.connect(lambda: self.changed.emit("Identify", "On"))
        self.controls["Identify"] = identify
        grid.addWidget(identify, 1, 1, Qt.AlignLeft)
        lay.addLayout(grid)
        lay.addStretch(1)
        row.addWidget(group)
        info = Panel()
        lay = QVBoxLayout(info)
        lay.setContentsMargins(12, 8, 12, 12)
        lay.setSpacing(6)
        lay.addWidget(_heading("Status"))
        self.info = QGridLayout()
        self.info.setHorizontalSpacing(14)
        self.info.setVerticalSpacing(6)
        self.info_values = {}
        for n, name in enumerate(self.INFO):
            self.info.addWidget(QLabel(name), n, 0)
            value = QLabel()
            self.info_values[name] = value
            self.info.addWidget(value, n, 1)
        lay.addLayout(self.info)
        lay.addStretch(1)
        row.addWidget(info)
        row.addStretch(1)
        box.addLayout(row)

    # --- values -------------------------------------------------------------------------

    def refresh(self, reading):
        """A newer reading: meters, values and states, except a control being changed."""
        self.reading = reading
        meters = reading.get("meters") or {}
        for kind in ("inputs", "outputs"):
            for meter, level in zip(self.meters[kind], meters.get(kind) or []):
                meter.set_level(level)
        c = theme.colors(theme.is_dark())
        for o in reading.get("outputs") or []:
            n = o["index"]
            label = "Output %d " % n
            if o.get("gain") is not None:
                self._show_gain(label + "Gain", "%g dB" % (round(o["gain"] * 2) / 2))
            for key, field in (("Mute", "mute"), ("Polarity", "invert")):
                box = self.controls.get(label + key)
                if box is not None and o.get(field) is not None:
                    box.blockSignals(True)
                    box.setChecked(bool(o[field]))
                    box.blockSignals(False)
            for key, field in (("Delay", "delay"), ("Volume", "volume")):  # (where shown)
                box = self.controls.get(label + key)
                if box is not None and o.get(field) is not None and \
                        self._may_show(label + key, box.value(), int(o[field])):
                    box.blockSignals(True)
                    box.setValue(int(o[field]))
                    box.blockSignals(False)
                    self.shown[label + key] = int(o[field])
            words, key = [], None
            if o.get("errors"):
                words, key = [", ".join(o["errors"])], "error"
            elif o.get("state") not in (None, "ok"):
                words, key = [str(o["state"]).capitalize()], "error"
            if o.get("temperature_state") in ("high", "over"):
                words.append("Hot" if o["temperature_state"] == "high" else "Over temp")
                key = key or "warning"
            if o.get("clip"):
                words.append("Clip")
                key = "error"
            elif o.get("limit"):
                words.append("Limit")
                key = key or "warning"
            mark = self.marks.get(n)
            if mark is not None:  # (shortened to the strip; the whole text in its tooltip)
                text = " · ".join(words) or "OK"
                mark.setText(mark.fontMetrics().elidedText(text, Qt.ElideRight, STRIP - 4))
                mark.setToolTip(text if text != "OK" else "")
                mark.setStyleSheet("color: %s;" % c[key].name() if key else
                                   "color: %s;" % c["muted"].name())
        box = self.controls.get("Standby")
        if box is not None and reading.get("standby") is not None:
            box.blockSignals(True)
            box.setChecked(bool(reading["standby"]))
            box.blockSignals(False)
        for name, value in self.info_text(reading).items():
            if name in self.info_values:
                self.info_values[name].setText(value or "—")

    def info_text(self, reading):
        """The Status panel's values: {name: text}."""
        clock = reading.get("clock") or {}
        temp = reading.get("temperature")
        return dict((
                ("Preset", lacoustics.preset_text(reading)),
                ("Layout", reading.get("layout") or ""),
                ("Clock", " · ".join(x for x in (str(clock.get("type") or "").upper(),
                                                 str(clock.get("status") or "").capitalize())
                                     if x)),
                ("Temperature", "" if temp is None else units.temp(temp)),
                ("Redundancy", "" if reading.get("redundancy") is None else
                 "On" if reading["redundancy"] else "Off")))

    def show_value(self, label, text):
        """Show one value (as lacoustics.values gives it), sending nothing: put back after
        Undo Last Send or a change that was not sent."""
        widget = self.controls.get(label)
        if label.endswith(" Gain"):
            self._show_gain(label, text)
        elif isinstance(widget, (QCheckBox, QPushButton)) and widget.isCheckable():
            widget.blockSignals(True)
            widget.setChecked(str(text).lower() == "on")
            widget.blockSignals(False)
        elif isinstance(widget, QSpinBox):
            digits = "".join(ch for ch in str(text) if ch.isdigit())
            if digits:
                widget.blockSignals(True)
                widget.setValue(int(digits))
                widget.blockSignals(False)

    def set_editable(self, on, why="Tick Allow changes to change values"):
        for widget in list(self.controls.values()) + list(self.faders.values()):
            widget.setEnabled(on)
            if not on:
                widget.setToolTip(why)

    def sizeHint(self):
        return QSize(900, super().sizeHint().height())
