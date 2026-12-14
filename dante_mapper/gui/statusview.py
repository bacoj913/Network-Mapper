"""Status window parts, for any device: a grid of states (a row for each check, a column for
each channel; a problem filled in its color) and the device's events from the Log. Powersoft
amplifiers use them first (powersoftview: the Status window, with gain reduction)."""

import time

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QFont, QFontMetrics, QPainter
from PySide6.QtWidgets import (QAbstractItemView, QFrame, QHBoxLayout, QLabel, QScrollArea,
                               QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from .. import unica, units
from . import console, theme

EVENTS = None  # (device id) -> its Log entries, oldest first: set by the window
EVENT_ROWS = 200  # the newest events shown

# A Powersoft output's alarms: (row key, row name, severity, the cell's text when on).
POWERSOFT_ALARMS = (("protection", "Protection", "error", "On"),
                    ("unrecoverable", "Unrecoverable", "error", "On"),
                    ("thermal", "Thermal Limiter", "warning", "On"),
                    ("load_alarm", "Load Alarm", "warning", "Alarm"),
                    ("pilot_tone_voltage", "Pilot Tone Voltage", "warning", "Out"),
                    ("load_monitor", "Load Monitor", "warning", "Out"),
                    ("load_detect", "Load Detect", "warning", "Out"))
RANGE_KEYS = {text: key for key, text in unica.OUTPUT_RANGE}


def powersoft_alarms(health, count=None):
    """(rows, columns, cells) for a StatusGrid from a Powersoft amplifier's health
    (unica.parse_slows): each output's alarms; `count`: its outputs (None: all sent)."""
    outputs = (health or {}).get("outputs") or []
    outputs = outputs[:count] if count else outputs
    rows = [(key, name) for key, name, _, _ in POWERSOFT_ALARMS]
    cells = {}
    for n, o in enumerate(outputs):
        out_of_range = {RANGE_KEYS.get(text) for text in o.get("range") or []}
        for key, _, severity, text in POWERSOFT_ALARMS:
            on = key in out_of_range if key in RANGE_KEYS.values() else o.get(key)
            cells[(key, n)] = (text, severity) if on else ("OK", None)
    return rows, ["Out %d" % (n + 1) for n in range(len(outputs))], cells


def with_loads(alarms, reading, count=None):
    """The alarms grid (powersoft_alarms) with each output's load under it: the nominal
    impedance read (amber when out of its limits) and the limits set. Not recorded in the
    history (a reading, not a state)."""
    rows, columns, cells = alarms
    info = reading or {}
    loads = ((info.get("health") or {}).get("loads") or [])[:len(columns)]
    checks = ((info.get("speakers") or {}).get("checks") or [])[:len(columns)]
    if not loads and not any((c.get("nominal") or {}).get("on") for c in checks):
        return alarms
    cells = dict(cells)
    for n, load in enumerate(loads):  # (the rows stay when no output's impedance is valid:
        # "—", the amp sends no reading, as with nothing connected)
        cells[("load", n)] = ("—", None) if load.get("ohms") is None else (
            "%g Ω" % round(load["ohms"], 1),
            None if load.get("in_range", True) else "warning")
    for n, check in enumerate(checks):
        c = check.get("nominal") or {}
        if c.get("on") and c.get("low") is not None and c.get("high") is not None:
            cells[("load_limits", n)] = ("%g–%g Ω" % (c["low"], c["high"]), None)
    return rows + [("load", "Load"), ("load_limits", "Load Limits")], columns, cells


def with_power(device, reading):
    """The amp's grid (powersoft_device) with its mains readings and processor under it (not
    recorded in the history: readings)."""
    rows, columns, cells = device
    health = (reading or {}).get("health") or {}
    extra = []
    power = health.get("power") or {}
    for key, label, unit, digits in (("volts", "Mains Voltage", "V", 1),
                                     ("amps", "Mains Current", "A", 2),
                                     ("watts_peak", "Peak Power", "W", 0)):
        if power.get(key) is not None:
            extra.append((label, "%g %s" % (round(power[key], digits), unit)))
    meters = (reading or {}).get("meters") or {}
    for key, label in (("dsp_load", "DSP Load"), ("dsp_peak", "DSP Peak")):
        if meters.get(key) is not None:
            extra.append((label, "%d %%" % meters[key]))
    system = health.get("system") or {}
    for key, label in (("cpu", "CPU"), ("memory", "Memory"), ("disk", "Disk")):
        if system.get(key) is not None:
            extra.append((label, "%d %%" % system[key]))
    if not extra or not columns:
        return device
    cells = dict(cells)
    for n, (label, text) in enumerate(extra):
        cells[("extra_%d" % n, 0)] = (text, None)
    return rows + [("extra_%d" % n, label) for n, (label, _) in enumerate(extra)], columns, \
        cells


DEVICE_ROWS = (("temperature", "Temperature"), ("fan", "Fan"), ("mains", "Mains"),
               ("psu", "Power Supply"), ("hw_fault", "Hardware Fault"), ("standby", "Standby"))


def powersoft_device(health):
    """(rows, columns, cells) for a StatusGrid: the amplifier's own status (ext_state):
    temperature, fan, mains, power supply, hardware fault and standby, then any status field
    the API sends that is not listed (unica.parse_slows "unread"), each in one column."""
    if not health:
        return list(DEVICE_ROWS), [], {}
    cells = {}
    # (the hottest sensor, as on the Monitoring tile, and which it is, in the amp's warning
    # color; its state word when no sensor is read)
    sensors = temp_sensors(health)
    severity = "error" if health.get("high") else "warning" if health.get("moderate") else None
    if sensors:
        name, hottest = max(sensors, key=lambda sensor: sensor[1])
        text = "%s · %s" % (units.temp(hottest), name)
    else:
        text = {"error": "High", "warning": "Warm"}.get(severity, "OK")
    cells[("temperature", 0)] = (text, severity)
    fan = health.get("fan") or 0
    cells[("fan", 0)] = (unica.FANS_SHORT.get(fan, "Fault"), "error") if fan else ("OK", None)
    mains = health.get("mains") or 0
    state = unica.mains_state(mains)
    cells[("mains", 0)] = (unica.MAINS_SHORT.get(mains, "Fault"), state[0]) if state else \
        ("OK", None)
    psu = health.get("psu") or 0
    cells[("psu", 0)] = ("Limiter", "warning") if psu == 1 else \
        ("Fault %d" % psu, "error") if psu else ("OK", None)
    cells[("hw_fault", 0)] = ("Fault", "error") if health.get("hw_fault") else ("OK", None)
    standby = health.get("standby")
    if standby is not None:
        cells[("standby", 0)] = ("On" if standby else "Off", None)
    rows = list(DEVICE_ROWS)
    for n, (field, value) in enumerate(health.get("unread") or []):
        key = "unread_%d" % n
        rows.append((key, field.replace("_", " ").capitalize()))
        cells[(key, 0)] = ("%s" % value, "warning")
    return rows, ["Amp"], cells


def temp_sensors(health):
    """[(name, °C)] of each temperature sensor read: the amp modules' sides A and B, then the
    power supply."""
    sensors = [("Module %d %s" % (n // 2 + 1, "AB"[n % 2]), t)
               for n, t in enumerate((health or {}).get("temps") or [])
               if isinstance(t, (int, float))]
    if isinstance((health or {}).get("psu_temp"), (int, float)):
        sensors.append(("Power Supply", health["psu_temp"]))
    return sensors


def powersoft_temps(health):
    """(rows, columns, cells) of every temperature sensor, for the Temperature row's timeline
    (one row, "temps"; a column each): the hottest, in the amp's warning color, then the amp
    modules' sides A and B and the power supply."""
    if not health:
        return [("temps", "Temperature")], [], {}
    sensors = temp_sensors(health)
    if not sensors:
        return [("temps", "Temperature")], [], {}
    # (°C as numbers, for the graph: shown in the user's units there)
    severity = powersoft_device(health)[2][("temperature", 0)][1]
    cells = {("temps", 0): ("%g" % max(t for _, t in sensors), severity)}
    for n, (_, value) in enumerate(sensors, 1):
        cells[("temps", n)] = ("%g" % value, None)
    return [("temps", "Temperature")], ["Hottest"] + [name for name, _ in sensors], cells


INPUT_ROWS = (("rank", "Priority In Use"), ("source", "Source In Use"), ("slot", "Slot In Use"),
              ("backup", "Backup Strategy"), ("default_priority", "Default Priority"),
              ("manual", "Manual"), ("secondary_manual", "Secondary Manual"),
              ("trigger", "Backup On"), ("pilot_tone", "Pilot Tone"),
              ("slot_pilot", "Pilot Tone by Source"))


def powersoft_inputs(reading, count):
    """(rows, columns, cells) for a StatusGrid: each input's priority and source in use now
    (a backup in amber), then its switching settings as the amplifier sends them (Manual,
    Secondary Manual and Default Priority: the API gives only their ranges), what sends it to
    a backup (Backup On), and its pilot tone on each source (● detected, ○ not)."""
    inputs = [i for i in (reading or {}).get("inputs") or [] if i["index"] <= count]
    used = {s["index"]: s for s in unica.input_sources(reading or {}, {}, routed_only=False)}
    selected = ((reading or {}).get("meters") or {}).get("selected") or []
    cells = {}
    for k, i in enumerate(inputs):
        now = used.get(i["index"]) or {}
        rank = now.get("rank")
        cells[("rank", k)] = ("P%d" % rank, "warning" if rank > 1 else None) if rank else None
        cells[("source", k)] = (now["source"], None) if now.get("source") else None
        slot = selected[i["index"] - 1] if i["index"] - 1 < len(selected) else None
        cells[("slot", k)] = ("Src %d" % (slot + 1), None) if isinstance(slot, int) else None
        backup = i.get("backup")
        cells[("backup", k)] = None if backup is None else ("On" if backup else "Off", None)
        for key in ("default_priority", "manual", "secondary_manual"):
            value = i.get(key)
            cells[(key, k)] = None if value is None else ("%s" % value, None)
        # What sends it to its next priority: no signal (under -60 dBu, or under its custom
        # threshold for each source), or its pilot tone out of its limits.
        thresholds = [t for t in i.get("thresholds") or [] if t is not None]
        trigger = "Threshold %s dBu" % "/".join("%g" % t for t in i["thresholds"]
                                                if t is not None) \
            if i.get("threshold_on") and thresholds else \
            "Signal under −60 dBu" if i.get("threshold_on") is not None else None
        if i.get("pilot_on"):
            trigger = "%s, pilot tone%s" % (trigger or "Signal", " %g Hz" % i["pilot_freq"]
                                            if isinstance(i.get("pilot_freq"), (int, float))
                                            else "")
        cells[("trigger", k)] = (trigger, None) if trigger else None
        tones = ((reading or {}).get("health") or {}).get("inputs") or []
        n = i["index"] - 1
        by_slot = ((reading or {}).get("health") or {}).get("slot_pilot") or []
        flags = by_slot[n] if n < len(by_slot) else []
        cells[("slot_pilot", k)] = ("".join("●" if f else "○" for f in flags if f is not None),
                                    None) \
            if any(f is not None for f in flags) else None
        cells[("pilot_tone", k)] = (("Detected" if tones[n]["pilot_tone"] else "None", None)
                                    if n < len(tones) else None)
    return (list(INPUT_ROWS), ["In %d" % i["index"] for i in inputs],
            {key: cell for key, cell in cells.items() if cell is not None})


class StatusGrid(QWidget):
    """A row for each check, a column for each channel: "OK" in gray, a problem filled in its
    severity's color, "·" when not read. Click a cell: opened(row key, column index), for
    its history."""

    CELL_W, CELL_H, LABEL_W, HEAD_H = 52, 20, 120, 20
    opened = Signal(str, int)

    def __init__(self):
        super().__init__()
        self.setProperty("screen", True)  # (Console, CRT, Plasma: the glass over its grid)
        self.setMouseTracking(True)
        self.rows, self.columns, self.cells = [], [], {}

    def cell_at(self, x, y):
        """(row key, column index) under a point, or None."""
        r, k = int((y - self.HEAD_H) // self.CELL_H), int((x - self.LABEL_W) // self.CELL_W)
        if y < self.HEAD_H or x < self.LABEL_W or not (0 <= r < len(self.rows)) or \
                not (0 <= k < len(self.columns)):
            return None
        return self.rows[r][0], k

    def mouseMoveEvent(self, event):
        hit = self.cell_at(event.position().x(), event.position().y())
        self.setCursor(Qt.PointingHandCursor if hit else Qt.ArrowCursor)

    def mousePressEvent(self, event):
        hit = self.cell_at(event.position().x(), event.position().y())
        if hit and event.button() == Qt.LeftButton:
            self.opened.emit(*hit)
            event.accept()
            return
        super().mousePressEvent(event)

    def set_cells(self, rows, columns, cells):
        """`rows`: [(key, name)]; `columns`: [name]; `cells`: {(key, column index): (text,
        severity or None)}."""
        if (rows, columns, cells) != (self.rows, self.columns, self.cells):
            if (rows, columns) != (self.rows, self.columns):
                self.rows, self.columns = list(rows), list(columns)
                self.updateGeometry()
            self.cells = dict(cells)
            # (the columns as wide as the widest text, "164 °F · Module 2 A"; never narrower
            # again, so the grid does not jump as the values change)
            font = QFont(self.font())
            font.setPixelSize(11)
            metrics = QFontMetrics(font)
            widest = max([metrics.horizontalAdvance(text or "") for text, _ in
                          self.cells.values()] +
                         [metrics.horizontalAdvance(name) for name in self.columns] + [0])
            if widest + 12 > self.CELL_W:
                self.CELL_W = widest + 12
                self.updateGeometry()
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
        if not self.rows or not self.columns:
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
                    text, severity = self.cells.get((key, k)) or (None, None)
                    if text is None:
                        p.setPen(c["faint"])
                        p.drawText(cell, Qt.AlignCenter, "·")
                    elif severity:
                        p.fillRect(cell.adjusted(2, 2, -2, -2), c[severity])
                        p.setPen(c["accent_text"])
                        p.drawText(cell, Qt.AlignCenter, text)
                    else:
                        p.setPen(c["muted"])
                        p.drawText(cell, Qt.AlignCenter, text)


class EventList(QTreeWidget):
    """A device's events from the Log, newest first: time and event."""

    def __init__(self):
        super().__init__()
        self.setHeaderLabels(["Time", "Event"])
        self.setRootIsDecorated(False)
        self.setHeaderHidden(True)  # (a time and its event: plain without a header)
        self.setSelectionMode(QAbstractItemView.NoSelection)
        self.setMinimumHeight(140)
        self.shown = None

    def show_events(self, source, name=""):
        """The Log entries about the device with map id `source` (its name left out of
        each)."""
        entries = EVENTS(source) if EVENTS is not None and source else []
        entries = list(entries or [])[-EVENT_ROWS:]
        key = [(e.get("time"), e.get("text")) for e in entries]
        if key == self.shown:
            return
        self.shown = key
        self.clear()
        c = theme.colors(theme.is_dark())
        for e in reversed(entries):
            text = e.get("text") or ""
            if name and text.startswith(name + ": "):
                text = text[len(name) + 2:]
            item = QTreeWidgetItem([time.strftime("%H:%M:%S", time.localtime(e["time"])),
                                    text])
            item.setToolTip(0, time.strftime("%Y-%m-%d %H:%M:%S",
                                             time.localtime(e["time"])))
            if e.get("severity") in ("error", "warning"):
                item.setForeground(1, c[e["severity"]])
            self.addTopLevelItem(item)
        self.resizeColumnToContents(0)


def section(title, widget, note=None):
    """A Status window section: its heading, then `widget` (and `note` under it)."""
    box = QWidget()
    lay = QVBoxLayout(box)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(2)
    heading = QLabel(title)
    heading.setStyleSheet("font-weight: 600;")
    lay.addWidget(heading)
    lay.addWidget(widget)
    if note is not None:
        lay.addWidget(note)
    lay.addStretch(1)
    return box


class SectionFlow(QWidget):
    """Sections side by side while they fit the width, else on the next row; the last one
    (`fill`, the events) under them all, taking the height left."""

    GAP = 18

    def __init__(self, sections, fill=None):
        super().__init__()
        self.sections, self.fill = list(sections), fill
        self.rows = None
        self.outer = QVBoxLayout(self)
        self.outer.setContentsMargins(10, 6, 10, 10)
        self.outer.setSpacing(10)
        self._arrange()

    def _rows(self, width):
        rows, row, used = [], [], 0
        for s in self.sections:
            w = s.sizeHint().width()
            if row and used + self.GAP + w > width:
                rows.append(row)
                row, used = [], 0
            used += (self.GAP if row else 0) + w
            row.append(s)
        return rows + ([row] if row else [])

    def _arrange(self, width=None):
        margins = self.outer.contentsMargins()
        width = self.width() if width is None else width
        rows = self._rows(max(1, width - margins.left() - margins.right()))
        if rows == self.rows:
            return
        self.rows = rows
        while self.outer.count():  # (the rows' layouts only: the sections are kept)
            item = self.outer.takeAt(0)
            if item.layout() is not None:
                while item.layout().count():
                    item.layout().takeAt(0)
                item.layout().deleteLater()
        for row in rows:
            line = QHBoxLayout()
            line.setSpacing(self.GAP)
            for s in row:
                line.addWidget(s, 0, Qt.AlignTop)
            line.addStretch(1)
            self.outer.addLayout(line)
        if self.fill is not None:
            self.outer.addWidget(self.fill, 1)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not isinstance(self.parent(), QWidget) or \
                not isinstance(self.parent().parent(), FlowScroll):
            self._arrange()

    def ideal_size(self, width):
        """The size that shows every section at `width` (the window's size when opened)."""
        rows = self._rows(width)
        height = sum(max(s.sizeHint().height() for s in row) for row in rows)
        height += self.outer.spacing() * len(rows) + 16 + (
            self.fill.minimumHeight() if self.fill is not None else 0)
        return QSize(width + 20, height)


class FlowScroll(QScrollArea):
    """A SectionFlow in a window of any size: rearranged for the window's width, scrolled
    only when even one section a row does not fit."""

    def __init__(self, flow):
        super().__init__()
        self.flow = flow
        self.setWidget(flow)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.NoFrame)

    def resizeEvent(self, event):
        self.flow._arrange(self.viewport().width())
        super().resizeEvent(event)
