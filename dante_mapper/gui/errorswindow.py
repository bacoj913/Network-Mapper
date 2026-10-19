"""The Errors window: every problem on the network now, in full, in a window of its own (View →
Errors Window, or from the sidebar). It stays open beside the map and follows each scan;
click a problem to go to its device or switch."""

import html

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QApplication, QDialog, QHBoxLayout, QLabel, QPushButton,
                               QTextBrowser, QVBoxLayout)

from . import theme

# Each severity's name in the list, and the order they're listed in (worst first).
LABELS = {"error": "Error", "warning": "Warning", "info": "Note"}
ORDER = {"error": 0, "warning": 1, "info": 2}


class ErrorsWindow(QDialog):
    """The Errors window: a count of errors and warnings, Copy All and Show in Log, then every
    problem, worst first."""

    activated = Signal(object, object)  # device id, switch id
    showInLog = Signal()

    def __init__(self, parent=None):
        """An empty window; show_model() fills it."""
        super().__init__(parent, Qt.Window)
        self.setWindowTitle("Errors")
        self.resize(760, 440)
        # A page, not a list: every problem wraps onto as many lines as it needs, and the
        # device or switch it's about is a link to it.
        self.list = QTextBrowser()
        self.list.setOpenLinks(False)
        self.list.anchorClicked.connect(self._go)
        self.list.setToolTip("Every problem on the network now, worst first: errors in red, "
                             "warnings in amber, notes uncoloured. Click a device or switch's "
                             "name to go to it")
        self.lines = []  # the problems as text, for Copy All
        self.summary = QLabel()
        self.summary.setToolTip("How many errors (red: something's wrong) and warnings (amber: "
                                "worth a look) the network has now")
        log = QPushButton("Show in Log")
        log.setToolTip("Go to the Log page, showing only errors and warnings, with when "
                       "each happened")
        log.clicked.connect(self.showInLog)
        copy = QPushButton("Copy All")
        copy.setToolTip("Copy every problem to the clipboard: severity, where and the problem, "
                        "a line each, separated by tabs (pastes into a spreadsheet)")
        copy.clicked.connect(self._copy)
        bar = QHBoxLayout()
        bar.addWidget(self.summary)
        bar.addStretch(1)
        bar.addWidget(copy)
        bar.addWidget(log)
        box = QVBoxLayout(self)
        box.addLayout(bar)
        box.addWidget(self.list, 1)

    def count(self):
        """How many problems are listed."""
        return len(self.lines)

    def show_model(self, model):
        """The problems of a map, worst first."""
        self.lines = []
        if not model:
            self.list.clear()
            return
        names = {d["id"]: d["name"] for d in model["devices"]}
        names.update({s["id"]: s["name"] for s in model["switches"]})
        issues = sorted(model["issues"], key=lambda i: ORDER.get(i["severity"], 3))
        rows = []
        for issue in issues:
            where = names.get(issue.get("device")) or names.get(issue.get("switch")) or \
                "Network"
            label = LABELS.get(issue["severity"], issue["severity"])
            color = theme.STATUS[issue["severity"]] \
                if issue["severity"] in ("error", "warning") else None
            style = " style='color:%s'" % color if color else ""
            target = "go:%s:%s" % (issue.get("device") or "", issue.get("switch") or "")
            link = "<a href='%s'%s>%s</a>" % (target, style, html.escape(where)) \
                if (issue.get("device") or issue.get("switch")) else html.escape(where)
            rows.append("<tr><td valign=top nowrap%s><b>%s</b></td><td valign=top nowrap>%s"
                        "</td><td valign=top%s>%s</td></tr>" % (
                            style, label, link, style, html.escape(issue["text"])))
            self.lines.append("%s\t%s\t%s" % (label, where, issue["text"]))
        self.list.setHtml("<table cellpadding=5 cellspacing=0 width='100%%'>"
                          "<tr><th align=left nowrap>Severity</th><th align=left nowrap>Where"
                          "</th><th align=left>Problem</th></tr>%s</table>"
                          % "".join(rows) if rows else "<p>No errors.</p>")
        errors = sum(1 for i in issues if i["severity"] == "error")
        warnings = sum(1 for i in issues if i["severity"] == "warning")
        parts = ["<span style='color:%s'>%d error%s</span>" % (
            theme.STATUS["error"], errors, "" if errors == 1 else "s")] if errors else []
        if warnings:
            parts.append("<span style='color:%s'>%d warning%s</span>" % (
                theme.STATUS["warning"], warnings, "" if warnings == 1 else "s"))
        self.summary.setText("  ·  ".join(parts) or "No errors")

    def _go(self, url):
        """A name clicked: its link is "go:<device id>:<switch id>"; go to that one."""
        _, device, switch = (url.toString().split(":", 2) + ["", ""])[:3]
        if device or switch:
            self.activated.emit(device or None, switch or None)

    def _copy(self):
        """Copy All: every problem to the clipboard, a tab-separated line each."""
        QApplication.clipboard().setText("\n".join(self.lines))
