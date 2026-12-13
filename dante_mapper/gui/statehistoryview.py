"""A Status grid row over time (statehistory): a step graph for each channel, a problem or
a backup high and filled in its color, now at the right. Opened by clicking a cell in the
Status window."""

import csv
import time

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QFont, QPainter, QPen

from .. import statehistory
from . import theme
from .powersoftview import HistoryWindow, TimeGraph, time_ago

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
        now = time.time() if now is None else now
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
        now = time.time()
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
