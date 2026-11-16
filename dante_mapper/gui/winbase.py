"""The main window's shared names: constants, small helpers, the Details panel and the
dock headings (used by window.py and its parts, win_*.py)."""

import json

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QLabel, QProxyStyle, QPushButton, QStyle, QTextBrowser,
                               QVBoxLayout, QWidget)

from .. import eventlog, layout as L

from . import icons, switches, theme


APP_NAME = "Network Mapper"
# The pages, in the order of the toolbar's segmented control (and Ctrl/⌘+1 to 7). These names
# are also keys (workspaces, the search field's placeholders): change them everywhere at once.
PAGES = ("Network", "Devices", "Flows", "Connections", "Clock", "Config", "Log")
RENAMED_PAGES = {"Switches": "Config"}  # (saved workspaces and settings use the old names)
# The search field's placeholder on each page: on the map it finds, in a table it filters.
PLACEHOLDERS = {"Network": "Find a device", "Devices": "Filter devices", "Flows": "Filter flows",
                "Connections": "Filter devices", "Clock": "Filter devices",
                "Config": "Find a device", "Log": "Filter the Log"}
HELP_URL = "https://github.com/bacoj913/Network-Mapper"
# A device's kind as shown to the user, in Title Case (the Type column, the sidebar's
# categories), when it has no role of its own.
KIND_NAMES = {"dante": "Dante", "amplifier": "Amplifier", "avb": "Milan / AVB", "other": "Other",
              "network": "Network Equipment", "group": "Group", "self": "This Computer"}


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


class DetailsPanel(QWidget):
    """The Details panel (right): the selected device, switch or flow, with a Flash Front
    Panel button for devices that support it, and a line for notes (ping results and the
    like)."""

    flashClicked = Signal()
    linkClicked = Signal(str)

    def __init__(self):
        """Lay out the title, the Flash button, the note line and the body."""
        super().__init__()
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
        super().__init__(theme.heading(dock.windowTitle()))
        dock.windowTitleChanged.connect(lambda title: self.setText(theme.heading(title)))


SORT_ROLE = Qt.UserRole + 5  # a table cell's sort key (natural order: 10.0.0.9 before .22)
# File → Export: each table's menu item.
EXPORT_TITLES = {"Routing": "Routing Table…", "Devices": "Devices…",
                 "Switch Ports": "Switch Ports…", "VLANs": "VLANs…", "Clocks": "Clocks…",
                 "Errors": "Errors…"}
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
# The pages rebuilt from each new map when they are shown (the map is always drawn).
# (Connections is always rebuilt: it is quick, and drawing the window while it has never been
# built crashes PySide.)
TABLE_PAGES = {"Devices", "Flows", "Config", "Clock"}
REREAD_DELAY = 1.5  # seconds: after a change to a device, before it is read again
POWER_CHECK_SECONDS = 15  # Turn On / Standby: how long to wait for the amplifier to change
KNOWN_NAMES = 2000  # the device names remembered by MAC, for devices found later unnamed
MAX_COLUMN = 180  # px: longer text is truncated, and shown in full in the cell's tooltip
# Narrower for Status and Type, so the key columns (Name to Switch) fit on a laptop screen beside
# the sidebar and Details, with macOS's wider font too.
COLUMN_CAPS = {"Status": 120, "Type": 120}
STATE_VERSION = 2  # of the saved window layout
# Built-in workspaces: the panels shown, and the page.
# The views: the toolbar's View pop-up menu and the View menu (key: title, tooltip).
VIEWS = {"audio": ("Network View", "The ordinary map: every device on its switch port"),
         "pa": ("PA View", "The map laid out as a PA seen from FOH, in the color code"),
         "comms": ("Comms View", "Intercom devices: Clear-Com / HME, RTS / Telex, Riedel, "
                   "Green-GO, Pliant")}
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
                "unica_password", "switches", "snmp_v3", "switch_login")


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
