"""The network card prompt shown when the app opens: nothing is scanned until a card is chosen."""

from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import (QComboBox, QDialog, QFormLayout, QHBoxLayout, QLabel,
                               QPushButton, QVBoxLayout)

from .. import topology


def card_items(cards):
    """(text, value) for each choice: every card, every wired card, then each connected card."""
    items = [("Every network card", ""), ("Every card except Wi-Fi", topology.WIRED)]
    items += [("%s  ·  %s%s" % (c.name, c.ip, "  (Wi-Fi)" if c.wifi else ""), c.name)
              for c in cards]
    return items


class CardDialog(QDialog):
    """Choose Network Card: the card to scan on, with the last one used selected."""

    def __init__(self, parent, cards, chosen=""):
        super().__init__(parent)
        self.setWindowTitle("Choose Network Card")
        self.chosen = chosen or ""
        box = QVBoxLayout(self)
        form = QFormLayout()
        self.card = QComboBox()
        self.card.setMinimumWidth(320)
        # A choice made here is kept when the cards are listed again.
        self.card.activated.connect(lambda _: setattr(self, "chosen", self.value()))
        # Enter scans, also while the menu has the focus (on a Mac it takes the key itself).
        self.card.installEventFilter(self)
        form.addRow("Network Card", self.card)
        box.addLayout(form)
        self.note = QLabel("The app does not scan until a card is chosen.")
        self.note.setObjectName("emptyDetail")
        self.note.setWordWrap(True)
        box.addWidget(self.note)
        # Scan, then Not Now, on every platform (a button box would follow the platform's
        # order, which puts Not Now first on a Mac).
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.scan = QPushButton("Scan")
        self.scan.setDefault(True)
        self.scan.clicked.connect(self.accept)
        later = QPushButton("Not Now")
        later.clicked.connect(self.reject)
        buttons.addWidget(self.scan)
        buttons.addWidget(later)
        box.addLayout(buttons)
        self.set_cards(cards)

    def set_cards(self, cards):
        """Fill the menu (again, when the cards are listed after the prompt opened), keeping
        the selection."""
        current = self.chosen
        self.card.clear()
        for text, value in card_items(cards):
            self.card.addItem(text, value)
        index = self.card.findData(current)
        if index < 0:  # chosen by its address rather than its name
            index = next((n + 2 for n, c in enumerate(cards) if c.ip == current), 0)
        self.card.setCurrentIndex(index)

    def eventFilter(self, watched, event):
        if watched is self.card and event.type() == QEvent.KeyPress and \
                event.key() in (Qt.Key_Return, Qt.Key_Enter) and \
                not self.card.view().isVisible():
            self.chosen = self.value()
            self.accept()
            return True
        return super().eventFilter(watched, event)

    def keyPressEvent(self, event):
        """Enter: Scan; Esc: Not Now."""
        if event.key() in (Qt.Key_Return, Qt.Key_Enter):
            self.accept()
            return
        super().keyPressEvent(event)

    def value(self):
        """The chosen card: "" (every card), topology.WIRED or a card's name."""
        return self.card.currentData() or ""
