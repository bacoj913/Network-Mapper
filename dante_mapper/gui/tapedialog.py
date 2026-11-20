"""Set Cable Tape: an amplifier's cable colors (one or two) and fanout label, in one window."""

from PySide6.QtGui import QColor, QIcon, QPixmap
from PySide6.QtWidgets import QDialog

from .. import colorcode
from .uiload import load_ui

COLORS = list(colorcode.RESISTOR) + ["pink"]


def _swatch(name):
    """A small square of the color, for its menu entry."""
    pixmap = QPixmap(14, 14)
    pixmap.fill(QColor(colorcode.PALETTE.get(name, "#888888")))
    return QIcon(pixmap)


def _fill_colors(box, none_text):
    """A color menu: (none) first, then each cable color with its swatch."""
    box.clear()
    box.addItem(none_text, "")
    for name in COLORS:
        box.addItem(_swatch(name), name.capitalize(), name)
    return box


class TapeDialog(QDialog):
    """First Color, Second Color (optional) and Fanout Label. Clear removes the tape."""

    def __init__(self, name, tape=None, label=""):
        super().__init__(None)
        load_ui(self, "tapedialog")  # (ui/tapedialog.ui: edit it in Qt Designer)
        self.setWindowTitle("Set Cable Tape: %s" % name)
        self.cleared = False
        tape = list(tape or [])
        for combo, value in ((self.first, tape[0] if tape else ""),
                             (self.second, tape[1] if len(tape) > 1 else "")):
            _fill_colors(combo, "(none)")
            combo.setCurrentIndex(max(0, combo.findData(value)))
            combo.currentIndexChanged.connect(lambda _=0: self._suggest())
        self.label.setText(label or "")
        self._suggest()
        self.clear_button.clicked.connect(self._clear)
        self.cancel_button.clicked.connect(self.reject)
        self.ok_button.clicked.connect(self.accept)

    def _suggest(self):
        self.label.setPlaceholderText(self.suggested() or "for example BRN 1&2")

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
