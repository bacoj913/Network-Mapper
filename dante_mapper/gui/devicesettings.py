"""Device Settings…: a Dante device's settings, changed as in Dante Controller's Device View
(dantesettings.py). Three tabs:

    Device    name, sample rate, encoding, latency, preferred leader, AES67, reboot
    Channels  transmit and receive channel names
    Network   redundant or switched, and each interface's address (DHCP or static)

Each setting has its own Apply button. Every change asks the main window first (Settings →
Beta → Change device settings, and Ask before each change), runs on a background thread, and
is written to the Log.
"""

import threading

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog,
                               QDialogButtonBox, QFormLayout, QHBoxLayout, QHeaderView, QLabel,
                               QLineEdit, QMessageBox, QPushButton, QTableWidget,
                               QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget)

from .. import dantesettings as DS
from .settingsdialog import _heading, _note


def _rate_text(rate):
    return "%g kHz" % (rate / 1000)


def _row(*widgets):
    holder = QWidget()
    box = QHBoxLayout(holder)
    box.setContentsMargins(0, 0, 0, 0)
    for w in widgets:
        box.addWidget(w)
    box.addStretch(1)
    return holder


class DeviceSettingsDialog(QDialog):
    """The window for one Dante device. `window`: the main window (it allows each change and
    keeps the Log); `device`: the device on the map."""

    done = Signal(str, str)  # (severity, message), from the thread that sent a change
    read_done = Signal(dict)  # the device's current settings, from the reading thread

    def __init__(self, window, device):
        super().__init__(window)
        self.window = window
        self.device = device
        self.ip = (device.get("ips") or [None])[0]
        self.settings = DS.DeviceSettings(self.ip) if self.ip else None
        self.setWindowTitle("Device Settings: %s" % device["name"])
        self.resize(560, 600)
        box = QVBoxLayout(self)
        tabs = QTabWidget()
        tabs.addTab(self._device_tab(), "Device")
        tabs.addTab(self._channels_tab(), "Channels")
        tabs.addTab(self._network_tab(), "Network")
        box.addWidget(tabs, 1)
        self.status = QLabel("")
        self.status.setObjectName("emptyDetail")
        self.status.setWordWrap(True)
        box.addWidget(self.status)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.reject)
        box.addWidget(buttons)
        self.done.connect(self._show_result)
        self.read_done.connect(self._show_current)
        if self.settings:
            threading.Thread(target=self._read, daemon=True).start()

    # --- tabs --------------------------------------------------------------------------------

    def _form(self):
        page = QWidget()
        form = QFormLayout(page)
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        return page, form

    def _button(self, text, slot):
        button = QPushButton(text)
        button.clicked.connect(slot)
        return button

    def _device_tab(self):
        page, form = self._form()
        d = self.device
        self.name = QLineEdit(d["name"])
        self.name.setMaxLength(31)
        form.addRow("Name", self.name)
        form.addRow("", _row(self._button("Rename", self._rename),
                             self._button("Reset Name", lambda: self._rename(reset=True))))
        form.addRow(_heading("Audio"))
        self.rate = QComboBox()
        for rate in DS.SAMPLE_RATES:
            self.rate.addItem(_rate_text(rate), rate)
        self.rate.setCurrentIndex(max(0, self.rate.findData(d.get("sample_rate") or 48000)))
        form.addRow("Sample Rate", _row(self.rate, self._button("Apply", self._set_rate)))
        self.encoding = QComboBox()
        for bits in DS.ENCODINGS:
            self.encoding.addItem("PCM %d" % bits, bits)
        self.encoding.setCurrentIndex(max(0, self.encoding.findData(d.get("encoding") or 24)))
        form.addRow("Encoding", _row(self.encoding, self._button("Apply", self._set_encoding)))
        self.latency = QComboBox()
        for ms in DS.LATENCIES_MS:
            self.latency.addItem("%g ms" % ms, ms)
        self.latency.setCurrentIndex(max(0, self.latency.findData(d.get("latency_ms") or 1.0)))
        form.addRow("Latency", _row(self.latency, self._button("Apply", self._set_latency)))
        self.current = _note("Reading the device…" if self.settings else "No IP address.")
        form.addRow("", self.current)
        form.addRow(_heading("Clock"))
        self.leader = QCheckBox("Preferred leader")
        self.leader.setChecked(bool((d.get("clock") or {}).get("preferred")))
        form.addRow("", _row(self.leader, self._button("Apply", self._set_leader)))
        form.addRow(_heading("AES67"))
        self.aes67 = QCheckBox("AES67 mode")
        form.addRow("", _row(self.aes67, self._button("Apply", self._set_aes67)))
        form.addRow("", _note("Takes effect after a reboot."))
        form.addRow(_heading("Device"))
        form.addRow("", _row(self._button("Reboot…", self._reboot)))
        return page

    def _channel_table(self, rows):
        table = QTableWidget(len(rows), 2)
        table.setHorizontalHeaderLabels(["Channel", "Name"])
        table.verticalHeader().hide()
        table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        table.setSelectionBehavior(QAbstractItemView.SelectRows)
        for r, (number, name) in enumerate(rows):
            num = QTableWidgetItem(str(number))
            num.setFlags(num.flags() & ~Qt.ItemIsEditable)
            num.setData(Qt.UserRole, number)
            table.setItem(r, 0, num)
            item = QTableWidgetItem(name or "")
            item.setData(Qt.UserRole, name or "")  # (the name as read, to find changes)
            table.setItem(r, 1, item)
        return table

    def _channels_tab(self):
        page = QWidget()
        box = QVBoxLayout(page)
        d = self.device
        tx = [(i + 1, n) for i, n in enumerate(d.get("tx_channels") or [])]
        rx = [(c.get("number"), c.get("name")) for c in d.get("rx_channels") or []]
        self.tables = {}
        for kind, title, rows in (("tx", "Transmit Channels", tx), ("rx", "Receive Channels", rx)):
            box.addWidget(_heading(title))
            table = self._channel_table(rows)
            self.tables[kind] = table
            box.addWidget(table, 1)
            box.addWidget(_row(
                self._button("Apply Names", lambda k=kind: self._rename_channels(k)),
                self._button("Reset Selected", lambda k=kind: self._reset_channels(k))))
        box.addWidget(_note("Double-click a name to edit it. Letters, digits, hyphens, "
                            "underscores and colons; up to 31 characters."))
        return page

    def _address_group(self, form, title, interface):
        form.addRow(_heading(title))
        mode = QComboBox()
        mode.addItem("Obtain Automatically (DHCP)", "dhcp")
        mode.addItem("Static", "static")
        fields = {}
        form.addRow("Address", mode)
        for key, label in (("ip", "IP Address"), ("netmask", "Subnet Mask"),
                           ("gateway", "Gateway"), ("dns", "DNS Server")):
            field = QLineEdit()
            field.setPlaceholderText("0.0.0.0")
            fields[key] = field
            form.addRow(label, field)
        if interface == "primary" and self.ip:
            fields["ip"].setText(self.ip)

        def toggled():
            for field in fields.values():
                field.setEnabled(mode.currentData() == "static")
        mode.currentIndexChanged.connect(toggled)
        toggled()
        form.addRow("", _row(self._button(
            "Apply", lambda: self._set_address(interface, mode.currentData(), fields))))

    def _network_tab(self):
        page, form = self._form()
        self.redundant = QComboBox()
        self.redundant.addItem("Redundant", True)
        self.redundant.addItem("Switched", False)
        self.redundant.setCurrentIndex(0 if "secondary" in (self.device.get("networks") or [])
                                       else 1)
        form.addRow("Mode", _row(self.redundant, self._button("Apply", self._set_redundancy)))
        form.addRow("", _note("Redundant: the secondary port on the secondary network. "
                              "Switched: both ports on one network."))
        self._address_group(form, "Primary Interface", "primary")
        self._address_group(form, "Secondary Interface", "secondary")
        form.addRow("", _note("Network changes take effect after a reboot. A wrong address "
                              "can make the device unreachable from this computer."))
        return page

    # --- sending -----------------------------------------------------------------------------

    def _send(self, what, action, rescan=False):
        """Ask the main window, then run `action` (a call on self.settings) on a thread."""
        if not self.settings:
            self._show_result("error", "%s has no IP address" % self.device["name"])
            return
        if getattr(self.window, "offline_mode", False):
            self._show_result("error", "Work online to change a device.")
            return
        if not self.window._may_change(what, "device"):
            return
        self.status.setText("Sending: %s…" % what)

        def run():
            try:
                action()
            except DS.SettingsError as err:
                self.done.emit("error", "%s: %s" % (what, err))
                return
            except OSError as err:
                self.done.emit("error", "%s: %s" % (what, err))
                return
            self.done.emit("info", "Sent: %s" % what)
            if rescan:
                self.done.emit("rescan", "")
        threading.Thread(target=run, daemon=True).start()

    def _show_result(self, severity, message):
        if severity == "rescan":
            if hasattr(self.window, "rescan"):
                self.window.rescan()
            return
        self.status.setText(message)
        if hasattr(self.window, "device_settings_logged"):
            self.window.device_settings_logged(severity, message)

    def _read(self):
        try:
            values = self.settings.read()
        except (DS.SettingsError, OSError) as err:
            values = {"error": str(err)}
        self.read_done.emit(values)

    def _show_current(self, values):
        if values.get("error"):
            self.current.setText("Not read: %s" % values["error"])
            return
        parts = []
        if values.get("sample_rate"):
            parts.append("Sample rate %s" % _rate_text(values["sample_rate"]))
            self.rate.setCurrentIndex(max(0, self.rate.findData(values["sample_rate"])))
        if values.get("latency_ms") is not None:
            text = "latency %g ms" % values["latency_ms"]
            if values.get("min_latency_ms") is not None and values.get("max_latency_ms"):
                text += " (%g to %g ms)" % (values["min_latency_ms"], values["max_latency_ms"])
            parts.append(text)
            index = self.latency.findData(round(values["latency_ms"], 3))
            if index < 0:
                self.latency.addItem("%g ms" % values["latency_ms"], values["latency_ms"])
                index = self.latency.count() - 1
            self.latency.setCurrentIndex(index)
        self.current.setText(("Now: " + ", ".join(parts) + ".") if parts else
                             "The device did not report its settings.")

    def _name(self):
        return self.device["name"]

    def _rename(self, reset=False):
        name = "" if reset else self.name.text().strip()
        if not reset:
            try:
                DS.check_name(name)
            except DS.SettingsError as err:
                QMessageBox.warning(self, "Rename", str(err))
                return
        what = ("Reset the name of %s" % self._name()) if reset else \
            ("Rename %s to %s" % (self._name(), name))
        self._send(what, lambda: self.settings.rename(name), rescan=True)

    def _set_rate(self):
        rate = self.rate.currentData()
        self._send("Set %s to %s" % (self._name(), _rate_text(rate)),
                   lambda: self.settings.set_sample_rate(rate), rescan=True)

    def _set_encoding(self):
        bits = self.encoding.currentData()
        self._send("Set %s encoding to PCM %d" % (self._name(), bits),
                   lambda: self.settings.set_encoding(bits))

    def _set_latency(self):
        ms = self.latency.currentData()
        self._send("Set %s latency to %g ms" % (self._name(), ms),
                   lambda: self.settings.set_latency(ms), rescan=True)

    def _set_leader(self):
        on = self.leader.isChecked()
        self._send("%s preferred leader on %s" % ("Set" if on else "Clear", self._name()),
                   lambda: self.settings.set_preferred_leader(on))

    def _set_aes67(self):
        on = self.aes67.isChecked()
        self._send("Turn AES67 %s on %s" % ("on" if on else "off", self._name()),
                   lambda: self.settings.set_aes67(on))

    def _reboot(self):
        if QMessageBox.question(self, "Reboot", "Reboot %s? Its audio stops until it is back "
                                "on the network." % self._name()) != QMessageBox.Yes:
            return
        self._send("Reboot %s" % self._name(), self.settings.reboot)

    def _changed_names(self, kind):
        table = self.tables[kind]
        out = []
        for r in range(table.rowCount()):
            item = table.item(r, 1)
            name = item.text().strip()
            if name and name != item.data(Qt.UserRole):
                out.append((table.item(r, 0).data(Qt.UserRole), name))
        return out

    def _rename_channels(self, kind):
        changes = self._changed_names(kind)
        if not changes:
            self.status.setText("No channel names changed.")
            return
        for _number, name in changes:
            try:
                DS.check_channel_name(name)
            except DS.SettingsError as err:
                QMessageBox.warning(self, "Channel Names", "%s: %s" % (name, err))
                return
        label = "transmit" if kind == "tx" else "receive"
        plural = "" if len(changes) == 1 else "s"
        what = "Rename %d %s channel%s on %s" % (len(changes), label, plural, self._name())

        def run():
            for number, name in changes:
                self.settings.rename_channel(kind, number, name)
        self._send(what, run, rescan=True)

    def _reset_channels(self, kind):
        table = self.tables[kind]
        numbers = sorted({table.item(i.row(), 0).data(Qt.UserRole)
                          for i in table.selectedIndexes()})
        if not numbers:
            self.status.setText("Select the channels to reset.")
            return
        label = "transmit" if kind == "tx" else "receive"
        what = "Reset the names of %s %s channel%s on %s" % (
            ", ".join(map(str, numbers)), label, "" if len(numbers) == 1 else "s", self._name())

        def run():
            for number in numbers:
                self.settings.rename_channel(kind, number, "")
        self._send(what, run, rescan=True)

    def _set_redundancy(self):
        redundant = self.redundant.currentData()
        self._send("Set %s to %s" % (self._name(), "redundant" if redundant else "switched"),
                   lambda: self.settings.set_redundancy(redundant))

    def _set_address(self, interface, mode, fields):
        static = None
        if mode == "static":
            static = {k: f.text().strip() for k, f in fields.items()}
            try:
                DS.address_request(b"\x00" * 6, 1, interface, static)  # (checks the values)
            except DS.SettingsError as err:
                QMessageBox.warning(self, "Network", str(err))
                return
        what = "Set the %s address of %s to %s" % (
            interface, self._name(), "DHCP" if not static else static["ip"])
        self._send(what, lambda: self.settings.set_address(interface, static))
