"""The RTA: the spectrum of channels received by Dante Virtual Soundcard (audioin.capture),
as 1/3 octave bars, 1/6 octave bars or an FFT line; one channel, several overlaid, or several
side by side. Shown on Monitoring (its RTA tab), in a window of its own (Network Tools → RTA)
and on an amplifier's Config page (the channels DVS receives from the amp's sources)."""

import math

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QComboBox, QGridLayout, QHBoxLayout, QLabel, QMenu,
                               QPushButton, QToolButton, QVBoxLayout, QWidget)

from .. import rta
from . import audioin, glensoundview, theme

FRAME_MS = 66  # ms between redraws while running (15 a second)
TOP, BOTTOM = 0.0, -90.0  # dBFS: the graph's range
DB_STEP = 10  # dB between grid lines
MARKS = (31.5, 63, 125, 250, 500, 1000, 2000, 4000, 8000, 16000)  # Hz: labeled
LAYOUTS = (("overlaid", "Overlaid"), ("side", "Side by Side"))
# Channel colors when several are overlaid (the first in the meter style's color).
OVERLAY = ("#3ee05a", "#4aa8ff", "#ffc928", "#ff5fd2", "#ff7a3a", "#a98bff", "#4ee0d8",
           "#e8e8e8")
LEFT, RIGHT, ABOVE, BELOW = 34, 8, 8, 18  # px: room for the dB and frequency labels


def _x(f, width):
    """Where a frequency is across `width` (log scale, LOW to HIGH)."""
    return width * math.log(f / rta.LOW) / math.log(rta.HIGH / rta.LOW)


def _y(level, height):
    level = max(BOTTOM, min(TOP, level))
    return height * (TOP - level) / (TOP - BOTTOM)


def bar_color(c):
    """The bars' color in the meter style: Color LCD green, Plasma orange, LCD ink, else the
    theme's level color."""
    style = glensoundview.STYLE["meters"]
    if style == "lcd_color":
        return QColor(glensoundview.COLOR_LCD["ok"][0])
    if style.startswith("plasma"):
        return QColor("#ff8a2a")
    if style == "lcd":
        return QColor(glensoundview.LCD["ink"])
    return QColor(c["ok"])


def panel_color(c):
    """The graph's background in the meter style."""
    style = glensoundview.STYLE["meters"]
    if style == "lcd_color":
        return QColor(glensoundview.COLOR_LCD["panel"])
    if style.startswith("plasma"):
        return QColor(glensoundview.PLASMA["panel"])
    if style == "lcd":
        return QColor(glensoundview.LCD["panel"])
    return QColor(c["base"])


class Graph(QWidget):
    """One RTA graph: the channels given (overlaid), in the display given."""

    def __init__(self, compact=False):
        super().__init__()
        self.display = "third"
        self.channels = []  # [(channel index, its name, its color)]
        self.levels = {}  # channel index -> [dBFS at each of rta.centers(display)]
        self.title = ""
        self.compact = compact
        self.setMinimumSize(220 if compact else 320, 120 if compact else 180)
        self.setProperty("screen", True)  # (Console and Plasma: the glass over its plot)

    def screen_rect(self):
        """The plot: the graph inside its dB and frequency labels."""
        top = ABOVE + (14 if self.title else 0)
        return QRectF(LEFT, top, self.width() - LEFT - RIGHT, self.height() - top - BELOW)

    def set_levels(self, levels):
        self.levels = levels
        self.update()

    def paintEvent(self, event):
        c = theme.shared_colors()
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            area = self.screen_rect()
            p.fillRect(area, panel_color(c))
            font = QFont(self.font())
            font.setPixelSize(10)
            p.setFont(font)
            grid = QColor(c["text"])
            grid.setAlphaF(0.14)
            ink = QColor(c["muted"])
            if self.title:
                p.setPen(c["text"])
                p.drawText(QRectF(LEFT, 2, area.width(), 14), Qt.AlignLeft | Qt.AlignVCenter,
                           self.title)
            for level in range(int(TOP), int(BOTTOM) - 1, -DB_STEP):  # (the dB grid)
                y = area.top() + _y(level, area.height())
                p.setPen(QPen(grid, 1))
                p.drawLine(QPointF(area.left(), y), QPointF(area.right(), y))
                if level % (20 if self.compact else DB_STEP) == 0:
                    p.setPen(ink)
                    p.drawText(QRectF(0, y - 6, LEFT - 4, 12), Qt.AlignRight | Qt.AlignVCenter,
                               "%d" % level)
            for f in MARKS:  # (the frequency grid)
                x = area.left() + _x(f, area.width())
                p.setPen(QPen(grid, 1))
                p.drawLine(QPointF(x, area.top()), QPointF(x, area.bottom()))
                if not self.compact or f in (63, 250, 1000, 4000, 16000):
                    p.setPen(ink)
                    p.drawText(QRectF(x - 20, area.bottom() + 2, 40, BELOW - 2),
                               Qt.AlignHCenter | Qt.AlignTop, rta.label(f))
            p.setClipRect(area)
            centers = rta.centers(self.display)
            several = len(self.channels) > 1
            for n, (index, _name, color) in enumerate(self.channels):
                levels = self.levels.get(index)
                if not levels:
                    continue
                if self.display == "line" or (several and n > 0):
                    self._line(p, area, centers, levels, color)
                else:
                    self._bars(p, area, centers, levels, color, several)
            if not any(self.levels.get(i) for i, _n, _c in self.channels):
                p.setPen(ink)
                p.drawText(area, Qt.AlignCenter, "No signal read")

    def _bars(self, p, area, centers, levels, color, several):
        """Bars, one per band, each as wide as its band (a gap between)."""
        per = 3 if self.display == "third" else 6
        fill = QColor(color)
        if several:
            fill.setAlphaF(0.55)
        for f, level in zip(centers, levels):
            x0 = area.left() + _x(f * 2 ** (-0.5 / per), area.width())
            x1 = area.left() + _x(f * 2 ** (0.5 / per), area.width())
            y = area.top() + _y(level, area.height())
            p.fillRect(QRectF(x0 + 1, y, max(1.0, x1 - x0 - 2), area.bottom() - y), fill)

    def _line(self, p, area, centers, levels, color):
        path = QPainterPath()
        for i, (f, level) in enumerate(zip(centers, levels)):
            point = QPointF(area.left() + _x(f, area.width()),
                            area.top() + _y(level, area.height()))
            if i == 0:
                path.moveTo(point)
            else:
                path.lineTo(point)
        p.setPen(QPen(QColor(color), 1.6))
        p.drawPath(path)


class RtaPanel(QWidget):
    """An RTA with its controls: Input (the audio device), Channels, Display and Layout, and
    a Start key (the input is read only while it runs)."""

    running = Signal(bool)

    def __init__(self, compact=False):
        super().__init__()
        self.compact = compact
        self.model = None
        self.only = None  # channel indexes to offer (an amp's), or None for all
        self.chosen = [0]
        self.capture = audioin.capture()
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(6)
        row = QHBoxLayout()
        row.setSpacing(6)
        self.start_key = QPushButton("Start RTA")
        self.start_key.setCheckable(True)
        self.start_key.setAutoDefault(False)
        self.start_key.setToolTip("Read the channels from the audio input (Dante Virtual "
                                  "Soundcard) and show their spectrum")
        self.start_key.toggled.connect(self._toggle)
        row.addWidget(self.start_key)
        self.input_label = QLabel("Input")
        self.input_box = QComboBox()
        self.input_box.setToolTip("The audio input read: Dante Virtual Soundcard on this "
                                  "computer")
        self.input_box.activated.connect(self._input_chosen)
        row.addWidget(self.input_label)
        row.addWidget(self.input_box, 1)
        self.channel_key = QToolButton()
        self.channel_key.setText("Channels")
        self.channel_key.setPopupMode(QToolButton.InstantPopup)
        self.channel_key.setToolTip("The channels shown")
        self.channel_menu = QMenu(self)
        self.channel_key.setMenu(self.channel_menu)
        row.addWidget(self.channel_key)
        self.display_box = QComboBox()
        for key, text in rta.DISPLAYS:
            self.display_box.addItem(text, key)
        self.display_box.setToolTip("1/3 or 1/6 octave bands, or the FFT as a line (smoothed "
                                    "to 1/12 octave)")
        self.display_box.currentIndexChanged.connect(self._redraw)
        row.addWidget(self.display_box)
        self.layout_box = QComboBox()
        for key, text in LAYOUTS:
            self.layout_box.addItem(text, key)
        self.layout_box.setToolTip("Several channels on one graph, or a graph for each")
        self.layout_box.currentIndexChanged.connect(self._arrange)
        row.addWidget(self.layout_box)
        if compact:  # (a narrow panel: the keys, then the input, then the display, on rows)
            self.input_label.hide()
            grid = QGridLayout()
            grid.setSpacing(6)
            for n, (widget, at, span) in enumerate((
                    (self.start_key, (0, 0), 1), (self.channel_key, (0, 1), 1),
                    (self.input_box, (1, 0), 2), (self.display_box, (2, 0), 1),
                    (self.layout_box, (2, 1), 1))):
                row.removeWidget(widget)
                grid.addWidget(widget, at[0], at[1], 1, span)
            box.addLayout(grid)
        else:
            box.addLayout(row)
        self.note = QLabel("")
        self.note.setWordWrap(True)
        self.note.setVisible(False)
        box.addWidget(self.note)
        self.graphs_box = QGridLayout()
        self.graphs_box.setSpacing(8)
        box.addLayout(self.graphs_box, 1)
        self.graphs = []
        self.timer = QTimer(self)
        self.timer.setInterval(FRAME_MS)
        self.timer.timeout.connect(self._redraw)
        self.capture.changed.connect(self._capture_changed)
        self._fill_inputs()
        self._fill_channels()
        self._arrange()

    # --- the controls --------------------------------------------------------------------

    def set_model(self, model):
        """A new map: the channels' names (what DVS receives on each)."""
        self.model = model
        self._fill_channels()

    def set_only(self, channels):
        """Offer only these channels (0-based; an amp's sources), all of them chosen; None:
        every channel."""
        self.only = None if channels is None else list(channels)
        if self.only is not None:
            self.chosen = list(self.only)
        self._fill_channels()
        self._arrange()

    def count(self):
        """The input's channels (64 before it is read: DVS's most)."""
        return self.capture.channels or audioin.MAX_CHANNELS

    def _fill_inputs(self):
        self.input_box.clear()
        for device_id, name, _n in audioin.devices():
            self.input_box.addItem(name, device_id)
        if not self.input_box.count():
            self.input_box.addItem("No audio input", None)

    def _input_chosen(self):
        if self.start_key.isChecked():
            self.capture.hold(self, self.input_box.currentData())

    def _fill_channels(self):
        self.channel_menu.clear()
        names = rta.channel_names(self.model, self.count())
        offered = self.only if self.only is not None else range(len(names))
        for index in offered:
            if index >= len(names):
                continue
            action = QAction(names[index], self.channel_menu)
            action.setCheckable(True)
            action.setChecked(index in self.chosen)
            action.toggled.connect(lambda on, i=index: self._choose(i, on))
            self.channel_menu.addAction(action)
        if self.only == []:
            self.channel_menu.addAction("Dante Virtual Soundcard receives none of this amp's "
                                        "sources").setEnabled(False)
        self.channel_key.setText("Channels (%d)" % len(self.chosen))

    def _choose(self, index, on):
        if on and index not in self.chosen:
            self.chosen.append(index)
        elif not on and index in self.chosen:
            self.chosen.remove(index)
        self.chosen.sort()
        self._arrange()

    def _arrange(self):
        """A graph for all the channels chosen (Overlaid), or one for each (Side by Side)."""
        for graph in self.graphs:
            self.graphs_box.removeWidget(graph)
            graph.hide()  # (at once: deleteLater waits for the event loop)
            graph.deleteLater()
        names = rta.channel_names(self.model, self.count())
        c = theme.shared_colors()
        channels = [(i, names[i] if i < len(names) else str(i + 1),
                     bar_color(c) if n == 0 else QColor(OVERLAY[n % len(OVERLAY)]))
                    for n, i in enumerate(self.chosen)]
        side = self.layout_box.currentData() == "side" and len(channels) > 1
        groups = [[ch] for ch in channels] if side else [channels]
        self.channel_key.setText("Channels (%d)" % len(self.chosen))
        self.graphs = []
        across = max(1, min(4, math.ceil(math.sqrt(len(groups)))))
        for n, group in enumerate(groups):
            graph = Graph(self.compact or side)
            graph.channels = [(i, name, QColor(bar_color(c))) for i, name, _c in group] \
                if side else group
            graph.title = group[0][1] if side else " · ".join(name for _i, name, _c in group) \
                if len(group) > 1 else (group[0][1] if group else "")
            graph.display = self.display_box.currentData()
            self.graphs_box.addWidget(graph, n // across, n % across)
            self.graphs.append(graph)
        self._redraw()

    def _toggle(self, on):
        if on and not rta.available():
            self.start_key.blockSignals(True)
            self.start_key.setChecked(False)
            self.start_key.blockSignals(False)
            self.note.setText(rta.NO_NUMPY)
            self.note.setVisible(True)
            return
        if on:
            self.capture.hold(self, self.input_box.currentData())
        else:
            self.capture.release(self)
        self.start_key.setText("Stop RTA" if on else "Start RTA")
        self.running.emit(on)

    def stop(self):
        """Stop reading (the page hidden, the window closed)."""
        if self.start_key.isChecked():
            self.start_key.setChecked(False)

    def _capture_changed(self):
        on = self.capture.running() and self in self.capture.holders
        if on:
            self.timer.start()
            self._fill_channels()
            self._arrange()
        else:
            self.timer.stop()
        error = self.capture.error if self in self.capture.holders or \
            self.start_key.isChecked() else ""
        self.note.setText(error)
        self.note.setVisible(bool(error))
        if error and self.start_key.isChecked():
            self.start_key.blockSignals(True)
            self.start_key.setChecked(False)
            self.start_key.setText("Start RTA")
            self.start_key.blockSignals(False)
            self.capture.release(self)

    def _redraw(self):
        display = self.display_box.currentData()
        analyzer = self.capture.analyzer if self.capture.running() else None
        for graph in self.graphs:
            graph.display = display
            levels = {}
            if analyzer is not None:
                for index, _name, _color in graph.channels:
                    levels[index] = analyzer.levels(index, display)
            graph.set_levels(levels)

    def hideEvent(self, event):
        """Hidden (another tab, the window closed): the input is no longer read."""
        self.stop()
        super().hideEvent(event)


class RtaWindow(QWidget):
    """Network Tools → RTA: the RTA in a window of its own."""

    def __init__(self, model=None, parent=None):
        super().__init__(parent, Qt.Window)
        self.setWindowTitle("RTA")
        self.resize(900, 560)
        box = QVBoxLayout(self)
        box.setContentsMargins(12, 10, 12, 12)
        self.panel = RtaPanel()
        self.panel.set_model(model)
        box.addWidget(self.panel)
