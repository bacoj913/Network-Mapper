"""A Status grid row over time (statehistory): a step graph for each channel, a problem or
a backup high and filled in its color, now at the right. Opened by clicking a cell in the
Status window."""

import csv
import math
import time

from PySide6.QtCore import QPointF, QRectF, QSettings, Qt
from PySide6.QtGui import QFont, QPainter, QPen
from PySide6.QtWidgets import QCheckBox, QLabel

from .. import statehistory, units
from . import theme
from .powersoftview import HistoryWindow, TimeGraph, time_ago
from .widgets import Segmented

SPANS = (("5 min", 300), ("30 min", 1800), ("2 h", 7200), ("24 h", 86400))


class StateGraph(TimeGraph):
    """A step graph for each column of one Status row: OK on the floor, a problem at the top
    (a priority by its number), filled in its color; a break where it was not read; the
    chosen column's name in bold."""

    LEFT, BAND_H, BAND_GAP = 124, 30, 16
    NAME_W = 56  # px: the column's name, left of its lane's value labels
    PRIORITY_H = 56  # px: a priority lane (P1 to P4 marked)

    def __init__(self, device, grid, key, columns, chosen, span=1800):
        super().__init__(span)
        self.device, self.grid, self.key = device, grid, key
        self.columns, self.chosen = list(columns), chosen
        self.band_h = self.PRIORITY_H if key == "rank" else self.BAND_H
        self.setMinimumSize(480, self.TOP + self.BOTTOM + 8 +
                            len(self.columns) * (self.band_h + self.BAND_GAP))

    def levels(self, points):
        """The lane's y axis: [(height 0 to 1, label)]. A priority: P1 to P4; otherwise the
        floor's state (OK) and the states seen at the top ("On", "Alarm")."""
        if self.key == "rank":
            return [(k / 3.0, "P%d" % (k + 1)) for k in range(4)]
        floor, top = [], []
        for _, text, _ in points:
            if text is None:
                continue
            seen = floor if self.height_of(text) == 0 else top
            if text not in seen:
                seen.append(text)
        return [(0.0, "/".join(floor) or "OK"), (1.0, "/".join(top) or "Problem")]

    def height_of(self, text):
        """A state's height in its lane, 0 to 1: OK at the floor, a problem at the top; a
        priority by its number (P1 at the floor, P4 at the top)."""
        if text and text[0] == "P" and text[1:].isdigit():
            return min(1.0, (int(text[1:]) - 1) / 3.0)
        return 0.0 if text in ("OK", "Off", "0") else 1.0

    def bands(self, now):
        since = now - self.span
        return [statehistory.history(self.device, self.grid, self.key, c, since)
                for c in self.columns]

    def points(self, now=None):
        """The chosen column's changes in the span (the window's readout)."""
        now = statehistory.now() if now is None else now
        return statehistory.history(self.device, self.grid, self.key,
                                    self.columns[self.chosen], now - self.span)

    def values_at(self, t, now):
        out = []
        for points in self.bands(now):
            value = None
            for when, text, _ in points:
                if when > t:
                    break
                value = text
            out.append(value)
        return out

    def paintEvent(self, _):
        c = theme.colors(theme.is_dark())
        now = statehistory.now()
        area = self.area()
        with QPainter(self) as p:
            font = QFont(self.font())
            font.setPixelSize(10)
            p.setFont(font)
            p.fillRect(area, c["base"])

            def x_of(t):
                return area.left() + area.width() * (1 - (now - t) / float(self.span))
            p.setPen(c["muted"])
            for k in range(5):  # (time marks: now at the right)
                ago = self.span * (4 - k) / 4
                x = area.left() + area.width() * k / 4
                box = QRectF(x - 30, area.bottom() + 2, 60, self.BOTTOM - 2)
                if k == 0:
                    box.moveLeft(x)
                elif k == 4:
                    box.moveRight(x)
                p.drawText(box, Qt.AlignVCenter | (Qt.AlignLeft if k == 0 else Qt.AlignRight
                                                   if k == 4 else Qt.AlignHCenter),
                           "Now" if not ago else time_ago(ago, self.span))
            bands = self.bands(now)
            if not any(bands):
                p.drawText(area, Qt.AlignCenter, "No readings yet")
                return
            for n, (column, points) in enumerate(zip(self.columns, bands)):
                y = area.top() + 4 + n * (self.band_h + self.BAND_GAP)
                lane = QRectF(area.left(), y, area.width(), self.band_h)
                label = QFont(font)
                label.setBold(n == self.chosen)
                p.setFont(label)
                p.setPen(c["muted"])
                p.drawText(QRectF(0, y, self.NAME_W - 4, self.band_h),
                           Qt.AlignRight | Qt.AlignVCenter, column)
                p.setFont(font)
                # The y axis: each level's label, a tick and a faint line across the lane.
                p.drawLine(QPointF(lane.left(), lane.top()), QPointF(lane.left(), lane.bottom()))
                width = self.LEFT - self.NAME_W - 8
                for height, text in self.levels(points):
                    yl = lane.bottom() - 2 - height * (lane.height() - 4)
                    p.setPen(c["muted"])
                    p.drawText(QRectF(self.NAME_W, yl - 7, width, 14),
                               Qt.AlignRight | Qt.AlignVCenter,
                               p.fontMetrics().elidedText(text, Qt.ElideRight, int(width)))
                    p.drawLine(QPointF(lane.left() - 3, yl), QPointF(lane.left(), yl))
                    if height:
                        p.setPen(QPen(c["faint"], 1, Qt.DotLine))
                        p.drawLine(QPointF(lane.left(), yl), QPointF(lane.right(), yl))
                p.setPen(QPen(c["faint"], 1, Qt.DotLine))  # (the lane's floor: OK, P1)
                p.drawLine(QPointF(lane.left(), lane.bottom()),
                           QPointF(lane.right(), lane.bottom()))
                p.save()
                p.setClipRect(area)
                line, last = None, None
                for (t, text, severity), nxt in zip(points, points[1:] + [(now, None, None)]):
                    if text is None:  # (not read: a break in the line)
                        line, last = None, None
                        continue
                    x, x2 = max(area.left(), x_of(t)), x_of(nxt[0])
                    yv = lane.bottom() - 2 - self.height_of(text) * (lane.height() - 4)
                    if severity:  # (a problem or a backup: filled under in its color)
                        fill = c[severity].__class__(c[severity])
                        fill.setAlpha(90)
                        p.fillRect(QRectF(x, yv, max(0.5, x2 - x), lane.bottom() - yv), fill)
                    p.setPen(QPen(c[severity] if severity else c["ok"], 1.5))
                    if line is not None and last is not None:
                        p.drawLine(QPointF(x, last), QPointF(x, yv))  # (the step)
                    p.drawLine(QPointF(x, yv), QPointF(x2, yv))
                    if severity and p.fontMetrics().horizontalAdvance(text) + 8 < x2 - x:
                        p.setPen(c["text"])
                        p.drawText(QRectF(x, lane.top(), x2 - x, yv - lane.top() + 12),
                                   Qt.AlignCenter, text)
                    line, last = True, yv
                p.restore()
            if self.hover is not None:
                p.setPen(QPen(c["text"], 1, Qt.DashLine))
                p.drawLine(QPointF(self.hover, area.top()), QPointF(self.hover, area.bottom()))


class StateHistory(HistoryWindow):
    """A window: one Status row over time, a band for each channel."""

    SPANS = SPANS

    def __init__(self, device, grid, key, columns, chosen, title, note, parent=None):
        super().__init__(StateGraph(device, grid, key, columns, chosen, SPANS[1][1]), title,
                         note, parent)
        self.resize(640, max(240, self.graph.minimumHeight() + 90))

    def readout_text(self, points):
        g = self.graph
        if not points or points[-1][1] is None:
            return ""
        changed = sum(1 for _, text, _ in points[1:] if text is not None)
        return "%s now %s · %d change%s" % (g.columns[g.chosen], points[-1][1], changed,
                                            "" if changed == 1 else "s")

    def hover_text(self, values):
        g = self.graph
        return " · ".join("%s %s" % (c, "—" if v is None else v)
                          for c, v in zip(g.columns, values or [None] * len(g.columns)))

    def write_csv(self, path):
        """Every change kept: a row each, every channel's state then."""
        g = self.graph
        rows = statehistory.changes(g.device, g.grid, g.key, g.columns)
        with open(path, "w", newline="", encoding="utf-8") as f:
            out = csv.writer(f)
            out.writerow(["Time"] + g.columns)
            for t, values in rows:
                out.writerow([time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t))] +
                             ["" if values[c] is None else values[c] for c in g.columns])
        return len(rows)


class TempGraph(TimeGraph):
    """Every temperature sensor over time (statehistory grid "temps"): the hottest in the
    amp's state color (green, amber near its maximum, red in protection), the others thin
    and gray; in the user's units."""

    def __init__(self, device, columns, span=1800, source=None):
        super().__init__(span)
        self.device, self.source = device, source
        self.history, self.fetched = {}, 0.0
        self.columns = list(columns) or self.engine_columns()
        self.setMinimumSize(480, 260)

    def fetch(self):
        """The engine's temperatures of the amp (every sensor, at each scan and every 30 s
        between scans; tempview.FETCH), again when tempview.FETCH_S has passed."""
        from . import tempview
        now = time.monotonic()
        if self.source and tempview.FETCH is not None and \
                now - self.fetched >= tempview.FETCH_S:
            self.fetched = now
            try:
                self.history = tempview.FETCH(self.source) or {}
            except Exception:  # (the helper busy or gone: the last one kept)
                pass
        return self.history

    def engine_columns(self):
        """The columns from the engine's sensors (no reading here yet): the hottest, the
        modules in order, then the power supply."""
        names = sorted((self.fetch() or {}).get("sensors") or {},
                       key=lambda n: (n == "Power Supply", n))
        return ["Hottest"] + names if names else []

    def unit(self):
        return "°F" if units.SYSTEM == "imperial" else "°C"

    @staticmethod
    def shown(celsius):
        return celsius * 9 / 5 + 32 if units.SYSTEM == "imperial" else celsius

    def series(self, now):
        """Each column's [(time, value in the user's units, severity)] in the span."""
        since = now - self.span
        sensors = (self.fetch() or {}).get("sensors") or {}
        hottest = {}  # (by the second: one reading of every sensor)
        for points in sensors.values():
            for t, c in points:
                second = round(t)
                hottest[second] = max(c, hottest.get(second, c))
        out = []
        for n, c in enumerate(self.columns):
            points = [(t, None if text is None else self.shown(float(text)), severity)
                      for t, text, severity in statehistory.history(
                          self.device, "temps", "temps", c, since)]
            # (the engine's readings too, where this window has none of its own)
            engine = sorted(hottest.items()) if n == 0 else list(sensors.get(c) or [])
            mine = {round(t) for t, _, _ in points}
            points += [(t, self.shown(c), None) for t, c in engine
                       if t >= since and round(t) not in mine]
            out.append(sorted(points, key=lambda point: point[0]))
        return out

    def hottest_at(self, values):
        """Which sensor is the hottest, given every column's value at one time."""
        sensors = [(v, c) for c, v in zip(self.columns[1:], values[1:]) if v is not None]
        return max(sensors)[1] if sensors else ""

    def points(self, now=None):
        """The hottest's points (the window's readout)."""
        now = statehistory.now() if now is None else now
        return [(t, v) for t, v, _ in self.series(now)[0]]

    def lines(self, now):
        series = self.series(now)
        values = [v for points in series for _, v, _ in points if v is not None]
        step = 10.0
        self.bottom = step * (min(values) // step - 1) if values else 0.0
        self.top = step * (max(values) // step + 2) if values else 100.0
        self.step = step if (self.top - self.bottom) / step <= 8 else 2 * step
        out = [([(t, v) for t, v, _ in points],) + self.look(name)
               for name, points in zip(self.columns[1:], series[1:])]
        for key, severity in (("ok", None), ("warning", "warning"), ("error", "error")):
            # (the hottest in its state's color: a break where it is in another state)
            out.append(([(t, v if s == severity else None) for t, v, s in series[0]] if
                        series else [], key, None, {"width": 2.5}))
        return out

    banded = False  # (Bands: a band for each sensor, each on its own scale; else one graph)
    BAND_H, BAND_GAP, NAME_W = 40, 8, 84

    def set_banded(self, on):
        self.banded = bool(on)
        self.LEFT = 124 if on else TimeGraph.LEFT
        self.setMinimumHeight(self.TOP + self.BOTTOM + 8 + len(self.columns) *
                              (self.BAND_H + self.BAND_GAP) if on else 260)
        self.update()

    def paintEvent(self, event):
        if not self.banded:
            return super().paintEvent(event)
        c = theme.colors(theme.is_dark())
        now = statehistory.now()
        lines = self.lines(now)
        hottest = lines[-3:]  # (the hottest: a line per state)
        by_column = [[line] for line in lines[:-3]]
        by_column.insert(0, hottest)
        area = self.area()
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            font = QFont(self.font())
            font.setPixelSize(10)
            p.setFont(font)
            p.fillRect(area, c["base"])

            def x_of(t):
                return area.left() + area.width() * (1 - (now - t) / float(self.span))
            p.setPen(c["muted"])
            for k in range(5):  # (time marks: now at the right)
                ago = self.span * (4 - k) / 4
                x = area.left() + area.width() * k / 4
                box = QRectF(x - 30, area.bottom() + 2, 60, self.BOTTOM - 2)
                if k == 0:
                    box.moveLeft(x)
                elif k == 4:
                    box.moveRight(x)
                p.drawText(box, Qt.AlignVCenter | (Qt.AlignLeft if k == 0 else Qt.AlignRight
                                                   if k == 4 else Qt.AlignHCenter),
                           "Now" if not ago else time_ago(ago, self.span))
            if not any(line[0] for line in lines):
                p.drawText(area, Qt.AlignCenter, "No readings yet")
                return
            unit = self.unit()
            for n, (column, group) in enumerate(zip(self.columns, by_column)):
                y = area.top() + 4 + n * (self.BAND_H + self.BAND_GAP)
                lane = QRectF(area.left(), y, area.width(), self.BAND_H)
                label = QFont(font)
                label.setBold(n == 0)
                p.setFont(label)
                p.setPen(c["muted"])
                if n == 0:  # (the hottest: which sensor it is now, under its name)
                    p.drawText(QRectF(0, y, self.NAME_W - 4, self.BAND_H / 2),
                               Qt.AlignRight | Qt.AlignBottom, column)
                    p.setFont(font)
                    p.drawText(QRectF(0, y + self.BAND_H / 2, self.NAME_W - 4, self.BAND_H / 2),
                               Qt.AlignRight | Qt.AlignTop,
                               self.hottest_at(self.values_at(now, now)))
                else:
                    p.drawText(QRectF(0, y, self.NAME_W - 4, self.BAND_H),
                               Qt.AlignRight | Qt.AlignVCenter, column)
                p.setFont(font)
                p.drawLine(QPointF(lane.left(), lane.top()), QPointF(lane.left(), lane.bottom()))
                # (its own scale: its readings in the span, a degree or more above and below)
                seen = [v for points, *_ in group for t, v in points
                        if v is not None and t >= now - self.span]
                low = math.floor(min(seen) - 1) if seen else 0.0
                high = math.ceil(max(seen) + 1) if seen else 1.0
                for value in (high, low):  # (its top and bottom, inside the band)
                    yl = lane.top() if value == high else lane.bottom()
                    p.setPen(c["muted"])
                    p.drawText(QRectF(self.NAME_W, lane.top() if value == high else
                                      lane.bottom() - 12, self.LEFT - self.NAME_W - 8, 12),
                               Qt.AlignRight | (Qt.AlignTop if value == high else
                                                Qt.AlignBottom), "%g %s" % (value, unit))
                    p.setPen(QPen(c["faint"], 1, Qt.DotLine))
                    p.drawLine(QPointF(lane.left(), yl), QPointF(lane.right(), yl))
                p.save()
                p.setClipRect(lane.adjusted(0, -2, 0, 2))
                for points, key, _fill, *style in group:
                    style = style[0] if style else {}
                    pen = QPen(c[key], min(2.0, style.get("width", 1.5)) if n else 2.0)
                    if style.get("dashed"):
                        pen.setStyle(Qt.DashLine)
                    p.setPen(pen)
                    last = None
                    for (t, v), (t2, _) in zip(points, points[1:] + [(now, None)]):
                        if v is None:
                            last = None
                            continue
                        x, x2 = max(area.left(), x_of(t)), x_of(t2)
                        yv = lane.bottom() - (v - low) / max(1e-6, high - low) * lane.height()
                        if last is not None:
                            p.drawLine(QPointF(x, last), QPointF(x, yv))
                        p.drawLine(QPointF(x, yv), QPointF(x2, yv))
                        last = yv
                p.restore()
            if self.hover is not None:
                p.setPen(QPen(c["text"], 1, Qt.DashLine))
                p.drawLine(QPointF(self.hover, area.top()), QPointF(self.hover, area.bottom()))

    colored = False  # (Color each sensor: a color per module, side B dashed; else gray)
    MODULE_COLORS = ("info", "multicast", "avb", "switch")  # (Module 1 to 4)

    def look(self, name):
        """A sensor's (color key, fill, style): gray and thin, or its module's color (side B
        dashed; the power supply in slate) with Color each sensor."""
        if not self.colored:
            return ("muted" if self.banded else "faint"), None, {"width": 1.0}
        parts = name.split()
        if parts[0] == "Module" and parts[1].isdigit():
            key = self.MODULE_COLORS[(int(parts[1]) - 1) % len(self.MODULE_COLORS)]
            return key, None, {"dashed": parts[-1] == "B"}
        return "other", None, {}

    def values_at(self, t, now):
        out = []
        for points in self.series(now):
            value = None
            for when, v, _ in points:
                if when > t:
                    break
                value = v
            out.append(value)
        return out


class TempHistory(HistoryWindow):
    """A window: every temperature sensor of an amplifier over time."""

    SPANS = SPANS

    def __init__(self, device, columns, title, note, parent=None, source=None):
        super().__init__(TempGraph(device, columns, SPANS[1][1], source), title, note, parent)
        self.colors = QCheckBox("Color each sensor")
        self.colors.setToolTip("A color for each amp module (side A solid, side B dashed), "
                               "the power supply in gray-blue; off: every sensor in gray")
        self.layout().itemAt(0).layout().insertWidget(1, self.colors)
        self.key = QLabel()  # (the colors' key, under the graph)
        self.key.setWordWrap(True)
        self.layout().insertWidget(2, self.key)
        banded = 1 if QSettings().value("temp_bands", False, type=bool) else 0
        self.view = Segmented([("One Graph", "Every sensor on one graph"),
                               ("Bands", "A band for each sensor, each on its own scale")],
                              banded)
        self.view.changed.connect(self._banded)
        self.layout().itemAt(0).layout().insertWidget(1, self.view)
        # (the readout on a line of its own under the buttons: the top row is full)
        self.layout().itemAt(0).layout().removeWidget(self.readout)
        self.readout.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.layout().insertWidget(1, self.readout)
        self.layout().itemAt(0).layout().insertStretch(3, 1)
        self.colors.toggled.connect(self._colored)
        self.colors.setChecked(QSettings().value("temp_colors", False, type=bool))
        self._banded(banded)
        self._colored(self.colors.isChecked())

    def _banded(self, index):
        QSettings().setValue("temp_bands", index == 1)
        self.graph.set_banded(index == 1)
        self._colored(self.colors.isChecked())
        self.resize(self.width() if self.isVisible() else 720,
                    max(380, self.graph.minimumHeight() + 110) if index == 1 else 380)

    def _colored(self, on):
        QSettings().setValue("temp_colors", bool(on))
        g = self.graph
        g.colored = bool(on)
        c = theme.colors(theme.is_dark())
        parts = []
        for name in g.columns[1:]:
            if name.endswith(" B"):
                continue  # (shown with its side A: one key per module)
            key = g.look(name)[0]
            label = name[:-2] if name.endswith(" A") else name
            parts.append('<span style="color:%s">━━</span> %s' % (c[key].name(), label) +
                         (" (A solid, B dashed)" if name.endswith(" A") and not parts else ""))
        self.key.setText("&nbsp;&nbsp;&nbsp;".join(parts))
        self.key.setVisible(bool(on))
        g.update()

    def _text(self, value):
        return "—" if value is None else "%g %s" % (round(value), self.graph.unit())

    def readout_text(self, points):
        values = [v for _, v in points if v is not None]
        if not values:
            return ""
        g = self.graph
        now = statehistory.now()
        highest = max((v, t) for t, v in points if v is not None)
        return "Hottest now %s (%s) · Highest %s (%s)" % (
            self._text(points[-1][1]), g.hottest_at(g.values_at(now, now)),
            self._text(highest[0]), g.hottest_at(g.values_at(highest[1], now)))

    def hover_text(self, values):
        values = list(values or [])
        if not values:
            return ""
        return "Hottest %s (%s) · " % (self._text(values[0]), self.graph.hottest_at(values)) \
            + " · ".join("%s %s" % (c, self._text(v))
                         for c, v in zip(self.graph.columns[1:], values[1:]))

    def write_csv(self, path):
        """Every reading kept: a row each, every sensor's value then."""
        g = self.graph
        span, g.span = g.span, 10 ** 9  # (everything kept, not only the span shown)
        try:
            now = statehistory.now()
            series = g.series(now)
            times = sorted({t for points in series for t, _, _ in points})
            rows = [(t, g.values_at(t, now)) for t in times]
        finally:
            g.span = span
        with open(path, "w", newline="", encoding="utf-8") as f:
            out = csv.writer(f)
            out.writerow(["Time"] + ["%s (%s)" % (c, g.unit()) for c in g.columns])
            for t, values in rows:
                out.writerow([time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t))] +
                             ["" if v is None else "%.1f" % v for v in values])
        return len(rows)


AMP_NOTE = ("Read at each scan and about every 30 s, every second while the amp's Monitoring "
            "tile or Status window is open; kept while the app runs. The hottest in its "
            "state's color.")


def open_amp_temps(ip, source, name, columns, parent=None):
    """A Powersoft amp's Temperature History: every sensor, from its readings here and the
    engine's (the map id `source`)."""
    window = TempHistory(ip, columns, "%s Temperature History" % name, AMP_NOTE, parent,
                         source)
    window.show()
    window.raise_()
    return window


READING_NOTE = ("Mains and processor read about every 30 s, meters every 5 s while open. "
                "Saved with the map.")
READING_COLORS = ("ok", "info", "warning", "multicast", "avb", "switch", "other")


def nice_step(span):
    """A round step for a scale `span` wide: 1, 2 or 5 times a power of ten, about 4 lines."""
    raw = max(span, 1e-9) / 4.0
    power = 10 ** math.floor(math.log10(raw))
    for k in (1, 2, 5, 10):
        if raw <= k * power:
            return k * power
    return 10 * power


class ReadingGraph(TimeGraph):
    """Readings over time (statehistory, numbers): a line for each of `lines` [(grid, row key,
    column, name)], the first in green, the next in blue; the scale fitted to them."""

    def __init__(self, device, unit, lines, span=1800):
        super().__init__(span)
        self.device, self.unit_text, self.series_keys = device, unit, list(lines)
        self.setMinimumSize(480, 240)

    def unit(self):
        return self.unit_text

    def series(self, now):
        since = now - self.span
        out = []
        for grid, key, column, _ in self.series_keys:
            points = []
            for t, text, _ in statehistory.history(self.device, grid, key, column, since):
                try:
                    points.append((t, None if text is None else float(text)))
                except ValueError:
                    points.append((t, None))
            out.append(points)
        return out

    def points(self, now=None):
        now = statehistory.now() if now is None else now
        return self.series(now)[0] if self.series_keys else []

    def lines(self, now):
        series = self.series(now)
        values = [v for points in series for t, v in points
                  if v is not None and t >= now - self.span]
        low, high = (min(values), max(values)) if values else (0.0, 1.0)
        if self.unit_text == "%":
            low, high = 0.0, max(100.0, high)
        step = nice_step(high - low if high > low else max(abs(high), 1.0))
        self.step = step
        self.bottom = step * math.floor(low / step - (0 if high > low else 1))
        self.top = step * math.ceil(high / step + (0 if high > low else 1))
        if self.top <= self.bottom:
            self.top = self.bottom + step
        return [(points, READING_COLORS[n % len(READING_COLORS)], None,
                 {"width": 2.0 if n == 0 else 1.5})
                for n, points in enumerate(series)]


class ReadingHistory(HistoryWindow):
    """A window: one reading over time (mains, an output's voltage, a source's level..),
    now and the highest shown."""

    SPANS = SPANS

    def __init__(self, device, title, unit, lines, parent=None, note=READING_NOTE):
        super().__init__(ReadingGraph(device, unit, lines, SPANS[1][1]), title, note, parent)
        c = theme.colors(theme.is_dark())
        if len(lines) > 1:  # (the lines' key, under the graph)
            key = QLabel("&nbsp;&nbsp;&nbsp;".join(
                '<span style="color:%s">━━</span> %s' % (
                    c[READING_COLORS[n % len(READING_COLORS)]].name(), name)
                for n, (_, _, _, name) in enumerate(lines)))
            self.layout().insertWidget(2, key)
        self.resize(640, 360)

    def _text(self, value):
        if value is None:
            return "—"
        digits = 1 if abs(value) >= 10 else 2
        return "%.*f %s" % (digits, value, self.graph.unit())

    def readout_text(self, points):
        values = [v for _, v in points if v is not None]
        if not values:
            return ""
        return "Now %s · Highest %s · Lowest %s" % (
            self._text(points[-1][1]), self._text(max(values)), self._text(min(values)))

    def hover_text(self, values):
        names = [name for _, _, _, name in self.graph.series_keys]
        return " · ".join("%s %s" % (n, self._text(v))
                          for n, v in zip(names, values or [None] * len(names)))

    def write_csv(self, path):
        """Every reading kept: a row each, every line's value then."""
        g = self.graph
        span, g.span = g.span, 10 ** 9  # (everything kept, not only the span shown)
        try:
            now = statehistory.now()
            series = g.series(now)
            times = sorted({t for points in series for t, _ in points})
            rows = []
            for t in times:
                row = []
                for points in series:
                    value = None
                    for when, v in points:
                        if when > t:
                            break
                        value = v
                    row.append(value)
                rows.append((t, row))
        finally:
            g.span = span
        with open(path, "w", newline="", encoding="utf-8") as f:
            out = csv.writer(f)
            out.writerow(["Time"] + ["%s (%s)" % (name, g.unit())
                                     for _, _, _, name in g.series_keys])
            for t, values in rows:
                out.writerow([time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t))] +
                             ["" if v is None else "%g" % v for v in values])
        return len(rows)
