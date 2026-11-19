"""Errors → Suppress: one issue hidden for this session (not counted, not coloring its device,
listed under Suppressed), and Stop Suppressing brings it back."""

import importlib.util
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from dante_mapper import demo, topology  # noqa: E402


@unittest.skipUnless(importlib.util.find_spec("PySide6"), "PySide6 not installed")
class SuppressTest(unittest.TestCase):
    def test_suppress(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QSettings
        from PySide6.QtWidgets import QApplication
        from dante_mapper.gui import window
        QApplication.instance() or QApplication([])
        QSettings.setDefaultFormat(QSettings.IniFormat)
        with tempfile.TemporaryDirectory() as tmp:
            QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, tmp)
            win = window.MainWindow({"demo": True})
            model = topology.build(demo.raw())
            win.set_model(model)
            mine = {}
            for i in model["issues"]:
                if i.get("device") and i["severity"] in ("error", "warning"):
                    mine.setdefault(i["device"], []).append(i)
            device, issues = next(iter(mine.items()))
            section = win.sidebar.sections["problems"]
            before = section.text(0)
            self.assertIn(device, win._severity())
            for issue in issues:
                win.suppress_issue(issue["text"], device, True)
            self.assertNotEqual(section.text(0), before)
            self.assertNotIn(device, win._severity())  # (its light: no longer colored)
            groups = [section.child(i) for i in range(section.childCount())
                      if section.child(i).text(0).startswith("Suppressed")]
            self.assertEqual(groups[0].text(0), "Suppressed  (%d)" % len(issues))
            self.assertEqual(groups[0].child(0).text(0), issues[0]["text"])
            for issue in issues:
                win.suppress_issue(issue["text"], device, False)
            self.assertEqual(section.text(0), before)
            self.assertIn(device, win._severity())
            win.close()


if __name__ == "__main__":
    unittest.main()
