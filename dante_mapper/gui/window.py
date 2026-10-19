"""The app's main window.

    Network      the map: switches with their devices, and the links between them
    Devices      every device in a sortable, searchable table
    Flows        every audio flow (Dante subscriptions and AVB stream bindings), as a grid
    Connections  talkers on the left, listeners on the right, a line for each connection
    Clock        PTP leaders and gPTP grandmasters, who follows them, sample rates and lock
    Switches     each managed switch's ports (VLANs tagged/untagged, trunks, LAGs, PoE) and VLANs
    Log          errors and events, scan to scan

On the left, the sidebar lists what's worth a look; on the right, Details shows the selected
device, switch or flow, with Flash front panel. The scanner runs behind it (engine.py).
"""

import copy
import html
import json
import os
import re
import sys
import threading
import time

from PySide6.QtCore import (QEvent, QPointF, QSettings, QSize, QSortFilterProxyModel, Qt,
                            QTimer, QUrl, Signal)
from PySide6.QtGui import (QAction, QActionGroup, QBrush, QColor, QDesktopServices, QIcon,
                           QImage, QKeySequence, QPainter, QPixmap, QStandardItem,
                           QStandardItemModel)
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QButtonGroup, QComboBox,
                               QDialog, QDockWidget, QFileDialog, QFrame, QGridLayout,
                               QHBoxLayout, QInputDialog, QLabel, QLineEdit, QMainWindow, QMenu,
                               QMessageBox, QPlainTextEdit, QProgressBar, QProxyStyle,
                               QPushButton, QSizePolicy, QStyle, QTabWidget, QTableView,
                               QTextBrowser, QToolBar, QToolButton, QVBoxLayout, QWidget)

from .. import (__version__, engine, eventlog, exports, layout as L, logins, netif, nettools,
                offline, pinger, report, routes, topology, wan)
from . import (bridgewindow, clockpage, connections, errorswindow, icons, logpage, mapview,
               offlinedialogs, routing, settingsdialog, sidebar, switches, theme, toolswindow)
from .settingsdialog import SettingsDialog
from .widgets import Blinker, empty_model, issue_lines

APP_NAME = "Network Mapper"
# The pages, in the order of the toolbar's segmented control (and Ctrl/⌘+1 to 7).
PAGES = ("Network", "Devices", "Flows", "Connections", "Clock", "Switches", "Log")
# What each page's button says about it, on hover.
PAGE_TIPS = {
    "Network": "The map: switches with their devices and the links between them",
    "Devices": "Every device in a table you can sort and filter",
    "Flows": "The routing grid: transmitters across the top, receivers down the side",
    "Connections": "Talkers on the left, listeners on the right, a line for each connection",
    "Clock": "PTP leaders and gPTP grandmasters, who follows them, sample rates and lock",
    "Switches": "Each managed switch's ports and VLANs",
    "Log": "Errors and events, scan to scan",
}
# The search field's grey hint on each page: on the map it finds, in a table it filters.
PLACEHOLDERS = {"Network": "Find a device", "Devices": "Filter devices", "Flows": "Filter flows",
                "Connections": "Filter devices", "Clock": "Filter devices",
                "Switches": "Find a device", "Log": "Filter the log"}
# And its tooltip: what typing there does on each page.
SEARCH_TIPS = {
    "Network": "Find devices on the map by name, IP, MAC, model or switch port. Enter: the "
               "next match, Shift+Enter: the one before, Esc: clear",
    "Devices": "Show only the devices whose row has this text in it. Esc: clear",
    "Flows": "Show only the devices matching this text. Esc: clear",
    "Connections": "Show only the devices matching this text. Esc: clear",
    "Clock": "Show only the devices whose name has this text in it. Esc: clear",
    "Switches": "Find a device on the map by name, IP, MAC, model or switch port. Enter: the "
                "next match, Esc: clear",
    "Log": "Show only the log entries with this text in them. Esc: clear",
}
HELP_URL = "https://github.com/bacoj913/Network-Mapper"
# A device's kind, as people say it (the Type column, the sidebar's headings).
KIND_NAMES = {"dante": "Dante", "amplifier": "Amplifier", "avb": "AVB", "other": "Other",
              "network": "Network gear", "group": "Group", "self": "This computer"}


def esc(text):
    """Text made safe to put in HTML (Details, tooltips): &, < and > escaped; None is ""."""
    return (str(text if text is not None else "").replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;"))


def _vlan_text(attachment):
    """A port's VLANs, short: "10" on an access port, "1 + 10,20 tagged" on a trunk."""
    if not attachment.get("mode"):
        return ""
    tagged = attachment.get("tagged") or []
    native = attachment.get("vlan")
    if not tagged:
        return str(native or "")
    text = switches.vlan_list(tagged) + " tagged"
    return "%s + %s" % (native, text) if native else text


def dot_icon(color, size=10):
    """A small round status light in `color` (a shape too, in colour-blind mode), as an
    icon `size` pixels across."""
    pix = QPixmap(size, size)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing)
    p.setBrush(QColor(color))
    p.setPen(Qt.NoPen)
    theme.draw_mark(p, QPointF(size / 2, size / 2), size / 2 - 1, color)
    p.end()
    return QIcon(pix)


INTERNET = "__internet"  # the Internet node's id on the map (View → Internet)


def _main_ip(device):
    """The address to show for a device: its primary network's (all of them in the tooltip
    and in Details)."""
    ips = device.get("ips") or []
    primary = [ip for ip in ips if not ip.startswith("172.31.")]  # Dante's secondary range
    return (primary or ips or [""])[0]


def _media_clock(device):
    """An AVB / Milan device's media clock: "Locked" or "Unlocked", from its clock domain's
    counters (locked more often than unlocked: locked now), as Hive shows it; "" if unknown."""
    clock = ((device.get("avb") or {}).get("counters") or {}).get("clock") or {}
    if "locked" not in clock or "unlocked" not in clock:
        return ""
    return "Locked" if clock["locked"] > clock["unlocked"] else "Unlocked"


def _avb_error_counts(counters):
    """[(severity, "Stream in 0: 14 packets lost …")] for every error counter above 0 that a
    Milan device reports (its counts since it started)."""
    if not counters:
        return []
    out = []
    links = counters.get("interfaces") or {}
    parts = [("Stream in %s" % uid, c, eventlog.STREAM_COUNTERS)
             for uid, c in sorted((counters.get("streams_in") or {}).items(),
                                  key=lambda kv: int(kv[0]))]
    parts += [(eventlog.link_name(i, len(links)), c, eventlog.INTERFACE_COUNTERS)
              for i, c in sorted(links.items())]
    parts.append(("Media clock", counters.get("clock") or {}, eventlog.CLOCK_COUNTERS))
    for where, values, wanted in parts:
        for counter, severity, what in wanted:
            n = values.get(counter) or 0
            if counter == "gptp_gm_changed":
                n -= 1  # finding its first grandmaster at power-up isn't a change
            if n > 0:
                out.append((severity, "%s: %s" % (where, what.format(
                    n=n, times=eventlog.times(n)))))
    return out


class DetailsPanel(QWidget):
    """The Details panel (right): the selected device, switch or flow, with a Flash front
    panel button for devices that can, and a line for notes (ping results and the like)."""

    flashClicked = Signal()
    linkClicked = Signal(str)

    def __init__(self):
        """Lay out the title, the Flash button, the note line and the body."""
        super().__init__()
        box = QVBoxLayout(self)
        box.setContentsMargins(10, 10, 10, 10)
        self.title = QLabel("Nothing selected")
        f = self.title.font()
        f.setPointSizeF(f.pointSizeF() * 1.3)
        f.setBold(True)
        self.title.setFont(f)
        self.title.setWordWrap(True)
        box.addWidget(self.title)
        self.flash = QPushButton("Flash front panel")
        self.flash.setToolTip("Make the device's lights flash so you can find it")
        self.flash.clicked.connect(self.flashClicked)
        self.flash.hide()
        box.addWidget(self.flash)
        self.note = QLabel()
        self.note.setWordWrap(True)
        self.note.hide()
        box.addWidget(self.note)
        self.body = QTextBrowser()
        self.body.setOpenLinks(False)
        self.body.anchorClicked.connect(lambda url: self.linkClicked.emit(url.toString()))
        self.body.setFrameShape(QTextBrowser.NoFrame)
        box.addWidget(self.body, 1)

    def show_html(self, title, html, flash=False):
        """Show `title` and its details (HTML); the Flash button only if `flash` is True."""
        self.title.setText(title)
        self.body.setHtml(html)
        self.flash.setVisible(flash)
        self.note.hide()

    def show_note(self, text):
        """Show a short note under the title (a ping's result, "Sending…")."""
        self.note.setText(text)
        self.note.show()


class DockTitle(QLabel):
    """A side panel's heading, quiet like a Mac sidebar's: its title in capitals, no buttons
    (View shows and hides the panels)."""

    def __init__(self, dock):
        """Follow the panel's title, in capitals."""
        super().__init__(dock.windowTitle().upper())
        dock.windowTitleChanged.connect(lambda title: self.setText(title.upper()))


SORT_ROLE = Qt.UserRole + 5  # a table cell's sort key (natural order: 10.0.0.9 before .22)
# File → Export: each table's menu item, and what it holds.
EXPORT_TITLES = {"Routing": "Routing Table…", "Devices": "Devices…",
                 "Switch Ports": "Switch Ports…", "VLANs": "VLANs…", "Clocks": "Clocks…",
                 "Errors": "Errors…"}
EXPORT_TIPS = {
    "Routing": "Every connection, receiver by receiver, to Excel or CSV",
    "Devices": "The Devices table, to Excel or CSV",
    "Switch Ports": "Every managed switch's ports: what's on them, speed, VLANs and errors, to "
                    "Excel or CSV",
    "VLANs": "Each switch's VLANs and the ports in them, to Excel or CSV",
    "Clocks": "Each device's clock: leader or follower, domain and lock, to Excel or CSV",
    "Errors": "Every error and warning, to Excel or CSV",
}
# The Devices table's columns: what you look for first at the left (Name and Status stay the
# first two), the network details after.
DEVICE_COLUMNS = ["Name", "Status", "Type", "IP", "Switch", "Model", "Rate", "Clock",
                  "Channels", "Power", "Speed", "VLAN", "Secondary", "MAC"]
# What each column shows, on hover over its header.
DEVICE_COLUMN_TIPS = {
    "Name": "The device's name (your own label, if you've renamed it). A coloured light: it "
            "has an error (red) or a warning (amber)",
    "Status": "OK, or how many errors and warnings it has (hover a cell for them). Red: an "
              "error that can stop audio, its row flashing; amber: a warning",
    "Type": "What it is, and the audio protocols it speaks (Dante, Milan, AVB)",
    "IP": "Its address on the primary network (hover a cell for all of them)",
    "Switch": "The managed switch and port it's plugged into",
    "Model": "Manufacturer and model",
    "Rate": "Its sample rate, in Hz",
    "Clock": "★ Leader: the PTP clock leader the others follow; Follower: follows one. "
             "Locked / Unlocked: a Milan / AVB device's media clock",
    "Channels": "Transmit × receive channels",
    "Power": "A Powersoft amplifier's power: On, Standby, or DMD (controlled by ArmoniaPlus's "
             "Dynamic Music Distribution)",
    "Speed": "The link speed of its switch port",
    "VLAN": "Its switch port's VLAN: one number on an access port; on a trunk, the native VLAN "
            "+ the tagged ones",
    "Secondary": "Where it's plugged into the secondary (redundant) network; \"seen\": heard "
                 "there, port not known",
    "MAC": "Its hardware (MAC) address",
}
MAX_COLUMN = 180  # px: wider text is cut short, the whole of it in the cell's tooltip
STATE_VERSION = 2  # of the saved window layout
# Built-in workspaces: which panels, and which page.
WORKSPACES = {
    "Default": {"status": True, "details": True, "page": "Network"},
    "Map Only": {"status": False, "details": False, "page": "Network"},
    "Troubleshooting": {"status": True, "details": True, "page": "Devices"},
}


natural_key = L.natural_key  # 10.0.0.9 before 10.0.0.22, Gi1/0/2 before Gi1/0/10


def device_text(device, switch_names):
    """Everything a device can be found by, lower case."""
    parts = [device["name"], device.get("original_name"), device.get("manufacturer"),
             device.get("model"), device.get("role")]
    parts += device.get("ips") or []
    parts += device.get("macs") or []
    for a in device.get("attachments") or []:
        parts += [a.get("port"), switch_names.get(a.get("switch"))]
    for m in device.get("members") or []:  # a group card: the devices in it
        parts += [m.get("name"), m.get("manufacturer")] + (m.get("ips") or []) + \
            (m.get("macs") or [])
    return " ".join(str(p) for p in parts if p).lower()


class MainWindow(QMainWindow):
    """The app's main window: the pages (Network, Devices, Flows, …), the sidebar and
    Details, the menus and toolbar, and the scanner behind them."""

    engineReady = Signal(object, str)
    flashDone = Signal(str)  # from the thread that sent the identify
    pingDone = Signal(str, str, bool)  # name, result, reached (from the ping's thread)
    toolDone = Signal(str, object, bool)  # title, result lines, ok (Network Tools' threads)
    routeDone = Signal(bool, str)  # from the thread that sent a routing change

    def __init__(self, options):
        """Load the saved settings and options (`options` from the command line win), build
        the window, and start polling the scanner."""
        super().__init__()
        self.settings = QSettings()  # the app's own (organisation and name set in run())
        self.options = dict(engine.DEFAULTS)
        saved = self.settings.value("options")
        if saved:
            try:
                self.options.update(json.loads(saved))
            except (TypeError, ValueError):
                pass
        for key, value in options.items():
            if value not in (None, "", [], False) or key in ("demo", "load"):
                self.options[key] = value
        self.dark = self.settings.value("dark", True, type=bool)
        self.prefs = self._load_prefs()
        eventlog.LIMIT = int(self.prefs["log_limit"])
        try:  # devices that went offline, still in Errors until they're back
            self.offline = json.loads(self.settings.value("offline_devices", "{}") or "{}")
        except ValueError:
            self.offline = {}
        self.colorblind = self.settings.value("colorblind", False, type=bool)
        self.vibrant = self.settings.value("vibrant", True, type=bool)
        theme.set_mode(self.dark, self.colorblind, self.vibrant)
        self.engine = None
        self.model = self.raw_model = None
        self.generation = -1
        self.selected = None  # ("device"|"hub"|"flow", id)
        self.source = None  # path of an opened map, when showing one
        # Events heard between scans (the scanner keeps listening: see monitor.py), and the
        # live errors they make: a device offline, until it's heard again.
        self.event_seq = 0
        self.live_issues = {}  # device id -> issue
        self.live_reported = {}  # device id -> "offline" / "online": the scan needn't log it
        # Offline mode: changes go to the map on screen (a design), not to the network.
        # Clear Log: each counter's value then (a switch port's input errors, its discards);
        # its error shows again only if the count goes up. Problems that are still true stay.
        try:
            self.counter_baseline = json.loads(self.settings.value("counter_baseline", "{}")
                                               or "{}")
        except ValueError:
            self.counter_baseline = {}
        self.offline_mode = False
        self.design_dirty = False  # changed since going offline
        self.pending_design = None  # going back online: the design, to compare with the scan
        self.saved_path = None  # where Save writes: the map opened or last saved
        self.first_fit = True
        self.setWindowTitle(APP_NAME)
        self.resize(1440, 900)
        self._build()
        self._click_off_everywhere()
        Blinker.shared().tick.connect(self._blink_rows)
        self.engineReady.connect(self._engine_ready)
        self.flashDone.connect(self._flash_done)
        self.pingDone.connect(self._ping_done)
        self.toolDone.connect(self._tool_done)
        self.routeDone.connect(self._route_done)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.timer.start(700)
        self.auto_timer = QTimer(self)  # Settings → General → Rescan automatically
        self.auto_timer.timeout.connect(self._auto_rescan)
        self.apply_prefs(self.prefs, initial=True)
        geometry = self.settings.value("geometry")
        if geometry is not None:
            self.restoreGeometry(geometry)
        state = self.settings.value("windowState")
        # Saved by this version (a panel closed in an older one stays shown), else the default.
        if state is None or not self.restoreState(state, STATE_VERSION):
            for dock in (self.status_dock, self.details_dock):
                dock.show()
        for dock in (self.status_dock, self.details_dock):
            dock.setFloating(False)

    # --- building the window ------------------------------------------------------------

    def _build(self):
        """Build the window's widgets: the pages, the sidebar and Details panels, the menus
        and toolbar (via _actions) and the status bar."""
        self.colors = theme.colors(self.dark)

        # -- Network: the map --
        self.view = mapview.MapView()
        self.view.deviceClicked.connect(lambda i: self.select("device", i))
        self.view.hubClicked.connect(lambda i: self.select("hub", i))
        self.view.backgroundClicked.connect(self._clicked_off)
        self.view.deviceMenu.connect(self._device_menu)
        self.view.hubMenu.connect(self._hub_menu)
        self.view.backgroundMenu.connect(self._background_menu)
        self.view.deviceDropped.connect(self._device_dropped)
        self.view.reshaped.connect(self._redraw)  # the window changed shape: fill it again
        # Primary | Secondary | Both: which network the map shows, when there's a secondary.
        self.net_switch = QFrame(self.view)
        row = QHBoxLayout(self.net_switch)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        self.net_buttons = {}
        group = QButtonGroup(self.net_switch)
        self.network_view = self.settings.value("network_view", "primary")
        for key, text, tip in (("primary", "Primary", "The primary network"),
                               ("secondary", "Secondary", "The secondary (redundant) network"),
                               ("both", "Both", "Both networks, each device once")):
            button = QToolButton()
            button.setText(text)
            button.setToolTip(tip)
            button.setCheckable(True)
            button.setFocusPolicy(Qt.NoFocus)
            button.setObjectName({"primary": "first", "both": "last"}.get(key, "middle"))
            button.setChecked(key == self.network_view)
            button.clicked.connect(lambda _=False, k=key: self.show_network(k))
            group.addButton(button)
            row.addWidget(button)
            self.net_buttons[key] = button
        self.view.set_overlay_left(self.net_switch)
        self.find_matches, self.find_at = [], -1  # Find: the devices found, and which one

        # -- Devices: a table, sorted and filtered through a proxy --
        self.devices_model = QStandardItemModel()
        self.devices_proxy = QSortFilterProxyModel()
        self.devices_proxy.setSourceModel(self.devices_model)
        self.devices_proxy.setSortRole(SORT_ROLE)
        self.devices_proxy.setFilterCaseSensitivity(Qt.CaseInsensitive)
        self.devices_proxy.setFilterKeyColumn(-1)
        self.devices_table = self._table(self.devices_proxy)
        self.devices_table.clicked.connect(self._device_row_clicked)
        self.devices_table.doubleClicked.connect(self._device_row_double_clicked)
        self.devices_table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.devices_table.customContextMenuRequested.connect(
            lambda pos: self._device_menu(
                self.devices_table.indexAt(pos).data(Qt.UserRole),
                self.devices_table.viewport().mapToGlobal(pos)))

        # Flows: the routing grid (transmitters across the top, receivers down the side).
        self.routing_view = routing.RoutingView()
        self.routing_view.clicked.connect(self._routing_clicked)

        # Connections: talkers left, listeners right, a line for each connection.
        self.connections_page = connections.ConnectionsPage()
        canvas = self.connections_page.canvas
        canvas.deviceClicked.connect(lambda i: self.select("device", i))
        canvas.flowClicked.connect(self._connection_clicked)
        canvas.routeRequested.connect(self.route)

        # Clock: PTP leaders, gPTP grandmasters, who follows them, sample rates, lock.
        self.clock_page = clockpage.ClockPage(self._table)
        self.clock_page.deviceActivated.connect(lambda i: self.select("device", i))

        # Switches: each managed switch's ports and VLANs.
        self.switches_page = switches.SwitchesPage(self._table)
        self.switches_page.deviceMenu.connect(self._device_menu)
        self.switches_page.deviceActivated.connect(
            lambda i: (self.tabs.setCurrentWidget(self.view), self.select("device", i, True)))

        # Log: errors and events, scan to scan.
        self.log_page = logpage.LogPage(self._save_log_csv)
        self.log_page.activated.connect(self._log_clicked)
        self.log_page.cleared.connect(self._log_cleared)
        try:
            saved = json.loads(self.settings.value("event_log", "[]") or "[]")
        except ValueError:
            saved = []
        self.log_page.set_entries(saved if isinstance(saved, list) else [])
        self.log_last = None  # the map the log last compared with
        self.scanner_seen = set()  # the scanner's warnings logged this session
        self.log_rescan = False

        # The pages; the toolbar's segmented control switches between them (no tab bar).
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.tabBar().hide()
        self.tabs.currentChanged.connect(self._page_changed)
        self.tabs.addTab(self.view, "Network")
        self.tabs.addTab(self.devices_table, "Devices")
        self.tabs.addTab(routing.RoutingPage(self.routing_view), "Flows")
        self.tabs.addTab(self.connections_page, "Connections")
        self.tabs.addTab(self.clock_page, "Clock")
        self.tabs.addTab(self.switches_page, "Switches")
        self.tabs.addTab(self.log_page, "Log")
        self.setCentralWidget(self.tabs)

        # The sidebar (left): problems, groups, devices and switches, to get around.
        self.sidebar = sidebar.Sidebar(dot_icon)
        self.sidebar.issueActivated.connect(self._issue_clicked)
        self.sidebar.deviceActivated.connect(
            lambda i: (self.tabs.setCurrentWidget(self.view), self.select("device", i, True)))
        self.sidebar.switchActivated.connect(self.show_switch)
        self.sidebar.groupChosen.connect(self.use_group)
        self.sidebar.openErrors.connect(self.show_errors)
        self.sidebar.errorsInLog.connect(self.errors_in_log)
        self.sidebar.dismissOffline.connect(self.dismiss_offline)
        self.errors_window = None
        self.sidebar.groupMenu.connect(self._group_menu)
        self.sidebar.deviceMenu.connect(self._device_menu)
        self.group = None  # the quick-select group shown, or None for every device
        self._group_now = set()  # its devices' ids on this map
        dock = QDockWidget("Sidebar", self)
        dock.setObjectName("status")  # its name in saved layouts and workspaces
        dock.setTitleBarWidget(QWidget())  # a source list needs no heading
        dock.setWidget(self.sidebar)
        dock.setFeatures(QDockWidget.DockWidgetClosable)  # no floating off where it's lost
        self.addDockWidget(Qt.LeftDockWidgetArea, dock)
        self.status_dock = dock

        self.details = DetailsPanel()
        self.details.flashClicked.connect(self.flash)
        self.details.linkClicked.connect(self._link_clicked)
        dock = QDockWidget("Details", self)
        dock.setObjectName("details")
        dock.setTitleBarWidget(DockTitle(dock))
        dock.setWidget(self.details)
        dock.setFeatures(QDockWidget.DockWidgetClosable)  # no floating off where it's lost
        self.addDockWidget(Qt.RightDockWidgetArea, dock)
        self.details_dock = dock
        self.details_user_hidden = False  # you closed the pane (View → Details, Map Only)
        self.details_popup = None
        self.resizeDocks([self.status_dock, self.details_dock], [260, 340], Qt.Horizontal)

        # -- menus and toolbar --
        self._actions()

        # -- the status bar --
        self.mode_label = QLabel()
        self.mode_label.setToolTip("What the app is doing or just did: the scan mode, a ping, "
                                   "a routing change, an export")
        self.scan_label = QLabel()
        self.scan_label.setToolTip("The scanner's progress; after a scan, what it found and "
                                   "when")
        self.busy = QProgressBar()
        self.busy.setRange(0, 0)  # no end: it just shows a scan is going on
        self.busy.setMaximumWidth(120)
        self.busy.setMaximumHeight(12)
        self.busy.setToolTip("Scanning…")
        self.busy.hide()
        # Bottom left: the network card the scan uses (pick another to scan that one; …
        # opens Settings), then the connection.
        self.conn_dot = QLabel()
        # (its tooltip says what the light means now: see _show_connection)
        self.conn_label = QLabel()
        self.conn_label.setToolTip("The connection the scan uses: the network card's address "
                                   "and network, or why it can't scan")
        self.iface_box = QComboBox()
        self.iface_box.setToolTip("The network card to scan. Pick another to scan it.")
        self.iface_box.setSizeAdjustPolicy(QComboBox.AdjustToContents)
        self.iface_box.activated.connect(self._interface_picked)
        more = QToolButton()
        more.setText("…")
        more.setToolTip("Settings: what to scan (network cards, switches, logins), display "
                        "and workspace")
        more.setAutoRaise(True)
        more.clicked.connect(self.edit_settings)
        card_label = QLabel(" Network card:")
        card_label.setToolTip(self.iface_box.toolTip())
        self.statusBar().addWidget(card_label)
        self.statusBar().addWidget(self.iface_box)
        self.statusBar().addWidget(more)
        self.statusBar().addWidget(QLabel("  "))
        self.statusBar().addWidget(self.conn_dot)
        self.statusBar().addWidget(self.conn_label)
        self.statusBar().addWidget(self.mode_label)
        self.mode_label.setStyleSheet("color: gray; padding-left: 8px")
        self.statusBar().addPermanentWidget(self.scan_label)
        self.interfaces = []
        self.scanning = False
        self.engine_error = None
        self._refresh_interfaces()
        self.iface_timer = QTimer(self)  # notice a cable pulled out, Wi-Fi joined, …
        self.iface_timer.timeout.connect(self._refresh_interfaces)
        self.iface_timer.start(10000)
        self.statusBar().addPermanentWidget(self.busy)
        self.apply_theme()

    def _table(self, model):
        """A read-only, sortable table showing `model`, one row selected at a time, in the
        window's style. Returns the QTableView."""
        table = QTableView()
        table.setModel(model)
        table.setSortingEnabled(True)
        table.sortByColumn(0, Qt.AscendingOrder)
        table.setSelectionBehavior(QAbstractItemView.SelectRows)
        table.setSelectionMode(QAbstractItemView.SingleSelection)
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        table.setAlternatingRowColors(True)
        table.verticalHeader().hide()
        table.verticalHeader().setDefaultSectionSize(24)
        table.horizontalHeader().setStretchLastSection(True)
        table.setShowGrid(False)
        table.setWordWrap(False)
        return table

    def _action(self, text, slot, shortcut=None, checkable=False, checked=False, tip=None):
        """A menu / toolbar action that calls `slot` (with the new state, if `checkable`).
        "{keys}" in `tip` becomes the shortcut as this computer writes it (⌘S on a Mac, Ctrl+S
        elsewhere). Returns the QAction."""
        action = QAction(text, self)
        if shortcut:
            action.setShortcut(QKeySequence(shortcut))
        if checkable:
            action.setCheckable(True)
            action.setChecked(checked)
            action.toggled.connect(slot)
        else:
            action.triggered.connect(slot)
        if tip:
            action.setToolTip(tip.replace(
                "{keys}", action.shortcut().toString(QKeySequence.NativeText)))
        return action

    def _actions(self):
        """Make every action, then the menu bar and the toolbar that show them."""
        a = self._action

        # -- the toolbar's actions, and File's --
        self.act_rescan = a("Rescan", self.manual_rescan, QKeySequence.Refresh,
                            tip="Scan again (F5)")
        # The sidebar, shown and hidden like Finder's and Mail's (⌃⌘S on a Mac).
        self.act_sidebar = self.status_dock.toggleViewAction()
        self.act_sidebar.setText("Sidebar")
        self.act_sidebar.setShortcut(QKeySequence("Meta+Ctrl+S" if sys.platform == "darwin"
                                                  else "Ctrl+Alt+S"))
        self.act_sidebar.setToolTip("Show or hide the sidebar (%s)" % (
            "⌃⌘S" if sys.platform == "darwin" else "Ctrl+Alt+S"))
        self.act_settings = a("Settings…", lambda: self.edit_settings(), "Ctrl+,",
                              tip="Settings: what to scan, display and workspace ({keys})")
        self.act_open = a("Open Map…", self.open_map, QKeySequence.Open,
                          tip="Open a saved map, to look at or change offline ({keys})")
        self.act_save = a("Save Map…", self.save_map, QKeySequence.Save,
                          tip="Save the map to a file, to open again later ({keys})")
        self.act_export = a("Picture of the Map…", self.export_picture, "Ctrl+E",
                            tip="The whole map as a PNG picture ({keys})")
        self.act_export_all = a("Everything (Excel Workbook)…", lambda: self.export_table(None),
                                "Ctrl+Shift+X", tip="Routing, devices, switch ports, VLANs, "
                                "clocks and errors: a sheet each ({keys})")
        self.act_export_report = a("Network Report (PDF)…", self.export_report,
                                   tip="The network on a few pages: summary, the map, problems, "
                                       "switches, devices, routing and VLANs")
        self.export_actions = {name: a(EXPORT_TITLES[name], lambda _=False, n=name:
                                       self.export_table(n), tip=EXPORT_TIPS.get(name))
                               for name in exports.TABLES}

        # -- offline designs and routing files --
        self.act_offline = a("Work Offline", self.set_offline, "Ctrl+Shift+O", checkable=True,
                             tip="Change the map, not the network: design a system or edit one "
                                 "with no devices connected; go back online to compare and "
                                 "send the routing ({keys})")
        self.act_new_design = a("New Offline Design", self.new_design, "Ctrl+Shift+N",
                                tip="Start an empty design, offline: add virtual devices and "
                                    "route them ({keys})")
        self.act_add_virtual = a("Add Virtual Device…", lambda: self.add_virtual(),
                                 "Ctrl+Shift+D", tip="Add a device that isn't on the network "
                                                     "(offline mode) ({keys})")
        self.act_save_routing = a("Save Routing…", self.save_routing, "Ctrl+Shift+R",
                                  tip="Every connection to a file, to load back another day "
                                      "({keys})")
        self.act_load_routing = a("Load Routing…", self.load_routing, "Ctrl+Shift+L",
                                  tip="Make the routing match a saved file: connects what "
                                      "differs, clears what shouldn't be there ({keys})")
        self.act_quit = a("Quit", self.close, QKeySequence.Quit,
                          tip="Close Network Mapper ({keys})")
        self.act_quit.setMenuRole(QAction.QuitRole)

        # -- the map: zoom, find, and what it shows --
        self.act_fit = a("Zoom to Fit", self.view.fit, "Ctrl+0",
                         tip="Show the whole network (Ctrl/⌘+0)")
        self.act_find = a("Find Device…", self.find, QKeySequence.Find,
                          tip="Find a device on the map (Ctrl/⌘+F)")
        self.act_zoom_in = a("Zoom In", lambda: self.view.zoom(1.25), QKeySequence.ZoomIn,
                             tip="Zoom the map in ({keys}, or Ctrl/⌘ + scroll, or pinch)")
        self.act_zoom_out = a("Zoom Out", lambda: self.view.zoom(0.8), QKeySequence.ZoomOut,
                              tip="Zoom the map out ({keys}, or Ctrl/⌘ + scroll, or pinch)")
        self.act_audio = a("Audio Only", self._audio_only, "Ctrl+Shift+A", checkable=True,
                           checked=self.settings.value("audio_only", False, type=bool),
                           tip="Show only audio devices and the network's own gear (routers, "
                               "access points, switches): hide computers, printers, phones and "
                               "the rest (Ctrl/⌘+Shift+A)")
        self.act_internet = a("Internet", self._internet_toggled, "Ctrl+Shift+I",
                              checkable=True,
                              checked=self.settings.value("show_internet", True, type=bool),
                              tip="Show the internet under the router: the public address, "
                                  "the provider and how quickly it answers (Ctrl/⌘+Shift+I)")
        self.wan = wan.WanWatch()
        self.wan_shown = None  # the Internet node's subtitle as drawn
        self.act_labels = a("Link Labels", self._redraw, checkable=True,
                            checked=self.settings.value("show_labels", True, type=bool),
                            tip="Show the ports and speed of the links between switches")

        # Map Overlays (View menu): each on its own, each remembered.
        def overlay(text, key, default, tip):
            """A checkable Map Overlays action, remembered under `key` in the settings."""
            return a(text, self._overlays_changed, checkable=True,
                     checked=self.settings.value(key, default, type=bool), tip=tip)

        self.act_ports = overlay("Switch Ports", "overlay_ports", False,
                                 "Each device's switch port on its row (\"Port 5\"; amber when "
                                 "slower than a gigabit, red with input errors). Off, the port "
                                 "is still on hover and in Details")
        self.act_traffic = overlay("Traffic (Up / Down)", "overlay_traffic", True,
                                   "Each device's traffic, and each switch link's, from the "
                                   "switches' counters")
        self.act_load = overlay("Link Load Colours", "overlay_load", True,
                                "Switch links turn amber past half full, red past 80%")
        self.act_cable = overlay("Cable Lengths", "overlay_cable", True,
                                 "Each device's cable, from the switches' cable tests (Beta)")
        self.act_ping = overlay("Ping Times", "overlay_ping", False,
                                "Each device's response time and lost replies: one small ping "
                                "per device every 10 s, while this is on (ping can't see "
                                "traffic: that's the switches' counters)")

        # -- Network Tools (a menu of their own, and in right-click menus) --
        self.path = None  # Trace Path: its hops, lit on the map
        self.tools_window = None
        self.act_tool_ping = a("Ping…", lambda: self.tool("ping"), "Ctrl+Shift+P",
                               tip="Ping the selected device, or an address you type "
                                   "({keys})")
        self.act_traceroute = a("Traceroute…", lambda: self.tool("traceroute"),
                                tip="The routers on the way to the selected device, or an "
                                    "address you type (the internet, say)")
        self.act_lookup = a("Look Up Name…", lambda: self.tool("lookup"),
                            tip="The name for an address, or the address for a name")
        self.act_trace_path = a("Trace Path To…", lambda: self.trace_path(), "Ctrl+Shift+T",
                                tip="The way from the selected device to another, switch by "
                                    "switch and port by port, lit on the map ({keys})")
        self.act_clear_path = a("Clear Path", self.clear_path,
                                tip="Stop lighting the traced path on the map")
        self.act_clear_path.setEnabled(False)
        self.act_tools_window = a("Show Results", lambda: self._tools_window().show_now(),
                                  tip="The Network Tools window: every ping, traceroute and "
                                      "lookup so far")
        self.rates = {}  # switch id -> {port: [in, out]}: the latest traffic
        self.pinger = pinger.Pinger()
        self.pings = {}  # device id -> (text, level): the latest ping times

        # -- appearance, the selected device, and the other windows --
        self.act_dark = a("Dark Theme", self._toggle_theme, checkable=True, checked=self.dark,
                          tip="Dark colours when ticked, light ones when not")
        self.act_vibrant = a("Vibrant Colours", self.set_vibrant, checkable=True,
                             checked=self.vibrant,
                             tip="Routers, switches and access points in their full colour")
        self.act_flash = a("Flash", self.flash, "Ctrl+I",
                           tip="Flash the selected device's front panel (Ctrl/⌘+I)")
        self.act_flash.setEnabled(False)
        self.act_rename = a("Rename Device…", self.rename, "F2",
                            tip="Give the selected device your own label (F2)")
        self.act_rename.setEnabled(False)
        self.act_log = a("Scan Log", self.show_log,
                         tip="The scanner's own notes from the last scan: what it asked and "
                             "what answered")
        self.act_bridge = a("Dante ↔ Milan Bridge (Beta)…", self.show_bridge,
                            tip="The built-in Dante ↔ Milan / AVB bridge (groundwork)")
        self.bridge_window = None
        self.act_errors = a("Errors Window", self.show_errors, "Ctrl+Shift+E",
                            tip="Every error in full, in a window of its own ({keys})")
        self.act_clear_log = a("Clear Log", lambda: self.log_page.clear(),
                               tip="Empty the Log. Errors that are only counts (a port's input "
                                   "errors) go too, until the count rises again")
        self.act_about = a("About Network Mapper", self.about,
                           tip="The app's version")
        self.act_about.setMenuRole(QAction.AboutRole)

        # More actions, for a full menu bar (on a Mac: the app menu gets About, Settings and
        # Quit by their roles, and Hide, Hide Others and Services from the system).
        self.act_settings.setMenuRole(QAction.PreferencesRole)
        self.act_rescan.setShortcuts([QKeySequence.Refresh, QKeySequence("Ctrl+R")])
        self.act_close = a("Close Window", self.close, QKeySequence.Close,
                           tip="Close the window, which quits the app ({keys})")
        self.act_save.setText("Save Map")
        self.act_save_as = a("Save Map As…", lambda: self.save_map(ask=True),
                             QKeySequence.SaveAs, tip="Save the map to a new file ({keys})")
        self.act_find_next = a("Find Next", lambda: self._find_again(1), QKeySequence.FindNext,
                               tip="The next device found ({keys}, or Enter in the search "
                                   "field)")
        self.act_find_prev = a("Find Previous", lambda: self._find_again(-1),
                               QKeySequence.FindPrevious,
                               tip="The device found before this one ({keys}, or Shift+Enter "
                                   "in the search field)")
        # Edit commands go to whatever has the keyboard (see _edit).
        self.act_undo = a("Undo", lambda: self._edit("undo"), QKeySequence.Undo,
                          tip="Undo typing in a text box ({keys})")
        self.act_redo = a("Redo", lambda: self._edit("redo"), QKeySequence.Redo,
                          tip="Redo typing in a text box ({keys})")
        self.act_cut = a("Cut", lambda: self._edit("cut"), QKeySequence.Cut,
                         tip="Cut the selected text ({keys})")
        self.act_copy = a("Copy", lambda: self._edit("copy"), QKeySequence.Copy,
                          tip="Copy the selected text, table row, or the selected device's "
                              "name, IPs and MACs ({keys})")
        self.act_paste = a("Paste", lambda: self._edit("paste"), QKeySequence.Paste,
                           tip="Paste into a text box ({keys})")
        self.act_select_all = a("Select All", lambda: self._edit("selectAll"),
                                QKeySequence.SelectAll,
                                tip="Select all the text or rows ({keys})")
        self.act_full = a("Enter Full Screen", self._toggle_full_screen,
                          QKeySequence.FullScreen,
                          tip="Fill the screen with the window, or go back ({keys})")
        self.act_minimize = a("Minimize", self.showMinimized, "Ctrl+M",
                              tip="Put the window in the Dock / taskbar ({keys})")
        self.act_zoom_window = a("Zoom", self._zoom_window,
                                 tip="Make the window as big as the screen, or put it back")
        self.act_front = a("Bring All to Front", lambda: (self.showNormal() if
                                                          self.isMinimized() else None,
                                                          self.raise_(), self.activateWindow()),
                           tip="Bring the app's windows in front of the others")
        self.act_help = a("Network Mapper Help",
                          lambda: QDesktopServices.openUrl(QUrl(HELP_URL)),
                          QKeySequence.HelpContents,
                          tip="The app's help pages, in your browser ({keys})")
        self.act_keys = a("Keyboard Shortcuts", self.show_shortcuts,
                          tip="Every keyboard shortcut, in a list")
        self.act_report = a("Report a Problem…",
                            lambda: QDesktopServices.openUrl(QUrl(HELP_URL + "/issues")),
                            tip="Tell us about a bug or ask for a feature (opens the issue "
                                "tracker in your browser)")

        # -- the menu bar --
        # File
        bar = self.menuBar()
        m = bar.addMenu("&File")
        m.setToolTipsVisible(True)
        m.addAction(self.act_new_design)
        m.addAction(self.act_open)
        self.recent_menu = m.addMenu("Open Recent")
        self.recent_menu.setToolTipsVisible(True)
        self.recent_menu.aboutToShow.connect(self._fill_recent)
        m.addSeparator()
        m.addAction(self.act_close)
        m.addAction(self.act_save)
        m.addAction(self.act_save_as)
        m.addSeparator()
        m.addAction(self.act_save_routing)
        m.addAction(self.act_load_routing)
        m.addSeparator()
        export = m.addMenu("Export")
        export.setToolTipsVisible(True)
        for name in exports.TABLES:
            export.addAction(self.export_actions[name])
        export.addSeparator()
        export.addAction(self.act_export_report)
        export.addAction(self.act_export_all)
        export.addSeparator()
        export.addAction("Log…", lambda: self.log_page.export()).setToolTip(
            "The Log, as the Log page's filters show it, to Excel or CSV")
        export.addAction(self.act_export)
        m.addSeparator()
        m.addAction(self.act_quit)
        # Edit
        m = bar.addMenu("&Edit")
        m.setToolTipsVisible(True)
        for act in (self.act_undo, self.act_redo):
            m.addAction(act)
        m.addSeparator()
        for act in (self.act_cut, self.act_copy, self.act_paste, self.act_select_all):
            m.addAction(act)
        m.addSeparator()
        find = m.addMenu("Find")
        find.setToolTipsVisible(True)
        for act in (self.act_find, self.act_find_next, self.act_find_prev):
            find.addAction(act)
        m.addSeparator()
        m.addAction(self.act_rename)
        m.addAction(self.act_add_virtual)
        m.addAction(self.act_clear_log)
        # Scan (on a Mac, also the one-time Milan / AVB setup)
        m = bar.addMenu("&Scan")
        m.setToolTipsVisible(True)
        m.addAction(self.act_rescan)
        m.addAction(self.act_offline)
        m.addAction(self.act_settings)
        m.addSeparator()
        m.addAction(self.act_flash)
        m.addAction(self.act_log)
        if sys.platform == "darwin":
            m.addSeparator()
            self.act_avb_setup = m.addAction("Set Up Milan / AVB Access…", self.setup_avb)
            self.act_avb_setup.setToolTip("Let the app read raw Ethernet, which Milan and AVB "
                                          "use: asks for the administrator password once")
            self.act_avb_remove = m.addAction("Remove Milan / AVB Access…", self.remove_avb)
            self.act_avb_remove.setToolTip("Undo the Milan / AVB setup (from the next restart)")
            m.aboutToShow.connect(self._avb_menu)
        # Network Tools
        m = bar.addMenu("Network &Tools")
        m.setToolTipsVisible(True)
        for act in (self.act_tool_ping, self.act_traceroute, self.act_lookup):
            m.addAction(act)
        m.addSeparator()
        m.addAction(self.act_trace_path)
        m.addAction(self.act_clear_path)
        m.addSeparator()
        m.addAction(self.act_tools_window)
        # View: the pages, the network shown, zoom, overlays and the panels
        m = bar.addMenu("&View")
        m.setToolTipsVisible(True)
        self.tab_actions = []
        for i, name in enumerate(PAGES):
            act = a(name, lambda _=False, i=i: self.tabs.setCurrentIndex(i), "Ctrl+%d" % (i + 1),
                    tip=PAGE_TIPS[name] + " ({keys})")
            m.addAction(act)
            self.tab_actions.append(act)
        m.addSeparator()
        self.net_actions = {}
        networks = QActionGroup(self)  # one at a time, like radio buttons
        for key, text, tip in (
                ("primary", "Primary Network", "Show the primary network on the map"),
                ("secondary", "Secondary Network",
                 "Show the secondary (redundant) network on the map"),
                ("both", "Both Networks", "Show both networks on the map, each device once")):
            # Only the one turned on: the others turning off mustn't call back in.
            act = a(text, lambda on, k=key: on and self.show_network(k), checkable=True,
                    checked=key == self.settings.value("network_view", "primary"), tip=tip)
            networks.addAction(act)
            m.addAction(act)
            self.net_actions[key] = act
        m.addSeparator()
        for act in (self.act_fit, self.act_zoom_in, self.act_zoom_out):
            m.addAction(act)
        m.addSeparator()
        overlays = m.addMenu("Map Overlays")
        overlays.setToolTipsVisible(True)
        for act in (self.act_ports, self.act_traffic, self.act_load, self.act_ping,
                    self.act_cable, self.act_labels):
            overlays.addAction(act)
        for act in (self.act_audio, self.act_internet, self.act_dark, self.act_vibrant):
            m.addAction(act)
        m.addSeparator()
        self.panels_menu = m
        m.addAction(self.act_sidebar)
        details = self.details_dock.toggleViewAction()
        details.setToolTip("Show or hide the Details panel. Hidden, what you select shows in a "
                           "small window instead")
        m.addAction(details)
        details.triggered.connect(self._details_by_user)
        m.addAction(self.act_errors)
        m.addAction(self.act_bridge)
        self.toolbar_slot = m.addSeparator()  # Show Toolbar goes here, once there's a toolbar
        m.addAction(self.act_full)
        # Workspaces: a menu of their own, between View and Window (filled as it opens).
        self.workspace_menu = bar.addMenu("Wor&kspace")
        self.workspace_menu.setToolTipsVisible(True)
        self.workspace_menu.aboutToShow.connect(self._fill_workspaces)
        self._fill_workspaces()
        # Window
        m = bar.addMenu("&Window")
        m.setToolTipsVisible(True)
        for act in (self.act_minimize, self.act_zoom_window):
            m.addAction(act)
        m.addSeparator()
        m.addAction(self.act_front)
        # Help
        m = bar.addMenu("&Help")
        m.setToolTipsVisible(True)
        m.addAction(self.act_help)
        m.addAction(self.act_keys)
        m.addAction(self.act_report)
        m.addSeparator()
        m.addAction(self.act_about)

        # -- the toolbar --
        # Laid out like a Mac app's (and in the title bar on a Mac): actions at the left, the
        # pages as a segmented control in the middle, search at the right. Settings, labels
        # and zoom live in the menus (and zoom on the map).
        tb = QToolBar("Toolbar")
        tb.setObjectName("toolbar")
        tb.setMovable(False)
        tb.setFloatable(False)
        big = QApplication.font()
        big.setPointSizeF(max(big.pointSizeF() * 1.1, 13))  # easy to read at a glance
        # Three columns: icon buttons at the left (like Dante Controller's), the pages in the
        # middle of the window, search at the right. The two sides are kept the same width,
        # so the middle really is the middle.
        bar = QWidget()
        bar.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        grid = QGridLayout(bar)
        grid.setContentsMargins(6, 4, 6, 4)
        grid.setHorizontalSpacing(12)
        # Left: icon buttons, each showing its action (and its action's tooltip); None is a gap.
        self.tool_left = QWidget()
        row = QHBoxLayout(self.tool_left)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        self.tool_buttons = []
        for act in (self.act_sidebar, None, self.act_settings, self.act_rescan, None,
                    self.act_audio, self.act_internet, self.act_flash):
            if act is None:
                row.addSpacing(10)
                continue
            button = QToolButton()
            button.setDefaultAction(act)
            button.setToolButtonStyle(Qt.ToolButtonIconOnly)
            button.setIconSize(QSize(22, 22))
            button.setFixedSize(36, 32)
            button.setFocusPolicy(Qt.NoFocus)
            button.setObjectName("tool")
            row.addWidget(button)
            self.tool_buttons.append(button)
            if act is self.act_internet and not self.view.map.gear_nodes:
                button.hide()  # the original map style has no router node to hang it on
        row.addStretch(1)
        # Middle: the pages, as a segmented control (first / middle / last for rounded ends).
        self.pages = QWidget()
        self.pages.setObjectName("pages")
        row = QHBoxLayout(self.pages)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        self.page_group = QButtonGroup(self.pages)
        self.page_buttons = []
        for i, name in enumerate(PAGES):
            button = QToolButton()
            button.setText(name)
            button.setFont(big)
            button.setCheckable(True)
            button.setChecked(i == 0)
            button.setFocusPolicy(Qt.NoFocus)
            button.setToolTip("%s (%s%d)" % (PAGE_TIPS[name], "⌘" if sys.platform == "darwin"
                                             else "Ctrl+", i + 1))
            button.setObjectName(("first" if i == 0 else "last" if i == len(PAGES) - 1
                                  else "middle"))
            self.page_group.addButton(button, i)
            row.addWidget(button)
            self.page_buttons.append(button)
        self.page_group.idClicked.connect(self.tabs.setCurrentIndex)
        # Right: how many found or shown, and the search field (its tooltip follows the page).
        self.tool_right = QWidget()
        row = QHBoxLayout(self.tool_right)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        row.addStretch(1)
        self.search_count = QLabel()
        self.search_count.setObjectName("searchCount")
        self.search_count.setToolTip("How many devices the search found (and which one is "
                                     "shown), or how many rows the filter leaves")
        row.addWidget(self.search_count)
        self.search_field = QLineEdit()
        self.search_field.setObjectName("search")
        self.search_field.setFont(big)
        self.search_field.setClearButtonEnabled(True)
        self.search_field.setFixedWidth(240)
        self.search_field.textChanged.connect(self._search_changed)
        self.search_field.installEventFilter(self)  # Enter, Shift+Enter and Esc: eventFilter
        self.search_icon = self.search_field.addAction(QIcon(), QLineEdit.LeadingPosition)
        row.addWidget(self.search_field)
        grid.addWidget(self.tool_left, 0, 0)
        grid.addWidget(self.pages, 0, 1, Qt.AlignCenter)
        grid.addWidget(self.tool_right, 0, 2)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(2, 1)
        side = max(self.tool_left.sizeHint().width(), self.tool_right.sizeHint().width())
        self.tool_left.setMinimumWidth(side)
        self.tool_right.setMinimumWidth(side)
        tb.addWidget(bar)
        self.addToolBar(Qt.TopToolBarArea, tb)
        self.toolbar = tb
        self.setUnifiedTitleAndToolBarOnMac(True)
        self._page_changed(0)
        show = tb.toggleViewAction()
        show.setText("Show Toolbar")
        show.setToolTip("Show or hide the toolbar: the buttons, the pages and search")
        self.panels_menu.insertAction(self.toolbar_slot, show)

    def apply_theme(self):
        """Put the current theme (dark or light, colour-blind, vibrant) on everything: the
        app's palette and style, the icons, the toolbar, the map, and each page's colours."""
        app = QApplication.instance()
        theme.set_mode(self.dark, self.colorblind, self.vibrant)
        app.setPalette(theme.palette(self.dark))
        self.colors = theme.colors(self.dark)
        self.view.setBackgroundBrush(self.colors["map_bg"])
        c = {k: v.name() for k, v in self.colors.items()}
        app.setStyleSheet(theme.stylesheet(c))  # one look for every standard widget
        text = c["text"]
        self.act_rescan.setIcon(icons.icon("refresh", text))
        self.act_settings.setIcon(icons.icon("settings", text))
        self.act_flash.setIcon(icons.icon("flash", text))
        self.act_audio.setIcon(icons.icon("audio", text))
        self.act_internet.setVisible(self.view.map.gear_nodes)  # (not in the original style)
        self.act_internet.setIcon(icons.icon("globe", text))
        self.act_sidebar.setIcon(icons.icon("sidebar", text))
        for name, button in self.view.zoom_buttons.items():
            button.setIcon(icons.icon(name, text))
        for button in self.tool_buttons:
            button.setStyleSheet(
                "QToolButton#tool { border: none; border-radius: 6px; }"
                "QToolButton#tool:hover { background: %(row_hover)s; }"
                "QToolButton#tool:checked { background: %(row_selected)s; }" % c)
        self.search_icon.setIcon(icons.icon("search", c["muted"], 16))
        # The segmented control and search field, in the theme's colours.
        segmented = (
            "QToolButton { border: 1px solid %(border)s; background: %(panel)s; color: %(text)s;"
            " padding: 4px 16px; margin: 0; border-left-width: 0; }"
            "QToolButton#first { border-left-width: 1px; border-top-left-radius: 6px;"
            " border-bottom-left-radius: 6px; }"
            "QToolButton#last { border-top-right-radius: 6px; border-bottom-right-radius: 6px; }"
            "QToolButton:checked { background: %(accent)s; color: %(accent_text)s;"
            " border-color: %(accent)s; }"
            "QToolButton:disabled { color: %(faint)s; background: %(window)s; }" % c)
        self.pages.setStyleSheet(segmented)
        self.net_switch.setStyleSheet(segmented.replace("padding: 4px 16px", "padding: 2px 10px"))
        self.connections_page.canvas.colors = self.colors
        self.connections_page.canvas.update()
        self.search_field.setStyleSheet(
            "QLineEdit#search { border: 1px solid %(border)s; border-radius: 6px;"
            " padding: 3px 6px; background: %(base)s; color: %(text)s; }"
            "QLineEdit#search:focus { border-color: %(accent)s; }" % c)
        self.search_count.setStyleSheet("color: %(muted)s; padding-right: 6px;" % c)
        # The map's zoom buttons: one rounded group, like the network switch.
        self.view.buttons.setStyleSheet(
            "QFrame#zoom { border: 1px solid %(border)s; border-radius: 6px;"
            " background: %(panel)s; }"
            "QToolButton { border: none; color: %(text)s; padding: 2px 8px; }"
            "QToolButton:hover { background: %(row_hover)s; border-radius: 4px; }" % c)
        for dock in (self.status_dock, self.details_dock):
            dock.titleBarWidget().setStyleSheet(
                "color: %(muted)s; font-weight: 600; padding: 8px 10px 4px 10px;" % c)
        self._redraw()
        if self.model and hasattr(self, "clock_page"):
            # Every page in the new colours (the map is redrawn above).
            self._fill_devices()
            self._fill_flows()
            self.switches_page.show_model(self.model, self.colors)
            self.clock_page.show_model(self.model, self.colors)
            self._fill_issues()
        if all(hasattr(self, a) for a in ("engine_error", "interfaces", "scanning")):
            self._show_connection()

    def set_colorblind(self, on):
        """Colour-blind mode (Settings): colours anyone can tell apart, errors and warnings
        marked by shape as well."""
        self.colorblind = on
        self.settings.setValue("colorblind", on)
        self.log_page.add([eventlog.entry("info", "Settings", "Colour-blind mode %s"
                                          % ("on" if on else "off"))])
        self.apply_theme()
        self.log_page.recolor()

    def set_vibrant(self, on):
        """Vibrant colours (Settings, View): gear header bars in their full colour."""
        self.vibrant = on
        self.settings.setValue("vibrant", on)
        self.apply_theme()

    def _toggle_theme(self, dark):
        """View → Dark Theme: switch between dark and light, and remember it."""
        self.dark = dark
        self.settings.setValue("dark", dark)
        self.apply_theme()

    # --- the engine -----------------------------------------------------------------------

    def set_engine(self, eng, mode):
        """Hand the window its scanner (`mode` describes it for the status bar). Safe to call
        from any thread."""
        self.engineReady.emit(eng, mode)

    def _engine_ready(self, eng, mode):
        """The scanner is ready: open what Settings → Startup asks for (a saved map, a new
        design) or start the first scan."""
        self.engine = eng
        self.mode_label.setText(mode)
        self._show_connection()
        startup = self.prefs["startup"]
        last = (self._recent() or [""])[0]
        if self.options.get("load"):
            self.show_file(self.options["load"])
        elif startup == "design" and not self.options.get("demo"):
            self.new_design()
        elif startup == "last" and last and os.path.exists(last) and \
                not self.options.get("demo"):
            self.show_file(last)
        else:
            self.rescan()

    # --- Milan / AVB access on a Mac ------------------------------------------------------------

    def offer_avb_setup(self):
        """First start on a Mac without access to raw Ethernet: offer the one-time setup."""
        box = QMessageBox(self)
        box.setWindowTitle("Milan and AVB devices")
        box.setText("Find Milan and AVB devices too?")
        box.setInformativeText(
            "They talk raw Ethernet, which macOS keeps for administrators. Set it up once, as "
            "Wireshark does, and you won't be asked for your password again. Dante, switches "
            "and every other device are found either way.")
        setup = box.addButton("Set Up…", QMessageBox.AcceptRole)
        box.addButton("Not Now", QMessageBox.RejectRole)
        box.setDefaultButton(setup)
        box.exec()
        if box.clickedButton() is setup:
            self.setup_avb()
        else:
            self.settings.setValue("avb_setup", "declined")
            self.set_engine(engine.LocalEngine(), "No AVB / Milan: Scan → Set Up Milan / AVB "
                                                  "Access")

    def setup_avb(self):
        """The one-time setup (one password); this session scans everything straight away."""
        self.mode_label.setText("Waiting for the administrator password…")

        def work():
            """On a background thread: run the setup, then hand over the scanner."""
            helper = engine.setup_mac_bpf()
            if helper:
                self.settings.setValue("avb_setup", "done")
                self.set_engine(helper, "Full scan (AVB / Milan included)")
            elif not self.engine:
                self.set_engine(engine.LocalEngine(), "No AVB / Milan: Scan → Set Up Milan / "
                                                      "AVB Access")
            else:
                self.mode_label.setText("Milan / AVB access wasn't set up")

        threading.Thread(target=work, daemon=True).start()

    def remove_avb(self):
        """Scan → Remove Milan / AVB Access: undo the one-time Mac setup."""
        if engine.remove_mac_bpf():
            self.settings.setValue("avb_setup", "declined")
            self.mode_label.setText("Milan / AVB access removed (it ends at the next restart)")

    def _avb_menu(self):
        """Before the Scan menu opens: show Set Up or Remove Milan / AVB Access, whichever
        applies now."""
        installed = engine.bpf_installed()
        self.act_avb_setup.setVisible(not engine.bpf_ready() or not installed)
        self.act_avb_setup.setEnabled(not engine.bpf_ready())
        self.act_avb_remove.setVisible(installed)

    def manual_rescan(self):
        """Rescan, asked for (the button, F5): the Log says so, and what it found."""
        self.log_rescan = True
        self.rescan()

    def ping(self, name, ip):
        """Ping a device (4 echo requests, the system's own ping): whether it answers, and how
        quickly. Read-only, so it always works (even with changing devices off)."""
        if self.offline_mode:
            self.details.show_note("Working offline: go back online to ping devices.")
            return
        self.details.show_note("Pinging %s (%s)…" % (name, ip))
        self.mode_label.setText("Pinging %s…" % name)

        def work():
            """On a background thread: ping, then report back through pingDone."""
            reached, text = engine.ping(ip)
            self.pingDone.emit(name, text, reached)

        threading.Thread(target=work, daemon=True).start()

    # --- Network Tools ----------------------------------------------------------------------

    def _tools_window(self):
        """The Network Tools results window, made the first time it's needed."""
        if self.tools_window is None:
            self.tools_window = toolswindow.ToolsWindow(self)
        return self.tools_window

    def _tool_target(self, title):
        """(name, address) for a tool: the selected device or switch, else one you type."""
        if self.selected and self.model:
            kind, item_id = self.selected
            d = self._device(item_id) if kind == "device" else None
            s = next((x for x in self.model["switches"] if x["id"] == item_id), None)
            if d and d.get("ips"):
                return d["name"], _main_ip(d)
            if s and s.get("ip"):
                return s["name"], s["ip"]
        text, ok = QInputDialog.getText(self, title, "Address or name:")
        text = text.strip()
        return (text, text) if ok and text else (None, None)

    def tool(self, kind, name=None, ip=None):
        """Network Tools: "ping", "traceroute" or "lookup", on `ip` (else the selection, else
        an address you type). The result goes to the Network Tools window and the Log."""
        title = {"ping": "Ping", "traceroute": "Traceroute", "lookup": "Look Up Name"}[kind]
        if ip is None:
            name, ip = self._tool_target(title)
            if not ip:
                return
        if kind == "ping":
            self.ping(name, ip)
            return
        if self.offline_mode and kind == "traceroute":
            self.details.show_note("Working offline: go back online to trace a route.")
            return
        heading = "%s %s%s" % (title, name, " (%s)" % ip if ip != name else "")
        self.mode_label.setText("%s…" % heading)
        demo = bool(self.options.get("demo")) and ip.startswith(("192.168.", "172.31."))

        def work():
            """On a background thread: run the lookup or traceroute, then report back through
            toolDone."""
            if kind == "lookup":
                text, ok = nettools.lookup(ip if ip != name or not demo else name)
                if demo:
                    text, ok = "%s is %s (the demo network)" % (ip, name), True
                self.toolDone.emit(heading, [text], ok)
                return
            hops = [(1, ip, 0.4)] if demo else nettools.traceroute(ip)
            if isinstance(hops, str):
                self.toolDone.emit(heading, [hops], False)
                return
            self.toolDone.emit(heading, ["%2d  %-16s %s" % (
                hop, address or "*", "%.1f ms" % ms if ms is not None else "no answer")
                for hop, address, ms in hops], bool(hops) and hops[-1][1] == ip)

        threading.Thread(target=work, daemon=True).start()

    def _tool_done(self, title, lines, ok):
        """A Network Tool finished: its lines to the results window, a summary to the status
        bar and the Log."""
        self._tools_window().add(title, lines)
        self._tools_window().show_now()
        summary = lines[0] if len(lines) == 1 else "%d hops%s" % (
            len(lines), "" if ok else ", didn't reach it")
        self.mode_label.setText("%s: %s" % (title, summary))
        self.log_page.add([eventlog.entry("info" if ok else "warning", "Network Tools",
                                          "%s: %s" % (title, summary))])
        self._save_event_log()

    def trace_path(self, from_id=None):
        """Network Tools → Trace Path To…: from a device (the selected one) to another you
        pick, switch by switch and port by port: lit on the map, listed in the results."""
        if not self.model:
            return
        if from_id is None and self.selected and self.selected[0] == "device":
            from_id = self.selected[1]
        start = self._device(from_id) if from_id else None
        if not start:
            self.mode_label.setText("Trace Path: select a device first")
            return
        others = sorted((d for d in self.model["devices"] if d["id"] != from_id and
                         d.get("attachments")), key=lambda d: natural_key(d["name"]))
        if not others:
            return
        name, ok = QInputDialog.getItem(self, "Trace Path", "From %s to:" % start["name"],
                                        [d["name"] for d in others], 0, False)
        if not ok:
            return
        end = next(d for d in others if d["name"] == name)
        hops = nettools.path(self.model, from_id, end["id"],
                             "secondary" if self.network_view == "secondary" else "primary")
        title = "Trace Path %s → %s" % (start["name"], end["name"])
        if not hops:
            self.toolDone.emit(title, ["The map doesn't connect them: a device whose switch "
                                       "port isn't known, or switches that aren't linked"],
                               False)
            return
        self.path = hops
        self.act_clear_path.setEnabled(True)
        self.view.map.show_path(hops)
        self.details.show_note(nettools.path_text(hops))
        lines = []
        for hop in hops:
            if hop["kind"] == "switch":
                lines.append("%s: in %s, out %s" % (hop["name"], hop["in"] or "?",
                                                    hop["out"] or "?"))
            else:
                lines.append(hop["name"])
        self.toolDone.emit(title, lines, True)

    def clear_path(self):
        """Network Tools → Clear Path: put the traced path away, the map's own colours back."""
        if self.path is None:
            return
        self.path = None
        self.act_clear_path.setEnabled(False)
        self._apply_overlays()  # the links' own colours back
        self._highlight()

    def _ping_done(self, name, text, reached):
        """A ping finished: its result to the results window, Details, the status bar and
        the Log."""
        self._tools_window().add("Ping %s" % name, [text])
        message = "Ping %s: %s" % (name, text)
        self.details.show_note(message)
        self.mode_label.setText(message)
        self.log_page.add([eventlog.entry("info" if reached else "warning", "Ping", message)])
        self._save_event_log()

    def _flash_done(self, message):
        """A Flash finished: what the device said, to Details and the Log."""
        self.details.show_note(message)
        self.log_page.add([eventlog.entry("info", "Flash", message)])
        self._save_event_log()

    def rescan(self):
        """Ask the scanner for a new scan with the current options (offline: go back online
        instead, which scans)."""
        if self.offline_mode:  # Rescan while offline: go back online (and compare)
            self.act_offline.setChecked(False)
            return
        if not self.engine:
            return
        self.source = None
        options = dict(self.options)
        options["load"] = None
        # Logins given by device name: the address that device was found at.
        options["logins"] = logins.resolve(options.get("logins"), self.model)
        if not self.prefs.get("beta"):
            options["cable_test"] = "off"  # it writes to the switches (Settings > Beta)
        if not options.get("demo"):
            options["demo"] = False
        self.engine.scan(options)
        self.poll()

    def poll(self):
        """Every 0.7 s: ask the scanner how it's doing. Shows its progress, takes a new map
        when there is one, and the events, traffic, pings and internet state since last time."""
        if not self.engine or self.source or self.offline_mode:
            return
        try:
            status = self.engine.status()
        except (OSError, ValueError) as err:
            self.scan_label.setText("Scanner not answering: %s" % err)
            self.busy.hide()
            self.engine_error = str(err)
            self._show_connection()
            return
        self.engine_error = None
        self.log = status.get("log", [])
        scanning = status.get("scanning")
        if bool(scanning) != self.scanning:
            self.scanning = bool(scanning)
            self._show_connection()
        self.busy.setVisible(bool(scanning))
        self.act_rescan.setEnabled(not scanning)
        if scanning:
            self.scan_label.setText(self.log[-1].strip() if self.log else "Scanning…")
        elif status.get("model"):
            self.scan_label.setText(self._summary(status["model"]))
        if status.get("generation") != self.generation and status.get("model"):
            self.generation = status["generation"]
            self.log_scan(status["model"], status.get("log") or [])
            self.set_model(status["model"])
            if self.pending_design is not None:  # back online from a design: compare
                QTimer.singleShot(0, self._compare_design)
        self.take_events(status.get("events") or [])
        self.take_rates(status.get("rates") or {})
        self._take_pings()
        self._take_internet()

    # --- network card and connection (bottom left) ------------------------------------------

    def _refresh_interfaces(self):
        """Every 10 s: list the computer's network cards again and, if they changed, refill
        the network-card picker (the one chosen kept, even when it's unplugged)."""
        try:
            found = netif.interfaces()
        except Exception:  # never let a system tool's odd output break the window
            found = []
        if [(i.name, i.ip) for i in found] != [(i.name, i.ip) for i in self.interfaces] or \
                not self.iface_box.count():
            self.interfaces = found
            chosen = self.options.get("interface") or ""
            self.iface_box.blockSignals(True)
            self.iface_box.clear()
            self.iface_box.addItem("Every network card", "")
            for i in found:
                self.iface_box.addItem("%s  ·  %s" % (i.name, i.ip), i.name)
            if chosen and self.iface_box.findData(chosen) < 0 and \
                    not any(chosen == i.ip for i in found):
                self.iface_box.addItem("%s  (not connected)" % chosen, chosen)
            index = self.iface_box.findData(chosen)
            if index < 0:
                index = next((n + 1 for n, i in enumerate(found) if i.ip == chosen), 0)
            self.iface_box.setCurrentIndex(index)
            self.iface_box.blockSignals(False)
        self._show_connection()

    def _interface_picked(self, index):
        """A network card picked in the status bar: remember it and scan on it."""
        chosen = self.iface_box.itemData(index) or ""
        if chosen == (self.options.get("interface") or "") and not self.options.get("demo"):
            return
        self.options["interface"] = chosen
        self.options["demo"] = False
        self.options["load"] = None
        saved = {k: v for k, v in self.options.items() if k not in ("demo", "load")}
        self.settings.setValue("options", json.dumps(saved))
        self._show_connection()
        self.rescan()

    def connection(self):
        """(state, text) for the bottom left: "ok", "busy", "error" or "offline"."""
        if self.offline_mode:
            return "offline", "Working offline" + (
                "  ·  %s" % os.path.basename(self.saved_path) if self.saved_path else "")
        if self.engine_error:
            return "error", "Scanner not answering"
        if self.options.get("demo"):
            return "ok", "Demo network"
        chosen = self.options.get("interface") or ""
        up = [i for i in self.interfaces if not chosen or chosen in (i.name, i.ip)]
        if not up:
            return "error", "Not connected" + (" (%s)" % chosen if chosen else "")
        if self.scanning:
            return "busy", "Scanning…"
        if self.engine is None:
            return "busy", "Starting…"
        if len(up) == 1:
            net = up[0].network
            return "ok", "Connected  ·  %s/%d" % (up[0].ip, net.prefixlen)
        return "ok", "Connected  ·  %d network cards" % len(up)

    def _show_connection(self):
        """The status bar's connection light and text, as they are now."""
        state, text = self.connection()
        color = {"ok": theme.STATUS["ok"], "busy": theme.STATUS["warning"],
                 "error": theme.STATUS["error"], "offline": theme.STATUS["info"]}[state]
        self.conn_dot.setPixmap(dot_icon(color, 12).pixmap(12, 12))
        self.conn_dot.setToolTip({
            "ok": "Green light: connected, ready to scan",
            "busy": "Amber light: scanning, or the scanner is starting",
            "error": "Red light: not connected, or the scanner isn't answering",
            "offline": "Blue light: working offline (changes go to the map, not the network)",
        }[state])
        self.conn_label.setText(text)

    def _summary(self, m):
        """One line about map `m` for the status bar: devices, switches, flows and when
        it was scanned."""
        when = time.strftime("%H:%M", time.localtime(m.get("generated") or time.time()))
        n_sw = len(m["switches"])
        return "%d devices  ·  %d switch%s  ·  %d flows  ·  scanned %s" % (
            len(m["devices"]), n_sw, "" if n_sw == 1 else "es", len(m["flows"]), when)

    # --- showing a map --------------------------------------------------------------------

    def take_rates(self, rates):
        """The switches' traffic now ({switch IP: {port: [in, out]}}): onto the map."""
        if not self.model:
            return
        by_ip = {s.get("ip"): s["id"] for s in self.model["switches"]}
        rates = {by_ip[ip]: ports for ip, ports in rates.items() if ip in by_ip}
        if rates != self.rates:
            had = {k for k, ports in self.rates.items() for p in ports}
            self.rates = rates
            self._apply_overlays()
            # Fit everything: traffic appearing on a row can make it the fullest.
            if had != {k for k, ports in rates.items() for p in ports} and \
                    self.prefs.get("card_width") == "fit" and self._fit_cards():
                self._redraw()

    def _overlays_changed(self, *_args):
        """A Map Overlays item turned on or off: remember them all and redraw them."""
        for key, act in (("overlay_traffic", self.act_traffic), ("overlay_load", self.act_load),
                         ("overlay_cable", self.act_cable), ("overlay_ping", self.act_ping),
                         ("overlay_ports", self.act_ports)):
            self.settings.setValue(key, act.isChecked())
        self._ping_targets()
        self._apply_overlays()
        if self.prefs.get("card_width") == "fit" and self.model and self._fit_cards():
            self._redraw()  # the rows need another width now

    def _fit_cards(self):
        """Card width: Fit everything. True if the cards need another width (set now) for
        the fullest row to show whole."""
        rows = getattr(self.view.map, "rows", {}).values()
        need = max((row.needed_width() for row in rows if hasattr(row, "needed_width")),
                   default=0)
        before = L.NODE_W
        L.set_card_width("fit", need)
        return abs(L.NODE_W - before) > 1

    def _apply_overlays(self):
        """Draw the overlays that are on (traffic, link load, cables, pings, ports) onto the
        map, keeping a traced path lit."""
        scene = self.view.map
        if hasattr(scene, "set_overlays"):  # (the map style draws them)
            scene.set_overlays(self.rates, self.act_traffic.isChecked(),
                               self.act_load.isChecked(),
                               self.act_cable.isChecked() and bool(self.prefs.get("beta")),
                               self.pings if self.act_ping.isChecked() else None,
                               self.act_ports.isChecked())
            if self.path:  # the traced path stays lit through new traffic
                scene.show_path(self.path)

    def _ping_targets(self):
        """Ping Times on: ping the map's devices (the demo's are made up); off: stop."""
        live = self.act_ping.isChecked() and self.model and not self.offline_mode and \
            not self.source and not self.options.get("demo")
        if live:
            self.pinger.watch([_main_ip(d) for d in self.model["devices"]
                               if d.get("ips") and d["kind"] != "self"])
            self.pinger.start()
        else:
            self.pinger.stop()
        if not self.act_ping.isChecked():
            self.pings = {}
        self._take_pings()

    def _take_pings(self):
        """The latest ping times onto the map (every poll, while Ping Times is on)."""
        if not self.act_ping.isChecked() or not self.model:
            return
        if self.options.get("demo"):
            replies = pinger.demo_replies(self.model)
        elif self.offline_mode or self.source:
            replies = {}
        else:
            replies = self.pinger.snapshot()
        pings = {}
        for d in self.model["devices"]:
            ip = _main_ip(d) if d.get("ips") else None
            if ip in replies and replies[ip]:
                ms, loss, _ = pinger.summary(replies[ip])
                pings[d["id"]] = pinger.text(ms, loss)
        if pings != self.pings:
            self.pings = pings
            self._apply_overlays()
            if self.prefs.get("card_width") == "fit" and self._fit_cards():
                self._redraw()

    def take_events(self, events):
        """Events heard since the last ones (in the order they happened): into the Log; a
        device going offline or coming back changes its state at once (map, Devices, Errors),
        without waiting for a scan."""
        new = [e for e in events if e.get("seq", 0) > self.event_seq]
        if not new or self.offline_mode:
            return
        self.event_seq = max(e["seq"] for e in new)
        self.log_page.add([{k: v for k, v in e.items() if k not in ("seq", "state")}
                           for e in new])
        self._save_event_log()
        changed = False
        for e in new:
            device = e.get("device")
            if not device or e.get("state") not in ("offline", "online"):
                continue
            self.live_reported[device] = e["state"]
            if e["state"] == "offline":
                self.live_issues[device] = {"severity": "error", "device": device, "live": True,
                                            "text": "%s: %s" % (e["source"], e["text"])}
            else:
                self.live_issues.pop(device, None)
            changed = True
        if changed and self.raw_model:
            self.set_model(self.raw_model)

    def set_model(self, model):
        """Show a new map (`model`, as scanned) on every page, with your labels, groups and
        the live errors heard since; the selection is kept if it's still there."""
        self.raw_model = model  # as scanned; self.model has your own labels on it
        self.model = self._labelled(model)
        ids = {d["id"] for d in self.model["devices"]}
        live = [i for device, i in self.live_issues.items() if device in ids]
        if live:  # heard since the scan: a device offline now
            self.model = dict(self.model, issues=live + list(self.model["issues"]))
        if self.group:
            self._group_now = self.group_ids(self.group)
        self._redraw(fit=self.first_fit)
        self.first_fit = False
        self._ping_targets()  # the devices to ping, as the map has them now
        self._watch_internet()
        self._fill_devices()
        self._fill_flows()
        self.switches_page.show_model(self.model, self.colors)
        self.clock_page.show_model(self.model, self.colors)
        self._fill_issues()
        if self.selected:
            self.select(*self.selected, center=False)
        else:
            self.select(None, None)

    def _redraw(self, *_args, fit=False):
        """Draw the map again (for the network shown, the group, Audio Only, link labels and
        the window's shape); `fit` zooms it to fit afterwards."""
        self.settings.setValue("audio_only", self.act_audio.isChecked())
        self.settings.setValue("show_labels", self.act_labels.isChecked())
        aspect = self.view.aspect()
        view = self._network_switch()
        self.view.map.show_model(self._with_internet(self._grouped(
                                     topology.network_model(self.model, view))),
                                 self.colors, show_other=not self.act_audio.isChecked(),
                                 show_labels=self.act_labels.isChecked(), aspect=aspect)
        self.view.laid_out_for = aspect
        self._apply_overlays()  # traffic, load and cables onto the map just drawn
        if self.prefs.get("card_width") == "fit" and self._fit_cards():
            self.view.map.show_model(self._with_internet(self._grouped(
                                         topology.network_model(self.model, view))),
                                     self.colors, show_other=not self.act_audio.isChecked(),
                                     show_labels=self.act_labels.isChecked(), aspect=aspect)
            self._apply_overlays()
        self.view.make_room()  # the map may have changed size
        if fit or self.view.auto_fit:  # a new map, or one kept fitted: fit it again
            QTimer.singleShot(0, self.view.show_start)
        if self.selected:
            self._highlight()

    def _fill_devices(self):
        """Fill the Devices table from the map: a row per device shown, its problems in the
        Status column, the rows with errors flashing."""
        m = self.devices_model
        empty_model(m)
        redundant = topology.has_secondary(self.model)
        columns = [c for c in DEVICE_COLUMNS if redundant or c != "Secondary"]
        m.setHorizontalHeaderLabels(columns)
        for i, column in enumerate(columns):  # (set again with the headers, on every refill)
            m.setHeaderData(i, Qt.Horizontal, DEVICE_COLUMN_TIPS[column], Qt.ToolTipRole)
        switches = {s["id"]: s["name"] for s in self.model["switches"]}
        severity = self._severity()
        # Each device's errors and warnings, for its Status cell and tooltips.
        self.blinking_rows = []
        problems = {}
        for issue in self.model["issues"]:
            if issue.get("device") and issue["severity"] in ("error", "warning"):
                problems.setdefault(issue["device"], []).append(issue)
        for d in self.model["devices"]:
            if self.audio_only(d) or (self.group is not None and d["id"] not in self._group_now):
                continue
            # The values, column by column (a Powersoft amp's power from its own API).
            a = topology.primary_attachment(d)
            second = next((x for x in d["attachments"] if x.get("network") == "secondary"), None)
            clock = d.get("clock") or {}
            u = d.get("unica") or {}
            power = "Standby" if u.get("standby") is True else "On" if u.get("standby") is \
                False else ("DMD" if u.get("dmd") else "") if u else ""
            mine = problems.get(d["id"], [])
            errors = sum(1 for i in mine if i["severity"] == "error")
            warnings = len(mine) - errors
            status = ", ".join(x for x in (
                "%d error%s" % (errors, "" if errors == 1 else "s") if errors else "",
                "%d warning%s" % (warnings, "" if warnings == 1 else "s") if warnings else "")
                if x) or "OK"
            by_column = {
                "Name": d["name"], "Status": status,
                "Type": "  ·  ".join(x for x in (d.get("role"), ", ".join(
                    p for p in d.get("protocols") or [] if p in ("Dante", "Milan", "AVB")))
                    if x) or KIND_NAMES.get(d["kind"], ""),
                "Model": " ".join(x for x in (d.get("manufacturer"), d.get("model")) if x),
                "IP": _main_ip(d), "MAC": ", ".join(d.get("macs") or []),
                "Switch": "  ".join(x for x in (switches.get(a.get("switch"), ""),
                                                a.get("port") or "") if x),
                "VLAN": _vlan_text(a), "Speed": L.speed_text(a.get("speed")),
                "Secondary": ("%s %s" % (switches.get(second["switch"], ""), second["port"]))
                if second else ("seen" if "secondary" in (d.get("networks") or []) else ""),
                "Channels": "%s × %s" % (d["tx_count"], d["rx_count"])
                if d.get("tx_count") is not None else "",
                "Rate": str(d["sample_rate"]) if d.get("sample_rate") else "",
                "Clock": " · ".join(x for x in (
                    ("★ Leader" if clock.get("role") == "leader" else "Follower") if clock
                    else "", _media_clock(d)) if x),
                "Power": power,
            }
            # The row: each cell knows its device (UserRole) and sorts naturally (SORT_ROLE).
            values = [by_column[c] for c in columns]
            row = []
            for v in values:
                item = QStandardItem(v)
                item.setData(d["id"], Qt.UserRole)
                item.setData(natural_key(v), SORT_ROLE)
                if v:
                    item.setToolTip(v)  # all of it, if the column cuts it short
                row.append(item)
            row[columns.index("IP")].setToolTip(", ".join(d.get("ips") or []))
            # Short or coloured cells say what they mean.
            cell_tips = {
                "Clock": "%s%s" % (
                    ("★ Leader: the PTP clock leader the other devices follow" if
                     clock.get("role") == "leader" else "Follower: follows the clock leader")
                    if clock else "",
                    ("%sMedia clock %s" % ("; " if clock else "", _media_clock(d).lower()))
                    if _media_clock(d) else ""),
                "Power": {"On": "Powersoft amplifier: on",
                          "Standby": "Powersoft amplifier: in standby (no sound)",
                          "DMD": "Powersoft amplifier: its power is controlled by ArmoniaPlus's "
                                 "Dynamic Music Distribution (DMD)"}.get(power, ""),
                "Channels": ("%s transmit × %s receive channels"
                             % (d["tx_count"], d["rx_count"]))
                if d.get("tx_count") is not None else "",
                "Secondary": "Heard on the secondary network; its switch port there isn't "
                             "known" if by_column["Secondary"] == "seen" else "",
                "Status": "No errors or warnings" if status == "OK" else "",
            }
            for column, tip in cell_tips.items():
                if tip and column in columns:
                    row[columns.index(column)].setToolTip(tip)
            sev = severity.get(d["id"])
            if sev:
                row[0].setIcon(dot_icon(theme.STATUS[sev]))
            if sev:  # only a problem gets a colour and a light; "OK" stays quiet
                row[1].setIcon(dot_icon(theme.STATUS[sev]))
                row[1].setForeground(QColor(theme.STATUS[sev]))
            else:
                row[1].setForeground(self.colors["muted"])
            row[1].setData("%d %s" % ({"error": 0, "warning": 1}.get(sev, 2), status), SORT_ROLE)
            if mine:
                row[1].setToolTip(issue_lines(mine))
                row[0].setToolTip("<b>%s</b><br>%s" % (html.escape(d["name"]),
                                                       issue_lines(mine)))
            if sev:  # the Status light flashes, with every other (see _blink_rows)
                self.blinking_rows.append((row, theme.STATUS[sev]))
            m.appendRow(row)
        self.devices_table.resizeColumnsToContents()
        for column in range(m.columnCount()):  # a long model or type mustn't push the rest off
            if self.devices_table.columnWidth(column) > MAX_COLUMN:
                self.devices_table.setColumnWidth(column, MAX_COLUMN)
        # A new scan: the device you'd selected stays selected.
        if self.selected and self.selected[0] == "device":
            for row in range(self.devices_proxy.rowCount()):
                if self.devices_proxy.index(row, 0).data(Qt.UserRole) == self.selected[1]:
                    self.devices_table.selectRow(row)
                    break

    def _blink_rows(self, on):
        """Devices with an error (it stops audio: fix it now) flash their whole row; with a
        warning (it won't), only their Status light."""
        for row, color in getattr(self, "blinking_rows", []):
            error = color == theme.STATUS["error"]
            dim = QColor(color)
            dim.setAlpha(255 if on or error else 60)
            tint = QColor(color)
            tint.setAlpha((90 if on else 20) if error else 0)
            row[1].setIcon(dot_icon(dim))
            for item in row:
                item.setBackground(QBrush(tint))

    def _fill_flows(self):
        """Fill the Flows grid and the Connections page from the map (the group shown only)."""
        self.routing_view.show_model(self._grouped(self.model))
        self.connections_page.canvas.show_model(self._grouped(self.model), self.colors)

    def _connection_clicked(self, index):
        """A line on the Connections page: that flow's details."""
        flow = self.connections_page.canvas.model["flows"][index]
        for i, f in enumerate(self.model["flows"]):
            if f is flow:
                return self.select("flow", i)

    def _fill_issues(self):
        """The sidebar: problems, groups, devices by type, switches (and the Errors window,
        if it's open)."""
        if self.errors_window is not None and self.errors_window.isVisible():
            self.errors_window.show_model(self._with_offline(self.model))
        if self.bridge_window is not None and self.bridge_window.isVisible():
            self.bridge_window.set_network(self.model, self.beta_on("bridge"))
        self.sidebar.show_model(
            self._with_offline(self.model), self._severity(),
            lambda d: d.get("role") or KIND_NAMES.get(d["kind"], "Other"),
            lambda d: not self.audio_only(d) and d["kind"] != "self",
            {name: sorted(self.group_ids(name)) for name in self.groups()})

    def _severity(self):
        """{device id: "error" or "warning"}: each device's worst problem on this map."""
        out = {}
        for issue in self.model["issues"] if self.model else []:
            if issue.get("device") and issue["severity"] in ("error", "warning"):
                if out.get(issue["device"]) != "error":
                    out[issue["device"]] = issue["severity"]
        return out

    # --- selection ------------------------------------------------------------------------

    def select(self, kind, item_id, center=False):
        """Select something and show it in Details and on the map: `kind` is "device", "hub"
        (a switch, or the network) or "flow", None for nothing; `center` moves the map to it."""
        if kind == "hub" and item_id != "__net" and self.model and \
                not any(s["id"] == item_id for s in self.model["switches"]) and \
                self._device(item_id):
            kind = "device"  # a router / access point / switch drawn as a node of its own
        if self.path and (kind, item_id) != self.selected:
            self.path = None  # selecting something else puts the traced path away
            self.act_clear_path.setEnabled(False)
            self._apply_overlays()
        self.selected = (kind, item_id) if kind else None
        if kind and self.details_user_hidden:
            self._details_popout()  # you closed the pane: its details in a window instead
        elif kind and not self.details_dock.isVisible():
            self.details_dock.show()  # something selected: show its details
        self.act_flash.setEnabled(False)
        self.act_rename.setEnabled(False)
        if not self.model or not kind:
            self.details.show_html("Nothing selected", "<p style='color:%s'>Click a device, "
                                   "a switch or a flow.</p>" % self.colors["muted"].name())
            self.view.map.highlight()
            return
        if kind == "device":
            d = self._device(item_id)
            if not d:
                return self.select(None, None)
            can_flash = bool(d.get("identify"))
            self.act_flash.setEnabled(can_flash)
            self.act_rename.setEnabled(True)
            self.details.show_html(d["name"], self._device_html(d), flash=can_flash)
            if center:
                self.view.center_on(item_id)
        elif kind == "hub" and item_id == INTERNET:
            self.details.show_html(*self._internet_html())
        elif kind == "hub":
            if item_id != "__net" and not any(s["id"] == item_id
                                              for s in self.model["switches"]):
                return self.select(None, None)  # gone since the last scan
            self.details.show_html(*self._hub_html(item_id))
        elif kind == "flow":
            f = self.model["flows"][int(item_id)]
            self.details.show_html("%s → %s" % (f["tx_name"], f["rx_name"]), self._flow_html(f))
        self._highlight()

    def _details_by_user(self, shown):
        """View → Details: you showing or closing the pane yourself. Closed, what you select
        shows in a small window instead; shown again, Details goes back in the pane."""
        self.details_user_hidden = not shown
        if shown:
            if self.details_dock.widget() is not self.details:
                self.details_dock.setWidget(self.details)
            if self.details_popup is not None:
                self.details_popup.hide()

    def _details_popout(self):
        """Show Details in a small floating window (used while you've closed the pane)."""
        if self.details_popup is None:
            self.details_popup = QDialog(self, Qt.Tool)
            self.details_popup.setWindowTitle("Details")
            self.details_popup.resize(340, 460)
            QVBoxLayout(self.details_popup).setContentsMargins(6, 6, 6, 6)
            top_right = self.mapToGlobal(self.rect().topRight())
            self.details_popup.move(top_right.x() - 360, top_right.y() + 90)
        if self.details.parent() is not self.details_popup:
            self.details_popup.layout().addWidget(self.details)  # moves it out of the pane
        self.details_popup.show()

    def _clicked_off(self):
        """A click on the map's background: nothing selected, and Details put away (it comes
        back with the next thing you select)."""
        self.select(None, None)
        self.details_dock.hide()
        if self.details_popup is not None:
            self.details_popup.hide()

    def _highlight(self):
        """Light up the selection on the map, with the devices it sends to or receives from
        (or the traced path, while there is one)."""
        if self.path and self.model:  # a traced path stays lit until cleared
            self.view.map.show_path(self.path)
            return
        if not self.selected or not self.model:
            self.view.map.highlight()
            return
        kind, item_id = self.selected
        if kind == "device":
            related = {f["tx"] for f in self.model["flows"] if f["rx"] == item_id} | \
                {f["rx"] for f in self.model["flows"] if f["tx"] == item_id}
            related |= set(self.find_matches)  # tint every device found
            if item_id in self.view.map.hubs:
                self.view.map.highlight(hub_id=item_id, related=related)
            else:
                self.view.map.highlight(device_id=item_id, related=related)
        elif kind == "hub":
            self.view.map.highlight(hub_id=item_id)
        elif kind == "flow":
            f = self.model["flows"][int(item_id)]
            self.view.map.highlight(device_id=f["rx"], related={f["tx"]})

    def _device(self, device_id):
        """The device with this id on the map, or None."""
        return next((d for d in self.model["devices"] if d["id"] == device_id), None)

    def _device_row_clicked(self, index):
        """A row in the Devices table clicked: select that device."""
        self.select("device", index.data(Qt.UserRole))

    def _device_row_double_clicked(self, index):
        """A row in the Devices table double-clicked: show that device on the map."""
        self.tabs.setCurrentWidget(self.view)
        self.select("device", index.data(Qt.UserRole), center=True)

    def _routing_clicked(self, index):
        """A crosspoint in the routing grid. Between two channels (or streams): connect them,
        or disconnect them if they're connected, like Dante Controller and Milan Manager.
        Between devices: that flow's details."""
        grid = self.routing_view.routing
        rx, rx_channel = grid.rows[index.row()]
        tx, tx_channel = grid.cols[index.column()]
        if rx_channel is not None and tx_channel is not None:
            on = not routes.connected(self.model, rx, rx_channel, tx, tx_channel)
            self.route(rx, rx_channel, tx, tx_channel, on)
            return
        for i, f in enumerate(self.model["flows"]):
            if f["rx"] == rx and f["tx"] == tx:
                return self.select("flow", i)
        if self._device(rx):
            self.select("device", rx)

    def route(self, rx, rx_channel, tx, tx_channel, on=True):
        """Connect a receive channel (or stream in) to a transmit channel, or clear it. On a
        saved map, this edits the map (offline editing); otherwise it goes to the device."""
        try:
            action = routes.plan(self.model, rx, rx_channel, tx, tx_channel, on)
        except routes.RouteError as err:
            return self._route_done(False, str(err))
        if self.offline_mode or not self.engine:
            routes.apply(self.raw_model, action)
            self.design_dirty = True
            self.set_model(self.raw_model)
            return self._route_done(True, action["text"] + " (offline: Save Map to keep it)")
        if not self._may_change("Routing: %s" % action["text"]):
            return
        self.mode_label.setText("Routing: %s…" % action["text"])
        request = {"rx": rx, "rx_channel": rx_channel, "tx": tx, "tx_channel": tx_channel,
                   "on": on}

        def work():
            """On a background thread: send the change, then report back through routeDone."""
            try:
                self.routeDone.emit(True, self.engine.route(request))
            except Exception as err:  # network errors, a helper that has gone
                self.routeDone.emit(False, "%s: %s" % (action["text"], err))

        threading.Thread(target=work, daemon=True).start()

    # --- offline mode (Scan > Work Offline) ------------------------------------------------

    def set_offline(self, on):
        """Work offline: routing changes, virtual devices and removals go to the map on screen
        (a design to save), not to the network. Back online: scan, and compare the design with
        the network, offering to send its routing."""
        on = bool(on)
        if on == self.offline_mode:
            return
        if on:
            self._go_offline_quietly()
            self.design_dirty = False
            if self.model is None:
                self.set_model(offline.empty_design())
            self.scan_label.setText("Working offline: changes go to this map, not the network")
            self.log_page.add([eventlog.entry("info", "Offline", "Working offline")])
        else:
            changed = self.design_dirty or any(d.get("virtual") for d in
                                               (self.raw_model or {}).get("devices", []))
            self.pending_design = copy.deepcopy(self.raw_model) if changed else None
            self.pending_name = os.path.basename(self.saved_path) if self.saved_path else \
                "The design"
            self.offline_mode = False
            self.source = None
            self._sync_offline()
            self.log_page.add([eventlog.entry("info", "Offline", "Back online: scanning")])
            self.rescan()
        self._save_event_log()

    def _go_offline_quietly(self):
        """Into offline mode without asking or logging (an opened map, a new design)."""
        self.offline_mode = True
        self.busy.hide()
        self._sync_offline()

    def _sync_offline(self):
        """Make Work Offline's tick, Rescan's tooltip and the status bar match offline mode."""
        self.act_offline.blockSignals(True)
        self.act_offline.setChecked(self.offline_mode)
        self.act_offline.blockSignals(False)
        self.act_rescan.setToolTip("Go back online and scan" if self.offline_mode else
                                   "Scan again (F5)")
        if all(hasattr(self, a) for a in ("engine_error", "interfaces", "scanning")):
            self._show_connection()

    def new_design(self):
        """Start a design from nothing, offline: add virtual devices, route them, save it."""
        self.saved_path = None
        self.source = None
        self._go_offline_quietly()
        self.design_dirty = True
        self.first_fit = True
        self.set_model(offline.empty_design())
        self.scan_label.setText("New design: add devices with Edit → Add Virtual Device")
        self.log_page.add([eventlog.entry("info", "Offline", "New offline design")])
        self._sync_offline()

    def add_virtual(self, switch=None):
        """Add a virtual device to the design (going offline first, if online)."""
        if not self.offline_mode:
            if QMessageBox.question(
                    self, "Add Virtual Device", "Virtual devices are added offline: the map "
                    "becomes a design you can change and save, and the network isn't touched "
                    "until you go back online.\n\nWork offline now?",
                    QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Yes) != QMessageBox.Yes:
                return
            self.set_offline(True)
        dialog = offlinedialogs.AddDeviceDialog(self.raw_model, switch, self)
        if dialog.exec() != QDialog.Accepted or not dialog.device:
            return
        self.design_dirty = True
        self.set_model(self.raw_model)
        self.log_page.add([eventlog.entry("info", "Offline", "Added virtual device %s" %
                                          dialog.device["name"], device=dialog.device["id"])])
        self.select("device", dialog.device["id"], True)

    def remove_virtual(self, device_id):
        """Right-click → Remove from Design: take a device off the offline design."""
        d = self._device(device_id)
        if d and offline.remove_device(self.raw_model, device_id):
            self.design_dirty = True
            self.set_model(self.raw_model)
            self.log_page.add([eventlog.entry("info", "Offline", "Removed %s from the design"
                                              % d["name"])])

    def _compare_design(self):
        """Back online: the design beside the network as scanned."""
        design, self.pending_design = self.pending_design, None
        if design is None or not self.model:
            return
        result = offline.compare(design, self.model)
        dialog = offlinedialogs.CompareDialog(result, getattr(self, "pending_name", "The design"),
                                              self, self.beta_on("routing"))
        dialog.exec()
        if dialog.choice == "apply":
            self.log_page.add([eventlog.entry("info", "Offline", "Sending the design's routing: "
                                              "%d changes" % len(result["routing"]))])
            self.route_batch(result["routing"])
        elif dialog.choice == "back":
            self.raw_model = None
            self._go_offline_quietly()
            self.design_dirty = True
            self.set_model(design)
        self._save_event_log()

    # --- saving and loading the routing -------------------------------------------------

    def save_routing(self):
        """Every connection, to a file: load it back on another day (Milan Manager's network
        state)."""
        if not self.model:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Save Routing", "routing.json",
                                              "Routing files (*.json)")
        if not path:
            return
        state = routes.snapshot(self.model)
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(state, f, indent=1)
        except OSError as err:
            QMessageBox.warning(self, APP_NAME, "Couldn't save %s:\n%s" % (path, err))
            return
        self._route_done(True, "saved %d connections to %s" % (len(state["routes"]),
                                                               os.path.basename(path)))

    def load_routing(self, path=None, ask=True):
        """A saved routing, onto the network (or onto a saved map, offline): connects what
        differs and clears what the file's receivers shouldn't have."""
        if not self.model:
            return
        if not path:
            path, _ = QFileDialog.getOpenFileName(self, "Load Routing", "",
                                                  "Routing files (*.json)")
        if not path:
            return
        try:
            with open(path, encoding="utf-8") as f:
                todo, missing = routes.changes_to_load(self.model, json.load(f))
        except (OSError, ValueError) as err:
            QMessageBox.warning(self, APP_NAME, "Couldn't load %s:\n%s" % (path, err))
            return
        connect = sum(1 for change in todo if change[4])
        text = "%d to connect, %d to clear" % (connect, len(todo) - connect)
        if missing:
            text += ".\n%d not on this network: %s" % (len(missing), "; ".join(missing[:5]) +
                                                       ("…" if len(missing) > 5 else ""))
        if not todo:
            if ask:
                QMessageBox.information(self, APP_NAME, "The routing already matches %s.%s"
                                        % (os.path.basename(path), "\n" + text if missing
                                           else ""))
            return
        if ask and QMessageBox.question(self, "Load Routing", "Load %s?\n%s." % (
                os.path.basename(path), text), QMessageBox.Apply | QMessageBox.Cancel,
                QMessageBox.Apply) != QMessageBox.Apply:
            return
        self.route_batch(todo)

    def route_batch(self, todo):
        """Several changes one after another (a loaded routing)."""
        if self.offline_mode or not self.engine:
            for change in todo:
                self.route(*change)
            return
        if not self._may_change("%d routing change%s" % (
                len(todo), "" if len(todo) == 1 else "s")):
            return

        def work():
            """On a background thread: send each change in turn, reporting each one."""
            for rx, rx_channel, tx, tx_channel, on in todo:
                request = {"rx": rx, "rx_channel": rx_channel, "tx": tx,
                           "tx_channel": tx_channel, "on": on}
                try:
                    self.routeDone.emit(True, self.engine.route(request))
                except Exception as err:  # one failing mustn't stop the rest
                    self.routeDone.emit(False, "%s %s: %s" % (rx, rx_channel, err))

        threading.Thread(target=work, daemon=True).start()

    def _route_done(self, ok, message):
        """A routing change done (or failed): say so in the status bar and the Log."""
        self.mode_label.setText(("Routing: " if ok else "Routing failed: ") + message)
        self.log_page.add([eventlog.entry("info" if ok else "error", "Routing", message)])
        self._save_event_log()

    def _flow_row_clicked(self, index):
        """A row in a flows table clicked: select that flow."""
        self.select("flow", index.data(Qt.UserRole))

    def _issue_clicked(self, device_id, switch_id):
        """A problem clicked (sidebar or Errors window): show its device on the map, or its
        switch's ports."""
        if device_id and self._device(device_id):
            self.tabs.setCurrentWidget(self.view)
            self.select("device", device_id, center=True)
        elif switch_id:
            self.show_switch(switch_id)

    def _log_clicked(self, device_id, switch_id):
        """A Log entry double-clicked: show its device on the map, or its switch's ports."""
        if device_id and self._device(device_id):
            self.tabs.setCurrentWidget(self.view)
            self.select("device", device_id, center=True)
        elif switch_id and any(s["id"] == switch_id for s in self.model["switches"]):
            self.show_switch(switch_id)

    # --- the event log -----------------------------------------------------------------------

    def log_scan(self, model, scanner_lines=()):
        """A new scan into the Log: what changed since the scan before (on the first scan
        since the app started, since the last one it saw, even in an earlier session), the
        scanner's own warnings, and a line for a rescan you asked for."""
        if self.log_last is not None and \
                self.log_last.get("generated") == model.get("generated"):
            return
        new = eventlog.scanner_entries(scanner_lines, self.scanner_seen, model.get("generated"))
        before = self.log_last
        if before is None:  # the first scan this session: compare with the last session's
            try:
                before = json.loads(self.settings.value("log_last_model", "") or "null")
            except ValueError:
                before = None
            if before:
                new.append(eventlog.entry(
                    "info", "Scan", "Scanned: %s. Since %s:" % (
                        eventlog.summary(model), time.strftime(
                            "%d %b %H:%M", time.localtime(before.get("generated") or 0))),
                    when=model.get("generated")))
        elif getattr(self, "log_rescan", False):
            new.append(eventlog.entry("info", "Scan", "Rescanned: %s" % eventlog.summary(model),
                                      when=model.get("generated")))
        self.log_rescan = False
        # What the watching already logged as it happened isn't logged again by the scan.
        heard = self.live_reported
        new += [e for e in eventlog.changes(before, model)
                if not (e.get("device") in heard and (
                    (heard[e["device"]] == "offline" and e["text"].startswith("Went offline")) or
                    (heard[e["device"]] == "online" and e["text"].startswith("Online"))))]
        self.live_reported = {}
        self._track_offline(before, model)
        self.log_last = model
        if not self.source:  # a live scan: what the next session compares with
            self.settings.setValue("log_last_model", json.dumps(eventlog.compact(model)))
        if new:
            self.log_page.add(new)
            self._save_event_log()

    def _track_offline(self, before, model):
        """Devices that went offline stay in Errors (sidebar and Errors window) until they're
        back or you dismiss them: they're gone from the map, but not forgotten."""
        if not self.prefs.get("track_offline", True):  # Settings > Errors & Log
            return
        now = {d["id"] for d in model["devices"]}
        changed = False
        for dev_id in list(self.offline):
            if dev_id in now:  # back
                del self.offline[dev_id]
                changed = True
        for d in (before or {}).get("devices") or []:
            if d["id"] not in now and d.get("kind") != "self" and d["id"] not in self.offline:
                self.offline[d["id"]] = {
                    "name": d["name"], "about": eventlog._about(d),
                    "since": model.get("generated") or time.time()}
                changed = True
        if changed:
            self._save_offline()

    def _save_offline(self):
        """Remember the devices that went offline (for the next session)."""
        self.settings.setValue("offline_devices", json.dumps(self.offline))

    def offline_issues(self):
        """An error for each device that went offline (see _track_offline)."""
        return [{"severity": "error", "offline": dev_id,
                 "text": "%s went offline%s, at %s" % (
                     o["name"], o["about"], time.strftime("%d %b %H:%M",
                                                          time.localtime(o["since"])))}
                for dev_id, o in sorted(self.offline.items(), key=lambda x: -x[1]["since"])]

    def dismiss_offline(self, dev_id=None):
        """Stop showing a device (or every device, None) that went offline: it was meant to."""
        if dev_id is None:
            self.offline.clear()
        else:
            self.offline.pop(dev_id, None)
        self._save_offline()
        if self.model:
            self._fill_issues()

    def _log_cleared(self):
        """Clear Log clears the errors that are only counts so far (a port's input errors, its
        discards: switch counters only ever go up). Each comes back if its count rises again.
        Problems that are still true (a device offline, an unresolved subscription, a VLAN
        mismatch, a slow port) stay up until they're put right."""
        self._save_event_log()
        for issue in (self.model or {}).get("issues", []):
            if issue.get("counter"):
                self.counter_baseline[issue["counter"]["key"]] = issue["counter"]["value"]
        self.settings.setValue("counter_baseline", json.dumps(self.counter_baseline))
        if self.model:
            self._fill_issues()

    def _counted_again(self, issue):
        """False for a counter's error cleared with the Log and not gone up since."""
        counter = issue.get("counter")
        if not counter:
            return True
        return counter["value"] > self.counter_baseline.get(counter["key"], -1)

    def _with_offline(self, model):
        """The map, its issues led by the devices that went offline (less counts cleared with
        the Log that haven't gone up)."""
        issues = self.offline_issues() + [i for i in model["issues"] if self._counted_again(i)]
        if not self.prefs.get("show_notes", True):  # Settings > Errors & Log
            issues = [i for i in issues if i["severity"] in ("error", "warning")]
        return dict(model, issues=issues)

    def _save_event_log(self):
        """Remember the Log (for the next session)."""
        self.settings.setValue("event_log", json.dumps(eventlog.keep(self.log_page.entries)))

    def _save_log_csv(self, entries):
        """The Log (what it shows), to Excel or CSV."""
        path, chosen = QFileDialog.getSaveFileName(
            self, "Export Log", "network-log.xlsx",
            "Excel workbooks (*.xlsx);;CSV files (*.csv)")
        if not path:
            return
        as_csv = path.lower().endswith(".csv") or "CSV" in (chosen or "")
        if as_csv and not path.lower().endswith(".csv"):
            path = os.path.splitext(path)[0] + ".csv"
        try:
            if as_csv:
                with open(path, "w", newline="", encoding="utf-8-sig") as f:
                    f.write(eventlog.to_csv(entries))
            else:
                if not path.lower().endswith(".xlsx"):
                    path += ".xlsx"
                with open(path, "wb") as f:
                    f.write(exports.to_xlsx([("Log", eventlog.to_table(entries))]))
        except OSError as err:
            QMessageBox.warning(self, APP_NAME, "Couldn't save %s:\n%s" % (path, err))

    def show_switch(self, switch_id, port=None):
        """The Switches tab, on this switch's ports and VLANs (and on one port, picked out in
        the table and on the front panel)."""
        self.switches_page.show_switch(switch_id)
        self.tabs.setCurrentWidget(self.switches_page)
        self.select("hub", switch_id)
        if port is not None:
            QTimer.singleShot(0, lambda: self.switches_page.select_port(port))

    # --- your own labels for devices -------------------------------------------------------

    @staticmethod
    def label_key(device):
        """What a label is kept by: the device's first MAC (stays the same across rescans and
        new IPs), else its own name."""
        macs = device.get("macs") or []
        return macs[0].lower() if macs else "name:" + (device.get("original_name") or
                                                       device["name"])

    def labels(self):
        """{label key: your label}: the names you've given devices."""
        try:
            return json.loads(self.settings.value("labels") or "{}")
        except (TypeError, ValueError):
            return {}

    def placements(self):
        """Devices you've put under an unmanaged switch or access point: {device key: its}."""
        try:
            return json.loads(self.settings.value("placements") or "{}")
        except (TypeError, ValueError):
            return {}

    def place(self, device, gear=None):
        """Put a device under a router / access point / switch drawn as a node (None: back to
        where the scan found it). Kept by MAC, like labels."""
        placements = self.placements()
        key = self.label_key(device)
        if gear is None:
            placements.pop(key, None)
        else:
            placements[key] = self.label_key(gear)
        self.settings.setValue("placements", json.dumps(placements))
        self.set_model(self.raw_model)

    def _labelled(self, model):
        """The model with your labels as the devices' names (their own kept as original_name),
        and your placements (placed_under: a network device's id)."""
        if not model:
            return model
        labels = self.labels()
        placements = self.placements()
        if placements:
            by_key = {self.label_key(d): d["id"] for d in model["devices"]
                      if d["kind"] == "network"}
            devices = []
            for d in model["devices"]:
                under = by_key.get(placements.get(self.label_key(d)))
                devices.append(dict(d, placed_under=under) if under and under != d["id"] else d)
            model = dict(model, devices=devices)
        if not labels:
            return model
        model = dict(model)
        names = {}
        devices = []
        for d in model["devices"]:
            label = labels.get(self.label_key(d))
            if label and label != d["name"]:
                d = dict(d, name=label, original_name=d["name"])
                names[d["id"]] = label
            devices.append(d)
        model["devices"] = devices
        model["flows"] = [dict(f, tx_name=names.get(f["tx"], f["tx_name"]),
                               rx_name=names.get(f["rx"], f["rx_name"])) for f in model["flows"]]
        return model

    def rename(self, device_id=None):
        """Give a device your own label; an empty one goes back to the device's own name."""
        if not device_id:
            if not self.selected or self.selected[0] != "device":
                return
            device_id = self.selected[1]
        d = self._device(device_id)
        if not d:
            return
        own = d.get("original_name") or d["name"]
        text, ok = QInputDialog.getText(
            self, "Rename Device", "Your label for %s (empty: its own name):" % own,
            QLineEdit.Normal, d["name"] if d.get("original_name") else "")
        if not ok:
            return
        self.set_label(d, text.strip())

    def set_label(self, device, text):
        """Give `device` your label `text` (empty, or its own name: back to its own name)."""
        labels = self.labels()
        key = self.label_key(device)
        if text and text != (device.get("original_name") or device["name"]):
            labels[key] = text
        else:
            labels.pop(key, None)
        self.settings.setValue("labels", json.dumps(labels))
        self.set_model(self.raw_model)

    # --- right-click menus ------------------------------------------------------------------

    @staticmethod
    def _copy(text):
        """Put `text` on the clipboard."""
        QApplication.clipboard().setText(text)

    @staticmethod
    def _open_web(ip):
        """Open the device's web page (http://ip/) in the browser."""
        QDesktopServices.openUrl(QUrl("http://%s/" % ip))

    def _device_menu(self, device_id, pos, show=True):
        """A device's right-click menu at `pos`. Returns the chosen action, or the menu itself
        if `show` is False (for the self-test)."""
        d = self._device(device_id)
        if not d:
            return
        self.select("device", device_id)
        menu = QMenu(self)
        # Its name, and its lights.
        menu.addAction("Rename…", lambda: self.rename(device_id))
        if d.get("original_name"):
            menu.addAction("Back to “%s”" % d["original_name"], lambda: self.set_label(d, ""))
        flash = menu.addAction("Flash Front Panel", self.flash)
        flash.setEnabled(bool(d.get("identify")))
        # Network Tools, on this device.
        tools = menu.addMenu("Network Tools")
        for text, kind in (("Ping", "ping"), ("Traceroute", "traceroute"),
                           ("Look Up Name", "lookup")):
            act = tools.addAction(text, lambda k=kind: self.tool(k, d["name"], _main_ip(d)))
            act.setEnabled(bool(d.get("ips")))
        tools.addSeparator()
        tools.addAction("Trace Path To…", lambda: self.trace_path(device_id))
        # Move Under: draw it under a router / access point / unmanaged switch on the map.
        gear = [g for g in self.model["devices"] if g["kind"] == "network" and g["id"] != d["id"]]
        if gear and d["kind"] != "network":
            move = menu.addMenu("Move Under")
            for g in sorted(gear, key=lambda g: natural_key(g["name"])):
                act = move.addAction("%s  (%s)" % (g["name"], g.get("role") or "network"),
                                     lambda g=g: self.place(d, g))
                act.setCheckable(True)
                act.setChecked(d.get("placed_under") == g["id"])
            if d.get("placed_under"):
                move.addSeparator()
                move.addAction("Back to Where It Was Found", lambda: self.place(d, None))
        # Groups: ticked for the ones it's in.
        groups = self.groups()
        in_groups = menu.addMenu("Groups")
        for name in sorted(groups, key=natural_key):
            act = in_groups.addAction(name, lambda on, name=name: self.set_in_group(name, d, on))
            act.setCheckable(True)
            act.setChecked(self.label_key(d) in groups[name])
        if groups:
            in_groups.addSeparator()
        in_groups.addAction("New Group with This Device…", lambda: self.new_group([d["id"]]))
        # Copy, and its web pages.
        menu.addSeparator()
        menu.addAction("Copy Name", lambda: self._copy(d["name"]))
        ips, macs = d.get("ips") or [], d.get("macs") or []
        if ips:
            menu.addAction("Copy IP Address" + ("es" if len(ips) > 1 else ""),
                           lambda: self._copy(", ".join(ips)))
        if macs:
            menu.addAction("Copy MAC Address" + ("es" if len(macs) > 1 else ""),
                           lambda: self._copy(", ".join(macs)))
        if ips:
            menu.addSeparator()
            for ip in ips:
                menu.addAction("Open Web Page (%s)" % ip, lambda ip=ip: self._open_web(ip))
        # Where else to see it.
        menu.addSeparator()
        on_map = menu.addAction("Show on Map", lambda: self.show_on_map(device_id))
        on_map.setEnabled(device_id in self.view.map.rows or device_id in self.view.map.hubs)
        menu.addAction("Show in Devices", lambda: self._show_in_devices(device_id))
        if self.offline_mode:
            menu.addSeparator()
            menu.addAction("Remove from Design", lambda: self.remove_virtual(device_id))
        if d["attachments"]:
            menu.addAction("Show Its Switch Port", lambda: self.show_switch(
                topology.primary_attachment(d)["switch"],
                topology.primary_attachment(d).get("if")))
        return menu.exec(pos) if show else menu

    def _device_dropped(self, device_id, hub_id):
        """A device dragged onto a node on the map: under it, if it's a router, access point or
        unmanaged switch (managed switches know their ports themselves)."""
        d, gear = self._device(device_id), self._device(hub_id)
        if d and gear and gear["kind"] == "network" and d["kind"] != "network":
            self.place(d, gear)
            self.select("device", device_id)
        elif d:
            self.mode_label.setText("Drop a device on a router, access point or unmanaged "
                                    "switch to put it there")

    def show_on_map(self, device_id):
        """The map, centred on the device, which is selected and flashes a ring to be seen."""
        self.tabs.setCurrentWidget(self.view)
        self.select("device", device_id, True)
        QTimer.singleShot(50, lambda: self.view.pulse(device_id))

    def _show_in_devices(self, device_id):
        """Devices, with the device's row selected, in view, and the table focused (so the
        selection shows at full strength)."""
        self.search_field.clear()
        self.tabs.setCurrentIndex(1)
        for row in range(self.devices_proxy.rowCount()):
            index = self.devices_proxy.index(row, 0)
            if index.data(Qt.UserRole) == device_id:
                self.devices_table.selectRow(row)
                self.devices_table.scrollTo(index, QAbstractItemView.PositionAtCenter)
                self.devices_table.setFocus()
                self.select("device", device_id)
                break

    def _hub_menu(self, hub_id, pos, show=True):
        """A switch's right-click menu at `pos` (gear drawn as a node gets the device menu,
        the network node the background's). Returns as _device_menu does."""
        if hub_id == "__net":
            return self._background_menu(pos, show)
        if self._device(hub_id) and not any(s["id"] == hub_id for s in self.model["switches"]):
            return self._device_menu(hub_id, pos, show)
        s = next((x for x in self.model["switches"] if x["id"] == hub_id), None)
        if not s:
            return
        self.select("hub", hub_id)
        menu = QMenu(self)
        menu.addAction("Ports and VLANs…", lambda: self.show_switch(hub_id))
        if s.get("ip"):
            tools = menu.addMenu("Network Tools")
            for text, kind in (("Ping", "ping"), ("Traceroute", "traceroute"),
                               ("Look Up Name", "lookup")):
                tools.addAction(text, lambda k=kind: self.tool(k, s["name"], s["ip"]))
        if self.offline_mode:
            menu.addAction("Add Virtual Device Here…", lambda: self.add_virtual(hub_id))
        menu.addSeparator()
        menu.addAction("Copy Name", lambda: self._copy(s["name"]))
        menu.addAction("Copy IP Address", lambda: self._copy(s["ip"]))
        if s.get("mac"):
            menu.addAction("Copy MAC Address", lambda: self._copy(s["mac"]))
        menu.addSeparator()
        menu.addAction("Open Web Page (%s)" % s["ip"], lambda: self._open_web(s["ip"]))
        return menu.exec(pos) if show else menu

    def _background_menu(self, pos, show=True):
        """The map background's right-click menu: zoom, find, rescan, offline design and
        export. Returns as _device_menu does."""
        menu = QMenu(self)
        for act in (self.act_fit, self.act_zoom_in, self.act_zoom_out):
            menu.addAction(act)
        menu.addSeparator()
        menu.addAction(self.act_find)
        menu.addAction(self.act_rescan)
        menu.addSeparator()
        menu.addAction(self.act_add_virtual)
        menu.addAction(self.act_offline)
        menu.addSeparator()
        menu.addAction(self.act_export)
        return menu.exec(pos) if show else menu

    def _link_clicked(self, link):
        """A link in Details clicked: "rename:<id>" renames a device, "switch:<id>" shows a
        switch's ports."""
        if link.startswith("rename:"):
            self.rename(link[len("rename:"):])
        elif link.startswith("switch:"):
            self.show_switch(link[len("switch:"):])

    # --- the Internet node (View → Internet) ------------------------------------------------

    def _internet_state(self):
        """What's known about the internet connection now (made up for the demo; nothing
        offline or on a saved map)."""
        if self.options.get("demo"):
            return dict(wan.DEMO)
        if self.offline_mode or self.source:
            return {}
        return self.wan.state()

    def _internet_subtitle(self, state):
        """The Internet node's line under its name: provider, public address and response
        time, or that it's down."""
        if state.get("up") is False:
            return "No answer: the internet is down"
        parts = [state.get("isp"), state.get("ip")]
        if state.get("ms") is not None:
            parts.append("%.0f ms" % state["ms"] + (" · %d%% lost" % round(state["loss"] * 100)
                                                    if state.get("loss") else ""))
        return "  ·  ".join(p for p in parts if p) or "Finding out…"

    def _with_internet(self, model):
        """The map's model with the Internet under the router (View → Internet), when there
        is a router and it's live (or the demo)."""
        if not model or not self.act_internet.isChecked() or self.offline_mode or \
                self.source or not self.view.map.gear_nodes:
            return model
        router = next((d for d in model["devices"] if d["kind"] == "network" and
                       (d.get("role") or "") == "Router"), None)
        if router is None:
            return model
        state = self._internet_state()
        self.wan_shown = self._internet_subtitle(state)
        node = {"id": INTERNET, "name": "Internet", "kind": "network", "role": "Internet",
                "ips": [state["ip"]] if state.get("ip") else [], "attachments": [], "macs": [],
                "subtitle": self.wan_shown,
                "descr": "This network's way out, through %s" % router["name"]}
        link = {"a": {"switch": router["id"], "if": None, "port": "WAN"},
                "b": {"switch": INTERNET, "if": None, "port": None}, "speed": None,
                "source": "gear"}
        return dict(model, devices=list(model["devices"]) + [node],
                    links=list(model["links"]) + [link])

    def _internet_toggled(self, *_args):
        """View → Internet: remember it, start or stop watching, and redraw."""
        self.settings.setValue("show_internet", self.act_internet.isChecked())
        self._watch_internet()
        if self.model:
            self._redraw()

    def _watch_internet(self):
        """Watch the internet while its node is shown on a live network."""
        live = self.act_internet.isChecked() and self.model and not self.offline_mode and \
            not self.source and not self.options.get("demo") and self.view.map.gear_nodes
        if live:
            if self.wan.running:
                self.wan.refresh_info()
            self.wan.start()
        else:
            self.wan.stop()

    def _take_internet(self):
        """The internet's latest state onto its node, and its going down / coming back into
        the Log (every poll)."""
        for severity, text in self.wan.take_events():
            self.log_page.add([eventlog.entry(severity, "Internet", text)])
            self._save_event_log()
        item = self.view.map.hubs.get(INTERNET)
        if item is None:
            return
        subtitle = self._internet_subtitle(self._internet_state())
        if subtitle != self.wan_shown:
            self.wan_shown = subtitle
            item.subtitle = subtitle
            item.update()

    def _internet_html(self):
        """Details for the Internet node: (title, HTML)."""
        state = self._internet_state()
        rows = [("Status", "down: no answer" if state.get("up") is False else
                 "up" if state.get("up") or state.get("ms") is not None else "finding out"),
                ("Public address", state.get("ip") or "not known"),
                ("Provider", state.get("isp") or "not known"),
                ("Where", state.get("place") or ""),
                ("Response time", "%.0f ms" % state["ms"] if state.get("ms") is not None
                 else ""),
                ("Lost", "%d%% of the last pings" % round(state["loss"] * 100)
                 if state.get("loss") else "")]
        body = "".join("<tr><td style='color:%s'>%s</td><td>%s</td></tr>" % (
            self.colors["muted"].name(), k, html.escape(str(v))) for k, v in rows if v)
        note = ("<p style='color:%s'>Its address and provider from ipinfo.io (once a scan); "
                "its response time from a ping to 1.1.1.1 and 8.8.8.8 every 10 s.</p>"
                % self.colors["muted"].name())
        return "Internet", "<table>%s</table>%s" % (body, note)

    def _audio_only(self, *_args):
        """Audio Only: the map, the Devices table and Find show audio devices alone."""
        self._redraw()
        if self.model:
            self._fill_devices()
            self._fill_issues()

    # --- quick-select groups ---------------------------------------------------------------

    def groups(self):
        """{name: [label keys]}: your groups of devices, kept by MAC like labels."""
        try:
            found = json.loads(self.settings.value("groups", "{}") or "{}")
        except ValueError:
            return {}
        return found if isinstance(found, dict) else {}

    def _save_groups(self, groups):
        """Remember your groups ({name: [label keys]})."""
        self.settings.setValue("groups", json.dumps(groups))

    def group_ids(self, name):
        """The ids, on this map, of the devices in group `name`."""
        keys = set(self.groups().get(name) or [])
        return {d["id"] for d in (self.model or {}).get("devices", [])
                if self.label_key(d) in keys}

    def in_group(self, device):
        """True if the group shown takes in this device (network gear and this computer are
        always shown: the map needs them)."""
        if self.group is None:
            return True
        return device["kind"] in ("network", "self") or device["id"] in self._group_now

    def _grouped(self, model):
        """`model` cut down to the group shown (its flows too)."""
        if self.group is None or not model:
            return model
        devices = [d for d in model["devices"] if self.in_group(d)]
        kept = {d["id"] for d in devices}
        return dict(model, devices=devices,
                    flows=[f for f in model["flows"] if f["rx"] in kept and f["tx"] in kept])

    def use_group(self, name):
        """Show only group `name` on every page (None: every device)."""
        self.group = name if name in self.groups() else None
        self._group_now = self.group_ids(self.group) if self.group else set()
        self.mode_label.setText("  Showing group “%s”" % self.group if self.group else "")
        if self.model:
            self._redraw(fit=True)
            self._fill_devices()
            self._fill_flows()
            self._fill_issues()

    def new_group(self, device_ids=()):
        """Ask for a name and make a group, with `device_ids` in it (it adds them to a group
        of that name if there is one)."""
        name, ok = QInputDialog.getText(self, "New Group", "Group name:")
        name = name.strip()
        if not ok or not name:
            return
        groups = self.groups()
        keys = set(groups.get(name) or [])
        keys |= {self.label_key(d) for d in self.model["devices"] if d["id"] in device_ids}
        groups[name] = sorted(keys)
        self._save_groups(groups)
        self._fill_issues()

    def rename_group(self, name):
        """Ask for a new name for group `name` (an existing name: the two are merged)."""
        new, ok = QInputDialog.getText(self, "Rename Group", "Group name:", text=name)
        new = new.strip()
        groups = self.groups()
        if not ok or not new or new == name or name not in groups:
            return
        groups[new] = sorted(set(groups.pop(name)) | set(groups.get(new) or []))
        self._save_groups(groups)
        if self.group == name:
            self.sidebar.group = new
            self.use_group(new)
        else:
            self._fill_issues()

    def delete_group(self, name):
        """Delete group `name` (its devices stay); showing it: show every device again."""
        groups = self.groups()
        groups.pop(name, None)
        self._save_groups(groups)
        if self.group == name:
            self.sidebar.group = None
            self.use_group(None)
        else:
            self._fill_issues()

    def set_in_group(self, name, device, on):
        """Put `device` in group `name` (`on`), or take it out."""
        groups = self.groups()
        keys = set(groups.get(name) or [])
        (keys.add if on else keys.discard)(self.label_key(device))
        groups[name] = sorted(keys)
        self._save_groups(groups)
        if self.group == name:
            self.use_group(name)
        else:
            self._fill_issues()

    def _group_menu(self, name, pos):
        """The sidebar's right-click menu for groups (`name`: the group clicked, if any)."""
        menu = QMenu(self)
        menu.addAction("New Group…", self.new_group)
        if name:
            menu.addSeparator()
            menu.addAction("Show “%s”" % name, lambda: (setattr(self.sidebar, "group", name),
                                                        self.use_group(name)))
            menu.addAction("Rename…", lambda: self.rename_group(name))
            menu.addAction("Delete Group", lambda: self.delete_group(name))
        if self.group:
            menu.addSeparator()
            menu.addAction("Show All Devices", lambda: (setattr(self.sidebar, "group", None),
                                                        self.use_group(None)))
        menu.exec(pos)

    def audio_only(self, device):
        """True if Audio Only hides this device."""
        return self.act_audio.isChecked() and device["kind"] in L.HIDDEN_KINDS

    NO_SECONDARY = ("No secondary network found. Dante and Milan redundancy use a second "
                    "network card (Dante's usually on 172.31.x.x): connect it, or pick it in "
                    "Settings → Scan")

    def _network_switch(self):
        """Primary / Secondary / Both, always there like Dante Controller's. Without a
        secondary network, Secondary and Both are greyed out (saying why) and the map shows
        the primary. Returns the network to draw."""
        redundant = bool(self.model) and topology.has_secondary(self.model)
        view = self.network_view if redundant else "primary"
        tips = {"primary": "The primary network",
                "secondary": "The secondary (redundant) network",
                "both": "Both networks, each device once"}
        for key, button in self.net_buttons.items():
            button.setEnabled(redundant or key == "primary")
            button.setToolTip(tips[key] if redundant or key == "primary" else
                              self.NO_SECONDARY)
            button.setChecked(key == view)
        for key, act in getattr(self, "net_actions", {}).items():
            act.setEnabled(redundant or key == "primary")
            act.blockSignals(True)
            act.setChecked(key == view)
            act.blockSignals(False)
        return view

    def show_network(self, network):
        """Show the primary or the secondary network on the map, or both."""
        self.network_view = network
        self.settings.setValue("network_view", network)
        for key, button in self.net_buttons.items():
            button.setChecked(key == network)
        for key, act in self.net_actions.items():
            act.blockSignals(True)
            act.setChecked(key == network)
            act.blockSignals(False)
        self._redraw(fit=True)

    # --- find (Ctrl/Cmd+F) -----------------------------------------------------------------

    def find(self):
        """Ctrl/Cmd+F: to the search field."""
        self.search_field.setFocus()
        self.search_field.selectAll()

    def _page_changed(self, index):
        """A page shown: the segmented control follows, and the search field searches it."""
        if hasattr(self, "page_buttons"):
            self.page_buttons[index].setChecked(True)
            self.search_field.setPlaceholderText(PLACEHOLDERS[PAGES[index]])
            self.search_field.setToolTip(SEARCH_TIPS[PAGES[index]])
            self._search_changed(self.search_field.text())

    def _search_changed(self, text):
        """The search field: on the map (and Switches), finds devices; in a table, filters it."""
        page = PAGES[self.tabs.currentIndex()]
        self.devices_proxy.setFilterFixedString(text if page == "Devices" else "")
        self.routing_view.set_filter(text if page == "Flows" else "")
        self.connections_page.canvas.set_filter(text if page == "Connections" else "")
        self.log_page.set_filter(text if page == "Log" else "")
        self.clock_page.set_filter(text if page == "Clock" else "")
        if page in ("Log", "Clock"):
            self.search_count.setText("")
            return
        if page in ("Devices", "Flows", "Connections"):
            canvas = self.connections_page.canvas
            shown = self.devices_proxy.rowCount() if page == "Devices" else \
                sum(1 for _, ch in self.routing_view.routing.rows if ch is None) \
                if page == "Flows" else len({c.device["id"] for c in canvas.talkers +
                                             canvas.listeners})
            self.search_count.setText("%d shown" % shown if text else "")
            if self.find_matches:
                self.find_matches, self.find_at = [], -1
                self._highlight()
            return
        self._find(text)

    def _click_off_everywhere(self):
        """A click on nothing (an empty part of a table, the grid or Connections) puts Details
        away on every page, as on the map."""
        self.connections_page.canvas.backgroundClicked.connect(self._clicked_off)
        self.click_off_views = [self.devices_table, self.routing_view]
        for page in (self.switches_page, self.log_page, self.clock_page):
            self.click_off_views += page.findChildren(QTableView)
        for view in self.click_off_views:
            view.viewport().installEventFilter(self)

    def eventFilter(self, watched, event):
        """Clicks on an empty part of a table, and Enter / Shift+Enter / Esc in the search field."""
        if event.type() == QEvent.MouseButtonPress and event.button() == Qt.LeftButton and \
                any(watched is v.viewport() for v in getattr(self, "click_off_views", ())):
            view = next(v for v in self.click_off_views if watched is v.viewport())
            if not view.indexAt(event.position().toPoint()).isValid():
                view.clearSelection()
                self._clicked_off()
        # In the search field: Enter for the next match, Shift+Enter the one before, Esc clears.
        if watched is getattr(self, "search_field", None) and event.type() == QEvent.KeyPress:
            if event.key() in (Qt.Key_Return, Qt.Key_Enter):
                self._find_step(-1 if event.modifiers() & Qt.ShiftModifier else 1)
                return True
            if event.key() == Qt.Key_Escape:
                self.search_field.clear()
                self.view.setFocus()
                return True
        return super().eventFilter(watched, event)

    def _find(self, text):
        """Every device on the map matching `text` (all its words), in map order; go to the
        first."""
        words = text.lower().split()
        self.find_matches, self.find_at = [], -1
        if not words or not self.model:
            self.search_count.setText("")
            self._highlight()
            return
        switch_names = {s["id"]: s["name"] for s in self.model["switches"]}
        lay = self.view.map.layout
        order = {h.id: i for i, h in enumerate(lay.hubs)} if lay else {}
        hidden = 0
        for d in self.model["devices"]:
            hay = device_text(d, switch_names)
            if all(w in hay for w in words):
                if d["id"] in self.view.map.rows or d["id"] in self.view.map.hubs:
                    self.find_matches.append(d["id"])
                else:
                    hidden += 1
        if lay:
            self.find_matches.sort(key=lambda i: (order.get(lay.row_hub[i].id, 0), lay.rows[i].y)
                                   if i in lay.rows else (order.get(i, 0), -1))
        if self.find_matches:
            self._find_step(1)
        else:
            self.search_count.setText("No match" if not hidden else
                                      "%d hidden by Audio Only" % hidden)
            self._highlight()

    def _find_step(self, delta):
        """Go to the next match on the map (`delta` 1) or the one before (-1)."""
        if not self.find_matches:
            return
        self.find_at = (self.find_at + delta) % len(self.find_matches)
        self.search_count.setText("%d of %d" % (self.find_at + 1, len(self.find_matches)))
        if self.tabs.currentIndex() != 3:  # Switches: find without leaving the page
            self.tabs.setCurrentWidget(self.view)
        self.select("device", self.find_matches[self.find_at], center=True)

    # --- details --------------------------------------------------------------------------

    def _kv(self, rows):
        """A two-column HTML table of (label, value) rows for Details; empty values are left out."""
        muted = self.colors["muted"].name()
        cells = "".join("<tr><td style='color:%s;padding:2px 12px 2px 0'>%s</td><td>%s</td></tr>"
                        % (muted, esc(k), v) for k, v in rows if v not in (None, ""))
        return "<table cellspacing=0>%s</table>" % cells

    def _chip(self, text, color):
        """A coloured square and its text, HTML, for the row of badges at the top of Details."""
        return "<span style='color:%s'>■</span>&nbsp;%s&nbsp;&nbsp;" % (color, esc(text))

    def _device_html(self, d):
        """Details for device `d`, as HTML: badges (clock, protocols, power), its addresses and
        switch ports, counters, what it sends to and what it receives."""
        S = theme.STATUS
        chips = []
        clock = d.get("clock")
        if clock:
            where = "gPTP domain %s" % clock["domain"] if clock["version"] == "gPTP" else \
                "PTPv%s %s" % (clock["version"], clock.get("domain") or "")
            chips.append(self._chip(("★ Clock leader" if clock["role"] == "leader" else
                                     "Clock follower") + " (%s)" % where, S["leader"] if
                                    clock["role"] == "leader" else S["other"]))
        for p in d.get("protocols") or []:
            if p in ("Milan", "AVB"):
                cert = d.get("avb") and d["avb"].get("milan")
                chips.append(self._chip(p + (" " + re.sub(r"(\.0)+$", "", cert["certification"]) if
                                             p == "Milan" and cert and cert.get("certification")
                                             else ""), S["avb"]))
            elif p == "Dante":
                chips.append(self._chip("Dante", S["dante"]))
        u = d.get("unica")
        if u:
            chips.append(self._chip("Standby" if u.get("standby") is True else "On" if
                                    u.get("standby") is False else ("ArmoniaPlus DMD" if
                                                                    u.get("dmd") else
                                                                    "Power unknown"),
                                    S["warning"] if u.get("standby") else S["ok"]))
        if d["kind"] == "self":
            chips.append(self._chip("The computer running this map", S["self"]))
        if d.get("virtual"):
            chips.append(self._chip("Virtual: added offline, not on the network yet",
                                    S["info"]))
        switches = {s["id"]: s["name"] for s in self.model["switches"]}
        redundant = topology.has_secondary(self.model)
        cables = {(s["id"], str(i)): p.get("cable") for s in self.model["switches"]
                  for i, p in s["ports"].items() if p.get("cable")}
        ports = "<br>".join("%s%s %s%s%s%s" % (
            ("%s: " % (a.get("network") or "?").capitalize()) if redundant else "",
            esc(switches.get(a["switch"], a["switch"])), esc(a["port"]),
            " · cable %s" % esc(topology.cable_text(cables[(a["switch"], str(a["if"]))]))
            if (a["switch"], str(a["if"])) in cables else "",
            " · " + L.speed_text(a["speed"]) if a.get("speed") else "",
            " · <span style='color:%s'>%d errors</span>" % (S["error"], a["in_errors"])
            if a.get("in_errors") else "") for a in d["attachments"])
        rows = [
            ("Own name", esc(d["original_name"]) if d.get("original_name") else ""),
            ("Type", esc(d.get("role") or "")),
            ("Model", esc(" ".join(x for x in (d.get("manufacturer"), d.get("model")) if x))),
            ("Host", esc(d.get("host") or "")),
            ("IP", esc(", ".join(d.get("ips") or []))),
            ("MAC", esc(", ".join(d.get("macs") or []))),
            ("Switch port", ports or ("Not found on a switch port" if self.model["switches"]
                                      else "No switches read")),
            ("Channels", "%s transmit · %s receive" % (d["tx_count"], d["rx_count"])
             if d.get("tx_count") is not None and d["kind"] != "avb" else ""),
            ("Sample rate", "%d Hz" % d["sample_rate"] if d.get("sample_rate") else ""),
            ("Latency", "%g ms" % d["latency_ms"] if d.get("latency_ms") else ""),
        ]
        if u:
            rows.append(("Powersoft", esc("%s · firmware %s · serial %s" % (
                u.get("model", ""), u.get("firmware", "?"), u.get("serial", "?")))))
            if u.get("state_error"):
                rows.append(("Powersoft API", esc(u["state_error"])))
        a = d.get("avb")
        if a:
            rows += [("Entity ID", esc(a["entity_id"])),
                     ("Streams", "%s out · %s in" % (a["talker_streams"], a["listener_streams"])),
                     ("Firmware", esc(a.get("firmware") or "")),
                     ("Serial", esc(a.get("serial") or "")), ("Group", esc(a.get("group") or "")),
                     ("gPTP grandmaster", esc(a.get("gptp_grandmaster_mac") or
                                              a.get("gptp_grandmaster") or ""))]
            counted = _avb_error_counts(a.get("counters"))
            if counted:
                rows.append(("Errors since start", "<br>".join(
                    "<span style='color:%s'>●</span> %s" % (S[sev], esc(text))
                    for sev, text in counted)))
        if d.get("services"):
            rows.append(("Services", esc(", ".join(s.lstrip("_") for s in d["services"]))))
        if d.get("members"):
            rows.append(("Devices", "<br>".join(esc("%s  %s  %s" % (
                m["name"], ", ".join(m.get("ips") or []), m.get("manufacturer") or ""))
                for m in d["members"])))
        if d.get("errors"):
            rows.append(("Errors", "<span style='color:%s'>%s</span>" % (
                S["error"], esc("; ".join(d["errors"])))))
        html = "<p>%s</p>%s<p><a href='rename:%s'>%s</a></p>" % (
            "".join(chips), self._kv(rows), esc(d["id"]),
            "Change your label…" if d.get("original_name") else "Rename…")
        sends = [f for f in self.model["flows"] if f["tx"] == d["id"]]
        if sends:
            html += "<h4>Sends to</h4>" + "<br>".join(
                "%s · %d %s" % (esc(f["rx_name"]), len(f["channels"]),
                                "streams" if f["transport"] == "avb" else "ch") for f in sends)
        subs = [c for c in d.get("rx_channels") or [] if c.get("tx_device")]
        if subs:
            html += "<h4>Receives (%d of %d)</h4><table cellspacing=0>" % (
                len(subs), len(d["rx_channels"]))
            for c in subs:
                color = S.get(c["severity"], S["warning"]) if c["severity"] != "ok" else S["ok"]
                html += ("<tr><td style='padding:1px 10px 1px 0'>%s</td><td style='padding-right:"
                         "10px'>%s@%s</td><td><span style='color:%s'>●</span> %s</td></tr>" % (
                             esc(c["name"]), esc(c["tx_channel"]), esc(c["tx_device"]), color,
                             esc(c["status_text"])))
            html += "</table>"
        avb_in = [f for f in self.model["flows"] if f["rx"] == d["id"] and
                  f["transport"] == "avb"]
        for f in avb_in:
            html += "<h4>AVB streams in</h4>" + "<br>".join(
                "%s ← %s %s · %s" % (esc(c["rx"]), esc(f["tx_name"]), esc(c["tx"]),
                                     esc(c["status"])) for c in f["channels"])
        return html

    def _hub_html(self, hub_id):
        """Details for a switch (or the "network" node): (title, HTML) with its model, VLANs
        and the ports in use."""
        if hub_id == "__net":
            n = sum(1 for d in self.model["devices"] if not d["attachments"])
            return ("Network", "<p>%d devices not placed on a managed switch port.</p><p>Add "
                    "your managed switches in <b>Scan → Settings</b> (SNMP v2c, with LLDP) "
                    "to see which port each device is on.</p>" % n)
        s = next(x for x in self.model["switches"] if x["id"] == hub_id)
        info = s.get("info") or {}
        trunks = [p.get("name") or i for i, p in s["ports"].items() if p.get("mode") == "trunk"]
        rows = [("Model", esc(" ".join(x for x in (info.get("vendor"), info.get("model")) if x))),
                ("Firmware", esc(info.get("firmware") or "")),
                ("IP", esc(s["ip"])), ("MAC", esc(s.get("mac") or "")),
                ("Location", esc(info.get("location") or "")),
                ("About", esc((s.get("descr") or "")[:200]) if not info.get("model") else ""),
                ("VLANs", esc(", ".join("%s %s" % (v, x.get("name") or "")
                                        for v, x in s.get("vlans", {}).items()))),
                ("Trunks", esc(", ".join(trunks))),
                ("gPTP", "★ Grandmaster" if s.get("gptp_grandmaster") else "")]
        html = self._kv(rows) + "<p><a href='switch:%s'>All ports and VLANs…</a></p>" % esc(
            hub_id) + "<h4>Ports in use</h4><table cellspacing=0>"
        on_port = {}
        for d in self.model["devices"]:
            for a in d["attachments"]:
                if a["switch"] == hub_id:
                    on_port.setdefault(str(a["if"]), []).append(d["name"])
        names = {x["id"]: x["name"] for x in self.model["switches"]}
        for link in self.model["links"]:
            for end, other in ((link["a"], link["b"]), (link["b"], link["a"])):
                if end["switch"] == hub_id:
                    on_port.setdefault(str(end["if"]), []).insert(
                        0, "↔ " + names.get(other["switch"], other["switch"]))
        for port in sorted(on_port, key=lambda p: int(p) if p.isdigit() else 10 ** 9):
            info = s["ports"].get(port, {})
            speed = "down" if info.get("up") is False else L.speed_text(info.get("speed"))
            if info.get("in_errors"):
                speed += " <span style='color:%s'>%d err</span>" % (
                    theme.STATUS["error"], info["in_errors"])
            vlan = _vlan_text({"vlan": topology.native_vlan(info), "mode": info.get("mode"),
                               "tagged": info.get("tagged") or []})
            html += ("<tr><td style='padding:1px 10px 1px 0'>%s</td><td style='padding-right:"
                     "10px'>%s</td><td style='padding-right:10px'>%s</td><td>%s</td></tr>"
                     % (esc(info.get("name") or port), speed, esc(vlan),
                        esc(", ".join(on_port[port]))))
        return s["name"], html + "</table>"

    def _flow_html(self, f):
        """Details for flow `f`, as HTML: its transport, status and channels."""
        rows = [("Transport", esc((f["transport"] or "—").replace("avb", "AVB"))),
                ("Status", esc(f["severity"]))]
        html = self._kv(rows) + "<h4>Channels</h4><table cellspacing=0>"
        for c in f["channels"]:
            html += ("<tr><td style='padding:1px 10px 1px 0'>%s</td><td style='padding-right:"
                     "10px'>→ %s</td><td>%s</td></tr>" % (esc(c["tx"]), esc(c["rx"]),
                                                          esc(c["status"])))
        return html + "</table>"

    # --- actions --------------------------------------------------------------------------

    def flash(self):
        """Flash the selected device's front panel (identify), so you can find it in the rack."""
        if not self.selected or self.selected[0] != "device" or not self.engine:
            return
        device_id = self.selected[1]
        if self.offline_mode:
            self.details.show_note("Working offline: go back online to flash devices.")
            return
        self.details.show_note("Sending…")

        def work():
            """On a background thread: send the identify, then report back through flashDone."""
            try:
                message = self.engine.identify(device_id)
            except Exception as err:  # network errors, a helper that has gone
                message = str(err)
            self.flashDone.emit(message)

        threading.Thread(target=work, daemon=True).start()

    # --- Settings ---------------------------------------------------------------------------

    def _load_prefs(self):
        """Settings' own values (settingsdialog.PREFS), as kept, over their defaults. Some were
        kept under older names before Settings had them all."""
        prefs = dict(settingsdialog.PREFS)
        older = {"dark": "dark", "vibrant": "vibrant", "colorblind": "colorblind",
                 "audio_only": "audio_only", "link_labels": "show_labels",
                 "network_view": "network_view", "workspace": "workspace"}
        for key, default in settingsdialog.PREFS.items():
            name = older.get(key, "pref_" + key)
            value = self.settings.value(name)
            if value is None:
                continue
            if isinstance(default, bool):
                prefs[key] = value in (True, "true", "1", 1)
            elif isinstance(default, int):
                try:
                    prefs[key] = int(value)
                except (TypeError, ValueError):
                    pass
            else:
                prefs[key] = str(value)
        # Before Beta had a box per feature, one "Allow changes to devices" covered them all.
        if self.settings.value("pref_beta_routing") is None and \
                self.settings.value("pref_allow_changes") in (True, "true", "1", 1):
            prefs["beta_routing"] = prefs["beta_bridge"] = True
        return prefs

    def apply_prefs(self, values, initial=False):
        """Settings' values into effect (and kept)."""
        old = dict(self.prefs)
        self.prefs.update(values)
        p = self.prefs
        for key in ("startup", "auto_rescan", "card_width", "text_size", "blink", "tooltip_delay",
                    "track_offline", "log_limit", "show_notes", "beta", "beta_routing",
                    "beta_bridge", "confirm_changes"):
            self.settings.setValue("pref_" + key, p[key])
        app = QApplication.instance()
        L.set_card_width(p["card_width"])
        # Text size: the app's font, from the size it started with.
        if not hasattr(MainWindow, "_base_font_size"):
            MainWindow._base_font_size = app.font().pointSizeF()
        font = app.font()
        font.setPointSizeF(MainWindow._base_font_size * settingsdialog.text_scale(
            p["text_size"]))
        app.setFont(font)
        CalmStyle.wake_ms = settingsdialog.tooltip_ms(p["tooltip_delay"])
        Blinker.shared().set_enabled(bool(p["blink"]))
        eventlog.LIMIT = int(p["log_limit"])
        self.auto_timer.stop()
        if int(p["auto_rescan"]) > 0:
            self.auto_timer.start(int(p["auto_rescan"]) * 1000)
        if not p["track_offline"] and self.offline:
            self.dismiss_offline()
        self.act_bridge.setVisible(self.beta_on("bridge"))  # beta features, each its own
        self.act_cable.setVisible(bool(p["beta"]))
        if self.model and old.get("beta") != p["beta"]:
            self._apply_overlays()  # cable lengths come and go with Beta
        if self.bridge_window is not None:
            if not self.beta_on("bridge"):
                self.bridge_window.close()
            self.bridge_window.set_network(self.model, self.beta_on("bridge"))
        if initial:
            return
        # The ones the menus also have: through their actions, so menus and Settings agree.
        self.act_dark.setChecked(bool(p["dark"]))
        self.act_vibrant.setChecked(bool(p["vibrant"]))
        if bool(p["colorblind"]) != self.colorblind:
            self.set_colorblind(bool(p["colorblind"]))
        self.act_labels.setChecked(bool(p["link_labels"]))
        if self.act_audio.isChecked() != bool(p["audio_only"]):
            self.act_audio.setChecked(bool(p["audio_only"]))
            self._audio_only()
        if p["network_view"] in self.net_actions:
            self.net_actions[p["network_view"]].setChecked(True)
        if p["workspace"] != self.settings.value("workspace", "Default"):
            self.use_workspace(p["workspace"])
        if old.get("card_width") != p["card_width"] and self.model:
            self._redraw()
        if self.model and (old.get("show_notes") != p["show_notes"] or
                           old.get("text_size") != p["text_size"]):
            self._fill_issues()
            self._fill_devices()
        was = bool(old.get("beta") and old.get("beta_routing"))
        if was != self.changes_allowed():
            self.log_page.add([eventlog.entry(
                "warning" if self.changes_allowed() else "info", "Settings",
                "Routing changes on the network allowed (beta)" if self.changes_allowed()
                else "Routing changes off: the app only reads the network's routing")])
            self._save_event_log()

    def prefs_now(self):
        """Settings' values as they are now (the menus can change some of them)."""
        p = dict(self.prefs)
        p.update(dark=self.dark, vibrant=self.vibrant, colorblind=self.colorblind,
                 link_labels=self.act_labels.isChecked(), audio_only=self.act_audio.isChecked(),
                 network_view=self.network_view,
                 workspace=self.settings.value("workspace", "Default"))
        return p

    def edit_settings(self, page="General"):
        """Open Settings on `page`; on OK, apply them and scan again if the scan settings
        changed."""
        dialog = SettingsDialog(dict(self.options, **self.prefs_now()), self, page,
                                list(WORKSPACES))
        if dialog.exec() != QDialog.Accepted:
            return
        self.apply_prefs(dialog.values())
        chosen = dialog.options()
        if not self.prefs.get("beta"):
            chosen["cable_test"] = "off"  # it writes to the switches
        if all(self.options.get(k) == v for k, v in chosen.items()):
            return  # nothing about the scan changed: no need to scan again
        self.options.update(chosen)
        self.options["demo"] = False
        self.options["load"] = None
        saved = {k: v for k, v in self.options.items() if k not in ("demo", "load")}
        self.settings.setValue("options", json.dumps(saved))
        self.log_page.add([eventlog.entry("info", "Settings", "Scan settings changed")])
        self._save_event_log()
        self.iface_box.clear()  # show the card chosen there
        self._refresh_interfaces()
        if not self.offline_mode:
            self.rescan()

    def _auto_rescan(self):
        """Settings → Rescan automatically: scan again if nothing else is going on."""
        if self.engine and not self.offline_mode and not self.scanning and not self.source:
            self.rescan()

    # --- changing devices (Settings > Beta) -------------------------------------------------

    def show_bridge(self):
        """The built-in Dante ↔ Milan bridge (Settings → Beta)."""
        if not self.beta_on("bridge"):
            return
        if self.bridge_window is None:
            self.bridge_window = bridgewindow.BridgeWindow(self)
            self.bridge_window.changed.connect(
                lambda config: self.settings.setValue("bridge_config", json.dumps(config)))
            try:
                config = json.loads(self.settings.value("bridge_config", "") or "null")
            except ValueError:
                config = None
            if not config:  # new: at the Dante devices' sample rate
                rates = [d.get("sample_rate") for d in (self.model or {}).get("devices", [])
                         if d.get("dante") and d.get("sample_rate") in (48000, 96000)]
                config = {"rate": max(set(rates), key=rates.count)} if rates else {}
            self.bridge_window.show_config(config)
        me = next((d for d in (self.model or {}).get("devices", []) if d["kind"] == "self"), {})
        self.bridge_window.set_network(self.model, self.beta_on("bridge"), {
            "ip": _main_ip(me) if me else None,
            "mac": (me.get("macs") or [None])[0] if me else None})
        self.bridge_window.show()
        self.bridge_window.raise_()
        self.bridge_window.activateWindow()

    def beta_on(self, feature):
        """Whether a Beta feature is on: Settings → Beta, and that feature's own box there
        ("routing": changing routing on the network; "bridge"; "cable": cable tests)."""
        if not self.prefs.get("beta"):
            return False
        if feature == "cable":
            return (self.options or {}).get("cable_test", "off") != "off"
        return bool(self.prefs.get("beta_" + feature))

    def changes_allowed(self):
        """Whether the app may change routing on the network (Settings → Beta → Change routing
        on the network). Flashing a device's lights is always allowed: it changes nothing."""
        return self.beta_on("routing")

    def _may_change(self, what):
        """True if `what` may be sent to the network now; if not, say why (once, with a way
        to Settings) and log it."""
        if not self.changes_allowed():
            self.mode_label.setText("%s: routing changes are off (Settings → Beta)" % what)
            self.log_page.add([eventlog.entry("info", "Settings", "Not sent (routing changes "
                                              "are off): %s" % what)])
            self._save_event_log()
            if not getattr(self, "_told_locked", False):
                self._told_locked = True
                box = QMessageBox(QMessageBox.Information, APP_NAME,
                                  "Routing changes are off.\n\n%s would change a device "
                                  "on the network. Turn on Settings → Beta → Change routing "
                                  "on the network to do it, or work offline to change a "
                                  "design instead." % what, QMessageBox.Close, self)
                open_settings = box.addButton("Open Beta Settings", QMessageBox.AcceptRole)
                box.exec()
                if box.clickedButton() is open_settings:
                    self.edit_settings("Beta")
            return False
        if self.prefs.get("confirm_changes"):
            return QMessageBox.question(self, APP_NAME, "%s?" % what,
                                        QMessageBox.Yes | QMessageBox.Cancel,
                                        QMessageBox.Yes) == QMessageBox.Yes
        return True

    def open_map(self):
        """File → Open Map: pick a saved map and show it."""
        path, _ = QFileDialog.getOpenFileName(self, "Open Map", "", "Network maps (*.json)")
        if path:
            self.show_file(path)

    def show_file(self, path):
        """Show the map saved at `path` (offline: changes go to the map), and add it to Open
        Recent."""
        try:
            with open(path) as f:
                model = json.load(f)
            if "devices" not in model or "issues" not in model:
                model = topology.build(model)
        except (OSError, ValueError, KeyError) as err:
            QMessageBox.warning(self, APP_NAME, "Couldn't open %s:\n%s" % (path, err))
            return
        self.source = path
        self.saved_path = path
        self._go_offline_quietly()  # a saved map is changed offline
        self._add_recent(path)
        self.first_fit = True
        self.log_last = None  # a saved map: the next scan's log starts afresh
        self.set_model(model)
        self.scan_label.setText("%s  ·  %s" % (os.path.basename(path), self._summary(model)))
        self.busy.hide()

    def save_map(self, ask=False):
        """Save the map: to the file it came from or was last saved to (Save), or a new one
        (Save As, or the first time)."""
        if not self.model:
            return
        path = self.saved_path if not ask else None
        if not path:
            name = self.saved_path or "network-map-%s.json" % time.strftime(
                "%Y-%m-%d-%H%M", time.localtime(self.model.get("generated") or time.time()))
            path, _ = QFileDialog.getSaveFileName(self, "Save Map As" if ask else "Save Map",
                                                  name, "Network maps (*.json)")
        if path:
            with open(path, "w") as f:
                json.dump(self.model, f, indent=1)
            self.saved_path = path
            self._add_recent(path)

    # --- recent maps, edit commands, window ----------------------------------------------

    # --- workspaces (the Workspace menu) -----------------------------------------------------

    def saved_workspaces(self):
        """{name: workspace}: the workspaces you've saved."""
        try:
            return json.loads(self.settings.value("workspaces") or "{}")
        except (TypeError, ValueError):
            return {}

    def _fill_workspaces(self):
        """Fill the Workspace menu: the built-in ones, yours, and save / delete / reset."""
        menu = self.workspace_menu
        menu.clear()
        current = self.settings.value("workspace", "Default")
        saved = self.saved_workspaces()
        for name in list(WORKSPACES) + ([None] if saved else []) + sorted(saved):
            if name is None:
                menu.addSeparator()
                continue
            act = menu.addAction(name, lambda n=name: self.use_workspace(n))
            act.setCheckable(True)
            act.setChecked(name == current)
        menu.addSeparator()
        menu.addAction("Save Workspace…", self.save_workspace)
        if saved:
            delete = menu.addMenu("Delete Workspace")
            for name in sorted(saved):
                delete.addAction(name, lambda n=name: self.delete_workspace(n))
        menu.addAction("Reset to Default", lambda: self.use_workspace("Default"))
        menu.addSeparator()
        menu.addAction("Workspace Settings…", lambda: self.edit_settings("Workspace"))

    def workspace_now(self):
        """What a saved workspace keeps: the panels and their sizes, the page, the network
        shown and the filters."""
        import base64
        return {"state": base64.b64encode(bytes(self.saveState(STATE_VERSION))).decode(),
                "status": self.status_dock.isVisible(),
                "details": not self.details_user_hidden,
                "page": PAGES[self.tabs.currentIndex()], "network": self.network_view,
                "audio_only": self.act_audio.isChecked(),
                "labels": self.act_labels.isChecked()}

    def save_workspace(self):
        """Ask for a name and save the window as it is as a workspace. True if saved."""
        name, ok = QInputDialog.getText(self, "Save Workspace", "Name this workspace:",
                                        QLineEdit.Normal, "")
        name = name.strip()
        if not ok or not name:
            return
        if name in WORKSPACES:
            QMessageBox.information(self, APP_NAME, "“%s” is a built-in workspace: choose "
                                    "another name." % name)
            return
        saved = self.saved_workspaces()
        saved[name] = self.workspace_now()
        self.settings.setValue("workspaces", json.dumps(saved))
        self.settings.setValue("workspace", name)
        return True

    def delete_workspace(self, name):
        """Forget the saved workspace `name`."""
        saved = self.saved_workspaces()
        saved.pop(name, None)
        self.settings.setValue("workspaces", json.dumps(saved))
        if self.settings.value("workspace") == name:
            self.settings.setValue("workspace", "Default")

    def use_workspace(self, name):
        """Put the window as workspace `name` has it: panels, page, network and filters."""
        import base64
        space = WORKSPACES.get(name) or self.saved_workspaces().get(name)
        if not space:
            return
        if space.get("state"):
            try:
                self.restoreState(base64.b64decode(space["state"]), STATE_VERSION)
            except (ValueError, TypeError):
                pass
        self.status_dock.setVisible(space.get("status", True))
        self.details_dock.setVisible(space.get("details", True))
        self._details_by_user(space.get("details", True))
        for dock in (self.status_dock, self.details_dock):
            dock.setFloating(False)
        page = space.get("page", 0)  # a page's name (older workspaces: its number)
        old_pages = ("Network", "Devices", "Flows", "Switches", "Log")
        if isinstance(page, int):
            page = old_pages[page] if 0 <= page < len(old_pages) else "Network"
        self.tabs.setCurrentIndex(PAGES.index(page) if page in PAGES else 0)
        if "network" in space and space["network"] != self.network_view:
            self.show_network(space["network"])
        if "audio_only" in space and space["audio_only"] != self.act_audio.isChecked():
            self.act_audio.setChecked(space["audio_only"])
            self._audio_only()
        if "labels" in space and space["labels"] != self.act_labels.isChecked():
            self.act_labels.setChecked(space["labels"])
            self._redraw()
        self.settings.setValue("workspace", name)

    def _add_recent(self, path):
        """Put `path` first in Open Recent (ten at most)."""
        recent = [p for p in self._recent() if p != path]
        self.settings.setValue("recent", json.dumps([path] + recent[:9]))

    def _recent(self):
        """The paths in Open Recent, newest first."""
        try:
            return [p for p in json.loads(self.settings.value("recent") or "[]")
                    if isinstance(p, str)]
        except (TypeError, ValueError):
            return []

    def _fill_recent(self):
        """Fill File → Open Recent (the maps still there) as it opens."""
        self.recent_menu.clear()
        recent = [p for p in self._recent() if os.path.exists(p)]
        for path in recent:
            self.recent_menu.addAction(os.path.basename(path),
                                       lambda p=path: self.show_file(p)).setToolTip(path)
        if recent:
            self.recent_menu.addSeparator()
        clear = self.recent_menu.addAction("Clear Menu",
                                           lambda: self.settings.setValue("recent", "[]"))
        clear.setEnabled(bool(recent))

    def _edit(self, command):
        """Undo, Cut, Copy, … on whatever has the keyboard: a text box does it itself. Copy
        with a device selected and no text box: the device's name, IPs and MACs."""
        widget = QApplication.focusWidget()
        if widget is not None and hasattr(widget, command) and \
                not isinstance(widget, (QTableView, mapview.MapView)):
            getattr(widget, command)()
        elif command == "copy" and isinstance(widget, QTableView) and \
                widget.currentIndex().isValid():
            row = widget.currentIndex().row()
            model = widget.model()
            self._copy("\t".join(str(model.index(row, c).data() or "")
                                 for c in range(model.columnCount())))
        elif command == "copy" and self.selected and self.selected[0] == "device":
            d = self._device(self.selected[1])
            if d:
                self._copy("\t".join([d["name"], ", ".join(d.get("ips") or []),
                                      ", ".join(d.get("macs") or [])]))

    def _find_again(self, step):
        """Edit → Find Next / Previous: the next match (`step` 1) or the one before (-1)."""
        if not self.find_matches:
            self.find()
        else:
            self._find_step(step)

    def _toggle_full_screen(self):
        """View → Enter / Exit Full Screen."""
        if self.isFullScreen():
            self.showNormal()
        else:
            self.showFullScreen()

    def changeEvent(self, event):
        """Keep the Full Screen menu item's wording in step with the window."""
        if event.type() == QEvent.WindowStateChange and hasattr(self, "act_full"):
            self.act_full.setText("Exit Full Screen" if self.isFullScreen() else
                                  "Enter Full Screen")
        super().changeEvent(event)

    def _zoom_window(self):
        """Window → Zoom: maximise the window, or put it back."""
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()

    def show_shortcuts(self):
        """Help → Keyboard Shortcuts: every action's shortcut, in a message box."""
        mac = sys.platform == "darwin"
        rows = []
        for act in self.findChildren(QAction):
            keys = act.shortcut().toString(QKeySequence.NativeText)
            if keys and act.text():
                rows.append((act.text().replace("&", ""), keys))
        rows.sort()
        html = "<table cellspacing=6>%s</table>" % "".join(
            "<tr><td>%s</td><td><b>%s</b></td></tr>" % (esc(t), esc(k)) for t, k in rows)
        html += "<p>Zoom: pinch, or %s + scroll. Move around: drag or scroll.</p>" % (
            "⌘" if mac else "Ctrl")
        QMessageBox.information(self, "Keyboard Shortcuts", html)

    def export_table(self, name=None):
        """Export a table (or, name None, every table as a workbook): Excel or CSV."""
        if not self.model:
            return
        stamp = time.strftime("%Y-%m-%d", time.localtime(self.model.get("generated")
                                                         or time.time()))
        base = (name or "network").lower().replace(" ", "-")
        filters = "Excel workbooks (*.xlsx)" if name is None else \
            "Excel workbooks (*.xlsx);;CSV files (*.csv)"
        path, chosen = QFileDialog.getSaveFileName(
            self, "Export %s" % (EXPORT_TITLES[name].rstrip("…") if name else "Everything"),
            "%s-%s.xlsx" % (base, stamp), filters)
        if not path:
            return
        self.write_export(path, name, csv_chosen="CSV" in (chosen or ""))

    def write_export(self, path, name=None, csv_chosen=False):
        """Write an export to `path`: a CSV of one table if `path` ends .csv (or CSV was
        chosen), else an Excel workbook."""
        if name is None:
            sheets = exports.all_tables(self.model)
        else:
            sheets = [(name, exports.table(self.model, name))]
        as_csv = name is not None and (path.lower().endswith(".csv") or csv_chosen)
        if as_csv and not path.lower().endswith(".csv"):
            path = os.path.splitext(path)[0] + ".csv"
        elif not as_csv and not path.lower().endswith(".xlsx"):
            path = os.path.splitext(path)[0] + ".xlsx"
        try:
            if as_csv:
                with open(path, "w", newline="", encoding="utf-8-sig") as f:  # Excel-friendly
                    f.write(exports.to_csv(*sheets[0][1]))
            else:
                with open(path, "wb") as f:
                    f.write(exports.to_xlsx(sheets))
        except OSError as err:
            QMessageBox.warning(self, APP_NAME, "Couldn't save %s:\n%s" % (path, err))
            return None
        rows = sum(len(t[1]) for _, t in sheets)
        message = "Exported %s (%d rows) to %s" % (name or "everything", rows,
                                                   os.path.basename(path))
        self.mode_label.setText(message)
        self.log_page.add([eventlog.entry("info", "Export", message)])
        self._save_event_log()
        return path

    def export_report(self):
        """File → Export → Network Report: ask where, then write the PDF."""
        if not self.model:
            return
        stamp = time.strftime("%Y-%m-%d", time.localtime(self.model.get("generated")
                                                         or time.time()))
        path, _ = QFileDialog.getSaveFileName(self, "Export Network Report",
                                              "network-report-%s.pdf" % stamp,
                                              "PDF documents (*.pdf)")
        if path:
            self.write_report(path)

    def write_report(self, path):
        """File → Export → Network Report: the network on a few A4 pages, as a PDF."""
        from PySide6.QtCore import QMarginsF, QSizeF
        from PySide6.QtGui import QPageLayout, QPageSize, QPdfWriter, QTextDocument
        if not path.lower().endswith(".pdf"):
            path += ".pdf"
        picture = render_scene(self.view.map)
        if picture.width() > 2400:  # sharp on paper, not huge
            picture = picture.scaledToWidth(2400, Qt.SmoothTransformation)
        writer = QPdfWriter(path)
        writer.setPageLayout(QPageLayout(QPageSize(QPageSize.A4), QPageLayout.Landscape,
                                         QMarginsF(12, 12, 12, 12), QPageLayout.Millimeter))
        writer.setResolution(96)
        writer.setTitle("Network Report")
        writer.setCreator(APP_NAME)
        doc = QTextDocument()
        doc.addResource(QTextDocument.ImageResource, QUrl("map.png"), picture)
        page = writer.pageLayout().paintRectPixels(writer.resolution())
        doc.setPageSize(QSizeF(page.width(), page.height()))
        width = int(page.width() - 20)
        if picture.width():  # the picture on the first page, under the summary
            width = int(min(width, (page.height() - 250) * picture.width() / picture.height()))
        title = "Network Report%s" % (" — %s" % self.source if self.source else "")
        doc.setHtml(report.html(self.model, title, issues=self._report_issues()).replace(
            "width='1000'", "width='%d'" % width))
        doc.print_(writer)
        del writer  # finishes the file
        if not os.path.exists(path):
            QMessageBox.warning(self, APP_NAME, "Couldn't save %s" % path)
            return None
        message = "Exported the network report to %s" % os.path.basename(path)
        self.mode_label.setText(message)
        self.log_page.add([eventlog.entry("info", "Export", message)])
        self._save_event_log()
        return path

    def _report_issues(self):
        """The problems as the Errors list has them now (live ones too)."""
        return list(self.model.get("issues") or [])

    def export_picture(self):
        """File → Export → Picture of the Map: the whole map as a PNG."""
        if not self.model:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Export Picture", "network-map.png",
                                              "PNG pictures (*.png)")
        if path:
            render_scene(self.view.map).save(path)

    def show_errors(self):
        """The Errors window: every problem in full, beside the map; it follows each scan."""
        if self.errors_window is None:
            self.errors_window = errorswindow.ErrorsWindow(self)
            self.errors_window.activated.connect(self._issue_clicked)
            self.errors_window.showInLog.connect(self.errors_in_log)
        self.errors_window.show_model(self._with_offline(self.model))
        self.errors_window.show()
        self.errors_window.raise_()
        self.errors_window.activateWindow()

    def errors_in_log(self):
        """The Log, showing errors and warnings only."""
        self.tabs.setCurrentWidget(self.log_page)
        self.log_page.show_box.setCurrentIndex(1)

    def show_log(self):
        """Scan → Scan Log: the scanner's own log of the last scan, in a window."""
        dialog = QDialog(self)
        dialog.setWindowTitle("Scan Log")
        dialog.resize(700, 480)
        text = QPlainTextEdit("\n".join(getattr(self, "log", [])))
        text.setReadOnly(True)
        QVBoxLayout(dialog).addWidget(text)
        dialog.exec()

    def about(self):
        """Help → About: the app's name and version."""
        QMessageBox.about(self, APP_NAME, "<b>%s %s</b><p>Maps Dante, AVB and Milan networks: "
                          "switches, devices, clocks and audio flows.</p>"
                          % (APP_NAME, __version__))

    def closeEvent(self, event):
        """Stop the background watchers, remember the window's layout, close the scanner."""
        self.pinger.stop()
        self.wan.stop()
        self.settings.setValue("geometry", self.saveGeometry())
        self.settings.setValue("windowState", self.saveState(STATE_VERSION))
        if self.engine:
            self.engine.close()
        super().closeEvent(event)


class CalmStyle(QProxyStyle):
    """Fusion, with tooltips that wait until you rest on something (1.5 s, not Qt's 0.7 s):
    still there when you want them, not popping up over the page as the pointer passes."""

    wake_ms = 1500  # Settings > Appearance > Show tooltips; -1: never

    def styleHint(self, hint, option=None, widget=None, data=None):
        """The tooltip delays (from Settings); everything else as Fusion has it."""
        if hint == QStyle.SH_ToolTip_WakeUpDelay:
            return CalmStyle.wake_ms if CalmStyle.wake_ms >= 0 else 10 ** 8
        if hint == QStyle.SH_ToolTip_FallAsleepDelay:
            return 600
        return super().styleHint(hint, option, widget, data)


def render_scene(scene, scale=1.0):
    """The whole of a graphics scene (the map) as a picture, `scale` times its size.
    Returns a QImage."""
    rect = scene.sceneRect()
    image = QImage(max(1, int(rect.width() * scale)), max(1, int(rect.height() * scale)),
                   QImage.Format_ARGB32)
    image.fill(scene.backgroundBrush().color())
    p = QPainter(image)
    p.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
    scene.render(p)
    p.end()
    return image


def _start_engine(window, options):
    """Pick the scanner. On a Mac, Milan / AVB needs the packet filter devices: if you can open
    them already (set up once by this app, or by Wireshark), everything is scanned as you, no
    password; if not, the app offers that one-time setup (once: "Not Now" is remembered, and
    Scan → Set Up Milan / AVB Access does it later)."""
    if options.get("demo") or options.get("load"):
        window.set_engine(engine.LocalEngine(), "Demo network" if options.get("demo")
                          else "Saved map")
        return
    if sys.platform == "darwin" and os.geteuid() != 0:
        if engine.bpf_ready():
            window.set_engine(engine.LocalEngine(), "Full scan (AVB / Milan included)")
            return
        if window.settings.value("avb_setup") != "declined":
            QTimer.singleShot(300, window.offer_avb_setup)
            return
        window.set_engine(engine.LocalEngine(), "No AVB / Milan: Scan → Set Up Milan / AVB "
                                                "Access")
        return
    admin = (os.geteuid() == 0) if hasattr(os, "geteuid") else True
    window.set_engine(engine.LocalEngine(), "Full scan" if admin else
                      "Not running as root: no AVB / Milan or clock leader")


def run(options, selftest=None):
    """Start the app: show the main window and its scanner and run until it closes. With
    `selftest`, run the GUI self-test instead. Returns the exit code."""
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setApplicationName(APP_NAME)
    app.setOrganizationName("NetworkMapper")
    app.setStyle(CalmStyle("Fusion"))
    if selftest:
        from . import selftest as st
        return st.run(app, options, selftest)
    window = MainWindow(options)
    window.show()
    _start_engine(window, options)
    return app.exec()
