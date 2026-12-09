"""Wireless Monitor (#68): every receiver's channels at once, as Shure Wireless Workbench's
Monitor view, in this app's style. The same page is the Wireless page and the Network Tools →
Wireless Monitor window.

Each receiver: a heading (its name, model and address, in capitals as a section heading),
then its channel strips (wirelessview.WirelessPage, without its own panel), the strip edge
in the color of a channel's problem. Below: the receivers online, Identify All Devices, and
the changes row (Allow changes, what was sent, Undo Last Send). The receivers are read every
second while the page is shown."""

import threading

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import (QCheckBox, QHBoxLayout, QLabel, QMessageBox, QPushButton,
                               QScrollArea, QVBoxLayout, QWidget)

from .. import wireless
from . import theme
from .widgets import EmptyState, LabelFlash
from .wirelessview import WirelessPage


class _Bridge(QObject):
    reading = Signal(object)  # (device id, reading)
    sent = Signal(object)  # (device id, label, value, value before, error or "")


def heading(text):
    """A section heading as the design language has it: capitals, muted, 600 weight."""
    label = QLabel(text.upper())
    label.setStyleSheet("color: %s; font-weight: 600;" % theme.colors(
        theme.is_dark())["muted"].name())
    return label


class MonitorPage(QWidget):
    """Every wireless receiver on the network, its channels as strips."""

    def __init__(self):
        super().__init__()
        self.receivers = []  # [(device id, name, ip, reading)]
        self.pages = {}  # device id -> WirelessPage
        self.lives = []
        self.allow = False
        self.last_sent = {}  # device id -> {label: value before}
        self.bridge = _Bridge()
        self.bridge.reading.connect(self._reading)
        self.bridge.sent.connect(self._sent)
        self.flash = LabelFlash(lambda: theme.colors(theme.is_dark())["info"], self)
        box = QVBoxLayout(self)
        box.setContentsMargins(14, 10, 14, 10)
        box.setSpacing(8)
        self.empty = EmptyState("No wireless receivers", "Shure ULX-D, QLX-D, SLX-D and "
                                "Axient Digital, and Sennheiser EW-DX receivers show here "
                                "after a scan finds them.")
        box.addWidget(self.empty, 1)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QScrollArea.NoFrame)
        box.addWidget(self.scroll, 1)
        bar = QHBoxLayout()
        bar.setSpacing(12)
        self.online = QLabel()
        bar.addWidget(self.online)
        self.identify_all = QPushButton("Identify All Devices")
        self.identify_all.setToolTip("Flash every receiver's front panel")
        self.identify_all.clicked.connect(self._identify_all)
        bar.addWidget(self.identify_all)
        bar.addStretch(1)
        self.note = QLabel("Changes are sent at once")
        self.note.setObjectName("emptyDetail")
        bar.addWidget(self.note)
        self.undo = QPushButton("Undo Last Send")
        self.undo.setToolTip("Send the value from before the last change")
        self.undo.clicked.connect(self._undo)
        self.undo.hide()
        bar.addWidget(self.undo)
        self.allow_box = QCheckBox("Allow changes")
        self.allow_box.setToolTip("Mute, gain, name and frequency become usable; each change "
                                  "is sent to the receiver as you make it")
        self.allow_box.toggled.connect(self._allow)
        bar.addWidget(self.allow_box)
        box.addLayout(bar)
        self.set_receivers([])

    # --- the receivers ------------------------------------------------------------------------

    def set_receivers(self, receivers):
        """The receivers of a new map: [(device id, name, ip, reading)]."""
        same = [r[0] for r in receivers] == [r[0] for r in self.receivers]
        self.receivers = list(receivers)
        if same and self.pages:
            for device_id, _name, _ip, reading in receivers:
                self.pages[device_id].refresh(reading)
            self._marks()
            return
        body = QWidget()
        lay = QVBoxLayout(body)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        self.pages = {}
        headings = {}
        for device_id, name, ip, reading in receivers:
            headings[device_id] = [heading("  ·  ".join(
                x for x in (name, reading.get("model"), ip) if x))]
            lay.addWidget(headings[device_id][0])
            page = WirelessPage(reading, editable=self.allow, panel=False)
            page.changed.connect(lambda label, value, device_id=device_id: self._send(
                device_id, label, value))
            self.pages[device_id] = page
            lay.addWidget(page)
            lay.addSpacing(8)
        lay.addStretch(1)
        self.scroll.setWidget(body)
        self.flash.set(headings)  # (a receiver just found: its heading flashes)
        self.empty.setVisible(not receivers)
        self.scroll.setVisible(bool(receivers))
        self.identify_all.setEnabled(bool(receivers) and self.allow)
        self._marks()
        if self.isVisible():
            self._start()

    def _marks(self):
        """The receivers online, and each strip's edge in the color of its problem."""
        online = sum(1 for r in self.receivers if r[3].get("channels"))
        self.online.setText("%d receiver%s online" % (online, "" if online == 1 else "s"))
        for device_id, name, _ip, reading in self.receivers:
            page = self.pages.get(device_id)
            if page is None:
                continue
            worst = {}
            for severity, text in wireless.problems(name, reading):
                for c in reading.get("channels") or []:
                    if (c.get("name") or "channel %d" % c["index"]) in text:
                        if worst.get(c["index"]) != "error":
                            worst[c["index"]] = severity
            page.set_marks(worst)

    # --- live readings while shown --------------------------------------------------------------

    def showEvent(self, event):
        super().showEvent(event)
        self._start()

    def hideEvent(self, event):
        super().hideEvent(event)
        self._stop()

    def _start(self):
        self._stop()
        for device_id, _name, ip, reading in self.receivers:
            if not ip:
                continue
            live = wireless.Live(ip, reading.get("system") or "shure",
                                 lambda r, device_id=device_id: self.bridge.reading.emit(
                                     (device_id, r)), every=1.0)
            live.start()
            self.lives.append(live)

    def _stop(self):
        for live in self.lives:
            live.stop()
        self.lives = []

    def _reading(self, item):
        device_id, reading = item
        for n, (rid, name, ip, _old) in enumerate(self.receivers):
            if rid == device_id:
                self.receivers[n] = (rid, name, ip, reading)
                page = self.pages.get(device_id)
                if page is not None:
                    page.refresh(reading)
        self._marks()

    # --- changes ------------------------------------------------------------------------------

    def _allow(self, on):
        self.allow = on
        for page in self.pages.values():
            page.set_editable(on)
        self.identify_all.setEnabled(bool(self.receivers) and on)

    def _receiver(self, device_id):
        return next((r for r in self.receivers if r[0] == device_id), None)

    def _send(self, device_id, label, value, ask=True):
        found = self._receiver(device_id)
        if found is None:
            return
        _rid, name, ip, reading = found
        before = wireless.values(reading).get(label, "")
        if ask and label.endswith(" Frequency") and QMessageBox.question(
                self, "Send Change", "%s %s: %s → %s\n\nThis changes what the transmitter "
                "must be on: a wrong frequency can drop the mic. Send it?" % (
                    name, label, before or "?", value),
                QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel) != QMessageBox.Yes:
            self.pages[device_id].show_value(label, before)
            return
        self._note("Sending %s %s…" % (name, label), None)
        system = reading.get("system") or "shure"

        def run():
            try:
                wireless.send(ip, system, label, value)
                error = ""
            except (wireless.WirelessError, ValueError) as err:
                error = str(err)
            self.bridge.sent.emit((device_id, label, value, before, error))
        threading.Thread(target=run, daemon=True).start()

    def _sent(self, result):
        device_id, label, value, before, error = result
        found = self._receiver(device_id)
        name = found[1] if found else ""
        if error:
            self._note("Not sent: %s %s: %s" % (name, label, error), "error")
            if before and device_id in self.pages:
                self.pages[device_id].show_value(label, before)
        else:
            self._note("Sent: %s %s" % (name, label if label == "Identify" else
                                        "%s: %s → %s" % (label, before or "?", value)), "ok")
            if before and label != "Identify":
                self.last_sent = {device_id: {label: before}}
        self.undo.setVisible(bool(self.last_sent))

    def _undo(self):
        for device_id, changes in self.last_sent.items():
            for label, value in changes.items():
                if device_id in self.pages:
                    self.pages[device_id].show_value(label, value)
                self._send(device_id, label, value, ask=False)
        self.last_sent = {}
        self.undo.hide()

    def _identify_all(self):
        for device_id, *_ in self.receivers:
            self._send(device_id, "Identify", "On")

    def _note(self, text, key):
        self.note.setText(text)
        self.note.setStyleSheet("color: %s;" % theme.colors(theme.is_dark())[key].name()
                                if key else "")


class MonitorWindow(QWidget):
    """Network Tools → Wireless Monitor: the same page in a window of its own (beside the
    map, or on another screen at FOH)."""

    def __init__(self):
        super().__init__(None, Qt.Window)
        self.setWindowTitle("Wireless Monitor")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.page = MonitorPage()
        lay.addWidget(self.page)
        self.resize(1200, 760)
