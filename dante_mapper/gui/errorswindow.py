"""The Errors window: every current issue on the network, in full, in a separate window (View
→ Errors Window, or from the sidebar). It stays open beside the map and is updated by each
scan, in place (the list does not jump while it is read); click an issue to go to its device
or switch."""

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QDialog, QHBoxLayout,
                               QHeaderView, QLabel, QPushButton, QTableWidget, QTableWidgetItem,
                               QVBoxLayout)

from . import theme

# Each severity's name in the list, and the order in which they are listed (worst first).
LABELS = {"error": "Error", "warning": "Warning", "info": "Note"}
ORDER = {"error": 0, "warning": 1, "info": 2}


class ErrorsWindow(QDialog):
    """The Errors window: a count of errors and warnings, Copy All and Show in Log, then every
    issue, worst first."""

    activated = Signal(object, object)  # device id, switch id
    showInLog = Signal()

    def __init__(self, parent=None):
        """An empty window; show_model() fills it."""
        super().__init__(parent, Qt.Window)
        self.setWindowTitle("Errors")
        self.resize(760, 440)
        # A list updated in place by each scan: issues still there stay where they are, new
        # ones are added and solved ones removed, so the list does not jump while it is read.
        # Long problems wrap onto as many lines as they need.
        self.list = QTableWidget(0, 3)
        self.list.setHorizontalHeaderLabels(["Severity", "Where", "Problem"])
        self.list.verticalHeader().hide()
        self.list.setShowGrid(False)
        self.list.setWordWrap(True)
        self.list.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.list.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.list.setSelectionMode(QAbstractItemView.SingleSelection)
        self.list.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        header = self.list.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.Stretch)
        header.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        # (Each row as tall as its wrapped problem, also when the window is resized.)
        header.sectionResized.connect(self._wrap)
        self.wrap_timer = QTimer(self)  # (row heights measured once the columns are set)
        self.wrap_timer.setSingleShot(True)
        self.wrap_timer.timeout.connect(self.list.resizeRowsToContents)
        self.list.itemClicked.connect(self._go)
        self.lines = []  # the issues as text, for Copy All
        self.keys = []  # each row's issue, in order (see show_model)
        self.summary = QLabel()
        log = QPushButton("Show in Log")
        log.clicked.connect(self.showInLog)
        copy = QPushButton("Copy All")
        copy.clicked.connect(self._copy)
        # "Copied" while it shows that the click took: as wide as the wider of the two.
        copy.setMinimumWidth(max(copy.sizeHint().width(),
                                 copy.fontMetrics().horizontalAdvance("✓ Copied") + 40))
        self.copy_button = copy
        bar = QHBoxLayout()
        bar.addWidget(self.summary)
        bar.addStretch(1)
        bar.addWidget(copy)
        bar.addWidget(log)
        box = QVBoxLayout(self)
        box.addLayout(bar)
        box.addWidget(self.list, 1)

    def count(self):
        """The number of issues listed."""
        return len(self.lines)

    def text(self):
        """Every issue listed, as text."""
        return "\n".join(self.lines)

    def show_model(self, model):
        """Show the issues of a map, worst first: only the rows that changed are added or
        removed."""
        if not model:
            self._update([])
            self.summary.setText("No errors")
            return
        names = {d["id"]: d["name"] for d in model["devices"]}
        names.update({s["id"]: s["name"] for s in model["switches"]})
        issues = sorted(model["issues"], key=lambda i: ORDER.get(i["severity"], 3))
        rows, seen = [], {}
        for issue in issues:
            where = names.get(issue.get("device")) or names.get(issue.get("switch")) or \
                "Network"
            key = (issue["severity"], where, issue["text"], issue.get("device"),
                   issue.get("switch"))
            seen[key] = seen.get(key, 0) + 1
            rows.append((key + (seen[key],), issue))  # (the same issue twice: two rows)
        self._update(rows)
        errors = sum(1 for i in issues if i["severity"] == "error")
        warnings = sum(1 for i in issues if i["severity"] == "warning")
        parts = ["<span style='color:%s'>%d error%s</span>" % (
            theme.STATUS["error"], errors, "" if errors == 1 else "s")] if errors else []
        if warnings:
            parts.append("<span style='color:%s'>%d warning%s</span>" % (
                theme.STATUS["warning"], warnings, "" if warnings == 1 else "s"))
        self.summary.setText("  ·  ".join(parts) or "No errors")

    def _update(self, rows):
        """Make the list hold `rows` ([(key, issue)], in order), changing only what differs."""
        wanted = [key for key, _ in rows]
        keep = set(wanted)
        for i in reversed(range(len(self.keys))):  # solved issues: their rows go
            if self.keys[i] not in keep:
                self.list.removeRow(i)
                del self.keys[i]
        for i, (key, issue) in enumerate(rows):
            if i < len(self.keys) and self.keys[i] == key:
                continue  # still there, in its place
            if key in self.keys:  # moved: taken from its old place
                old = self.keys.index(key)
                self.list.removeRow(old)
                del self.keys[old]
            self.list.insertRow(i)
            for column, item in enumerate(self._items(key, issue)):
                self.list.setItem(i, column, item)
            self.keys.insert(i, key)
            self.wrap_timer.start(0)
        self.lines = ["%s\t%s\t%s" % (LABELS.get(k[0], k[0]), k[1], k[2]) for k in self.keys]

    def _wrap(self, column, _old, _new):
        if column == 2:
            self.wrap_timer.start(0)

    @staticmethod
    def _items(key, issue):
        """A row's cells: severity (bold), where, the problem; errors and warnings in their
        color; the ids of its device or switch on each cell (a click goes there)."""
        severity, where, text = key[:3]
        items = [QTableWidgetItem(LABELS.get(severity, severity)), QTableWidgetItem(where),
                 QTableWidgetItem(text)]
        bold = items[0].font()
        bold.setBold(True)
        items[0].setFont(bold)
        for item in items:
            item.setData(Qt.UserRole, (issue.get("device"), issue.get("switch")))
            item.setTextAlignment(Qt.AlignLeft | Qt.AlignTop)
            if severity in ("error", "warning"):
                item.setForeground(QColor(theme.STATUS[severity]))
        if issue.get("device") or issue.get("switch"):
            items[1].setToolTip("Click to go to %s" % where)
        return items

    def _go(self, item):
        """An issue clicked: go to its device or switch."""
        device, switch = item.data(Qt.UserRole) or (None, None)
        if device or switch:
            self.activated.emit(device or None, switch or None)

    def _copy(self):
        """Copy All: copy every issue to the clipboard, one tab-separated line each."""
        QApplication.clipboard().setText("\n".join(self.lines))
        # Shown done: "Copied", in the OK color, for a moment.
        self.copy_button.setText("✓ Copied")
        self.copy_button.setStyleSheet("color: %s; border-color: %s;" % (
            theme.STATUS["ok"], theme.STATUS["ok"]))
        QTimer.singleShot(1500, self._copied_done)

    def _copied_done(self):
        self.copy_button.setText("Copy All")
        self.copy_button.setStyleSheet("")
