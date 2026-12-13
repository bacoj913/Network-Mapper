"""The Config tab: one device at a time, chosen in its Device list. A switch, in five sections
(chosen with a segmented control):

    Ports           tagged and untagged VLANs, access or trunk, LAG, PoE, errors, connected
                    devices, and the front panel
    Statistics      each port's unicast, multicast and broadcast packets in and out, discards
                    and errors (counted since the switch started)
    VLANs           member ports, IGMP snooping and querier
    Health          CPU, uptime, temperatures, fans, SFP optical power and voltages
    Running Config  the configuration text, read over SSH

An intercom device (comms.py: beltpacks, transceivers, channels, roles, ports, ...) or a Dante
device (its settings) in the sections device_sections() gives it.

Read-only, like the rest of the app: it shows what each device reported."""

from .. import units
import re

from PySide6.QtCore import (QEvent, QObject, QPoint, QPointF, QRectF, QSize,
                            QSortFilterProxyModel, Qt, QTimer, Signal)
from PySide6.QtGui import (QBrush, QColor, QFont, QFontMetrics, QLinearGradient, QPainter,
                           QPainterPath, QPen,
                           QStandardItem, QStandardItemModel)
from PySide6.QtWidgets import (QAbstractItemView, QAbstractScrollArea, QCheckBox, QComboBox,
                               QGridLayout,
                               QCompleter, QFrame, QHBoxLayout, QLabel, QMessageBox,
                               QPushButton,
                               QScrollArea, QSizePolicy,
                               QStyle, QStyleOptionComboBox, QStylePainter, QVBoxLayout,
                               QWidget)

from .. import ccm as ccm_, colorcode, comms, intercomedit, layout as L, topology
from . import ccmview, channelnames, tablefit, theme
from .widgets import EmptyState, PageBar, Segmented, empty_model

PORT_COLUMNS = ["Port", "Connected To", "Link", "Mode", "Native", "Tagged", "LAG", "PoE",
                "Cable", "Flow Control", "EEE", "QoS Trust", "Errors", "Drops"]
# Columns: a detail that does not merit a column of its own is shown only when it is unusual
# (half duplex, flow control on), and a column that no port on this switch fills is hidden.
TRUST_TEXT = {"untrusted": "Untrusted", "802.1p": "802.1p", "IP precedence": "IP Precedence",
              "DSCP": "DSCP", "MPLS EXP": "MPLS EXP"}
POE_TEXT = {"delivering power": "On", "searching": "Searching", "disabled": "Off",
            "fault": "Fault", "test": "Test"}
VLAN_COLUMNS = ["VLAN", "Label", "Name", "Untagged Ports", "Tagged Ports", "IGMP Snooping",
                "Querier", "Usage"]
STAT_COLUMNS = ["Port", "Connected To", "Unicast In / Out", "Multicast In / Out",
                "Broadcast In / Out", "Broadcast", "Discards", "Errors"]
HEALTH_COLUMNS = ["Sensor", "Kind", "Reading", "State"]
OPTIC_COLUMNS = ["Module", "Fiber", "Wavelength", "Latch Color"]
SECTIONS = (("Ports", "Link, VLANs, PoE, cable, front panel"),
            ("Statistics", "Packet counts since the switch started"),
            ("VLANs", "Member ports, IGMP snooping, querier"),
            ("Health", "CPU, temperatures, fans, SFP light"),
            ("Running Config", "The running configuration, read over SSH (passwords hidden)"),
            ("Settings", "Every setting of an L-Acoustics switch, over its HTTP API"),
            ("Actions", "Reboot, clear port errors, IP addresses: over its HTTP API"))
LA_SECTIONS = ("Settings", "Actions")  # (an LS10's only)
PREAMP_CONTROL = [False]  # Settings → Beta → Yamaha preamp control


def set_preamp_control(on):
    """Allow changes on a Yamaha preamp's Controls page (Settings → Beta)."""
    PREAMP_CONTROL[0] = bool(on)


DIRECTOUT_CONTROL = [False]  # Settings → Beta → DirectOut control


def set_directout_control(on):
    """Allow changes on a DirectOut processor's pages (Settings → Beta)."""
    DIRECTOUT_CONTROL[0] = bool(on)


# A Dante device's settings in Config (devicesettings.DeviceSettingsPanel's pages).
DANTE_PAGES = (("Device", "Name, sample rate, encoding, latency, clock, AES67, reboot"),
               ("Channels", "Transmit and receive channel names"),
               ("Network", "Redundant or switched; each interface's address"))


def dante_pages(other_sections):
    """The section buttons of a Dante device's settings: [(name, tooltip)]. After an intercom
    device's own sections, named apart from them ("Dante", "Dante Channels", ...)."""
    if not other_sections:
        return list(DANTE_PAGES)
    return [("Dante" if name == "Device" else "Dante " + name, tip)
            for name, tip in DANTE_PAGES]


def section_order(other, pages):
    """Config's section buttons in order: [(kind "other" or "dante", its index, name, tip)].
    `other`: the device's own sections; `pages`: its Dante pages (dante_pages). On a Dante
    device the Dante pages take SNMP's place and SNMP goes last."""
    entries = [("other", i, x["name"], x["tip"]) for i, x in enumerate(other)]
    dante = [("dante", j, name, tip) for j, (name, tip) in enumerate(pages)]
    at = next((k for k, e in enumerate(entries) if e[2] == "SNMP"), None)
    if at is None or not dante:
        return entries + dante
    snmp = entries.pop(at)
    return entries[:at] + dante + entries[at:] + [snmp]


def config_section_names(d, model=None):
    """Every section button Config shows for a device that is not a switch."""
    other = device_sections(d, model)
    pages = dante_pages([x["name"] for x in other]) if d.get("dante") else []
    return [e[2] for e in section_order(other, pages)]


SENSOR_KIND_TEXT = {"temperature": "Temperature", "fan": "Fan", "optic_rx": "SFP received",
                    "optic_tx": "SFP sent", "voltage": "Voltage", "current": "Current",
                    "power": "Power", "power_supply": "Power Supply", "status": "State",
                    "other": "Other"}
BROADCAST_SHARE = 0.01  # the share of a port's incoming packets above which broadcast is flagged

# Tooltips for the column headers that need one (abbreviations, colors).
PORT_TIPS = {
    "Link": "Amber: under 1 Gb/s or half duplex; red: shut down by the switch",
    "Mode": "Access, Trunk (blue: several VLANs) or LAG",
    "Native": "Untagged VLAN",
    "Tagged": "Tagged (802.1Q) VLANs",
    "LAG": "Link aggregation group",
    "PoE": "Power over Ethernet",
    "Cable": "Cable test; amber: fault or over 90 m",
    "Flow Control": "Pause frames",
    "EEE": "Energy Efficient Ethernet; amber: on (it disturbs PTP)",
    "QoS Trust": "Priority the port trusts; amber: a Dante port not on DSCP",
    "Errors": "Bad packets in; red if any. Double-click a port: errors by type",
    "Drops": "Packets dropped going out; amber if any",
}
VLAN_TIPS = {
    "Label": "Settings → Switches → VLANs",
    "IGMP Snooping": "Multicast only to ports that join",
    "Querier": "Red: snooping on, but no querier",
}
STAT_TIPS = {
    "Unicast In / Out": "Received / sent",
    "Multicast In / Out": "Received / sent",
    "Broadcast In / Out": "Received / sent",
    "Broadcast": "Share of packets in; amber over 1%",
    "Discards": "Packets dropped in or out; amber if any. Double-click a port: by type",
    "Errors": "Bad packets in or out; red if any. Double-click a port: errors by type",
}
HEALTH_TIPS = {
    "Reading": "°C, RPM, V, A, W; light in dBm",
}


def count_text(n):
    """A counter in short form: 950, 12.4 k, 3.1 M, 2.0 G."""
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


# A table cell with a color of its own (a VLAN's): a row that flashes leaves it as it is.
OWN_COLOR_ROLE = Qt.UserRole + 12


def paint_vlan(item, color):
    """A VLAN's label cell in its color (Settings → Switches → VLANs, or the company
    profile's), with readable text on it."""
    c = QColor(color or "")
    if color and c.isValid():
        item.setBackground(c)
        item.setForeground(QColor("#ffffff" if c.lightness() < 140 else "#000000"))
        item.setData(True, OWN_COLOR_ROLE)


def vlan_color(switch, vid):
    """A VLAN's color on this switch (Settings → Switches → VLANs, or the company profile's),
    or "" when it has none."""
    return ((switch.get("vlans") or {}).get(str(vid)) or {}).get("color") or ""


def port_list(switch, indexes):
    """ifIndexes as port names, with consecutive runs shortened: "Gi1/0/1-7, Gi1/0/9"."""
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


SORT_ROLE = Qt.UserRole + 1  # the cell's sort key (a number, or its text in lower case)
PORT_ROLE = Qt.UserRole + 2  # a ports row's ifIndex


def unread_switches(model):
    """The switches on the map that were found but not read (heard over LLDP or CDP, Netgear
    or Ubiquiti discovery, a Milan device's clock path): network devices whose role is
    Switch."""
    return [d for d in model["devices"] if d.get("kind") == "network" and
            (d.get("role") == "Switch" or d.get("gear_role") == "Switch")]


def unread_devices(model):
    """The devices other than switches found but not read: L-Acoustics amplifiers and P1s
    whose HTTP API did not answer (or whose address is not known)."""
    switches_ = {d["id"] for d in unread_switches(model)}
    return [d for d in model["devices"]
            if d.get("lacoustics_unread") and d["id"] not in switches_]


def unread_html(model, d):
    """A switch found but not read, for the Switches page: what is known about it, this
    computer's ports on it, and why it was not read (rich text)."""
    def esc(text):
        return str(text).replace("&", "&amp;").replace("<", "&lt;")
    rows = [("Model", d.get("model") or d.get("descr")),
            ("Address", ", ".join(d.get("ips") or [])),
            ("Management VLAN", d.get("mgmt_vlan")),
            ("Found By", d.get("found_by"))]
    for me in model["devices"]:
        for up in me.get("uplinks") or []:
            if up.get("switch") == d["name"]:
                rows.append(("This Computer", "%s on port %s (%s)" % (
                    up.get("card"), up.get("port") or "?", up.get("protocol") or "")))
    why = [i["text"] for i in model.get("issues") or []
           if any(ip and "Switch %s " % ip in i["text"] for ip in d.get("ips") or [])
           or i.get("device") == d["id"] and "subnet" in i["text"]]
    if d.get("lacoustics_unread"):  # an L-Acoustics LS10, amplifier or P1: its HTTP API
        what = "its ports, gPTP and health" if d.get("kind") == "network" else \
            "its health, outputs, streams and meters"
        out = ["<h3>%s</h3><p>Found, but not read over its HTTP API: %s are not known.</p>"
               "<table cellspacing='4'>" % (esc(d["name"]), what)]
        out += ["<tr><td><b>%s</b></td><td>%s</td></tr>" % (esc(k), esc(v))
                for k, v in rows + [("MAC Address", ", ".join(d.get("macs") or []))] if v]
        out.append("</table><p><b>Why</b></p><p>%s</p>" % esc(d["lacoustics_unread"]))
        out.append("<p>To read it: this computer must reach its address (HTTP, port 80). "
                   "If it asks for a login, give it in Settings → Device Logins "
                   "(L-Acoustics), or in the company profile.</p>")
        return "".join(out)
    out = ["<h3>%s</h3><p>Found, but not read: its ports, VLANs, statistics and health are "
           "not known.</p><table cellspacing='4'>" % esc(d["name"])]
    out += ["<tr><td><b>%s</b></td><td>%s</td></tr>" % (esc(k), esc(v)) for k, v in rows if v]
    out.append("</table>")
    if why:
        out.append("<p><b>Why</b></p>" + "".join("<p>%s</p>" % esc(t) for t in why))
    out.append("<p>To read it: turn on SNMP with a read community or SNMPv3 user (Settings → "
               "Switches, or the company profile), or give its SSH login (Settings → Switches, "
               "Device Logins, or the company profile's switch logins). This computer must "
               "reach its management address.</p>")
    return "".join(out)


def _header_tips(model, columns, tips):
    """Give each column header in a table its tooltip."""
    for column, name in enumerate(columns):
        if tips.get(name):
            model.setHeaderData(column, Qt.Horizontal, tips[name], Qt.ToolTipRole)


class _Note(QLabel):
    """A note with links: its own text interaction (links reached by keyboard too), which the
    style sheet's rule for plain labels does not replace."""


class _Item(QStandardItem):
    """A table cell that sorts by a key (port number, count) rather than its text."""

    def __init__(self, text, key=None):
        """A cell that shows text and sorts by key (its text, ignoring case, if key is None)."""
        super().__init__(text)
        self.setData(key if key is not None else text.lower(), SORT_ROLE)
        if len(text) > 12:
            self.setToolTip(text)  # the full text, for when the column is too narrow


class _GlensoundBridge(QObject):
    """Results from the Glensound threads, delivered on the window's thread."""

    reading = Signal(object)  # (ip, reading) from glensound.Live
    sent = Signal(object)  # (device id, label, value, value before, error or "")
    la_reading = Signal(object)  # (ip, reading) from lacoustics.Live
    la_sent = Signal(object)  # (device id, label, value, value before, error or "")
    ps_reading = Signal(object)  # (ip, reading) from unica.Live
    ps_sent = Signal(object)  # (device id, label, value, value before, error or "")
    la_api = Signal(object)  # (ip, error or ""): its data model read (lacousticssettings.CACHE)
    wl_reading = Signal(object)  # (ip, reading) from wireless.Live
    wl_sent = Signal(object)  # (device id, label, value, value before, error or "")
    la_done = Signal(object)  # (kind, target id, path, value, value before, error or "")
    do_reading = Signal(object)  # (ip, reading) from directout.Live
    do_sent = Signal(object)  # (device id, path, value, label, before (raw, text), error)


class SwitchesPage(QWidget):
    """The Switches tab: a switch menu, the Ports / Statistics / VLANs / Health control, a
    one-line summary of the switch, and the selected section."""

    deviceActivated = Signal(str)  # double-click on a port with a device on it
    deviceMenu = Signal(str, QPoint)  # right-click on a port with a device on it
    picked = Signal(str)  # a switch or device chosen in the Device pop-up menu
    reviewChanges = Signal(str)  # Review Changes… for an intercom device (its id)
    tapeClicked = Signal(str)  # the cable tape beside the Device list clicked (Set Cable Tape…)

    def __init__(self, table_factory):
        """Build the page; table_factory(model) makes each table, styled like the app's others."""
        super().__init__()
        self.model = None
        self.colors = None
        self.picked_port = None  # (switch id, ifIndex) selected, kept across scans
        # The top bar (the page bar strip, a line under it), then the page in the shade
        # under a bar (#pagebody).
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.bar = PageBar()
        outer.addWidget(self.bar)
        body = QWidget()
        body.setObjectName("pagebody")
        body.setAttribute(Qt.WA_StyledBackground, True)
        outer.addWidget(body, 1)
        box = QVBoxLayout(body)
        box.setContentsMargins(8, 8, 8, 8)
        # The section tabs in the middle of the page (as Monitoring's and the window's page
        # bar); the Device list at the left, an empty column as wide at the right.
        top = QHBoxLayout()
        left = QWidget()
        left_row = QHBoxLayout(left)
        left_row.setContentsMargins(0, 0, 0, 0)
        self.picker_label = QLabel("Device")
        left_row.addWidget(self.picker_label)
        self.picker = _ShrinkingComboBox()
        self.picker.setMinimumContentsLength(24)
        self.picker.setPlaceholderText("Select a device")
        self.picker.currentIndexChanged.connect(self._picked)
        self.picker.activated.connect(self._chosen)  # (by the user, not by an update)
        left_row.addWidget(self.picker, 1)  # (it gives up its width first: names shorten)
        top.addWidget(left, 1)
        top.addSpacing(10)
        self.sections = Segmented(SECTIONS)
        self.sections.set_overflow()  # (those that do not fit: in its » menu)
        self.sections.changed.connect(self.show_section)
        top.addWidget(self.sections)
        # Another device's sections (built for each kind of device), and Device Settings….
        self.top = top
        self.other_sections = None
        self.section_controls = {}  # (section names) -> its segmented control
        self.other_names = []
        self.tab_entries = []  # (section_order: what each section button shows)
        self.other_section = None
        self.sections_end = QWidget()  # (the other devices' sections go before it)
        self.sections_end.setFixedWidth(0)
        top.addWidget(self.sections_end)
        top.addSpacing(10)
        balance = QWidget()  # (as wide as the Device list's column: the tabs centered)
        balance.setMinimumWidth(left.minimumSizeHint().width())
        # At the right: an amplifier's cable tape, so the amp shown is known at a glance (PA
        # View's colors).
        right_row = QHBoxLayout(balance)
        right_row.setContentsMargins(0, 0, 0, 0)
        right_row.addStretch(1)
        self.tapes = {}
        self.tape_chip = TapeChip()
        self.tape_chip.clicked.connect(lambda: self.tapeClicked.emit(self.picker.currentData()))
        self.tape_chip.hide()
        right_row.addWidget(self.tape_chip)
        top.addWidget(balance, 1)
        top.setContentsMargins(0, 0, 0, 0)
        # The sections that do not fit go into a » menu at the end of their row (a device
        # with many sections): the row never scrolls, nor makes the page wider.
        row = QWidget()
        row.setLayout(top)
        self.top_row = row
        self.bar.row.addWidget(self.top_row)
        self.summary = QLabel()  # the switch: model, firmware, address, uptime, … (on its own line)
        self.summary.setTextFormat(Qt.RichText)
        self.summary.setWordWrap(True)
        box.addWidget(self.summary)
        # A switch found but not read (heard over LLDP, Netgear discovery, …): what is known
        # about it, and why it could not be read.
        self.unread_note = QLabel()
        self.unread_note.setTextFormat(Qt.RichText)
        self.unread_note.setWordWrap(True)
        self.unread_note.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.unread_note.setTextInteractionFlags(Qt.TextSelectableByMouse)
        box.addWidget(self.unread_note)
        self.unread = {}  # id -> the map device of each switch found but not read

        self.ports_model = QStandardItemModel()
        proxy = QSortFilterProxyModel()
        proxy.setSortRole(SORT_ROLE)
        proxy.setSourceModel(self.ports_model)
        self.ports_table = table_factory(proxy)
        self.ports_table.doubleClicked.connect(self._port_double_clicked)
        self.ports_table.clicked.connect(self._port_clicked)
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
        self.stats_table.doubleClicked.connect(self._stats_double_clicked)
        self.health_model = QStandardItemModel()
        proxy = QSortFilterProxyModel()
        proxy.setSortRole(SORT_ROLE)
        proxy.setSourceModel(self.health_model)
        self.health_table = table_factory(proxy)
        self.health_table.setSelectionMode(QAbstractItemView.NoSelection)
        self.health_table.clicked.connect(self._health_clicked)  # (a temperature: history)
        self.optics_model = QStandardItemModel()
        proxy = QSortFilterProxyModel()
        proxy.setSortRole(SORT_ROLE)
        proxy.setSourceModel(self.optics_model)
        self.optics_table = table_factory(proxy)
        self.optics_table.setSelectionMode(QAbstractItemView.NoSelection)

        # Each table is exactly as large as its rows and columns: the page scrolls instead.
        # One section is shown at a time (the segmented control).
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        self.parts = {}
        self.faceplate = Faceplate()  # the ports as they appear on the front of the switch
        self.faceplate.portClicked.connect(self.select_port)
        self.faceplate.portActivated.connect(self.show_port_details)
        self.stats_note = QLabel()
        self.stats_note.setObjectName("emptyDetail")
        self.stats_note.setWordWrap(True)
        # Health: SYSTEM (a label / value grid), SENSORS and SFP MODULES (tables), or an
        # empty state when the switch reports none of them.
        self.health_system_head = ccmview.heading("System")
        self.health_system = QWidget()
        grid = QGridLayout(self.health_system)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(3)
        self.health_values = {}
        for row, label in enumerate(("CPU", "Uptime", "PoE")):
            name, value = QLabel(label), QLabel()
            grid.addWidget(name, row, 0)
            grid.addWidget(value, row, 1)
            self.health_values[label] = (name, value)
        grid.setColumnStretch(2, 1)
        self.health_sensors_head = ccmview.heading("Sensors")
        self.health_optics_head = ccmview.heading("SFP Modules")
        self.health_empty = EmptyState("No sensors read", "")
        headings = (self.health_system_head, self.health_sensors_head, self.health_optics_head)
        self.config_note = QLabel()
        self.config_note.setObjectName("emptyDetail")
        self.config_note.setWordWrap(True)
        self.config_text = QLabel()  # the configuration, selectable for copying
        self.config_text.setTextFormat(Qt.PlainText)
        self.config_text.setTextInteractionFlags(Qt.TextSelectableByMouse)
        mono = QFont("Menlo")
        mono.setStyleHint(QFont.Monospace)  # (Menlo on a Mac, the system's fixed font elsewhere)
        self.config_text.setFont(mono)
        for name, widgets in (
                ("Ports", [QLabel("<b>Front Panel</b>"), self.faceplate, self.ports_table]),
                ("Statistics", [self.stats_note, self.stats_table]),
                ("VLANs", [self.vlans_table]),
                ("Health", [self.health_system_head, self.health_system,
                            self.health_sensors_head, self.health_table,
                            self.health_optics_head, self.optics_table, self.health_empty]),
                ("Running Config", [self.config_note, self.config_text]),
                ("Settings", []), ("Actions", [])):
            part = QWidget()
            part_lay = QVBoxLayout(part)
            part_lay.setContentsMargins(0, 0, 0, 0)
            for widget in widgets:
                if isinstance(widget, QAbstractItemView):
                    widget.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
                    widget.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
                    widget.setSizeAdjustPolicy(QAbstractScrollArea.AdjustIgnored)
                part_lay.addWidget(widget)
                # (a section heading close to what it heads; 8 px between the rest)
                part_lay.addSpacing(3 if widget in headings else 8)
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
            "Switches are read over SNMPv2c or SNMPv3 (Settings → Switches). Switches "
            "that cannot be read still appear on the map.")
        box.addWidget(self.empty, 1)
        # Nothing selected yet: what to do.
        self.choose = EmptyState(
            "No device selected",
            "Select a switch, an intercom device or a Dante device in the Device list above, "
            "or on the map.")
        box.addWidget(self.choose, 1)
        # Another device: a note (what cannot be read, a web page) and one table per section.
        self.device_note = _Note()  # (a subclass: keeps its own link keyboard navigation)
        self.device_note.setTextFormat(Qt.RichText)
        self.device_note.setWordWrap(True)
        self.device_note.setOpenExternalLinks(True)
        self.device_note.setTextInteractionFlags(Qt.TextBrowserInteraction)
        self.device_model = QStandardItemModel()
        proxy = QSortFilterProxyModel()
        proxy.setSortRole(SORT_ROLE)
        proxy.setSourceModel(self.device_model)
        self.device_table = table_factory(proxy)
        self.device_table.setSelectionMode(QAbstractItemView.NoSelection)
        # Intercom changes (#67), on a row at the bottom as in the Offline and Online window:
        # the changes not yet sent and Allow changes at the left; Undo Last Send, Discard and
        # Review Changes… at the right.
        self.intercom_edits = {}  # device id -> {label: value} not yet sent
        self.last_sent = {}  # device id -> {label: the value before the last send}
        self.allow_changes = False
        self.edit_bar = QWidget()
        bar = QHBoxLayout(self.edit_bar)
        bar.setContentsMargins(0, 0, 0, 0)
        bar.setSpacing(8)
        self.edit_status = QLabel()
        bar.addWidget(self.edit_status)
        bar.addSpacing(16)
        self.allow_box = QCheckBox("Allow changes")
        self.allow_box.setToolTip("Values that can be changed become editable. Nothing is sent "
                                  "until Review Changes… → Send… (Settings → Beta → Change "
                                  "intercom settings).")
        self.allow_box.toggled.connect(self._allow_toggled)
        bar.addWidget(self.allow_box)
        bar.addStretch(1)
        self.undo_button = QPushButton("Undo Last Send")
        self.undo_button.setToolTip("Review sending the values from before the last send")
        self.undo_button.clicked.connect(self._undo_last_send)
        bar.addWidget(self.undo_button)
        self.discard_button = QPushButton("Discard")
        self.discard_button.setToolTip("Drop the changes not yet sent")
        self.discard_button.clicked.connect(self._discard_changes)
        bar.addWidget(self.discard_button)
        self.review_button = QPushButton("Review Changes…")
        self.review_button.setDefault(True)
        self.review_button.setToolTip("The changes beside the station's values, then Send…")
        self.review_button.clicked.connect(
            lambda: self.shown_device and self.reviewChanges.emit(self.shown_device["id"]))
        bar.addWidget(self.review_button)
        self.edit_bar.hide()
        self.device_page = QWidget()
        lay = QVBoxLayout(self.device_page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.device_note)
        lay.addWidget(self.device_table)
        lay.addStretch(1)
        # The device's sections scroll when they are taller than the window (an Arcadia's role
        # settings); the changes row stays below them.
        lay.setSizeConstraint(QVBoxLayout.SetMinimumSize)  # (never squeezed: it scrolls)
        self.device_scroll = QScrollArea()
        self.device_scroll.setWidget(self.device_page)
        self.device_scroll.setWidgetResizable(True)
        self.device_scroll.setFrameShape(QFrame.NoFrame)
        box.addWidget(self.device_scroll, 1)
        box.addWidget(self.edit_bar)
        self.device_page.installEventFilter(self)  # (refit to its width when it changes)
        # The Device row stays at the top when nothing below it is shown.
        box.addStretch(0)
        self.devices = {}  # id -> the map device of each other device listed
        self.pending = None  # a device to select once the list is filled
        # A Dante device's settings: settings_panel(device) makes the Device Settings panel
        # (set by the main window); the one shown, and for which device.
        self.settings_panel = None
        self.panel = None
        self.panel_device = None
        self.shown_device = None
        self.other = []
        self.view = None  # a section's own view (ccmview.ListDetail)
        # A Glensound page: kept connected (live meters) while shown; changes sent at once.
        self.live = None  # glensound.Live
        self.gs_note = {}  # device id -> (text, color key) of the last send
        self.do_labels = {}  # (device id, path) -> (label, value as shown) of a DirectOut send
        self.gs_bridge = _GlensoundBridge()
        self.gs_bridge.reading.connect(self._gs_reading)
        self.gs_bridge.sent.connect(self._gs_sent)
        self.gs_bridge.la_reading.connect(self._la_reading)
        self.gs_bridge.la_sent.connect(self._la_sent)
        self.gs_bridge.ps_reading.connect(self._ps_reading)
        self.gs_bridge.ps_sent.connect(self._ps_sent)
        self.gs_bridge.la_api.connect(self._la_api_read)
        self.gs_bridge.la_done.connect(self._la_done)
        self.gs_bridge.wl_reading.connect(self._wl_reading)
        self.gs_bridge.wl_sent.connect(self._wl_sent)
        self.gs_bridge.do_reading.connect(self._do_reading)
        self.gs_bridge.do_sent.connect(self._do_sent)
        self.la_switch = None  # an LS10 shown: its target for changes {"id", "ips", …}
        self.la_pages = {}  # "Settings" / "Actions" -> an LS10's page
        self.la_reading_ips = set()  # (data models being read)
        for name in LA_SECTIONS:
            self.sections.buttons[[n for n, _ in SECTIONS].index(name)].hide()
        # The logins to try on an L-Acoustics device: set by the window (Device Logins).
        self.lacoustics_logins = lambda ip: []
        self.powersoft_login = lambda ip: ("powersoft", "powersoft")
        self.view_selected = {}  # (device id, section) -> the role, channel or port selected
        self.show_section(0)
        self._show_device(None)
        self.choose.hide()

    # -----------------------------------------------------------------------------------

    def show_model(self, model, colors):
        """Show a new scan: refill the switch list (keeping the selected one) and its tables."""
        self.model = model
        self.colors = colors
        current = self.pending or self.picker.currentData()
        self.pending = None
        self.picker.blockSignals(True)
        self.picker.clear()
        redundant = any(s.get("network") == "secondary" for s in model["switches"])
        for sw in sorted(model["switches"], key=lambda s: (s.get("network") == "secondary",
                                                           s["name"].lower())):
            self.picker.addItem(sw["name"] + ("  (%s)" % sw["network"] if redundant and
                                              sw.get("network") else ""), sw["id"])
        self.unread = {d["id"]: d for d in unread_switches(model)}
        for d in sorted(self.unread.values(), key=lambda d: d["name"].lower()):
            self.picker.addItem("%s  (not read)" % d["name"], d["id"])
        amps = sorted(unread_devices(model), key=lambda d: L.natural_key(d["name"]))
        if amps and self.picker.count():
            self.picker.insertSeparator(self.picker.count())
        for d in amps:
            self.unread[d["id"]] = d
            self.picker.addItem("%s  (L-Acoustics, not read)" % d["name"], d["id"])
        # Then the intercom devices, then the Dante devices.
        self.devices = {}
        group = None
        for d, kind in config_devices(model):
            if kind != group and self.picker.count():
                self.picker.insertSeparator(self.picker.count())
            group = kind
            self.devices[d["id"]] = d
            self.picker.addItem("%s  (%s)" % (d["name"], kind), d["id"])
        # (No device chosen yet: none. A separator has no data: never look one up.)
        index = self.picker.findData(current) if current else -1
        self.picker.setCurrentIndex(index)
        self.picker.blockSignals(False)
        any_switch = bool(model["switches"] or self.unread or self.devices)
        self.empty.setVisible(not any_switch)
        for widget in (self.picker, self.picker_label):
            widget.setVisible(any_switch)
        self._picked()

    def show_section(self, which):
        """Ports, Statistics, VLANs, Health or Running Config (by name or index)."""
        name = SECTIONS[which][0] if isinstance(which, int) else which
        self.section = name
        self.sections.buttons[[n for n, _ in SECTIONS].index(name)].setChecked(True)
        for key, part in self.parts.items():
            part.setVisible(key == name)
        if getattr(self, "la_switch", None) is not None:  # (an LS10: its changes row)
            self.edit_bar.setVisible(name in LA_SECTIONS)
            if name in LA_SECTIONS:
                self._update_edit_bar(self.la_switch)
        if self.model:
            self._fit()

    def show_switch(self, switch_id):
        """Select the switch (or other device) with this id. If the list does not hold it yet
        (the page is filled when it is shown), it is selected when the list is filled."""
        index = self.picker.findData(switch_id)
        self.pending = None if index >= 0 else switch_id
        if index >= 0:
            self.picker.setCurrentIndex(index)

    def show_device_section(self, device_id, name):
        """Select a device and one of its sections ("Roles"): the section is shown when the
        device is, if the device has it."""
        self.other_section = name
        self.show_switch(device_id)
        if self.picker.currentData() == device_id and name in (self.other_names or []):
            self._other_section(self.other_names.index(name))

    def current(self):
        """The selected switch (its dict from the scan), or None."""
        if not self.model:
            return None
        return next((s for s in self.model["switches"] if s["id"] == self.picker.currentData()),
                    None)

    def _picked(self, *_args):
        """Fill every section for the selected switch (or device). The same one again with
        nothing new (a live update): nothing is touched. The same one changed: filled again,
        the selected port and the page's scroll position kept."""
        item_id = self.picker.currentData()
        what = _shown_key(self.model, item_id, self.colors)
        if item_id is not None and what == getattr(self, "shown_key", None):
            return
        same = item_id == getattr(self, "shown_id", None)
        self.shown_id, self.shown_key = item_id, what
        bar = self.scroll.verticalScrollBar()
        self.scroll_wanted = bar.value() if same else 0
        self._fill_picked()
        if same:
            # (after the page's new height is laid out: the tables were emptied and filled)
            self.scroll.widget().adjustSize()
            bar.setValue(min(self.scroll_wanted, bar.maximum()))
            if bar.value() != self.scroll_wanted:
                QTimer.singleShot(0, self._scroll_back)

    def _chosen(self, _index):
        """A switch or device chosen in the pop-up menu: it becomes the selection (the map,
        Details), so that an update does not put back the one selected before."""
        if self.picker.currentData():
            self.picked.emit(self.picker.currentData())

    def _scroll_back(self):
        self.scroll.verticalScrollBar().setValue(self.scroll_wanted)

    def set_tapes(self, tapes):
        """The amplifiers' cable tape, as in PA View: {device id: {"tape": [colors], "label",
        "hand"}} (an amplifier with no "label": none set)."""
        self.tapes = tapes or {}
        self._show_tape()

    def _show_tape(self):
        code = self.tapes.get(self.picker.currentData()) if self.model else None
        self.tape_chip.setVisible(code is not None)
        if code is None:
            return
        if "label" not in code:  # (an amplifier whose name gives no tape, none set by hand)
            self.tape_chip.set_tape(code.get("tape") or [], "No Tape", outlined=True)
            self.tape_chip.setToolTip("No cable tape. Click to set it")
            return
        how = "set by hand" if code.get("hand") else "from the amplifier's name"
        self.tape_chip.set_tape(code.get("tape") or [], code.get("label") or "")
        self.tape_chip.setToolTip("Cable tape, %s. Click to change it" % how)

    def _fill_picked(self):
        self._show_tape()
        sw = self.current()
        # Emptying a model also removes its headers, so they (and their tooltips) are restored.
        for model, columns, tips in ((self.ports_model, PORT_COLUMNS, PORT_TIPS),
                                     (self.vlans_model, VLAN_COLUMNS, VLAN_TIPS),
                                     (self.stats_model, STAT_COLUMNS, STAT_TIPS),
                                     (self.health_model, HEALTH_COLUMNS, HEALTH_TIPS),
                                     (self.optics_model, OPTIC_COLUMNS, {})):
            empty_model(model)
            model.setHorizontalHeaderLabels(columns)
            _header_tips(model, columns, tips)
        unread = self.unread.get(self.picker.currentData()) if self.model else None
        other = self.devices.get(self.picker.currentData()) if self.model else None
        self.choose.setVisible(bool(self.model) and self.picker.count() > 0 and
                               self.picker.currentIndex() < 0)
        for widget in (self.scroll, self.summary, self.sections):
            widget.setVisible(sw is not None)
        self._show_device(other)
        self._la_switch_fill(sw)
        self.unread_note.setVisible(unread is not None)
        if unread is not None:
            self.unread_note.setText(unread_html(self.model, unread))
        if not sw:
            self.summary.setText("")
            return
        self.summary.setText(self._summary(sw))
        self._fill_ports(sw)
        self._fill_vlans(sw)
        self._fill_stats(sw)
        self._fill_health(sw)
        self._fill_config(sw)
        self.faceplate.show_switch(sw, self._connected(sw), self.colors)
        if sw["id"] != getattr(self, "fitted_switch", None):  # another switch: fitted widths
            self.fitted_switch = sw["id"]
            for table in (self.ports_table, self.vlans_table, self.stats_table,
                          self.health_table, self.optics_table):
                if getattr(table, "fitter", None):
                    table.fitter.user_sized = False
                    table.fitter.fitted = None  # (fitted again, to this switch)
        self._fit()
        # The same switch again (a new scan, a live update): the selected port stays selected,
        # and the page stays where it was scrolled to.
        if self.picked_port and self.picked_port[0] == sw["id"]:
            self.select_port(self.picked_port[1], scroll=False)
        else:
            self.picked_port = None

    def _show_device(self, d):
        """Show a device that is not a switch (or hide that part, for None): its sections, and
        the selected one: a table, or for a Dante device a page of its settings (the Device
        Settings panel, made when the page is shown: it reads the device)."""
        self.device_page.setVisible(d is not None)
        self.device_scroll.setVisible(d is not None)
        if d is None:
            self.edit_bar.hide()
            if self.other_sections is not None:
                self.other_sections.hide()
            self._drop_panel()
            self._drop_view()
            return
        from .lacousticsview import LAcousticsPage
        if self.live is not None and isinstance(self.view, LAcousticsPage) and \
                (self.shown_device or {}).get("id") == d["id"]:
            # The same amplifier again (the map published again): its live Controls page is
            # kept as it is (its unit, a value being typed), its readings keep coming.
            for key in ("unica", "lacoustics"):
                if (self.shown_device or {}).get(key) and d.get(key):
                    d[key] = dict(d[key], **self.shown_device[key])
            self.shown_device = d
            self._update_edit_bar(d)
            return
        editing = self._editing(d)
        self.edit_bar.setVisible(editing)
        edits = self.intercom_edits.get(d["id"]) or {}
        shown = dict(d, comms=intercomedit.apply(d["comms"], edits)) if edits else d
        self._update_edit_bar(d)
        self.other = device_sections(shown, self.model, self._editor if editing else None,
                                     set(edits))
        dante = bool(d.get("dante") and self.settings_panel is not None)
        if not dante or (self.panel is not None and self.panel_device != d["id"]):
            self._drop_panel()
        self.shown_device = d
        pages = dante_pages(self.other) if dante else []
        self.tab_entries = section_order(self.other, pages)
        names = [e[2] for e in self.tab_entries]
        tips = [e[3] for e in self.tab_entries]
        if names != self.other_names:  # another kind of device: its own sections
            if self.other_sections is not None:
                self.other_sections.hide()
            # One control per set of sections, made once and kept (never deleted while shown).
            key = tuple(names)
            if key not in self.section_controls:
                control = Segmented(list(zip(names, tips)))
                control.set_overflow()
                control.changed.connect(self._other_section)
                self.top.insertWidget(self.top.indexOf(self.sections_end), control)
                self.section_controls[key] = control
            self.other_sections = self.section_controls[key]
            self.other_names = names
        self.other_sections.setVisible(len(names) > 1)
        if self.other_section not in names:
            self.other_section = names[0] if names else None
        self._other_section(names.index(self.other_section) if names else 0)

    # --- intercom changes (#67) -------------------------------------------------------------

    def _editing(self, d):
        """Whether a device's values can be changed here: a Clear-Com station, an RRCS gateway
        or a Green-GO device that was read."""
        c = (d or {}).get("comms") or {}
        if (d or {}).get("lacoustics") or (d or {}).get("wireless") or \
                _powersoft_read(d):  # (sent at once)
            return True
        if _preamp_read(d):  # (sent at once; with Settings → Beta → Yamaha preamp control)
            return PREAMP_CONTROL[0]
        if (d or {}).get("directout"):  # (sent at once; Settings → Beta → DirectOut control)
            return DIRECTOUT_CONTROL[0]
        return c.get("system") in ("ccm", "rrcs", "greengo", "glensound") and \
            not c.get("error") and not c.get("note")

    def _update_edit_bar(self, d):
        edits = self.intercom_edits.get((d or {}).get("id")) or {}
        n = len(edits)
        self.edit_status.setText("%d change%s" % (n, "" if n == 1 else "s") if n else
                                 "No changes")
        self.allow_box.blockSignals(True)
        self.allow_box.setChecked(self.allow_changes)
        self.allow_box.blockSignals(False)
        self.discard_button.setVisible(bool(n))
        self.review_button.setEnabled(bool(n))
        self.undo_button.setVisible(bool(self.last_sent.get((d or {}).get("id"))) and not n)
        # (a Glensound device, an L-Acoustics amplifier: each change sent at once)
        glensound = ((d or {}).get("comms") or {}).get("system") == "glensound" or \
            bool((d or {}).get("lacoustics")) or bool((d or {}).get("wireless")) or \
            _powersoft_read(d) or _preamp_read(d) or bool((d or {}).get("directout"))
        self.review_button.setVisible(not glensound)  # (sent at once: nothing to review)
        self.undo_button.setToolTip(
            "Send the value from before the last change" if glensound else
            "Review sending the values from before the last send")
        self.allow_box.setToolTip(
            "Controls become usable; each change is sent to the device as you make it."
            if glensound else "Values that can be changed become editable. Nothing is sent "
            "until Review Changes… → Send….")
        if glensound:
            text, key = self.gs_note.get(d["id"], ("", None))
            self.edit_status.setText(text or "Changes are sent at once")
            self.edit_status.setStyleSheet(
                "color: %s;" % theme.colors(theme.is_dark())[key].name() if key else "")
        else:
            self.edit_status.setStyleSheet("")

    def _editor(self, label, text):
        """The value of `label` on the device shown: with Allow changes, a typeable list of its
        choices (only those can be entered); a changed value in the accent color with the
        value it replaces after it. None: shown as it is."""
        d = self.shown_device
        if d is None:
            return None
        reading = d.get("comms") or {}
        edits = self.intercom_edits.get(d["id"]) or {}
        ok, note = intercomedit.writable(reading, label)
        before = (intercomedit.values(reading).get(label) or (None, ""))[1]
        changed = label in edits
        c = theme.colors(theme.is_dark())
        if not changed and not (self.allow_changes and ok):
            return None
        box = QWidget()
        row = QHBoxLayout(box)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        if self.allow_changes and ok:
            options = intercomedit.choices(reading, label)
            combo = QComboBox()
            combo.setEditable(True)
            combo.setInsertPolicy(QComboBox.NoInsert)
            combo.addItems(options)
            completer = QCompleter(options, combo)
            completer.setFilterMode(Qt.MatchContains)
            completer.setCaseSensitivity(Qt.CaseInsensitive)
            combo.setCompleter(completer)
            combo.setEditText(text)
            combo.setMinimumWidth(180)
            if changed:  # (its text in the accent color)
                combo.setStyleSheet("QComboBox, QComboBox QLineEdit { color: %s; }"
                                    % c["accent"].name())

            def chosen(_=None, combo=combo):
                value = combo.currentText().strip()
                match = next((o for o in options if o.lower() == value.lower()), None)
                if match is None:  # (only a choice that exists)
                    combo.setEditText(text)
                    return
                self._set_change(label, match, before)
            combo.activated.connect(chosen)
            combo.lineEdit().editingFinished.connect(chosen)
            row.addWidget(combo)
        else:
            value = QLabel(text)
            value.setStyleSheet("color: %s;" % c["accent"].name())
            if note:
                value.setToolTip(note)
            row.addWidget(value)
        if changed:
            was = QLabel("was %s" % before)
            was.setStyleSheet("color: %s;" % c["muted"].name())
            row.addWidget(was)
        row.addStretch(1)
        return box

    def _set_change(self, label, value, before):
        """Keep a change (none when it is the station's value again); show it."""
        d = self.shown_device
        if d is None:
            return
        edits = self.intercom_edits.setdefault(d["id"], {})
        if edits.get(label) == value or (label not in edits and value == before):
            return
        if value == before:
            edits.pop(label, None)
        else:
            edits[label] = value
        if not edits:
            self.intercom_edits.pop(d["id"], None)
        QTimer.singleShot(0, lambda: self._show_device(self.shown_device))

    def _allow_toggled(self, on):
        self.allow_changes = on
        from .glensoundview import GlensoundPage
        from .lacousticsview import LAcousticsPage
        from .lacousticssettings import LAcousticsActionsPage, LAcousticsSettingsPage
        if self.la_switch is not None and self.section in LA_SECTIONS:  # (an LS10's pages)
            for page in self.la_pages.values():
                page.set_editable(on)
            self._update_edit_bar(self.la_switch)
            return
        from .lacousticssettings import LAcousticsStripsPage
        from .wirelessview import WirelessPage
        from .directoutview import DirectOutPage
        if isinstance(self.view, DirectOutPage):  # (kept open)
            self.view.set_editable(on and DIRECTOUT_CONTROL[0])
            self._update_edit_bar(self.shown_device)
            return
        from .gpioview import GpioPage
        if isinstance(self.view, (GlensoundPage, LAcousticsPage, LAcousticsSettingsPage,
                                  LAcousticsActionsPage, LAcousticsStripsPage,
                                  WirelessPage, GpioPage)):  # (kept open)
            self.view.set_editable(on)
            self._update_edit_bar(self.shown_device)
            return
        self._show_device(self.shown_device)

    def _discard_changes(self):
        if self.shown_device is not None:
            self.intercom_edits.pop(self.shown_device["id"], None)
            self._show_device(self.shown_device)

    def _undo_last_send(self):
        """The values from before the last send, as changes to review and send."""
        d = self._edit_target()
        if d is None or not self.last_sent.get(d["id"]):
            return
        if d.get("directout"):  # (sent at once: the value before, by its path)
            for path, (value, text) in self.last_sent.pop(d["id"]).items():
                label, now = self.do_labels.get((d["id"], path), (path, ""))
                self._do_send(d, path, value, label, now)
            return
        if d.get("wireless"):  # (a receiver: sent at once)
            from .wirelessview import WirelessPage
            for label, value in self.last_sent.pop(d["id"]).items():
                if isinstance(self.view, WirelessPage):
                    self.view.show_value(label, value)
                self._wl_send(d, label, value, ask=False)
            return
        if _powersoft_read(d):  # (sent at once)
            from .powersoftview import PowersoftPage
            from .gpioview import GpioPage
            for label, value in self.last_sent.pop(d["id"]).items():
                if isinstance(self.view, (PowersoftPage, GpioPage)):
                    self.view.show_value(label, value)
                self._ps_send(d, label, value)
            return
        if d.get("lacoustics"):  # (sent at once)
            from .lacousticsview import LAcousticsPage
            for label, value in self.last_sent.pop(d["id"]).items():
                if label.startswith("/"):  # (a setting from the Settings page: its path)
                    page = self._la_page("Settings")
                    if page is not None:
                        page.show_value(label, value)
                    self._la_post(d, "set", label, value, None)
                    continue
                if isinstance(self.view, LAcousticsPage):
                    self.view.show_value(label, value)
                self._la_send(d, label, value)
            return
        if (d.get("comms") or {}).get("system") == "glensound" or \
                _preamp_read(d):  # (sent at once)
            from .glensoundview import GlensoundPage
            for label, value in self.last_sent.pop(d["id"]).items():
                if isinstance(self.view, GlensoundPage):
                    self.view.values[label] = value
                    self.view._show(label, value)
                self._gs_send(d, label, value)
            return
        reading = d.get("comms") or {}
        now = intercomedit.values(reading)
        self.intercom_edits[d["id"]] = {
            label: value for label, value in self.last_sent.pop(d["id"]).items()
            if label in now and now[label][1] != value}
        if not self.intercom_edits[d["id"]]:
            self.intercom_edits.pop(d["id"])
        self._show_device(d)
        if self.intercom_edits.get(d["id"]):
            self.reviewChanges.emit(d["id"])

    def sent_changes(self, device_id, before):
        """After Send…: the changes are no longer pending; Undo Last Send can restore
        `before` ({label: value before})."""
        self.intercom_edits.pop(device_id, None)
        if before:
            self.last_sent[device_id] = before
        if self.shown_device is not None and self.shown_device["id"] == device_id:
            self._show_device(self.shown_device)

    def _drop_view(self):
        """Remove a section's own view (another section or device is shown)."""
        self._gs_stop()
        if getattr(self, "view", None) is not None:
            self.view.hide()
            self.view.deleteLater()
        self.view = None

    # --- a Glensound page, a Yamaha preamp's page ------------------------------------------

    def _gs_start(self, view, wire=True):
        """Connect a Glensound or Yamaha preamp page: its controls usable with Allow changes,
        its changes sent, and the device kept connected for live meters while the page is
        shown."""
        d = self.shown_device
        if d is None:
            return
        key, module = _sent_at_once(d)
        if wire:
            view.set_editable(self.allow_changes and (
                PREAMP_CONTROL[0] or not _preamp_read(d)))
            view.changed.connect(lambda label, value, d=d: self._gs_send(d, label, value))
        ip = d[key].get("ip") or (d.get("ips") or [None])[0]
        if ip and self.isVisible() and self.live is None:
            self.live = module.Live(ip, d[key],
                                    lambda r, ip=ip: self.gs_bridge.reading.emit((ip, r)))
            self.live.start()

    def _gs_stop(self):
        if getattr(self, "live", None) is not None:
            self.live.stop()
            self.live = None

    def _gs_reading(self, item):
        """A newer reading from the device shown: kept on the device, shown on its page."""
        from .glensoundview import GlensoundPage
        ip, reading = item
        d = self.shown_device
        if self.live is None or d is None or ip not in (d.get("ips") or []) or \
                not isinstance(self.view, GlensoundPage):
            return
        d[_sent_at_once(d)[0]] = reading
        self.view.refresh(reading)

    def _gs_send(self, d, label, value):
        """Send one change to a Glensound device (on a thread); the result in the changes
        row, the value before kept for Undo Last Send."""
        import threading
        if _preamp_read(d) and not PREAMP_CONTROL[0]:
            return  # (Settings → Beta → Yamaha preamp control is off)
        key, module = _sent_at_once(d)
        reading = d.get(key) or {}
        before = module.values(reading).get(label, (None, ""))[1]
        ip = reading.get("ip") or (d.get("ips") or [None])[0]
        self.gs_note[d["id"]] = ("Sending %s…" % label, None)
        self._update_edit_bar(d)

        def run():
            try:
                module.send(ip, reading, label, value)
                error = ""
            except (module.GlensoundError if key == "comms" else module.RcpError) as err:
                error = str(err)
            self.gs_bridge.sent.emit((d["id"], label, value, before, error))
        threading.Thread(target=run, daemon=True).start()

    def _gs_sent(self, result):
        from .glensoundview import GlensoundPage
        device_id, label, value, before, error = result
        d = self.shown_device
        key, module = _sent_at_once(d or {})
        if error:
            self.gs_note[device_id] = ("Not sent: %s: %s" % (label, error), "error")
            if d is not None and d["id"] == device_id and isinstance(self.view, GlensoundPage):
                self.view.values[label] = before
                self.view._show(label, before)
        else:
            self.gs_note[device_id] = ("Sent: %s" % module.change_text(
                label, before, value), "ok")
            self.last_sent[device_id] = {label: before}
            if d is not None and d["id"] == device_id:
                for row in (d.get(key) or {}).get("settings") or []:
                    if row[1] == label:
                        row[2] = value
        if d is not None and d["id"] == device_id:
            self._update_edit_bar(d)

    # --- a DirectOut processor's pages (#102) ------------------------------------------------

    def _do_ip(self, d):
        ips = (d or {}).get("ips") or [None]
        return ((d or {}).get("directout") or {}).get("ip") or ips[0]

    def _do_start(self, view):
        """Connect a DirectOut page: its controls usable with Allow changes (and Settings →
        Beta → DirectOut control), each change sent at once, and the device kept connected
        while the page is shown (its changes, made here or elsewhere, shown as they come)."""
        from .. import directout
        d = self.shown_device
        if d is None:
            return
        view.set_editable(self.allow_changes and DIRECTOUT_CONTROL[0])
        view.changed.connect(lambda path, value, label, before, d=d:
                             self._do_send(d, path, value, label, before))
        view.command.connect(lambda payload, label, d=d: self._do_command(d, payload, label))
        ip = self._do_ip(d)
        if ip and self.isVisible() and self.live is None:
            self.live = directout.Live(ip, d["directout"], lambda r, ip=ip:
                                       self.gs_bridge.do_reading.emit((ip, r)))
            self.live.start()

    def _do_reading(self, item):
        """A newer reading from the processor shown: kept on the device, shown on its page."""
        from .directoutview import DirectOutPage
        ip, reading = item
        d = self.shown_device
        if self.live is None or d is None or not isinstance(self.view, DirectOutPage) or \
                ip != self._do_ip(d):
            return
        d["directout"] = reading
        self.view.refresh(reading)

    def _do_send(self, d, path, value, label, before_text):
        """Send one change to a DirectOut processor (on a thread); the result in the changes
        row, the value before kept for Undo Last Send."""
        import threading
        from .. import directout
        if not DIRECTOUT_CONTROL[0]:
            return  # (Settings → Beta → DirectOut control is off)
        reading = d.get("directout") or {}
        before = directout.get(reading.get("state") or {}, path)
        ip = self._do_ip(d)
        self.gs_note[d["id"]] = ("Sending %s…" % label, None)
        self._update_edit_bar(d)

        def run():
            try:
                directout.send(ip, path, value)
                error = ""
            except directout.DirectOutError as err:
                error = str(err)
            self.gs_bridge.do_sent.emit((d["id"], path, value, label, (before, before_text),
                                         error))
        threading.Thread(target=run, daemon=True).start()

    def _do_command(self, d, payload, label):
        """Send a command (recall a snapshot, Identify); a recall asks first."""
        import threading
        from .. import directout
        if not DIRECTOUT_CONTROL[0]:
            return
        if payload.startswith("recall_snapshot_") and not self._confirm(
                label, "Every setting on the device changes to the snapshot's."):
            return
        ip = self._do_ip(d)
        self.gs_note[d["id"]] = ("Sending %s…" % label, None)
        self._update_edit_bar(d)

        def run():
            try:
                directout.command(ip, payload)
                error = ""
            except directout.DirectOutError as err:
                error = str(err)
            self.gs_bridge.do_sent.emit((d["id"], None, payload, label, None, error))
        threading.Thread(target=run, daemon=True).start()

    def _do_sent(self, result):
        from .. import directout
        from .directoutview import DirectOutPage
        device_id, path, value, label, before, error = result
        d = self.shown_device
        shown = d is not None and d["id"] == device_id
        if error:
            self.gs_note[device_id] = ("Not sent: %s: %s" % (label, error), "error")
            if shown and isinstance(self.view, DirectOutPage):
                self.view.fill()  # (its value as the device has it)
        elif path is None:  # (a command)
            self.gs_note[device_id] = ("Sent: %s" % label, "ok")
        else:
            setting = path.split("/")[-2].split("_")[-1]
            after = directout.value_text(
                "source" if "routing" in path else setting, value)
            self.gs_note[device_id] = ("Sent: %s" % directout.change_text(
                label, before[1], after), "ok")
            self.last_sent[device_id] = {path: before}
            self.do_labels[(device_id, path)] = (label, after)
            if shown:
                directout.merge(d["directout"].setdefault("state", {}),
                                directout.patch_for(path, value))
        if shown:
            self._update_edit_bar(d)

    # --- an L-Acoustics amplifier's Controls page --------------------------------------------

    def _la_start(self, view, wire=True):
        """Connect an amplifier's Controls page: its controls usable with Allow changes, each
        change sent at once, and the amplifier read while the page is shown (live meters)."""
        from .. import lacoustics
        d = self.shown_device
        if d is None:
            return
        if wire:
            view.set_editable(self.allow_changes)
            view.changed.connect(lambda label, value, d=d: self._la_send(d, label, value))
            view.nameChanged.connect(lambda kind, n, name, d=d: self._rename(d, kind, n, name))
        ip = (d.get("lacoustics") or {}).get("ip") or (d.get("ips") or [None])[0]
        if ip and self.isVisible() and self.live is None:
            self.live = lacoustics.Live(ip, self.lacoustics_logins(ip),
                                        lambda r, ip=ip: self.gs_bridge.la_reading.emit((ip, r)))
            self.live.start()

    def _rename(self, d, kind, number, name):
        """An amplifier's input or output renamed on its Controls page: kept on this computer
        (by its MAC address) and shown at once."""
        if channelnames.rename(d, kind, number, name) and hasattr(self.view, "nameChanged"):
            self.view.refresh(channelnames.apply(self.shown_device or d, self.view.reading))

    def _la_reading(self, item):
        """A newer reading from the amplifier shown: kept on the device, shown on its page (a
        P1's strips: its whole data model, kept for its pages)."""
        from .lacousticsview import LAcousticsPage
        from .lacousticssettings import CACHE, LAcousticsStripsPage
        ip, reading = item
        d = self.shown_device
        if isinstance(self.view, LAcousticsStripsPage) and self.live is not None and \
                d is not None and ip == self._la_ip(d):
            CACHE[ip] = reading
            self.view.refresh(reading)
            return
        if self.live is None or d is None or not isinstance(self.view, LAcousticsPage) or \
                ip != ((d.get("lacoustics") or {}).get("ip") or (d.get("ips") or [None])[0]):
            return
        d["lacoustics"] = reading
        self.view.refresh(channelnames.apply(d, reading))

    def _la_send(self, d, label, value):
        """Send one change to an amplifier (on a thread); the result in the changes row, the
        value before kept for Undo Last Send."""
        import threading
        from .. import lacoustics
        reading = d.get("lacoustics") or {}
        before = lacoustics.values(reading).get(label, "")
        ip = reading.get("ip") or (d.get("ips") or [None])[0]
        logins = self.lacoustics_logins(ip)
        self.gs_note[d["id"]] = ("Sending %s…" % label, None)
        self._update_edit_bar(d)

        def run():
            try:
                lacoustics.send(ip, label, value, logins)
                error = ""
            except (lacoustics.LAcousticsError, ValueError) as err:
                error = str(err)
            self.gs_bridge.la_sent.emit((d["id"], label, value, before, error))
        threading.Thread(target=run, daemon=True).start()

    def _la_sent(self, result):
        from .. import lacoustics
        from .lacousticsview import LAcousticsPage
        device_id, label, value, before, error = result
        d = self.shown_device
        shown = d is not None and d["id"] == device_id
        if error:
            self.gs_note[device_id] = ("Not sent: %s: %s" % (label, error), "error")
            if shown and before and isinstance(self.view, LAcousticsPage):
                self.view.show_value(label, before)
        else:
            self.gs_note[device_id] = ("Sent: %s" % lacoustics.change_text(
                label, before, value), "ok")
            if before:  # (Identify has nothing to put back)
                self.last_sent[device_id] = {label: before}
        if shown:
            self._update_edit_bar(d)

    # --- a Powersoft amplifier's Controls page -----------------------------------------------

    def _ps_ip(self, d):
        return ((d or {}).get("unica") or {}).get("ip") or ((d or {}).get("ips") or [None])[0]

    def _ps_start(self, view, wire=True):
        """Connect an amplifier's Controls page: its controls usable with Allow changes, each
        change sent at once, and the amplifier read while the page is shown (live meters)."""
        from .. import unica
        d = self.shown_device
        if d is None:
            return
        if wire:
            view.set_editable(self.allow_changes)
            view.changed.connect(lambda label, value, d=d: self._ps_send(d, label, value))
            view.nameChanged.connect(lambda kind, n, name, d=d: self._rename(d, kind, n, name))
            view.recordMeters.connect(lambda d=d, view=view: self._ps_record(d, view))
        ip = self._ps_ip(d)
        if ip and self.isVisible() and self.live is None:
            self.live = unica.Live(ip, self.powersoft_login(ip), len(view.meters["outputs"]),
                                   lambda r, ip=ip: self.gs_bridge.ps_reading.emit((ip, r)),
                                   every=0, measure=True)  # (every update: one amp shown)
            self.live.start()

    def _ps_record(self, d, view):
        """Record Meters: RECORD_S s of the amplifier's meter updates to a file the user
        picks, from the connection open for this page."""
        import os
        from PySide6.QtWidgets import QFileDialog
        from .powersoftview import RECORD_S
        if self.live is None:
            view.set_recording(False, "Not read: open while the amplifier is read")
            return
        name = re.sub(r"[^\w.-]+", "-", d.get("name") or "amplifier")
        path, _ = QFileDialog.getSaveFileName(
            self, "Record Meters", os.path.join(os.path.expanduser("~"), "Desktop",
                                                "%s-meters.jsonl" % name),
            "Meter recording (*.jsonl)")
        if not path:
            return
        live = self.live
        try:
            live.record(path)
        except OSError as err:
            view.set_recording(False, "Not saved: %s" % err.strerror)
            return
        view.set_recording(True)

        def done():
            count = live.finish_record()
            try:
                view.set_recording(False, "%d updates saved to %s" % (
                    count or 0, os.path.basename(path)))
            except RuntimeError:  # (the page was closed)
                pass
        QTimer.singleShot(RECORD_S * 1000, self, done)

    def _ps_reading(self, item):
        """A newer reading from the amplifier shown: kept on the device, shown on its page."""
        from .powersoftview import PowersoftPage
        ip, reading = item
        d = self.shown_device
        if self.live is None or d is None or not isinstance(self.view, PowersoftPage) or \
                ip != self._ps_ip(d):
            return
        if "error" in reading:  # (why it is not read: in the changes row until it is)
            note = (self.gs_note.get(d["id"]) or ("",))[0]
            if reading["error"]:
                self.gs_note[d["id"]] = ("Not read: Powersoft API: %s" % reading["error"],
                                         "error")
            elif note.startswith("Not read: "):
                del self.gs_note[d["id"]]
            self._update_edit_bar(d)
        amp = d.setdefault("unica", {})
        kept = {k: reading[k] for k in ("outputs", "inputs", "standby", "standby_gpi",
                                        "matrix", "gpio") if reading.get(k) is not None}
        amp["controls"] = dict(amp.get("controls") or {}, **kept)  # (GPIO kept: its page)
        if reading.get("health"):
            amp["health"] = reading["health"]
        if reading.get("standby") is not None:
            amp["standby"] = reading["standby"]
        self.view.refresh(channelnames.apply(d, dict(self.view.reading, **reading)))

    def _ps_send(self, d, label, value):
        """Send one change to an amplifier (on a thread); the result in the changes row, the
        value before kept for Undo Last Send."""
        import threading
        from .. import unica
        controls = (d.get("unica") or {}).get("controls") or {}
        before = dict(unica.values(controls), **unica.gpio_values(controls.get("gpio"))).get(
            label, "")
        ip = self._ps_ip(d)
        login = self.powersoft_login(ip)
        self.gs_note[d["id"]] = ("Sending %s…" % label, None)
        self._update_edit_bar(d)

        def run():
            try:
                unica.send(ip, label, value, *login)
                error = ""
            except Exception as err:  # (refused, no answer, a value out of range)
                error = str(err)
            self.gs_bridge.ps_sent.emit((d["id"], label, value, before, error))
        threading.Thread(target=run, daemon=True).start()

    def _ps_sent(self, result):
        from .. import unica
        from .powersoftview import PowersoftPage
        device_id, label, value, before, error = result
        d = self.shown_device
        shown = d is not None and d["id"] == device_id
        if error:
            self.gs_note[device_id] = ("Not sent: %s: %s" % (label, error), "error")
            from .gpioview import GpioPage
            if shown and before and isinstance(self.view, (PowersoftPage, GpioPage)):
                self.view.show_value(label, before)
        else:
            self.gs_note[device_id] = ("Sent: %s" % unica.change_text(label, before, value),
                                       "ok")
            if shown:  # (a GPIO setting: kept, for the page and Undo Last Send)
                unica.gpio_change((d.get("unica") or {}).get("controls"), label, value)
            if before:  # (Identify has nothing to put back)
                self.last_sent[device_id] = {label: before}
        if shown:
            self._update_edit_bar(d)

    # --- a wireless receiver's Controls page (#68) -------------------------------------------

    def _wl_start(self, view, wire=True):
        """Connect a receiver's Controls page: its controls usable with Allow changes, each
        change sent at once, the receiver read while the page is shown (live meters)."""
        from .. import wireless
        d = self.shown_device
        if d is None:
            return
        if wire:
            view.set_editable(self.allow_changes)
            view.changed.connect(lambda label, value, d=d: self._wl_send(d, label, value))
        ip = (d.get("ips") or [None])[0]
        system = (d.get("wireless") or {}).get("system") or "shure"
        if ip and self.isVisible() and self.live is None:
            self.live = wireless.Live(ip, system, lambda r, ip=ip:
                                      self.gs_bridge.wl_reading.emit((ip, r)))
            self.live.start()

    def _wl_reading(self, item):
        from .wirelessview import WirelessPage
        ip, reading = item
        d = self.shown_device
        if self.live is None or d is None or ip not in (d.get("ips") or []) or \
                not isinstance(self.view, WirelessPage):
            return
        d["wireless"] = reading
        self.view.refresh(reading)

    def _wl_send(self, d, label, value, ask=True):
        """Send one change to a receiver (on a thread); a new frequency is asked about first."""
        import threading
        from .. import wireless
        from .wirelessview import WirelessPage
        reading = d.get("wireless") or {}
        before = wireless.values(reading).get(label, "")
        if ask and label.endswith(" Frequency") and not self._confirm(
                "%s: %s → %s" % (label, before or "?", value),
                "changes what the transmitter must be on: a wrong frequency can drop the mic"):
            if isinstance(self.view, WirelessPage):
                self.view.show_value(label, before)
            return
        ip = (d.get("ips") or [None])[0]
        system = reading.get("system") or "shure"
        self.gs_note[d["id"]] = ("Sending %s…" % label, None)
        self._update_edit_bar(d)

        def run():
            try:
                wireless.send(ip, system, label, value)
                error = ""
            except (wireless.WirelessError, ValueError) as err:
                error = str(err)
            self.gs_bridge.wl_sent.emit((d["id"], label, value, before, error))
        threading.Thread(target=run, daemon=True).start()

    def _wl_sent(self, result):
        from .wirelessview import WirelessPage
        device_id, label, value, before, error = result
        d = self.shown_device
        shown = d is not None and d["id"] == device_id
        if error:
            self.gs_note[device_id] = ("Not sent: %s: %s" % (label, error), "error")
            if shown and before and isinstance(self.view, WirelessPage):
                self.view.show_value(label, before)
        else:
            self.gs_note[device_id] = ("Sent: %s" % ("Identify" if label == "Identify" else
                                                     "%s: %s → %s" % (label, before or "?",
                                                                      value)), "ok")
            if before and label != "Identify":
                self.last_sent[device_id] = {label: before}
        if shown:
            self._update_edit_bar(d)

    # --- an L-Acoustics device's Settings and Actions (every setting and action) -----------

    def _edit_target(self):
        """What the changes row is about: the device shown, or the LS10 shown on its Settings
        or Actions."""
        if self.shown_device is not None:
            return self.shown_device
        return self.la_switch if self.section in LA_SECTIONS else None

    @staticmethod
    def _la_ip(target):
        return ((target or {}).get("lacoustics") or {}).get("ip") or \
            ((target or {}).get("ips") or [None])[0]

    def _la_page(self, kind):
        """The Settings or Actions page shown, or None."""
        from .lacousticssettings import (LAcousticsActionsPage, LAcousticsSettingsPage,
                                         LAcousticsStripsPage)
        cls = (LAcousticsSettingsPage, LAcousticsStripsPage) if kind == "Settings" else \
            LAcousticsActionsPage
        if isinstance(self.view, cls):
            return self.view
        page = self.la_pages.get(kind)
        return page if isinstance(page, cls) else None

    def _la_switch_fill(self, sw):
        """An LS10 (read over its HTTP API): its Settings and Actions sections; another
        switch: none."""
        ls10 = sw is not None and sw.get("read_over") == "HTTP API"
        names = [n for n, _ in SECTIONS]
        for name in LA_SECTIONS:
            self.sections.buttons[names.index(name)].setVisible(ls10)
        if not ls10:
            self.la_switch = None
            for page in self.la_pages.values():
                page.deleteLater()
            self.la_pages = {}
            if self.section in LA_SECTIONS:
                self.show_section("Ports")
            return
        self.la_switch = {"id": sw["id"], "name": sw["name"], "ips": [sw["ip"]],
                          "lacoustics": {"ip": sw["ip"]}}
        self._la_switch_pages()
        if self.section in LA_SECTIONS:
            self.edit_bar.show()
            self._update_edit_bar(self.la_switch)

    def _la_switch_pages(self):
        from .lacousticssettings import CACHE, LAcousticsActionsPage, LAcousticsSettingsPage
        target = self.la_switch
        data = CACHE.get(self._la_ip(target))
        for name, cls in (("Settings", LAcousticsSettingsPage),
                          ("Actions", LAcousticsActionsPage)):
            old = self.la_pages.pop(name, None)
            if old is not None:
                old.hide()
                old.deleteLater()
            page = cls(data, editable=self.allow_changes)
            self.parts[name].layout().addWidget(page)
            self.la_pages[name] = page
            self._la_page_start(page, target)

    def _la_page_start(self, view, target):
        """Connect a Settings or Actions page: its changes sent (Allow changes); the device's
        data model read when not read yet."""
        from .. import lacoustics
        from .lacousticssettings import CACHE, LAcousticsStripsPage
        if target is None:
            return
        view.set_editable(self.allow_changes)
        if hasattr(view, "entries"):  # (Settings, or a P1's strips)
            view.changed.connect(lambda path, text, t=target: self._la_set(t, path, text))
        else:
            view.run.connect(lambda path, body, t=target: self._la_run(t, path, body))
        ip = self._la_ip(target)
        if ip and ip not in CACHE:
            self._la_fetch(ip)
        elif ip and isinstance(view, LAcousticsStripsPage) and self.isVisible() and \
                self.live is None:  # (its meters live while shown)
            self.live = lacoustics.Live(ip, self.lacoustics_logins(ip), lambda data, ip=ip:
                                        self.gs_bridge.la_reading.emit((ip, data)), raw=True)
            self.live.start()

    def _la_fetch(self, ip):
        import threading
        from .. import lacoustics
        from .lacousticssettings import CACHE
        if ip in self.la_reading_ips:
            return
        self.la_reading_ips.add(ip)
        logins = self.lacoustics_logins(ip)

        def run():
            try:
                CACHE[ip] = lacoustics.read(ip, logins)[0]
                error = ""
            except lacoustics.LAcousticsError as err:
                error = str(err)
            self.gs_bridge.la_api.emit((ip, error))
        threading.Thread(target=run, daemon=True).start()

    def _la_api_read(self, item):
        """A device's data model read: its Settings and Actions pages shown again with it."""
        ip, error = item
        self.la_reading_ips.discard(ip)
        target = self._edit_target()
        if error:
            if target is not None and self._la_ip(target) == ip:
                self.gs_note[target["id"]] = ("Not read: %s" % error, "error")
                self._update_edit_bar(target)
            return
        if self.la_switch is not None and self._la_ip(self.la_switch) == ip:
            self._la_switch_pages()
        d = self.shown_device
        if d is not None and self._la_ip(d) == ip and hasattr(self.view, "data") and \
                self.other_section in (self.other_names or []):
            self._other_section(self.other_names.index(self.other_section))

    def _confirm(self, what, why):
        """Ask before a change that can cut the device off or lose its setup."""
        return QMessageBox.question(
            self, "Send Change", "%s\n\nThis %s. Send it?" % (what, why),
            QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel) == QMessageBox.Yes

    def _la_set(self, target, path, text):
        """A setting changed on the Settings page: checked, asked about when risky, sent."""
        from .. import lacoustics
        page = self._la_page("Settings")
        if page is None:
            return
        entry = page.entries.get(path)
        before = page.value(path)
        try:
            value = lacoustics.parse(entry, text)
        except ValueError as err:
            self.gs_note[target["id"]] = ("Not sent: %s: %s" % (lacoustics.label(path), err),
                                          "error")
            self._update_edit_bar(target)
            page.show_value(path, before)
            return
        why = lacoustics.risk(path)
        if why and not self._confirm("%s: %s → %s" % (
                lacoustics.label(path), lacoustics.shown(before), lacoustics.shown(value)),
                why):
            page.show_value(path, before)
            return
        self._la_post(target, "set", path, value, before)

    def _la_run(self, target, path, body):
        """An action from the Actions page: asked about when risky, then sent."""
        from .. import lacoustics
        thing, verb = lacoustics.action_words(path)
        if isinstance(body, dict):  # (IP addresses: each one checked)
            try:
                for side in body.values():
                    for key in ("address", "netmask", "gateway"):
                        lacoustics.parse((path, "rw", "type_ip", None, None), side[key])
            except (ValueError, KeyError) as err:
                self.gs_note[target["id"]] = ("Not sent: %s: %s" % (thing, err), "error")
                self._update_edit_bar(target)
                return
        why = lacoustics.risk(path)
        number = " %s" % body if isinstance(body, int) and not isinstance(body, bool) else ""
        if why and not self._confirm("%s %s%s" % (verb, thing, number), why):
            return
        self._la_post(target, "run", path, body, None)

    def _la_post(self, target, kind, path, value, before):
        import threading
        from .. import lacoustics
        ip = self._la_ip(target)
        logins = self.lacoustics_logins(ip)
        self.gs_note[target["id"]] = ("Sending…", None)
        self._update_edit_bar(target)

        def run():
            try:
                lacoustics.post(ip, "/api" + path, value, logins)
                error = ""
            except lacoustics.LAcousticsError as err:
                error = str(err)
            self.gs_bridge.la_done.emit((kind, target["id"], path, value, before, error))
        threading.Thread(target=run, daemon=True).start()

    def _la_done(self, result):
        from .. import lacoustics
        kind, target_id, path, value, before, error = result
        target = self._edit_target()
        page = self._la_page("Settings")
        if kind == "set":
            name = lacoustics.label(path)
            if error:
                self.gs_note[target_id] = ("Not sent: %s: %s" % (name, error), "error")
                if page is not None and before is not None:
                    page.show_value(path, before)
            else:
                self.gs_note[target_id] = ("Sent: %s" % lacoustics.change_text(
                    name, lacoustics.shown(before), lacoustics.shown(value)), "ok")
                if page is not None:
                    page.show_value(path, value)
                if before is not None:
                    self.last_sent[target_id] = {path: before}
        else:
            thing, verb = lacoustics.action_words(path)
            self.gs_note[target_id] = (("Not done: %s %s: %s" % (verb, thing, error), "error")
                                       if error else ("Done: %s %s" % (verb, thing), "ok"))
        if target is not None and target["id"] == target_id:
            self._update_edit_bar(target)

    def _drop_panel(self):
        """Remove the Dante settings panel (another device is shown, or none)."""
        if self.panel is not None:
            self.panel.stop()
            self.panel.hide()
            self.panel.deleteLater()
        self.panel = None
        self.panel_device = None

    def rebuild_panel(self):
        """Make the Dante settings panel again (Settings → Beta changed what it allows)."""
        self._drop_panel()
        if self.shown_device is not None and self.isVisible():
            self._show_device(self.shown_device)

    def hideEvent(self, event):
        """Hidden: a Glensound device is let go (its meters stop)."""
        super().hideEvent(event)
        self._gs_stop()

    def showEvent(self, event):
        """Shown: a Dante settings page waiting for the page to be shown is made now; a
        Glensound page is connected again."""
        super().showEvent(event)
        from .glensoundview import GlensoundPage
        from .lacousticsview import LAcousticsPage
        from .powersoftview import PowersoftPage
        if isinstance(self.view, GlensoundPage) and self.live is None:
            self._gs_start(self.view, wire=False)
        elif isinstance(self.view, PowersoftPage) and self.live is None:
            self._ps_start(self.view, wire=False)
        elif isinstance(self.view, LAcousticsPage) and self.live is None:
            self._la_start(self.view, wire=False)
        elif self.live is None and type(self.view).__name__ in ("WirelessPage",
                                                                "TimelinePage"):
            self._wl_start(self.view, wire=False)
        if self.shown_device is not None and self.panel is None and \
                self.other_section in [e[2] for e in self.tab_entries if e[0] == "dante"]:
            self._show_device(self.shown_device)

    def _other_section(self, index):
        """Show one of another device's sections: a table, or a page of a Dante device's
        settings."""
        names = self.other_names
        if not names:
            return
        self.other_section = names[index]
        if self.other_sections is not None:
            self.other_sections.buttons[index].setChecked(True)
        kind, k = self.tab_entries[index][:2]
        # An intercom section is never squeezed (it scrolls); a Dante settings page fits the
        # window as it is (its word-wrapped notes would make the page too tall).
        self.device_page.layout().setSizeConstraint(
            QVBoxLayout.SetDefaultConstraint if kind == "dante" else
            QVBoxLayout.SetMinimumSize)
        if kind == "dante":  # a Dante settings page
            self._drop_view()
            self.device_note.hide()
            self.device_table.hide()
            d = self.shown_device
            if self.panel is None and d is not None and self.isVisible():
                self.panel = self.settings_panel(d)
                self.panel_device = d["id"]
                self.device_page.layout().insertWidget(2, self.panel, 1)
            if self.panel is not None:
                self.panel.show()
                self.panel.show_page(k)
            return
        if self.panel is not None:
            self.panel.hide()
        section = self.other[k]
        self._drop_view()
        if section.get("view"):  # (Clear-Com: a list and the selected one, not a table)
            self.device_table.hide()
            self.device_note.setText(section["note"])
            self.device_note.setVisible(bool(section["note"]))
            key = ((self.shown_device or {}).get("id"), section["name"])
            self.view = section["view"](self.view_selected.get(key))
            self.view.selectedChanged.connect(
                lambda name, key=key: self.view_selected.__setitem__(key, name))
            self.device_page.layout().insertWidget(2, self.view)
            from .glensoundview import GlensoundPage
            from .lacousticsview import LAcousticsPage
            from .lacousticssettings import (LAcousticsActionsPage, LAcousticsSettingsPage,
                                             LAcousticsStripsPage)
            from .powersoftview import PowersoftPage
            from .directoutview import DirectOutPage
            from .gpioview import GpioPage
            if isinstance(self.view, DirectOutPage):
                self._do_start(self.view)
            elif isinstance(self.view, GlensoundPage):
                self._gs_start(self.view)
            elif isinstance(self.view, PowersoftPage):
                self._ps_start(self.view)
            elif isinstance(self.view, GpioPage):
                d = self.shown_device
                self.view.set_editable(self.allow_changes)
                self.view.changed.connect(lambda label, value, d=d: self._ps_send(d, label,
                                                                                  value))
            elif isinstance(self.view, LAcousticsPage):
                self._la_start(self.view)
            elif isinstance(self.view, (LAcousticsSettingsPage, LAcousticsActionsPage,
                                        LAcousticsStripsPage)):
                self._la_page_start(self.view, self.shown_device)
            else:
                from .wirelesstime import TimelinePage
                from .wirelessview import WirelessPage
                if isinstance(self.view, WirelessPage):
                    self._wl_start(self.view)
                elif isinstance(self.view, TimelinePage):  # (read every second: its lanes)
                    self._wl_start(self.view, wire=False)
            return
        empty_model(self.device_model)
        self.device_model.setHorizontalHeaderLabels(section["columns"])
        for row in section["rows"]:
            self.device_model.appendRow([_DeviceItem(text, mark) for text, mark in row])
        self.device_note.setText(section["note"])
        self.device_note.setVisible(bool(section["note"]))
        self.device_table.setVisible(bool(section["rows"]))
        editing = self._editing(self.shown_device)
        for column, label in section.get("edit") or [] if editing else []:
            if column not in section["columns"]:
                continue
            col = section["columns"].index(column)
            proxy = self.device_table.model()
            for r, row in enumerate(section["rows"]):
                widget = self._editor(label % row[0][0], row[col][0])
                if widget is not None:
                    source = self.device_model.index(r, col)
                    hint = widget.sizeHint()  # (room for its list: the fitter keeps it)
                    self.device_model.itemFromIndex(source).setSizeHint(
                        QSize(hint.width() + 8, hint.height() + 2))
                    self.device_table.setIndexWidget(proxy.mapFromSource(source), widget)
                    self.fitted_section = None  # (fitted again: room for the lists)
        # The device's own order (a list of settings has no other), until a heading is clicked.
        self.device_table.model().sort(-1)
        self.device_table.horizontalHeader().setSortIndicator(-1, Qt.AscendingOrder)
        self.device_table.setSortingEnabled(section["columns"][-2:] != ["Setting", "Value"])
        key = (self.shown_device or {}).get("id"), section["name"]
        fitter = getattr(self.device_table, "fitter", None)
        if fitter is not None and key != getattr(self, "fitted_section", None):
            fitter.fitted = None  # another device or section: fitted to it
        self.fitted_section = key
        _fit(self.device_table, self.device_page.width() or self.width())

    def select_port(self, index, scroll=True):
        """Select a port (from the front panel, the list, or with Show Switch Port): select its
        row, scroll it into view (unless `scroll` is False: an update keeping the selection),
        and highlight the port on the front panel."""
        index = str(index)
        sw = self.current()
        self.picked_port = (sw["id"], index) if sw else None
        if scroll and self.section != "Ports":
            self.show_section("Ports")
        model = self.ports_table.model()
        for row in range(model.rowCount()):
            if str(model.index(row, 0).data(PORT_ROLE)) == index:
                self.ports_table.selectRow(row)
                if scroll:
                    rect = self.ports_table.visualRect(model.index(row, 0))
                    spot = self.ports_table.mapTo(self.scroll.widget(), rect.center())
                    self.scroll.ensureVisible(spot.x(), spot.y(), 0, 80)
                break
        self.faceplate.select(index)

    def _port_clicked(self, index):
        """A port picked in the list: kept across updates, and shown on the front panel."""
        port = index.sibling(index.row(), 0).data(PORT_ROLE)
        if port is not None:
            self.select_port(port, scroll=False)

    def _summary(self, sw):
        """The summary line above the switch's tables (rich text, in the secondary color)."""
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
            parts.append("no VLAN table (no Q-BRIDGE-MIB over SNMP)")
        return "<span style='color:%s'>%s</span>" % (muted, "  ·  ".join(
            p.replace("&", "&amp;").replace("<", "&lt;") for p in parts))

    def _connected(self, sw):
        """ifIndex (text) -> [(name, device id or None)] connected to each port."""
        return connected_ports(self.model, sw)

    def _fill_ports(self, sw):
        """Fill the Ports table: a row per port, colored where something needs attention."""
        connected = self._connected(sw)
        ports = sw["ports"]
        self.dante_ids = {d["id"] for d in self.model["devices"] if d.get("dante")}
        # A port's worst issue in Errors, found by "<switch> <port>" in the issue's text.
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
                continue  # large switches: omit unused ports that are down
            mode = port.get("mode")
            if index in lags:
                mode = "LAG"
            native = topology.native_vlan(port)
            status = "Disabled" if port.get("admin_up") is False else \
                "Up" if port.get("up") else "Down"
            link = status
            if port.get("shut_down"):
                status = link = "Shut down"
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
                _Item("On" if port.get("eee") else ""),
                _Item(TRUST_TEXT.get(port.get("qos_trust"), port.get("qos_trust") or "")),
                _Item(str(port["in_errors"]) if port.get("in_errors") else "",
                      port.get("in_errors") or 0),
                _Item(str(port["out_discards"]) if port.get("out_discards") else "",
                      port.get("out_discards") or 0),
            ]
            # The port's own name and description (as the switch names it) in the tooltip.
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
            if port.get("shut_down"):
                values[2].setForeground(QColor(theme.STATUS["error"]))
                values[2].setToolTip("Shut down by the switch: %s" % port["shut_down"])
            if mode == "trunk":
                values[3].setForeground(QColor(theme.STATUS["info"]))
            if native:  # its untagged VLAN in the VLAN's color (Settings → Switches → VLANs)
                paint_vlan(values[4], vlan_color(sw, native))
            sev = problems.get(index)
            if sev:
                values[0].setIcon(_dot(theme.STATUS[sev]))
                tip = values[0].toolTip()
                values[0].setToolTip((tip + "\n" if tip else "") + "Listed in Errors")
            if port.get("in_errors"):
                values[12].setForeground(QColor(theme.STATUS["error"]))
            if port.get("out_discards"):
                values[13].setForeground(QColor(theme.STATUS["warning"]))
            if port.get("eee"):
                values[10].setForeground(QColor(theme.STATUS["warning"]))
            dante_here = any(i and i in self.dante_ids for _, i in on)
            if dante_here and port.get("qos_trust") not in (None, "DSCP"):
                values[11].setForeground(QColor(theme.STATUS["warning"]))
            cable = port.get("cable") or {}
            if cable.get("status") in ("open", "short") or (cable.get("max_m") or 0) > 90:
                values[8].setForeground(QColor(theme.STATUS["warning"]))
            if status == "Up" and (port.get("duplex") == "half" or
                                   (port.get("speed") or 1000) < 1000):
                values[2].setForeground(QColor(theme.STATUS["warning"]))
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
                                        else " (this switch standing by)")
                elif igmp.get("querier"):
                    querier = "Enabled, not querying"
                else:
                    querier = "None"
            untagged = vlan.get("untagged") or []
            tagged = vlan.get("tagged") or []
            values = [_Item(vid, int(vid)), _Item(vlan.get("label") or ""),
                      _Item(vlan.get("name") or ""),
                      _Item(port_list(sw, untagged), len(untagged)),
                      _Item(port_list(sw, tagged), len(tagged)),
                      _Item(snoop), _Item(querier), _Item(vlan.get("usage") or "")]
            paint_vlan(values[1], vlan.get("color"))
            if igmp.get("snooping") and querier == "None":
                values[6].setForeground(QColor(theme.STATUS["error"]))
                values[6].setToolTip("No IGMP querier on this VLAN")
            self.vlans_model.appendRow(values)

    def _fill_stats(self, sw):
        """Fill the Statistics table, and the note above it, from each port's packet counters."""
        connected = self._connected(sw)
        counted = 0
        for index, port in sorted(sw["ports"].items(), key=lambda kv: int(kv[0])):
            st = port.get("stats")
            if not st:
                continue
            counted += 1
            on = connected.get(index, [])
            # Broadcast as a share of all the packets the port has received.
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
                values[5].setToolTip("Over 1% broadcast")
            if discards:
                values[6].setForeground(QColor(theme.STATUS["warning"]))
            if errors:
                values[7].setForeground(QColor(theme.STATUS["error"]))
            self.stats_model.appendRow(values)
        self.stats_note.setText(
            "Packets per port since %s started (%s). Audio is mostly multicast; check any "
            "port with broadcast above 1%% of incoming packets." % (
                sw["name"], "up %s" % (sw.get("info") or {}).get("uptime")
                if (sw.get("info") or {}).get("uptime") else "uptime unknown")
            if counted else "%s does not report port packet counts over SNMP." % sw["name"])

    def _fill_config(self, sw):
        """The Config section: the running configuration read over SSH, or why there is
        none."""
        config = sw.get("running_config") or ""
        if config:
            self.config_note.setText("Read over the command line as the switch reported it. "
                                     "Passwords and SNMP communities are hidden.")
        else:
            self.config_note.setText("Read over SNMP: the configuration text is read only over "
                                     "SSH (Settings → Switches → SSH / Telnet, with a switch "
                                     "login).")
        self.config_text.setText(config)
        self.config_text.setVisible(bool(config))

    def _fill_health(self, sw):
        """Fill Health: SYSTEM (CPU, uptime, PoE), SENSORS (each reading and its state, a
        problem in colored text) and SFP MODULES (type, wavelength, latch color); an empty
        state when the switch reports none of them."""
        self.health_switch = sw
        health = sw.get("health") or {}
        info = sw.get("info") or {}
        poe = sw.get("poe") or {}
        cpu = health.get("cpu")
        values = {"CPU": ("%d%%" % cpu, "warning" if cpu >= topology.BUSY_CPU else None)
                  if cpu is not None else None,
                  "Uptime": (info["uptime"], None) if info.get("uptime") else None,
                  "PoE": ("%d of %d W" % (poe.get("used_w") or 0, poe["power_w"]), None)
                  if poe.get("power_w") else None}
        muted = self.colors["muted"].name() if self.colors else "#888"
        for label, (name, value) in self.health_values.items():
            shown = values[label]
            name.setStyleSheet("color: %s;" % muted)
            name.setVisible(shown is not None)
            value.setVisible(shown is not None)
            if shown:
                value.setText(shown[0])
                value.setStyleSheet("color: %s;" % theme.STATUS[shown[1]] if shown[1] else "")
        has_system = any(values.values())
        self.health_system_head.setVisible(has_system)
        self.health_system.setVisible(has_system)
        # Its SFP modules: type, wavelength and the color of their latch.
        optics = health.get("optics") or []
        for found in optics:
            row = [_Item(found.get("name") or "SFP"),
                   _Item(found["fiber"] + (" (one-fiber BiDi)" if found.get("bidi") else "")),
                   _Item("%d nm" % found["wavelength"], found["wavelength"]),
                   _Item(found["color"].capitalize())]
            row[3].setIcon(_dot(colorcode.PALETTE.get(found["color"], "#888888")))
            row[3].setToolTip("Typical latch color for %d nm. Module: %s"
                              % (found["wavelength"], found.get("text", "")))
            self.optics_model.appendRow(row)
        sensors = health.get("sensors") or []
        for reading in sensors:
            kind = reading["kind"]
            unit = reading.get("unit") or ""
            value = reading["value"]
            text = reading.get("text")
            if text is None:
                text = (units.temp(value) if kind == "temperature" and unit == "°C" else
                        ("%d %s" % (value, unit) if kind == "fan" else
                         "%g %s" % (value, unit)).strip())
            state, severity = reading.get("state") or "OK", reading.get("severity")
            if severity:
                pass  # (the switch's own state: "Failed", "Critical")
            elif not reading.get("ok", True):
                state, severity = "Fault", "error"
            elif kind == "temperature" and value > topology.HOT_C:
                state, severity = "Hot", "warning"
            elif kind == "fan" and value == 0:
                state, severity = "Stopped", "warning"
            elif kind == "optic_rx" and value < topology.WEAK_RX_DBM:
                state, severity = "Weak light", "warning"
            row = [_Item(reading.get("name") or ""),
                   _Item(SENSOR_KIND_TEXT.get(kind, kind.replace("_", " ").capitalize())),
                   _Item(text, value if value is not None else -1), _Item(state)]
            if kind == "temperature":
                row[2].setToolTip("Click: temperature history")
            if severity:  # (colored text, no mark: the design's status in a cell)
                for item in (row[2], row[3]):
                    item.setForeground(QColor(theme.STATUS[severity]))
                limit = {"Hot": "Over %s" % units.temp(topology.HOT_C),
                         "Weak light": "Under %g dBm" % topology.WEAK_RX_DBM}.get(state)
                if limit:
                    row[3].setToolTip(limit)
            self.health_model.appendRow(row)
        for widget in (self.health_sensors_head, self.health_table):
            widget.setVisible(bool(sensors))
        for widget in (self.health_optics_head, self.optics_table):
            widget.setVisible(bool(optics))
        self.health_empty.setVisible(not sensors and not optics)
        self.health_empty.detail.setText(
            "%s reports no temperatures, fans, power supplies or SFP modules over SNMP." %
            sw["name"])

    def _fit(self):
        """Size every table to the page's width."""
        width = self.scroll.viewport().width()
        for table in (self.ports_table, self.vlans_table, self.stats_table, self.health_table,
                      self.optics_table):
            _fit(table, width)

    def eventFilter(self, watched, event):
        """Refit the tables when the page changes width."""
        # Fit to the space actually available: the scroll area's viewport, once it is sized.
        if watched is self.scroll.viewport() and event.type() == QEvent.Resize and self.model \
                and event.size().width() != event.oldSize().width():
            self._fit()
        # Another device's table: to the width of its page (the last column fills it), again
        # whenever that changes, so that it ends at the page's edge.
        if watched is getattr(self, "device_page", None) and event.type() == QEvent.Resize \
                and event.size().width() != event.oldSize().width() and \
                self.device_table.isVisible():
            _fit(self.device_table, event.size().width())
        return False

    def _port_menu(self, pos):
        """Right-click on a port with a device on it: request that device's menu."""
        device = self.ports_table.indexAt(pos).data(Qt.UserRole)
        if device:
            self.deviceMenu.emit(device, self.ports_table.viewport().mapToGlobal(pos))

    def show_port_errors(self, port):
        """A port's error and discard counters, each with what it usually means: its Port
        Details window."""
        self.show_port_details(port)

    def show_port_details(self, port):
        """The Port Details window for a port of the switch shown (portdetails.py): its link,
        VLANs, PoE, what is connected, traffic and errors by type."""
        from .portdetails import PortDetailsWindow
        sw = self.current()
        info = (sw or {}).get("ports", {}).get(str(port))
        if info is None:
            return
        connected = self._connected(sw).get(str(port), [])
        window = PortDetailsWindow(sw, str(port), info, connected, PORT_COUNTERS,
                                   self.deviceActivated.emit, self)
        window.setAttribute(Qt.WA_DeleteOnClose)
        window.show()
        self.port_window = window  # (kept while open)

    def _health_clicked(self, index):
        """A temperature sensor's row: the switch's Temperature History."""
        sw = getattr(self, "health_switch", None)
        if sw and sw.get("id") and index.siblingAtColumn(1).data() == \
                SENSOR_KIND_TEXT["temperature"]:
            from .tempview import open_history
            open_history(sw["id"], sw.get("name") or "")

    def _stats_double_clicked(self, index):
        """Double-click a port in Statistics: its Port Details."""
        self._port_double_clicked(index)

    def _port_double_clicked(self, index):
        """Double-click a port: its Port Details (a device on it opens from there, or with
        a right-click)."""
        port = index.sibling(index.row(), 0).data(PORT_ROLE)
        if port is not None and self.current():
            self.show_port_details(port)


def _fit(table, width):
    """Size a table to the page: every row shown, empty columns hidden, and the columns fitted
    to `width` (see tablefit) unless the user has resized them."""
    model = table.model()
    header = table.horizontalHeader()
    # Hide empty columns (but never the first, nor any in an empty table).
    for c in range(header.count()):
        empty = c > 0 and not any(model.index(r, c).data() for r in range(model.rowCount()))
        table.setColumnHidden(c, empty and model.rowCount() > 0)
    fitter = getattr(table, "fitter", None) or tablefit.fit(table)
    if not fitter.page:  # (the page scrolls, not the table)
        fitter.page = True
        table.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    fitter.refit(width)
    table.resizeRowsToContents()
    height = header.sizeHint().height()
    height += sum(table.rowHeight(r) for r in range(model.rowCount()))
    table.setFixedHeight(height + 2 * table.frameWidth())


def _dot(color):
    """A small round icon in this color (from window, imported late to avoid a circular import)."""
    from .window import dot_icon
    return dot_icon(color)


# --- The faceplate: the switch's ports as they appear on its front ------------------------------

PORT_W, PORT_H, PORT_GAP, GROUP_GAP = 44, 36, 6, 16
BAND = 6  # the height of the bands across a port: its untagged VLAN (top), trunk or LAG (bottom)
VLAN_BAND = BAND
DIVIDER = 0.75  # the dark line between a band and the rest of the port
KEY_ROW = 20  # the height of a row of the key under the panel
PANEL_TOP = 2  # the panel's top edge (directly under the Front Panel heading)
FAST = ("te", "xe", "xg", "fo", "hu", "tw", "sfp")  # fiber / uplink ports, in a block of their own


def connected_ports(model, sw):
    """ifIndex (text) -> [(name, device id or None)] connected to each port of switch `sw`:
    the switches linked to it ("↔ SW-2 Port 9"), then the devices on it."""
    out = {}
    names = {s["id"]: s["name"] for s in model.get("switches") or []}
    for link in model.get("links") or []:
        for end, other in ((link["a"], link["b"]), (link["b"], link["a"])):
            if end["switch"] == sw["id"]:
                label = "↔ %s" % names.get(other["switch"], other["switch"])
                if other.get("port"):
                    label += " %s" % other["port"]
                out.setdefault(str(end["if"]), []).append((label, None))
    for d in model.get("devices") or []:
        for a in d.get("attachments") or []:
            if a["switch"] == sw["id"]:
                out.setdefault(str(a["if"]), []).append((d["name"], d["id"]))
    return out


def key_entries(switches, ports, c):
    """The faceplate key's entries [(label, color)]: link states, modes, errors, PoE (when a
    port delivers power), then each colored VLAN untagged on these ports (the band across a
    port's top), by its number."""
    key = [("1 Gb/s or more", c["ok"]), ("Slower / half duplex", c["warning"]),
           ("No link", c["faint"]), ("Trunk", c["info"]), ("LAG", c["multicast"]),
           ("Errors", c["error"])]
    if any((port.get("poe") or {}).get("status") == "delivering power" for port in ports):
        key.append(("PoE", None))
    used = sorted({topology.native_vlan(port) for port in ports} - {None, 0},
                  key=lambda v: int(v) if str(v).isdigit() else 0)
    for vid in used:
        for sw in switches:
            color = QColor(vlan_color(sw, vid))
            if color.isValid():
                label = ((sw.get("vlans") or {}).get(str(vid)) or {}).get("label")
                key.append(("VLAN %s%s" % (vid, " %s" % label if label else ""), color))
                break
    return key


def key_rows(key, width):
    """The key's entries in rows that fit `width`."""
    small = QFont()
    small.setPixelSize(12)
    metrics = QFontMetrics(small)
    rows, row, x = [], [], 6.0
    for label, color in key:
        need = 17 + metrics.horizontalAdvance(label) + 18
        if row and x + need > width:
            rows.append(row)
            row, x = [], 6.0
        row.append((label, color))
        x += need
    return rows + ([row] if row else [])


def paint_key(p, rows, y, c):
    """Draw the key's rows from `y` down: a swatch (or the PoE bolt), then its label."""
    small = QFont()
    small.setPixelSize(12)
    p.setFont(small)
    metrics = QFontMetrics(small)
    for row in rows:
        x = 6.0
        for label, color in row:
            p.setPen(Qt.NoPen)
            if color is None:  # (PoE: the bolt drawn on the ports)
                p.setBrush(c["text"])
                p.drawPath(bolt(QRectF(x + 2, y + 3, 8, 12)))
            else:
                p.setBrush(color)
                p.drawRoundedRect(QRectF(x, y + 3, 12, 12), 2, 2)
            p.setPen(c["muted"])
            width = metrics.horizontalAdvance(label)
            p.drawText(QRectF(x + 17, y, width + 2, 18), Qt.AlignVCenter, label)
            x += 17 + width + 18
        y += KEY_ROW


class FaceplateKey(QWidget):
    """The faceplate key on its own: one for several faceplates drawn without theirs."""

    def __init__(self):
        super().__init__()
        self.entries = []
        self.colors = theme.colors(True)

    def show_key(self, switches, colors):
        """The key for these switches' ports."""
        self.colors = colors or self.colors
        ports = [port for sw in switches for port in (sw.get("ports") or {}).values()
                 if (port.get("name") or "").startswith("Port")]
        self.entries = key_entries(switches, ports, self.colors)
        self._fit()
        self.update()

    def _fit(self):
        rows = key_rows(self.entries, max(self.width(), 300))
        self.setMinimumHeight(len(rows) * KEY_ROW + 4)

    def sizeHint(self):
        return QSize(sum(17 + QFontMetrics(self.font()).horizontalAdvance(label) + 18
                         for label, _ in self.entries[:8]), KEY_ROW + 4)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit()

    def paintEvent(self, _event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            paint_key(p, key_rows(self.entries, self.width()), 0, self.colors)


def bolt(rect):
    """A lightning bolt (the PoE mark) filling `rect`, as a path to fill."""
    x, y, w, h = rect.x(), rect.y(), rect.width(), rect.height()
    path = QPainterPath()
    path.moveTo(x + 0.62 * w, y)
    path.lineTo(x, y + 0.58 * h)
    path.lineTo(x + 0.45 * w, y + 0.58 * h)
    path.lineTo(x + 0.35 * w, y + h)
    path.lineTo(x + w, y + 0.40 * h)
    path.lineTo(x + 0.55 * w, y + 0.40 * h)
    path.closeSubpath()
    return path


class Faceplate(QWidget):
    """Every port drawn in its position on the switch: odd ports on top, even below, in groups
    of eight, with the fast (SFP) ports in a block of their own. Green when linked at 1 Gb/s or
    more, amber when slower or half duplex, gray when down, dark when disabled; a red frame for
    input errors; a blue bar for a trunk, purple for a LAG, a bolt for PoE. Hover over a port for
    its details; click it to select it in the table."""

    portClicked = Signal(str)  # ifIndex
    portActivated = Signal(str)  # ifIndex, double-clicked

    def __init__(self, key=True, body=True):
        """An empty panel; show_switch() fills it. `key` False: no key under it (a page with
        several panels shows one key for them all: FaceplateKey); `body` False: the ports
        without the panel drawn around them (on a card that is already a box)."""
        super().__init__()
        self.key = key
        self.body = body
        self.setMouseTracking(True)
        self.ports = []  # (ifIndex, port dict, [connected names], rect)
        self.switch = {}  # (its VLANs' colors)
        self.panel_width = 300
        self.colors = theme.colors(True)
        self.hover = None
        self.selected = None
        self.activity = {}  # {ifIndex: bits/s, in and out}: the traffic its light blinks with
        self.dark = set()  # (the ports whose light is off this instant: flicker)

    def flicker(self, chance=None):
        """One instant of the ports' activity lights, as on a switch's front: a port with
        traffic is dark now and then, more often the more traffic it carries. `chance(p)`:
        True with probability p (for tests)."""
        import math
        import random
        chance = chance or (lambda p: random.random() < p)
        dark = set()
        for index, bits in self.activity.items():
            if bits > 1000:
                load = min(1.0, math.log10(bits) / 9.0)  # (1 kb/s to 1 Gb/s)
                if chance(0.15 + 0.6 * load):
                    dark.add(index)
        if dark != self.dark:
            self.dark = dark
            self.update()

    def show_switch(self, sw, connected, colors):
        """Lay out this switch's ports; connected is _connected()'s ifIndex -> [(name, id)]."""
        self.colors = colors or self.colors
        self.switch = sw or {}
        self.hover = self.selected = None
        items = []
        for index, port in sorted((sw or {}).get("ports", {}).items(), key=lambda kv: int(kv[0])):
            label = port.get("name") or ""
            if not label.startswith("Port"):
                continue  # LAGs, VLAN and management interfaces are not sockets on the front
            items.append((index, port, [n for n, _ in connected.get(index, [])]))
        copper = [p for p in items if not (p[1].get("ifname") or "").lower().startswith(FAST)]
        fast = [p for p in items if p not in copper]
        self.ports = []
        # Ports are placed in columns of two (odd above even), with a gap every four columns.
        x = 14
        for block in (copper, fast):
            for i, (index, port, on) in enumerate(block):
                column, row = divmod(i, 2)
                left = x + column * (PORT_W + PORT_GAP) + (column // 4) * GROUP_GAP
                rect = QRectF(left, PANEL_TOP + 12 + row * (PORT_H + PORT_GAP), PORT_W, PORT_H)
                self.ports.append((index, port, on, rect))
            if block:
                columns = (len(block) + 1) // 2
                x += columns * (PORT_W + PORT_GAP) + ((columns - 1) // 4) * GROUP_GAP + 26
        self.panel_width = max(x, 300)
        self.setMinimumWidth(200)
        self._fit_height()
        self.setToolTip("")
        self.update()

    def scale(self):
        """The drawing's scale: smaller when the page is narrower than the panel, never
        larger."""
        return min(1.0, self.width() / self.panel_width) if self.width() > 0 else 1.0

    def _fit_height(self):
        """The height of the panel and its key at the current width."""
        scale = self.scale()
        rows = len(self._key_rows(self.width() / scale if self.width() > 0 else
                                  self.panel_width)) if self.key else 0
        # (under the ports: the panel's foot and the key's gap; without a panel, a little)
        under = 34 if self.key else 26 - 12 if self.body else 4
        self.setFixedHeight(int((PANEL_TOP + 12 + 2 * PORT_H + PORT_GAP + under +
                                 rows * KEY_ROW) * scale))

    def resizeEvent(self, event):
        """A new width: scale the panel to fit it."""
        super().resizeEvent(event)
        if event.size().width() != event.oldSize().width():
            self._fit_height()

    def select(self, index):
        """Highlight the port with this ifIndex."""
        self.selected = index
        self.update()

    def _state(self, port):
        """The port's color state: "up", "slow" (under 1 Gb/s or half duplex), "down" or
        "off"."""
        if port.get("admin_up") is False:
            return "off"
        if not port.get("up"):
            return "down"
        if port.get("duplex") == "half" or (port.get("speed") or 1000) < 1000:
            return "slow"
        return "up"

    def paintEvent(self, _event):
        """Draw the panel, each port in its color with its marks, and the key underneath."""
        c = self.colors
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            if not self.ports:
                return
            scale = self.scale()
            p.scale(scale, scale)
            right = max(r.right() for *_, r in self.ports) + 14
            body = QRectF(2, PANEL_TOP, right, 2 * PORT_H + PORT_GAP + 26)
            if self.body:
                p.setPen(QPen(c["node_border"], 1))
                p.setBrush(c["node_head"])
                p.drawRoundedRect(body, 6, 6)
            number_font = QFont()
            number_font.setPixelSize(14)
            number_font.setBold(True)
            small = QFont()
            small.setPixelSize(12)
            fill = {"up": c["ok"], "slow": c["warning"], "down": c["faint"], "off": c["base"]}
            for index, port, on, rect in self.ports:
                state = self._state(port)
                color = QColor(fill[state])
                if state in ("down", "off"):
                    color.setAlpha(140)
                elif index in self.dark:  # (its activity light off this instant)
                    color = color.darker(230)
                shape = QPainterPath()
                shape.addRoundedRect(rect, 4, 4)
                p.setPen(Qt.NoPen)
                p.setBrush(color)
                p.drawPath(shape)
                p.save()
                p.setClipPath(shape)  # (the bands follow the port's rounded corners)
                # Its untagged VLAN's color (when the VLAN has one): a band across the whole top,
                # set off from the port by a dark line so that it shows on any port color.
                vid = topology.native_vlan(port)
                vlan = QColor(vlan_color(self.switch, vid or ""))
                if vid and vlan.isValid():
                    p.fillRect(QRectF(rect.x(), rect.y(), rect.width(), VLAN_BAND), vlan)
                    p.fillRect(QRectF(rect.x(), rect.y() + VLAN_BAND, rect.width(), DIVIDER),
                               c["node_head"])
                # Mode: a band across the bottom.
                mode = port.get("mode")
                bottom = c["multicast"] if port.get("lag") or mode == "lag" else \
                    c["info"] if mode == "trunk" else None
                if bottom is not None:  # (with the same dark line above it as under the top band)
                    p.fillRect(QRectF(rect.x(), rect.bottom() - BAND, rect.width(), BAND), bottom)
                    p.fillRect(QRectF(rect.x(), rect.bottom() - BAND - DIVIDER, rect.width(),
                                      DIVIDER), c["node_head"])
                p.restore()
                # Errors: a red frame. Selected or under the pointer: the accent color.
                if port.get("in_errors"):
                    p.setPen(QPen(c["error"], 2))
                    p.setBrush(Qt.NoBrush)
                    p.drawRoundedRect(rect.adjusted(1, 1, -1, -1), 3, 3)
                if index in (self.selected, self.hover):
                    p.setPen(QPen(c["accent"] if index == self.selected else c["text"], 2))
                    p.setBrush(Qt.NoBrush)
                    p.drawRoundedRect(rect.adjusted(-2, -2, 2, 2), 4, 4)
                p.setFont(number_font)
                p.setPen(QColor("#ffffff") if state in ("up", "slow") else c["text"])
                number = port.get("name", "").replace("Port ", "")
                p.drawText(QRectF(rect.x(), rect.y() + BAND, rect.width(),
                                  rect.height() - 2 * BAND), Qt.AlignCenter, number)
                if (port.get("poe") or {}).get("status") == "delivering power":
                    # (bottom right, clear of the VLAN band and above the mode band)
                    p.setPen(Qt.NoPen)
                    p.setBrush(QColor("#ffffff") if state in ("up", "slow") else c["text"])
                    p.drawPath(bolt(QRectF(rect.right() - 11, rect.bottom() - BAND - 13, 8, 11)))
            # The key, below the panel, wrapped onto as many rows as the width needs.
            if self.key:
                paint_key(p, self._key_rows(max(self.width() / scale, self.panel_width)),
                          body.bottom() + 8, c)

    def _key_rows(self, width):
        """The key's entries [(label, color)], in rows that fit `width`."""
        return key_rows(key_entries([self.switch], [port for _, port, _, _ in self.ports],
                                    self.colors), width)

    def _port_at(self, pos):
        """The (ifIndex, port, connected, rect) under this point, or None."""
        pos = pos / self.scale()  # (the ports' rectangles are in the unscaled drawing)
        return next((entry for entry in self.ports if entry[3].contains(pos)), None)

    def mouseMoveEvent(self, event):
        """Highlight the port under the pointer, and show its details as the tooltip."""
        entry = self._port_at(event.position())
        index = entry[0] if entry else None
        if index != self.hover:
            self.hover = index
            self.update()
        if entry:
            # Details only, in up to three short lines: "Port 5 · AMP-SUB" /
            # "1 Gb/s · Trunk · VLAN 10 · PoE on" / "1342 input errors".
            _, port, on, _ = entry
            state = {"up": "Up", "slow": "Up", "down": "No link", "off": "Disabled"}[
                self._state(port)]
            if state == "Up" and port.get("speed"):
                state = L.speed_text(port["speed"]) + (" half duplex" if port.get("duplex")
                                                       == "half" else "")
            native = topology.native_vlan(port)
            alias = [port["alias"]] if port.get("alias") else []
            first = [port.get("name") or ""] + (on or alias)
            mode = port.get("mode") or ""
            second = [state, "LAG" if mode == "lag" else mode.capitalize(),
                      "VLAN %s" % native if native else "",
                      "tagged %s" % vlan_list(port["tagged"]) if port.get("tagged") else "",
                      "LAG" if port.get("lag") and mode != "lag" else "",
                      "PoE on" if (port.get("poe") or {}).get("status") == "delivering power"
                      else ""]
            third = ["%d input errors" % port["in_errors"] if port.get("in_errors") else "",
                     "%d dropped" % port["out_discards"] if port.get("out_discards") else "",
                     "cable %s" % topology.cable_text(port["cable"]) if port.get("cable")
                     else ""]
            lines = [" · ".join(x for x in part if x) for part in (first, second, third)]
            self.setToolTip("\n".join(x for x in lines if x))
        else:
            self.setToolTip("")

    def leaveEvent(self, _event):
        """The pointer has left: remove the hover highlight."""
        self.hover = None
        self.update()

    def mousePressEvent(self, event):
        """Click on a port: highlight it, and notify the page (which selects the port's row)."""
        entry = self._port_at(event.position())
        if entry:
            self.select(entry[0])
            self.portClicked.emit(entry[0])
        else:
            event.ignore()  # (not on a port: for the widget under it)

    def mouseDoubleClickEvent(self, event):
        """Double-click on a port: its Port Details."""
        entry = self._port_at(event.position())
        if entry:
            self.portActivated.emit(entry[0])


# --- other devices: intercom systems and Dante devices ------------------------------------

def _yes(value):
    return "" if value is None else "Yes" if value else "No"


def _online(value):
    return ("", None) if value is None else ("Online", None) if value else ("Offline", "bad")


def _percent(value, low):
    if not isinstance(value, (int, float)):
        return ("", None)
    return ("%d%%" % value, "warn" if value < low else None)


# The sections a Clear-Com CCM station is expected to have, by model (ccm.MODELS).
CCM_SECTIONS = (
    ("Arcadia", ("Beltpacks", "Stations", "Transceivers", "Channels", "Roles", "Ports")),
    ("FreeSpeak Edge", ("Beltpacks", "Transceivers", "Channels", "Roles", "Ports")),
    ("FreeSpeak II", ("Beltpacks", "Transceivers", "Channels", "Roles", "Ports")),
    ("HelixNet", ("Beltpacks", "Stations", "Channels", "Roles", "Ports")),
    ("LQ", ("Assignments", "Roles", "Ports")),
)


def _rate(hz):
    return ("%g kHz" % (hz / 1000)) if hz else ""


def device_sections(d, model=None, editor=None, changed=()):
    """The Config tab's table sections for an intercom device (d["comms"], see comms.py):
    [{"name", "tip", "columns", "rows", "note"}], each row a list of (text, mark) cells, mark
    None, "warn" or "bad". (A Dante device's settings follow them: DANTE_PAGES.)"""
    info = d.get("comms") or {}
    system = info.get("system")
    sections = []

    def section(name, tip, columns, rows, note="", view=None, edit=()):
        """`view(selected)`: a widget shown in place of the table (ccmview.py), with the
        rows kept for search and tests. `edit`: [(column, label)], the columns whose values
        can be changed (intercomedit.py), label made from the row's first cell ("%s Role")."""
        sections.append({"name": name, "tip": tip, "columns": columns,
                         "rows": [[c if isinstance(c, tuple) else (str(c), None) for c in r]
                                  for r in rows], "note": note, "view": view,
                         "edit": list(edit)})

    error = info.get("error")
    note = info.get("note") or ("Not read: %s" % error if error else "")
    if system == "ccm":
        packs = info.get("beltpacks") or []
        section("Beltpacks", "Battery, radio link and role of each beltpack",
                ["Beltpack", "Role", "State", "Transceiver", "Battery", "Time Left", "Link",
                 "RSSI", "Talking", "Firmware"],
                [[b.get("label") or "", b.get("role") or "", _online(b.get("online")),
                  "" if b.get("antenna") is None else str(b["antenna"]),
                  _percent(b.get("battery"), comms.LOW_BATTERY), b.get("time_left") or "",
                  _percent(b.get("link"), comms.WEAK_LINK),
                  "" if b.get("rssi") is None else "%s dBm" % b["rssi"],
                  ", ".join("Key %s" % k for k in b.get("talking") or []) +
                  (" (calling)" if b.get("calling") else ""), b.get("firmware") or ""]
                 for b in packs], note, edit=[("Role", "%s Role")])
        stations = info.get("stations") or []
        if stations:
            section("Stations", "Remote stations, speaker stations and panels, and their roles",
                    ["Station", "Role", "State", "Model", "Firmware"],
                    [[e.get("label") or "", e.get("role") or "", _online(e.get("online")),
                      e.get("type") or "", e.get("firmware") or ""] for e in stations],
                    edit=[("Role", "%s Role")])
        section("Transceivers", "Each transceiver and the beltpacks on it",
                ["Transceiver", "State", "Beltpacks", "Model", "Firmware"],
                [[t.get("label") or "", _online(t.get("online")), t.get("beltpacks", ""),
                  t.get("type") or "", t.get("firmware") or ""]
                 for t in info.get("transceivers") or []])
        lq = "LQ" in str(info.get("model") or ccm_.station_model(d.get("host")) or "")
        section("Assignments" if lq else "Channels",
                "Each channel, the roles with a key on it and the ports assigned to it",
                ["Channel", "Type", "Members", "Talking", "Call"],
                [[c.get("label") or "", (c.get("type") or "").title(),
                  ", ".join(c.get("members") or []), ", ".join(c.get("talking") or []),
                  ("Calling", "warn") if c.get("calling") else ""]
                 for c in info.get("channels") or []],
                view=lambda selected: ccmview.channels_widget(info, selected))
        roles = info.get("roles") or []
        section("Roles", "Each role's keys and settings, and who has it",
                ["Role", "Type", "Assigned To", "Keys"],
                [[r.get("label") or "", r.get("type") or "",
                  ", ".join(comms.role_holders(info, r.get("label"))),
                  "; ".join(comms.key_text(k, options=False) for k in r.get("keys") or [])]
                 for r in roles],
                view=lambda selected: ccmview.roles_widget(info, selected, editor, changed))
        health = info.get("health") or []
        if health:
            section("Health", "Temperatures and fans, as the station reports them",
                    ["Sensor", "Reading", "Limit", "State"],
                    [[h["sensor"],
                      (units.temp(h["value"]) if h["kind"] == "temperature" else
                       "%s RPM%s" % (h["value"], " (%s%%)" % h["percent"]
                                     if h.get("percent") is not None else "")),
                      units.temp(h["limit"]) if h.get("limit") else "",
                      ("Fault", "bad") if h.get("fault") else
                      ("Near limit", "warn") if h["kind"] == "temperature" and
                      h.get("limit") and h.get("value") is not None and
                      h["value"] >= h["limit"] - comms.TEMP_MARGIN else "OK"]
                     for h in health])
        section("Ports", "The station's 2-wire, 4-wire, station and program ports, and GPIO",
                ["Port", "Type", "State", "Nulling", "Channels"],
                [[p.get("label") or "", p.get("type") or "", _online(p.get("online")),
                  p.get("nulling") or "", ", ".join(p.get("channels") or [])]
                 for p in info.get("ports") or []] +
                [[g.get("label") or "", g.get("kind") or "",
                  "" if g.get("on") is None else "On" if g["on"] else "Off", "", ""]
                 for g in info.get("gpio") or []],
                view=lambda selected: ccmview.ports_widget(info, selected, editor))
    elif system == "rrcs":
        connected = info.get("connected")
        section("Gateway", "The RRCS gateway and the Artist net it reaches", ["Setting", "Value"],
                [[k, v] for k, v in (
                    ("Net Name", info.get("net_name") or ""),
                    ("RRCS Version", info.get("version") or ""),
                    ("State", info.get("state") or ""),
                    ("Connected to Artist", "" if connected is None else
                     "Yes" if connected else "No")) if v != ""], note)
        section("Frames", "The Artist frames and devices configured",
                ["Device", "Label", "Address", "Type", "State", "Firmware"],
                [[f.get("name") or "", f.get("label") or "", f.get("address") or "",
                  str(f.get("type") or ""), _online(f.get("online")), f.get("firmware") or ""]
                 for f in info.get("devices") or []])
        section("Ports", "Every Artist port: panels, beltpacks, 2-wire, 4-wire",
                ["Port", "Label", "Address", "Type", "Keys", "State"],
                [[p.get("name") or "", p.get("label") or "", p.get("address") or "",
                  str(p.get("type") or ""), "" if not p.get("keys") else p["keys"],
                  _online(p.get("online"))] for p in info.get("ports") or []], note)
        crosspoints = intercomedit.values(info)
        section("Crosspoints", "Each output port and the input ports routed to it",
                ["Destination", "Address", "Sources"],
                [[label[:-len(" Sources")], port.get("address") or "", text]
                 for label, (_, text, port) in crosspoints.items()],
                edit=[("Sources", "%s Sources")])
        section("Conferences", "Artist conferences (partylines) and their members",
                ["Conference", "Label", "Members"],
                [[c.get("name") or "", c.get("label") or "", ", ".join(c.get("members") or [])]
                 for c in info.get("conferences") or []])
        section("Panel Keys", "Each panel's keys: label, function and target",
                ["Panel", "Key", "Label", "Function", "Target"],
                [[p.get("name") or p.get("label") or "", str(k.get("key") or ""),
                  k.get("label") or "", str(k.get("function") or ""), k.get("target") or ""]
                 for p in info.get("ports") or [] for k in p.get("key_list") or []])
        section("IFBs", "Interrupted foldbacks and their members", ["IFB", "Label", "Members"],
                [[g.get("name") or "", g.get("label") or "", ", ".join(g.get("members") or [])]
                 for g in info.get("ifbs") or []])
        section("Groups", "Groups and their members", ["Group", "Label", "Members"],
                [[g.get("name") or "", g.get("label") or "", ", ".join(g.get("members") or [])]
                 for g in info.get("groups") or []])
        section("Trunk Lines", "Trunk lines between Artist nets",
                ["Trunk Line", "From", "To", "State"],
                [[t.get("name") or "", str(t.get("from") or ""), str(t.get("to") or ""),
                  str(t.get("state") or "")] for t in info.get("trunklines") or []])
    elif system == "artist":
        marks = {"Critical": "bad", "Down": "bad", "Major": "warn", "Minor": "warn"}
        alarms = info.get("alarms") or []
        section("Alarms", "Artist's active alarms, from the Artist SNMP Agent",
                ["Severity", "Alarm", "Type", "Where", "Raised", "Updated"],
                [[(a.get("severity") or "", marks.get(a.get("severity"))),
                  a.get("description") or "", a.get("type") or "", a.get("where") or "",
                  a.get("created") or "", a.get("updated") or ""] for a in alarms],
                note or ("" if alarms else "No active alarms."))
        connected = info.get("connected")
        section("System", "The Artist SNMP Agent and what it reports about the frame",
                ["Setting", "Value"],
                [[k, v] for k, v in (
                    ("SNMP Agent", info.get("agent") or ""),
                    ("Agent Version", info.get("version") or ""),
                    ("Connection", (info.get("connection") or "",
                                    "bad" if connected is False else None)),
                    ("Nodes", "" if info.get("nodes") is None else str(info["nodes"])),
                    ("Client Cards", "" if info.get("client_cards") is None else
                     str(info["client_cards"]))) if v not in ("", ("", None))])
    elif system == "glensound":
        from .. import glensound

        def on(values, names, yes="On", no="Off"):
            return ", ".join("%s %s" % (n, yes if v else no) for n, v in zip(names, values or []))
        temp = info.get("temperature")
        access = "Password refused" if info.get("password_ok") is False else \
            "Exclusive (another controller)" if info.get("exclusive") and \
            info.get("access") is False else "Shared" if info.get("access") else ""
        section("Status", "Read over Glensound's GS protocol (UDP port 41161)",
                ["Setting", "Value"],
                [[k, v] for k, v in (
                    ("Model", info.get("model") or ""), ("Name", info.get("name") or ""),
                    ("Host Name", info.get("host") or ""),
                    ("Firmware", info.get("firmware") or ""),
                    ("Dante ID", info.get("dante_id") or ""),
                    ("Access", (access, "warn" if access not in ("", "Shared") else None)),
                    ("Sample Rate", glensound.rate_text(info.get("sample_rate"))),
                    ("Clock Source", info.get("clock") or ""),
                    ("Clock", "" if info.get("locked") is None else
                     "Locked" if info["locked"] else ("Not locked", "bad")),
                    ("Links", on(info.get("links"), ("Primary", "Secondary"), "Up", "Down")),
                    ("Power Supplies", on(info.get("psu"), ("PSU 1", "PSU 2"))),
                    ("PoE", on(info.get("poe"), ("PoE 1", "PoE 2"))),
                    ("Temperature", "" if temp is None else
                     (units.temp(temp), "warn" if temp >= glensound.HOT else None)),
                    ("AES3 Locked", ", ".join(info.get("aes3_locked") or [])
                     if "aes3_locked" in info else ""),
                    ("Digital Inputs", ", ".join(info.get("digital") or [])
                     if "digital" in info else "")) if v not in ("", ("", None))],
                note or info.get("status_note") or "")
        from .glensoundview import GlensoundPage
        if GlensoundPage.has_page(info) and not error:
            # The strips first (as Glensound Controller shows them), then Status.
            rx = {c.get("number"): c.get("name") for c in d.get("rx_channels") or []
                  if isinstance(c, dict)}
            tx = {i + 1: n for i, n in enumerate(d.get("tx_channels") or [])
                  if isinstance(n, str)}
            names = rx if info.get("product_id") in (glensound.DIVINE, glensound.SPARK) \
                else tx
            sections.insert(len(sections) - 1, {
                "name": "Controls", "tip": "Meters and settings, as Glensound Controller "
                "shows them", "columns": ["Setting", "Value"],
                "rows": [[(row[1], None), (row[2], None)] for row in info.get("settings")
                         or []], "note": "", "edit": [],
                "view": lambda _, info=info, names=names: GlensoundPage(info, names)})
    elif system == "smartpanel":
        ptp = info.get("ptp") or {}

        def yes_no(value):
            return "" if value is None else "Yes" if value else "No"
        section("Panel", "The panel's type, firmware, health and Artist connection",
                ["Setting", "Value"],
                [[k, v] for k, v in (
                    ("Name", info.get("name") or ""), ("Panel Type", info.get("panel_type")
                                                       or ""),
                    ("Serial Number", info.get("serial") or ""),
                    ("Firmware", info.get("firmware") or ""),
                    ("Headset Connectors", ", ".join(info.get("headsets") or [])),
                    ("Health", info.get("health") or ""),
                    ("Artist", info.get("artist") or ""),
                    ("Artist Connection", info.get("artist_connection") or ""),
                    ("NMOS", "" if info.get("nmos") is None else
                     "On" if info["nmos"] else "Off")) if v != ""], note)
        section("Network", "The panel's interfaces: Media 1 and 2 carry audio, Config its "
                "settings", ["Interface", "IP Address", "MAC", "Link", "Port", "Speed"],
                [[i.get("name") or "", i.get("ip") or "", i.get("mac") or "",
                  i.get("link") or "", i.get("port") or "", i.get("speed") or ""]
                 for i in info.get("interfaces") or []])
        section("Clock", "PTP as the panel reports it", ["Setting", "Value"],
                [[k, v] for k, v in (
                    ("State", ptp.get("state") or ""), ("Leader", ptp.get("leader") or ""),
                    ("Domain", "" if ptp.get("domain") is None else str(ptp["domain"])),
                    ("Hybrid Mode", yes_no(ptp.get("hybrid"))),
                    ("Follower Only", yes_no(ptp.get("follower_only")))) if v != ""])
        section("Alarms", "The panel's active alarms", ["Alarm"],
                [[a] for a in info.get("alarms") or []],
                "" if info.get("alarms") else "No active alarms.")
    elif system == "bolero":
        web = info.get("web") or ""
        section("Antenna", "Configured on the antenna's web page", ["Setting", "Value"],
                [["Web Page", web], ["Model", d.get("model") or ""],
                 ["IP Address", ", ".join(d.get("ips") or [])]],
                "Bolero in standalone mode is configured on each antenna's web page: its "
                "beltpacks, their roles and keys are there, with no interface to read them. "
                "In integrated mode they are Artist ports (Settings → Beta → RRCS Gateways). "
                + ("<a href='%s'>Open Web Page</a>" % web if web else ""))
        section("Streams", "AES67 streams the antenna announces (SAP, every 30 s)",
                ["Stream", "Multicast", "Port", "Rate", "Channels", "PTP Leader", "Domain"],
                [[s.get("name") or "", s.get("multicast") or "", s.get("port") or "",
                  _rate(s.get("rate")), s.get("channels") or "", s.get("ptp_clock") or "",
                  "" if s.get("domain") is None else s["domain"]]
                 for s in info.get("streams") or []],
                "" if info.get("streams") else "No AES67 stream heard yet: announcements "
                "repeat every 30 seconds.")
    elif system == "greengo":
        channels = info.get("channels") or {}
        section("Channels", "Channels 1 to 6, from Green-GO's OSC remote script",
                ["Channel", "Talk", "Call", "Cue", "Listen", "Level", "Input"],
                [[n, _yes(c.get("talk")), ("Calling", "warn") if c.get("call") else "",
                  _yes(c.get("cue")),
                  "" if c.get("listen") is None else "On" if c["listen"] else "Off",
                  "" if c.get("level") is None else "%d dB" % round(c["level"]),
                  _yes(c.get("input"))]
                 for n, c in sorted(channels.items(), key=lambda x: int(x[0]))], note,
                edit=[("Listen", "Channel %s Listen"), ("Level", "Channel %s Level")])
        section("Levels", "Main, program and direct levels", ["Setting", "Value"],
                [[label, "%d dB" % round(info[key]) if key.startswith("level") and
                  isinstance(info.get(key), (int, float)) else info.get(key)]
                 for key, label in (
                     ("level_main", "Main Level"), ("level_pgm", "Program Level"),
                     ("level_direct", "Direct Level"), ("audio_gain", "Input Gain"),
                     ("audio_source", "Input Source"), ("mode_isolate", "Isolate"))
                 if info.get(key) is not None], edit=[("Value", "%s")])
    elif system == "aes70":
        section("AES70", "Read over AES70 (OCA)", ["Setting", "Value"],
                [[label, info.get(key)] for key, label in (
                    ("manufacturer", "Manufacturer"), ("model", "Model"),
                    ("version", "Firmware"), ("serial", "Serial Number"), ("name", "Name"),
                    ("role", "Role"), ("state", "State"), ("revision", "Revision"),
                    ("guid", "Model ID"), ("power", "Power"), ("reset_cause", "Last Restart"),
                    ("inventory", "Inventory Code"), ("message", "Message"),
                    ("oca_version", "AES70 Version")) if info.get(key)], note)
        if info.get("firmware"):
            section("Firmware", "Each firmware component's version, from the Firmware Manager",
                    ["Component", "Version"],
                    [[f["component"], f["version"]] for f in info["firmware"]])
    elif system:
        section("Device", comms.NAMES.get(system, ""), ["Setting", "Value"],
                [[label, value] for label, value in (
                    ("Manufacturer", d.get("manufacturer")), ("Model", d.get("model")),
                    ("IP Address", ", ".join(d.get("ips") or [])),
                    ("Switch Port", _switch_port(d, model))) if value], note)
    snmp_ = d.get("snmp") or {}
    if snmp_:  # what it reports of itself over SNMP (asked in the switch search)
        up = snmp_.get("uptime")
        uptime = "" if up is None else "%d d %d h %02d min" % (
            up // 86400, up // 3600 % 24, up // 60 % 60)
        section("SNMP", "What the device reports of itself over SNMP", ["Setting", "Value"],
                [[k, v] for k, v in (
                    ("Name", snmp_.get("name") or ""), ("Description", snmp_.get("descr") or ""),
                    ("Object ID", snmp_.get("object_id") or ""), ("Uptime", uptime),
                    ("Location", snmp_.get("location") or ""),
                    ("Contact", snmp_.get("contact") or "")) if v])
    rx = d.get("wireless")
    if rx:  # a wireless receiver (#68): its strips, its channels and its own details
        from .wirelessview import WirelessPage
        sections.append({
            "name": "Controls", "tip": "Each channel as in Wireless Workbench: RF and audio "
            "meters, transmitter, battery; mute, gain, name, frequency (Allow changes)",
            "columns": ["Channel", "Frequency"],
            "rows": [[(c.get("name") or str(c["index"]), None),
                      ("%.3f MHz" % c["frequency"] if c.get("frequency") else "", None)]
                     for c in rx.get("channels") or []],
            "note": "", "edit": [], "view": lambda _, rx=rx: WirelessPage(rx)})
        from .wirelesstime import FrequenciesPage, TimelinePage
        rx_ip = (d.get("ips") or [None])[0]
        sections.append({
            "name": "Timeline", "tip": "Each channel's antenna, RF, audio and battery over "
            "time, kept while the app runs", "columns": ["Channel"],
            "rows": [[(c.get("name") or str(c["index"]), None)]
                     for c in rx.get("channels") or []],
            "note": "", "edit": [], "view": lambda _, ip=rx_ip: TimelinePage(ip)})
        receivers = [(x["name"], x["wireless"]) for x in (model or {}).get("devices") or []
                     if x.get("wireless")] or [(d["name"], rx)]
        sections.append({
            "name": "Frequencies", "tip": "Every receiver channel on the network by "
            "frequency, with its TV channel; ones too close together flagged (read only)",
            "columns": ["Frequency"],
            "rows": [[("%.3f MHz" % c["frequency"], None)] for c in rx.get("channels") or []
                     if c.get("frequency")],
            "note": "", "edit": [],
            "view": lambda _, receivers=receivers, name=d["name"]: FrequenciesPage(
                receivers, mine=name)})
        columns = ["Channel", "Name", "Frequency", "Gain", "Mute", "Transmitter", "Battery",
                   "Time Left", "RF", "Audio"]
        section("Channels", "Each channel's state", columns,
                [[str(c["index"]), c.get("name") or "",
                  "%.3f MHz" % c["frequency"] if c.get("frequency") else "",
                  "" if c.get("gain") is None else "%+d dB" % c["gain"],
                  ("Muted", "warn") if c.get("mute") else "Off",
                  c.get("tx") or ("No transmitter", None),
                  "" if c.get("battery") is None else ("%d of 5" % c["battery"],
                                                       "bad" if c["battery"] <= 1 else None),
                  "" if c.get("runtime") is None or not c.get("tx") else
                  "%d:%02d" % divmod(int(c["runtime"]), 60),
                  "" if c.get("rf") is None or not c.get("tx") else "%d dBm" % c["rf"],
                  "" if c.get("audio") is None or not c.get("tx") else
                  ("%d dBFS" % c["audio"], "bad" if c["audio"] >= 0 else None)]
                 for c in rx.get("channels") or []])
        over = "Sennheiser Sound Control (UDP 45)" if rx.get("system") == "sennheiser" \
            else "Shure's command strings (TCP 2202)"
        section("Receiver", "Read over %s" % over,
                ["Setting", "Value"],
                [[k, v] for k, v in (("Model", rx.get("model")),
                                     ("Firmware", rx.get("firmware")),
                                     ("Band", rx.get("band")),
                                     ("Device ID", rx.get("device_id"))) if v])
    amp = d.get("lacoustics")
    if amp:  # an L-Acoustics amplifier or P1, read over its HTTP API (lacoustics.py)
        first = len(sections)
        _lacoustics_sections(amp, section)
        if amp.get("outputs"):  # its meters and settings first, as the amplifier's strips
            from .lacousticsview import LAcousticsPage
            from .. import lacoustics as lacoustics_
            sections.insert(first, {
                "name": "Controls", "tip": "Meters and output settings; each change is sent "
                "at once (Allow changes)", "columns": ["Setting", "Value"],
                "rows": [[(k, None), (v, None)] for k, v in
                         lacoustics_.values(amp).items()],
                "note": "", "edit": [],
                "view": lambda _, amp=amp, d=d: LAcousticsPage(
                    channelnames.apply(d, amp), editable=False, device_id=d.get("id"))})
        from .lacousticssettings import (CACHE, LAcousticsActionsPage, LAcousticsSettingsPage,
                                         LAcousticsStripsPage)
        ip = amp.get("ip") or (d.get("ips") or [None])[0]
        if not amp.get("outputs") and str(amp.get("model") or "").upper() == "P1":
            # A P1 (a processor): its inputs and outputs as strips first.
            sections.insert(first, {
                "name": "Controls", "tip": "Each input and output: meter, name, gain, mute, "
                "polarity; each change sent at once (Allow changes)",
                "columns": ["Setting", "Value"], "rows": [], "note": "", "edit": [],
                "view": lambda _, ip=ip: LAcousticsStripsPage(CACHE.get(ip))})
            first += 1
        at = first + (2 if amp.get("outputs") else 1)  # (after Controls and Health)
        sections.insert(at, {
            "name": "Settings", "tip": "Every setting its HTTP API lets change, by area",
            "columns": ["Setting", "Value"], "rows": [], "note": "", "edit": [],
            "view": lambda selected, ip=ip: LAcousticsSettingsPage(
                CACHE.get(ip), area=selected)})
        sections.insert(at + 1, {
            "name": "Actions", "tip": "Presets, layouts, fallback, reboot, IP addresses",
            "columns": ["Action"], "rows": [], "note": "", "edit": [],
            "view": lambda _, ip=ip: LAcousticsActionsPage(CACHE.get(ip))})
    health = (d.get("unica") or {}).get("health")
    if _powersoft_read(d):  # its meters and output settings first, as the amplifier's strips
        from .powersoftview import PowersoftPage
        from .. import unica as unica_
        amp = d["unica"]
        section("Controls", "Meters and output settings; each change is sent at once (Allow "
                "changes)", ["Setting", "Value"],
                [[k, v] for k, v in unica_.values(_powersoft_reading(amp)).items()],
                view=lambda _, amp=amp, d=d: PowersoftPage(
                    dict(channelnames.apply(d, _powersoft_reading(amp)), name=d.get("name")),
                    editable=False, device_id=d.get("id")))
        sections.insert(0, sections.pop())  # (first: before SNMP)
        from .gpioview import GpioPage
        section("GPIO", "The GPI that controls each speaker's VCA and mute and the standby, "
                "and each GPO's function; each change is sent at once (Allow changes)",
                ["Setting", "Value"],
                [[k, v] for k, v in unica_.gpio_values(
                    (amp.get("controls") or {}).get("gpio")).items()],
                # (shown before it is read: the page fills in once the Controls page has
                # read the amplifier)
                note="" if (amp.get("controls") or {}).get("gpio") else
                "Read when the Controls page is open",
                view=lambda _, amp=amp: GpioPage(_powersoft_reading(amp)))
        sections.insert(1, sections.pop())  # (after Controls)
    if _preamp_read(d):  # a Yamaha preamp: its meters and input settings first, as strips
        from .glensoundview import PreampPage
        from .. import yamaharcp
        pre = d["rcp"]
        section("Controls", "Meters and input settings over Yamaha RCP; each change is sent "
                "at once (Allow changes)" if PREAMP_CONTROL[0] else "Meters and input "
                "settings over Yamaha RCP. To change them: Settings → Beta → Yamaha preamp "
                "control", ["Setting", "Value"],
                [[k, v[1]] for k, v in yamaharcp.values(pre).items()],
                view=lambda _, pre=pre, d=d: PreampPage(
                    d.get("rcp") or pre, _input_names(d, pre), editable=False))
        sections.insert(0, sections.pop())  # (first: before SNMP)
    if (d.get("directout") or {}).get("state"):  # a DirectOut processor (#102): its pages
        from .directoutview import COLUMNS, DirectOutPage, page_rows
        do = d["directout"]
        sent = "; each change is sent at once (Allow changes)" if DIRECTOUT_CONTROL[0] else \
            ". To change them: Settings → Beta → DirectOut control"
        tips = {"Status": "Sample rate, snapshot, warnings, EARS inputs, GPIs; Identify",
                "Inputs": "Each input's name, trim, polarity and on / mute" + sent,
                "Outputs": "Each output's name, gain, trim, polarity and on / mute" + sent,
                "Routing": "Each output's source" + sent,
                "Snapshots": "The snapshots stored on the device; Recall" + sent}
        first = len(sections)
        for kind in ("Status", "Inputs", "Outputs", "Routing", "Snapshots"):
            rows = [[c if isinstance(c, tuple) else (c, None) for c in cells]
                    for cells, _ in page_rows(do, kind)]  # (for search and tests)
            section(kind, tips[kind], [c or "Recall" for c in COLUMNS[kind]], rows,
                    view=lambda _, kind=kind, do=do, d=d: DirectOutPage(
                        d.get("directout") or do, kind))
        for n in range(len(sections) - first):  # (first: before SNMP)
            sections.insert(n, sections.pop(first + n))
    if health:  # a Powersoft amplifier: its temperatures, fan, mains and outputs
        from .. import unica as unica_
        hot = ("Over temperature", "bad") if health.get("high") else \
            ("Near maximum", "warn") if health.get("moderate") else "OK"
        rows = []
        if health.get("psu_temp") is not None:
            rows.append(["Power Supply", units.temp(health["psu_temp"]),
                         ("Thermal limiter on", "warn") if health.get("psu_limiter") else
                         ("Fault code %d" % health["psu"], "bad") if health.get("psu") else hot])
        # Its amplifier modules' temperatures, two sides each (A, B), as it reports them (not
        # one per output: 4 modules whatever the model), then each output's state.
        for n, temp in enumerate(health.get("temps") or []):
            rows.append(["Module %d %s" % (n // 2 + 1, "AB"[n % 2]), units.temp(temp), hot])
        outputs = health.get("outputs") or []
        count = unica_.model_outputs((d.get("unica") or {}).get("model"))
        for n, o in enumerate(outputs[:count] if count else outputs, 1):
            state = ("Critical fault", "bad") if o.get("unrecoverable") else \
                ("Protection", "bad") if o.get("protection") else \
                ("Thermal limiter on", "warn") if o.get("thermal") else \
                ("Load alarm", "warn") if o.get("load_alarm") else \
                ("; ".join(o["range"]).capitalize(), "warn") if o.get("range") else "OK"
            rows.append(["Out %d" % n, unica_.load_text(d.get("unica") or {}, n - 1), state])
        rows.append(["Fan", "", (unica_.fan_text(health["fan"]), "bad")
                     if health.get("fan") else "OK"])
        mains = unica_.mains_state(health.get("mains"))
        rows.append(["Mains", "", (mains[1], "bad" if mains[0] == "error" else "warn")
                     if mains else "OK"])
        if health.get("hw_fault"):
            rows.append(["Hardware", "", ("Fault: outputs muted", "bad")])
        for field, value in health.get("unread") or []:  # (fields not in the API's list)
            rows.append(["Status", "", ("%s = %s" % (field, value), "warn")])
        section("Health", "Temperatures, fan, mains and each output, as the amplifier reports "
                "them", ["Sensor", "Reading", "State"], rows)
        info = d.get("unica") or {}
        extra = unica_.status_rows(info, count, loads=False)
        if extra:
            section("Speakers and Loads", "The speakers loaded, each output's load and load "
                    "checks, mains and the amplifier's processor", ["Setting", "Value"],
                    [[label, text] for label, text in extra])
    # Only the sections this kind of device is expected to have (an LQ has no beltpacks: no
    # Beltpacks), even when empty now; a section with something in it always. A station of
    # unknown model: the sections it has something in. At least one, to say why there is
    # nothing.
    expected = None
    if system == "ccm":
        named = str(info.get("model") or ccm_.station_model(d.get("host")) or
                    ccm_.station_model(d.get("model")) or "")
        expected = next((sections_ for model_, sections_ in CCM_SECTIONS if model_ in named),
                        None)
    shown = [x for x in sections if x["rows"] or (
        x["name"] in expected if expected is not None else bool(x["note"]))]
    if not shown and sections:
        shown = sections[:1]
    if sections and sections[0]["note"] and sections[0] not in shown:
        shown[0] = dict(shown[0], note=sections[0]["note"])  # (why it was not read)
    return shown


def _input_names(d, reading):
    """{input number: name} for a preamp's strips: its Dante transmit channels' names."""
    tx = [c.get("name") if isinstance(c, dict) else c for c in d.get("tx_channels") or []]
    return {n: tx[n - 1] or "" for n in range(1, min(len(tx), reading.get("inputs") or 8) + 1)}


def _preamp_read(d):
    """Whether a device is a Yamaha preamp (RMP-D8, Rio, Tio) read over RCP."""
    return bool(((d or {}).get("rcp") or {}).get("settings"))


def _sent_at_once(d):
    """(key of its reading, protocol module) of a device whose page sends each change at
    once: a Yamaha preamp's "rcp", else a Glensound device's "comms"."""
    if _preamp_read(d):
        from .. import yamaharcp
        return "rcp", yamaharcp
    from .. import glensound
    return "comms", glensound


def _powersoft_read(d):
    """Whether a device is a Powersoft amplifier with a Controls page: its HTTPS API answered
    (its standby was read), or missed the scan's read once (busy, a timeout: unica.retry_state;
    the page kept, its error in the changes row, read again live)."""
    from .. import unica
    amp = (d or {}).get("unica") or {}
    return amp.get("standby") is not None or unica.retry_state(amp)


def _powersoft_reading(amp):
    """The Controls page's first reading for an amplifier: its last values and health; a
    strip for each output channel (by its model, unica.model_outputs, else the outputs read;
    4 when not known). Not by its temperatures: 4 modules × 2 sides, whatever the model."""
    health = amp.get("health") or {}
    controls = amp.get("controls") or {}
    from .. import unica
    count = unica.model_outputs(amp.get("model")) or len(controls.get("outputs") or []) or 4
    outputs = (controls.get("outputs") or [{"index": n} for n in range(1, count + 1)])[:count]
    return {"meters": {"inputs": [None] * count, "outputs": [None] * count},
            "outputs": outputs, "health": health, "ip": amp.get("ip"),
            "model": amp.get("model"), "matrix": controls.get("matrix"),
            "standby": controls.get("standby", amp.get("standby")),
            "standby_gpi": controls.get("standby_gpi"), "gpio": controls.get("gpio"),
            "speakers": amp.get("speakers")}


def _switch_port(d, model):
    """"SW-STAGE Port 6" for a device's first switch port, or ""."""
    a = (d.get("attachments") or [None])[0]
    if not a:
        return ""
    names = {s["id"]: s["name"] for s in (model or {}).get("switches") or []}
    return "%s %s" % (names.get(a["switch"], a["switch"]), a.get("port") or "")


def config_has(model, item_id):
    """Whether the Config page lists this switch or device (the map's switches, the switches
    found but not read, the intercom and Dante devices)."""
    if not model or not item_id:
        return False
    return any(s["id"] == item_id for s in model.get("switches") or []) or \
        any(d["id"] == item_id for d in unread_switches(model) + unread_devices(model)) or \
        any(d["id"] == item_id for d, _ in config_devices(model))


def _on_off(value, on="On", off="Off"):
    return "" if value is None else on if value else off


def _lacoustics_sections(r, section):
    """An L-Acoustics amplifier's (or P1's) sections: Amplifier, Outputs, Streams, Inputs and
    Ports, from its HTTP API reading."""
    from .. import lacoustics
    state = str(r.get("state") or "")
    failed = r.get("error") not in (None, "", "ok")
    bad_state = state.upper() in ("ERROR", "SHUTDOWN") or failed
    clock = r.get("clock") or {}
    gm = clock.get("grandmaster") or {}
    # Health first, as a Powersoft amplifier's: each sensor, its reading and its state.
    health = []
    if state:
        health.append(["Device State", state.capitalize() + (
            " (%s)" % r["error"] if failed else ""), ("Fault", "bad") if bad_state else "OK"])
    if r.get("temperature") is not None:
        health.append(["Temperature", units.temp(r["temperature"]), "OK"])
    if r.get("humidity") is not None:
        health.append(["Humidity", "%s %%" % r["humidity"], "OK"])
    if r.get("fuse_protect"):
        health.append(["Fuse Protection", str(r["fuse_protect"]).capitalize(),
                       ("Limiting", "warn") if r["fuse_protect"] == "limiting" else "OK"])
    if (r.get("power") or {}).get("smps") is not None:
        health.append(["Power Supply", "Off (standby)" if r.get("standby") and
                       not r["power"]["smps"] else "",
                       "OK" if r["power"]["smps"] or r.get("standby") else ("Fault", "bad")])
    if clock.get("status"):
        status = str(clock["status"]).lower()
        health.append(["Media Clock", " · ".join(
            x for x in (str(clock.get("type") or "").upper(), status.capitalize()) if x),
            "OK" if clock.get("locked") or status == "locked" else
            (status.capitalize(), "bad" if status == "fault" else "warn")])
    hot_ = {"high": ("High", "warn"), "over": ("Over temperature", "bad")}
    for o in r.get("outputs") or []:
        faults = list(o.get("errors") or [])
        if o.get("state") in ("protected", "retry"):
            faults.append(str(o["state"]))
        reading = str(o.get("temperature_state") or "").capitalize()
        if faults:
            mark = (", ".join(faults).capitalize(), "bad")
        elif o.get("clip"):
            mark = ("Clip", "bad")
        elif o.get("temperature_state") in hot_:
            mark = hot_[o["temperature_state"]]
        elif o.get("limit"):
            mark = ("Limit", "warn")
        else:
            mark = "OK"
        health.append(["Output %d" % o["index"], reading, mark])
    section("Health", "State, temperature, power supply, clock and each output, as the "
            "amplifier reports them", ["Sensor", "Reading", "State"], health)
    rows = [
        ("Model", r.get("model")), ("Name", r.get("name")),
        ("Firmware", r.get("firmware")), ("Serial Number", r.get("serial")),
        ("Standby", _on_off(r.get("standby"))),
        ("Clock Source", " · ".join(
            x for x in (str(clock.get("type") or "").upper(),
                        str(clock.get("status") or "").capitalize()) if x)),
        ("Primary Grandmaster", gm.get("primary") or ""),
        ("Secondary Grandmaster", gm.get("secondary") or ""),
        ("Redundancy", _on_off(r.get("redundancy"))),
        ("Preset", lacoustics.preset_text(r)),
        ("Layout", r.get("layout") or "")]
    section("Amplifier", "Read over the L-Acoustics HTTP API", ["Setting", "Value"],
            [[k, v] for k, v in rows if v not in ("", None, ("", None))])
    outputs = r.get("outputs") or []
    hot = {"high": ("High", "warn"), "over": ("Over", "bad")}
    section("Outputs", "Each output's state and settings, as the amplifier reports them",
            ["Output", "State", "Temperature", "Clip", "Limit", "Mute", "Gain", "Delay",
             "Volume", "Polarity", "Faults"],
            [[str(o["index"]),
              (str(o.get("state") or "").capitalize(),
               "bad" if o.get("state") in ("protected", "retry") or o.get("errors")
               else None),
              hot.get(o.get("temperature_state"), str(o.get("temperature_state") or "")
                      .capitalize()),
              ("Clip", "bad") if o.get("clip") else "",
              ("Limit", "warn") if o.get("limit") else "",
              _on_off(o.get("mute"), "Muted", ""),
              "" if o.get("gain") is None else "%g dB" % o["gain"],
              "" if o.get("delay") is None else "%d samples" % o["delay"],
              "" if o.get("volume") is None else str(o["volume"]),
              _on_off(o.get("invert"), "Inverted", "Normal"),
              (", ".join(o.get("errors") or []), "bad") if o.get("errors") else ""]
             for o in outputs])

    def side(s):
        error = (s or {}).get("error")
        text = str((s or {}).get("state") or "").capitalize()
        if error and error != "NONE":
            return ("%s · %s" % (text, lacoustics.STREAM_ERRORS.get(error, error.lower())),
                    "warn")
        return text
    streams = r.get("streams") or []
    if r.get("clock_stream"):
        streams = [dict(r["clock_stream"], index="Clock")] + streams
    if streams:
        section("Streams", "The AVB stream inputs on the primary and secondary networks",
                ["Stream", "Status", "Primary", "Secondary"],
                [[str(s["index"]), str(s.get("status") or "").capitalize(),
                  side(s.get("primary")), side(s.get("secondary"))] for s in streams])
    inputs = [["AES %d" % a["index"], ("Locked" if a.get("lock") else ("Not locked", "warn"))
               if a.get("lock") is not None else "", str(a.get("report") or "").capitalize()]
              for a in r.get("aes") or []]
    if r.get("fallback"):
        inputs.append(["Fallback", ("In use on channel %s" % ", ".join(
            map(str, r["fallback"])), "warn"), ""])
    if inputs:
        section("Inputs", "AES inputs and the network fallback", ["Input", "Lock", "Status"],
                inputs)
    neighbors = {n["local_if"]: n for n in r.get("lldp") or []}
    ports = r.get("ports") or {}
    if ports:
        section("Ports", "The amplifier's own network ports (daisy-chain)",
                ["Port", "Link", "gPTP", "Connected To"],
                [[p.get("name") or k,
                  ("%s %s" % (L.speed_text(p["speed"]), p.get("duplex") or "")).strip()
                  if p.get("up") and p.get("speed") else ("Up" if p.get("up") else "No link"),
                  {True: "Running", False: ("Not running", "warn")}.get(
                      (p.get("gptp") or {}).get("capable"), "") if p.get("up") else "",
                  (neighbors.get(int(k)) or {}).get("sys_name") or ", ".join(
                      (neighbors.get(int(k)) or {}).get("addresses") or [])]
                 for k, p in sorted(ports.items(), key=lambda x: int(x[0]))])


def config_devices(model):
    """The devices other than switches that the Config tab lists: [(device, group)], the
    intercom devices first ("Intercom"), then the Dante devices ("Dante")."""
    devices = model.get("devices") or []
    comms_ids = [e["device"] for e in model.get("comms") or [] if e.get("device")]
    by_id = {d["id"]: d for d in devices}
    out = [(by_id[i], "Intercom") for i in comms_ids if i in by_id]
    seen = set(comms_ids)
    amps = [d for d in sorted(devices, key=lambda d: L.natural_key(d["name"]))
            if d.get("lacoustics") and d["id"] not in seen]
    out += [(d, "L-Acoustics") for d in amps]
    seen |= {d["id"] for d in amps}
    processors = [d for d in sorted(devices, key=lambda d: L.natural_key(d["name"]))
                  if d.get("directout") and not d.get("dante") and d["id"] not in seen]
    out += [(d, "DirectOut") for d in processors]  # (one with Dante: in the Dante group)
    seen |= {d["id"] for d in processors}
    receivers = [d for d in sorted(devices, key=lambda d: L.natural_key(d["name"]))
                 if d.get("wireless") and d["id"] not in seen]  # (#68)
    out += [(d, "Wireless") for d in receivers]
    seen |= {d["id"] for d in receivers}
    out += [(d, "Dante") for d in sorted(devices, key=lambda d: L.natural_key(d["name"]))
            if d.get("dante") and d["id"] not in seen and not d.get("virtual")]
    return out


# A port's error and discard counters: (key, where it is: the port or its stats, name, what it
# usually means).
PORT_COUNTERS = (
    ("in_errors", "port", "Input Errors", "Frames received with any error (the total)."),
    ("fcs_errors", "stats", "FCS (CRC) Errors",
     "Frames damaged in transit: a faulty cable, connector or patch, or interference."),
    ("alignment_errors", "stats", "Alignment Errors",
     "Frames that did not end on a whole byte: usually a duplex mismatch or a bad cable."),
    ("symbol_errors", "stats", "Symbol Errors",
     "Invalid signals on the wire: a bad cable, a dirty fiber or a weak SFP."),
    ("frame_too_long", "stats", "Frames Too Long",
     "Frames over the maximum size: a device sending jumbo frames the port does not accept."),
    ("mac_rx_errors", "stats", "Receive Errors (Other)",
     "Frames the port could not receive for another reason (often overload)."),
    ("late_collisions", "stats", "Late Collisions",
     "Collisions late in a frame: a duplex mismatch (one side half duplex)."),
    ("excessive_collisions", "stats", "Excessive Collisions",
     "Frames dropped after 16 collisions: a half-duplex link that is overloaded."),
    ("out_errors", "stats", "Output Errors", "Frames the port could not send."),
    ("mac_tx_errors", "stats", "Send Errors (Other)",
     "Frames the port could not send for another reason."),
    ("in_discards", "stats", "Input Discards",
     "Good frames dropped on the way in: the switch was too busy, or the frame was for a "
     "VLAN the port is not in."),
    ("out_discards", "port", "Output Discards",
     "Good frames dropped on the way out: the port's queue was full (too much traffic for "
     "the link, or QoS)."),
)


def port_errors_html(sw, port):
    """A port's error and discard counters, each with what it usually means (rich text)."""
    stats = port.get("stats") or {}
    rows = []
    for key, where, name, meaning in PORT_COUNTERS:
        value = (port if where == "port" else stats).get(key)
        if value is None:
            continue
        mark = " style='color:%s'" % theme.STATUS["error"] if value else ""
        rows.append("<tr><td%s><b>%s</b></td><td align=right%s>%s</td><td>%s</td></tr>" % (
            mark, name, mark, value, meaning))
    title = "<p><b>%s %s</b>: counted since the switch started.</p>" % (
        sw["name"], port.get("name") or "")
    if not rows:
        return title + "<p>The switch does not report error counts for this port.</p>"
    return title + "<table cellspacing=6>%s</table>" % "".join(rows)


def _shown_key(model, item_id, colors):
    """What the Config page shows for a switch or device, as text: the same text, nothing to
    fill again."""
    if not model or item_id is None:
        return None
    import json
    item = next((s for s in model.get("switches") or [] if s["id"] == item_id), None) or \
        next((d for d in model.get("devices") or [] if d["id"] == item_id), None)
    issues = [i for i in model.get("issues") or []
              if item_id in (i.get("device"), i.get("switch"))]
    try:
        return json.dumps([item, issues, id(colors)], sort_keys=True, default=str)
    except (TypeError, ValueError):
        return None


class TapeChip(QWidget):
    """An amplifier's cable tape beside the Device list: its colors side by side, the fanout
    label on them (as the tape on its cable). `clicked`: Set Cable Tape…."""

    clicked = Signal()

    def __init__(self):
        super().__init__()
        self.colors, self.text, self.outlined = [], "", False
        self.setCursor(Qt.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)

    def set_tape(self, colors, text, outlined=False):
        """`colors` (as drawn, "#rrggbb"), `text`; `outlined`: no tape (the text in a gray
        outline)."""
        self.colors, self.text, self.outlined = list(colors), text, outlined
        self.updateGeometry()
        self.update()

    def sizeHint(self):
        font = QFont(self.font())
        font.setBold(True)
        return QSize(max(48, QFontMetrics(font).horizontalAdvance(self.text) + 20),
                     max(22, QFontMetrics(font).height() + 8))

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()

    def paintEvent(self, _):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
            c = theme.colors(theme.is_dark())
            font = QFont(self.font())
            font.setBold(True)
            p.setFont(font)
            if self.outlined or not self.colors:
                p.setPen(QPen(c["border"], 1))
                p.setBrush(Qt.NoBrush)
                p.drawRoundedRect(rect, 6, 6)
                p.setPen(c["faint"])
                p.drawText(rect, Qt.AlignCenter, self.text)
                return
            # As a Monitoring tile's title bar (split tape): the first color, then the later ones
            # on the same diagonal; the text in the ink that reads on the color under it.
            from .monitoring import HEAD, SPLIT, SPLIT_END, TILE_W, _ink, _split_side
            path = QPainterPath()
            path.addRoundedRect(rect, 6, 6)
            tape = [QColor(x) for x in self.colors]
            start = rect.topLeft()
            end = start + QPointF(rect.width(), rect.width() * (HEAD + 30) / TILE_W)
            grad = QLinearGradient(start, end)
            grad.setColorAt(0, tape[0])
            step = (SPLIT_END - SPLIT) / max(1, len(tape) - 1)
            ats = [SPLIT + i * step for i in range(len(tape) - 1)]
            parts = []
            for i, (at, color) in enumerate(zip(ats, tape[1:])):
                grad.setColorAt(at, tape[i])
                grad.setColorAt(at + 0.0001, color)
                part = _split_side(start, end, at)
                if i + 1 < len(ats):
                    part = part.subtracted(_split_side(start, end, ats[i + 1]))
                parts.append((part, _ink(color)))
            grad.setColorAt(1, tape[-1])
            p.fillPath(path, QBrush(grad))
            # Each word in one ink: the one for the color under its middle (no letter split
            # between two inks); a separator in its word's ink.
            import re
            metrics = QFontMetrics(font)
            x, y = rect.left() + 10, rect.center().y()
            pen = _ink(tape[0])
            for piece in re.split(r"(\W+)", self.text):
                if not piece:
                    continue
                width = metrics.horizontalAdvance(piece)
                if re.match(r"\w", piece):
                    mid = QPointF(x + width / 2.0, y)
                    pen = next((ink for part, ink in parts if part.contains(mid)),
                               _ink(tape[0]))
                p.setPen(pen)
                p.drawText(QRectF(x, rect.top(), width + 1, rect.height()),
                           Qt.AlignVCenter | Qt.AlignLeft, piece)
                x += width


class _ShrinkingComboBox(QComboBox):
    """A pop-up menu as wide as its longest name when there is room, narrower when there is
    not: the name shown is then shortened with "…"."""

    def minimumSizeHint(self):
        return QSize(min(160, super().minimumSizeHint().width()),
                     super().minimumSizeHint().height())

    def paintEvent(self, _event):
        painter = QStylePainter(self)
        option = QStyleOptionComboBox()
        self.initStyleOption(option)
        painter.drawComplexControl(QStyle.CC_ComboBox, option)
        room = self.style().subControlRect(QStyle.CC_ComboBox, option,
                                           QStyle.SC_ComboBoxEditField, self).width()
        option.currentText = self.fontMetrics().elidedText(option.currentText, Qt.ElideRight,
                                                           room)
        painter.drawControl(QStyle.CE_ComboBoxLabel, option)


class _ScrollRow(QScrollArea):
    """A row of controls that scrolls sideways when there is no room for all of it, instead of
    asking its page for that width."""

    def __init__(self, row):
        super().__init__()
        self.setWidget(row)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        for widget in (self, self.viewport(), row):
            widget.setAutoFillBackground(False)
        self.viewport().setStyleSheet("background: transparent")

    def _height(self):
        row = self.widget()
        bar = self.horizontalScrollBar()
        cut = row.minimumSizeHint().width() > self.viewport().width()
        return row.sizeHint().height() + (bar.sizeHint().height() if cut else 0)

    def sizeHint(self):
        return QSize(self.widget().sizeHint().width(), self._height())

    def minimumSizeHint(self):
        return QSize(0, self._height())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.updateGeometry()  # (the scroll bar may have come or gone)


class _DeviceItem(QStandardItem):
    """A cell of another device's table, colored by its mark ("warn", "bad")."""

    def __init__(self, text, mark):
        super().__init__(text)
        key = text.lower()
        number = re.match(r"^-?\d+(\.\d+)?", text)
        self.setData((0, float(number.group(0))) if number else (1, key), SORT_ROLE)
        if mark:
            self.setForeground(QColor(theme.STATUS["warning" if mark == "warn" else "error"]))
