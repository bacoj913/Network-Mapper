"""The text in every window can be selected and copied: labels, and the rows of tables."""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtGui import QStandardItem, QStandardItemModel  # noqa: E402
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QLabel,  # noqa: E402
                               QTableView, QWidget)

from dante_mapper.gui import theme  # noqa: E402
from dante_mapper.gui.widgets import table_text  # noqa: E402


class SelectableTextTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyleSheet(theme.stylesheet(
            {k: v.name() for k, v in theme.colors(False).items()}))

    @classmethod
    def tearDownClass(cls):
        cls.app.setStyleSheet("")

    def test_labels(self):
        """A plain label becomes selectable (the style sheet's rule, not an event filter on
        the application); a label with links keeps its links; a label subclass (a control)
        is left as it is."""
        class Control(QLabel):
            pass
        window = QWidget()
        plain, linked, control = QLabel("SW-FOH", window), QLabel(window), Control(window)
        linked.setTextInteractionFlags(Qt.LinksAccessibleByMouse)
        window.show()
        self.app.processEvents()
        self.assertTrue(plain.textInteractionFlags() & Qt.TextSelectableByMouse)
        self.assertTrue(linked.textInteractionFlags() & Qt.LinksAccessibleByMouse)
        self.assertTrue(linked.textInteractionFlags() & Qt.TextSelectableByMouse)
        self.assertFalse(control.textInteractionFlags() & Qt.TextSelectableByMouse)
        window.close()

    def test_no_application_filter(self):
        """Nothing written in Python filters every event of the application (it ran while Qt
        deleted widgets, and crashed)."""
        from dante_mapper.gui import widgets
        self.assertFalse(hasattr(widgets, "SelectableText"))

    def test_table_rows(self):
        """Copy gives every selected row, a line each, columns separated by tabs (hidden
        columns left out)."""
        model = QStandardItemModel(3, 3)
        for r, row in enumerate([("Error", "SW-A", "x"), ("Warning", "SW-B", "y"),
                                 ("Info", "SW-C", "z")]):
            for c, text in enumerate(row):
                model.setItem(r, c, QStandardItem(text))
        view = QTableView()
        view.setModel(model)
        view.setSelectionBehavior(QAbstractItemView.SelectRows)
        view.setSelectionMode(QAbstractItemView.ExtendedSelection)
        view.setColumnHidden(2, True)
        view.show()
        self.app.processEvents()
        self.assertEqual(view.selectionMode(), QAbstractItemView.ExtendedSelection)
        view.selectAll()
        self.assertEqual(table_text(view), "Error\tSW-A\nWarning\tSW-B\nInfo\tSW-C")
        view.close()


if __name__ == "__main__":
    unittest.main()
