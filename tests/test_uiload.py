"""The windows drawn in Qt Designer (dante_mapper/gui/ui/*.ui): each file loads, into the kind
of window it says, with its named children as attributes; notes and headings use the theme's
properties."""

import glob
import os
import sys
import unittest
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from PySide6.QtWidgets import QApplication, QDialog, QMainWindow, QWidget  # noqa: E402

from dante_mapper.gui import uiload  # noqa: E402

APP = QApplication.instance() or QApplication([])
KINDS = {"QDialog": QDialog, "QMainWindow": QMainWindow, "QWidget": QWidget}


class UiFilesTest(unittest.TestCase):
    def files(self):
        found = sorted(glob.glob(os.path.join(uiload.UI_DIR, "*.ui")))
        self.assertTrue(found)
        return found

    def test_each_loads(self):
        for path in self.files():
            with self.subTest(os.path.basename(path)):
                top = ET.parse(path).getroot().find("widget")
                base = KINDS.get(top.get("class"), QWidget)()
                uiload.load_ui(base, os.path.basename(path))
                self.assertEqual(base.objectName(), top.get("name"))
                for element in top.iter("widget"):
                    if element is not top:
                        self.assertTrue(hasattr(base, element.get("name")), element.get("name"))

    def test_missing(self):
        with self.assertRaises(uiload.UiError):
            uiload.load_ui(QWidget(), "no-such-window")

    def test_place(self):
        holder = QWidget()
        child = uiload.place(holder, QWidget())
        self.assertIs(child.parent(), holder)


if __name__ == "__main__":
    unittest.main()
