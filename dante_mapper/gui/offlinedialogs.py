"""The offline-mode dialogs: adding a virtual device to a design, and comparing the design
with the network when going online."""

import html

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QButtonGroup, QComboBox, QDialog, QDialogButtonBox, QFormLayout,
                               QLabel, QLineEdit, QPushButton, QRadioButton, QSpinBox,
                               QTextBrowser, QVBoxLayout)

from .. import offline
from ..layout import natural_key
from .widgets import number_box

# Common devices, to fill in the maker, model, protocol and channel counts (all editable).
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
# The Maker list: the presets' makers and other common ones (any other can be entered).
MAKERS = sorted({p[1] for p in PRESETS} | {
    "Allen & Heath", "DiGiCo", "Midas", "Avid", "Sennheiser", "Powersoft", "Lab.gruppen",
    "QSC", "Biamp", "Riedel", "Clear-Com", "PreSonus", "RME", "Adamson", "Audio-Technica"},
    key=str.lower)


# File → Save As: what the file holds. (key, label, note under it)
SAVE_KINDS = (
    ("map", "Network Map", "Every device, link and connection. Opens offline to change; Go "
                           "Online compares it with the network and offers to send its "
                           "routing."),
    ("routing", "Routing Only", "Only the connections. Open it on a network or map to "
                                "connect the same channels."),
)


class SaveAsDialog(QDialog):
    """File → Save As: what to save (the map or only the routing), before the file dialog."""

    def __init__(self, default="map", parent=None):
        super().__init__(parent)
        self.setWindowTitle("Save As")
        self.setMinimumWidth(400)
        box = QVBoxLayout(self)
        self.group = QButtonGroup(self)
        for n, (key, label, note) in enumerate(SAVE_KINDS):
            button = QRadioButton(label)
            button.setChecked(key == default)
            self.group.addButton(button, n)
            box.addWidget(button)
            text = QLabel(note)
            text.setObjectName("emptyDetail")
            text.setWordWrap(True)
            text.setContentsMargins(22, 0, 0, 6)
            box.addWidget(text)
        buttons = QDialogButtonBox(QDialogButtonBox.Cancel)
        save = buttons.addButton("Save…", QDialogButtonBox.AcceptRole)
        save.setDefault(True)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        box.addWidget(buttons)

    def kind(self):
        """The chosen kind: "map", "design" or "routing"."""
        return SAVE_KINDS[max(0, self.group.checkedId())][0]


class AddDeviceDialog(QDialog):
    """A virtual device: its kind, its channel (or stream) counts, and where it is connected."""

    def __init__(self, model, switch=None, parent=None):
        """Build the form for the design in model; switch, if given, is the selected switch."""
        super().__init__(parent)
        self.setWindowTitle("Add Virtual Device")
        self.setMinimumWidth(440)
        self.model = model
        self.preset = QComboBox()
        self.preset.addItem("Custom")
        for p in PRESETS:
            self.preset.addItem(p[0])
        self.preset.currentIndexChanged.connect(self._preset)
        self.preset.setToolTip("Fills in maker, model and channels")
        self.name = QLineEdit(self._free_name("DEVICE"))
        self.protocol = QComboBox()
        self.protocol.addItems(list(offline.PROTOCOLS))
        self.protocol.currentTextChanged.connect(self._protocol)
        self.maker = QComboBox()
        self.maker.setEditable(True)
        self.maker.addItems([""] + MAKERS)
        self.maker.setToolTip("Optional")
        self.model_name = QLineEdit()
        self.model_name.setPlaceholderText("CL5, LA12X, …")
        self.tx, self.rx = QSpinBox(), QSpinBox()
        for box in (self.tx, self.rx):
            box.setRange(0, 512)
            number_box(box, 110)
        self.tx.setValue(2)
        self.rx.setValue(2)
        self.switch = QComboBox()
        self.switch.addItem("Not connected", None)
        for s in sorted(model["switches"], key=lambda s: natural_key(s["name"])):
            self.switch.addItem(s["name"], s["id"])
        if switch:
            self.switch.setCurrentIndex(max(0, self.switch.findData(switch)))
        self.port = QSpinBox()
        self.port.setRange(1, 128)
        self.port.setSpecialValueText("—")
        number_box(self.port, 110)
        self.switch.currentIndexChanged.connect(self._switch)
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
        buttons.accepted.connect(self._add)
        buttons.rejected.connect(self.reject)
        box = QVBoxLayout(self)
        box.addLayout(form)
        box.addWidget(self.error)
        box.addWidget(buttons)
        self.device = None  # the device added, once Add succeeds
        self._protocol(self.protocol.currentText())
        self._switch()

    def _free_name(self, base):
        """The first name base-1, base-2, … that no device in the design uses yet."""
        taken = {d["name"].lower() for d in self.model["devices"]}
        n = 1
        while "%s-%d" % (base.lower(), n) in taken:
            n += 1
        return "%s-%d" % (base, n)

    def _preset(self, index):
        """A preset chosen: fill in its details (and name the device after its model)."""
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
        """Label the counts as Dante channels, or as Milan / AVB streams."""
        dante = protocol == "Dante"
        self.tx_label.setText("Transmit channels" if dante else "Stream outputs (talker)")
        self.rx_label.setText("Receive channels" if dante else "Stream inputs (listener)")

    def _switch(self, *_args):
        """A port applies only when a switch is selected."""
        self.port.setEnabled(self.switch.currentData() is not None)

    def _add(self):
        """Add the device to the design and close, or show why it cannot be added."""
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
    """Going online: the design compared with the network, and a button to apply its routing."""

    def __init__(self, result, name, parent=None, allowed=True):
        """Show offline.compare's result for the design called name; allowed is whether Beta
        permits the app to change routing."""
        super().__init__(parent)
        self.setWindowTitle("Design and Network")
        self.setMinimumSize(560, 340)
        self.result = result
        self.choice = None
        text = QTextBrowser()
        lines = offline.summary(result)
        text.setHtml("<p>%s compared with the current network scan:</p><ul>%s</ul>" % (
            html.escape(name), "".join("<li>%s</li>" % html.escape(line) for line in lines)))
        apply = QPushButton("Apply Design Routing")
        apply.setDefault(True)
        apply.setEnabled(bool(result["routing"]) and allowed)
        if not allowed:
            apply.setToolTip("Enable in Settings → Beta → Routing")
        apply.clicked.connect(lambda: self._done("apply"))
        back = QPushButton("Return to Design")
        back.clicked.connect(lambda: self._done("back"))
        keep = QPushButton("Keep Network Routing")
        keep.clicked.connect(lambda: self._done("keep"))
        buttons = QDialogButtonBox()
        buttons.addButton(apply, QDialogButtonBox.AcceptRole)
        buttons.addButton(back, QDialogButtonBox.ActionRole)
        buttons.addButton(keep, QDialogButtonBox.RejectRole)
        box = QVBoxLayout(self)
        box.addWidget(text, 1)
        box.addWidget(buttons, 0, Qt.AlignRight)

    def _done(self, choice):
        """Close, remembering the choice ("apply", "back" or "keep")."""
        self.choice = choice
        self.accept() if choice == "apply" else self.reject()
