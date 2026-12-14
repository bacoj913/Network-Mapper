"""The Settings window, modeled on macOS System Settings: the pages are listed on the left.

The pages, in groups: the application, what the map shows, the network, then the rest.

    General        startup behavior, automatic rescans and the company profile
    Appearance     theme, colors, color-blind mode, text size, flashing lights and tooltips
    Workspace      the panels and page shown: choose one, save the current one, delete your own
    Map            link labels, Audio Devices Only and the network shown
    PA View        the PA layout and its AV color code, like a Vectorworks class list, and
                   the palette
    Scan           the network cards used, the listening time and what to look for
    Switches       discovery of managed switches (SNMP), switches to read that are not found, and
                   the SNMPv3 user
    Device Logins  the logins the app uses (the amplifier API, switch SNMP communities and
                   SNMPv3 users): the defaults, and logins for particular devices
    Errors & Log   offline devices, notes in the Errors list and the length of the Log
    Beta           features still in testing, each enabled separately: routing changes, cable
                   tests and the Dante ↔ Milan bridge

Every feature that changes a device (a Dante subscription, a Milan / AVB connection, a switch's
cable test, the bridge) is a Beta feature and is off until it is enabled there. Flashing a
device's lights to identify it (its "ping") changes nothing and is always available.
"""

import json

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox,
                               QDoubleSpinBox, QFormLayout, QFrame, QHBoxLayout,
                               QInputDialog, QLabel, QLineEdit, QListWidget, QMessageBox,
                               QPlainTextEdit,
                               QPushButton, QScrollArea, QSpinBox, QStackedWidget, QTableWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget)

from . import console, tablefit, switches
from .widgets import finish_editing, number_box
from .. import company, engine, logins as logins_module, netif, topology, usm

PAGES = ("General", "Appearance", "Meters", "Workspace", "Map", "PA View", "Scan", "Switches",
         "Device Logins", "Errors & Log", "Beta", "Trunk Mode")
BETA_PAGES = {"Trunk Mode": "trunk"}  # (listed only while Beta and that checkbox are on)

# Every setting that is not a scan option, with its default.
PREFS = {
    "startup": "scan", "start_default": False, "auto_rescan": 0, "text_size": "default",
    "units": "metric", "ui_style": "flat", "accent": "orange", "meter_style": "solid",
    "meter_unit": "dBFS",
    "meter_reference": "ebu", "meter_fall": False,
    "meter_input": "ppm", "meter_limiter": True, "meter_clamp": True, "line_meter": "dBu",
    "peak_hold": False,
    "blink": True, "debug_tools": False,
    "tooltip_delay": "normal", "link_labels": False, "audio_only": False, "show_internet": False,
    "round_corners": True, "port_tags": True,
    "network_view": "primary", "card_width": "standard", "track_offline": True,
    "keep_log": False, "log_limit": 1000,
    "show_notes": True,
    "beta": False, "beta_routing": False, "beta_device": False, "beta_intercom": False,
    "beta_preamp": False, "beta_directout": False,
    "beta_bridge": False, "beta_ps_channel": False,
    "join_stations": True, "earlier_names": False,
    "check_updates": True, "beta_updates": False,
    "confirm_changes": False,
    "dark": True,
    "vibrant": True, "colorblind": False, "workspace": "Default",
    "pa_view": False, "use_naming_profile": True, "color_code": "",
    "monitor_tape": "split", "switch_blink": False,
    # VLAN labels ({"99": "Management"} as JSON), shown wherever a VLAN is.
    "vlan_labels": "",
    # Trunk Mode (Beta): the physical interfaces ([{"name", "network"}]) and the VLAN addresses
    # (trunk.py rows), as JSON.
    "trunk": False, "trunk_interfaces": "[]", "trunk_addresses": "[]",
}
# The choices in the Settings pop-up menus: (saved value, displayed text[, extra]).
STARTUP = (("scan", "Scan the network"), ("last", "Open the last saved or opened map"),
           ("design", "Start a new offline design"))
AUTO_RESCAN = ((0, "Never"), (30, "Every 30 seconds"), (60, "Every minute"),
               (300, "Every 5 minutes"), (900, "Every 15 minutes"))
TEXT_SIZES = (("small", "Small", 0.9), ("default", "Standard", 1.0), ("large", "Large", 1.15),
              ("larger", "Larger", 1.3))
UNITS = (("metric", "Metric (°C, m)"), ("imperial", "Imperial (°F, ft)"))
ACCENTS = (("orange", "Orange"), ("blue", "Blue"))
UI_STYLES = (("flat", "Flat"), ("console", "Console"), ("crt", "CRT"), ("plasma", "Plasma"),
             ("classic", "Classic"))
METER_STYLES = (("solid", "Solid"), ("segmented", "Segmented"), ("lcd", "LCD"),
                ("lcd_color", "Color LCD"), ("plasma_segmented", "Plasma Segmented"),
                ("plasma", "Plasma"))
METER_UNITS = (("dBFS", "dBFS"), ("dBu", "dBu"))
METER_REFERENCES = (("ebu", "EBU (+18 dBu)"), ("smpte", "SMPTE (+24 dBu)"))
METER_INPUTS = (("ppm", "PPM"), ("rms", "RMS"))
LINE_METERS = (("dBu", "dBu"), ("clip", "dB Under Clip"))
TOOLTIP_DELAYS = (("quick", "Short (0.5 s)", 500), ("normal", "Normal (1.5 s)", 1500),
                  ("off", "Never", -1))
NETWORKS = (("primary", "Primary"), ("secondary", "Secondary"), ("both", "Both"))
CARD_WIDTHS = (("standard", "Standard"),
               ("wide", "Wide"),
               ("fit", "Fit Contents"))
# The actions that Beta → Change routing on the network enables.
ROUTING_CHANGES = (
    "Flows: click to subscribe or clear a Dante channel, or connect a Milan / AVB stream",
    "Connections: drag to connect, right-click to disconnect",
    "File → Open… a routing file",
    "Going online: Apply Design Routing",
)


def text_scale(key):
    """The text scale for a Text size setting, relative to Standard (1.0)."""
    return next((scale for k, _, scale in TEXT_SIZES if k == key), 1.0)


def tooltip_ms(key):
    """The tooltip delay in milliseconds for a Show tooltips setting (-1: never)."""
    return next((ms for k, _, ms in TOOLTIP_DELAYS if k == key), 1500)


def _combo(choices, current):
    """A pop-up menu of (value, text, ...) choices, with the current value selected."""
    box = QComboBox()
    for key, text, *_ in choices:
        box.addItem(text, key)
    box.setCurrentIndex(max(0, box.findData(current)))
    return box


def _note(text):
    """A secondary, word-wrapped line of explanation below a setting."""
    label = QLabel(text)
    label.setWordWrap(True)
    label.setObjectName("emptyDetail")  # the theme's secondary text
    return label


def _heading(text):
    """A bold heading that starts a group of settings on a page."""
    label = QLabel(text)
    if console.classic():  # a navy title bar
        label.setStyleSheet("background: %s; color: #ffffff; font-weight: bold;"
                            " padding: 2px 6px; margin-top: 10px;" % console.CLASSIC_TITLE)
    else:
        label.setStyleSheet("font-weight: 600; margin-top: 10px;")
        label.setIndent(0)  # (a style sheet margin adds an indent: in line with the text)
    return label


def _clear_clips():
    from .glensoundview import clear_clips
    clear_clips()


class SettingsDialog(QDialog):
    """The Settings window: the pages listed on the left, the selected page on the right.

    It reads the settings it is given and returns them (options() and values()) when OK is
    pressed; it never saves them itself.
    """

    def __init__(self, prefs, parent=None, page="General", workspaces=()):
        """Build every page from prefs (over the defaults), and open on the named page.
        `parent`: the main window; Settings is a window of its own, not inside it."""
        super().__init__(None)
        self.main_window = parent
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
        builders = {"General": self._general, "Appearance": self._appearance,
                    "Meters": self._meters,
                    "Workspace": self._workspace, "Map": self._map, "PA View": self._pa_mode,
                    "Scan": self._scan, "Switches": self._switches,
                    "Device Logins": self._logins, "Errors & Log": self._errors,
                    "Beta": self._beta, "Trunk Mode": self._trunk_page}
        for name in PAGES:
            build = builders[name]
            widget = QWidget()
            outer = QVBoxLayout(widget)
            outer.setContentsMargins(18, 14, 18, 14)
            title = QLabel(name)
            title.setObjectName("emptyTitle")
            if console.classic():  # a navy title bar
                title.setStyleSheet("background: %s; color: #ffffff; padding: 0 6px;"
                                    % console.CLASSIC_TITLE)
            outer.addWidget(title)
            outer.addSpacing(0 if console.classic() else 6)
            form = QFormLayout()
            form.setRowWrapPolicy(QFormLayout.DontWrapRows)
            form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
            build(form)
            outer.addLayout(form)
            outer.addStretch(1)
            self.pages[name] = widget
            scroll = QScrollArea()  # a long page (Beta) scrolls instead of compressing its notes
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QFrame.NoFrame)
            scroll.setWidget(widget)
            # Up and down only: the window is as wide as its widest page needs.
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            scroll.setMinimumWidth(widget.minimumSizeHint().width() +
                                   scroll.verticalScrollBar().sizeHint().width())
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
        # Disable the Beta features until Beta itself is enabled.
        self._beta_toggled()

    def page_names(self):
        """The page names, in list order."""
        return [self.list.item(i).text() for i in range(self.list.count())]

    def show_page(self, name):
        """Show the page with this name."""
        self.list.setCurrentRow(PAGES.index(name))

    # --- the pages --------------------------------------------------------------------------

    def _general(self, form):
        """The General page: startup behavior, automatic rescans and the company profile."""
        self.startup = _combo(STARTUP, self.prefs["startup"])
        form.addRow("When the App Opens", self.startup)
        self.start_default = QCheckBox("Start with default settings each time")
        self.start_default.setChecked(bool(self.prefs["start_default"]))
        self.start_default.setToolTip("Keeps logins, saved workspaces, labels and groups")
        form.addRow("", self.start_default)
        self.auto_rescan = _combo(AUTO_RESCAN, self.prefs["auto_rescan"])
        self.auto_rescan.setToolTip("Paused while working offline")
        form.addRow("Rescan Automatically", self.auto_rescan)
        self.debug_tools = QCheckBox("Show debug tools")
        self.debug_tools.setChecked(bool(self.prefs.get("debug_tools", False)))
        self.debug_tools.setToolTip("Record Meters on the amp Config page")
        form.addRow("Debug", self.debug_tools)

        # Updates: a newer release on GitHub, offered with its What's New.
        form.addRow(_heading("Updates"))
        self.check_updates = QCheckBox("Check for updates automatically")
        self.check_updates.setChecked(bool(self.prefs.get("check_updates", True)))
        self.check_updates.setToolTip("At start-up and once a day")
        form.addRow("Updates", self.check_updates)
        self.beta_updates = QCheckBox("Include beta releases")
        self.beta_updates.setChecked(bool(self.prefs.get("beta_updates", False)))
        self.beta_updates.setToolTip("Builds published for testing, before a release")
        form.addRow("", self.beta_updates)
        check_now = QPushButton("Check Now")
        check_now.clicked.connect(lambda: self._main() is not None and self._main()
                                  .check_for_updates(beta=self.beta_updates.isChecked()))
        row = QHBoxLayout()
        row.addWidget(check_now)
        row.addStretch(1)
        form.addRow("", row)

        # The company profile: naming, switch logins and defaults for the whole application.
        form.addRow(_heading("Company Profile"))
        self.use_profile = QCheckBox("Use company profile")
        self.use_profile.setChecked(bool(self.prefs.get("use_naming_profile", True)))
        form.addRow("Profile", self.use_profile)
        self.profile_note = _note("")
        form.addRow("", self.profile_note)
        load = QPushButton("Import…")
        load.clicked.connect(lambda: self._profile("import_profile"))
        self.unload = QPushButton("Remove")
        self.unload.clicked.connect(lambda: self._profile("remove_profile"))
        build = QPushButton("Profile Manager…")
        build.clicked.connect(lambda: self._profile("open_profile_manager"))
        self.contents = QPushButton("Show Contents…")
        self.contents.clicked.connect(lambda: self._profile("show_profile_contents"))
        row = QHBoxLayout()
        for button in (load, self.unload, self.contents, build):
            row.addWidget(button)
        row.addStretch(1)
        form.addRow("", row)
        form.addRow("", _note("Naming convention, switch logins (SNMP, SNMPv3) and defaults, "
                              "supplied by your company. Your own settings come first. A "
                              "locked profile asks for its vendor key once."))
        self._show_profile()

    def _profile(self, action):
        """Import, remove or build the company profile (the main window keeps it)."""
        main = self._main()
        if main is not None:
            getattr(main, action)()
        self._show_profile()

    def _show_profile(self):
        """Which company profile is imported, what it carries, and whether it is locked."""
        main = self._main()
        profile = getattr(main, "company", None) if main is not None else None
        if profile is None:
            self.profile_note.setText("None imported.")
        else:
            locked = main.settings.value("naming_profile_key", "")
            self.profile_note.setText("%s%s: %s." % (
                profile.get("name") or "Imported profile", " (locked)" if locked else "",
                company.summary(profile)))
        self.use_profile.setEnabled(profile is not None)
        self.unload.setEnabled(profile is not None)
        self.contents.setEnabled(profile is not None)

    def _scan(self, form):
        """The Scan page: the network cards used, the listening time and what to look for."""
        # The main window's list (it is kept up to date in a thread), else read now.
        main = self._main()
        cards = main.interfaces if main is not None and main.interfaces else netif.interfaces()
        self.interface = QComboBox()
        self.interface.addItem("Every network card", "")
        self.interface.addItem("Every card except Wi-Fi", topology.WIRED)
        self.secondary = QComboBox()
        self.secondary.addItem("Automatic (172.31.x)", "")
        for card in cards:
            self.interface.addItem("%s  (%s)%s" % (card.name, card.ip, "  Wi-Fi" if card.wifi
                                                   else ""), card.name)
            self.secondary.addItem("%s  (%s)" % (card.name, card.ip), card.name)
        # Only connected cards are listed: a saved card that is not connected shows as the
        # first choice (every card, or automatic).
        for box, key in ((self.interface, "interface"), (self.secondary, "secondary")):
            chosen = self.prefs.get(key)
            if chosen:
                box.setCurrentIndex(max(0, box.findData(chosen)))
        self.secondary.setToolTip("The Dante secondary network's card")
        form.addRow("Network Card", self.interface)
        form.addRow("Secondary Network", self.secondary)
        self.duration = QDoubleSpinBox()
        self.duration.setRange(1, 30)
        self.duration.setDecimals(1)
        self.duration.setSuffix(" s")
        self.duration.setValue(float(self.prefs.get("duration", 4)))
        self.duration.setToolTip("Listening time per scan (default 4 s)")
        number_box(self.duration, 110)
        form.addRow("Listen for", self.duration)
        self.avb = QCheckBox("Find Milan / AVB devices")
        self.avb.setChecked(bool(self.prefs.get("avb", True)))
        self.sweep = QCheckBox("Probe every address on the subnet")
        self.sweep.setChecked(bool(self.prefs.get("sweep", True)))
        form.addRow("Look for", self.avb)
        form.addRow("", self.sweep)
        self.unica_state = QCheckBox("Read amplifier power state (on / standby)")
        self.unica_state.setToolTip("Powersoft X, T and Quattrocanali series")
        self.unica_state.setChecked(bool(self.prefs.get("unica_state", True)))
        form.addRow("", self.unica_state)
        self.prune = QCheckBox("Remove devices that do not answer on Rescan")
        self.prune.setToolTip("Devices known only from this computer's ARP cache or from mDNS "
                              "(which a sleep proxy can answer for) are pinged from their "
                              "card; those that do not answer are removed (also devices that "
                              "block ping)")
        self.prune.setChecked(bool(self.prefs.get("prune_missing", True)))
        form.addRow("", self.prune)
        self.reread = QCheckBox("Read Dante and AVB devices again every 30 s")
        self.reread.setToolTip("In case a change notification was missed. Off: a device is read "
                               "again only when it reports a change.")
        self.reread.setChecked(bool(self.prefs.get("reread_audio", False)))
        form.addRow("", self.reread)
        self.directout = QLineEdit(self.prefs.get("directout_hosts") or "")
        self.directout.setPlaceholderText("192.0.2.30, 192.0.2.31")
        self.directout.setToolTip("PRODIGY and MAVEN control addresses to read on TCP 5003, "
                                  "comma separated, besides the ones found by name")
        form.addRow("DirectOut Processors", self.directout)

    def _switches(self, form):
        """The Switches page: switch discovery, the SNMP read community and additional switches."""
        self.find_switches = QCheckBox("Find switches automatically")
        self.find_switches.setToolTip("SNMPv2c / v3, LLDP / CDP, Netgear and Ubiquiti discovery, "
                                      "web page titles, Milan clock paths")
        self.find_switches.setChecked(bool(self.prefs.get("find_switches", True)))
        form.addRow("Switches", self.find_switches)
        form.addRow("", _note("Reads ports, VLANs, IGMP, PoE, MAC tables and traffic. SNMP must "
                              "be enabled on the switch."))
        self.read_community = QLineEdit(self.prefs.get("read_community") or "public")
        self.read_community.setToolTip("SNMPv2c read community. Default: public")
        form.addRow("Read Community", self.read_community)
        main = self._main()
        if main is not None and getattr(main, "company", None) and \
                main.act_use_profile.isChecked() and \
                (main.company.get("switches") or {}).get("read_community"):
            form.addRow("", _note("The company profile's read community is tried as well."))
        self.switches = QPlainTextEdit("\n".join(self.prefs.get("switches") or []))
        self.switches.setPlaceholderText("One per line: 192.168.10.2 or 192.168.10.2@community")
        self.switches.setFixedHeight(80)
        form.addRow("Additional Switches", self.switches)

        form.addRow(_heading("VLANs"))
        self.vlans = QTableWidget(0, 4)
        self.vlans.setHorizontalHeaderLabels(["VLAN", "Label", "Color", "Usage"])
        self.vlans.verticalHeader().hide()
        tablefit.fit(self.vlans)
        self.vlans.model().setHeaderData(2, Qt.Horizontal, "A color name or #RRGGBB",
                                         Qt.ToolTipRole)
        self.vlans.setMinimumHeight(160)
        try:
            saved = json.loads(self.prefs.get("vlan_labels") or "{}")
        except ValueError:
            saved = {}
        for vid, value in sorted(saved.items(), key=lambda kv: int(kv[0])):
            self._add_vlan_row(vid, company.vlan_entry(value))
        # The company profile's VLANs, in gray (read only): a row of your own for the same
        # VLAN replaces one.
        main = self._main()
        company_vlans = ((main.company or {}).get("vlan_info") or {}) if main is not None and \
            getattr(main, "company", None) and main.act_use_profile.isChecked() else {}
        for vid, info in sorted(company_vlans.items(), key=lambda kv: int(kv[0])):
            if vid not in saved:
                self._add_vlan_row(vid, info, company=True)
        self.vlans.itemChanged.connect(self._vlan_color_changed)
        form.addRow(self.vlans)
        add = QPushButton("Add VLAN")
        add.clicked.connect(lambda: self._add_vlan_row("", {}))
        remove = QPushButton("Remove")
        remove.clicked.connect(lambda: self.vlans.removeRow(self.vlans.currentRow()))
        row = QHBoxLayout()
        row.addWidget(add)
        row.addWidget(remove)
        row.addStretch(1)
        form.addRow(row)
        form.addRow("", _note("Labels for VLAN numbers (99: Management, 10: Dante Primary), "
                              "shown on the map, the Switches page, Details and exports."))

        v3 = dict(self.prefs.get("snmp_v3") or {})
        form.addRow(_heading("SNMPv3"))
        self.v3_user = QLineEdit(v3.get("user") or "")
        self.v3_user.setPlaceholderText("Not used")
        self.v3_user.setToolTip("Tried before the read community. Per-switch users: Device "
                                "Logins")
        form.addRow("User", self.v3_user)
        self.v3_auth = _combo([(k, k) for k in usm.AUTH] + [(None, "None")],
                              v3.get("auth", "SHA"))
        form.addRow("Authentication", self.v3_auth)
        self.v3_auth_password = QLineEdit(v3.get("auth_password") or "")
        self.v3_auth_password.setEchoMode(QLineEdit.Password)
        form.addRow("Auth Password", self.v3_auth_password)
        self.v3_priv = _combo([(k, k) for k in usm.PRIV] + [(None, "None")],
                              v3.get("priv", "AES-128"))
        form.addRow("Privacy", self.v3_priv)
        self.v3_priv_password = QLineEdit(v3.get("priv_password") or "")
        self.v3_priv_password.setEchoMode(QLineEdit.Password)
        self.v3_priv_password.setPlaceholderText("Same as auth password")
        form.addRow("Privacy Password", self.v3_priv_password)
        form.addRow("", _note("Stored on this computer. Not saved in maps or exports."))
        self.v3_auth.currentIndexChanged.connect(self._v3_toggled)
        self.v3_priv.currentIndexChanged.connect(self._v3_toggled)
        self._v3_toggled()

        form.addRow(_heading("SSH / Telnet"))
        self.switch_cli = QCheckBox("Read switches that do not answer SNMP over SSH")
        self.switch_cli.setToolTip("Logs in and reads ports, VLANs, MAC table, LLDP and the "
                                   "running configuration. Only show commands are sent")
        self.switch_cli.setChecked(bool(self.prefs.get("switch_cli", True)))
        form.addRow("", self.switch_cli)
        self.switch_telnet = QCheckBox("Also try Telnet")
        self.switch_telnet.setToolTip("Telnet sends the password unencrypted. A factory "
                                      "Netgear M4250 has Telnet on and SSH off")
        self.switch_telnet.setChecked(bool(self.prefs.get("switch_telnet", False)))
        form.addRow("", self.switch_telnet)
        login = dict(self.prefs.get("switch_login") or {})
        self.switch_user = QLineEdit(login.get("user") or "")
        self.switch_user.setPlaceholderText("admin")
        form.addRow("User", self.switch_user)
        self.switch_password = QLineEdit(login.get("password") or "")
        self.switch_password.setEchoMode(QLineEdit.Password)
        form.addRow("Password", self.switch_password)
        company_note = ""
        if main is not None and getattr(main, "company", None) and \
                main.act_use_profile.isChecked() and \
                (main.company.get("switches") or {}).get("cli_logins"):
            company_note = " The company profile's switch logins are tried next."
        form.addRow("", _note("Per-switch logins: Device Logins." + company_note +
                              " The factory login (admin, no password) is tried last."))
        self.switch_cli.toggled.connect(self._cli_toggled)
        self._cli_toggled()

    def _add_vlan_row(self, vid, info, company=False):
        """A row of the VLAN table: number, label, color (shown in it) and usage."""
        self.vlans.blockSignals(True)
        row = self.vlans.rowCount()
        self.vlans.insertRow(row)
        cells = [QTableWidgetItem(str(vid))]
        cells += [QTableWidgetItem(info.get(k) or "") for k in ("label", "color", "usage")]
        if info.get("usage"):
            cells[1].setToolTip(info["usage"])
        for column, cell in enumerate(cells):
            if company:  # from the company profile: gray, read only, not saved as your own
                cell.setFlags(cell.flags() & ~Qt.ItemIsEditable)
                cell.setForeground(self.palette().color(QPalette.PlaceholderText))
                cell.setToolTip("From the company profile. Add a row for this VLAN to "
                                "replace it.")
                cell.setData(Qt.UserRole, "company")
            self.vlans.setItem(row, column, cell)
        switches.paint_vlan(cells[2], info.get("color"))
        self.vlans.blockSignals(False)
        if not vid:
            self.vlans.setCurrentCell(row, 0)
            self.vlans.editItem(self.vlans.item(row, 0))

    def _vlan_color_changed(self, item):
        """A color typed into the table: shown in its cell."""
        if item.column() == 2:
            self.vlans.blockSignals(True)
            item.setBackground(QColor(0, 0, 0, 0))
            item.setForeground(self.palette().color(QPalette.Text))
            switches.paint_vlan(item, item.text().strip())
            self.vlans.blockSignals(False)

    def vlan_labels(self):
        """Your own VLANs from the table (numbers 1-4094 with a label, color or usage): {VLAN
        number as text: label}, or {"label", "color", "usage"} when there is more than a
        label."""
        out = {}
        for row in range(self.vlans.rowCount()):
            if self.vlans.item(row, 0) and self.vlans.item(row, 0).data(Qt.UserRole) == "company":
                continue  # (the company profile's, not yours)

            def cell(column):
                item = self.vlans.item(row, column)
                return item.text().strip() if item else ""
            vid = cell(0)
            info = {k: cell(c) for c, k in ((1, "label"), (2, "color"), (3, "usage")) if cell(c)}
            if vid.isdigit() and 1 <= int(vid) <= 4094 and info:
                out[str(int(vid))] = info["label"] if list(info) == ["label"] else info
        return out

    def _cli_toggled(self):
        """The command-line settings only when it is on."""
        on = self.switch_cli.isChecked()
        for w in (self.switch_telnet, self.switch_user, self.switch_password):
            w.setEnabled(on)

    def switch_login(self):
        """The default switch login for SSH / Telnet ({} with no user)."""
        user = self.switch_user.text().strip()
        return {"user": user, "password": self.switch_password.text()} if user else {}

    def _v3_toggled(self):
        """Privacy needs authentication; each password only with its protocol."""
        auth = self.v3_auth.currentData() is not None
        self.v3_auth_password.setEnabled(auth)
        self.v3_priv.setEnabled(auth)
        self.v3_priv_password.setEnabled(auth and self.v3_priv.currentData() is not None)

    def snmp_v3(self):
        """The SNMPv3 settings ({} with no user)."""
        if not self.v3_user.text().strip():
            return {}
        return {"user": self.v3_user.text().strip(), "auth": self.v3_auth.currentData(),
                "auth_password": self.v3_auth_password.text(),
                "priv": self.v3_priv.currentData(),
                "priv_password": self.v3_priv_password.text()}

    def _logins(self, form):
        """The Device Logins page: the default amplifier login and logins for particular devices."""
        form.addRow("", _note("Stored on this computer. Each login is sent only to its device."))
        self.unica_user = QLineEdit(self.prefs.get("unica_user", "powersoft"))
        self.unica_password = QLineEdit(self.prefs.get("unica_password", "powersoft"))
        self.unica_password.setEchoMode(QLineEdit.Password)
        self.unica_user.setToolTip("For amplifiers without a login below")
        self.unica_password.setToolTip("For amplifiers without a login below")
        form.addRow("Powersoft User", self.unica_user)
        form.addRow("Powersoft Password", self.unica_password)
        self.ccm_user = QLineEdit(self.prefs.get("ccm_user", ""))
        self.ccm_user.setPlaceholderText("admin (the factory login)")
        self.ccm_password = QLineEdit(self.prefs.get("ccm_password", ""))
        self.ccm_password.setEchoMode(QLineEdit.Password)
        for box in (self.ccm_user, self.ccm_password):
            box.setToolTip("For Clear-Com stations (Arcadia, FreeSpeak Edge) without a login "
                           "below")
        form.addRow("Clear-Com CCM User", self.ccm_user)
        form.addRow("Clear-Com CCM Password", self.ccm_password)
        self.logins = QTableWidget(0, 5)
        self.logins.setHorizontalHeaderLabels(["Device", "Kind", "User", "Password", "Privacy"])
        for column, tip in ((2, "Amplifier user, SNMPv2c read community or SNMPv3 user"),
                            (3, "Amplifier password, SNMPv2c write community or SNMPv3 auth "
                                "password"),
                            (4, "SNMPv3 privacy password (empty: same as the auth password)")):
            # Set through the model: horizontalHeaderItem would give the header item a Python
            # wrapper that outlives it (see widgets.empty_model).
            self.logins.model().setHeaderData(column, Qt.Horizontal, tip, Qt.ToolTipRole)
        self.logins.verticalHeader().hide()
        tablefit.fit(self.logins)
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
        form.addRow(_heading("Per-Device Logins"))
        form.addRow(self.logins)  # the whole width
        form.addRow(row)

    def _ccm_stations(self):
        """The Clear-Com stations on the map (read over CCM, or identified as Clear-Com)."""
        from .. import comms
        model = getattr(self.main_window, "model", None) or {}
        return sorted(d["name"] for d in model.get("devices", [])
                      if (d.get("comms") or {}).get("system") == "ccm" or
                      comms.classify(d) == "ccm")

    def _login_kinds(self):
        """{device name: the kind of login it takes}, for every device on the map that a login
        can be for, in the order Add Login lists them: amplifiers, Clear-Com stations, switches
        (read over SNMP, then the others), routers, then every other device with an address."""
        model = getattr(self.main_window, "model", None) or {}
        devices = [d for d in model.get("devices", []) if d.get("ips") and d.get("name")]
        out = {}
        for d in sorted(devices, key=lambda d: d["name"].lower()):
            if d.get("unica") or "Powersoft" in (d.get("manufacturer") or ""):
                out[d["name"]] = "powersoft"
        for name in self._ccm_stations():
            out.setdefault(name, "ccm")
        for s in sorted(model.get("switches", []), key=lambda s: s["name"].lower()):
            out.setdefault(s["name"], "snmp" if s.get("read_by") not in ("cli", "gigacore")
                           else "switch")
        for role, kind in (("Switch", "switch"), ("Router", "standard")):
            for d in sorted(devices, key=lambda d: d["name"].lower()):
                if d.get("role") == role:
                    out.setdefault(d["name"], kind)
        for d in sorted(devices, key=lambda d: d["name"].lower()):
            out.setdefault(d["name"], "standard")
        return out

    def _known_devices(self):
        """The devices on the map that a login can be for (see _login_kinds)."""
        return list(self._login_kinds())

    def _add_login(self):
        """Ask which device the new login is for and add a row for it, its kind chosen from
        the device (SNMP for a switch read over SNMP, Switch for another switch, Clear-Com CCM
        for a station, Powersoft for an amplifier, Standard Login for anything else)."""
        kinds = self._login_kinds()
        name, ok = QInputDialog.getItem(self, "Add Login", "Device (choose one, or enter a name "
                                        "or IP address):", list(kinds), 0, True)
        name = name.strip()
        if ok and name:
            self._add_login_row({"device": name, "kind": kinds.get(name, "standard")})

    def _add_login_row(self, login):
        """Add one login to the table: its device, kind (pop-up menu), user and hidden password."""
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
        priv = QLineEdit(login.get("priv_password") or "")
        priv.setEchoMode(QLineEdit.Password)
        priv.setFrame(False)
        self.logins.setCellWidget(row, 4, priv)

        def kind_changed():
            priv.setEnabled(kind.currentData() == "snmpv3")
        kind.currentIndexChanged.connect(kind_changed)
        kind_changed()

    def login_rows(self):
        """The logins in the table as dicts (device, kind, user, password; priv_password for
        SNMPv3), without blank rows."""
        finish_editing(self)
        out = []
        for row in range(self.logins.rowCount()):
            cell = self.logins.item(row, 0)
            device = (cell.text() if cell else "").strip()
            if not device:
                continue
            out.append({"device": device, "kind": self.logins.cellWidget(row, 1).currentData(),
                        "user": self.logins.item(row, 2).text() if self.logins.item(row, 2)
                        else "", "password": self.logins.cellWidget(row, 3).text()})
            if out[-1]["kind"] == "snmpv3":
                out[-1]["priv_password"] = self.logins.cellWidget(row, 4).text()
        return out

    def _meters(self, form):
        """The Meters page: input and output meters, their unit and reference."""
        self.meter_input = _combo(METER_INPUTS, self.prefs.get("meter_input") or "ppm")
        self.meter_input.setToolTip("Amplifier input meters. PPM: the peak level. RMS: the "
                                    "average level of the last 300 ms, from the amplifier's "
                                    "peak readings")
        form.addRow("Input Meters", self.meter_input)
        self.meter_limiter = QCheckBox("Limiter gain reduction")
        self.meter_limiter.setToolTip("Powersoft amplifier outputs: an amber bar beside each "
                                      "output meter, the limiters' gain reduction (0 to -24 dB)")
        self.meter_limiter.setChecked(bool(self.prefs.get("meter_limiter", True)))
        self.meter_clamp = QCheckBox("Current clamp gain reduction")
        self.meter_clamp.setToolTip("Powersoft amplifier outputs: a red bar beside each output "
                                    "meter, the current clamp's gain reduction (0 to -24 dB)")
        self.meter_clamp.setChecked(bool(self.prefs.get("meter_clamp", True)))
        form.addRow("Output Meters", self.meter_limiter)
        form.addRow("", self.meter_clamp)
        self.meter_unit = _combo(METER_UNITS, self.prefs.get("meter_unit") or "dBFS")
        self.meter_unit.setToolTip("The meters' marks. Amplifier outputs are always in dBu or "
                                   "volts")
        form.addRow("Meter Unit", self.meter_unit)
        self.meter_reference = _combo(METER_REFERENCES,
                                      self.prefs.get("meter_reference") or "ebu")
        self.meter_reference.setToolTip(
            "The dBu at 0 dBFS on a Dante input. EBU R68: +18 dBu (0 dBu at -18 dBFS, as most "
            "consoles). SMPTE RP155: +24 dBu (+4 dBu at -20 dBFS)")
        form.addRow("Meter Reference", self.meter_reference)
        self.line_meter = _combo(LINE_METERS, self.prefs.get("line_meter") or "dBu")
        self.line_meter.setToolTip("Amplifier outputs found by line level detection: marks in "
                                   "dBu, or in dB under clip")
        form.addRow("Line Outputs", self.line_meter)
        self.peak_hold = QCheckBox("Peak hold")
        self.peak_hold.setToolTip("Monitoring: each meter keeps its highest peak")
        self.peak_hold.setChecked(bool(self.prefs.get("peak_hold", False)))
        form.addRow("Monitoring", self.peak_hold)
        clips = QPushButton("Clear Clips")
        clips.setToolTip("Clear every latched clip light")
        clips.clicked.connect(_clear_clips)
        form.addRow("", clips)

    def _accent_shown(self, *_):
        """Accent: for Console and CRT only."""
        self.accent.setEnabled(self.ui_style.currentData() in ("console", "crt"))

    def _appearance(self, form):
        """The Appearance page: theme, colors, text size, flashing lights and tooltips."""
        self.dark = QCheckBox("Dark theme")
        self.dark.setChecked(bool(self.prefs["dark"]))
        self.vibrant = QCheckBox("Vibrant colors")
        self.vibrant.setToolTip("Full-color header bars on network equipment")
        self.vibrant.setChecked(bool(self.prefs["vibrant"]))
        self.colorblind = QCheckBox("Color-blind mode")
        self.colorblind.setToolTip("No red against green; errors and warnings marked by shape")
        self.colorblind.setChecked(bool(self.prefs["colorblind"]))
        self.ui_style = _combo(UI_STYLES, self.prefs.get("ui_style") or "flat")
        self.ui_style.setToolTip("Flat: plain and rounded. Console: a mixing console's chassis, "
                                 "switcher keys lit in the accent, blue LCD screens. CRT: "
                                 "Console with curved tube screens. Plasma: the "
                                 "console in black, its screens lit orange. Classic: gray "
                                 "3D keys, white screens, navy selection")
        form.addRow("Style", self.ui_style)
        self.accent = _combo(ACCENTS, self.prefs.get("accent") or "orange")
        self.accent.setToolTip("The color of lit keys. Channel On keys stay orange")
        self.ui_style.currentIndexChanged.connect(self._accent_shown)
        form.addRow("Accent", self.accent)
        self._accent_shown()
        form.addRow("", _note("Plasma: the screens are always dark; Dark theme off gives a "
                              "slate chassis with cream keys. Classic is always light."))
        form.addRow("Colors", self.dark)
        form.addRow("", self.vibrant)
        form.addRow("", self.colorblind)
        self.text_size = _combo(TEXT_SIZES, self.prefs["text_size"])
        form.addRow("Text Size", self.text_size)
        self.units = _combo(UNITS, self.prefs["units"])
        self.units.setToolTip("Temperatures and cable lengths")
        form.addRow("Units", self.units)
        self.meter_style = _combo(METER_STYLES, self.prefs.get("meter_style") or "solid")
        self.meter_style.setToolTip("Segmented: LED segments. LCD: dark segments on a "
                                    "backlight. Color LCD: green, amber and red segments on "
                                    "a dark panel. Plasma: a glowing orange bar")
        form.addRow("Meter Style", self.meter_style)
        self.blink = QCheckBox("Flash error and warning lights")
        self.blink.setChecked(bool(self.prefs["blink"]))
        form.addRow("Lights", self.blink)
        self.tooltip_delay = _combo(TOOLTIP_DELAYS, self.prefs["tooltip_delay"])
        form.addRow("Show Tooltips", self.tooltip_delay)

    def _map(self, form):
        """The Map page: link labels, Audio Devices Only, the network shown and card width."""
        self.link_labels = QCheckBox("Show link labels (ports and speed)")
        self.link_labels.setChecked(bool(self.prefs["link_labels"]))
        self.audio_only = QCheckBox("Audio devices only")
        self.audio_only.setToolTip("Hides computers, printers, phones and other devices")
        self.audio_only.setChecked(bool(self.prefs["audio_only"]))
        self.network_view = _combo(NETWORKS, self.prefs["network_view"])
        self.network_view.setToolTip("Primary, secondary or both networks")
        form.addRow("Links", self.link_labels)
        form.addRow("Devices", self.audio_only)
        self.show_internet = QCheckBox("Show ISP (provider, WAN address, latency)")
        self.show_internet.setChecked(bool(self.prefs["show_internet"]))
        form.addRow("ISP / WAN", self.show_internet)
        self.round_corners = QCheckBox("Rounded line corners")
        self.round_corners.setChecked(bool(self.prefs["round_corners"]))
        form.addRow("Lines", self.round_corners)
        self.port_tags = QCheckBox("Show trunk and LAG ports (TRUNK, LAG tags)")
        self.port_tags.setToolTip("On a device or router whose switch port carries several VLANs "
                                  "(trunk) or is in a link aggregation group")
        self.port_tags.setChecked(bool(self.prefs.get("port_tags", True)))
        form.addRow("Ports", self.port_tags)
        form.addRow("Network Shown", self.network_view)
        self.card_width = _combo(CARD_WIDTHS, self.prefs["card_width"])
        form.addRow("Card Width", self.card_width)

    def _errors(self, form):
        """The Errors & Log page: offline devices, notes and the length of the Log."""
        self.track_offline = QCheckBox("Keep offline devices in Errors until they return")
        self.track_offline.setChecked(bool(self.prefs["track_offline"]))
        self.show_notes = QCheckBox("Show notes in Errors")
        self.show_notes.setToolTip("Notes are blue; errors and warnings are always shown")
        self.show_notes.setChecked(bool(self.prefs["show_notes"]))
        self.log_limit = QSpinBox()
        self.log_limit.setRange(100, 20000)
        self.log_limit.setSingleStep(500)
        self.log_limit.setSuffix(" entries")
        number_box(self.log_limit, 150)
        self.log_limit.setValue(int(self.prefs["log_limit"]))
        self.log_limit.setToolTip("Oldest entries are removed first")
        self.keep_log = QCheckBox("Keep Log and Errors after quitting")
        self.keep_log.setToolTip("Off: each session starts with an empty Log")
        self.keep_log.setChecked(bool(self.prefs["keep_log"]))
        self.earlier_names = QCheckBox("Name unnamed devices as in earlier scans")
        self.earlier_names.setToolTip(
            "A device that does not answer for its name (known only by its MAC) gets the name "
            "it had in an earlier scan. Off: each scan shows only the names it finds")
        self.earlier_names.setChecked(bool(self.prefs["earlier_names"]))
        form.addRow("Offline Devices", self.track_offline)
        form.addRow("Unnamed Devices", self.earlier_names)
        form.addRow("Errors List", self.show_notes)
        form.addRow("Log Length", self.log_limit)
        form.addRow("Between Sessions", self.keep_log)

    def _workspace(self, form):
        """The Workspace page: choose a layout, save the current one, or delete one of your own."""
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
        form.addRow("", _note("Saved workspaces also store PA View and Use Company "
                              "Profile."))

    def _pa_mode(self, form):
        """The PA View page (colorpage.py)."""
        from .colorpage import ColorCodePage
        self.color = ColorCodePage(self, form, self.prefs.get("color_code") or "", self.prefs)
        from .monitoring import TAPE_STYLES
        self.monitor_tape = _combo(TAPE_STYLES, self.prefs.get("monitor_tape") or "split")
        self.monitor_tape.setToolTip("How an amplifier's or switch's cable tape is drawn on "
                                     "its title bar in Monitoring")
        form.addRow(_heading("Monitoring"))
        form.addRow("Monitoring Tape", self.monitor_tape)
        self.switch_blink = QCheckBox("Port lights blink with traffic")
        self.switch_blink.setToolTip("Monitoring → Switches: each port's light flickers with "
                                     "its traffic, as on a switch's front")
        self.switch_blink.setChecked(bool(self.prefs.get("switch_blink")))
        form.addRow("", self.switch_blink)

    def _beta(self, form):
        """The Beta page: the main Beta setting, then routing, device settings, cable tests,
        intercom systems and the bridge."""
        self.beta = QCheckBox("Enable beta features")
        self.beta.setChecked(bool(self.prefs["beta"]))
        self.beta.toggled.connect(self._beta_toggled)
        form.addRow("Beta", self.beta)
        form.addRow("", _note("Beta features are new. Use them only on a network you can "
                              "restore. With Beta off, the app only reads the network."))
        # Routing.
        self.beta_routing = QCheckBox("Change routing on the network")
        self.beta_routing.setChecked(bool(self.prefs["beta_routing"]))
        self.beta_routing.toggled.connect(self._beta_toggled)
        form.addRow(_heading("Routing"))
        form.addRow("", self.beta_routing)
        form.addRow("", _note("• " + "<br>• ".join(ROUTING_CHANGES)))
        # Device settings.
        self.beta_device = QCheckBox("Change device settings")
        self.beta_device.setToolTip("Dante devices: name, channel names, sample rate, encoding, "
                                    "latency, AES67, preferred leader, IP address, reboot")
        self.beta_device.setChecked(bool(self.prefs.get("beta_device")))
        self.beta_device.toggled.connect(self._beta_toggled)
        form.addRow(_heading("Device Settings"))
        form.addRow("", self.beta_device)
        form.addRow("", _note("Right-click a Dante device → Device Settings…"))
        self.beta_intercom = QCheckBox("Change intercom settings")
        self.beta_intercom.setToolTip("Clear-Com roles, keys and port channels; Riedel "
                                      "crosspoints (RRCS); Green-GO listen and levels: Config "
                                      "→ Allow changes → Review Changes…, or Push when going "
                                      "online")
        self.beta_intercom.setChecked(bool(self.prefs.get("beta_intercom")))
        self.beta_intercom.toggled.connect(self._beta_toggled)
        form.addRow("", self.beta_intercom)
        self.beta_ps_channel = QCheckBox("Powersoft: mute, polarity and delay on the channel")
        self.beta_ps_channel.setToolTip("Read and change them in System Processing, as the "
                                        "channel gain. Off: in Way Processing")
        self.beta_ps_channel.setChecked(bool(self.prefs.get("beta_ps_channel")))
        form.addRow("", self.beta_ps_channel)
        self.beta_preamp = QCheckBox("Yamaha preamp control")
        self.beta_preamp.setToolTip("RMP-D8, Rio and Tio: gain, +48V, HPF and mute in Config "
                                    "→ Controls, sent at once with Allow changes. Off: "
                                    "meters and values only")
        self.beta_preamp.setChecked(bool(self.prefs.get("beta_preamp")))
        form.addRow("", self.beta_preamp)
        self.beta_directout = QCheckBox("DirectOut control")
        self.beta_directout.setToolTip("PRODIGY and MAVEN: trim, gain, polarity, mute, routing "
                                       "and snapshot recall in Config, sent at once with Allow "
                                       "changes. Off: values only")
        self.beta_directout.setChecked(bool(self.prefs.get("beta_directout")))
        form.addRow("", self.beta_directout)
        self.confirm_changes = QCheckBox("Ask before each change")
        self.confirm_changes.setChecked(bool(self.prefs["confirm_changes"]))
        form.addRow("", self.confirm_changes)
        # Cable tests.
        form.addRow(_heading("Cable Tests"))
        self.cable = QCheckBox("Measure cable lengths (switch cable test)")
        self.cable.setToolTip("Netgear M4250, M4300 and similar")
        self.cable.setChecked(self.prefs.get("cable_test", "off") != "off")
        self.cable.toggled.connect(self._beta_toggled)
        form.addRow("", self.cable)
        self.cable_scope = QComboBox()
        self.cable_scope.addItem("Unused ports only (safe during a show)", "unused")
        self.cable_scope.addItem("All ports (each link drops for about 2 s)", "all")
        self.cable_scope.setCurrentIndex(1 if self.prefs.get("cable_test") == "all" else 0)
        form.addRow("Test", self.cable_scope)
        self.write_community = QLineEdit(self.prefs.get("write_community") or "private")
        self.write_community.setToolTip("SNMP v2c write community. Default: private")
        form.addRow("Write Community", self.write_community)
        form.addRow("", _note("Shown with Map → Map Overlays → Cable Lengths."))
        # Intercom systems (comms.py), shown in the Config tab.
        self.comms = QCheckBox("Read intercom systems")
        self.comms.setToolTip("Clear-Com FreeSpeak II, HelixNet, LQ and Arcadia (CCM), RTS and "
                              "OMNEO devices (AES70), Green-GO (OSC script), Riedel Artist "
                              "(RRCS); read only")
        self.comms.setChecked(bool(self.prefs.get("comms", False)))
        self.comms.toggled.connect(self._beta_toggled)
        form.addRow(_heading("Intercom Systems"))
        form.addRow("", self.comms)
        self.rrcs = QLineEdit(self.prefs.get("rrcs_servers") or "")
        self.rrcs.setPlaceholderText("10.0.0.5, 10.0.0.6:8193")
        self.rrcs.setToolTip("Riedel Artist and Bolero (integrated): the RRCS gateways to read, "
                             "comma separated; port 8193 unless given")
        form.addRow("RRCS Gateways", self.rrcs)
        self.greengo_port = QSpinBox()
        self.greengo_port.setRange(1, 65535)
        self.greengo_port.setValue(int(self.prefs.get("greengo_port") or 8000))
        self.greengo_port.setToolTip("The control port in Green-GO's OSC remote script")
        number_box(self.greengo_port, 110)
        form.addRow("Green-GO OSC Port", self.greengo_port)
        form.addRow("", _note("Green-GO answers only with its OSC remote script loaded, and "
                              "this computer's address set as the script's remoteIP."))
        self.join_stations = QCheckBox("Join a station with its Dante and AES67 ports")
        self.join_stations.setToolTip(
            "Show a Clear-Com station and its Dante port (another address, that does not "
            "answer CCM) as one device, when the map has one of each; also a Clear-Com port "
            "known only by a MAC next to the station's (an Arcadia's AES67 port)")
        self.join_stations.setChecked(bool(self.prefs.get("join_stations", True)))
        form.addRow("", self.join_stations)
        form.addRow("", _note("Or right-click a device → Same Device As… to join any two."))
        # The bridge.
        form.addRow(_heading("Dante ↔ Milan Bridge"))
        self.beta_bridge = QCheckBox("Enable the Dante ↔ Milan bridge")
        self.beta_bridge.setChecked(bool(self.prefs["beta_bridge"]))
        self.beta_bridge.toggled.connect(self._beta_toggled)
        form.addRow("", self.beta_bridge)
        form.addRow("", _note("View → Dante ↔ Milan Bridge (Beta): connects Dante (AES67) and "
                              "Milan / AVB devices through this computer. Settings and checks "
                              "only; audio is not bridged yet."))
        self._trunk_section(form)

    # --- Trunk Mode ----------------------------------------------------------------------------

    def _trunk_section(self, form):
        """Beta → Trunk Mode: its checkbox; the interfaces and addresses are on their own page
        (_trunk_page)."""
        from . import trunkwindow
        main = self._main()
        self.trunk_controller = getattr(main, "trunk", None) if main is not None else None
        self.trunk_interfaces, self.trunk_rows = trunkwindow.interfaces_from(self.prefs)
        form.addRow(_heading("Trunk Mode"))
        self.trunk = QCheckBox("Use trunk mode")
        self.trunk.setToolTip("Addresses on the VLANs of a switch's trunk port")
        self.trunk.setChecked(bool(self.prefs.get("trunk")))
        self.trunk.toggled.connect(self._beta_toggled)
        form.addRow("", self.trunk)
        form.addRow("", _note("Interfaces and addresses: the Trunk Mode page."))

    def _trunk_page(self, form):
        """The Trunk Mode page (listed while Beta → Use trunk mode is on): the physical
        interfaces on trunk ports, and the address list."""
        self.trunk_table = QTableWidget(0, 3)
        self.trunk_table.setHorizontalHeaderLabels(["Physical Interface", "Network",
                                                    "Addresses"])
        self.trunk_table.verticalHeader().hide()
        self.trunk_table.setAlternatingRowColors(True)
        self.trunk_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.trunk_table.setEditTriggers(QTableWidget.NoEditTriggers)
        tablefit.fit(self.trunk_table)
        self.trunk_table.setMinimumHeight(110)
        form.addRow("Interfaces", self.trunk_table)
        row = QHBoxLayout()
        self.trunk_add = QPushButton("Add Interface…")
        self.trunk_add.clicked.connect(self._trunk_add_interface)
        self.trunk_remove = QPushButton("Remove")
        self.trunk_remove.clicked.connect(self._trunk_remove_interface)
        self.trunk_edit = QPushButton("Edit Addresses…")
        self.trunk_edit.clicked.connect(self._trunk_edit)
        for b in (self.trunk_add, self.trunk_remove, self.trunk_edit):
            row.addWidget(b)
        row.addStretch(1)
        form.addRow("", row)
        form.addRow("", _note("The app adds an address on each VLAN of the trunk port, so the "
                              "app, a browser and other apps reach the devices there. The "
                              "addresses are removed when the app quits. Needs administrator "
                              "access. Windows: Hyper-V (Pro, Enterprise, Education) or an "
                              "Intel card with Intel PROSet."))
        self._trunk_fill()

    def _trunk_physical(self):
        """The physical interfaces of this computer: [{"name", "label", "mac", "up"}]."""
        from .. import trunk
        if self.trunk_controller is not None and self.trunk_controller.physical:
            return list(self.trunk_controller.physical)
        try:
            return trunk.physical_interfaces()
        except Exception:  # noqa: BLE001 (no list: the saved names are still shown)
            return []

    def _trunk_fill(self):
        from . import trunkwindow
        physical = {p["name"]: p for p in self._trunk_physical()}
        t = self.trunk_table
        t.setRowCount(len(self.trunk_interfaces))
        for n, p in enumerate(self.trunk_interfaces):
            label = (physical.get(p["name"]) or {}).get("label") or p["name"] + " (not found)"
            for c, text in enumerate((label, p.get("network") or "Primary", str(
                    trunkwindow.address_count(self.trunk_rows, p["name"])))):
                item = QTableWidgetItem(text)
                t.setItem(n, c, item)
            box = QComboBox()
            from .. import trunk
            box.addItems(trunk.NETWORKS)
            box.setCurrentText(p.get("network") or "Primary")
            box.currentTextChanged.connect(lambda text, n=n: self._trunk_network(n, text))
            t.setCellWidget(n, 1, box)

    def _trunk_network(self, n, text):
        if 0 <= n < len(self.trunk_interfaces):
            self.trunk_interfaces[n]["network"] = text

    def _trunk_add_interface(self):
        have = {p["name"] for p in self.trunk_interfaces}
        choices = [p for p in self._trunk_physical() if p["name"] not in have]
        if not choices:
            QMessageBox.information(self, "Add Interface", "No other wired interface was found "
                                    "on this computer.")
            return
        labels = [p["label"] for p in choices]
        label, ok = QInputDialog.getItem(self, "Add Interface", "Physical interface on the "
                                         "trunk port:", labels, 0, False)
        if ok and label:
            chosen = choices[labels.index(label)]
            networks = [p.get("network") for p in self.trunk_interfaces]
            self.trunk_interfaces.append({"name": chosen["name"], "network": "Secondary" if
                                          "Primary" in networks else "Primary"})
            self._trunk_fill()

    def _trunk_remove_interface(self):
        n = self.trunk_table.currentRow()
        if not 0 <= n < len(self.trunk_interfaces):
            return
        name = self.trunk_interfaces[n]["name"]
        count = sum(1 for r in self.trunk_rows if r.get("interface") == name)
        if count and QMessageBox.question(
                self, "Remove Interface", "Remove %s and its %d address%s?" % (
                    name, count, "" if count == 1 else "es")) != QMessageBox.Yes:
            return
        del self.trunk_interfaces[n]
        self.trunk_rows = [r for r in self.trunk_rows if r.get("interface") != name]
        self._trunk_fill()

    def _trunk_edit(self):
        """Edit Addresses…: the Trunk Addresses window. Apply and OK keep the list here and,
        with Trunk Mode on, apply it at once."""
        from . import trunkwindow
        main = self._main()
        if not self.trunk_interfaces:
            QMessageBox.information(self, "Trunk Addresses", "Add the physical interface on "
                                    "the trunk port first (Add Interface…).")
            return
        profile = getattr(main, "company", None) if main is not None and \
            main.act_use_profile.isChecked() else None
        vlans = trunkwindow.known_vlans(json.dumps(self.vlan_labels()), profile)
        window = trunkwindow.AddressesWindow(
            self, self.trunk_interfaces, self.trunk_rows, self.trunk_controller,
            getattr(main, "model", None), vlans, self._trunk_physical(),
            subnets=(profile or {}).get("subnets"))

        def done(interfaces, rows):
            self.trunk_interfaces, self.trunk_rows = interfaces, rows
            self._trunk_fill()
            if main is not None and self.beta.isChecked() and self.trunk.isChecked():
                main.trunk_apply(interfaces, rows)
        window.done.connect(done)
        window.set_live(self.beta.isChecked() and self.trunk.isChecked())
        window.exec()

    def trunk_values(self):
        """Trunk Mode's settings (keys of PREFS)."""
        return {"trunk": self.trunk.isChecked(),
                "trunk_interfaces": json.dumps(self.trunk_interfaces),
                "trunk_addresses": json.dumps(self.trunk_rows)}

    def _beta_toggled(self, *_args):
        """Enable each Beta feature only while Beta is on, and its options only while it is on."""
        on = self.beta.isChecked()
        for box in (self.beta_routing, self.beta_device, self.beta_intercom,
                    self.beta_ps_channel, self.beta_preamp, self.beta_directout, self.cable,
                    self.beta_bridge, self.comms, self.trunk):
            box.setEnabled(on)
        for name, key in BETA_PAGES.items():  # (a Beta feature's own page)
            hidden = not (on and getattr(self, key).isChecked())
            row = PAGES.index(name)
            if row >= self.list.count():
                continue  # (the list is still being filled)
            self.list.item(row).setHidden(hidden)
            if hidden and self.list.currentRow() == row:
                self.list.setCurrentRow(PAGES.index("Beta"))
        for box in (self.rrcs, self.greengo_port, self.join_stations):
            box.setEnabled(on and self.comms.isChecked())
        self.confirm_changes.setEnabled(on and (self.beta_routing.isChecked() or
                                                self.beta_device.isChecked()))
        self.cable_scope.setEnabled(on and self.cable.isChecked())
        self.write_community.setEnabled(on and self.cable.isChecked())

    # --- Workspace page helpers ---------------------------------------------------------------

    def _main(self):
        """The main window if it is the parent (it keeps the saved workspaces), else None."""
        return self.main_window if hasattr(self.main_window, "saved_workspaces") else None

    def _fill_workspaces(self, current):
        """Refill the Workspace list: the built-in ones, a separator, then yours; select current."""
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
        """Describe the selected workspace, and allow Delete only for one of your own."""
        name = self.workspace.currentData()
        notes = {"Default": "The sidebar and the Details panel beside the map.",
                 "Map Only": "The map without side panels; the Details panel opens in its own "
                             "window.",
                 "Troubleshooting": "The sidebar and the Details panel, on the Devices page.",
                 "PA System": "The map in PA View, both networks shown."}
        self.workspace_note.setText(notes.get(name, "Your own workspace: its panels and their "
                                              "sizes, the page, the network shown, the "
                                              "filters and PA View."))
        self.delete_workspace.setEnabled(name not in self.builtin_workspaces)

    def workspace_chosen(self):
        """The name of the selected workspace."""
        return self.workspace.currentData()

    def _save_workspace(self):
        """Save the current layout under a name (the main window asks for it); refill the list."""
        main = self._main()
        if main and main.save_workspace():
            self._fill_workspaces(main.settings.value("workspace", "Default"))

    def _delete_workspace(self):
        """Delete the selected workspace, if it is one of yours, and return to Default."""
        main, name = self._main(), self.workspace.currentData()
        if main and name not in self.builtin_workspaces:
            main.delete_workspace(name)
            self._fill_workspaces("Default")

    # --- reading the settings back ------------------------------------------------------------

    def restore_page(self):
        """Restore Defaults: reset this page's settings to their original values."""
        page = self.page_names()[self.list.currentRow()]
        d = dict(engine.DEFAULTS)
        d.update(PREFS)

        # Select a pop-up menu's choice by its saved value.
        def set_combo(box, key):
            box.setCurrentIndex(max(0, box.findData(key)))

        if page == "General":
            set_combo(self.startup, d["startup"])
            self.start_default.setChecked(d["start_default"])
            set_combo(self.auto_rescan, d["auto_rescan"])
            self.debug_tools.setChecked(d["debug_tools"])
            self.use_profile.setChecked(True)
        elif page == "Scan":
            self.interface.setCurrentIndex(0)
            self.secondary.setCurrentIndex(0)
            self.duration.setValue(d["duration"])
            self.avb.setChecked(d["avb"])
            self.sweep.setChecked(d["sweep"])
            self.directout.setText(d["directout_hosts"])
            self.unica_state.setChecked(d["unica_state"])
            self.prune.setChecked(d["prune_missing"])
            self.reread.setChecked(d["reread_audio"])
        elif page == "Switches":
            self.find_switches.setChecked(d["find_switches"])
            self.read_community.setText(d["read_community"])
            self.switches.setPlainText("")
            self.v3_user.setText("")
            set_combo(self.v3_auth, "SHA")
            set_combo(self.v3_priv, "AES-128")
            self.v3_auth_password.setText("")
            self.v3_priv_password.setText("")
            self.switch_cli.setChecked(d["switch_cli"])
            self.switch_telnet.setChecked(d["switch_telnet"])
            self.switch_user.setText("")
            self.switch_password.setText("")
            self.vlans.setRowCount(0)
        elif page == "Device Logins":  # the defaults (logins for particular devices are kept)
            self.unica_user.setText(d["unica_user"])
            self.unica_password.setText(d["unica_password"])
            self.ccm_user.setText(d.get("ccm_user", ""))
            self.ccm_password.setText(d.get("ccm_password", ""))
        elif page == "Appearance":
            for box in ("dark", "vibrant", "colorblind", "blink"):
                getattr(self, box).setChecked(d[box])
            set_combo(self.text_size, d["text_size"])
            set_combo(self.units, d["units"])
            set_combo(self.ui_style, d["ui_style"])
            set_combo(self.accent, d["accent"])
            set_combo(self.meter_style, d["meter_style"])
            set_combo(self.tooltip_delay, d["tooltip_delay"])
        elif page == "Meters":
            for box in ("meter_limiter", "meter_clamp", "peak_hold"):
                getattr(self, box).setChecked(d[box])
            for combo in ("meter_input", "meter_unit", "meter_reference", "line_meter"):
                set_combo(getattr(self, combo), d[combo])
        elif page == "Map":
            self.link_labels.setChecked(d["link_labels"])
            self.audio_only.setChecked(d["audio_only"])
            self.show_internet.setChecked(d["show_internet"])
            self.round_corners.setChecked(d["round_corners"])
            self.port_tags.setChecked(d["port_tags"])
            set_combo(self.network_view, d["network_view"])
            set_combo(self.card_width, d["card_width"])
        elif page == "Errors & Log":
            self.track_offline.setChecked(d["track_offline"])
            self.keep_log.setChecked(d["keep_log"])
            self.show_notes.setChecked(d["show_notes"])
            self.earlier_names.setChecked(d["earlier_names"])
            self.log_limit.setValue(d["log_limit"])
        elif page == "Workspace":
            set_combo(self.workspace, "Default")
        elif page == "PA View":
            self.color.restore()
            set_combo(self.monitor_tape, d["monitor_tape"])
            self.switch_blink.setChecked(d["switch_blink"])
        elif page == "Beta":
            self.beta.setChecked(d["beta"])
            self.beta_routing.setChecked(d["beta_routing"])
            self.beta_device.setChecked(d["beta_device"])
            self.beta_intercom.setChecked(d["beta_intercom"])
            self.beta_ps_channel.setChecked(d["beta_ps_channel"])
            self.beta_preamp.setChecked(d["beta_preamp"])
            self.beta_directout.setChecked(d["beta_directout"])
            self.beta_bridge.setChecked(d["beta_bridge"])
            self.confirm_changes.setChecked(d["confirm_changes"])
            self.cable.setChecked(False)
            self.cable_scope.setCurrentIndex(0)
            self.write_community.setText(d["write_community"])
            self.comms.setChecked(d["comms"])
            self.rrcs.setText(d["rrcs_servers"])
            self.greengo_port.setValue(d["greengo_port"])
            self.join_stations.setChecked(d.get("join_stations", True))
            self.trunk.setChecked(False)
        self._beta_toggled()

    def options(self):
        """The scan options (the keys of engine.DEFAULTS), as set on the pages."""
        # One switch per line; commas and spaces also separate them.
        switches = [s.strip() for s in self.switches.toPlainText().replace(",", "\n").split()
                    if s.strip()]
        return {"interface": self.interface.currentData() or "",
                "secondary": self.secondary.currentData() or "", "switches": switches,
                "cable_test": self.cable_scope.currentData() if self.beta.isChecked() and
                self.cable.isChecked() else "off",
                "find_switches": self.find_switches.isChecked(),
                "read_community": self.read_community.text().strip() or "public",
                "snmp_v3": self.snmp_v3(),
                "switch_cli": self.switch_cli.isChecked(),
                "switch_telnet": self.switch_telnet.isChecked(),
                "switch_login": self.switch_login(),
                "write_community": self.write_community.text().strip() or "private",
                "duration": self.duration.value(), "avb": self.avb.isChecked(),
                "sweep": self.sweep.isChecked(), "unica_state": self.unica_state.isChecked(),
                "prune_missing": self.prune.isChecked(),
                "reread_audio": self.reread.isChecked(),
                "comms": self.comms.isChecked(), "rrcs_servers": self.rrcs.text().strip(),
                "greengo_port": self.greengo_port.value(),
                "directout_hosts": self.directout.text().strip(),
                "unica_user": self.unica_user.text(),
                "unica_password": self.unica_password.text(),
                "ccm_user": self.ccm_user.text().strip(),
                "ccm_password": self.ccm_password.text(),
                "logins": self.login_rows()}

    def values(self):
        """Every other setting (the keys of PREFS)."""
        return {
            "startup": self.startup.currentData(),
            "start_default": self.start_default.isChecked(),
            "auto_rescan": self.auto_rescan.currentData(),
            "debug_tools": self.debug_tools.isChecked(),
            "text_size": self.text_size.currentData(), "blink": self.blink.isChecked(),
            "units": self.units.currentData(),
            "ui_style": self.ui_style.currentData(),
            "accent": self.accent.currentData(),
            "meter_style": self.meter_style.currentData(),
            "meter_fall": False,  # (Smooth Fall: no longer offered)
            "meter_input": self.meter_input.currentData(),
            "meter_limiter": self.meter_limiter.isChecked(),
            "meter_clamp": self.meter_clamp.isChecked(),
            "meter_unit": self.meter_unit.currentData(),
            "meter_reference": self.meter_reference.currentData(),
            "line_meter": self.line_meter.currentData(),
            "peak_hold": self.peak_hold.isChecked(),
            "tooltip_delay": self.tooltip_delay.currentData(),
            "link_labels": self.link_labels.isChecked(),
            "audio_only": self.audio_only.isChecked(),
            "show_internet": self.show_internet.isChecked(),
            "round_corners": self.round_corners.isChecked(),
            "port_tags": self.port_tags.isChecked(),
            "network_view": self.network_view.currentData(),
            "card_width": self.card_width.currentData(),
            "track_offline": self.track_offline.isChecked(),
            "keep_log": self.keep_log.isChecked(),
            "log_limit": self.log_limit.value(), "show_notes": self.show_notes.isChecked(),
            "beta": self.beta.isChecked(),
            "beta_routing": self.beta_routing.isChecked(),
            "beta_device": self.beta_device.isChecked(),
            "beta_ps_channel": self.beta_ps_channel.isChecked(),
            "beta_preamp": self.beta_preamp.isChecked(),
            "beta_directout": self.beta_directout.isChecked(),
            "beta_intercom": self.beta_intercom.isChecked(),
            "join_stations": self.join_stations.isChecked(),
            "earlier_names": self.earlier_names.isChecked(),
            "check_updates": self.check_updates.isChecked(),
            "beta_updates": self.beta_updates.isChecked(),
            "beta_bridge": self.beta_bridge.isChecked(),
            "confirm_changes": self.confirm_changes.isChecked(),
            "dark": self.dark.isChecked(), "vibrant": self.vibrant.isChecked(),
            "colorblind": self.colorblind.isChecked(), "workspace": self.workspace_chosen(),
            "pa_view": self.color.pa_view.isChecked(),
            "monitor_tape": self.monitor_tape.currentData(),
            "switch_blink": self.switch_blink.isChecked(),
            "use_naming_profile": self.use_profile.isChecked(),
            "color_code": json.dumps(self.color.values()),
            "vlan_labels": json.dumps(self.vlan_labels(), sort_keys=True),
            **self.trunk_values(),
        }
