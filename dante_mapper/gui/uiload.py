"""Windows drawn in Qt Designer: dante_mapper/gui/ui/<name>.ui, read when the window is made, so
a change saved in Designer shows the next time the app starts (no build step).

    from .uiload import load_ui
    load_ui(self, "keydialog")

gives `self` (a QDialog, QWidget or QMainWindow, the .ui file's top level) the file's layout,
properties and children; each named child and layout becomes an attribute (self.key,
self.buttons, ...), so the code finds them by the names set in Designer.

Conventions in the .ui files (docs/design-language.md):
- Notes (secondary, word-wrapped text): a QLabel with the property note = true.
- Settings group headings: a QLabel with the property heading = true.
- Parts the code draws or fills (the map, meters, lists made from a scan): an empty QWidget
  (or layout) with a name; the code puts its own widget in it (see `place`).
- Colors come from the app's theme when it runs; Designer shows Qt's plain style.
"""

import os

from PySide6.QtCore import QDir, QFile, QIODevice
from PySide6.QtUiTools import QUiLoader
from PySide6.QtWidgets import QVBoxLayout

UI_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ui")


class UiError(Exception):
    pass


class _Loader(QUiLoader):
    """A loader that builds into an existing object (the window being made) instead of a new
    one, and keeps each named child and layout as an attribute of it."""

    def __init__(self, base):
        super().__init__()
        self.base = base
        self.top = True  # (the first widget asked for is the file's top level)

    def createWidget(self, class_name, parent=None, name=""):
        if self.top:
            self.top = False
            return self.base  # (the top level: the window itself)
        widget = super().createWidget(class_name, parent, name)
        if name:
            setattr(self.base, name, widget)
        return widget

    def createLayout(self, class_name, parent=None, name=""):
        layout = super().createLayout(class_name, parent, name)
        if name:
            setattr(self.base, name, layout)
        return layout


def path(name):
    """A .ui file's path by its name ("keydialog" -> .../ui/keydialog.ui)."""
    return os.path.join(UI_DIR, name if name.endswith(".ui") else name + ".ui")


def load_ui(base, name):
    """Build `base` from ui/<name>.ui. Raises UiError if the file is missing or invalid."""
    file = QFile(path(name))
    if not file.open(QIODevice.ReadOnly):
        raise UiError("%s: %s" % (path(name), file.errorString()))
    try:
        loader = _Loader(base)
        loader.setWorkingDirectory(QDir(os.path.dirname(path(name))))
        if loader.load(file) is None:
            raise UiError("%s: %s" % (path(name), loader.errorString()))
    finally:
        file.close()
    return base


def place(holder, widget):
    """Put a widget the code makes into a placeholder from a .ui file (an empty QWidget)."""
    layout = holder.layout()
    if layout is None:
        layout = QVBoxLayout(holder)
        layout.setContentsMargins(0, 0, 0, 0)
    layout.addWidget(widget)
    return widget
