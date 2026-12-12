"""The RTA of channels received by Dante Virtual Soundcard (audioin.capture). Views: the
spectrum (1/1 to 1/24 octave bars, or an FFT line), a spectrograph, a level timeline, and the
magnitude and coherence of a measurement channel against a reference channel. Shown on
Monitoring (its RTA tab) and in a window of its own (Network Tools → RTA)."""

import math
import time

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QFont, QImage, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QComboBox, QGridLayout, QHBoxLayout, QLabel, QMenu,
                               QPushButton, QToolButton, QVBoxLayout, QWidget)

from .. import rta
from . import audioin, glensoundview, theme

FRAME_MS = 66  # ms between redraws while running (15 a second)
TOP, BOTTOM = 0.0, -90.0  # dBFS: the graph's range
DB_STEP = 10  # dB between grid lines
MARKS = (31.5, 63, 125, 250, 500, 1000, 2000, 4000, 8000, 16000)  # Hz: labeled
LAYOUTS = (("overlaid", "Overlaid"), ("side", "Side by Side"))
VIEWS = (("spectrum", "Spectrum"), ("spectrograph", "Spectrograph"),
         ("level", "Level Timeline"), ("transfer", "Magnitude and Coherence"))
MAGNITUDE = 24.0  # dB: the magnitude's range (+ and -)
MAGNITUDE_STEP = 6  # dB between its grid lines
COHERENCE_PART = 0.3  # of the plot's height: the coherence, under the magnitude
TIME_STEP = 10  # s between the level timeline's grid lines
SPECTRO_STEP = 5  # s between the spectrograph's time labels
# The spectrograph's colors, quiet to loud (BOTTOM to TOP).
SPECTRO_COLORS = ((0.0, "#05060f"), (0.3, "#1c2f8a"), (0.55, "#0a9a6a"), (0.78, "#f2d02a"),
                  (1.0, "#ff2a1a"))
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


def spectro_colors():
    """The spectrograph's 256 colors (ARGB), quiet to loud."""
    out = []
    for n in range(256):
        at = n / 255
        for (a, ca), (b, cb) in zip(SPECTRO_COLORS, SPECTRO_COLORS[1:]):
            if at <= b:
                k = (at - a) / (b - a)
                ca, cb = QColor(ca), QColor(cb)
                out.append(0xff000000 | QColor(round(ca.red() + (cb.red() - ca.red()) * k),
                                               round(ca.green() + (cb.green() - ca.green()) * k),
                                               round(ca.blue() + (cb.blue() - ca.blue()) * k)
                                               ).rgb())
                break
    return out


class Graph(QWidget):
    """One RTA graph in a view: the spectrum of the channels given (overlaid), a channel's
    spectrograph, the channels' level timeline, or a pair's magnitude and coherence."""

    def __init__(self, compact=False):
        super().__init__()
        self.view = "spectrum"
        self.display = "third"
        self.channels = []  # [(channel index, its name, its color)]
        self.levels = {}  # spectrum: channel index -> [dBFS at each of rta.centers(display)]
        self.rows = None  # spectrograph: [LINE_POINTS dBFS] per spectrum, newest last
        self.row_count = 1  # spectrograph: the spectra in SPECTRO_S (its full height)
        self.history = {}  # level timeline: channel index -> [(s before now, dBFS)]
        self.transfer = None  # ([magnitude dB], [coherence 0 to 1]) at rta.centers(display)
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

    def has_data(self):
        if self.view == "spectrograph":
            return self.rows is not None and len(self.rows) > 0
        if self.view == "level":
            return any(self.history.get(i) for i, _n, _c in self.channels)
        if self.view == "transfer":
            return self.transfer is not None
        return any(self.levels.get(i) for i, _n, _c in self.channels)

    def paintEvent(self, event):
        c = theme.shared_colors()
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            area = self.screen_rect()
            p.fillRect(area, panel_color(c))
            font = QFont(self.font())
            font.setPixelSize(10)
            p.setFont(font)
            self.grid = QColor(c["text"])
            self.grid.setAlphaF(0.14)
            self.ink = QColor(c["muted"])
            if self.title:
                p.setPen(c["text"])
                p.drawText(QRectF(LEFT, 2, area.width(), 14), Qt.AlignLeft | Qt.AlignVCenter,
                           self.title)
            if self.view == "spectrograph":
                self._spectrograph(p, area)
            elif self.view == "level":
                self._timeline(p, area)
            elif self.view == "transfer":
                self._transfer(p, area, c)
            else:
                self._spectrum(p, area)
            if not self.has_data():
                p.setClipping(False)
                p.setPen(self.ink)
                p.drawText(area, Qt.AlignCenter, "No signal read")

    # --- the axes ------------------------------------------------------------------------

    def _db_grid(self, p, area, top, bottom, step, every):
        """Level grid lines, labeled every `every` dB, from `top` to `bottom`."""
        for level in range(int(top), int(bottom) - 1, -step):
            y = area.top() + area.height() * (top - level) / (top - bottom)
            p.setPen(QPen(self.grid, 1))
            p.drawLine(QPointF(area.left(), y), QPointF(area.right(), y))
            if level % every == 0:
                p.setPen(self.ink)
                p.drawText(QRectF(0, y - 6, LEFT - 4, 12), Qt.AlignRight | Qt.AlignVCenter,
                           "%+d" % level if top > 0 and level else "%d" % level)

    def _frequency_grid(self, p, area, lines=True):
        for f in MARKS:
            x = area.left() + _x(f, area.width())
            if lines:
                p.setPen(QPen(self.grid, 1))
                p.drawLine(QPointF(x, area.top()), QPointF(x, area.bottom()))
            if not self.compact or f in (63, 250, 1000, 4000, 16000):
                p.setPen(self.ink)
                p.drawText(QRectF(x - 20, area.bottom() + 2, 40, BELOW - 2),
                           Qt.AlignHCenter | Qt.AlignTop, rta.label(f))

    # --- the views -----------------------------------------------------------------------

    def _spectrum(self, p, area):
        self._db_grid(p, area, TOP, BOTTOM, DB_STEP, 20 if self.compact else DB_STEP)
        self._frequency_grid(p, area)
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

    def _spectrograph(self, p, area):
        """Frequency across, time down (newest at the top), level as color."""
        span = rta.SPECTRO_S
        for s in range(0, int(span) + 1, SPECTRO_STEP):
            y = area.top() + area.height() * s / span
            p.setPen(self.ink)
            p.drawText(QRectF(0, y - 6, LEFT - 4, 12), Qt.AlignRight | Qt.AlignVCenter,
                       "%ds" % -s if s else "0s")
        self._frequency_grid(p, area, lines=False)
        if self.rows is None or not len(self.rows):
            return
        import numpy as np  # (here: the view is only built when numpy is installed)
        rows = np.asarray(self.rows, dtype=np.float32)[::-1]  # (newest first: at the top)
        span_rows = max(len(rows), self.row_count)
        index = np.clip((rows - BOTTOM) * 255 / (TOP - BOTTOM), 0, 255).astype(np.uint8)
        pixels = np.ascontiguousarray(
            np.array(spectro_colors(), dtype=np.uint32)[index])
        image = QImage(pixels.data, pixels.shape[1], pixels.shape[0], pixels.shape[1] * 4,
                       QImage.Format_RGB32).copy()
        target = QRectF(area.left(), area.top(), area.width(),
                        area.height() * min(1.0, len(rows) / span_rows))
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        p.drawImage(target, image)

    def _timeline(self, p, area):
        """Each channel's level over the last LEVEL_S seconds (now at the right)."""
        self._db_grid(p, area, TOP, BOTTOM, DB_STEP, 20 if self.compact else DB_STEP)
        span = rta.LEVEL_S
        for s in range(0, int(span) + 1, TIME_STEP):
            x = area.right() - area.width() * s / span
            p.setPen(QPen(self.grid, 1))
            p.drawLine(QPointF(x, area.top()), QPointF(x, area.bottom()))
            if not self.compact or s % 30 == 0:
                p.setPen(self.ink)
                left = max(0.0, min(self.width() - 40.0, x - 20))  # (inside the graph)
                p.drawText(QRectF(left, area.bottom() + 2, 40, BELOW - 2),
                           Qt.AlignHCenter | Qt.AlignTop, "%ds" % -s if s else "Now")
        p.setClipRect(area)
        for index, _name, color in self.channels:
            points = self.history.get(index)
            if not points:
                continue
            path = QPainterPath()
            for i, (ago, level) in enumerate(points):
                point = QPointF(area.right() - area.width() * ago / span,
                                area.top() + _y(level, area.height()))
                if i == 0:
                    path.moveTo(point)
                else:
                    path.lineTo(point)
            p.setPen(QPen(QColor(color), 1.4))
            p.drawPath(path)

    def _transfer(self, p, area, c):
        """The magnitude (±MAGNITUDE dB) above, the coherence (0 to 1) under it; the
        magnitude fades where the coherence is low."""
        split = area.height() * (1 - COHERENCE_PART)
        upper = QRectF(area.left(), area.top(), area.width(), split - 4)
        lower = QRectF(area.left(), area.top() + split + 4, area.width(),
                       area.height() - split - 4)
        p.fillRect(QRectF(area.left(), area.top() + split - 4, area.width(), 8),
                   QColor(c["window"]))
        self._db_grid(p, upper, MAGNITUDE, -MAGNITUDE, MAGNITUDE_STEP,
                      2 * MAGNITUDE_STEP if self.compact else MAGNITUDE_STEP)
        for value in (0.0, 0.5, 1.0):
            y = lower.bottom() - lower.height() * value
            p.setPen(QPen(self.grid, 1))
            p.drawLine(QPointF(lower.left(), y), QPointF(lower.right(), y))
            p.setPen(self.ink)
            p.drawText(QRectF(0, y - 6, LEFT - 4, 12), Qt.AlignRight | Qt.AlignVCenter,
                       "%g" % value)
        for f in MARKS:
            x = area.left() + _x(f, area.width())
            p.setPen(QPen(self.grid, 1))
            p.drawLine(QPointF(x, upper.top()), QPointF(x, upper.bottom()))
            p.drawLine(QPointF(x, lower.top()), QPointF(x, lower.bottom()))
        self._frequency_grid(p, area, lines=False)
        p.setPen(self.ink)
        p.drawText(upper.adjusted(6, 2, 0, 0), Qt.AlignLeft | Qt.AlignTop, "Magnitude")
        p.drawText(lower.adjusted(6, 2, 0, 0), Qt.AlignLeft | Qt.AlignTop, "Coherence")
        if self.transfer is None:
            return
        magnitude, coherence = self.transfer
        centers = rta.centers(self.display)
        color = QColor(self.channels[0][2]) if self.channels else QColor(c["ok"])
        p.save()
        p.setClipRect(lower)
        path = QPainterPath(QPointF(lower.left(), lower.bottom()))
        for f, value in zip(centers, coherence):
            path.lineTo(lower.left() + _x(f, lower.width()),
                        lower.bottom() - lower.height() * value)
        path.lineTo(lower.right(), lower.bottom())
        path.closeSubpath()
        fill = QColor("#4aa8ff")
        fill.setAlphaF(0.35)
        p.fillPath(path, fill)
        p.restore()
        p.save()
        p.setClipRect(upper)
        last = None
        for f, value, coh in zip(centers, magnitude, coherence):
            point = QPointF(upper.left() + _x(f, upper.width()),
                            upper.top() + upper.height() * (MAGNITUDE - max(
                                -MAGNITUDE, min(MAGNITUDE, value))) / (2 * MAGNITUDE))
            if last is not None:
                pen = QColor(color)
                pen.setAlphaF(max(0.2, min(1.0, coh)))
                p.setPen(QPen(pen, 1.8))
                p.drawLine(last, point)
            last = point
        p.restore()

    def _bars(self, p, area, centers, levels, color, several):
        """Bars, one per band, each as wide as its band (a gap between)."""
        half = rta.width(self.display) / 2
        fill = QColor(color)
        if several:
            fill.setAlphaF(0.55)
        for f, level in zip(centers, levels):
            x0 = area.left() + _x(f * 2 ** -half, area.width())
            x1 = area.left() + _x(f * 2 ** half, area.width())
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
    """An RTA with its controls: Input (the audio device), View, Channels, Resolution and
    Layout; for Magnitude and Coherence, Reference, Measurement and Find Delay; and a Start key
    (the input is read only while it runs)."""

    running = Signal(bool)

    def __init__(self, compact=False):
        super().__init__()
        self.compact = compact
        self.model = None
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
        self.view_box = QComboBox()
        for key, text in VIEWS:
            self.view_box.addItem(text, key)
        self.view_box.setToolTip("Spectrum: each channel's level by frequency. Spectrograph: "
                                 "the spectrum over the last %d s, level as color. Level "
                                 "Timeline: each channel's level over the last %d s. Magnitude "
                                 "and Coherence: the measurement channel against the reference "
                                 "channel" % (rta.SPECTRO_S, rta.LEVEL_S))
        self.view_box.currentIndexChanged.connect(self._view_changed)
        row.addWidget(self.view_box)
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
        self.display_box.setCurrentIndex(1)  # (1/3 octave)
        self.display_box.setToolTip("Resolution: 1/1 to 1/24 octave bands, or the FFT as a "
                                    "line (smoothed to 1/12 octave)")
        self.display_box.currentIndexChanged.connect(self._redraw)
        row.addWidget(self.display_box)
        self.layout_box = QComboBox()
        for key, text in LAYOUTS:
            self.layout_box.addItem(text, key)
        self.layout_box.setToolTip("Several channels on one graph, or a graph for each")
        self.layout_box.currentIndexChanged.connect(self._arrange)
        row.addWidget(self.layout_box)
        box.addLayout(row)
        pair = QHBoxLayout()  # (Magnitude and Coherence)
        pair.setSpacing(6)
        self.reference_label = QLabel("Reference")
        self.reference_box = QComboBox()
        self.reference_box.setToolTip("The reference: the signal sent to the system (the "
                                      "console's output)")
        self.measurement_label = QLabel("Measurement")
        self.measurement_box = QComboBox()
        self.measurement_box.setToolTip("The measurement: the measurement mic")
        for combo in (self.reference_box, self.measurement_box):
            combo.activated.connect(self._pair_chosen)
        self.delay_key = QPushButton("Find Delay")
        self.delay_key.setAutoDefault(False)
        self.delay_key.setToolTip("Find the delay between the reference and the measurement "
                                  "again, and start the averages again")
        self.delay_key.clicked.connect(self._find_delay)
        self.delay_label = QLabel("Delay: not found")
        for widget in (self.reference_label, self.reference_box, self.measurement_label,
                       self.measurement_box, self.delay_key, self.delay_label):
            pair.addWidget(widget)
        pair.addStretch(1)
        self.pair_widgets = (self.reference_label, self.reference_box, self.measurement_label,
                             self.measurement_box, self.delay_key, self.delay_label)
        box.addLayout(pair)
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
        self._view_changed()

    # --- the controls --------------------------------------------------------------------

    def set_model(self, model):
        """A new map: the channels' names (what DVS receives on each)."""
        self.model = model
        self._fill_channels()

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

    def view(self):
        return self.view_box.currentData()

    def _view_changed(self):
        """Show the controls the view uses."""
        view = self.view()
        transfer = view == "transfer"
        for widget in self.pair_widgets:
            widget.setVisible(transfer)
        self.channel_key.setVisible(not transfer)
        self.layout_box.setVisible(view in ("spectrum", "level"))
        self.display_box.setVisible(view in ("spectrum", "transfer"))
        self._arrange()

    def pair(self):
        return self.reference_box.currentData(), self.measurement_box.currentData()

    def _pair_chosen(self):
        self._arrange()

    def _find_delay(self):
        analyzer = self.capture.analyzer if self.capture.running() else None
        if analyzer is not None:
            analyzer.find_delay()
        self.delay_label.setText("Delay: finding")

    def _fill_channels(self):
        self.channel_menu.clear()
        names = rta.channel_names(self.model, self.count())
        for combo, default in ((self.reference_box, 0), (self.measurement_box, 1)):
            chosen = combo.currentData()
            combo.clear()
            for index, name in enumerate(names):
                combo.addItem(name, index)
            at = combo.findData(default if chosen is None else chosen)
            combo.setCurrentIndex(max(0, at))
        for index in range(len(names)):
            action = QAction(names[index], self.channel_menu)
            action.setCheckable(True)
            action.setChecked(index in self.chosen)
            action.toggled.connect(lambda on, i=index: self._choose(i, on))
            self.channel_menu.addAction(action)
        self.channel_key.setText("Channels (%d)" % len(self.chosen))

    def _choose(self, index, on):
        if on and index not in self.chosen:
            self.chosen.append(index)
        elif not on and index in self.chosen:
            self.chosen.remove(index)
        self.chosen.sort()
        self._arrange()

    def _arrange(self):
        """A graph for all the channels chosen (Overlaid), or one for each (Side by Side; the
        spectrograph: always); Magnitude and Coherence: one graph for the pair."""
        for graph in self.graphs:
            self.graphs_box.removeWidget(graph)
            graph.hide()  # (at once: deleteLater waits for the event loop)
            graph.deleteLater()
        names = rta.channel_names(self.model, self.count())
        c = theme.shared_colors()
        channels = [(i, names[i] if i < len(names) else str(i + 1),
                     bar_color(c) if n == 0 else QColor(OVERLAY[n % len(OVERLAY)]))
                    for n, i in enumerate(self.chosen)]
        view = self.view()
        side = (self.layout_box.currentData() == "side" or view == "spectrograph") and \
            len(channels) > 1
        groups = [[ch] for ch in channels] if side else [channels]
        if view == "transfer":
            ref, meas = self.pair()
            name = (lambda i: names[i] if i is not None and i < len(names) else "")
            groups = [[(meas, "%s against %s" % (name(meas), name(ref)), bar_color(c))]]
            side = False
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
            graph.view = view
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
        view = self.view()
        analyzer = self.capture.analyzer if self.capture.running() else None
        if analyzer is not None:
            analyzer.set_pair(*(self.pair() if view == "transfer" else (None, None)))
            if view == "transfer":
                delay = analyzer.delay_ms()
                self.delay_label.setText("Delay: finding" if delay is None else
                                         "Delay: %.2f ms" % delay)
        now = time.monotonic()
        for graph in self.graphs:
            graph.display = display
            graph.view = view
            if view == "spectrograph":
                index = graph.channels[0][0] if graph.channels else 0
                graph.rows = [rows[index] for _t, rows in analyzer.spectra
                              if index < len(rows)] if analyzer is not None else None
                graph.row_count = analyzer.spectra.maxlen if analyzer is not None else 1
                graph.update()
            elif view == "level":
                graph.history = {}
                if analyzer is not None:
                    for index, _name, _color in graph.channels:
                        graph.history[index] = [(now - t, levels[index]) for t, levels
                                                in analyzer.level_history
                                                if index < len(levels)]
                graph.update()
            elif view == "transfer":
                graph.transfer = analyzer.transfer(display) if analyzer is not None else None
                graph.update()
            else:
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
