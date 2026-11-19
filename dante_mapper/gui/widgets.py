"""Small components shared by the pages: the narrow bar above a page, its segmented control,
and the empty state a page shows when it has no content."""

from PySide6.QtCore import QEvent, QObject, QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QButtonGroup, QHBoxLayout,
                               QLabel, QMenu, QSizePolicy, QTableView, QToolButton,
                               QVBoxLayout, QWidget)


class PageBar(QWidget):
    """A narrow strip above a page for its few controls (styled by theme.stylesheet as
    #pagebar): it has no title text, so that the page's content remains the focus."""

    def __init__(self):
        """An empty bar; add the controls to self.row."""
        super().__init__()
        self.setObjectName("pagebar")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.row = QHBoxLayout(self)
        self.row.setContentsMargins(12, 5, 12, 5)
        self.row.setSpacing(0)


class SelectableText(QObject):
    """Installed on the application: the text in every window can be selected and copied.
    Each plain label (QLabel itself, not a label used as a control) becomes selectable with
    the mouse (its links still work); each table that took one row at a time takes several
    (Shift- and Command-click; Edit → Select All), so Copy can take them all."""

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Polish:
            if type(obj) is QLabel:
                flags = obj.textInteractionFlags()
                if not flags & Qt.TextSelectableByMouse:
                    obj.setTextInteractionFlags(flags | Qt.TextSelectableByMouse)
            elif isinstance(obj, QTableView) and \
                    obj.selectionMode() == QAbstractItemView.SingleSelection:
                obj.setSelectionMode(QAbstractItemView.ExtendedSelection)
        return False


def table_text(view):
    """A table's selected rows (else its current row) as text: a line per row, its columns
    separated by tabs, as a spreadsheet pastes them."""
    model = view.model()
    rows = sorted({i.row() for i in view.selectionModel().selectedIndexes()}) \
        if view.selectionModel() else []
    if not rows and view.currentIndex().isValid():
        rows = [view.currentIndex().row()]
    columns = [c for c in range(model.columnCount()) if not view.isColumnHidden(c)]
    return "\n".join("\t".join(str(model.index(r, c).data() or "") for c in columns)
                     for r in rows)


class Segmented(QWidget):
    """A small segmented control for one of a few choices; emits `changed(index)` on a choice."""

    changed = Signal(int)

    def __init__(self, choices, current=0):
        """A button per (text, tooltip) in choices, with the one at `current` selected."""
        super().__init__()
        # Never wider than its buttons: a layout that gave it more width spread the spare
        # width between them as gaps.
        self.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        row = QHBoxLayout(self)
        # (Room for the selected button's outline, which the Mac's style draws a pixel or two
        # past the button: at the last button it was cut off.)
        row.setContentsMargins(1, 1, 2, 1)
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
            # The window's font, set on the button: a Mac gives tool buttons a smaller one, and
            # the restyle on each click (_mark_neighbor) must not change it.
            button.setFont(QApplication.font())
            self.group.addButton(button, i)
            row.addWidget(button)
            self.buttons.append(button)
        self.group.idClicked.connect(self.changed)
        # » : the buttons that do not fit (overflow=True), as a menu, like a Mac toolbar's.
        self.more = QToolButton()
        self.more.setText("»")
        self.more.setToolTip("More")
        self.more.setCheckable(True)
        self.more.setFocusPolicy(Qt.NoFocus)
        self.more.setObjectName("last")
        self.more.setProperty("segment", True)
        self.more.setFont(QApplication.font())
        self.more.setPopupMode(QToolButton.InstantPopup)
        self.more.setProperty("more", True)  # (no menu arrow beside the »: theme.stylesheet)
        self.more.setMenu(QMenu(self.more))
        self.more.menu().aboutToShow.connect(self._fill_more)
        self.more.hide()
        row.addWidget(self.more)
        row.addStretch(1)  # (spare width at the end, not between the buttons)
        self.overflow = False
        self.group.idToggled.connect(lambda *_: self._mark_more())
        # The chosen button's left edge is the line its neighbor draws (the buttons share
        # their dividers): drawn in the chosen color, so the chosen button is outlined on
        # every side.
        self.group.idToggled.connect(lambda *_: self._mark_neighbor())
        self._mark_neighbor()

    def _mark_neighbor(self):
        visible = ([b for b in self.buttons if not b.isHidden()] or self.buttons) + \
            ([self.more] if not self.more.isHidden() else [])
        for i, b in enumerate(visible):
            on = i + 1 < len(visible) and visible[i + 1].isChecked()
            if bool(b.property("beforeChecked")) != on:
                b.setProperty("beforeChecked", on)
                b.style().unpolish(b)
                b.style().polish(b)

    def set_overflow(self, on=True):
        """Put the buttons that do not fit into a » menu instead of asking for their width."""
        self.overflow = on
        self.updateGeometry()

    def set_ring(self, on=True):
        """The chosen button outlined in the accent color (a ring), not filled with it."""
        for b in self.buttons + [self.more]:
            b.setProperty("ring", on)
            b.style().unpolish(b)
            b.style().polish(b)

    def minimumSizeHint(self):
        if not self.overflow or not self.buttons:
            return super().minimumSizeHint()
        return QSize(self.buttons[0].sizeHint().width() + self.more.sizeHint().width() + 3,
                     super().minimumSizeHint().height())

    def sizeHint(self):
        if not self.overflow:
            return super().sizeHint()
        width = sum(b.sizeHint().width() for b in self.buttons) + 3
        return QSize(width, super().sizeHint().height())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.overflow:
            self._fit(event.size().width())

    def _fit(self, width):
        """Show the buttons that fit in `width`, the others in the » menu."""
        room = width - 3
        total = sum(b.sizeHint().width() for b in self.buttons)
        cut = total > room
        if cut:
            room -= self.more.sizeHint().width()
        used = 0
        for i, b in enumerate(self.buttons):
            w = b.sizeHint().width()
            fits = not cut or used + w <= room or i == 0
            b.setVisible(fits)
            used += w if fits else 0
        self.more.setVisible(cut)
        last = max((i for i, b in enumerate(self.buttons) if not b.isHidden()), default=0)
        for i, b in enumerate(self.buttons):
            name = "first" if i == 0 else "last" if i == last and not cut else "middle"
            if b.objectName() != name:
                b.setObjectName(name)
                b.style().unpolish(b)
                b.style().polish(b)
        self._mark_more()
        self._mark_neighbor()

    def _mark_more(self):
        """» shows as chosen when the chosen section is in its menu."""
        chosen = self.group.checkedButton()
        self.more.setChecked(bool(chosen is not None and chosen.isHidden() and
                                  not self.more.isHidden()))
        self._mark_neighbor()

    def _fill_more(self):
        menu = self.more.menu()
        menu.clear()
        for i, b in enumerate(self.buttons):
            if b.isHidden():
                act = menu.addAction(b.text(), lambda i=i: self.choose(i))
                act.setCheckable(True)
                act.setChecked(b.isChecked())
                act.setToolTip(b.toolTip())
        self._mark_more()

    def choose(self, index):
        """Choose a button (from the » menu): as a click on it."""
        self.buttons[index].setChecked(True)
        self.changed.emit(index)
        self._mark_more()


class EmptyState(QWidget):
    """An empty page: what would appear here, and why it does not, centered."""

    def __init__(self, title, detail=""):
        """A title, and a line or two of secondary detail below it."""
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
        self.detail.setFixedWidth(420)  # wraps to a few lines of even length
        box.addWidget(self.title)
        box.addSpacing(6)
        box.addWidget(self.detail, 0, Qt.AlignHCenter)
        box.addStretch(3)
        self._fit()

    def _fit(self):
        """Give the detail the height its wrapped lines need."""
        # A wrapped label in an aligned layout item is not given the height its lines need.
        self.detail.setFixedHeight(self.detail.heightForWidth(self.detail.width()) + 2)

    def changeEvent(self, event):
        """Fit again when the text size or theme changes."""
        super().changeEvent(event)
        if event.type() in (QEvent.FontChange, QEvent.StyleChange):
            self._fit()

    def showEvent(self, event):
        """Fit again once shown, when the label has its actual font."""
        super().showEvent(event)
        self._fit()


class Blinker(QObject):
    """A single beat for every error and warning light in the app, so that they all flash
    together: `tick(on)` every 0.6 s. Lights are drawn at full strength when on, dimmed when
    off."""

    tick = Signal(bool)
    _one = None

    def __init__(self):
        """Start the beat; use shared() instead of creating another instance."""
        super().__init__()
        self.on = True
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._beat)
        self.timer.start(600)

    def _beat(self):
        """Switch the lights on or off, everywhere at once."""
        self.on = not self.on
        self.tick.emit(self.on)

    def set_enabled(self, enabled):
        """Settings → Appearance → Flash error and warning lights: when off, lights stay lit."""
        if enabled and not self.timer.isActive():
            self.timer.start(600)
        elif not enabled and self.timer.isActive():
            self.timer.stop()
            self.on = True
            self.tick.emit(True)

    @classmethod
    def shared(cls):
        """The single Blinker the whole app shares, created when first requested."""
        if cls._one is None:
            cls._one = cls()
        return cls._one


def number_box(box, width=None):
    """A spin box styled like the text fields: the theme's padding does not reach the text
    inside a spin box, so its margin is set here; `width` keeps a number from spanning a page.
    Returns the box."""
    box.lineEdit().setTextMargins(5, 0, 0, 0)
    if width:
        box.setFixedWidth(width)
    return box


def finish_editing(window):
    """Finish the typing in a table cell that is still being edited in `window`, so that
    it is read with the rest. (On a Mac a button takes no keyboard focus: clicking Save or OK
    leaves the cell's editor open, and its text unsaved.)"""
    from PySide6.QtWidgets import QAbstractItemView, QApplication
    focus = QApplication.focusWidget()
    if focus is not None and window.isAncestorOf(focus):
        focus.clearFocus()  # (an item editor saves its text when it loses focus)
    for view in window.findChildren(QAbstractItemView):
        if view.state() == QAbstractItemView.EditingState:
            index = view.currentIndex()
            view.setCurrentIndex(view.model().index(-1, -1) if view.model() else index)
            view.setCurrentIndex(index)


def empty_model(model):
    """Empty a QStandardItemModel safely. Its clear() deletes the items in C++ without
    PySide's knowledge: the Python wrappers of the items outlive them, and a later object at the
    same address (a map line, for example) can be returned as one of them. The same applies to
    header items once anything has read one (horizontalHeaderItem gives it a wrapper that the
    model keeps alive). Taking the rows and headers out returns every item to Python, which
    deletes them correctly; clear() then has nothing left to delete."""
    while model.rowCount():
        model.takeRow(model.rowCount() - 1)
    for column in range(model.columnCount()):
        model.takeHorizontalHeaderItem(column)
    for row in range(model.rowCount()):
        model.takeVerticalHeaderItem(row)
    model.clear()


def short_issue(text, name=None):
    """An issue in a few words, for a tooltip: its first sentence, without a long list in
    parentheses, and without the device's own name at the start when the tooltip already
    belongs to that device. "FOH-CONSOLE sends 6 unicast flows (AMP-MAIN-L, …). A multicast
    flow would…" becomes "Sends 6 unicast flows"."""
    import re
    text = str(text).split(". ")[0].rstrip(".")
    text = re.sub(r"\s*\([^)]{25,}\)", "", text)
    if name and text.startswith(name + " "):
        text = text[len(name) + 1:]
        text = text[:1].upper() + text[1:]
    return text


def issue_lines(issues, colors=None, short_for=None):
    """A device's issues for a tooltip: each on its own line, in its color. With `short_for`
    (the device's name), each is shortened to a few words (short_issue)."""
    from . import theme
    lines = []
    for issue in issues:
        color = theme.STATUS.get(issue["severity"], theme.STATUS["info"])
        text = short_issue(issue["text"], short_for) if short_for else issue["text"]
        text = str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        lines.append("<span style='color:%s'>● %s</span>" % (color, text))
    return "<br>".join(lines)
