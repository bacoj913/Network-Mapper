"""The results of Network Tools (from the Network Tools menu or a device's shortcut menu):
Ping, Traceroute, Look Up Name and Trace Path, in sequence with the newest at the bottom, like
a terminal's scrollback."""

import time

from PySide6.QtGui import QFontDatabase, QGuiApplication
from PySide6.QtWidgets import QDialog

from .uiload import load_ui


class ToolsWindow(QDialog):
    """The Network Tools window: each tool's results added at the bottom, kept until cleared."""

    def __init__(self, parent=None):
        """An empty window; add() appends each tool's results."""
        super().__init__(parent)
        load_ui(self, "toolswindow")  # (ui/toolswindow.ui: edit it in Qt Designer)
        self.text.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont))
        self.copy_button.clicked.connect(lambda: QGuiApplication.clipboard().setText(
            self.text.toPlainText()))
        self.clear_button.clicked.connect(self.text.clear)
        self.close_button.clicked.connect(self.close)

    def add(self, title, lines):
        """Append a tool's result: its title line (with the time), then its lines."""
        if self.text.toPlainText():
            self.text.appendPlainText("")
        self.text.appendPlainText("%s  %s" % (time.strftime("%H:%M:%S"), title))
        for line in lines:
            self.text.appendPlainText("    " + line)
        # Scroll to the newest result, like a terminal.
        bar = self.text.verticalScrollBar()
        bar.setValue(bar.maximum())

    def show_now(self):
        """Show the window in front of the others."""
        self.show()
        self.raise_()
        self.activateWindow()
