"""A wireless receiver's Timeline and the Frequencies list (#68), after Shure Wireless
Workbench's Timeline and Frequency Coordination views, in this app's style.

Timeline: each channel of the receiver over time (wireless.HISTORY, kept while the app
runs): the antenna receiving (A / B), the RF level, the audio level and the battery, one
lane each. Frequencies: every receiver channel on the network by frequency, with its TV
channel and whether it is too close to another (read only), above a plot of the band."""

import time

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QHBoxLayout, QLabel,
                               QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from .. import wireless
from . import theme

SPANS = (("5 min", 300), ("30 min", 1800), ("2 h", 7200), ("4 h", 14400))
LANES = (("Antenna", 16), ("RF", 46), ("Audio", 46), ("Battery", 30))
LABEL_W = 64  # px: the lane names
LANE_GAP = 4


class ChannelTimeline(QWidget):
    """One channel's lanes over the time span shown."""

    def __init__(self, key, span):
        super().__init__()
        self.key, self.span = key, span
        self.setMinimumHeight(sum(h for _, h in LANES) + LANE_GAP * len(LANES) + 38)

    def paintEvent(self, _):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            c = theme.colors(theme.is_dark())
            font = p.font()
            font.setPointSizeF(max(7.0, font.pointSizeF() * 0.85))
            p.setFont(font)
            now = time.time()
            start = now - self.span
            rows = wireless.HISTORY.get(self.key, since=start)
            w = self.width() - LABEL_W - 4
            p.setPen(c["text"])
            p.drawText(QRectF(0, 0, self.width(), 16), Qt.AlignLeft | Qt.AlignVCenter,
                       wireless.HISTORY.names.get(self.key, "Channel %d" % self.key[1]))
            y = 20

            def x_of(t):
                return LABEL_W + w * (t - start) / float(self.span)
            for name, h in LANES:
                lane = QRectF(LABEL_W, y, w, h)
                p.setPen(c["muted"])
                p.drawText(QRectF(0, y, LABEL_W - 6, h), Qt.AlignRight | Qt.AlignVCenter, name)
                path = QPainterPath()
                path.addRoundedRect(lane, 3, 3)
                p.fillPath(path, c["base"])
                p.save()
                p.setClipPath(path)
                if name == "Antenna":
                    for (t, _rf, _a, _b, ant, tx), nxt in zip(rows, rows[1:] + [None]):
                        if not tx or ant not in ("A", "B"):
                            continue
                        x1, x2 = x_of(t), x_of(nxt[0] if nxt else now)
                        p.fillRect(QRectF(x1, y + 2, max(1.0, x2 - x1), h - 4),
                                   c["info"] if ant == "A" else c["faint"])
                else:
                    index, low, high, key = {"RF": (1, -100.0, -30.0, "info"),
                                             "Audio": (2, -50.0, 0.0, "ok"),
                                             "Battery": (3, 0.0, 100.0, "ok")}[name]
                    pen = QPen(c[key], 2 if name == "Battery" else 1.5)
                    p.setPen(pen)
                    last = None
                    for row in rows:
                        value = row[index]
                        if value is None:
                            last = None
                            continue
                        frac = max(0.0, min(1.0, (value - low) / (high - low)))
                        point = QPointF(x_of(row[0]), y + h - 2 - (h - 4) * frac)
                        if last is not None:
                            p.drawLine(last, point)
                            if name != "Battery":  # (RF and audio: filled below the line)
                                fill = c[key]
                                fill.setAlpha(70)
                                p.fillRect(QRectF(last.x(), point.y(), point.x() - last.x(),
                                                  y + h - point.y()), fill)
                        last = point
                p.restore()
                p.setPen(QPen(c["border"], 1))
                p.setBrush(Qt.NoBrush)
                p.drawPath(path)
                y += h + LANE_GAP
            p.setPen(c["muted"])  # (the time along the bottom: the span's start to now)
            steps = {300: 5, 1800: 6, 7200: 4, 14400: 4}.get(self.span, 4)  # (round marks)
            for i in range(steps + 1):
                ago = self.span * (steps - i) / float(steps)
                text = "Now" if not ago else "-%d min" % round(ago / 60) if ago < 3600 else \
                    "-%g h" % round(ago / 3600.0, 1)
                x = LABEL_W + w * i / float(steps)
                last = i == steps
                align = Qt.AlignLeft if i == 0 else Qt.AlignRight if last else Qt.AlignHCenter
                box = QRectF(x - (0 if i == 0 else 60 if last else 30), y, 60, 14)
                p.drawText(box, align | Qt.AlignVCenter, text)


class TimelinePage(QWidget):
    """A receiver's channels over time: pick the channels and the time span shown."""

    selectedChanged = Signal(str)

    def __init__(self, ip, span=1800):
        super().__init__()
        self.ip = ip
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 4, 0, 0)
        box.setSpacing(8)
        top = QHBoxLayout()
        top.addWidget(QLabel("Time Span"))
        self.span_box = QComboBox()
        for text, seconds in SPANS:
            self.span_box.addItem(text, seconds)
        self.span_box.setCurrentIndex(max(0, [s for _, s in SPANS].index(span)
                                          if span in [s for _, s in SPANS] else 1))
        self.span_box.currentIndexChanged.connect(self._span)
        top.addWidget(self.span_box)
        top.addSpacing(16)
        self.top, self.box = top, box
        self.checks, self.lanes = {}, {}
        top.addStretch(1)
        box.addLayout(top)
        self.note = QLabel()
        self.note.setObjectName("emptyDetail")
        box.addWidget(self.note)
        box.addStretch(1)
        self._add_channels()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.timer.start(1000)

    def _span(self, _):
        for lane in self.lanes.values():
            lane.span = self.span_box.currentData()
            lane.update()

    def _shown(self, _):
        for key, check in self.checks.items():
            self.lanes[key].setVisible(check.isChecked())

    def _add_channels(self):
        """A lane for each channel of this receiver recorded so far (more as they come)."""
        for key in wireless.HISTORY.channels():
            if key[0] != self.ip or key in self.checks:
                continue
            check = QCheckBox(wireless.HISTORY.names.get(key, "Channel %d" % key[1]))
            check.setChecked(True)
            check.toggled.connect(self._shown)
            self.checks[key] = check
            self.top.insertWidget(self.top.count() - 1, check)
            lane = ChannelTimeline(key, self.span_box.currentData())
            self.lanes[key] = lane
            self.box.insertWidget(self.box.count() - 1, lane)
        self.note.setText("Kept while the app runs: every second while this receiver's page "
                          "is open, every 30 s otherwise." if self.checks else
                          "Nothing recorded yet: the first readings show here in a second.")

    def _tick(self):
        self._add_channels()
        for lane in self.lanes.values():
            if lane.isVisible():
                lane.update()

    def set_editable(self, *_):
        pass  # (nothing to change here)


class BandPlot(QWidget):
    """The band: each frequency used as a line (red when too close), TV channels along the
    bottom."""

    def __init__(self, rows):
        super().__init__()
        self.rows = rows
        self.setMinimumHeight(110)

    def paintEvent(self, _):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            c = theme.colors(theme.is_dark())
            rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -20.5)
            path = QPainterPath()
            path.addRoundedRect(rect, 3, 3)
            p.fillPath(path, c["base"])
            freqs = [r["frequency"] for r in self.rows]
            if freqs:
                low = min(freqs) - 2
                high = max(freqs) + 2
                if high - low < 12:
                    mid = (high + low) / 2
                    low, high = mid - 6, mid + 6

                def x_of(mhz):
                    return rect.left() + rect.width() * (mhz - low) / (high - low)
                font = p.font()
                font.setPointSizeF(max(7.0, font.pointSizeF() * 0.8))
                p.setFont(font)
                first = 470 + 6 * max(0, int((low - 470) // 6))
                for edge in range(int(first), int(high) + 6, 6):  # TV channel edges
                    if 470 <= edge < 698 and low <= edge <= high:
                        p.setPen(QPen(c["border"], 1))
                        x = x_of(edge)
                        p.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
                    ch = wireless.tv_channel(edge + 3)
                    if ch and low <= edge + 3 <= high:
                        p.setPen(c["muted"])
                        p.drawText(QRectF(x_of(edge + 3) - 20, rect.bottom() + 2, 40, 16),
                                   Qt.AlignCenter, str(ch))
                for r in self.rows:
                    bad = r["result"] != "Compatible"
                    p.setPen(QPen(c["error"] if bad else c["ok"], 2))
                    x = x_of(r["frequency"])
                    p.drawLine(QPointF(x, rect.top() + 8), QPointF(x, rect.bottom()))
            p.setPen(QPen(c["border"], 1))
            p.drawPath(path)


class FrequenciesPage(QWidget):
    """Every receiver channel on the network by frequency (read only)."""

    selectedChanged = Signal(str)
    COLUMNS = ["Frequency", "TV", "System", "Band", "Receiver", "Channel", "Result"]

    def __init__(self, receivers, mine=None):
        super().__init__()
        rows = wireless.coordination(receivers)
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 4, 0, 0)
        box.setSpacing(8)
        bad = sum(1 for r in rows if r["result"] != "Compatible")
        head = QLabel("%d frequencies, %d compatible" % (len(rows), len(rows) - bad))
        head.setObjectName("emptyDetail")
        box.addWidget(head)
        box.addWidget(BandPlot(rows))
        table = QTableWidget(len(rows), len(self.COLUMNS))
        table.setHorizontalHeaderLabels(self.COLUMNS)
        table.verticalHeader().hide()
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        table.setAlternatingRowColors(True)
        table.setShowGrid(False)
        c = theme.colors(theme.is_dark())
        for n, r in enumerate(rows):
            for col, text in enumerate([
                    "%.3f MHz" % r["frequency"], "" if r["tv"] is None else str(r["tv"]),
                    r["system"], r["band"], r["receiver"],
                    "%d · %s" % (r["channel"], r["name"]) if r["name"] else str(r["channel"]),
                    r["result"]]):
                item = QTableWidgetItem(text)
                if col == 0:
                    item.setForeground(c["ok"] if r["result"] == "Compatible" else c["error"])
                if col == 6 and r["result"] != "Compatible":
                    item.setForeground(c["error"])
                if mine and r["receiver"] == mine:
                    f = item.font()
                    f.setBold(True)
                    item.setFont(f)
                table.setItem(n, col, item)
        table.resizeColumnsToContents()
        table.horizontalHeader().setStretchLastSection(True)
        self.table = table
        box.addWidget(table, 1)
        note = QLabel("Flagged: carriers closer than %d kHz; intermodulation products "
                      "within %d kHz (3rd order, 2 transmitters), %d kHz (5th order) or %d "
                      "kHz (3rd order, 3 transmitters) of a carrier." % tuple(
                          round(x * 1000) for x in (
                              wireless.TOO_CLOSE, wireless.IMD_2TX_3RD,
                              wireless.IMD_2TX_5TH, wireless.IMD_3TX_3RD)))
        note.setWordWrap(True)
        note.setObjectName("emptyDetail")
        box.addWidget(note)

    def set_editable(self, *_):
        pass  # (read only)
