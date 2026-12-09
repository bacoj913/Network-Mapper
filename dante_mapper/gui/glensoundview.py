"""Glensound device pages in the Config tab, laid out like Glensound Controller and drawn in this
app's style: a strip per channel or mix (meter, then its settings in rows that line up across
the strips), the output strip, then the device's other settings as a form.

Values come from a reading (glensound.py: reading["settings"], reading["meters"] in dBFS) and
are refreshed while the page is open (glensound.Live); each change is emitted as
changed(label, value), the label as in glensound.settings_for."""

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QCheckBox, QComboBox, QCompleter, QFrame, QGridLayout,
                               QHBoxLayout, QLabel, QSlider, QVBoxLayout, QWidget)

from .. import glensound
from . import theme
from .settingsdialog import _heading, _note

FLOOR = -60.0  # dBFS at the bottom of a meter
SCALE = (0, -6, -12, -18, -24, -36, -48)
HOT, LINEUP = -3.0, -18.0  # red from -3 dBFS, amber from the lineup level


INSET = 7  # px above and below a meter's travel (room for the scale's end marks)
RADIUS = 1.5  # px: a meter's corners (nearly square, as a console's meters)


def _y(db, height, inset=INSET):
    """Where a level is on a meter of this height: the top 24 dB get most of the travel."""
    frac = max(0.0, min(1.0, (db - FLOOR) / -FLOOR))
    return inset + (height - 2 * inset) * (1 - frac ** 1.6)


class Meter(QWidget):
    """A vertical peak meter in dBFS (None: no signal read)."""

    def __init__(self, height=150):
        super().__init__()
        self.level = None
        self.heat = None  # (dB under clip that sets the color, when the height is another unit)
        self.marks = SCALE  # (the dB levels marked on it)
        self.inset = INSET  # (px above and below its travel: 1 where no scale is beside it)
        self.setFixedSize(12, height)

    def set_level(self, db, heat=None):
        """The level shown; `heat`: dB under clip that sets its color instead (a meter in
        volts: its height is the voltage, its color how close the output is to clip)."""
        if (db, heat) != (self.level, self.heat):
            self.level, self.heat = db, heat
            self.update()

    def set_marks(self, marks):
        """The dB levels marked on the meter (None: the dB scale's)."""
        self.marks = marks or SCALE
        self.update()

    def paintEvent(self, _):
        # As a progress bar is drawn (the design language): its well in base with a 1 px
        # border, nearly square corners, the level inside it; a mark at each level of the scale.
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        c = theme.colors(theme.is_dark())
        h = self.height()
        well = QRectF(self.rect()).adjusted(0.5, self.inset - 0.5, -0.5, -self.inset + 0.5)
        path = QPainterPath()
        path.addRoundedRect(well, RADIUS, RADIUS)
        p.fillPath(path, c["base"])
        p.save()
        p.setClipPath(path)
        if self.level is not None and self.heat is not None:  # (one color, from the heat)
            key = "error" if self.heat > HOT else "warning" if self.heat > LINEUP else "ok"
            top = _y(self.level, h, self.inset)
            p.fillRect(QRectF(2, top, self.width() - 4, _y(FLOOR, h, self.inset) - top), c[key])
        elif self.level is not None:
            top = _y(self.level, h, self.inset)
            for low, high, key in ((FLOOR, LINEUP, "ok"), (LINEUP, HOT, "warning"),
                                   (HOT, 0.0, "error")):
                if self.level <= low:
                    continue
                y1, y2 = _y(min(self.level, high), h, self.inset), _y(low, h, self.inset)
                p.fillRect(QRectF(2, max(top, y1), self.width() - 4, y2 - max(top, y1)),
                           c[key])
        p.setPen(QPen(c["border"], 1))
        for db in self.marks:  # (over the level, so that they show with signal too)
            y = round(_y(db, h, self.inset)) + 0.5
            if self.inset < y < h - self.inset:
                p.drawLine(QPointF(1, y), QPointF(self.width() - 1, y))
        p.restore()
        p.setPen(QPen(c["border"], 1))
        p.setBrush(Qt.NoBrush)
        p.drawPath(path)


class Scale(QWidget):
    """The dB marks beside the meters."""

    def __init__(self, height=150):
        super().__init__()
        self.setFixedHeight(height)
        self.setMinimumWidth(26)
        self.text = str  # (each mark's text from its dB: set_text for another unit)
        self.marks = None  # [(dB, text)] in place of the dB scale's marks (set_marks)

    def set_text(self, text):
        """Each mark's text from its dB level (volts, for one)."""
        self.text = text
        self.update()

    def set_marks(self, marks):
        """Marks of another unit at their own levels, [(dB, text)] (None: the dB scale)."""
        self.marks = marks
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        c = theme.colors(theme.is_dark())
        p.setPen(c["muted"])
        font = p.font()  # (the app's font, a size smaller: the text size setting scales it)
        font.setPointSizeF(max(7.0, font.pointSizeF() * 0.8))
        p.setFont(font)
        for db, text in self.marks or [(db, self.text(db)) for db in SCALE]:
            y = _y(db, self.height())
            p.drawText(QRectF(0, y - 6, self.width() - 4, 12), Qt.AlignRight | Qt.AlignVCenter,
                       text)


def choice_box(options, value, width=None):
    """A typeable list of a setting's values (only those can be entered)."""
    combo = QComboBox()
    combo.setEditable(True)
    combo.setInsertPolicy(QComboBox.NoInsert)
    combo.addItems(options)
    completer = QCompleter(options, combo)
    completer.setFilterMode(Qt.MatchContains)
    completer.setCaseSensitivity(Qt.CaseInsensitive)
    combo.setCompleter(completer)
    combo.setEditText(value or "")
    combo.lineEdit().setCursorPosition(0)  # (its start shown, not its end)
    combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
    combo.setMinimumContentsLength(4)
    if width:
        combo.setFixedWidth(width)
    return combo


class Strips(QFrame):
    """The strips' grid, each strip (column 1 on) on a rounded panel like a console strip."""

    def paintEvent(self, event):
        grid = self.layout()
        if grid is None:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        c = theme.colors(theme.is_dark())
        p.setBrush(c["alt"])
        last = grid.rowCount() - 1
        marks = getattr(self, "marks", {})  # (column -> "error" / "warning": its edge's color)
        for col in range(1, grid.columnCount() - 1):
            rect = grid.cellRect(0, col).united(grid.cellRect(last, col))
            if rect.isValid():
                p.setPen(QPen(c[marks[col]], 2) if col in marks else QPen(c["border"], 1))
                p.drawRoundedRect(QRectF(rect).adjusted(-3, -5, 3, 5), 8, 8)


class Panel(QFrame):
    """A group of settings on a rounded panel, as the strips are drawn."""

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        c = theme.colors(theme.is_dark())
        p.setPen(c["border"])
        p.setBrush(c["alt"])
        p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 8, 8)


class GlensoundPage(QWidget):
    """One Glensound device: its strips and settings."""

    changed = Signal(str, str)
    selectedChanged = Signal(str)  # (a section view's signal: nothing is selected here)

    def __init__(self, reading, channel_names=None, editable=True):
        """`channel_names`: {channel number: Dante channel name} for the strips."""
        super().__init__()
        self.reading = reading
        self.values = {row[1]: row[2] for row in reading.get("settings") or []}
        self.names = channel_names or {}
        self.meters = []  # [(meter index, Meter)]
        self.controls = {}  # {label: QCheckBox or QComboBox}
        self.faders = {}  # {label: (fader, its values)}
        self.heads = {}  # {mix: its strip heading} (the Divine's selected mix)
        self.strip = 104  # px: a strip's width
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 4, 0, 0)
        box.setSpacing(10)
        build = {glensound.DIVINE: self._divine, glensound.SPARK: self._spark,
                 glensound.DARK8MAI: self._dark8mai,
                 glensound.DARK1616M: self._dark1616m}.get(reading.get("product_id"))
        if build:
            build(box)
        else:
            box.addWidget(_note("Glensound's protocol has no settings for this model: its "
                                "status is under Status."))
        box.addStretch(1)
        self.set_meters(reading.get("meters") or [])
        self.set_editable(editable)

    @staticmethod
    def has_page(reading):
        """Whether a reading's model has strips (else only its Status is shown)."""
        return reading.get("product_id") in (glensound.DIVINE, glensound.SPARK,
                                             glensound.DARK8MAI, glensound.DARK1616M)

    # --- building blocks ----------------------------------------------------------------

    def _control(self, label, width=None):
        """The control for a setting: a checkbox for On / Off, else a typeable list."""
        if label not in self.values:
            return None
        options = glensound.choices(self.reading, label)
        if options == glensound.ON_OFF:
            box = QCheckBox()
            box.setChecked(self.values[label] == "On")
            box.toggled.connect(lambda on, label=label: self._emit(label, "On" if on else "Off"))
        else:
            box = choice_box(options, self.values[label], width)

            def chosen(_=None, box=box, label=label):
                options = [box.itemText(i) for i in range(box.count())]
                text = box.currentText().strip()
                match = next((o for o in options if o.lower() == text.lower()), None)
                if match is None:
                    self._show(label, self.values[label])
                else:
                    self._emit(label, match)
            box.activated.connect(chosen)
            box.lineEdit().editingFinished.connect(chosen)
        self.controls[label] = box
        return box

    def _emit(self, label, value):
        if value != self.values.get(label):
            self.values[label] = value
            self._show(label, value)
            self.changed.emit(label, value)

    def _show(self, label, value):
        """Put a value in a setting's control and fader without sending it."""
        box = self.controls.get(label)
        if isinstance(box, QCheckBox):
            box.blockSignals(True)
            box.setChecked(value == "On")
            box.blockSignals(False)
        elif box is not None and not box.lineEdit().hasFocus():
            box.blockSignals(True)
            box.setEditText(value)
            box.lineEdit().setCursorPosition(0)
            box.blockSignals(False)
        if label in self.faders:
            fader, options = self.faders[label]
            if value in options and not fader.isSliderDown():
                fader.blockSignals(True)
                fader.setValue(options.index(value))
                fader.blockSignals(False)
        if label == "Mix":
            self._mark_mix(value)

    def _fader(self, label):
        """A vertical fader through a setting's values (a trim, a gain, a volume), beside its
        meter; its value box is the setting's control under the strip. Sent on release."""
        if label not in self.values:
            return None
        options = glensound.choices(self.reading, label)
        fader = QSlider(Qt.Vertical)
        fader.setRange(0, len(options) - 1)
        fader.setFixedHeight(Meter().height())
        fader.setValue(options.index(self.values[label]) if self.values[label] in options
                       else 0)
        fader.setToolTip(label)

        def moved(v, label=label):
            box = self.controls.get(label)
            values = self.faders[label][1]
            if box is not None and v < len(values):
                box.setEditText(values[v])
                box.lineEdit().setCursorPosition(0)

        def released(fader=fader, label=label):
            values = self.faders[label][1]
            self._emit(label, values[fader.value()])
        fader.valueChanged.connect(moved)
        fader.sliderReleased.connect(released)
        self.faders[label] = (fader, options)
        return fader

    def _strips(self, box, columns, rows, faders=None):
        """A grid of strips: `columns` [(number, name, [meter indexes])], `rows` [(row label,
        [setting label or None per column])], `faders` {column: the setting a fader beside
        its meters changes}."""
        faders = {col: self._fader(label) for col, label in (faders or {}).items()}
        frame = Strips()
        grid = QGridLayout(frame)
        grid.setContentsMargins(0, 6, 4, 6)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(4)
        for col, (number, name, meters) in enumerate(columns, 1):
            head = QLabel("<b>%s</b>" % number)
            head.setAlignment(Qt.AlignCenter)
            self.heads[number] = head
            grid.addWidget(head, 0, col, Qt.AlignHCenter)
            sub = QLabel(name)
            sub.setObjectName("emptyDetail")
            sub.setAlignment(Qt.AlignCenter)
            sub.setFixedWidth(self.strip)
            sub.setToolTip(name)
            grid.addWidget(sub, 1, col, Qt.AlignHCenter)
            pair = QHBoxLayout()
            pair.setSpacing(6)
            pair.addStretch(1)
            for index in meters:
                meter = Meter()
                self.meters.append((index, meter))
                pair.addWidget(meter)
            if faders.get(col - 1):
                pair.addSpacing(2)
                pair.addWidget(faders[col - 1])
            if not meters and not faders.get(col - 1):
                pair.addSpacing(Meter().height())  # (keeps the rows below in line)
            pair.addStretch(1)
            grid.addLayout(pair, 2, col)
        if any(m for _, _, m in columns):
            grid.addWidget(Scale(), 2, 0)
        for r, (title, labels) in enumerate(rows, 3):
            if not any(label in self.values for label in labels if label):
                continue
            text = QLabel(title)
            text.setObjectName("emptyDetail")
            grid.addWidget(text, r, 0, Qt.AlignRight | Qt.AlignVCenter)
            for col, label in enumerate(labels, 1):
                control = self._control(label, self.strip) if label else None
                if control is not None:
                    grid.addWidget(control, r, col, Qt.AlignHCenter)
        grid.setColumnStretch(len(columns) + 1, 1)
        box.addWidget(frame)
        return grid

    def _form(self, title, items):
        """A settings group on a rounded panel like the strips: a heading, then label /
        control rows. `items`: setting labels, or (text, label) to show other text."""
        group = Panel()
        lay = QVBoxLayout(group)
        lay.setContentsMargins(12, 8, 12, 12)
        lay.setSpacing(6)
        lay.addWidget(_heading(title))
        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(6)
        r = 0
        for item in items:
            text, label = item if isinstance(item, tuple) else (item, item)
            if label not in self.values:
                continue
            grid.addWidget(QLabel(text), r, 0)
            grid.addWidget(self._control(label, 120), r, 1, Qt.AlignLeft)
            r += 1
        lay.addLayout(grid)
        lay.addStretch(1)
        return group

    def _forms(self, box, groups):
        row = QHBoxLayout()
        row.setContentsMargins(0, 6, 0, 0)
        row.setSpacing(12)
        for title, items in groups:
            labels = [i[1] if isinstance(i, tuple) else i for i in items]
            if any(label in self.values for label in labels):
                row.addWidget(self._form(title, items))
        row.addStretch(1)
        box.addLayout(row)

    def _mark_mix(self, mix):
        """The Divine's selected mix: its strip heading in the accent color."""
        c = theme.colors(theme.is_dark())
        for name, head in self.heads.items():
            selected = mix is not None and name == _mix_heading(mix)
            head.setStyleSheet("background: %s; color: %s; border-radius: 5px; "
                               "padding: 1px 6px;" % (c["accent"].name(),
                                                      c["accent_text"].name())
                               if selected else "")
            head.setToolTip("The mix the speaker plays" if selected else "")

    # --- live values --------------------------------------------------------------------

    def set_meters(self, levels):
        """Levels in dBFS (None: no signal), by the device's meter index."""
        for index, meter in self.meters:
            meter.set_level(levels[index] if index is not None and index < len(levels)
                            else None)

    def refresh(self, reading):
        """A newer reading (the device's own changes, the front panel, another controller):
        meters and values updated, except a control being changed here."""
        self.reading = reading
        self.set_meters(reading.get("meters") or [])
        for label, (_, value) in glensound.values(reading).items():
            if label in self.controls and value != self.values.get(label):
                self.values[label] = value
                self._choices_changed(label)
                self._show(label, value)

    def _choices_changed(self, label):
        """A DARK input's gains follow its mode: the gain's list and fader are updated."""
        if not label.endswith(" Mode"):
            return
        gain = label[:-len(" Mode")] + " Gain"
        options = glensound.choices(self.reading, gain)
        box = self.controls.get(gain)
        if isinstance(box, QComboBox):
            box.blockSignals(True)
            box.clear()
            box.addItems(options)
            box.completer().model().setStringList(options)
            box.setEditText(self.values.get(gain, ""))
            box.blockSignals(False)
        if gain in self.faders:
            fader = self.faders[gain][0]
            fader.blockSignals(True)
            fader.setRange(0, len(options) - 1)
            self.faders[gain] = (fader, options)
            fader.blockSignals(False)

    def set_editable(self, on, why="Tick Allow changes to change values"):
        """Controls usable only with Allow changes (the meters keep moving)."""
        for widget in list(self.controls.values()) + [f for f, _ in self.faders.values()]:
            widget.setEnabled(on)
            if not on:
                widget.setToolTip(why)

    # --- models -------------------------------------------------------------------------

    def _divine(self, box):
        mixes = glensound.MIXES[1:]
        columns = [(_mix_heading(mix), self.names.get(i + 1, "") if i < 4 else "Mix", [i])
                   for i, mix in enumerate(mixes)] + [("Out", "Speaker", [7])]

        def per_input(what):
            return ["Channel %d %s" % (n, what) for n in range(1, 5)] + [None] * 4

        self._strips(box, columns, [
            ("Mix On", ["Mix %s" % m for m in mixes] + [None]),
            ("EQ", ["Mix %s EQ" % m for m in mixes] + [None]),
            ("Level", per_input("Trim")[:7] + ["Volume"]),
            ("Delay", per_input("Delay")),
            ("Speech", per_input("Speech Filter")),
        ], {0: "Channel 1 Trim", 1: "Channel 2 Trim", 2: "Channel 3 Trim",
            3: "Channel 4 Trim", 7: "Volume"})
        self._mark_mix(self.values.get("Mix"))
        self._forms(box, [
            ("Output", ["Mix", "LF Cut", "Phase Invert", "DAC Filter", "Speaker Group"]),
            ("Levels", ["Lineup", "Volume Boost", "Volume Limit", "Min Volume"]),
            ("Priority", ["Priority 1", "Priority 2", "Priority 3", "Solo Dim", "Min Solo"]),
            ("Panel", ["Front Pot", "Mix Buttons", "Rear Buttons", "Dark Mode", "Meter Mode",
                       "Brightness", "Power Save"])])

    def _spark(self, box):
        # Meters: 0-7 the Dante outputs (the microphone on output 1), 8-15 the Dante inputs
        # (cues 1-4 on inputs 1-4). The other channels have no meter of their own.
        channels = glensound.SPARK_CHANNELS
        columns = [("Mic", "Microphone", [0])] + [
            (ch, self.names.get(i + 1, "") if i < 4 else "", [8 + i] if i < 4 else [])
            for i, ch in enumerate(channels)]
        self._strips(box, columns, [
            ("Level", ["Mic Gain"] + ["%s Level" % ch for ch in channels]),
            ("Pan", [None] + ["%s Pan" % ch for ch in channels]),
            ("Pot Mode", [None] + ["%s Pot Mode" % ch for ch in channels]),
            ("Phantom", ["Phantom Power"] + [None] * 8),
            ("Compressor", ["Compressor"] + [None] * 8),
        ], {0: "Mic Gain", **{i + 1: "%s Level" % ch for i, ch in enumerate(channels)}})
        self._forms(box, [
            ("Buttons", ["PGM Mode", "TB1 Mode", "TB2 Mode", "TB3 Mode", "TB1 Mutes PGM",
                         "TB2 Mutes PGM", "TB3 Mutes PGM"]),
            ("Locks", ["Mic Gain Lock", "Phantom Power Lock"]),
            ("Audio", ["ADC Filter", "DAC Filter"])])

    def _dark(self, box, inputs, meters):
        columns = [("In %d" % (i + 1), self.names.get(i + 1, ""), meters(i))
                   for i in range(inputs)]
        self._strips(box, columns, [
            ("Mode", ["Input %d Mode" % (i + 1) for i in range(inputs)]),
            ("Gain", ["Input %d Gain" % (i + 1) for i in range(inputs)]),
        ], {i: "Input %d Gain" % (i + 1) for i in range(inputs)})

    def _dark8mai(self, box):
        self._dark(box, 8, lambda i: [i])
        self._forms(box, [("Audio", ["ADC Filter"])])

    def _dark1616m(self, box):
        # Meters: 0-15 the inputs (to the Dante outputs), 16-31 the outputs (from the Dante
        # inputs): a strip shows both.
        self.strip = 84
        self._dark(box, 16, lambda i: [i, 16 + i])
        pairs = ["Inputs %d-%d" % (2 * p + 1, 2 * p + 2) for p in range(8)]
        self._forms(box, [
            ("Sources", [(p, p + " Source") for p in pairs]),
            ("Pairing", [(p, p + " Pairing") for p in pairs]),
            ("Audio", ["ADC Filter", "DAC Filter"])])

    def sizeHint(self):
        return QSize(900, super().sizeHint().height())


def _mix_heading(mix):
    """A Divine mix as its strip is headed: "Ch 1" -> "In 1", "Ch 1+2" -> "1+2"."""
    rest = mix[3:]
    return "In %s" % rest if rest.isdigit() else rest.replace("-", "–")
