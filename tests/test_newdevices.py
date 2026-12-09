"""New devices flash for a few seconds on every page (gui/widgets.NewDevices)."""

import copy
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSettings  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

APP = QApplication.instance() or QApplication([])

from dante_mapper import demo, topology  # noqa: E402
from dante_mapper.gui import widgets  # noqa: E402


class NewDevicesTest(unittest.TestCase):

    def setUp(self):
        self.new = widgets.NewDevices.shared()
        self.new.until.clear()

    def test_flashes_for_ten_seconds(self):
        self.assertEqual(widgets.NewDevices.SECONDS, 10)
        self.new.add(["dev-1"])
        self.assertTrue(self.new.has("dev-1"))
        self.assertFalse(self.new.has("dev-2"))
        self.new.until["dev-1"] = time.monotonic() - 1  # (ten seconds later)
        self.new._tick()
        self.assertFalse(self.new.has("dev-1"))
        self.assertEqual(self.new.until, {})


class WindowTest(unittest.TestCase):
    """A scan with a device that was not in the one before: it flashes; on the first scan,
    nothing does."""

    def test_scan(self):
        from dante_mapper.gui import window
        QSettings.setDefaultFormat(QSettings.IniFormat)
        new = widgets.NewDevices.shared()
        new.until.clear()
        with tempfile.TemporaryDirectory() as tmp:
            QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, tmp)
            win = window.MainWindow({"demo": True})
            first = topology.build(demo.raw())
            gone = first["devices"][3]
            before = copy.deepcopy(first)
            before["devices"] = [d for d in before["devices"] if d["id"] != gone["id"]]
            before["generated"] = 1
            win.log_scan(before)
            self.assertEqual(new.until, {})  # (the first scan: nothing to compare with)
            first["generated"] = 2
            win.log_scan(first)
            self.assertEqual(list(new.until), [gone["id"]])
            win.set_model(first)
            row = win.view.map.rows.get(gone["id"])
            self.assertIsNotNone(row)
            # Every table that lists it has a flash over it.
            self.assertEqual(len(win.row_flashes), 5)
            new._tick()
            self.assertTrue(win.row_flashes[0].isVisible() or not win.isVisible())
            win.close()
        new.until.clear()


if __name__ == "__main__":
    unittest.main()
