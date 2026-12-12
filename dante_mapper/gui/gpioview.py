"""GPIO page of a Powersoft amplifier (Config): the GPI that controls each speaker's VCA and
mute and the standby, and what each GPO does and the channel it watches (unica.parse_gpio).
Each change: changed(label, value), sent at once with Allow changes (unica.write_payload)."""

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QComboBox, QGridLayout, QHBoxLayout, QLabel, QScrollArea,
                               QVBoxLayout, QWidget)

from .. import unica
from . import theme
from .glensoundview import Panel
from .settingsdialog import _heading

PINS = ["None"] + ["GPI %d" % (n + 1) for n in range(unica.GPI_PINS)]
CHANNELS = ["None"] + ["Ch %d" % (n + 1) for n in range(8)]
FUNCTIONS = [unica.GPO_FUNCTIONS[k] for k in sorted(unica.GPO_FUNCTIONS)]


class GpioPage(QScrollArea):
    """The amplifier's GPI and GPO settings, each in a drop-down list."""

    changed = Signal(str, str)

    def __init__(self, reading, editable=False):
        super().__init__()
        self.setWidgetResizable(True)
        self.setFrameShape(QScrollArea.NoFrame)
        self.controls = {}  # {label: QComboBox}
        body = QWidget()
        self.setWidget(body)
        lay = QVBoxLayout(body)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(8)
        row = QHBoxLayout()
        row.setSpacing(12)
        gpi = self._panel(row, "GPI", [])
        self._choice(gpi, 0, "Standby", "GPI Standby", PINS, 1)  # (above the speakers' heads)
        for k, name in ((1, "VCA"), (2, "Mute")):
            head = QLabel(name)
            head.setObjectName("emptyDetail")
            gpi.addWidget(head, 1, k)
        for n in range(unica.GPI_SPEAKERS):
            gpi.addWidget(QLabel("Speaker %d" % (n + 1)), n + 2, 0)
            self._choice(gpi, n + 2, None, "Speaker %d VCA" % (n + 1), PINS, 1)
            self._choice(gpi, n + 2, None, "Speaker %d Mute" % (n + 1), PINS, 2)
        gpo = self._panel(row, "GPO", ["", "Function", "Channel"])
        for n in range(unica.GPO_PINS):
            gpo.addWidget(QLabel("GPO %d" % (n + 1)), n + 1, 0)
            self._choice(gpo, n + 1, None, "GPO %d Function" % (n + 1), FUNCTIONS, 1)
            self._choice(gpo, n + 1, None, "GPO %d Channel" % (n + 1), CHANNELS, 2)
        row.addStretch(1)
        lay.addLayout(row)
        note = QLabel("A pin is a GPI or a GPO, not both. Channel: the channel a GPO watches "
                      "for Input Pilot Tone and Nominal Impedance.")
        note.setObjectName("emptyDetail")
        note.setWordWrap(True)
        lay.addWidget(note)
        self.conflict = QLabel()
        self.conflict.setWordWrap(True)
        lay.addWidget(self.conflict)
        self.unread = QLabel("Not read: the amplifier did not send its GPIO settings")
        self.unread.setObjectName("emptyDetail")
        lay.addWidget(self.unread)
        lay.addStretch(1)
        self.editable = editable
        self.refresh(reading)

    def _panel(self, row, title, columns):
        group = Panel()
        box = QVBoxLayout(group)
        box.setContentsMargins(12, 8, 12, 12)
        box.addWidget(_heading(title))
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(4)
        for k, name in enumerate(columns):
            if name:
                head = QLabel(name)
                head.setObjectName("emptyDetail")
                grid.addWidget(head, 0, k)
        box.addLayout(grid)
        box.addStretch(1)
        row.addWidget(group, 0, Qt.AlignTop)
        return grid

    def _choice(self, grid, r, name, label, items, column):
        if name:
            grid.addWidget(QLabel(name), r, 0)
        box = QComboBox()
        box.addItems(items)
        box.setMinimumContentsLength(max(len(i) for i in items))
        box.activated.connect(lambda _, label=label, box=box: self._chosen(label, box))
        grid.addWidget(box, r, column)
        self.controls[label] = box

    def _chosen(self, label, box):
        self._channels()
        self.changed.emit(label, box.currentText())

    def refresh(self, reading):
        """A newer reading: each setting as the amplifier sent it."""
        gpio = (reading or {}).get("gpio")
        values = unica.gpio_values(gpio)
        for label, value in values.items():
            self.show_value(label, value)
        self.unread.setVisible(not gpio)
        conflicts = unica.gpio_conflicts(gpio)
        self.conflict.setText("Pin %s is set as a GPI and a GPO" % ", ".join(
            str(n) for n in conflicts) if conflicts else "")
        self.conflict.setStyleSheet("color: %s;" % theme.STATUS["error"])
        self.conflict.setVisible(bool(conflicts))
        self.set_editable(self.editable)

    def show_value(self, label, value):
        """Show `value` in the control `label` (not sent)."""
        box = self.controls.get(label)
        if box is None:
            return
        if box.findText(value) < 0:  # (a code the list does not name)
            box.addItem(value)
        box.setCurrentText(value)
        self._channels()

    def _channels(self):
        """A GPO's Channel only for the functions that watch one."""
        watch = {unica.GPO_FUNCTIONS[k] for k in unica.GPO_CHANNEL}
        for n in range(unica.GPO_PINS):
            function = self.controls["GPO %d Function" % (n + 1)].currentText()
            channel = self.controls["GPO %d Channel" % (n + 1)]
            channel.setVisible(function in watch)

    def set_editable(self, on, why="Tick Allow changes to change values"):
        self.editable = on
        for box in self.controls.values():
            box.setEnabled(on)
            box.setToolTip("" if on else why)
