"""The Errors window: every problem on the network now, in full, in a window of its own (View →
Errors Window, or from the sidebar). It stays open beside the map and follows each scan;
click a problem to go to its device or switch."""

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QDialog, QHBoxLayout, QHeaderView,
                               QLabel, QPushButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout)

from . import theme

LABELS = {"error": "Error", "warning": "Warning", "info": "Note"}
ORDER = {"error": 0, "warning": 1, "info": 2}


class ErrorsWindow(QDialog):
    activated = Signal(object, object)  # device id, switch id
    showInLog = Signal()

    def __init__(self, parent=None):
        super().__init__(parent, Qt.Window)
        self.setWindowTitle("Errors")
        self.resize(760, 420)
        self.list = QTreeWidget()
        self.list.setHeaderLabels(["Severity", "Where", "Problem"])
        self.list.setRootIsDecorated(False)
        self.list.setWordWrap(True)
        self.list.setUniformRowHeights(False)
        self.list.setSelectionMode(QAbstractItemView.SingleSelection)
        self.list.setTextElideMode(Qt.ElideNone)
        head = self.list.header()
        head.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        head.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        head.setSectionResizeMode(2, QHeaderView.Stretch)
        self.list.itemActivated.connect(self._go)
        self.list.itemClicked.connect(self._go)
        self.summary = QLabel()
        log = QPushButton("Show in Log")
        log.clicked.connect(self.showInLog)
        copy = QPushButton("Copy All")
        copy.clicked.connect(self._copy)
        bar = QHBoxLayout()
        bar.addWidget(self.summary)
        bar.addStretch(1)
        bar.addWidget(copy)
        bar.addWidget(log)
        box = QVBoxLayout(self)
        box.addLayout(bar)
        box.addWidget(self.list, 1)

    def show_model(self, model):
        """The problems of a map, worst first."""
        self.list.clear()
        if not model:
            return
        names = {d["id"]: d["name"] for d in model["devices"]}
        names.update({s["id"]: s["name"] for s in model["switches"]})
        issues = sorted(model["issues"], key=lambda i: ORDER.get(i["severity"], 3))
        bold = QFont()
        bold.setBold(True)
        for issue in issues:
            where = names.get(issue.get("device")) or names.get(issue.get("switch")) or \
                "Network"
            item = QTreeWidgetItem([LABELS.get(issue["severity"], issue["severity"]), where,
                                    issue["text"]])
            if issue["severity"] in ("error", "warning"):
                color = QBrush(QColor(theme.STATUS[issue["severity"]]))
                for column in range(3):
                    item.setForeground(column, color)
                item.setFont(0, bold)
            item.setData(0, Qt.UserRole, (issue.get("device"), issue.get("switch")))
            self.list.addTopLevelItem(item)
        errors = sum(1 for i in issues if i["severity"] == "error")
        warnings = sum(1 for i in issues if i["severity"] == "warning")
        parts = ["<span style='color:%s'>%d error%s</span>" % (
            theme.STATUS["error"], errors, "" if errors == 1 else "s")] if errors else []
        if warnings:
            parts.append("<span style='color:%s'>%d warning%s</span>" % (
                theme.STATUS["warning"], warnings, "" if warnings == 1 else "s"))
        self.summary.setText("  ·  ".join(parts) or "No errors")

    def _go(self, item, _column=0):
        device, switch = item.data(0, Qt.UserRole) or (None, None)
        if device or switch:
            self.activated.emit(device, switch)

    def _copy(self):
        lines = []
        for i in range(self.list.topLevelItemCount()):
            item = self.list.topLevelItem(i)
            lines.append("%s\t%s\t%s" % (item.text(0), item.text(1), item.text(2)))
        QApplication.clipboard().setText("\n".join(lines))
