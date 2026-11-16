"""Device Settings…: a Dante device's settings, changed as in Dante Controller's Device View
(dantesettings.py). Three pages, in DeviceSettingsPanel: as tabs in the Device Settings window
(right-click a device → Device Settings…), and as section buttons in the Config tab:

    Device    name, sample rate, encoding, latency, preferred leader, AES67, reboot
    Channels  transmit and receive channel names
    Network   redundant or switched, and each interface's address (DHCP or static)

Each setting has its own Apply button. Every change asks the main window first (Settings →
Beta → Change device settings, and Ask before each change), runs on a background thread, and
is written to the Log.
"""

import threading

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog,
                               QDialogButtonBox, QFormLayout, QHBoxLayout, QLabel,
                               QLineEdit, QMessageBox, QPushButton, QStackedWidget,
                               QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout,
                               QWidget)

from .. import dantesettings as DS, dantestatus
from . import tablefit
from .settingsdialog import _heading, _note
from .switches import DANTE_PAGES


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


class _Results(QObject):
    """Where the reading and sending threads report, owned by the main window: it outlives
    the Device Settings window, so a result that arrives after that window closed neither
    crashes ("Signal source has been deleted") nor is lost (it still reaches the Log, and a
    change that needs one still rescans)."""

    done = Signal(str, str)  # (severity, message) of a change sent
    read_done = Signal(dict)  # the device's current settings

    def __init__(self, window):
        super().__init__(window if isinstance(window, QObject) else None)
        self.done.connect(self._to_window)

    def _to_window(self, severity, message):
        """A change's result, for the main window: the Log, or a rescan."""
        window = self.parent()
        if severity == "rescan":
            if hasattr(window, "rescan"):
                window.rescan()
        elif hasattr(window, "device_settings_logged"):
            window.device_settings_logged(severity, message)


# The pages: (name, tooltip), as tabs in the window and as section buttons in Config.
PAGES = DANTE_PAGES


class DeviceSettingsDialog(QDialog):
    """The Device Settings window for one Dante device: the panel's pages as tabs, and Close.
    `window`: the main window (it allows each change and keeps the Log); `device`: the device
    on the map."""

    def __init__(self, window, device):
        super().__init__(None)  # (a window of its own; `window` is the main window)
        self.setWindowTitle("Device Settings: %s" % device["name"])
        self.resize(560, 600)
        box = QVBoxLayout(self)
        self.panel = DeviceSettingsPanel(window, device, tabs=True)
        box.addWidget(self.panel, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.reject)
        box.addWidget(buttons)
        self.results = self.panel.results  # (where its threads report)


class DeviceSettingsPanel(QWidget):
    """A Dante device's settings, in three pages (PAGES): as tabs (`tabs`, the Device Settings
    window) or one page at a time (show_page: the Config tab's section buttons)."""

    def __init__(self, window, device, tabs=True):
        super().__init__()
        self.window = window
        self.device = device
        self.ip = (device.get("ips") or [None])[0]
        self.settings = DS.DeviceSettings(self.ip) if self.ip else None
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        self.editable_note = _note("")
        self.editable_note.hide()
        box.addWidget(self.editable_note)
        pages = (self._device_tab(), self._channels_tab(), self._network_tab())
        if tabs:
            self.pages = QTabWidget()
            for page, (name, _tip) in zip(pages, PAGES):
                self.pages.addTab(page, name)
        else:
            self.pages = QStackedWidget()
            for page in pages:
                self.pages.addWidget(page)
        box.addWidget(self.pages, 1)
        self.status = QLabel("")
        self.status.setObjectName("emptyDetail")
        self.status.setWordWrap(True)
        box.addWidget(self.status)
        # The threads report to an object the main window owns (see _Results).
        self.results = _Results(window)
        self.results.done.connect(self._show_result)
        self.results.read_done.connect(self._show_current)
        self.touched = set()  # controls the user changed (no longer filled from the device)
        self.encoding.currentIndexChanged.connect(self._touch_encoding)
        self.leader.toggled.connect(self._touch_leader)
        self.aes67.toggled.connect(self._touch_aes67)
        self._show_reported()
        if self.settings:
            threading.Thread(target=self._read, daemon=True).start()
            # The device's status (encoding, AES67, clock) arrives on the status group, where
            # the monitor keeps it; the map brings it here.
            self.polls = 0
            self.poll = QTimer(self)
            self.poll.timeout.connect(self._poll)
            self.poll.start(1000)

    # (Methods, not lambdas: a lambda holding the panel can crash Python as it quits.)
    def _touch_encoding(self, *_args):
        self.touched.add("encoding")

    def _touch_leader(self, *_args):
        self.touched.add("leader")

    def _touch_aes67(self, *_args):
        self.touched.add("aes67")

    def show_page(self, index):
        """Show one page (Config's section buttons)."""
        self.pages.setCurrentIndex(index)

    def set_editable(self, on, why=""):
        """Allow changes, or show the settings read only with `why` above them (Config, with
        Settings → Beta → Change device settings off)."""
        for kind in (QPushButton, QLineEdit, QComboBox, QCheckBox, QTableWidget):
            for widget in self.pages.findChildren(kind):
                widget.setEnabled(on)
        if on:
            for interface in ("primary", "secondary"):
                self._address_mode(interface)
        self.editable_note.setText(why)
        self.editable_note.setVisible(bool(why) and not on)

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
                             self._button("Reset Name", self._reset_name)))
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
        form.addRow("", _row(self.leader, self._button("Apply", self._set_leader)))
        self.clock_note = _note("")
        form.addRow("", self.clock_note)
        form.addRow(_heading("AES67"))
        self.aes67 = QCheckBox("AES67 mode")
        form.addRow("", _row(self.aes67, self._button("Apply", self._set_aes67)))
        self.aes67_note = _note("Takes effect after a reboot.")
        form.addRow("", self.aes67_note)
        form.addRow(_heading("Device"))
        form.addRow("", _row(self._button("Reboot…", self._reboot)))
        return page

    def _channel_table(self, rows):
        table = QTableWidget(len(rows), 2)
        table.setHorizontalHeaderLabels(["Channel", "Name"])
        table.verticalHeader().hide()
        tablefit.fit(table)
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
        for kind, title, rows, apply, reset in (
                ("tx", "Transmit Channels", tx, self._rename_tx, self._reset_tx),
                ("rx", "Receive Channels", rx, self._rename_rx, self._reset_rx)):
            box.addWidget(_heading(title))
            table = self._channel_table(rows)
            self.tables[kind] = table
            box.addWidget(table, 1)
            box.addWidget(_row(self._button("Apply Names", apply),
                               self._button("Reset Selected", reset)))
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
        self.addresses[interface] = (mode, fields)
        mode.currentIndexChanged.connect(self._primary_mode if interface == "primary" else
                                         self._secondary_mode)
        self._address_mode(interface)
        form.addRow("", _row(self._button(
            "Apply", self._apply_primary if interface == "primary" else
            self._apply_secondary)))

    def _address_mode(self, interface):
        """An interface's address fields: editable only for a static address."""
        mode, fields = self.addresses[interface]
        for field in fields.values():
            field.setEnabled(mode.currentData() == "static" and mode.isEnabled())

    def _primary_mode(self, *_args):
        self._address_mode("primary")

    def _secondary_mode(self, *_args):
        self._address_mode("secondary")

    def _apply_primary(self):
        mode, fields = self.addresses["primary"]
        self._set_address("primary", mode.currentData(), fields)

    def _apply_secondary(self):
        mode, fields = self.addresses["secondary"]
        self._set_address("secondary", mode.currentData(), fields)

    def _network_tab(self):
        page, form = self._form()
        self.addresses = {}  # interface -> (mode pop-up menu, {field: line edit})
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
                self.results.done.emit("error", "%s: %s" % (what, err))
                return
            except OSError as err:
                self.results.done.emit("error", "%s: %s" % (what, err))
                return
            self.results.done.emit("info", "Sent: %s" % what)
            if rescan:
                self.results.done.emit("rescan", "")
            elif hasattr(self.window, "reread_device"):  # read it again: what it actually did
                self.window.reread_device(self.device["id"], wait=False)
        threading.Thread(target=run, daemon=True).start()

    def _show_result(self, severity, message):
        """A change's result, in this window (the Log and a rescan: _Results)."""
        if severity != "rescan":
            self.status.setText(message)

    def _poll(self):
        """Take the device's latest status from the map (the first poll also asks the device
        to send it); stop after a few seconds."""
        self.polls += 1
        if self.polls == 1:
            clock = (self.device.get("dante_status") or {}).get("clock")
            threading.Thread(target=self._ask, args=(dantestatus.clock_profile(clock),),
                             daemon=True).start()
        model = getattr(self.window, "model", None) or {}
        fresh = next((x for x in model.get("devices", []) if x["id"] == self.device["id"]),
                     None)
        if fresh is not None:
            self.device = fresh
        self._show_reported()
        if self.polls >= 8 or all(self.device.get(k) is not None for k in
                                  ("encoding", "aes67", "preferred_leader")):
            self.poll.stop()
            self._show_reported(final=True)

    def _ask(self, profile):
        try:
            self.settings.ask_status(profile)
        except (DS.SettingsError, OSError):
            pass  # (no card reaches it: shown as not reported)

    def _show_reported(self, final=False):
        """The encoding, AES67 and preferred leader the device reports, in their controls
        (unless changed here), each marked "Not reported" while unknown."""
        d = self.device
        if d.get("encoding") and "encoding" not in self.touched:
            self.encoding.blockSignals(True)
            self.encoding.setCurrentIndex(max(0, self.encoding.findData(d["encoding"])))
            self.encoding.blockSignals(False)
        for key, box, field in (("leader", self.leader, "preferred_leader"),
                                ("aes67", self.aes67, "aes67")):
            if d.get(field) is not None and key not in self.touched:
                box.blockSignals(True)
                box.setChecked(bool(d[field]))
                box.blockSignals(False)
        waiting = "Asking the device…" if not final else "Not reported by the device."
        clock = (d.get("dante_status") or {}).get("clock") or {}
        if clock:
            parts = [("Clock %s" % clock["role"]) if clock.get("role") else "Clock",
                     "synchronized" if clock.get("synchronized") else
                     "not synchronized (%s)" % (clock.get("servo_state") or "unknown")]
            if clock.get("source"):
                parts.append("source: %s" % clock["source"])
            self.clock_note.setText(", ".join(parts) + ".")
        else:
            self.clock_note.setText(waiting)
        aes67 = (d.get("dante_status") or {}).get("aes67")
        if aes67:
            pending = aes67["configured"] != aes67["current"]
            self.aes67_note.setText("Now %s%s. Takes effect after a reboot." % (
                "on" if aes67["current"] else "off",
                (", %s after a reboot" % ("on" if aes67["configured"] else "off"))
                if pending else ""))
        elif d.get("aes67") is None:
            self.aes67_note.setText(waiting + " Takes effect after a reboot.")
        self.encoding.setToolTip("" if d.get("encoding") else waiting)

    def _read(self):
        try:
            values = self.settings.read()
        except (DS.SettingsError, OSError) as err:
            values = {"error": str(err)}
        self.results.read_done.emit(values)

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

    def _reset_name(self):
        self._rename(reset=True)

    def _rename_tx(self):
        self._rename_channels("tx")

    def _rename_rx(self):
        self._rename_channels("rx")

    def _reset_tx(self):
        self._reset_channels("tx")

    def _reset_rx(self):
        self._reset_channels("rx")

    def stop(self):
        """Stop reading the device's status (the panel is no longer shown)."""
        if getattr(self, "poll", None) is not None:
            self.poll.stop()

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
        clock = (self.device.get("dante_status") or {}).get("clock")
        profile = dantestatus.clock_profile(clock)
        self._send("%s preferred leader on %s" % ("Set" if on else "Clear", self._name()),
                   lambda: self.settings.set_preferred_leader(on, profile))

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
