"""The Offline and Online window: the design (offline) and the network (online) compared as a
three-way merge (resolve.py), page by page, with Push or Pull chosen for each difference.

    Devices            each offline device and the online device it is (type part of a
                       name, or open the list); Keep / Remove one not found online, Add /
                       Ignore one only online
    Routing, Device    two panes, Offline and Online, scrolled together, with an Action
    Settings, Switch   column: Push | Pull for each difference (green: the side that
    Settings,          changed; red: what it replaces; orange: changed on both sides, a
    Intercom Settings  conflict; violet: a choice that differs from Merge)

Stay Offline closes it (Esc too); Go Online… confirms what will be pushed and pulled, then
accepts. Its size and position are kept between uses.

With `edits` it reviews intercom changes made in the Config tab instead: Changed and Online,
Send | Keep for each change, Keep Editing and Send…

A route to a device not on the network is Waiting: Keep holds it in the design and offers it
again when a later scan finds the device; Pull drops it. With `waiting` the window shows only
such routes, now ready: Push | Skip for each, Later and Push…"""

from PySide6.QtCore import QSettings, Qt
from PySide6.QtGui import QBrush, QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import (QAbstractItemView, QButtonGroup, QCheckBox, QComboBox,
                               QCompleter, QDialog, QHBoxLayout, QHeaderView, QLabel,
                               QListWidget, QListWidgetItem, QMessageBox, QPushButton,
                               QSplitter, QStackedWidget, QStyledItemDelegate, QTableWidget,
                               QTableWidgetItem, QToolButton, QVBoxLayout, QWidget)

from .. import resolve, routes
from . import theme

GREEN, RED, ORANGE, VIOLET = "#2ea043", "#da3633", "#db6d28", "#a371f7"
ROW = 22
UNCHANGED = {"Devices": "Show matched devices", "Routing": "Show unchanged routes",
             "Device Settings": "Show unchanged settings",
             "Switch Settings": "Show unchanged settings",
             "Intercom Settings": "Show unchanged settings"}
FIRST = {"Routing": "Channel"}
# The window's words: going online, or reviewing the Config tab's intercom changes.
WORDS = {False: {"title": "Offline and Online: %s%s", "offline": "Offline", "push": "Push",
                 "pull": "Pull", "push_all": "Push All", "pull_all": "Pull All",
                 "stay": "Stay Offline", "go": "Go Online…"},
         True: {"title": "Intercom Changes%s%s", "offline": "Changed", "push": "Send",
                "pull": "Keep", "push_all": "Send All", "pull_all": "Keep All",
                "stay": "Keep Editing", "go": "Send…"},
         "waiting": {"title": "Waiting Routes%s%s", "offline": "Waiting", "push": "Push",
                     "pull": "Skip", "push_all": "Push All", "pull_all": "Skip All",
                     "stay": "Later", "go": "Push…"}}
GRAY = "#8b949e"


def _brush(color, alpha):
    col = QColor(color)
    col.setAlpha(alpha)
    return QBrush(col)


def _choice_buttons(names, chosen, on_choose, conflict=False, override=False, enabled=None):
    """A small segmented control (Push | Pull, Keep | Remove, Add | Ignore) for one row."""
    c = theme.colors(theme.is_dark())
    box = QWidget()
    lay = QHBoxLayout(box)
    lay.setContentsMargins(6, 0, 4, 0)
    lay.setSpacing(0)
    lay.setAlignment(Qt.AlignVCenter)
    group = QButtonGroup(box)
    fill = VIOLET if override else c["accent"].name()
    edge = ORANGE if conflict and not chosen else c["border"].name()
    for i, (key, text) in enumerate(names):
        b = QToolButton()
        b.setText(text)
        b.setCheckable(True)
        b.setChecked(key == chosen)
        b.setFixedHeight(16)
        b.setMinimumWidth(42)
        b.setFocusPolicy(Qt.NoFocus)
        corners = ("border-top-left-radius: 4px; border-bottom-left-radius: 4px;" if i == 0
                   else "border-top-right-radius: 4px; border-bottom-right-radius: 4px; "
                        "border-left-width: 0;")
        b.setStyleSheet(
            "QToolButton { font-size: 10px; padding: 0px 6px; border: 1px solid %s; "
            "background: %s; color: %s; %s } QToolButton:checked { background: %s; "
            "border-color: %s; color: white; } QToolButton:disabled { color: %s; }"
            % (edge, c["panel"].name(), c["text"].name(), corners, fill, fill,
               c["faint"].name()))
        if enabled is not None and not enabled.get(key, True):
            b.setEnabled(False)
            b.setToolTip("This setting cannot be changed from here")
        elif conflict and not chosen:
            b.setToolTip("Changed on both sides: choose Push or Pull")
        elif override and key == chosen:
            b.setToolTip("Push overwrites the change made online" if key == "push" else
                         "Pull overwrites the change made offline")
        b.clicked.connect(lambda _=False, k=key: on_choose(k))
        group.addButton(b)
        lay.addWidget(b)
    lay.addStretch(1)
    box.setFixedHeight(ROW)
    return box


class _Table(QTableWidget):
    """A dense, read-only table: 22 px rows and header, left-aligned header, dividers only
    between real columns."""

    def __init__(self, heads, gutter=False):
        super().__init__(0, len(heads))
        c = theme.colors(theme.is_dark())
        self.setHorizontalHeaderLabels(heads)
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(ROW)
        self.horizontalHeader().setFixedHeight(ROW)
        self.horizontalHeader().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        first = " QHeaderView::section:first { border-right: none; }" if gutter else ""
        self.horizontalHeader().setStyleSheet(
            "QHeaderView::section { border: none; border-bottom: 1px solid %s; "
            "border-right: 1px solid %s; padding: 0px 6px; background: %s; color: %s; "
            "font-weight: 600; } QHeaderView::section:last { border-right: none; }%s"
            % (c["border"].name(), c["border"].name(), c["panel"].name(), c["muted"].name(),
               first))
        self.setShowGrid(False)
        self.setSelectionMode(QAbstractItemView.NoSelection)
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.setFocusPolicy(Qt.NoFocus)
        self.setWordWrap(False)
        self.setFrameShape(QTableWidget.NoFrame)
        self.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)


class _Hatch(QStyledItemDelegate):
    """Nothing on this side: diagonal lines across the whole row."""

    def paint(self, painter, option, index):
        if index.data(Qt.UserRole) == "none":
            painter.save()
            painter.setPen(QPen(theme.colors(theme.is_dark())["faint"], 1))
            r = option.rect
            painter.setClipRect(r)
            painter.setRenderHint(QPainter.Antialiasing, False)
            for x in range(r.left() - r.height(), r.right(), 7):
                painter.drawLine(x, r.bottom(), x + r.height(), r.top())
            painter.restore()
            return
        super().paint(painter, option, index)


class ResolveWindow(QDialog):
    """The Offline and Online window. After exec(): `todo` (resolve.plan) when accepted, and
    `pages`, `chosen` (the device matches)."""

    def __init__(self, design, live, name="The design", scanned="", parent=None, edits=False,
                 waiting=False):
        super().__init__(parent)
        self.design, self.live = design, live
        self.edits = edits
        self.waiting = waiting
        self.name = name
        self.words = w = WORDS["waiting" if waiting else bool(edits)]
        self.chosen = dict((design or {}).get("matches") or {})
        self.todo = None
        self.show_unchanged = False
        self.setWindowTitle(w["title"] % (
            (": " + name if edits and name else name if not edits else ""),
            ", scanned %s" % scanned if scanned else ""))
        self.setMinimumSize(860, 420)
        self.setSizeGripEnabled(True)
        self.setWindowFlags(self.windowFlags() | Qt.WindowMaximizeButtonHint |
                            Qt.WindowMinimizeButtonHint)
        box = QVBoxLayout(self)
        box.setContentsMargins(10, 8, 10, 8)
        box.setSpacing(6)
        head = QHBoxLayout()
        self.title = QLabel()
        head.addWidget(self.title)
        head.addStretch(1)
        self.all_box = QWidget()
        al = QHBoxLayout(self.all_box)
        al.setContentsMargins(0, 0, 0, 0)
        al.setSpacing(0)
        self.all_group = QButtonGroup(self)
        for i, (key, text) in enumerate((("merge", "Merge All"), ("push", w["push_all"]),
                                         ("pull", w["pull_all"]))):
            b = QToolButton()
            b.setText(text)
            b.setCheckable(True)
            b.setProperty("segment", True)
            b.setObjectName("first" if i == 0 else "last" if i == 2 else "middle")
            b.setFixedHeight(22)
            b.clicked.connect(lambda _=False, k=key: self._all(k))
            self.all_group.addButton(b, i)
            al.addWidget(b)
            if edits and key == "merge":
                b.hide()  # (every change is the user's: nothing to merge)
                b.setObjectName("first")
        if edits:
            self.all_group.button(1).setObjectName("first")
        keep = self.all_box.sizePolicy()
        keep.setRetainSizeWhenHidden(True)  # (every page's title line the same height)
        self.all_box.setSizePolicy(keep)
        head.addWidget(self.all_box)
        box.addLayout(head)
        split = QSplitter()
        split.setHandleWidth(1)
        split.setStyleSheet("QSplitter::handle { background: %s; }"
                            % theme.colors(theme.is_dark())["border"].name())
        self.list = QListWidget()
        self.list.setStyleSheet("QListWidget::item { padding: 3px 8px; }")
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setMinimumWidth(210)
        self.list.currentRowChanged.connect(self._show_page)
        split.addWidget(self.list)
        self.stack = QStackedWidget()
        split.addWidget(self.stack)
        split.setStretchFactor(1, 1)
        split.setSizes([210, 890])
        box.addWidget(split, 1)
        bottom = QHBoxLayout()
        self.status = QLabel()
        bottom.addWidget(self.status)
        bottom.addSpacing(16)
        self.unchanged = QCheckBox("Show unchanged settings")
        self.unchanged.toggled.connect(self._toggle_unchanged)
        bottom.addWidget(self.unchanged)
        bottom.addStretch(1)
        stay = QPushButton(w["stay"])
        stay.setToolTip("Close, and keep editing (Esc)" if edits else
                        "Close, and offer these routes again after the next scan (Esc)"
                        if waiting else "Close, and keep working on the design offline (Esc)")
        stay.clicked.connect(self.reject)
        bottom.addWidget(stay)
        self.go = QPushButton(w["go"])
        self.go.setDefault(True)
        self.go.clicked.connect(self._go_online)
        bottom.addWidget(self.go)
        box.addLayout(bottom)
        self.resize(1100, 600)
        self._restore()
        self._recompute()

    # --- window size and position -------------------------------------------------------------
    def _restore(self):
        geometry = QSettings().value("resolve_window")
        if geometry is not None:
            try:
                self.restoreGeometry(geometry)
            except TypeError:
                pass

    def done(self, result):
        QSettings().setValue("resolve_window", self.saveGeometry())
        super().done(result)

    # --- the rows -------------------------------------------------------------------------------
    def _recompute(self, keep=True):
        """Compare again (a device matched differently), keeping the choices made."""
        old = {}
        if keep and getattr(self, "pages", None):
            old = {(r["page"], r.get("group"), r.get("label")): r["choice"]
                   for rows in self.pages.values() for r in rows if r.get("label")}
            old.update({("Devices", resolve._key(r["pair"]["offline"] or r["pair"]["online"]),
                         None): r["choice"] for r in self.pages["Devices"]})
        self.pages = resolve.compare(self.design, self.live, self.chosen)
        for rows in self.pages.values():
            for r in rows:
                key = (r["page"], r.get("group"), r.get("label")) if r.get("label") else \
                    ("Devices", resolve._key(r["pair"]["offline"] or r["pair"]["online"]),
                     None)
                if key in old and r["change"]:
                    r["choice"] = old[key]
        self._fill_list()
        self._update_status()

    def _fill_list(self):
        """The pages with something to review (every page with Show unchanged on), the same
        page kept selected, else the first."""
        current = self.list.currentItem().data(Qt.UserRole) if self.list.currentItem() else None
        self.list.blockSignals(True)
        self.list.clear()
        for page in resolve.PAGES:
            if self.edits and page != "Intercom Settings":
                continue
            if self.waiting and page != "Routing":
                continue
            rows = [r for r in self.pages[page] if r["change"]]
            if not rows and not self.show_unchanged and page != current:
                continue
            conflicts = sum(1 for r in rows if r["change"] == "both" and not r["choice"])
            text = "%d" % len(rows)
            if conflicts:
                text = "%d conflict%s · %s" % (conflicts, "" if conflicts == 1 else "s", text)
            item = QListWidgetItem("%s  (%s)" % (self.name if self.edits else page, text))
            item.setData(Qt.UserRole, page)
            self.list.addItem(item)
        if not self.list.count() and self.edits:
            item = QListWidgetItem("%s  (0)" % self.name)
            item.setData(Qt.UserRole, "Intercom Settings")
            self.list.addItem(item)
        if not self.list.count() and self.waiting:
            item = QListWidgetItem("Routing  (0)")
            item.setData(Qt.UserRole, "Routing")
            self.list.addItem(item)
        if not self.list.count():  # (nothing changed: the Devices page, to check the matches)
            item = QListWidgetItem("Devices  (0)")
            item.setData(Qt.UserRole, "Devices")
            self.list.addItem(item)
        pages = [self.list.item(i).data(Qt.UserRole) for i in range(self.list.count())]
        self.list.blockSignals(False)
        self.list.setCurrentRow(pages.index(current) if current in pages else 0)
        self._show_page()

    def _update_status(self):
        conflicts, changes = resolve.counts(self.pages)
        parts = []
        if conflicts:
            parts.append('<span style="color:%s">%d conflict%s</span>'
                         % (ORANGE, conflicts, "" if conflicts == 1 else "s"))
        parts.append("%d change%s" % (changes, "" if changes == 1 else "s") if changes
                     else "No changes" if self.edits else "Matches the network")
        waits = sum(1 for r in self.pages["Routing"] if r["change"] == "waiting")
        if waits:
            parts.append("%d waiting for a device" % waits)
        self.status.setText(" · ".join(parts))
        self.go.setEnabled(not conflicts)
        self.go.setToolTip("Choose Push or Pull for each conflict first" if conflicts else
                           "Review what will be sent, then send it" if self.edits else
                           "Review what will be pushed and pulled, then go online")

    def _page(self):
        item = self.list.currentItem()
        return item.data(Qt.UserRole) if item else "Devices"

    def _show_page(self, _row=None):
        page = self._page()
        self.title.setText("<b>%s</b>" % (self.name if self.edits else page))
        self.all_box.setVisible(page != "Devices")
        self.unchanged.setText(UNCHANGED.get(page, "Show unchanged settings"))
        while self.stack.count():
            w = self.stack.widget(0)
            self.stack.removeWidget(w)
            w.deleteLater()
        self.stack.addWidget(self._devices_page() if page == "Devices"
                             else self._diff_page(page))
        state = resolve.state(self.pages.get(page) or [])
        self.all_group.setExclusive(False)  # (a mix of choices: none of the three selected)
        for i, key in enumerate(("merge", "push", "pull")):
            self.all_group.button(i).setChecked(state == key)
        self.all_group.setExclusive(state is not None)

    def _toggle_unchanged(self, on):
        self.show_unchanged = on
        self._fill_list()

    def _all(self, how):
        resolve.merge_all({self._page(): self.pages[self._page()]}, how)
        self._fill_list()
        self._update_status()

    def _choose(self, row, choice):
        row["choice"] = choice
        self._fill_list()
        self._update_status()

    # --- Devices --------------------------------------------------------------------------------
    def _devices_page(self):
        t = _Table(["Offline", "Model", "Online", "Action"])
        rows = [r for r in self.pages["Devices"] if r["change"] or self.show_unchanged or
                r["how"] not in ("name", None)]  # (matched by name: shown with Show matched)
        t.setRowCount(len(rows))
        online = sorted(routes.dante_name(d) for d in resolve.audio(self.live).values())
        for r, row in enumerate(rows):
            pair = row["pair"]
            off, on = pair["offline"], pair["online"]
            t.setItem(r, 0, QTableWidgetItem(off["name"] if off else ""))
            model = row["offline_model"] if off else row["online_model"]
            if off and on and row["offline_model"] and row["online_model"] and \
                    row["offline_model"].lower() != row["online_model"].lower():
                model = "%s · online: %s" % (row["offline_model"], row["online_model"])
                item = QTableWidgetItem(model)
                item.setForeground(QColor(ORANGE))
            else:
                item = QTableWidgetItem(model)
            t.setItem(r, 1, item)
            how = {"name": "Matched by name", "mac": "Matched by MAC: renamed online",
                   "chosen": "Matched by you"}.get(row["how"], "Not found online")
            if off:
                combo = QComboBox()
                combo.setEditable(True)
                combo.addItem("")
                combo.addItems(online)
                completer = QCompleter(online, combo)
                completer.setFilterMode(Qt.MatchContains)
                completer.setCaseSensitivity(Qt.CaseInsensitive)
                combo.setCompleter(completer)
                combo.setEditText(routes.dante_name(on) if on else "")
                combo.lineEdit().setPlaceholderText("Not found online")
                combo.setToolTip(how if on else how + ": type a name or choose one")
                if not on:
                    combo.lineEdit().setStyleSheet("color: %s;" % ORANGE)
                combo.activated.connect(
                    lambda _i, k=resolve._key(off), c=combo: self._rematch(k, c.currentText()))
                combo.lineEdit().editingFinished.connect(
                    lambda k=resolve._key(off), c=combo: self._rematch(k, c.currentText()))
                t.setCellWidget(r, 2, combo)
            else:
                item = QTableWidgetItem("%s  (online only)" % routes.dante_name(on))
                item.setForeground(QColor(ORANGE))
                item.setToolTip("Online only: not in the design")
                t.setItem(r, 2, item)
            if row["kind"] == "offline only":
                t.setCellWidget(r, 3, _choice_buttons(
                    (("keep", "Keep"), ("remove", "Remove")), row["choice"],
                    lambda k, x=row: self._choose(x, k)))
            elif row["kind"] == "online only":
                t.setCellWidget(r, 3, _choice_buttons(
                    (("add", "Add"), ("ignore", "Ignore")), row["choice"],
                    lambda k, x=row: self._choose(x, k)))
            t.setRowHeight(r, ROW + 6)
        h = t.horizontalHeader()
        t.setColumnWidth(0, 160)
        t.setColumnWidth(1, 260)
        h.setSectionResizeMode(2, QHeaderView.Stretch)
        t.setColumnWidth(3, 170)
        self._alternate(t)
        return t

    def _rematch(self, offline_key, text):
        """The user matched an offline device to another online one (or none)."""
        have = resolve.audio(self.live)
        key = text.strip().lower()
        new = key if key in have else None
        current = next((r for r in self.pages["Devices"] if r["pair"]["offline"] and
                        resolve._key(r["pair"]["offline"]) == offline_key), None)
        if current and (resolve._key(current["pair"]["online"])
                        if current["pair"]["online"] else None) == new:
            return
        self.chosen[offline_key] = new
        self._recompute()

    # --- the two-pane pages ---------------------------------------------------------------------
    def _diff_page(self, page):
        first = FIRST.get(page, "Setting")
        rows = [r for r in self.pages[page] if r["change"] or self.show_unchanged]
        lines = []  # ("hunk", name) | ("row", row)
        group = None
        for r in rows:
            if r["group"] != group:
                group = r["group"]
                lines.append(("hunk", group))
            lines.append(("row", r))
        holder = QWidget()
        lay = QHBoxLayout(holder)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        split = QSplitter()
        split.setHandleWidth(1)
        split.setStyleSheet("QSplitter::handle { background: %s; }"
                            % theme.colors(theme.is_dark())["border"].name())
        left = self._pane(lines, self.words["offline"], first, "offline")
        right = self._pane(lines, "Online", first, "online")
        split.addWidget(left)
        split.addWidget(right)
        split.setSizes([1, 1])
        acts = self._actions(lines, page)
        for t in (left, right):
            t.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        acts.verticalScrollBar().valueChanged.connect(left.verticalScrollBar().setValue)
        acts.verticalScrollBar().valueChanged.connect(right.verticalScrollBar().setValue)
        for t in (left, right):
            t.wheelEvent = lambda e, a=acts: a.wheelEvent(e)  # (one scroll for all three)
        lay.addWidget(split, 1)
        line = QWidget()
        line.setFixedWidth(1)
        line.setStyleSheet("background: %s;" % theme.colors(theme.is_dark())["border"].name())
        lay.addWidget(line)
        lay.addWidget(acts)
        if not rows:
            empty = QLabel("Offline and online match on this page.")
            empty.setObjectName("emptyDetail")
            empty.setAlignment(Qt.AlignCenter)
            return empty
        return holder

    def _pane(self, lines, side, first, which):
        c = theme.colors(theme.is_dark())
        t = _Table(["", first, side], gutter=True)
        t.setItemDelegate(_Hatch(t))
        t.setRowCount(len(lines))
        bold = QFont()
        bold.setBold(True)
        flip = {"offline": "online", "online": "offline"}
        for r, (kind, value) in enumerate(lines):
            if kind == "hunk":
                t.setSpan(r, 0, 1, 3)
                it = QTableWidgetItem(value)
                it.setFont(bold)
                t.setItem(r, 0, it)
                continue
            row = value
            text = row[which]
            if text is None and row["change"] == "waiting" and which == "online":
                text = "Waiting for %s" % row["waiting"]
            if text is None:
                t.setSpan(r, 0, 1, 3)
                it = QTableWidgetItem("")
                it.setData(Qt.UserRole, "none")
                t.setItem(r, 0, it)
                continue
            change = row["change"]
            if change == "waiting":
                brush, mark = _brush(GRAY, 45), "…" if which == "offline" else ""
            elif change == "both":
                brush, mark = _brush(ORANGE, 70), "!"
            elif change == which:
                brush, mark = _brush(GREEN, 60), "+"
            elif change == flip[which]:
                brush, mark = _brush(RED, 55), "−"
            else:
                brush, mark = None, ""
            for col, cell in enumerate((mark, row["label"], text)):
                it = QTableWidgetItem(cell)
                if change == "waiting":
                    it.setToolTip("%s is not on the network. Keep: offered again when a scan "
                                  "finds it." % row["waiting"])
                if brush is not None:
                    it.setBackground(brush)
                else:
                    it.setForeground(c["muted"])
                t.setItem(r, col, it)
        t.setColumnWidth(0, 18)
        t.setColumnWidth(1, 160)
        t.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self._alternate(t)
        return t

    def _actions(self, lines, page):
        t = _Table(["Action"])
        t.setFixedWidth(110)
        t.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        t.setRowCount(len(lines))
        t.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        for r, (kind, row) in enumerate(lines):
            t.setItem(r, 0, QTableWidgetItem(""))
            if kind != "row" or not row["change"]:
                continue
            if row["change"] == "waiting":
                buttons = _choice_buttons(
                    (("keep", "Keep"), ("pull", self.words["pull"])), row["choice"],
                    lambda k, x=row: self._choose(x, k),
                    override=row["choice"] != "keep")
                buttons.setToolTip("Keep: offered again when a scan finds %s. %s: dropped "
                                   "from the design." % (row["waiting"], self.words["pull"]))
                t.setCellWidget(r, 0, buttons)
                continue
            override = bool(row["choice"]) and row["change"] != "both" and \
                row["choice"] != resolve.default(row["change"])
            t.setCellWidget(r, 0, _choice_buttons(
                (("push", self.words["push"]), ("pull", self.words["pull"])), row["choice"],
                lambda k, x=row: self._choose(x, k), conflict=row["change"] == "both",
                override=override, enabled={"push": bool(row.get("can_push"))}))
        self._alternate(t)
        return t

    @staticmethod
    def _alternate(table):
        """Every other row a shade stronger: its tint, or the alternate base color."""
        alt = theme.colors(theme.is_dark())["alt"]
        for r in range(1, table.rowCount(), 2):
            for col in range(table.columnCount()):
                it = table.item(r, col)
                if it is None:
                    it = QTableWidgetItem("")
                    table.setItem(r, col, it)
                if it.data(Qt.UserRole) == "none":
                    continue
                b = it.background()
                if b.style() == Qt.SolidPattern:
                    color = QColor(b.color())
                    color.setAlpha(min(255, color.alpha() + 28))
                    it.setBackground(QBrush(color))
                elif b.style() == Qt.NoBrush:
                    it.setBackground(QBrush(alt))

    # --- Go Online ------------------------------------------------------------------------------
    def _go_online(self):
        todo = resolve.plan(self.pages, self.live)
        lines = []
        for rx, ch, tx, tx_ch, on in todo["push_routes"]:
            lines.append("Push  %s %s ← %s" % (self._name(rx), ch, "%s %s" % (
                self._name(tx), tx_ch) if on else "nothing"))
        for _ip, name, label, _method, args in todo["push_settings"]:
            lines.append("Push  %s %s: %s" % (name, label, args[-1] if args else ""))
        for _ip, name, label, value, _reading in todo["push_intercom"]:
            lines.append("%s  %s %s: %s" % (self.words["push"], name, label, value))
        if self.edits:
            count = len(todo["push_intercom"])
            box = QMessageBox(self)
            box.setWindowTitle("Send Changes")
            box.setText("%d change%s to send." % (count, "" if count == 1 else "s") if count
                        else "Nothing to send.")
            box.setInformativeText("Each change is recorded in the Log." if count else "")
            box.setDetailedText("\n".join(lines) or "Nothing to change.")
            ok = box.addButton("Send" if count else "Close", QMessageBox.AcceptRole)
            box.addButton("Back", QMessageBox.RejectRole)
            box.setDefaultButton(ok)
            box.exec()
            if box.clickedButton() is ok:
                self.todo = todo
                self.accept()
            return
        if self.waiting:
            count = len(todo["push_routes"])
            box = QMessageBox(self)
            box.setWindowTitle("Push Routes")
            box.setText("%d route%s to push." % (count, "" if count == 1 else "s") if count
                        else "Nothing to push.")
            box.setInformativeText("Each change is recorded in the Log. Skipped routes are "
                                   "not offered again.")
            box.setDetailedText("\n".join(lines) or "Nothing to change.")
            ok = box.addButton("Push" if count else "Close", QMessageBox.AcceptRole)
            box.addButton("Back", QMessageBox.RejectRole)
            box.setDefaultButton(ok)
            box.exec()
            if box.clickedButton() is ok:
                self.todo = todo
                self.accept()
            return
        for route in todo["waiting"]:
            lines.append("Keep  %s %s ← %s %s (waiting)" % (
                route["rx"], route["rx_channel"], route["tx"], route["tx_channel"]))
        for r in todo["pull"]:
            lines.append("Pull  %s %s: %s" % (r["group"], r["label"], r["online"] or "none"))
        for r in todo["devices"]:
            d = r["pair"]["offline"] or r["pair"]["online"]
            lines.append("%s  %s" % ("Remove" if r["choice"] == "remove" else "Add", d["name"]))
        pushes = len(todo["push_routes"]) + len(todo["push_settings"]) + \
            len(todo["push_intercom"])
        pulls = len(todo["pull"]) + len(todo["devices"])
        if pushes and pulls:
            action = "Push and Pull"
            text = "%d to push to the network, %d to pull into the design." % (pushes, pulls)
        elif pushes:
            action = "Push"
            text = "%d to push to the network." % pushes
        elif pulls:
            action = "Pull"
            text = "%d to pull into the design." % pulls
        else:
            action, text = "Go Online", "Nothing to push or pull."
        box = QMessageBox(self)
        box.setWindowTitle("Go Online")
        box.setText(text)
        box.setInformativeText("Each change is recorded in the Log. Sample rate and encoding "
                               "changes restart a device's audio." if pushes else
                               "Each change is recorded in the Log." if pulls else "")
        box.setDetailedText("\n".join(lines) or "Nothing to change.")
        ok = box.addButton(action, QMessageBox.AcceptRole)
        box.addButton("Back", QMessageBox.RejectRole)
        box.setDefaultButton(ok)
        box.exec()
        if box.clickedButton() is ok:
            self.todo = todo
            self.accept()

    def _name(self, device_id):
        d = next((x for x in self.live.get("devices") or [] if x["id"] == device_id), None)
        return routes.dante_name(d) if d else str(device_id)
