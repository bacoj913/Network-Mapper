"""The Clock page: the clocks that the network's audio is synchronized to.

    Dante        PTP (v1, and v2 on newer devices): one leader per domain, with every other
                 device following it; the sample rate of each device
    Milan / AVB  gPTP: one grandmaster (often an AVB switch), and each device's media clock,
                 locked to it or not

A card for each clock domain at the top (its leader or grandmaster, the number of followers,
the rates in use), the clock issues below them, and every clocked device in a table. Click a
device to show its details."""

import re

from PySide6.QtCore import QSortFilterProxyModel, Qt, Signal
from PySide6.QtGui import QColor, QFont, QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (QFrame, QGridLayout, QHBoxLayout, QLabel, QScrollArea,
                               QVBoxLayout, QWidget)

from . import theme
from ..layout import natural_key
from .widgets import EmptyState, empty_model

COLUMNS = ["Device", "Protocol", "Role", "Domain", "Leader / Grandmaster", "Sample Rate",
           "Media Clock"]
# Tooltips for the headings that need one (the others are self-explanatory).
COLUMN_TIPS = {2: "★ Leader: the clock its domain follows",
               3: "PTP / gPTP clock domain",
               5: "Amber: not the rate most devices use",
               6: "Milan / AVB media clock lock"}
SORT_ROLE = Qt.UserRole + 1
CLOCK_WORDS = re.compile(r"clock|leader|grandmaster|PTP|Hz\b|sample rate|locked", re.I)


def _domain(device):
    """A Dante device's clock domain: (PTP version, domain, VLAN). Each VLAN is a network
    of its own, with its own leader."""
    c = device["clock"]
    vlan = next((a.get("vlan") or a.get("learned_vlan") for a in device.get("attachments") or []
                 if a.get("vlan") or a.get("learned_vlan")), None)
    return (c.get("version"), c.get("domain"), vlan)


def _esc(text):
    """Text escaped for use in rich text (no stray tags)."""
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _rate(hz):
    """A sample rate in its usual form: 48000 -> "48 kHz"; "" if unknown."""
    return ("%g kHz" % (hz / 1000)) if hz else ""


class _Item(QStandardItem):
    """A table cell that sorts by `key` (by default its text, ignoring case)."""

    def __init__(self, text, key=None):
        """A cell that shows `text`, sorted by `key`."""
        super().__init__(text)
        self.setData(key if key is not None else text.lower(), SORT_ROLE)


class ClockPage(QWidget):
    """The Clock page: a card per clock domain, the clock issues, and a table of every
    clocked device. Emits `deviceActivated(id)` when a device's row is clicked."""

    deviceActivated = Signal(str)

    def __init__(self, table_factory):
        """Build the page; `table_factory(model)` makes a table in the app's standard style."""
        super().__init__()
        self.colors = theme.colors(True)
        self.cards = QHBoxLayout()
        self.cards.setSpacing(12)
        self.problems = QLabel()
        self.problems.setWordWrap(True)
        self.problems.setTextFormat(Qt.RichText)
        self.table_model = QStandardItemModel()
        proxy = QSortFilterProxyModel()
        proxy.setSortRole(SORT_ROLE)
        proxy.setSourceModel(self.table_model)
        proxy.setFilterCaseSensitivity(Qt.CaseInsensitive)
        self.proxy = proxy
        self.table = table_factory(proxy)
        self.table.clicked.connect(lambda index: self.deviceActivated.emit(
            index.data(Qt.UserRole)) if index.data(Qt.UserRole) else None)
        page = QWidget()
        box = QVBoxLayout(page)
        box.setContentsMargins(12, 12, 12, 12)
        box.addLayout(self.cards)
        box.addSpacing(6)
        box.addWidget(self.problems)
        box.addSpacing(6)
        box.addWidget(self.table, 1)
        self.scroll = QScrollArea()
        self.scroll.setWidget(page)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.empty = EmptyState("No clocks",
                                "Clocks appear here after a scan.")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self.scroll)
        outer.addWidget(self.empty)

    # --- filling ----------------------------------------------------------------------------

    def show_model(self, model, colors=None):
        """Fill the page from a map: its domain cards, clock issues and device table (or the
        empty state when no device has a clock). `colors` is the theme's, if it changed."""
        self.colors = colors or self.colors
        devices = [d for d in (model or {}).get("devices", []) if d.get("clock")]
        self.scroll.setVisible(bool(devices))
        self.empty.setVisible(not devices)
        while self.cards.count():
            widget = self.cards.takeAt(0).widget()
            if widget:
                widget.hide()  # removed from the page now, not when idle
                widget.deleteLater()
        empty_model(self.table_model)
        self.table_model.setHorizontalHeaderLabels(COLUMNS)
        for i, tip in COLUMN_TIPS.items():  # (set again with the labels on every fill)
            self.table_model.setHeaderData(i, Qt.Horizontal, tip, Qt.ToolTipRole)
        if not devices:
            self.problems.clear()
            return
        names = {d["id"]: d["name"] for d in model["devices"]}
        names.update({s["id"]: s["name"] for s in model.get("switches", [])})
        clock = model.get("clock") or {}

        # Dante: a card per PTP domain.
        dante = [d for d in devices if d["clock"].get("version") != "gPTP"]
        rates = [d.get("sample_rate") for d in dante if d.get("sample_rate")]
        # The rate most Dante devices use: any other rate is marked amber in the table.
        usual = max(set(rates), key=rates.count) if rates else None
        domains = {}
        for d in dante:
            domains.setdefault(_domain(d), []).append(d)
        several = len({(v, dom) for v, dom, _vlan in domains}) < len(domains)
        for (version, domain, vlan), members in sorted(domains.items(), key=str):
            leaders = [d for d in members if d["clock"].get("role") == "leader"]
            leader_info = next((info for info in clock.get("leaders") or []
                                if info.get("device") in {d["id"] for d in leaders}), {})
            lines = []
            if not leaders:
                lines.append(self._bad("No leader heard", "error"))
            elif len(leaders) > 1:
                lines.append(self._bad("%d leaders: %s" % (len(leaders), ", ".join(
                    d["name"] for d in leaders)), "error"))
            else:
                lines.append("<b>%s</b>%s" % (_esc(leaders[0]["name"]), " · preferred leader"
                                              if leader_info.get("preferred") else ""))
            lines.append("%d follower%s" % (len(members) - len(leaders),
                                            "" if len(members) - len(leaders) == 1 else "s"))
            mine = sorted({d.get("sample_rate") for d in members if d.get("sample_rate")})
            if mine:
                text = ", ".join(_rate(r) for r in mine)
                lines.append(self._bad(text, "warning") if len(mine) > 1 else text)
            self._card("Dante · PTP v%s · domain %s%s" % (
                version or "?", "default" if domain in (None, "") else domain,
                " · VLAN %s" % vlan if several and vlan else ""), lines)

        # Milan / AVB: a card per gPTP domain.
        for g in clock.get("gptp") or []:
            followers = [d for d in devices if d["id"] in (g.get("followers") or [])]
            by_mac = {(s.get("mac") or "").lower(): s["name"] for s in model.get("switches", [])}
            gm = names.get(g.get("device")) or by_mac.get((g.get("mac") or "").lower())
            if gm and g.get("is_switch"):
                gm += " (switch)"
            gm = gm or ("a switch (%s)" % g.get("mac") if g.get("is_switch")
                        else g.get("mac") or "?")
            locked = [d for d in followers if self._media(d) == "Locked"]
            lines = ["<b>%s</b>" % _esc(gm), "%d follower%s" % (
                len(followers), "" if len(followers) == 1 else "s")]
            counted = [d for d in followers if self._media(d)]
            if counted:
                text = "%d of %d media clocks locked" % (len(locked), len(counted))
                lines.append(text if len(locked) == len(counted) else self._bad(text, "error"))
            self._card("Milan / AVB · gPTP · domain %s" % g.get("domain", 0), lines)
        self.cards.addStretch(1)

        # The clock issues, in their colors.
        issues = [i for i in model.get("issues", []) if CLOCK_WORDS.search(i["text"])]
        self.problems.setText("<br>".join(self._bad(i["text"], i["severity"]) for i in issues))
        self.problems.setVisible(bool(issues))

        # Every clocked device.
        leader_of = {}
        for d in dante:
            if d["clock"].get("role") == "leader":
                leader_of[_domain(d)] = d["name"]
        # A clock that passes on another's time follows the grandmaster it names.
        name_of_mac = {m.lower(): d["name"] for d in model["devices"] for m in d.get("macs") or []}
        gm_of = {}
        by_mac = {(s.get("mac") or "").lower(): s["name"] for s in model.get("switches", [])}
        for g in clock.get("gptp") or []:
            for f in g.get("followers") or []:
                gm_of[f] = names.get(g.get("device")) or by_mac.get(
                    (g.get("mac") or "").lower()) or g.get("mac") or ""
        bold = QFont()
        bold.setBold(True)
        for d in sorted(devices, key=lambda d: natural_key(d["name"])):
            c = d["clock"]
            gptp = c.get("version") == "gPTP"
            leader = c.get("role") == "leader"
            media = self._media(d)
            row = [
                _Item(d["name"]),
                _Item("Milan / AVB · gPTP" if gptp else "Dante · PTP v%s" % c.get("version")),
                _Item("★ Leader" if leader else "Follower", 0 if leader else 1),
                _Item(str(c.get("domain") if c.get("domain") is not None else "")),
                _Item("" if leader else (gm_of.get(d["id"], "") if gptp else name_of_mac.get(
                    (c.get("relays") or "").lower()) or leader_of.get(_domain(d), ""))),
                _Item(_rate(d.get("sample_rate")), d.get("sample_rate") or 0),
                _Item(media),
            ]
            for item in row:
                item.setData(d["id"], Qt.UserRole)
            if leader:
                row[2].setForeground(QColor(theme.STATUS["leader"]))
                row[2].setFont(bold)
            if usual and d.get("sample_rate") and d["sample_rate"] != usual:
                row[5].setForeground(QColor(theme.STATUS["warning"]))
                row[5].setToolTip("Most devices: %s" % _rate(usual))
            if media == "Unlocked":
                row[6].setForeground(QColor(theme.STATUS["error"]))
            elif media == "Locked":
                row[6].setForeground(QColor(theme.STATUS["ok"]))
            self.table_model.appendRow(row)

    def set_filter(self, text):
        """The search field: show only the devices whose names contain the text."""
        self.proxy.setFilterFixedString(text)

    @staticmethod
    def _media(device):
        """A Milan / AVB device's media clock: "Locked" or "Unlocked" (whichever its counters
        report more of), or "" when it does not report them."""
        counters = ((device.get("avb") or {}).get("counters") or {}).get("clock") or {}
        if "locked" not in counters or "unlocked" not in counters:
            return ""
        return "Locked" if counters["locked"] > counters["unlocked"] else "Unlocked"

    def _bad(self, text, severity):
        """`text` as rich text in the color of `severity`."""
        return "<span style='color:%s'>%s</span>" % (theme.STATUS.get(severity, "#888"),
                                                     _esc(text))

    def _card(self, title, lines):
        """Add a domain's card: `title` in capitals above `lines` (rich text)."""
        card = QFrame()
        card.setObjectName("clockCard")
        card.setStyleSheet(theme.corners("QFrame#clockCard { background: %s; border: 1px solid %s; "
                           "border-radius: 8px; }" % (self.colors["panel"].name(),
                                                      self.colors["border"].name())))
        grid = QGridLayout(card)
        grid.setContentsMargins(14, 10, 14, 12)
        head = QLabel(title.upper())
        head.setStyleSheet("color: %s; font-weight: 600; border: none;"
                           % self.colors["muted"].name())
        grid.addWidget(head, 0, 0)
        body = QLabel("<br>".join(lines))
        body.setTextFormat(Qt.RichText)
        body.setStyleSheet("border: none; font-size: 14px;")
        grid.addWidget(body, 1, 0)
        card.setMinimumWidth(260)
        self.cards.addWidget(card)
