"""Settings → General → Company Profile → Show Contents…: what the imported company profile holds,
read only. One tab each for its naming convention, switch settings, VLAN labels and the
company's network standards (the "standards" part of the file: subnet plan, reserved ranges,
QoS, SFP rules and the like), shown as tables whatever they hold. Passwords are never shown.
"""

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QLabel, QTableWidget,
                               QTableWidgetItem, QTabWidget, QVBoxLayout)

from . import tablefit

# Column names for standards stored as rows of values (lists), by section.
HEADERS = {
    "reserved_ranges": ["Name", "First", "Last"],
    "control_computer_nics": ["Use", "Address"],
    "qos": ["Traffic", "DSCP Class", "DSCP", "CoS", "Queue (of 4)", "Queue (of 8)"],
}
HIDDEN = "••••••"


SPELLED = {"qos": "QoS", "sfp": "SFP", "ssid": "SSID", "nics": "NICs", "vlans": "VLANs",
           "vlan": "VLAN", "dscp": "DSCP", "cos": "CoS", "ip": "IP"}


def _title(key):
    """A key as a title: "control_computer_nics" -> "Control Computer NICs"."""
    words = str(key).replace("_", " ").split()
    return " ".join(SPELLED.get(w.lower(), w[:1].upper() + w[1:]) for w in words)


def _text(key, value):
    """A cell's text: a password hidden, lists joined, objects as JSON."""
    if "password" in str(key).lower() and value:
        return HIDDEN
    if value is None:
        return ""
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, (list, tuple)):
        return ("; " if any(isinstance(v, dict) for v in value) else ", ").join(
            _text("", v) for v in value)
    if isinstance(value, dict):
        return ", ".join("%s %s" % (k, _text(k, v)) for k, v in value.items())
    return str(value)


def _table(headers, rows):
    """A read-only table; a "color" column shows its color."""
    table = QTableWidget(len(rows), len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.verticalHeader().hide()
    table.setEditTriggers(QTableWidget.NoEditTriggers)
    for r, row in enumerate(rows):
        for c, (key, value) in enumerate(zip(headers, row)):
            item = QTableWidgetItem(_text(key, value))
            if str(key).lower() == "color" and isinstance(value, str) and \
                    QColor(value).isValid():
                item.setBackground(QColor(value))
                item.setForeground(QColor("#ffffff" if QColor(value).lightness() < 140
                                          else "#000000"))
            table.setItem(r, c, item)
    tablefit.fit(table)
    return table


def section(key, value):
    """A widget for one part of the profile, whatever its shape."""
    if isinstance(value, list) and value and all(isinstance(v, dict) for v in value):
        headers = list(dict.fromkeys(k for v in value for k in v))
        table = _table([_title(h) for h in headers], [[v.get(h) for h in headers] for v in value])
        for c, h in enumerate(headers):  # (a password column, hidden: by its own name)
            if "password" in h.lower():
                for r in range(table.rowCount()):
                    table.setItem(r, c, QTableWidgetItem(HIDDEN if value[r].get(h) else ""))
        return table
    if isinstance(value, list) and value and all(isinstance(v, (list, tuple)) for v in value):
        width = max(len(v) for v in value)
        headers = (HEADERS.get(key) or [])[:width]
        headers += ["" for _ in range(width - len(headers))]
        return _table(headers, [list(v) + [""] * (width - len(v)) for v in value])
    if isinstance(value, dict):
        rows = []
        for k, v in value.items():
            if isinstance(v, list) and v and all(isinstance(x, dict) for x in v):
                rows += [["%s %d" % (k, n), x] for n, x in enumerate(v, 1)]
            else:
                rows.append([k, v])
        return _table(["Item", "Value"], rows)
    label = QLabel(_text(key, value))
    label.setWordWrap(True)
    label.setAlignment(Qt.AlignTop | Qt.AlignLeft)
    return label


def tabs_for(data):
    """[(title, value key, value)] for a company profile's parsed JSON (company.parse)."""
    out = []
    naming = data.get("naming") or {}
    if naming:
        out.append(("Amp Names", "shapes", [
            {"Pattern": s.get("pattern"), "Label": s.get("label"), "Cable Tape": s.get("tape"),
             "Spare": s.get("spare"), "Description": s.get("about")}
            for s in naming.get("shapes") or []]))
        zones = naming.get("zones") or {}
        colors = naming.get("zone_colors") or {}
        if zones or colors:
            codes = dict.fromkeys(list(zones) + list(colors))
            out.append(("Amp Zones", "zones", [
                {"Code": z, "Name": zones.get(z, ""), "Secondary Color": colors.get(z, "")}
                for z in codes]))
    switches = dict(data.get("switches") or {})
    v3 = switches.pop("snmp_v3", None) or {}
    for k, v in v3.items():
        switches["SNMPv3 " + k] = v
    if data.get("powersoft"):
        switches.update({"Powersoft " + k: v for k, v in data["powersoft"].items()})
    if data.get("ccm"):
        switches.update({"Clear-Com CCM " + k: v for k, v in data["ccm"].items()})
    for key in list(switches):  # (passwords are never shown)
        if "password" in str(key).lower() and switches[key]:
            switches[key] = HIDDEN
    if isinstance(switches.get("cli_logins"), list):
        switches["cli_logins"] = [dict(x, password=HIDDEN if x.get("password") else "")
                                  if isinstance(x, dict) else x for x in switches["cli_logins"]]
    if switches:
        out.append(("Switches", "switches", switches))
    if data.get("logins"):
        from .. import logins as logins_module
        out.append(("Logins", "logins", [
            {"Device": x.get("device"),
             "Kind": logins_module.KINDS.get(x.get("kind"), (x.get("kind"),))[0],
             "User": x.get("user"), "Password": HIDDEN if x.get("password") else ""}
            for x in data["logins"] if isinstance(x, dict)]))
    vlans = (data.get("standards") or {}).get("vlans") or [
        {"vlan": int(k), "label": v} for k, v in (data.get("vlans") or {}).items()]
    if vlans:
        out.append(("VLANs", "vlans", vlans))
    standard = ((data.get("standards") or {}).get("device_logins") or {}).get("logins")
    if isinstance(standard, list) and standard:
        out.append(("Standard Logins", "standard_logins", [
            {"User": x.get("user"), "Password": HIDDEN if x.get("password") else ""}
            for x in standard if isinstance(x, dict)]))
    for key, value in (data.get("standards") or {}).items():
        if key not in ("vlans", "device_logins") and value:
            out.append((_title(key), key, value))
    return out


class ProfileContents(QDialog):
    """The window: one tab per part of the profile."""

    def __init__(self, data, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Company Profile: %s" % (data.get("name") or "Imported"))
        self.resize(820, 560)
        box = QVBoxLayout(self)
        if data.get("about"):
            note = QLabel(data["about"])
            note.setObjectName("emptyDetail")
            box.addWidget(note)
        self.tabs = QTabWidget()
        for title, key, value in tabs_for(data):
            self.tabs.addTab(section(key, value), title)
        box.addWidget(self.tabs, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.reject)
        box.addWidget(buttons)
