"""The walkthrough: the welcome window offered on the first start, and the tour itself, a few
steps that each point to one part of the window (the rest dimmed) with a short note. Help →
Take the Tour starts it again."""

from PySide6.QtCore import QEvent, QPoint, QRect, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QFrame, QHBoxLayout, QLabel,
                               QPushButton, QVBoxLayout, QWidget)


def steps(window):
    """The tour's steps: [(widget or None, title, text)]. A missing or hidden widget is
    skipped."""
    sidebar = window.status_dock if window.status_dock.isVisible() else None
    details = window.details_dock if window.details_dock.isVisible() else None
    rescan = next((b for b in window.tool_buttons if b.defaultAction() is window.act_rescan),
                  None)
    settings = next((b for b in window.tool_buttons
                     if b.defaultAction() is window.act_settings), None)
    return [
        (None, "Welcome to Network Mapper",
         "Network Mapper finds the audio devices, switches and computers on your network and "
         "draws them on one map, with the problems it finds. This tour shows where things "
         "are. It takes a minute."),
        (window.pages, "Pages",
         "Network is the map. Devices lists every device, Flows the audio routing, "
         "Connections the subscriptions, Clock the PTP clocks, Config the switches' and "
         "devices' settings, and Log what changed."),
        (window.view, "The Map",
         "Each switch is a card with the devices on its ports. Click a device to see its "
         "details; right-click it for more. Drag the background to move the map; pinch or "
         "scroll to zoom."),
        (sidebar, "Sidebar",
         "Errors and warnings first, then your groups and every device by kind. Click one to "
         "find it on the map."),
        (details, "Details",
         "Everything known about the selected device: addresses, switch port, clock, "
         "channels and its problems."),
        (rescan, "Rescan",
         "Scan the network again. Changes between scans are recorded in the Log."),
        (window.iface_box, "Network Card",
         "The network card (or cards) the app scans on. Choose the one on your audio "
         "network."),
        (settings, "Settings",
         "Scan options, switch logins, map and appearance settings. Help → Take the Tour "
         "shows this tour again."),
    ]


class Welcome(QDialog):
    """The first start: a welcome, and the offer of the tour."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Welcome to Network Mapper")
        box = QVBoxLayout(self)
        head = QLabel("<b>Welcome to Network Mapper</b>")
        head.setTextFormat(Qt.RichText)
        box.addWidget(head)
        text = QLabel("Would you like a short tour of the window? You can take it at any "
                      "time from Help → Take the Tour.")
        text.setWordWrap(True)
        box.addWidget(text)
        buttons = QDialogButtonBox()
        self.take = buttons.addButton("Take the Tour", QDialogButtonBox.AcceptRole)
        buttons.addButton("Not Now", QDialogButtonBox.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        self.take.setDefault(True)
        box.addWidget(buttons)


class Tour(QWidget):
    """The tour, drawn over the main window: the step's part of the window is left bright,
    the rest dimmed, and a card beside it says what it is. Back, Next (Done at the end), Skip
    Tour; Esc ends it. `finished` when it ends."""

    finished = Signal()

    def __init__(self, window):
        super().__init__(window)
        self.window_ = window
        self.steps = [s for s in steps(window)
                      if s[0] is None or (s[0].isVisible() and s[0].width() > 0)]
        self.index = 0
        self.setAttribute(Qt.WA_TransparentForMouseEvents, False)
        self.setFocusPolicy(Qt.StrongFocus)
        self.card = QFrame(self)
        self.card.setObjectName("tourCard")
        self.card.setStyleSheet(
            "QFrame#tourCard { background: palette(window); border: 1px solid "
            "palette(highlight); border-radius: 8px; }")
        lay = QVBoxLayout(self.card)
        self.title = QLabel()
        self.title.setTextFormat(Qt.RichText)
        lay.addWidget(self.title)
        self.text = QLabel()
        self.text.setWordWrap(True)
        self.text.setFixedWidth(320)
        lay.addWidget(self.text)
        row = QHBoxLayout()
        self.count = QLabel()
        row.addWidget(self.count)
        row.addStretch(1)
        self.skip = QPushButton("Skip Tour")
        self.skip.clicked.connect(self.end)
        row.addWidget(self.skip)
        self.back = QPushButton("Back")
        self.back.clicked.connect(lambda: self.show_step(self.index - 1))
        row.addWidget(self.back)
        self.next = QPushButton("Next")
        self.next.setDefault(True)
        self.next.clicked.connect(self._next)
        row.addWidget(self.next)
        lay.addLayout(row)
        window.installEventFilter(self)

    def start(self):
        self.setGeometry(window_rect(self.window_))
        self.show()
        self.raise_()
        self.setFocus()
        self.show_step(0)

    def target_rect(self):
        widget = self.steps[self.index][0]
        if widget is None:
            return QRect()
        top_left = widget.mapTo(self.window_, QPoint(0, 0))
        return QRect(top_left, widget.size()).adjusted(-4, -4, 4, 4)

    def show_step(self, index):
        self.index = max(0, min(index, len(self.steps) - 1))
        _, name, text = self.steps[self.index]
        self.title.setText("<b>%s</b>" % name)
        self.text.setText(text)
        self.count.setText("%d of %d" % (self.index + 1, len(self.steps)))
        self.back.setEnabled(self.index > 0)
        self.next.setText("Done" if self.index == len(self.steps) - 1 else "Next")
        self.card.adjustSize()
        self._place_card()
        self.update()

    def _place_card(self):
        """The card beside its part of the window (below, else above, else inside), within
        the window; the welcome step's card centered."""
        area, card = self.rect(), self.card.size()
        target = self.target_rect()
        if target.isNull():
            pos = area.center() - QPoint(card.width() // 2, card.height() // 2)
        else:
            x = min(max(target.left(), 12), area.width() - card.width() - 12)
            if target.bottom() + 12 + card.height() < area.height():
                y = target.bottom() + 12
            elif target.top() - 12 - card.height() > 0:
                y = target.top() - 12 - card.height()
            else:
                y = target.top() + 12
                x = min(max(target.center().x() - card.width() // 2, 12),
                        area.width() - card.width() - 12)
            pos = QPoint(x, y)
        self.card.move(pos)

    def _next(self):
        if self.index >= len(self.steps) - 1:
            self.end()
        else:
            self.show_step(self.index + 1)

    def end(self):
        self.window_.removeEventFilter(self)
        self.hide()
        self.finished.emit()
        self.deleteLater()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.end()
        elif event.key() in (Qt.Key_Right, Qt.Key_Return, Qt.Key_Enter):
            self._next()
        elif event.key() == Qt.Key_Left:
            self.show_step(self.index - 1)
        else:
            super().keyPressEvent(event)

    def eventFilter(self, watched, event):
        if watched is self.window_ and event.type() == QEvent.Resize:
            self.setGeometry(window_rect(self.window_))
            self._place_card()
        return False

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            dim = QPainterPath()
            dim.addRect(self.rect())
            target = self.target_rect()
            if not target.isNull():
                hole = QPainterPath()
                hole.addRoundedRect(target, 6, 6)
                dim = dim.subtracted(hole)
            p.fillPath(dim, QColor(0, 0, 0, 150))
            if not target.isNull():
                p.setPen(self.palette().highlight().color())
                p.drawRoundedRect(target, 6, 6)


def window_rect(window):
    """The main window's whole inside, menu bar aside (the overlay's place)."""
    return QRect(QPoint(0, 0), window.size())
