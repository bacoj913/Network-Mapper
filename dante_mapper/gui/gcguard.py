"""Python's garbage collector run on the main thread only.

Automatic collection runs on whichever thread happens to allocate. When that is a background
thread (presence checks, readers) while the main thread is deleting a Qt widget, the collector
reads the half-deleted widget's Python wrapper and the app crashes (SIGSEGV in
SbkObject_tp_traverse). So automatic collection is turned off, and a timer on the main thread
collects instead, between events, when no widget is being deleted. Reference counting still
frees most objects at once; the collector only frees reference cycles.
"""

import gc

from PySide6.QtCore import QObject, QTimer

EVERY_MS = 500  # the youngest generation
MIDDLE = 10  # the middle generation every 10th time (5 s)
OLDEST = 60  # everything every 60th time (30 s)


class _Collector(QObject):
    def __init__(self, parent):
        super().__init__(parent)
        self.count = 0
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.collect)
        self.timer.start(EVERY_MS)

    def collect(self):
        self.count += 1
        generation = 2 if self.count % OLDEST == 0 else 1 if self.count % MIDDLE == 0 else 0
        gc.collect(generation)


def install(app):
    """Collect on `app`'s thread only (once per application)."""
    if app is None or app.property("gc_guard"):
        return
    gc.disable()
    app.setProperty("gc_guard", True)
    app._gc_collector = _Collector(app)
