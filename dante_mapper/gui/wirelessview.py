"""A wireless receiver's Controls page in the Config tab (#68), laid out as Shure Wireless
Workbench's Monitor view in this app's style: a strip per channel with its name and
frequency, its RF (antenna A / B) and audio meters, its transmitter, battery and time left,
and its mute, gain, name and frequency; then the receiver's own panel (model, firmware, band,
Identify).

Values come from a reading (wireless.py); each change is emitted as changed(label, value):
"Channel 2 Mute" -> "On", "Channel 2 Gain" -> "+12 dB", "Channel 2 Name" -> "LEAD VOX",
"Channel 2 Frequency" -> "470.125 MHz", "Identify" -> "On"."""

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QGridLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton,
                               QVBoxLayout, QWidget)

from . import theme
from .glensoundview import INSET, RADIUS, Meter, Panel, Scale, Strips, choice_box
from .settingsdialog import _heading

STRIP = 132  # px
GAINS = ["%+d dB" % g for g in range(-18, 43)]
RF_TOP, RF_FLOOR = -30, -100  # dBm: the RF meter's range
RF_MARKS = (-30, -50, -70, -90)


def _rf_y(dbm, height, inset=INSET):
    frac = max(0.0, min(1.0, (dbm - RF_FLOOR) / float(RF_TOP - RF_FLOOR)))
    return inset + (height - 2 * inset) * (1 - frac)


class RfMeter(QWidget):
    """The RF level in dBm (None: no transmitter), drawn as the audio meter is."""

    def __init__(self, height=150):
        super().__init__()
        self.level = None
        self.inset = INSET  # (px above and below its travel: 1 where no scale is beside it)
        self.setFixedSize(12, height)

    def set_level(self, dbm):
        if dbm != self.level:
            self.level = dbm
            self.update()

    def paintEvent(self, _):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            c = theme.colors(theme.is_dark())
            h = self.height()
            well = QRectF(self.rect()).adjusted(0.5, self.inset - 0.5, -0.5, -self.inset + 0.5)
            path = QPainterPath()
            path.addRoundedRect(well, RADIUS, RADIUS)
            p.fillPath(path, c["base"])
            p.save()
            p.setClipPath(path)
            if self.level is not None and self.level > RF_FLOOR:
                top = _rf_y(self.level, h, self.inset)
                p.fillRect(QRectF(2, top, self.width() - 4, h - self.inset - top), c["info"])
            p.setPen(QPen(c["border"], 1))
            for dbm in RF_MARKS:
                y = round(_rf_y(dbm, h, self.inset)) + 0.5
                p.drawLine(2, int(y), self.width() - 2, int(y))
            p.restore()
            p.setPen(QPen(c["border"], 1))
            p.drawPath(path)


class RfScale(Scale):
    """The dBm marks beside an RF meter."""

    def paintEvent(self, _):
        with QPainter(self) as p:
            c = theme.colors(theme.is_dark())
            p.setPen(c["muted"])
            font = p.font()
            font.setPointSizeF(max(7.0, font.pointSizeF() * 0.8))
            p.setFont(font)
            for dbm in RF_MARKS:
                y = _rf_y(dbm, self.height())
                p.drawText(QRectF(0, y - 6, self.width() - 4, 12), Qt.AlignRight | Qt.AlignVCenter,
                           str(dbm))


class Battery(QWidget):
    """A transmitter's battery: five bars, red at one bar or less."""

    def __init__(self):
        super().__init__()
        self.bars = None
        self.setFixedSize(46, 14)

    def set_bars(self, bars):
        if bars != self.bars:
            self.bars = bars
            self.update()

    def paintEvent(self, _):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            c = theme.colors(theme.is_dark())
            fill = c["error"] if self.bars is not None and self.bars <= 1 else c["ok"]
            for i in range(5):
                rect = QRectF(i * 9 + 0.5, 1.5, 7, self.height() - 3)
                p.setPen(QPen(c["border"], 1))
                p.setBrush(fill if self.bars is not None and i < self.bars else c["base"])
                p.drawRoundedRect(rect, 2, 2)


def mute_button():
    """Mute as a console has it: a button lit red when muted."""
    c = theme.colors(theme.is_dark())
    button = QPushButton("Mute")
    button.setCheckable(True)
    button.setFixedSize(64, 24)
    button.setStyleSheet("QPushButton { padding: 0px; font-weight: 600; } "
                         "QPushButton:checked { background: %s; border-color: %s; "
                         "color: #ffffff; }" % (c["error"].name(), c["error"].name()))
    return button


class WirelessPage(QWidget):
    """One receiver: a strip per channel, then its own panel."""

    changed = Signal(str, str)
    selectedChanged = Signal(str)

    def __init__(self, reading, editable=False, panel=True):
        super().__init__()
        self.reading = reading or {}
        self.columns = {}  # channel -> its strip's column
        self.controls = {}  # label -> widget
        self.parts = {}  # channel -> {"freq", "tx", "battery", "time", "rf", "audio", "a", "b"}
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 4, 0, 0)
        box.setSpacing(10)
        if self.reading.get("experimental") or self.reading.get("note"):
            note = QLabel("Experimental reader. " if self.reading.get("experimental") and
                          not self.reading.get("note") else self.reading.get("note"))
            note.setObjectName("emptyDetail")
            note.setWordWrap(True)
            box.addWidget(note)
        self._strips(box)
        if panel:  # (the Wireless Monitor: the strips alone)
            self._panel(box)
            box.addStretch(1)
        self.refresh(self.reading)
        self.set_editable(editable)

    def _field(self, label, width=STRIP - 8):
        field = QLineEdit()
        field.setFixedWidth(width)
        field.editingFinished.connect(lambda label=label, field=field: self._typed(
            label, field))
        self.controls[label] = field
        return field

    def _typed(self, label, field):
        if field.isModified():
            field.setModified(False)
            self.changed.emit(label, field.text().strip())

    def _strips(self, box):
        frame = Strips()
        grid = QGridLayout(frame)
        grid.setContentsMargins(6, 6, 4, 6)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(4)
        names = ["Name", "Frequency", "", "Transmitter", "Battery", "", "Gain", "Mute"]
        grid.addWidget(QLabel("<b>Channel</b>"), 0, 1, Qt.AlignHCenter)
        for row, name in enumerate(names, 1):
            if name:
                note = QLabel(name)
                note.setObjectName("emptyDetail")
                grid.addWidget(note, row, 1, Qt.AlignRight | Qt.AlignVCenter)
        col = 2
        c = theme.colors(theme.is_dark())
        for ch in self.reading.get("channels") or []:
            n = ch["index"]
            self.columns[n] = col
            grid.addWidget(QLabel("<b>%d</b>" % n), 0, col, Qt.AlignHCenter)
            grid.addWidget(self._field("Channel %d Name" % n), 1, col, Qt.AlignHCenter)
            freq = self._field("Channel %d Frequency" % n)
            freq.setToolTip("MHz. Asks before sending: a wrong frequency can drop the mic")
            grid.addWidget(freq, 2, col, Qt.AlignHCenter)
            # The meters: RF (antennas A and B lit above it) and audio, each with its scale.
            meters = QHBoxLayout()
            meters.setSpacing(3)
            meters.addStretch(1)
            ab = QVBoxLayout()
            ab.setSpacing(2)
            lights = {}
            for side in ("A", "B"):
                light = QLabel(side)
                light.setAlignment(Qt.AlignCenter)
                light.setFixedSize(16, 16)
                light.setToolTip("Antenna %s: lit when it is the one receiving" % side)
                lights[side] = light
                ab.addWidget(light)
            ab.addStretch(1)
            meters.addLayout(ab)
            rf_scale = RfScale()
            rf_scale.setMinimumWidth(24)
            meters.addWidget(rf_scale)
            rf = RfMeter()
            rf.setToolTip("RF level (dBm)")
            meters.addWidget(rf)
            meters.addSpacing(6)
            meters.addWidget(Scale())
            audio = Meter()
            audio.setToolTip("Audio level (dBFS)")
            meters.addWidget(audio)
            meters.addStretch(1)
            grid.addLayout(meters, 3, col)
            tx = QLabel()
            tx.setAlignment(Qt.AlignCenter)
            tx.setFixedWidth(STRIP)
            grid.addWidget(tx, 4, col, Qt.AlignHCenter)
            battery_row = QHBoxLayout()
            battery_row.setSpacing(6)
            battery_row.addStretch(1)
            battery = Battery()
            battery_row.addWidget(battery)
            left = QLabel()
            battery_row.addWidget(left)
            battery_row.addStretch(1)
            grid.addLayout(battery_row, 5, col)
            gain = choice_box(GAINS, "", STRIP - 8)

            def chosen(_=None, gain=gain, label="Channel %d Gain" % n):
                if gain.currentText().strip() in GAINS:
                    self.changed.emit(label, gain.currentText().strip())
            gain.activated.connect(chosen)
            gain.lineEdit().editingFinished.connect(chosen)
            self.controls["Channel %d Gain" % n] = gain
            grid.addWidget(gain, 7, col, Qt.AlignHCenter)
            mute = mute_button()
            mute.toggled.connect(lambda on, label="Channel %d Mute" % n: self.changed.emit(
                label, "On" if on else "Off"))
            self.controls["Channel %d Mute" % n] = mute
            grid.addWidget(mute, 8, col, Qt.AlignHCenter)
            self.parts[n] = {"tx": tx, "battery": battery, "time": left, "rf": rf,
                             "audio": audio, "lights": lights}
            col += 1
        if col == 2:
            empty = QLabel("No channels read")
            empty.setObjectName("emptyDetail")
            grid.addWidget(empty, 3, 2)
        grid.setColumnStretch(col, 1)
        self.colors = c
        self.frame = frame
        box.addWidget(frame)

    def _panel(self, box):
        row = QHBoxLayout()
        row.setContentsMargins(0, 6, 0, 0)
        row.setSpacing(12)
        group = Panel()
        lay = QVBoxLayout(group)
        lay.setContentsMargins(12, 8, 12, 12)
        lay.setSpacing(6)
        lay.addWidget(_heading("Receiver"))
        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(6)
        self.info = {}
        for r, name in enumerate(("Model", "Firmware", "Band", "Device ID")):
            grid.addWidget(QLabel(name), r, 0)
            value = QLabel()
            self.info[name] = value
            grid.addWidget(value, r, 1)
        identify = QPushButton("Identify")
        identify.setToolTip("Flash the receiver's front panel")
        identify.clicked.connect(lambda: self.changed.emit("Identify", "On"))
        self.controls["Identify"] = identify
        grid.addWidget(identify, 4, 1, Qt.AlignLeft)
        lay.addLayout(grid)
        row.addWidget(group)
        row.addStretch(1)
        box.addLayout(row)

    # --- values -----------------------------------------------------------------------------

    def refresh(self, reading):
        """A newer reading: meters, values and states, except a control being changed."""
        self.reading = reading or {}
        c = theme.colors(theme.is_dark())
        for ch in self.reading.get("channels") or []:
            n = ch["index"]
            part = self.parts.get(n)
            if part is None:
                continue
            for key, text in (("Name", ch.get("name") or ""),
                              ("Frequency", "%.3f MHz" % ch["frequency"]
                               if ch.get("frequency") else "")):
                field = self.controls.get("Channel %d %s" % (n, key))
                if field is not None and not field.hasFocus():
                    field.setText(text)
            gain = self.controls.get("Channel %d Gain" % n)
            if gain is not None and ch.get("gain") is not None and \
                    not gain.lineEdit().hasFocus():
                gain.blockSignals(True)
                gain.setEditText("%+d dB" % ch["gain"])
                gain.blockSignals(False)
            mute = self.controls.get("Channel %d Mute" % n)
            if mute is not None and ch.get("mute") is not None:
                mute.blockSignals(True)
                mute.setChecked(bool(ch["mute"]))
                mute.blockSignals(False)
            if ch.get("tx"):
                part["tx"].setText(ch["tx"])
                part["tx"].setStyleSheet("")
            else:
                part["tx"].setText("No transmitter")
                part["tx"].setStyleSheet("color: %s;" % c["muted"].name())
            part["battery"].set_bars(ch.get("battery") if ch.get("tx") else None)
            runtime = ch.get("runtime") if ch.get("tx") else None
            part["time"].setText("" if runtime is None else
                                 "%d:%02d" % divmod(int(runtime), 60))
            low = runtime is not None and runtime < 30
            part["time"].setStyleSheet("color: %s;" % c["error"].name() if low else "")
            part["time"].setToolTip("Time left (h:mm)")
            rf = ch.get("rf")
            if rf is None and ch.get("rsqi") is not None:  # (EW-DX: signal quality, 0-100 %)
                rf = RF_FLOOR + (RF_TOP - RF_FLOOR) * ch["rsqi"] / 100.0
            part["rf"].set_level(rf if ch.get("tx") else None)
            part["audio"].set_level(ch.get("audio") if ch.get("tx") else None)
            for side, light in part["lights"].items():
                on = ch.get("tx") and ch.get("antenna") == side
                light.setStyleSheet(theme.corners(
                    "border-radius: 3px; font-weight: 600; background: %s; color: %s;" % (
                        c["info"].name() if on else c["base"].name(),
                        "#ffffff" if on else c["muted"].name())))
        r = self.reading
        for name, value in (("Model", r.get("model")), ("Firmware", r.get("firmware")),
                            ("Band", r.get("band")), ("Device ID", r.get("device_id"))):
            if name in getattr(self, "info", {}):
                self.info[name].setText(value or "—")

    def set_marks(self, worst):
        """Each channel's strip edge in the color of its problem: {channel: "error" or
        "warning"}."""
        self.frame.marks = {self.columns[n]: key for n, key in worst.items()
                            if n in self.columns}
        self.frame.update()

    def show_value(self, label, text):
        """Show one value (put back after Undo Last Send or a change not sent)."""
        widget = self.controls.get(label)
        if widget is None:
            return
        widget.blockSignals(True)
        if isinstance(widget, QPushButton) and widget.isCheckable():
            widget.setChecked(str(text).lower() == "on")
        elif isinstance(widget, QLineEdit):
            widget.setText(str(text))
        elif hasattr(widget, "setEditText"):
            widget.setEditText(str(text))
        widget.blockSignals(False)

    def set_editable(self, on, why="Tick Allow changes to change values"):
        if self.reading.get("system") == "astral":
            on, why = False, "Changes are not sent to an Astral: its protocol is not published"
        for widget in self.controls.values():
            widget.setEnabled(on)
            if not on:
                widget.setToolTip(why)

    def sizeHint(self):
        return QSize(900, super().sizeHint().height())
