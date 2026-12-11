"""Buttons and drop-down lists show a focus outline only after the Tab key."""

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import (QApplication, QComboBox, QLineEdit, QPushButton,  # noqa: E402
                               QVBoxLayout, QWidget)

from dante_mapper.gui.widgets import install_keyboard_focus  # noqa: E402

APP = QApplication.instance() or QApplication([])
install_keyboard_focus(APP)


class KeyboardFocusTest(unittest.TestCase):
    def setUp(self):
        self.window = QWidget()
        layout = QVBoxLayout(self.window)
        self.field, self.button, self.box = QLineEdit(), QPushButton("Peak"), QComboBox()
        self.box.addItems(["A", "B"])
        for widget in (self.field, self.button, self.box):
            widget.setFocusPolicy(Qt.StrongFocus)
            layout.addWidget(widget)
        self.window.show()
        self.window.activateWindow()
        QApplication.processEvents()

    def tearDown(self):
        self.window.close()

    def test_click_gives_no_focus(self):
        """A clicked button and drop-down list take no keyboard focus."""
        self.assertEqual(self.button.focusPolicy(), Qt.TabFocus)
        self.assertEqual(self.box.focusPolicy(), Qt.TabFocus)
        QTest.mouseClick(self.button, Qt.LeftButton)
        self.assertFalse(self.button.hasFocus())

    def test_other_focus_dropped(self):
        """Focus a page gives a button (not from the keyboard) is dropped."""
        self.button.setFocus(Qt.OtherFocusReason)
        self.assertFalse(self.button.hasFocus())

    def test_tab_key_gives_focus(self):
        """The Tab key moves focus to the button."""
        self.field.setFocus(Qt.MouseFocusReason)
        QTest.keyClick(self.field, Qt.Key_Tab)
        self.assertTrue(self.button.hasFocus())

    def test_text_field_keeps_click_focus(self):
        """A text field still takes focus from a click."""
        QTest.mouseClick(self.field, Qt.LeftButton)
        self.assertTrue(self.field.hasFocus())


if __name__ == "__main__":
    unittest.main()
