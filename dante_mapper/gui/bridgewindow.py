"""The Dante ↔ Milan bridge's window (View → Dante ↔ Milan Bridge, with Beta on): what it's set
to bridge, its channels, what it's waiting on, and what it will announce on each side.

Groundwork: Start stays off until the parts still to come are built (the checklist says which).
"""

import html
import json

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QComboBox, QDialog, QFormLayout, QHBoxLayout, QHeaderView,
                               QLabel, QLineEdit, QPushButton, QSpinBox, QTableWidget,
                               QTableWidgetItem, QTabWidget, QTextBrowser, QVBoxLayout, QWidget)

from .. import bridge as B
from ..bridge import aes67, milan
from . import theme

# Each readiness state's mark in the checklist, and the colour (theme.STATUS) it's drawn in.
MARKS = {"ok": ("●", "ok"), "warning": ("●", "warning"), "blocked": ("✕", "error"),
         "todo": ("○", "other")}


class BridgeWindow(QDialog):
    """The bridge's window: its settings on the left; readiness, channels and what it will
    announce in tabs on the right; Start (off until it's ready) at the bottom."""

    changed = Signal(dict)  # the settings, to keep

    def __init__(self, parent=None):
        """Build the window; show_config() and set_network() fill it."""
        super().__init__(parent, Qt.Window)
        self.setWindowTitle("Dante ↔ Milan Bridge (Beta)")
        self.resize(820, 600)
        self.model = None
        self.allow_changes = False
        # Placeholders until set_network() says this computer's real address.
        self.computer = {"ip": "192.168.10.99", "mac": "02:00:00:00:00:01"}
        intro = QLabel("Connects Dante and Milan / AVB devices through this computer: Dante "
                       "devices in AES67 mode on one side, Milan streams on the other. "
                       "<b>Groundwork:</b> the settings, the checks and the packets are here; "
                       "the audio engine is still to come.")
        intro.setWordWrap(True)
        self.name = QLineEdit()
        self.rate = QComboBox()
        for rate in B.config.RATES:
            self.rate.addItem("%g kHz" % (rate / 1000), rate)
        self.to_milan, self.to_dante = QSpinBox(), QSpinBox()
        for box in (self.to_milan, self.to_dante):
            box.setRange(0, B.config.MAX_CHANNELS)
            box.setSingleStep(B.config.CHANNELS_PER_STREAM)
            box.setSuffix(" channels")
        self.multicast = QLineEdit()
        self.name.setToolTip("The name the bridge shows as on both networks: in Dante "
                             "Controller and in Milan / AVB controllers")
        self.rate.setToolTip("The sample rate both sides run at; every bridged device must use "
                             "it too")
        self.to_milan.setToolTip("How many Dante channels to pass to Milan, in streams of %d "
                                 "(up to %d)" % (B.config.CHANNELS_PER_STREAM,
                                                 B.config.MAX_CHANNELS))
        self.to_dante.setToolTip("How many Milan channels to pass to Dante, in streams of %d "
                                 "(up to %d)" % (B.config.CHANNELS_PER_STREAM,
                                                 B.config.MAX_CHANNELS))
        self.multicast.setToolTip("The multicast address of the first AES67 stream sent to "
                                  "Dante (in 239.69.x.x, Dante's AES67 range); each further "
                                  "stream takes the next address")
        form = QFormLayout()
        form.addRow("Bridge name", self.name)
        form.addRow("Sample rate", self.rate)
        form.addRow("Dante → Milan", self.to_milan)
        form.addRow("Milan → Dante", self.to_dante)
        form.addRow("AES67 multicast", self.multicast)
        for widget in (self.name, self.multicast):
            widget.editingFinished.connect(self._edited)
        for box in (self.to_milan, self.to_dante):
            box.valueChanged.connect(self._edited)
        self.rate.currentIndexChanged.connect(self._edited)
        self.checklist = QTextBrowser()
        self.checklist.setToolTip("What the bridge needs before it can start. ● green: ready; "
                                  "● amber: worth a look; ✕ red: to put right; ○ grey: still "
                                  "to be built")
        self.channels = QTableWidget(0, 3)
        self.channels.setHorizontalHeaderLabels(["Channel", "From", "To"])
        for column, tip in enumerate((
                "Which way the channel goes, and its number on the bridge",
                "Where its audio comes from: a Dante (AES67) or Milan stream's channel",
                "Where it goes: a Milan or Dante (AES67) stream's channel")):
            self.channels.horizontalHeaderItem(column).setToolTip(tip)
        self.channels.verticalHeader().hide()
        self.channels.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.channels.setEditTriggers(QTableWidget.NoEditTriggers)
        self.announce = QTextBrowser()
        self.announce.setToolTip("What the bridge will tell each network about itself: SDP "
                                 "stream descriptions over SAP for Dante, an AVB entity for "
                                 "Milan")
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.addTab(self.checklist, "Readiness")
        self.tabs.addTab(self.channels, "Channels")
        self.tabs.addTab(self.announce, "What It Announces")
        for index, tip in enumerate(("What the bridge needs before it can start",
                                     "Every channel the bridge carries, each way",
                                     "The stream descriptions it will send each network")):
            self.tabs.setTabToolTip(index, tip)
        self.start = QPushButton("Start Bridge")
        self.start.setEnabled(False)
        self.start.setToolTip("Start bridging (off until everything in Readiness is ready)")
        self.start.clicked.connect(self._start)
        self.status = QLabel()
        self.status.setWordWrap(True)
        close = QPushButton("Close")
        close.setToolTip("Close this window; the bridge's settings are kept")
        close.clicked.connect(self.close)
        bottom = QHBoxLayout()
        bottom.addWidget(self.status, 1)
        bottom.addWidget(self.start)
        bottom.addWidget(close)
        left = QWidget()
        left_box = QVBoxLayout(left)
        left_box.setContentsMargins(0, 0, 0, 0)
        left_box.addLayout(form)
        left_box.addStretch(1)
        left.setFixedWidth(300)
        body = QHBoxLayout()
        body.addWidget(left)
        body.addWidget(self.tabs, 1)
        box = QVBoxLayout(self)
        box.addWidget(intro)
        box.addLayout(body, 1)
        box.addLayout(bottom)
        self.bridge = B.Bridge()

    # --- filling -----------------------------------------------------------------------------

    def show_config(self, config):
        """Show these bridge settings (a dict, as kept) without counting it as an edit."""
        self.bridge = B.Bridge(config)
        c = self.bridge.config
        for widget in (self.name, self.rate, self.to_milan, self.to_dante, self.multicast):
            widget.blockSignals(True)
        self.name.setText(c.name)
        self.rate.setCurrentIndex(max(0, self.rate.findData(c.rate)))
        self.to_milan.setValue(c.to_milan)
        self.to_dante.setValue(c.to_dante)
        self.multicast.setText(c.multicast)
        for widget in (self.name, self.rate, self.to_milan, self.to_dante, self.multicast):
            widget.blockSignals(False)
        self.refresh()

    def set_network(self, model, allow_changes, computer=None):
        """Check against this scan; allow_changes is whether Beta lets the app change devices,
        and computer this computer's {"ip", "mac"}."""
        self.model = model
        self.allow_changes = allow_changes
        if computer:
            self.computer.update({k: v for k, v in computer.items() if v})
        self.refresh()

    def config(self):
        """The settings as they are in the window, as a BridgeConfig."""
        return B.BridgeConfig(name=self.name.text(), rate=self.rate.currentData(),
                              to_milan=self.to_milan.value(), to_dante=self.to_dante.value(),
                              multicast=self.multicast.text())

    def _edited(self, *_args):
        """A setting changed: rebuild the bridge from the window, pass it on to keep, and
        recheck."""
        self.bridge = B.Bridge(self.config())
        self.changed.emit(self.bridge.config.to_dict())
        self.refresh()

    def refresh(self):
        """Recheck readiness and refill every tab, the status line and Start."""
        results = self.bridge.check(self.model, self.allow_changes)
        self.results = results
        rows = []
        for c in results:
            mark, color_key = MARKS[c["state"]]
            color = theme.STATUS[color_key]
            rows.append("<tr><td valign=top style='color:%s; padding-right:8px'>%s</td>"
                        "<td><b>%s</b><br><span style='color:%s'>%s</span></td></tr>" % (
                            color, mark, html.escape(c["title"]),
                            theme.STATUS["other"], html.escape(c["detail"])))
        todo = sum(1 for c in results if c["state"] == "todo")
        blocked = sum(1 for c in results if c["state"] == "blocked")
        self.checklist.setHtml("<table cellpadding=4>%s</table>" % "".join(rows))
        self.status.setText(
            "%d to put right, %d still to be built" % (blocked, todo) if blocked else
            "Still to be built: %d parts (see the checklist)" % todo if todo else "Ready")
        self.start.setEnabled(B.readiness.can_start(results))
        self.start.setToolTip("; ".join(c["title"] for c in B.readiness.blocking(results)) or
                              "Start bridging")
        # Channels.
        cmap = self.bridge.config.channel_map()
        self.channels.setRowCount(len(cmap))
        for row, (direction, n, source, target) in enumerate(cmap):
            way = "Dante → Milan" if direction == "to_milan" else "Milan → Dante"
            label = "%s %d" % (way, n)
            for col, text in enumerate((label, source, target)):
                self.channels.setItem(row, col, QTableWidgetItem(text))
        # What it will announce.
        c = self.bridge.config
        leader = self._ptp_clock()
        parts = ["<h3>To Dante: AES67 streams, announced over SAP</h3>"]
        for stream in c.streams("to_dante"):
            text = aes67.sdp(stream["name"], self.computer["ip"], stream["multicast"] or
                             "239.69.0.1", c.port, c.rate, stream["channels"], leader)
            parts.append("<pre>%s</pre>" % html.escape(text))
        if not c.to_dante:
            parts.append("<p>None (no channels Milan → Dante).</p>")
        entity = milan.entity_model(c, self.computer["mac"])
        parts.append("<h3>To Milan: an AVB entity</h3><pre>%s</pre>" % html.escape(
            json.dumps(entity, indent=1)))
        self.announce.setHtml("".join(parts))

    def _ptp_clock(self):
        """The Dante PTP leader's clock identity, for the SDP's reference clock."""
        leaders = ((self.model or {}).get("clock") or {}).get("leaders") or []
        mac = (leaders[0].get("grandmaster") or leaders[0].get("mac")) if leaders else None
        if not mac:
            return "00-00-00-FF-FE-00-00-00"
        # A MAC becomes an EUI-64 clock identity with FF-FE in the middle.
        raw = mac.replace(":", "").replace("-", "")
        eui = raw[:6] + "fffe" + raw[6:] if len(raw) == 12 else raw
        return "-".join(eui[i:i + 2] for i in range(0, 16, 2)).upper()

    def _start(self):
        """Start the bridge, or say why it can't yet."""
        try:
            self.bridge.start(self.model, self.allow_changes)
        except B.BridgeNotReady as err:
            self.status.setText("Can't start yet: %s" % err)
