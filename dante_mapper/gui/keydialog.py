"""The vendor key prompt: type the key, or choose the file that holds it (vendor-key.txt)."""

from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout, QLabel,
                               QLineEdit, QMessageBox, QPushButton, QVBoxLayout)

from ..profilelock import read_key_file


class KeyDialog(QDialog):
    """Vendor key: a password field and Choose File… (a key from a file needs no second entry)."""

    def __init__(self, parent, title, text, confirm=False):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.from_file = False
        box = QVBoxLayout(self)
        box.addWidget(QLabel(text))
        row = QHBoxLayout()
        self.key = QLineEdit()
        self.key.setEchoMode(QLineEdit.Password)
        self.key.textEdited.connect(self._typed)
        row.addWidget(self.key, 1)
        choose = QPushButton("Choose File…")
        choose.setToolTip("A text file with the vendor key on its first line")
        choose.clicked.connect(self._choose)
        row.addWidget(choose)
        box.addLayout(row)
        self.again = None
        if confirm:
            box.addWidget(QLabel("Vendor key again:"))
            self.again = QLineEdit()
            self.again.setEchoMode(QLineEdit.Password)
            box.addWidget(self.again)
        self.note = QLabel("")
        self.note.setObjectName("emptyDetail")
        box.addWidget(self.note)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._ok)
        buttons.rejected.connect(self.reject)
        box.addWidget(buttons)

    def _typed(self):
        """A key typed by hand replaces one read from a file."""
        if self.from_file:
            self.from_file = False
            self.note.setText("")
            if self.again is not None:
                self.again.setEnabled(True)

    def _choose(self):
        """Read the key from a file."""
        path, _ = QFileDialog.getOpenFileName(self, "Choose Vendor Key File", "",
                                              "Text files (*.txt *.key);;All files (*)")
        if not path:
            return
        try:
            key = read_key_file(path)
        except (OSError, ValueError) as err:
            QMessageBox.warning(self, self.windowTitle(), str(err))
            return
        self.key.setText(key)
        self.from_file = True
        self.note.setText("Key read from %s" % path.replace("\\", "/").rsplit("/", 1)[-1])
        if self.again is not None:
            self.again.clear()
            self.again.setEnabled(False)

    def _ok(self):
        """Accept when there is a key (and, typed for locking, entered the same twice)."""
        if not self.key.text():
            return
        if self.again is not None and not self.from_file and \
                self.again.text() != self.key.text():
            QMessageBox.warning(self, self.windowTitle(), "The keys do not match.")
            return
        self.accept()


def ask_key(parent, title, text="This profile is locked. Vendor key:", confirm=False):
    """The vendor key the user typed or chose a file for, or None if cancelled."""
    dialog = KeyDialog(parent, title, text, confirm)
    if dialog.exec() != QDialog.Accepted:
        return None
    return dialog.key.text()
