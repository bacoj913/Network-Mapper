"""The Switches tab: one switch's ports (VLANs tagged and untagged, access or trunk, LAG, PoE,
errors, what's plugged in) and its VLANs (member ports, IGMP snooping and querier).

Read-only, like the rest of the app: it shows what the switch reported over SNMP."""

import re

from PySide6.QtCore import QSortFilterProxyModel, Qt, Signal
from PySide6.QtGui import QColor, QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QHBoxLayout, QLabel, QSplitter,
                               QVBoxLayout, QWidget)

from .. import layout as L, topology
from . import theme

PORT_COLUMNS = ["Port", "Description", "Connected to", "Status", "Speed", "Duplex", "Mode",
                "Native VLAN", "Tagged VLANs", "LAG", "PoE", "Flow control", "Errors in",
                "Drops out"]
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


class SwitchesPage(QWidget):
    deviceActivated = Signal(str)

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
        self.vlans_model = QStandardItemModel()
        proxy = QSortFilterProxyModel()
        proxy.setSortRole(SORT_ROLE)
        proxy.setSourceModel(self.vlans_model)
        self.vlans_table = table_factory(proxy)
        self.vlans_table.setWordWrap(True)
        self.vlans_table.setSelectionMode(QAbstractItemView.NoSelection)
        self.vlans_table.verticalHeader().setSectionResizeMode(
            self.vlans_table.verticalHeader().ResizeMode.ResizeToContents)

        split = QSplitter(Qt.Vertical)
        for title, table in (("Ports", self.ports_table), ("VLANs", self.vlans_table)):
            page = QWidget()
            lay = QVBoxLayout(page)
            lay.setContentsMargins(0, 6, 0, 0)
            label = QLabel("<b>%s</b>" % title)
            lay.addWidget(label)
            lay.addWidget(table)
            split.addWidget(page)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 1)
        box.addWidget(split, 1)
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
        for sw in sorted(model["switches"], key=lambda s: s["name"].lower()):
            self.picker.addItem(sw["name"], sw["id"])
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
            poe = port.get("poe") or {}
            poe_text = "" if not poe else ("Off" if not poe.get("enabled") else
                                           (poe.get("status") or "On").capitalize())
            lag = ports.get(str(port["lag"]), {}).get("name", str(port["lag"])) \
                if port.get("lag") else ("members " + port_list(sw, lags[index])
                                         if index in lags else "")
            values = [
                _Item(port.get("name") or index, int(index)),
                _Item(port.get("alias") or ""),
                _Item(", ".join(name for name, _ in on)),
                _Item(status),
                _Item(L.speed_text(port.get("speed")) if port.get("up") else "",
                      port.get("speed") or 0),
                _Item((port.get("duplex") or "").capitalize()),
                _Item((mode or "").capitalize() if mode != "LAG" else "LAG"),
                _Item(str(native) if native else "", native or 0),
                _Item(vlan_list(port.get("tagged") or [])),
                _Item(lag),
                _Item(poe_text),
                _Item(port.get("flow_control") or ""),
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
                values[6].setForeground(QColor(theme.STATUS["info"]))
            sev = problems.get(index)
            if sev:
                values[0].setIcon(_dot(theme.STATUS[sev]))
            if port.get("in_errors"):
                values[12].setForeground(QColor(theme.STATUS["error"]))
            if port.get("out_discards"):
                values[13].setForeground(QColor(theme.STATUS["warning"]))
            if port.get("duplex") == "half":
                values[5].setForeground(QColor(theme.STATUS["warning"]))
            self.ports_model.appendRow(values)
        self.ports_table.resizeColumnsToContents()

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
        self.vlans_table.resizeColumnsToContents()

    def _port_double_clicked(self, index):
        device = index.data(Qt.UserRole)
        if device:
            self.deviceActivated.emit(device)


def _dot(color):
    from .window import dot_icon
    return dot_icon(color)
