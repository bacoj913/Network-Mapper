"""The Company Profile Builder: a window for writing a company profile (company.py) and saving it,
plain or locked with a vendor key (profilelock.py).

    Company   the profile's name, and what it carries
    Naming    the amplifier naming convention: name shapes, zones, side codes, with a test
    Switches  SNMP communities, the SNMPv3 user and switches to read
    Logins    the default Powersoft login and logins for particular devices
    PA Mode   the company's PA Mode settings, taken from this computer or a file

Opened from File → Company Profile Builder…, or on its own:
python -m dante_mapper.profilebuilder
"""

import json
import os

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFileDialog, QFormLayout, QHBoxLayout,
                               QHeaderView, QLabel, QLineEdit, QMainWindow,
                               QMessageBox, QPlainTextEdit, QPushButton, QScrollArea,
                               QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget)

from .. import colorcode, company, logins as logins_module, profilelock, usm
from . import keydialog
from .settingsdialog import _combo, _heading, _note

SHAPE_COLUMNS = ("About", "Pattern", "Label", "Cable colors", "Spare")
ZONE_COLUMNS = ("Code", "Name", "Added color")
LOGIN_COLUMNS = ("Device", "Kind", "User", "Password", "Privacy")
# The parts of a company profile that the builder's tabs show; any other part (the network
# standards) is kept as it was loaded.
KNOWN_PARTS = ("company_profile", "name", "naming", "switches", "logins", "powersoft", "vlans",
               "color_code")
LEFT_RIGHT = (("audience", "House left / right (L = stage right)"),
              ("stage", "Stage left / right (L = stage left)"))
COLORS = [""] + [c for c in colorcode.PALETTE]


def _password(text=""):
    field = QLineEdit(text or "")
    field.setEchoMode(QLineEdit.Password)
    return field


def _table(columns, height=160):
    table = QTableWidget(0, len(columns))
    table.setHorizontalHeaderLabels(list(columns))
    table.verticalHeader().hide()
    table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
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


def _page(tabs, title):
    """A scrolling tab with a form on it."""
    body = QWidget()
    form = QFormLayout(body)
    form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setWidget(body)
    tabs.addTab(scroll, title)
    return form


class BuilderWindow(QMainWindow):
    """The builder. `settings`: the application's QSettings, for its PA Mode settings."""

    def __init__(self, settings=None, parent=None):
        super().__init__(parent)
        self.settings = settings
        self.path = None
        self.color_code = {}
        self.setWindowTitle("Company Profile Builder")
        self.resize(820, 680)
        tabs = QTabWidget()
        self._company(_page(tabs, "Company"))
        self._naming(_page(tabs, "Naming"))
        self._switches(_page(tabs, "Switches"))
        self._logins(_page(tabs, "Logins"))
        self._pa_mode(_page(tabs, "PA Mode"))
        self.tabs = tabs
        central = QWidget()
        box = QVBoxLayout(central)
        box.addWidget(tabs, 1)
        bottom = _buttons(("New", self.new), ("Open…", self.open_file), ("Save…", self.save),
                          ("Save Locked…", self.save_locked))
        self.status = QLabel("")
        self.status.setObjectName("emptyDetail")
        bottom.addWidget(self.status)
        box.addLayout(bottom)
        self.setCentralWidget(central)
        self.load(company.template())

    # --- pages ----------------------------------------------------------------------------

    def _company(self, form):
        self.name = QLineEdit()
        self.name.setPlaceholderText("Company name")
        form.addRow("Name", self.name)
        form.addRow("", _note("A company profile holds the naming convention, switch logins and "
                              "defaults for Network Mapper. Each user's own settings come "
                              "first. Save Locked… encrypts the file with a vendor key "
                              "(AES-256-GCM); the file then opens only with that key."))
        self.summary = _note("")
        form.addRow("Contains", self.summary)
        self.problems = _note("")
        form.addRow("Problems", self.problems)

    def _naming(self, form):
        self.use_naming = QCheckBox("Include a naming convention")
        form.addRow("Naming", self.use_naming)
        form.addRow(_heading("Name Shapes"))
        form.addRow("", _note("Tried in order; the first that fits is used. Pattern: a regular "
                              "expression with the named parts zone, side, cable and boxes. "
                              "Label: for example {tape} {boxes}. Cable colors: for a shape "
                              "with no cable number, for example brown, red."))
        self.shapes = _table(SHAPE_COLUMNS)
        self.shapes.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeToContents)
        form.addRow(self.shapes)
        form.addRow(_buttons(("Add Shape", lambda: self._add_shape({})),
                             ("Remove", lambda: self._remove(self.shapes)),
                             ("Move Up", lambda: self._move(self.shapes, -1)),
                             ("Move Down", lambda: self._move(self.shapes, 1))))
        form.addRow(_heading("Zones"))
        self.zones = _table(ZONE_COLUMNS, 120)
        form.addRow(self.zones)
        form.addRow(_buttons(("Add Zone", lambda: self._add_zone("", "", "")),
                             ("Remove", lambda: self._remove(self.zones))))
        form.addRow(_heading("Sides"))
        self.left = QLineEdit()
        self.left.setToolTip("Codes for left, separated by commas")
        self.right = QLineEdit()
        self.right.setToolTip("Codes for right, separated by commas")
        form.addRow("Left codes", self.left)
        form.addRow("Right codes", self.right)
        self.left_right = _combo(LEFT_RIGHT, "audience")
        form.addRow("L / R in names", self.left_right)
        self.join = QLineEdit()
        self.join.setMaximumWidth(60)
        self.join.setToolTip("Put between box numbers: with &, 3-4 is written 3&4")
        form.addRow("Box join", self.join)
        form.addRow(_heading("Test"))
        self.test_name = QLineEdit()
        self.test_name.setPlaceholderText("Amplifier name")
        form.addRow("Name", self.test_name)
        self.test_result = _note("")
        form.addRow("Result", self.test_result)
        self.test_name.textChanged.connect(self._test)
        self.shapes.itemChanged.connect(self._test)
        self.zones.itemChanged.connect(self._test)
        for field in (self.left, self.right, self.join):
            field.textChanged.connect(self._test)
        self.left_right.currentIndexChanged.connect(self._test)
        self.use_naming.toggled.connect(self._test)

    def _switches(self, form):
        self.read_community = QLineEdit()
        self.read_community.setPlaceholderText("Not set")
        form.addRow("Read community", self.read_community)
        self.write_community = QLineEdit()
        self.write_community.setPlaceholderText("Not set")
        self.write_community.setToolTip("For cable tests (Beta)")
        form.addRow("Write community", self.write_community)
        self.switch_list = QPlainTextEdit()
        self.switch_list.setPlaceholderText("One per line: 192.168.10.2 or "
                                            "192.168.10.2@community")
        self.switch_list.setFixedHeight(80)
        form.addRow("Additional switches", self.switch_list)
        form.addRow(_heading("SNMPv3"))
        self.v3_user = QLineEdit()
        self.v3_user.setPlaceholderText("Not used")
        form.addRow("User", self.v3_user)
        self.v3_auth = _combo([(k, k) for k in usm.AUTH] + [(None, "None")], "SHA")
        form.addRow("Authentication", self.v3_auth)
        self.v3_auth_password = _password()
        form.addRow("Auth password", self.v3_auth_password)
        self.v3_priv = _combo([(k, k) for k in usm.PRIV] + [(None, "None")], "AES-128")
        form.addRow("Privacy", self.v3_priv)
        self.v3_priv_password = _password()
        self.v3_priv_password.setPlaceholderText("Same as auth password")
        form.addRow("Privacy password", self.v3_priv_password)
        form.addRow("", _note("Used when the user has not set their own in Settings → "
                              "Switches. Per-switch users: the Logins tab."))
        form.addRow(_heading("SSH / Telnet"))
        self.cli_logins = _table(("User", "Password"), 110)
        form.addRow(self.cli_logins)
        form.addRow(_buttons(("Add Login", lambda: self._add_cli_login({})),
                             ("Remove", lambda: self._remove(self.cli_logins))))
        form.addRow("", _note("Logins for switches that do not answer SNMP, tried in order "
                              "after the user's own. The factory login (admin, no password) "
                              "is tried last."))
        form.addRow(_heading("VLANs"))
        self.vlans = _table(("VLAN", "Label"), 120)
        form.addRow(self.vlans)
        form.addRow(_buttons(("Add VLAN", lambda: self._add_vlan("", "")),
                             ("Remove", lambda: self._remove(self.vlans))))
        form.addRow("", _note("Labels for VLAN numbers, shown wherever a VLAN is. Each user's "
                              "own labels come first."))

    def _logins(self, form):
        self.ps_user = QLineEdit()
        self.ps_user.setPlaceholderText("Not set")
        self.ps_password = _password()
        form.addRow("Powersoft user", self.ps_user)
        form.addRow("Powersoft password", self.ps_password)
        form.addRow(_heading("Per-Device Logins"))
        self.logins = _table(LOGIN_COLUMNS)
        self.logins.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        form.addRow(self.logins)
        form.addRow(_buttons(("Add Login", lambda: self._add_login({})),
                             ("Remove", lambda: self._remove(self.logins))))
        form.addRow("", _note("Device: a name or IP address. Switch (SNMPv2c): user is the "
                              "read community, password the write community. Switch "
                              "(SNMPv3): user, auth password and privacy password, with the "
                              "protocols on the Switches tab."))

    def _pa_mode(self, form):
        self.pa_summary = _note("")
        form.addRow("PA Mode", self.pa_summary)
        form.addRow("", _buttons(("Use This Computer's", self._pa_from_settings),
                                 ("Import Color Code…", self._pa_from_file),
                                 ("Clear", lambda: self._set_pa({}))))
        form.addRow("", _note("The company's colors, zones and PA Mode options. Each "
                              "user's own PA Mode settings come first."))

    # --- table rows -----------------------------------------------------------------------

    def _add_shape(self, shape):
        row = self.shapes.rowCount()
        self.shapes.insertRow(row)
        tape = shape.get("tape")
        for column, value in enumerate((shape.get("about"), shape.get("pattern"),
                                        shape.get("label"),
                                        ", ".join(tape) if tape else "")):
            self.shapes.setItem(row, column, QTableWidgetItem(value or ""))
        spare = QTableWidgetItem("")
        spare.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable | Qt.ItemIsSelectable)
        spare.setCheckState(Qt.Checked if shape.get("spare") else Qt.Unchecked)
        self.shapes.setItem(row, 4, spare)

    def _add_zone(self, code, name, color):
        row = self.zones.rowCount()
        self.zones.insertRow(row)
        self.zones.setItem(row, 0, QTableWidgetItem(code))
        self.zones.setItem(row, 1, QTableWidgetItem(name))
        box = QComboBox()
        for c in COLORS:
            box.addItem(c or "None", c)
        box.setCurrentIndex(max(0, box.findData(colorcode.canonical(color or ""))))
        box.currentIndexChanged.connect(self._test)
        self.zones.setCellWidget(row, 2, box)

    def _add_vlan(self, vid, label):
        """A VLAN row. A VLAN with a color or usage note keeps them (they are edited in the
        file), with its label in the table."""
        row = self.vlans.rowCount()
        self.vlans.insertRow(row)
        extra = dict(label) if isinstance(label, dict) else {}
        number = QTableWidgetItem(str(vid))
        number.setData(Qt.UserRole, extra)
        self.vlans.setItem(row, 0, number)
        self.vlans.setItem(row, 1, QTableWidgetItem(extra.get("label", "") if extra else
                                                    label or ""))

    def _add_cli_login(self, login):
        row = self.cli_logins.rowCount()
        self.cli_logins.insertRow(row)
        self.cli_logins.setItem(row, 0, QTableWidgetItem(login.get("user") or ""))
        password = _password(login.get("password"))
        password.setFrame(False)
        self.cli_logins.setCellWidget(row, 1, password)

    def _vlans(self):
        """The VLAN table: {number: label}, or the VLAN's object when it has more than one."""
        out = {}
        for r in range(self.vlans.rowCount()):
            vid, label = _text(self.vlans, r, 0), _text(self.vlans, r, 1)
            if not vid or not label:
                continue
            extra = {k: v for k, v in (self.vlans.item(r, 0).data(Qt.UserRole) or {}).items()
                     if k != "label" and v}
            out[vid] = dict(extra, label=label) if extra else label
        return out

    def _add_login(self, login):
        row = self.logins.rowCount()
        self.logins.insertRow(row)
        self.logins.setItem(row, 0, QTableWidgetItem(login.get("device") or ""))
        kind = QComboBox()
        for key, (text, _, _) in logins_module.KINDS.items():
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
        """Move the selected name shape up or down (the order is the order tried)."""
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
            shape = {"about": _text(self.shapes, row, 0), "pattern": _text(self.shapes, row, 1),
                     "label": _text(self.shapes, row, 2)}
            tape = [c.strip() for c in _text(self.shapes, row, 3).split(",") if c.strip()]
            if tape:
                shape["tape"] = tape
            if self.shapes.item(row, 4) and self.shapes.item(row, 4).checkState() == Qt.Checked:
                shape["spare"] = True
            if shape["pattern"]:
                out.append({k: v for k, v in shape.items() if v not in ("", None)})
        return out

    def naming(self):
        """The naming convention on the Naming tab, or None when it is not included."""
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
                "left_right": self.left_right.currentData(),
                "join": self.join.text() or "&"}

    def data(self):
        """The profile as shown, ready for company.clean()."""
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
                "vlans": self._vlans(),
                "color_code": self.color_code,
                # Parts the builder has no fields for (the network standards), as loaded.
                **{k: v for k, v in self.kept.items() if k not in KNOWN_PARTS}}

    def load(self, data):
        """Show a profile (company.parse's dict) in the window."""
        self.kept = dict(data)
        naming = data.get("naming") or {}
        self.name.setText(data.get("name") or naming.get("name") or "")
        self.use_naming.setChecked(bool(naming))
        self.shapes.setRowCount(0)
        shapes = naming.get("shapes") or ([{"pattern": naming["pattern"],
                                            "label": naming.get("label", "")}]
                                          if naming.get("pattern") else [])
        for shape in shapes:
            self._add_shape(shape)
        self.zones.setRowCount(0)
        colors = naming.get("zone_colors") or {}
        for code, name in (naming.get("zones") or {}).items():
            self._add_zone(code, name, colors.get(code, ""))
        for code in colors:
            if code not in (naming.get("zones") or {}):
                self._add_zone(code, code, colors[code])
        self.left.setText(", ".join(naming.get("left") or ["L"]))
        self.right.setText(", ".join(naming.get("right") or ["R"]))
        self.left_right.setCurrentIndex(max(0, self.left_right.findData(
            naming.get("left_right") or "audience")))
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
        self.vlans.setRowCount(0)
        for vid, label in sorted((data.get("vlans") or {}).items(),
                                 key=lambda kv: int(kv[0]) if str(kv[0]).isdigit() else 0):
            self._add_vlan(vid, label)
        self.logins.setRowCount(0)
        for login in data.get("logins") or []:
            self._add_login(login)
        self._set_pa(dict(data.get("color_code") or {}))
        self._test()

    def _set_pa(self, code):
        self.color_code = code
        if not code:
            self.pa_summary.setText("Not included.")
        else:
            self.pa_summary.setText("Included: %s." % ", ".join(sorted(code)))
        self._test()

    def _pa_from_settings(self):
        """The PA Mode settings of this computer (Settings → PA Mode)."""
        try:
            code = json.loads(self.settings.value("color_code", "") or "{}") \
                if self.settings is not None else {}
        except ValueError:
            code = {}
        if not code:
            QMessageBox.information(self, "Company Profile Builder",
                                    "This computer has no PA Mode settings of its own.")
            return
        self._set_pa(code)

    def _pa_from_file(self):
        """A color code exported from Settings → PA Mode → Export…."""
        path, _ = QFileDialog.getOpenFileName(self, "Import Color Code", "",
                                              "Color code (*.json);;All files (*)")
        if not path:
            return
        try:
            with open(path, encoding="utf-8") as f:
                code = json.load(f)
            if not isinstance(code, dict):
                raise ValueError("not a color code")
        except (OSError, ValueError) as err:
            QMessageBox.warning(self, "Import Color Code", str(err))
            return
        self._set_pa(code)

    def _test(self, *_):
        """Show the profile's contents and problems, and the test name read with it."""
        if not hasattr(self, "pa_summary"):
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
        if problems:
            QMessageBox.warning(self, "Company Profile Builder",
                                "Fix these first:\n\n" + "\n".join(problems))
            return None
        return json.dumps(data, indent=1)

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
            QMessageBox.warning(self, "Company Profile Builder", str(err))
            return
        self.path = path
        self.status.setText("%s: %s" % (os.path.basename(path), message))
