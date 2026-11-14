"""Speed on a large network (100 switches, 2,000 devices, simulated): building the map, laying
it out and drawing it. The limits are several times today's times (0.1 s, 0.04 s and 0.2 s on a
recent computer), so that only a real slowdown fails."""

import os
import sys
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from dante_mapper import demo, layout, topology  # noqa: E402

try:
    import PySide6
    del PySide6
    HAVE_QT = True
except ImportError:
    HAVE_QT = False


class LargeNetworkTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.raw = demo.large(switches=100, devices=2000)

    def timed(self, call):
        started = time.perf_counter()
        result = call()
        return result, time.perf_counter() - started

    def test_build_and_layout(self):
        model, seconds = self.timed(lambda: topology.build(self.raw))
        self.assertLess(seconds, 1.0, "building the map took %.2f s" % seconds)
        _, seconds = self.timed(lambda: layout.build(model))
        self.assertLess(seconds, 0.5, "laying out the map took %.2f s" % seconds)

    @unittest.skipUnless(HAVE_QT, "PySide6 is not installed")
    def test_redraw(self):
        """A new map (a rescan, a live change) is drawn without freezing the window."""
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QSettings
        from PySide6.QtWidgets import QApplication
        from dante_mapper.gui import window
        import tempfile
        app = QApplication.instance() or QApplication([])
        QSettings.setDefaultFormat(QSettings.IniFormat)
        with tempfile.TemporaryDirectory() as tmp:
            QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, tmp)
            win = window.MainWindow({"demo": True})
            win.resize(1400, 900)
            model = topology.build(self.raw)
            win.set_model(model)
            app.processEvents()
            _, seconds = self.timed(lambda: (win.set_model(model), app.processEvents()))
            win.close()
        self.assertLess(seconds, 1.5, "redrawing a 2,000-device map took %.2f s" % seconds)


if __name__ == "__main__":
    unittest.main()
