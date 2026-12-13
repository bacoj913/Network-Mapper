"""The sidebar: a source list for navigation, like the sidebars in Finder and Mail.

    ERRORS      the current problems, each in the color of its severity; click one to go to it
    GROUPS      the user's quick-select groups: select one and every page shows only its devices
    DEVICES     every device, by type; click one to locate it on the map
    SWITCHES    the switches, routers and access points: a switch opens its ports

Clicking a section's heading collapses or expands it (the state is remembered), and View →
Sidebar or the toolbar's sidebar button hides the whole sidebar.
"""

import json

import shiboken6

from PySide6.QtCore import QSettings, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QPalette
from PySide6.QtWidgets import QAbstractItemView, QMenu, QTreeWidget, QTreeWidgetItem

from . import theme
from .. import roles, topology
from ..layout import natural_key
from .widgets import Blinker, issue_lines

KIND_ROLE = Qt.UserRole + 1  # "issue", "group", "device", "switch" or "section"
ID_ROLE = Qt.UserRole + 2
SWITCH_ROLE = Qt.UserRole + 3
OFFLINE_ROLE = Qt.UserRole + 4  # the id of a device that went offline
COUNTER_ROLE = Qt.UserRole + 5  # a port counter's key: "<switch id>:<ifIndex>:<counter>"
SUPPRESSED_ROLE = Qt.UserRole + 6  # an issue suppressed for this session
SECTIONS = ("problems", "groups", "devices", "switches")
TITLES = {"problems": "Errors", "groups": "Groups", "devices": "Devices",
          "switches": "Switches and Routers"}
ALL = "All Devices"
SECTION_TIPS = {"problems": "Errors (red) and warnings (amber)"}


class Sidebar(QTreeWidget):
    """The sidebar's tree: a heading for each section, with its items under it. Clicks and
    right-clicks are emitted as the signals below, for the window to act on."""

    issueActivated = Signal(object, object)  # device id, switch id
    openErrors = Signal()  # every error in full, in a separate window
    portErrors = Signal(str, str)  # a port's errors: switch id, ifIndex
    errorsInLog = Signal()
    dismissOffline = Signal(object)  # a device that went offline (None: all of them)
    clear = Signal(object)  # [(an issue's text, device id)]: hidden until read again
    suppress = Signal(str, object, bool)  # an issue's text, device id; suppress or stop
    deviceActivated = Signal(str)
    switchActivated = Signal(str)
    groupChosen = Signal(object)  # a group's name, or None for every device
    groupMenu = Signal(object, object)  # group name or None, global position
    deviceMenu = Signal(str, object)  # device id, global position

    def __init__(self, dot_icon):
        """Build the empty sections, collapsed or expanded as they were left. `dot_icon(color)`
        makes the small colored dot shown beside each item."""
        super().__init__()
        self.dot_icon = dot_icon  # color -> QIcon
        self.setHeaderHidden(True)
        self.setRootIsDecorated(False)
        self.setIndentation(14)
        self.setAnimated(True)
        self.setUniformRowHeights(False)
        # (each row on one line, cut with "…" at the scroll bar: a long name with no spaces
        # could not wrap and ran under it; the full text is in the row's tooltip)
        self.setWordWrap(False)
        self.setTextElideMode(Qt.ElideRight)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.header().setStretchLastSection(True)
        self.setExpandsOnDoubleClick(False)
        self.setSelectionMode(QAbstractItemView.SingleSelection)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._menu)
        self.itemClicked.connect(self._clicked)
        self.itemDoubleClicked.connect(self._double_clicked)
        self.itemExpanded.connect(self._remember)
        self.itemCollapsed.connect(self._remember)
        self.settings = QSettings()
        try:
            self.folded = set(json.loads(self.settings.value("sidebar_folded", "[]") or "[]"))
        except ValueError:
            self.folded = set()
        self.group = None  # the selected group, or None
        self.issues, self.blinking = {}, []  # problems by device; the (item, color) that flash
        Blinker.shared().tick.connect(self._blink)
        self.sections = {}
        bold = QFont()
        bold.setBold(True)
        bold.setPointSizeF(bold.pointSizeF() * 0.85)
        for key in SECTIONS:
            item = QTreeWidgetItem([TITLES[key].upper()])
            item.setData(0, KIND_ROLE, "section")
            item.setData(0, ID_ROLE, key)
            item.setFont(0, bold)
            item.setFlags(Qt.ItemIsEnabled)
            item.setForeground(0, QBrush(QColor(theme.STATUS["other"])))
            item.setChildIndicatorPolicy(QTreeWidgetItem.ShowIndicator)
            item.setToolTip(0, SECTION_TIPS.get(key, ""))
            self.addTopLevelItem(item)
            self.sections[key] = item
        self.setRootIsDecorated(True)

    # --- filling ------------------------------------------------------------------------

    def show_model(self, model, severity, category, shown, groups):
        """Fill every section from a map. `severity` is {device id: "error" or "warning"},
        `category(device)` gives a device's type as shown, `shown(device)` is False for a device
        to leave out (Audio Devices Only), and `groups` is {name: [device ids on this map]}."""
        self.setUpdatesEnabled(False)
        for item in self.sections.values():
            for child in item.takeChildren():
                # (a taken item and its children hold each other: deleted here, else kept)
                shiboken6.delete(child)
        self._fill_problems(model["issues"])
        self._fill_groups(groups)
        self.issues = {}
        for issue in model["issues"]:
            if issue.get("device"):
                self.issues.setdefault(issue["device"], []).append(issue)
        self.blinking = []
        self._fill_devices([d for d in model["devices"] if shown(d) and d["kind"] != "network"],
                           severity, category)
        self._fill_switches(model)
        for key, item in self.sections.items():
            item.setExpanded(key not in self.folded)
        self.setUpdatesEnabled(True)

    def _fill_problems(self, issues):
        """The Errors section: each problem in the color of its severity (or "No errors")."""
        section = self.sections["problems"]
        hidden = [i for i in issues if i.get("suppressed")]  # (this session: Suppress)
        issues = [i for i in issues if not i.get("suppressed")]
        count = sum(1 for i in issues if i["severity"] in ("error", "warning"))
        section.setText(0, "ERRORS  (%d)" % count)  # errors and warnings (not notes)
        if not issues:
            item = QTreeWidgetItem(["No errors"])
            item.setData(0, KIND_ROLE, "issue")
            section.addChild(item)
        for issue in issues:
            color = theme.STATUS.get(issue["severity"], "#888")
            item = QTreeWidgetItem([issue["text"]])
            item.setForeground(0, QBrush(QColor(color)))
            item.setToolTip(0, issue_lines([issue]))  # in full, however narrow the sidebar is
            item.setData(0, KIND_ROLE, "issue")
            item.setData(0, ID_ROLE, issue.get("device"))
            item.setData(0, SWITCH_ROLE, issue.get("switch"))
            item.setData(0, OFFLINE_ROLE, issue.get("offline"))
            item.setData(0, COUNTER_ROLE, (issue.get("counter") or {}).get("key"))
            section.addChild(item)
        if hidden:  # suppressed issues: muted, in a group of their own, folded
            muted = QColor(theme.colors(theme.is_dark())["muted"])
            group = QTreeWidgetItem(["Suppressed  (%d)" % len(hidden)])
            group.setForeground(0, QBrush(muted))
            group.setData(0, KIND_ROLE, "suppressed")
            section.addChild(group)
            for issue in hidden:
                item = QTreeWidgetItem([issue["text"]])
                item.setForeground(0, QBrush(muted))
                item.setToolTip(0, issue_lines([issue]))
                item.setData(0, KIND_ROLE, "issue")
                item.setData(0, ID_ROLE, issue.get("device"))
                item.setData(0, SWITCH_ROLE, issue.get("switch"))
                item.setData(0, SUPPRESSED_ROLE, True)
                group.addChild(item)
            group.setExpanded(False)

    def _fill_groups(self, groups):
        """The Groups section: All Devices, then each group with its device count; the group
        in use is shown in bold."""
        section = self.sections["groups"]
        section.setText(0, "GROUPS  (%d)" % len(groups))
        for name in [ALL] + sorted(groups, key=natural_key):
            count = "" if name == ALL else "  (%d)" % len(groups[name])
            item = QTreeWidgetItem([name + count])
            item.setData(0, KIND_ROLE, "group")
            item.setData(0, ID_ROLE, None if name == ALL else name)
            if (name == ALL and self.group is None) or name == self.group:
                f = item.font(0)
                f.setBold(True)
                item.setFont(0, f)
            section.addChild(item)
        if self.group is not None and self.group not in groups:
            self.group = None

    def _fill_devices(self, devices, severity, category):
        """The Devices section: a folder for each type, each device in it with its status dot
        (which flashes if the device has a problem)."""
        section = self.sections["devices"]
        by_type = {}
        for d in devices:
            by_type.setdefault(category(d), []).append(d)
        section.setText(0, "DEVICES  (%d)" % len(devices))
        for kind in sorted(by_type, key=natural_key):
            folder = QTreeWidgetItem(["%s  (%d)" % (kind, len(by_type[kind]))])
            folder.setData(0, KIND_ROLE, "section")
            folder.setData(0, ID_ROLE, "devices/" + kind)
            folder.setFlags(Qt.ItemIsEnabled)
            section.addChild(folder)
            for d in sorted(by_type[kind], key=lambda d: natural_key(d["name"])):
                item = QTreeWidgetItem([d["name"]])
                sev = severity.get(d["id"])
                if sev:  # its row in the color of its problem, flashing with the others
                    self.blinking.append((item, theme.STATUS[sev]))
                    item.setBackground(0, QBrush(_tint(theme.STATUS[sev], True)))
                about = "  ·  ".join(x for x in (
                    d["name"], roles.display(d.get("role")), ", ".join(d.get("ips") or []))
                    if x)
                if topology.in_standby(d):  # an amplifier in standby: grayed out
                    item.setForeground(0, self.palette().color(QPalette.PlaceholderText))
                    about += "  ·  In standby"
                mine = self.issues.get(d["id"])
                item.setToolTip(0, about + ("<br>" + issue_lines(mine) if mine else ""))
                item.setData(0, KIND_ROLE, "device")
                item.setData(0, ID_ROLE, d["id"])
                folder.addChild(item)
            folder.setExpanded(("devices/" + kind) not in self.folded)

    def _fill_switches(self, model):
        """The Switches and Routers section: the managed switches, then the routers, access
        points and other network equipment."""
        section = self.sections["switches"]
        gear = [d for d in model["devices"] if d["kind"] == "network"]  # network equipment
        section.setText(0, "SWITCHES AND ROUTERS  (%d)" % (len(model["switches"]) + len(gear)))
        for s in sorted(model["switches"], key=lambda s: natural_key(s["name"])):
            item = QTreeWidgetItem([s["name"]])
            item.setToolTip(0, "  ·  ".join(x for x in (s["name"], s.get("ip")) if x))
            item.setData(0, KIND_ROLE, "switch")
            item.setData(0, ID_ROLE, s["id"])
            section.addChild(item)
        for d in sorted(gear, key=lambda d: natural_key(d["name"])):
            item = QTreeWidgetItem([d["name"]])
            item.setToolTip(0, "%s  ·  %s" % (d["name"], roles.display(d.get("role")) or
                                              "Network Device"))
            item.setData(0, KIND_ROLE, "device")
            item.setData(0, ID_ROLE, d["id"])
            section.addChild(item)

    # --- using it -----------------------------------------------------------------------

    def _double_clicked(self, item, _column=0):
        """A problem double-clicked: a port's errors, what they are (in Config); any other,
        in full, in the Errors window."""
        if item.data(0, KIND_ROLE) != "issue":
            return
        switch, port, counter = (str(item.data(0, COUNTER_ROLE) or "").split(":") +
                                 ["", "", ""])[:3]
        if switch and port and counter in ("in_errors", "out_errors", "in_discards",
                                           "out_discards"):
            self.portErrors.emit(switch, port)
        else:
            self.openErrors.emit()

    def _clicked(self, item, _column=0):
        """A click: collapse or expand a heading, or go to the problem, device, switch or
        group."""
        kind = item.data(0, KIND_ROLE)
        if kind in ("section", "suppressed"):
            item.setExpanded(not item.isExpanded())
        elif kind == "issue":
            self.issueActivated.emit(item.data(0, ID_ROLE), item.data(0, SWITCH_ROLE))
        elif kind == "device":
            self.deviceActivated.emit(item.data(0, ID_ROLE))
        elif kind == "switch":
            self.switchActivated.emit(item.data(0, ID_ROLE))
        elif kind == "group":
            self.group = item.data(0, ID_ROLE)
            self.groupChosen.emit(self.group)

    def _blink(self, on):
        """One beat of the shared blinker: flash the rows of devices with problems (in the
        color of the worst: an error or a warning)."""
        for item, color in self.blinking:
            try:
                item.setBackground(0, QBrush(_tint(color, on)))
            except RuntimeError:  # removed by the last fill
                pass

    def _remember(self, item):
        """Save which headings are collapsed, so that the sidebar opens as it was left."""
        key = item.data(0, ID_ROLE)
        if item.data(0, KIND_ROLE) != "section" or not key:
            return
        if item.isExpanded():
            self.folded.discard(key)
        else:
            self.folded.add(key)
        self.settings.setValue("sidebar_folded", json.dumps(sorted(self.folded)))

    def _menu(self, pos):
        """A right-click: the menu for a group, a device or the errors."""
        item = self.itemAt(pos)
        where = self.viewport().mapToGlobal(pos)
        kind = item.data(0, KIND_ROLE) if item else None
        if kind == "group" or (kind == "section" and item.data(0, ID_ROLE) == "groups"):
            self.groupMenu.emit(item.data(0, ID_ROLE) if kind == "group" else None, where)
        elif kind == "device":
            self.deviceMenu.emit(item.data(0, ID_ROLE), where)
        elif kind == "issue" or (kind == "section" and item.data(0, ID_ROLE) == "problems"):
            menu = QMenu(self)
            menu.addAction("Open Errors Window", self.openErrors)
            menu.addAction("Show in Log", self.errorsInLog)
            menu.addSeparator()
            if kind == "issue" and item.data(0, OFFLINE_ROLE):
                menu.addAction("Clear This Offline Device",
                               lambda: self.dismissOffline.emit(item.data(0, OFFLINE_ROLE)))
            if any(section.child(i).data(0, OFFLINE_ROLE) for section in [
                    self.sections["problems"]] for i in range(section.childCount())):
                menu.addAction("Clear All Offline Devices",
                               lambda: self.dismissOffline.emit(None))
            menu.addSeparator()
            shown = [section.child(i) for section in [self.sections["problems"]]
                     for i in range(section.childCount())]
            shown = [(c.text(0), c.data(0, ID_ROLE)) for c in shown
                     if not c.data(0, OFFLINE_ROLE) and not c.data(0, SUPPRESSED_ROLE)
                     and c.data(0, KIND_ROLE) == "issue" and c.text(0) != "No errors"]
            if kind == "issue" and (item.text(0), item.data(0, ID_ROLE)) in shown:
                menu.addAction("Clear", lambda: self.clear.emit(
                    [(item.text(0), item.data(0, ID_ROLE))])).setToolTip(
                    "Hide this issue until the device is read again: shown again if still "
                    "reported")
            if shown:
                menu.addAction("Clear All", lambda: self.clear.emit(shown)).setToolTip(
                    "Hide every issue until its device is read again: shown again if still "
                    "reported")
            if kind == "issue":
                menu.addAction("Copy", lambda: self._copy(item.text(0)))
                if item.data(0, SUPPRESSED_ROLE):
                    menu.addAction("Stop Suppressing", lambda: self.suppress.emit(
                        item.text(0), item.data(0, ID_ROLE), False))
                elif item.text(0) != "No errors" and not item.data(0, OFFLINE_ROLE):
                    menu.addAction("Suppress", lambda: self.suppress.emit(
                        item.text(0), item.data(0, ID_ROLE), True)).setToolTip(
                        "Hide this issue until the app quits")
            menu.addAction("Copy All Errors", lambda: self._copy("\n".join(
                self.sections["problems"].child(i).text(0)
                for i in range(self.sections["problems"].childCount()))))
            menu.exec(where)

    def _copy(self, text):
        """Put `text` on the clipboard."""
        from PySide6.QtWidgets import QApplication
        QApplication.clipboard().setText(text)

    def problem_texts(self):
        """The text of every line in the Errors section."""
        section = self.sections["problems"]
        return [section.child(i).text(0) for i in range(section.childCount())]


def _tint(color, on):
    """A row's background for a problem: its color, strong on the blinker's beat."""
    tint = QColor(color)
    tint.setAlpha(90 if on else 20)
    return tint
