"""The Live Impedance window: its scale, readout, reading, CSV and one window per amp."""

import os
import tempfile
import unittest

try:
    from PySide6.QtWidgets import QApplication
    HAVE_QT = True
except ImportError:
    HAVE_QT = False

POINTS = [(20.0, 7.0, -30.0, 0.1), (55.0, 28.0, 2.0, 0.1), (400.0, 6.5, -10.0, 0.1),
          (20000.0, 13.0, 40.0, 0.1)]


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class ImpedanceViewTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])

    def test_scale_and_summary(self):
        from dante_mapper.gui import impedanceview as iv
        self.assertEqual(iv.ohm_scale(POINTS), (35, 5))
        self.assertEqual(iv.hz_text(409.2), "409")
        self.assertEqual(iv.hz_text(1234), "1.23k")
        self.assertEqual(iv.summary(POINTS, 8), "Nominal 8 Ω · Lowest 6.5 Ω at 400 Hz")
        self.assertEqual(iv.summary([]), "")

    def test_window(self):
        from dante_mapper.gui import impedanceview as iv
        calls = []
        w = iv.ImpedanceWindow("192.0.2.10", "AMP-1", 4, nominal={1: 8},
                               read=lambda n: {"channel": n, "points": POINTS},
                               reset=lambda n: calls.append(n))
        w.outputs.buttons[1].click()
        w._done(1, w._read(1), "")
        self.assertEqual(w.graph.points, POINTS)
        self.assertIn("Lowest 6.5 Ω", w.readout.text())
        w._done(1, None, "timed out")
        self.assertEqual(w.readout.text(), "Out 2: timed out")
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "z.csv")
            self.assertEqual(w.write_csv(path), 4)
            with open(path, encoding="utf-8") as f:
                self.assertTrue(f.readline().startswith("Frequency (Hz)"))
        w.close()


if __name__ == "__main__":
    unittest.main()
