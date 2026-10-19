"""The sidebar: a source list for getting around, like Finder's or Mail's.

    ERRORS      what's wrong now, each in its severity's colour; click one to go to it
    GROUPS      your quick-select groups: pick one and every page shows only those devices
    DEVICES     every device, by type; click one to find it on the map
    SWITCHES    the switches (and routers, access points): a switch opens its ports

Each section folds away with a click on its heading (and stays as you left it), and the
whole sidebar hides with View → Sidebar or the toolbar's sidebar button.
"""

import json

from PySide6.QtCore import QSettings, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont
from PySide6.QtWidgets import QAbstractItemView, QMenu, QTreeWidget, QTreeWidgetItem

from . import theme
from ..layout import natural_key
from .widgets import Blinker, issue_lines

KIND_ROLE = Qt.UserRole + 1  # "issue", "group", "device", "switch" or "section"
ID_ROLE = Qt.UserRole + 2
SWITCH_ROLE = Qt.UserRole + 3
OFFLINE_ROLE = Qt.UserRole + 4  # a device that went offline: its id
SECTIONS = ("problems", "groups", "devices", "switches")
TITLES = {"problems": "Errors", "groups": "Groups", "devices": "Devices",
          "switches": "Switches and Routers"}
ALL = "All Devices"
SECTION_TIPS = {
    "problems": "What's wrong now: red for an error (it stops audio), amber for a warning. "
                "Click one to go to it, double-click for the Errors window, right-click for "
                "more. Click this heading to fold the list away.",
    "groups": "Your quick-select groups: pick one and every page shows only its devices "
              "(All Devices shows them all). Right-click to make or change groups.",
    "devices": "Every device, by type; the dot is its kind's colour, or flashes red or amber "
               "when it has a problem. Click one to find it on the map.",
    "switches": "The managed switches (click one for its ports and VLANs) and the routers, "
                "access points and other network devices.",
}


class Sidebar(QTreeWidget):
    """The sidebar's tree: a heading for each section, its items under it. Clicks and
    right-clicks come out as the signals below, for the window to act on."""

    issueActivated = Signal(object, object)  # device id, switch id
    openErrors = Signal()  # every error in full, in a window of its own
    errorsInLog = Signal()
    dismissOffline = Signal(object)  # a device that went offline (None: all of them)
    deviceActivated = Signal(str)
    switchActivated = Signal(str)
    groupChosen = Signal(object)  # a group's name, or None for every device
    groupMenu = Signal(object, object)  # group name or None, global position
    deviceMenu = Signal(str, object)  # device id, global position

    def __init__(self, dot_icon):
        """Build the empty sections, folded as they were left; `dot_icon(colour)` makes the
        little coloured dot each item shows."""
        super().__init__()
        self.dot_icon = dot_icon  # colour -> QIcon
        self.setHeaderHidden(True)
        self.setRootIsDecorated(False)
        self.setIndentation(14)
        self.setAnimated(True)
        self.setUniformRowHeights(False)
        self.setWordWrap(True)
        self.setTextElideMode(Qt.ElideNone)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.header().setStretchLastSection(True)
        self.setExpandsOnDoubleClick(False)
        self.setSelectionMode(QAbstractItemView.SingleSelection)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._menu)
        self.itemClicked.connect(self._clicked)
        self.itemDoubleClicked.connect(  # an error in full: the Errors window
            lambda item, _c: item.data(0, KIND_ROLE) == "issue" and self.openErrors.emit())
        self.itemExpanded.connect(self._remember)
        self.itemCollapsed.connect(self._remember)
        self.settings = QSettings()
        try:
            self.folded = set(json.loads(self.settings.value("sidebar_folded", "[]") or "[]"))
        except ValueError:
            self.folded = set()
        self.group = None  # the group picked, or None
        self.issues, self.blinking = {}, []  # problems by device; (item, colour) that flash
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
            item.setToolTip(0, SECTION_TIPS[key])
            self.addTopLevelItem(item)
            self.sections[key] = item
        self.setRootIsDecorated(True)

    # --- filling ------------------------------------------------------------------------

    def show_model(self, model, severity, category, shown, groups):
        """Fill every section from a map. `severity` {device id: "error"/"warning"},
        `category(device)` its type, `shown(device)` False to leave it out (Audio Only),
        `groups` {name: [device ids on this map]}."""
        self.setUpdatesEnabled(False)
        for item in self.sections.values():
            item.takeChildren()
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
        """The Errors section: each problem in its severity's colour (or "No errors")."""
        section = self.sections["problems"]
        count = sum(1 for i in issues if i["severity"] in ("error", "warning"))
        section.setText(0, "ERRORS  (%d)" % count)  # errors and warnings (not notes)
        if not issues:
            item = QTreeWidgetItem(["No errors"])
            item.setToolTip(0, "The last scan found nothing wrong.")
            item.setIcon(0, self.dot_icon(theme.STATUS["ok"]))
            item.setData(0, KIND_ROLE, "issue")
            section.addChild(item)
        for issue in issues:
            color = theme.STATUS.get(issue["severity"], "#888")
            item = QTreeWidgetItem([issue["text"]])
            item.setIcon(0, self.dot_icon(color))
            item.setForeground(0, QBrush(QColor(color)))
            item.setToolTip(0, "%s<br><small>Click to go to it; double-click for the "
                            "Errors window; right-click to copy it or show it in the "
                            "log.</small>" % issue_lines([issue]))
            item.setData(0, KIND_ROLE, "issue")
            item.setData(0, ID_ROLE, issue.get("device"))
            item.setData(0, SWITCH_ROLE, issue.get("switch"))
            item.setData(0, OFFLINE_ROLE, issue.get("offline"))
            section.addChild(item)

    def _fill_groups(self, groups):
        """The Groups section: All Devices, then each group with its count; the one in use
        in bold with a dot."""
        section = self.sections["groups"]
        section.setText(0, "GROUPS  (%d)" % len(groups))
        for name in [ALL] + sorted(groups, key=natural_key):
            count = "" if name == ALL else "  (%d)" % len(groups[name])
            item = QTreeWidgetItem([name + count])
            item.setData(0, KIND_ROLE, "group")
            item.setData(0, ID_ROLE, None if name == ALL else name)
            if name == ALL:
                item.setToolTip(0, "Show every device on every page.")
            else:
                size = len(groups[name])
                item.setToolTip(0, "Show only the %d device%s in %s on every page; right-click "
                                "to change the group." % (size, "" if size == 1 else "s", name))
            if (name == ALL and self.group is None) or name == self.group:
                f = item.font(0)
                f.setBold(True)
                item.setFont(0, f)
                item.setIcon(0, self.dot_icon(theme.STATUS["info"]))
            section.addChild(item)
        if self.group is not None and self.group not in groups:
            self.group = None

    def _fill_devices(self, devices, severity, category):
        """The Devices section: a folder per type, each device in it with its status dot
        (flashing if it has a problem)."""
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
            folder.setToolTip(0, "%s: click to fold or unfold the list." % kind)
            section.addChild(folder)
            for d in sorted(by_type[kind], key=lambda d: natural_key(d["name"])):
                item = QTreeWidgetItem([d["name"]])
                sev = severity.get(d["id"])
                item.setIcon(0, self.dot_icon(theme.STATUS[sev] if sev else
                                              theme.STATUS.get(d["kind"], "#888")))
                if sev:  # its light flashes, with every other
                    self.blinking.append((item, theme.STATUS[sev]))
                about = "  ·  ".join(x for x in (
                    d["name"], d.get("role"), ", ".join(d.get("ips") or [])) if x)
                mine = self.issues.get(d["id"])
                item.setToolTip(0, about + ("<br>" + issue_lines(mine) if mine else "") +
                                "<br><small>Click to find it on the map; right-click for "
                                "more.</small>")
                item.setData(0, KIND_ROLE, "device")
                item.setData(0, ID_ROLE, d["id"])
                folder.addChild(item)
            folder.setExpanded(("devices/" + kind) not in self.folded)

    def _fill_switches(self, model):
        """The Switches and Routers section: the managed switches, then the routers, access
        points and other network devices."""
        section = self.sections["switches"]
        gear = [d for d in model["devices"] if d["kind"] == "network"]
        section.setText(0, "SWITCHES AND ROUTERS  (%d)" % (len(model["switches"]) + len(gear)))
        for s in sorted(model["switches"], key=lambda s: natural_key(s["name"])):
            item = QTreeWidgetItem([s["name"]])
            item.setIcon(0, self.dot_icon(theme.STATUS["switch"]))
            item.setToolTip(0, "%s  ·  %s<br><small>Click for its ports and VLANs.</small>"
                            % (s["name"], s.get("ip") or ""))
            item.setData(0, KIND_ROLE, "switch")
            item.setData(0, ID_ROLE, s["id"])
            section.addChild(item)
        for d in sorted(gear, key=lambda d: natural_key(d["name"])):
            item = QTreeWidgetItem([d["name"]])
            item.setIcon(0, self.dot_icon(theme.STATUS[theme.gear_color_key(d.get("role"))]))
            item.setToolTip(0, "%s  ·  %s<br><small>Click to find it on the map; "
                            "right-click for more.</small>"
                            % (d["name"], d.get("role") or "Network device"))
            item.setData(0, KIND_ROLE, "device")
            item.setData(0, ID_ROLE, d["id"])
            section.addChild(item)

    # --- using it -----------------------------------------------------------------------

    def _clicked(self, item, _column=0):
        """A click: fold or unfold a heading, or go to the problem, device, switch or group."""
        kind = item.data(0, KIND_ROLE)
        if kind == "section":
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
        """One beat of the shared flasher: flash the lights (and error rows) of devices with
        problems."""
        for item, color in self.blinking:
            # An error (it stops audio) flashes its whole row; a warning, only its light.
            error = color == theme.STATUS["error"]
            dim = QColor(color)
            dim.setAlpha(255 if on or error else 60)
            tint = QColor(color)
            tint.setAlpha((90 if on else 20) if error else 0)
            try:
                item.setIcon(0, self.dot_icon(dim))
                item.setBackground(0, QBrush(tint))
            except RuntimeError:  # gone with the last fill
                pass

    def _remember(self, item):
        """Save which headings are folded, so the sidebar opens as it was left."""
        key = item.data(0, ID_ROLE)
        if item.data(0, KIND_ROLE) != "section" or not key:
            return
        if item.isExpanded():
            self.folded.discard(key)
        else:
            self.folded.add(key)
        self.settings.setValue("sidebar_folded", json.dumps(sorted(self.folded)))

    def _menu(self, pos):
        """Right-click: a group's, a device's, or the errors' menu."""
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
                menu.addAction("Dismiss (It Was Meant to Go)",
                               lambda: self.dismissOffline.emit(item.data(0, OFFLINE_ROLE)))
            if any(section.child(i).data(0, OFFLINE_ROLE) for section in [
                    self.sections["problems"]] for i in range(section.childCount())):
                menu.addAction("Dismiss Every Offline Device",
                               lambda: self.dismissOffline.emit(None))
            menu.addSeparator()
            if kind == "issue":
                menu.addAction("Copy", lambda: self._copy(item.text(0)))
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
