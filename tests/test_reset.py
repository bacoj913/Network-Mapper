"""python -m dante_mapper.reset: what the app remembers is cleared; logins and the company
profile are kept unless --all."""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

try:
    import PySide6
    del PySide6
    HAVE_QT = True
except ImportError:
    HAVE_QT = False


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class ResetTest(unittest.TestCase):
    def settings(self, tmp):
        from PySide6.QtCore import QSettings
        s = QSettings(os.path.join(tmp, "s.ini"), QSettings.IniFormat)
        s.setValue("event_log", "[1, 2]")
        s.setValue("labels", "{}")
        s.setValue("naming_profile", "profile")
        s.setValue("options", json.dumps({"logins": [{"user": "u"}], "interface": "en1",
                                          "pa_mode": True}))
        return s

    def test_reset(self):
        from dante_mapper import reset
        with tempfile.TemporaryDirectory() as tmp:
            s = self.settings(tmp)
            log = os.path.join(tmp, "app.log")
            open(log, "w").close()
            reset.reset(s, log_file=log, say=lambda line: None)
            self.assertEqual(sorted(s.allKeys()), ["naming_profile", "options"])
            self.assertEqual(json.loads(s.value("options")),
                             {"logins": [{"user": "u"}], "interface": "en1"})
            self.assertFalse(os.path.exists(log))
            s = self.settings(tmp)
            reset.reset(s, everything=True, say=lambda line: None)
            self.assertEqual(s.allKeys(), [])


if __name__ == "__main__":
    unittest.main()
