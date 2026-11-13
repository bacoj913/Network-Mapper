"""Set Cable Tape: an amplifier's cable colors (one or two) and fanout label, in one window."""

from PySide6.QtGui import QColor, QIcon, QPixmap
from PySide6.QtWidgets import (QComboBox, QDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
                               QPushButton, QVBoxLayout)

from .. import colorcode

COLORS = list(colorcode.RESISTOR) + ["pink"]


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
    """First Color, Second Color (optional) and Fanout Label. Clear removes the tape."""

    def __init__(self, name, tape=None, label=""):
        super().__init__(None)
        self.setWindowTitle("Set Cable Tape: %s" % name)
        self.cleared = False
        tape = list(tape or [])
        box = QVBoxLayout(self)
        form = QFormLayout()
        self.first = _colors("(none)")
        self.second = _colors("(none)")
        for combo, value in ((self.first, tape[0] if tape else ""),
                             (self.second, tape[1] if len(tape) > 1 else "")):
            combo.setCurrentIndex(max(0, combo.findData(value)))
        form.addRow("First Color", self.first)
        form.addRow("Second Color", self.second)
        self.label = QLineEdit(label or "")
        self.label.setPlaceholderText(self.suggested() or "for example BRN 1&2")
        form.addRow("Fanout Label", self.label)
        box.addLayout(form)
        note = QLabel("The second color is optional. An empty label uses the colors' "
                      "abbreviations.")
        note.setObjectName("emptyDetail")
        note.setWordWrap(True)
        box.addWidget(note)
        for combo in (self.first, self.second):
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
        """The colors chosen: [] for none, [first] or [first, second]."""
        colors = [c for c in (self.first.currentData(), self.second.currentData()) if c]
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
