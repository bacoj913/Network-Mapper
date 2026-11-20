"""Glensound device pages in the Config tab, laid out like Glensound Controller and drawn in this
app's style: a strip per channel or mix (meter, then its settings in rows that line up across
the strips), the output strip, then the device's other settings as a form.

Values come from a reading (glensound.py: reading["settings"], reading["meters"] in dBFS);
each change is emitted as changed(label, value), the label as in glensound.settings_for."""

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import (QCheckBox, QComboBox, QCompleter, QFrame, QGridLayout,
                               QHBoxLayout, QLabel, QSlider, QVBoxLayout, QWidget)

from .. import glensound
from . import theme
from .settingsdialog import _heading, _note

FLOOR = -60.0  # dBFS at the bottom of a meter
SCALE = (0, -6, -12, -18, -24, -36, -48)
HOT, LINEUP = -3.0, -18.0  # red from -3 dBFS, amber from the lineup level


INSET = 7  # px above and below a meter's travel (room for the scale's end marks)


def _y(db, height):
    """Where a level is on a meter of this height: the top 24 dB get most of the travel."""
    frac = max(0.0, min(1.0, (db - FLOOR) / -FLOOR))
    return INSET + (height - 2 * INSET) * (1 - frac ** 1.6)


class Meter(QWidget):
    """A vertical peak meter in dBFS (None: no signal read)."""

    def __init__(self, height=150):
        super().__init__()
        self.level = None
        self.setFixedSize(12, height)

    def set_level(self, db):
        if db != self.level:
            self.level = db
            self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        c = theme.colors(theme.is_dark())
        h = self.height()
        well = self.rect().adjusted(0, INSET - 1, -1, -INSET)
        p.fillRect(well, c["base"])
        p.setPen(c["border"])
        p.drawRect(well)
        if self.level is None:
            return
        top = _y(self.level, h)
        for low, high, key in ((FLOOR, LINEUP, "ok"), (LINEUP, HOT, "warning"),
                               (HOT, 0.0, "error")):
            if self.level <= low:
                continue
            y1, y2 = _y(min(self.level, high), h), _y(low, h)
            p.fillRect(QRectF(2, max(top, y1), self.width() - 4, y2 - max(top, y1)),
                       c[key])


class Scale(QWidget):
    """The dB marks beside the meters."""

    def __init__(self, height=150):
        super().__init__()
        self.setFixedHeight(height)
        self.setMinimumWidth(26)

    def paintEvent(self, _):
        p = QPainter(self)
        c = theme.colors(theme.is_dark())
        p.setPen(c["muted"])
        font = p.font()
        font.setPixelSize(10)
        p.setFont(font)
        for db in SCALE:
            y = _y(db, self.height())
            p.drawText(QRectF(0, y - 6, self.width() - 4, 12), Qt.AlignRight | Qt.AlignVCenter,
                       str(db))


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
        p.setPen(c["border"])
        p.setBrush(c["alt"])
        last = grid.rowCount() - 1
        for col in range(1, grid.columnCount() - 1):
            rect = grid.cellRect(0, col).united(grid.cellRect(last, col))
            if rect.isValid():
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

    STRIP = 104  # px: a strip's width

    def __init__(self, reading, channel_names=None):
        super().__init__()
        self.reading = reading
        self.values = {row[1]: row[2] for row in reading.get("settings") or []}
        self.names = channel_names or {}
        self.meters = []
        self.controls = {}
        self.faders = {}  # {label: (fader, its values)}
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 4, 0, 0)
        box.setSpacing(10)
        product = reading.get("product_id")
        build = {glensound.DIVINE: self._divine}.get(product)
        if build:
            build(box)
        else:
            box.addWidget(_note("No strips for this model yet."))
        box.addStretch(1)
        self.set_meters(reading.get("meters") or [])

    # --- building blocks ----------------------------------------------------------------

    def _control(self, label, width=None):
        """The control for a setting: a checkbox for On / Off, else a typeable list."""
        if label not in self.values:
            return None
        options = glensound.choices(self.reading, label)
        if options == glensound.ON_OFF:
            box = QCheckBox()
            box.setChecked(self.values[label] == "On")
            box.toggled.connect(lambda on, label=label: self.changed.emit(
                label, "On" if on else "Off"))
        else:
            box = choice_box(options, self.values[label], width)

            def chosen(_=None, box=box, label=label, options=options):
                text = box.currentText().strip()
                match = next((o for o in options if o.lower() == text.lower()), None)
                if match is None:
                    box.setEditText(self.values[label])
                elif match != self.values[label]:
                    if label in self.faders:
                        fader, values = self.faders[label]
                        fader.blockSignals(True)
                        fader.setValue(values.index(match))
                        fader.blockSignals(False)
                    self.changed.emit(label, match)
            box.activated.connect(chosen)
            box.lineEdit().editingFinished.connect(chosen)
        self.controls[label] = box
        return box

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

        def moved(v, label=label, options=options):
            box = self.controls.get(label)
            if box is not None:
                box.setEditText(options[v])
                box.lineEdit().setCursorPosition(0)
        fader.valueChanged.connect(moved)
        fader.sliderReleased.connect(lambda fader=fader, label=label, options=options: (
            options[fader.value()] != self.values[label] and
            self.changed.emit(label, options[fader.value()])))
        self.faders[label] = (fader, options)
        return fader

    def _strips(self, box, columns, rows, meters, faders=None):
        """A grid of strips: `columns` [(number, name, selected)], `rows` [(row label,
        [setting label or None per column])], `meters` [meter index per column], `faders`
        {column: the setting a fader beside its meter changes}."""
        faders = {col: self._fader(label) for col, label in (faders or {}).items()}
        frame = Strips()
        grid = QGridLayout(frame)
        grid.setContentsMargins(0, 6, 4, 6)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(4)
        c = theme.colors(theme.is_dark())
        for col, (number, name, selected) in enumerate(columns, 1):
            head = QLabel("<b>%s</b>" % number)
            head.setAlignment(Qt.AlignCenter)
            if selected:
                head.setStyleSheet("background: %s; color: %s; border-radius: 5px; "
                                   "padding: 1px 6px;" % (c["accent"].name(),
                                                          c["accent_text"].name()))
                head.setToolTip("The mix the speaker plays")
            grid.addWidget(head, 0, col, Qt.AlignHCenter)
            sub = QLabel(name)
            sub.setObjectName("emptyDetail")
            sub.setAlignment(Qt.AlignCenter)
            sub.setFixedWidth(self.STRIP)
            grid.addWidget(sub, 1, col, Qt.AlignHCenter)
            meter = Meter()
            self.meters.append((meters[col - 1], meter))
            fader = faders.get(col - 1)
            if fader:
                pair = QHBoxLayout()
                pair.setSpacing(8)
                pair.addStretch(1)
                pair.addWidget(meter)
                pair.addWidget(fader)
                pair.addStretch(1)
                grid.addLayout(pair, 2, col)
            else:
                grid.addWidget(meter, 2, col, Qt.AlignHCenter)
        grid.addWidget(Scale(), 2, 0)
        for r, (title, labels) in enumerate(rows, 3):
            if not any(label in self.values for label in labels if label):
                continue
            text = QLabel(title)
            text.setObjectName("emptyDetail")
            grid.addWidget(text, r, 0, Qt.AlignRight | Qt.AlignVCenter)
            for col, label in enumerate(labels, 1):
                control = self._control(label, self.STRIP) if label else None
                if control is not None:
                    grid.addWidget(control, r, col, Qt.AlignHCenter)
        grid.setColumnStretch(len(columns) + 1, 1)
        box.addWidget(frame)
        return grid

    def _form(self, title, labels):
        """A settings group on a rounded panel like the strips: a heading, then label /
        control rows."""
        group = Panel()
        lay = QVBoxLayout(group)
        lay.setContentsMargins(12, 8, 12, 12)
        lay.setSpacing(6)
        lay.addWidget(_heading(title))
        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(6)
        for r, label in enumerate(x for x in labels if x in self.values):
            grid.addWidget(QLabel(label), r, 0)
            grid.addWidget(self._control(label, 120), r, 1, Qt.AlignLeft)
        lay.addLayout(grid)
        lay.addStretch(1)
        return group

    def _forms(self, box, groups):
        row = QHBoxLayout()
        row.setContentsMargins(0, 6, 0, 0)
        row.setSpacing(12)
        for title, labels in groups:
            if any(label in self.values for label in labels):
                row.addWidget(self._form(title, labels))
        row.addStretch(1)
        box.addLayout(row)

    def set_meters(self, levels):
        """Levels in dBFS (None: no signal), by the device's meter index."""
        for index, meter in self.meters:
            meter.set_level(levels[index] if index is not None and index < len(levels)
                            else None)

    # --- models -------------------------------------------------------------------------

    def _divine(self, box):
        mixes = glensound.MIXES[1:]
        selected = self.values.get("Mix")
        columns = []
        for i, mix in enumerate(mixes):
            name = self.names.get(i + 1, "") if i < 4 else "Mix"
            columns.append(("In %s" % mix[3:] if i < 4 else mix[3:].replace("-", "–"),
                            name, mix == selected))
        columns.append(("Out", "Speaker", False))
        inputs = ["Channel %d" % n for n in range(1, 5)]

        def per_input(what):
            return ["%s %s" % (ch, what) for ch in inputs] + [None] * 4

        self._strips(box, columns, [
            ("Mix On", ["Mix %s" % m for m in mixes] + [None]),
            ("EQ", ["Mix %s EQ" % m for m in mixes] + [None]),
            ("Level", per_input("Trim")[:7] + ["Volume"]),
            ("Delay", per_input("Delay")),
            ("Speech", per_input("Speech Filter")),
        ], list(range(8)), {0: "Channel 1 Trim", 1: "Channel 2 Trim", 2: "Channel 3 Trim",
                            3: "Channel 4 Trim", 7: "Volume"})
        self._forms(box, [
            ("Output", ["Mix", "LF Cut", "Phase Invert", "DAC Filter", "Speaker Group"]),
            ("Levels", ["Lineup", "Volume Boost", "Volume Limit", "Min Volume"]),
            ("Priority", ["Priority 1", "Priority 2", "Priority 3", "Solo Dim", "Min Solo"]),
            ("Panel", ["Front Pot", "Mix Buttons", "Rear Buttons", "Dark Mode", "Meter Mode",
                       "Brightness", "Power Save"])])

    def sizeHint(self):
        return QSize(900, super().sizeHint().height())
