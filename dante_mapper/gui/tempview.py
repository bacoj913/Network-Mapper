"""Temperature History: a device's temperatures over time (an amplifier's power supply and
hottest module, a switch's sensors), from the scanner engine (temphistory), in the history
window of the meters (powersoftview.HistoryWindow): the same look in every style."""

import math
import time

from PySide6.QtCore import QEvent, QObject, Qt

from .. import temphistory, units
from .powersoftview import HistoryWindow, TimeGraph

FETCH = None  # (device id) -> its history: the engine's temp_history (set by the window)
FETCH_S = 5.0  # s: the history asked for again at most this often
SPANS = (("30 min", 1800), ("6 h", 6 * 3600), ("24 h", 24 * 3600))
COLORS = ("ok", "warning", "error")  # (a switch's sensors, one each; the power supply in blue)


def shown(celsius):
    """°C in the units shown (Settings → Units)."""
    return celsius * 9 / 5 + 32 if units.SYSTEM == "imperial" else celsius


def unit():
    return "°F" if units.SYSTEM == "imperial" else "°C"


def series(history):
    """[(label, points, color key)] to draw from a device's history: the power supply in blue;
    an amplifier's modules as one line, the hottest at each reading; else each sensor."""
    sensors = (history or {}).get("sensors") or {}
    out = []
    if "Power Supply" in sensors:
        out.append(("Power Supply", sensors["Power Supply"], "info"))
    modules = {k: v for k, v in sensors.items() if k.startswith("Module ")}
    if modules:
        hottest = {}
        for points in modules.values():
            for t, c in points:
                hottest[t] = max(c, hottest.get(t, c))
        out.append(("Hottest Module", sorted([t, c] for t, c in hottest.items()), "ok"))
    others = [k for k in sensors if k != "Power Supply" and k not in modules]
    for n, name in enumerate(sorted(others)):
        out.append((name, sensors[name], COLORS[n % len(COLORS)]))
    return out


class TempGraph(TimeGraph):
    """A device's temperatures (series), in °C or °F, the scale fitted to them."""

    LEFT = 56

    def unit(self):
        return unit()

    def __init__(self, source, span=SPANS[1][1]):
        super().__init__(span)
        self.source = source
        self.history, self.fetched = {}, 0.0

    def fetch(self):
        """The history from the engine, again when FETCH_S has passed."""
        now = time.monotonic()
        if FETCH is not None and now - self.fetched >= FETCH_S:
            self.fetched = now
            try:
                self.history = FETCH(self.source) or {}
            except Exception:  # (the helper busy or gone: the last one kept)
                pass
        return self.history

    def series(self):
        return series(self.fetch())

    def points(self, now=None):
        return self.series()

    def lines(self, now):
        lines = [([(t, shown(c)) for t, c in points], key, None)
                 for _, points, key in self.series()]
        seen = [v for points, _, _ in lines for t, v in points if t >= now - self.span]
        low, high = (min(seen), max(seen)) if seen else (shown(20.0), shown(60.0))
        step = 5.0 if high - low < 30 else 10.0 if high - low < 60 else 20.0
        self.bottom = math.floor((low - 5) / step) * step
        self.top = math.ceil((high + 5) / step) * step
        self.step = step
        return lines


class TempHistory(HistoryWindow):
    """A window: a device's temperatures over time, now and the highest."""

    SPANS = SPANS

    def __init__(self, source, title):
        super().__init__(TempGraph(source), title,
                         "Kept while the app runs: a reading at each scan and about every 30 s "
                         "between scans. The Log notes each %s change of the hottest sensor."
                         % ("9 °F" if units.SYSTEM == "imperial" else "%g °C"
                            % temphistory.LOG_STEP_C))

    def readout_text(self, lines):
        parts = ["%s %s" % (label, _text(points[-1][1])) for label, points, _ in lines if points]
        everything = [c for _, points, _ in lines for _, c in points]
        if everything:
            parts.append("Highest %s" % _text(max(everything)))
        return " · ".join(parts)

    def hover_text(self, values):
        labels = [label for label, _, _ in self.graph.series()]
        return " · ".join("%s %s" % (label, "—" if v is None else "%.0f %s" % (v, unit()))
                          for label, v in zip(labels, values or []))

    def csv_rows(self):
        sensors = (self.graph.fetch() or {}).get("sensors") or {}
        names = sorted(sensors)
        rows = {}
        for n, name in enumerate(names):
            for t, c in sensors[name]:
                rows.setdefault(t, [None] * len(names))[n] = shown(c)
        return (["%s (%s)" % (name, unit()) for name in names],
                [[t] + values for t, values in sorted(rows.items())])


def _text(celsius):
    return units.temp(round(celsius, 1))


class _Opener(QObject):
    """A click on a label: its device's Temperature History."""

    def __init__(self, label, source, name, open_it=None):
        super().__init__(label)
        self.source, self.name, self.open_it = source, name, open_it
        label.setCursor(Qt.PointingHandCursor)
        label.setToolTip("Click: temperature history")
        label.installEventFilter(self)

    def eventFilter(self, obj, event):
        """A left click opens the window; its press is kept from the tile or page under it
        (a Monitoring tile: the press opens Config)."""
        if event.type() in (QEvent.MouseButtonPress, QEvent.MouseButtonDblClick) and \
                event.button() == Qt.LeftButton:
            return True
        if event.type() == QEvent.MouseButtonRelease and event.button() == Qt.LeftButton:
            if self.open_it is not None:  # (a Powersoft amp: every sensor, statehistoryview)
                self.open_it()
            else:
                open_history(self.source, self.name)
            return True
        return False


def opener(label, source, name, open_it=None):
    """Make `label` open the Temperature History of the device with map id `source` (or call
    `open_it` to open another window)."""
    return _Opener(label, source, name, open_it)


def open_history(source, name):
    """Open a Temperature History window for the device with map id `source`."""
    window = TempHistory(source, "%s Temperature" % name)
    window.show()
    window.raise_()
    return window
