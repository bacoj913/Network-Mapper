"""The app's main window.

    Network      the map: switches with their devices, and the links between them
    Devices      every device in a sortable, searchable table
    Flows        every audio flow (Dante subscriptions and AVB stream bindings), as a grid
    Connections  talkers on the left, listeners on the right, a line for each connection
    Clock        PTP leaders and gPTP grandmasters, their followers, sample rates and lock
    Config       the selected device's configuration: a managed switch's ports (VLANs tagged /
                 untagged, trunks, LAGs, PoE) and VLANs; an intercom system's beltpacks,
                 channels and ports; a Dante device's settings
    Log          errors and events, from scan to scan

On the left, the sidebar lists errors, groups, devices and switches; on the right, the Details
panel shows the selected device, switch or flow, with Flash Front Panel. The scanner runs in
the background (engine.py).
"""

import copy
import functools
import html
import json
import os
import re
import sys
import threading
import time

from PySide6.QtCore import (QEvent, QSettings, QSize, QSortFilterProxyModel, Qt,
                            QTimer, QUrl, Signal)
from PySide6.QtGui import (QAction, QActionGroup, QBrush, QColor, QDesktopServices, QIcon,
                           QImage, QKeySequence, QPainter, QStandardItem,
                           QStandardItemModel)
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QButtonGroup, QComboBox,
                               QDialog, QDockWidget, QFileDialog, QFrame, QGridLayout,
                               QHBoxLayout, QInputDialog, QLabel, QLayout, QLineEdit,
                               QMainWindow, QMenu, QMenuBar, QMessageBox, QPlainTextEdit,
                               QProgressBar, QProxyStyle,
                               QPushButton, QSizePolicy, QStyle, QTabWidget, QTableView,
                               QTextBrowser, QToolBar, QToolButton, QVBoxLayout, QWidget)

from .. import (__version__, bugreport, colorcode, comms, company, engine, errorcounts,
                eventlog, exports, intercomedit,
                layout as L, logins, netif, nettools, offline, pinger, profilelock, report, roles,
                resolve, routes, statehistory, topology, trunk, unica, units, wan)
from . import (bridgewindow, clockpage, connections, console, errorswindow, gcguard, icons,
               logpage, mapview, keydialog, impedanceview, offlinedialogs, resolvewindow, routing,
               settingsdialog, sidebar, switches, theme, tablefit, toolswindow, trunkwindow)
from .switches import OWN_COLOR_ROLE, paint_vlan
from .settingsdialog import SettingsDialog
from .widgets import (Blinker, NewDevices, RowFlash, empty_model, install_keyboard_focus,
                      issue_lines, table_text)

APP_NAME = "Network Mapper"
# The pages, in the order of the toolbar's segmented control (and Ctrl/⌘+1 to 8). These names
# are also keys (workspaces, the search field's placeholders): change them everywhere at once.
PAGES = ("Network", "Monitoring", "Config", "Devices", "Flows", "Connections", "Clock",
         "Log")
# (saved workspaces and settings use the old names)
RENAMED_PAGES = {"Switches": "Config", "Wireless": "Monitoring"}
# The search field's placeholder on each page: on the map it finds, in a table it filters.
PLACEHOLDERS = {"Network": "Find a device", "Devices": "Filter devices", "Flows": "Filter flows",
                "Connections": "Filter devices", "Clock": "Filter devices",
                "Monitoring": "Find a device",
                "Config": "Find a device", "Log": "Filter the Log"}
HELP_URL = "https://github.com/bacoj913/Network-Mapper"
# A device's kind as shown to the user, in Title Case (the Type column, the sidebar's
# categories), when it has no role of its own.
KIND_NAMES = {"dante": "Dante", "amplifier": "Amplifier", "avb": "Milan / AVB", "other": "Other",
              "network": "Network Equipment", "group": "Group", "self": "This Computer"}


def _port_ips(model):
    """The addresses of the joined devices' ports (each pinged for its row on the map)."""
    return [(p.get("ips") or [None])[0] for d in model.get("devices") or ()
            for p in d.get("ports") or () if p.get("ips")]


def esc(text):
    """Text made safe for HTML (Details, tooltips): &, < and > are escaped; None gives ""."""
    return (str(text if text is not None else "").replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;"))


def _vlan_text(attachment):
    """A port's VLANs, in short form: "10" on an access port, "1 + 10,20 tagged" on a trunk."""
    if not attachment.get("mode"):
        return ""
    tagged = attachment.get("tagged") or []
    native = attachment.get("vlan")
    if not tagged:
        return str(native or "")
    text = switches.vlan_list(tagged) + " tagged"
    return "%s + %s" % (native, text) if native else text


def dot_icon(color, size=10):
    """A small round status light in `color` (also a shape, in color-blind mode), as an
    icon. It is a vector icon, drawn afresh at the size and on the screen where it is shown, so
    that it is also sharp on a Retina display. `size` is the light's size within its space."""
    def draw(p, rect):
        """The light, centered in `rect`."""
        across = min(rect.width(), rect.height(), size)
        p.setBrush(QColor(color))
        p.setPen(Qt.NoPen)
        theme.draw_mark(p, rect.center(), across / 2 - 1, color)
    # (Color-blind mode draws other shapes, so it has a separate icon.)
    return icons.vector_icon(("dot", str(color), size, theme.MODE["colorblind"]), draw)


INTERNET = "__internet"  # the Internet node's id on the map (View → Internet)


def _main_ip(device):
    """The address to show for a device: its primary network address (all of its addresses
    appear in the tooltip and in the Details panel)."""
    ips = device.get("ips") or []
    primary = [ip for ip in ips if not ip.startswith("172.31.")]  # Dante's secondary range
    return (primary or ips or [""])[0]


def _media_clock(device):
    """A Milan / AVB device's media clock: "Locked" or "Unlocked", from its clock domain's
    counters (locked more often than unlocked means locked now), as Hive shows it; "" if
    unknown."""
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
                n -= 1  # finding its first grandmaster at power-up is not a change
            if n > 0:
                out.append((severity, "%s: %s" % (where, what.format(
                    n=n, times=eventlog.times(n)))))
    return out


class ElidedLabel(QLabel):
    """A one-line label that gives up its width when the window is narrow: its text is cut
    with "…" (the whole text in its tooltip) instead of pushing what is beside it off the
    window."""
    def __init__(self, text="", elide=Qt.ElideRight, parent=None):
        super().__init__(parent)
        self.full = ""
        self.elide = elide
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
        self.setText(text)

    def setText(self, text):
        self.full = text or ""
        self.updateGeometry()
        self._fit()

    def text(self):
        return self.full

    def sizeHint(self):
        return QSize(self.fontMetrics().horizontalAdvance(self.full) + 16,
                     super().sizeHint().height())

    def minimumSizeHint(self):
        return QSize(40, super().minimumSizeHint().height())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit()

    def _fit(self):
        room = self.contentsRect().width()
        shown = self.fontMetrics().elidedText(self.full, self.elide, max(room, 0))
        QLabel.setText(self, shown)
        self.setToolTip(self.full if shown != self.full else "")


def _map_addresses(model):
    """Every device address on a map (its histories are kept by address)."""
    out = set()
    for d in (model or {}).get("devices") or []:
        out.update(ip for ip in d.get("ips") or [] if ip)
        for key in ("ip",):
            if d.get(key):
                out.add(d[key])
        for extra in ("unica", "lacoustics"):
            if isinstance(d.get(extra), dict) and d[extra].get("ip"):
                out.add(d[extra]["ip"])
    return out


def saved_histories(model):
    """The map's devices' histories (Status, temperature, gain reduction, levels and
    readings), saved with it to show offline; "saved": the time they end."""
    devices = _map_addresses(model)
    at = statehistory.now()
    return {"saved": at, "state": statehistory.dump(at, devices),
            "meters": unica.save_histories(devices)}


def load_histories(histories):
    """A saved map's histories (saved_histories) back; the graphs end when it was saved."""
    if not isinstance(histories, dict) or \
            not isinstance(histories.get("saved"), (int, float)):
        statehistory.CLOCK[0] = None
        return
    statehistory.load(histories.get("state"), now=histories["saved"])
    unica.load_histories(histories.get("meters"))
    statehistory.CLOCK[0] = histories["saved"]


class DetailsPanel(QWidget):
    """The Details panel (right): the selected device, switch or flow, with a Flash Front
    Panel button for devices that support it, and a line for notes (ping results and the
    like)."""

    flashClicked = Signal()
    linkClicked = Signal(str)

    def __init__(self):
        """Lay out the title, the Flash button, the note line and the body."""
        super().__init__()
        # (its own background: else, on a Mac in Dark appearance, the dock's dark shows
        # behind the title in a light style)
        self.setAutoFillBackground(True)
        box = QVBoxLayout(self)
        box.setContentsMargins(10, 10, 10, 10)
        self.title = QLabel("No Selection")
        f = self.title.font()
        f.setPointSizeF(f.pointSizeF() * 1.3)
        f.setBold(True)
        self.title.setFont(f)
        self.title.setWordWrap(True)
        box.addWidget(self.title)
        self.flash = QPushButton("Flash Front Panel")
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
        """Show `title` and its details (HTML); the Flash button only if `flash` is True. The
        same item again (a rescan, a live update) keeps its scroll position and its note."""
        same = title == self.title.text()
        self.title.setText(title)
        self.flash.setVisible(flash)
        if same and html == getattr(self, "shown_html", None):
            return
        self.shown_html = html
        bar = self.body.verticalScrollBar()
        position = bar.value()
        self.body.setHtml(html)
        if same:
            bar.setValue(position)
        else:
            self.note.hide()

    def show_note(self, text):
        """Show a short note under the title (a ping's result, "Sending…")."""
        self.note.setText(text)
        self.note.show()


class DockTitle(QLabel):
    """A side panel's heading, understated like a Mac sidebar's: its title in capitals, with
    no buttons (the View menu shows and hides the panels)."""

    def __init__(self, dock):
        """Follow the panel's title, in capitals."""
        super().__init__(dock.windowTitle().upper())
        dock.windowTitleChanged.connect(lambda title: self.setText(title.upper()))


SORT_ROLE = Qt.UserRole + 5  # a table cell's sort key (natural order: 10.0.0.9 before .22)
# File → Export: each table's menu item.
EXPORT_TITLES = {"Routing": "Routing Table…", "Devices": "Devices…",
                 "Switch Ports": "Switch Ports…", "VLANs": "VLANs…", "Clocks": "Clocks…",
                 "Errors": "Errors…", "ConnectCAD Devices": "ConnectCAD Devices…",
                 "ConnectCAD Cables": "ConnectCAD Cables…"}
# The Devices table's columns: the most important at the left (Name and Status remain the
# first two), the network details after them.
DEVICE_COLUMNS = ["Name", "Status", "Type", "IP", "Switch", "Model", "Rate", "Clock",
                  "Channels", "Power", "Speed", "VLAN", "VLAN Label", "Secondary", "MAC"]
# Tooltips for the headers that need one (abbreviated or not self-evident).
DEVICE_COLUMN_TIPS = {
    "Status": "Red: error · Amber: warning",
    "Switch": "Switch and port",
    "Rate": "Sample rate (Hz)",
    "Clock": "PTP role · media clock",
    "Channels": "Transmit × receive channels",
    "Power": "Powersoft amplifier power state",
    "Speed": "Switch port link speed",
    "VLAN": "Native and tagged VLANs",
    "VLAN Label": "The native VLAN's label (Settings → Switches → VLANs)",
    "Secondary": "Switch port on the secondary network",
}
REREAD_DELAY = 1.5  # seconds: after a change to a device, before it is read again
POWER_CHECK_SECONDS = 15  # Turn On / Standby: how long to wait for the amplifier to change
KNOWN_NAMES = 2000  # the device names remembered by MAC, for devices found later unnamed
MAX_COLUMN = 180  # px: longer text is truncated, and shown in full in the cell's tooltip
# Narrower for Status and Type, so the key columns (Name to Switch) fit on a laptop screen beside
# the sidebar and Details, with macOS's wider font too.
COLUMN_CAPS = {"Status": 120, "Type": 120}
STATE_VERSION = 2  # of the saved window layout
# Built-in workspaces: the panels shown, and the page.
# The views: the toolbar's View pop-up menu and the Map menu (key: title, tooltip).
VIEWS = {"audio": ("Network View", "The ordinary map: every device on its switch port"),
         "audio_devices": ("Audio View", "Audio devices only: computers, printers, phones and "
                           "the like hidden (network equipment kept)"),
         "pa": ("PA View", "The map laid out as a PA seen from FOH, in the color code"),
         "comms": ("Comms View", "Intercom devices: Clear-Com / HME, RTS / Telex, Riedel, "
                   "Green-GO, Pliant")}
DOCK_WIDTHS = (260, 340)  # px: the sidebar and the Details panel, as first shown
WORKSPACES = {
    "Default": {"status": True, "details": True, "page": "Network"},
    "Map Only": {"status": False, "details": False, "page": "Network"},
    "Troubleshooting": {"status": True, "details": True, "page": "Devices"},
    "PA System": {"status": True, "details": True, "page": "Network", "pa_view": True,
                  "network": "both"},
}


natural_key = L.natural_key  # 10.0.0.9 before 10.0.0.22, Gi1/0/2 before Gi1/0/10


def device_text(device, switch_names):
    """Every text by which a device can be found, in lower case."""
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


# Settings → General → Start with default settings each time: what is kept at each start.
# Everything else (appearance, panels, overlays, filters, scan settings, the Log) returns to
# its default.
KEEP_AT_START = ("pref_start_default", "workspaces", "recent", "labels", "placements",
                 "map_moved", "groups", "bridge_config", "avb_setup", "naming_profile",
                 "naming_profile_key", "use_naming_profile", "amp_tapes", "color_code")
# The scan options that are logins and switch addresses rather than settings.
KEEP_OPTIONS = ("logins", "read_community", "write_community", "unica_user",
                "unica_password", "ccm_user", "ccm_password", "switches", "snmp_v3",
                "switch_login")


def start_from_defaults(settings):
    """Forget everything saved except logins, saved workspaces, labels, groups and the
    like."""
    try:
        options = json.loads(settings.value("options") or "{}")
    except (TypeError, ValueError):
        options = {}
    for key in settings.allKeys():
        if key not in KEEP_AT_START:
            settings.remove(key)
    kept = {k: v for k, v in options.items() if k in KEEP_OPTIONS} \
        if isinstance(options, dict) else {}
    if kept:
        settings.setValue("options", json.dumps(kept))


# The smallest window, and the narrowest the sidebar and the Details panel get (narrower,
# they are hidden, Details first, and come back when the window is wide enough again).
WINDOW_MIN = (600, 420)
PANEL_MIN = (170, 210)
MIDDLE_MIN = 240


class _ToolRow(QWidget):
    """The toolbar's row: icon buttons, the pages, search. The two sides are kept at the same
    width, so that the pages are centered, while there is room. In a narrow window the items
    that do not fit move into a » menu at the right end (search first); the row never makes
    the window wider."""

    sides = ()
    overflow = ()  # (widget, fill(menu)): the items that can move into the » menu, first first
    more = None  # the » button

    def minimumSizeHint(self):
        return QSize(self.sides[1].sizeHint().width() if self.sides else 200,
                     super().minimumSizeHint().height())

    def resizeEvent(self, event):
        if self.sides:
            self._fit(event.size().width())
        super().resizeEvent(event)

    def refit(self):
        """Measure the items again (a new stylesheet changes their widths)."""
        if self.sides:
            QTimer.singleShot(0, lambda: self._fit(self.width()))

    def showEvent(self, event):
        self.refit()
        super().showEvent(event)

    def _fit(self, width):
        left, pages, right = self.sides
        free = max(0, width - pages.sizeHint().width() - 36)  # (beside the pages)
        # Move items into the » menu only while the two sides together do not fit beside the
        # pages (a wide left side never hides the right side's items, room or not).
        hidden = []
        for widget, _fill in self.overflow:
            widget.show()
        self.more.hide()
        for widget, fill in self.overflow:
            if _natural(left) + _natural(right) <= free:
                break
            widget.hide()
            hidden.append(fill)
            self.more.show()
        self.hidden_items = hidden
        # The pages centered while each side fits in half the room; else as near as they fit.
        half = free // 2
        want = max(_natural(left), _natural(right))
        if want <= half:
            for side in (left, right):
                side.setMinimumWidth(want)
        else:
            for side in (left, right):
                side.setMinimumWidth(min(_natural(side), free))

    def fill_more(self, menu):
        menu.clear()
        for fill in self.hidden_items:
            fill(menu)


def _natural(widget):
    """The width a toolbar side needs for its shown items."""
    layout = widget.layout()
    width = layout.contentsMargins().left() + layout.contentsMargins().right()
    count = 0
    for i in range(layout.count()):
        item = layout.itemAt(i)
        if item.widget() is not None:
            if item.widget().isHidden():
                continue
            w = item.widget()
            hint = w.minimumSizeHint() if isinstance(w, QLineEdit) else w.sizeHint()
            width += max(hint.width(), w.minimumWidth())  # (a fixed-size button: its size)
            count += 1
        elif item.spacerItem() is not None:
            width += item.spacerItem().sizeHint().width()
    return width + max(0, count - 1) * layout.spacing()


class _Pages(QTabWidget):
    """The pages in the middle of the window. They give up space first: a page's own minimum
    size (a wide Log bar, a tall Config tab) never squeezes the side panels or makes the
    window taller; what does not fit is cut off."""

    def minimumSizeHint(self):
        return QSize(MIDDLE_MIN, 160)


def management_box(parent, m):
    """The warning that a wired card is not on the switch management network."""
    from PySide6.QtWidgets import QCheckBox
    card, address = m["cards"][0]
    box = QMessageBox(QMessageBox.Warning, "Switch Management Network",
                      "%s is not on the switch management network" % card,
                      QMessageBox.Ok, parent)
    box.setInformativeText(
        "%s has address %s. The switches (%s) are on %s%s.\n\nSwitches may not answer SNMP "
        "from %s, and the map then shows no switch ports. Give %s an address on %s, then "
        "rescan." % (card, address, ", ".join(m["switches"][:3]) +
                     (" and %d more" % (len(m["switches"]) - 3) if len(m["switches"]) > 3
                      else ""), m["network"],
                     ", reached only through %s" % m["via"] if m["via"] else "", card, card,
                     m["network"]))
    box.never = QCheckBox("Do not show this again", box)  # (kept: else it is deleted)
    box.setCheckBox(box.never)
    return box


class MainWindow(QMainWindow):
    """The app's main window: the pages (Network, Devices, Flows, …), the sidebar and the
    Details panel, the menus and toolbar, and the scanner behind them."""

    engineReady = Signal(object, str)
    interfacesFound = Signal(list)  # from the thread that lists the network cards
    flashDone = Signal(str)  # from the thread that sent the identify
    deviceSettingsDone = Signal(str, str)  # (severity, message), from a device change thread
    ampPowerRead = Signal(str, bool)  # (device id, in standby), read back after a change
    pingDone = Signal(str, str, bool)  # name, result, reached (from the ping's thread)
    toolDone = Signal(str, object, bool)  # title, result lines, ok (Network Tools' threads)
    routeDone = Signal(bool, str)  # from the thread that sent a routing change

    def __init__(self, options):
        """Load the saved settings and options (`options` from the command line take
        precedence), build the window, and start polling the scanner."""
        super().__init__()
        gcguard.install(QApplication.instance())  # (also for a window made without run())
        console.install(QApplication.instance())  # (Console: the CRT glass on the screens)
        self.settings = QSettings()  # the app's own (organization and name set in run())
        # Settings saved by earlier versions under their old names.
        for old, new in (("colour_code", "color_code"),):
            if self.settings.contains(old) and not self.settings.contains(new):
                self.settings.setValue(new, self.settings.value(old))
            self.settings.remove(old)
        if self.settings.value("pref_start_default") in (True, "true", "1", 1):
            start_from_defaults(self.settings)
        self.options = dict(engine.DEFAULTS)
        saved = self.settings.value("options")
        if saved:
            try:
                self.options.update(json.loads(saved))
            except (TypeError, ValueError):
                pass
        if self.settings.value("prune_default_on") is None:  # (on by default since 2026-11)
            self.options["prune_missing"] = True
            self.settings.setValue("prune_default_on", True)
            self.settings.setValue("options", json.dumps(
                {k: v for k, v in self.options.items() if k not in ("demo", "load")}))
        for key, value in options.items():
            if value not in (None, "", [], False) or key in ("demo", "load"):
                self.options[key] = value
        # A card saved from an earlier session that is not connected now (a USB adapter
        # unplugged, or renamed by macOS from en16 to en17): scan every card instead.
        self.card_not_found = None
        saved_card = self.options.get("interface")
        if saved_card and not options.get("interface") and not self.options.get("demo") and \
                not self.options.get("load") and not topology.pick_interfaces(saved_card):
            self.card_not_found = saved_card
            self.options["interface"] = ""
        self.dark = self.settings.value("dark", True, type=bool)
        self.prefs = self._load_prefs()
        eventlog.LIMIT = int(self.prefs["log_limit"])
        # Devices that went offline, listed in Errors until they return (from the last session
        # only with Settings → Errors & Log → Keep the Log and Errors when the app closes).
        try:
            self.offline = json.loads(self.settings.value("offline_devices", "{}") or "{}") \
                if self.prefs["keep_log"] else {}
        except ValueError:
            self.offline = {}
        self.colorblind = self.settings.value("colorblind", False, type=bool)
        self.vibrant = self.settings.value("vibrant", True, type=bool)
        theme.set_accent(str(self.settings.value("pref_accent", "orange")))
        theme.set_mode(self.dark, self.colorblind, self.vibrant,
                       str(self.settings.value("pref_ui_style", "flat")))
        self.engine = None
        self.model = self.raw_model = None
        self.generation = -1
        self.selected = None  # ("device"|"hub"|"flow", id)
        self.port_shown = None  # (switch id, ifIndex): a port clicked in Monitoring
        self.source = None  # the path of an opened map, while one is shown
        # Events heard between scans (the scanner keeps listening: see monitor.py), and the
        # live errors they cause: a device offline, until it is heard again.
        self.event_seq = 0
        self.live_issues = {}  # device id -> issue
        # Powersoft amps' problems from their Monitoring tiles' live health (fresher than the
        # 30-second health reads): device id -> {"problems": [(severity, text)], "read": time}
        self.amp_health = {}
        self.live_reported = {}  # device id -> "offline" / "online": the scan need not log it
        # Offline mode: changes apply to the map on screen (a design), not to the network.
        # Clear Log: each counter's value at that time (a switch port's input errors, its
        # discards); its error is shown again only if the count increases, with the times it
        # came back (errorcounts). Problems that still apply remain.
        self.counter_state = errorcounts.new_state()
        try:
            saved = json.loads(self.settings.value("counter_state", "") or "{}")
            if not saved:  # (an earlier version: the values at Clear Log only)
                saved = {"baseline": json.loads(
                    self.settings.value("counter_baseline", "{}") or "{}")}
            for part in self.counter_state:
                self.counter_state[part].update(saved.get(part) or {})
        except (ValueError, AttributeError):
            pass
        self.offline_mode = False
        self.design_dirty = False  # changed since going offline
        self.pending_design = None  # when going back online: the design, to compare with the scan
        # Routes kept from a design for devices not on the network yet (Keep), offered again
        # when a scan finds them; `waiting_ready`: those ready now.
        self.waiting_routes = self._load_waiting()
        self.waiting_ready = []
        self.saved_path = None  # where Save writes: the map last opened or saved
        self.first_fit = True
        self.setWindowTitle(APP_NAME)
        self.resize(1440, 900)
        self._build()
        self._click_off_everywhere()
        self._flash_new_devices()
        Blinker.shared().tick.connect(self._blink_rows)
        self.engineReady.connect(self._engine_ready)
        self.flashDone.connect(self._flash_done)
        self.deviceSettingsDone.connect(self.device_settings_logged)
        self.ampPowerRead.connect(self.amp_power_read)
        self.pingDone.connect(self._ping_done)
        self.toolDone.connect(self._tool_done)
        self.routeDone.connect(self._route_done)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.timer.start(300)  # (a device going offline is shown within about a second)
        self.offline_counts = None  # offline: (conflicts, changes) with the network
        self.offline_timer = QTimer(self)  # offline: compared with the network every 10 s
        self.offline_timer.timeout.connect(self._check_offline)
        self.offline_timer.start(10000)
        self.auto_timer = QTimer(self)  # Settings → General → Rescan automatically
        self.auto_timer.timeout.connect(self._auto_rescan)
        # Trunk Mode (Settings → Beta): VLAN addresses, applied in the background.
        self.trunk = trunkwindow.TrunkController(self)
        self.trunk.logged.connect(self._trunk_logged)
        self.trunk.finished.connect(self._trunk_finished)
        self.apply_prefs(self.prefs, initial=True)
        geometry = self.settings.value("geometry")
        if geometry is not None:
            self.restoreGeometry(geometry)
        state = self.settings.value("windowState")
        # The layout saved by this version (a panel closed in an older version stays shown),
        # otherwise the default.
        if state is None or not self.restoreState(state, STATE_VERSION):
            for dock in (self.status_dock, self.details_dock):
                dock.show()
        for dock in (self.status_dock, self.details_dock):
            dock.setFloating(False)
        QTimer.singleShot(0, self._remember_panels)  # the saved widths, once laid out

    # --- building the window ------------------------------------------------------------

    def _build(self):
        """Build the window's widgets: the pages, the sidebar and the Details panel, the menus
        and toolbar (through _actions) and the status bar."""
        self.colors = theme.colors(theme.is_dark())

        # -- Network: the map --
        self.view = mapview.MapView()
        self.view.deviceClicked.connect(lambda i: self.select("device", i))
        self.view.deviceAdded.connect(self.add_to_selection)
        self.view.deviceRange.connect(self.select_range)
        self.view.portsToggled.connect(self.toggle_ports)
        self.view.groupToggled.connect(self.toggle_group_rows)
        self.picked = []  # the devices selected together (Command-click), or empty
        self.view.hubClicked.connect(lambda i: self.select("hub", i))
        self.view.deviceOpened.connect(self.open_in_config)
        self.view.hubOpened.connect(self.open_in_config)
        self.view.backgroundClicked.connect(self._clicked_off)
        self.view.deviceMenu.connect(self._device_menu)
        self.view.hubMenu.connect(self._hub_menu)
        self.view.backgroundMenu.connect(self._background_menu)
        self.view.deviceDropped.connect(self._device_dropped)
        self.view.hubMoved.connect(self._hub_moved)
        self._redraw_waiting = None  # a redraw held back during a drag on the map
        self.view.dragEnded.connect(lambda: self._redraw_waiting and self._redraw(
            fit=self._redraw_waiting == "fit"))
        self.view.reshaped.connect(self._redraw)  # the window changed shape: fill it again
        # Primary | Secondary | Both: the network that the map shows, when there is a secondary.
        self.net_switch = QFrame(self.view)
        row = QHBoxLayout(self.net_switch)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        # (always as large as its keys: sized once, it squeezed "Secondary" when the text size,
        # the style or the checked key changed the keys' size)
        row.setSizeConstraint(QLayout.SetFixedSize)
        self.net_buttons = {}
        group = QButtonGroup(self.net_switch)
        self.network_view = self.settings.value("network_view", "primary")
        for key, text, tip in (("primary", "Primary", "Primary network"),
                               ("secondary", "Secondary", "Secondary (redundant) network"),
                               ("both", "Both", "Both networks, each device shown once")):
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
        # Health (Map Overlays → Health): every device and switch in its state's color.
        row.addSpacing(8)
        self.health_button = QToolButton()
        self.health_button.setText("Health")
        self.health_button.setToolTip("Show each device's and switch's health: tinted by its "
                                      "state, with a short reading")
        self.health_button.setCheckable(True)
        self.health_button.setFocusPolicy(Qt.NoFocus)
        self.health_button.setObjectName("first")
        self.health_button.setProperty("segment", True)
        self.health_button.setStyleSheet("QToolButton { border-top-right-radius: 5px; "
                                         "border-bottom-right-radius: 5px; }")
        row.addWidget(self.health_button)
        self.view.set_overlay_left(self.net_switch)
        self.find_matches, self.find_at = [], -1  # Find: the devices found, and the current one

        # -- Devices: a table, sorted and filtered through a proxy --
        self.devices_model = QStandardItemModel()
        self.devices_proxy = QSortFilterProxyModel()
        self.devices_proxy.setSourceModel(self.devices_model)
        self.devices_proxy.setSortRole(SORT_ROLE)
        self.devices_proxy.setFilterCaseSensitivity(Qt.CaseInsensitive)
        self.devices_proxy.setFilterKeyColumn(-1)
        self.devices_table = self._table(self.devices_proxy)
        # A long model or type must not push the other columns away.
        self.devices_table.fitter.caps = lambda column: COLUMN_CAPS.get(
            self.devices_model.headerData(column, Qt.Horizontal), MAX_COLUMN)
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
        self.routing_view.deviceDoubleClicked.connect(self._routing_device_opened)

        # Connections: talkers left, listeners right, a line for each connection.
        self.connections_page = connections.ConnectionsPage()
        canvas = self.connections_page.canvas
        canvas.deviceClicked.connect(lambda i: self.select("device", i))
        canvas.flowClicked.connect(self._connection_clicked)
        canvas.routeRequested.connect(self.route)

        # Clock: PTP leaders, gPTP grandmasters, who follows them, sample rates, lock.
        self.clock_page = clockpage.ClockPage(self._table)
        # Network Tools → Wireless Monitor (#68): every receiver's channels as strips.
        self.wireless_window = None
        self.rta_window = None  # Network Tools → RTA
        self.clock_page.deviceActivated.connect(lambda i: self.select("device", i))

        # Config: the selected switch's ports and VLANs, or another device's configuration.
        self.switches_page = switches.SwitchesPage(self._table)
        self.switches_page.lacoustics_logins = self._lacoustics_logins
        self.switches_page.powersoft_login = self._powersoft_login
        self.switches_page.deviceMenu.connect(self._device_menu)
        self.switches_page.picked.connect(self._config_picked)
        self.switches_page.reviewChanges.connect(self._review_intercom_changes)
        self.switches_page.tapeClicked.connect(self.set_cable_tape)
        self.switches_page.settings_panel = self._config_settings_panel  # (Dante devices)
        self.switches_page.deviceActivated.connect(
            lambda i: (self.tabs.setCurrentWidget(self.view), self.select("device", i, True)))

        # Monitoring: amplifiers, wireless, intercom, Dante and switches at a glance.
        from .monitoring import MonitoringPage
        self.monitoring_page = MonitoringPage()
        self.monitoring_page.switches.set_blink(bool(self.prefs.get("switch_blink")))
        self.monitoring_page.ps_login = self._powersoft_login
        impedanceview.LOGIN[0] = self._powersoft_login
        self.monitoring_page.la_logins = self._lacoustics_logins
        self.monitoring_page.deviceActivated.connect(self._monitoring_activated)
        self.monitoring_page.portSelected.connect(self.show_port)
        self.monitoring_page.portCleared.connect(self._port_cleared)
        self.monitoring_page.healthProblems.connect(self._amp_health)

        # Log: errors and events, scan to scan.
        self.log_page = logpage.LogPage(self._save_log_csv)
        if self.card_not_found:  # (after the window is built, so the Log keeps it)
            QTimer.singleShot(0, lambda: self.log_page.add([eventlog.entry(
                "warning", "Scan", "%s: not connected, scanning every card" %
                topology.card_label(self.card_not_found).capitalize())]))
        self.log_page.activated.connect(self._log_clicked)
        self.log_page.cleared.connect(self._log_cleared)
        try:  # the last session's Log, if the Log is kept between sessions
            saved = json.loads(self.settings.value("event_log", "[]") or "[]") \
                if self.prefs["keep_log"] else []
        except ValueError:
            saved = []
        self.log_page.set_entries(saved if isinstance(saved, list) else [])
        try:  # the Status windows' timelines, from the last session too
            from .. import statehistory
            statehistory.load(json.loads(self.settings.value("state_history", "{}") or "{}"))
        except (ValueError, TypeError):
            pass
        self.log_last = None  # the map that the Log last compared with
        self.scanner_seen = set()  # the scanner's warnings logged this session
        self.log_rescan = False

        # The pages; the toolbar's segmented control switches between them (there is no tab
        # bar).
        self.tabs = _Pages()
        self.tabs.setDocumentMode(True)
        self.tabs.tabBar().hide()
        self.tabs.currentChanged.connect(self._page_changed)
        self.tabs.currentChanged.connect(lambda _=None: self.monitoring_page.set_covered(
            self.monitoring_page.covered_width()))
        self.tabs.addTab(self.view, "Network")  # (in the order of PAGES)
        self.tabs.addTab(self.monitoring_page, "Monitoring")
        self.tabs.addTab(self.switches_page, "Config")
        self.tabs.addTab(self.devices_table, "Devices")
        self.tabs.addTab(routing.RoutingPage(self.routing_view), "Flows")
        self.tabs.addTab(self.connections_page, "Connections")
        self.tabs.addTab(self.clock_page, "Clock")
        self.tabs.addTab(self.log_page, "Log")
        self.setCentralWidget(self.tabs)
        # The smallest window: set here only, never by what is in it.
        self.setMinimumSize(*WINDOW_MIN)

        # The sidebar (left): problems, groups, devices and switches, to get around.
        self.sidebar = sidebar.Sidebar(dot_icon)
        self.sidebar.issueActivated.connect(self._issue_clicked)
        self.sidebar.deviceActivated.connect(self._sidebar_device)
        self.sidebar.switchActivated.connect(self.show_switch)
        self.sidebar.groupChosen.connect(self.use_group)
        self.sidebar.openErrors.connect(self.show_errors)
        self.sidebar.errorsInLog.connect(self.errors_in_log)
        self.sidebar.dismissOffline.connect(self.dismiss_offline)
        # Issues suppressed from the Errors list's menu: this session only, until the app
        # quits ({(text, device id)}).
        self.suppressed = set()
        self.sidebar.suppress.connect(self.suppress_issue)
        # Issues cleared from the Errors list's menu: hidden until their device is read again
        # ({(text, device id): the time of the read they came from}).
        self.cleared = {}
        self.cleared_map = None  # (the map's time at the last Clear)
        self.sidebar.clear.connect(self.clear_issues)
        self.sidebar.portErrors.connect(self._port_errors)
        self.errors_window = None
        # Windows of their own (Settings, Device Settings, Errors, Network Tools, …): not
        # inside the main window, so they move on their own and can go behind it. Kept here so
        # that they stay open, and closed with the main window.
        self.side_windows = []
        self.settings_window = None
        self.sidebar.groupMenu.connect(self._group_menu)
        self.sidebar.deviceMenu.connect(self._device_menu)
        self.group = None  # the quick-select group shown, or None for every device
        self._group_now = set()  # its devices' ids on this map
        dock = QDockWidget("Sidebar", self)
        dock.setObjectName("status")  # its name in saved layouts and workspaces
        dock.setTitleBarWidget(QWidget())  # a source list needs no heading
        dock.setWidget(self.sidebar)
        dock.setFeatures(QDockWidget.DockWidgetClosable)  # not floatable, so it cannot be lost
        self.addDockWidget(Qt.LeftDockWidgetArea, dock)
        self.status_dock = dock
        self.sidebar.setMinimumWidth(PANEL_MIN[0])

        self.details = DetailsPanel()
        self.details.flashClicked.connect(self.flash)
        self.details.linkClicked.connect(self._link_clicked)
        dock = QDockWidget("Details", self)
        dock.setObjectName("details")
        dock.setTitleBarWidget(DockTitle(dock))
        dock.setWidget(self.details)
        dock.setFeatures(QDockWidget.DockWidgetClosable)  # not floatable, so it cannot be lost
        self.addDockWidget(Qt.RightDockWidgetArea, dock)
        self.details_dock = dock
        self.details.setMinimumWidth(PANEL_MIN[1])
        # Monitoring's tiles keep their size when the panel opens (they scroll under it).
        self.monitoring_page.covered_width = lambda: (
            dock.width() if dock.isVisible() and self._page() == "Monitoring" else 0)
        dock.visibilityChanged.connect(lambda _=None: self.monitoring_page.set_covered(
            self.monitoring_page.covered_width()))
        # The map too: it keeps its size and place, its right side under the panel.
        self.view.covered_width = lambda: (
            dock.width() if dock.isVisible() and self._page() == "Network" else 0)
        dock.visibilityChanged.connect(lambda _=None: self.view.covered_changed())
        self.tabs.currentChanged.connect(lambda _=None: self.view.covered_changed())
        self.narrow_hidden = []  # the side panels hidden because the window is too narrow
        self.panel_widths = {self.status_dock: DOCK_WIDTHS[0], self.details_dock: DOCK_WIDTHS[1]}
        self.details_user_hidden = False  # the user closed the panel (View → Details, Map Only)
        # The pages other than Network show the panel only if the user added it there.
        added = self.settings.value("detailsPages") or []
        self.details_pages = {RENAMED_PAGES.get(p, p) for p in
                              ({added} if isinstance(added, str) else set(added))}
        self.map_details = True  # the panel was shown when the Network page was left
        self.details_popup = None
        self._default_widths()

        # -- menus and toolbar --
        self._actions()
        self.details.flash.setToolTip("Flash Front Panel (%s)" % self.act_flash.shortcut()
                                      .toString(QKeySequence.NativeText))

        # -- the status bar --
        self.mode_label = ElidedLabel()  # (shortened first when the window is narrow)
        self.scan_label = ElidedLabel(elide=Qt.ElideLeft)  # (the time at its end stays)
        self.busy = QProgressBar()
        self.busy.setRange(0, 0)  # indeterminate: it only shows that a scan is in progress
        self.busy.setMaximumWidth(120)
        self.busy.setMaximumHeight(12)
        self.busy.hide()
        # Bottom left: the network card that the scan uses (select another to scan that one;
        # … opens Settings), then the connection.
        self.conn_dot = QLabel()
        # (its tooltip states what the light currently means: see _show_connection)
        self.conn_label = QLabel()
        self.conn_label.setTextFormat(Qt.RichText)
        # Offline: clicking the comparison with the network goes online (and opens the Offline
        # and Online window).
        # Online, with routes waiting for a device that a scan found: opens them.
        self.conn_label.mousePressEvent = lambda e: self.set_offline(False) \
            if self.offline_mode and self.offline_counts else self.open_waiting() \
            if not self.offline_mode and self.waiting_ready else None
        self.iface_box = QComboBox()
        self.iface_box.setToolTip("Network card to scan")
        self.iface_box.setSizeAdjustPolicy(QComboBox.AdjustToContents)
        self.iface_box.activated.connect(self._interface_picked)
        more = QToolButton()
        more.setText("…")
        more.setToolTip(self.act_settings.toolTip())
        more.setAutoRaise(True)
        more.clicked.connect(lambda: self.edit_settings())  # (not its checked state)
        self.statusBar().addWidget(QLabel(" Network card:"))
        self.statusBar().addWidget(self.iface_box)
        self.statusBar().addWidget(more)
        self.statusBar().addWidget(QLabel("  "))
        self.statusBar().addWidget(self.conn_dot)
        self.statusBar().addWidget(self.conn_label)
        self.statusBar().addWidget(self.mode_label)
        self.mode_label.setStyleSheet("color: gray; padding-left: 8px")
        self.statusBar().addPermanentWidget(self.scan_label)
        self.interfaces = []
        # Each time the app opens, the network card is chosen before anything is scanned
        # (choose_card): until then, rescan() asks for it instead of scanning.
        self.card_chosen = False
        self.card_dialog = None
        self.scanning = False
        self.engine_error = None
        self.interfacesFound.connect(self._take_interfaces)
        self._refresh_interfaces()
        self.iface_timer = QTimer(self)  # detects a cable unplugged, a Wi-Fi network joined, …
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
        table.setSelectionMode(QAbstractItemView.ExtendedSelection)  # (Copy takes them all)
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        table.setAlternatingRowColors(True)
        table.verticalHeader().hide()
        table.verticalHeader().setDefaultSectionSize(24)
        table.setShowGrid(False)
        table.setWordWrap(False)
        tablefit.fit(table)
        return table

    @staticmethod
    def _no_role_guess(menu):
        """A menu's (or the menu bar's) items keep their place on a Mac (see _actions): no
        role from their names."""
        for action in menu.actions():
            if action.menuRole() == QAction.TextHeuristicRole:
                action.setMenuRole(QAction.NoRole)

    def _menu_shown(self):
        """A menu opens: the items added to it since (Recent, Workspaces, …) get no role."""
        menu = self.sender()
        if isinstance(menu, QMenu):
            self._no_role_guess(menu)

    def _action(self, text, slot, shortcut=None, checkable=False, checked=False):
        """A menu and toolbar action that calls `slot` (with the new state, if `checkable`).
        Returns the QAction (its tooltip, its name and shortcut, is set by _key_tips)."""
        action = QAction(text, self)
        # On a Mac, Qt places an item when it is added to a menu, by its role: none from its
        # name (Settings, About and Quit set theirs). See _no_role_guess.
        action.setMenuRole(QAction.NoRole)
        if shortcut:
            action.setShortcut(QKeySequence(shortcut))
        if checkable:
            action.setCheckable(True)
            action.setChecked(checked)
            action.toggled.connect(slot)
        else:
            action.triggered.connect(slot)
        return action

    @staticmethod
    def _key_tip(action):
        """An action's tooltip: its name, and its shortcut in parentheses if it has one, as
        this platform writes it ("Rescan (⌘R)" on a Mac, "Rescan (F5)" elsewhere)."""
        name = action.text().replace("&", "").rstrip("…")
        keys = action.shortcut().toString(QKeySequence.NativeText)
        return "%s (%s)" % (name, keys) if keys else name

    def _key_tips(self):
        """Give each of the window's own actions (not the pages') its name-and-shortcut
        tooltip (see _key_tip)."""
        own = self.findChildren(QAction, options=Qt.FindDirectChildrenOnly)
        for action in own + [self.act_sidebar, self.details_dock.toggleViewAction()]:
            if action.text():
                action.setToolTip(self._key_tip(action))

    def _actions(self):
        """Create every action, then the menu bar and the toolbar that show them."""
        a = self._action

        # -- the toolbar's actions, and File's --
        self.act_rescan = a("Rescan", self.manual_rescan, QKeySequence.Refresh)
        # The sidebar, shown and hidden as in Finder and Mail (⌃⌘S on a Mac).
        self.act_sidebar = self.status_dock.toggleViewAction()
        self.act_sidebar.setText("Sidebar")
        self.act_sidebar.setShortcut(QKeySequence("Meta+Ctrl+S" if sys.platform == "darwin"
                                                  else "Ctrl+Alt+S"))
        self.act_settings = a("Settings…", lambda: self.edit_settings(), "Ctrl+,")
        self.act_open = a("Open…", self.open_map, QKeySequence.Open)
        self.act_save = a("Save", self.save_map, QKeySequence.Save)
        self.act_export = a("Picture of the Map…", self.export_picture, "Ctrl+E")
        self.act_export_all = a("Everything (Excel Workbook)…", lambda: self.export_table(None),
                                "Ctrl+Shift+X")
        self.act_export_report = a("Network Report (PDF)…", self.export_report)
        self.export_actions = {name: a(EXPORT_TITLES[name], lambda _=False, n=name:
                                       self.export_table(n)) for name in EXPORT_TITLES}
        self.export_actions["ConnectCAD Devices"].setToolTip(
            "For Vectorworks ConnectCAD: Create Devices from Worksheet")
        self.export_actions["ConnectCAD Cables"].setToolTip(
            "For Vectorworks ConnectCAD: Compare Cable List and Drawing")

        # -- offline designs and routing files --
        self.act_offline = a("Work Offline", self.set_offline, "Ctrl+Shift+O", checkable=True)
        self.act_new_design = a("New Offline Design", self.new_design, "Ctrl+Shift+N")
        self.act_add_virtual = a("Add Virtual Device…", lambda: self.add_virtual(),
                                 "Ctrl+Shift+D")
        self.act_quit = a("Quit", self.close, QKeySequence.Quit)
        self.act_quit.setMenuRole(QAction.QuitRole)

        # -- the map: zoom, find, and what it shows --
        self.act_fit = a("Zoom to Fit", self._zoom_to_fit, "Ctrl+0")
        # Switches dragged on the map: {switch id: [dx, dy]}, kept until reset.
        # (A lambda: the menu passes its checked state, which reset_moved would take for an id.)
        self.act_reset_moved = a("Reset Switch Positions", lambda: self.reset_moved())
        self.act_find = a("Find Device…", self.find, QKeySequence.Find)
        self.act_zoom_in = a("Zoom In", lambda: self._zoom(1.25), QKeySequence.ZoomIn)
        self.act_zoom_out = a("Zoom Out", lambda: self._zoom(0.8), QKeySequence.ZoomOut)
        # PA View: the map laid out as a PA seen from FOH, in the AV color code
        # (switches' cable tape and side tags; amplifiers' cable colors and fanout labels).
        self.act_pa = a("PA View", lambda on: self.set_view("pa" if on else "audio"),
                        "Ctrl+Shift+P", checkable=True,
                        checked=self.settings.value("pa_view", False, type=bool))
        # The view: Network View (the ordinary map), PA View or Comms View (intercom devices).
        self.view_mode = self.settings.value("view_mode", "") or \
            ("pa" if self.act_pa.isChecked() else "audio")
        if self.view_mode not in VIEWS:
            self.view_mode = "audio"
        self.act_pa.setChecked(self.view_mode == "pa")
        self.view_group = QActionGroup(self)
        self.view_actions = {}
        for key, (title, tip) in VIEWS.items():
            act = QAction(title, self, checkable=True)
            act.setMenuRole(QAction.NoRole)
            act.setToolTip(tip)
            act.setChecked(key == self.view_mode)
            act.triggered.connect(lambda _=False, k=key: self.set_view(k))
            self.view_group.addAction(act)
            self.view_actions[key] = act
        self.act_comms = self.view_actions["comms"]
        self.act_comms.setShortcut("Ctrl+Shift+C")
        self.view_actions["audio_devices"].setShortcut("Ctrl+Shift+A")
        # Use Company Profile: the imported profile on or off, kept loaded (with its key).
        self.act_use_profile = a("Use Company Profile", self._use_profile_toggled,
                                 checkable=True,
                                 checked=self.settings.value("use_naming_profile", True,
                                                             type=bool))
        self.act_import_profile = a("Import Company Profile…", self.import_profile)
        self.act_remove_profile = a("Remove Company Profile", self.remove_profile)
        self.act_profile_manager = a("Company Profile Manager…", self.open_profile_manager)
        self.profile_manager = None
        self.load_naming_profile()
        # Audio View (audio devices only) hides computers, printers, phones and the like (not
        # network equipment).
        # (Audio View in the view menus: Network View with this on.)
        self.act_audio = a("Audio View", self._audio_only, None, checkable=True,
                           checked=self.settings.value("audio_only", False, type=bool))
        self.view_actions[self._view_key()].setChecked(True)
        # Devices that could not be named (only an address or MAC): hidden while this is on.
        self.act_unresolved = a("Hide Unresolved Devices", self._audio_only, "Ctrl+Shift+U",
                                checkable=True,
                                checked=self.settings.value("hide_unresolved", False, type=bool))
        # Every device on the map by its IP address instead of its name (its MAC without one).
        self.act_addresses = a("Show IP Addresses", self._show_addresses, checkable=True,
                               checked=self.settings.value("show_addresses", False, type=bool))
        # Show IP Addresses: in the map's button group at the top right, before the zoom
        # buttons, with a divider between them.
        unresolved = QToolButton(self.view.buttons)
        unresolved.setDefaultAction(self.act_addresses)
        unresolved.setAutoRaise(True)
        unresolved.setFocusPolicy(Qt.NoFocus)
        unresolved.setFixedSize(26, 22)
        unresolved.setIconSize(QSize(16, 16))
        unresolved.setToolTip("Show IP Addresses: each device by its address instead of its "
                              "name")
        divider = QFrame(self.view.buttons)
        divider.setObjectName("zoomDivider")
        divider.setFixedSize(1, 16)
        zoom_row = self.view.buttons.layout()
        zoom_row.insertWidget(0, unresolved)
        zoom_row.insertSpacing(1, 3)
        zoom_row.insertWidget(2, divider, 0, Qt.AlignVCenter)
        zoom_row.insertSpacing(3, 3)
        self.view.place_overlays()
        # ISP / WAN (Settings → Map): a node connected to the router, with the public address,
        # the provider and the latency. It is in no menu or toolbar (Settings holds it), but
        # ⇧⌘I still toggles it.
        self.act_internet = a("ISP / WAN", self._internet_toggled, "Ctrl+Shift+I",
                              checkable=True,
                              checked=self.settings.value("show_internet", False, type=bool))
        self.wan = wan.WanWatch()
        self.wan_shown = None  # the ISP node's (title, subtitle), as drawn
        # Link Labels: the ports and speed on the links between switches.
        self.act_labels = a("Link Labels", self._redraw, checkable=True,
                            checked=self.settings.value("show_link_labels", False, type=bool))

        # Map Overlays (Map menu): each independent, each remembered.
        def overlay(text, key, default):
            """A checkable Map Overlays action, remembered under `key` in the settings."""
            return a(text, self._overlays_changed, checkable=True,
                     checked=self.settings.value(key, default, type=bool))

        # Each device's switch port on its row (amber when slower than 1 Gb/s, red with input
        # errors); when off, the port is still shown on hover and in the Details panel.
        self.act_ports = overlay("Switch Ports", "overlay_ports", False)
        # Each device's VLAN tag (in its VLAN's color) and CTL for a control VLAN.
        self.act_vlans = overlay("VLANs", "overlay_vlans", True)
        # Traffic and link load from the switches' counters: links amber past half full,
        # red past 80%.
        self.act_traffic = overlay("Traffic (Up / Down)", "overlay_traffic", True)
        # Off: traffic on the links between switches only, not on each device's row.
        self.act_device_traffic = overlay("Device Traffic", "overlay_device_traffic", True)
        self.act_device_traffic.setEnabled(self.act_traffic.isChecked())
        self.act_traffic.toggled.connect(self.act_device_traffic.setEnabled)
        self.act_load = overlay("Link Load Colors", "overlay_load", True)
        # Cable lengths from the switches' cable tests (Beta).
        self.act_cable = overlay("Cable Lengths", "overlay_cable", True)
        # One small ping per device every 10 s, while the overlay is on.
        self.act_ping = overlay("Ping Times", "overlay_ping", False)
        self.act_health = overlay("Health", "overlay_health", False)
        self.health_button.setChecked(self.act_health.isChecked())
        self.health_button.toggled.connect(self.act_health.setChecked)
        self.act_health.toggled.connect(self.health_button.setChecked)

        # -- Network Tools (a menu of their own, and in the context menus) --
        self.path = None  # Trace Path: its hops, highlighted on the map
        self.tools_window = None
        self.act_tool_ping = a("Ping…", lambda: self.tool("ping"), "Ctrl+Shift+P")
        self.act_traceroute = a("Traceroute…", lambda: self.tool("traceroute"))
        self.act_lookup = a("Look Up Name…", lambda: self.tool("lookup"))
        self.act_trace_path = a("Trace Path To…", lambda: self.trace_path(), "Ctrl+Shift+T")
        self.act_clear_path = a("Clear Path", self.clear_path)
        self.act_clear_path.setEnabled(False)
        self.act_tools_window = a("Show Results", lambda: self._tools_window().show_now())
        self.act_wireless = a("Wireless Monitor…", self.show_wireless_monitor)
        self.act_rta = a("RTA…", self.show_rta)
        self.act_rta.setToolTip("The spectrum of the channels Dante Virtual Soundcard "
                                "receives on this computer")
        self.act_record_astral = a("Record Astral Messages…", self.record_astral)
        self.act_record_astral.setToolTip("Save what a Sound Devices Astral receiver sends "
                                          "for 30 seconds, to check the experimental reader")
        self.rates = {}  # switch id -> {port: [in, out]}: the latest traffic
        self.pinger = pinger.Pinger()
        self.pings = {}  # device id -> (text, level): the latest ping times

        # -- appearance, the selected device, and the other windows --
        self.act_dark = a("Dark Theme", self._toggle_theme, checkable=True, checked=self.dark)
        # Vibrant Colors: routers, switches and access points in their full color.
        self.act_vibrant = a("Vibrant Colors", self.set_vibrant, checkable=True,
                             checked=self.vibrant)
        self.act_flash = a("Flash Front Panel", self.flash, "Ctrl+I")
        self.act_flash.setEnabled(False)  # until a device that can flash is selected
        self.act_rename = a("Rename Device…", self.rename, "F2")
        self.act_rename.setEnabled(False)
        self.act_log = a("Scan Log", self.show_log)
        self.act_bridge = a("Dante ↔ Milan Bridge (Beta)…", self.show_bridge)
        self.bridge_window = None
        self.act_errors = a("Errors Window", self.show_errors, "Ctrl+Shift+E")
        self.act_clear_log = a("Clear Log", lambda: self.log_page.clear())
        self.act_about = a("About Network Mapper", self.about)
        self.act_log_file = a("Show Log File", self.show_log_file)
        self.act_about.setMenuRole(QAction.AboutRole)

        # More actions, for a complete menu bar (on a Mac, the app menu receives About,
        # Settings and Quit by their roles, and Hide, Hide Others and Services from the system).
        self.act_settings.setMenuRole(QAction.PreferencesRole)
        self.act_rescan.setShortcuts([QKeySequence.Refresh, QKeySequence("Ctrl+R")])
        self.act_close = a("Close Window", self.close, QKeySequence.Close)
        self.act_save.setText("Save")
        self.act_save_as = a("Save As…", lambda: self.save_as(), QKeySequence.SaveAs)
        self.act_save_as.setToolTip("Save the map or only the routing")
        self.act_find_next = a("Find Next", lambda: self._find_again(1), QKeySequence.FindNext)
        self.act_find_prev = a("Find Previous", lambda: self._find_again(-1),
                               QKeySequence.FindPrevious)
        # Edit commands go to the widget that has keyboard focus (see _edit).
        self.act_undo = a("Undo", lambda: self._edit("undo"), QKeySequence.Undo)
        self.act_redo = a("Redo", lambda: self._edit("redo"), QKeySequence.Redo)
        self.act_cut = a("Cut", lambda: self._edit("cut"), QKeySequence.Cut)
        self.act_copy = a("Copy", lambda: self._edit("copy"), QKeySequence.Copy)
        self.act_paste = a("Paste", lambda: self._edit("paste"), QKeySequence.Paste)
        self.act_select_all = a("Select All", lambda: self._edit("selectAll"),
                                QKeySequence.SelectAll)
        self.act_full = a("Enter Full Screen", self._toggle_full_screen,
                          QKeySequence.FullScreen)
        self.act_minimize = a("Minimize", self.showMinimized, "Ctrl+M")
        self.act_zoom_window = a("Zoom", self._zoom_window)
        self.act_front = a("Bring All to Front", lambda: (self.showNormal() if
                                                          self.isMinimized() else None,
                                                          self.raise_(), self.activateWindow()))
        self.act_help = a("Network Mapper Help",
                          lambda: QDesktopServices.openUrl(QUrl(HELP_URL)),
                          QKeySequence.HelpContents)
        self.act_keys = a("Keyboard Shortcuts", self.show_shortcuts)
        self.act_report = a("Report a Bug…", self.report_bug)
        self.act_updates = a("Check for Updates…", lambda: self.check_for_updates())
        self.act_whats_new = a("What's New", self.whats_new)
        self.act_tour = a("Take the Tour", self.take_tour)

        # -- the menu bar --
        # On a Mac, one menu bar for every window of the app (Settings, Device Settings, …
        # are windows of their own): a menu bar without a parent, as Qt documents. Elsewhere,
        # the main window's own.
        if sys.platform == "darwin":
            self.shared_menu_bar = QMenuBar(None)
            bar = self.shared_menu_bar
        else:
            bar = self.menuBar()
        # File
        m = bar.addMenu("&File")
        m.addAction(self.act_new_design)
        m.addAction(self.act_open)
        self.recent_menu = m.addMenu("Open Recent")  # filled as it opens
        self.recent_menu.aboutToShow.connect(self._fill_recent)
        m.addSeparator()
        m.addAction(self.act_close)
        m.addAction(self.act_save)
        m.addAction(self.act_save_as)
        m.addSeparator()
        m.addAction(self.act_import_profile)
        m.addAction(self.act_remove_profile)
        m.addAction(self.act_use_profile)
        m.addAction(self.act_profile_manager)
        m.addSeparator()
        export = m.addMenu("Export")
        for name in exports.TABLES:
            export.addAction(self.export_actions[name])
        export.addAction(self.export_actions["ConnectCAD Devices"])
        export.addAction(self.export_actions["ConnectCAD Cables"])
        export.addSeparator()
        export.addAction(self.act_export_report)
        export.addAction(self.act_export_all)
        export.addSeparator()
        export.addAction("Log…", lambda: self.log_page.export()).setMenuRole(QAction.NoRole)
        export.addAction(self.act_export)
        m.addSeparator()
        # (On a Mac, Settings goes to the application menu by its role.)
        m.addAction(self.act_settings)
        m.addSeparator()
        m.addAction(self.act_quit)
        # Edit
        m = bar.addMenu("&Edit")
        for act in (self.act_undo, self.act_redo):
            m.addAction(act)
        m.addSeparator()
        for act in (self.act_cut, self.act_copy, self.act_paste, self.act_select_all):
            m.addAction(act)
        m.addSeparator()
        find = m.addMenu("Find")
        for act in (self.act_find, self.act_find_next, self.act_find_prev):
            find.addAction(act)
        m.addSeparator()
        m.addAction(self.act_rename)
        m.addAction(self.act_add_virtual)
        m.addAction(self.act_clear_log)
        # Scan (on a Mac, also the one-time Milan / AVB setup)
        m = bar.addMenu("&Scan")
        m.addAction(self.act_rescan)
        m.addAction(self.act_offline)
        m.addSeparator()
        m.addAction(self.act_flash)
        m.addAction(self.act_log)
        if sys.platform == "darwin":
            m.addSeparator()
            self.act_avb_setup = m.addAction("Set Up Milan / AVB Access…", self.setup_avb)
            self.act_avb_remove = m.addAction("Remove Milan / AVB Access…", self.remove_avb)
            for act in (self.act_avb_setup, self.act_avb_remove):
                act.setMenuRole(QAction.NoRole)  # (see _action)
            m.aboutToShow.connect(self._avb_menu)
        # Network Tools
        m = bar.addMenu("Network &Tools")
        for act in (self.act_tool_ping, self.act_traceroute, self.act_lookup):
            m.addAction(act)
        m.addSeparator()
        m.addAction(self.act_trace_path)
        m.addAction(self.act_clear_path)
        m.addSeparator()
        m.addAction(self.act_wireless)
        m.addAction(self.act_rta)
        m.addAction(self.act_record_astral)
        m.addSeparator()
        m.addAction(self.act_tools_window)
        # View: the pages, the panels and windows.
        m = bar.addMenu("&View")
        self.tab_actions = []
        for i, name in enumerate(PAGES):
            act = a(name, lambda _=False, i=i: self.tabs.setCurrentIndex(i), "Ctrl+%d" % (i + 1))
            m.addAction(act)
            self.tab_actions.append(act)
        m.addSeparator()
        self.panels_menu = m
        m.addAction(self.act_sidebar)
        m.addAction(self.details_dock.toggleViewAction())
        self.details_dock.toggleViewAction().triggered.connect(self._details_by_user)
        self.toolbar_slot = m.addSeparator()  # Show Toolbar goes before it, once it exists
        m.addAction(self.act_errors)
        m.addAction(self.act_bridge)
        if sys.platform == "darwin":
            self.addAction(self.act_full)  # macOS adds its own Enter Full Screen to View
        else:
            m.addSeparator()
            m.addAction(self.act_full)
        # Map: the view, the network shown, what the map shows, overlays and zoom.
        m = bar.addMenu("&Map")
        for act in self.view_actions.values():  # Network View, PA View, Comms View: one at a time
            m.addAction(act)
        self.addAction(self.act_pa)  # (its shortcut switches between PA View and Network View)
        m.addSeparator()
        # The network shown: one at a time, like radio buttons.
        self.net_actions = {}
        networks = QActionGroup(self)
        for key, text in (("primary", "Primary Network"), ("secondary", "Secondary Network"),
                          ("both", "Both Networks")):
            # Only the action turned on acts: the others turning off must not call back.
            act = a(text, lambda on, k=key: on and self.show_network(k), checkable=True,
                    checked=key == self.settings.value("network_view", "primary"))
            networks.addAction(act)
            m.addAction(act)
            self.net_actions[key] = act
        m.addSeparator()
        m.addAction(self.act_unresolved)  # (Audio View is with the views; ISP / WAN in
        # Settings → Map)
        m.addAction(self.act_addresses)
        overlays = m.addMenu("Map Overlays")
        for act in (self.act_health, self.act_ports, self.act_vlans, self.act_traffic,
                    self.act_device_traffic, self.act_load, self.act_ping, self.act_cable,
                    self.act_labels):
            overlays.addAction(act)
        m.addSeparator()
        for act in (self.act_zoom_in, self.act_zoom_out, self.act_fit, self.act_reset_moved):
            m.addAction(act)
        # Dark Theme and Vibrant Colors are in Settings → Appearance (set once, not during a
        # show). Toolbar icons belong on the toolbar, not in the menu.
        for act in (self.act_audio, self.act_pa, self.act_sidebar, self.act_unresolved,
                    self.act_addresses):
            act.setIconVisibleInMenu(False)
        self.addAction(self.act_internet)  # its shortcut works without a menu item
        # Workspaces: a menu of their own, between Map and Window (filled when it opens).
        self.workspace_menu = bar.addMenu("Wor&kspace")
        self.workspace_menu.aboutToShow.connect(self._fill_workspaces)
        self._fill_workspaces()
        # Window
        m = bar.addMenu("&Window")
        for act in (self.act_minimize, self.act_zoom_window):
            m.addAction(act)
        m.addSeparator()
        m.addAction(self.act_front)
        # Help
        m = bar.addMenu("&Help")
        m.addAction(self.act_help)
        m.addAction(self.act_tour)
        m.addAction(self.act_keys)
        m.addAction(self.act_whats_new)
        m.addAction(self.act_updates)
        m.addAction(self.act_report)
        m.addAction(self.act_log_file)
        m.addSeparator()
        m.addAction(self.act_about)
        self._key_tips()  # every action's tooltip: its name and shortcut
        # On a Mac, Qt moves an item whose name starts with "Config", "Settings", "Options",
        # … to the application menu as Preferences, in place of Settings: only Settings, About
        # and Quit go there (their own roles); every other item stays where it is put.
        self._no_role_guess(bar)  # (the menus' own titles)
        for menu in bar.findChildren(QMenu):
            self._no_role_guess(menu)
            menu.aboutToShow.connect(self._menu_shown)

        # -- the toolbar --
        # Laid out like a Mac app's toolbar (and in the title bar on a Mac): actions at the left,
        # the pages as a segmented control in the middle, search at the right. Settings, labels
        # and zoom are in the menus (and zoom also on the map).
        tb = QToolBar("Toolbar")
        tb.setObjectName("toolbar")
        tb.setMovable(False)
        tb.setFloatable(False)
        big = QApplication.font()
        big.setPointSizeF(max(big.pointSizeF() * 1.1, 13))  # easy to read at a glance
        # Three columns: icon buttons at the left (like Dante Controller's), the pages in the
        # middle of the window, search at the right. The two sides are kept at the same width,
        # so that the pages are centered in the window.
        bar = _ToolRow()
        bar.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        grid = QGridLayout(bar)
        grid.setContentsMargins(6, 4, 6, 4)
        grid.setHorizontalSpacing(12)
        # Left: icon buttons, each showing its action (and its tooltip); None is a space.
        self.tool_left = QWidget()
        row = QHBoxLayout(self.tool_left)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        self.tool_buttons = []
        for act in (self.act_sidebar, None, self.act_settings, self.act_rescan, self.act_offline,
                    None, "views"):
            if act is None:
                row.addSpacing(10)
                continue
            if act == "views":  # the view, as a pop-up menu
                self.view_box = QComboBox()
                self.view_box.setToolTip("View: the ordinary map, audio devices only, PA View or "
                                         "Comms View")
                self.view_box.setFocusPolicy(Qt.NoFocus)
                for key, (title, tip) in VIEWS.items():
                    self.view_box.addItem(title, key)
                    self.view_box.setItemData(self.view_box.count() - 1, tip, Qt.ToolTipRole)
                # Wide enough for its longest view's name (the toolbar must not squeeze it).
                self.view_box.setSizeAdjustPolicy(QComboBox.AdjustToContents)
                self.view_box.setMinimumContentsLength(max(len(t) for t, _ in VIEWS.values()))
                self.view_box.setCurrentIndex(self.view_box.findData(self._view_key()))
                self.view_box.activated.connect(
                    lambda i: self.set_view(self.view_box.itemData(i)))
                row.addWidget(self.view_box)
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
            button.setToolTip(self._key_tip(self.tab_actions[i]))  # "Devices (⌘2)"
            button.setObjectName(("first" if i == 0 else "last" if i == len(PAGES) - 1
                                  else "middle"))
            self.page_group.addButton(button, i)
            row.addWidget(button)
            self.page_buttons.append(button)
        self.page_group.idClicked.connect(self.tabs.setCurrentIndex)
        # Right: the number of matches or rows shown, and the search field.
        self.tool_right = QWidget()
        row = QHBoxLayout(self.tool_right)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        row.addStretch(1)
        self.search_count = QLabel()
        self.search_count.setObjectName("searchCount")
        row.addWidget(self.search_count)
        self.search_field = QLineEdit()
        self.search_field.setObjectName("search")
        self.search_field.setFont(big)
        self.search_field.setClearButtonEnabled(True)
        self.search_field.setMinimumWidth(120)
        self.search_field.setMaximumWidth(240)
        self.search_field.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.search_field.setToolTip("Find (%s)" % self.act_find.shortcut().toString(
            QKeySequence.NativeText))
        self.search_field.textChanged.connect(self._search_changed)
        self.search_field.installEventFilter(self)  # Enter, Shift+Enter and Esc: eventFilter
        self.search_icon = self.search_field.addAction(QIcon(), QLineEdit.LeadingPosition)
        row.addWidget(self.search_field)
        grid.addWidget(self.tool_left, 0, 0)
        grid.addWidget(self.pages, 0, 1, Qt.AlignCenter)
        grid.addWidget(self.tool_right, 0, 2)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(2, 1)
        # » : the toolbar items that do not fit in a narrow window.
        more = QToolButton()
        more.setText("»")
        more.setToolTip("More Toolbar Items")
        more.setFocusPolicy(Qt.NoFocus)
        more.setPopupMode(QToolButton.InstantPopup)
        more.setProperty("more", True)  # (no menu arrow beside the »: theme.stylesheet)
        more.setMenu(QMenu(more))
        more.menu().aboutToShow.connect(lambda: bar.fill_more(more.menu()))
        more.hide()
        self.tool_right.layout().addWidget(more)
        bar.more = more

        def views(menu):
            sub = menu.addMenu("View")
            for i in range(self.view_box.count()):
                act = sub.addAction(self.view_box.itemText(i))
                act.setCheckable(True)
                act.setChecked(i == self.view_box.currentIndex())
                act.triggered.connect(lambda _=False, key=self.view_box.itemData(i):
                                      self.set_view(key))
        by_action = {b.defaultAction(): b for b in self.tool_buttons}
        overflow = [(self.search_field, lambda m: m.addAction(self.act_find))]
        overflow.append((self.view_box, views))
        for act in (self.act_rescan, self.act_settings):
            overflow.append((by_action[act], lambda m, a=act: m.addAction(a)))
        bar.overflow = overflow
        bar.hidden_items = []
        bar.sides = (self.tool_left, self.pages, self.tool_right)
        tb.addWidget(bar)
        self.tool_row = bar
        self.addToolBar(Qt.TopToolBarArea, tb)
        self.toolbar = tb
        self.setUnifiedTitleAndToolBarOnMac(True)
        self._page_changed(0)
        show = tb.toggleViewAction()
        show.setText("Show Toolbar")
        self.panels_menu.insertAction(self.toolbar_slot, show)

    def apply_theme(self):
        """Apply the current theme (dark or light, color-blind, vibrant) to everything: the
        app's palette and style, the icons, the toolbar, the map, and each page's colors."""
        app = QApplication.instance()
        theme.set_mode(self.dark, self.colorblind, self.vibrant, theme.style_name())
        app.setPalette(theme.palette(theme.is_dark()))
        self.colors = theme.colors(theme.is_dark())
        self.view.setBackgroundBrush(self.colors["map_bg"])
        c = {k: v.name() for k, v in self.colors.items()}
        app.setStyleSheet(theme.stylesheet(c))  # one look for every standard widget
        console.restyle()  # (Plasma: the screens glow)
        if hasattr(self, "tool_row"):
            self.tool_row.refit()
        text = console.key_ink() or c["text"]  # (the tool bar's keys)
        self.act_rescan.setIcon(icons.icon("refresh", text))
        self.act_offline.setIcon(icons.icon("online", text))
        self.act_settings.setIcon(icons.icon("settings", text))
        self.act_flash.setIcon(icons.icon("flash", text))
        self.act_audio.setIcon(icons.icon("audio", text))
        self.act_unresolved.setIcon(icons.icon("unresolved", text))
        self.act_addresses.setIcon(icons.icon("address", text))
        self.act_pa.setIcon(icons.icon("pa", text))
        self.act_internet.setVisible(self.view.map.gear_nodes)  # (not in the original style)
        self.act_sidebar.setIcon(icons.icon("sidebar", text))
        for name, button in [*self.view.zoom_buttons.items(),
                             *self.monitoring_page.zoom_buttons.items()]:
            button.setIcon(icons.icon(name, text))
        for button in self.tool_buttons:
            button.setStyleSheet(theme.corners(
                "QToolButton#tool { border: none; border-radius: 6px; }"
                "QToolButton#tool:hover { background: %(row_hover)s; }"
                "QToolButton#tool:checked { background: %(row_selected)s; }" % c +
                ("QToolButton#tool:checked { %s }" % console.CLASSIC_LIT
                 if console.classic() else "")))
        self.search_icon.setIcon(icons.icon("search", c["muted"], 16))
        # The segmented control and search field, in the theme's colors.
        segmented = (
            "QToolButton { border: 1px solid %(border)s; background: %(panel)s; color: %(text)s;"
            " padding: 4px 8px; margin: 0; border-left-width: 0; }"
            "QToolButton#first { border-left-width: 1px; border-top-left-radius: 6px;"
            " border-bottom-left-radius: 6px; }"
            "QToolButton#last { border-top-right-radius: 6px; border-bottom-right-radius: 6px; }"
            "QToolButton:checked { background: %(accent)s; color: %(accent_text)s;"
            " border-color: %(accent)s; }"
            "QToolButton:disabled { color: %(faint)s; background: %(window)s; }" % c)
        if console.on():  # (raised keys, the chosen one lit)
            self.pages.setStyleSheet(console.segmented(c, theme.is_dark()))
            self.net_switch.setStyleSheet(console.segmented(c, theme.is_dark(), "2px 10px"))
        else:
            self.pages.setStyleSheet(segmented)
            self.net_switch.setStyleSheet(segmented.replace("padding: 4px 8px",
                                                            "padding: 2px 10px"))
        self.connections_page.canvas.colors = self.colors
        self.connections_page.canvas.update()
        self.search_field.setStyleSheet(theme.corners(
            "QLineEdit#search { border: 1px solid %(border)s; border-radius: 6px;"
            " padding: 3px 6px; background: %(base)s; color: %(text)s; }"
            "QLineEdit#search:focus { border-color: %(accent)s; }" % c))
        self.search_count.setStyleSheet("color: %(muted)s; padding-right: 6px;" % c)
        # The map's zoom buttons: one rounded group, like the Primary / Secondary / Both control.
        zoom_style = theme.corners(
            "QFrame#zoom { border: 1px solid %(border)s; border-radius: 6px;"
            " background: %(panel)s; }"
            "QToolButton { border: none; color: %(text)s; padding: 0; }"
            "QToolButton:hover { background: %(row_hover)s; border-radius: 4px; }"
            "QToolButton:checked { background: %(accent)s; border-radius: 4px; }"
            "QFrame#zoomDivider { background: %(border)s; }" % c)
        if console.on():  # (raised keys, as the other keys)
            zoom_style = console.keys(c, theme.is_dark())
        self.view.buttons.setStyleSheet(zoom_style)
        self.monitoring_page.buttons.setStyleSheet(zoom_style)  # (the same on Monitoring)
        for group in (self.view.buttons, self.monitoring_page.buttons):
            group.layout().setSpacing(3 if console.on() else 0)  # (keys apart)
        from .monitoring import NOTE_STYLE
        self.monitoring_page.note.setStyleSheet(NOTE_STYLE % c)
        self.monitoring_page.set_screen_edges(console.on())
        console.refresh_screens()  # (CRT: each screen's content inside its tube)
        # A panel's heading; in Classic, a navy title bar.
        heading = ("background: %s; color: #ffffff; font-weight: bold; padding: 3px 6px;"
                   % console.CLASSIC_TITLE if console.classic() else
                   "color: %(muted)s; font-weight: 600; padding: 8px 10px 4px 10px;" % c)
        for dock in (self.status_dock, self.details_dock):
            dock.titleBarWidget().setStyleSheet(heading)
        self._redraw()
        if self.model and hasattr(self, "clock_page"):
            # Every page in the new colors (the map is redrawn above).
            self._fill_devices()
            self._fill_flows()
            self.switches_page.show_model(self.model, self.colors)
            self.clock_page.show_model(self.model, self.colors)
            self._fill_issues()
        if hasattr(self, "monitoring_page"):
            self.monitoring_page.set_offline(self.offline_mode)
        if all(hasattr(self, a) for a in ("engine_error", "interfaces", "scanning")):
            self._show_connection()

    def set_colorblind(self, on):
        """Color-blind mode (Settings): colors that everyone can distinguish, with errors and
        warnings also marked by shape."""
        self.colorblind = on
        self.settings.setValue("colorblind", on)
        self.log_page.add([eventlog.entry("info", "Settings", "Color-blind mode %s"
                                          % ("on" if on else "off"))])
        self.apply_theme()
        self.log_page.recolor()

    def set_vibrant(self, on):
        """Vibrant Colors (Settings → Appearance): network equipment's header bars in their
        full color."""
        self.vibrant = on
        self.settings.setValue("vibrant", on)
        self.apply_theme()

    def _toggle_theme(self, dark):
        """Dark Theme (Settings → Appearance): switch between dark and light, and remember the
        choice."""
        self.dark = dark
        self.settings.setValue("dark", dark)
        self.apply_theme()

    # --- the engine -----------------------------------------------------------------------

    def set_engine(self, eng, mode):
        """Give the window its scanner (`mode` describes it for the status bar). Safe to call
        from any thread."""
        self.engineReady.emit(eng, mode)

    def _engine_ready(self, eng, mode):
        """The scanner is ready: open what Settings → Startup specifies (a saved map, a new
        design) or start the first scan."""
        self.engine = eng
        self._pause_engine()
        from . import tempview
        tempview.FETCH = getattr(eng, "temp_history", None)  # (Temperature History windows)
        from . import statusview  # (Status windows: a device's events from the Log)
        statusview.EVENTS = lambda source: [e for e in self.log_page.entries
                                            if e.get("device") == source]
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

    # --- Milan / AVB access on a Mac ------------------------------------------------------

    def offer_avb_setup(self):
        """The first start on a Mac without access to raw Ethernet: offer the one-time
        setup."""
        box = QMessageBox(self)
        box.setWindowTitle("Milan / AVB Devices")
        box.setText("Also discover Milan / AVB devices?")
        box.setInformativeText(
            "Milan / AVB uses raw Ethernet, which macOS limits to administrators. A one-time "
            "setup (as for Wireshark) removes the password prompt. Dante devices and switches "
            "are found either way.")
        setup = box.addButton("Set Up…", QMessageBox.AcceptRole)
        box.addButton("Not Now", QMessageBox.RejectRole)
        box.setDefaultButton(setup)
        box.exec()
        if box.clickedButton() is setup:
            self.setup_avb()
        else:
            self.settings.setValue("avb_setup", "declined")
            self.set_engine(engine.LocalEngine(), "No Milan / AVB: Scan → Set Up Milan / AVB "
                                                  "Access")

    def setup_avb(self):
        """The one-time setup (one password prompt); this session then scans everything at
        once."""
        self.mode_label.setText("Waiting for the administrator password…")

        def work():
            """On a background thread: run the setup, then hand over the scanner."""
            helper = engine.setup_mac_bpf()
            if helper:
                self.settings.setValue("avb_setup", "done")
                self.set_engine(helper, "Full scan (Milan / AVB included)")
            elif not self.engine:
                self.set_engine(engine.LocalEngine(), "No Milan / AVB: Scan → Set Up Milan / "
                                                      "AVB Access")
            else:
                self.mode_label.setText("Milan / AVB access was not set up")

        threading.Thread(target=work, daemon=True).start()

    def remove_avb(self):
        """Scan → Remove Milan / AVB Access: undo the one-time Mac setup."""
        if engine.remove_mac_bpf():
            self.settings.setValue("avb_setup", "declined")
            self.mode_label.setText("Milan / AVB access removed (takes effect after a restart)")

    def _avb_menu(self):
        """Before the Scan menu opens: show Set Up or Remove Milan / AVB Access, whichever
        currently applies."""
        installed = engine.bpf_installed()
        self.act_avb_setup.setVisible(not engine.bpf_ready() or not installed)
        self.act_avb_setup.setEnabled(not engine.bpf_ready())
        self.act_avb_remove.setVisible(installed)

    def manual_rescan(self):
        """A rescan requested by the user (the button, F5): the Log records it, with what it
        found."""
        self.log_rescan = True
        self.rescan(forced=True)

    def ping(self, name, ip):
        """Ping a device (4 echo requests, with the system's own ping): whether it responds,
        and how quickly. It is read-only, so it always works (even with routing changes off)."""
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
        """The Network Tools results window, created the first time it is needed."""
        if self.tools_window is None:
            self.tools_window = toolswindow.ToolsWindow(None)
        return self.own_window(self.tools_window)

    def _tool_target(self, title):
        """(name, address) for a tool: the selected device or switch, otherwise an address
        that the user enters."""
        if self.selected and self.model:
            kind, item_id = self.selected
            d = self._device(item_id) if kind == "device" else None
            s = next((x for x in self.model["switches"] if x["id"] == item_id), None)
            if d and d.get("ips"):
                return d["name"], _main_ip(d)
            if s and s.get("ip"):
                return s["name"], s["ip"]
        text, ok = QInputDialog.getText(self, title, "IP address or host name:")
        text = text.strip()
        return (text, text) if ok and text else (None, None)

    def tool(self, kind, name=None, ip=None):
        """Network Tools: "ping", "traceroute" or "lookup", on `ip` (otherwise the selection,
        otherwise an address that the user enters). The result goes to the Network Tools window
        and the Log."""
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
                    text, ok = "%s is %s (demo network)" % (ip, name), True
                self.toolDone.emit(heading, [text], ok)
                return
            hops = [(1, ip, 0.4)] if demo else nettools.traceroute(ip)
            if isinstance(hops, str):
                self.toolDone.emit(heading, [hops], False)
                return
            self.toolDone.emit(heading, ["%2d  %-16s %s" % (
                hop, address or "*", "%.1f ms" % ms if ms is not None else "no response")
                for hop, address, ms in hops], bool(hops) and hops[-1][1] == ip)

        threading.Thread(target=work, daemon=True).start()

    def _tool_done(self, title, lines, ok):
        """A network tool finished: its lines go to the results window, and a summary to the
        status bar and the Log."""
        self._tools_window().add(title, lines)
        self._tools_window().show_now()
        summary = lines[0] if len(lines) == 1 or not title.startswith("Trace") else \
            "%d hops%s" % (
            len(lines), "" if ok else ", destination not reached")
        self.mode_label.setText("%s: %s" % (title, summary))
        self.log_page.add([eventlog.entry("info" if ok else "warning", "Network Tools",
                                          "%s: %s" % (title, summary))])
        self._save_event_log()

    def record_astral(self, ip=None, path=None, seconds=30.0):
        """Network Tools → Record Astral Messages: 30 seconds of what an Astral receiver (the
        selected one, otherwise an address that the user enters) sends, saved to a JSON
        file, for checking the experimental reader (astral.py)."""
        title = "Record Astral Messages"
        if self.offline_mode:
            self.details.show_note("Working offline: go back online to record an Astral.")
            return
        name = ip
        if ip is None:
            name, ip = self._tool_target(title)
            if not ip:
                return
        if path is None:
            ask = QMessageBox(QMessageBox.Warning, title,
                              "Record messages from %s?" % name, parent=self)
            ask.setInformativeText(
                "This connects to the Astral's web app for 30 seconds. An Astral's web app "
                "stopped answering while the experimental reader ran. Do not use it during a "
                "show.")
            go = ask.addButton("Record", QMessageBox.AcceptRole)
            ask.addButton(QMessageBox.Cancel)
            ask.exec()
            if ask.clickedButton() is not go:
                return
            path, _ = QFileDialog.getSaveFileName(
                self, title, os.path.join(os.path.expanduser("~"), "astral-%s.json" % ip),
                "JSON (*.json)")
            if not path:
                return
        heading = "%s %s%s" % (title, name, " (%s)" % ip if ip != name else "")
        self.mode_label.setText("%s: recording for %d seconds…" % (heading, seconds))

        def work():
            """On a background thread: record, save, report through toolDone."""
            from .. import astral
            try:
                result = astral.record(ip, seconds)
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(result, f, indent=1)
            except OSError as err:
                self.toolDone.emit(heading, ["Not saved: %s" % err], False)
                return
            lines = astral.summary(result)
            got = sum(len(s.get("messages") or []) for s in result["sockets"])
            self.toolDone.emit(heading, ["%d messages saved to %s" % (got, path)] + lines,
                               bool(got))

        threading.Thread(target=work, daemon=True).start()

    def trace_path(self, from_id=None):
        """Network Tools → Trace Path To…: the path from a device (the selected one) to
        another that the user chooses, switch by switch and port by port: highlighted on the
        map, and listed in the results."""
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
            self.toolDone.emit(title, ["No path: a device's switch port is unknown, or the "
                                       "switches are not linked"], False)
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
        """Network Tools → Clear Path: remove the traced path and restore the map's own
        colors."""
        if self.path is None:
            return
        self.path = None
        self.act_clear_path.setEnabled(False)
        self._apply_overlays()  # the links' own colors back
        self._highlight()

    def _ping_done(self, name, text, reached):
        """A ping finished: its result goes to the results window, the Details panel, the
        status bar and the Log."""
        self._tools_window().add("Ping %s" % name, [text])
        message = "Ping %s: %s" % (name, text)
        self.details.show_note(message)
        self.mode_label.setText(message)
        self.log_page.add([eventlog.entry("info" if reached else "warning", "Ping", message)])
        self._save_event_log()

    def _flash_done(self, message):
        """A Flash Front Panel request finished: the device's response goes to the Details
        panel and the Log."""
        self.details.show_note(message)
        self.log_page.add([eventlog.entry("info", "Flash", message)])
        self._save_event_log()

    def rescan(self, forced=False):
        """Ask the scanner for a new scan with the current options (when offline, go back
        online instead, which scans). `forced`: the user asked for it (Rescan)."""
        if self.offline_mode:  # Rescan while offline: go back online (and compare)
            self.act_offline.setChecked(False)
            return
        if not self.engine:
            return
        if not self.card_chosen and not self.options.get("demo"):
            self.choose_card()  # (it scans once a card is chosen)
            return
        self.source = None
        options = dict(self.options)
        options["load"] = None
        # Logins given by device name: the address that device was found at.
        # The company profile fills in what Settings leaves unset (its logins after yours).
        options = company.apply_options(options, self.active_company())
        options["logins"] = logins.resolve(options.get("logins"), self.model)
        if not self.prefs.get("beta"):
            options["cable_test"] = "off"  # it writes to the switches (Settings → Beta)
        # Milan devices' link delay (Beta's cable lengths): never requested with Beta off.
        options["link_delay"] = bool(self.prefs.get("beta"))
        options["comms"] = self._comms_on(options)
        # Settings → Scan: only a rescan the user asks for removes devices that do not answer.
        options["prune_missing"] = bool(forced and options.get("prune_missing"))
        if not options.get("demo"):
            options["demo"] = False
        self.engine.scan(options)
        self.poll()

    def poll(self):
        """Every 0.7 s: ask the scanner for its status. Shows its progress, and takes a new map
        when there is one, and the events, traffic, pings and WAN state since the last poll."""
        # A saved map or offline design on screen: the scanner's results are not needed.
        if not self.engine or self.source or self.offline_mode:
            return
        try:
            status = self.engine.status()
        except (OSError, ValueError) as err:
            self.scan_label.setText("Scanner not responding: %s" % err)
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
        # The generation increases with each finished scan: a new map to show.
        if status.get("generation") != self.generation and status.get("model"):
            self.generation = status["generation"]
            if not status["model"].get("partial"):  # (a map so far, mid-scan: not compared)
                self.log_scan(status["model"], status.get("log") or [])
            self.set_model(status["model"])
            if not status["model"].get("partial"):
                self._check_waiting(status["model"])
            if self.pending_design is not None:  # back online from a design: compare
                QTimer.singleShot(0, self._compare_design)
        self.take_events(status.get("events") or [])
        self.take_rates(status.get("rates") or {})
        self._take_pings()
        self._take_internet()

    # --- network card and connection (bottom left) ------------------------------------------

    def _refresh_interfaces(self):
        """Every 10 s: list the computer's network cards again, in a thread (on Windows this
        starts PowerShell, which takes a second or more; the window must not wait for it)."""
        if getattr(self, "_listing_interfaces", False):
            return
        self._listing_interfaces = True

        def work():
            try:
                found = netif.interfaces()
            except Exception:  # unexpected output from a system tool must not break the window
                found = []
            self.interfacesFound.emit(found)
        threading.Thread(target=work, daemon=True).start()

    def choose_card(self):
        """Choose Network Card (when the app opens): on Scan, remember the card and scan on
        it; on Not Now, scan nothing until a card is chosen here or in the status bar."""
        if self.card_dialog is not None:
            return
        if QApplication.activeModalWidget() is not None:  # (a message open: after it)
            QTimer.singleShot(500, self.choose_card)
            return
        from .carddialog import CardDialog
        self.card_dialog = CardDialog(self, self.interfaces, self.options.get("interface"))
        try:
            if self.card_dialog.exec() != QDialog.Accepted:
                self._show_connection()
                return
            chosen = self.card_dialog.value()
        finally:
            self.card_dialog = None
        self.card_chosen = True
        self._use_card(chosen)

    def _use_card(self, chosen):
        """Remember network card `chosen`, show it in the status bar and scan on it."""
        self.options["interface"] = chosen
        self.options["demo"] = False
        self.options["load"] = None
        saved = {k: v for k, v in self.options.items() if k not in ("demo", "load")}
        self.settings.setValue("options", json.dumps(saved))
        index = self.iface_box.findData(chosen)
        if index >= 0:
            self.iface_box.blockSignals(True)
            self.iface_box.setCurrentIndex(index)
            self.iface_box.blockSignals(False)
        self._show_connection()
        self.rescan()

    def _take_interfaces(self, found):
        """The network cards listed: if they changed, refill the network card menu with the
        connected ones. A chosen card that is no longer connected: back to every card."""
        self._listing_interfaces = False
        if self.card_dialog is not None:  # the prompt is open: give it the cards too
            self.card_dialog.set_cards(found)
        chosen = self.options.get("interface") or ""
        if chosen and chosen != topology.WIRED and found and \
                not any(chosen in (i.name, i.ip) for i in found):
            self.options["interface"] = ""
            saved = {k: v for k, v in self.options.items() if k not in ("demo", "load")}
            self.settings.setValue("options", json.dumps(saved))
            self.log_page.add([eventlog.entry(
                "warning", "Scan", "Network card %s is not connected: scanning every card"
                % chosen)])
        if [(i.name, i.ip) for i in found] != [(i.name, i.ip) for i in self.interfaces] or \
                not self.iface_box.count():
            self.interfaces = found
            chosen = self.options.get("interface") or ""
            self.iface_box.blockSignals(True)  # refilling is not a choice: do not rescan
            self.iface_box.clear()
            self.iface_box.addItem("Every network card", "")
            self.iface_box.addItem("Every card except Wi-Fi", topology.WIRED)
            for i in found:
                self.iface_box.addItem(netif.card_label(i), i.name)
            index = self.iface_box.findData(chosen)
            if index < 0:  # chosen by its address rather than its name
                index = next((n + 2 for n, i in enumerate(found) if i.ip == chosen), 0)
            self.iface_box.setCurrentIndex(index)
            self.iface_box.blockSignals(False)
        self._show_connection()

    def _interface_picked(self, index):
        """A network card chosen in the status bar: remember it and scan on it."""
        chosen = self.iface_box.itemData(index) or ""
        if chosen == (self.options.get("interface") or "") and not self.options.get("demo") \
                and self.card_chosen:
            return
        self.card_chosen = True
        self._use_card(chosen)

    def connection(self):
        """(state, text) for the bottom left: "ok", "busy", "error" or "offline"."""
        if self.offline_mode:
            text = "Offline" + (": %s" % os.path.basename(self.saved_path)
                                if self.saved_path else "")
            counts = getattr(self, "offline_counts", None)
            if counts:
                conflicts, changes = counts
                parts = []
                if conflicts:
                    parts.append('<span style="color:#db6d28">%d conflict%s</span>' % (
                        conflicts, "" if conflicts == 1 else "s"))
                plural = "" if changes == 1 else "s"
                parts.append("%d change%s with the network" % (changes, plural)
                             if changes else "Matches the network")
                text += "  ·  " + "  ·  ".join(parts)
            return "offline", text
        if self.engine_error:
            return "error", "Scanner not responding"
        if self.options.get("demo"):
            return "ok", "Demo network" + self._waiting_text()
        if not self.card_chosen and not self.source:
            return "idle", "No network card chosen: not scanning"
        chosen = self.options.get("interface") or ""
        up = [i for i in self.interfaces if not chosen or chosen in (i.name, i.ip) or
              (chosen == topology.WIRED and not i.wifi and not i.virtual)]
        if not up:
            return "error", "Not connected" + (
                " (no wired card)" if chosen == topology.WIRED else
                " (%s)" % chosen if chosen else "")
        if self.scanning:
            return "busy", "Scanning…"
        if self.engine is None:
            return "busy", "Starting…"
        if len(up) == 1:
            net = up[0].network
            text = "Connected  ·  %s/%d" % (up[0].ip, net.prefixlen)
        else:
            text = "Connected  ·  %d network cards" % len(up)
        return "ok", text + self._waiting_text()

    def _show_connection(self):
        """The status bar's connection light and text, as they are now."""
        state, text = self.connection()
        color = {"ok": theme.STATUS["ok"], "busy": theme.STATUS["warning"],
                 "error": theme.STATUS["error"], "offline": theme.STATUS["info"],
                 "idle": theme.STATUS["info"]}[state]
        self.conn_dot.setPixmap(dot_icon(color, 12).pixmap(12, 12))
        self.conn_dot.setToolTip({
            "ok": "Connected",
            "busy": "Scanning or starting",
            "error": "Not connected, or scanner not responding",
            "offline": "Working offline",
            "idle": "Choose a network card to scan",
        }[state])
        self.conn_label.setText(text)
        # Offline: in the window title too ("Network Mapper — Offline: show.nmdesign").
        self.setWindowTitle("%s — %s" % (APP_NAME, text) if state == "offline" else APP_NAME)

    def _summary(self, m):
        """One line about map `m` for the status bar: its devices, switches and flows, and
        when it was scanned."""
        when = time.strftime("%H:%M", time.localtime(m.get("generated") or time.time()))
        n_dev, n_sw, n_flow = len(m["devices"]), len(m["switches"]), len(m["flows"])
        return "%d device%s  ·  %d switch%s  ·  %d flow%s  ·  scanned at %s" % (
            n_dev, "" if n_dev == 1 else "s", n_sw, "" if n_sw == 1 else "es",
            n_flow, "" if n_flow == 1 else "s", when)

    # --- showing a map --------------------------------------------------------------------

    def take_rates(self, rates):
        """The switches' current traffic ({switch IP: {port: [in, out]}}), onto the map."""
        if not self.model:
            return
        by_ip = {s.get("ip"): s["id"] for s in self.model["switches"]}
        rates = {by_ip[ip]: ports for ip, ports in rates.items() if ip in by_ip}
        if rates != self.rates:
            had = {k for k, ports in self.rates.items() for p in ports}
            self.rates = rates
            self.monitoring_page.set_rates(rates)
            self._apply_overlays()
            # Card Width "Fit Contents": traffic appearing on a row can make it the widest.
            if had != {k for k, ports in rates.items() for p in ports} and \
                    self.prefs.get("card_width") == "fit" and self._fit_cards():
                self._redraw()

    def _overlays_changed(self, *_args):
        """A Map Overlays item was turned on or off: remember them all and redraw them."""
        for key, act in (("overlay_traffic", self.act_traffic),
                         ("overlay_device_traffic", self.act_device_traffic),
                         ("overlay_load", self.act_load),
                         ("overlay_cable", self.act_cable), ("overlay_ping", self.act_ping),
                         ("overlay_ports", self.act_ports), ("overlay_vlans", self.act_vlans),
                         ("overlay_health", self.act_health)):
            self.settings.setValue(key, act.isChecked())
        self._ping_targets()
        self._apply_overlays()
        if self.prefs.get("card_width") == "fit" and self.model and self._fit_cards():
            self._redraw()  # the rows now need another width

    def _fit_cards(self):
        """Card Width "Fit Contents": True if a card needs another width (set here) for its
        fullest row to be shown in full. Each card fits its own rows."""
        before = dict(L.FIT_W)
        L.set_card_width("fit", self.view.map.needed_widths())
        return L.FIT_W != before

    def _apply_overlays(self):
        """Draw the overlays that are on (traffic, link load, cables, pings, ports) onto the
        map, keeping a traced path highlighted."""
        scene = self.view.map
        if hasattr(scene, "set_overlays"):  # (the map style draws them)
            scene.set_overlays(self.rates, self.act_traffic.isChecked(),
                               self.act_load.isChecked(),
                               self.act_cable.isChecked() and bool(self.prefs.get("beta")),
                               self.pings if self.act_ping.isChecked() else None,
                               self.act_ports.isChecked(), self.act_vlans.isChecked(),
                               self.act_addresses.isChecked(), self.act_health.isChecked(),
                               self.act_device_traffic.isChecked())
            if self.path:  # the traced path remains highlighted through new traffic
                scene.show_path(self.path)

    def _ping_targets(self):
        """Ping Times on: ping the map's devices (the demo's times are simulated); off: stop."""
        live = self.act_ping.isChecked() and self.model and not self.offline_mode and \
            not self.source and not self.options.get("demo")
        if live:
            ips = [_main_ip(d) for d in self.model["devices"]
                   if d.get("ips") and d["kind"] != "self"]
            ips += [ip for ip in _port_ips(self.model) if ip not in ips]  # (a station's ports)
            self.pinger.watch(ips)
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
            for i, port in enumerate(d.get("ports") or ()):  # (each of its ports' rows)
                ip = (port.get("ips") or [None])[0]
                if ip in replies and replies[ip]:
                    ms, loss, _ = pinger.summary(replies[ip])
                    pings["%s#port%d" % (d["id"], i)] = pinger.text(ms, loss)
        if pings != self.pings:
            self.pings = pings
            self._apply_overlays()
            if self.prefs.get("card_width") == "fit" and self._fit_cards():
                self._redraw()

    def take_events(self, events):
        """The events heard since the last poll (in the order they occurred), into the Log. A
        device going offline or returning changes its state at once (map, Devices, Errors),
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
            # A device, or a switch (the presence check watches those too).
            ref = "device" if e.get("device") else "switch"
            device = e.get(ref)
            if not device or e.get("state") not in ("offline", "online"):
                continue
            self.live_reported[device] = e["state"]
            if e["state"] == "online":
                NewDevices.shared().add([device])
            if e["state"] == "offline":
                self.live_issues[device] = {"severity": e.get("severity") or "error",
                                            ref: device, "live": True,
                                            "text": "%s: %s" % (e["source"], e["text"])}
            else:
                self.live_issues.pop(device, None)
            changed = True
        if changed and self.raw_model:
            self.set_model(self.raw_model)

    def receivers(self):
        """The wireless receivers of the map (#68): [(device id, name, ip, reading)]."""
        return [(d["id"], d["name"], (d.get("ips") or [None])[0], d["wireless"])
                for d in sorted((self.model or {}).get("devices") or [],
                                key=lambda d: L.natural_key(d["name"])) if d.get("wireless")]

    def show_wireless_monitor(self):
        """Network Tools → Wireless Monitor: every receiver's channels, in a window."""
        from .wirelessmonitor import MonitorWindow
        if self.wireless_window is None:
            self.wireless_window = MonitorWindow()
        self.wireless_window.page.set_receivers(self.receivers())
        self.wireless_window.show()
        self.wireless_window.raise_()
        self.wireless_window.activateWindow()

    def show_rta(self):
        """Network Tools → RTA: the RTA in a window of its own."""
        from .rtaview import RtaWindow
        if self.rta_window is None:
            self.rta_window = RtaWindow(self.model, self)
        self.rta_window.panel.set_model(self.model)
        self.rta_window.show()
        self.rta_window.raise_()
        self.rta_window.activateWindow()

    def set_model(self, model):
        """Show a new map (`model`, as scanned) on every page, with the user's labels and
        groups and the live errors heard since; the selection is kept if it still exists."""
        self.raw_model = model  # as scanned; self.model has the user's labels on it
        # (Devices that are one device, joined: Same Device As…, or the station option.)
        self.model = self._labeled(topology.join_devices(
            model, self.same_devices(), auto=bool(
                self.prefs.get("join_stations") and self.prefs.get("beta")), units=True)
            if model else model)
        if self.model:  # (the devices whose ports are shown under them: their row's triangle)
            opened = set(self.ports_open())
            self.model = dict(self.model, ports_open=[
                d["id"] for d in self.model["devices"]
                if d.get("ports") and set(d.get("macs") or []) & opened],
                rows_closed=self.rows_closed())
        ids = {d["id"] for d in self.model["devices"]} | \
            {s["id"] for s in self.model.get("switches", [])}
        live = [i for device, i in self.live_issues.items() if device in ids]
        if live:  # heard since the scan: a device that is now offline
            self.model = dict(self.model, issues=live + list(self.model["issues"]))
        self.model = self._with_amp_health(self.model)
        self._record_states()
        self._fill_monitoring()
        if self.wireless_window is not None:
            self.wireless_window.page.set_receivers(self.receivers())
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
            self._keep_picked = True
            picked = [i for i in self.picked if self._device(i)]
            self.select(*self.selected, center=False)
            self._keep_picked = False
            if len(picked) > 1:
                self._show_picked(picked)
        else:
            self.select(None, None)

    def _redraw(self, *_args, fit=False):
        """Draw the map again (for the network shown, the group, Audio Devices Only, Link
        Labels and the window's shape); `fit` zooms it to fit afterwards."""
        if self.view.dragging():  # (drawn when the switch or device is dropped)
            self._redraw_waiting = self._redraw_waiting or ("fit" if fit else "draw")
            return
        self._redraw_waiting = None
        self.settings.setValue("audio_only", self.act_audio.isChecked())
        self.settings.setValue("hide_unresolved", self.act_unresolved.isChecked())
        self.settings.setValue("show_link_labels", self.act_labels.isChecked())
        # (PA View turned on or off directly: the view follows.)
        if self.act_pa.isChecked() != (self.view_mode == "pa"):
            self.view_mode = "pa" if self.act_pa.isChecked() else "audio"
            self._show_view()
        self.settings.setValue("pa_view", self.act_pa.isChecked())
        self.settings.setValue("view_mode", self.view_mode)
        aspect = self.view.aspect()
        view = self._network_switch()
        moved = self.moved()
        self.act_reset_moved.setEnabled(bool(moved))
        pa = self._pa_codes() if self.act_pa.isChecked() and self.model else None
        self.view.map.show_model(self._with_internet(self._grouped(
                                     self._network_shown(self._unsuppressed(self.model),
                                                         view))),
                                 self.colors, show_other=not self.act_audio.isChecked(),
                                 show_labels=self.act_labels.isChecked(), aspect=aspect,
                                 moved=moved, pa=pa)
        self.view.laid_out_for = aspect
        self._apply_overlays()  # traffic, load and cables onto the newly drawn map
        if self.prefs.get("card_width") == "fit" and self._fit_cards():
            self.view.map.show_model(self._with_internet(self._grouped(
                                         self._network_shown(self._unsuppressed(self.model),
                                                             view))),
                                     self.colors, show_other=not self.act_audio.isChecked(),
                                     show_labels=self.act_labels.isChecked(), aspect=aspect,
                                     moved=moved, pa=pa)
            self._apply_overlays()
        self.view.make_room()  # the map may have changed size
        if fit or self.view.auto_fit:  # a new map, or one kept zoomed to fit: fit it again
            QTimer.singleShot(0, self.view.show_start)
        if self.selected:
            self._highlight()

    # -- PA View: the color code ------------------------------------------------------

    def color_rules(self):
        """The color code's rules: the defaults, with what Settings has saved over them."""
        try:
            saved = json.loads(self.settings.value("color_code", "") or "{}")
        except ValueError:
            saved = {}
        company = self.active_company() or {}
        rules = colorcode.merged(saved if isinstance(saved, dict) else {},
                                 company.get("color_code"))
        return colorcode.amp_zone_colors(rules, company.get("naming"))

    def active_company(self):
        """The company profile when it is imported and in use, else None."""
        if getattr(self, "company", None) is None or not hasattr(self, "act_use_profile"):
            return None
        return self.company if self.act_use_profile.isChecked() else None

    def load_naming_profile(self):
        """The imported company profile (Import Company Profile…) and its naming convention,
        or None. A locked one is opened with the vendor key kept with it."""
        data = self.settings.value("naming_profile", "") or ""
        try:
            if data and profilelock.is_locked(data):
                data = profilelock.unlock(data, self.settings.value("naming_profile_key", ""))
            self.company = company.load(data) if data else None
            self.company_data = company.parse(data) if data else None  # (Show Contents…)
        except ValueError:
            self.company = self.company_data = None
        self.naming_profile = (self.company or {}).get("naming")
        self.act_remove_profile.setEnabled(self.company is not None)
        self.act_use_profile.setEnabled(self.company is not None)
        if self.company is not None:
            self.act_use_profile.setText("Use Company Profile: %s" % (
                self.company.get("name") or "imported"))
        else:
            self.act_use_profile.setText("Use Company Profile")
        return self.company

    def _use_profile_toggled(self):
        """File → Use Company Profile: the profile's naming, logins and defaults used, or not
        (it stays imported, with its key). Logins take effect at the next scan."""
        self.settings.setValue("use_naming_profile", self.act_use_profile.isChecked())
        if self.raw_model:
            self.set_model(self.raw_model)  # (its VLAN labels too)

    def show_profile_contents(self):
        """Settings → General → Company Profile → Show Contents…: what the profile holds."""
        from . import profileview
        if self.company_data:
            contents = profileview.ProfileContents(self.company_data, None)
            contents.setAttribute(Qt.WA_DeleteOnClose)
            self.own_window(contents)

    def open_profile_manager(self):
        """File → Company Profile Manager…: write and lock a company profile."""
        from . import profilemanager
        if self.profile_manager is None:
            self.profile_manager = profilemanager.ManagerWindow(self.settings)
            self.profile_manager.useProfile.connect(self.use_profile_text)
        self.profile_manager.show()
        self.profile_manager.raise_()
        self.profile_manager.activateWindow()

    def import_profile(self):
        """File → Import Company Profile…: a company's naming convention, switch logins and
        defaults (a JSON file, see docs/company-profiles.md), kept in this computer's
        settings. A plain naming profile is accepted too."""
        path, _ = QFileDialog.getOpenFileName(
            self, "Import Company Profile", "",
            "Company profile (*.nmprofile *.json);;All files (*)")
        if path:
            self.import_profile_file(path)

    def import_profile_file(self, path):
        """Import the company profile at `path` (from File → Import Company Profile…, or a
        .nmprofile file opened with the app: double-clicked, or dropped on its icon)."""
        key = ""
        try:
            with open(path, encoding="utf-8") as f:
                data = f.read()
            text = data
            if profilelock.is_locked(data):
                # A company's locked profile: it opens only with the vendor key, asked once.
                key = keydialog.ask_key(self, "Import Company Profile")
                if key is None:
                    return
                text = profilelock.unlock(data, key)
            profile = company.load(text)
        except (OSError, ValueError) as err:
            QMessageBox.warning(self, "Import Company Profile", str(err))
            return
        self._use_profile(data, key, profile, os.path.basename(path))

    def use_profile_text(self, text):
        """The Profile Manager's Use in This App: its profile (JSON text) is imported."""
        try:
            profile = company.load(text)
        except ValueError as err:
            QMessageBox.warning(self, "Company Profile", str(err))
            return
        self._use_profile(text, "", profile, "Company Profile Manager")

    def _use_profile(self, data, key, profile, source):
        """Keep a company profile (its file's text, and the key of a locked one) and use it."""
        self.settings.setValue("naming_profile", data)
        self.settings.setValue("naming_profile_key", key)
        self.load_naming_profile()
        self.log_page.add([eventlog.entry(
            "info", "Settings", "Company profile imported: %s (%s)" % (
                profile.get("name") or source, company.summary(profile)))])
        if self.model:
            self._redraw()
            self._fill_monitoring()  # (the amplifiers' cable tape from the new profile)

    def remove_profile(self):
        """File → Remove Company Profile: forget the imported profile and its key."""
        self.settings.remove("naming_profile")
        self.settings.remove("naming_profile_key")
        self.load_naming_profile()
        self.log_page.add([eventlog.entry("info", "Settings", "Company profile removed")])
        if self.model:
            self._redraw()
            self._fill_monitoring()

    def _amp_tapes(self):
        """The cable colors set by hand (Set Cable Tape…): {amplifier MAC: {"tape": [color
        names], "label"}}."""
        try:
            saved = json.loads(self.settings.value("amp_tapes", "") or "{}")
        except ValueError:
            saved = {}
        saved = saved if isinstance(saved, dict) else {}
        if self.options.get("demo") == "pa" and self.model:  # the demo's, under your own
            from .. import demo
            for d in self.model["devices"]:
                if d["name"] in demo.PA_TAPES and d.get("macs"):
                    saved.setdefault(d["macs"][0], demo.PA_TAPES[d["name"]])
        return saved

    def _pa_codes(self):
        """PA View's color code for the map: {"switches": {switch id: {"tape":
        [colors], "side", "side_color", "text"}}, "amps": {device id: {"tape", "label",
        "hand", "spare_color"}}}, the colors as drawn (hex). An amplifier's comes from the
        colors set by hand, else its name read with the naming profile."""
        rules = self.color_rules()

        def hex_of(name):
            """A color name as drawn."""
            return colorcode.hex_of(name, rules)
        switches = {}
        profile = self.naming_profile if self.act_use_profile.isChecked() else None
        for switch_id, code in colorcode.assign(self.model, rules, profile).items():
            switches[switch_id] = {
                "tape": [hex_of(c) for c in (code["base"], code["stripe"]) if c],
                "side": code["side"],
                "side_color": hex_of(code["side_color"]) if code["side_color"] else None,
                "text": code["text"]}
        by_hand = self._amp_tapes()
        amps = {}
        for d in self.model["devices"]:
            # Any audio device: the naming profile says which names are amplifiers'.
            if d["kind"] not in topology.AUDIO_KINDS:
                continue
            if d["kind"] == "amplifier" or (d.get("role") or "").lower() == "amplifier":
                # No cable colors yet: the no-tape stripe, and (if wanted) a place for its
                # label.
                amps[d["id"]] = {"amp": True, "tape": [hex_of(rules["no_tape"])],
                                 "placeholder": bool(rules["placeholder"])}
            hand = next((by_hand[m] for m in d.get("macs") or [] if m in by_hand), None)
            if hand:
                amps[d["id"]] = {"tape": [hex_of(c) for c in hand.get("tape") or []],
                                 "label": hand.get("label") or "", "hand": True,
                                 "spare_color": None, "amp": True}
                continue
            read = colorcode.amp_label(
                d.get("original_name") or d["name"],
                self.naming_profile if self.act_use_profile.isChecked() else None, rules)
            if read and (read["tape"] or read["label"] != d["name"]):
                amps[d["id"]] = {"tape": [hex_of(c) for c in read["tape"]],
                                 "label": read["label"], "hand": False,
                                 "spare_color": hex_of(read["spare_color"])
                                 if read["spare_color"] else None, "amp": True}
        try:
            style = json.loads(self.settings.value("color_code", "") or "{}").get("style")
        except (ValueError, AttributeError):
            style = None
        return {"switches": switches, "amps": amps,
                "places": colorcode.amp_places(self.model, profile, rules),
                "copies": self._pa_copies() if rules["secondary_rows"] else [],
                "style": style or "tape"}

    def _pa_copies(self):
        """PA System, both networks: each device on both is listed under its secondary switch
        too; one on the primary only, in a rack whose secondary switch has the others, is
        listed there grayed, as missing. [(device id, switch id, missing)]."""
        if self._network_switch() != "both" or not topology.has_secondary(self.model):
            return []
        names = {s["id"]: s["name"] for s in self.model["switches"]}
        twins = {}  # primary switch id → its secondary twin's (by name: -PRI → -SEC)
        by_name = {n.upper(): i for i, n in names.items()}
        for i, n in names.items():
            twin = by_name.get(re.sub(r"PRI(MARY)?\b", lambda m: "SEC" if m.group(0) ==
                                      "PRI" else "SECONDARY", n.upper()))
            if twin and twin != i:
                twins[i] = twin
        copies, on_twin = [], set()
        for d in self.model["devices"]:
            atts = [a for a in d["attachments"] if a["switch"] in names]
            first = next((a for a in atts if a.get("network") != "secondary"), None)
            for a in atts:
                if a is not first and a.get("network") == "secondary":
                    copies.append((d["id"], a["switch"], False))
                    on_twin.add(a["switch"])
        for d in self.model["devices"]:
            atts = [a for a in d["attachments"] if a["switch"] in names]
            if len(atts) == 1 and atts[0].get("network") != "secondary" and \
                    twins.get(atts[0]["switch"]) in on_twin:
                copies.append((d["id"], twins[atts[0]["switch"]], True))
        return copies

    def set_cable_tape(self, device_id):
        """Set Cable Tape…: an amplifier's cable colors and fanout label, by hand (for one
        whose name does not follow the amp name formats, such as a Milan amplifier), in one
        window: one to four colors and the label. Kept by its MAC address; Clear forgets them."""
        d = self._device(device_id)
        if not d or not d.get("macs"):
            return
        tapes = self._amp_tapes()
        mine = next((tapes[m] for m in d["macs"] if m in tapes), {})
        from .tapedialog import TapeDialog
        dialog = TapeDialog(d["name"], mine.get("tape"), mine.get("label") or "")
        if dialog.exec() != QDialog.Accepted:
            return
        for m in d["macs"]:
            tapes.pop(m, None)
        tape = dialog.tape()
        if tape and not dialog.cleared:  # (no color, or Clear: the tape is removed)
            tapes[d["macs"][0]] = {"tape": tape, "label": dialog.fanout_label()}
        self.settings.setValue("amp_tapes", json.dumps(tapes))
        if self.model:
            self._redraw()
            self._fill_monitoring()

    def _fill_devices(self):
        """Fill the Devices table from the map: a row per device shown, its problems in the
        Status column, the rows with errors flashing."""
        # Nothing new for the table (a live update that changed something else): it is not
        # touched, so it does not move while it is read.
        try:
            key = json.dumps([self.model.get("devices"), self.model.get("issues"),
                              [(s["id"], s["name"]) for s in self.model["switches"]],
                              self.vlan_info(), self.group, sorted(self._group_now),
                              self.view_mode, self.act_audio.isChecked(),
                              self.act_unresolved.isChecked(), self.act_use_profile.isChecked(),
                              self.prefs, id(self.colors)],
                             sort_keys=True, default=str)
        except (TypeError, ValueError):
            key = None
        if key is not None and key == getattr(self, "devices_key", None):
            return
        self.devices_key = key
        m = self.devices_model
        empty_model(m)
        redundant = topology.has_secondary(self.model)
        columns = [c for c in DEVICE_COLUMNS if redundant or c != "Secondary"]
        m.setHorizontalHeaderLabels(columns)
        for i, column in enumerate(columns):  # (set again with the headers, on every refill)
            if column in DEVICE_COLUMN_TIPS:
                m.setHeaderData(i, Qt.Horizontal, DEVICE_COLUMN_TIPS[column], Qt.ToolTipRole)
        switches = {s["id"]: s["name"] for s in self.model["switches"]}
        vlan_info = self.vlan_info()
        vlan_labels = {k: v.get("label", "") for k, v in vlan_info.items()}
        severity = self._severity()
        # Each device's errors and warnings, for its Status cell and tooltips.
        self.blinking_rows = []
        problems = {}
        for issue in self._unsuppressed(self.model)["issues"]:
            if issue.get("device") and issue["severity"] in ("error", "warning"):
                problems.setdefault(issue["device"], []).append(issue)
        for d in self.model["devices"]:
            if self.audio_only(d) or (self.group is not None and d["id"] not in self._group_now):
                continue
            # The values, column by column (a Powersoft amplifier's power from its own API).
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
                "Type": "  ·  ".join(x for x in (roles.role_text(d), ", ".join(
                    p for p in d.get("protocols") or [] if p in ("Dante", "Milan", "AVB")))
                    if x) or KIND_NAMES.get(d["kind"], ""),
                "Model": " ".join(x for x in (d.get("manufacturer"), d.get("model")) if x),
                "IP": _main_ip(d), "MAC": ", ".join(d.get("macs") or []),
                "Switch": "  ".join(x for x in (switches.get(a.get("switch"), ""),
                                                a.get("port") or "") if x),
                "VLAN": _vlan_text(a), "Speed": L.speed_text(a.get("speed")),
                "VLAN Label": vlan_labels.get(str(a.get("vlan"))) or "" if a.get("vlan") is not None
                else "",
                "Secondary": ("%s %s" % (switches.get(second["switch"], ""), second["port"]))
                if second else ("Seen" if "secondary" in (d.get("networks") or []) else ""),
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
                    item.setToolTip(v)  # in full, if the column truncates it
                if topology.in_standby(d):  # an amplifier in standby: grayed out
                    item.setForeground(self.colors["faint"])
                row.append(item)
            row[columns.index("IP")].setToolTip(", ".join(d.get("ips") or []))
            if a.get("vlan") is not None:  # the VLAN's color and usage
                info = vlan_info.get(str(a["vlan"])) or {}
                paint_vlan(row[columns.index("VLAN Label")], info.get("color"))
                if info.get("usage"):
                    row[columns.index("VLAN Label")].setToolTip(info["usage"])
            # Abbreviated cells, spelled out (a fact or a few words, no more).
            media = _media_clock(d)
            cell_tips = {
                "Clock": "<br>".join(x for x in (
                    ("★ PTP clock leader" if clock.get("role") == "leader" else
                     "PTP clock follower") if clock else "",
                    "Media clock %s" % media.lower() if media else "") if x),
                "Power": "Controlled by ArmoniaPlus DMD" if power == "DMD" else "",
                "Channels": "%s transmit × %s receive" % (d["tx_count"], d["rx_count"])
                if d.get("tx_count") is not None else "",
                "Secondary": "Seen on the secondary network; port unknown"
                if by_column["Secondary"] == "Seen" else "",
            }
            for column, tip in cell_tips.items():
                if tip and column in columns:
                    row[columns.index(column)].setToolTip(tip)
            sev = severity.get(d["id"])
            if sev:
                row[0].setIcon(dot_icon(theme.STATUS[sev]))
            if sev:  # only a problem receives a color and a light; "OK" stays plain
                row[1].setIcon(dot_icon(theme.STATUS[sev]))
                row[1].setForeground(QColor(theme.STATUS[sev]))
            else:
                row[1].setForeground(self.colors["muted"])
            row[1].setData("%d %s" % ({"error": 0, "warning": 1}.get(sev, 2), status), SORT_ROLE)
            if mine:
                row[1].setToolTip(issue_lines(mine))
                row[0].setToolTip("<b>%s</b><br>%s" % (html.escape(d["name"]),
                                                       issue_lines(mine)))
            if sev:  # the Status light flashes, in step with all the others (see _blink_rows)
                self.blinking_rows.append((row, theme.STATUS[sev]))
            m.appendRow(row)
        # A new scan: the selected device remains selected.
        if self.selected and self.selected[0] == "device":
            for row in range(self.devices_proxy.rowCount()):
                if self.devices_proxy.index(row, 0).data(Qt.UserRole) == self.selected[1]:
                    self.devices_table.selectRow(row)
                    break

    def _blink_rows(self, on):
        """Devices with an error (which stops audio and needs attention now) flash their whole
        row; devices with a warning (which does not), only their Status light."""
        for row, color in getattr(self, "blinking_rows", []):
            error = color == theme.STATUS["error"]
            dim = QColor(color)
            dim.setAlpha(255 if on or error else 60)
            row[1].setIcon(dot_icon(dim))
            if not error:
                continue  # (a warning: only its Status light, never the row's colors)
            tint = QColor(color)
            tint.setAlpha(90 if on else 20)
            for item in row:
                if item.data(OWN_COLOR_ROLE):
                    continue  # a cell with its own color (VLAN Label) keeps it
                item.setBackground(QBrush(tint))

    def _fill_flows(self):
        """Fill the Flows grid and the Connections page from the map (only the group shown)."""
        self.routing_view.show_model(self._grouped(self.model))
        self.connections_page.canvas.show_model(self._grouped(self.model), self.colors)

    def _connection_clicked(self, index):
        """A line on the Connections page: that flow's details."""
        flow = self.connections_page.canvas.model["flows"][index]
        for i, f in enumerate(self.model["flows"]):
            if f is flow:
                return self.select("flow", i)

    def _fill_issues(self):
        """Fill the sidebar: problems, groups, devices by type, switches (and the Errors
        window, if it is open)."""
        if self.errors_window is not None and self.errors_window.isVisible():
            self.errors_window.show_model(self._unsuppressed(self._with_offline(self.model)))
        if self.bridge_window is not None and self.bridge_window.isVisible():
            self.bridge_window.set_network(self.model, self.beta_on("bridge"))
        self.sidebar.show_model(
            self._with_offline(self.model), self._severity(),
            lambda d: roles.display(d.get("role")) or KIND_NAMES.get(d["kind"], "Other"),
            lambda d: not self.audio_only(d) and d["kind"] != "self",
            {name: sorted(self.group_ids(name)) for name in self.groups()})

    def _severity(self):
        """{device id: "error" or "warning"}: each device's most severe problem on this map."""
        out = {}
        for issue in self._unsuppressed(self.model)["issues"] if self.model else []:
            if issue.get("device") and issue["severity"] in ("error", "warning"):
                if out.get(issue["device"]) != "error":
                    out[issue["device"]] = issue["severity"]
        return out

    # --- selection ------------------------------------------------------------------------

    def _config_picked(self, item_id):
        """A switch or device chosen in Config's pop-up menu: the selection everywhere."""
        if self.model and any(s["id"] == item_id for s in self.model["switches"]):
            self.select("hub", item_id)
        else:
            self.select("device", item_id)

    def select(self, kind, item_id, center=False):
        """Select an item and show it in the Details panel and on the map: `kind` is "device",
        "hub" (a switch, or the network) or "flow", or None for no selection; `center` moves the
        map to it."""
        if kind == "hub" and not item_id.startswith("__net") and self.model and \
                not any(s["id"] == item_id for s in self.model["switches"]) and \
                self._device(item_id):
            kind = "device"  # a router, access point or switch drawn as a node of its own
        if self.path and (kind, item_id) != self.selected:
            self.path = None  # selecting another item removes the traced path
            self.act_clear_path.setEnabled(False)
            self._apply_overlays()
        if not self._keep_picked or kind != "device" or item_id not in self.picked:
            self.picked = []
            self._anchor = item_id if kind == "device" else None
        if not self._keep_picked or (kind, item_id) != self.selected:
            self.port_shown = None  # (kept only while the same switch is shown again)
        self.selected = (kind, item_id) if kind else None
        if kind in ("device", "hub") and switches.config_has(self.model, item_id):
            self.switches_page.show_switch(item_id)  # the Config page follows the selection
        page = self._page()
        if page != "Network":
            pass  # (the panel stays as the user set it for this page)
        elif kind and self.details_user_hidden:
            self._details_popout()  # the user closed the panel: a separate window instead
        elif kind and not self.details_dock.isVisible() and \
                self.details_dock not in self.narrow_hidden:
            self.details_dock.show()  # an item is selected: show its details
        self.act_flash.setEnabled(False)
        self.act_rename.setEnabled(False)
        if not self.model or not kind:
            self.details.show_html("No Selection", "<p style='color:%s'>Select a device, a "
                                   "switch or a flow.</p>" % self.colors["muted"].name())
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
            if not item_id.startswith("__net") and \
                    not any(s["id"] == item_id for s in self.model["switches"]):
                return self.select(None, None)  # gone since the last scan
            port = self._shown_port(item_id)
            self.details.show_html(*(self._port_html(*port) if port else
                                     self._hub_html(item_id)))
        elif kind == "flow":
            f = self.model["flows"][int(item_id)]
            self.details.show_html("%s → %s" % (f["tx_name"], f["rx_name"]), self._flow_html(f))
        self._highlight()

    def _details_by_user(self, shown):
        """View → Details: the user shows or closes the panel. While it is closed, the
        selection is shown in a small window instead; when it is shown again, the Details
        content returns to the panel. On another page, it adds the panel to that page or
        removes it."""
        if self._page() != "Network":
            self.details_pages = (self.details_pages | {self._page()}) if shown else \
                (self.details_pages - {self._page()})
            self.settings.setValue("detailsPages", sorted(self.details_pages))
            if shown and self.details_dock.widget() is not self.details:
                self.details_dock.setWidget(self.details)
            return
        self.details_user_hidden = not shown
        if shown:
            if self.details_dock.widget() is not self.details:
                self.details_dock.setWidget(self.details)
            if self.details_popup is not None:
                self.details_popup.hide()

    def _details_popout(self):
        """Show the Details content in a small floating window (used while the user has closed
        the panel)."""
        if self.details_popup is None:
            self.details_popup = QDialog(self, Qt.Tool)
            self.details_popup.setWindowTitle("Details")
            self.details_popup.resize(340, 460)
            QVBoxLayout(self.details_popup).setContentsMargins(6, 6, 6, 6)
            top_right = self.mapToGlobal(self.rect().topRight())
            self.details_popup.move(top_right.x() - 360, top_right.y() + 90)
        if self.details.parent() is not self.details_popup:
            self.details_popup.layout().addWidget(self.details)  # moves it out of the panel
        self.details_popup.show()

    def _clicked_off(self):
        """A click on the map's background: clear the selection and hide the Details panel (it
        returns with the next selection)."""
        self.select(None, None)
        self.details_dock.hide()
        if self.details_popup is not None:
            self.details_popup.hide()

    def _highlight(self):
        """Highlight the selection on the map, with the devices it sends to or receives from
        (or the traced path, while there is one)."""
        if self.path and self.model:  # a traced path remains highlighted until cleared
            self.view.map.show_path(self.path)
            return
        if not self.selected or not self.model:
            self.view.map.highlight()
            return
        kind, item_id = self.selected
        if kind == "device" and len(self.picked) > 1:
            self.view.map.highlight(device_id=item_id, also=set(self.picked))
        elif kind == "device":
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

    def _routing_device_opened(self, device_id):
        """A device's name double-clicked in Flows: its Device Settings (a Dante device), as in
        Dante Controller; otherwise its details."""
        d = self._device(device_id)
        if d is None:
            return
        self.select("device", device_id)
        if d.get("dante") and d.get("ips") and not d.get("virtual"):
            self.open_device_settings(device_id)

    def _routing_clicked(self, index):
        """A crosspoint in the routing grid. Between two channels (or streams): connect them,
        or disconnect them if they are connected, as in Dante Controller and Milan Manager.
        Between devices: that flow's details."""
        grid = self.routing_view.routing
        rx, rx_channel = grid.rows[index.row()]
        tx, tx_channel = grid.cols[index.column()]
        if QApplication.keyboardModifiers() & Qt.ControlModifier:  # (⌘ on a Mac)
            return self._route_many(rx, rx_channel, tx, tx_channel)
        if rx_channel is not None and tx_channel is not None:
            on = not routes.connected(self.model, rx, rx_channel, tx, tx_channel)
            self.route(rx, rx_channel, tx, tx_channel, on)
            return
        for i, f in enumerate(self.model["flows"]):
            if f["rx"] == rx and f["tx"] == tx:
                return self.select("flow", i)
        if self._device(rx):
            self.select("device", rx)

    def _route_many(self, rx, rx_channel, tx, tx_channel):
        """Ctrl-click (⌘-click) in the routing grid, as in Dante Controller. On a crosspoint
        between two channels: a diagonal from it (that channel, then each next receive channel
        from each next transmit channel, while both devices have one). Where two devices meet
        (or a device and a channel): channel 1 to 1, 2 to 2, … from there; or, when the two
        already have subscriptions between them, clear them all."""
        grid = self.routing_view.routing
        rx_list = next((c for i, _, c in grid.rx_devices if i == rx), [])
        tx_list = next((c for i, _, c in grid.tx_devices if i == tx), [])
        if not rx_list or not tx_list:
            return
        if rx_channel is None and tx_channel is None:
            linked = {r: t for (r_dev, r, t_dev, t) in grid.links if r_dev == rx and t_dev == tx}
            if linked:
                return self.route_batch([(rx, r, tx, linked[r], False)
                                         for r in rx_list + sorted(set(linked) - set(rx_list))
                                         if r in linked])
        i = rx_list.index(rx_channel) if rx_channel in rx_list else 0
        j = tx_list.index(tx_channel) if tx_channel in tx_list else 0
        todo = [(rx, r, tx, t, True) for r, t in zip(rx_list[i:], tx_list[j:])
                if not routes.connected(self.model, rx, r, tx, t)]
        if todo:
            self.route_batch(todo)

    def route(self, rx, rx_channel, tx, tx_channel, on=True):
        """Connect a receive channel (or stream input) to a transmit channel, or clear it. On
        a saved map, this edits the map (offline editing); otherwise it is sent to the device."""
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
            """On a background thread: send the change, then report back through routeDone;
            then read the receiving device again, to show what it actually did."""
            try:
                self.routeDone.emit(True, self.engine.route(request))
            except Exception as err:  # network errors, a helper process that has exited
                self.routeDone.emit(False, "%s: %s" % (action["text"], err))
                return
            self.reread_device(rx, wait=False)

        threading.Thread(target=work, daemon=True).start()

    # --- offline mode (Scan → Work Offline) ------------------------------------------------

    def set_offline(self, on):
        """Work offline: routing changes, virtual devices and removals apply to the map on
        screen (a design to save), not to the network. Back online: scan, compare the design
        with the network, and offer to send its routing."""
        on = bool(on)
        if on == self.offline_mode:
            return
        if on:
            self._go_offline_quietly()
            self.design_dirty = False
            if self.model is None:
                self.set_model(offline.empty_design())
            elif self.raw_model is not None:
                # The design: a copy (changing it never changes the scanner's map), with the
                # network now as its base (what it is compared against when back online).
                self.raw_model = copy.deepcopy(self.raw_model)
                if "base" not in self.raw_model:
                    self.raw_model["base"] = resolve.snapshot(self.raw_model)
                self.set_model(self.raw_model)
            self.scan_label.setText("Working offline: changes apply to this map, not to the "
                                    "network")
            self.log_page.add([eventlog.entry("info", "Offline", "Working offline")])
        else:
            changed = "base" in (self.raw_model or {})  # (a design: always compared)
            self.pending_design = copy.deepcopy(self.raw_model) if changed else None
            self.pending_name = os.path.basename(self.saved_path) if self.saved_path else \
                "The design"
            self.pending_path = self.saved_path
            self.offline_mode = False
            self.source = None
            statehistory.CLOCK[0] = None  # (the graphs end now again)
            self._sync_offline()
            self.log_page.add([eventlog.entry("info", "Offline", "Back online: scanning")])
            self.rescan()
        self._save_event_log()

    def _go_offline_quietly(self):
        """Enter offline mode without asking or logging (an opened map, a new design)."""
        self.offline_mode = True
        self.busy.hide()
        self._sync_offline()

    def _pause_engine(self):
        """Offline: the scanner sends nothing to the network (no device read, pinged or
        searched for, no switch read) until back online."""
        pause = getattr(self.engine, "pause", None)
        if pause is None:
            return
        try:
            pause(self.offline_mode)
        except (OSError, ValueError) as err:  # (a helper from an older version: it scans on)
            self.log_page.add([eventlog.entry("warning", "Offline", "Could not pause the "
                                              "scanner: %s" % err)])

    def _check_offline(self):
        """Offline, every 10 s: the design compared with the scanner's latest map of the
        network (the status bar shows the conflicts and changes; clicking it goes online)."""
        if not self.offline_mode or not self.engine or self.raw_model is None:
            if self.offline_counts is not None:
                self.offline_counts = None
                self._show_connection()
            return
        try:
            live = (self.engine.status() or {}).get("model")
        except Exception:  # (the scanner not answering: no comparison)
            live = None
        counts = resolve.counts(resolve.compare(self.raw_model, live)) if live else None
        if counts != self.offline_counts:
            self.offline_counts = counts
            self._show_connection()

    def _sync_offline(self):
        """Make Work Offline's checkmark, Rescan's tooltip and the status bar match offline
        mode."""
        self.act_offline.blockSignals(True)
        self.act_offline.setChecked(self.offline_mode)
        self.act_offline.blockSignals(False)
        # Offline, Rescan goes back online (and scans).
        self.act_rescan.setToolTip("Go Online and Rescan" if self.offline_mode else
                                   self._key_tip(self.act_rescan))
        self.act_offline.setToolTip(
            "Go Online: scan, then compare the design with the network" if self.offline_mode
            else "Go Offline: change the map as a design, not the network")
        if hasattr(self, "monitoring_page"):  # (offline: no amplifier is read live)
            self.monitoring_page.set_offline(self.offline_mode)
        if getattr(self, "engine", None) is not None:
            self._pause_engine()
        if all(hasattr(self, a) for a in ("engine_error", "interfaces", "scanning")):
            self._show_connection()

    def new_design(self):
        """Start an empty design, offline: add virtual devices, route them and save it."""
        self.saved_path = None
        self.source = None
        self._go_offline_quietly()
        self.design_dirty = True
        self.first_fit = True
        self.set_model(offline.empty_design())
        self.scan_label.setText("New offline design: add devices with Edit → Add Virtual "
                                "Device")
        self.log_page.add([eventlog.entry("info", "Offline", "New offline design")])
        self._sync_offline()

    def add_virtual(self, switch=None):
        """Add a virtual device to the design (going offline first, if online)."""
        if not self.offline_mode:
            if QMessageBox.question(
                    self, "Add Virtual Device", "Virtual devices are added offline. The map "
                    "becomes a design; the network is not changed until you go online.\n\n"
                    "Work offline now?",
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
        """Context menu → Remove from Design: remove a device from the offline design."""
        d = self._device(device_id)
        if d and offline.remove_device(self.raw_model, device_id):
            self.design_dirty = True
            self.set_model(self.raw_model)
            self.log_page.add([eventlog.entry("info", "Offline", "Removed %s from the design"
                                              % d["name"])])

    def _compare_design(self):
        """Back online: compare the design with the network as scanned."""
        design, self.pending_design = self.pending_design, None
        if design is None or not self.model:
            return
        live = self.raw_model or self.model
        scanned = time.strftime("%H:%M", time.localtime(live.get("generated") or time.time()))
        window = resolvewindow.ResolveWindow(
            design, live, getattr(self, "pending_name", "The design"), scanned, self)
        accepted = window.exec() == QDialog.Accepted and window.todo is not None
        matched = dict(window.chosen) != (design.get("matches") or {})
        if matched:  # (kept in the design: not asked again)
            design["matches"] = dict(window.chosen)
        if not accepted:
            # Stay Offline: back to the design, as it was.
            self.raw_model = None
            self._go_offline_quietly()
            self.design_dirty = True
            self.saved_path = getattr(self, "pending_path", None) or self.saved_path
            self.set_model(design)
            self._save_event_log()
            return
        todo = window.todo
        lines = resolve.pull(design, live, todo)
        entries = [eventlog.entry("info", "Offline", line) for line in lines]
        if todo["push_routes"] or todo["push_settings"]:
            entries.append(eventlog.entry("info", "Offline", "Pushing to the network: %d "
                                          "routing changes, %d device settings" % (
                                              len(todo["push_routes"]),
                                              len(todo["push_settings"]))))
        if todo["waiting"]:
            n = len(todo["waiting"])
            entries.append(eventlog.entry("info", "Offline", "%d route%s kept, waiting for a "
                                          "device not on the network" % (
                                              n, "" if n == 1 else "s")))
            self._keep_waiting(todo["waiting"], getattr(self, "pending_name", "The design"))
        self.log_page.add(entries)
        path = getattr(self, "pending_path", None)
        if (lines or matched) and path:  # (the design, with what was pulled into it)
            try:
                design["base"] = resolve.snapshot(live)
                with open(path, "w") as f:
                    json.dump(design, f, indent=1)
            except OSError as err:
                QMessageBox.warning(self, APP_NAME, "Could not save %s:\n%s" % (path, err))
        if todo["push_routes"]:
            self.route_batch(todo["push_routes"])
        if todo["push_settings"]:
            self._push_settings(todo["push_settings"])
        if todo["push_intercom"]:
            self.push_intercom(todo["push_intercom"])
        self._save_event_log()

    # --- routes waiting for a device ------------------------------------------------------------

    def _load_waiting(self):
        """The waiting routes, kept between uses of the app."""
        try:
            found = json.loads(self.settings.value("waiting_routes") or "[]")
        except (TypeError, ValueError):
            return []
        return [r for r in found if isinstance(r, dict) and
                all(isinstance(r.get(k), str) for k in ("rx", "rx_channel", "tx", "tx_channel"))]

    def _save_waiting(self):
        self.settings.setValue("waiting_routes", json.dumps(self.waiting_routes))

    def _keep_waiting(self, kept, design_name):
        """Add routes kept from a design (one per receive channel: the newest wins)."""
        if not kept:
            return
        keys = {resolve.route_key(r) for r in kept}
        self.waiting_routes = [r for r in self.waiting_routes
                               if resolve.route_key(r) not in keys] + \
            [dict(r, design=design_name) for r in kept]
        self._save_waiting()

    def _check_waiting(self, model):
        """After a scan, online: the waiting routes whose devices are now on the network."""
        found = resolve.ready(self.waiting_routes, model) \
            if not self.offline_mode and not self.source else []
        if [r for r, _c in found] != [r for r, _c in self.waiting_ready]:
            new = {resolve.route_key(r) for r, _c in found} - \
                {resolve.route_key(r) for r, _c in self.waiting_ready}
            self.waiting_ready = found
            if new:
                self.log_page.add([eventlog.entry(
                    "info", "Offline", "%d waiting route%s ready: %s on the network" % (
                        len(new), "" if len(new) == 1 else "s", self._waiting_devices()))])
            self._show_connection()

    def _waiting_devices(self):
        """The devices that the ready waiting routes were waiting for."""
        names = []
        for route, _change in self.waiting_ready:
            names += [route["rx"], route["tx"]]
        return ", ".join(dict.fromkeys(names))

    def _waiting_text(self):
        """"  ·  3 routes waiting: PB-RACK found" for the status bar (click it to open them)."""
        if self.offline_mode or not getattr(self, "waiting_ready", None):
            return ""
        n = len(self.waiting_ready)
        return '  ·  <a href="#" style="color:%s">%d route%s waiting: %s found</a>' % (
            theme.STATUS["info"], n, "" if n == 1 else "s", self._waiting_devices())

    def open_waiting(self):
        """The ready waiting routes in the Offline and Online window: Push or Skip each."""
        live = self.raw_model
        found = list(self.waiting_ready)
        if not found or live is None:
            return
        scanned = time.strftime("%H:%M", time.localtime(live.get("generated") or time.time()))
        window = resolvewindow.ResolveWindow(resolve.waiting_design(live, found), live,
                                             "Waiting Routes", scanned, self, waiting=True)
        if window.exec() != QDialog.Accepted or window.todo is None:
            return  # Later: offered again
        done = set()
        rows = {(r["online_device"]["id"], r["label"]): r for r in window.pages["Routing"]
                if r.get("online_device") and r["change"]}
        for route, change in found:
            row = rows.get((change[0], change[1]))
            if row is None or row["choice"] in ("push", "pull"):  # (made, pushed or skipped)
                done.add(resolve.route_key(route))
                if row is not None and row["choice"] == "pull":
                    self.log_page.add([eventlog.entry("info", "Offline", "Skipped %s %s ← %s %s"
                                                      % (route["rx"], route["rx_channel"],
                                                         route["tx"], route["tx_channel"]))])
        self.waiting_routes = [r for r in self.waiting_routes
                               if resolve.route_key(r) not in done]
        self.waiting_ready = [(r, c) for r, c in self.waiting_ready
                              if resolve.route_key(r) not in done]
        self._save_waiting()
        self._show_connection()
        if window.todo["push_routes"]:
            self.route_batch(window.todo["push_routes"])
        self._save_event_log()

    def _review_intercom_changes(self, device_id):
        """Config → Review Changes…: the changes beside the station's values, in the Offline
        and Online window (Changed / Online, Send | Keep); Send… sends those chosen."""
        page = self.switches_page
        edits = page.intercom_edits.get(device_id) or {}
        live = self.model
        d = next((x for x in (live or {}).get("devices") or [] if x["id"] == device_id), None)
        if not edits or d is None:
            return
        design = copy.deepcopy(live)
        changed = next(x for x in design["devices"] if x["id"] == device_id)
        changed["comms"] = intercomedit.apply(d["comms"], edits)
        design["base"] = resolve.snapshot(live)
        window = resolvewindow.ResolveWindow(design, live, d["name"], parent=self, edits=True)
        if window.exec() != QDialog.Accepted or window.todo is None:
            return  # Keep Editing: the changes stay
        todo = [t for t in window.todo["push_intercom"] if t[1] == routes.dante_name(d)]
        values = intercomedit.values(d["comms"])
        before = {label: values[label][1] for _, _, label, _, _ in todo if label in values}
        if not todo:
            page.sent_changes(device_id, None)
            return
        if self.push_intercom(todo):
            page.sent_changes(device_id, before)

    def _sidebar_device(self, device_id):
        """A device clicked in the side bar: on Config, that device's page there (when Config
        has one); elsewhere, the device on the map."""
        if self.tabs.currentWidget() is self.switches_page and \
                switches.config_has(self.model, device_id):
            self.select("device", device_id)
            self.switches_page.show_switch(device_id)
            return
        self.tabs.setCurrentWidget(self.view)
        self.select("device", device_id, True)

    def _powersoft_login(self, ip):
        """(user, password) for a Powersoft amplifier (its Controls page): the login it
        accepted at the scan, else its own (Device Logins), else the default."""
        options = company.apply_options(dict(self.options or {}), self.active_company())
        return logins.credentials(logins.resolve(options.get("logins"), self.model),
                                  "powersoft", ip, options.get("unica_user") or "powersoft",
                                  options.get("unica_password") or "powersoft")

    def _lacoustics_logins(self, ip):
        """The logins to try on an L-Acoustics device (its Controls page): the factory logins,
        the standard ones and its own (Device Logins)."""
        o = self.options or {}
        return topology.lacoustics_logins(
            o.get("logins"), ip, logins.standard_for("lacoustics", o.get("standard_logins"),
                                                     o.get("standard_for")))

    def push_intercom(self, todo, done=None):
        """Send intercom changes (Config → Review Changes… → Send…, or Push when going online),
        one after another on a thread, each reported in the Log; then read the stations again.
        `done(sent)`: called on the thread with [(ip, label, value)] of the changes sent."""
        if not self._may_change("%d intercom change%s" % (len(todo), "" if len(todo) == 1
                                                          else "s"), "intercom"):
            return False
        o = self.options or {}
        ccm_login = (o.get("ccm_user"), o.get("ccm_password")) if o.get("ccm_user") else None
        standard = logins.standard_for("ccm", o.get("standard_logins"),
                                       o.get("standard_for"))

        def work():
            sent = []
            for ip, name, label, value, reading in todo:
                try:
                    comms.send_change(ip, reading, label, value, o.get("logins"), ccm_login,
                                      standard)
                    sent.append((ip, label, value))
                    self.routeDone.emit(True, "%s %s: %s" % (name, label, value))
                except Exception as err:  # one failure must not stop the rest
                    self.routeDone.emit(False, "%s %s: not sent: %s" % (
                        name, label, comms.error_text(err)))
            if done is not None:
                done(sent)
            state = getattr(self.engine, "state", None)  # (in this process: read again now)
            if sent and state is not None:
                try:
                    state.reread_comms()
                except Exception:  # (read again at the next live check)
                    pass
        threading.Thread(target=work, daemon=True).start()
        return True

    def _push_settings(self, todo):
        """Send device settings chosen in the Offline and Online window (Push), one after
        another on a thread, each reported in the Log."""
        if not self._may_change("%d device setting%s" % (len(todo), "" if len(todo) == 1
                                                         else "s"), "device"):
            return
        from .. import dantesettings

        def work():
            for ip, name, label, method, args in todo:
                try:
                    getattr(dantesettings.DeviceSettings(ip), method)(*args)
                    self.routeDone.emit(True, "%s %s: set" % (name, label))
                except Exception as err:  # one failure must not stop the rest
                    self.routeDone.emit(False, "%s %s: %s" % (name, label, err))
        threading.Thread(target=work, daemon=True).start()

    # --- saving and loading the routing -------------------------------------------------

    def save_routing(self):
        """Save every connection to a file, to load again later (like Milan Manager's network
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
            QMessageBox.warning(self, APP_NAME, "Could not save %s:\n%s" % (path, err))
            return
        self._route_done(True, "saved %d connections to %s" % (len(state["routes"]),
                                                               os.path.basename(path)))

    def load_routing(self, path=None, ask=True):
        """Apply a saved routing to the network (or to a saved map, offline): connect what
        differs, and clear the subscriptions that the file's receivers should not have."""
        if not self.model:
            QMessageBox.information(self, APP_NAME, "No map yet. Wait for the scan, or open a "
                                    "map or design, then open the routing file.")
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
            QMessageBox.warning(self, APP_NAME, "Could not load %s:\n%s" % (path, err))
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
        """Send several routing changes, one after another (a loaded routing)."""
        if self.offline_mode or not self.engine:
            for change in todo:
                self.route(*change)
            return
        if not self._may_change("%d routing change%s" % (
                len(todo), "" if len(todo) == 1 else "s")):
            return

        def work():
            """On a background thread: send each change in turn, reporting each one."""
            changed = []
            for rx, rx_channel, tx, tx_channel, on in todo:
                request = {"rx": rx, "rx_channel": rx_channel, "tx": tx,
                           "tx_channel": tx_channel, "on": on}
                try:
                    self.routeDone.emit(True, self.engine.route(request))
                    changed.append(rx)
                except Exception as err:  # one failure must not stop the rest
                    self.routeDone.emit(False, "%s %s: %s" % (rx, rx_channel, err))
            for rx in dict.fromkeys(changed):  # each receiving device, read again
                self.reread_device(rx, wait=False)

        threading.Thread(target=work, daemon=True).start()

    def _route_done(self, ok, message):
        """A routing change completed (or failed): report it in the status bar and the Log."""
        self.mode_label.setText(("Routing: " if ok else "Routing failed: ") + message)
        self.log_page.add([eventlog.entry("info" if ok else "error", "Routing", message)])
        self._save_event_log()

    def _flow_row_clicked(self, index):
        """A row in a flows table clicked: select that flow."""
        self.select("flow", index.data(Qt.UserRole))

    def _issue_clicked(self, device_id, switch_id):
        """A problem clicked (in the sidebar or the Errors window): its device selected where
        it is shown (Monitoring stays; Config shows its page), else on the map; or its switch's
        ports."""
        if device_id and self._device(device_id):
            if self.tabs.currentWidget() is self.monitoring_page:
                self.select("device", device_id)  # (the Details panel: the page stays)
                return
            self._sidebar_device(device_id)
        elif switch_id:
            self.show_switch(switch_id)

    def _port_errors(self, switch_id, port):
        """A port's errors double-clicked in the sidebar: the port in Config, and what its
        errors are."""
        sw = next((s for s in (self.model or {}).get("switches") or [] if s["id"] == switch_id),
                  None)
        if sw is not None:
            if port not in sw["ports"]:  # (a port given by its name)
                port = next((i for i, p in sw["ports"].items() if p.get("name") == port), port)
            self.show_switch(switch_id, port)
            QTimer.singleShot(0, functools.partial(self.switches_page.show_port_errors, port))

    def _log_clicked(self, device_id, switch_id):
        """A Log entry's Show on Map / Show Ports: its device on the map, or its switch's
        ports."""
        if device_id and self._device(device_id):
            self.tabs.setCurrentWidget(self.view)
            self.select("device", device_id, center=True)
        elif switch_id and any(s["id"] == switch_id for s in self.model["switches"]):
            self.show_switch(switch_id)

    # --- the event log -----------------------------------------------------------------------

    def log_scan(self, model, scanner_lines=()):
        """Record a new scan in the Log: what changed since the previous scan (on the first
        scan since the app started, since the last scan it saw, even in an earlier session), the
        scanner's own warnings, and an entry for a rescan that the user requested."""
        if self.log_last is not None and \
                self.log_last.get("generated") == model.get("generated"):
            return
        self._warn_management(model.get("management"))
        new = eventlog.scanner_entries(scanner_lines, self.scanner_seen, model.get("generated"))
        before = self.log_last
        # The first scan in this session: compare with the last session's map, but only when
        # the Log is kept between sessions (otherwise each session starts afresh, with nothing
        # from before: no devices "went offline" since the last session).
        if before is None and self.prefs.get("keep_log"):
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
        # What the monitoring already logged as it happened is not logged again by the scan.
        heard = self.live_reported
        new += [e for e in eventlog.changes(before, model)
                if not (e.get("device") in heard and (
                    (heard[e["device"]] == "offline" and e["text"].startswith("Went offline")) or
                    (heard[e["device"]] == "online" and e["text"].startswith("Online"))))]
        self.live_reported = {}
        if before is not None:  # (devices new since the last scan, or back: their rows flash)
            NewDevices.shared().add([e["device"] for e in new if e.get("device") and
                                     e["text"].startswith("Online")])
        self._track_offline(before, model)
        self.log_last = model
        if not self.source:  # a live scan: what the next session compares with
            self.settings.setValue("log_last_model", json.dumps(eventlog.compact(model)))
        if new:
            self.log_page.add(new)
            self._save_event_log()

    def _warn_management(self, m):
        """A popup, once for each card and network, when this computer's wired card is not on
        the switch management network (topology.management_check): switches may not answer
        SNMP from it, and the map then shows no ports."""
        if not m or self.source or self.settings.value("management_warning_off") == "1":
            return
        key = repr((m["cards"], m["network"]))
        if key == getattr(self, "_management_shown", None):
            return
        self._management_shown = key
        box = management_box(self, m)
        box.exec()
        if box.never.isChecked():
            self.settings.setValue("management_warning_off", "1")

    def _track_offline(self, before, model):
        """Devices that went offline remain in Errors (the sidebar and the Errors window) until
        they return or the user clears them: they are removed from the map, but not forgotten."""
        if not self.prefs.get("track_offline", True):  # Settings → Errors & Log
            return
        now = {d["id"] for d in model["devices"]}
        present = eventlog.everything(model)  # (a switch now read is no longer a device)
        changed = False
        for dev_id, o in list(self.offline.items()):
            # Returned, or present under another id (renamed, merged with another entry for
            # the same device, or a switch found by its name now read as a switch).
            if dev_id in now or eventlog.still_present(o, present):
                del self.offline[dev_id]
                changed = True
        for d in (before or {}).get("devices") or []:
            if d["id"] not in now and d.get("kind") != "self" and d["id"] not in self.offline \
                    and not eventlog.still_present(d, present):
                self.offline[d["id"]] = {
                    "name": d["name"], "about": eventlog._about(d), "ips": d.get("ips") or [],
                    "macs": d.get("macs") or [],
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
                 "text": "%s went offline%s at %s" % (
                     o["name"], o["about"], time.strftime("%d %b %H:%M",
                                                          time.localtime(o["since"])))}
                for dev_id, o in sorted(self.offline.items(), key=lambda x: -x[1]["since"])]

    def dismiss_offline(self, dev_id=None):
        """Stop showing a device that went offline (or every such device, with None): it went
        offline intentionally."""
        if dev_id is None:
            self.offline.clear()
        else:
            self.offline.pop(dev_id, None)
        self._save_offline()
        if self.model:
            self._fill_issues()

    def _record_states(self):
        """Every amplifier's alarms, for the Status window's history timelines
        (statehistory)."""
        from .. import statehistory, unica
        from .statusview import powersoft_alarms
        for d in (self.model or {}).get("devices", []):
            amp = d.get("unica") or {}
            if amp.get("health"):
                statehistory.record(amp.get("ip") or (d.get("ips") or [None])[0], "alarms",
                                    *powersoft_alarms(amp["health"],
                                                      unica.model_outputs(amp.get("model"))))

    def _log_cleared(self):
        """Clear Log also clears the errors that record events: devices that went offline, and
        the counts so far (a port's input errors, its discards: switch counters only ever
        increase, so each error returns if its count rises again). Problems that the latest scan
        still finds (an unresolved subscription, a VLAN mismatch, a slow port) remain until they
        are resolved."""
        self._save_event_log()
        self.offline.clear()
        self._save_offline()
        if self.live_issues:
            self.live_issues.clear()
            if self.raw_model:
                self.set_model(self.raw_model)
        errorcounts.cleared((self.model or {}).get("issues", []), self.counter_state)
        self.settings.setValue("counter_state", json.dumps(self.counter_state))
        if self.model:
            self._fill_issues()

    def _with_offline(self, model):
        """The map, its issues preceded by the devices that went offline (without the counts
        cleared with the Log that have not increased since); a suppressed issue marked so."""
        before = json.dumps(self.counter_state)
        issues = self.offline_issues() + errorcounts.follow(model["issues"], self.counter_state)
        if json.dumps(self.counter_state) != before:  # (an error came back: its count kept)
            self.settings.setValue("counter_state", json.dumps(self.counter_state))
        if not self.prefs.get("show_notes", True):  # Settings → Errors & Log
            issues = [i for i in issues if i["severity"] in ("error", "warning")]
        issues = [dict(i, suppressed=True) if self._suppressed(i) else i for i in issues]
        return dict(model, issues=self._not_cleared(model, issues))

    def _amp_health(self, device, problems):
        """A Powersoft amp's problems from its tile's live health (None: no longer read): they
        replace the issues from its last health read. A cleared issue is judged again at each
        reading."""
        before = self.amp_health.get(device)
        cleared = any(d == device for _, d in self.cleared)
        if problems is None:
            if before is None:
                return
            self.amp_health.pop(device)
        elif before and before["problems"] == problems and not cleared:
            return
        else:
            self.amp_health[device] = {"problems": problems, "read": time.time()}
        if not self.model:
            return
        self.model = self._with_amp_health(self.model)
        self._redraw()
        self._fill_devices()
        self._fill_issues()

    def _with_amp_health(self, model):
        """The map with each live-read amp's health issues in place of its last health
        read's (those kept aside in "health_read_issues", back when its live reading stops)."""
        if not model:
            return model
        ids = {d["id"] for d in model["devices"]}
        aside = {k: list(v) for k, v in (model.get("health_read_issues") or {}).items()}
        issues = []
        for i in model["issues"]:
            if i.get("live_health"):
                continue
            if i.get("from") == "health" and i.get("device") in self.amp_health:
                aside.setdefault(i["device"], []).append(i)
            else:
                issues.append(i)
        for device in [d for d in aside if d not in self.amp_health]:
            issues += aside.pop(device)
        live = [{"severity": severity, "text": text, "device": device, "from": "health",
                 "live_health": True, "read": entry["read"]}
                for device, entry in self.amp_health.items() if device in ids
                for severity, text in entry["problems"]]
        if not live and not aside and not model.get("health_read_issues"):
            return model
        order = {"error": 0, "warning": 1, "info": 2}
        return dict(model, health_read_issues=aside, issues=sorted(
            live + issues, key=lambda i: order.get(i["severity"], 3)))

    def _suppressed(self, issue):
        return (issue.get("text"), issue.get("device")) in self.suppressed

    def _unsuppressed(self, model):
        """The map without its suppressed issues (for the map's lights and the Devices
        table)."""
        if not self.suppressed and not self.cleared:
            return model
        return dict(model, issues=self._not_cleared(model, [
            i for i in model["issues"] if not self._suppressed(i)], judge=False))

    @staticmethod
    def _read_at(model, issue):
        """The read an issue comes from: its amp's health read, else the map's."""
        return issue.get("read") or model.get("generated")

    def _not_cleared(self, model, issues, judge=True):
        """`issues` without those cleared (Errors → Clear) and not read again since. With
        `judge` (the Errors list's issues), a cleared issue read again is shown again and
        logged ("Still reported"); one gone after a new read is logged ("Not reported
        again")."""
        if not self.cleared or not judge:
            return [i for i in issues if (i.get("text"), i.get("device")) not in self.cleared]
        back, gone = [], []
        now = {(i.get("text"), i.get("device")): i for i in issues}
        for key, at in list(self.cleared.items()):
            issue = now.get(key)
            if issue is None:
                if model.get("generated") != self.cleared_map or \
                        key[1] in self.amp_health:  # (a new map or live reading, without it)
                    gone.append(key)
            elif self._read_at(model, issue) != at:
                back.append(key)
        for key in back + gone:
            del self.cleared[key]
        shown = [i for i in issues if (i.get("text"), i.get("device")) not in self.cleared]
        if back or gone:
            self.log_page.add([eventlog.entry("warning" if key in back else "info", "Errors",
                                              "%s: %s" % ("Still reported" if key in back
                                                          else "Not reported again", key[0]),
                                              device=key[1]) for key in back + gone])
            self.monitoring_page.set_suppressed(self.suppressed | set(self.cleared))
        return shown

    def clear_issues(self, keys):
        """Errors → Clear (or Clear All): hide these issues until their device is read again
        (an amp's health is read again now), to see if they come back."""
        if not self.model:
            return
        issues = {(i.get("text"), i.get("device")): i for i in self.model["issues"]}
        self.cleared_map = self.model.get("generated")
        for key in keys:
            if key in issues:
                self.cleared[key] = self._read_at(self.model, issues[key])
        self.log_page.add([eventlog.entry("info", "Errors", "Cleared: %s" % text, device=device)
                           for text, device in keys])
        self.monitoring_page.set_suppressed(self.suppressed | set(self.cleared))
        for device in {d for _, d in keys if d}:
            self.reread_device(device)
        self._redraw()
        self._fill_devices()
        self._fill_issues()

    def suppress_issue(self, text, device, on):
        """Errors → Suppress (or Stop Suppressing): one issue, for this session. A suppressed
        issue is listed under Suppressed, not counted, and does not color its device."""
        key = (text, device)
        if on:
            self.suppressed.add(key)
        else:
            self.suppressed.discard(key)
        self.log_page.add([eventlog.entry("info", "Errors", "%s: %s" % (
            "Suppressed" if on else "No longer suppressed", text))])
        self.monitoring_page.set_suppressed(self.suppressed | set(self.cleared))
        if self.model:
            self._redraw()
            self._fill_devices()
            self._fill_issues()

    def _save_event_log(self):
        """Remember the Log (for the next session)."""
        self.settings.setValue("event_log", json.dumps(eventlog.keep(self.log_page.entries)))
        from .. import statehistory
        self.settings.setValue("state_history", json.dumps(statehistory.dump()))

    def _save_log_csv(self, entries):
        """Export the Log (the entries it shows) to Excel or CSV."""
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
            QMessageBox.warning(self, APP_NAME, "Could not save %s:\n%s" % (path, err))

    def _comms_on(self, options):
        """Whether intercom systems are read: Settings → Beta → Intercom Systems, with Beta on
        (and always on the intercom demo, --demo comms, which exists to show them)."""
        return bool(options.get("demo") == "comms" or
                    (self.prefs.get("beta") and options.get("comms")))

    def open_in_config(self, item_id):
        """A device or switch double-clicked on the map: its page in Config (a switch, an
        intercom, L-Acoustics or Dante device, or one found but not read: why); any other
        device is only selected."""
        model = self.model or {}
        if any(s["id"] == item_id for s in model.get("switches") or []):
            self.show_switch(item_id)
            return
        self.select("device", item_id)
        if switches.config_has(model, item_id):  # (also one found but not read: why)
            self.switches_page.show_switch(item_id)
            self.tabs.setCurrentWidget(self.switches_page)

    def show_switch(self, switch_id, port=None):
        """The Config page, on this switch's ports and VLANs (and on one port, selected in
        the table and on the front panel view)."""
        self.switches_page.show_switch(switch_id)
        self.tabs.setCurrentWidget(self.switches_page)
        self.select("hub", switch_id)
        if port is not None:
            QTimer.singleShot(0, lambda: self.switches_page.select_port(port))

    # --- the user's labels for devices -----------------------------------------------------

    @staticmethod
    def label_key(device):
        """The key under which a label is stored: the device's first MAC address (unchanged
        across rescans and new IP addresses), otherwise its own name."""
        macs = device.get("macs") or []
        return macs[0].lower() if macs else "name:" + (device.get("original_name") or
                                                       device["name"])

    def labels(self):
        """{label key: label}: the names that the user has given to devices."""
        try:
            return json.loads(self.settings.value("labels") or "{}")
        except (TypeError, ValueError):
            return {}

    def placements(self):
        """Devices that the user has placed under an unmanaged switch or access point:
        {device key: the key of the device it is placed under}."""
        try:
            return json.loads(self.settings.value("placements") or "{}")
        except (TypeError, ValueError):
            return {}

    def place(self, device, gear=None):
        """Place a device under a router, access point or switch drawn as a node (None: back
        to where the scan found it). Stored by MAC address, like labels."""
        placements = self.placements()
        key = self.label_key(device)
        if gear is None:
            placements.pop(key, None)
        else:
            placements[key] = self.label_key(gear)
        self.settings.setValue("placements", json.dumps(placements))
        self.set_model(self.raw_model)

    def _labeled(self, model):
        """The model with the user's labels as the devices' names (their own names kept as
        original_name), and the user's placements (placed_under: a network device's id)."""
        if not model:
            return model
        vlan_info = self.vlan_info()
        if vlan_info:  # Settings → Switches → VLANs: each VLAN's label, color and usage
            model = dict(model, switches=[
                dict(s, vlans={vid: dict(v, label=vlan_info.get(str(vid), {}).get("label", ""),
                                         color=vlan_info.get(str(vid), {}).get("color", ""),
                                         usage=vlan_info.get(str(vid), {}).get("usage", ""))
                               for vid, v in (s.get("vlans") or {}).items()})
                for s in model.get("switches", [])], vlan_info=vlan_info)
        model = self._remembered(model)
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

    def _remembered(self, model):
        """The model with each device found without a name ("Microchip Technology device":
        known only from a switch's MAC table, or not answering for its name) named as in an
        earlier scan, by its MAC (remembered_name: True), when Settings → Errors & Log →
        Unnamed Devices is on. The names found are always remembered."""
        try:
            known = json.loads(self.settings.value("known_names") or "{}")
        except (TypeError, ValueError):
            known = {}
        before = dict(known)
        devices = []
        for d in model["devices"]:
            macs = [m.lower() for m in d.get("macs") or []]
            if d.get("kind") == "self" or not macs:
                devices.append(d)
            elif topology.unresolved(d):
                name = next((known[m] for m in macs if m in known), None) \
                    if self.prefs.get("earlier_names") else None
                devices.append(dict(d, name=name, remembered_name=True) if name else d)
            else:
                for mac in macs:
                    if known.get(mac) != d["name"]:
                        known.pop(mac, None)
                        known[mac] = d["name"]
                devices.append(d)
        if known != before:
            if len(known) > KNOWN_NAMES:  # (the most recent kept)
                known = dict(list(known.items())[-KNOWN_NAMES:])
            self.settings.setValue("known_names", json.dumps(known))
        names = {d["id"]: d["name"] for d in devices if d.get("remembered_name")}
        if not names:
            return model
        return dict(model, devices=devices, flows=[
            dict(f, tx_name=names.get(f["tx"], f["tx_name"]),
                 rx_name=names.get(f["rx"], f["rx_name"])) for f in model["flows"]])

    def vlan_info(self):
        """{VLAN number as text: {"label", "color", "usage"}}: Settings → Switches → VLANs
        over the company profile's, field by field."""
        try:
            own = json.loads(self.prefs.get("vlan_labels") or "{}")
        except ValueError:
            own = {}
        info = {k: dict(v) for k, v in ((self.active_company() or {}).get("vlan_info")
                                        or {}).items()}
        for vid, value in (own if isinstance(own, dict) else {}).items():
            info.setdefault(str(vid), {}).update(company.vlan_entry(value))
        return {k: v for k, v in info.items() if v}

    def vlan_labels(self):
        """{VLAN number as text: label} (see vlan_info)."""
        return {k: v["label"] for k, v in self.vlan_info().items() if v.get("label")}

    def rename(self, device_id=None):
        """Give a device a label of the user's choice; an empty label restores the device's
        own name."""
        if not device_id:
            if not self.selected or self.selected[0] != "device":
                return
            device_id = self.selected[1]
        d = self._device(device_id)
        if not d:
            return
        own = d.get("original_name") or d["name"]
        text, ok = QInputDialog.getText(
            self, "Rename Device", "Label for %s (empty: device name):" % own,
            QLineEdit.Normal, d["name"] if d.get("original_name") else "")
        if not ok:
            return
        self.set_label(d, text.strip())

    def set_label(self, device, text):
        """Give `device` the label `text` (empty, or its own name, restores its own name)."""
        labels = self.labels()
        key = self.label_key(device)
        if text and text != (device.get("original_name") or device["name"]):
            labels[key] = text
        else:
            labels.pop(key, None)
        self.settings.setValue("labels", json.dumps(labels))
        self.set_model(self.raw_model)

    # --- context menus ----------------------------------------------------------------------

    @staticmethod
    def _copy(text):
        """Put `text` on the clipboard."""
        QApplication.clipboard().setText(text)

    @staticmethod
    def _open_web(ip, device=None):
        """Open the device's web page in the browser: http://ip/, or for a Clear-Com station
        that asks for a login, the page where its login holds (ccm.web_page)."""
        url = "http://%s/" % ip
        if device and (device.get("comms") or {}).get("system") == "ccm":
            from .. import ccm
            url = ccm.web_page(ip, (device.get("comms") or {}).get("model") or
                               device.get("model") or device.get("host"))
        QDesktopServices.openUrl(QUrl(url))

    def _device_menu(self, device_id, pos, show=True):
        """A device's context menu at `pos`. Returns the chosen action, or the menu itself if
        `show` is False (for the self-test)."""
        d = self._device(device_id)
        if not d:
            return
        if len(self.picked) > 1 and device_id in self.picked:
            return self._picked_menu(pos, show)
        self.select("device", device_id)
        menu = QMenu(self)
        # Its name, and its front panel.
        menu.addAction("Rename…", lambda: self.rename(device_id))
        if d["kind"] in topology.AUDIO_KINDS and self.act_pa.isChecked():
            menu.addAction("Set Cable Tape…", lambda: self.set_cable_tape(device_id))
        if d.get("original_name"):
            menu.addAction("Restore Name “%s”" % d["original_name"], lambda: self.set_label(d, ""))
        flash = menu.addAction("Flash Front Panel", self.flash)
        flash.setEnabled(bool(d.get("identify")))
        if d.get("unica"):
            menu.addAction("Turn On", lambda: self.amp_power([device_id], True))
            menu.addAction("Standby", lambda: self.amp_power([device_id], False))
        if d.get("dante"):
            settings = menu.addAction("Device Settings…",
                                      lambda: self.open_device_settings(device_id))
            settings.setEnabled(bool(d.get("ips")) and not d.get("virtual"))
        # Network Tools, on this device.
        tools = menu.addMenu("Network Tools")
        for text, kind in (("Ping", "ping"), ("Traceroute", "traceroute"),
                           ("Look Up Name", "lookup")):
            act = tools.addAction(text, lambda k=kind: self.tool(k, d["name"], _main_ip(d)))
            act.setEnabled(bool(d.get("ips")))
        tools.addSeparator()
        tools.addAction("Trace Path To…", lambda: self.trace_path(device_id))
        # Move Under: draw it under a router, access point or unmanaged switch on the map.
        gear = [g for g in self.model["devices"] if g["kind"] == "network" and g["id"] != d["id"]]
        if gear and d["kind"] != "network":
            move = menu.addMenu("Move Under")
            for g in sorted(gear, key=lambda g: natural_key(g["name"])):
                kind = roles.display(g.get("role")) or KIND_NAMES["network"]
                act = move.addAction("%s  (%s)" % (g["name"], kind),
                                     lambda g=g: self.place(d, g))
                act.setCheckable(True)
                act.setChecked(d.get("placed_under") == g["id"])
            if d.get("placed_under"):
                move.addSeparator()
                move.addAction("Restore Original Location", lambda: self.place(d, None))
        # Groups: checked for the groups that it belongs to.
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
                menu.addAction("Open Web Page (%s)" % ip, lambda ip=ip: self._open_web(ip, d))
        # Where else to see it.
        menu.addSeparator()
        on_map = menu.addAction("Show on Map", lambda: self.show_on_map(device_id))
        on_map.setEnabled(device_id in self.view.map.rows or device_id in self.view.map.hubs)
        menu.addAction("Show in Devices", lambda: self._show_in_devices(device_id))
        if self.offline_mode:
            menu.addSeparator()
            menu.addAction("Remove from Design", lambda: self.remove_virtual(device_id))
        if switches.config_has(self.model, device_id):
            menu.addAction("Show Config", lambda: self.show_switch(device_id))
        # Two network ports of one unit (a station's management and Dante ports): one device.
        menu.addSeparator()
        if d.get("joined"):
            menu.addAction("Separate Devices",
                           functools.partial(self.separate_devices, device_id))
        else:
            same = menu.addAction("Same Device As…",
                                  functools.partial(self.same_device_as, device_id))
            same.setEnabled(bool(d.get("macs")))
        if d["attachments"]:
            menu.addAction("Show Switch Port", lambda: self.show_switch(
                topology.primary_attachment(d)["switch"],
                topology.primary_attachment(d).get("if")))
        return menu.exec(pos) if show else menu

    _keep_picked = False

    # --- updates, What's New and the tour ----------------------------------------------------

    def check_for_updates(self, manual=True, beta=None):
        """Help → Check for Updates… (manual: says so when there is none), or the automatic
        check (at start-up and once a day): a newer release offered in the update window,
        unless the user skipped that one."""
        from . import updatewindow
        if beta is None:
            beta = bool(self.prefs_now().get("beta_updates"))
        checker = updatewindow.Checker(self)
        self._checker = checker  # (kept until it answers)

        def found(rel):
            if not manual and rel.get("tag_name") == self.settings.value("skipped_update"):
                return
            dialog = updatewindow.UpdateWindow(rel, self)
            dialog.skipped.connect(lambda tag: self.settings.setValue("skipped_update", tag))
            dialog.setAttribute(Qt.WA_DeleteOnClose)
            dialog.show()
        checker.found.connect(found)
        if manual:
            checker.none.connect(lambda: QMessageBox.information(
                self, "Check for Updates", "Network Mapper %s is the newest version." %
                __version__))
            checker.failed.connect(lambda text: QMessageBox.warning(
                self, "Check for Updates", "Could not check for updates: %s" % text))
        checker.check(beta)

    def whats_new(self, quiet=False):
        """Help → What's New: this version's release notes (from GitHub). `quiet`: shown at
        the first start of a new version: nothing is said when there are no notes."""
        from . import updatewindow
        fetcher = updatewindow.NotesFetcher(self)
        self._notes_fetcher = fetcher  # (kept until it answers)

        def show(rel):
            if not rel and quiet:
                return
            if not rel:
                QMessageBox.information(self, "What's New", "The notes for version %s could "
                                        "not be read. They are on the Releases page." %
                                        __version__)
                return
            window = updatewindow.NotesWindow(rel, self)
            window.setAttribute(Qt.WA_DeleteOnClose)
            window.show()
        fetcher.done.connect(show)
        fetcher.fetch(__version__)

    def take_tour(self):
        """Help → Take the Tour, or Take the Tour on the first start."""
        from . import tour
        if getattr(self, "_tour", None) is not None:
            return
        self._tour = tour.Tour(self)
        self._tour.never.setChecked(self.settings.value("tour_done", False, type=bool))
        self._tour.finished.connect(self._tour_ended)
        self._tour.start()

    def _tour_ended(self):
        """Taken to its end, or "Don't show again": not offered at the start again."""
        done = self._tour.completed or self._tour.never.isChecked()
        self.settings.setValue("tour_done", done)
        self._tour = None

    def first_start(self):
        """After the window opens: until the tour is taken to its end (or "Don't show again"
        is checked), the welcome and the offer of the tour; else, on the first start of a new
        version, its What's New. Then the update check, at once and once a day."""
        from . import tour
        if self.card_dialog is not None:  # (the network card is chosen first)
            QTimer.singleShot(1000, self.first_start)
            return
        last = self.settings.value("last_version")
        self.settings.setValue("last_version", __version__)
        if not self.settings.value("tour_done", False, type=bool):
            welcome = tour.Welcome(self)
            taken = welcome.exec() == QDialog.Accepted
            if welcome.never.isChecked():
                self.settings.setValue("tour_done", True)
            if taken:
                self.take_tour()
        elif last is not None and str(last) != __version__:
            self.whats_new(quiet=True)  # (not on the first start that keeps the version)
        if self.prefs_now().get("check_updates", True):
            QTimer.singleShot(3000, lambda: self.check_for_updates(manual=False))
        self._update_timer = QTimer(self)
        self._update_timer.setInterval(24 * 3600 * 1000)
        self._update_timer.timeout.connect(
            lambda: self.prefs_now().get("check_updates", True) and
            self.check_for_updates(manual=False))
        self._update_timer.start()

    def ports_open(self):
        """The devices whose ports are shown under them on the map (by their MACs)."""
        try:
            found = json.loads(self.settings.value("ports_open") or "[]")
        except ValueError:
            found = []
        return [str(m) for m in found] if isinstance(found, list) else []

    def rows_closed(self):
        """The map's closed groups (devices on one switch port or MAC): their keys."""
        try:
            found = json.loads(self.settings.value("rows_closed") or "[]")
        except ValueError:
            found = []
        return [str(k) for k in found] if isinstance(found, list) else []

    def toggle_group_rows(self, key):
        """A header row on the map (devices on one switch port or MAC): close the group, or
        open it."""
        closed = self.rows_closed()
        closed = [k for k in closed if k != key] if key in closed else closed + [key]
        self.settings.setValue("rows_closed", json.dumps(closed))
        if self.raw_model:
            self.set_model(self.raw_model)

    def toggle_ports(self, device_id):
        """The triangle on a device with several network ports: show its ports under it on
        the map, or hide them."""
        d = self._device(device_id)
        if not d or not d.get("macs"):
            return
        opened = self.ports_open()
        mac = d["macs"][0]
        opened = [m for m in opened if m not in d["macs"]] if set(d["macs"]) & set(opened) \
            else opened + [mac]
        self.settings.setValue("ports_open", json.dumps(opened))
        self.select("device", device_id)
        if self.raw_model:
            self.set_model(self.raw_model)

    def add_to_selection(self, device_id):
        """Command- or Shift-click on the map: add the device to the selection, or take it out
        if it is in it."""
        ids = list(self.picked) or ([self.selected[1]] if self.selected and
                                    self.selected[0] == "device" and
                                    self._device(self.selected[1]) else [])
        if device_id in ids:
            ids.remove(device_id)
        else:
            ids.append(device_id)
        self._anchor = device_id
        if len(ids) <= 1:
            self.select("device", ids[0]) if ids else self.select(None, None)
            return
        self._show_picked(ids)

    def select_range(self, device_id):
        """Shift-click on the map: every device from the last one clicked (the anchor) to
        this one, in map order (switch by switch, row by row). Another Shift-click moves the
        end of the range; a plain or Command-click sets a new anchor."""
        order = list(self.view.map.rows)  # (laid out switch by switch, row by row)
        anchor = getattr(self, "_anchor", None)
        if anchor not in order:
            anchor = self.selected[1] if self.selected and self.selected[0] == "device" \
                else None
        if anchor not in order or device_id not in order:
            self.select("device", device_id)
            return
        a, b = order.index(anchor), order.index(device_id)
        ids = order[min(a, b):max(a, b) + 1]
        if b < a:
            ids.reverse()  # (the anchor first)
        if len(ids) == 1:
            self.select("device", device_id)
            self._anchor = anchor
            return
        self._show_picked(ids)
        self._anchor = anchor

    def _show_picked(self, ids):
        """Several devices selected: marked on the map, listed in the Details panel."""
        self.picked = list(ids)
        self.selected = ("device", ids[-1])
        self.view.map.highlight(device_id=ids[-1], also=set(ids))
        self.act_flash.setEnabled(False)
        self.act_rename.setEnabled(False)
        names = [esc(self._device(i)["name"]) for i in ids if self._device(i)]
        self.details.show_html(
            "%d Devices Selected" % len(names),
            "<p>%s</p><p style='color:%s'>Right-click one of them for Groups and Same "
            "Device.</p>" % ("<br>".join(names), self.colors["muted"].name()))

    def _picked_menu(self, pos, show=True):
        """The context menu for several selected devices: groups, and one device."""
        ids = [i for i in self.picked if self._device(i)]
        devices = [self._device(i) for i in ids]
        menu = QMenu(self)
        groups = self.groups()
        in_groups = menu.addMenu("Add to Group")
        for name in sorted(groups, key=natural_key):
            in_groups.addAction(name, lambda name=name: [
                self.set_in_group(name, d, True) for d in devices])
        if groups:
            in_groups.addSeparator()
        in_groups.addAction("New Group with These Devices…", lambda: self.new_group(ids))
        if groups:
            out = menu.addMenu("Remove from Group")
            for name in sorted(groups, key=natural_key):
                act = out.addAction(name, lambda name=name: [
                    self.set_in_group(name, d, False) for d in devices])
                act.setEnabled(any(self.label_key(d) in groups[name] for d in devices))
        menu.addSeparator()
        same = menu.addAction("Same Device", lambda: self.same_device(ids))
        same.setToolTip("Show the selected devices as one device (network ports of one unit)")
        same.setEnabled(all(d.get("macs") for d in devices))
        if any(d.get("joined") for d in devices):
            menu.addAction("Separate Devices", lambda: [
                self.separate_devices(d["id"]) for d in devices if d.get("joined")])
        menu.addSeparator()
        menu.addAction("Copy Names", lambda: self._copy("\n".join(d["name"] for d in devices)))
        return menu.exec(pos) if show else menu

    def same_device(self, device_ids):
        """The selected devices are one unit: shown as one device from now on (kept by their
        MAC addresses)."""
        devices = [self._device(i) for i in device_ids]
        devices = [d for d in devices if d and d.get("macs")]
        if len(devices) < 2:
            return
        macs = {m for d in devices for m in d["macs"]}
        pairs = [p for p in self.same_devices() if not set(p) & macs]
        first = devices[0]["macs"][0]
        self.picked = []
        self._save_same_devices(pairs + [(first, d["macs"][0]) for d in devices[1:]])

    def same_devices(self):
        """The devices joined with Same Device As…: [(MAC, MAC)]."""
        try:
            pairs = json.loads(self.settings.value("same_devices") or "[]")
        except ValueError:
            pairs = []
        return [tuple(p) for p in pairs if isinstance(p, list) and len(p) == 2]

    def _save_same_devices(self, pairs):
        self.settings.setValue("same_devices", json.dumps([list(p) for p in pairs]))
        if self.raw_model:
            self.set_model(self.raw_model)

    def same_device_as(self, device_id):
        """Right-click → Same Device As…: this device and another are one unit (two network
        ports of it): shown as one device, from now on (kept by their MAC addresses)."""
        d = self._device(device_id)
        if not d or not d.get("macs"):
            return
        others = sorted((o for o in self.model["devices"]
                         if o["id"] != device_id and o.get("macs") and not o.get("joined")),
                        key=lambda o: L.natural_key(o["name"]))
        labels = ["%s  (%s)" % (o["name"], ", ".join(o.get("ips") or o["macs"]))
                  for o in others]
        if not labels:
            return
        choice, ok = QInputDialog.getItem(
            self, "Same Device As", "%s is the same device as:" % d["name"], labels, 0, False)
        if not ok or choice not in labels:
            return
        other = others[labels.index(choice)]
        pairs = [p for p in self.same_devices()
                 if not set(p) & set(d["macs"] + other["macs"])]
        self._save_same_devices(pairs + [(d["macs"][0], other["macs"][0])])

    def separate_devices(self, device_id):
        """Right-click → Separate Devices: undo Same Device As (or the station option, until
        it is turned off: Settings → Beta)."""
        d = self._device(device_id)
        if not d or not d.get("joined"):
            return
        macs = set(d.get("macs") or [])
        self._save_same_devices([p for p in self.same_devices() if not set(p) & macs])

    def moved(self):
        """The switches dragged on the map: {switch id: (dx, dy)} from where the layout puts
        them, each moving everything under it too."""
        try:
            found = json.loads(self.settings.value("map_moved") or "{}")
        except (TypeError, ValueError):
            return {}
        return {k: tuple(v) for k, v in found.items()
                if isinstance(v, list) and len(v) == 2} if isinstance(found, dict) else {}

    def _hub_moved(self, hub_id, dx, dy):
        """A switch dragged by its title bar: keep it there (with everything under it), added
        to any earlier move, and draw the map again with its lines following."""
        moved = self.moved()
        old = moved.get(hub_id, (0, 0))
        moved[hub_id] = (round(old[0] + dx), round(old[1] + dy))
        self.settings.setValue("map_moved", json.dumps(moved))
        self._redraw()

    def reset_moved(self, hub_id=None):
        """Put one dragged switch (`hub_id`), or every one, back where the layout puts it."""
        moved = self.moved()
        if hub_id is None:
            moved = {}
        else:
            moved.pop(hub_id, None)
        self.settings.setValue("map_moved", json.dumps(moved))
        self._redraw(fit=hub_id is None)

    def _device_dropped(self, device_id, hub_id):
        """A device dragged onto a node on the map: place it under that node, if it is a
        router, access point or unmanaged switch (managed switches report their ports
        themselves)."""
        d, gear = self._device(device_id), self._device(hub_id)
        if d and gear and gear["kind"] == "network" and d["kind"] != "network":
            self.place(d, gear)
            self.select("device", device_id)
        elif d:
            self.mode_label.setText("Drop on a router, access point or unmanaged switch to place "
                                    "the device there")

    def show_on_map(self, device_id):
        """Show the map, centered on the device, which is selected and briefly flashes a ring
        so that it can be seen."""
        self.tabs.setCurrentWidget(self.view)
        self.select("device", device_id, True)
        QTimer.singleShot(50, lambda: self.view.pulse(device_id))

    def _show_in_devices(self, device_id):
        """Show the Devices page, with the device's row selected and in view, and the table
        focused (so that the selection is shown at full strength)."""
        self.search_field.clear()
        self.tabs.setCurrentIndex(PAGES.index("Devices"))
        for row in range(self.devices_proxy.rowCount()):
            index = self.devices_proxy.index(row, 0)
            if index.data(Qt.UserRole) == device_id:
                self.devices_table.selectRow(row)
                self.devices_table.scrollTo(index, QAbstractItemView.PositionAtCenter)
                self.devices_table.setFocus()
                self.select("device", device_id)
                break

    def _hub_menu(self, hub_id, pos, show=True):
        """A switch's context menu at `pos` (network equipment drawn as a node receives the
        device menu, the network node the background menu). Returns as _device_menu does."""
        if hub_id.startswith("__net"):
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
        if hub_id in self.moved():
            menu.addAction("Reset Position", lambda: self.reset_moved(hub_id))
        menu.addSeparator()
        menu.addAction("Copy Name", lambda: self._copy(s["name"]))
        menu.addAction("Copy IP Address", lambda: self._copy(s["ip"]))
        if s.get("mac"):
            menu.addAction("Copy MAC Address", lambda: self._copy(s["mac"]))
        menu.addSeparator()
        menu.addAction("Open Web Page (%s)" % s["ip"], lambda: self._open_web(s["ip"]))
        return menu.exec(pos) if show else menu

    def _background_menu(self, pos, show=True):
        """The map background's context menu: zoom, find, rescan, offline design and export.
        Returns as _device_menu does."""
        menu = QMenu(self)
        for act in (self.act_fit, self.act_zoom_in, self.act_zoom_out, self.act_reset_moved):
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

    def _zoom(self, factor):
        """Zoom In / Zoom Out: the map, or on Monitoring its tiles."""
        if self._page() == "Monitoring":
            self.monitoring_page.zoom(factor)
        else:
            self.view.zoom(factor)

    def _zoom_to_fit(self):
        """Zoom to Fit (Ctrl / Cmd 0): the map, or on Monitoring its tiles."""
        if self._page() == "Monitoring":
            self.monitoring_page.zoom_to_fit()
        else:
            self.view.fit()

    def _fill_monitoring(self):
        """The Monitoring page, from the map: the amplifiers' zones and sides from the naming
        profile, their cable tape (as in PA View) and the tape style (Settings → PA View)."""
        if not self.model:
            self.monitoring_page.set_model(None)
            self.switches_page.set_tapes({})
            return
        profile = self.naming_profile if self.act_use_profile.isChecked() else None
        codes = self._pa_codes()
        self.switches_page.set_tapes(codes.get("amps") or {})  # (Config: the amp's cable tape)
        # The switches in the map's colors: in PA View their cable tape (in the amplifiers'
        # tape style, Settings → PA View), else the switch color.
        pa = self.view_mode == "pa"
        style = self.prefs.get("monitor_tape") or "split"
        self.monitoring_page.set_model(self.model, profile, codes.get("amps") or {}, style,
                                       codes.get("switches") if pa else None, style)

    def _monitoring_activated(self, item_id):
        """A device clicked in Monitoring: its Controls page in Config (a switch: its ports)."""
        if any(s["id"] == item_id for s in (self.model or {}).get("switches") or []):
            self.show_switch(item_id)
            return
        # (selected too: a map update shows the selection in Config, so the one selected
        # before would come back)
        self.select("device", item_id)
        self.switches_page.show_device_section(item_id, "Controls")
        self.tabs.setCurrentWidget(self.switches_page)

    def _link_clicked(self, link):
        """A link clicked in the Details panel: "rename:<id>" renames a device, "switch:<id>"
        shows a switch's ports, "config:<section>:<id>" a device's section in Config."""
        if link.startswith("rename:"):
            self.rename(link[len("rename:"):])
        elif link.startswith("switch:"):
            self.show_switch(link[len("switch:"):])
        elif link.startswith("config:"):  # "config:<section>:<device id>"
            section, _, item_id = link[len("config:"):].partition(":")
            self.switches_page.show_device_section(item_id, section)
            self.tabs.setCurrentWidget(self.switches_page)

    # --- the ISP node (Settings → Map → ISP / WAN) -----------------------------------------

    def _internet_state(self):
        """What is currently known about the WAN connection (simulated for the demo; nothing
        when offline or on a saved map)."""
        if self.options.get("demo"):
            return dict(wan.DEMO)
        if self.offline_mode or self.source:
            return {}
        return self.wan.state()

    def _internet_title(self, state):
        """The ISP node's name, with the provider: "ISP · Demo ISP"."""
        return "ISP · %s" % state["isp"] if state.get("isp") else "ISP"

    def _internet_subtitle(self, state):
        """The ISP node's line under its name: the WAN address and latency, or a note that
        the WAN is down."""
        if state.get("up") is False:
            return "WAN down: no response"
        parts = ["WAN " + state["ip"] if state.get("ip") else None]
        if state.get("ms") is not None:
            parts.append("%.0f ms" % state["ms"] + (" · %d%% lost" % round(state["loss"] * 100)
                                                    if state.get("loss") else ""))
        return "  ·  ".join(p for p in parts if p) or "Checking…"

    def _with_internet(self, model):
        """The map's model with the ISP node under the router (Settings → Map → ISP / WAN),
        when there is a router and the network is live (or the demo)."""
        if not model or not self.act_internet.isChecked() or self.offline_mode or \
                self.source or not self.view.map.gear_nodes:
            return model
        router = next((d for d in model["devices"] if d["kind"] == "network" and
                       (d.get("role") or "") == "Router"), None)
        if router is None:
            return model
        state = self._internet_state()
        self.wan_shown = (self._internet_title(state), self._internet_subtitle(state))
        node = {"id": INTERNET, "name": self.wan_shown[0], "kind": "network",
                "role": "Internet",
                "ips": [state["ip"]] if state.get("ip") else [], "attachments": [], "macs": [],
                "subtitle": self.wan_shown[1]}
        link = {"a": {"switch": router["id"], "if": None, "port": "WAN"},
                "b": {"switch": INTERNET, "if": None, "port": None}, "speed": None,
                "source": "gear"}
        return dict(model, devices=list(model["devices"]) + [node],
                    links=list(model["links"]) + [link])

    def _internet_toggled(self, *_args):
        """ISP / WAN turned on or off: remember it, start or stop monitoring, and redraw."""
        self.settings.setValue("show_internet", self.act_internet.isChecked())
        self._watch_internet()
        if self.model:
            self._redraw()

    def _watch_internet(self):
        """Monitor the WAN connection while the ISP node is shown on a live network."""
        live = self.act_internet.isChecked() and self.model and not self.offline_mode and \
            not self.source and not self.options.get("demo") and self.view.map.gear_nodes
        if live:
            if self.wan.running:
                self.wan.refresh_info()
            self.wan.start()
        else:
            self.wan.stop()

    def _take_internet(self):
        """The WAN connection's latest state, onto the ISP node, and its outages and recoveries
        into the Log (every poll)."""
        for severity, text in self.wan.take_events():
            self.log_page.add([eventlog.entry(severity, "WAN", text)])
            self._save_event_log()
        item = self.view.map.hubs.get(INTERNET)
        if item is None:
            return
        state = self._internet_state()
        shown = (self._internet_title(state), self._internet_subtitle(state))
        if shown != self.wan_shown:  # the provider's name arrives shortly after the map
            self.wan_shown = shown
            item.title, item.subtitle = shown
            item.hub.data.update(name=shown[0], subtitle=shown[1])
            item.setToolTip(item._tooltip(item.hub.data))
            item.update()

    def _internet_html(self):
        """The Details panel for the ISP node: (title, HTML)."""
        state = self._internet_state()
        rows = [("WAN Status", "Down: no response" if state.get("up") is False else
                 "Up" if state.get("up") or state.get("ms") is not None else "Checking…"),
                ("WAN Address", state.get("ip") or "Unknown"),
                ("ISP", state.get("isp") or "Unknown"),
                ("Location", state.get("place") or ""),
                ("Latency", "%.0f ms" % state["ms"] if state.get("ms") is not None
                 else ""),
                ("Packet Loss", "%d%% of recent pings" % round(state["loss"] * 100)
                 if state.get("loss") else "")]
        body = "".join("<tr><td style='color:%s'>%s</td><td>%s</td></tr>" % (
            self.colors["muted"].name(), k, html.escape(str(v))) for k, v in rows if v)
        note = ("<p style='color:%s'>WAN address and ISP: ipinfo.io, once per scan. "
                "Latency: ping to 1.1.1.1 and 8.8.8.8 every 10 s.</p>"
                % self.colors["muted"].name())
        return "ISP", "<table>%s</table>%s" % (body, note)

    def _show_addresses(self, on):
        """Show IP Addresses: each device on the map by its address instead of its name."""
        self.settings.setValue("show_addresses", bool(on))
        self._apply_overlays()
        if self.prefs.get("card_width") == "fit" and self._fit_cards():
            self._redraw()  # (cards as wide as the longest address)
        self.view.map.update()

    def _audio_only(self, *_args):
        """Audio devices only: the map, the Devices table and Find show only audio devices."""
        self._show_view()  # (Audio View or Network View in the view menus)
        self._redraw()
        if self.model:
            self._fill_devices()
            self._fill_issues()

    # --- quick-select groups ---------------------------------------------------------------

    def groups(self):
        """{name: [label keys]}: the user's groups of devices, stored by MAC address like
        labels."""
        try:
            found = json.loads(self.settings.value("groups", "{}") or "{}")
        except ValueError:
            return {}
        return found if isinstance(found, dict) else {}

    def _save_groups(self, groups):
        """Remember the user's groups ({name: [label keys]})."""
        self.settings.setValue("groups", json.dumps(groups))

    def group_ids(self, name):
        """The ids, on this map, of the devices in group `name`."""
        keys = set(self.groups().get(name) or [])
        return {d["id"] for d in (self.model or {}).get("devices", [])
                if self.label_key(d) in keys}

    def in_group(self, device):
        """True if the group shown includes this device (network equipment and this computer
        are always shown: the map needs them)."""
        if self.group is None:
            return True
        return device["kind"] in ("network", "self") or device["id"] in self._group_now

    def _grouped(self, model):
        """`model` cut down to the group shown (its flows too), without the devices Hide
        Unresolved Devices hides."""
        if not model or (self.group is None and not self.act_unresolved.isChecked() and
                         self.view_mode != "comms"):
            return model
        devices = [d for d in model["devices"]
                   if (self.group is None or self.in_group(d)) and self.in_view(d) and
                   not (self.act_unresolved.isChecked() and topology.unresolved(d))]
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
        """Ask for a name and create a group containing `device_ids` (if a group of that name
        exists, the devices are added to it)."""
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
        """Ask for a new name for group `name` (with an existing group's name, the two groups
        are merged)."""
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
        """Delete group `name` (its devices remain); if it is shown, show every device
        again."""
        groups = self.groups()
        groups.pop(name, None)
        self._save_groups(groups)
        if self.group == name:
            self.sidebar.group = None
            self.use_group(None)
        else:
            self._fill_issues()

    def set_in_group(self, name, device, on):
        """Add `device` to group `name` (`on`), or remove it."""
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
        """The sidebar's context menu for groups (`name`: the group clicked, if any)."""
        menu = QMenu(self)
        menu.addAction("New Group…", self.new_group)
        if name:
            menu.addSeparator()
            menu.addAction("Show “%s”" % name, lambda: (setattr(self.sidebar, "group", name),
                                                        self.use_group(name)))
            menu.addAction("Rename…", lambda: self.rename_group(name))
            menu.addAction("Delete Group", lambda: self.delete_group(name))
            amps = [i for i in self.group_ids(name)
                    if (self._device(i) or {}).get("unica")]
            if amps:
                menu.addSeparator()
                menu.addAction("Turn On Amplifiers (%d)" % len(amps),
                               lambda: self.amp_power(amps, True))
                menu.addAction("Standby Amplifiers (%d)" % len(amps),
                               lambda: self.amp_power(amps, False))
        if self.group:
            menu.addSeparator()
            menu.addAction("Show All Devices", lambda: (setattr(self.sidebar, "group", None),
                                                        self.use_group(None)))
        menu.exec(pos)

    def audio_only(self, device):
        """True if Audio Devices Only, Hide Unresolved Devices or Comms View hides this
        device."""
        return (self.act_audio.isChecked() and device["kind"] in L.HIDDEN_KINDS) or \
            (self.act_unresolved.isChecked() and topology.unresolved(device)) or \
            not self.in_view(device)

    def in_view(self, device):
        """Whether the view shown includes this device: Comms View, only intercom devices
        (with the network equipment and this computer); the others, every device."""
        return self.view_mode != "comms" or topology.comms_device(device) or \
            device["kind"] in ("network", "self")

    # The Secondary and Both buttons' tooltip while there is no secondary network.
    NO_SECONDARY = "No secondary network found"

    def _network_switch(self):
        """Primary / Secondary / Both, always present and always chosen, as in Dante
        Controller. Without a secondary network, Secondary shows an empty map with a note that
        says so (and Both, the primary). Returns the network to draw."""
        redundant = bool(self.model) and topology.has_secondary(self.model)
        view = self.network_view
        tips = {"primary": "Primary network",
                "secondary": "Secondary (redundant) network",
                "both": "Both networks, each device shown once"}
        for key, button in self.net_buttons.items():
            button.setEnabled(True)
            button.setToolTip(tips[key] if redundant or key == "primary" else
                              "%s: %s" % (tips[key], self.NO_SECONDARY.lower()))
            button.setChecked(key == view)
        for key, act in getattr(self, "net_actions", {}).items():
            act.setEnabled(True)
            act.blockSignals(True)
            act.setChecked(key == view)
            act.blockSignals(False)
        return view

    def _no_secondary_note(self, show):
        """The note over the map while Secondary is chosen and there is no secondary network."""
        note = getattr(self, "secondary_note", None)
        if note is None:
            note = self.secondary_note = QLabel(
                "<b>%s</b><br>No secondary switch was read and no device was heard on a "
                "secondary port. Connect one of this computer's cards to the secondary "
                "network (or to a switch on it), then scan again." % self.NO_SECONDARY,
                self.view)
            note.setObjectName("emptyDetail")
            note.setWordWrap(True)
            note.setAlignment(Qt.AlignCenter)
        note.setVisible(show)
        if show:
            width = min(460, max(200, self.view.width() - 40))
            note.setFixedWidth(width)
            note.adjustSize()
            note.move((self.view.width() - width) // 2,
                      max(20, (self.view.height() - note.height()) // 2))
            note.raise_()

    def _network_shown(self, model, view):
        """The model drawn for the network chosen: Secondary without a secondary network is
        an empty map (and its note)."""
        empty = view == "secondary" and bool(model) and not topology.has_secondary(model)
        self._no_secondary_note(empty)
        if empty:
            return dict(model, devices=[], switches=[], links=[], flows=[])
        return topology.network_model(model, view)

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

    # --- find (Ctrl/⌘+F) -------------------------------------------------------------------

    def find(self):
        """Ctrl/⌘+F: move the focus to the search field."""
        self.search_field.setFocus()
        self.search_field.selectAll()

    def _page(self):
        """The name of the page shown."""
        return PAGES[self.tabs.currentIndex()] if hasattr(self, "tabs") else "Network"

    def _page_changed(self, index):
        """A page was shown: the segmented control follows, the search field searches the
        page, and the Details panel is shown as set for the page (on the pages other than
        Network, only if the user added it there)."""
        page = PAGES[index]
        last = getattr(self, "last_page", "Network")
        self.last_page = page
        if hasattr(self, "details_dock") and page != last:
            if last == "Network":
                self.map_details = self.details_dock.isVisible()
            if page == "Network":
                self.details_dock.setVisible(self.map_details)
            else:
                if self.details_dock.widget() is not self.details and \
                        page in self.details_pages:
                    self.details_dock.setWidget(self.details)
                self.details_dock.setVisible(page in self.details_pages)
                if self.details_popup is not None:
                    self.details_popup.hide()
        if hasattr(self, "page_buttons"):
            self.page_buttons[index].setChecked(True)
            self.search_field.setPlaceholderText(PLACEHOLDERS[PAGES[index]])
            self._search_changed(self.search_field.text())

    def _search_changed(self, text):
        """The search field: on the map (and Config), it finds devices; in a table, it
        filters the rows."""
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

    def _flash_new_devices(self):
        """A device just found (not in the previous scan, or back online) flashes for
        NewDevices.SECONDS on every page: its row in Devices, Config, Clock, Flows (its rows
        and columns) and its entry in the Log; on the map, its row (mapview); in
        Connections and Monitoring, its card."""
        def info():
            """The info color of the theme shown."""
            return self.colors["info"]

        def first(view):
            """A table's device id: its first cell's."""
            return lambda row: [view.model().index(row, 0).data(Qt.UserRole)]

        def logged(row):
            """A Log entry: a device's "Online" entry."""
            e = self.log_page.table.model().index(row, 0).data(Qt.UserRole + 4) or {}
            return [e.get("device")] if (e.get("text") or "").startswith("Online") else []
        routing = self.routing_view.routing
        self.row_flashes = [
            RowFlash(self.devices_table, first(self.devices_table), info),
            RowFlash(self.switches_page.ports_table, first(self.switches_page.ports_table),
                     info),
            RowFlash(self.clock_page.table, first(self.clock_page.table), info),
            RowFlash(self.log_page.table, logged, info),
            RowFlash(self.routing_view, lambda row: [routing.rows[row][0]], info,
                     lambda col: [routing.cols[col][0]])]

    def _click_off_everywhere(self):
        """A click on an empty area (of a table, the grid or Connections) hides the Details
        panel on every page, as on the map."""
        self.connections_page.canvas.backgroundClicked.connect(self._clicked_off)
        self.click_off_views = [self.devices_table, self.routing_view]
        for page in (self.switches_page, self.log_page, self.clock_page):
            self.click_off_views += page.findChildren(QTableView)
        for view in self.click_off_views:
            view.viewport().installEventFilter(self)

    def eventFilter(self, watched, event):
        """Clicks on an empty area of a table, and Enter / Shift+Enter / Esc in the search
        field."""
        if event.type() == QEvent.MouseButtonPress and event.button() == Qt.LeftButton and \
                any(watched is v.viewport() for v in getattr(self, "click_off_views", ())):
            view = next(v for v in self.click_off_views if watched is v.viewport())
            if not view.indexAt(event.position().toPoint()).isValid():
                view.clearSelection()
                self._clicked_off()
        # In the search field: Enter for the next match, Shift+Enter for the previous one, Esc
        # to clear.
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
        """Find every device on the map that matches `text` (all of its words), in map order,
        and go to the first."""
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
            self.search_count.setText("No matches" if not hidden else
                                      "%d hidden by Audio View" % hidden)
            self._highlight()

    def _find_step(self, delta):
        """Go to the next match on the map (`delta` 1) or the previous one (-1)."""
        if not self.find_matches:
            return
        self.find_at = (self.find_at + delta) % len(self.find_matches)
        self.search_count.setText("%d of %d" % (self.find_at + 1, len(self.find_matches)))
        # On the Config page, find without leaving the page; elsewhere, on the map. (By name:
        # the pages' order has changed before.)
        if self.tabs.currentIndex() != PAGES.index("Config"):
            self.tabs.setCurrentWidget(self.view)
        self.select("device", self.find_matches[self.find_at], center=True)

    # --- details --------------------------------------------------------------------------

    def _kv(self, rows):
        """A two-column HTML table of (label, value) rows for the Details panel; empty values
        are left out."""
        muted = self.colors["muted"].name()
        cells = "".join("<tr><td style='color:%s;padding:2px 12px 2px 0'>%s</td><td>%s</td></tr>"
                        % (muted, esc(k), v) for k, v in rows if v not in (None, ""))
        return "<table cellspacing=0>%s</table>" % cells

    def _chip(self, text, color):
        """A colored square and its text, as HTML, for the row of badges at the top of the
        Details panel."""
        return "<span style='color:%s'>■</span>&nbsp;%s&nbsp;&nbsp;" % (color, esc(text))

    def _card_text(self, card):
        """One of this computer's cards as shown: "en1 (192.168.10.5)"; on Windows its
        adapter name ("Ethernet 2"), not its NPF device."""
        found = next((i for i in getattr(self, "interfaces", None) or [] if i.name == card),
                     None)
        if found is None:
            return card
        return "%s (%s)" % (getattr(found, "shown", card), found.ip)

    def _issues_html(self, d):
        """A device's issues, at the bottom of the Details panel: worst first, each in its
        severity's color (the same text as in the Errors list, without the device's name in
        front)."""
        order = {"error": 0, "warning": 1, "info": 2}
        mine = sorted((i for i in (self.model or {}).get("issues") or []
                       if i.get("device") == d["id"]),
                      key=lambda i: order.get(i.get("severity"), 3))
        if not mine:
            return ""
        S = theme.STATUS
        lines = []
        for i in mine:
            text = i["text"]
            if text.startswith(d["name"] + ": "):
                text = text[len(d["name"]) + 2:]
            text = text[:1].upper() + text[1:]
            lines.append("<span style='color:%s'>● %s</span>" % (
                S.get(i.get("severity"), S["info"]), esc(text)))
        return "<h4>Issues</h4><p>%s</p>" % "<br>".join(lines)

    def _roles_html(self, d):
        """An intercom device's roles for the Details panel: each role, the beltpacks and
        stations that have it, and its keys; with a link to Roles in Config.
        An AES70 device's own role. "" for other devices."""
        info = d.get("comms") or {}
        if info.get("system") == "aes70" and info.get("role"):
            return "<h4>Role</h4>%s" % esc(info["role"])
        roles = info.get("roles") or []
        if info.get("system") != "ccm" or not roles:
            return ""
        S = theme.STATUS
        html = "<h4>Roles</h4><table cellspacing=0>"
        for r in roles:
            holders = comms.role_holders(info, r.get("label"))
            keys = "<br>".join(esc(comms.key_text(k, options=False))
                               for k in r.get("keys") or [])
            html += ("<tr><td style='padding:1px 10px 1px 0; vertical-align:top'><b>%s</b></td>"
                     "<td style='padding:1px 0'>%s%s</td></tr>") % (
                esc(r.get("label") or ""),
                esc(", ".join(holders)) if holders else
                "<span style='color:%s'>Not assigned</span>" % S["other"],
                "<br><span style='color:%s'>%s</span>" % (S["other"], keys) if keys else "")
        return html + "</table><p><a href='config:Roles:%s'>Show Roles</a></p>" % esc(d["id"])

    def _device_html(self, d):
        """The Details panel for device `d`, as HTML: badges (clock, protocols, power), its
        addresses and switch ports, counters, what it sends to and what it receives."""
        S = theme.STATUS
        chips = []
        clock = d.get("clock")
        if clock:
            where = "gPTP domain %s" % clock["domain"] if clock["version"] == "gPTP" else \
                "PTPv%s %s" % (clock["version"], clock.get("domain") or "")
            chips.append(self._chip(("★ Clock leader" if clock["role"] == "leader" else
                                     "Clock follower") + " (%s)" % where, S["leader"] if
                                    clock["role"] == "leader" else S["other"]))
        if d.get("clock_reported") and not clock:  # (the device's own report, PTP not heard)
            chips.append(self._chip(("★ Clock leader" if d["clock_reported"] == "leader" else
                                     "Clock follower") + " (device report)",
                                    S["leader"] if d["clock_reported"] == "leader" else
                                    S["other"]))
        if d.get("clock_sync") is False:
            chips.append(self._chip("Clock not synchronized", S["warning"]))
        for port, count in sorted((d.get("port_errors") or {}).items()):
            if count:
                chips.append(self._chip("%d errors on %s port" % (count, port), S["warning"]))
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
            chips.append(self._chip("This computer", S["self"]))
        if d.get("virtual"):
            chips.append(self._chip("Virtual device: added offline, not yet on the network",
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
        # Row labels in Title Case, like the Devices table's column headers.
        rows = [
            ("Original Name", esc(d["original_name"]) if d.get("original_name") else ""),
            ("Name", "From an earlier scan (not named in this one)"
             if d.get("remembered_name") else ""),
            ("Type", esc(roles.role_text(d))),
            ("Model", esc(" ".join(x for x in (d.get("manufacturer"), d.get("model")) if x))),
            ("Model ID", esc(d.get("model_id") or "")),
            ("Description", esc((d.get("snmp") or {}).get("descr") or "")),
            ("Host Name", esc(d.get("host") or "")),
            ("IP", esc(", ".join(d.get("ips") or []))),
            # The card of this computer's that the device is reached through (its ARP entry's).
            ("Reached From", esc(self._card_text(d.get("via"))) if d.get("via") and
             d["kind"] != "self" else ""),
            ("DHCP Server", "Yes" if d.get("dhcp_server") else ""),
            ("MAC", esc(", ".join(d.get("macs") or []))),
            ("Switch Port", ports or ("Not found on a switch port" if self.model["switches"]
                                      else "No switches read")),
            ("Channels", "%s transmit · %s receive" % (d["tx_count"], d["rx_count"])
             if d.get("tx_count") is not None and d["kind"] != "avb" else ""),
            ("Sample Rate", "%d Hz" % d["sample_rate"] if d.get("sample_rate") else ""),
            ("Latency", "%g ms" % d["latency_ms"] if d.get("latency_ms") else ""),
            # Network equipment identified without SNMP (gear.py), and this computer's own
            # switch port.
            ("Firmware", esc(d["firmware"]) if d.get("firmware") and d["kind"] in (
                "other", "network") else ""),
            ("Identified By", esc(d.get("found_by") or "")),
            # Two network ports of one unit (Same Device As…): the other port's device name.
            ("Same Device As", esc((d.get("joined") or {}).get("name") or "")),
            ("Web Page", esc((d.get("web") or {}).get("web_title") or "")),
            ("SSH", esc((d.get("web") or {}).get("ssh") or "")),
            ("Connected To", "<br>".join(esc("%s, %s (%s, heard over %s)" % (
                link["switch"], link["port"] or "port not reported", link["card"],
                link["protocol"])) for link in d.get("uplinks") or [])),
        ]
        if u and u.get("serial"):  # (not when known only from Dante: it did not answer)
            rows.append(("Powersoft", esc("%s · firmware %s · serial %s" % (
                u.get("model", ""), u.get("firmware", "?"), u.get("serial", "?")))))
        if u:
            if u.get("state_error"):
                rows.append(("Powersoft API", esc(u["state_error"])))
            from .. import unica
            rows += [(label, esc(text)) for label, text in unica.status_rows(
                u, unica.model_outputs(u.get("model")))]
        # An amplifier whose name follows none of the company's amp name formats: why it has
        # no cable colors in PA View, with examples of the formats for its zone.
        profile = self.naming_profile if self.act_use_profile.isChecked() else None
        if profile and (u or d.get("role") == "Amplifier") and \
                not any(m in self._amp_tapes() for m in d.get("macs") or []) and \
                colorcode.amp_label(d.get("original_name") or d["name"], profile) is None:
            examples = colorcode.name_examples(d.get("original_name") or d["name"], profile)
            like = " (for example %s)" % ", ".join(examples[:3]) if examples else ""
            rows.append(("Amp Names", esc(
                "Name matches no amp name format%s, so it has no cable colors. Rename it, "
                "or use Set Cable Tape…" % like)))
        a = d.get("avb")
        if a:
            rows += [("Entity ID", esc(a["entity_id"])),
                     ("Streams", "%s out · %s in" % (a["talker_streams"], a["listener_streams"])),
                     ("Firmware", esc(a.get("firmware") or "")),
                     ("Serial Number", esc(a.get("serial") or "")),
                     ("Group", esc(a.get("group") or "")),
                     ("gPTP Grandmaster", esc(a.get("gptp_grandmaster_mac") or
                                              a.get("gptp_grandmaster") or ""))]
            counted = _avb_error_counts(a.get("counters"))
            if counted:
                rows.append(("Errors Since Start", "<br>".join(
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
            "Change Label…" if d.get("original_name") else "Rename…")
        html += self._roles_html(d)
        sends = [f for f in self.model["flows"] if f["tx"] == d["id"]]
        if sends:
            html += "<h4>Sends To</h4>" + "<br>".join(
                "%s · %d %s" % (esc(f["rx_name"]), len(f["channels"]),
                                "streams" if f["transport"] == "avb" else "ch") for f in sends)
        subs = [c for c in d.get("rx_channels") or [] if c.get("tx_device")]
        if subs:
            html += "<h4>Receives (%d of %d)</h4><table cellspacing=0>" % (
                len(subs), len(d["rx_channels"]))
            for c in subs:
                color = S.get(c["severity"], S["warning"]) if c["severity"] != "ok" else S["ok"]
                # (channel@device stays on one line; the status wraps instead)
                html += ("<tr><td style='padding:1px 10px 1px 0'>%s</td><td style='padding-right:"
                         "10px; white-space:nowrap'>%s@%s</td><td><span style='color:%s'>●</span>"
                         " %s</td></tr>" % (
                             esc(c["name"]), esc(c["tx_channel"]), esc(c["tx_device"]), color,
                             esc(c["status_text"])))
            html += "</table>"
        avb_in = [f for f in self.model["flows"] if f["rx"] == d["id"] and
                  f["transport"] == "avb"]
        for f in avb_in:
            html += "<h4>Milan / AVB Stream Inputs</h4>" + "<br>".join(
                "%s ← %s %s · %s" % (esc(c["rx"]), esc(f["tx_name"]), esc(c["tx"]),
                                     esc(c["status"])) for c in f["channels"])
        return html + self._issues_html(d)

    def _hub_html(self, hub_id):
        """The Details panel for a switch (or the "network" node): (title, HTML) with its
        model, VLANs and the ports in use."""
        if hub_id.startswith("__net"):
            card = hub_id.partition(":")[2]  # (one per network when there are several)
            n = sum(1 for d in self.model["devices"] if not d["attachments"] and
                    (not card or d.get("via") == (None if card == "other" else card)))
            subnet = next((s["subnet"] for s in self.model.get("subnets") or []
                           if s["card"] == card), None)
            return ("Network" + ("  ·  %s (%s)" % (subnet, card) if subnet else ""),
                    "<p>%d device%s not on a managed switch port.</p><p>Enable "
                    "SNMP on your switches (community or SNMPv3 user: <b>Settings → Switches</b>) "
                    "to show each device's port.</p>" % (n, "" if n == 1 else "s"))
        s = next(x for x in self.model["switches"] if x["id"] == hub_id)
        info = s.get("info") or {}
        trunks = [p.get("name") or i for i, p in s["ports"].items() if p.get("mode") == "trunk"]
        rows = [("Model", esc(" ".join(x for x in (info.get("vendor"), info.get("model")) if x))),
                ("Firmware", esc(info.get("firmware") or "")),
                ("IP", esc(s["ip"])), ("MAC", esc(s.get("mac") or "")),
                ("Location", esc(info.get("location") or "")),
                ("Description", esc((s.get("descr") or "")[:200]) if not info.get("model")
                 else ""),
                ("VLANs", esc(", ".join(
                    " ".join(p for p in (str(v), x.get("name") or "", "(%s)" % x["label"]
                                         if x.get("label") else "") if p)
                    for v, x in s.get("vlans", {}).items()))),
                ("Trunks", esc(", ".join(trunks))),
                ("gPTP", "★ Grandmaster" if s.get("gptp_grandmaster") else "")]
        html = self._kv(rows) + "<p><a href='switch:%s'>All Ports and VLANs…</a></p>" % esc(
            hub_id) + "<h4>Ports in Use</h4><table cellspacing=0>"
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
            speed = "Down" if info.get("up") is False else L.speed_text(info.get("speed"))
            if info.get("in_errors"):
                speed += " <span style='color:%s'>%d errors</span>" % (
                    theme.STATUS["error"], info["in_errors"])
            vlan = _vlan_text({"vlan": topology.native_vlan(info), "mode": info.get("mode"),
                               "tagged": info.get("tagged") or []})
            html += ("<tr><td style='padding:1px 10px 1px 0'>%s</td><td style='padding-right:"
                     "10px'>%s</td><td style='padding-right:10px'>%s</td><td>%s</td></tr>"
                     % (esc(info.get("name") or port), speed, esc(vlan),
                        esc(", ".join(on_port[port]))))
        return s["name"], html + "</table>"

    def show_port(self, switch_id, index):
        """A port clicked on a switch in Monitoring: it in the Details panel (its link, mode,
        VLANs, PoE, what is on it and its problems), the page staying as it is."""
        sw = next((x for x in (self.model or {}).get("switches") or []
                   if x["id"] == switch_id), None)
        port = (sw or {}).get("ports", {}).get(str(index))
        if not port:
            return
        self.selected = ("hub", switch_id)
        self.port_shown = (switch_id, str(index))  # (shown again when the model is updated)
        if self.details_dock.widget() is not self.details:
            self.details_dock.setWidget(self.details)
        if not self.details_dock.isVisible():
            self.port_opened_details = True  # (closed again when the port is let go)
            self.details_dock.show()
        self.details.show_html(*self._port_html(sw, str(index), port))

    def _port_cleared(self):
        """A click off the ports in Monitoring: no selection, and the Details panel closed
        again if the port click opened it."""
        if not self.port_shown:
            return
        self.select(None, None)
        if getattr(self, "port_opened_details", False):
            self.port_opened_details = False
            self.details_dock.hide()

    def _shown_port(self, switch_id):
        """(switch, ifIndex, port) for the port clicked in Monitoring on this switch, while it
        is still the one in the Details panel; else None."""
        shown = getattr(self, "port_shown", None)
        if not shown or shown[0] != switch_id:
            return None
        sw = next((x for x in (self.model or {}).get("switches") or []
                   if x["id"] == switch_id), None)
        port = (sw or {}).get("ports", {}).get(shown[1])
        return (sw, shown[1], port) if port else None

    def _port_html(self, sw, index, port):
        """The Details panel for one switch port: (title, HTML)."""
        name = port.get("name") or index
        if port.get("admin_up") is False:
            link = "Disabled"
        elif not port.get("up"):
            link = "No link"
        else:
            half = port.get("duplex") == "half"
            link = L.speed_text(port.get("speed")) + (" half duplex" if half else "")
        mode = port.get("mode") or ""
        on = [n for n, _ in switches.connected_ports(self.model, sw).get(index, [])]
        rows = [("Link", esc(link)),
                ("Mode", "LAG" if mode == "lag" else esc(mode.capitalize())),
                ("VLAN", esc(str(topology.native_vlan(port) or ""))),
                ("Tagged", esc(switches.vlan_list(port["tagged"])) if port.get("tagged")
                 else ""),
                ("PoE", "On" if (port.get("poe") or {}).get("status") == "delivering power"
                 else ""),
                ("Cable", esc(topology.cable_text(port["cable"])) if port.get("cable")
                 else ""),
                ("Input Errors", str(port["in_errors"]) if port.get("in_errors") else ""),
                ("Connected", "<br>".join(esc(n) for n in on))]
        html = self._kv(rows)
        # Its problems: the scan's issues that name this switch and port.
        where = re.compile(re.escape("%s %s" % (sw["name"], name)) + r"(?![\w/])")
        mine = [i for i in self.model.get("issues") or [] if where.search(i["text"])]
        if mine:
            html += "<h4>Issues</h4><p>%s</p>" % "<br>".join(
                "<span style='color:%s'>%s</span>" % (
                    theme.STATUS.get(i.get("severity"), theme.STATUS["info"]), esc(i["text"]))
                for i in mine)
        html += "<p><a href='switch:%s'>All Ports and VLANs…</a></p>" % esc(sw["id"])
        return "%s %s" % (sw["name"], name), html

    def _flow_html(self, f):
        """The Details panel for flow `f`, as HTML: its transport, status and channels."""
        transport = {"unicast": "Unicast", "multicast": "Multicast", "avb": "Milan / AVB"}
        status = {"ok": "OK", "error": "Error", "warning": "Warning", "info": "Note"}
        rows = [("Transport", esc(transport.get(f["transport"], f["transport"] or "—"))),
                ("Status", esc(status.get(f["severity"], f["severity"])))]
        html = self._kv(rows) + "<h4>Channels</h4><table cellspacing=0>"
        for c in f["channels"]:
            html += ("<tr><td style='padding:1px 10px 1px 0'>%s</td><td style='padding-right:"
                     "10px'>→ %s</td><td>%s</td></tr>" % (esc(c["tx"]), esc(c["rx"]),
                                                          esc(c["status"])))
        return html + "</table>"

    # --- flashing a device ----------------------------------------------------------------

    def flash(self):
        """Flash the selected device's front panel (identify), so that it can be located in
        the rack."""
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
            except Exception as err:  # network errors, a helper process that has exited
                message = str(err)
            self.flashDone.emit(message)

        threading.Thread(target=work, daemon=True).start()

    # --- Settings ---------------------------------------------------------------------------

    def _load_prefs(self):
        """Settings' own values (settingsdialog.PREFS), as stored, over their defaults. Some
        were stored under older names before Settings held them all."""
        prefs = dict(settingsdialog.PREFS)
        older = {"dark": "dark", "vibrant": "vibrant", "colorblind": "colorblind",
                 "audio_only": "audio_only", "show_internet": "show_internet",
                 "link_labels": "show_link_labels",
                 "network_view": "network_view", "workspace": "workspace",
                 "pa_view": "pa_view", "use_naming_profile": "use_naming_profile",
                 "color_code": "color_code"}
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
        # Before Beta had a checkbox for each feature, one "Allow changes to devices" covered
        # them all.
        if self.settings.value("pref_beta_routing") is None and \
                self.settings.value("pref_allow_changes") in (True, "true", "1", 1):
            prefs["beta_routing"] = prefs["beta_bridge"] = True
        return prefs

    def apply_prefs(self, values, initial=False):
        """Put Settings' values into effect (and store them)."""
        old = dict(self.prefs)
        self.prefs.update(values)
        p = self.prefs
        for key in ("startup", "start_default", "auto_rescan", "card_width", "text_size",
                    "units", "blink", "tooltip_delay",
                    "track_offline", "keep_log", "log_limit", "show_notes", "beta",
                    "beta_routing", "beta_device", "beta_intercom", "beta_ps_channel",
                    "beta_preamp", "beta_bridge", "confirm_changes", "round_corners",
                    "vlan_labels", "port_tags", "join_stations", "earlier_names", "monitor_tape",
                    "ui_style", "accent", "meter_style", "meter_unit", "meter_reference",
                    "meter_fall",
                    "meter_input", "meter_limiter", "meter_clamp", "line_meter", "peak_hold",
                    "debug_tools",
                    "switch_blink", "trunk", "trunk_interfaces",
                    "trunk_addresses"):
            self.settings.setValue("pref_" + key, p[key])
        app = QApplication.instance()
        if old.get("card_width") != p["card_width"] or p["card_width"] != "fit":
            L.set_card_width(p["card_width"])  # (Fit Contents: kept until the map is measured)
        # Text size: the app's font, scaled from the size it started with.
        if not hasattr(MainWindow, "_base_font_size"):
            MainWindow._base_font_size = app.font().pointSizeF()
        font = app.font()
        font.setPointSizeF(MainWindow._base_font_size * settingsdialog.text_scale(
            p["text_size"]))
        app.setFont(font)
        units.set_system(p["units"])
        from .glensoundview import (set_meter_fall, set_meter_gr, set_meter_input,
                                    set_meter_style, set_meter_unit)
        set_meter_style(p["meter_style"])
        if theme.style_name() != (p.get("ui_style") or "flat") or \
                theme.MODE.get("accent", "orange") != (p.get("accent") or "orange"):
            theme.set_style(p.get("ui_style") or "flat")  # (Flat, Console, CRT, ...)
            theme.set_accent(p.get("accent") or "orange")
            self.apply_theme()
            if self.model and not initial:
                self._redraw()  # (the map cards: raised in Console, their outline larger)
        set_meter_fall(False)  # (Smooth Fall: no longer offered, off if saved on before)
        set_meter_input(p["meter_input"])
        set_meter_gr(p["meter_limiter"], p["meter_clamp"])
        set_meter_unit(p["meter_unit"], p.get("meter_reference") or "ebu")
        from .glensoundview import Meter
        Meter.hold = bool(p.get("peak_hold"))  # (Monitoring's meters)
        from . import powersoftview
        powersoftview.set_debug_tools(p["debug_tools"])  # (Record Meters)
        powersoftview.set_line_meter(p.get("line_meter") or "dBu")
        powersoftview.load_line_outputs()
        from .. import unica
        unica.set_channel_controls(bool(p["beta"] and p["beta_ps_channel"]))
        switches.set_preamp_control(self.beta_on("preamp"))
        switches.set_directout_control(self.beta_on("directout"))
        if hasattr(self, "monitoring_page"):
            self.monitoring_page.switches.set_blink(bool(p["switch_blink"]))
        if not initial and old.get("units") != p["units"] and self.model:
            self._redraw()  # (temperatures and cable lengths in the new units)
        if not initial and hasattr(self, "monitoring_page") and \
                (old.get("units"), old.get("monitor_tape")) != (p["units"], p["monitor_tape"]):
            self._fill_monitoring()
        CalmStyle.wake_ms = settingsdialog.tooltip_ms(p["tooltip_delay"])
        Blinker.shared().set_enabled(bool(p["blink"]))
        eventlog.LIMIT = int(p["log_limit"])
        self.auto_timer.stop()
        if int(p["auto_rescan"]) > 0:
            self.auto_timer.start(int(p["auto_rescan"]) * 1000)
        if not p["track_offline"] and self.offline:
            self.dismiss_offline()
        self.act_bridge.setVisible(self.beta_on("bridge"))  # each Beta feature separately
        if any(old.get(k) != p.get(k) for k in ("beta", "beta_device", "beta_preamp")):
            self.switches_page.rebuild_panel()  # (Config: a Dante device's settings editable)
        self.act_cable.setVisible(bool(p["beta"]))
        if self.model and old.get("beta") != p["beta"]:
            self._apply_overlays()  # cable lengths appear and disappear with Beta
        if self.raw_model and any(old.get(k) != p.get(k) for k in (
                "beta", "join_stations", "earlier_names")):
            self.set_model(self.raw_model)  # (stations joined, names from earlier scans)
        if self.bridge_window is not None:
            if not self.beta_on("bridge"):
                self.bridge_window.close()
            self.bridge_window.set_network(self.model, self.beta_on("bridge"))
        # Settings → Map → Rounded line corners, and Ports (TRUNK and LAG tags): also at
        # startup.
        radius = 8 if p["round_corners"] else 0
        if self.view.map.corner_radius != radius or \
                self.view.map.port_tags != bool(p.get("port_tags", True)):
            self.view.map.corner_radius = radius
            self.view.map.port_tags = bool(p.get("port_tags", True))
            if self.model:
                self._redraw()
        if initial:
            QTimer.singleShot(1500, self._trunk_start)
            return
        self._trunk_prefs_changed(old, p)
        # The settings that the menus also hold: set through their actions, so that the menus
        # and Settings agree.
        self.act_dark.setChecked(bool(p["dark"]))
        self.act_vibrant.setChecked(bool(p["vibrant"]))
        if bool(p["colorblind"]) != self.colorblind:
            self.set_colorblind(bool(p["colorblind"]))
        self.act_labels.setChecked(bool(p["link_labels"]))
        if self.act_audio.isChecked() != bool(p["audio_only"]):
            self.act_audio.setChecked(bool(p["audio_only"]))
            self._audio_only()
        if self.act_internet.isChecked() != bool(p["show_internet"]):
            self.act_internet.setChecked(bool(p["show_internet"]))
            self._internet_toggled()
        if old.get("vlan_labels") != p["vlan_labels"] and self.raw_model:
            self.set_model(self.raw_model)  # the VLAN labels, everywhere
        if (self.settings.value("color_code", "") or "") != p["color_code"]:
            self.settings.setValue("color_code", p["color_code"])
            if self.model and self.act_pa.isChecked():
                self._redraw()
        if self.act_use_profile.isChecked() != bool(p["use_naming_profile"]):
            self.act_use_profile.setChecked(bool(p["use_naming_profile"]))
            self._use_profile_toggled()
        if self.act_pa.isChecked() != bool(p["pa_view"]):
            self.set_view("pa" if p["pa_view"] else "audio")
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
                "Routing changes on the network allowed (Beta)" if self.changes_allowed()
                else "Routing changes off: the network's routing is read only")])
            self._save_event_log()

    def prefs_now(self):
        """Settings' current values (the menus can change some of them)."""
        p = dict(self.prefs)
        p.update(dark=self.dark, vibrant=self.vibrant, colorblind=self.colorblind,
                 link_labels=self.act_labels.isChecked(), audio_only=self.act_audio.isChecked(),
                 show_internet=self.act_internet.isChecked(),
                 network_view=self.network_view,
                 workspace=self.settings.value("workspace", "Default"),
                 pa_view=self.act_pa.isChecked(),
                 use_naming_profile=self.act_use_profile.isChecked(),
                 color_code=self.settings.value("color_code", "") or "")
        return p

    def own_window(self, window):
        """Show `window` (made without a parent) as a window of its own, closed with the main
        window."""
        if window not in self.side_windows:
            self.side_windows.append(window)
            window.destroyed.connect(lambda *_: self.side_windows.remove(window)
                                     if window in self.side_windows else None)
        window.show()
        window.raise_()
        window.activateWindow()
        return window

    # --- Trunk Mode (Settings → Beta) ---------------------------------------------------------

    def _trunk_wanted(self, p=None):
        """Trunk Mode's interfaces and rows when it is on (Beta and its checkbox), else None."""
        p = p or self.prefs
        if not (p.get("beta") and p.get("trunk")):
            return None
        interfaces, rows = trunkwindow.interfaces_from(p)
        return (interfaces, rows) if interfaces and any(r.get("on") for r in rows) else None

    def _trunk_start(self):
        """At start: remove what an earlier session left (Windows keeps Hyper-V cards over a
        restart), then add the saved addresses."""
        self.trunk.refresh()
        try:
            left = trunk.leftovers()
        except Exception:  # noqa: BLE001 (not readable: nothing to offer)
            left = []
        wanted = self._trunk_wanted()
        if left and (wanted is None or sys.platform == "win32"):
            # (on macOS and Linux, applying the list removes what was left first)
            self._trunk_logged("warning", "Trunk Mode addresses from an earlier session: %s"
                               % ", ".join(left))
            if QMessageBox.question(
                    self, "Trunk Mode", "Trunk Mode addresses from an earlier session are "
                    "still on this computer:\n\n%s\n\nRemove them?" % "\n".join(left)
            ) == QMessageBox.Yes:
                self.trunk.clear()
        if wanted:
            self.trunk.apply(*wanted)

    def _trunk_prefs_changed(self, old, new):
        """Settings → OK: apply the list again, or remove it, when Trunk Mode changed."""
        # (compared with what is applied now, not with the old settings: the Trunk Addresses
        # window may have applied the list already, before Settings → OK)
        before, after = self._trunk_wanted(old), self._trunk_wanted(new)
        if after is not None:
            if not self.trunk.is_applied(*after):
                self.trunk.apply(*after)
        elif before is not None or self.trunk.applied:
            self.trunk.clear()

    def trunk_apply(self, interfaces, rows):
        """The Trunk Addresses window's Done (Trunk Mode on): keep the list and apply it now."""
        values = {"trunk_interfaces": json.dumps(interfaces),
                  "trunk_addresses": json.dumps(rows)}
        self.prefs.update(values)
        for key, value in values.items():
            self.settings.setValue("pref_" + key, value)
        self.trunk.apply(interfaces, rows)

    def _trunk_logged(self, severity, text):
        """A Trunk Mode step, in the Log."""
        self.log_page.add([eventlog.entry(severity if severity in eventlog.SEVERITIES
                                          else "info", "Trunk Mode", text)])
        self._save_event_log()

    def _trunk_finished(self, ok, entries):
        """A change ended: on failure, say why (each step is in the Log). Another dialog open
        (Choose Network Card at start): after it closes (on macOS, a message over it locked
        both)."""
        if not ok and QApplication.activeModalWidget() is not None:
            QTimer.singleShot(500, lambda: self._trunk_finished(ok, entries))
            return
        if ok:
            warnings = [t for s, t in entries if s == "warning"]
            if warnings:
                self.statusBar().showMessage("Trunk Mode applied with %d warning%s (see Log)"
                                             % (len(warnings), "" if len(warnings) == 1
                                                else "s"), 8000)
            else:
                self.statusBar().showMessage("Trunk Mode applied", 5000)
            if not self.offline_mode and not self.scanning:
                self._refresh_interfaces()  # (the new VLAN cards in the card list now)
                self.rescan()  # (the devices on the new VLANs)
            return
        errors = [t for s, t in entries if s == "error"]
        box = QMessageBox(QMessageBox.Warning, "Trunk Mode", errors[-1] if errors else
                          "Trunk Mode was not applied.", QMessageBox.Ok, self)
        box.setInformativeText("Each step is in the Log and in %s." % trunk.log_path())
        if len(errors) > 1:
            box.setDetailedText("\n".join(errors))
        box.open()

    def edit_settings(self, page="General"):
        """Open Settings (a window of its own) on `page`; on OK, apply the values, and scan
        again if the scan settings changed."""
        if self.settings_window is not None:  # already open: bring it forward on that page
            self.settings_window.show_page(page)
            self.own_window(self.settings_window)
            return
        dialog = SettingsDialog(dict(self.options, **self.prefs_now()), self, page,
                                list(WORKSPACES))
        self.settings_window = dialog
        dialog.accepted.connect(lambda: self._settings_ok(dialog))

        def closed(*_):
            self.settings_window = None
            dialog.deleteLater()
        dialog.finished.connect(closed)
        self.own_window(dialog)

    def _settings_ok(self, dialog):
        """Settings → OK: apply the values, and scan again if the scan settings changed."""
        self.apply_prefs(dialog.values())
        chosen = dialog.options()
        if not self.prefs.get("beta"):
            chosen["cable_test"] = "off"  # it writes to the switches
        chosen["link_delay"] = bool(self.prefs.get("beta"))  # (see rescan)
        chosen["comms"] = self._comms_on(chosen)
        if all(self.options.get(k) == v for k, v in chosen.items()):
            return  # no scan setting changed: no need to scan again
        self.card_chosen = True  # (Settings → Scan shows the network card)
        self.options.update(chosen)
        self.options["demo"] = False
        self.options["load"] = None
        saved = {k: v for k, v in self.options.items() if k not in ("demo", "load")}
        self.settings.setValue("options", json.dumps(saved))
        self.log_page.add([eventlog.entry("info", "Settings", "Scan settings changed")])
        self._save_event_log()
        self.iface_box.clear()  # show the card chosen in Settings
        self._refresh_interfaces()
        if not self.offline_mode:
            self.rescan()

    def _auto_rescan(self):
        """Settings → Rescan automatically: scan again if nothing else is in progress."""
        if self.engine and not self.offline_mode and not self.scanning and not self.source:
            self.rescan()

    # --- changing devices (Settings → Beta) -------------------------------------------------

    def show_bridge(self):
        """The built-in Dante ↔ Milan bridge (Settings → Beta)."""
        if not self.beta_on("bridge"):
            return
        if self.bridge_window is None:
            self.bridge_window = bridgewindow.BridgeWindow(None)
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
        devices = (self.model or {}).get("devices", [])
        me = next((d for d in devices if d["id"] == "self"), None) or \
            next((d for d in devices if d["kind"] == "self"), {})
        self.bridge_window.set_network(self.model, self.beta_on("bridge"), {
            "ip": _main_ip(me) if me else None,
            "mac": (me.get("macs") or [None])[0] if me else None})
        self.own_window(self.bridge_window)

    def beta_on(self, feature):
        """Whether a Beta feature is on: Settings → Beta, and that feature's own checkbox there
        ("routing": changing routing on the network; "bridge"; "cable": cable tests)."""
        if not self.prefs.get("beta"):
            return False
        if feature == "cable":
            return (self.options or {}).get("cable_test", "off") != "off"
        return bool(self.prefs.get("beta_" + feature))

    def changes_allowed(self):
        """Whether the app may change routing on the network (Settings → Beta → Change routing
        on the network). Flash Front Panel is always allowed: it changes nothing."""
        return self.beta_on("routing")

    def amp_power(self, device_ids, on):
        """Turn Powersoft amplifiers on, or put them in standby (their HTTPS API, as the
        Armonia button does), each with its own login. Results go to the Log."""
        amps = [d for d in map(self._device, device_ids) if d and d.get("unica")]
        if not amps:
            return
        names = [d["name"] for d in amps]
        what = "%s %s" % ("Turn on" if on else "Put in standby",
                          names[0] if len(names) == 1 else "%d amplifiers" % len(names))
        if self.offline_mode:
            self.device_settings_logged("error", "%s: work online to change a device" % what)
            return
        if not self._may_change(what, "device"):
            return
        options = company.apply_options(dict(self.options), self.active_company())
        resolved = logins.resolve(options.get("logins"), self.model)
        jobs = []
        for d in amps:
            ip = d["unica"].get("ip") or d["ips"][0]
            user, password = logins.credentials(resolved, "powersoft", ip,
                                                options.get("unica_user") or "powersoft",
                                                options.get("unica_password") or "powersoft")
            jobs.append((d["id"], d["name"], ip, user, password))
        self.mode_label.setText("Sending: %s…" % what)

        def run():
            from .. import unica
            for device_id, name, ip, user, password in jobs:
                try:
                    unica.set_standby(ip, not on, user, password)
                    # Read it again until it reports the change (an amplifier takes a few
                    # seconds), so the map shows what it actually did.
                    deadline = time.monotonic() + POWER_CHECK_SECONDS
                    while True:
                        standby = unica.read_standby(ip, user, password)
                        if standby == (not on) or time.monotonic() > deadline:
                            break
                        time.sleep(1.0)
                    self.ampPowerRead.emit(device_id, standby)
                    if standby == (not on):
                        self.deviceSettingsDone.emit("info", "%s: %s (%s)" % (
                            name, "in standby" if standby else "on", ip))
                    else:
                        self.deviceSettingsDone.emit("warning", "%s: still %s after %d s (%s)"
                                                     % (name, "in standby" if standby else "on",
                                                        POWER_CHECK_SECONDS, ip))
                except Exception as err:  # HTTP, TLS, login and JSON errors
                    self.deviceSettingsDone.emit("error", "%s: %s" % (name, err))
        threading.Thread(target=run, daemon=True).start()

    def reread_device(self, device_id, wait=True):
        """Read a device again after the app changed one of its settings (routing, Device
        Settings), so the map shows what it actually did, not what was asked. `wait`: on a
        thread of its own (else on the calling thread, which is not the window's)."""
        engine = self.engine
        if not engine or self.offline_mode or not hasattr(engine, "reread"):
            return

        def work():
            time.sleep(REREAD_DELAY)  # (the device applies the change first)
            try:
                engine.reread(device_id)
            except Exception as err:  # rereading only confirms: the change was sent
                self.deviceSettingsDone.emit("warning", "Could not read %s again: %s"
                                             % (device_id, err))
        if wait:
            threading.Thread(target=work, daemon=True).start()
        else:
            work()

    def amp_power_read(self, device_id, standby):
        """An amplifier's power state, read back after Turn On or Standby: shown at once on
        the map and in the tables (no rescan of the whole network)."""
        changed = False
        for model in (self.raw_model, self.model):
            for d in (model or {}).get("devices", []):
                if d["id"] == device_id and d.get("unica") is not None:
                    d["unica"] = dict(d["unica"], standby=standby)
                    changed = True
        if changed and self.raw_model:
            self.set_model(self.raw_model)

    def open_device_settings(self, device_id):
        """Device Settings…: a Dante device's name, channel names, audio, clock and network
        settings (devicesettings.py)."""
        d = next((x for x in (self.model or {}).get("devices", []) if x["id"] == device_id),
                 None)
        if d is None:
            return
        from .devicesettings import DeviceSettingsDialog
        dialog = DeviceSettingsDialog(self, d)
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        self.own_window(dialog)

    def _config_settings_panel(self, device):
        """A Dante device's settings in the Config tab: the Device Settings panel, one page per
        section button; read only unless Settings → Beta → Change device settings is on."""
        from .devicesettings import DeviceSettingsPanel
        panel = DeviceSettingsPanel(self, device, tabs=False)
        panel.set_editable(self.beta_on("device") and not device.get("virtual"),
                           "Read only. To change these settings, turn on Settings → Beta → "
                           "Change device settings.")
        return panel

    def device_settings_logged(self, severity, message):
        """A Device Settings change's result, in the Log and the status bar."""
        self.mode_label.setText(message)
        self.log_page.add([eventlog.entry(severity, "Device Settings", message)])
        self._save_event_log()

    def _may_change(self, what, feature="routing"):
        """True if `what` may be sent to the network now; if not, explain why (once, with a
        button that opens Settings) and log it. `feature`: "routing", or "device" (device
        settings)."""
        allowed = self.changes_allowed() if feature == "routing" else self.beta_on(feature)
        if not allowed:
            box_name = {"routing": "Change routing on the network",
                        "intercom": "Change intercom settings"}.get(feature,
                                                                    "Change device settings")
            kind = {"routing": "routing changes", "intercom": "intercom changes"}.get(
                feature, "device settings changes")
            self.mode_label.setText("%s: %s are off (Settings → Beta)" % (what, kind))
            self.log_page.add([eventlog.entry(
                "warning", "Settings", "Not sent: %s. %s are off: turn on Settings → Beta → %s"
                % (what, kind.capitalize(), box_name))])
            self._save_event_log()
            told = "_told_locked_" + feature
            if not getattr(self, told, False):
                setattr(self, told, True)
                box = QMessageBox(QMessageBox.Information, APP_NAME,
                                  "%s are off.\n\n%s changes a device on the network. Turn on "
                                  "Settings → Beta → %s, or work offline to edit a design."
                                  % (kind.capitalize(), what, box_name),
                                  QMessageBox.Close, self)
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

    # --- opening and saving maps ----------------------------------------------------------

    def open_map(self):
        """File → Open: choose a saved map (shown offline, to change) or a routing file
        (applied to the map shown)."""
        path, _ = QFileDialog.getOpenFileName(self, "Open", "",
                                              "Maps and routing (*.nmmap *.nmdesign *.json)")
        if path:
            self.show_file(path)

    def open_path(self, path):
        """A file opened with the app (double-clicked, Open With, dropped on its icon): a map
        or design is shown, a company profile imported; an older .json file by what it holds."""
        lower = path.lower()
        if lower.endswith(".nmprofile"):
            self.import_profile_file(path)
            return
        if lower.endswith(".json"):
            try:
                with open(path, encoding="utf-8") as f:
                    kind = offline.file_kind(json.load(f))
            except (OSError, ValueError):
                kind = None
            if kind is None:  # (a company profile saved as .json)
                self.import_profile_file(path)
                return
        self.show_file(path)

    def show_file(self, path):
        """Show the map saved at `path` (offline: changes apply to the map), and add it to
        Open Recent. A file that is not a map, design or scan is refused, with what it is."""
        try:
            with open(path, encoding="utf-8") as f:
                model = json.load(f)
            kind = offline.file_kind(model)
            if kind == "routing":  # (only the connections: applied to the map shown)
                self.load_routing(path)
                return
            if kind is None:
                QMessageBox.warning(self, APP_NAME, "%s is not a network map or offline "
                                    "design.%s" % (os.path.basename(path), _other_file(model)))
                return
            histories = model.pop("histories", None)
            if kind == "scan":
                model = topology.build(model)
            if kind != "design":  # (every saved map opens as a design: Go Online compares)
                model = offline.as_design(model, now=model.get("generated"))
        except (OSError, ValueError, KeyError) as err:
            QMessageBox.warning(self, APP_NAME, "Could not open %s:\n%s" % (path, err))
            return
        self.source = path
        self.saved_path = path
        self._go_offline_quietly()  # a saved map is changed offline
        load_histories(histories)
        self._add_recent(path)
        self.first_fit = True
        self.log_last = None  # a saved map: the next scan's Log comparison starts afresh
        self.set_model(model)
        self.scan_label.setText("%s  ·  %s" % (os.path.basename(path), self._summary(model)))
        self.busy.hide()

    def save_map(self, ask=False):
        """Save the map: to the file it came from or was last saved to (Save), or a new one
        (Save As, or the first time). Always saved as a design: opened again, it is changed
        offline, and Go Online compares it with the network."""
        if not self.model:
            return
        model = self.model if self.model.get("offline") else offline.as_design(self.model)
        path = self.saved_path if not ask else None
        if not path:
            name = os.path.splitext(self.saved_path)[0] if self.saved_path else \
                "network-map-%s" % time.strftime("%Y-%m-%d-%H%M", time.localtime(
                    self.model.get("generated") or time.time()))
            path, _ = QFileDialog.getSaveFileName(self, "Save As" if ask else "Save",
                                                  name + offline.MAP_EXTENSION,
                                                  "Network maps (*.nmmap)")
        if path:
            model = dict(model, histories=saved_histories(model))
            with open(path, "w") as f:
                json.dump(model, f, indent=1)
            self.saved_path = path
            self._add_recent(path)

    def save_as(self):
        """File → Save As: what to save (the map or only the routing), then where."""
        if not self.model:
            return
        dialog = offlinedialogs.SaveAsDialog("map", self)
        if dialog.exec() != QDialog.Accepted:
            return
        if dialog.kind() == "routing":
            self.save_routing()
        else:
            self.save_map(ask=True)

    # --- workspaces (the Workspace menu) -----------------------------------------------------

    def saved_workspaces(self):
        """{name: workspace}: the workspaces that the user has saved."""
        try:
            return json.loads(self.settings.value("workspaces") or "{}")
        except (TypeError, ValueError):
            return {}

    def _fill_workspaces(self):
        """Fill the Workspace menu: the built-in workspaces, the user's, and save, delete and
        reset."""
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
                "labels": self.act_labels.isChecked(),
                "pa_view": self.act_pa.isChecked(), "view": self.view_mode,
                "use_naming_profile": self.act_use_profile.isChecked()}

    def save_workspace(self):
        """Ask for a name and save the window's current layout as a workspace. True if
        saved."""
        name, ok = QInputDialog.getText(self, "Save Workspace", "Workspace name:",
                                        QLineEdit.Normal, "")
        name = name.strip()
        if not ok or not name:
            return
        if name in WORKSPACES:
            QMessageBox.information(self, APP_NAME, "“%s” is a built-in workspace. Choose "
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

    def _default_widths(self):
        """The sidebar and the Details panel at their first widths (DOCK_WIDTHS)."""
        self.resizeDocks([self.status_dock, self.details_dock], list(DOCK_WIDTHS),
                         Qt.Horizontal)
        if hasattr(self, "panel_widths"):
            self.panel_widths.update(zip((self.status_dock, self.details_dock), DOCK_WIDTHS))

    def use_workspace(self, name):
        """Arrange the window as workspace `name` specifies: panels, page, network and
        filters."""
        import base64
        space = WORKSPACES.get(name) or self.saved_workspaces().get(name)
        if not space:
            return
        if space.get("state"):
            try:
                self.restoreState(base64.b64decode(space["state"]), STATE_VERSION)
                QTimer.singleShot(0, self._remember_panels)
            except (ValueError, TypeError):
                pass
        self.status_dock.setVisible(space.get("status", True))
        self.details_dock.setVisible(space.get("details", True))
        self.map_details = space.get("details", True)
        self.last_page = self._page()
        if self.last_page == "Network":
            self._details_by_user(space.get("details", True))
        else:
            self.details_user_hidden = not space.get("details", True)
        for dock in (self.status_dock, self.details_dock):
            dock.setFloating(False)
        if not space.get("state"):  # a built-in workspace: the panels at their first widths
            self._default_widths()
            QTimer.singleShot(0, self._default_widths)  # (once the panels are laid out)
        page = space.get("page", 0)  # a page's name (older workspaces: its number)
        old_pages = ("Network", "Devices", "Flows", "Switches", "Log")
        if isinstance(page, int):
            page = old_pages[page] if 0 <= page < len(old_pages) else "Network"
        page = RENAMED_PAGES.get(page, page)
        self.tabs.setCurrentIndex(PAGES.index(page) if page in PAGES else 0)
        if "network" in space and space["network"] != self.network_view:
            self.show_network(space["network"])
        if "audio_only" in space and space["audio_only"] != self.act_audio.isChecked():
            self.act_audio.setChecked(space["audio_only"])
            self._audio_only()
        if "labels" in space and space["labels"] != self.act_labels.isChecked():
            self.act_labels.setChecked(space["labels"])
            self._redraw()
        if "use_naming_profile" in space and \
                space["use_naming_profile"] != self.act_use_profile.isChecked():
            self.act_use_profile.setChecked(space["use_naming_profile"])
            self._use_profile_toggled()
        # Its view (older workspaces and the built-in ones: PA View on or off).
        self.set_view(space.get("view") or ("pa" if space.get("pa_view") else "audio"))
        self.settings.setValue("workspace", name)

    def _view_key(self):
        """The view shown, as the view menus name it: Audio View is Network View with audio
        devices only."""
        if self.view_mode == "audio" and self.act_audio.isChecked():
            return "audio_devices"
        return self.view_mode

    def set_view(self, key):
        """Show the map as Network View (the ordinary map), Audio View (audio devices only),
        PA View or Comms View."""
        if key in ("audio", "audio_devices"):  # (Network View: every device again)
            self.act_audio.blockSignals(True)
            self.act_audio.setChecked(key == "audio_devices")
            self.act_audio.blockSignals(False)
            key = "audio"
        self.view_mode = key if key in VIEWS else "audio"
        self.settings.setValue("view_mode", self.view_mode)
        self._show_view()
        if self.model:
            self._redraw()
            self._fill_devices()
            self._fill_issues()
            self._fill_monitoring()  # (the switches in the map's colors)

    def _show_view(self):
        """Every control that shows the view, without each calling back to set_view."""
        self.act_pa.blockSignals(True)
        self.act_pa.setChecked(self.view_mode == "pa")
        self.act_pa.blockSignals(False)
        self.view_actions[self._view_key()].setChecked(True)
        if hasattr(self, "view_box"):
            self.view_box.setCurrentIndex(self.view_box.findData(self._view_key()))

    # --- recent maps, edit commands, the window -------------------------------------------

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
        """Fill File → Open Recent (the maps that still exist) when it opens."""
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
        """Undo, Cut, Copy, … on the widget that has keyboard focus: a text field handles the
        command itself. Copy with a device selected and no text field focused: the device's
        name, IP addresses and MAC addresses."""
        widget = QApplication.focusWidget()
        # (On a Mac the menu's shortcut comes first, before the widget sees the key: every
        # widget that holds text is handled here.) A number box or editable pop-up menu: its
        # text field.
        if widget is not None and not hasattr(widget, command) and \
                callable(getattr(widget, "lineEdit", None)) and widget.lineEdit() is not None:
            widget = widget.lineEdit()
        if isinstance(widget, QLabel):  # selectable text (a note, a "Not read" line)
            if command == "copy" and widget.hasSelectedText():
                self._copy(widget.selectedText())
            elif command == "selectAll" and \
                    widget.textInteractionFlags() & Qt.TextSelectableByMouse:
                widget.setSelection(0, len(widget.text()))
        elif widget is not None and hasattr(widget, command) and \
                not isinstance(widget, (QTableView, mapview.MapView)):
            getattr(widget, command)()
        elif command == "selectAll" and isinstance(widget, QTableView):
            widget.selectAll()
        elif command == "copy" and isinstance(widget, QTableView) and \
                (widget.currentIndex().isValid() or widget.selectionModel().hasSelection()):
            self._copy(table_text(widget))  # (every row selected)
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

    def event(self, event):
        """A side panel's edge dragged (the window's own mouse events are its separators):
        the panels' widths remembered, to come back to when a narrow window is widened."""
        done = super().event(event)
        if event.type() == QEvent.MouseButtonRelease:
            self._remember_panels()
        return done

    def _remember_panels(self):
        for dock in getattr(self, "panel_widths", {}):
            if dock.isVisible():
                self.panel_widths[dock] = dock.width()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_panels(event.size().width())
        QTimer.singleShot(0, self._resized)

    def _resized(self):
        """After a window resize: the side panels back at the user's widths where there is
        room (a narrow window squeezed them)."""
        if not hasattr(self, "panel_widths"):
            return
        docks = [d for d in self.panel_widths if d.isVisible()]
        want = [self.panel_widths[d] for d in docks]
        if docks and any(d.width() < w for d, w in zip(docks, want)) and \
                self.width() - sum(want) >= MIDDLE_MIN + 24:
            self.resizeDocks(docks, want, Qt.Horizontal)

    def _fit_panels(self, width):
        """Like a Mac app's sidebars: a window too narrow for the middle and the side panels
        at their narrowest hides the Details panel, then the sidebar; they come back (sidebar
        first) when it is wide enough again. Panels the user closed stay closed."""
        if not hasattr(self, "details_dock"):
            return
        mins = {self.status_dock: PANEL_MIN[0], self.details_dock: PANEL_MIN[1]}

        def needed(extra=0):
            return MIDDLE_MIN + 24 + extra + sum(
                m for d, m in mins.items() if d.isVisible())
        for dock in (self.details_dock, self.status_dock):
            if dock.isVisible() and needed() > width:
                self.narrow_hidden.append(dock)
                dock.hide()
        for dock in list(reversed(self.narrow_hidden)):
            if needed(mins[dock]) <= width:
                self.narrow_hidden.remove(dock)
                dock.show()
            else:
                break

    def changeEvent(self, event):
        """Keep the Full Screen menu item's wording consistent with the window's state."""
        if event.type() == QEvent.WindowStateChange and hasattr(self, "act_full"):
            self.act_full.setText("Exit Full Screen" if self.isFullScreen() else
                                  "Enter Full Screen")
        super().changeEvent(event)

    def _zoom_window(self):
        """Window → Zoom: maximize the window, or restore it."""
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
        html += ("<p>To zoom the map, pinch, or hold %s and scroll. To move around the map, "
                 "drag or scroll.</p>" % ("⌘" if mac else "Ctrl"))
        QMessageBox.information(self, "Keyboard Shortcuts", html)

    def export_table(self, name=None):
        """Export a table (or, with name None, every table as a workbook): Excel or CSV."""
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
                # (Excel-friendly with a BOM; ConnectCAD reads its headers without one)
                bom = not (name or "").startswith("ConnectCAD")
                with open(path, "w", newline="", encoding="utf-8-sig" if bom else "utf-8") as f:
                    f.write(exports.to_csv(*sheets[0][1]))
            else:
                with open(path, "wb") as f:
                    f.write(exports.to_xlsx(sheets))
        except OSError as err:
            QMessageBox.warning(self, APP_NAME, "Could not save %s:\n%s" % (path, err))
            return None
        rows = sum(len(t[1]) for _, t in sheets)
        message = "Exported %s (%d rows) to %s" % (name or "everything", rows,
                                                   os.path.basename(path))
        self.mode_label.setText(message)
        self.log_page.add([eventlog.entry("info", "Export", message)])
        self._save_event_log()
        return path

    def export_report(self):
        """File → Export → Network Report: ask for a location, then write the PDF."""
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
        if picture.width() > 2400:  # sharp on paper, without an excessive file size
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
            QMessageBox.warning(self, APP_NAME, "Could not save %s" % path)
            return None
        message = "Exported the network report to %s" % os.path.basename(path)
        self.mode_label.setText(message)
        self.log_page.add([eventlog.entry("info", "Export", message)])
        self._save_event_log()
        return path

    def _report_issues(self):
        """The problems as the Errors section currently lists them (live ones included)."""
        return list(self.model.get("issues") or [])

    def export_picture(self):
        """File → Export → Picture of the Map: the whole map as a PNG."""
        if not self.model:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Export Picture of the Map",
                                              "network-map.png", "PNG images (*.png)")
        if path:
            render_scene(self.view.map).save(path)

    def show_errors(self):
        """The Errors window: every problem in full, beside the map; it is updated with each
        scan."""
        if self.errors_window is None:
            self.errors_window = errorswindow.ErrorsWindow(None)
            self.errors_window.activated.connect(self._issue_clicked)
            self.errors_window.showInLog.connect(self.errors_in_log)
        self.errors_window.show_model(self._unsuppressed(self._with_offline(self.model)))
        self.own_window(self.errors_window)

    def errors_in_log(self):
        """The Log, showing errors and warnings only."""
        self.tabs.setCurrentWidget(self.log_page)
        self.log_page.show_box.setCurrentIndex(1)

    def show_log(self):
        """Scan → Scan Log: the scanner's own log of the last scan, in a window."""
        dialog = QDialog(None)
        dialog.setWindowTitle("Scan Log")
        dialog.resize(700, 480)
        text = QPlainTextEdit("\n".join(getattr(self, "log", [])))
        text.setReadOnly(True)
        QVBoxLayout(dialog).addWidget(text)
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        self.own_window(dialog)

    def report_bug(self):
        """Help → Report a Bug…: describe the problem, save the report file, then open an
        email with it attached and a GitHub issue (as chosen)."""
        from .bugdialog import BugDialog
        dialog = BugDialog(self.settings.value("bug_send_to") or "",
                           self.settings.value("bug_email") not in (False, "false"),
                           self.settings.value("bug_issue") not in (False, "false"))
        if not dialog.exec():
            return
        values = dialog.values()
        self.settings.setValue("bug_send_to", values["send_to"])
        self.settings.setValue("bug_email", values["email"])
        self.settings.setValue("bug_issue", values["issue"])
        start = os.path.join(os.path.expanduser("~/Desktop") if os.path.isdir(
            os.path.expanduser("~/Desktop")) else os.path.expanduser("~"),
            bugreport.default_name())
        path, _ = QFileDialog.getSaveFileName(None, "Save Bug Report", start,
                                              "Bug reports (*.zip)")
        if not path:
            return
        if not path.lower().endswith(".zip"):
            path += ".zip"
        try:
            self.write_bug_report(path, values["description"], values["include_map"])
        except OSError as e:
            QMessageBox.warning(None, "Report a Bug", "The report could not be saved: %s" % e)
            return
        self.mode_label.setText("Bug report saved: %s" % path)
        if values["issue"]:
            QDesktopServices.openUrl(QUrl(bugreport.issue_url(HELP_URL, values["description"],
                                                              __version__)))
        if values["email"]:
            self._email_bug_report(path, values)
        elif not values["issue"]:
            self._reveal(path)

    def offer_crash_report(self, runs):
        """The last run closed unexpectedly or had errors: Send Report (a GitHub issue in the
        browser and the report file to attach), Show Files, or Ignore (crashreport)."""
        from .. import cli, crashreport
        where = crashreport.folder(cli.log_path())
        run = crashreport.merged(runs)
        box = QMessageBox(self)
        box.setWindowTitle("Crash Report")
        box.setIcon(QMessageBox.Warning)
        box.setText("Network Mapper closed unexpectedly last time." if run["crashed"] else
                    "Network Mapper had an error last time.")
        box.setInformativeText("Send a report? It opens a GitHub issue in your browser and "
                               "saves a report file to attach to it. Addresses, MACs and "
                               "names are replaced with made-up values.")
        send = box.addButton("Send Report", QMessageBox.AcceptRole)
        files = box.addButton("Show Files", QMessageBox.ActionRole)
        box.addButton("Ignore", QMessageBox.RejectRole)
        box.setDefaultButton(send)
        box.exec()
        chosen = box.clickedButton()
        crashreport.clear(where, runs)
        if chosen not in (send, files):
            return
        hider = crashreport.Hider(self._known_names())
        path = os.path.join(where, crashreport.default_name())
        events = eventlog.to_csv(self.log_page.entries) if self.log_page.entries else ""
        try:
            crashreport.write_zip(path, crashreport.report_text(
                run, __version__, bugreport.system_lines(__version__)), hider,
                cli.log_path(), events)
        except OSError as e:
            QMessageBox.warning(self, "Crash Report", "The report could not be saved: %s" % e)
            return
        if chosen is send:
            QDesktopServices.openUrl(QUrl(crashreport.issue_url(HELP_URL, run, __version__,
                                                                hider)))
        self._reveal(path)
        self.mode_label.setText("Crash report saved: %s" % path)

    def _known_names(self):
        """Every device's and switch's name: the map's, and the last session's (a crash
        report hides them)."""
        names = set()
        models = [self.model or {}]
        try:
            models.append(json.loads(self.settings.value("log_last_model", "") or "{}"))
        except ValueError:
            pass
        for model in models:
            for d in list(model.get("devices") or []) + list(model.get("switches") or []):
                if isinstance(d, dict) and d.get("name"):
                    names.add(str(d["name"]))
        return names

    def write_bug_report(self, path, description="", include_map=False):
        """Save the bug report file (see bugreport). Returns the names of the files in it."""
        from .. import cli
        settings = {}
        for key in self.settings.allKeys():
            if key in ("geometry", "windowState", "event_log", "state_history") or \
                    key.startswith("bug_"):
                continue
            value = self.settings.value(key)
            if isinstance(value, (str, int, float, bool, list, dict)) or value is None:
                settings[key] = value
        settings["prefs"] = dict(self.prefs)
        secrets = bugreport.secret_values(settings)
        text = bugreport.report_text(
            description, __version__, cards=[i.to_dict() for i in self.interfaces],
            errors=self.sidebar.problem_texts(), scan_log=getattr(self, "log", []),
            settings=settings)
        events = eventlog.to_csv(self.log_page.entries) if self.log_page.entries else ""
        return bugreport.write_zip(path, text, cli.log_path(), events,
                                   self.model if include_map and self.model else None,
                                   secrets)

    def _email_bug_report(self, path, values):
        """A new email with the report attached, in the system's mail program; if it cannot
        take the file, an email without it and the file shown in its folder."""
        subject = bugreport.subject(values["description"])
        body = bugreport.email_body(values["description"], __version__)
        result = []
        worker = threading.Thread(target=lambda: result.append(bugreport.email_with_file(
            path, values["send_to"], subject, body)), daemon=True)
        worker.start()
        waited = [0]

        def check():
            waited[0] += 1
            if not result and waited[0] < 300:  # (up to 150 s: the mail program may ask)
                QTimer.singleShot(500, check)
            elif not (result and result[0]):
                QDesktopServices.openUrl(QUrl(bugreport.mailto_url(
                    values["send_to"], subject,
                    bugreport.email_body(values["description"], __version__, path))))
                self._reveal(path)
        QTimer.singleShot(500, check)

    def _reveal(self, path):
        """Show the file in its folder (selected, on a Mac)."""
        import subprocess
        try:
            if sys.platform == "darwin":
                subprocess.Popen(["open", "-R", path], **netif.hidden())
                return
        except OSError:
            pass
        QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.dirname(path)))

    def show_log_file(self):
        """Help → Show Log File: the folder of the app's log (the scanner's lines and any crash,
        written when the app has no console), for a problem report."""
        from .. import cli
        path = cli.log_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.dirname(path)))
        self.mode_label.setText("Log file: %s" % path)

    def about(self):
        """Help → About Network Mapper: the app's name and version."""
        QMessageBox.about(self, APP_NAME, "<b>%s %s</b><p>Maps Dante, Milan / AVB and "
                          "Powersoft audio networks: switches, devices, clocks and audio "
                          "flows.</p>"
                          % (APP_NAME, __version__))

    def closeEvent(self, event):
        """Stop the background monitors, remember the window's layout, and close the
        scanner."""
        from .powersoftview import close_windows
        close_windows()  # (the meter and gain reduction history windows)
        self.pinger.stop()
        self.wan.stop()
        if not self.trunk.clear_now():  # (Trunk Mode's addresses go with the app)
            QMessageBox.warning(self, "Trunk Mode", "The Trunk Mode addresses were not "
                                "removed. They are removed when the app starts again, or "
                                "when the computer restarts.")
        if not self.prefs.get("keep_log"):  # the next session starts with an empty Log
            for key in ("event_log", "offline_devices"):
                self.settings.remove(key)
        self.settings.setValue("geometry", self.saveGeometry())
        self.settings.setValue("windowState", self.saveState(STATE_VERSION))
        if self.engine:
            self.engine.close()
        for window in list(self.side_windows) + list(self.log_page.entry_windows):
            window.close()  # (windows of their own close with it)
        super().closeEvent(event)


class CalmStyle(QProxyStyle):
    """Fusion, with tooltips that wait until the pointer rests on an item (1.5 s, not Qt's
    0.7 s): available when wanted, without appearing over the page as the pointer passes."""

    wake_ms = 1500  # Settings → Appearance → Show tooltips; -1: never

    def styleHint(self, hint, option=None, widget=None, data=None):
        """The tooltip delays (from Settings); everything else as Fusion has it."""
        if hint == QStyle.SH_ToolTip_WakeUpDelay:
            return CalmStyle.wake_ms if CalmStyle.wake_ms >= 0 else 10 ** 8
        if hint == QStyle.SH_ToolTip_FallAsleepDelay:
            return 600
        return super().styleHint(hint, option, widget, data)

    def pixelMetric(self, metric, option=None, widget=None):
        """No extra frame around a tooltip's text (its padding is in the style sheet), so that
        the box fits its text closely; everything else as Fusion has it."""
        if metric == QStyle.PM_ToolTipLabelFrameWidth:
            return 0
        return super().pixelMetric(metric, option, widget)


def render_scene(scene, scale=1.0):
    """The whole of a graphics scene (the map) as a picture, `scale` times its size.
    Returns a QImage."""
    rect = scene.sceneRect()
    image = QImage(max(1, int(rect.width() * scale)), max(1, int(rect.height() * scale)),
                   QImage.Format_ARGB32)
    image.fill(scene.backgroundBrush().color())
    with QPainter(image) as p:
        p.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
        scene.render(p)
        return image


def _start_engine(window, options):
    """Choose the scanner. On a Mac, Milan / AVB requires the packet filter devices: if the
    user can already open them (set up once by this app, or by Wireshark), everything is
    scanned as the user, without a password; if not, the app offers the one-time setup (once:
    "Not Now" is remembered, and Scan → Set Up Milan / AVB Access performs it later)."""
    if options.get("demo") or options.get("load"):
        window.set_engine(engine.LocalEngine(), "Demo network" if options.get("demo")
                          else "Saved map")
        return
    if sys.platform == "darwin" and os.geteuid() != 0:
        if engine.bpf_ready():
            window.set_engine(engine.LocalEngine(), "Full scan (Milan / AVB included)")
            return
        if window.settings.value("avb_setup") != "declined":
            QTimer.singleShot(300, window.offer_avb_setup)
            return
        window.set_engine(engine.LocalEngine(), "No Milan / AVB: Scan → Set Up Milan / AVB "
                                                "Access")
        return
    admin = (os.geteuid() == 0) if hasattr(os, "geteuid") else True
    window.set_engine(engine.LocalEngine(), "Full scan" if admin else
                      "Not running as root: no Milan / AVB or clock leader")


def _other_file(data):
    """What a file that is not a map holds, as a sentence (or "")."""
    if isinstance(data, dict) and any(str(k).startswith("/api/") for k in data):
        return (" It is a Clear-Com station dump (python -m dante_mapper.ccm --dump): its "
                "station's answers, not a map.")
    if isinstance(data, dict) and ("naming" in data or "logins" in data or "vlans" in data):
        return " It is a company profile: use File → Import Company Profile…"
    return ""


class _Application(QApplication):
    """The application. macOS: a file opened with the app in the Finder arrives as an event
    to the application, not an argument. Handled here, not by an event filter on the
    application: a filter written in Python runs for every event of every widget, also while
    Qt deletes widgets, and that crashed (a garbage collection on another thread in between)."""

    window = None
    waiting = ()

    def event(self, event):
        if event.type() == QEvent.FileOpen and event.file():
            from .. import cli
            # (macOS also passes what is on the command line this way, a debugger's own
            # folder for one: only profiles, maps and designs are opened.)
            paths = cli.opened_files([event.file()])
            if self.window is None:  # (before the window is up: opened once it is)
                self.waiting = tuple(self.waiting) + tuple(paths)
            for path in paths if self.window is not None else ():
                QTimer.singleShot(0, lambda path=path: self.window.open_path(path))
            return True
        return super().event(event)


def _running_marker():
    """Windows: a named mutex that says the app is running, so that its installer and
    uninstaller ask for it to be closed first (AppMutex in windows_installer.iss). Kept open
    for the life of the process."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        return ctypes.windll.kernel32.CreateMutexW(None, False, APP_MUTEX)
    except (AttributeError, OSError):
        return None


APP_MUTEX = "NetworkMapperRunning"


def run(options, selftest=None, quit_after=None, files=()):
    """Start the app: show the main window and its scanner, and run until it closes. With
    `selftest`, run the GUI self-test instead (from the source code only: the downloadable
    apps do not include it). With `quit_after` (seconds), close automatically: the release
    build's check that a built app opens. Returns the exit code."""
    from .. import cli, crashreport
    watch, earlier = None, []
    if not selftest and not quit_after:  # (crash reports: see crashreport)
        where = crashreport.folder(cli.log_path())
        earlier = crashreport.pending(where)  # (before this run's own files)
        watch = crashreport.Watch(where, __version__)
    console_hook = sys.excepthook

    def logged(kind, value, tb):
        import traceback
        text = "".join(traceback.format_exception(kind, value, tb))
        if watch is not None:
            watch.error(text)
        if sys.stdout is None:  # the built app (no console): to the log file
            cli.to_log("Crash:\n" + text)
        else:
            console_hook(kind, value, tb)
    sys.excepthook = logged
    threading.excepthook = lambda args: logged(args.exc_type, args.exc_value,
                                               args.exc_traceback)
    if sys.stdout is None:
        cli.to_log("Network Mapper %s started (%s)" % (__version__, sys.platform))
    app = QApplication.instance() or _Application(sys.argv[:1])
    gcguard.install(app)  # (the collector on this thread only: see gcguard.py)
    app.setApplicationName(APP_NAME)
    app.setOrganizationName("NetworkMapper")
    app.setStyle(CalmStyle("Fusion"))
    install_keyboard_focus(app)  # (a focus outline only from the Tab key)
    if selftest:
        try:
            from . import selftest as st
        except ImportError:
            print("The self-test is not included in this build. Run it from the source code.")
            return 2
        return st.run(app, options, selftest)
    app.running_marker = _running_marker()  # (held open while the app runs)
    window = MainWindow(options)
    window.show()
    if isinstance(app, _Application):
        app.window = window
        files = list(files or ()) + list(app.waiting)
    for path in files or ():  # (a file double-clicked: opened once the window is up)
        QTimer.singleShot(0, lambda path=path: window.open_path(path))
    if not quit_after:  # (not in the release build's start check)
        QTimer.singleShot(500, window.first_start)
    if earlier:  # (the last run crashed or had errors: offer a report)
        QTimer.singleShot(2500, lambda: window.offer_crash_report(earlier))
    _start_engine(window, options)
    if quit_after:
        QTimer.singleShot(int(float(quit_after) * 1000), window.close)
    _close_on_stop(app, window)
    code = app.exec()
    if watch is not None:
        watch.stop()  # (quit normally: no crash)
    return code


def _close_on_stop(app, window):
    """Stopped from outside (Ctrl+C, a terminal or an editor such as VS Code ending the run):
    close the window as Quit does, so that Trunk Mode's addresses are removed. Python sees a
    signal only when it runs: a timer gives it the chance while Qt waits."""
    import signal

    def stop(*_args):
        QTimer.singleShot(0, window.close)
    for name in ("SIGTERM", "SIGINT", "SIGHUP"):
        if hasattr(signal, name):
            try:
                signal.signal(getattr(signal, name), stop)
            except (OSError, ValueError):  # (not the main thread, or not allowed here)
                pass
    app.stop_tick = QTimer(app)
    app.stop_tick.timeout.connect(lambda: None)
    app.stop_tick.start(500)
