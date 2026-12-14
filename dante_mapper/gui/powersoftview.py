"""A Powersoft Unica amplifier's Controls page in the Config tab, laid out as the L-Acoustics
one: the input meters, then a strip per output (meter, gain fader, mute, polarity, delay, and
its state: clip, limiter, protection), then the amplifier's panel (standby, identify) and its
status.

Values come from a reading: {"meters": unica.parse_meters, "outputs": [{"index", "name",
"gain" (dB), "mute", "invert", "delay" (ms), "clip", "limit", "errors"}], "standby",
"standby_gpi", "health": unica.parse_slows}. Each change is emitted as changed(label, value):
"Output 2 Gain" -> "-3 dB", "Output 2 Mute" -> "On", "Output 2 Delay" -> "4 ms"."""

from .. import units
import math
import time

from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QApplication, QHBoxLayout, QInputDialog, QLabel, QMenu, QPushButton,
                               QSizePolicy, QToolTip, QVBoxLayout, QWidget)

from .. import statehistory, unica
from . import console, statusview, theme
from .glensoundview import Panel
from .lacousticsview import COMPACT_KEY, PANEL_MARGINS, LAcousticsPage, PowerButton
from .settingsdialog import _heading
from .widgets import Segmented


# The output meters in volts: a fixed scale, the same on every amplifier, from TOP_VOLTS at
# the top; the meter's height is the output's peak voltage, its color how close it is to clip.
TOP_VOLTS = 200.0
VOLT_MARKS = (200, 100, 50, 20, 10, 3, 1)
DBU_MARKS = (40, 30, 20, 10, 0, -12)  # (the same scale in dBu: 0 dBu = 0.775 V)
GR_METER_W = 22  # px: an output meter with its gain reduction bars


def volts_db(volts):
    """A voltage as a level on the volts scale (dB under TOP_VOLTS); None for none read."""
    if volts is None:
        return None
    return 20 * math.log10(volts / TOP_VOLTS) if volts > 0 else -200.0


LINE_MARKS = (0, -6, -12, -20, -30, -40, -50)  # (a line output's scale: dB under clip)
LINE_DBU = (24, 18, 12, 6, 0, -6, -12, -20, -30, -40)  # (or in dBu)
LINE_METER = {"unit": "dBu"}


def set_line_meter(unit):
    """A line output's marks: "dBu" or "clip" (dB under clip) (Settings → Line Outputs)."""
    LINE_METER["unit"] = unit if unit in ("dBu", "clip") else "dBu"


LINE_KEY = "line_outputs"  # QSettings: {amp address: clip voltage} (unica.LINE_SAVED)


def load_line_outputs(settings=None):
    """The amps found with line outputs in earlier runs, and saving them when that changes
    (once)."""
    import json
    from PySide6.QtCore import QSettings
    settings = settings or QSettings()
    if unica.LINE_HOOK:
        return
    try:
        saved = json.loads(settings.value(LINE_KEY, "") or "{}")
    except ValueError:
        saved = {}
    unica.LINE_SAVED.update({k: float(v) for k, v in saved.items()
                             if isinstance(v, (int, float))})
    unica.LINE_HOOK.append(lambda now: settings.setValue(LINE_KEY, json.dumps(now)))


LINE_VOLTS = (20, 10, 5, 2, 1, 0.5, 0.2, 0.1, 0.05, 0.02, 0.01)  # (or in volts)


def line_marks(line, volts=False):
    """A line output's scale marks [(dB under clip, label)], `line` its clip voltage (peak):
    in volts (`volts`), in dBu (LINE_DBU) or in dB under clip; within 50 dB under clip."""
    if volts:
        return [(20 * math.log10(v / line), "%g" % v) for v in LINE_VOLTS
                if -50 <= 20 * math.log10(v / line) <= 0]
    if LINE_METER["unit"] == "clip":
        return [(float(d), "%d" % d) for d in LINE_MARKS]
    clip = 20 * math.log10(line / unica.DBU_PEAK_V)  # (the clip point in dBu)
    return [(d - clip, "%+d" % d if d else "0") for d in LINE_DBU if -50 <= d - clip <= 0]


def line_tip(line, volts=False):
    """A line output scale's tooltip."""
    clip = 20 * math.log10(line / unica.DBU_PEAK_V)
    if volts:
        return "Line output in volts, clip at %.2f V peak" % line
    if LINE_METER["unit"] == "clip":
        return "Line output: dB under clip (%+.1f dBu)" % clip
    return "Line output in dBu, clip at %+.1f dBu" % clip


def output_level(state, line=None):
    """An output's meter level: on the volts scale; a line output (`line`, its clip voltage,
    unica.line_clip) as dB under clip, clip at the top. None for none read."""
    if line:
        room = state.get("headroom")
        return None if room is None else -room
    return volts_db(state.get("volts"))


def output_heat(volts, model, state=None, line=None):
    """An output's color level: dB under its model's maximum unclipped voltage
    (unica.rated_volts; TOP_VOLTS when not known). None for none read."""
    if line and state is not None:
        return output_level(state, line)
    if volts is None:
        return None
    top = unica.rated_volts(model) or TOP_VOLTS
    return 20 * math.log10(volts / top) if volts > 0 else -200.0


def volts_text(volts):
    """A voltage for a scale mark or readout, to a tenth under 10 V: 0.3, 2.2, 35."""
    return "%.1f" % volts if volts < 10 else "%d" % round(volts)


HEARD = {}  # {amplifier ip or serial: unica.hear's slots}, kept while the app runs
MATRIX_CACHE = {}  # {amplifier IP: its matrix last read}, kept while the app runs


class MatrixGrid(QWidget):
    """The input matrix: a row for each output, a column for each input; a crosspoint on
    shows its gain (dB), off a dot, muted "M". Click: on (0 dB) / muted / on again;
    double-click: its gain. Each change: changed(label, value), as the strips'."""

    changed = Signal(str, str)
    CELL_W, CELL_H, LABEL_W, HEAD_H = 34, 22, 96, 20

    def __init__(self):
        super().__init__()
        self.setProperty("screen", True)  # (Console, Plasma: the glass over its grid)
        self.matrix = None
        self.outs, self.ins = [], []  # (names, output 1 / input 1 first)
        self.setMouseTracking(True)

    @staticmethod
    def unread(size):
        """A matrix not read yet, `size` outputs and inputs: drawn as an empty grid, so the
        page keeps its layout until the values come."""
        return {"gains": [[None] * size for _ in range(size)],
                "mutes": [[False] * size for _ in range(size)], "unread": True}

    def set_matrix(self, matrix, out_names, in_names):
        if (matrix, out_names, in_names) != (self.matrix, self.outs, self.ins):
            self.matrix, self.outs, self.ins = matrix, list(out_names), list(in_names)
            self.updateGeometry()
            self.update()

    def _size(self):
        rows = len((self.matrix or {}).get("gains") or [])
        cols = len(((self.matrix or {}).get("gains") or [[]])[0])
        return rows, cols

    def sizeHint(self):
        rows, cols = self._size()
        return QSize(self.LABEL_W + cols * self.CELL_W + 1, self.HEAD_H + rows * self.CELL_H + 1)

    minimumSizeHint = sizeHint

    def _cell(self, pos):
        """(output, input) from 0 under `pos`, or None."""
        rows, cols = self._size()
        x, y = pos.x() - self.LABEL_W, pos.y() - self.HEAD_H
        if x < 0 or y < 0:
            return None
        n, k = int(y // self.CELL_H), int(x // self.CELL_W)
        return (n, k) if n < rows and k < cols else None

    def _text(self, n, k):
        m = self.matrix
        if m.get("unread"):
            return "Reading…"
        gain, muted = m["gains"][n][k], m["mutes"][n][k]
        if gain is None:
            return "Off"
        return "%g dB%s" % (round(gain, 1), ", muted" if muted else "")

    def event(self, event):
        if event.type() == QEvent.ToolTip:
            cell = self._cell(event.position().toPoint() if hasattr(event, "position")
                              else event.pos())
            if cell is not None:
                n, k = cell
                name_in = self.ins[k] if k < len(self.ins) and self.ins[k] else ""
                name_out = self.outs[n] if n < len(self.outs) and self.outs[n] else ""
                QToolTip.showText(event.globalPos(), "In %d%s → Out %d%s: %s" % (
                    k + 1, " (%s)" % name_in if name_in else "", n + 1,
                    " (%s)" % name_out if name_out else "", self._text(n, k)), self)
            else:
                QToolTip.hideText()
            return True
        return super().event(event)

    def mousePressEvent(self, event):
        cell = self._cell(event.position().toPoint())
        if cell is None or not self.isEnabled() or event.button() != Qt.LeftButton or \
                self.matrix.get("unread"):
            return
        n, k = cell
        label = "Matrix Out %d In %d " % (n + 1, k + 1)
        if self.matrix["gains"][n][k] is None:  # (off: on at 0 dB, not muted)
            self.changed.emit(label + "Gain", "0 dB")
            if self.matrix["mutes"][n][k]:
                self.changed.emit(label + "Mute", "Off")
        else:
            self.changed.emit(label + "Mute", "Off" if self.matrix["mutes"][n][k] else "On")

    def mouseDoubleClickEvent(self, event):
        cell = self._cell(event.position().toPoint())
        if cell is None or not self.isEnabled() or self.matrix.get("unread"):
            return
        n, k = cell
        now = self.matrix["gains"][n][k]
        db, ok = QInputDialog.getDouble(
            self, "In %d → Out %d Gain" % (k + 1, n + 1), "Gain (dB; -60: off):",
            0.0 if now is None else now, -60.0, 0.0, 1)
        if ok:
            self.changed.emit("Matrix Out %d In %d Gain" % (n + 1, k + 1),
                              "Off" if db <= -60.0 else "%g dB" % db)

    def screen_rect(self):
        """Its screen: the grid under its header (console.Glass)."""
        rows = self._size()[0] if self.matrix else 0
        return QRectF(0, self.HEAD_H, self.LABEL_W + self._size()[1] * self.CELL_W + 1,
                      rows * self.CELL_H + 1)

    def paintEvent(self, _):
        if not self.matrix:
            return
        c = theme.colors(theme.is_dark())
        with QPainter(self) as p:
            font = QFont(self.font())
            font.setPixelSize(11)
            p.setFont(font)
            rows, cols = self._size()
            w, h = self.CELL_W, self.CELL_H
            mutes_in = self.matrix.get("input_mutes") or []
            screen = console.on()  # (Console: a screen, its label column inside the grid)
            if screen:
                console.screen_rows(p, QRectF(0, self.HEAD_H, self.LABEL_W + cols * w,
                                              rows * h), h)
            for k in range(cols):  # (the inputs across the top; a muted input amber)
                p.setPen(c["warning"] if k < len(mutes_in) and mutes_in[k] else c["text"])
                p.drawText(QRectF(self.LABEL_W + k * w, 0, w, self.HEAD_H), Qt.AlignCenter,
                           "In %d" % (k + 1))
            for n in range(rows):
                y = self.HEAD_H + n * h
                if n % 2 and not screen:  # (alternating rows)
                    p.fillRect(QRectF(0, y, self.LABEL_W + cols * w, h), c["base"])
                name = self.outs[n] if n < len(self.outs) else ""
                p.setPen(c["text"])
                label = "Out %d" % (n + 1) + ("  " + name if name else "")
                p.drawText(QRectF(4, y, self.LABEL_W - 8, h), Qt.AlignLeft | Qt.AlignVCenter,
                           p.fontMetrics().elidedText(label, Qt.ElideRight, self.LABEL_W - 8))
                for k in range(cols):
                    cell = QRectF(self.LABEL_W + k * w, y, w, h)
                    gain, muted = self.matrix["gains"][n][k], self.matrix["mutes"][n][k]
                    if self.matrix.get("unread"):
                        continue  # (not read yet: an empty cell)
                    if gain is None:
                        p.setPen(c["faint"])
                        p.drawText(cell, Qt.AlignCenter, "·")
                        continue
                    if not muted:  # (on: the cell filled, so the routing reads at a glance)
                        p.fillRect(cell.adjusted(2, 2, -2, -2), c["info"].darker(170))
                    p.setPen(c["muted"] if muted else c["text"])
                    p.drawText(cell, Qt.AlignCenter, "M" if muted else "%g" % round(gain, 1))
            p.setPen(c["border"])
            left = 0 if screen else self.LABEL_W
            for x in ([0] if screen else []) + [self.LABEL_W + k * w for k in range(cols + 1)]:
                p.drawLine(int(x + 0.5), self.HEAD_H, int(x + 0.5), self.HEAD_H + rows * h)
            for n in range(rows + 1):
                y = self.HEAD_H + n * h + 0.5
                p.drawLine(left, int(y), self.LABEL_W + cols * w, int(y))


def output_tip(state):
    """An output meter's tooltip: its limiters, the one reducing, its RMS voltage and current."""
    lines = ["Limiter %.1f dB · Current Clamp %.1f dB" % (state.get("limiter") or 0.0,
                                                          state.get("clamp") or 0.0)]
    if state.get("active"):
        lines.append("%s limiter reducing" % state["active"])
    if state.get("volts_rms") is not None:
        lines.append("RMS %s V · %.2f A" % (volts_text(state["volts_rms"]),
                                            state.get("amps_rms") or 0.0))
    return "\n".join(lines)


HISTORY_SPANS = (("1 min", 60), ("5 min", 300), ("30 min", 1800))


def time_ago(seconds, span):
    """A time mark under a graph: "-2:30" (minutes) on a span under an hour, else "-1:30 h"
    (hours)."""
    if span < 3600:
        return "-%d:%02d" % divmod(int(seconds), 60)
    hours, minutes = divmod(int(round(seconds / 60.0)), 60)
    return "-%d:%02d h" % (hours, minutes) if minutes else "-%d h" % hours


class TimeGraph(QWidget):
    """Values over the last `span` seconds, now at the right edge: lines of (time, dB) steps
    (each value held until the next) between `top` and `bottom` dB. Subclasses give lines()
    -> [(points, color key, fill to "top", "bottom" or None[, {"width", "dashed"}])] and the
    scale."""

    LEFT, BOTTOM, TOP = 52, 20, 8
    top, bottom, step = 0.0, -12.0, 3.0  # (dB; the dB lines every `step`)
    LABEL_GAP = 14  # px: the least room between two of the y axis's labels

    def unit(self):
        """The y axis's title: its unit."""
        return "dB"

    def __init__(self, span=300):
        super().__init__()
        self.span = span
        self.setMinimumSize(480, 200)
        self.setProperty("screen", True)  # (Console, CRT, Plasma: a screen with its glass)
        self.setMouseTracking(True)
        self.hover = None  # (x of the cursor over the graph: its time and values shown)
        self.on_hover = None  # (a function given the time and the values there, or None)

    def lines(self, now):
        return []

    def area(self):
        return QRectF(self.LEFT, self.TOP, self.width() - self.LEFT - 8,
                      self.height() - self.TOP - self.BOTTOM)

    screen_rect = area  # (the glass over the plot only)

    def values_at(self, t, now):
        """Each line's value at time `t`: the point in force then (None: none read)."""
        out = []
        for points, *_ in self.lines(now):
            value = None
            for when, v in points:
                if when > t:
                    break
                value = v
            out.append(value)
        return out

    def mouseMoveEvent(self, event):
        x = event.position().x()
        area = self.area()
        self.hover = x if area.left() <= x <= area.right() else None
        self._hovered()
        self.update()

    def leaveEvent(self, _):
        self.hover = None
        self._hovered()
        self.update()

    def hover_time(self, now):
        area = self.area()
        return None if self.hover is None else \
            now - self.span * (1 - (self.hover - area.left()) / area.width())

    def _hovered(self):
        if self.on_hover is not None:
            now = statehistory.now()
            t = self.hover_time(now)
            self.on_hover(t, self.values_at(t, now) if t is not None else None)

    def paintEvent(self, _):
        c = theme.colors(theme.is_dark())
        now = statehistory.now()
        lines = self.lines(now)
        top, bottom = self.top, self.bottom
        area = self.area()
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            font = QFont(self.font())
            font.setPixelSize(10)
            p.setFont(font)
            p.fillRect(area, c["base"])

            def x_of(t):
                return area.left() + area.width() * (1 - (now - t) / float(self.span))

            def y_of(db):
                return area.top() + area.height() * min(1.0, max(0.0, (top - db) /
                                                                 (top - bottom)))
            # The y axis: a line every step, a label on each (every second or more when they
            # would touch), its unit along the left edge.
            lines_n = int(round((top - bottom) / self.step))
            room = area.height() / max(1, lines_n)
            every = max(1, int(math.ceil(self.LABEL_GAP / max(1.0, room))))
            for n in range(lines_n + 1):
                db = top - n * self.step
                y = y_of(db)
                p.setPen(QPen(c["faint"], 1, Qt.DotLine))
                p.drawLine(QPointF(area.left(), y), QPointF(area.right(), y))
                if n % every == 0:
                    p.setPen(c["muted"])
                    p.drawText(QRectF(14, y - 7, self.LEFT - 18, 14),
                               Qt.AlignRight | Qt.AlignVCenter,
                               "%g" % db if abs(db) > 1e-6 else "0")
            p.save()
            p.setPen(c["muted"])
            p.translate(1, area.center().y())
            p.rotate(-90)
            p.drawText(QRectF(-area.height() / 2, 0, area.height(), 12), Qt.AlignCenter,
                       self.unit())
            p.restore()
            for k in range(5):  # (time marks: now at the right)
                ago = self.span * (4 - k) / 4
                x = area.left() + area.width() * k / 4
                text = "Now" if not ago else time_ago(ago, self.span)
                box = QRectF(x - 30, area.bottom() + 2, 60, self.BOTTOM - 2)
                if k == 0:  # (the ends inside the graph's width)
                    box.moveLeft(x)
                elif k == 4:
                    box.moveRight(x)
                p.drawText(box, Qt.AlignVCenter | (Qt.AlignLeft if k == 0 else Qt.AlignRight
                                                   if k == 4 else Qt.AlignHCenter), text)
            if not any(line[0] for line in lines):
                p.drawText(area, Qt.AlignCenter, "No readings yet")
                return
            p.setClipRect(area)
            for points, key, fill, *style in lines:
                style = style[0] if style else {}
                runs, run = [], []  # (a line for each run of read values)
                for (t, db), (t2, _) in zip(points, points[1:] + [(now, None)]):
                    if db is None:
                        if run:
                            runs.append(run)
                        run = []
                        continue
                    run.append((max(area.left(), x_of(t)), x_of(t2), y_of(db)))
                if run:
                    runs.append(run)
                color = c[key]
                for run in runs:
                    line = QPainterPath(QPointF(run[0][0], run[0][2]))
                    for x, x2, y in run:
                        line.lineTo(QPointF(x, y))
                        line.lineTo(QPointF(x2, y))
                    if fill:
                        edge = area.top() if fill == "top" else area.bottom()
                        shape = QPainterPath(line)
                        shape.lineTo(QPointF(run[-1][1], edge))
                        shape.lineTo(QPointF(run[0][0], edge))
                        shape.closeSubpath()
                        shade = color.__class__(color)
                        shade.setAlpha(70)
                        p.fillPath(shape, shade)
                    pen = QPen(color, style.get("width", 1.5))
                    if style.get("dashed"):
                        pen.setStyle(Qt.DashLine)
                    p.setPen(pen)
                    p.drawPath(line)
            if self.hover is not None:  # (the cursor's time: a line across the graph)
                p.setPen(QPen(c["text"], 1, Qt.DashLine))
                p.drawLine(QPointF(self.hover, area.top()), QPointF(self.hover, area.bottom()))


class ReductionGraph(TimeGraph):
    """One output's limiter (unica.reduction_history): gain reduction down from 0 at the top,
    as deep as needed (12, 24, 48 dB)."""

    def __init__(self, ip, key, index, span=300):
        super().__init__(span)
        self.ip, self.key, self.index = ip, key, index

    def points(self, now=None):
        now = statehistory.now() if now is None else now
        return unica.reduction_history(self.ip, self.key, self.index, now - self.span)

    @staticmethod
    def depth(points):
        """The dB at the bottom of the graph: 12, 24, 48.. to hold the most reduction."""
        most = -min([db for _, db in points] + [0.0])
        depth = 12.0
        while depth < most:
            depth *= 2
        return depth

    def lines(self, now):
        points = self.points(now)
        depth = self.depth(points)
        self.bottom, self.step = -depth, depth / 4
        return [(points, "warning", "top")]


class MeterGraph(TimeGraph):
    """One meter's level (unica.level_history): its peak and, under it, its RMS; inputs in
    dBFS, outputs in dBu."""

    def __init__(self, ip, kind, index, span=300):
        super().__init__(span)
        self.ip, self.kind, self.index = ip, kind, index
        self.top, self.bottom, self.step = (0.0, -60.0, 6.0) if kind == "in" else \
            (40.0, -20.0, 5.0)

    def unit(self):
        return "dBFS" if self.kind == "in" else "dBu"

    def points(self, now=None):
        now = statehistory.now() if now is None else now
        return unica.level_history(self.ip, self.kind, self.index, now - self.span)

    def lines(self, now):
        points = self.points(now)
        return [([(t, peak) for t, peak, _ in points], "ok", "bottom"),
                ([(t, rms) for t, _, rms in points], "info", None)]  # (blue in every style)


OPEN_WINDOWS = []  # the history windows open


def _forget_windows():
    """Drop the history windows that are gone."""
    for window in list(OPEN_WINDOWS):
        try:
            window.isVisible()
        except RuntimeError:
            OPEN_WINDOWS.remove(window)


def close_windows():
    """Close every history window (the main window closing)."""
    for window in list(OPEN_WINDOWS):
        try:
            window.close()
        except RuntimeError:
            pass


class HistoryWindow(QWidget):
    """A window with a TimeGraph: the span chosen, a readout (readout() of the subclass)."""

    SPANS = HISTORY_SPANS  # ((name, seconds)): the spans it offers

    def __init__(self, graph, title, note, parent=None):
        # (a window of its own, not a child of the page: the page is made again on each
        # rescan or amplifier change, which closed its windows; any number stay open)
        super().__init__(None, Qt.Window)
        # (the window it was opened from, Status or another: back in front when it closes,
        # not the main window)
        came_from = parent.window() if parent is not None else QApplication.activeWindow()
        self.came_from = came_from
        self.setWindowTitle(title)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setAttribute(Qt.WA_QuitOnClose, False)  # (the app still quits with its window)
        OPEN_WINDOWS.append(self)
        self.destroyed.connect(lambda *_: _forget_windows())
        lay = QVBoxLayout(self)
        top = QHBoxLayout()
        spans = [s for _, s in self.SPANS]
        self.spans = Segmented([(name, "Show the last %s" % name) for name, _ in self.SPANS],
                               spans.index(graph.span) if graph.span in spans else 1,
                               equal=True)
        self.spans.changed.connect(self._span)
        top.addWidget(self.spans)
        self.readout = QLabel("")
        # (a long readout, every sensor at the cursor, is cut at the window's width: the
        # window does not widen to fit it)
        self.readout.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.readout.setMinimumWidth(80)
        self.readout.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        top.addWidget(self.readout, 1)
        export = QPushButton("Export CSV")
        export.setAutoDefault(False)
        export.setToolTip("Save everything kept for this value to a CSV file")
        export.clicked.connect(self.export_csv)
        top.addWidget(export)
        lay.addLayout(top)
        self.graph = graph
        graph.on_hover = self._hover
        self.hovering = False
        lay.addWidget(graph, 1)
        note = QLabel(note)
        note.setObjectName("emptyDetail")
        lay.addWidget(note)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.timer.start(250)
        self._tick()
        self.resize(640, 320)

    def closeEvent(self, event):
        super().closeEvent(event)
        back = self.came_from
        try:
            if back is not None and back.isVisible():
                back.raise_()
                back.activateWindow()
        except RuntimeError:  # (that window was closed and deleted)
            pass

    def _span(self, index):
        self.graph.span = self.SPANS[index][1]
        self._tick()

    def readout_text(self, points):
        return ""

    def hover_text(self, values):
        """The values at the cursor (subclasses)."""
        return ""

    def _hover(self, t, values):
        """The cursor over the graph: its time and the values then, in place of now's."""
        self.hovering = t is not None
        if self.hovering:
            self._readout("%s · %s" % (time.strftime("%H:%M:%S", time.localtime(t)),
                                       self.hover_text(values)))
        else:
            self._tick()

    def _readout(self, text):
        """The readout, cut with … to the room it has (all of it in its tooltip)."""
        self.readout.setToolTip(text)
        self.readout.setText(self.readout.fontMetrics().elidedText(
            text, Qt.ElideRight, max(40, self.readout.width())))

    def csv_rows(self):
        """The CSV's header and rows: everything kept (subclasses)."""
        return [], []

    def write_csv(self, path):
        """Write csv_rows() to `path`: a row per point, its local time first."""
        import csv
        header, rows = self.csv_rows()
        with open(path, "w", newline="", encoding="utf-8") as f:
            out = csv.writer(f)
            out.writerow(["Time"] + header)
            for t, *values in rows:
                out.writerow([time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t)) +
                              ".%d" % int((t % 1) * 10)] +
                             ["" if v is None else "%.1f" % v for v in values])
        return len(rows)

    def export_csv(self):
        import os
        from PySide6.QtWidgets import QFileDialog
        name = "".join(ch if ch.isalnum() or ch in " -_" else "-" for ch in
                       self.windowTitle()).strip() or "history"
        path, _ = QFileDialog.getSaveFileName(
            self, "Export CSV", os.path.join(os.path.expanduser("~/Desktop"), name + ".csv"),
            "CSV files (*.csv)")
        if path:
            self.write_csv(path)

    def _tick(self):
        if self.hovering:  # (the values at the cursor, as the graph moves on)
            self.graph._hovered()
        else:
            self._readout(self.readout_text(self.graph.points()))
        self.graph.update()


DEBUG_TOOLS = [False]  # (Settings → General → Show debug tools: Record Meters shown)
_PAGES = []  # (the amp pages made: Record Meters shown or hidden on each at once)


def set_debug_tools(on):
    """Show or hide Record Meters on every amplifier page (Settings: Show debug tools)."""
    DEBUG_TOOLS[0] = bool(on)
    for page in list(_PAGES):
        try:
            page.record_key.setVisible(DEBUG_TOOLS[0])
        except RuntimeError:  # (the page is gone)
            _PAGES.remove(page)


READ_EVERY = 5.0  # s: the readings kept for the Status charts, one each

KEPT_NOTE = ("Kept while the app runs and the amplifier's meters are open (Config or "
             "Monitoring)")


class ReductionHistory(HistoryWindow):
    """A window: one output's limiter over time, now and the most shown."""

    def __init__(self, ip, key, index, title, parent=None):
        super().__init__(ReductionGraph(ip, key, index, HISTORY_SPANS[1][1]), title,
                         KEPT_NOTE, parent)

    def readout_text(self, points):
        return "Now %.1f dB · Most %.1f dB" % (points[-1][1], min(
            db for _, db in points)) if points else ""

    def csv_rows(self):
        g = self.graph
        return ["Gain Reduction (dB)"], unica.reduction_history(g.ip, g.key, g.index)

    def hover_text(self, values):
        return "—" if not values or values[0] is None else "%.1f dB" % values[0]


class MeterHistory(HistoryWindow):
    """A window: one meter's level over time (peak and RMS), now and the highest peak."""

    def __init__(self, ip, kind, index, title, parent=None):
        super().__init__(MeterGraph(ip, kind, index, HISTORY_SPANS[1][1]), title,
                         KEPT_NOTE + ". Peak in green, RMS in blue; a point each %g s." %
                         unica.LEVEL_STEP, parent)

    def csv_rows(self):
        g = self.graph
        unit = "dBFS" if g.kind == "in" else "dBu"
        return (["Peak (%s)" % unit, "RMS (%s)" % unit],
                unica.level_history(g.ip, g.kind, g.index))

    def hover_text(self, values):
        unit = "dBFS" if self.graph.kind == "in" else "dBu"
        peak, rms = (list(values or []) + [None, None])[:2]
        return "Peak %s · RMS %s" % ("—" if peak is None else "%.1f %s" % (peak, unit),
                                     "—" if rms is None else "%.1f %s" % (rms, unit))

    def readout_text(self, points):
        unit = "dBFS" if self.graph.kind == "in" else "dBu"
        peaks = [peak for _, peak, _ in points if peak is not None]
        if not peaks:
            return ""
        now = points[-1]
        return "Now %s · RMS %s · Highest %.1f %s" % (
            "—" if now[1] is None else "%.1f %s" % (now[1], unit),
            "—" if now[2] is None else "%.1f %s" % (now[2], unit), max(peaks), unit)


class ReductionGrid(QWidget):
    """Each output's gain reduction by limiter: a row for each limiter the amplifier sends
    (unica.LIMITERS), a column for each output; the dB in each cell, amber while it reduces.
    Click a value: opened(limiter key, output index from 0), for its history."""

    opened = Signal(str, int)
    CELL_W, CELL_H, HEAD_H = 52, 20, 20
    LABEL_W = statusview.StatusGrid.LABEL_W  # (its columns under the Alarms grid's)

    def __init__(self):
        super().__init__()
        self.setProperty("screen", True)  # (Console, Plasma: the glass over its grid)
        self.rows, self.columns, self.cells = [], [], {}
        self.setMouseTracking(True)

    def _cell(self, pos):
        x, y = pos.x() - self.LABEL_W, pos.y() - self.HEAD_H
        if x < 0 or y < 0:
            return None
        r, k = int(y // self.CELL_H), int(x // self.CELL_W)
        return (self.rows[r][0], k) if r < len(self.rows) and k < len(self.columns) else None

    def mouseMoveEvent(self, event):
        self.setCursor(Qt.PointingHandCursor if self._cell(event.position().toPoint())
                       else Qt.ArrowCursor)

    def mousePressEvent(self, event):
        cell = self._cell(event.position().toPoint())
        if cell is not None and event.button() == Qt.LeftButton:
            self.opened.emit(*cell)

    def set_states(self, states):
        """`states`: parse_meters "output"."""
        sent = set()
        for state in states:
            sent.update((state.get("limiters") or {}).keys())
        rows = [(key, name) for key, _, name in unica.LIMITERS if key in sent]
        columns = ["Out %d" % (n + 1) for n in range(len(states))]
        cells = {(key, n): (s.get("limiters") or {}).get(key)
                 for n, s in enumerate(states) for key, _ in rows}
        if (rows, columns, cells) != (self.rows, self.columns, self.cells):
            if (rows, columns) != (self.rows, self.columns):
                self.rows, self.columns = rows, columns
                self.updateGeometry()
            self.cells = cells
            self.update()

    def sizeHint(self):
        return QSize(self.LABEL_W + len(self.columns) * self.CELL_W + 1,
                     self.HEAD_H + len(self.rows) * self.CELL_H + 1)

    minimumSizeHint = sizeHint

    def screen_rect(self):
        """Its screen: the grid under its header (console.Glass)."""
        return QRectF(0, self.HEAD_H, self.LABEL_W + len(self.columns) * self.CELL_W + 1,
                      len(self.rows) * self.CELL_H + 1)

    def paintEvent(self, _):
        if not self.rows:
            return
        c = theme.colors(theme.is_dark())
        with QPainter(self) as p:
            font = QFont(self.font())
            font.setPixelSize(11)
            p.setFont(font)
            w, h = self.CELL_W, self.CELL_H
            width = self.LABEL_W + len(self.columns) * w
            screen = console.on()
            if screen:
                console.screen_rows(p, QRectF(0, self.HEAD_H, width, len(self.rows) * h), h)
            p.setPen(c["text"])
            for k, name in enumerate(self.columns):
                p.drawText(QRectF(self.LABEL_W + k * w, 0, w, self.HEAD_H), Qt.AlignCenter,
                           name)
            for r, (key, name) in enumerate(self.rows):
                y = self.HEAD_H + r * h
                if r % 2 and not screen:  # (alternating rows)
                    p.fillRect(QRectF(0, y, width, h), c["base"])
                p.setPen(c["text"])
                p.drawText(QRectF(4, y, self.LABEL_W - 8, h), Qt.AlignLeft | Qt.AlignVCenter,
                           name)
                for k in range(len(self.columns)):
                    cell = QRectF(self.LABEL_W + k * w, y, w, h)
                    db = self.cells.get((key, k))
                    if db is None:
                        p.setPen(c["faint"])
                        p.drawText(cell, Qt.AlignCenter, "·")
                    elif db < -0.1:  # (reducing: amber)
                        p.fillRect(cell.adjusted(2, 2, -2, -2), c["warning"])
                        p.setPen(c["accent_text"])
                        p.drawText(cell, Qt.AlignCenter, "%.1f" % db)
                    else:
                        p.setPen(c["muted"])
                        p.drawText(cell, Qt.AlignCenter, "0.0")


class SourceGrid(QWidget):
    """Each input's sources by priority: a row for each input, a column for each priority
    (P1 first); the source in use filled, blue on its first priority, amber on a backup.
    Click (with Allow changes): that priority's source. Each change: changed(label, value),
    "In 1 Source 3" (its slot, Src-2) -> "Dante 1"."""

    changed = Signal(str, str)
    CELL_W, CELL_H, LABEL_W, HEAD_H = 68, 22, 44, 20

    def __init__(self):
        super().__init__()
        self.setProperty("screen", True)  # (Console, Plasma: the glass over its grid)
        self.inputs, self.used, self.count = [], {}, 0
        self.setMouseTracking(True)

    def set_inputs(self, inputs, used, count):
        """`inputs`: read_controls "inputs"; `used`: {input: unica.input_sources entry}."""
        if (inputs, used, count) != (self.inputs, self.used, self.count):
            self.inputs, self.used, self.count = list(inputs or []), dict(used), count
            self.updateGeometry()
            self.update()

    def sizeHint(self):
        return QSize(self.LABEL_W + 4 * self.CELL_W + 1,
                     self.HEAD_H + len(self.inputs) * self.CELL_H + 1)

    minimumSizeHint = sizeHint

    @staticmethod
    def _slots(i):
        """Its four slots in priority order (P1 first): the slot of each priority."""
        order = [k for k in i.get("priority") or [] if k in (0, 1, 2, 3)]
        return order + [k for k in range(4) if k not in order]

    def _cell(self, pos):
        x, y = pos.x() - self.LABEL_W, pos.y() - self.HEAD_H
        if x < 0 or y < 0:
            return None
        n, p = int(y // self.CELL_H), int(x // self.CELL_W)
        return (n, p) if n < len(self.inputs) and p < 4 else None

    def _name(self, i, slot):
        sources = i.get("sources") or []
        return sources[slot] if slot < len(sources) else None

    def event(self, event):
        if event.type() == QEvent.ToolTip:
            cell = self._cell(event.position().toPoint() if hasattr(event, "position")
                              else event.pos())
            if cell is not None:
                n, p = cell
                i = self.inputs[n]
                slot = self._slots(i)[p]
                use = self.used.get(i["index"]) or {}
                in_use = use.get("rank") == p + 1
                QToolTip.showText(event.globalPos(), "In %d priority %d: %s%s" % (
                    i["index"], p + 1, self._name(i, slot) or "no source",
                    (" (in use, a backup)" if use.get("backup") else " (in use)")
                    if in_use else ""), self)
            else:
                QToolTip.hideText()
            return True
        return super().event(event)

    def mousePressEvent(self, event):
        cell = self._cell(event.position().toPoint())
        if cell is None or not self.isEnabled() or event.button() != Qt.LeftButton:
            return
        n, p = cell
        i = self.inputs[n]
        slot = self._slots(i)[p]
        now = self._name(i, slot) or "None"
        menu = QMenu(self)
        for name in unica.source_choices(self.count, i.get("sources") or []):
            action = menu.addAction(name)
            action.setCheckable(True)
            action.setChecked(name == now)
        chosen = menu.exec(event.globalPosition().toPoint())
        if chosen is not None and chosen.text() != now:
            self.changed.emit("In %d Source %d" % (i["index"], slot + 1), chosen.text())

    def screen_rect(self):
        """Its screen: the grid under its header (console.Glass)."""
        rows = len(self.inputs) if self.inputs else 0
        return QRectF(0, self.HEAD_H, self.LABEL_W + 4 * self.CELL_W + 1,
                      rows * self.CELL_H + 1)

    def paintEvent(self, _):
        if not self.inputs:
            return
        c = theme.colors(theme.is_dark())
        with QPainter(self) as p:
            font = QFont(self.font())
            font.setPixelSize(11)
            p.setFont(font)
            w, h = self.CELL_W, self.CELL_H
            screen = console.on()  # (Console: a screen, its label column inside the grid)
            if screen:
                console.screen_rows(p, QRectF(0, self.HEAD_H, self.LABEL_W + 4 * w,
                                              len(self.inputs) * h), h)
            for k in range(4):
                p.setPen(c["text"])
                p.drawText(QRectF(self.LABEL_W + k * w, 0, w, self.HEAD_H), Qt.AlignCenter,
                           "P%d" % (k + 1))
            for n, i in enumerate(self.inputs):
                y = self.HEAD_H + n * h
                if n % 2 and not screen:  # (alternating rows)
                    p.fillRect(QRectF(0, y, self.LABEL_W + 4 * w, h), c["base"])
                p.setPen(c["text"])
                p.drawText(QRectF(4, y, self.LABEL_W - 8, h), Qt.AlignLeft | Qt.AlignVCenter,
                           "In %d" % i["index"])
                use = self.used.get(i["index"]) or {}
                for k, slot in enumerate(self._slots(i)):
                    cell = QRectF(self.LABEL_W + k * w, y, w, h)
                    name = self._name(i, slot)
                    if not name:
                        p.setPen(c["faint"])
                        p.drawText(cell, Qt.AlignCenter, "·")
                        continue
                    if use.get("rank") == k + 1:  # (in use: blue, amber on a backup)
                        p.fillRect(cell.adjusted(2, 2, -2, -2),
                                   c["warning"] if use.get("backup") else c["accent"])
                        p.setPen(c["accent_text"])
                    else:
                        p.setPen(c["text"])
                    p.drawText(cell, Qt.AlignCenter, p.fontMetrics().elidedText(
                        name, Qt.ElideRight, w - 6))
            p.setPen(c["border"])
            rows = len(self.inputs)
            left = 0 if screen else self.LABEL_W
            for x in ([0] if screen else []) + [self.LABEL_W + k * w for k in range(5)]:
                p.drawLine(int(x + 0.5), self.HEAD_H, int(x + 0.5), self.HEAD_H + rows * h)
            for n in range(rows + 1):
                y = self.HEAD_H + n * h + 0.5
                p.drawLine(left, int(y), self.LABEL_W + 4 * w, int(y))


RECORD_S = 10  # s: Record Meters


class PowersoftPage(LAcousticsPage):
    """One Unica amplifier: its meters, output strips and panel. `recordMeters`: Record Meters
    pressed (the Config page records from the connection it has open)."""

    recordMeters = Signal()

    ROWS = [("Mute", "Mute", "check", 0, ""), ("Polarity", "Invert", "polarity", 0, ""),
            ("Delay", "Delay", "number", 100, " ms"),
            ("Speaker Gain", "Speaker", "gain", 0, "")]
    INFO = ("Temperature", "Mains", "Fan", "DSP Load", "Standby Control", "Meter Updates")
    unit_volts = False  # (the last unit chosen: a page made again opens in it)

    def __init__(self, reading, editable=True, device_id=None):
        self.amp_name = reading.get("name") or ""  # (its map name: the Status window's title)
        self.volts = PowersoftPage.unit_volts  # (the scales in dB, or volts: dB | V)
        self.ROWS = [row if row[0] != "Delay" else row[:3] + (int(unica.MAX_DELAY_MS),) +
                     row[4:] for row in PowersoftPage.ROWS]  # (the delay's range: the block's)
        super().__init__(reading, editable, device_id)
        for kind, label in (("inputs", "in"), ("outputs", "out")):  # (click: its timeline)
            for n, meter in enumerate(self.meters[kind]):
                meter.set_timeline(True)
                meter.opened.connect(lambda kind=label, n=n: self.show_meter(kind, n))

    def show_meter(self, kind, index):
        """A window with one meter's level over time (MeterHistory)."""
        names = [o.get("name") or "" for o in self.reading.get("outputs") or []] \
            if kind == "out" else list(self.reading.get("input_names") or [])
        name = names[index] if index < len(names) and isinstance(names[index], str) else ""
        amp = self.reading.get("name") or ""
        title = "%s%s %d%s Level" % (amp + " " if amp else "", "Out" if kind == "out" else "In",
                                     index + 1, " (%s)" % name if name else "")
        MeterHistory(self.reading.get("ip"), kind, index, title, self).show()

    def _output_meter(self, meter):
        """Wider: room for its gain reduction bars (limiter, current clamp) beside the level."""
        meter.setFixedWidth(GR_METER_W)
        meter.set_gr((0.0, 0.0))

    def _in_header(self):
        holder = QWidget()
        row = QHBoxLayout(holder)
        row.setContentsMargins(0, 0, 0, 0)
        switch = Segmented([("dB", "Levels in dB: inputs in the meter unit (Settings → "
                                   "Appearance), outputs in dBu"),
                            ("V", "Levels in volts: input and output voltage, output "
                                  "current")], 1 if self.volts else 0, equal=True)
        switch.changed.connect(self._unit)
        row.addWidget(switch)
        self.unit_switch = switch
        return holder

    def _panel(self, box):
        """The Amplifier and Status panels, then Sources and the matrix."""
        super()._panel(box)
        self.record_key = QPushButton("Record Meters")
        self.record_key.setStyleSheet(COMPACT_KEY)
        self.record_key.setAutoDefault(False)
        self.record_key.setToolTip("Save %d s of the meter updates the amplifier sends to a "
                                   "file, from the connection already open (nothing more is "
                                   "sent to the amplifier)" % RECORD_S)
        self.record_key.clicked.connect(self.recordMeters)
        self.amp_grid.addWidget(self.record_key, 2, 1, Qt.AlignLeft)  # (under Status)
        self.record_key.setVisible(DEBUG_TOOLS[0])  # (a debug tool: Settings)
        import shiboken6
        _PAGES[:] = [page for page in _PAGES if shiboken6.isValid(page)] + [self]
        self.reduction_key = QPushButton("Status")
        self.reduction_key.setStyleSheet(COMPACT_KEY)
        self.reduction_key.setAutoDefault(False)
        self.reduction_key.setToolTip("Alarms, inputs, gain reduction and events")
        self.reduction_key.clicked.connect(self.show_reduction)
        self.amp_grid.addWidget(self.reduction_key, 1, 1, Qt.AlignLeft)  # (under Power)
        self.reduction_key.setFixedSize(PowerButton().size())  # (the size of Power above)
        self.record_note = QLabel("")
        self.record_note.setObjectName("emptyDetail")
        self.record_note.setWordWrap(True)
        self.record_note.setVisible(False)
        self.amp_grid.addWidget(self.record_note, 3, 0, 1, 2)
        row = box.itemAt(box.count() - 1).layout()
        # Each input's sources by priority, the one in use filled (unica.input_sources).
        group = Panel()
        lay = QVBoxLayout(group)
        lay.setContentsMargins(*PANEL_MARGINS)
        lay.setSpacing(0)  # (the grid's own header row under the heading)
        lay.addWidget(_heading("Sources"))
        self.sources = SourceGrid()
        self.sources.changed.connect(self.changed)
        self.controls["Sources"] = self.sources  # (Allow changes: as the other controls)
        lay.addWidget(self.sources)
        self.sources_note = QLabel("Not read")
        self.sources_note.setObjectName("emptyDetail")
        lay.addWidget(self.sources_note)
        lay.addStretch(1)
        row.insertWidget(row.count() - 1, group)
        group = Panel()
        lay = QVBoxLayout(group)
        lay.setContentsMargins(*PANEL_MARGINS)
        lay.setSpacing(0)
        lay.addWidget(_heading("Matrix"))
        self.matrix = MatrixGrid()
        self.matrix.changed.connect(self.changed)
        self.controls["Matrix"] = self.matrix  # (Allow changes: as the other controls)
        lay.addWidget(self.matrix)
        self.matrix_note = QLabel("Not read")
        self.matrix_note.setObjectName("emptyDetail")
        lay.addWidget(self.matrix_note)
        lay.addStretch(1)
        row.insertWidget(row.count() - 1, group)  # (before the row's stretch)
        # Status: a window (the Amplifier panel's Status button), kept up to date while hidden
        # so it opens on the latest values: each output's alarms and gain reduction, and the
        # amplifier's events from the Log (statusview)
        group = self.reduction_window = QWidget(self, Qt.Window)
        group.setWindowTitle("Status")
        self.alarms = statusview.StatusGrid()
        self.alarms.setToolTip("Read about every 30 s; click a value for its history")
        self.alarms.opened.connect(lambda key, k: self._state_history("alarms", key, k))
        self.alarms_note = QLabel("Not read")
        self.alarms_note.setObjectName("emptyDetail")
        self.device_state = statusview.StatusGrid()
        self.device_state.setToolTip("Read about every 30 s; click a value for its history")
        self.device_state.opened.connect(
            lambda key, k: self._state_history("device", key, k))
        self.device_state_note = QLabel("Not read")
        self.device_state_note.setObjectName("emptyDetail")
        self.input_state = statusview.StatusGrid()
        self.input_state.setToolTip("A backup priority in amber; click a value for its "
                                    "history")
        self.input_state.opened.connect(lambda key, k: self._state_history("inputs", key, k))
        self.input_state_note = QLabel("Not read")
        self.input_state_note.setObjectName("emptyDetail")
        # (each speaker loaded: its name, brand, family, model and type, one a line)
        self.speakers = QLabel()
        self.speakers.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.speakers_note = QLabel("Not read")
        self.speakers_note.setObjectName("emptyDetail")
        self.reduction = ReductionGrid()
        self.reduction.setToolTip("Click a value for its history")
        self.reduction.opened.connect(self._history)
        self.reduction_note = QLabel("Not read")
        self.reduction_note.setObjectName("emptyDetail")
        self.events = statusview.EventList()
        events = QWidget()
        lay = QVBoxLayout(events)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        heading = QLabel("Events")
        heading.setStyleSheet("font-weight: 600;")
        lay.addWidget(heading)
        lay.addWidget(self.events, 1)
        events.setMinimumHeight(self.events.minimumHeight() + 20)
        # (side by side while the window is wide enough; Events under them, the rest of the
        # height: drag the window wider or narrower to rearrange)
        self.status_flow = statusview.SectionFlow(
            [statusview.section("Amplifier", self.device_state, self.device_state_note),
             statusview.section("Alarms", self.alarms, self.alarms_note),
             statusview.section("Inputs", self.input_state, self.input_state_note),
             statusview.section("Gain Reduction", self.reduction, self.reduction_note),
             statusview.section("Speakers", self.speakers, self.speakers_note)],
            fill=events)
        lay = QVBoxLayout(group)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(statusview.FlowScroll(self.status_flow))

    def show_reduction(self):
        """The Status window, titled with the amplifier, in front: at first as wide as two
        sections side by side (a third beside them if the screen allows), all of them shown."""
        name = self.amp_name or self.reading.get("name") or self.reading.get("ip") or ""
        self.reduction_window.setWindowTitle("%sStatus" % (name + " " if name else ""))
        self.events.show_events(self.device_id, self.amp_name or self.reading.get("name")
                                or "")
        window = self.reduction_window
        if not window.isVisible():
            widths = sorted((s.sizeHint().width() for s in self.status_flow.sections),
                            reverse=True)
            screen = (window.screen() or self.screen()).availableGeometry()
            width = sum(widths[:2]) + statusview.SectionFlow.GAP + 20
            if sum(widths) + 2 * statusview.SectionFlow.GAP + 20 <= screen.width() * 0.9:
                width = sum(widths) + 2 * statusview.SectionFlow.GAP + 20
            size = self.status_flow.ideal_size(width)
            window.resize(min(size.width(), screen.width()),
                          min(size.height(), int(screen.height() * 0.9)))
        window.show()
        self.reduction_window.raise_()
        self.reduction_window.activateWindow()

    def _history(self, key, index):
        """A window with one output's limiter over time (ReductionHistory)."""
        ip = self.reading.get("ip")
        name = (self.reading.get("outputs") or [{}] * (index + 1))[index:index + 1]
        name = (name[0].get("name") if name else "") or ""
        title = "Out %d%s %s Gain Reduction" % (
            index + 1, " (%s)" % name if name else "", unica.LIMITER_NAMES.get(key, key))
        window = ReductionHistory(ip, key, index, title, self.reduction_window)
        window.show()

    def _state_history(self, grid, key, index):
        """A window with one Status row over time, a band for each channel
        (statehistoryview)."""
        from .statehistoryview import StateHistory
        grids = {"alarms": self.alarms, "device": self.device_state}
        widget = grids.get(grid, self.input_state)
        rows = dict(widget.rows)
        name = self.amp_name or self.reading.get("ip") or ""
        note = ("Read about every 30 s, kept while the app runs" if grid != "inputs" else
                "Read every 2 s while this amplifier's Config page is open, kept while the app "
                "runs")
        if grid == "alarms" and key in ("load", "load_limits"):
            # (an output's load: its Live Impedance, measured by the amp)
            from .impedanceview import open_for
            loads = (self.reading.get("health") or {}).get("loads") or []
            open_for(self.reading.get("ip"), name, len(widget.columns), index,
                     {n: load["ohms"] for n, load in enumerate(loads) if load.get("ohms")},
                     self.reduction_window)
            return
        chart = statusview.AMP_CHARTS.get(key) if grid == "device" else \
            statusview.output_chart(key, index) if grid == "alarms" and \
            key in statusview.OUTPUT_ROWS else \
            statusview.source_chart(self.reading, int(widget.columns[index].split()[-1]) - 1) \
            if grid == "inputs" and key == "source_volts" else None
        if chart:  # (a reading: its values over time)
            from .statehistoryview import ReadingHistory
            title, unit, lines = chart
            ReadingHistory(self.reading.get("ip"), "%s %s History" % (name, title), unit,
                           lines, self.reduction_window).show()
            return
        if grid == "device" and key == "temperature":
            # (every sensor: the hottest, then each amp module side and the power supply)
            from .statehistoryview import open_amp_temps
            open_amp_temps(self.reading.get("ip"), self.device_id, name,
                           getattr(self, "temp_columns", None) or [], self.reduction_window)
            return
        StateHistory(self.reading.get("ip"), grid, key, widget.columns, index,
                     "%s %s History" % (name, rows.get(key, key)), note,
                     self.reduction_window).show()

    def set_recording(self, on, note=""):
        """Record Meters: "Recording…" while it records; then `note` under the key."""
        self.record_key.setEnabled(not on)
        self.record_key.setText("Recording…" if on else "Record Meters")
        self.record_note.setText(note)
        self.record_note.setVisible(bool(note))

    def _unit(self, index):
        self.volts = PowersoftPage.unit_volts = index == 1
        self.refresh(self.reading)

    def refresh(self, reading):
        self.model = reading.get("model") or getattr(self, "model", None)
        meters = reading.get("meters") or {}
        states = meters.get("output") or []
        outputs = []
        for o in reading.get("outputs") or []:  # (its state from the meters and health)
            o = dict(o)
            state = states[o["index"] - 1] if o["index"] - 1 < len(states) else {}
            o["clip"] = state.get("clip")
            o["limit"] = state.get("limit")
            o["limit_name"] = state.get("active")
            health = reading.get("health") or {}
            out = (health.get("outputs") or [])[o["index"] - 1:o["index"]]
            if health.get("hw_fault"):  # (the amp mutes every output itself)
                o["errors"] = ["Hardware Fault: Muted"]
            elif out and (out[0].get("protection") or out[0].get("unrecoverable")):
                o["errors"] = ["Protection"]
            elif out and out[0].get("thermal"):
                o["temperature_state"] = "high"
            outputs.append(o)
        # (the output meters from the voltage only: the shared refresh sets them from
        # "outputs" too, and a headroom level there would be held as the peak)
        self.line = unica.line_clip(reading.get("ip"), states)  # (line level detection)
        volts = [output_level(st, self.line) for st in states] if any(
            isinstance(st.get("volts"), (int, float)) for st in states) else \
            meters.get("outputs")
        super().refresh(dict(reading, outputs=outputs, meters=dict(meters, outputs=volts)))
        self.reading = reading
        # The matrix stays on the page while it is read (another amplifier chosen): the last
        # one read from this amplifier, else an empty grid of its size, "Reading…" under it.
        matrix = reading.get("matrix")
        key = reading.get("ip") or reading.get("serial")
        if matrix and key:
            MATRIX_CACHE[key] = matrix
        elif key in MATRIX_CACHE:
            matrix = MATRIX_CACHE[key]
        count = len(reading.get("outputs") or [])
        shown = matrix or (MatrixGrid.unread(count) if count else None)
        self.matrix.set_matrix(shown, [o.get("name") or "" for o in
                                       reading.get("outputs") or []],
                               reading.get("input_names") or [])
        self.matrix.setVisible(bool(shown))
        self.matrix_note.setText("Reading…" if shown and not matrix else "Not read")
        self.matrix_note.setVisible(not matrix)
        # (the source slots that have had signal on this amplifier: a drop from one is a
        # backup)
        heard = HEARD.setdefault(key, {}) if key else {}
        unica.hear(heard, reading.get("meters"))
        if self.input_names is not None:  # (the source each input is on: P1, P2..)
            self.input_names.set_sources(unica.input_sources(reading, heard))
        inputs = [i for i in reading.get("inputs") or [] if i["index"] <= count]
        used = {s["index"]: s for s in unica.input_sources(reading, heard, routed_only=False)}
        self.sources.set_inputs(inputs, used, count)
        self.sources.setVisible(bool(inputs))
        self.sources_note.setVisible(not inputs)
        self.reduction.set_states(states[:count] if count else states)
        self.reduction.setVisible(bool(self.reduction.rows))
        self.reduction_note.setVisible(not self.reduction.rows)
        alarms = statusview.powersoft_alarms(reading.get("health"), count)
        statehistory.record(reading.get("ip"), "alarms", *alarms)
        self.alarms.set_cells(*statusview.with_levels(
            statusview.with_loads(alarms, reading, count), reading, count))
        for grid, *table in statusview.readings_record(reading, count):  # (for the charts)
            statehistory.record(reading.get("ip"), grid, *table, every=READ_EVERY)
        self.alarms.setVisible(bool(self.alarms.columns))
        self.alarms_note.setVisible(not self.alarms.columns)
        device = statusview.powersoft_device(reading.get("health"))
        statehistory.record(reading.get("ip"), "device", *device)
        temps = statusview.powersoft_temps(reading.get("health"))
        statehistory.record(reading.get("ip"), "temps", *temps)
        self.temp_columns = temps[1]
        self.device_state.set_cells(*statusview.with_power(device, reading))
        self.device_state.setVisible(bool(self.device_state.columns))
        self.device_state_note.setVisible(not self.device_state.columns)
        speakers = [(label, text) for label, text in unica.status_rows(reading, loads=False)
                    if label.startswith("Speaker")]
        self.speakers.setText("\n".join("%s: %s" % row for row in speakers))
        self.speakers.setVisible(bool(speakers))
        self.speakers_note.setVisible(not speakers)
        inputs = statusview.powersoft_inputs(reading, count)
        statehistory.record(reading.get("ip"), "inputs", *inputs)
        self.input_state.set_cells(*statusview.with_sources(inputs, reading))
        self.input_state.setVisible(bool(self.input_state.columns))
        self.input_state_note.setVisible(not self.input_state.columns)
        if self.reduction_window.isVisible():
            self.events.show_events(self.device_id, reading.get("name") or "")
        self._scales(states)

    def _scales(self, states):
        """The scales, meters and readouts in the unit chosen: dB, or volts (an input's from
        its dB under full scale). The outputs always from their voltage: in dB, marks in dBu
        (dBFS has no meaning on an amplifier's output); in volts, marks in V and a readout."""
        full = unica.DBU_PEAK_V * 10 ** (unica.INPUT_FULL_DBU / 20)  # (peak volts)
        if self.scales["inputs"] is not None:
            self.scales["inputs"].set_text(
                (lambda db: volts_text(full * 10 ** (db / 20.0))) if self.volts else None)
            self.scales["inputs"].unit_tip = "Levels in volts" if self.volts else ""
        line = getattr(self, "line", None)
        room_only = not line and not any(isinstance(st.get("volts"), (int, float))
                                         for st in states) and \
            any(st.get("headroom") is not None for st in states)  # (no voltage read)
        marks = [(float(d), "%d" % d) for d in LINE_MARKS] if room_only else \
            line_marks(line, self.volts) if line else \
            [(volts_db(v), "%g" % v) for v in VOLT_MARKS] if self.volts else \
            [(volts_db(unica.DBU_PEAK_V * 10 ** (d / 20.0)), "%+d" % d if d else "0")
             for d in DBU_MARKS]  # (dBu of a sine, against the output's peak voltage)
        for n, (scale, meter, readout) in enumerate(zip(
                self.scales["outputs"], self.meters["outputs"], self.readouts)):
            state = states[n] if n < len(states) else {}
            scale.set_marks(marks)
            scale.unit_tip = "Output: dB under clip (voltage not read)" if room_only else \
                line_tip(line, self.volts) if line else \
                "Output in volts" if self.volts else "Output in dBu"
            meter.set_marks([db for db, _ in marks])
            readout.setVisible(self.volts)
            v, a = state.get("volts"), state.get("amps")
            if room_only:  # (headroom: dB under clip)
                room = state.get("headroom")
                level = None if room is None else -room
                meter.set_level(level, heat=level, clip=state.get("clip"))
            else:
                meter.set_level(output_level(state, line),
                                heat=output_heat(v, self.model, state, line),
                                clip=state.get("clip"))
            meter.set_gr((state.get("limiter"), state.get("clamp")))  # (gain reduction bars)
            meter.setToolTip(output_tip(state) if not meter.latched else meter.toolTip())
            if self.volts:
                readout.setText("%s V · %.1f A" % (volts_text(v or 0.0), a or 0.0)
                                if v is not None else "—")

    def info_text(self, reading):
        health = reading.get("health") or {}
        temps = [t for t in (health.get("temps") or []) + [health.get("psu_temp")]
                 if t is not None]
        mains = unica.mains_state(health.get("mains"))
        load = (reading.get("meters") or {}).get("dsp_load")
        gpi = reading.get("standby_gpi")
        return {"Temperature": units.temp(max(temps)) if temps else "",
                "Mains": mains[1] if mains else "OK" if health else "",
                "Fan": (unica.fan_text(health.get("fan")) or "OK") if health else "",
                "DSP Load": "" if load is None else "%d %%" % load,
                "Standby Control": "" if gpi is None else "Network" if gpi < 0 else
                "GPI %d" % (gpi + 1),
                "Meter Updates": "" if reading.get("meter_rate") is None else
                "%g/s" % reading["meter_rate"]}
