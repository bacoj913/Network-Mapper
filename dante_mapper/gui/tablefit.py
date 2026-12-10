"""Table columns fitted to the window: no sideways scrolling unless the user widens a column.

Every column can be resized by dragging its header edge. By default the columns are sized to
their contents and, when that is wider than the table, narrowed so that the table fits (the
widest first); text that does not fit is elided and shown in full in a tooltip. Once the user
resizes a column, the widths are kept and the table scrolls sideways if needed. Right-click the
header and choose Fit Columns to Window to return to the fitted widths.

The widths stay where they are when the table is refilled (a rescan, a live update): they
are fitted again only when the table's width or its columns change, when it gets its first
rows or twice as many rows as at the last fit (a scan filling it), or on Fit Columns to
Window. So the columns do not move with every update.
"""

from PySide6.QtCore import QEvent, QObject, QTimer, Qt
from PySide6.QtGui import QFont, QFontMetrics, QGuiApplication
from PySide6.QtWidgets import QHeaderView, QMenu, QToolTip

MIN_COLUMN = 60  # px: a fitted column is never narrowed below this (or its contents' width)
FIRST_COLUMN = 160  # px: the same for the first column (usually the name)
CELL_PADDING = 14  # px: the space a cell's text needs beyond its own width
HEADER_PADDING = 24  # px: a heading's beyond its text (8 px each side, its border, a margin)
ICON_SPACE = 22  # px: the space taken by a cell's icon


def fit_widths(natural, width, floors=None):
    """The column widths that fit `width`. Too wide: the widest columns are narrowed first, to
    the same width, but none below its floor (`floors`, else MIN_COLUMN or its natural width).
    Narrower: the spare width is added to the last column."""
    widths = list(natural)
    if not widths:
        return widths
    floors = [min(w, f) for w, f in zip(widths, floors or [MIN_COLUMN] * len(widths))]
    over = sum(widths) - width
    if over <= 0:
        widths[-1] -= over
        return widths
    if sum(floors) > width:  # (even the floors do not fit: every column in proportion)
        return [f * width // sum(floors) for f in floors]

    def at(level):
        return [max(f, min(w, level)) for w, f in zip(widths, floors)]

    low, high = 0, max(widths)  # the widest a column may be: the largest level that fits
    while low < high:
        level = (low + high + 1) // 2
        if sum(at(level)) <= width:
            low = level
        else:
            high = level - 1
    return at(low)


def header_width(table, column):
    """The width the column's heading needs (its text, without room for the sort arrow)."""
    text = table.model().headerData(column, Qt.Horizontal)
    font = QFont(table.horizontalHeader().font())
    font.setWeight(QFont.DemiBold)  # (as the style sheet draws headings: font-weight 600)
    return QFontMetrics(font).horizontalAdvance(str(text or "")) + HEADER_PADDING


def cell_overflows(table, index):
    """True if the cell's text is wider than its column."""
    text = index.data(Qt.DisplayRole)
    if text is None or str(text) == "":
        return False
    font = index.data(Qt.FontRole) or table.font()
    need = QFontMetrics(font).horizontalAdvance(str(text)) + CELL_PADDING
    if index.data(Qt.DecorationRole) is not None:
        need += ICON_SPACE
    return need > table.visualRect(index).width()


class Fitter(QObject):
    """Keeps one table's columns fitted (see the module's description). `caps` maps a column
    to the most width its contents are given when fitting; `page` is True for a table that is
    sized by its page (the page scrolls, not the table)."""

    def __init__(self, table, caps=None, page=False, floors=None):
        super().__init__(table)
        self.table = table
        self.caps = caps or (lambda column: None)
        # (a column's own least width, for a column of drop-downs that is unreadable narrower)
        self.floors = floors or (lambda column: None)
        self.page = page
        self.user_sized = False
        self.fitting = False
        self.width = None  # the width to fit; None: the table's own viewport
        header = table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.Interactive)
        header.setStretchLastSection(False)
        header.sectionResized.connect(self._resized)
        header.setContextMenuPolicy(Qt.CustomContextMenu)
        header.customContextMenuRequested.connect(self._header_menu)
        table.viewport().installEventFilter(self)
        # A drag on the header's edge: only then is a resized column the user's (a click
        # elsewhere, such as on a page's button, can resize the columns while the mouse is
        # down).
        self.dragging = False
        # (kept: while the table is deleted, its header can still send events, and the table
        # can no longer be asked for its header)
        self.header_area = header.viewport()
        self.header_area.installEventFilter(self)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(0)
        self.timer.timeout.connect(self.refit)
        self.model = None
        # Each column's width by its heading: a table refilled with the same headings (its
        # model emptied, then filled again) keeps them, instead of showing the default widths
        # until it is fitted again (the columns would flash).
        self.widths = {}
        self.fitted = None  # (headings, width, rows) of the last fit with rows
        self.watch_model()

    def watch_model(self):
        """Refit when rows are added, removed or replaced."""
        model = self.table.model()
        if model is None or model is self.model:
            return
        self.model = model
        for signal in (model.rowsInserted, model.rowsRemoved, model.modelReset,
                       model.columnsInserted, model.columnsRemoved):
            signal.connect(self.schedule)
        model.headerDataChanged.connect(self._restore)

    def _heading(self, column):
        return self.table.model().headerData(column, Qt.Horizontal)

    def _remember(self):
        header = self.table.horizontalHeader()
        for c in range(header.count()):
            self.widths[self._heading(c)] = header.sectionSize(c)

    def _restore(self, orientation, first, last):
        """Headings set again (a refill): their columns take their earlier widths at once."""
        if orientation != Qt.Horizontal:
            return
        header = self.table.horizontalHeader()
        self.fitting = True
        try:
            for c in range(first, min(last, header.count() - 1) + 1):
                width = self.widths.get(self._heading(c))
                if width and header.sectionSize(c) != width:
                    header.resizeSection(c, width)
        finally:
            self.fitting = False

    def schedule(self, *_args):
        """Refit once the current changes are done."""
        if not self.page:
            self.timer.start()

    def reset(self):
        """Return to the fitted widths (a new switch, or Fit Columns to Window)."""
        self.user_sized = False
        self.refit(force=True)

    def _needed(self, shown, rows):
        """Whether the columns need fitting again (see the module's description)."""
        if self.fitted is None:
            return True
        headings, width, fitted_rows = self.fitted
        return headings != tuple(self._heading(c) for c in shown) or \
            width != self.available() or (rows and rows >= 2 * max(1, fitted_rows))

    def refit(self, width=None, force=False):
        """Size the columns: fitted to the width unless the user has resized them; with the
        same columns, width and about as many rows as at the last fit, they stay as they
        are (unless `force`)."""
        if width is not None:
            self.width = width
        table = self.table
        header = table.horizontalHeader()
        shown = [c for c in range(header.count()) if not table.isColumnHidden(c)]
        if not shown:
            return
        rows = table.model().rowCount() if table.model() is not None else 0
        if not force and not self._needed(shown, rows):
            self._scrolling()
            return
        self.fitting = True
        try:
            if self.user_sized:
                widths = [header.sectionSize(c) for c in shown]
            else:
                widths = []
                for c in shown:
                    # (never below the header's smallest section: a narrower fit would
                    # be widened again, and the columns would no longer fit)
                    natural = max(table.sizeHintForColumn(c), header_width(table, c),
                                  header.minimumSectionSize())
                    cap = self.caps(c)
                    widths.append(min(natural, cap) if cap else natural)
            available = self.available()
            if not self.user_sized or sum(widths) < available:
                # (a heading is never cut: a column is at least as wide as its heading)
                floors = [self.floors(c) or max(FIRST_COLUMN if i == 0 else MIN_COLUMN,
                                                header_width(table, c))
                          for i, c in enumerate(shown)]
                widths = fit_widths(widths, available, floors)
            for c, w in zip(shown, widths):
                header.resizeSection(c, w)
        finally:
            self.fitting = False
        self._remember()
        if rows:
            self.fitted = (tuple(self._heading(c) for c in shown), self.available(), rows)
        self._scrolling()

    def available(self):
        """The width the columns are fitted to."""
        if self.width is not None:
            return max(0, self.width - 2 * self.table.frameWidth())
        return self.table.viewport().width()

    def _scrolling(self):
        """Sideways scrolling only for widths the user chose; a page's table is as wide as its
        columns then, so that the page scrolls."""
        if self.page:
            header = self.table.horizontalHeader()
            total = sum(header.sectionSize(c) for c in range(header.count())
                        if not self.table.isColumnHidden(c))
            self.table.setMinimumWidth(total + 2 * self.table.frameWidth()
                                       if self.user_sized else 0)
        else:
            self.table.setHorizontalScrollBarPolicy(
                Qt.ScrollBarAsNeeded if self.user_sized else Qt.ScrollBarAlwaysOff)

    def _resized(self, *_args):
        """A column resized by the user: keep the widths chosen."""
        # (Hiding a column or a new model resizes sections too: only a drag counts.)
        if not self.fitting and self.dragging and \
                QGuiApplication.mouseButtons() != Qt.NoButton:
            self.user_sized = True
            self._remember()
            self._scrolling()

    def _header_menu(self, pos):
        menu = QMenu(self.table)
        action = menu.addAction("Fit Columns to Window")  # (to the contents now shown)
        action.triggered.connect(self.reset)
        menu.exec(self.table.horizontalHeader().viewport().mapToGlobal(pos))

    def eventFilter(self, watched, event):
        """Refit when the table's width changes; show the full text of a cut-off cell."""
        kind = event.type()
        if watched is self.header_area:
            if kind == QEvent.MouseButtonPress:
                self.dragging = True
            elif kind == QEvent.MouseButtonRelease:
                self.dragging = False
            return False
        if kind == QEvent.Resize and not self.page and \
                event.size().width() != event.oldSize().width():
            self.schedule()
        elif kind == QEvent.ToolTip:
            index = self.table.indexAt(event.pos())
            if index.isValid() and index.data(Qt.ToolTipRole) is None:
                if cell_overflows(self.table, index):
                    QToolTip.showText(event.globalPos(), str(index.data(Qt.DisplayRole)),
                                      self.table.viewport())
                else:
                    QToolTip.hideText()
                    event.ignore()
                return True
        return False


def fit(table, caps=None, page=False, floors=None):
    """Keep this table's columns fitted to its width. Returns the Fitter. `floors(column)`: a
    column's least width (None: its heading's width, at least MIN_COLUMN)."""
    fitter = Fitter(table, caps, page, floors)
    table.fitter = fitter
    if not page:
        fitter.schedule()
    return fitter
