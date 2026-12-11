"""The Log page: every error and event since monitoring started, newest first.

Errors and warnings stand out: the whole line in red or amber, on a tinted row. Every other
entry (information, an issue that has cleared) is plain text, so that errors and warnings are
easy to find in a long log.
"""

import time

from PySide6.QtCore import QSortFilterProxyModel, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QComboBox, QDialog,
                               QDialogButtonBox, QLabel, QPlainTextEdit,
                               QPushButton, QTableView, QVBoxLayout, QWidget)

from .. import eventlog
from . import tablefit, theme
from .widgets import PageBar

SEVERITY_ROLE = Qt.UserRole + 3
SHOW = (("All Events", ("error", "warning", "info", "ok")),
        ("Errors and Warnings", ("error", "warning")),
        ("Errors Only", ("error",)))
TINT = {"error": 46, "warning": 30}  # row tint (alpha of the severity color)
COLORED = ("error", "warning")  # the severities whose lines are colored
COLUMNS = ["Time", "Severity", "Source", "Event"]


def severity_color(severity):
    """The color in which a severity's lines are drawn."""
    return QColor(theme.STATUS.get(severity, theme.STATUS["info"]))


class LogFilter(QSortFilterProxyModel):
    """The search field's words and the severities shown."""

    def __init__(self):
        """A filter that accepts every entry."""
        super().__init__()
        self.words = []
        self.shown = SHOW[0][1]

    def set_words(self, text):
        """Show only the entries that contain every word of `text` (in any column)."""
        self.beginFilterChange()  # (Qt 6.10 and later: in place of invalidateFilter)
        self.words = text.lower().split()
        self.endFilterChange(QSortFilterProxyModel.Direction.Rows)

    def set_shown(self, severities):
        """Show only the entries of these severities."""
        self.beginFilterChange()
        self.shown = severities
        self.endFilterChange(QSortFilterProxyModel.Direction.Rows)

    def filterAcceptsRow(self, row, parent):
        """True if the entry has a severity shown and contains every word searched for."""
        model = self.sourceModel()
        if model.index(row, 0, parent).data(SEVERITY_ROLE) not in self.shown:
            return False
        text = " ".join(str(model.index(row, c, parent).data() or "")
                        for c in range(model.columnCount())).lower()
        return all(w in text for w in self.words)


class LogPage(QWidget):
    """The Log page: a bar (severities shown, counts, Export, Clear) above the table of
    entries. A click on an entry about a device or switch requests that item."""

    activated = Signal(object, object)  # device id, switch id
    cleared = Signal()

    def __init__(self, save_csv):
        """Build the empty page; `save_csv(entries)` saves entries to a file the user chooses."""
        super().__init__()
        self.entry_windows = []  # open Log Entry windows (windows of their own)
        self.save_csv = save_csv  # function(entries): asks for a file (Excel or CSV), then saves
        self.entries = []
        self.model = QStandardItemModel(0, 4)
        self.model.setHorizontalHeaderLabels(COLUMNS)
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
        export.setToolTip("Save the entries shown to Excel or CSV")
        export.clicked.connect(self.export)
        bar.addWidget(export)
        clear = QPushButton("Clear")
        clear.clicked.connect(self.clear)
        bar.addWidget(clear)

        self.table = QTableView()
        self.table.setModel(self.proxy)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.setWordWrap(False)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(24)
        tablefit.fit(self.table)
        self.table.doubleClicked.connect(self.open_entry)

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
        # Newest first; the entries from one scan keep their own order (a heading above its lines).
        for i in sorted(range(len(self.entries)), key=lambda i: (-self.entries[i]["time"], i)):
            self.model.appendRow(self._row(self.entries[i]))
        self._fit()

    def add(self, new):
        """Add new entries (in the order they occurred or were read)."""
        self.set_entries(eventlog.keep(self.entries + list(new)))

    def export(self):
        """Export…: save the entries shown."""
        self.save_csv(self.shown_entries())

    def clear(self):
        """Clear: empty the log and notify the window."""
        self.set_entries([])
        self.cleared.emit()

    def shown_entries(self):
        """The entries the filters let through, oldest first."""
        out = []
        for row in range(self.proxy.rowCount()):
            out.append(self.proxy.index(row, 0).data(Qt.UserRole + 4))
        return list(reversed(out))

    def set_filter(self, text):
        """The search field: show only the entries that contain every word of `text`."""
        self.proxy.set_words(text)
        self._count()

    def recolor(self):
        """Redraw every entry in the new theme's colors, after a theme change."""
        self.set_entries(self.entries)

    def _row(self, e):
        """The table cells for one entry: colored and tinted if it is an error or warning."""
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
            if severity in COLORED:  # the whole line, from time to event, in its color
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
        """"● 2 errors  ● 5 warnings  ·  34 entries": errors and warnings in their colors,
        then the total number of entries (and the number the filters show)."""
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

    def open_entry(self, index):
        """A double-click on an entry: a window with all of it (time, severity, source and the
        full text), and Show on Map / Show Ports for the device or switch it concerns."""
        e = index.data(Qt.UserRole + 4)
        if not e:
            return None
        device, switch = e.get("device"), e.get("switch")
        dialog = QDialog(None)  # a window of its own, not inside the main window
        dialog.setWindowTitle("Log Entry")
        dialog.resize(520, 260)
        box = QVBoxLayout(dialog)
        head = QLabel("<b style='color:%s'>%s</b> &nbsp;·&nbsp; %s &nbsp;·&nbsp; %s" % (
            severity_color(e["severity"]).name(),
            eventlog.LABELS.get(e["severity"], e["severity"]), e.get("source") or "",
            time.strftime("%d %b %Y %H:%M:%S", time.localtime(e["time"]))))
        box.addWidget(head)
        text = QPlainTextEdit(e["text"])
        text.setReadOnly(True)
        box.addWidget(text, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        copy = buttons.addButton("Copy", QDialogButtonBox.ActionRole)
        copy.clicked.connect(lambda: QApplication.clipboard().setText(
            "%s  %s  %s  %s" % (time.strftime("%d %b %Y %H:%M:%S", time.localtime(e["time"])),
                                e["severity"], e.get("source") or "", e["text"])))
        if device or switch:
            show = buttons.addButton("Show on Map" if device else "Show Ports",
                                     QDialogButtonBox.ActionRole)
            show.clicked.connect(lambda: (dialog.accept(), self.activated.emit(device, switch)))
        buttons.rejected.connect(dialog.reject)
        box.addWidget(buttons)
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        self.entry_windows.append(dialog)  # (kept open; closed with the main window)
        dialog.destroyed.connect(lambda *_: self.entry_windows.remove(dialog)
                                 if dialog in self.entry_windows else None)
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()
        return dialog
