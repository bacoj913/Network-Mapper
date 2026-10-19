"""The Switches tab: one switch at a time, in four parts (a segmented control picks one):

    Ports       VLANs tagged and untagged, access or trunk, LAG, PoE, errors, what's plugged in,
                and the front panel
    Statistics  each port's unicast, multicast and broadcast packets in and out, discards and
                errors (counted since the switch started)
    VLANs       member ports, IGMP snooping and querier
    Health      CPU, uptime, temperatures, fans, SFP optics' light, voltages

Read-only, like the rest of the app: it shows what the switch reported over SNMP."""

import re

from PySide6.QtCore import QEvent, QPoint, QRectF, QSortFilterProxyModel, Qt, Signal
from PySide6.QtGui import (QColor, QFont, QFontMetrics, QPainter, QPen, QStandardItem,
                           QStandardItemModel)
from PySide6.QtWidgets import (QAbstractItemView, QAbstractScrollArea, QComboBox, QFrame,
                               QHBoxLayout, QLabel, QScrollArea, QVBoxLayout, QWidget)

from .. import layout as L, topology
from . import theme
from .widgets import EmptyState, Segmented, empty_model

PORT_COLUMNS = ["Port", "Connected to", "Link", "Mode", "Native", "Tagged", "LAG", "PoE",
                "Cable", "Flow ctl", "Errors", "Drops"]
# Columns: what's not worth a column of its own shows only when it's unusual (half duplex,
# flow control on), and a column nothing on this switch fills is hidden.
POE_TEXT = {"delivering power": "On", "searching": "Searching", "disabled": "Off",
            "fault": "Fault", "test": "Test"}
VLAN_COLUMNS = ["VLAN", "Name", "Untagged ports", "Tagged ports", "IGMP snooping", "Querier"]
STAT_COLUMNS = ["Port", "Connected to", "Unicast in / out", "Multicast in / out",
                "Broadcast in / out", "Broadcast", "Discards", "Errors"]
HEALTH_COLUMNS = ["Sensor", "Kind", "Reading", "State"]
SECTIONS = (("Ports", "Every port: link, VLANs, PoE, cable, errors, and the front panel"),
            ("Statistics", "Each port's packets by kind, discards and errors (since the switch "
                           "started)"),
            ("VLANs", "Every VLAN: its ports, IGMP snooping and querier"),
            ("Health", "CPU, uptime, temperatures, fans and SFP optics"))
SENSOR_KIND_TEXT = {"temperature": "Temperature", "fan": "Fan", "optic_rx": "SFP received",
                    "optic_tx": "SFP sent", "voltage": "Voltage", "current": "Current",
                    "power": "Power", "other": "Other"}
BROADCAST_SHARE = 0.01  # a port taking in more broadcast than this, of all it takes in

# The hover text on each table's column headers.
PORT_TIPS = {
    "Port": "The port's name on the switch. A coloured dot: a problem with it in Errors",
    "Connected to": "The devices, or other switches (↔), found plugged into this port",
    "Link": "The port's speed when linked (amber: slower than 1 Gb/s or half duplex, too slow "
            "for much audio), else Down or Disabled",
    "Mode": "Access: one VLAN, untagged. Trunk (blue): several VLANs, tagged. LAG: ports "
            "bundled together as one link",
    "Native": "The untagged VLAN: the one a device without VLAN settings is on",
    "Tagged": "The VLANs the port also carries tagged (802.1Q), usually to another switch",
    "LAG": "Link aggregation: the bundle this port belongs to, or a bundle's member ports",
    "PoE": "Power over Ethernet: On (powering a device), Off, Searching (nothing drawing "
           "power), or Fault",
    "Cable": "The cable tester's last result (Settings → Beta). Amber: open, short, or over "
             "90 m (Ethernet's limit is 100 m)",
    "Flow ctl": "Flow control (pause frames), shown only when on. Usually best off for Dante "
                "and AVB, as pauses delay audio",
    "Errors": "Packets received damaged, since the switch started. Red: any at all, often a "
              "bad cable or connector",
    "Drops": "Packets the switch threw away going out this port, since it started. Amber: "
             "any at all, often more traffic than the link can carry",
}
VLAN_TIPS = {
    "VLAN": "The VLAN's number (VID)",
    "Name": "The VLAN's name, as set in the switch",
    "Untagged ports": "Ports where this VLAN is the native one, sent without a tag",
    "Tagged ports": "Ports that carry this VLAN with an 802.1Q tag, usually links to other "
                    "switches",
    "IGMP snooping": "Whether the switch sends multicast (most Dante and AES67 audio) only to "
                     "the ports that asked for it. Fast leave: stops at once when a port leaves",
    "Querier": "The device asking who wants which multicast. Red: snooping is on but there's "
               "no querier, so multicast audio can stop after a few minutes",
}
STAT_TIPS = {
    "Port": "The port's name on the switch",
    "Connected to": "The devices, or other switches (↔), found plugged into this port",
    "Unicast in / out": "Packets to a single device, received / sent (k = thousand, M = million, "
                        "G = billion)",
    "Multicast in / out": "Packets to a group of devices, received / sent: most Dante and AVB "
                          "audio and clock (PTP)",
    "Broadcast in / out": "Packets to every device, received / sent (k = thousand, "
                          "M = million, G = billion)",
    "Broadcast": "Broadcast as a share of all packets received. Amber: over 1%, which may mean "
                 "a network loop or a chatty device",
    "Discards": "Packets thrown away in or out, usually because the port was too busy. Amber: "
                "any at all",
    "Errors": "Damaged packets received plus packets that failed to send. Red: any at all, "
              "often a bad cable",
}
HEALTH_TIPS = {
    "Sensor": "The sensor's name, as the switch reports it",
    "Kind": "What it measures. SFP received / sent: the light a fibre module takes in / gives "
            "out",
    "Reading": "Its value: °C for temperatures, RPM for fans, dBm for light (0 dBm = 1 mW; more "
               "negative is weaker), V, A or W",
    "State": "OK, or what's wrong: Fault (red), Hot (over %d °C), Stopped fan, or Weak light "
             "(under %g dBm, near the end of the fibre's reach)"
             % (topology.HOT_C, topology.WEAK_RX_DBM),
}


def count_text(n):
    """A counter, short: 950, 12.4 k, 3.1 M, 2.0 G."""
    if n is None:
        return ""
    for size, unit in ((1e9, "G"), (1e6, "M"), (1e3, "k")):
        if n >= size:
            return "%.1f %s" % (n / size, unit)
    return str(n)


def vlan_list(vids):
    """[10, 11, 12, 20] -> "10-12, 20"."""
    vids = sorted(int(v) for v in vids)
    out = []
    for v in vids:
        if out and out[-1][1] == v - 1:
            out[-1][1] = v
        else:
            out.append([v, v])
    return ", ".join(str(a) if a == b else "%d-%d" % (a, b) for a, b in out)


def port_list(switch, indexes):
    """ifIndexes as port names, runs shortened: "Gi1/0/1-7, Gi1/0/9"."""
    runs = []
    for index in sorted(int(i) for i in indexes):
        name = switch["ports"].get(str(index), {}).get("name") or str(index)
        if runs and runs[-1][-1][0] == index - 1:
            runs[-1].append((index, name))
        else:
            runs.append([(index, name)])
    out = []
    for run in runs:
        first, last = run[0][1], run[-1][1]
        if len(run) == 1:
            out.append(first)
        else:
            tail = re.search(r"(\d+)$", last)
            out.append("%s-%s" % (first, tail.group(1) if tail else last))
    return ", ".join(out)


SORT_ROLE = Qt.UserRole + 1  # what a cell sorts by (a number, or its text in lower case)
PORT_ROLE = Qt.UserRole + 2  # a ports row's ifIndex


def _header_tips(model, columns, tips):
    """Give each column header in a table its hover explanation."""
    for column, name in enumerate(columns):
        if tips.get(name):
            model.setHeaderData(column, Qt.Horizontal, tips[name], Qt.ToolTipRole)


class _Item(QStandardItem):
    """A table cell that sorts by a key (port number, count) rather than its text."""

    def __init__(self, text, key=None):
        """A cell showing text, sorting by key (its text, ignoring case, if none)."""
        super().__init__(text)
        self.setData(key if key is not None else text.lower(), SORT_ROLE)
        if len(text) > 12:
            self.setToolTip(text)  # the whole text, for when the column is too narrow


class SwitchesPage(QWidget):
    """The Switches tab: a switch picker, the Ports / Statistics / VLANs / Health control,
    a one-line summary of the switch, and the part picked."""

    deviceActivated = Signal(str)  # double-click on a port with a device on it
    deviceMenu = Signal(str, QPoint)  # right-click on a port with a device on it

    def __init__(self, table_factory):
        """Build the page; table_factory(model) makes each table, styled like the app's others."""
        super().__init__()
        self.model = None
        self.colors = None
        self.picked_port = None  # (switch id, ifIndex) picked out, kept across scans
        box = QVBoxLayout(self)
        box.setContentsMargins(8, 8, 8, 8)
        top = QHBoxLayout()
        self.picker_label = QLabel("Switch")
        top.addWidget(self.picker_label)
        self.picker = QComboBox()
        self.picker.setMinimumContentsLength(24)
        self.picker.setToolTip("The switch to show. With a redundant network, each switch's "
                               "network (primary or secondary) is in brackets")
        self.picker.currentIndexChanged.connect(self._picked)
        top.addWidget(self.picker)
        top.addSpacing(10)
        self.sections = Segmented(SECTIONS)
        self.sections.changed.connect(self.show_section)
        top.addWidget(self.sections)
        top.addSpacing(10)
        top.addStretch(1)
        box.addLayout(top)
        self.summary = QLabel()  # the switch: model, firmware, address, uptime, … (own line)
        self.summary.setTextFormat(Qt.RichText)
        self.summary.setWordWrap(True)
        self.summary.setToolTip("The switch: make and model, firmware, address, location, time "
                                "since it started, IGMP and PoE power used of its budget")
        box.addWidget(self.summary)

        self.ports_model = QStandardItemModel()
        proxy = QSortFilterProxyModel()
        proxy.setSortRole(SORT_ROLE)
        proxy.setSourceModel(self.ports_model)
        self.ports_table = table_factory(proxy)
        self.ports_table.doubleClicked.connect(self._port_double_clicked)
        self.ports_table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.ports_table.customContextMenuRequested.connect(self._port_menu)
        self.vlans_model = QStandardItemModel()
        proxy = QSortFilterProxyModel()
        proxy.setSortRole(SORT_ROLE)
        proxy.setSourceModel(self.vlans_model)
        self.vlans_table = table_factory(proxy)
        self.vlans_table.setWordWrap(True)
        self.vlans_table.setSelectionMode(QAbstractItemView.NoSelection)
        self.vlans_table.verticalHeader().setSectionResizeMode(
            self.vlans_table.verticalHeader().ResizeMode.ResizeToContents)

        self.stats_model = QStandardItemModel()
        proxy = QSortFilterProxyModel()
        proxy.setSortRole(SORT_ROLE)
        proxy.setSourceModel(self.stats_model)
        self.stats_table = table_factory(proxy)
        self.stats_table.doubleClicked.connect(self._port_double_clicked)
        self.health_model = QStandardItemModel()
        proxy = QSortFilterProxyModel()
        proxy.setSortRole(SORT_ROLE)
        proxy.setSourceModel(self.health_model)
        self.health_table = table_factory(proxy)
        self.health_table.setSelectionMode(QAbstractItemView.NoSelection)

        # Each table is as big as its rows and columns, no bigger: the page scrolls instead.
        # One part shown at a time (the segmented control).
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        self.parts = {}
        self.faceplate = Faceplate()  # the ports as they look on the front of the switch
        self.faceplate.portClicked.connect(self.select_port)
        self.stats_note = QLabel()
        self.stats_note.setObjectName("emptyDetail")
        self.stats_note.setWordWrap(True)
        self.health_note = QLabel()
        self.health_note.setTextFormat(Qt.RichText)
        self.health_note.setWordWrap(True)
        for name, widgets in (
                ("Ports", [self.ports_table, QLabel("<b>Front panel</b>"), self.faceplate]),
                ("Statistics", [self.stats_note, self.stats_table]),
                ("VLANs", [self.vlans_table]),
                ("Health", [self.health_note, self.health_table])):
            part = QWidget()
            part_lay = QVBoxLayout(part)
            part_lay.setContentsMargins(0, 0, 0, 0)
            for widget in widgets:
                if isinstance(widget, QAbstractItemView):
                    widget.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
                    widget.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
                    widget.setSizeAdjustPolicy(QAbstractScrollArea.AdjustIgnored)
                part_lay.addWidget(widget)
                part_lay.addSpacing(8)
            lay.addWidget(part)
            self.parts[name] = part
        lay.addStretch(1)
        self.section = "Ports"
        self.scroll = QScrollArea()
        self.scroll.setWidget(page)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.viewport().installEventFilter(self)
        box.addWidget(self.scroll, 1)
        self.empty = EmptyState(
            "No managed switches found",
            "Switches are found on their own when SNMP (v2c, read-only) is on in them: the "
            "read password is in Settings → Switches. Their ports, statistics, VLANs and "
            "health then show here. Switches that can't be read still show on the map.")
        box.addWidget(self.empty, 1)
        self.show_section(0)

    # -----------------------------------------------------------------------------------

    def show_model(self, model, colors):
        """Show a new scan: refill the switch list (keeping the one picked) and its tables."""
        self.model = model
        self.colors = colors
        current = self.picker.currentData()
        self.picker.blockSignals(True)
        self.picker.clear()
        redundant = any(s.get("network") == "secondary" for s in model["switches"])
        for sw in sorted(model["switches"], key=lambda s: (s.get("network") == "secondary",
                                                           s["name"].lower())):
            self.picker.addItem(sw["name"] + ("  (%s)" % sw["network"] if redundant and
                                              sw.get("network") else ""), sw["id"])
        index = self.picker.findData(current)
        self.picker.setCurrentIndex(index if index >= 0 else 0)
        self.picker.blockSignals(False)
        self.empty.setVisible(not model["switches"])
        for widget in (self.scroll, self.picker, self.summary, self.picker_label,
                       self.sections):
            widget.setVisible(bool(model["switches"]))
        self._picked()

    def show_section(self, which):
        """Ports, Statistics, VLANs or Health (by name or index)."""
        name = SECTIONS[which][0] if isinstance(which, int) else which
        self.section = name
        self.sections.buttons[[n for n, _ in SECTIONS].index(name)].setChecked(True)
        for key, part in self.parts.items():
            part.setVisible(key == name)
        if self.model:
            self._fit()

    def show_switch(self, switch_id):
        """Pick the switch with this id, if it's in the list."""
        index = self.picker.findData(switch_id)
        if index >= 0:
            self.picker.setCurrentIndex(index)

    def current(self):
        """The switch picked (its dict from the scan), or None."""
        if not self.model:
            return None
        return next((s for s in self.model["switches"] if s["id"] == self.picker.currentData()),
                    None)

    def _picked(self, *_args):
        """Fill every part for the switch picked."""
        sw = self.current()
        # Emptying a model drops its headers too, so they (and their tips) go back each time.
        for model, columns, tips in ((self.ports_model, PORT_COLUMNS, PORT_TIPS),
                                     (self.vlans_model, VLAN_COLUMNS, VLAN_TIPS),
                                     (self.stats_model, STAT_COLUMNS, STAT_TIPS),
                                     (self.health_model, HEALTH_COLUMNS, HEALTH_TIPS)):
            empty_model(model)
            model.setHorizontalHeaderLabels(columns)
            _header_tips(model, columns, tips)
        if not sw:
            self.summary.setText("")
            return
        self.summary.setText(self._summary(sw))
        self._fill_ports(sw)
        self._fill_vlans(sw)
        self._fill_stats(sw)
        self._fill_health(sw)
        self.faceplate.show_switch(sw, self._connected(sw), self.colors)
        self._fit()
        # The same switch again (a new scan): the port you'd picked stays picked.
        if self.picked_port and self.picked_port[0] == sw["id"]:
            self.select_port(self.picked_port[1])
        else:
            self.picked_port = None

    def select_port(self, index):
        """A port picked (on the front panel, or by Show Its Switch Port): its row selected
        and in view, and the port picked out on the front panel."""
        index = str(index)
        sw = self.current()
        self.picked_port = (sw["id"], index) if sw else None
        if self.section != "Ports":
            self.show_section("Ports")
        model = self.ports_table.model()
        for row in range(model.rowCount()):
            if str(model.index(row, 0).data(PORT_ROLE)) == index:
                self.ports_table.selectRow(row)
                rect = self.ports_table.visualRect(model.index(row, 0))
                spot = self.ports_table.mapTo(self.scroll.widget(), rect.center())
                self.scroll.ensureVisible(spot.x(), spot.y(), 0, 80)
                break
        self.faceplate.select(index)

    def _summary(self, sw):
        """The line about the switch over its tables (rich text, in the quieter colour)."""
        info = sw.get("info") or {}
        muted = self.colors["muted"].name() if self.colors else "#888"
        parts = [x for x in (" ".join(y for y in (info.get("vendor"), info.get("model")) if y),
                             "firmware %s" % info["firmware"] if info.get("firmware") else "",
                             sw["ip"], info.get("location"),
                             "up %s" % info["uptime"] if info.get("uptime") else "") if x]
        igmp = sw.get("igmp")
        if igmp:
            parts.append("IGMP snooping %s, querier %s" % (
                "on" if igmp["snooping"] else "off", "on" if igmp["querier"] else "off"))
        poe = sw.get("poe")
        if poe and poe.get("power_w"):
            parts.append("PoE %d of %d W" % (poe.get("used_w") or 0, poe["power_w"]))
        if not sw.get("vlans"):
            parts.append("no VLAN table (the switch doesn't offer Q-BRIDGE-MIB over SNMP)")
        return "<span style='color:%s'>%s</span>" % (muted, "  ·  ".join(
            p.replace("&", "&amp;").replace("<", "&lt;") for p in parts))

    def _connected(self, sw):
        """ifIndex (text) -> [(name, device id or None)] plugged into each port."""
        out = {}
        names = {s["id"]: s["name"] for s in self.model["switches"]}
        for link in self.model["links"]:
            for end, other in ((link["a"], link["b"]), (link["b"], link["a"])):
                if end["switch"] == sw["id"]:
                    label = "↔ %s" % names.get(other["switch"], other["switch"])
                    if other.get("port"):
                        label += " %s" % other["port"]
                    out.setdefault(str(end["if"]), []).append((label, None))
        for d in self.model["devices"]:
            for a in d["attachments"]:
                if a["switch"] == sw["id"]:
                    out.setdefault(str(a["if"]), []).append((d["name"], d["id"]))
        return out

    def _fill_ports(self, sw):
        """Fill the Ports table: a row per port, coloured where something needs a look."""
        connected = self._connected(sw)
        ports = sw["ports"]
        # A port's worst problem in Errors, found by "<switch> <port>" in the problem's text.
        problems = {}
        for issue in self.model["issues"]:
            for index, port in ports.items():
                name = port.get("name")
                if name and re.search(re.escape("%s %s" % (sw["name"], name)) + r"(?![\w/])",
                                      issue["text"]):
                    problems.setdefault(index, issue["severity"])
        # Each LAG's ifIndex -> its member ports' ifIndexes.
        lags = {}
        for index, port in ports.items():
            if port.get("lag"):
                lags.setdefault(str(port["lag"]), []).append(index)
        for index, port in sorted(ports.items(), key=lambda kv: int(kv[0])):
            on = connected.get(index, [])
            if not on and not port.get("up") and index not in lags and not port.get("alias") \
                    and len(ports) > 64:
                continue  # big switches: leave out the empty ports that are down
            mode = port.get("mode")
            if index in lags:
                mode = "LAG"
            native = topology.native_vlan(port)
            status = "Disabled" if port.get("admin_up") is False else \
                "Up" if port.get("up") else "Down"
            link = status
            if status == "Up" and port.get("speed"):
                link = L.speed_text(port["speed"])
                if port.get("duplex") == "half":
                    link += " half"
            poe = port.get("poe") or {}
            poe_text = "" if not poe else ("Off" if not poe.get("enabled") else
                                           POE_TEXT.get(poe.get("status"), "On"))
            lag = ports.get(str(port["lag"]), {}).get("name", str(port["lag"])) \
                if port.get("lag") else ("members " + port_list(sw, lags[index])
                                         if index in lags else "")
            values = [
                _Item(port.get("name") or index, int(index)),
                _Item(", ".join(name for name, _ in on)),
                _Item(link, (port.get("speed") or 0) if status == "Up" else -1),
                _Item((mode or "").capitalize() if mode != "LAG" else "LAG"),
                _Item(str(native) if native else "", native or 0),
                _Item(vlan_list(port.get("tagged") or [])),
                _Item(lag),
                _Item(poe_text),
                _Item(topology.cable_text(port.get("cable")),
                      (port.get("cable") or {}).get("max_m") or 0),
                _Item(port["flow_control"] if (port.get("flow_control") or "off") != "off"
                      else ""),
                _Item(str(port["in_errors"]) if port.get("in_errors") else "",
                      port.get("in_errors") or 0),
                _Item(str(port["out_discards"]) if port.get("out_discards") else "",
                      port.get("out_discards") or 0),
            ]
            # The port's own name and description (what the switch calls it) on hover.
            values[0].setToolTip("  ·  ".join(x for x in (
                port.get("name"), port.get("ifname") if port.get("ifname") != port.get("name")
                else "", port.get("alias")) if x))
            values[0].setData(index, PORT_ROLE)
            device = next((i for _, i in on if i), None)
            for item in values:
                item.setData(device, Qt.UserRole)
            if status == "Down" or status == "Disabled":
                for item in values[2:]:
                    item.setForeground(self.colors["muted"] if self.colors else Qt.gray)
            if mode == "trunk":
                values[3].setForeground(QColor(theme.STATUS["info"]))
                values[3].setToolTip("Trunk: carries several VLANs, tagged")
            sev = problems.get(index)
            if sev:
                values[0].setIcon(_dot(theme.STATUS[sev]))
                tip = values[0].toolTip()
                values[0].setToolTip((tip + "\n" if tip else "") + "A %s about this port: see "
                                     "Errors" % {"error": "problem", "warning": "warning"}.get(
                                         sev, "note"))
            if port.get("in_errors"):
                values[10].setForeground(QColor(theme.STATUS["error"]))
                values[10].setToolTip("Damaged packets received since the switch started: "
                                      "check the cable and connectors")
            if port.get("out_discards"):
                values[11].setForeground(QColor(theme.STATUS["warning"]))
                values[11].setToolTip("Packets dropped going out since the switch started: "
                                      "often more traffic than the link can carry")
            cable = port.get("cable") or {}
            if cable.get("status") in ("open", "short") or (cable.get("max_m") or 0) > 90:
                values[8].setForeground(QColor(theme.STATUS["warning"]))
                values[8].setToolTip("A broken (open), shorted or over-long cable: Ethernet "
                                     "reaches 100 m at most")
            if status == "Up" and (port.get("duplex") == "half" or
                                   (port.get("speed") or 1000) < 1000):
                values[2].setForeground(QColor(theme.STATUS["warning"]))
                values[2].setToolTip("Slower than 1 Gb/s or half duplex: check the cable and "
                                     "both ends' settings")
            self.ports_model.appendRow(values)

    def _fill_vlans(self, sw):
        """Fill the VLANs table: a row per VLAN, with its ports and IGMP state."""
        for vid, vlan in sorted(sw.get("vlans", {}).items(), key=lambda kv: int(kv[0])):
            igmp = vlan.get("igmp") or {}
            if not igmp:
                snoop = querier = ""
            else:
                snoop = "On" if igmp.get("snooping") else "Off"
                if igmp.get("fast_leave"):
                    snoop += ", fast leave"
                state = igmp.get("querier_state")
                if state == "querier":
                    querier = "This switch (%s)" % (igmp.get("querier_address") or sw["ip"])
                elif igmp.get("last_querier"):
                    querier = "%s%s" % (igmp["last_querier"], "" if state != "non-querier"
                                        else " (this one standing by)")
                elif igmp.get("querier"):
                    querier = "Enabled, not querying"
                else:
                    querier = "None"
            untagged = vlan.get("untagged") or []
            tagged = vlan.get("tagged") or []
            values = [_Item(vid, int(vid)), _Item(vlan.get("name") or ""),
                      _Item(port_list(sw, untagged), len(untagged)),
                      _Item(port_list(sw, tagged), len(tagged)),
                      _Item(snoop), _Item(querier)]
            if igmp.get("snooping") and querier == "None":
                values[5].setForeground(QColor(theme.STATUS["error"]))
                values[5].setToolTip("Snooping with no querier: multicast audio can stop after "
                                     "a few minutes. Turn the querier on in one switch")
            self.vlans_model.appendRow(values)

    def _fill_stats(self, sw):
        """Fill the Statistics table, and the note over it, from each port's packet counters."""
        connected = self._connected(sw)
        counted = 0
        for index, port in sorted(sw["ports"].items(), key=lambda kv: int(kv[0])):
            st = port.get("stats")
            if not st:
                continue
            counted += 1
            on = connected.get(index, [])
            # Broadcast as a share of everything the port has taken in.
            ins = sum(st.get(k) or 0 for k in ("in_ucast", "in_mcast", "in_bcast"))
            share = (st.get("in_bcast") or 0) / ins if ins else 0
            discards = (st.get("in_discards") or 0) + (port.get("out_discards") or 0)
            errors = (port.get("in_errors") or 0) + (st.get("out_errors") or 0)
            values = [_Item(port.get("name") or index, int(index)),
                      _Item(", ".join(name for name, _ in on))]
            for kind in ("ucast", "mcast", "bcast"):
                rx, tx = st.get("in_" + kind), st.get("out_" + kind)
                values.append(_Item("%s / %s" % (count_text(rx) or "–", count_text(tx) or "–")
                                    if rx is not None or tx is not None else "",
                                    (rx or 0) + (tx or 0)))
            values += [_Item("%.1f%%" % (share * 100) if ins else "", share),
                       _Item(str(discards) if discards else "", discards),
                       _Item(str(errors) if errors else "", errors)]
            values[0].setData(index, PORT_ROLE)
            device = next((i for _, i in on if i), None)
            for item in values:
                item.setData(device, Qt.UserRole)
            if share > BROADCAST_SHARE:
                values[5].setForeground(QColor(theme.STATUS["warning"]))
                values[5].setToolTip("More broadcast than usual: a loop, or a chatty device?")
            if discards:
                values[6].setForeground(QColor(theme.STATUS["warning"]))
                values[6].setToolTip("Packets thrown away, usually because the port was too "
                                     "busy")
            if errors:
                values[7].setForeground(QColor(theme.STATUS["error"]))
                values[7].setToolTip("Damaged or failed packets: check the cable and "
                                     "connectors")
            self.stats_model.appendRow(values)
        self.stats_note.setText(
            "Packets each port has passed since %s started (%s). Audio is mostly multicast; "
            "broadcast over 1%% of what a port takes in is worth a look." % (
                sw["name"], "up %s" % (sw.get("info") or {}).get("uptime")
                if (sw.get("info") or {}).get("uptime") else "its uptime isn't known")
            if counted else "%s doesn't report its ports' packet counts over SNMP." % sw["name"])

    def _fill_health(self, sw):
        """Fill the Health line (CPU, uptime, PoE) and the sensors table, warnings coloured."""
        health = sw.get("health") or {}
        info = sw.get("info") or {}
        muted = self.colors["muted"].name() if self.colors else "#888"
        parts = []
        if health.get("cpu") is not None:
            cpu = health["cpu"]
            color = theme.STATUS["warning"] if cpu >= topology.BUSY_CPU else None
            parts.append("CPU <b%s>%d%%</b>" % (" style='color:%s'" % color if color else "",
                                                cpu))
        if info.get("uptime"):
            parts.append("up <b>%s</b>" % info["uptime"])
        poe = sw.get("poe")
        if poe and poe.get("power_w"):
            parts.append("PoE <b>%d of %d W</b>" % (poe.get("used_w") or 0, poe["power_w"]))
        self.health_note.setText(
            "  ·  ".join(parts) if parts else
            "<span style='color:%s'>%s reports no CPU or uptime over SNMP.</span>" % (
                muted, sw["name"].replace("<", "&lt;")))
        for reading in health.get("sensors") or []:
            kind = reading["kind"]
            unit = reading.get("unit") or ""
            value = reading["value"]
            text = ("%d %s" % (value, unit) if kind == "fan"
                    else "%g %s" % (value, unit)).strip()
            state, severity = "OK", None
            if not reading.get("ok", True):
                state, severity = "Fault", "error"
            elif kind == "temperature" and value > topology.HOT_C:
                state, severity = "Hot", "warning"
            elif kind == "fan" and value == 0:
                state, severity = "Stopped", "warning"
            elif kind == "optic_rx" and value < topology.WEAK_RX_DBM:
                state, severity = "Weak light", "warning"
            values = [_Item(reading.get("name") or ""),
                      _Item(SENSOR_KIND_TEXT.get(kind, kind.capitalize())),
                      _Item(text, value), _Item(state)]
            if severity:
                for item in (values[2], values[3]):
                    item.setForeground(QColor(theme.STATUS[severity]))
                values[3].setToolTip({
                    "Fault": "The switch reports this sensor as failed",
                    "Hot": "Hotter than %d °C: check the switch's airflow" % topology.HOT_C,
                    "Stopped": "The fan isn't turning",
                    "Weak light": "Less light than %g dBm reaching the SFP: a dirty or "
                                  "damaged fibre, or near the end of its reach"
                                  % topology.WEAK_RX_DBM}[state])
                values[0].setIcon(_dot(theme.STATUS[severity]))
            self.health_model.appendRow(values)
        if not health.get("sensors"):
            self.health_table.hide()
        else:
            self.health_table.show()

    def _fit(self):
        """Size every table to the width the page has."""
        width = self.scroll.viewport().width()
        _fit(self.ports_table, width, elastic=(1,))
        _fit(self.vlans_table, width, elastic=(2, 3, 5))
        _fit(self.stats_table, width, elastic=(1,))
        _fit(self.health_table, width, elastic=(0,))

    def eventFilter(self, watched, event):
        """Refit the tables when the page changes width."""
        # Fit to the space really there: the scroll area's viewport, once it has its size.
        if watched is self.scroll.viewport() and event.type() == QEvent.Resize and self.model \
                and event.size().width() != event.oldSize().width():
            self._fit()
        return False

    def _port_menu(self, pos):
        """Right-click on a port with a device on it: ask for that device's menu."""
        device = self.ports_table.indexAt(pos).data(Qt.UserRole)
        if device:
            self.deviceMenu.emit(device, self.ports_table.viewport().mapToGlobal(pos))

    def _port_double_clicked(self, index):
        """Double-click on a port with a device on it: open that device."""
        device = index.data(Qt.UserRole)
        if device:
            self.deviceActivated.emit(device)


ELASTIC = 90  # the narrowest a shrinkable column gets, in pixels


def _fit(table, width, elastic=()):
    """Size a table to its contents: every row shown, columns with nothing in them hidden, and
    the `elastic` columns (long text, elided with a tooltip) narrowed to fit `width` if they
    can. Only if they can't does the page scroll sideways."""
    model = table.model()
    header = table.horizontalHeader()
    header.setStretchLastSection(False)
    # Hide the columns nothing fills (but never the first, nor any in an empty table).
    for c in range(header.count()):
        empty = c > 0 and not any(model.index(r, c).data() for r in range(model.rowCount()))
        table.setColumnHidden(c, empty and model.rowCount() > 0)
    table.resizeColumnsToContents()
    shown = [c for c in range(header.count()) if not table.isColumnHidden(c)]
    frame = 2 * table.frameWidth()
    total = sum(header.sectionSize(c) for c in shown)
    over = total + frame - width
    # Too wide: narrow the widest elastic columns first, down to ELASTIC each.
    for c in sorted((c for c in elastic if c in shown), key=header.sectionSize, reverse=True):
        if over <= 0:
            break
        cut = min(over, max(0, header.sectionSize(c) - ELASTIC))
        header.resizeSection(c, header.sectionSize(c) - cut)
        over -= cut
    if over < 0 and shown:  # room to spare: give it to the last column
        header.resizeSection(shown[-1], header.sectionSize(shown[-1]) - over)
    table.resizeRowsToContents()
    height = header.sizeHint().height()
    height += sum(table.rowHeight(r) for r in range(model.rowCount()))
    table.setFixedHeight(height + frame)
    table.setMinimumWidth(sum(header.sectionSize(c) for c in shown) + frame)


def _dot(color):
    """A small round icon in this colour (window's, imported late to avoid a loop)."""
    from .window import dot_icon
    return dot_icon(color)


# --- The faceplate: the switch's ports as they look on its front ------------------------------

PORT_W, PORT_H, PORT_GAP, GROUP_GAP = 30, 24, 4, 12
FAST = ("te", "xe", "xg", "fo", "hu", "tw", "sfp")  # fibre / uplink ports, in their own block


class Faceplate(QWidget):
    """Every port drawn where it is on the switch: odd ports on top, even below, in groups of
    eight, the fast (SFP) ports in a block of their own. Green when linked at a gigabit or
    more, amber when slower or half duplex, grey when down, dark when turned off; a red frame
    for input errors; a blue bar for a trunk, purple for a LAG, ⚡ for PoE. Hover a port for
    its details, click it to find it in the table."""

    portClicked = Signal(str)  # ifIndex

    # The hover text away from the ports: what the panel and its colours mean.
    TIP = ("The switch's front panel: odd ports on top, even below. Green: linked at 1 Gb/s or "
           "more; amber: slower or half duplex; grey: no link; dark: turned off. Red frame: "
           "input errors; blue bar: trunk; purple bar: LAG; ⚡: powering a device (PoE). Hover "
           "a port for its details, click it to find it in the table.")

    def __init__(self):
        """An empty panel; show_switch() fills it."""
        super().__init__()
        self.setMouseTracking(True)
        self.ports = []  # (ifIndex, port dict, [what's connected], rect)
        self.colors = theme.colors(True)
        self.hover = None
        self.selected = None

    def show_switch(self, sw, connected, colors):
        """Lay out this switch's ports; connected is _connected()'s ifIndex -> [(name, id)]."""
        self.colors = colors or self.colors
        self.hover = self.selected = None
        items = []
        for index, port in sorted((sw or {}).get("ports", {}).items(), key=lambda kv: int(kv[0])):
            label = port.get("name") or ""
            if not label.startswith("Port"):
                continue  # LAGs, VLAN and management interfaces aren't sockets on the front
            items.append((index, port, [n for n, _ in connected.get(index, [])]))
        copper = [p for p in items if not (p[1].get("ifname") or "").lower().startswith(FAST)]
        fast = [p for p in items if p not in copper]
        self.ports = []
        # Ports go in columns of two (odd above even), a gap every four columns.
        x = 14
        for block in (copper, fast):
            for i, (index, port, on) in enumerate(block):
                column, row = divmod(i, 2)
                left = x + column * (PORT_W + PORT_GAP) + (column // 4) * GROUP_GAP
                rect = QRectF(left, 30 + row * (PORT_H + PORT_GAP), PORT_W, PORT_H)
                self.ports.append((index, port, on, rect))
            if block:
                columns = (len(block) + 1) // 2
                x += columns * (PORT_W + PORT_GAP) + ((columns - 1) // 4) * GROUP_GAP + 26
        self.setMinimumSize(int(max(x, 300)), 30 + 2 * PORT_H + PORT_GAP + 46)
        self.setToolTip(self.TIP if self.ports else "")
        self.update()

    def select(self, index):
        """Pick out the port with this ifIndex."""
        self.selected = index
        self.update()

    def _state(self, port):
        """The port's colour state: "up", "slow" (under 1 Gb/s or half duplex), "down" or
        "off"."""
        if port.get("admin_up") is False:
            return "off"
        if not port.get("up"):
            return "down"
        if port.get("duplex") == "half" or (port.get("speed") or 1000) < 1000:
            return "slow"
        return "up"

    def paintEvent(self, _event):
        """Draw the panel, each port in its colour with its marks, and the key underneath."""
        c = self.colors
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        if not self.ports:
            return
        right = max(r.right() for *_, r in self.ports) + 14
        body = QRectF(2, 18, right, 2 * PORT_H + PORT_GAP + 26)
        p.setPen(QPen(c["node_border"], 1))
        p.setBrush(c["node_head"])
        p.drawRoundedRect(body, 6, 6)
        small = QFont()
        small.setPixelSize(10)
        p.setFont(small)
        fill = {"up": c["ok"], "slow": c["warning"], "down": c["faint"], "off": c["base"]}
        for index, port, on, rect in self.ports:
            state = self._state(port)
            color = QColor(fill[state])
            if state in ("down", "off"):
                color.setAlpha(140)
            p.setPen(Qt.NoPen)
            p.setBrush(color)
            p.drawRoundedRect(rect, 3, 3)
            # Mode: a bar along the bottom.
            mode = port.get("mode")
            if port.get("lag") or mode == "lag":
                p.fillRect(QRectF(rect.x() + 3, rect.bottom() - 4, rect.width() - 6, 3),
                           c["multicast"])
            elif mode == "trunk":
                p.fillRect(QRectF(rect.x() + 3, rect.bottom() - 4, rect.width() - 6, 3),
                           c["info"])
            # Errors: a red frame. Selected or under the mouse: the accent.
            if port.get("in_errors"):
                p.setPen(QPen(c["error"], 2))
                p.setBrush(Qt.NoBrush)
                p.drawRoundedRect(rect.adjusted(1, 1, -1, -1), 3, 3)
            if index in (self.selected, self.hover):
                p.setPen(QPen(c["accent"] if index == self.selected else c["text"], 2))
                p.setBrush(Qt.NoBrush)
                p.drawRoundedRect(rect.adjusted(-2, -2, 2, 2), 4, 4)
            p.setPen(QColor("#ffffff") if state in ("up", "slow") else c["text"])
            number = port.get("name", "").replace("Port ", "")
            p.drawText(rect.adjusted(0, -2, 0, 0), Qt.AlignCenter, number)
            if (port.get("poe") or {}).get("status") == "delivering power":
                p.setPen(c["leader"])
                p.drawText(QRectF(rect.right() - 11, rect.y() - 1, 11, 11), Qt.AlignCenter, "⚡")
        # The key, under the panel.
        y = body.bottom() + 8
        x = 6.0
        for label, color in (("1 Gb/s or more", c["ok"]),
                             ("Slower / half duplex", c["warning"]),
                             ("No link", c["faint"]), ("Trunk", c["info"]),
                             ("LAG", c["multicast"]), ("Errors", c["error"])):
            p.setPen(Qt.NoPen)
            p.setBrush(color)
            p.drawRoundedRect(QRectF(x, y + 2, 10, 10), 2, 2)
            p.setPen(c["muted"])
            width = QFontMetrics(small).horizontalAdvance(label)
            p.drawText(QRectF(x + 14, y, width + 2, 14), Qt.AlignVCenter, label)
            x += 14 + width + 16

    def _port_at(self, pos):
        """The (ifIndex, port, connected, rect) under this point, or None."""
        return next((entry for entry in self.ports if entry[3].contains(pos)), None)

    def mouseMoveEvent(self, event):
        """Highlight the port under the mouse, and make its details the tooltip."""
        entry = self._port_at(event.position())
        index = entry[0] if entry else None
        if index != self.hover:
            self.hover = index
            self.update()
        if entry:
            _, port, on, _ = entry
            state = {"up": "Up", "slow": "Up", "down": "No link", "off": "Turned off"}[
                self._state(port)]
            if state == "Up" and port.get("speed"):
                state = L.speed_text(port["speed"]) + (" half duplex" if port.get("duplex")
                                                       == "half" else "")
            native = topology.native_vlan(port)
            lines = ["<b>%s</b>%s" % (port.get("name"), " · " + port["alias"]
                                      if port.get("alias") else ""), state]
            if on:
                lines.append(", ".join(on))
            mode = (port.get("mode") or "").capitalize()
            vlans = " · ".join(x for x in (mode, "VLAN %s" % native if native else "",
                                           "tagged %s" % vlan_list(port["tagged"])
                                           if port.get("tagged") else "") if x)
            if vlans:
                lines.append(vlans)
            if port.get("lag"):
                lines.append("Part of a LAG (ports bundled into one link)")
            poe = port.get("poe") or {}
            if poe.get("status") == "delivering power":
                lines.append("⚡ Powering a device (PoE)")
            if port.get("cable"):
                lines.append("Cable: %s" % topology.cable_text(port["cable"]))
            if port.get("in_errors"):
                lines.append("<span style='color:%s'>%d input errors (damaged packets "
                             "received)</span>" % (theme.STATUS["error"], port["in_errors"]))
            if port.get("out_discards"):
                lines.append("<span style='color:%s'>%d packets dropped going out</span>" % (
                    theme.STATUS["warning"], port["out_discards"]))
            lines.append("<i>Click to find it in the table</i>")
            self.setToolTip("<br>".join(lines))
        else:
            self.setToolTip(self.TIP if self.ports else "")

    def leaveEvent(self, _event):
        """Nothing under the mouse now: drop the hover highlight."""
        self.hover = None
        self.update()

    def mousePressEvent(self, event):
        """Click on a port: pick it out, and tell the page (it finds the port's row)."""
        entry = self._port_at(event.position())
        if entry:
            self.select(entry[0])
            self.portClicked.emit(entry[0])
