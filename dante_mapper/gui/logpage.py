"""The Log page: every error and event since the app started watching, newest first.

Errors and warnings stand out: the whole line in red or amber, on a tinted row. Everything
else (information, a problem that cleared) is plain text, so they're easy to spot in a long
log.
"""

import time

from PySide6.QtCore import QSortFilterProxyModel, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QHeaderView, QLabel,
                               QPushButton, QTableView, QVBoxLayout, QWidget)

from .. import eventlog
from . import theme
from .widgets import PageBar

SEVERITY_ROLE = Qt.UserRole + 3
SHOW = (("All Events", ("error", "warning", "info", "ok")),
        ("Errors and Warnings", ("error", "warning")),
        ("Errors Only", ("error",)))
TINT = {"error": 46, "warning": 30}  # row tint (alpha of the severity colour)
COLOURED = ("error", "warning")  # the lines drawn in their severity's colour
COLUMNS = ["Time", "Severity", "Source", "Event"]
COLUMN_TIPS = [
    "When it happened (newest first).",
    "Error (red: it stops audio), Warning (amber: audio still flows), Info, or Cleared (a "
    "problem that has gone).",
    "The device or switch (and port) it's about.",
    "What happened. Click a row to go to its device or switch.",
]
SEVERITY_TIPS = {"error": "Error: it stops audio (red)",
                 "warning": "Warning: something to look at; audio still flows (amber)",
                 "info": "Info: something that happened",
                 "ok": "Cleared: a problem that has gone"}


def severity_color(severity):
    """The colour a severity's lines are drawn in."""
    return QColor(theme.STATUS.get(severity, theme.STATUS["info"]))


class LogFilter(QSortFilterProxyModel):
    """The search field's words and the severities shown."""

    def __init__(self):
        """A filter that lets everything through."""
        super().__init__()
        self.words = []
        self.shown = SHOW[0][1]

    def set_words(self, text):
        """Show only the entries that have every word of `text` (in any column)."""
        self.words = text.lower().split()
        self.invalidateFilter()

    def set_shown(self, severities):
        """Show only the entries of these severities."""
        self.shown = severities
        self.invalidateFilter()

    def filterAcceptsRow(self, row, parent):
        """True if the entry is of a severity shown and has every word searched for."""
        model = self.sourceModel()
        if model.index(row, 0, parent).data(SEVERITY_ROLE) not in self.shown:
            return False
        text = " ".join(str(model.index(row, c, parent).data() or "")
                        for c in range(model.columnCount())).lower()
        return all(w in text for w in self.words)


class LogPage(QWidget):
    """The Log page: a bar (which severities, the counts, Export, Clear) over the table of
    entries. A click on an entry about a device or switch asks to go to it."""

    activated = Signal(object, object)  # device id, switch id
    cleared = Signal()

    def __init__(self, save_csv):
        """Build the page, empty; `save_csv(entries)` saves entries where the user picks."""
        super().__init__()
        self.save_csv = save_csv  # a function(entries) that asks where (Excel or CSV) and saves
        self.entries = []
        self.model = QStandardItemModel(0, 4)
        self.model.setHorizontalHeaderLabels(COLUMNS)
        for i, tip in enumerate(COLUMN_TIPS):
            self.model.setHeaderData(i, Qt.Horizontal, tip, Qt.ToolTipRole)
        self.proxy = LogFilter()
        self.proxy.setSourceModel(self.model)

        strip = PageBar()
        bar = strip.row
        bar.setSpacing(8)
        self.show_box = QComboBox()
        for text, _ in SHOW:
            self.show_box.addItem(text)
        self.show_box.setToolTip("Which events to list: all of them, only errors and "
                                 "warnings, or only errors.")
        self.show_box.currentIndexChanged.connect(
            lambda i: (self.proxy.set_shown(SHOW[i][1]), self._count()))
        bar.addWidget(self.show_box)
        self.counts = QLabel()
        self.counts.setToolTip("How many errors (red) and warnings (amber) the log holds, how "
                               "many entries in all, and how many the filters show.")
        bar.addWidget(self.counts)
        bar.addStretch(1)
        export = QPushButton("Export…")
        export.setToolTip("Save the entries shown (after the filters), oldest first, to an "
                          "Excel or CSV file.")
        export.clicked.connect(self.export)
        bar.addWidget(export)
        clear = QPushButton("Clear")
        clear.setToolTip("Empty the log. Problems that are still true (a device offline, say) "
                         "stay in the Errors list until they're put right.")
        clear.clicked.connect(self.clear)
        bar.addWidget(clear)

        self.table = QTableView()
        self.table.setModel(self.proxy)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(24)
        head = self.table.horizontalHeader()
        head.setStretchLastSection(True)
        head.setSectionResizeMode(QHeaderView.Interactive)
        self.table.clicked.connect(self._clicked)

        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)
        box.addWidget(strip)
        box.addWidget(self.table, 1)

    # --- entries --------------------------------------------------------------------------

    def set_entries(self, entries):
        """Show these entries (and only these), newest first."""
        self.entries = list(entries)
        while self.model.rowCount():  # (see widgets.empty_model)
            self.model.takeRow(self.model.rowCount() - 1)
        # Newest first; what one scan logged stays in its own order (a heading over its lines).
        for i in sorted(range(len(self.entries)), key=lambda i: (-self.entries[i]["time"], i)):
            self.model.appendRow(self._row(self.entries[i]))
        self._fit()

    def add(self, new):
        """New entries (in the order they happened or read)."""
        self.set_entries(eventlog.keep(self.entries + list(new)))

    def export(self):
        """Export…: save the entries shown."""
        self.save_csv(self.shown_entries())

    def clear(self):
        """Clear: empty the log, and tell the window."""
        self.set_entries([])
        self.cleared.emit()

    def shown_entries(self):
        """The entries the filters let through, oldest first."""
        out = []
        for row in range(self.proxy.rowCount()):
            out.append(self.proxy.index(row, 0).data(Qt.UserRole + 4))
        return list(reversed(out))

    def set_filter(self, text):
        """The search field: only the entries with every word of `text`."""
        self.proxy.set_words(text)
        self._count()

    def recolor(self):
        """Redraw every entry in the new theme's colours, after a theme change."""
        self.set_entries(self.entries)

    def _row(self, e):
        """The table cells for one entry: coloured and tinted if it's an error or warning."""
        severity = e["severity"]
        color = severity_color(severity)
        tint = QColor(color)
        tint.setAlpha(TINT.get(severity, 0))
        bold = QFont()
        bold.setBold(True)
        values = [time.strftime("%d %b %H:%M:%S", time.localtime(e["time"])),
                  eventlog.LABELS.get(severity, severity), e["source"], e["text"]]
        row = []
        for column, value in enumerate(values):
            item = QStandardItem(value)
            item.setData(severity, SEVERITY_ROLE)
            item.setData(e, Qt.UserRole + 4)
            item.setData((e.get("device"), e.get("switch")), Qt.UserRole)
            if column == 1:
                tip = SEVERITY_TIPS.get(severity, value)
            else:
                tip = e["text"] if column == 3 else value
            if e.get("device") or e.get("switch"):
                tip += "\nClick to go to it."
            item.setToolTip(tip)
            if severity in COLOURED:  # the whole line, time to event, in its colour
                item.setForeground(QBrush(color))
                if column == 1:
                    item.setFont(bold)
            if tint.alpha():
                item.setBackground(QBrush(tint))
            row.append(item)
        return row

    def _fit(self):
        """Size the first three columns to their contents (Event takes the rest)."""
        for column in range(3):
            self.table.resizeColumnToContents(column)
        self._count()

    def _count(self):
        """"● 2 errors  ● 5 warnings  ·  34 entries": the ones that matter in their colour,
        then how many there are in all (and how many the filters show)."""
        tally = {}
        for e in self.entries:
            tally[e["severity"]] = tally.get(e["severity"], 0) + 1
        parts = ["<span style='color:%s'>%d %s%s</span>" % (
            theme.STATUS[s], tally[s], s, "" if tally[s] == 1 else "s")
            for s in ("error", "warning") if tally.get(s)]
        total = len(self.entries)
        parts.append("%d entr%s" % (total, "y" if total == 1 else "ies"))
        shown = self.proxy.rowCount()
        if shown != total:
            parts.append("%d shown" % shown)
        self.counts.setText("&nbsp;&nbsp;·&nbsp;&nbsp;".join(parts))

    def _clicked(self, index):
        """A click on an entry: go to the device or switch it's about, if any."""
        device, switch = index.data(Qt.UserRole) or (None, None)
        if device or switch:
            self.activated.emit(device, switch)
