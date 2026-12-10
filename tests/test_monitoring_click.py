"""An amplifier clicked in Monitoring: Config shows its Controls, and stays on it when the map
is updated (the device selected before does not come back)."""

import importlib.util
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from dante_mapper import demo, topology  # noqa: E402


@unittest.skipUnless(importlib.util.find_spec("PySide6"), "PySide6 not installed")
class MonitoringClickTest(unittest.TestCase):
    def test_amp_stays_in_config_after_update(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QSettings
        from PySide6.QtWidgets import QApplication
        from dante_mapper.gui import window
        app = QApplication.instance() or QApplication([])
        QSettings.setDefaultFormat(QSettings.IniFormat)
        with tempfile.TemporaryDirectory() as tmp:
            QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, tmp)
            win = window.MainWindow({"demo": True})
            model = topology.build(demo.raw())
            win.set_model(model)
            by_name = {d["name"]: d["id"] for d in model["devices"]}
            win.select("device", by_name["FOH-CONSOLE"])
            win._monitoring_activated(by_name["AMP-SUB"])
            app.processEvents()
            page = win.switches_page
            self.assertIs(win.tabs.currentWidget(), page)
            self.assertEqual(page.picker.currentData(), by_name["AMP-SUB"])
            win.set_model(model)  # (a map update)
            app.processEvents()
            self.assertEqual(page.picker.currentData(), by_name["AMP-SUB"])
            win.close()


if __name__ == "__main__":
    unittest.main()
