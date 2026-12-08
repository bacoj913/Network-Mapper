"""The Company Profile Manager: a window for writing a company profile (company.py) and saving
it, plain or locked with a vendor key (profilelock.py). Its pages are laid out as Settings' are,
and each setting that is also in Settings looks the same here:

    General        the profile's name, what it carries, and its problems
    PA View        the color code (the same controls as Settings → PA View) and the amplifier
                   naming convention: name shapes, amp zones, side codes, with a test
    Switches       read community, additional switches, VLANs, the SNMPv3 user, SSH / Telnet
                   logins
    Device Logins  the default Powersoft login and logins for particular devices
    Beta           the write community (cable tests)

Everything is saved in the one profile file. Opened from File → Company Profile Manager…, or
on its own: python -m dante_mapper.profilemanager
"""

import json
import os

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFileDialog, QFormLayout, QFrame,
                               QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QMainWindow, QMessageBox, QPlainTextEdit, QPushButton,
                               QScrollArea, QStackedWidget, QTableWidget, QTableWidgetItem,
                               QVBoxLayout, QWidget)

from .. import colorcode, company, logins as logins_module, profilelock, usm
from . import keydialog, switches as switches_page, tablefit
from .colorpage import ColorCodePage
from .settingsdialog import _combo, _heading, _note
from .widgets import finish_editing

PAGES = ("General", "PA View", "Switches", "Device Logins", "Beta")
# The Name Formats table: each rule first, its description last.
SHAPE_COLUMNS = ("Pattern", "Label", "Cable Colors", "Color From Boxes", "Spare",
                 "Description")
S_PATTERN, S_LABEL, S_TAPE, S_BOXES, S_SPARE, S_ABOUT = range(6)
ZONE_COLUMNS = ("Code", "Name", "Secondary Color")
LOGIN_COLUMNS = ("Device", "Kind", "User", "Password", "Privacy")
VLAN_COLUMNS = ("VLAN", "Label", "Color", "Usage")
# The parts of a company profile that the Manager's pages show; any other part (the network
# standards) is kept as it was loaded.
KNOWN_PARTS = ("company_profile", "name", "naming", "switches", "logins", "powersoft", "ccm",
               "vlans", "color_code", "standards")
COLORS = [""] + [c for c in colorcode.PALETTE]


def _password(text=""):
    field = QLineEdit(text or "")
    field.setEchoMode(QLineEdit.Password)
    return field


def _table(columns, height=160):
    table = QTableWidget(0, len(columns))
    table.setHorizontalHeaderLabels(list(columns))
    table.verticalHeader().hide()
    tablefit.fit(table)
    table.setMinimumHeight(height)
    return table


def _text(table, row, column):
    item = table.item(row, column)
    return item.text().strip() if item else ""


def _buttons(*pairs):
    row = QHBoxLayout()
    for text, slot in pairs:
        button = QPushButton(text)
        button.clicked.connect(slot)
        row.addWidget(button)
    row.addStretch(1)
    return row


def code_changes(code):
    """A color code with only what differs from the defaults (colorcode.DEFAULTS), and the
    style when it is not the default: what a company profile needs to carry."""
    defaults = colorcode.merged({})
    out = {}
    for key, value in code.items():
        if key == "style":
            if value and value != "tape":
                out[key] = value
        elif key == "palette":
            changed = {k: v for k, v in value.items() if defaults["palette"].get(k) != v}
            if changed:
                out[key] = changed
        elif key in defaults and value != defaults[key]:
            out[key] = value
    return out


class ManagerWindow(QMainWindow):
    """The Manager. `settings`: the application's QSettings, for its PA View settings."""

    useProfile = Signal(str)  # Use in This App: the profile's JSON text

    def __init__(self, settings=None, parent=None):
        super().__init__(parent)
        self.settings = settings
        self.path = None
        self.kept = {}
        self.setWindowTitle("Company Profile Manager")
        self.resize(900, 700)
        self.list = QListWidget()
        self.list.setObjectName("settingsList")
        self.list.setFixedWidth(180)
        self.stack = QStackedWidget()
        builders = {"General": self._general, "PA View": self._pa_view,
                    "Switches": self._switches, "Device Logins": self._logins,
                    "Beta": self._beta}
        for name in PAGES:  # (built as Settings builds its pages)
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
            builders[name](form)
            outer.addLayout(form)
            outer.addStretch(1)
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QFrame.NoFrame)
            scroll.setWidget(widget)
            self.stack.addWidget(scroll)
            self.list.addItem(name)
            self.list.item(self.list.count() - 1).setSizeHint(QSize(0, 32))
        self.list.currentRowChanged.connect(self.stack.setCurrentIndex)
        self.list.setCurrentRow(0)
        central = QWidget()
        box = QVBoxLayout(central)
        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        body.addWidget(self.list)
        body.addWidget(self.stack, 1)
        box.addLayout(body, 1)
        bottom = _buttons(("New", self.new), ("Open…", self.open_file), ("Save…", self.save),
                          ("Save Locked…", self.save_locked),
                          ("Use in This App", self.use_here))
        self.status = QLabel("")
        self.status.setObjectName("emptyDetail")
        bottom.addWidget(self.status)
        box.addLayout(bottom)
        self.setCentralWidget(central)
        self.load(company.template())

    def _main(self):
        """The application's main window (for the PA View page's Add Switch…), or None."""
        parent = self.parent()
        return parent if parent is not None and hasattr(parent, "model") else None

    # --- pages ----------------------------------------------------------------------------

    def _general(self, form):
        self.name = QLineEdit()
        self.name.setPlaceholderText("Company name")
        form.addRow("Name", self.name)
        form.addRow("", _note("A company profile holds the PA View color code and naming "
                              "convention, switch logins and defaults for Network Mapper, in "
                              "one file. Each user's own settings come first. Save Locked… "
                              "encrypts the file with a vendor key (AES-256-GCM); the file "
                              "then opens only with that key."))
        self.summary = _note("")
        form.addRow("Contains", self.summary)
        self.problems = _note("")
        form.addRow("Problems", self.problems)

    def _pa_view(self, form):
        # The color code: the same controls as Settings → PA View.
        self.color = ColorCodePage(self, form, "", {}, profile=True)
        form.addRow("", _buttons(("Use This Computer's Settings", self._pa_from_settings),
                                 ("Restore Defaults", lambda: self.color.load({}))))
        form.addRow("", _note("Each user's own PA View settings come first."))
        self.color.left_right.currentIndexChanged.connect(self._test)

        # Amp Names: how amplifier names are read (the naming convention).
        form.addRow(_heading("Amp Names"))
        form.addRow("", _note("How amplifier names are read: zone, side, cable and boxes. PA "
                              "View and cable tape use this."))
        self.use_naming = QCheckBox("Include amp name formats")
        form.addRow("", self.use_naming)
        form.addRow("", _note("Name formats are tried in order; the first that fits is used. "
                              "Pattern: a regular expression with the named parts zone, side, "
                              "cable and boxes. Label: for example {tape} {boxes}. Cable "
                              "colors: for a format with no cable number, for example brown, "
                              "red. Color from boxes: the first color is the box pair (1&2 "
                              "brown, 3&4 red, ...), the second the zone's."))
        self.shapes = _table(SHAPE_COLUMNS)
        form.addRow("Name Formats", self.shapes)
        form.addRow("", _buttons(("Add Format", lambda: self._add_shape({})),
                                 ("Remove", lambda: self._remove(self.shapes)),
                                 ("Move Up", lambda: self._move(self.shapes, -1)),
                                 ("Move Down", lambda: self._move(self.shapes, 1))))
        self.zones = _table(ZONE_COLUMNS, 120)
        form.addRow("Amp Zones", self.zones)
        form.addRow("", _buttons(("Add Zone", lambda: self._add_zone("", "", "")),
                                 ("Remove", lambda: self._remove(self.zones))))
        form.addRow("", _note("Zone codes in amp names. Secondary color: the second color on "
                              "the zone's cable tape. Use amp zone colors (above) gives the "
                              "switch zones the same colors."))
        self.left = QLineEdit()
        self.left.setToolTip("Codes for left, separated by commas")
        self.right = QLineEdit()
        self.right.setToolTip("Codes for right, separated by commas")
        form.addRow("Left Codes", self.left)
        form.addRow("Right Codes", self.right)
        form.addRow("", _note("Read with L and R in Names, above."))
        self.join = QLineEdit()
        self.join.setMaximumWidth(60)
        self.join.setToolTip("Put between box numbers: with &, 3-4 is written 3&4")
        form.addRow("Box Join", self.join)
        self.test_name = QLineEdit()
        self.test_name.setPlaceholderText("Amplifier name")
        form.addRow("Test Name", self.test_name)
        self.test_result = _note("")
        form.addRow("Result", self.test_result)
        self.test_name.textChanged.connect(self._test)
        self.shapes.itemChanged.connect(self._test)
        self.zones.itemChanged.connect(self._test)
        for field in (self.left, self.right, self.join):
            field.textChanged.connect(self._test)
        self.use_naming.toggled.connect(self._test)

    def _switches(self, form):
        # In the order of Settings → Switches.
        self.read_community = QLineEdit()
        self.read_community.setPlaceholderText("Not set")
        self.read_community.setToolTip("SNMPv2c read community")
        form.addRow("Read Community", self.read_community)
        self.switch_list = QPlainTextEdit()
        self.switch_list.setPlaceholderText("One per line: 192.168.10.2 or "
                                            "192.168.10.2@community")
        self.switch_list.setFixedHeight(80)
        form.addRow("Additional Switches", self.switch_list)

        form.addRow(_heading("VLANs"))
        self.vlans = _table(VLAN_COLUMNS, 140)
        self.vlans.itemChanged.connect(self._vlan_color_changed)
        form.addRow(self.vlans)
        form.addRow("", _buttons(("Add VLAN", lambda: self._add_vlan("", {})),
                                 ("Remove", lambda: self._remove(self.vlans))))
        form.addRow("", _note("Labels for VLAN numbers (4000: Management, 10: Dante "
                              "Primary). Color: a name or #RRGGBB. Each user's own come "
                              "first."))

        form.addRow(_heading("SNMPv3"))
        self.v3_user = QLineEdit()
        self.v3_user.setPlaceholderText("Not used")
        form.addRow("User", self.v3_user)
        self.v3_auth = _combo([(k, k) for k in usm.AUTH] + [(None, "None")], "SHA")
        form.addRow("Authentication", self.v3_auth)
        self.v3_auth_password = _password()
        form.addRow("Auth Password", self.v3_auth_password)
        self.v3_priv = _combo([(k, k) for k in usm.PRIV] + [(None, "None")], "AES-128")
        form.addRow("Privacy", self.v3_priv)
        self.v3_priv_password = _password()
        self.v3_priv_password.setPlaceholderText("Same as auth password")
        form.addRow("Privacy Password", self.v3_priv_password)
        form.addRow("", _note("Used when the user has not set their own. Per-switch users: "
                              "Device Logins."))

        form.addRow(_heading("SSH / Telnet"))
        self.cli_logins = _table(("User", "Password"), 110)
        form.addRow(self.cli_logins)
        form.addRow("", _buttons(("Add Login", lambda: self._add_cli_login({})),
                                 ("Remove", lambda: self._remove(self.cli_logins))))
        form.addRow("", _note("For switches that do not answer SNMP, tried in order after the "
                              "user's own. The factory login (admin, no password) is tried "
                              "last."))

    def _logins(self, form):
        # Standard logins: one user and password shared by many kinds of device.
        form.addRow(_heading("Standard Logins"))
        self.standard_logins = _table(("User", "Password"), 110)
        form.addRow(self.standard_logins)
        form.addRow("", _buttons(("Add Login", lambda: self._add_standard_login({})),
                                 ("Remove", lambda: self._remove(self.standard_logins))))
        self.standard_use = {}
        for kind, label in logins_module.STANDARD_TYPES:
            box = QCheckBox(label)
            box.setChecked(True)
            self.standard_use[kind] = box
            form.addRow("Use For" if kind == logins_module.STANDARD_TYPES[0][0] else "", box)
        form.addRow("", _note("Tried first on the devices ticked, then the factory login, then "
                              "the user's own logins. Devices not ticked never get them."))
        form.addRow(_heading("Logins by Kind"))
        form.addRow("", _note("Each login is sent only to its device."))
        self.ps_user = QLineEdit()
        self.ps_user.setPlaceholderText("Not set")
        self.ps_password = _password()
        form.addRow("Powersoft User", self.ps_user)
        form.addRow("Powersoft Password", self.ps_password)
        self.ccm_user = QLineEdit()
        self.ccm_user.setPlaceholderText("Not set")
        self.ccm_password = _password()
        form.addRow("Clear-Com CCM User", self.ccm_user)
        form.addRow("Clear-Com CCM Password", self.ccm_password)
        form.addRow(_heading("Per-Device Logins"))
        self.logins = _table(LOGIN_COLUMNS)
        form.addRow(self.logins)
        form.addRow("", _buttons(("Add Login", lambda: self._add_login({})),
                                 ("Remove", lambda: self._remove(self.logins))))
        form.addRow("", _note("Device: a name or IP address. Switch (SNMPv2c): user is the "
                              "read community, password the write community. Switch "
                              "(SNMPv3): user, auth password and privacy password, with the "
                              "protocols on the Switches page."))

    def _beta(self, form):
        form.addRow(_heading("Cable Tests"))
        self.write_community = QLineEdit()
        self.write_community.setPlaceholderText("Not set")
        self.write_community.setToolTip("SNMPv2c write community, for cable tests")
        form.addRow("Write Community", self.write_community)

    # --- table rows -----------------------------------------------------------------------

    def _add_shape(self, shape):
        row = self.shapes.rowCount()
        self.shapes.insertRow(row)
        tape = shape.get("tape")
        for column, value in ((S_PATTERN, shape.get("pattern")), (S_LABEL, shape.get("label")),
                              (S_TAPE, ", ".join(tape) if tape else ""),
                              (S_ABOUT, shape.get("about"))):
            self.shapes.setItem(row, column, QTableWidgetItem(value or ""))
        for column, on in ((S_BOXES, shape.get("tape_from") == "boxes"),
                           (S_SPARE, shape.get("spare"))):
            box = QTableWidgetItem("")
            box.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable | Qt.ItemIsSelectable)
            box.setCheckState(Qt.Checked if on else Qt.Unchecked)
            self.shapes.setItem(row, column, box)

    def _add_zone(self, code, name, color):
        row = self.zones.rowCount()
        self.zones.insertRow(row)
        self.zones.setItem(row, 0, QTableWidgetItem(code))
        self.zones.setItem(row, 1, QTableWidgetItem(name))
        box = QComboBox()
        for c in COLORS:
            box.addItem(c.capitalize() if c else "None", c)
        box.setCurrentIndex(max(0, box.findData(colorcode.canonical(color or ""))))
        box.currentIndexChanged.connect(self._test)
        self.zones.setCellWidget(row, 2, box)

    def _add_vlan(self, vid, info):
        """A VLAN row: number, label, color (shown in its cell) and usage."""
        info = {"label": info} if isinstance(info, str) else dict(info or {})
        self.vlans.blockSignals(True)
        row = self.vlans.rowCount()
        self.vlans.insertRow(row)
        cells = [QTableWidgetItem(str(vid))]
        cells += [QTableWidgetItem(info.get(k) or "") for k in ("label", "color", "usage")]
        for column, cell in enumerate(cells):
            self.vlans.setItem(row, column, cell)
        switches_page.paint_vlan(cells[2], info.get("color"))
        self.vlans.blockSignals(False)

    def _vlan_color_changed(self, item):
        """A color typed into the table: shown in its cell (as in Settings)."""
        if item.column() == 2:
            self.vlans.blockSignals(True)
            item.setBackground(Qt.transparent)
            item.setForeground(self.palette().text())
            switches_page.paint_vlan(item, item.text().strip())
            self.vlans.blockSignals(False)
        self._test()

    def _add_standard_login(self, login):
        row = self.standard_logins.rowCount()
        self.standard_logins.insertRow(row)
        self.standard_logins.setItem(row, 0, QTableWidgetItem(login.get("user") or ""))
        password = _password(login.get("password"))
        password.setFrame(False)
        self.standard_logins.setCellWidget(row, 1, password)

    def _add_cli_login(self, login):
        row = self.cli_logins.rowCount()
        self.cli_logins.insertRow(row)
        self.cli_logins.setItem(row, 0, QTableWidgetItem(login.get("user") or ""))
        password = _password(login.get("password"))
        password.setFrame(False)
        self.cli_logins.setCellWidget(row, 1, password)

    def _add_login(self, login):
        row = self.logins.rowCount()
        self.logins.insertRow(row)
        self.logins.setItem(row, 0, QTableWidgetItem(login.get("device") or ""))
        kind = QComboBox()
        # (The kinds a profile holds: a switch's command line logins have their own table.)
        for key, (text, _, _) in logins_module.KINDS.items():
            if key in company.LOGIN_KINDS:
                kind.addItem(text, key)
        kind.setCurrentIndex(max(0, kind.findData(login.get("kind") or "snmpv3")))
        self.logins.setCellWidget(row, 1, kind)
        self.logins.setItem(row, 2, QTableWidgetItem(login.get("user") or ""))
        password = _password(login.get("password"))
        password.setFrame(False)
        self.logins.setCellWidget(row, 3, password)
        priv = _password(login.get("priv_password"))
        priv.setFrame(False)
        self.logins.setCellWidget(row, 4, priv)

        def kind_changed():
            priv.setEnabled(kind.currentData() == "snmpv3")
        kind.currentIndexChanged.connect(kind_changed)
        kind_changed()

    def _remove(self, table):
        if table.currentRow() >= 0:
            table.removeRow(table.currentRow())
            self._test()

    def _move(self, table, step):
        """Move the selected name format up or down (the order is the order tried)."""
        row = table.currentRow()
        other = row + step
        if row < 0 or not 0 <= other < table.rowCount():
            return
        shapes = self._shapes()
        shapes[row], shapes[other] = shapes[other], shapes[row]
        table.setRowCount(0)
        for shape in shapes:
            self._add_shape(shape)
        table.setCurrentCell(other, 1)
        self._test()

    # --- the profile ----------------------------------------------------------------------

    def _shapes(self):
        out = []
        for row in range(self.shapes.rowCount()):
            shape = {"about": _text(self.shapes, row, S_ABOUT),
                     "pattern": _text(self.shapes, row, S_PATTERN),
                     "label": _text(self.shapes, row, S_LABEL)}
            tape = [c.strip() for c in _text(self.shapes, row, S_TAPE).split(",") if c.strip()]
            if tape:
                shape["tape"] = tape
            boxes = self.shapes.item(row, S_BOXES)
            if boxes and boxes.checkState() == Qt.Checked:
                shape["tape_from"] = "boxes"
            spare = self.shapes.item(row, S_SPARE)
            if spare and spare.checkState() == Qt.Checked:
                shape["spare"] = True
            if shape["pattern"]:
                out.append({k: v for k, v in shape.items() if v not in ("", None)})
        return out

    def _vlans(self):
        """The VLAN table: {number: label}, or {"label", "color", "usage"} with more."""
        out = {}
        for r in range(self.vlans.rowCount()):
            vid = _text(self.vlans, r, 0)
            info = {k: _text(self.vlans, r, c) for c, k in ((1, "label"), (2, "color"),
                                                            (3, "usage"))
                    if _text(self.vlans, r, c)}
            if vid and info:
                out[vid] = info["label"] if list(info) == ["label"] else info
        return out

    def naming(self):
        """The naming convention on the PA View page, or None when it is not included."""
        if not self.use_naming.isChecked():
            return None
        zones, zone_colors = {}, {}
        for row in range(self.zones.rowCount()):
            code = _text(self.zones, row, 0)
            if not code:
                continue
            zones[code] = _text(self.zones, row, 1) or code
            box = self.zones.cellWidget(row, 2)  # (not yet there while a row is added)
            color = box.currentData() if box else ""
            if color:
                zone_colors[code] = color

        def codes(field):
            return [c.strip() for c in field.text().split(",") if c.strip()]
        return {"name": self.name.text().strip(), "shapes": self._shapes(), "zones": zones,
                "zone_colors": zone_colors, "left": codes(self.left) or ["L"],
                "right": codes(self.right) or ["R"],
                "left_right": self.color.left_right.currentData(),
                "join": self.join.text() or "&"}

    def data(self):
        """The profile as shown, ready for company.clean()."""
        finish_editing(self)
        login_rows = []
        for row in range(self.logins.rowCount()):
            device = _text(self.logins, row, 0)
            if not device:
                continue
            login = {"device": device, "kind": self.logins.cellWidget(row, 1).currentData(),
                     "user": _text(self.logins, row, 2),
                     "password": self.logins.cellWidget(row, 3).text()}
            if login["kind"] == "snmpv3":
                login["priv_password"] = self.logins.cellWidget(row, 4).text()
            login_rows.append(login)
        return {"company_profile": company.FORMAT, "name": self.name.text().strip(),
                "naming": self.naming(),
                "switches": {
                    "read_community": self.read_community.text().strip(),
                    "write_community": self.write_community.text().strip(),
                    "switches": [s.strip() for s in self.switch_list.toPlainText().split()
                                 if s.strip()],
                    "snmp_v3": {"user": self.v3_user.text().strip(),
                                "auth": self.v3_auth.currentData(),
                                "auth_password": self.v3_auth_password.text(),
                                "priv": self.v3_priv.currentData(),
                                "priv_password": self.v3_priv_password.text()},
                    "cli_logins": [{"user": _text(self.cli_logins, r, 0),
                                    "password": self.cli_logins.cellWidget(r, 1).text()}
                                   for r in range(self.cli_logins.rowCount())
                                   if _text(self.cli_logins, r, 0)]},
                "logins": login_rows,
                "powersoft": {"user": self.ps_user.text().strip(),
                              "password": self.ps_password.text()},
                "ccm": {"user": self.ccm_user.text().strip(),
                        "password": self.ccm_password.text()},
                "vlans": self._vlans(),
                "color_code": code_changes(self.color.values()),
                "standards": self._standards(),
                # Parts the Manager has no fields for (the network standards), as loaded.
                **{k: v for k, v in self.kept.items() if k not in KNOWN_PARTS}}

    def load(self, data):
        """Show a profile (company.parse's dict) in the window."""
        self.kept = dict(data)
        naming = data.get("naming") or {}
        self.name.setText(data.get("name") or naming.get("name") or "")
        code = dict(data.get("color_code") or {})
        if naming.get("left_right"):  # one setting for both (the convention's own wins)
            code["left_right"] = naming["left_right"]
        self.color.load(code)
        self.use_naming.setChecked(bool(naming))
        self.shapes.setRowCount(0)
        shapes = naming.get("shapes") or ([{"pattern": naming["pattern"],
                                            "label": naming.get("label", "")}]
                                          if naming.get("pattern") else [])
        for shape in shapes:
            self._add_shape(shape)
        self.zones.setRowCount(0)
        colors = naming.get("zone_colors") or {}
        for code_name, name in (naming.get("zones") or {}).items():
            self._add_zone(code_name, name, colors.get(code_name, ""))
        for code_name in colors:
            if code_name not in (naming.get("zones") or {}):
                self._add_zone(code_name, code_name, colors[code_name])
        self.left.setText(", ".join(naming.get("left") or ["L"]))
        self.right.setText(", ".join(naming.get("right") or ["R"]))
        self.join.setText(naming.get("join") or "&")
        sw = data.get("switches") or {}
        self.read_community.setText(sw.get("read_community") or "")
        self.write_community.setText(sw.get("write_community") or "")
        self.switch_list.setPlainText("\n".join(sw.get("switches") or []))
        v3 = sw.get("snmp_v3") or {}
        self.v3_user.setText(v3.get("user") or "")
        self.v3_auth.setCurrentIndex(max(0, self.v3_auth.findData(v3.get("auth", "SHA"))))
        self.v3_auth_password.setText(v3.get("auth_password") or "")
        self.v3_priv.setCurrentIndex(max(0, self.v3_priv.findData(v3.get("priv", "AES-128"))))
        self.v3_priv_password.setText(v3.get("priv_password") or "")
        self.cli_logins.setRowCount(0)
        for login in sw.get("cli_logins") or []:
            self._add_cli_login(login)
        ps = data.get("powersoft") or {}
        self.ps_user.setText(ps.get("user") or "")
        self.ps_password.setText(ps.get("password") or "")
        cc = data.get("ccm") or {}
        self.ccm_user.setText(cc.get("user") or "")
        self.ccm_password.setText(cc.get("password") or "")
        self.vlans.setRowCount(0)
        for vid, info in sorted((data.get("vlans") or {}).items(),
                                key=lambda kv: int(kv[0]) if str(kv[0]).isdigit() else 0):
            self._add_vlan(vid, info)
        self.logins.setRowCount(0)
        for login in data.get("logins") or []:
            self._add_login(login)
        self.standard_logins.setRowCount(0)
        standard = ((data.get("standards") or {}).get("device_logins") or {}).get("logins")
        for login in standard if isinstance(standard, list) else []:
            if isinstance(login, dict):
                self._add_standard_login(login)
        use = ((data.get("standards") or {}).get("device_logins") or {}).get("use")
        for kind, box in self.standard_use.items():  # (none saved: switches only)
            box.setChecked(kind in use if isinstance(use, list) else kind == "switch")
        self._test()

    def _standards(self):
        """The network standards as loaded, with the standard logins from the table
        (standards.device_logins.logins)."""
        standards = dict(self.kept.get("standards") or {})
        device = dict(standards.get("device_logins") or {})
        device["logins"] = [{"user": _text(self.standard_logins, r, 0),
                             "password": self.standard_logins.cellWidget(r, 1).text()}
                            for r in range(self.standard_logins.rowCount())
                            if _text(self.standard_logins, r, 0)]
        device["use"] = [k for k, box in self.standard_use.items() if box.isChecked()]
        if not device["logins"]:
            device.pop("use")
        if device["logins"] or len(device) > 1:
            standards["device_logins"] = device
        else:
            standards.pop("device_logins", None)
        return standards

    def _pa_from_settings(self):
        """Use This Computer's Settings: the PA View settings of this computer."""
        try:
            code = json.loads(self.settings.value("color_code", "") or "{}") \
                if self.settings is not None else {}
        except ValueError:
            code = {}
        if not code:
            QMessageBox.information(self, "Company Profile Manager",
                                    "This computer has no PA View settings of its own.")
            return
        self.color.load(code)
        self._test()

    def _test(self, *_):
        """Show the profile's contents and problems, and the test name read with it."""
        if not hasattr(self, "test_result") or not hasattr(self, "logins"):
            return  # still building the window
        data = company.clean(self.data())
        problems = company.check(data)
        self.problems.setText("; ".join(problems) if problems else "None.")
        try:
            self.summary.setText(company.summary(company.load(data)) + ".")
        except ValueError:
            self.summary.setText("—")
        name = self.test_name.text().strip()
        naming = data.get("naming")
        if not name:
            self.test_result.setText("Enter an amplifier name.")
            return
        try:
            profile = colorcode.load_profile(naming) if naming else None
        except ValueError as err:
            self.test_result.setText(str(err))
            return
        read = colorcode.amp_label(name, profile)
        if not read:
            self.test_result.setText("No shape fits this name.")
            return
        self.test_result.setText("Label %s · cable %s · side %s · zone %s%s" % (
            read["label"] or "—", "/".join(read["tape"]) or "—", read["side"] or "—",
            read["zone"] or "—", " · spare" if read["spare"] else ""))

    # --- files ----------------------------------------------------------------------------

    def new(self):
        self.path = None
        self.load(company.template())
        self.status.setText("New profile")

    def open_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Open Company Profile", "",
            "Company profile (*.nmprofile *.json);;All files (*)")
        if not path:
            return
        try:
            with open(path, encoding="utf-8") as f:
                text = f.read()
            if profilelock.is_locked(text):
                key = keydialog.ask_key(self, "Open Company Profile")
                if key is None:
                    return
                text = profilelock.unlock(text, key)
            data = company.parse(text)
        except (OSError, ValueError) as err:
            QMessageBox.warning(self, "Open Company Profile", str(err))
            return
        self.path = path
        self.load(data)
        self.status.setText(os.path.basename(path))

    def _ready(self):
        """The profile's JSON text, or None (with a message) if it has problems."""
        data = company.clean(self.data())
        problems = company.check(data)
        problems += ["login %d has a user or password but no device: enter the device's "
                     "name or IP address" % n for n in self._logins_without_device()]
        if problems:
            QMessageBox.warning(self, "Company Profile Manager",
                                "Fix these first:\n\n" + "\n".join(problems))
            return None
        return json.dumps(data, indent=1)

    def _logins_without_device(self):
        """The login rows (numbered from 1) with a user or password but no device."""
        return [row + 1 for row in range(self.logins.rowCount())
                if not _text(self.logins, row, 0) and
                (_text(self.logins, row, 2) or self.logins.cellWidget(row, 3).text())]

    def use_here(self):
        """Use in This App: this profile becomes the one this computer uses (as if saved and
        imported), so its logins and settings apply now."""
        text = self._ready()
        if text is not None:
            self.useProfile.emit(text)
            self.status.setText("In use in this app")

    def save(self):
        """Save the profile as plain JSON (to keep and edit; not for handing out)."""
        text = self._ready()
        if text is None:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Save Company Profile",
                                              "company-profile.json", "JSON (*.json)")
        if path:
            self._write(path, text, "Saved (not locked)")

    def save_locked(self):
        """Save the profile locked with a vendor key: typed twice, or read from a key file."""
        text = self._ready()
        if text is None:
            return
        key = keydialog.ask_key(self, "Save Locked", "Vendor key:", confirm=True)
        if not key:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Save Locked Company Profile",
                                              "company.nmprofile",
                                              "Locked profile (*.nmprofile)")
        if path:
            self._write(path, profilelock.lock(text, key), "Saved, locked. Keep the key: the "
                        "file cannot be opened without it.")

    def _write(self, path, text, message):
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
        except OSError as err:
            QMessageBox.warning(self, "Company Profile Manager", str(err))
            return
        self.path = path
        self.status.setText("%s: %s" % (os.path.basename(path), message))
