"""Settings, like a Mac's System Settings: the sections down the left, one page each.

    General       what the app does when it opens; rescanning on its own
    Scan          which network cards, how long to listen, what to look for
    Switches      finding managed switches (SNMP), and any to read that aren't found
    Device Logins the logins the app uses (amplifiers' API, switches' SNMP communities): the
                  defaults, and logins for particular devices
    Appearance    theme, colours, colour-blind mode, text size, flashing lights, tooltips
    Map           link labels, Audio Devices Only, the network shown
    Errors & Log  devices that go offline, notes in the Errors list, how much log to keep
    Workspace     which panels and page: pick one, save the current one, delete your own
    Beta          features still being tried out, each turned on by itself: routing changes,
                  cable tests, the Dante ↔ Milan bridge

Everything that changes a device (a Dante subscription, an AVB / Milan connection, a switch's
cable test, the bridge) is a Beta feature, off until it's turned on there. Flashing a device's
lights to find it (its "ping") changes nothing, and always works.
"""

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox,
                               QDoubleSpinBox, QFormLayout, QFrame, QHBoxLayout, QHeaderView,
                               QInputDialog, QLabel, QLineEdit, QListWidget, QPlainTextEdit,
                               QPushButton, QScrollArea, QSpinBox, QStackedWidget, QTableWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget)

from .. import engine, logins as logins_module, netif

PAGES = ("General", "Scan", "Switches", "Device Logins", "Appearance", "Map", "Errors & Log",
         "Workspace", "Beta")

# Everything Settings keeps that isn't a scan option, with its default.
PREFS = {
    "startup": "scan", "start_default": False, "auto_rescan": 0, "text_size": "default",
    "blink": True,
    "tooltip_delay": "normal", "link_labels": False, "audio_only": False, "show_internet": False,
    "network_view": "primary", "card_width": "standard", "track_offline": True,
    "keep_log": False, "log_limit": 1000,
    "show_notes": True,
    "beta": False, "beta_routing": False, "beta_bridge": False, "confirm_changes": False,
    "dark": True,
    "vibrant": True, "colorblind": False, "workspace": "Default",
}
# The choices in Settings' drop-down lists: (saved value, what the list shows[, extra]).
STARTUP = (("scan", "Scan the network"), ("last", "Open the last map you saved or opened"),
           ("design", "Start a new offline design"))
AUTO_RESCAN = ((0, "Never"), (30, "Every 30 seconds"), (60, "Every minute"),
               (300, "Every 5 minutes"), (900, "Every 15 minutes"))
TEXT_SIZES = (("small", "Small", 0.9), ("default", "Standard", 1.0), ("large", "Large", 1.15),
              ("larger", "Larger", 1.3))
TOOLTIP_DELAYS = (("quick", "Quickly (0.5 s)", 500), ("normal", "After a moment (1.5 s)", 1500),
                  ("off", "Never", -1))
NETWORKS = (("primary", "Primary"), ("secondary", "Secondary"), ("both", "Both"))
CARD_WIDTHS = (("standard", "Standard (long names shortened)"),
               ("wide", "Wide (long names shortened)"),
               ("fit", "Fit everything: as wide as the fullest row"))
# What Beta → Change routing on the network unlocks.
ROUTING_CHANGES = (
    "Flows: click to subscribe or clear a Dante channel, or connect an AVB / Milan stream",
    "Connections: drag to connect, right-click to disconnect",
    "File → Load Routing onto the network",
    "Going back online: Apply Design Routing",
)


def text_scale(key):
    """How much bigger or smaller than standard a Text size setting makes the text (1.0 = as is)."""
    return next((scale for k, _, scale in TEXT_SIZES if k == key), 1.0)


def tooltip_ms(key):
    """How long, in milliseconds, before a tooltip shows for a Show tooltips setting (-1: never)."""
    return next((ms for k, _, ms in TOOLTIP_DELAYS if k == key), 1500)


def _combo(choices, current):
    """A drop-down list of (value, text, ...) choices, with the current value picked."""
    box = QComboBox()
    for key, text, *_ in choices:
        box.addItem(text, key)
    box.setCurrentIndex(max(0, box.findData(current)))
    return box


def _note(text):
    """A quieter, word-wrapped line of explanation under a setting."""
    label = QLabel(text)
    label.setWordWrap(True)
    label.setObjectName("emptyDetail")  # the theme's quieter text
    return label


def _heading(text):
    """A bold heading that starts a group of settings on a page."""
    label = QLabel(text)
    label.setStyleSheet("font-weight: 600; margin-top: 10px;")
    return label


class SettingsDialog(QDialog):
    """The Settings window: the pages listed down the left, the chosen page on the right.

    It reads the settings it's given and hands them back (options() and values()) when OK is
    pressed; it never saves them itself.
    """

    def __init__(self, prefs, parent=None, page="General", workspaces=()):
        """Build every page from prefs (over the defaults), and open on the page named."""
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.resize(800, 560)
        self.builtin_workspaces = list(workspaces)
        p = dict(engine.DEFAULTS)
        p.update(PREFS)
        p.update(prefs or {})
        self.prefs = p
        self.list = QListWidget()
        self.list.setObjectName("settingsList")
        self.list.setFixedWidth(180)
        self.stack = QStackedWidget()
        self.pages = {}
        for name, build in (("General", self._general), ("Scan", self._scan),
                            ("Switches", self._switches), ("Device Logins", self._logins),
                            ("Appearance", self._appearance), ("Map", self._map),
                            ("Errors & Log", self._errors), ("Workspace", self._workspace),
                            ("Beta", self._beta)):
            widget = QWidget()
            outer = QVBoxLayout(widget)
            outer.setContentsMargins(18, 14, 18, 14)
            title = QLabel(name)
            title.setObjectName("emptyTitle")
            outer.addWidget(title)
            outer.addSpacing(6)
            form = QFormLayout()
            form.setRowWrapPolicy(QFormLayout.DontWrapRows)
            form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
            build(form)
            outer.addLayout(form)
            outer.addStretch(1)
            self.pages[name] = widget
            scroll = QScrollArea()  # a long page (Beta) scrolls rather than squashing its notes
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QFrame.NoFrame)
            scroll.setWidget(widget)
            self.stack.addWidget(scroll)
            self.list.addItem(name)
            item = self.list.item(self.list.count() - 1)
            item.setSizeHint(QSize(0, 32))
        self.list.currentRowChanged.connect(self.stack.setCurrentIndex)
        self.list.setCurrentRow(PAGES.index(page) if page in PAGES else 0)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel |
                                   QDialogButtonBox.RestoreDefaults)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        buttons.button(QDialogButtonBox.RestoreDefaults).setToolTip("Resets this page only")
        buttons.button(QDialogButtonBox.RestoreDefaults).clicked.connect(self.restore_page)
        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        body.addWidget(self.list)
        body.addWidget(self.stack, 1)
        box = QVBoxLayout(self)
        box.addLayout(body, 1)
        box.addWidget(buttons)
        # Grey out the Beta features until Beta itself is on.
        self._beta_toggled()

    def page_names(self):
        """The pages' names, in the order they're listed."""
        return [self.list.item(i).text() for i in range(self.list.count())]

    def show_page(self, name):
        """Switch to the page with this name."""
        self.list.setCurrentRow(PAGES.index(name))

    # --- the pages --------------------------------------------------------------------------

    def _general(self, form):
        """The General page: what happens at startup, and automatic rescans."""
        self.startup = _combo(STARTUP, self.prefs["startup"])
        form.addRow("When the app opens", self.startup)
        self.start_default = QCheckBox("Start with default settings each time")
        self.start_default.setChecked(bool(self.prefs["start_default"]))
        self.start_default.setToolTip("Keeps logins, saved workspaces, labels and groups")
        form.addRow("", self.start_default)
        self.auto_rescan = _combo(AUTO_RESCAN, self.prefs["auto_rescan"])
        self.auto_rescan.setToolTip("Not while working offline")
        form.addRow("Rescan automatically", self.auto_rescan)

    def _scan(self, form):
        """The Scan page: which network cards, how long to listen, and what to look for."""
        cards = netif.interfaces()
        self.interface = QComboBox()
        self.interface.addItem("Every network card", "")
        self.secondary = QComboBox()
        self.secondary.addItem("Automatic (the card on 172.31.x)", "")
        for card in cards:
            self.interface.addItem("%s  (%s)" % (card.name, card.ip), card.name)
            self.secondary.addItem("%s  (%s)" % (card.name, card.ip), card.name)
        # A card saved earlier that isn't plugged in now still shows, so it isn't lost.
        for box, key in ((self.interface, "interface"), (self.secondary, "secondary")):
            chosen = self.prefs.get(key)
            if chosen:
                index = box.findData(chosen)
                if index < 0:
                    box.addItem(chosen, chosen)
                    index = box.count() - 1
                box.setCurrentIndex(index)
        self.secondary.setToolTip("The Dante secondary network's card")
        form.addRow("Network card", self.interface)
        form.addRow("Secondary network", self.secondary)
        self.duration = QDoubleSpinBox()
        self.duration.setRange(1, 30)
        self.duration.setDecimals(1)
        self.duration.setSuffix(" s")
        self.duration.setValue(float(self.prefs.get("duration", 4)))
        self.duration.setToolTip("Seconds to listen each scan (default 4)")
        form.addRow("Listen for", self.duration)
        self.avb = QCheckBox("Find AVB and Milan devices")
        self.avb.setChecked(bool(self.prefs.get("avb", True)))
        self.sweep = QCheckBox("Probe every address on the subnet (finds every device)")
        self.sweep.setChecked(bool(self.prefs.get("sweep", True)))
        form.addRow("Look for", self.avb)
        form.addRow("", self.sweep)
        self.unica_state = QCheckBox("Ask amplifiers whether they're on or in standby")
        self.unica_state.setToolTip("Powersoft X, T and Quattrocanali series")
        self.unica_state.setChecked(bool(self.prefs.get("unica_state", True)))
        form.addRow("", self.unica_state)

    def _switches(self, form):
        """The Switches page: finding managed switches, their read password, extra switches."""
        self.find_switches = QCheckBox("Find switches and other network gear on their own")
        self.find_switches.setToolTip("SNMP v2c, LLDP / CDP, Netgear and Ubiquiti discovery, "
                                      "web page titles, Milan clock paths")
        self.find_switches.setChecked(bool(self.prefs.get("find_switches", True)))
        form.addRow("Switches", self.find_switches)
        form.addRow("", _note("Their ports, VLANs, IGMP, PoE, which device is on which port, "
                              "and each port's traffic (the map's up / down speeds). A switch "
                              "is found if SNMP is on in it, with the read password below "
                              "or public."))
        self.read_community = QLineEdit(self.prefs.get("read_community") or "public")
        self.read_community.setToolTip("SNMP read community (usually public)")
        form.addRow("Read password", self.read_community)
        form.addRow("", _note("Its \"SNMP read community\" in the switch's settings: "
                              "public unless someone changed it."))
        self.switches = QPlainTextEdit("\n".join(self.prefs.get("switches") or []))
        self.switches.setPlaceholderText("Only if one isn't found: 192.168.10.2  or  "
                                         "192.168.10.2@read-password")
        self.switches.setFixedHeight(80)
        form.addRow("Also read", self.switches)
        form.addRow("", _note("Cable tests (they write to the switch): Settings → Beta."))

    def _logins(self, form):
        """The Device Logins page: the default amplifier login, and logins per device."""
        form.addRow("", _note("The logins the app uses to read devices (and, with a Beta "
                              "feature on, to change them). Kept on this computer, in the "
                              "app's settings; sent only to the device they're for."))
        self.unica_user = QLineEdit(self.prefs.get("unica_user", "powersoft"))
        self.unica_password = QLineEdit(self.prefs.get("unica_password", "powersoft"))
        self.unica_password.setEchoMode(QLineEdit.Password)
        self.unica_user.setToolTip("For amps without their own login below")
        self.unica_password.setToolTip("For amps without their own login below")
        form.addRow("Powersoft user", self.unica_user)
        form.addRow("Powersoft password", self.unica_password)
        self.logins = QTableWidget(0, 4)
        self.logins.setHorizontalHeaderLabels(["Device", "Kind", "User", "Password"])
        for column, tip in ((2, "Amp user, or switch's SNMP read community"),
                            (3, "Amp password, or switch's SNMP write community")):
            # Through the model: horizontalHeaderItem would give the header item a Python
            # wrapper that outlives it (see widgets.empty_model).
            self.logins.model().setHeaderData(column, Qt.Horizontal, tip, Qt.ToolTipRole)
        self.logins.verticalHeader().hide()
        self.logins.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.logins.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.logins.setMinimumHeight(150)
        for login in self.prefs.get("logins") or []:
            self._add_login_row(login)
        add = QPushButton("Add Login…")
        add.clicked.connect(self._add_login)
        remove = QPushButton("Remove")
        remove.clicked.connect(lambda: self.logins.removeRow(self.logins.currentRow()))
        row = QHBoxLayout()
        row.addWidget(add)
        row.addWidget(remove)
        row.addStretch(1)
        form.addRow(_heading("For particular devices"))
        form.addRow(self.logins)  # the whole width
        form.addRow(row)

    def _known_devices(self):
        """Devices on the map a login can be for: amplifiers and switches first."""
        model = getattr(self.parent(), "model", None) or {}
        amps = sorted(d["name"] for d in model.get("devices", [])
                      if (d.get("unica") or "Powersoft" in (d.get("manufacturer") or "")))
        switches = sorted(s["name"] for s in model.get("switches", []))
        return amps + switches

    def _add_login(self):
        """Ask which device the new login is for, and add a row for it (a switch gets SNMP)."""
        names = self._known_devices()
        name, ok = QInputDialog.getItem(self, "Add Login", "Device (pick one, or type its name "
                                        "or IP address):", names, 0, True)
        if ok and name.strip():
            model = getattr(self.parent(), "model", None) or {}
            switch = any(s["name"] == name for s in model.get("switches", []))
            self._add_login_row({"device": name.strip(), "kind": "snmp" if switch else
                                 "powersoft"})

    def _add_login_row(self, login):
        """Add one login to the table: its device, kind (a list), user and hidden password."""
        row = self.logins.rowCount()
        self.logins.insertRow(row)
        self.logins.setItem(row, 0, QTableWidgetItem(login.get("device") or login.get("ip")
                                                     or ""))
        kind = QComboBox()
        for key, (text, _, _) in logins_module.KINDS.items():
            kind.addItem(text, key)
        kind.setCurrentIndex(max(0, kind.findData(login.get("kind") or "powersoft")))
        self.logins.setCellWidget(row, 1, kind)
        self.logins.setItem(row, 2, QTableWidgetItem(login.get("user") or ""))
        password = QLineEdit(login.get("password") or "")
        password.setEchoMode(QLineEdit.Password)
        password.setFrame(False)
        self.logins.setCellWidget(row, 3, password)

    def login_rows(self):
        """The logins in the table as dicts (device, kind, user, password); blank rows left out."""
        out = []
        for row in range(self.logins.rowCount()):
            cell = self.logins.item(row, 0)
            device = (cell.text() if cell else "").strip()
            if not device:
                continue
            out.append({"device": device, "kind": self.logins.cellWidget(row, 1).currentData(),
                        "user": self.logins.item(row, 2).text() if self.logins.item(row, 2)
                        else "", "password": self.logins.cellWidget(row, 3).text()})
        return out

    def _appearance(self, form):
        """The Appearance page: theme, colours, text size, flashing lights and tooltips."""
        self.dark = QCheckBox("Dark theme")
        self.dark.setChecked(bool(self.prefs["dark"]))
        self.vibrant = QCheckBox("Vibrant colours")
        self.vibrant.setToolTip("Full-colour header bars on network gear")
        self.vibrant.setChecked(bool(self.prefs["vibrant"]))
        self.colorblind = QCheckBox("Colour-blind mode")
        self.colorblind.setToolTip("No red against green; error squares, warning triangles")
        self.colorblind.setChecked(bool(self.prefs["colorblind"]))
        form.addRow("Colours", self.dark)
        form.addRow("", self.vibrant)
        form.addRow("", self.colorblind)
        self.text_size = _combo(TEXT_SIZES, self.prefs["text_size"])
        form.addRow("Text size", self.text_size)
        self.blink = QCheckBox("Flash error and warning lights")
        self.blink.setChecked(bool(self.prefs["blink"]))
        form.addRow("Lights", self.blink)
        self.tooltip_delay = _combo(TOOLTIP_DELAYS, self.prefs["tooltip_delay"])
        form.addRow("Show tooltips", self.tooltip_delay)

    def _map(self, form):
        """The Map page: link labels, Audio Devices Only, the network shown and switch card
        width."""
        self.link_labels = QCheckBox("Show the ports and speed on links between switches")
        self.link_labels.setChecked(bool(self.prefs["link_labels"]))
        self.audio_only = QCheckBox("Audio Devices Only: hide computers, printers, phones and the "
                                    "rest")
        self.audio_only.setChecked(bool(self.prefs["audio_only"]))
        self.network_view = _combo(NETWORKS, self.prefs["network_view"])
        self.network_view.setToolTip("Dante primary, secondary or both")
        form.addRow("Links", self.link_labels)
        form.addRow("Devices", self.audio_only)
        self.show_internet = QCheckBox("Show the ISP: provider, WAN address and latency")
        self.show_internet.setChecked(bool(self.prefs["show_internet"]))
        form.addRow("ISP / WAN", self.show_internet)
        form.addRow("Network shown", self.network_view)
        self.card_width = _combo(CARD_WIDTHS, self.prefs["card_width"])
        form.addRow("Card width", self.card_width)

    def _errors(self, form):
        """The Errors & Log page: offline devices, notes, and how long the Log is."""
        self.track_offline = QCheckBox("Keep devices that go offline in Errors until they're "
                                       "back")
        self.track_offline.setChecked(bool(self.prefs["track_offline"]))
        self.show_notes = QCheckBox("Show notes (blue) in the Errors list, not only errors and "
                                    "warnings")
        self.show_notes.setChecked(bool(self.prefs["show_notes"]))
        self.log_limit = QSpinBox()
        self.log_limit.setRange(100, 20000)
        self.log_limit.setSingleStep(500)
        self.log_limit.setSuffix(" entries")
        self.log_limit.setValue(int(self.prefs["log_limit"]))
        self.log_limit.setToolTip("The oldest entries go first")
        self.keep_log = QCheckBox("Keep the Log and Errors when the app closes")
        self.keep_log.setToolTip("Off: each session starts with an empty Log")
        self.keep_log.setChecked(bool(self.prefs["keep_log"]))
        form.addRow("Offline devices", self.track_offline)
        form.addRow("Errors list", self.show_notes)
        form.addRow("Keep in the Log", self.log_limit)
        form.addRow("Between sessions", self.keep_log)

    def _workspace(self, form):
        """The Workspace page: pick a layout, save the current one, or delete one of yours."""
        self.workspace = QComboBox()
        self.workspace_note = QLabel()
        self.workspace_note.setWordWrap(True)
        self.workspace_note.setObjectName("emptyDetail")
        save = QPushButton("Save Current Layout As…")
        save.clicked.connect(self._save_workspace)
        self.delete_workspace = QPushButton("Delete")
        self.delete_workspace.clicked.connect(self._delete_workspace)
        self.workspace.currentIndexChanged.connect(self._workspace_picked)
        row = QHBoxLayout()
        row.addWidget(save)
        row.addWidget(self.delete_workspace)
        row.addStretch(1)
        form.addRow("Workspace", self.workspace)
        form.addRow("", self.workspace_note)
        form.addRow("", row)
        self._fill_workspaces(self.prefs.get("workspace") or "Default")

    def _beta(self, form):
        """The Beta page: the switch for beta features, then routing, cable tests and bridge."""
        self.beta = QCheckBox("Turn on beta features")
        self.beta.setChecked(bool(self.prefs["beta"]))
        self.beta.toggled.connect(self._beta_toggled)
        form.addRow("Beta", self.beta)
        form.addRow("", _note("Beta features work, but are new: use them on a network you can "
                              "put right if something goes wrong. Each is off until you turn "
                              "it on; off, the app only reads the network. Flashing a device's "
                              "lights to find it always works, and working offline changes "
                              "only your design."))
        # Routing.
        self.beta_routing = QCheckBox("Change routing on the network")
        self.beta_routing.setChecked(bool(self.prefs["beta_routing"]))
        self.beta_routing.toggled.connect(self._beta_toggled)
        form.addRow(_heading("Routing"))
        form.addRow("", self.beta_routing)
        form.addRow("", _note("• " + "<br>• ".join(ROUTING_CHANGES)))
        self.confirm_changes = QCheckBox("Ask before each change")
        self.confirm_changes.setChecked(bool(self.prefs["confirm_changes"]))
        form.addRow("", self.confirm_changes)
        # Cable tests.
        form.addRow(_heading("Cable tests"))
        self.cable = QCheckBox("Measure cable lengths with the switches' cable tester")
        self.cable.setToolTip("Netgear M4250, M4300 and similar")
        self.cable.setChecked(self.prefs.get("cable_test", "off") != "off")
        self.cable.toggled.connect(self._beta_toggled)
        form.addRow("", self.cable)
        self.cable_scope = QComboBox()
        self.cable_scope.addItem("Ports with no link only (safe during a show)", "unused")
        self.cable_scope.addItem("Every port: each device's link drops for ~2 s", "all")
        self.cable_scope.setCurrentIndex(1 if self.prefs.get("cable_test") == "all" else 0)
        form.addRow("Test", self.cable_scope)
        self.write_community = QLineEdit(self.prefs.get("write_community") or "private")
        self.write_community.setToolTip("SNMP write community (usually private)")
        form.addRow("Write password", self.write_community)
        form.addRow("", _note("Its \"SNMP write community\" in the switch's settings "
                              "(Netgear's default: private). Reading a switch never needs "
                              "it."))
        form.addRow("", _note("The lengths show on the map: View → Map Overlays → Cable "
                              "Lengths."))
        # The bridge.
        form.addRow(_heading("Dante ↔ Milan Bridge"))
        self.beta_bridge = QCheckBox("Dante ↔ Milan Bridge")
        self.beta_bridge.setChecked(bool(self.prefs["beta_bridge"]))
        self.beta_bridge.toggled.connect(self._beta_toggled)
        form.addRow("", self.beta_bridge)
        form.addRow("", _note("View → Dante ↔ Milan Bridge: Dante (in AES67 mode) and Milan / "
                              "AVB devices connected through this computer. Groundwork: its "
                              "settings and checks are there; the audio engine is still to "
                              "come."))

    def _beta_toggled(self, *_args):
        """Enable each Beta feature only while Beta is on, and its options only while it's on."""
        on = self.beta.isChecked()
        for box in (self.beta_routing, self.cable, self.beta_bridge):
            box.setEnabled(on)
        self.confirm_changes.setEnabled(on and self.beta_routing.isChecked())
        self.cable_scope.setEnabled(on and self.cable.isChecked())
        self.write_community.setEnabled(on and self.cable.isChecked())

    # --- Workspace page helpers ---------------------------------------------------------------

    def _main(self):
        """The main window, if it's the parent (it keeps the saved workspaces), else None."""
        return self.parent() if hasattr(self.parent(), "saved_workspaces") else None

    def _fill_workspaces(self, current):
        """Refill the Workspace list: the built-in ones, a line, then yours; pick current."""
        main = self._main()
        saved = sorted(main.saved_workspaces()) if main else []
        self.workspace.blockSignals(True)
        self.workspace.clear()
        for name in self.builtin_workspaces + saved:
            self.workspace.addItem(name, name)
        if saved:
            self.workspace.insertSeparator(len(self.builtin_workspaces))
        self.workspace.setCurrentIndex(max(0, self.workspace.findData(current)))
        self.workspace.blockSignals(False)
        self._workspace_picked()

    def _workspace_picked(self, *_args):
        """Describe the workspace picked, and allow Delete only for one of your own."""
        name = self.workspace.currentData()
        notes = {"Default": "The sidebar and Details beside the map.",
                 "Map Only": "Just the map: no side panels; Details opens in a small window.",
                 "Troubleshooting": "The sidebar and Details, on the Devices page."}
        self.workspace_note.setText(notes.get(name, "Your own: its panels and their sizes, "
                                              "the page, the network shown and the filters."))
        self.delete_workspace.setEnabled(name not in self.builtin_workspaces)

    def workspace_chosen(self):
        """The name of the workspace picked."""
        return self.workspace.currentData()

    def _save_workspace(self):
        """Save the current layout under a name (the main window asks for it), then relist."""
        main = self._main()
        if main and main.save_workspace():
            self._fill_workspaces(main.settings.value("workspace", "Default"))

    def _delete_workspace(self):
        """Delete the workspace picked, if it's one of yours, and go back to Default."""
        main, name = self._main(), self.workspace.currentData()
        if main and name not in self.builtin_workspaces:
            main.delete_workspace(name)
            self._fill_workspaces("Default")

    # --- reading it back ------------------------------------------------------------------

    def restore_page(self):
        """Restore Defaults: this page's settings as they were when the app was new."""
        page = self.page_names()[self.list.currentRow()]
        d = dict(engine.DEFAULTS)
        d.update(PREFS)

        # Pick a drop-down list's choice by its saved value.
        def set_combo(box, key):
            box.setCurrentIndex(max(0, box.findData(key)))

        if page == "General":
            set_combo(self.startup, d["startup"])
            self.start_default.setChecked(d["start_default"])
            set_combo(self.auto_rescan, d["auto_rescan"])
        elif page == "Scan":
            self.interface.setCurrentIndex(0)
            self.secondary.setCurrentIndex(0)
            self.duration.setValue(d["duration"])
            self.avb.setChecked(d["avb"])
            self.sweep.setChecked(d["sweep"])
            self.unica_state.setChecked(d["unica_state"])
        elif page == "Switches":
            self.find_switches.setChecked(d["find_switches"])
            self.read_community.setText(d["read_community"])
            self.switches.setPlainText("")
        elif page == "Device Logins":  # the defaults (logins for particular devices stay)
            self.unica_user.setText(d["unica_user"])
            self.unica_password.setText(d["unica_password"])
        elif page == "Appearance":
            for box in ("dark", "vibrant", "colorblind", "blink"):
                getattr(self, box).setChecked(d[box])
            set_combo(self.text_size, d["text_size"])
            set_combo(self.tooltip_delay, d["tooltip_delay"])
        elif page == "Map":
            self.link_labels.setChecked(d["link_labels"])
            self.audio_only.setChecked(d["audio_only"])
            self.show_internet.setChecked(d["show_internet"])
            set_combo(self.network_view, d["network_view"])
            set_combo(self.card_width, d["card_width"])
        elif page == "Errors & Log":
            self.track_offline.setChecked(d["track_offline"])
            self.keep_log.setChecked(d["keep_log"])
            self.show_notes.setChecked(d["show_notes"])
            self.log_limit.setValue(d["log_limit"])
        elif page == "Workspace":
            set_combo(self.workspace, "Default")
        elif page == "Beta":
            self.beta.setChecked(d["beta"])
            self.beta_routing.setChecked(d["beta_routing"])
            self.beta_bridge.setChecked(d["beta_bridge"])
            self.confirm_changes.setChecked(d["confirm_changes"])
            self.cable.setChecked(False)
            self.cable_scope.setCurrentIndex(0)
            self.write_community.setText(d["write_community"])
        self._beta_toggled()

    def options(self):
        """The scan options (engine.DEFAULTS' keys), as set on the pages."""
        # One switch per line; commas and spaces separate them too.
        switches = [s.strip() for s in self.switches.toPlainText().replace(",", "\n").split()
                    if s.strip()]
        return {"interface": self.interface.currentData() or "",
                "secondary": self.secondary.currentData() or "", "switches": switches,
                "cable_test": self.cable_scope.currentData() if self.beta.isChecked() and
                self.cable.isChecked() else "off",
                "find_switches": self.find_switches.isChecked(),
                "read_community": self.read_community.text().strip() or "public",
                "write_community": self.write_community.text().strip() or "private",
                "duration": self.duration.value(), "avb": self.avb.isChecked(),
                "sweep": self.sweep.isChecked(), "unica_state": self.unica_state.isChecked(),
                "unica_user": self.unica_user.text(),
                "unica_password": self.unica_password.text(),
                "logins": self.login_rows()}

    def values(self):
        """Everything else Settings keeps (PREFS' keys)."""
        return {
            "startup": self.startup.currentData(),
            "start_default": self.start_default.isChecked(),
            "auto_rescan": self.auto_rescan.currentData(),
            "text_size": self.text_size.currentData(), "blink": self.blink.isChecked(),
            "tooltip_delay": self.tooltip_delay.currentData(),
            "link_labels": self.link_labels.isChecked(),
            "audio_only": self.audio_only.isChecked(),
            "show_internet": self.show_internet.isChecked(),
            "network_view": self.network_view.currentData(),
            "card_width": self.card_width.currentData(),
            "track_offline": self.track_offline.isChecked(),
            "keep_log": self.keep_log.isChecked(),
            "log_limit": self.log_limit.value(), "show_notes": self.show_notes.isChecked(),
            "beta": self.beta.isChecked(),
            "beta_routing": self.beta_routing.isChecked(),
            "beta_bridge": self.beta_bridge.isChecked(),
            "confirm_changes": self.confirm_changes.isChecked(),
            "dark": self.dark.isChecked(), "vibrant": self.vibrant.isChecked(),
            "colorblind": self.colorblind.isChecked(), "workspace": self.workspace_chosen(),
        }
