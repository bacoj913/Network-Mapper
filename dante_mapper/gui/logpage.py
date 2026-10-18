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


def severity_color(severity):
    return QColor(theme.STATUS.get(severity, theme.STATUS["info"]))


class LogFilter(QSortFilterProxyModel):
    """The search field's words and the severities shown."""

    def __init__(self):
        super().__init__()
        self.words = []
        self.shown = SHOW[0][1]

    def set_words(self, text):
        self.words = text.lower().split()
        self.invalidateFilter()

    def set_shown(self, severities):
        self.shown = severities
        self.invalidateFilter()

    def filterAcceptsRow(self, row, parent):
        model = self.sourceModel()
        if model.index(row, 0, parent).data(SEVERITY_ROLE) not in self.shown:
            return False
        text = " ".join(str(model.index(row, c, parent).data() or "")
                        for c in range(model.columnCount())).lower()
        return all(w in text for w in self.words)


class LogPage(QWidget):
    activated = Signal(object, object)  # device id, switch id
    cleared = Signal()

    def __init__(self, save_csv):
        super().__init__()
        self.save_csv = save_csv  # a function(entries) that asks where (Excel or CSV) and saves
        self.entries = []
        self.model = QStandardItemModel(0, 4)
        self.model.setHorizontalHeaderLabels(["Time", "Severity", "Source", "Event"])
        self.proxy = LogFilter()
        self.proxy.setSourceModel(self.model)

        strip = PageBar()
        bar = strip.row
        bar.setSpacing(8)
        self.show_box = QComboBox()
        for text, _ in SHOW:
            self.show_box.addItem(text)
        self.show_box.currentIndexChanged.connect(
            lambda i: (self.proxy.set_shown(SHOW[i][1]), self._count()))
        bar.addWidget(self.show_box)
        self.counts = QLabel()
        bar.addWidget(self.counts)
        bar.addStretch(1)
        export = QPushButton("Export…")
        export.setToolTip("What's shown, to Excel or CSV")
        export.clicked.connect(self.export)
        bar.addWidget(export)
        clear = QPushButton("Clear")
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
        self.save_csv(self.shown_entries())

    def clear(self):
        self.set_entries([])
        self.cleared.emit()

    def shown_entries(self):
        """The entries the filters let through, oldest first."""
        out = []
        for row in range(self.proxy.rowCount()):
            out.append(self.proxy.index(row, 0).data(Qt.UserRole + 4))
        return list(reversed(out))

    def set_filter(self, text):
        self.proxy.set_words(text)
        self._count()

    def recolor(self):
        """After a theme change."""
        self.set_entries(self.entries)

    def _row(self, e):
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
            item.setToolTip(e["text"] if column == 3 else value)
            if severity in COLOURED:  # the whole line, time to event, in its colour
                item.setForeground(QBrush(color))
                if column == 1:
                    item.setFont(bold)
            if tint.alpha():
                item.setBackground(QBrush(tint))
            row.append(item)
        return row

    def _fit(self):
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
        device, switch = index.data(Qt.UserRole) or (None, None)
        if device or switch:
            self.activated.emit(device, switch)
