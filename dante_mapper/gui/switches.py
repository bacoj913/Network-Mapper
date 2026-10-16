"""The Switches tab: one switch's ports (VLANs tagged and untagged, access or trunk, LAG, PoE,
errors, what's plugged in) and its VLANs (member ports, IGMP snooping and querier).

Read-only, like the rest of the app: it shows what the switch reported over SNMP."""

import re

from PySide6.QtCore import QEvent, QPoint, QSortFilterProxyModel, Qt, Signal
from PySide6.QtGui import QColor, QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (QAbstractItemView, QAbstractScrollArea, QComboBox, QFrame,
                               QHBoxLayout, QLabel, QScrollArea, QVBoxLayout, QWidget)

from .. import layout as L, topology
from . import theme

PORT_COLUMNS = ["Port", "Description", "Connected to", "Link", "Mode", "Native", "Tagged",
                "LAG", "PoE", "Cable", "Flow ctl", "Errors", "Drops"]
# Columns: what's not worth a column of its own shows only when it's unusual (half duplex,
# flow control on), and a column nothing on this switch fills is hidden.
POE_TEXT = {"delivering power": "On", "searching": "Searching", "disabled": "Off",
            "fault": "Fault", "test": "Test"}
VLAN_COLUMNS = ["VLAN", "Name", "Untagged ports", "Tagged ports", "IGMP snooping", "Querier"]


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


SORT_ROLE = Qt.UserRole + 1


class _Item(QStandardItem):
    """A table cell that sorts by a key (port number, count) rather than its text."""

    def __init__(self, text, key=None):
        super().__init__(text)
        self.setData(key if key is not None else text.lower(), SORT_ROLE)
        if len(text) > 12:
            self.setToolTip(text)  # the whole text, for when the column is too narrow


class SwitchesPage(QWidget):
    deviceActivated = Signal(str)
    deviceMenu = Signal(str, QPoint)  # right-click on a port with a device on it

    def __init__(self, table_factory):
        super().__init__()
        self.model = None
        self.colors = None
        box = QVBoxLayout(self)
        box.setContentsMargins(8, 8, 8, 8)
        top = QHBoxLayout()
        top.addWidget(QLabel("Switch"))
        self.picker = QComboBox()
        self.picker.setMinimumContentsLength(24)
        self.picker.currentIndexChanged.connect(self._picked)
        top.addWidget(self.picker)
        self.summary = QLabel()
        self.summary.setTextFormat(Qt.RichText)
        self.summary.setWordWrap(True)
        top.addWidget(self.summary, 1)
        box.addLayout(top)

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

        # Each table is as big as its rows and columns, no bigger: the page scrolls instead.
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        for title, table in (("Ports", self.ports_table), ("VLANs", self.vlans_table)):
            lay.addWidget(QLabel("<b>%s</b>" % title))
            table.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            table.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            table.setSizeAdjustPolicy(QAbstractScrollArea.AdjustIgnored)
            lay.addWidget(table)
            lay.addSpacing(10)
        lay.addStretch(1)
        self.scroll = QScrollArea()
        self.scroll.setWidget(page)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.viewport().installEventFilter(self)
        box.addWidget(self.scroll, 1)
        self.empty = QLabel("No managed switches. Add your switches in <b>Scan → Scan "
                            "Settings</b> (SNMP v2c) to see their ports and VLANs.")
        self.empty.setWordWrap(True)
        box.addWidget(self.empty)

    # -----------------------------------------------------------------------------------

    def show_model(self, model, colors):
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
        self._picked()

    def show_switch(self, switch_id):
        index = self.picker.findData(switch_id)
        if index >= 0:
            self.picker.setCurrentIndex(index)

    def current(self):
        if not self.model:
            return None
        return next((s for s in self.model["switches"] if s["id"] == self.picker.currentData()),
                    None)

    def _picked(self, *_args):
        sw = self.current()
        self.ports_model.clear()
        self.vlans_model.clear()
        self.ports_model.setHorizontalHeaderLabels(PORT_COLUMNS)
        self.vlans_model.setHorizontalHeaderLabels(VLAN_COLUMNS)
        if not sw:
            self.summary.setText("")
            return
        self.summary.setText(self._summary(sw))
        self._fill_ports(sw)
        self._fill_vlans(sw)
        self._fit()

    def _summary(self, sw):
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
        connected = self._connected(sw)
        ports = sw["ports"]
        problems = {}
        for issue in self.model["issues"]:
            for index, port in ports.items():
                name = port.get("name")
                if name and re.search(re.escape("%s %s" % (sw["name"], name)) + r"(?![\w/])",
                                      issue["text"]):
                    problems.setdefault(index, issue["severity"])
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
                _Item(port.get("alias") or ""),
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
            device = next((i for _, i in on if i), None)
            for item in values:
                item.setData(device, Qt.UserRole)
            if status == "Down" or status == "Disabled":
                for item in values[3:]:
                    item.setForeground(self.colors["muted"] if self.colors else Qt.gray)
            if mode == "trunk":
                values[4].setForeground(QColor(theme.STATUS["info"]))
            sev = problems.get(index)
            if sev:
                values[0].setIcon(_dot(theme.STATUS[sev]))
            if port.get("in_errors"):
                values[11].setForeground(QColor(theme.STATUS["error"]))
            if port.get("out_discards"):
                values[12].setForeground(QColor(theme.STATUS["warning"]))
            cable = port.get("cable") or {}
            if cable.get("status") in ("open", "short") or (cable.get("max_m") or 0) > 90:
                values[9].setForeground(QColor(theme.STATUS["warning"]))
            if status == "Up" and (port.get("duplex") == "half" or
                                   (port.get("speed") or 1000) < 1000):
                values[3].setForeground(QColor(theme.STATUS["warning"]))
            self.ports_model.appendRow(values)

    def _fill_vlans(self, sw):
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
                    querier = "%s%s" % (igmp["last_querier"],
                                        "" if state != "non-querier" else " (this one standing by)")
                elif igmp.get("querier"):
                    querier = "Enabled, not querying"
                else:
                    querier = "None"
            values = [_Item(vid, int(vid)), _Item(vlan.get("name") or ""),
                      _Item(port_list(sw, vlan.get("untagged") or []), len(vlan.get("untagged")
                                                                           or [])),
                      _Item(port_list(sw, vlan.get("tagged") or []), len(vlan.get("tagged")
                                                                         or [])),
                      _Item(snoop), _Item(querier)]
            if igmp.get("snooping") and querier == "None":
                values[5].setForeground(QColor(theme.STATUS["error"]))
            self.vlans_model.appendRow(values)

    def _fit(self):
        width = self.scroll.viewport().width()
        _fit(self.ports_table, width, elastic=(1, 2))
        _fit(self.vlans_table, width, elastic=(2, 3, 5))

    def eventFilter(self, watched, event):
        # Fit to the space really there: the scroll area's viewport, once it has its size.
        if watched is self.scroll.viewport() and event.type() == QEvent.Resize and self.model \
                and event.size().width() != event.oldSize().width():
            self._fit()
        return False

    def _port_menu(self, pos):
        device = self.ports_table.indexAt(pos).data(Qt.UserRole)
        if device:
            self.deviceMenu.emit(device, self.ports_table.viewport().mapToGlobal(pos))

    def _port_double_clicked(self, index):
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
    for c in range(header.count()):
        empty = c > 0 and not any(model.index(r, c).data() for r in range(model.rowCount()))
        table.setColumnHidden(c, empty and model.rowCount() > 0)
    table.resizeColumnsToContents()
    shown = [c for c in range(header.count()) if not table.isColumnHidden(c)]
    frame = 2 * table.frameWidth()
    total = sum(header.sectionSize(c) for c in shown)
    over = total + frame - width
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
    from .window import dot_icon
    return dot_icon(color)
