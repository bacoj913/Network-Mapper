"""The garbage collector runs on the main thread only (gcguard.py): a background thread that
allocates never starts a collection, so it cannot read a Qt widget being deleted."""

import gc
import os
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

try:
    import PySide6
    del PySide6  # (only to see whether Qt is installed)
    HAVE_QT = True
except ImportError:
    HAVE_QT = False


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class MainThreadOnlyTest(unittest.TestCase):
    def test_collects_on_main_thread_only(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from dante_mapper.gui import gcguard
        app = QApplication.instance() or QApplication([])
        gcguard.install(app)
        gcguard.install(app)  # (once per application)
        self.assertFalse(gc.isenabled())
        threads = []

        def seen(phase, _info):
            if phase == "start":
                threads.append(threading.get_ident())
        gc.callbacks.append(seen)
        try:
            def churn():
                for _ in range(200000):
                    a = []
                    a.append(a)
            worker = threading.Thread(target=churn)
            worker.start()
            worker.join()
            self.assertNotIn(worker.ident, threads)
            end = time.monotonic() + 3
            while not threads and time.monotonic() < end:
                app.processEvents()
                time.sleep(0.05)
            self.assertTrue(threads)
            self.assertEqual(set(threads), {threading.get_ident()})
        finally:
            gc.callbacks.remove(seen)


if __name__ == "__main__":
    unittest.main()
