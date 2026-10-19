"""Small pieces the pages share: the thin bar over a page, its segmented control, and what a
page shows when it has nothing to show."""

from PySide6.QtCore import QEvent, QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import (QButtonGroup, QHBoxLayout, QLabel, QToolButton, QVBoxLayout,
                               QWidget)


class PageBar(QWidget):
    """A thin strip over a page for its few controls (styled by theme.stylesheet as
    #pagebar): no headline text, so the page itself stays what you see."""

    def __init__(self):
        """An empty bar; add the controls to self.row."""
        super().__init__()
        self.setObjectName("pagebar")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.row = QHBoxLayout(self)
        self.row.setContentsMargins(12, 5, 12, 5)
        self.row.setSpacing(0)


class Segmented(QWidget):
    """A small segmented control: one of a few choices. `changed(index)` when one is picked."""

    changed = Signal(int)

    def __init__(self, choices, current=0):
        """A button per (text, tooltip) in choices, the one at `current` picked."""
        super().__init__()
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        self.group = QButtonGroup(self)
        self.buttons = []
        for i, (text, tip) in enumerate(choices):
            button = QToolButton()
            button.setText(text)
            button.setToolTip(tip)
            button.setCheckable(True)
            button.setChecked(i == current)
            button.setFocusPolicy(Qt.NoFocus)
            # The style sheet rounds only the outer corners of the first and last buttons.
            button.setObjectName("first" if i == 0 else "last" if i == len(choices) - 1
                                 else "middle")
            button.setProperty("segment", True)
            self.group.addButton(button, i)
            row.addWidget(button)
            self.buttons.append(button)
        self.group.idClicked.connect(self.changed)


class EmptyState(QWidget):
    """A page with nothing on it: what would be here, and why it isn't, in the middle."""

    def __init__(self, title, detail=""):
        """A headline, and a quieter line or two of detail under it."""
        super().__init__()
        box = QVBoxLayout(self)
        box.addStretch(2)
        self.title = QLabel(title)
        self.title.setObjectName("emptyTitle")
        self.title.setAlignment(Qt.AlignCenter)
        self.detail = QLabel(detail)
        self.detail.setObjectName("emptyDetail")
        self.detail.setAlignment(Qt.AlignCenter)
        self.detail.setWordWrap(True)
        self.detail.setFixedWidth(420)  # wraps to a few even lines
        box.addWidget(self.title)
        box.addSpacing(6)
        box.addWidget(self.detail, 0, Qt.AlignHCenter)
        box.addStretch(3)
        self._fit()

    def _fit(self):
        """Give the detail the height its wrapped lines need."""
        # A wrapped label in an aligned layout item isn't given the height its lines need.
        self.detail.setFixedHeight(self.detail.heightForWidth(self.detail.width()) + 2)

    def changeEvent(self, event):
        """Refit when the text size or theme changes."""
        super().changeEvent(event)
        if event.type() in (QEvent.FontChange, QEvent.StyleChange):
            self._fit()

    def showEvent(self, event):
        """Refit once shown, when the label has its real font."""
        super().showEvent(event)
        self._fit()


class Blinker(QObject):
    """One beat for every error and warning light in the app, so they all flash together:
    `tick(on)` every 0.6 s. Lights draw full when on, dimmed when off."""

    tick = Signal(bool)
    _one = None

    def __init__(self):
        """Start beating; use shared() rather than making another."""
        super().__init__()
        self.on = True
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._beat)
        self.timer.start(600)

    def _beat(self):
        """Flip the lights on or off, everywhere at once."""
        self.on = not self.on
        self.tick.emit(self.on)

    def set_enabled(self, enabled):
        """Settings > Appearance > Flash error and warning lights: off, every light stays on."""
        if enabled and not self.timer.isActive():
            self.timer.start(600)
        elif not enabled and self.timer.isActive():
            self.timer.stop()
            self.on = True
            self.tick.emit(True)

    @classmethod
    def shared(cls):
        """The one Blinker the whole app shares, made the first time it's asked for."""
        if cls._one is None:
            cls._one = cls()
        return cls._one


def empty_model(model):
    """Empty a QStandardItemModel safely. Its clear() deletes the items in C++ behind PySide's
    back: the Python wrappers of items outlive them, and a later object at the same address (a
    map line, say) can come back as one of them. That goes for the header items too, once
    anything has read one (horizontalHeaderItem gives it a wrapper the model keeps alive).
    Taking the rows and the headers out hands every item back to Python, which deletes them
    properly; clear() then has nothing left to delete."""
    while model.rowCount():
        model.takeRow(model.rowCount() - 1)
    for column in range(model.columnCount()):
        model.takeHorizontalHeaderItem(column)
    for row in range(model.rowCount()):
        model.takeVerticalHeaderItem(row)
    model.clear()


def short_issue(text, name=None):
    """A problem in a few words, for a tooltip: its first sentence, without a long list in
    brackets, and without the device's own name in front when the tooltip is already that
    device's. "FOH-CONSOLE sends 6 unicast flows (AMP-MAIN-L, …). A multicast flow would…"
    becomes "Sends 6 unicast flows"."""
    import re
    text = str(text).split(". ")[0].rstrip(".")
    text = re.sub(r"\s*\([^)]{25,}\)", "", text)
    if name and text.startswith(name + " "):
        text = text[len(name) + 1:]
        text = text[:1].upper() + text[1:]
    return text


def issue_lines(issues, colors=None, short_for=None):
    """A device's problems for a tooltip: each on its own line, in its colour. With
    `short_for` (the device's name), each in a few words (short_issue)."""
    from . import theme
    lines = []
    for issue in issues:
        color = theme.STATUS.get(issue["severity"], theme.STATUS["info"])
        text = short_issue(issue["text"], short_for) if short_for else issue["text"]
        text = str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        lines.append("<span style='color:%s'>● %s</span>" % (color, text))
    return "<br>".join(lines)
