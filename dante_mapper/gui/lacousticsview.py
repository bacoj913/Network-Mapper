"""An L-Acoustics amplifier's Controls page in the Config tab, drawn like the Glensound page:
the input meters, then a strip per output (meter, gain fader, mute, polarity, delay, volume,
and its state: temperature, clip, limit, faults), then the amplifier's own panel (standby,
identify, preset, layout, clock).

Values come from a reading (lacoustics.amp_reading); each change is emitted as
changed(label, value): "Output 2 Gain" -> "-3 dB", "Output 2 Mute" -> "On", "Standby" ->
"On", "Identify" -> "On"."""

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import (QCheckBox, QFrame, QGridLayout, QHBoxLayout, QLabel,
                               QPushButton, QSlider, QSpinBox, QVBoxLayout,
                               QWidget)

from .. import units
from .. import lacoustics
from . import channelnames, console, theme
from .glensoundview import INSET, Meter, Panel, Scale, choice_box
from .settingsdialog import _heading
from .widgets import number_box

GAINS = ["%g dB" % (x / 2) for x in range(-120, 31)]  # -60 to +15 dB, 0.5 dB steps
STRIP = 96  # px
METER_H = 190  # px: the strips' meters and their scales


def _lit_sheet(color, text):
    """A strip key's style sheet: lit in `color` (with `text`) in Flat; in Console, Plasma
    and Classic the style's own lit key (raised orange, pressed in glowing, pressed in)."""
    sheet = "QPushButton { padding: 0px; font-weight: 600; } QPushButton:checked { %s }"
    if console.on():
        return sheet % console.channel_lit()
    return sheet % ("background: %s; border-color: %s; color: %s;" % (color, color, text))


def polarity_button(tip="Polarity: inverted when lit"):
    """A polarity switch as a console has it: a button marked Ø, lit (accent) when the
    polarity is inverted."""
    c = theme.colors(theme.is_dark())
    button = QPushButton("Ø")
    button.setCheckable(True)
    button.setFixedSize(36, 24)
    button.setToolTip(tip)
    button.setStyleSheet(_lit_sheet(c["accent"].name(), "#ffffff"))
    return button


ON_COLOR = "#f28c28"  # (a console's ON key: orange, apart from the status colors)


def on_button(tip="Output on when lit (off: muted)"):
    """A channel ON button as on a console (Yamaha's ON key): lit while the output is on,
    dark when it is muted."""
    button = QPushButton("ON")
    button.setCheckable(True)
    button.setFixedSize(44, 24)
    button.setToolTip(tip)
    button.setStyleSheet(_lit_sheet(ON_COLOR, "#1a1a1a"))
    return button


# The Amplifier panel's keys: less padding than the app's buttons (theme: 4px 14px).
COMPACT_KEY = "QPushButton { padding: 2px 8px; min-height: 16px; }"


class PowerButton(QPushButton):
    """The amplifier's power: checked in standby. Shows "On" (green) or "Standby" (amber);
    a click changes it."""

    def __init__(self):
        super().__init__("On")
        self.setCheckable(True)
        bold = QFont(self.font())
        bold.setWeight(QFont.DemiBold)
        self.setFixedSize(QFontMetrics(bold).horizontalAdvance("Standby") + 18, 22)
        self.toggled.connect(self._show)
        self._show(False)

    def _show(self, standby):
        c = theme.colors(theme.is_dark())
        color = c["warning" if standby else "ok"].name()
        self.setText("Standby" if standby else "On")
        self.setToolTip("In standby. Click to turn on" if standby else
                        "On. Click for standby")
        self.setStyleSheet("QPushButton { padding: 0px; font-weight: 600; background: %s; "
                           "border-color: %s; color: #1a1a1a; }" % (color, color))

    def setChecked(self, on):
        super().setChecked(on)
        self._show(on)  # (also with signals blocked)


def gain_text(value):
    return "%g dB" % (round(float(value) * 2) / 2) if value is not None else ""


class StripBoxes(QFrame):
    """The strips' grid (column 1 on), each strip on a rounded panel like a console strip."""

    def paintEvent(self, event):
        grid = self.layout()
        if grid is None:
            return
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            c = theme.colors(theme.is_dark())
            p.setBrush(c["alt"])
            p.setPen(QPen(c["border"], 1))
            last = grid.rowCount() - 1
            for col in range(1, grid.columnCount() - 1):  # (the last: the spare width)
                rect = grid.cellRect(0, col).united(grid.cellRect(last, col))
                if rect.isValid() and console.on():
                    console.module(p, QRectF(rect).adjusted(-3, -5, 3, 4), 6, c["alt"])
                elif rect.isValid():
                    p.drawRoundedRect(QRectF(rect).adjusted(-3, -5, 3, 5), 8, 8)


MARKS = (10, 0, -10, -20, -30, -40, -60)  # (dB: the gain marks of each fader)


def _mark_y(fader, db):
    """Where the fader's handle is centered at `db` (in the fader)."""
    from PySide6.QtWidgets import QStyle, QStyleOptionSlider
    opt = QStyleOptionSlider()
    fader.initStyleOption(opt)
    opt.sliderPosition = opt.sliderValue = GAINS.index("%g dB" % db)
    return fader.style().subControlRect(QStyle.CC_Slider, opt, QStyle.SC_SliderHandle,
                                        fader).center().y()


class Fader(QSlider):
    """A gain fader with short marks across its track (under the handle), as on a console."""

    def __init__(self):
        super().__init__(Qt.Vertical)
        from .glensoundview import style_fader
        style_fader(self)  # (in the meter style's era)

    def paintEvent(self, event):
        with QPainter(self) as p:
            c = theme.colors(theme.is_dark())
            mid = self.width() / 2.0
            for db in MARKS:
                p.setPen(QPen(c["text"] if db == 0 else c["muted"], 1))
                y = _mark_y(self, db) + 0.5
                p.drawLine(QPointF(mid - 5, y), QPointF(mid + 5, y))
            super().paintEvent(event)


class FaderScale(QWidget):
    """The gain marks' numbers beside a fader, each level with its mark."""

    def __init__(self, fader):
        super().__init__()
        self.fader = fader
        self.setFixedSize(20, fader.height())

    def paintEvent(self, _):
        with QPainter(self) as p:
            c = theme.colors(theme.is_dark())
            font = p.font()
            font.setPixelSize(9)
            p.setFont(font)
            top = self.fader.y() - self.y()
            for db in MARKS:
                y = top + _mark_y(self.fader, db)
                p.setPen(c["text"] if db == 0 else c["muted"])
                p.drawText(QRectF(0, y - 6, self.width(), 12), Qt.AlignLeft | Qt.AlignVCenter,
                           "%+d" % db if db else "0")


class InputNames(QWidget):
    """The input names, turned on their side, each under its meter (`meters`), as on a
    console's scribble strip; the whole names in the tooltip."""

    HEIGHT = 50  # (the priorities in use, then the names)
    edit = Signal(int)  # double-click: edit the name of input n (from 1)

    def __init__(self):
        super().__init__()
        self.names, self.meters = [], []
        self.sources = {}  # {input (from 1): unica.input_sources's entry}: P1, P2.. over a name
        self.setFixedHeight(self.HEIGHT)

    def _x(self, meter):
        return meter.mapTo(self.parentWidget(), meter.rect().center()).x() - self.x()

    def mouseDoubleClickEvent(self, event):
        if self.meters:
            x = event.position().x()
            n = min(range(len(self.meters)), key=lambda i: abs(self._x(self.meters[i]) - x))
            self.edit.emit(n + 1)

    def set_names(self, names):
        self.names = list(names)
        self._tip()
        self.update()

    def set_sources(self, sources):
        """The source each input is on (unica.input_sources): its priority over its name,
        amber when on a backup source."""
        sources = {s["index"]: s for s in sources or []}
        if sources != self.sources:
            self.sources = sources
            self._tip()
            self.update()

    def _tip(self):
        lines = []
        for i in range(1, max([len(self.names)] + list(self.sources)) + 1):
            name = self.names[i - 1] if i <= len(self.names) else ""
            src = self.sources.get(i) or {}
            words = [w for w in (name, src.get("source") and "on %s%s" % (
                src["source"], " (priority %d)" % src["rank"] if src.get("rank") else ""),
                "backup source" if src.get("backup") else None) if w]
            if words:
                lines.append("%d: %s" % (i, " · ".join(words)))
        self.setToolTip("\n".join(lines + ["Double-click a name to change it"]))

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.TextAntialiasing)
            font = self.font()
            font.setPixelSize(10)
            p.setFont(font)
            c = theme.colors(theme.is_dark())
            metrics = p.fontMetrics()
            top = 0
            if self.sources:  # (each input's priority in use, over its name)
                top = 14
                small = QFont(font)
                small.setPixelSize(9)
                p.setFont(small)
                for n, meter in enumerate(self.meters, 1):
                    src = self.sources.get(n)
                    if not src or not src.get("rank"):
                        continue
                    p.setPen(c["warning" if src.get("backup") else "muted"])
                    x = self._x(meter)
                    p.drawText(QRectF(x - 10, 0, 20, 12), Qt.AlignCenter, "P%d" % src["rank"])
                p.setFont(font)
                p.setPen(c["muted"])
            for name, meter in zip(self.names, self.meters):
                p.setPen(c["error" if meter.clipping else "muted"])  # (red while it clips)
                x = self._x(meter)
                room = self.HEIGHT - 4 - top
                text = channelnames.short_name(name)  # (the whole name in the tooltip)
                if metrics.horizontalAdvance(text) > room:
                    text = channelnames.initials(text)
                text = metrics.elidedText(text, Qt.ElideMiddle, room)
                p.save()
                # (turned as the Flows page's names: read upwards, its end against the meter)
                p.translate(x, self.HEIGHT - 2)
                p.rotate(-90)
                p.drawText(QRectF(0, -metrics.height() / 2.0, room, metrics.height()),
                           Qt.AlignRight | Qt.AlignVCenter, text)
                p.restore()


class NameLabel(QLabel):
    """An output's name; double-click to change it. Red while its channel clips."""

    edit = Signal()

    def set_clip(self, clip):
        self.setStyleSheet("color: %s;" % theme.colors(theme.is_dark())["error"].name()
                           if clip else "")

    def mouseDoubleClickEvent(self, event):
        self.edit.emit()


# The panels under the strips (Amplifier, Status; Powersoft: Sources, Matrix): tight, so the
# page fits a laptop screen without scrolling.
PANEL_MARGINS = (12, 6, 12, 8)
PANEL_ROW_GAP = 4


class LAcousticsPage(QWidget):
    """One amplifier: its meters, output strips and panel."""

    changed = Signal(str, str)
    nameChanged = Signal(str, int, str)  # ("in" / "out", number, name): kept in the app
    selectedChanged = Signal(str)  # (a section view's signal: nothing is selected here)
    # Each output's rows under its gain: (label, row name, kind, top, suffix).
    ROWS = [("Mute", "Mute", "check", 0, ""), ("Polarity", "Invert", "polarity", 0, ""),
            ("Delay", "Delay", "number", 96000, " smp"), ("Volume", "Volume", "number", 750, "")]
    INFO = ("Preset", "Layout", "Clock", "Temperature", "Redundancy")  # (the Status panel)

    def __init__(self, reading, editable=True, device_id=None):
        super().__init__()
        self.reading = reading
        self.device_id = device_id  # (its map id: Temperature opens its history)
        self.controls = {}  # {label: widget}
        self.faders = {}  # {label: QSlider}
        self.shown = {}  # {label: the value last read into its control}
        self.meters = {"inputs": [], "outputs": []}
        self.scales = {"inputs": None, "outputs": []}
        self.readouts = []  # (under each output meter: shown by a page that has values)
        self.marks = {}  # {output index: QLabel} (its state)
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(4)
        self._strips(box)
        self._panel(box)
        box.addStretch(1)
        self.refresh(reading)
        self.set_editable(editable)

    # --- building blocks ----------------------------------------------------------------

    def _check(self, label, text="", box=None, inverted=False):
        """A switch for `label` ("On" / "Off"); `inverted`: lit for "Off" (an ON button for
        Mute)."""
        box = box if box is not None else QCheckBox(text)
        box.toggled.connect(lambda on, label=label: self.changed.emit(
            label, "On" if on != inverted else "Off"))
        box.setProperty("inverted", inverted)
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

    def _gain_box(self, label, caption):
        """A second gain on a strip (Powersoft: the speaker gain): its caption over its dB box,
        no fader."""
        holder = QWidget()
        lay = QVBoxLayout(holder)
        lay.setContentsMargins(0, 2, 0, 0)
        lay.setSpacing(1)
        title = QLabel(caption)
        title.setObjectName("emptyDetail")
        title.setAlignment(Qt.AlignCenter)
        lay.addWidget(title)
        combo, _ = self._gain(label, fader=False)
        combo.setToolTip(caption + " gain")
        lay.addWidget(combo)
        return holder

    def _gain(self, label, fader=True):
        combo = choice_box(GAINS, "", STRIP)

        def chosen(_=None, combo=combo, label=label):
            text = combo.currentText().strip()
            if text in GAINS:
                self._show_gain(label, text)
                self.changed.emit(label, text)
        combo.activated.connect(chosen)
        combo.lineEdit().editingFinished.connect(chosen)
        self.controls[label] = combo
        if not fader:
            return combo, None
        fader = Fader()
        fader.setRange(0, len(GAINS) - 1)
        fader.setFixedHeight(METER_H - 2 * INSET + 2)  # (as tall as the meter's well)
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
        """The In strip and a strip per output, side by side (no row names: each control's
        tooltip names it). Rows: 0 the title, 1 the name, 2 the state, 3 the meters, 4 the
        readout, 5 the gain, then ROWS; the input names under the In strip's meters."""
        r = self.reading
        inputs = len((r.get("meters") or {}).get("inputs") or [])
        outputs = r.get("outputs") or []
        frame = StripBoxes()
        grid = QGridLayout(frame)
        grid.setContentsMargins(6, 6, 4, 6)  # (room for the first strip's rounded edge)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(4)
        col = 1
        self.input_names = None
        self.names = {}  # {output index: QLabel} (its name)
        if inputs:  # (one strip for the input meters, side by side)
            grid.addWidget(QLabel("<b>In</b>"), 0, col, Qt.AlignHCenter)
            grid.addWidget(self._in_header(), 2, col, Qt.AlignHCenter)
            row = QHBoxLayout()
            row.setSpacing(2)
            row.addStretch(1)
            self.scales["inputs"] = Scale(METER_H)
            row.addWidget(self.scales["inputs"])  # (the dB scale in the strip, by its meters)
            row.addSpacing(2)
            block = QHBoxLayout()  # (the meters as one block: no gap, a line between them)
            block.setSpacing(0)
            for i in range(inputs):
                meter = Meter(METER_H)
                meter.joined = (i > 0, i < inputs - 1)
                meter.input = True  # (RMS with Settings → Input Meters)
                meter.setFixedWidth(14)  # (each channel as far apart as its name needs)
                self.meters["inputs"].append(meter)
                block.addWidget(meter)
            row.addLayout(block)
            row.addSpacing(8)  # (as much room after the meters as before the dB marks)
            row.addStretch(1)
            grid.addLayout(row, 3, col)
            self.input_names = InputNames()
            for meter in self.meters["inputs"]:
                meter.clipped.connect(self.input_names.update)  # (a name red while it clips)
            self.input_names.edit.connect(lambda n: self._edit_name("in", n))
            grid.addWidget(self.input_names, 4, col, 2 + len(self.ROWS), 1, Qt.AlignTop)
            col += 1
        for o in outputs:
            n = o["index"]
            grid.addWidget(QLabel("<b>Out %d</b>" % n), 0, col, Qt.AlignHCenter)
            name = NameLabel()
            name.edit.connect(lambda n=n: self._edit_name("out", n))
            name.setAlignment(Qt.AlignCenter)
            name.setFixedWidth(STRIP)
            self.names[n] = name
            grid.addWidget(name, 1, col, Qt.AlignHCenter)
            mark = QLabel()
            mark.setAlignment(Qt.AlignCenter)
            mark.setFixedWidth(STRIP)
            self.marks[n] = mark
            grid.addWidget(mark, 2, col, Qt.AlignHCenter)
            meter = Meter(METER_H)
            meter.clipped.connect(name.set_clip)  # (its name red while it clips)
            self.meters["outputs"].append(meter)
            self._output_meter(meter)
            combo, fader = self._gain("Output %d Gain" % n)
            pair = QHBoxLayout()
            pair.setSpacing(2)
            pair.addStretch(1)
            scale = Scale(METER_H)
            self.scales["outputs"].append(scale)
            pair.addWidget(scale)  # (its own dB marks, beside its meter)
            pair.addWidget(meter)
            pair.addSpacing(6)
            pair.addWidget(fader)
            pair.addWidget(FaderScale(fader))
            pair.addStretch(1)
            grid.addLayout(pair, 3, col)
            readout = QLabel()
            readout.setObjectName("emptyDetail")
            readout.setAlignment(Qt.AlignCenter)
            readout.hide()
            self.readouts.append(readout)
            grid.addWidget(readout, 4, col, Qt.AlignHCenter | Qt.AlignTop)
            grid.addWidget(combo, 5, col, Qt.AlignHCenter)
            combo.setToolTip("Gain")
            for r_, (label, title, kind, top, suffix) in enumerate(self.ROWS, 6):
                label = "Output %d %s" % (n, label)
                if kind == "gain":
                    grid.addWidget(self._gain_box(label, title), r_, col, Qt.AlignHCenter)
                    continue
                widget = self._check(label, box=on_button(), inverted=True) \
                    if kind == "check" and title == "Mute" else \
                    self._check(label) if kind == "check" else \
                    self._check(label, box=polarity_button()) if kind == "polarity" else \
                    self._number(label, top, suffix)
                if kind not in ("polarity", "check"):  # (theirs say what they are)
                    widget.setToolTip(title)
                grid.addWidget(widget, r_, col, Qt.AlignHCenter)
            col += 1
        grid.setColumnStretch(col, 1)
        box.addWidget(frame)

    def _edit_name(self, kind, number):
        """Change an input's or output's name (kept on this computer: nameChanged); an empty
        name goes back to the amplifier's own."""
        from PySide6.QtWidgets import QInputDialog
        if kind == "out":
            now = next((o.get("name") or "" for o in self.reading.get("outputs") or []
                        if o.get("index") == number), "")
        else:
            names = self.reading.get("input_names") or []
            now = names[number - 1] if number - 1 < len(names) else ""
        title = "%s %d Name" % ("Input" if kind == "in" else "Output", number)
        name, ok = QInputDialog.getText(self, title, "Name (empty: the amplifier's own):",
                                        text=now)
        if ok:
            self.nameChanged.emit(kind, number, name)

    def _show_names(self, reading):
        """Each output's name under its title, and the input names under their meters
        (reading "input_names"), as the amplifier (or Dante) has them."""
        for o in reading.get("outputs") or []:
            label = self.names.get(o["index"])
            if label is not None:
                name = o.get("name") or ""
                label.setText(label.fontMetrics().elidedText(name, Qt.ElideRight, STRIP - 4))
                label.setToolTip((name + "\n" if label.text() != name else "") +
                                 "Double-click to change the name")
        if self.input_names is not None:
            self.input_names.meters = self.meters["inputs"]
            self.input_names.set_names(reading.get("input_names") or [])

    def _output_meter(self, meter):
        """An output meter as made (PowersoftPage: wider, with gain reduction bars)."""

    def _in_header(self):
        """Under "In": what the strip holds."""
        sub = QLabel("Inputs")
        sub.setObjectName("emptyDetail")
        return sub

    def _panel(self, box):
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(12)
        group = Panel()
        lay = QVBoxLayout(group)
        lay.setContentsMargins(*PANEL_MARGINS)
        lay.setSpacing(4)
        head = QHBoxLayout()  # (Identify on the heading's row: no column for it)
        title = _heading("Amplifier")  # (its space above on the row: Identify centered on it)
        title.setStyleSheet(title.styleSheet().replace("margin-top: 10px", "margin-top: 0px"))
        head.setContentsMargins(0, 10, 0, 0)
        head.addWidget(title, 0, Qt.AlignVCenter)
        head.addStretch(1)
        lay.addLayout(head)
        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(PANEL_ROW_GAP)
        grid.addWidget(QLabel("Power"), 0, 0)
        grid.addWidget(self._check("Standby", box=PowerButton()), 0, 1, Qt.AlignLeft)
        identify = QPushButton("Identify")
        identify.setStyleSheet(COMPACT_KEY)
        identify.setToolTip("Flash the amplifier's front panel")
        identify.clicked.connect(lambda: self.changed.emit("Identify", "On"))
        self.controls["Identify"] = identify
        head.addWidget(identify, 0, Qt.AlignVCenter)
        self.amp_grid = grid  # (PowersoftPage: Record Meters under it)
        lay.addLayout(grid)
        lay.addStretch(1)
        row.addWidget(group)
        info = Panel()
        lay = QVBoxLayout(info)
        lay.setContentsMargins(*PANEL_MARGINS)
        lay.setSpacing(4)
        lay.addWidget(_heading("Status"))
        self.info = QGridLayout()
        self.info.setHorizontalSpacing(14)
        self.info.setVerticalSpacing(PANEL_ROW_GAP)
        self.info_values = {}
        for n, name in enumerate(self.INFO):
            self.info.addWidget(QLabel(name), n, 0)
            value = QLabel()
            if name == "Temperature" and self.device_id is not None:
                from .tempview import opener
                opener(value, self.device_id, self.reading.get("name") or "")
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
        self._show_names(reading)
        meters = reading.get("meters") or {}
        clips = {"inputs": meters.get("input_clip") or [],  # (the amplifier's own flags)
                 "outputs": [s.get("clip") for s in meters.get("output") or []]}
        measured = meters.get("input_rms") or []  # (a Powersoft amplifier's own RMS)
        for kind in ("inputs", "outputs"):
            for n, (meter, level) in enumerate(zip(self.meters[kind], meters.get(kind) or [])):
                meter.set_level(level, clip=clips[kind][n] if n < len(clips[kind]) else None,
                                rms=measured[n] if kind == "inputs" and n < len(measured)
                                else None)
        c = theme.colors(theme.is_dark())
        for o in reading.get("outputs") or []:
            n = o["index"]
            label = "Output %d " % n
            if o.get("gain") is not None:
                self._show_gain(label + "Gain", "%g dB" % (round(o["gain"] * 2) / 2))
            if o.get("speaker_gain") is not None:
                self._show_gain(label + "Speaker Gain",
                                "%g dB" % (round(o["speaker_gain"] * 2) / 2))
            for key, field in (("Mute", "mute"), ("Polarity", "invert")):
                box = self.controls.get(label + key)
                if box is not None and o.get(field) is not None:
                    box.blockSignals(True)
                    box.setChecked(bool(o[field]) != bool(box.property("inverted")))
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
                words.append("%s Limit" % o["limit_name"] if o.get("limit_name") else "Limit")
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
            widget.setChecked((str(text).lower() == "on") != bool(widget.property("inverted")))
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
