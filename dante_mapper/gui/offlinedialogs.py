"""Offline mode's dialogs: adding a virtual device to a design, and comparing the design with
the network when going back online."""

import html

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QFormLayout, QLabel,
                               QLineEdit, QPushButton, QSpinBox, QTextBrowser, QVBoxLayout)

from .. import offline
from ..layout import natural_key

# Common gear, to fill in the maker, model, protocol and channel counts at once (all editable).
# (name, maker, model, protocol, transmit, receive)
PRESETS = [
    ("Yamaha CL5 (console)", "Yamaha", "CL5", "Dante", 64, 64),
    ("Yamaha QL5 (console)", "Yamaha", "QL5", "Dante", 64, 64),
    ("Yamaha Rio3224-D2 (stagebox)", "Yamaha", "Rio3224-D2", "Dante", 32, 16),
    ("Yamaha Rio1608-D2 (stagebox)", "Yamaha", "Rio1608-D2", "Dante", 16, 8),
    ("Focusrite RedNet A16R (I/O)", "Focusrite", "RedNet A16R", "Dante", 16, 16),
    ("Focusrite RedNet D64R (MADI bridge)", "Focusrite", "RedNet D64R", "Dante", 64, 64),
    ("Shure ULXD4Q (wireless)", "Shure", "ULXD4Q", "Dante", 4, 0),
    ("Dante Virtual Soundcard (computer)", "Audinate", "DVS", "Dante", 64, 64),
    ("Dante AVIO USB (adapter)", "Audinate", "AVIO USB", "Dante", 2, 2),
    ("L-Acoustics LA12X (Milan amplifier)", "L-Acoustics", "LA12X", "Milan", 0, 1),
    ("L-Acoustics LA7.16i (Milan amplifier)", "L-Acoustics", "LA7.16i", "Milan", 0, 1),
    ("L-Acoustics P1 (Milan processor)", "L-Acoustics", "P1", "Milan", 2, 2),
    ("d&b audiotechnik D80 (amplifier)", "d&b audiotechnik", "D80", "Milan", 0, 1),
    ("Meyer Sound Galaxy 816 (Milan processor)", "Meyer Sound", "GALAXY 816", "Milan", 2, 1),
    ("MOTU 8A (AVB interface)", "MOTU", "8A", "AVB", 1, 1),
]
# The Maker list: the presets' makers and other common ones (any other can be typed in).
MAKERS = sorted({p[1] for p in PRESETS} | {
    "Allen & Heath", "DiGiCo", "Midas", "Avid", "Sennheiser", "Powersoft", "Lab.gruppen",
    "QSC", "Biamp", "Riedel", "Clear-Com", "PreSonus", "RME", "Adamson", "Audio-Technica"},
    key=str.lower)


class AddDeviceDialog(QDialog):
    """A virtual device: what it is, how many channels (or streams), and where it plugs in."""

    def __init__(self, model, switch=None, parent=None):
        """Build the form for the design in model; switch, if given, is the switch picked."""
        super().__init__(parent)
        self.setWindowTitle("Add Virtual Device")
        self.setMinimumWidth(440)
        self.model = model
        self.preset = QComboBox()
        self.preset.addItem("Custom")
        for p in PRESETS:
            self.preset.addItem(p[0])
        self.preset.currentIndexChanged.connect(self._preset)
        self.preset.setToolTip("Pick common gear to fill in its maker, model, protocol and "
                               "channels at once (you can still change them), or Custom")
        self.name = QLineEdit(self._free_name("DEVICE"))
        self.protocol = QComboBox()
        self.protocol.addItems(list(offline.PROTOCOLS))
        self.protocol.currentTextChanged.connect(self._protocol)
        self.name.setToolTip("The device's name on the map; it must not be one already in the "
                             "design")
        self.protocol.setToolTip("How it carries audio: Dante (channels) or AVB / Milan "
                                 "(streams)")
        self.maker = QComboBox()
        self.maker.setEditable(True)
        self.maker.addItems([""] + MAKERS)
        self.maker.setToolTip("Who makes it: pick one, or type any other (optional)")
        self.model_name = QLineEdit()
        self.model_name.setPlaceholderText("CL5, LA12X, …")
        self.model_name.setToolTip("Its model, as the maker names it (optional)")
        self.tx, self.rx = QSpinBox(), QSpinBox()
        for box in (self.tx, self.rx):
            box.setRange(0, 512)
        self.tx.setValue(2)
        self.rx.setValue(2)
        self.tx.setToolTip("How many channels it sends (Dante), or streams it sends as a "
                           "talker (AVB / Milan)")
        self.rx.setToolTip("How many channels it receives (Dante), or streams it receives as "
                           "a listener (AVB / Milan)")
        self.switch = QComboBox()
        self.switch.addItem("Not on a switch yet", None)
        for s in sorted(model["switches"], key=lambda s: natural_key(s["name"])):
            self.switch.addItem(s["name"], s["id"])
        if switch:
            self.switch.setCurrentIndex(max(0, self.switch.findData(switch)))
        self.port = QSpinBox()
        self.port.setRange(1, 128)
        self.port.setSpecialValueText("—")
        self.switch.currentIndexChanged.connect(self._switch)
        self.switch.setToolTip("The switch it plugs into on the map, or none yet")
        self.port.setToolTip("The switch port it plugs into (only with a switch picked)")
        form = QFormLayout()
        form.addRow("Device", self.preset)
        form.addRow("Name", self.name)
        form.addRow("Protocol", self.protocol)
        form.addRow("Maker", self.maker)
        form.addRow("Model", self.model_name)
        self.tx_label, self.rx_label = QLabel(), QLabel()
        form.addRow(self.tx_label, self.tx)
        form.addRow(self.rx_label, self.rx)
        form.addRow("Switch", self.switch)
        form.addRow("Port", self.port)
        self.error = QLabel()
        self.error.setStyleSheet("color: #e24b4b;")
        self.error.hide()
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("Add")
        buttons.button(QDialogButtonBox.Ok).setToolTip("Add the device to the design")
        buttons.button(QDialogButtonBox.Cancel).setToolTip("Close without adding anything")
        buttons.accepted.connect(self._add)
        buttons.rejected.connect(self.reject)
        box = QVBoxLayout(self)
        box.addLayout(form)
        box.addWidget(self.error)
        box.addWidget(buttons)
        self.device = None  # the device added, once Add works
        self._protocol(self.protocol.currentText())
        self._switch()

    def _free_name(self, base):
        """The first name base-1, base-2, … that no device in the design has yet."""
        taken = {d["name"].lower() for d in self.model["devices"]}
        n = 1
        while "%s-%d" % (base.lower(), n) in taken:
            n += 1
        return "%s-%d" % (base, n)

    def _preset(self, index):
        """A preset picked: fill in its details (and name it after its model, if not named)."""
        if index <= 0:
            return
        _, maker, model, protocol, tx, rx = PRESETS[index - 1]
        self.maker.setCurrentText(maker)
        self.model_name.setText(model)
        self.protocol.setCurrentText(protocol)
        self.tx.setValue(tx)
        self.rx.setValue(rx)
        if self.name.text().startswith("DEVICE-"):
            self.name.setText(self._free_name(model.upper().replace(" ", "-")))

    def _protocol(self, protocol):
        """Label the counts as Dante channels, or as AVB / Milan streams."""
        dante = protocol == "Dante"
        self.tx_label.setText("Transmit channels" if dante else "Stream outputs (talker)")
        self.rx_label.setText("Receive channels" if dante else "Stream inputs (listener)")

    def _switch(self, *_args):
        """A port only means something with a switch picked."""
        self.port.setEnabled(self.switch.currentData() is not None)

    def _add(self):
        """Add the device to the design and close, or show why it can't be added."""
        try:
            self.device = offline.add_device(
                self.model, self.name.text(), self.protocol.currentText(),
                self.maker.currentText().strip() or None, self.model_name.text().strip() or None,
                self.tx.value(), self.rx.value(), self.switch.currentData(),
                self.port.value() if self.switch.currentData() else None)
        except ValueError as err:
            self.error.setText(str(err))
            self.error.show()
            return
        self.accept()


class CompareDialog(QDialog):
    """Back online: the design beside the network, and a button to send the design's routing."""

    def __init__(self, result, name, parent=None, allowed=True):
        """Show offline.compare's result for the design called name; allowed is whether Beta
        lets the app change routing."""
        super().__init__(parent)
        self.setWindowTitle("Design and Network")
        self.setMinimumSize(560, 340)
        self.result = result
        self.choice = None
        text = QTextBrowser()
        text.setToolTip("How the design differs from the network as scanned now")
        lines = offline.summary(result)
        text.setHtml("<p>%s, compared with the network as scanned now:</p><ul>%s</ul>" % (
            html.escape(name), "".join("<li>%s</li>" % html.escape(line) for line in lines)))
        apply = QPushButton("Send the Design's Routing")
        apply.setDefault(True)
        apply.setEnabled(bool(result["routing"]) and allowed)
        apply.setToolTip("Connect and clear channels and streams so the network's routing "
                         "matches the design (devices that aren't on the network are skipped)"
                         if allowed else "Routing changes are off: Settings → Beta → Change "
                         "routing on the network")
        apply.clicked.connect(lambda: self._done("apply"))
        back = QPushButton("Back to the Design")
        back.setToolTip("Work offline on the design again")
        back.clicked.connect(lambda: self._done("back"))
        keep = QPushButton("Keep the Network as It Is")
        keep.setToolTip("Go back online without changing the network's routing")
        keep.clicked.connect(lambda: self._done("keep"))
        buttons = QDialogButtonBox()
        buttons.addButton(apply, QDialogButtonBox.AcceptRole)
        buttons.addButton(back, QDialogButtonBox.ActionRole)
        buttons.addButton(keep, QDialogButtonBox.RejectRole)
        box = QVBoxLayout(self)
        box.addWidget(text, 1)
        box.addWidget(buttons, 0, Qt.AlignRight)

    def _done(self, choice):
        """Close, remembering what was chosen ("apply", "back" or "keep")."""
        self.choice = choice
        self.accept() if choice == "apply" else self.reject()
