"""The results of Network Tools (from the Network Tools menu or a device's shortcut menu):
Ping, Traceroute, Look Up Name and Trace Path, in sequence with the newest at the bottom, like
a terminal's scrollback."""

import time

from PySide6.QtGui import QFontDatabase, QGuiApplication
from PySide6.QtWidgets import (QDialog, QHBoxLayout, QPlainTextEdit, QPushButton,
                               QVBoxLayout)


class ToolsWindow(QDialog):
    """The Network Tools window: each tool's results added at the bottom, kept until cleared."""

    def __init__(self, parent=None):
        """An empty window; add() appends each tool's results."""
        super().__init__(parent)
        self.setWindowTitle("Network Tools")
        self.resize(620, 380)
        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        self.text.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont))
        self.text.setPlaceholderText("Results from Ping, Traceroute, Look Up Name and Trace "
                                     "Path appear here. Choose a tool from the Network Tools "
                                     "menu, or right-click a device.")
        copy = QPushButton("Copy")
        copy.clicked.connect(lambda: QGuiApplication.clipboard().setText(
            self.text.toPlainText()))
        clear = QPushButton("Clear")
        clear.clicked.connect(self.text.clear)
        close = QPushButton("Close")
        close.clicked.connect(self.close)
        buttons = QHBoxLayout()
        buttons.addWidget(copy)
        buttons.addWidget(clear)
        buttons.addStretch(1)
        buttons.addWidget(close)
        box = QVBoxLayout(self)
        box.addWidget(self.text, 1)
        box.addLayout(buttons)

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
