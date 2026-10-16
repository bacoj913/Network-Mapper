"""The Log page: every error and event since the app started watching, newest first.

Each severity has its colour, on the row and on the event itself: red for errors, amber for
warnings, blue for information, green for a problem that cleared. Errors and warnings get a
tinted row too, so they stand out in a long log.
"""

import time

from PySide6.QtCore import QSortFilterProxyModel, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QHBoxLayout, QHeaderView, QLabel,
                               QPushButton, QTableView, QVBoxLayout, QWidget)

from .. import eventlog
from . import theme

SEVERITY_ROLE = Qt.UserRole + 3
SHOW = (("All Events", ("error", "warning", "info", "ok")),
        ("Errors and Warnings", ("error", "warning")),
        ("Errors Only", ("error",)))
TINT = {"error": 46, "warning": 30}  # row tint (alpha of the severity colour)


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
        self.save_csv = save_csv  # a function(csv text) that asks where and saves
        self.entries = []
        self.model = QStandardItemModel(0, 4)
        self.model.setHorizontalHeaderLabels(["Time", "Severity", "Source", "Event"])
        self.proxy = LogFilter()
        self.proxy.setSourceModel(self.model)

        bar = QHBoxLayout()
        bar.setContentsMargins(10, 6, 10, 6)
        bar.setSpacing(6)
        self.show_box = QComboBox()
        for text, _ in SHOW:
            self.show_box.addItem(text)
        self.show_box.currentIndexChanged.connect(
            lambda i: (self.proxy.set_shown(SHOW[i][1]), self._count()))
        bar.addWidget(self.show_box)
        self.counts = QLabel()
        bar.addWidget(self.counts)
        bar.addStretch(1)
        export = QPushButton("Export CSV…")
        export.clicked.connect(lambda: self.save_csv(eventlog.to_csv(self.shown_entries())))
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
        box.addLayout(bar)
        box.addWidget(self.table, 1)

    # --- entries --------------------------------------------------------------------------

    def set_entries(self, entries):
        self.entries = list(entries)
        self.model.removeRows(0, self.model.rowCount())
        for e in reversed(self.entries):  # newest first
            self.model.appendRow(self._row(e))
        self._fit()

    def add(self, new):
        """New entries (oldest first): shown at the top."""
        for e in new:
            self.entries.append(e)
            self.model.insertRow(0, self._row(e))
        extra = len(self.entries) - eventlog.LIMIT
        if extra > 0:
            self.entries = self.entries[extra:]
            self.model.removeRows(self.model.rowCount() - extra, extra)
        self._fit()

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
                  "●  " + eventlog.LABELS.get(severity, severity), e["source"], e["text"]]
        row = []
        for column, value in enumerate(values):
            item = QStandardItem(value)
            item.setData(severity, SEVERITY_ROLE)
            item.setData(e, Qt.UserRole + 4)
            item.setData((e.get("device"), e.get("switch")), Qt.UserRole)
            item.setToolTip(e["text"] if column == 3 else value)
            if column:  # the time stays plain; severity, source and the event take its colour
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
        tally = {}
        for e in self.entries:
            tally[e["severity"]] = tally.get(e["severity"], 0) + 1
        parts = ["<span style='color:%s'>●</span> %d %s" % (
            theme.STATUS[s], tally[s], eventlog.LABELS[s].lower() + (
                "s" if tally[s] != 1 and s in ("error", "warning") else ""))
            for s in eventlog.SEVERITIES if tally.get(s)]
        shown = self.proxy.rowCount()
        self.counts.setText("&nbsp;&nbsp;".join(parts) + (
            "&nbsp;&nbsp;·&nbsp;&nbsp;%d shown" % shown if shown != len(self.entries) else ""))

    def _clicked(self, index):
        device, switch = index.data(Qt.UserRole) or (None, None)
        if device or switch:
            self.activated.emit(device, switch)
