"""Clear-Com stations in Config, laid out like the station's own web pages: a list on the left
(roles, channels, ports) and the selected one beside it. Roles show their keys as a grid of
key buttons, numbered as the station numbers them (1 to 8 on an LQ client, A to D and Reply
on a beltpack), and the selected key's settings under them.

The content comes from pure functions (role_view, channel_views, port_views), tested without
a window; ListDetail draws any of them."""

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QButtonGroup, QGridLayout, QHBoxLayout, QHeaderView, QLabel,
                               QToolButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout,
                               QWidget)

from .. import comms, intercomedit
from . import theme

BELTPACK_KEYS = "ABCD"
ROW_H = 22
LIST_W = 240


# --- what each page shows ------------------------------------------------------------------

def is_beltpack(role):
    """Whether a role is for a beltpack (its keys are A to D and Reply)."""
    kind = str(role.get("type") or "").upper()
    return "BP" in kind or "BELTPACK" in kind


# Key option names and values in words (CCM's own words on the left).
OPTION_NAMES = {"Talk Btn Mode": "Talk Button", "Activation State": "Activation",
                "In Use Tally": "In-Use Tally", "Secondary Talk Action": "Secondary Talk"}
VALUE_WORDS = {"talkforcelisten": "Talk, force listen", "talklisten": "Talk and listen",
               "listen": "Listen", "talk": "Talk", "latching": "Latching",
               "nonlatching": "Non-latching", "disabled": "Off", "unassigned": "Not set",
               "toggle": "Toggle"}


def _option(name, value):
    """A key option as shown: "Is Auto Listen" -> "Auto Listen"; a priority of -1 (or none)
    -> "Not set"; "Talk Btn Mode: latching" -> "Talk Button: Latching"."""
    if name.startswith("Is "):
        name = name[3:]
    name = OPTION_NAMES.get(name, name)
    if name == "Priority" and str(value) in ("-1", "", "None"):
        value = "Not set"
    if name == "Interlock Group" and str(value) == "0":
        value = "None"
    value = VALUE_WORDS.get(str(value).lower(), value)
    return name, value


def key_options(key):
    """A key's settings as [(name, value)]: its options in words, the listen volume range as
    a percentage ("1% to 100%", from the station's 0 to 15000)."""
    opts = dict(key.get("options") or [])
    out = []
    low, high = opts.pop("Min Volume", None), opts.pop("Max Volume", None)
    for name, value in key.get("options") or []:
        if name in ("Min Volume", "Max Volume"):
            continue
        if name in ("Minimum Volume", "Maximum Volume"):  # (Arcadia: one row for both)
            if name == "Minimum Volume":
                out.append(("Volume Range", "%s to %s" % (
                    value, opts.get("Maximum Volume", "?"))))
            continue
        out.append(_option(name, value))
    if low is not None and high is not None:
        try:
            levels = (round(int(low) / 150), round(int(high) / 150))
            out.append(("Listen Level", "%d%% to %d%%" % levels))
        except (TypeError, ValueError):
            out.append(("Listen Level", "%s to %s" % (low, high)))
    return out


def role_view(role, info):
    """A role as the Roles page shows it: {"title", "subtitle", "in_use", "keys": [{"label",
    "name", "options"}], "settings": [(name, value)]}. A beltpack role has keys A to D and
    Reply, unassigned ones included; another role its keys, numbered from 1."""
    holders = comms.role_holders(info, role.get("label"))
    keys = list(role.get("keys") or [])
    out = []
    if is_beltpack(role):
        by_index = {k.get("key"): k for k in keys if not k.get("reply")}
        first = 0 if 0 in by_index else 1
        for i, letter in enumerate(BELTPACK_KEYS):
            k = by_index.get(first + i)
            out.append({"label": letter, "name": _channels(k) if k else "Unassigned",
                        "options": key_options(k) if k else [],
                        "edit": "%s Key %s" % (role.get("label") or role.get("id"), letter)
                        if k else None})
        reply = next((k for k in keys if k.get("reply")), None)
        out.append({"label": "Reply", "name": "Reply",
                    "options": key_options(reply) if reply else []})
    else:
        first = 1 if any(k.get("key") == 0 for k in keys) else 0
        for i, k in enumerate(keys):
            label = "Reply" if k.get("reply") else \
                str((k.get("key") or 0) + first) if k.get("key") is not None else "?"
            out.append({"label": label, "name": "Reply" if k.get("reply") else _channels(k),
                        "options": key_options(k),
                        "edit": None if k.get("reply") else "%s Key %s" % (
                            role.get("label") or role.get("id"),
                            intercomedit.key_name(role, k, i))})
    kind = role.get("type") or ""
    count = sum(1 for k in out if k["label"] != "Reply")
    return {"title": role.get("label") or "", "in_use": bool(holders),
            "kind": "%s  ·  %d key%s" % (kind or "Role", count, "" if count == 1 else "s"),
            "use": ("In use by " + ", ".join(holders)) if holders else "This role is unused.",
            "subtitle": "  ·  ".join(x for x in (
                kind, ("in use by " + ", ".join(holders)) if holders else "not in use") if x),
            "keys": out, "settings": [_option(n, v) for n, v in role.get("settings") or []]}


def _channels(key):
    return ", ".join(key.get("channel_names") or [str(c) for c in key.get("channels") or []]) \
        or "Unassigned"


def channel_views(info):
    """Each channel as the Channels page shows it: [{"title", "subtitle", "note", "roles":
    [(role, "Key 1 · type · in use")], "ports": [port label], "members": [...]}]."""
    out = []
    for c in info.get("channels") or []:
        name = c.get("label") or str(c.get("id"))
        roles = []
        for r in info.get("roles") or []:
            view = role_view(r, info)
            for raw, key in zip(_key_order(r), view["keys"]):
                if raw and name in (raw.get("channel_names") or []):
                    roles.append((r.get("label") or "", "  ·  ".join(x for x in (
                        "Key %s" % key["label"], r.get("type") or "",
                        "in use" if view["in_use"] else "not in use") if x)))
        ports = [p.get("label") or "" for p in info.get("ports") or []
                 if name in (p.get("channels") or [])]
        talking = c.get("talking") or []
        state = ("calling" if c.get("calling") else "") or \
            ("%s talking" % ", ".join(talking) if talking else "no one talking")
        out.append({"title": name, "subtitle": "  ·  ".join(
            x for x in ((c.get("type") or "").title(), state) if x),
            "note": "%d role%s" % (len(roles), "" if len(roles) == 1 else "s") if roles else "",
            "talking": bool(talking), "talkers": len(talking), "roles": roles,
            "ports": ports,
            "members": list(c.get("members") or [])})
    return out


def _key_order(role):
    """A role's raw keys in the order role_view lists them (None for an unassigned one)."""
    keys = list(role.get("keys") or [])
    if not is_beltpack(role):
        return keys
    by_index = {k.get("key"): k for k in keys if not k.get("reply")}
    first = 0 if 0 in by_index else 1
    return [by_index.get(first + i) for i in range(len(BELTPACK_KEYS))] + \
        [next((k for k in keys if k.get("reply")), None)]


def port_views(info):
    """Each port as the Ports page shows it, grouped by type ("2W", "4W", ..., then GPIO):
    [(group, [{"title", "note", "mark", "subtitle", "rows": [(name, value, mark)]}])]."""
    groups = {}
    for p in info.get("ports") or []:
        kind = p.get("type") or "Other"
        online = p.get("online")
        rows = [("Type", _port_type(kind), None),
                ("State", "" if online is None else "Online" if online else "Offline",
                 None if online is not False else "bad"),
                ("Channels", ", ".join(p.get("channels") or []) or "None", None)]
        if p.get("nulling"):
            rows.append(("Nulling", p["nulling"],
                         "bad" if p["nulling"] in ("Failed", "Not nulled") else None))
        settings = [(n, v, None) for n, v in p.get("settings") or []]
        rows += settings
        groups.setdefault(kind, []).append({
            "title": p.get("label") or "", "subtitle": _port_type(kind),
            "note": "Offline" if online is False else ", ".join(p.get("channels") or []),
            "mark": "bad" if online is False else None, "rows": rows,
            "summary": "  ·  ".join(_short(n, v) for n, v, _ in settings)})
    for g in info.get("gpio") or []:
        on = g.get("on")
        groups.setdefault("GPIO", []).append({
            "title": g.get("label") or "", "subtitle": g.get("kind") or "",
            "note": "" if on is None else "On" if on else "Off", "mark": None,
            "rows": [("Kind", g.get("kind") or "", None),
                     ("State", "" if on is None else "On" if on else "Off", None)]})
    return list(groups.items())


def _short(name, value):
    """A port setting in the Ports table: "In 0 dB", "VOX Fixed, -40 dB, 500 ms"."""
    short = {"Input Gain": "In", "Output Gain": "Out", "Silence Suppression": "Silence supp.",
             "Network Quality": "Net"}.get(name, name)
    return "%s %s" % (short, value)


def _port_type(kind):
    return {"2W": "2-wire", "4W": "4-wire", "SA": "Stage announce", "PGM": "Program",
            "DANTE": "Dante", "AES67": "AES67", "IVC": "I.V. Direct",
            "HLI": "HelixNet"}.get(str(kind).upper(), str(kind))


# --- the widgets -------------------------------------------------------------------------------

def _colors():
    return theme.colors(theme.is_dark())


def heading(text):
    """A section heading, as in the Details panel: capitals, muted."""
    label = QLabel(text.upper())
    label.setStyleSheet("color: %s; font-weight: 600;" % _colors()["muted"].name())
    label.setContentsMargins(0, 10, 0, 2)
    return label


def form(rows):
    """Label / value rows, as in the Details panel. rows: [(name, value[, mark])]."""
    marks = {"bad": theme.STATUS["error"], "warn": theme.STATUS["warning"]}
    w = QWidget()
    grid = QGridLayout(w)
    grid.setContentsMargins(0, 0, 0, 0)
    grid.setHorizontalSpacing(14)
    grid.setVerticalSpacing(3)
    for r, row in enumerate(rows):
        name, value = row[0], row[1]
        mark = row[2] if len(row) > 2 else None
        key = QLabel(name)
        key.setMinimumWidth(130)
        key.setTextInteractionFlags(Qt.TextSelectableByMouse)
        if isinstance(value, QWidget):  # (a value being changed: intercom editing)
            grid.addWidget(key, r, 0, Qt.AlignVCenter)
            grid.addWidget(value, r, 1, Qt.AlignVCenter)
            continue
        val = QLabel(str(value))
        val.setWordWrap(True)
        if mark in marks:
            val.setStyleSheet("color: %s;" % marks[mark])
        val.setTextInteractionFlags(Qt.TextSelectableByMouse)
        grid.addWidget(key, r, 0, Qt.AlignTop)
        grid.addWidget(val, r, 1, Qt.AlignTop)
    grid.setColumnStretch(1, 1)
    return w


def title_block(title, subtitle):
    box = QWidget()
    v = QVBoxLayout(box)
    v.setContentsMargins(0, 0, 0, 0)
    v.setSpacing(1)
    t = QLabel(title)
    font = t.font()
    font.setBold(True)
    font.setPointSizeF(font.pointSizeF() * 1.15)
    t.setFont(font)
    t.setTextInteractionFlags(Qt.TextSelectableByMouse)
    v.addWidget(t)
    if subtitle:
        s = QLabel(subtitle)
        s.setStyleSheet("color: %s;" % _colors()["muted"].name())
        s.setTextInteractionFlags(Qt.TextSelectableByMouse)
        v.addWidget(s)
    return box


class KeyGrid(QWidget):
    """A role's keys in a row, as the station's Roles page has them: each key's name ("A",
    "1", "Reply") over a box with its channel; the checked one's settings are shown by the
    page. Emits `chosen(index)`."""

    chosen = Signal(int)

    def __init__(self, keys, current=0):
        super().__init__()
        c = {k: v.name() for k, v in _colors().items()}
        grid = QGridLayout(self)
        grid.setContentsMargins(0, 2, 0, 0)
        grid.setHorizontalSpacing(6)
        grid.setVerticalSpacing(2)
        self.group = QButtonGroup(self)
        per_row = 8
        for i, key in enumerate(keys):
            r, col = 2 * (i // per_row), i % per_row
            name = QLabel(key["label"])
            name.setStyleSheet("color: %s; font-weight: 600;" % c["muted"])
            grid.addWidget(name, r, col)
            b = QToolButton()
            b.setCheckable(True)
            b.setChecked(i == current)
            b.setText(key["name"])
            b.setToolTip("%s: %s" % (key["label"], key["name"]))
            b.setFixedSize(132, 26)
            b.setFocusPolicy(Qt.NoFocus)
            b.setStyleSheet(theme.corners(
                "QToolButton { border: 1px solid %s; border-radius: 4px; background: %s;"
                " color: %s; text-align: left; padding-left: 6px; }"
                "QToolButton:hover { background: %s; }"
                "QToolButton:checked { background: %s; color: %s; border-color: %s; }"
                % (c["border"], c["panel"], c["muted"] if key["name"] == "Unassigned"
                   else c["text"], c["row_hover"], c["accent"], c["accent_text"],
                   c["accent"])))
            self.group.addButton(b, i)
            grid.addWidget(b, r + 1, col)
        grid.setColumnStretch(per_row, 1)
        self.group.idClicked.connect(self.chosen)


def _tree(columns):
    """A list with column headings (or none), rows 22 px, as tall as its rows."""
    c = {k: v.name() for k, v in _colors().items()}
    tree = QTreeWidget()
    tree.setColumnCount(max(len(columns), 1))
    tree.setHeaderHidden(len(columns) < 2)
    if len(columns) > 1:
        tree.setHeaderLabels(columns)
    tree.setRootIsDecorated(False)
    tree.setIndentation(0)
    tree.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    tree.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    tree.setStyleSheet("QTreeWidget { background: %s; border: none; }"
                       "QTreeWidget::item { height: %dpx; padding-left: 6px; }"
                       % (c["base"], ROW_H))
    header = tree.header()
    header.setStretchLastSection(False)
    header.setSectionResizeMode(0, QHeaderView.Stretch)
    for i in range(1, tree.columnCount()):
        header.setSectionResizeMode(i, QHeaderView.ResizeToContents)
    return tree


def _group_row(tree, title, columns):
    c = {k: v.name() for k, v in _colors().items()}
    g = QTreeWidgetItem([title] + [""] * (max(len(columns), 1) - 1))
    g.setFlags(Qt.NoItemFlags)
    font = g.font(0)
    font.setBold(True)
    for i in range(tree.columnCount()):
        g.setBackground(i, QColor(c["alt"]))
        g.setForeground(i, QColor(c["muted"]))
        g.setFont(i, font)
    tree.addTopLevelItem(g)


def _fit_height(tree, rows):
    """As tall as its rows: the list does not scroll, the page does."""
    head = 0 if tree.isHeaderHidden() else tree.header().sizeHint().height()
    row = max(tree.sizeHintForRow(0), ROW_H) if rows else ROW_H
    tree.setFixedHeight(head + max(rows, 1) * row + 2 * tree.frameWidth() + 2)


class ListDetail(QWidget):
    """Panels side by side, as on the station's own pages: a list (in groups, with column
    headings when `columns` has more than one), the selected entry's detail, and optionally
    another panel at the right (`side`). groups: [(heading, [(cells, mark, detail():
    QWidget)])], cells the row's texts (the first its name), mark for the last cell. The
    lists are as tall as their rows (the page scrolls, not the lists)."""

    selectedChanged = Signal(str)

    def __init__(self, groups, selected=None, empty="Nothing to show", columns=(),
                 width=LIST_W, side=None):
        super().__init__()
        c = {k: v.name() for k, v in _colors().items()}
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 4, 0, 0)
        row.setSpacing(16)
        self.tree = _tree(columns)
        self.tree.setFixedWidth(width)
        self.details = {}
        first = None
        marks = {"bad": theme.STATUS["error"], "warn": theme.STATUS["warning"]}
        count = 0
        for title, entries in groups:
            if title:
                _group_row(self.tree, title, columns)
                count += 1
            for cells, mark, detail in entries:
                cells = [str(x or "") for x in cells]
                cells += [""] * (self.tree.columnCount() - len(cells))
                item = QTreeWidgetItem(cells)
                name = cells[0]
                item.setData(0, Qt.UserRole, name)
                item.setToolTip(0, name)
                for i in range(1, self.tree.columnCount()):
                    item.setForeground(i, QColor(c["muted"] if len(columns) < 2 else
                                                 c["text"]))
                if mark in marks:
                    item.setForeground(self.tree.columnCount() - 1, QColor(marks[mark]))
                elif mark == "changed":  # (a change not yet sent: intercom editing)
                    item.setText(0, name + "  ●")
                    item.setForeground(0, QColor(c["accent"]))
                    item.setToolTip(0, "%s: changed, not yet sent" % name)
                self.tree.addTopLevelItem(item)
                self.details[name] = detail
                count += 1
                if first is None or name == selected:
                    first = item
        _fit_height(self.tree, count)
        row.addWidget(self.tree, 0, Qt.AlignTop)
        self.pane = QVBoxLayout()
        self.pane.setContentsMargins(0, 0, 0, 0)
        row.addLayout(self.pane, 1)
        if side is not None:
            row.addWidget(side, 0, Qt.AlignTop)
        self.shown = None
        self.empty = empty
        self.tree.currentItemChanged.connect(self._picked)
        if first is not None:
            self.tree.setCurrentItem(first)
        else:
            self._show(None)

    def current(self):
        item = self.tree.currentItem()
        return item.data(0, Qt.UserRole) if item else None

    def _picked(self, item, _previous=None):
        name = item.data(0, Qt.UserRole) if item else None
        self._show(name)
        if name:
            self.selectedChanged.emit(name)

    def _show(self, name):
        if self.shown is not None:
            self.shown.hide()
            self.shown.deleteLater()
        make = self.details.get(name)
        self.shown = make() if make else QLabel(self.empty)
        self.pane.addWidget(self.shown, 0, Qt.AlignTop)
        self.shown.show()


def role_detail(view, current_key=0, editor=None):
    """The Roles page's right side for one role: its name, and at the right whether it is in
    use; its keys in a row; the selected key's settings; the role's other settings."""
    c = {k: v.name() for k, v in _colors().items()}
    w = QWidget()
    v = QVBoxLayout(w)
    v.setContentsMargins(0, 0, 0, 0)
    v.setSpacing(2)
    top = QHBoxLayout()
    top.addWidget(title_block(view["title"], view["kind"]), 1)
    use = QLabel(view["use"])
    use.setStyleSheet("color: %s;" % (c["text"] if view["in_use"] else c["muted"]))
    top.addWidget(use, 0, Qt.AlignTop)
    v.addLayout(top)
    keys = view["keys"]
    holder = QVBoxLayout()
    holder.setSpacing(2)
    if keys:
        v.addWidget(heading("Keys"))
        grid = KeyGrid(keys, current_key)
        v.addWidget(grid)
        detail = {"w": None}

        def show(index):
            if detail["w"] is not None:
                detail["w"].hide()
                detail["w"].deleteLater()
            key = keys[index]
            box = QWidget()
            bv = QVBoxLayout(box)
            bv.setContentsMargins(0, 0, 0, 0)
            bv.setSpacing(2)
            bv.addWidget(heading("Key %s" % key["label"]))
            value = (editor(key["edit"], key["name"]) if editor and key.get("edit") else None) \
                or key["name"]
            bv.addWidget(form([("Key Assignment", value)] + list(key["options"])))
            holder.addWidget(box)
            box.show()
            detail["w"] = box
        grid.chosen.connect(show)
        v.addLayout(holder)
        show(min(current_key, len(keys) - 1))
    else:
        v.addWidget(QLabel("No keys read."))
    if view["settings"]:
        v.addWidget(heading("Role Settings"))
        v.addWidget(form(view["settings"]))
    v.addStretch(1)
    return w


def channel_detail(view):
    """The Channels page's middle panel for one channel: who is on it."""
    w = QWidget()
    v = QVBoxLayout(w)
    v.setContentsMargins(0, 0, 0, 0)
    v.setSpacing(2)
    v.addWidget(title_block(view["title"], view["subtitle"]))
    if not (view["roles"] or view["ports"] or view["members"]):
        empty = QLabel("This channel is empty.")
        empty.setContentsMargins(0, 8, 0, 0)
        v.addWidget(empty)
    if view["roles"]:
        v.addWidget(heading("Roles"))
        v.addWidget(form(view["roles"]))
    if view["ports"]:
        v.addWidget(heading("Ports"))
        v.addWidget(QLabel("\n".join(view["ports"])))
    if view["members"]:
        v.addWidget(heading("Online"))
        v.addWidget(QLabel("\n".join(view["members"])))
    v.addStretch(1)
    return w


PORT_COLUMNS = ["Port", "State", "Channel", "Nulling", "Settings"]


def ports_table(info, columns=PORT_COLUMNS, editor=None):
    """Every port in a table grouped by type (2-wire, 4-wire, ...), as the station's Ports
    panel has it: its state, the channels assigned and, for a 2-wire port, its nulling; then
    GPIO."""
    tree = _tree(columns)
    marks = {"bad": theme.STATUS["error"], "warn": theme.STATUS["warning"]}
    count = 0
    for kind, views in port_views(info):
        _group_row(tree, _port_type(kind) if kind != "GPIO" else "GPIO", columns)
        count += 1
        for view in views:
            rows = {name: (value, mark) for name, value, mark in view["rows"]}
            cells = [view["title"], rows.get("State", ("", None))[0],
                     rows.get("Channels", ("", None))[0] if kind != "GPIO" else "",
                     rows.get("Nulling", ("", None))[0],
                     view.get("summary") or ""][:len(columns)]
            item = QTreeWidgetItem(cells)
            for i, name in enumerate(("", "State", "Channels", "Nulling")[:len(columns)]):
                mark = rows.get(name, ("", None))[1]
                if mark in marks:
                    item.setForeground(i, QColor(marks[mark]))
            tree.addTopLevelItem(item)
            widget = editor("%s Channels" % view["title"], cells[2]) \
                if editor and kind != "GPIO" and len(cells) > 2 else None
            if widget is not None:
                tree.setItemWidget(item, 2, widget)
            count += 1
    _fit_height(tree, count)
    return tree


class _Page(QWidget):
    """A page with nothing to select (Ports): the Config page's view interface all the
    same."""

    selectedChanged = Signal(str)

    def __init__(self, widget):
        super().__init__()
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 4, 0, 0)
        box.addWidget(widget, 0, Qt.AlignLeft)
        self.tree = widget

    def current(self):
        return None


def roles_widget(info, selected=None, editor=None, changed=()):
    """The Roles page: roles by type ("FSII-BP · 4 keys"), the selected one's keys and
    settings."""
    groups = {}
    for r in info.get("roles") or []:
        view = role_view(r, info)
        # (● after a role with a change not yet sent)
        mark = "changed" if any(k.get("edit") in changed for k in view["keys"]) else None
        groups.setdefault(view["kind"], []).append(
            ([view["title"]], mark, lambda view=view: role_detail(view, editor=editor)))
    return ListDetail(sorted(groups.items(), key=lambda g: str(g[0])), selected,
                      "No roles read.")


def channels_widget(info, selected=None):
    """The Channels (Assignments) page: the channels with who is online and talking; the
    selected one's roles and ports; every port and its channel at the right."""
    entries = [([view["title"], str(len(view["members"])), str(view["talkers"])],
                "warn" if view["talking"] else None, lambda view=view: channel_detail(view))
               for view in channel_views(info)]
    side = None
    if info.get("ports"):
        side = QWidget()
        sv = QVBoxLayout(side)
        sv.setContentsMargins(0, 0, 0, 0)
        table = ports_table(info, PORT_COLUMNS[:3])
        table.setFixedWidth(360)
        sv.addWidget(table)
    return ListDetail([("", entries)], selected, "No channels read.",
                      columns=["Channel", "Online", "Talkers"], width=300, side=side)


def ports_widget(info, selected=None, editor=None):
    """The Ports page: every port by type, then GPIO, in a panel as wide as the station's."""
    table = ports_table(info, editor=editor)
    table.setFixedWidth(1000)
    return _Page(table)
