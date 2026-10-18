"""Settings, like a Mac's System Settings: the sections down the left, one page each.

    General       what the app does when it opens; rescanning on its own
    Scan          which network cards, how long to listen, what to look for (and asking
                  amplifiers whether they're on, with the login for it)
    Switches      the managed switches to read, and their cable tester
    Appearance    theme, colours, colour-blind mode, text size, flashing lights, tooltips
    Map           link labels, Audio Only, the network shown
    Errors & Log  devices that go offline, notes in the Errors list, how much log to keep
    Workspace     which panels and page: pick one, save the current one, delete your own
    Beta          features still being tried out; changing devices (routing, cable tests)

Everything that changes a device (a Dante subscription, an AVB / Milan connection, a switch's
cable test) is off until Beta → Allow changes to devices is on. Flashing a device's lights to
find it (its "ping") changes nothing, and always works.
"""

from PySide6.QtCore import QSize
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox,
                               QDoubleSpinBox, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
                               QListWidget, QPlainTextEdit, QPushButton, QSpinBox,
                               QStackedWidget, QVBoxLayout, QWidget)

from .. import engine, netif

PAGES = ("General", "Scan", "Switches", "Appearance", "Map", "Errors & Log", "Workspace",
         "Beta")

# Everything Settings keeps that isn't a scan option, with its default.
PREFS = {
    "startup": "scan", "auto_rescan": 0, "text_size": "default", "blink": True,
    "tooltip_delay": "normal", "link_labels": True, "audio_only": False,
    "network_view": "primary", "track_offline": True, "log_limit": 1000, "show_notes": True,
    "beta": False, "allow_changes": False, "confirm_changes": False, "dark": True,
    "vibrant": True, "colorblind": False, "workspace": "Default",
}
STARTUP = (("scan", "Scan the network"), ("last", "Open the last map you saved or opened"),
           ("design", "Start a new offline design"))
AUTO_RESCAN = ((0, "Never"), (30, "Every 30 seconds"), (60, "Every minute"),
               (300, "Every 5 minutes"), (900, "Every 15 minutes"))
TEXT_SIZES = (("small", "Small", 0.9), ("default", "Standard", 1.0), ("large", "Large", 1.15),
              ("larger", "Larger", 1.3))
TOOLTIP_DELAYS = (("quick", "Quickly (0.5 s)", 500), ("normal", "After a moment (1.5 s)", 1500),
                  ("off", "Never", -1))
NETWORKS = (("primary", "Primary"), ("secondary", "Secondary"), ("both", "Both"))
# What Allow changes to devices unlocks.
DEVICE_CHANGES = (
    "Routing on the Flows page: click to subscribe or clear a Dante channel, or connect an "
    "AVB / Milan stream",
    "Connections: drag to connect, right-click to disconnect",
    "File → Load Routing onto the network",
    "Going back online: Send the Design's Routing",
    "Switches: cable tests (they write to the switch, and testing every port drops each "
    "link for about 2 seconds)",
)


def text_scale(key):
    return next((scale for k, _, scale in TEXT_SIZES if k == key), 1.0)


def tooltip_ms(key):
    return next((ms for k, _, ms in TOOLTIP_DELAYS if k == key), 1500)


def _combo(choices, current):
    box = QComboBox()
    for key, text, *_ in choices:
        box.addItem(text, key)
    box.setCurrentIndex(max(0, box.findData(current)))
    return box


def _note(text):
    label = QLabel(text)
    label.setWordWrap(True)
    label.setObjectName("emptyDetail")  # the theme's quieter text
    return label


class SettingsDialog(QDialog):

    def __init__(self, prefs, parent=None, page="General", workspaces=()):
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.resize(720, 520)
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
                            ("Switches", self._switches),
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
            self.stack.addWidget(widget)
            self.list.addItem(name)
            self.list.item(self.list.count() - 1).setSizeHint(QSize(0, 32))
        self.list.currentRowChanged.connect(self.stack.setCurrentIndex)
        self.list.setCurrentRow(PAGES.index(page) if page in PAGES else 0)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel |
                                   QDialogButtonBox.RestoreDefaults)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        buttons.button(QDialogButtonBox.RestoreDefaults).setToolTip(
            "Put this page's settings back as they were when the app was new")
        buttons.button(QDialogButtonBox.RestoreDefaults).clicked.connect(self.restore_page)
        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        body.addWidget(self.list)
        body.addWidget(self.stack, 1)
        box = QVBoxLayout(self)
        box.addLayout(body, 1)
        box.addWidget(buttons)
        self._beta_toggled()

    def page_names(self):
        return [self.list.item(i).text() for i in range(self.list.count())]

    def show_page(self, name):
        self.list.setCurrentRow(PAGES.index(name))

    # --- the pages --------------------------------------------------------------------------

    def _general(self, form):
        self.startup = _combo(STARTUP, self.prefs["startup"])
        form.addRow("When the app opens", self.startup)
        self.auto_rescan = _combo(AUTO_RESCAN, self.prefs["auto_rescan"])
        self.auto_rescan.setToolTip("Scan again on its own, to keep the map current (not "
                                    "while you work offline)")
        form.addRow("Rescan automatically", self.auto_rescan)

    def _scan(self, form):
        cards = netif.interfaces()
        self.interface = QComboBox()
        self.interface.addItem("Every network card", "")
        self.secondary = QComboBox()
        self.secondary.addItem("Automatic (the card on 172.31.x)", "")
        for i in cards:
            self.interface.addItem("%s  (%s)" % (i.name, i.ip), i.name)
            self.secondary.addItem("%s  (%s)" % (i.name, i.ip), i.name)
        for box, key in ((self.interface, "interface"), (self.secondary, "secondary")):
            chosen = self.prefs.get(key)
            if chosen:
                index = box.findData(chosen)
                if index < 0:
                    box.addItem(chosen, chosen)
                    index = box.count() - 1
                box.setCurrentIndex(index)
        form.addRow("Network card", self.interface)
        form.addRow("Secondary network", self.secondary)
        self.duration = QDoubleSpinBox()
        self.duration.setRange(1, 30)
        self.duration.setDecimals(1)
        self.duration.setSuffix(" s")
        self.duration.setValue(float(self.prefs.get("duration", 4)))
        form.addRow("Listen for", self.duration)
        self.avb = QCheckBox("Find AVB and Milan devices")
        self.avb.setChecked(bool(self.prefs.get("avb", True)))
        self.sweep = QCheckBox("Probe every address on the subnet (finds every device)")
        self.sweep.setChecked(bool(self.prefs.get("sweep", True)))
        form.addRow("Look for", self.avb)
        form.addRow("", self.sweep)
        # Amplifiers' power state: Powersoft's (the one maker whose state the app can read).
        self._amplifiers(form)

    def _switches(self, form):
        self.switches = QPlainTextEdit("\n".join(self.prefs.get("switches") or []))
        self.switches.setPlaceholderText("One per line: 192.168.10.2  or  192.168.10.2@community")
        self.switches.setFixedHeight(110)
        form.addRow("Managed switches\n(SNMP v2c)", self.switches)
        form.addRow("", _note("Their ports, VLANs, IGMP, PoE and which device is on which "
                              "port, read with the read-only community (public, unless you "
                              "give another after @)."))
        self.cable = QCheckBox("Measure cable lengths (the switches' cable tester)")
        self.cable.setToolTip("Asks managed switches that have a cable tester (Netgear M4250, "
                              "M4300, …) for each cable's length and any open or short.")
        self.cable.setChecked(self.prefs.get("cable_test", "off") != "off")
        self.cable_scope = QComboBox()
        self.cable_scope.addItem("Ports with no link only (safe during a show)", "unused")
        self.cable_scope.addItem("Every port: each device's link drops for ~2 s", "all")
        self.cable_scope.setCurrentIndex(1 if self.prefs.get("cable_test") == "all" else 0)
        self.write_community = QLineEdit(self.prefs.get("write_community") or "private")
        self.write_community.setToolTip("Starting a cable test needs the switches' SNMP write "
                                        "community")
        self.cable.toggled.connect(self._beta_toggled)
        form.addRow("Cable tests", self.cable)
        form.addRow("Test", self.cable_scope)
        form.addRow("SNMP write community", self.write_community)
        self.cable_locked = _note("A cable test writes to the switch: turn on Beta → Allow "
                                  "changes to devices to use it.")
        form.addRow("", self.cable_locked)

    def _amplifiers(self, form):
        self.unica_state = QCheckBox("Ask amplifiers whether they're on or in standby")
        self.unica_state.setToolTip("Powersoft amplifiers (X, T and Quattrocanali series, "
                                    "through their own API): on, standby or in ArmoniaPlus DMD")
        self.unica_state.setChecked(bool(self.prefs.get("unica_state", True)))
        self.unica_user = QLineEdit(self.prefs.get("unica_user", "powersoft"))
        self.unica_password = QLineEdit(self.prefs.get("unica_password", "powersoft"))
        self.unica_password.setEchoMode(QLineEdit.Password)
        self.unica_state.toggled.connect(self.unica_user.setEnabled)
        self.unica_state.toggled.connect(self.unica_password.setEnabled)
        self.unica_user.setEnabled(self.unica_state.isChecked())
        self.unica_password.setEnabled(self.unica_state.isChecked())
        form.addRow("Amplifiers", self.unica_state)
        form.addRow("Amplifier login", self.unica_user)
        form.addRow("Amplifier password", self.unica_password)
        form.addRow("", _note("For Powersoft amplifiers; only read: the app never turns an "
                              "amplifier on or off."))

    def _appearance(self, form):
        self.dark = QCheckBox("Dark theme")
        self.dark.setChecked(bool(self.prefs["dark"]))
        self.vibrant = QCheckBox("Vibrant colours")
        self.vibrant.setToolTip("Routers, switches and access points with header bars in "
                                "their full colour; off, a quieter tint")
        self.vibrant.setChecked(bool(self.prefs["vibrant"]))
        self.colorblind = QCheckBox("Colour-blind mode")
        self.colorblind.setToolTip(
            "Colours told apart with any kind of colour blindness (no red against green), "
            "and errors marked with squares and warnings with triangles, not only by colour")
        self.colorblind.setChecked(bool(self.prefs["colorblind"]))
        form.addRow("Colours", self.dark)
        form.addRow("", self.vibrant)
        form.addRow("", self.colorblind)
        self.text_size = _combo(TEXT_SIZES, self.prefs["text_size"])
        form.addRow("Text size", self.text_size)
        self.blink = QCheckBox("Flash error and warning lights")
        self.blink.setToolTip("Off: the lights and rows stay lit, in their colour")
        self.blink.setChecked(bool(self.prefs["blink"]))
        form.addRow("Lights", self.blink)
        self.tooltip_delay = _combo(TOOLTIP_DELAYS, self.prefs["tooltip_delay"])
        form.addRow("Show tooltips", self.tooltip_delay)

    def _map(self, form):
        self.link_labels = QCheckBox("Show the ports and speed on links between switches")
        self.link_labels.setChecked(bool(self.prefs["link_labels"]))
        self.audio_only = QCheckBox("Audio Only: hide computers, printers, phones and the rest")
        self.audio_only.setChecked(bool(self.prefs["audio_only"]))
        self.network_view = _combo(NETWORKS, self.prefs["network_view"])
        form.addRow("Links", self.link_labels)
        form.addRow("Devices", self.audio_only)
        form.addRow("Network shown", self.network_view)

    def _errors(self, form):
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
        form.addRow("Offline devices", self.track_offline)
        form.addRow("Errors list", self.show_notes)
        form.addRow("Keep in the Log", self.log_limit)

    def _workspace(self, form):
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
        self.beta = QCheckBox("Turn on beta features")
        self.beta.setToolTip("Features still being tried out")
        self.beta.setChecked(bool(self.prefs["beta"]))
        self.beta.toggled.connect(self._beta_toggled)
        form.addRow("Beta", self.beta)
        form.addRow("", _note("Beta features work, but are new: use them on a network you can "
                              "put right if something goes wrong."))
        self.allow_changes = QCheckBox("Allow changes to devices")
        self.allow_changes.setChecked(bool(self.prefs["allow_changes"]))
        self.allow_changes.toggled.connect(self._beta_toggled)
        form.addRow("Devices", self.allow_changes)
        form.addRow("", _note("Lets the app change devices on the network:<br>• " +
                              "<br>• ".join(DEVICE_CHANGES) +
                              "<br><br>Off, the app only reads the network. Flashing a "
                              "device's lights to find it always works, and working offline "
                              "changes only your design."))
        form.addRow("Bridge", _note("View → Dante ↔ Milan Bridge: Dante (in AES67 mode) and "
                                    "Milan / AVB devices connected through this computer. "
                                    "Groundwork: its settings and checks are there; the audio "
                                    "engine is still to come."))
        self.confirm_changes = QCheckBox("Ask before each change")
        self.confirm_changes.setChecked(bool(self.prefs["confirm_changes"]))
        form.addRow("", self.confirm_changes)

    def _beta_toggled(self, *_args):
        allowed = self.beta.isChecked() and self.allow_changes.isChecked()
        self.allow_changes.setEnabled(self.beta.isChecked())
        self.confirm_changes.setEnabled(allowed)
        self.cable.setEnabled(allowed)
        self.cable_locked.setVisible(not allowed)
        for widget in (self.cable_scope, self.write_community):
            widget.setEnabled(allowed and self.cable.isChecked())

    # --- Workspace page helpers ---------------------------------------------------------------

    def _main(self):
        return self.parent() if hasattr(self.parent(), "saved_workspaces") else None

    def _fill_workspaces(self, current):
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
        name = self.workspace.currentData()
        notes = {"Default": "The sidebar and Details beside the map.",
                 "Map Only": "Just the map: no side panels; Details opens in a small window.",
                 "Troubleshooting": "The sidebar and Details, on the Devices page."}
        self.workspace_note.setText(notes.get(name, "Your own: its panels and their sizes, "
                                              "the page, the network shown and the filters."))
        self.delete_workspace.setEnabled(name not in self.builtin_workspaces)

    def workspace_chosen(self):
        return self.workspace.currentData()

    def _save_workspace(self):
        main = self._main()
        if main and main.save_workspace():
            self._fill_workspaces(main.settings.value("workspace", "Default"))

    def _delete_workspace(self):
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
        set_combo = lambda box, key: box.setCurrentIndex(max(0, box.findData(key)))  # noqa
        if page == "General":
            set_combo(self.startup, d["startup"])
            set_combo(self.auto_rescan, d["auto_rescan"])
        elif page == "Scan":
            self.interface.setCurrentIndex(0)
            self.secondary.setCurrentIndex(0)
            self.duration.setValue(d["duration"])
            self.avb.setChecked(d["avb"])
            self.sweep.setChecked(d["sweep"])
            self.unica_state.setChecked(d["unica_state"])
            self.unica_user.setText(d["unica_user"])
            self.unica_password.setText(d["unica_password"])
        elif page == "Switches":
            self.switches.setPlainText("")
            self.cable.setChecked(False)
            self.cable_scope.setCurrentIndex(0)
            self.write_community.setText(d["write_community"])
        elif page == "Appearance":
            for box in ("dark", "vibrant", "colorblind", "blink"):
                getattr(self, box).setChecked(d[box])
            set_combo(self.text_size, d["text_size"])
            set_combo(self.tooltip_delay, d["tooltip_delay"])
        elif page == "Map":
            self.link_labels.setChecked(d["link_labels"])
            self.audio_only.setChecked(d["audio_only"])
            set_combo(self.network_view, d["network_view"])
        elif page == "Errors & Log":
            self.track_offline.setChecked(d["track_offline"])
            self.show_notes.setChecked(d["show_notes"])
            self.log_limit.setValue(d["log_limit"])
        elif page == "Workspace":
            set_combo(self.workspace, "Default")
        elif page == "Beta":
            self.beta.setChecked(d["beta"])
            self.allow_changes.setChecked(d["allow_changes"])
            self.confirm_changes.setChecked(d["confirm_changes"])
        self._beta_toggled()

    def options(self):
        """The scan options."""
        switches = [s.strip() for s in self.switches.toPlainText().replace(",", "\n").split()
                    if s.strip()]
        return {"interface": self.interface.currentData() or "",
                "secondary": self.secondary.currentData() or "", "switches": switches,
                "cable_test": self.cable_scope.currentData() if self.cable.isChecked() else "off",
                "write_community": self.write_community.text().strip() or "private",
                "duration": self.duration.value(), "avb": self.avb.isChecked(),
                "sweep": self.sweep.isChecked(), "unica_state": self.unica_state.isChecked(),
                "unica_user": self.unica_user.text(), "unica_password": self.unica_password.text()}

    def values(self):
        """Everything else Settings keeps (PREFS' keys)."""
        return {
            "startup": self.startup.currentData(), "auto_rescan": self.auto_rescan.currentData(),
            "text_size": self.text_size.currentData(), "blink": self.blink.isChecked(),
            "tooltip_delay": self.tooltip_delay.currentData(),
            "link_labels": self.link_labels.isChecked(),
            "audio_only": self.audio_only.isChecked(),
            "network_view": self.network_view.currentData(),
            "track_offline": self.track_offline.isChecked(),
            "log_limit": self.log_limit.value(), "show_notes": self.show_notes.isChecked(),
            "beta": self.beta.isChecked(),
            "allow_changes": self.beta.isChecked() and self.allow_changes.isChecked(),
            "confirm_changes": self.confirm_changes.isChecked(),
            "dark": self.dark.isChecked(), "vibrant": self.vibrant.isChecked(),
            "colorblind": self.colorblind.isChecked(), "workspace": self.workspace_chosen(),
        }
