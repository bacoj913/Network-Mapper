"""The Live Impedance window: a Powersoft output's impedance over frequency, as the amp
measures it from the program signal (unica.read_live_impedance), with Read, Reset and
Export CSV."""

import math
import threading

from PySide6.QtCore import QObject, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QApplication, QCheckBox, QHBoxLayout, QLabel, QPushButton,
                               QSizePolicy, QVBoxLayout, QWidget)

from .. import unica
from . import theme
from .widgets import Segmented

LOW_HZ, HIGH_HZ = 20.0, 20000.0  # the frequency axis
DECADES = (20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000)  # its marks
PHASE = 90.0  # the phase axis: -90° to +90°
AUTO_MS = 5000  # Read every 5 s
NOTE = ("The amplifier measures the load from the program signal. Reset starts the "
        "measurement again.")
OPEN = []  # the windows open (kept from being collected)
LOGIN = [lambda ip: ("powersoft", "powersoft")]  # (the window sets the amps' login)


def open_for(ip, name, outputs, output=0, nominal=None, parent=None):
    """Open (or bring forward) an amplifier's Live Impedance window on one output, and read
    it."""
    for window in list(OPEN):
        try:
            if window.ip == ip:
                window.outputs.buttons[output].click()
                window.raise_()
                window.activateWindow()
                window.read()
                return window
        except (RuntimeError, IndexError):
            continue
    window = ImpedanceWindow(ip, name, max(1, outputs), LOGIN[0](ip), nominal, parent)
    window.outputs.buttons[min(output, max(1, outputs) - 1)].click()
    window.show()
    window.read()
    return window


def hz_text(hz):
    """20, 409, 1.2k, 20k: a frequency's text (marks and readouts)."""
    return "%.3gk" % (hz / 1000.0) if hz >= 1000 else "%d" % round(hz)


def ohm_scale(points, nominal=None):
    """The magnitude axis (top, step) in ohms: the points' largest value (and the nominal
    load) with room above it, in steps of 1, 2, 5 or 10 Ω."""
    most = max([p[1] for p in points if p[1] is not None] + [nominal or 0, 4.0])
    for step in (1, 2, 5, 10, 20, 50):
        if most * 1.15 <= step * 8:
            return step * math.ceil(most * 1.15 / step), step
    return 50 * math.ceil(most * 1.15 / 50), 50


def summary(points, nominal=None):
    """The readout: the lowest impedance and where it is, against the nominal load."""
    read = [p for p in points if p[1] is not None]
    if not read:
        return ""
    hz, ohms = min(((p[0], p[1]) for p in read), key=lambda v: v[1])
    text = "Lowest %.1f Ω at %s Hz" % (ohms, hz_text(hz))
    if nominal:
        text = "Nominal %g Ω · " % nominal + text
    return text


class ImpedanceGraph(QWidget):
    """Impedance (Ω, solid) and phase (°, dashed) over a log frequency axis; the nominal
    load as a dotted line. on_hover(point or None): the point under the cursor."""

    LEFT, RIGHT, TOP, BOTTOM = 48, 40, 8, 20

    def __init__(self):
        super().__init__()
        self.setMinimumSize(480, 220)
        self.setProperty("screen", True)  # (Console, CRT, Plasma: a screen with its glass)
        self.setMouseTracking(True)
        self.points = []  # [(Hz, Ω, phase °, variance)]
        self.nominal = None
        self.hover = None
        self.on_hover = None

    def area(self):
        return QRectF(self.LEFT, self.TOP, self.width() - self.LEFT - self.RIGHT,
                      self.height() - self.TOP - self.BOTTOM)

    screen_rect = area  # (the glass over the plot only)

    def x_of(self, hz):
        area = self.area()
        span = math.log10(HIGH_HZ / LOW_HZ)
        return area.left() + area.width() * math.log10(max(LOW_HZ, min(HIGH_HZ, hz)) /
                                                       LOW_HZ) / span

    def nearest(self, x):
        """The point nearest the cursor's x, or None."""
        if not self.points:
            return None
        return min(self.points, key=lambda p: abs(self.x_of(p[0]) - x))

    def mouseMoveEvent(self, event):
        x = event.position().x()
        area = self.area()
        self.hover = x if area.left() <= x <= area.right() else None
        if self.on_hover is not None:
            self.on_hover(self.nearest(x) if self.hover is not None else None)
        self.update()

    def leaveEvent(self, _):
        self.hover = None
        if self.on_hover is not None:
            self.on_hover(None)
        self.update()

    def paintEvent(self, _):
        c = theme.colors(theme.is_dark())
        area = self.area()
        top, step = ohm_scale(self.points, self.nominal)
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            font = QFont(self.font())
            font.setPixelSize(10)
            p.setFont(font)
            p.fillRect(area, c["base"])

            def y_ohm(ohms):
                return area.bottom() - area.height() * min(1.0, max(0.0, ohms / top))

            def y_phase(deg):
                return area.center().y() - area.height() / 2 * max(-1.0, min(1.0, deg / PHASE))
            # Ω lines and labels (left), phase labels (right), frequency marks (bottom).
            n_lines = int(round(top / step))
            for n in range(n_lines + 1):
                y = y_ohm(n * step)
                p.setPen(QPen(c["faint"], 1, Qt.DotLine))
                p.drawLine(QPointF(area.left(), y), QPointF(area.right(), y))
                if n % max(1, int(math.ceil(14 / max(1.0, area.height() / n_lines)))) == 0:
                    p.setPen(c["muted"])
                    p.drawText(QRectF(12, y - 7, self.LEFT - 16, 14),
                               Qt.AlignRight | Qt.AlignVCenter, "%g" % (n * step))
            for deg in (-90, -45, 0, 45, 90):
                y = y_phase(deg)
                p.setPen(c["muted"])
                p.drawText(QRectF(area.right() + 4, y - 7, self.RIGHT - 6, 14),
                           Qt.AlignLeft | Qt.AlignVCenter, "%d°" % deg)
            for hz in DECADES:
                x = self.x_of(hz)
                p.setPen(QPen(c["faint"], 1, Qt.DotLine))
                p.drawLine(QPointF(x, area.top()), QPointF(x, area.bottom()))
                p.setPen(c["muted"])
                box = QRectF(x - 20, area.bottom() + 2, 40, self.BOTTOM - 2)
                if hz == DECADES[0]:
                    box.moveLeft(x)
                elif hz == DECADES[-1]:
                    box.moveRight(x)
                p.drawText(box, Qt.AlignVCenter | (Qt.AlignLeft if hz == DECADES[0] else
                                                   Qt.AlignRight if hz == DECADES[-1] else
                                                   Qt.AlignHCenter),
                           hz_text(hz) + (" Hz" if hz == DECADES[-1] else ""))
            p.save()
            p.translate(1, area.center().y())
            p.rotate(-90)
            p.drawText(QRectF(-area.height() / 2, 0, area.height(), 12), Qt.AlignCenter, "Ω")
            p.restore()
            if not self.points:
                p.drawText(area, Qt.AlignCenter, "No reading yet: Read")
                return
            p.setClipRect(area)
            if self.nominal:
                p.setPen(QPen(c["warning"], 1, Qt.DashLine))
                y = y_ohm(self.nominal)
                p.drawLine(QPointF(area.left(), y), QPointF(area.right(), y))
                p.drawText(QRectF(area.right() - 124, y - 14, 120, 12), Qt.AlignRight,
                           "Nominal %g Ω" % self.nominal)
            for column, y_of, color, style, width in (
                    (2, y_phase, c["muted"], Qt.DashLine, 1.2),
                    (1, y_ohm, c["accent"], Qt.SolidLine, 2.0)):
                line = None
                for point in self.points:
                    if point[column] is None:
                        continue
                    xy = QPointF(self.x_of(point[0]), y_of(point[column]))
                    if line is None:
                        line = QPainterPath(xy)
                    else:
                        line.lineTo(xy)
                if line is not None:
                    p.setPen(QPen(color, width, style))
                    p.drawPath(line)
            if self.hover is not None:
                point = self.nearest(self.hover)
                x = self.x_of(point[0])
                p.setPen(QPen(c["muted"], 1))
                p.drawLine(QPointF(x, area.top()), QPointF(x, area.bottom()))
                if point[1] is not None:
                    p.setBrush(c["accent"])
                    p.drawEllipse(QPointF(x, y_ohm(point[1])), 3, 3)


class _Bridge(QObject):
    done = Signal(int, object, str)  # (output, the reading or None, the error text)


class ImpedanceWindow(QWidget):
    """One amplifier's Live Impedance: an output chosen, read now or every 5 s, reset."""

    def __init__(self, ip, name, outputs, login=("powersoft", "powersoft"), nominal=None,
                 parent=None, read=None, reset=None):
        """`nominal`: {output (0-based): Ω}; `read` and `reset`: stand-ins for the amp's
        (tests and previews)."""
        super().__init__(None, Qt.Window)
        self.came_from = parent.window() if parent is not None else \
            QApplication.activeWindow()
        self.setWindowTitle("Live Impedance — %s" % name)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setAttribute(Qt.WA_QuitOnClose, False)
        OPEN.append(self)
        self.destroyed.connect(lambda *_: OPEN.remove(self) if self in OPEN else None)
        self.ip, self.name, self.login = ip, name, login
        self.nominal = nominal or {}
        self._read = read or (lambda n: unica.read_live_impedance(ip, n, *login))
        self._reset = reset or (lambda n: unica.reset_live_impedance(ip, n, *login))
        self.readings = {}  # {output: [(Hz, Ω, phase, variance)]}
        self.busy = False
        self.bridge = _Bridge()
        self.bridge.done.connect(self._done)
        lay = QVBoxLayout(self)
        row = QHBoxLayout()
        self.outputs = Segmented([("Out %d" % (n + 1), "Output %d" % (n + 1))
                                  for n in range(outputs)], 0, equal=True)
        self.outputs.changed.connect(self._output)
        row.addWidget(self.outputs)
        self.auto = QCheckBox("Read every 5 s")
        self.auto.toggled.connect(self._auto)
        row.addWidget(self.auto)
        row.addStretch(1)
        for text, tip, slot in (
                ("Read", "Read this output's impedance now", self.read),
                ("Reset", "Start this output's measurement again", self.reset),
                ("Export CSV", "Save this output's reading to a CSV file", self.export_csv)):
            button = QPushButton(text)
            button.setAutoDefault(False)
            button.setToolTip(tip)
            button.clicked.connect(slot)
            row.addWidget(button)
        lay.addLayout(row)
        self.readout = QLabel("")
        self.readout.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        lay.addWidget(self.readout)
        self.graph = ImpedanceGraph()
        self.graph.on_hover = self._hover
        lay.addWidget(self.graph, 1)
        key = QLabel("Solid: impedance (Ω, left) · Dashed: phase (°, right)")
        key.setObjectName("emptyDetail")
        lay.addWidget(key)
        note = QLabel(NOTE)
        note.setObjectName("emptyDetail")
        note.setWordWrap(True)
        lay.addWidget(note)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.read)
        self.resize(680, 380)
        self._output(0)

    def _output(self, index):
        self._out = index
        self.graph.points = self.readings.get(index, [])
        self.graph.nominal = self.nominal.get(index)
        self._show()
        self.graph.update()

    def _show(self, text=None):
        self.readout.setText(text if text is not None else
                             summary(self.graph.points, self.graph.nominal) or
                             "Out %d: not read yet" % (self._out + 1))

    def _hover(self, point):
        if point is None:
            self._show()
            return
        hz, ohms, phase, _ = point
        self._show("%s Hz · %s · %s" % (
            hz_text(hz), "—" if ohms is None else "%.1f Ω" % ohms,
            "—" if phase is None else "%+.0f°" % phase))

    def _auto(self, on):
        if on:
            self.timer.start(AUTO_MS)
            self.read()
        else:
            self.timer.stop()

    def _run(self, output, work):
        if self.busy:
            return
        self.busy = True
        self._show("Out %d: reading…" % (output + 1))

        def job():
            try:
                self.bridge.done.emit(output, work(output), "")
            except Exception as err:  # (shown in the readout)
                self.bridge.done.emit(output, None, str(err))
        threading.Thread(target=job, daemon=True).start()

    def read(self):
        """Read the shown output's impedance (in a thread)."""
        self._run(self._out, self._read)

    def reset(self):
        """Start the shown output's measurement again, then read it."""
        def work(n):
            self._reset(n)
            return self._read(n)
        self._run(self._out, work)

    def _done(self, output, reading, error):
        self.busy = False
        if reading is not None:
            self.readings[output] = reading.get("points") or []
        if output == self._out:
            self.graph.points = self.readings.get(output, [])
            self.graph.update()
            self._show("Out %d: %s" % (output + 1, error) if error else None)

    def csv_rows(self):
        return (["Frequency (Hz)", "Impedance (Ω)", "Phase (°)", "Variance"],
                self.readings.get(self._out, []))

    def write_csv(self, path):
        import csv
        header, rows = self.csv_rows()
        with open(path, "w", newline="", encoding="utf-8") as f:
            out = csv.writer(f)
            out.writerow(header)
            for row in rows:
                out.writerow(["" if v is None else "%g" % v for v in row])
        return len(rows)

    def export_csv(self):
        import os
        from PySide6.QtWidgets import QFileDialog
        name = "%s Out %d Live Impedance" % (self.name, self._out + 1)
        name = "".join(ch if ch.isalnum() or ch in " -_" else "-" for ch in name).strip()
        path, _ = QFileDialog.getSaveFileName(
            self, "Export CSV", os.path.join(os.path.expanduser("~/Desktop"), name + ".csv"),
            "CSV files (*.csv)")
        if path:
            self.write_csv(path)

    def closeEvent(self, event):
        self.timer.stop()
        super().closeEvent(event)
        back = self.came_from
        try:
            if back is not None and back.isVisible():
                back.raise_()
                back.activateWindow()
        except RuntimeError:
            pass
