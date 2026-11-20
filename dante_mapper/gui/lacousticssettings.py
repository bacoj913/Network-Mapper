"""An L-Acoustics device's Settings and Actions pages in the Config tab: every setting its
HTTP API lets change, with the value the device reports, and every action it offers
(lacoustics_model.py lists them for each model).

Settings: grouped by area (Unit, Network, Inputs, Clock, PTP, AVB, …), picked in the Area
menu; each edited in place. A change is emitted as changed(path, value): sent at once by the
Config page (Allow changes). Actions: a button each (with its preset number or IP addresses
when it takes them), emitted as run(path, body)."""

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QCheckBox, QComboBox, QGridLayout, QHBoxLayout, QLabel,
                               QLineEdit, QPushButton, QScrollArea, QSpinBox, QVBoxLayout,
                               QWidget)

from .. import lacoustics
from .settingsdialog import _heading

FIELD = 200  # px: an editor's width
CACHE = {}  # ip -> the device's whole data model, read when one of its pages was shown


def _note(text):
    note = QLabel(text)
    note.setObjectName("emptyDetail")
    return note


class LAcousticsSettingsPage(QWidget):
    """Every writable setting of the device, by area, from its whole data model (`data`, its
    /api answer)."""

    changed = Signal(str, str)  # (path, value as typed)
    selectedChanged = Signal(str)  # (a section view's signal: the area picked)

    def __init__(self, data, editable=False, area=None):
        super().__init__()
        self.data = data or {}
        self.editors = {}  # path -> editor
        self.entries = {}  # path -> its table entry
        self.rows = {}  # area -> [(path, value, entry)]
        for entry in lacoustics.model_entries(self.data):
            if entry[1] != "rw":
                continue
            for path, value in lacoustics.expand(entry, self.data):
                self.rows.setdefault(lacoustics.area(path), []).append((path, value, entry))
                self.entries[path] = entry
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 4, 0, 0)
        box.setSpacing(8)
        top = QHBoxLayout()
        top.addWidget(QLabel("Area"))
        self.picker = QComboBox()
        for name in self.rows:
            self.picker.addItem("%s  (%d)" % (name, len(self.rows[name])), name)
        top.addWidget(self.picker)
        top.addStretch(1)
        box.addLayout(top)
        if not self.rows:
            box.addWidget(_note("No setting of this model can be changed over the HTTP API."
                                if self.data else "Reading the device…"))
        self.body = QWidget()
        self.grid = QGridLayout(self.body)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setHorizontalSpacing(14)
        self.grid.setVerticalSpacing(3)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        scroll.setWidget(self.body)
        box.addWidget(scroll, 1)
        self.editable = editable
        index = self.picker.findData(area) if area else 0
        self.picker.setCurrentIndex(max(index, 0))
        self.picker.currentIndexChanged.connect(self._fill)
        self._fill()

    def _fill(self, *_):
        while self.grid.count():
            item = self.grid.takeAt(0)
            if item.widget():
                item.widget().hide()  # (gone at once, not when the event loop deletes it)
                item.widget().deleteLater()
        self.editors = {}
        name = self.picker.currentData()
        self.selectedChanged.emit(name or "")
        for row, (path, value, entry) in enumerate(self.rows.get(name) or []):
            text = QLabel(lacoustics.label(path))
            text.setToolTip(path)
            self.grid.addWidget(text, row, 0)
            editor = self._editor(path, value, entry)
            self.grid.addWidget(editor, row, 1, Qt.AlignLeft)
            hint = self._hint(entry)
            why = lacoustics.risk(path)
            if why:
                hint = (hint + " · " if hint else "") + "Asks first"
                editor.setToolTip("Asks before sending: %s" % why)
            self.grid.addWidget(_note(hint), row, 2)
        self.grid.setColumnStretch(2, 1)
        self.grid.setRowStretch(len(self.rows.get(name) or []), 1)
        self.set_editable(self.editable)

    @staticmethod
    def _hint(entry):
        _path, _kind, typ, rng, vals = entry
        if rng:
            return "%g to %g" % tuple(rng)
        if typ == "type_ip":
            return "IP address"
        if typ == "type_hex":
            return "0x…"
        return ""

    def _editor(self, path, value, entry):
        _path, _kind, typ, rng, vals = entry
        if isinstance(value, bool) or typ == "boolean":
            box = QCheckBox()
            box.setChecked(bool(value))
            box.toggled.connect(lambda on, path=path: self.changed.emit(
                path, "On" if on else "Off"))
            widget = box
        elif vals:
            combo = QComboBox()
            combo.addItems(vals)
            if value in vals:
                combo.setCurrentText(value)
            else:
                combo.setCurrentIndex(-1)
            combo.setFixedWidth(FIELD)
            combo.activated.connect(lambda _, path=path, combo=combo: self.changed.emit(
                path, combo.currentText()))
            widget = combo
        else:
            field = QLineEdit(lacoustics.shown(value))
            field.setFixedWidth(FIELD)
            field.editingFinished.connect(lambda path=path, field=field: self._typed(
                path, field))
            widget = field
        self.editors[path] = widget
        return widget

    def _typed(self, path, field):
        text = field.text().strip()
        if not field.isModified() or text == lacoustics.shown(self.value(path)):
            return
        field.setModified(False)
        self.changed.emit(path, text)

    def value(self, path):
        node, found = lacoustics._node(self.data, [p for p in path.split("/") if p])
        return node if found else None

    def show_value(self, path, value):
        """Show a value (sent, or put back), sending nothing."""
        parts = [p for p in path.split("/") if p]
        parent, found = lacoustics._node(self.data, parts[:-1])
        if found and isinstance(parent, dict):
            parent[parts[-1]] = value
        editor = self.editors.get(path)
        if editor is None:
            return
        editor.blockSignals(True)
        if isinstance(editor, QCheckBox):
            editor.setChecked(bool(value))
        elif isinstance(editor, QComboBox):
            editor.setCurrentText(str(value))
        else:
            editor.setText(lacoustics.shown(value))
        editor.blockSignals(False)

    def set_editable(self, on, why="Tick Allow changes to change values"):
        self.editable = on
        for widget in self.editors.values():
            widget.setEnabled(on)
            if not on:
                widget.setToolTip(why)


class LAcousticsActionsPage(QWidget):
    """The device's actions, by area: load, store and clear presets, clear errors, fallback
    tests, reboot, set its IP addresses."""

    run = Signal(str, object)  # (path, body)
    selectedChanged = Signal(str)

    def __init__(self, data, editable=False):
        super().__init__()
        self.data = data or {}
        self.buttons = {}  # path -> button
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 4, 0, 0)
        box.setSpacing(6)
        areas = {}
        for entry in lacoustics.model_entries(self.data):
            if entry[1] == "action":
                for path, _ in lacoustics.expand(entry, self.data):
                    areas.setdefault(lacoustics.area(path), []).append((path, entry))
        if not areas:
            box.addWidget(_note("This model offers no action over the HTTP API."
                                if self.data else "Reading the device…"))
        for name, actions in areas.items():
            box.addWidget(_heading(name))
            grid = QGridLayout()
            grid.setHorizontalSpacing(14)
            grid.setVerticalSpacing(3)
            for row, (path, entry) in enumerate(actions):
                thing, verb = lacoustics.action_words(path)
                text = QLabel(thing)
                text.setToolTip(path)
                grid.addWidget(text, row, 0)
                inputs = self._inputs(path, entry)
                grid.addLayout(inputs[0], row, 1, Qt.AlignLeft)
                button = QPushButton(verb)
                why = lacoustics.risk(path)
                button.setToolTip("Asks first: %s" % why if why else "")
                button.clicked.connect(lambda _=False, path=path, get=inputs[1]:
                                       self.run.emit(path, get()))
                self.buttons[path] = button
                grid.addWidget(button, row, 2, Qt.AlignLeft)
            grid.setColumnStretch(3, 1)
            box.addLayout(grid)
        box.addStretch(1)
        self.set_editable(editable)

    def _inputs(self, path, entry):
        """(its layout of inputs, a function giving the request body)."""
        row = QHBoxLayout()
        row.setSpacing(6)
        rng = entry[3]
        if path.endswith("/network/ip/select"):  # the addresses: as now, to change
            active = (((self.data.get("network") or {}).get("ip") or {}).get("active") or {})
            fields = {}
            for side in ("primary", "secondary"):
                if side not in active and side != "primary":
                    continue
                row.addWidget(_note(side.capitalize()))
                now = active.get(side) or {}
                for key in ("address", "netmask", "gateway"):
                    field = QLineEdit(str(now.get(key) or ""))
                    field.setFixedWidth(118)
                    field.setPlaceholderText(key.capitalize())
                    field.setToolTip("%s %s" % (side.capitalize(), key))
                    fields[(side, key)] = field
                    row.addWidget(field)

            def body(fields=fields):
                out = {}
                for (side, key), field in fields.items():
                    out.setdefault(side, {})[key] = field.text().strip()
                return out
            return row, body
        presets = lacoustics.preset_choices(self.data) if path.startswith(
            "/configuration/") else []
        if rng and presets:  # a preset: by its number and name, as stored on the device
            combo = QComboBox()
            for index, text in presets:
                if rng[0] <= index <= rng[1]:
                    combo.addItem(text, index)
            combo.setFixedWidth(FIELD)
            row.addWidget(combo)
            return row, lambda combo=combo: combo.currentData()
        if rng:  # a layout number
            spin = QSpinBox()
            spin.setRange(int(rng[0]), int(rng[1]))
            spin.setFixedWidth(90)
            row.addWidget(spin)
            self.buttons_inputs = getattr(self, "buttons_inputs", []) + [spin]
            return row, lambda spin=spin: spin.value()
        return row, lambda: True

    def set_editable(self, on, why="Tick Allow changes to run actions"):
        for button in self.buttons.values():
            button.setEnabled(on)
            if not on:
                button.setToolTip(why)


# --- a processor's (P1's) Controls page: a strip per input and output -----------------------

INPUT_TYPES = (("ana", "Analog"), ("aes", "AES"), ("avb", "AVB"), ("mic", "Mic"))
OUTPUT_TYPES = (("ana", "Analog"), ("aes", "AES"), ("avb", "AVB"), ("mon", "Monitor"))
STRIP = 96  # px


class LAcousticsStripsPage(QWidget):
    """A P1's inputs and outputs as console strips, from its whole data model: each one's
    name, meter, gain, mute and polarity (a mic input: its preamp, 48 V and high-pass filter
    too; an output: its source). Each change: changed(path, value), as the Settings page's."""

    changed = Signal(str, str)
    selectedChanged = Signal(str)

    def __init__(self, data, editable=False):
        from .glensoundview import Meter, Scale, Strips, choice_box
        super().__init__()
        self.data = data or {}
        self.entries = {}  # path -> its table entry
        self.editors = {}  # path -> editor
        self.meters = {}  # level path -> Meter
        table = {e[0]: e for e in lacoustics.model_entries(self.data) if e[1] == "rw"}
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 4, 0, 0)
        box.setSpacing(10)
        if not self.data:
            box.addWidget(_note("Reading the device…"))
        for side, types, titles in (("input", INPUT_TYPES, "Inputs"),
                                    ("output", OUTPUT_TYPES, "Outputs")):
            settings = (self.data.get(side) or {}).get("settings") or {}
            channels = [(kind, name, index, item) for kind, name in types
                        for index, item in lacoustics._items(settings.get(kind))]
            if not channels:
                continue
            frame = Strips()
            grid = QGridLayout(frame)
            grid.setContentsMargins(6, 6, 4, 6)
            grid.setHorizontalSpacing(12)
            grid.setVerticalSpacing(4)
            names = ["Name", "Gain", "Mute", "Polarity"] + (
                ["Preamp", "48 V", "High-Pass"] if side == "input" else ["Source"])
            # The first strip: the scale beside the meters' row, and the rows' names.
            grid.addWidget(QLabel("<b>%s</b>" % titles), 0, 1, Qt.AlignHCenter)
            grid.addWidget(_note("Name"), 1, 1, Qt.AlignRight | Qt.AlignVCenter)
            for row, name in enumerate(names[1:], 3):
                grid.addWidget(_note(name), row, 1, Qt.AlignRight | Qt.AlignVCenter)
            col = 2
            for kind, title, index, item in channels:
                base = "/%s/settings/%s/%d/" % (side, kind, index)
                grid.addWidget(QLabel("<b>%s %d</b>" % (title, index)), 0, col,
                               Qt.AlignHCenter)
                grid.addWidget(self._field(base + "name", item.get("name"), table), 1, col,
                               Qt.AlignHCenter)
                meter = Meter()
                level = "/level/%s/%s/%d/peak" % (kind, side, index)
                self.meters[level] = meter
                pair = QHBoxLayout()  # (its own dB marks, beside its meter)
                pair.setSpacing(4)
                pair.addStretch(1)
                pair.addWidget(Scale())
                pair.addWidget(meter)
                pair.addStretch(1)
                grid.addLayout(pair, 2, col)
                gains = ["%g dB" % (x / 2) for x in range(-120, 31)]
                gain = choice_box(gains, "", STRIP)
                self._wire(gain, base + "gain", item.get("gain"), table,
                           lambda v: "%g dB" % (round(float(v) * 2) / 2))
                grid.addWidget(gain, 3, col, Qt.AlignHCenter)
                grid.addWidget(self._check(base + "mute", item.get("mute"), table), 4, col,
                               Qt.AlignHCenter)
                from .lacousticsview import polarity_button
                grid.addWidget(self._check(base + "polarity", item.get("polarity"), table,
                                           box=polarity_button(),
                                           on="INVERTED", off="NORMAL"), 5, col,
                               Qt.AlignHCenter)
                extra = (("preamp_gain", "choice"), ("48V_enable", "check"),
                         ("hpf_enable", "check")) if side == "input" else (("mux", "choice"),)
                for row, (key, how) in enumerate(extra, 6):
                    if key not in item:
                        continue
                    if how == "check":
                        grid.addWidget(self._check(base + key, item.get(key), table), row,
                                       col, Qt.AlignHCenter)
                    else:
                        entry = table.get(self._pattern(base + key))
                        combo = choice_box((entry or [None] * 5)[4] or [str(item[key])], "",
                                           STRIP)
                        self._wire(combo, base + key, item.get(key), table, str)
                        grid.addWidget(combo, row, col, Qt.AlignHCenter)
                col += 1
            grid.setColumnStretch(col, 1)
            box.addWidget(frame)
        box.addStretch(1)
        self.refresh(self.data)
        self.set_editable(editable)

    @staticmethod
    def _pattern(path):
        """"/input/settings/avb/3/gain" -> "/input/settings/avb/<i>/gain" (its table key)."""
        return "/".join("<i>" if p.isdigit() else p for p in path.split("/"))

    def _keep(self, path, editor, table):
        entry = table.get(self._pattern(path))
        if entry is None:  # (not writable on this model)
            editor.setEnabled(False)
            return False
        self.entries[path] = entry
        self.editors[path] = editor
        return True

    def _field(self, path, value, table):
        field = QLineEdit(str(value or ""))
        field.setFixedWidth(STRIP)
        if self._keep(path, field, table):
            field.editingFinished.connect(lambda path=path, field=field: self._typed(
                path, field))
        return field

    def _typed(self, path, field):
        if field.isModified() and field.text().strip() != str(self.value(path) or ""):
            field.setModified(False)
            self.changed.emit(path, field.text().strip())

    def _check(self, path, value, table, on=None, off=None, box=None):
        box = box if box is not None else QCheckBox()
        box.setChecked(value == on if on else bool(value))
        box.on_off = (on, off)
        if self._keep(path, box, table):
            box.toggled.connect(lambda checked, path=path: self.changed.emit(
                path, (on if checked else off) if on else ("On" if checked else "Off")))
        return box

    def _wire(self, combo, path, value, table, text):
        if value is not None:
            combo.setEditText(text(value))
        if not self._keep(path, combo, table):
            return

        def chosen(_=None, combo=combo, path=path):
            self.changed.emit(path, combo.currentText().strip())
        combo.activated.connect(chosen)
        combo.lineEdit().editingFinished.connect(chosen)

    def value(self, path):
        node, found = lacoustics._node(self.data, [p for p in path.split("/") if p])
        return node if found else None

    def show_value(self, path, value):
        """Show a value (sent, or put back), sending nothing."""
        parts = [p for p in path.split("/") if p]
        parent, found = lacoustics._node(self.data, parts[:-1])
        if found and isinstance(parent, dict):
            parent[parts[-1]] = value
        editor = self.editors.get(path)
        if editor is None:
            return
        editor.blockSignals(True)
        if isinstance(editor, (QCheckBox, QPushButton)) and editor.isCheckable():
            on = editor.on_off[0]
            editor.setChecked(value == on if on else bool(value))
        elif isinstance(editor, QComboBox):
            editor.setEditText("%g dB" % (round(float(value) * 2) / 2)
                               if path.endswith("/gain") else str(value))
        else:
            editor.setText(str(value or ""))
        editor.blockSignals(False)

    def refresh(self, data):
        """Newer levels (and values) from the device: the meters move."""
        if data is not self.data and data:
            self.data = data
        for path, meter in self.meters.items():
            level, found = lacoustics._node(self.data, [p for p in path.split("/") if p])
            if found and isinstance(level, (int, float)):
                meter.set_level(level)

    def set_editable(self, on, why="Tick Allow changes to change values"):
        for widget in self.editors.values():
            widget.setEnabled(on)
            if not on:
                widget.setToolTip(why)
