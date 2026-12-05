"""Set Cable Tape: an amplifier's cable colors (one to four) and fanout label, in one window."""

from PySide6.QtGui import QColor, QIcon, QPixmap
from PySide6.QtWidgets import (QComboBox, QDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
                               QPushButton, QVBoxLayout)

from .. import colorcode

COLORS = list(colorcode.RESISTOR) + ["pink"]
ORDINALS = ("First", "Second", "Third", "Fourth")


def _swatch(name):
    """A small square of the color, for its menu entry."""
    pixmap = QPixmap(14, 14)
    pixmap.fill(QColor(colorcode.PALETTE.get(name, "#888888")))
    return QIcon(pixmap)


def _colors(none_text):
    """A color menu: (none) first, then each cable color with its swatch."""
    box = QComboBox()
    box.addItem(none_text, "")
    for name in COLORS:
        box.addItem(_swatch(name), name.capitalize(), name)
    return box


class TapeDialog(QDialog):
    """First to Fourth Color (all but the first optional) and Fanout Label. Clear removes the
    tape."""

    def __init__(self, name, tape=None, label=""):
        super().__init__(None)
        self.setWindowTitle("Set Cable Tape: %s" % name)
        self.cleared = False
        tape = list(tape or [])
        box = QVBoxLayout(self)
        form = QFormLayout()
        self.combos = []
        for n, ordinal in enumerate(ORDINALS):
            combo = _colors("(none)")
            combo.setCurrentIndex(max(0, combo.findData(tape[n] if n < len(tape) else "")))
            form.addRow("%s Color" % ordinal, combo)
            self.combos.append(combo)
        self.first, self.second = self.combos[:2]
        self.label = QLineEdit(label or "")
        self.label.setPlaceholderText(self.suggested() or "for example BRN 1&2")
        form.addRow("Fanout Label", self.label)
        box.addLayout(form)
        note = QLabel("Colors after the first are optional. An empty label uses the colors' "
                      "abbreviations.")
        note.setObjectName("emptyDetail")
        note.setWordWrap(True)
        box.addWidget(note)
        for combo in self.combos:
            combo.currentIndexChanged.connect(
                lambda _=0: self.label.setPlaceholderText(self.suggested() or
                                                          "for example BRN 1&2"))
        row = QHBoxLayout()
        clear = QPushButton("Clear")
        clear.setToolTip("Remove this amplifier's cable tape")
        clear.clicked.connect(self._clear)
        row.addWidget(clear)
        row.addStretch(1)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        ok = QPushButton("OK")
        ok.setDefault(True)
        ok.clicked.connect(self.accept)
        row.addWidget(cancel)
        row.addWidget(ok)
        box.addLayout(row)

    def tape(self):
        """The colors chosen, in order, each once: [] for none."""
        colors = [c for c in (combo.currentData() for combo in self.combos) if c]
        return list(dict.fromkeys(colors))

    def suggested(self):
        """The label made from the colors: "BRN/RED"."""
        return "/".join(colorcode.ABBREVIATIONS[c] for c in self.tape()
                        if c in colorcode.ABBREVIATIONS)

    def fanout_label(self):
        """The label typed, else the suggested one."""
        return self.label.text().strip() or self.suggested()

    def _clear(self):
        self.cleared = True
        self.accept()
