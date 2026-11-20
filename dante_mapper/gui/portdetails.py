"""Port Details: one switch port, opened by double-clicking it in Config (the Ports table or
the front panel). Its link, VLANs, PoE and QoS, what is connected to it, its traffic, and its
error counters by type, each with what it usually means."""

from PySide6.QtCore import QSettings, Qt
from PySide6.QtWidgets import (QDialog, QGridLayout, QLabel, QScrollArea, QVBoxLayout,
                               QWidget)

from .. import layout as L, topology
from . import theme

POE_TEXT = {"delivering power": "On", "searching": "Searching", "disabled": "Off",
            "fault": "Fault", "test": "Test"}
TRUST_TEXT = {"untrusted": "Untrusted", "802.1p": "802.1p", "IP precedence": "IP Precedence",
              "DSCP": "DSCP", "MPLS EXP": "MPLS EXP"}
TRAFFIC = (("Unicast", "in_ucast", "out_ucast"), ("Multicast", "in_mcast", "out_mcast"),
           ("Broadcast", "in_bcast", "out_bcast"))


def _count(n):
    """A counter with thousands separators: 1,234,567."""
    return "{:,}".format(n) if isinstance(n, int) else str(n)


def _vlan(sw, vid):
    name = ((sw.get("vlans") or {}).get(str(vid)) or {}).get("name")
    return "%s%s" % (vid, "  %s" % name if name else "")


def sections(sw, index, port, connected=(), counters=()):
    """The window's content: [(heading, [(label, value, mark)])], mark None, "warn" or "bad".
    `connected`: [(name, device id or None)] on the port; `counters`: switches.PORT_COUNTERS.
    Rows with no value are left out, and a section with no rows."""
    out = []

    def add(heading, rows):
        rows = [r for r in rows if r[1] not in (None, "")]
        if rows:
            out.append((heading, rows))

    # Link.
    shut = port.get("shut_down")
    status = "Shut down" if shut else "Disabled" if port.get("admin_up") is False else \
        "Up" if port.get("up") else "No link"
    speed = ""
    if port.get("up") and port.get("speed"):
        speed = L.speed_text(port["speed"])
        if port.get("duplex"):
            speed += " %s duplex" % port["duplex"]
    slow = port.get("up") and ((port.get("speed") or 1000) < 1000 or
                               port.get("duplex") == "half")
    cable = port.get("cable")
    add("Link", [
        ("Status", status, "bad" if shut else None),
        ("Speed", speed, "warn" if slow else None),
        ("Auto-Negotiation", {True: "On", False: "Off"}.get(port.get("autoneg")), None),
        ("Flow Control", (port.get("flow_control") or "").capitalize(),
         "warn" if (port.get("flow_control") or "off") != "off" else None),
        ("EEE", {True: "On", False: "Off"}.get(port.get("eee")),
         "warn" if port.get("eee") else None),
        ("MTU", str(port["mtu"]) if port.get("mtu") else "", None),
        ("Cable", topology.cable_text(cable) if cable else "",
         "warn" if cable and (cable.get("status") not in (None, "normal") or
                              (cable.get("max_m") or 0) > 90) else None),
    ])

    # VLANs.
    mode = port.get("mode") or ""
    native = topology.native_vlan(port)
    tagged = port.get("tagged") or []
    lag = port.get("lag")
    add("VLANs", [
        ("Mode", "LAG" if mode == "lag" else mode.capitalize(), None),
        ("Native VLAN", _vlan(sw, native) if native else "", None),
        ("Tagged VLANs", "\n".join(_vlan(sw, v) for v in tagged), None),
        ("LAG", ((sw.get("ports") or {}).get(str(lag)) or {}).get("name", str(lag))
         if lag else "", None),
    ])

    # PoE and QoS.
    poe = port.get("poe") or {}
    add("PoE and QoS", [
        ("PoE", ("Off" if not poe.get("enabled") else
                 POE_TEXT.get(poe.get("status"), "On")) if poe else "",
         "bad" if poe.get("status") == "fault" else None),
        ("PoE Power", "%g W" % poe["power_w"] if poe.get("power_w") else "", None),
        ("QoS Trust", TRUST_TEXT.get(port.get("qos_trust"), port.get("qos_trust") or ""),
         None),
    ])

    # AVB (an L-Acoustics LS10, over its HTTP API): the port's state as the switch reports it.
    status = port.get("status") or {}
    gptp = port.get("gptp") or {}
    rstp = port.get("rstp") or {}
    bandwidth = port.get("avb_bandwidth") or {}
    add("AVB", [
        ("Port State", " · ".join(x for x in (
            (status.get("report") or "").capitalize(),
            status.get("error") if status.get("error") not in (None, "none") else "",
            status.get("warning") if status.get("warning") not in (None, "none") else "")
            if x), {"error": "bad", "warning": "warn"}.get(status.get("report"))),
        ("gPTP", {True: "Running", False: "Not running"}.get(gptp.get("capable"), ""),
         "warn" if gptp.get("capable") is False and port.get("up") else None),
        ("Peer Delay", "%d ns" % gptp["pdelay"] if gptp.get("pdelay") else "", None),
        ("AVB Bandwidth", "%s of %s kb/s" % (bandwidth.get("used"), bandwidth.get("max"))
         if bandwidth.get("max") else "", None),
        ("RSTP", " · ".join(str(rstp[k]).capitalize() for k in ("state", "role")
                            if rstp.get(k)),
         "warn" if rstp.get("state") == "blocking" else None),
    ])

    # Connected to.
    add("Connected To", [("", name, None) for name, _ in connected])

    # Traffic.
    stats = port.get("stats") or {}
    add("Traffic (In / Out)", [
        (name, "%s / %s" % (_count(stats[i]), _count(stats[o]))
         if stats.get(i) is not None and stats.get(o) is not None else "", None)
        for name, i, o in TRAFFIC])

    # Errors, each with what it usually means.
    rows = []
    for key, where, name, meaning in counters:
        value = (port if where == "port" else stats).get(key)
        if value is None:
            continue
        # (Discards are not errors: amber, as in the Ports table's Drops.)
        mark = ("warn" if "discards" in key else "bad") if value else None
        rows.append((name, _count(value), mark, meaning))
    if rows:
        out.append(("Errors", rows))
    return out


class PortDetailsWindow(QDialog):
    """The Port Details window. `open_device(id)`: called when a connected device's name is
    clicked."""

    def __init__(self, sw, index, port, connected, counters, open_device=None, parent=None):
        super().__init__(parent)
        name = port.get("name") or str(index)
        self.setWindowTitle("%s %s" % (sw.get("name") or "", name))
        self.setWindowFlag(Qt.WindowContextHelpButtonHint, False)
        self.open_device = open_device
        ids = {n: i for n, i in connected if i}
        colors = {"bad": theme.STATUS["error"], "warn": theme.STATUS["warning"]}

        body = QWidget()
        grid = QGridLayout(body)
        grid.setContentsMargins(14, 10, 14, 14)
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(3)
        row = 0
        title = QLabel("<b>%s</b>" % name + ("  ·  %s" % port["alias"] if port.get("alias")
                                             else ""))
        title.setObjectName("portTitle")
        grid.addWidget(title, row, 0, 1, 3)
        row += 1
        for heading, rows in sections(sw, index, port, connected, counters):
            label = QLabel(heading.upper())
            label.setStyleSheet("color: %s; font-weight: 600;"
                                % theme.colors(theme.is_dark())["muted"].name())
            label.setContentsMargins(0, 8, 0, 0)
            grid.addWidget(label, row, 0, 1, 3)
            row += 1
            if heading == "Errors":
                note = QLabel("Counted since the switch started.")
                note.setStyleSheet("color: %s;" % theme.colors(theme.is_dark())["muted"].name())
                grid.addWidget(note, row, 0, 1, 3)
                row += 1
            for entry in rows:
                text, value, mark = entry[:3]
                key = QLabel(text)
                val = QLabel()
                if heading == "Connected To" and value in ids and open_device:
                    val.setText('<a href="%s">%s</a>' % (ids[value], value))
                    val.linkActivated.connect(self._open)
                    val.setToolTip("Open %s" % value)
                else:
                    val.setText(value)
                if mark:
                    style = "color: %s;" % colors[mark]
                    val.setStyleSheet(style)
                    if heading == "Errors":
                        key.setStyleSheet(style)
                val.setTextInteractionFlags(Qt.TextSelectableByMouse |
                                            Qt.LinksAccessibleByMouse)
                key.setTextInteractionFlags(Qt.TextSelectableByMouse)
                if heading == "Errors":
                    val.setAlignment(Qt.AlignRight | Qt.AlignTop)
                    meaning = QLabel(entry[3])
                    meaning.setWordWrap(True)
                    meaning.setTextInteractionFlags(Qt.TextSelectableByMouse)
                    meaning.setStyleSheet("color: %s;"
                                          % theme.colors(theme.is_dark())["muted"].name())
                    grid.addWidget(key, row, 0, Qt.AlignTop)
                    grid.addWidget(val, row, 1, Qt.AlignTop)
                    grid.addWidget(meaning, row, 2, Qt.AlignTop)
                elif heading == "Connected To":
                    grid.addWidget(val, row, 0, 1, 3, Qt.AlignTop)
                else:
                    grid.addWidget(key, row, 0, Qt.AlignTop)
                    grid.addWidget(val, row, 1, 1, 2, Qt.AlignTop)
                row += 1
        grid.setColumnStretch(2, 1)
        grid.setRowStretch(row, 1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        scroll.setWidget(body)
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.addWidget(scroll)
        self.resize(660, 640)
        geometry = QSettings().value("port_window")
        if geometry is not None:
            try:
                self.restoreGeometry(geometry)
            except TypeError:
                pass

    def _open(self, device_id):
        if self.open_device:
            self.open_device(device_id)

    def done(self, result):
        QSettings().setValue("port_window", self.saveGeometry())
        super().done(result)
