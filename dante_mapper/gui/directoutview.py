"""A DirectOut processor's pages in the Config tab (#102): Status, Inputs, Outputs, Routing
and Snapshots, read over its control protocol (directout.py).

Each change is sent at once with Allow changes (Settings → Beta → DirectOut control):
changed(path, value, label, before) for a setting ("/settings/output_gain/3", -6.0, "Output 4
Gain", "0.0 dB"), command(payload, label) for a command ("recall_snapshot_2", "Recall
Snapshot Show"; "flash", "Identify")."""

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QComboBox,
                               QDoubleSpinBox, QHBoxLayout, QHeaderView, QPushButton, QTableWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget)

from .. import directout
from . import theme
from .lacousticsview import on_button, polarity_button
from .settingsdialog import _note
from .widgets import number_box

KINDS = ("Status", "Inputs", "Outputs", "Routing", "Snapshots")
COLUMNS = {
    "Status": ["Setting", "Value"],
    "Inputs": ["Input", "Name", "Trim", "Polarity", "On"],
    "Outputs": ["Output", "Name", "Gain", "Trim", "Polarity", "On"],
    "Routing": ["Output", "Name", "Source"],
    "Snapshots": ["Snapshot", "Name", ""],
}
SETTINGS = {"Trim": "trim", "Gain": "gain", "Polarity": "polarity", "On": "mute"}


class DirectOutPage(QWidget):
    """One of a DirectOut processor's pages: a table, its values editable with Allow
    changes."""

    changed = Signal(str, object, str, str)  # (path, value, label, value before as shown)
    command = Signal(str, str)  # (payload, label)
    selectedChanged = Signal(str)  # (none: one page)

    def __init__(self, reading, kind, editable=False):
        super().__init__()
        self.reading, self.kind, self.editable = reading or {}, kind, editable
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 4, 0, 0)
        box.setSpacing(6)
        self.table = QTableWidget()
        self.table.setAlternatingRowColors(True)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.NoSelection)
        self.table.setFocusPolicy(Qt.NoFocus)
        self.table.verticalHeader().hide()
        self.table.setFrameShape(QTableWidget.NoFrame)
        box.addWidget(self.table)
        self.empty = _note("")
        box.addWidget(self.empty)
        self.identify = None
        if kind == "Status":
            row = QHBoxLayout()
            self.identify = QPushButton("Identify")
            self.identify.setToolTip("Flash the device's front panel")
            self.identify.clicked.connect(lambda: self.command.emit("flash", "Identify"))
            row.addWidget(self.identify)
            row.addStretch(1)
            box.addLayout(row)
        self.fill()

    # The rows ------------------------------------------------------------------------------

    def rows(self):
        return page_rows(self.reading, self.kind)

    def fill(self):
        """Build the table from the reading."""
        columns = COLUMNS[self.kind]
        rows = self.rows()
        self.table.clear()
        self.table.setColumnCount(len(columns))
        self.table.setHorizontalHeaderLabels(columns)
        self.table.setRowCount(len(rows))
        c = theme.colors(theme.is_dark())
        self.widgets = {}  # (row, column) -> editor
        for n, (cells, edits) in enumerate(rows):
            for col, cell in enumerate(cells):
                text, mark = cell if isinstance(cell, tuple) else (cell, None)
                item = QTableWidgetItem(text)
                if mark:
                    item.setForeground(QColor(theme.STATUS["warning" if mark == "warn"
                                                           else "error"]))
                if col == 0 and self.kind != "Status":
                    item.setForeground(c["muted"])
                self.table.setItem(n, col, item)
            for column, edit in edits.items():
                editor = self._editor(n, cells, column, edit)
                if editor is not None:
                    self.table.setCellWidget(n, columns.index(column), editor)
                    self.widgets[(n, column)] = editor
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeToContents)
        header.setStretchLastSection(True)
        self.table.resizeColumnsToContents()
        self.table.resizeRowsToContents()
        # Every row shown: the Config page scrolls, not the table.
        self.table.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.table.setFixedHeight(self.table.horizontalHeader().height() + 2 + sum(
            self.table.rowHeight(n) for n in range(len(rows))))
        self.table.setVisible(bool(rows))
        self.empty.setText("" if rows else {
            "Snapshots": "No snapshots stored on the device.",
            "Routing": "The device sent no routing."}.get(self.kind, "Nothing read yet."))
        self.empty.setVisible(not rows)
        if self.identify is not None:
            self.identify.setEnabled(self.editable)

    def _label(self, cells, column):
        if self.kind == "Snapshots":
            return "Recall Snapshot %s" % cells[1]
        what = {"Inputs": "Input", "Outputs": "Output", "Routing": "Output"}[self.kind]
        return "%s %s %s" % (what, cells[0], column)

    def _editor(self, n, cells, column, edit):
        """The control for a value that can be changed (None while not editable)."""
        if not self.editable:
            return None
        setting, path, value = edit
        label = self._label(cells, column)
        before = directout.value_text(setting, value)
        if setting == "recall":
            button = QPushButton("Recall")
            button.setToolTip("Recall this snapshot on the device")
            button.clicked.connect(lambda _=False, p=path, t=label: self.command.emit(p, t))
            return _cell(button)
        if setting in ("trim", "gain"):
            box = QDoubleSpinBox()
            box.setRange(*(directout.GAIN_RANGE if setting == "gain" else
                           directout.TRIM_RANGE))
            box.setDecimals(1)
            box.setSingleStep(0.5)
            box.setSuffix(" dB")
            box.setKeyboardTracking(False)
            box.setValue(float(value))
            number_box(box, 100)
            box.valueChanged.connect(
                lambda v, p=path, t=label, b=before: self.changed.emit(p, round(v, 1), t, b))
            return _cell(box)
        if setting in ("mute", "polarity"):
            # As on the amplifier pages: Ø lit when inverted, ON lit while not muted.
            mute = setting == "mute"
            button = on_button("On when lit (off: muted)") if mute else polarity_button()
            button.setChecked(not value if mute else bool(value))
            button.toggled.connect(
                lambda lit, p=path, t=label, b=before, v=value, mute=mute: self.changed.emit(
                    p, (bool if isinstance(v, bool) else int)(not lit if mute else lit), t, b))
            return _cell(button)
        if setting == "source":
            combo = QComboBox()
            for source in directout.sources(self.reading):
                combo.addItem(directout.source_text(source), source)
            if combo.findData(value) < 0:
                combo.insertItem(0, directout.source_text(value), value)
            combo.setCurrentIndex(combo.findData(value))
            combo.setToolTip("The sources this device's routing uses now")
            combo.activated.connect(
                lambda i, combo=combo, p=path, t=label, b=before: self.changed.emit(
                    p, combo.itemData(i), t, b) if combo.itemData(i) != value else None)
            return _cell(combo)
        return None

    # Updates -------------------------------------------------------------------------------

    def set_editable(self, on):
        self.editable = bool(on)
        self.fill()

    def refresh(self, reading):
        """A newer reading (live updates): the table again, unless a control has the focus
        (a value being typed is kept)."""
        self.reading = reading or {}
        focus = QApplication.focusWidget()
        if focus is not None and any(w.isAncestorOf(focus) for w in self.widgets.values()):
            return
        self.fill()


def page_rows(reading, kind):
    """[(cells, {column: (setting, path, value)})] for a page: the cells as text (a status
    cell as (text, mark)), and the values that can be changed."""
    r = reading or {}
    if kind == "Status":
        info = [("Model", r.get("model")), ("Name", r.get("name")),
                ("Serial Number", r.get("serial")), ("Firmware", r.get("firmware"))]
        out = [([k, str(v)], {}) for k, v in info if v]
        return out + [([k, (v, mark)], {}) for k, v, mark in directout.status(r)]
    if kind in ("Inputs", "Outputs"):
        out = []
        for ch in directout.channels(r, "input" if kind == "Inputs" else "output"):
            cells, edits = [str(ch["index"]), ch["label"]], {}
            for column in COLUMNS[kind][2:]:
                setting = SETTINGS[column]
                cells.append(directout.value_text(setting, ch.get(setting)))
                if ch.get(setting) is not None:
                    edits[column] = (setting, ch["paths"][setting], ch[setting])
            out.append((cells, edits))
        return out
    if kind == "Routing":
        return [([str(x["index"]), x["label"], directout.source_text(x["source"])],
                 {"Source": ("source", x["path"], x["source"])})
                for x in directout.routing(r)]
    return [([str(s["id"] + 1), s["name"] or "Snapshot %d" % (s["id"] + 1), ""],
             {"": ("recall", "recall_snapshot_%d" % s["id"], s["name"])})
            for s in directout.snapshots(r)]


def _cell(widget):
    """A control in a table cell, left-aligned with the cell's padding."""
    box = QWidget()
    row = QHBoxLayout(box)
    row.setContentsMargins(4, 0, 4, 0)
    row.addWidget(widget)
    row.addStretch(1)
    return box
