"""Settings → PA Mode: the PA System View and the AV colour code it uses, set like a
Vectorworks class list. Each class (primary network, secondary network, stage left, stage right,
spares) has a colour, chosen from the palette; then the second colours in signal-path order,
the zones clockwise, which switches have a second colour set by hand, what L and R in names
mean, and what each colour name looks like on screen. The naming profile (its import, use and
removal) is here too. Export / Import share a colour code between computers.

The colour code is kept as JSON in the settings ("colour_code"), over colorcode.DEFAULTS.
"""

import json

from PySide6.QtGui import QColor, QIcon, QPixmap
from PySide6.QtWidgets import (QCheckBox, QColorDialog, QComboBox, QFileDialog, QGridLayout,
                               QHBoxLayout, QHeaderView, QInputDialog, QLabel, QMessageBox,
                               QPushButton, QTableWidget, QTableWidgetItem, QWidget)

from .. import colorcode

STYLES = (("tape", "Cable tape: a strip of the tape's colours in each switch's header"),
          ("split", "Split header: each switch's header in the tape's colours"))
LEFT_RIGHT = (("audience", "House left and house right (L is stage right)"),
              ("stage", "Stage left and stage right (L is stage left)"))
# (rules key, class, matched in names)
CLASSES = (("primary", "Primary network", "The switch's network, or PRI in its name"),
           ("secondary", "Secondary network", "The switch's network, or SEC in its name"),
           ("stage_left", "Stage left amplifier racks", "SL or STAGE LEFT, with AMP or RACK"),
           ("stage_right", "Stage right amplifier racks", "SR or STAGE RIGHT, with AMP or RACK"),
           ("spare", "Spare and hot spare amplifiers", "As defined by the naming profile"),
           ("no_tape", "Amplifiers without a cable colour", "Not in the profile or set manually"))
ZONE_NAMES = ("Z1 · N", "Z2 · NE", "Z3 · E", "Z4 · SE", "Z5 · S", "Z6 · SW", "Z7 · W", "Z8 · NW")


def _swatch(hex_color, size=14):
    """A small square of a colour, for a pop-up menu or a button."""
    pix = QPixmap(size, size)
    pix.fill(QColor(hex_color))
    return QIcon(pix)


class ColourCodePage:
    """The PA Mode page's controls, built into a Settings form (see SettingsDialog)."""

    def __init__(self, dialog, form, saved, prefs):
        """Build the page into `form`. `saved`: the colour code as stored (JSON text, or
        ""); `prefs`: Settings' values (the PA System View and Use Naming Profile)."""
        from .settingsdialog import _heading, _note
        self.dialog = dialog
        try:
            stored = json.loads(saved or "{}")
        except ValueError:
            stored = {}
        self.rules = colorcode.merged(stored if isinstance(stored, dict) else {})
        self.style = stored.get("style", "tape") if isinstance(stored, dict) else "tape"
        self.combos = []  # every colour pop-up menu, refilled when the palette changes

        self.pa_view = QCheckBox("Show PA System View")
        self.pa_view.setStatusTip("View menu, ⇧⌘P")
        self.pa_view.setToolTip("Lays out the map as a PA system seen from FOH, in this colour "
                                "code")
        self.pa_view.setChecked(bool(prefs.get("pa_view")))
        form.addRow("View", self.pa_view)
        self.style_box = QComboBox()
        for key, text in STYLES:
            self.style_box.addItem(text, key)
        self.style_box.setCurrentIndex(max(0, self.style_box.findData(self.style)))
        form.addRow("Style", self.style_box)

        # The classes, like a Vectorworks class list.
        form.addRow(_heading("Classes"))
        self.table = QTableWidget(len(CLASSES), 3)
        self.table.setHorizontalHeaderLabels(["Class", "Colour", "Matched in names"])
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setSelectionMode(QTableWidget.NoSelection)
        self.class_boxes = {}
        for row, (key, name, matched) in enumerate(CLASSES):
            self.table.setItem(row, 0, QTableWidgetItem(name))
            box = self._colour_box(self.rules[key])
            self.class_boxes[key] = box
            self.table.setCellWidget(row, 1, box)
            self.table.setItem(row, 2, QTableWidgetItem(matched))
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        # The colour column as wide as its pop-ups (a cell widget does not widen its column).
        header.setSectionResizeMode(1, QHeaderView.Fixed)
        self.table.setColumnWidth(1, max(b.minimumWidth() for b in self.class_boxes.values())
                                  + 8)
        header.setSectionResizeMode(2, QHeaderView.Stretch)
        self.table.setFixedHeight(self.table.horizontalHeader().height() + 4 +
                                  sum(self.table.rowHeight(r) for r in range(len(CLASSES))))
        form.addRow(self.table)

        # The second colours in signal-path order, and the zones clockwise.
        self.sequence = [self._colour_box(c) for c in self.rules["sequence"]]
        form.addRow("Signal-path order", self._grid(
            self.sequence, [str(i + 1) for i in range(len(self.sequence))], columns=3))
        form.addRow("", _note("The second colours of switches that are neither stage left or "
                              "stage right amplifier racks nor zone switches. The first switch "
                              "along the signal path from FOH has no second colour; each "
                              "subsequent switch takes the next colour in this order."))
        self.zones = [self._colour_box(c) for c in self.rules["zones"]]
        form.addRow("Zones (clockwise)", self._grid(
            self.zones, ZONE_NAMES, columns=3))
        self.left_right = QComboBox()
        for key, text in LEFT_RIGHT:
            self.left_right.addItem(text, key)
        self.left_right.setCurrentIndex(max(0, self.left_right.findData(
            self.rules["left_right"])))
        form.addRow("L and R in names", self.left_right)
        form.addRow("", _note("Zone 1 (or north) is at the top of the map; the zones and "
                              "compass points follow clockwise."))

        # Second colours set by hand, switch by switch (a delay rack, say).
        form.addRow(_heading("Switch Second Colours"))
        self.by_hand = QTableWidget(0, 2)
        self.by_hand.setHorizontalHeaderLabels(["Switch", "Second colour"])
        self.by_hand.verticalHeader().hide()
        self.by_hand.setEditTriggers(QTableWidget.NoEditTriggers)
        self.by_hand.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.by_hand.horizontalHeader().setSectionResizeMode(1, QHeaderView.Fixed)
        self.by_hand.setColumnWidth(1, 150)
        self.by_hand.setFixedHeight(130)
        for name, colour in sorted(self.rules["switch_colors"].items()):
            self._add_switch_row(name, colour)
        form.addRow(self.by_hand)
        add = QPushButton("Add Switch…")
        add.clicked.connect(self._add_switch)
        remove = QPushButton("Remove")
        remove.clicked.connect(lambda: self.by_hand.removeRow(self.by_hand.currentRow()))
        form.addRow("", self._row(add, remove))
        form.addRow("", _note("A second colour set here replaces the one the rules above would "
                              "assign to that switch (identified by its name on the map). "
                              "“None” shows the network colour alone."))

        # Amplifier rows.
        form.addRow(_heading("Amplifier Rows"))
        self.placeholder = QCheckBox("Show “Boxes not set” under amplifiers without a label")
        self.placeholder.setChecked(bool(self.rules["placeholder"]))
        form.addRow("Labels", self.placeholder)
        self.secondary_rows = QCheckBox("List each device under its secondary switch as well")
        self.secondary_rows.setToolTip("Applies when both networks are shown. A device missing "
                                       "from the secondary network is listed there dimmed.")
        self.secondary_rows.setChecked(bool(self.rules["secondary_rows"]))
        form.addRow("Both networks", self.secondary_rows)
        self.tapes_note = _note("")
        form.addRow("Set manually", self.tapes_note)
        self.clear_tapes = QPushButton("Clear All…")
        self.clear_tapes.clicked.connect(self._clear_tapes)
        form.addRow("", self._row(self.clear_tapes))
        self._show_tapes()

        # The naming convention.
        form.addRow(_heading("Naming Profile"))
        self.use_profile = QCheckBox("Label amplifiers using the naming profile")
        self.use_profile.setChecked(bool(prefs.get("use_naming_profile", True)))
        form.addRow("Profile", self.use_profile)
        self.profile_note = _note("")
        form.addRow("", self.profile_note)
        load = QPushButton("Import Profile…")
        load.clicked.connect(lambda: self._profile("import_profile"))
        self.unload = QPushButton("Remove")
        self.unload.clicked.connect(lambda: self._profile("remove_profile"))
        form.addRow("", self._row(load, self.unload))
        form.addRow("", _note("A naming profile, supplied by your company, describes how its "
                              "amplifier names are read: zone, side, cable and boxes. A profile "
                              "locked with a vendor key requests the key once, on import. The "
                              "application includes no profile."))
        self._show_profile()

        # The palette: what each colour name looks like on screen.
        form.addRow(_heading("Palette"))
        self.palette_buttons = {}
        buttons = []
        for name in list(colorcode.PALETTE):
            button = QPushButton(name.capitalize())
            button.clicked.connect(lambda _=False, n=name: self._pick(n))
            self.palette_buttons[name] = button
            buttons.append(button)
        form.addRow("", self._grid(buttons, None, columns=4))
        self._show_palette()

        export = QPushButton("Export…")
        export.clicked.connect(self._export)
        imported = QPushButton("Import…")
        imported.clicked.connect(self._import)
        form.addRow("Colour code", self._row(imported, export))
        form.addRow("", _note("Each class is assigned a colour from the palette, as in a "
                              "Vectorworks class list. Export and Import transfer the colour "
                              "code between computers. Restore Defaults returns this page to "
                              "the standard AV industry colour code."))

    # --- building blocks --------------------------------------------------------------------

    def _colour_box(self, current):
        """A pop-up menu of the palette's colours, `current` selected."""
        box = QComboBox()
        self.combos.append(box)
        self._fill(box, current)
        return box

    def _fill(self, box, current, none=False):
        """(Re)fill a colour pop-up menu with the palette, keeping `current` selected."""
        box.blockSignals(True)
        box.clear()
        if none:
            box.addItem("None", "")
        for name in self.rules["palette"]:
            box.addItem(_swatch(self.rules["palette"][name]), name.capitalize(), name)
        box.setCurrentIndex(max(0, box.findData(current)))
        # Wide enough for the longest name beside its swatch, clear of the arrow.
        longest = max(box.fontMetrics().horizontalAdvance(box.itemText(i))
                      for i in range(box.count()))
        box.setMinimumWidth(longest + box.iconSize().width() + 48)
        box.blockSignals(False)

    @staticmethod
    def _grid(widgets, labels, columns=5):
        """Widgets in a grid, each under its label (if any)."""
        holder = QWidget()
        grid = QGridLayout(holder)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(6)
        grid.setVerticalSpacing(2)
        for i, widget in enumerate(widgets):
            row, col = divmod(i, columns)
            if labels:
                label = QLabel(labels[i])
                label.setObjectName("emptyDetail")
                grid.addWidget(label, row * 2, col)
            grid.addWidget(widget, row * 2 + 1, col)
        return holder

    @staticmethod
    def _row(*widgets):
        """Buttons side by side, left-aligned."""
        holder = QWidget()
        row = QHBoxLayout(holder)
        row.setContentsMargins(0, 0, 0, 0)
        for widget in widgets:
            row.addWidget(widget)
        row.addStretch(1)
        return holder

    # --- switches' second colours -----------------------------------------------------------

    def _add_switch_row(self, name, colour):
        """A row of the by-hand table."""
        row = self.by_hand.rowCount()
        self.by_hand.insertRow(row)
        self.by_hand.setItem(row, 0, QTableWidgetItem(name))
        box = QComboBox()
        self._fill(box, colour or "", none=True)
        self.combos.append(box)
        self.by_hand.setCellWidget(row, 1, box)

    def _add_switch(self):
        """Add Switch…: choose a switch on the map (or type a name) and give it a colour."""
        main = self.dialog._main()
        names = sorted(s["name"] for s in (getattr(main, "model", None) or {}).get(
            "switches", [])) if main is not None else []
        taken = {self.by_hand.item(r, 0).text() for r in range(self.by_hand.rowCount())}
        names = [n for n in names if n not in taken]
        name, ok = QInputDialog.getItem(self.dialog, "Add Switch", "Switch name (as shown "
                                        "on the map):", names, 0, True)
        if ok and name.strip():
            self._add_switch_row(name.strip(), "green")

    # --- cable tapes set by hand ------------------------------------------------------------

    def _show_tapes(self):
        """How many amplifiers have their cable colours set by hand (Set Cable Tape…)."""
        main = self.dialog._main()
        count = len(main._amp_tapes()) if main is not None else 0
        self.tapes_note.setText(
            "Cable colours are set manually on %d amplifier%s (on the map, right-click an "
            "amplifier and choose Set Cable Tape…)." % (count, "" if count == 1 else "s")
            if count else
            "No amplifier has manually set cable colours (on the map, right-click an amplifier "
            "and choose Set Cable Tape…).")
        self.clear_tapes.setEnabled(bool(count))

    def _clear_tapes(self):
        """Clear All…: forget every cable colour set by hand."""
        main = self.dialog._main()
        if main is None or QMessageBox.question(
                self.dialog, "Clear Cable Tapes", "Remove the manually set cable colours and "
                "labels from every amplifier?") != QMessageBox.Yes:
            return
        main.settings.remove("amp_tapes")
        if main.model:
            main._redraw()
        self._show_tapes()

    # --- the naming profile -----------------------------------------------------------------

    def _profile(self, action):
        """Import or remove the naming profile (the main window keeps it)."""
        main = self.dialog._main()
        if main is not None:
            getattr(main, action)()
        self._show_profile()

    def _show_profile(self):
        """Which naming profile is imported, and whether it is locked with a vendor key."""
        main = self.dialog._main()
        profile = getattr(main, "naming_profile", None) if main is not None else None
        if profile is None:
            self.profile_note.setText("No naming profile is imported. Amplifier cable colours and "
                                      "labels can be set manually (on the map, right-click an "
                                      "amplifier and choose Set Cable Tape…).")
        else:
            locked = main.settings.value("naming_profile_key", "")
            self.profile_note.setText("%s%s" % (profile.get("name") or "Imported profile",
                                                " (locked with a vendor key)" if locked else "")
                                      + " is imported.")
        self.use_profile.setEnabled(profile is not None)
        self.unload.setEnabled(profile is not None)

    # --- the palette ------------------------------------------------------------------------

    def _show_palette(self):
        """Each palette button in its colour, and every pop-up menu's swatches to match."""
        for name, button in self.palette_buttons.items():
            button.setIcon(_swatch(self.rules["palette"][name]))
        for box in self.combos:
            self._fill(box, box.currentData(), none=box.findData("") >= 0)

    def _pick(self, name):
        """Choose what a colour name looks like on screen."""
        chosen = QColorDialog.getColor(QColor(self.rules["palette"][name]), self.dialog,
                                       "%s: Display Colour" % name.capitalize())
        if chosen.isValid():
            self.rules["palette"][name] = chosen.name()
            self._show_palette()

    # --- the whole colour code --------------------------------------------------------------

    def values(self):
        """The colour code as set on the page: {rules key: value, "style"}."""
        out = {key: box.currentData() for key, box in self.class_boxes.items()}
        out.update(sequence=[b.currentData() for b in self.sequence],
                   zones=[b.currentData() for b in self.zones],
                   left_right=self.left_right.currentData(),
                   palette=dict(self.rules["palette"]),
                   switch_colors={self.by_hand.item(r, 0).text():
                                  self.by_hand.cellWidget(r, 1).currentData()
                                  for r in range(self.by_hand.rowCount())},
                   style=self.style_box.currentData(),
                   placeholder=self.placeholder.isChecked(),
                   secondary_rows=self.secondary_rows.isChecked())
        return out

    def load(self, code):
        """Show a colour code (from Import… or Restore Defaults) on the page."""
        self.rules = colorcode.merged(code)
        self.style_box.setCurrentIndex(max(0, self.style_box.findData(
            code.get("style", "tape"))))
        for key, box in self.class_boxes.items():
            self._fill(box, self.rules[key])
        for box, colour in zip(self.sequence, self.rules["sequence"]):
            self._fill(box, colour)
        for box, colour in zip(self.zones, self.rules["zones"]):
            self._fill(box, colour)
        self.left_right.setCurrentIndex(max(0, self.left_right.findData(
            self.rules["left_right"])))
        self.placeholder.setChecked(bool(self.rules["placeholder"]))
        self.secondary_rows.setChecked(bool(self.rules["secondary_rows"]))
        self.by_hand.setRowCount(0)
        self.combos = [b for b in self.combos if b in self.class_boxes.values() or
                       b in self.sequence or b in self.zones]
        for name, colour in sorted(self.rules["switch_colors"].items()):
            self._add_switch_row(name, colour)
        self._show_palette()

    def restore(self):
        """Restore Defaults: the AV industry colour code; the view off, the profile used."""
        self.load({})
        self.pa_view.setChecked(False)
        self.use_profile.setChecked(True)

    def _export(self):
        """Export…: the colour code as a JSON file, to share with other computers."""
        path, _ = QFileDialog.getSaveFileName(self.dialog, "Export Colour Code",
                                              "colour-code.json", "Colour code (*.json)")
        if path:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(self.values(), f, indent=1)

    def _import(self):
        """Import…: a colour code exported from this or another computer."""
        path, _ = QFileDialog.getOpenFileName(self.dialog, "Import Colour Code", "",
                                              "Colour code (*.json)")
        if not path:
            return
        try:
            with open(path, encoding="utf-8") as f:
                code = json.load(f)
            if not isinstance(code, dict):
                raise ValueError("not a colour code")
        except (OSError, ValueError) as err:
            QMessageBox.warning(self.dialog, "Import Colour Code", str(err))
            return
        self.load(code)
