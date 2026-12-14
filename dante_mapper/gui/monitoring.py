"""Monitoring: the whole network at a glance, by device type. Each device's own pages stay in
Config; a click on a device here opens its Controls page there.

Tabs:

    Amplifiers  each amplifier as a tile with a title bar like the map's switches (its cable
                tape as a diagonal split or down the left edge: Settings → PA View →
                Monitoring Tape), its input and output meters, its state and temperature.
                Laid out as the PA is seen from FOH: stage right on the left, stage left on
                the right, the first zone (A) nearest the center and the others outward;
                zones that are not arrays (subs, fills, delays) in a second row under their
                side, the subs nearest the center. The zones and sides come from the company
                profile's naming convention.
    Wireless    every receiver as a tile: each channel's RF, audio, battery and time
                left.
    Intercom    every intercom system: its state and problems.
    Dante       every Dante device: status, clock, latency, flows, port errors and
                late packets.
    Switches    every switch: ports up, errors, CPU, busiest link and its worst
                problem.

Amplifiers and receivers are read live only while their tab is shown."""

import math
import re
import time

from PySide6.QtCore import (QEvent, QObject, QPointF, QRect, QRectF, QSize, QSizeF, Qt,
                            QTimer, Signal)
from PySide6.QtGui import (QBrush, QColor, QFont, QFontMetrics, QLinearGradient, QPainter,
                           QPainterPath, QPen, QPixmap, QPolygonF, QRegion, QStandardItem,
                           QStandardItemModel)
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QFrame, QGraphicsItem,
                               QGraphicsProxyWidget, QGraphicsScene, QGraphicsView,
                               QGridLayout, QHBoxLayout, QLabel, QMenu, QPushButton, QSizePolicy,
                               QSpacerItem, QStackedWidget, QTableView, QToolButton,
                               QToolTip, QVBoxLayout, QWidget)

from .. import (colorcode, comms, lacoustics, layout as L, statehistory, unica, units,
                wireless, yamaharcp)
from . import channelnames, console, glensoundview, powersoftview, switches, tablefit, theme
from . import statusview
from .glensoundview import LIGHT_H, Meter
from .widgets import (Blinker, EmptyState, NewDevices, PageBar, Segmented, accept_pinch,
                      empty_model, pinch)
from .wirelessview import RF_FLOOR, RF_TOP, RfMeter

TABS = ("Amplifiers", "Wireless", "Intercom", "Dante", "Switches", "RTA")
NOTES = {  # the hint under each tab (hidden a few seconds after the page is shown)
    "Amplifiers": "Click a device to open its Controls page in Config",
    "Wireless": "Click a device to open its Controls page in Config",
    "Intercom": "Double-click a device to open its page in Config",
    "Dante": "Double-click a device to open its page in Config",
    "Switches": "Click a port to show it in Details. Double-click a title bar to open Config",
    "RTA": "The spectrum of the channels Dante Virtual Soundcard receives on this computer"}
TAPE_STYLES = (("split", "Split (Diagonal)"), ("edge", "Edge"))
HEAD = 34  # an amplifier tile's title bar
HEAD_ONE = 20  # (with Condense: one row, the name then its address and tape)
TILE_W, TILE_H = 212, 148
# Split tape: where the first color ends and the last begins, along the slant (0 to 1; about
# 0.96 is the bar's far corner).
SPLIT, SPLIT_END = 0.64, 0.9
GAP = 10  # between switch tiles
EDGE = 12  # the zoom buttons from the page's top right corner (as on the map)
METER_H = 58
SIDE = 8  # px: a tile's margin on each side
GROUP_GAP = SIDE  # px: between a tile's In and Out meters, as at its sides
BAR_W = 11  # px: a channel's meter on a tile (the meters joined as one block)
CENTER_GAP = 40  # px between stage right and stage left
CHANNEL_W = 64  # a receiver channel's column
OTHER_ROW = 8  # amplifiers in a row of the group the naming convention does not read
COLUMN_MAX = 6  # amplifiers in a column before a zone's group takes a second column
SEVERITY = {"error": 3, "warning": 2, "info": 1}
NOTE_SECONDS = 8  # the "Click a device" note, after the page is first shown
NOTE_STYLE = ("QLabel#floatNote { color: %(muted)s; background: %(panel)s;"
              " border: none; border-top: 1px solid %(border)s; padding: 4px 8px; }")
STATUS_MAX = 90  # characters of a table cell before it is cut short (the rest in its tooltip)
FRAME_MS = 33  # live readings are drawn at most this often (30 frames a second)
SETTLE_MS = 300  # a tile resized by a reading: the page fitted again this long after
WIDEST = 3.0  # an amplifier tile widened to fill the page: up to this many times TILE_W


BODY_MARGINS = (14, 10, 14, 10)  # px: the page's margins around its tiles (Flat style)
SCREEN_PAD = 10  # px: the tiles' room from a screen's edges (Console, Plasma and Classic)


def _colors():
    return theme.colors(theme.is_dark())


def _soft():
    """A tile's secondary text (captions, channel numbers, the state line): the text color,
    to read at a small scale."""
    return _colors()["text"]


def _ink(color):
    """White or near-black text, whichever reads better on `color`."""
    white, black = QColor("#ffffff"), QColor("#111111")
    return white if theme.contrast(white, color) >= theme.contrast(black, color) else black


# The resistor color code: the priority badge's color for P0 to P9.
RESISTOR = ("#000000", "#7a4a1e", "#d42020", "#f07800", "#f2d200", "#1f9a3a", "#1f5fd0",
            "#8a3fc0", "#8a8a8a", "#ffffff")


def badge_color(text):
    """The resistor color for a priority badge ("P2": red), or None (no digit at its end)."""
    return QColor(RESISTOR[int(text[-1])]) if text and text[-1].isdigit() else None


def _split_side(start, end, at):
    """The part of the plane past `at` (0 to 1) along the line from `start` to `end`, as a
    path: where a two-color gradient split at `at` shows its second color."""
    dx, dy = end.x() - start.x(), end.y() - start.y()
    mid = QPointF(start.x() + dx * at, start.y() + dy * at)
    big = 4000.0 / max(1.0, (dx * dx + dy * dy) ** 0.5)
    across = QPointF(-dy * big, dx * big)  # (along the split line)
    ahead = QPointF(dx * big, dy * big)
    path = QPainterPath()
    path.addPolygon(QPolygonF([mid + across, mid + across + ahead, mid - across + ahead,
                               mid - across]))
    return path


def _outside(part, rect):
    """`rect` without `part`, as a path."""
    whole = QPainterPath()
    whole.addRect(rect)
    return whole.subtracted(part)


def _worst(problems):
    """(severity, text) of the worst of [(severity, text)], or (None, "")."""
    if not problems:
        return None, ""
    return max(problems, key=lambda p: SEVERITY.get(p[0], 0))


class _Bridge(QObject):
    reading = Signal(object)  # (device id, reading)


def _tile_colors(widget):
    """The fill of the tile a widget is on (Tile.body_colors): an opaque meter's background."""
    tile = getattr(widget, "tile", None)
    if tile is None:
        tile = widget.parentWidget()
        while tile is not None and not isinstance(tile, Tile):
            tile = tile.parentWidget()
        widget.tile = tile  # (looked up once: it is drawn many times a second)
    return tile.body_colors() if tile is not None else [theme.shared_colors()["node_body"]]


class MeterBar:
    """One channel of an amplifier: its meter and its number (or name) under it; its name in
    the tooltip. Drawn by its row (MeterRow), not as widgets of its own: a tile's meters are
    drawn many times a second, and each widget drawn costs more than what it draws."""

    def __init__(self, kind, number, row):
        self.kind, self.number, self.row = kind, number, row
        self.x = 0  # (where it is in its row)
        self.tip = ""
        self.meter = Meter(METER_H)
        self.meter.follows_hold = True  # (Peak: Monitoring's meters only)
        self.meter.setParent(row)
        self.meter.hide()  # (drawn by the row: Meter.host)
        self.meter.host = row
        self.meter.inset = 1  # (no scale beside it: its travel the whole height)
        self.meter.light_room = LIGHT_H + 1  # (its clip light, the top of the meter)
        self.meter.setFixedSize(BAR_W, METER_H + self.meter.light_room)
        self.label = NameTag(number)
        self.label.setParent(row)
        self.label.hide()
        self.label.host = row
        self.meter.clipped.connect(self.label.set_clip)
        self.set_name("")

    def width(self):
        return self.meter.width()

    def toolTip(self):
        return self.tip

    def setToolTip(self, text):
        self.tip = text

    def set_meter_height(self, height):
        if self.meter.height() != height + self.meter.light_room:
            self.meter.setFixedHeight(height + self.meter.light_room)
            self.row.relayout()

    def set_bar_width(self, width):
        if self.meter.width() != width:
            self.meter.setFixedWidth(width)
            self.label.setFixedWidth(width)
            self.row.relayout()

    def set_level(self, db, clip=None, heat=None, rms=None):
        self.meter.set_level(db, heat=heat, clip=clip, rms=rms)

    def set_name(self, name):
        self.setToolTip("%s %d%s" % (self.kind, self.number, " (%s)" % name if name else ""))
        self.label.set_name(name)

    def rects(self):
        """(meter, name) rectangles in its row."""
        mh = self.meter.height()
        return (QRect(self.x, 0, self.meter.width(), mh),
                QRect(self.x, mh + 1, self.label.width(), self.label.height()))

    def delete(self):
        for widget in (self.meter, self.label):
            widget.host = None
            widget.deleteLater()


class MeterRow(QWidget):
    """A group's meters side by side, each with its number or name under it, all drawn in one
    paint (the parts that changed): opaque, on its tile's color."""

    def __init__(self):
        super().__init__()
        self.bars = []
        self.setAttribute(Qt.WA_OpaquePaintEvent)
        self.setMouseTracking(False)

    def relayout(self):
        x = 0
        for bar in self.bars:
            bar.x = x
            x += bar.meter.width()
        height = max([bar.meter.height() + 1 + bar.label.height() for bar in self.bars] or [0])
        if self.size() != QSize(x, height):
            self.setFixedSize(x, height)
        self.update()

    def part_changed(self, part):
        """A meter or name of one of its bars changed: that part drawn again."""
        for bar in self.bars:
            if part is bar.meter:
                self.update(bar.rects()[0])
                return
            if part is bar.label:
                self.update(bar.rects()[1])
                return

    def paintEvent(self, event):
        # (only the parts in the changed area, not every part inside the rectangle around
        # it: one meter moving at each end of a row drew the whole row)
        area = event.region()
        backdrop = _tile_colors(self)
        with QPainter(self) as p:
            for rect in area:
                for color in backdrop:
                    p.fillRect(rect, color)
            for bar in self.bars:
                for rect, part in zip(bar.rects(), (bar.meter, bar.label)):
                    if area.intersects(rect):
                        p.save()
                        p.translate(rect.topLeft())
                        part.paint_on(p)
                        p.restore()

    def _bar_at(self, pos):
        return next((bar for bar in self.bars
                     if bar.x <= pos.x() < bar.x + bar.meter.width()), None)

    def tip_at(self, pos):
        """(the tooltip, its area) at `pos`: the meter's own (a clip to clear), else its
        bar's."""
        bar = self._bar_at(pos)
        if bar is None:
            return "", QRect()
        meter, name = bar.rects()
        if meter.contains(pos) and bar.meter.toolTip():
            return bar.meter.toolTip(), meter
        return bar.toolTip(), meter.united(name)

    def event(self, event):
        if event.type() == QEvent.ToolTip:
            text, area = self.tip_at(event.pos())
            if text:
                QToolTip.showText(event.globalPos(), text, self, area)
            else:
                QToolTip.hideText()
                event.ignore()
            return True
        return super().event(event)

    def mousePressEvent(self, event):
        pos = event.position().toPoint()
        bar = self._bar_at(pos)
        if bar is not None and bar.meter.press_at(pos.y()):
            event.accept()
            return
        event.ignore()  # (the tile's click)


class NameTag(QWidget):
    """Under a channel's meter: its name turned on its side (as on a scribble strip), else its
    number."""

    HEIGHT = 24  # (with names; SHORT: numbers only)
    SHORT = 12
    hidden = False  # (Condense: the numbers only, the meters taller)
    host = None  # (the row that draws it: MeterRow)

    def __init__(self, number):
        super().__init__()
        self.number, self.name, self.clip, self.warned = number, "", False, False
        self.alarm = None  # (a color key: "error" or "warning", its output's protection)
        self.setFixedSize(BAR_W, self.SHORT)

    def update(self, *args):
        if self.host is not None:
            self.host.part_changed(self)
        else:
            super().update(*args)

    def set_clip(self, clip):
        """Red while its channel clips."""
        self.clip = clip
        self.update()

    def set_warned(self, warned):
        if warned != self.warned:
            self.warned = warned
            self.update()

    def set_alarm(self, alarm):
        if alarm != self.alarm:
            self.alarm = alarm
            self.update()

    def set_room(self, height):
        """Its height: room for the longest turned name on its tile, or only a number."""
        if self.height() != height:
            self.setFixedHeight(height)
            if self.host is not None:
                self.host.relayout()

    def set_name(self, name):
        if name != self.name:
            self.name = name
            self.update()

    def paintEvent(self, _):
        with QPainter(self) as p:
            self.paint_on(p)

    def paint_on(self, p):
        # Drawn once into a picture at the size it is shown (the page is scaled), then copied:
        # the page is drawn again with each meter reading, the names seldom change.
        scale = max(1.0, abs(p.deviceTransform().m11()))
        c = theme.shared_colors()
        color = c["error"] if self.clip or self.alarm == "error" else c["warning"] \
            if self.warned or self.alarm == "warning" else c["text"]
        key = (self.name, self.hidden, self.number, self.width(), self.height(), color.rgba(),
               self.font().key(), scale)
        if getattr(self, "picture", (None,))[0] != key:
            picture = QPixmap(math.ceil(self.width() * scale), math.ceil(self.height() * scale))
            picture.setDevicePixelRatio(scale)
            picture.fill(Qt.transparent)
            with QPainter(picture) as painter:
                self._draw(painter, color)
            self.picture = (key, picture)
        p.drawPixmap(0, 0, self.picture[1])

    def _draw(self, p, color):
        p.setRenderHint(QPainter.TextAntialiasing)
        font = QFont(self.font())
        font.setPixelSize(8)
        p.setFont(font)
        p.setPen(color)
        if not self.name or self.hidden:
            p.drawText(QRectF(0, 0, self.width(), self.SHORT), Qt.AlignCenter, str(self.number))
            return
        metrics = p.fontMetrics()
        # (cut in the middle: the end, often the side or number, stays: "FR…L")
        text = channelnames.short_name(self.name)
        if metrics.horizontalAdvance(text) > self.height() - 2:
            text = channelnames.initials(text)
        text = metrics.elidedText(text, Qt.ElideMiddle, self.height() - 2)
        # (turned as the Flows page's names: read upwards, its end against the meter)
        p.translate(self.width() / 2.0, self.height() - 1)
        p.rotate(-90)
        p.drawText(QRectF(0, -metrics.height() / 2.0, self.height() - 2, metrics.height()),
                   Qt.AlignRight | Qt.AlignVCenter, text)


TOGGLE_STYLE = ("QPushButton:checked { background: palette(highlight); "
                "border-color: palette(highlight); color: #ffffff; }")  # (the toolbar toggles)


def _outputs(meters, model=None, key=None):
    """An amplifier's output levels for its meters: (levels, heats, gain reductions). A
    Powersoft amplifier's from each output's peak voltage (on the Config page's volts scale),
    colored by the voltage against its model's maximum (powersoftview.output_heat), with its
    limiter and current clamp gain reduction; others' as read (dB under clip), no heats or
    gain reductions."""
    states = meters.get("output") or []
    levels = meters.get("outputs") or []
    if not any(isinstance(s.get("volts"), (int, float)) for s in states):
        return levels, (), ()
    line = unica.line_clip(key, states) if key else None  # (line outputs: dB under clip)
    return ([powersoftview.output_level(s, line) for s in states],
            [powersoftview.output_heat(s.get("volts"), model, s, line) for s in states],
            [(s.get("limiter"), s.get("clamp")) for s in states])


def _amp_key(device):
    """The key of an amplifier's line output estimate (unica.line_clip): its address, as the
    Config page reads it."""
    return (device.get("unica") or {}).get("ip") or (device.get("ips") or [None])[0]


def _alarms(health):
    """{output: (badge, color key, note)}: each Powersoft output in protection (red, PROT)
    or with its thermal limiter on (amber, TH), from its health (unica.parse_slows)."""
    out = {}
    for n, o in enumerate((health or {}).get("outputs") or [], 1):
        if o.get("unrecoverable"):
            out[n] = ("PROT", "error", "critical fault (power cycle to recover)")
        elif o.get("protection"):
            out[n] = ("PROT", "error", "in protection, off")
        elif o.get("thermal"):
            out[n] = ("TH", "warning", "thermal limiter on")
    return out


def _clips(meters, kind):
    """A Powersoft amplifier's own clip flags for its "inputs" or "outputs" (unica
    parse_meters; none from other amplifiers)."""
    if kind == "inputs":
        return meters.get("input_clip") or []
    return [s.get("clip") for s in meters.get("output") or []]


class MeterGroup(QWidget):
    """An amplifier's inputs or outputs: a caption ("In", "Out") over a meter for each."""

    def __init__(self, caption, kind, on_meter=None):
        """`on_meter(index from 0)`: a click on a meter (its timeline); None: no click."""
        super().__init__()
        self.kind, self.bars, self.on_meter = kind, [], on_meter
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(1)
        title = QLabel(caption)
        title.setStyleSheet("color: %s; font-size: 9px;" % _soft().name())
        box.addWidget(title)
        self.row = MeterRow()  # (the meters as one block: a line between them)
        self.row.bars = self.bars
        box.addWidget(self.row)

    def set_count(self, count):
        while len(self.bars) > count:
            self.bars.pop().delete()
        while len(self.bars) < count:
            bar = MeterBar(self.kind, len(self.bars) + 1, self.row)
            bar.meter.input = self.kind == "In"  # (RMS with Settings → Input Meters)
            if self.on_meter is not None:  # (a click: its timeline)
                bar.meter.set_timeline(True)
                bar.meter.opened.connect(lambda n=len(self.bars): self.on_meter(n))
            self.bars.append(bar)
        for n, bar in enumerate(self.bars):
            bar.meter.joined = (n > 0, n < len(self.bars) - 1)
            if getattr(self, "bar_width", None):
                bar.set_bar_width(self.bar_width)
        self.row.relayout()

    def set_bar_width(self, width):
        self.set_bar_widths([width] * len(self.bars))

    def set_bar_widths(self, widths):
        """Each meter's width, in order (FitView._widen: the tile's width shared)."""
        self.bar_width = widths[0] if widths else None
        for bar, width in zip(self.bars, widths):
            bar.set_bar_width(width)

    def set_levels(self, levels, clips=(), heats=(), grs=None, rms=()):
        """Levels in dB; `clips`: the device's own clip flags (a Powersoft amplifier's), in
        place of the meter's clip level; `heats`: dB under clip that set each meter's color
        (a level on the volts scale); `grs`: each output's (limiter, current clamp) gain
        reduction (None: no gain reduction bars)."""
        for n, bar in enumerate(self.bars):
            bar.set_level(levels[n] if n < len(levels) else None,
                          clips[n] if n < len(clips) else None,
                          heats[n] if n < len(heats) else None,
                          rms[n] if n < len(rms) else None)
            if grs is not None:
                bar.meter.set_gr(grs[n] if n < len(grs) else (0.0, 0.0))

    def set_alarms(self, alarms):
        """{channel: (badge, color key, note)} (_alarms): the badge across its meter, its
        number in the color, the note in its tooltip."""
        for n, bar in enumerate(self.bars, 1):
            alarm = alarms.get(n)
            bar.meter.set_badge(alarm[:2] if alarm else None)
            bar.label.set_alarm(alarm[1] if alarm else None)
            name = bar.label.name
            bar.setToolTip("%s %d%s%s" % (self.kind, n, " (%s)" % name if name else "",
                                          ": " + alarm[2] if alarm else ""))

    def set_names(self, names):
        for n, bar in enumerate(self.bars):
            bar.set_name(names.get(n + 1, ""))

    def set_warned(self, warned):
        """{channel: note}: those channels' numbers amber, the note in the tooltip."""
        for n, bar in enumerate(self.bars, 1):
            bar.label.set_warned(n in warned)
            if n in warned:
                name = bar.label.name
                bar.setToolTip("%s %d%s %s" % (self.kind, n, " (%s)" % name if name else "",
                                               warned[n]))

    def set_room(self, height):
        """The names' room under the meters; with Condense, the numbers only and the
        names' room given to the meters."""
        self.room = height
        extra = NameTag.HEIGHT - NameTag.SHORT if NameTag.hidden else 0
        for bar in self.bars:
            bar.label.set_room(NameTag.SHORT if NameTag.hidden else height)
            bar.set_meter_height(METER_H + extra)


class Tile(QWidget):
    """A device as a tile, drawn as the map's switches are: a title bar (its name, then its
    address and cable tape label), a plain outline (a problem: the bottom line in its color), a
    flash when just found. Click: `clicked(device id)`."""

    clicked = Signal(str)
    suppressed = frozenset()  # {(text, device id)}: Errors → Suppress (set_suppressed)

    def __init__(self, device, code=None, style="split", issues=()):
        super().__init__()
        self.device, self.style = device, style
        self.id = device["id"]
        self.issues = list(issues)  # [(severity, text)]: the scan's problems for it
        self.tape = [QColor(c) for c in (code or {}).get("tape") or []]
        self.label = (code or {}).get("label") or ""
        self.key = None
        self.kind = None  # ("switch": the title bar in that kind's color)
        self.live = False  # (read live: the scan's reading is older)
        self.setCursor(Qt.PointingHandCursor)
        NewDevices.shared().beat.connect(self.update)
        self.setToolTip("Open %s's Controls page in Config" % device["name"])
        self.box = QVBoxLayout(self)
        self.box.setContentsMargins(SIDE, self.head_height() + 3, SIDE, 3)
        self.box.setSpacing(2)
        # The bottom line: the state on the left, then up to two readings, one in the center
        # and one on the right (an amplifier: its temperature and its mains).
        self.info = QLabel()
        self.info.setWordWrap(True)  # (a long note on more lines, not cut off at the edge)
        self.info.setMinimumWidth(1)
        self.parts = [QLabel(), QLabel()]
        self.foot = QWidget()
        foot = QGridLayout(self.foot)
        foot.setContentsMargins(0, 0, 0, 0)
        foot.setHorizontalSpacing(6)
        self.info.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        foot.addWidget(self.info, 0, 0)  # (the whole column: a long note wraps at its edge)
        foot.addWidget(self.parts[0], 0, 1, Qt.AlignHCenter | Qt.AlignVCenter)
        foot.addWidget(self.parts[1], 0, 2, Qt.AlignRight | Qt.AlignVCenter)

    def head_height(self):
        """The title bar's height: one row with Condense."""
        return HEAD_ONE if NameTag.hidden else HEAD

    def badge(self):
        """Text for the title bar's top right corner and its severity (None: plain), or
        None (AmpTile: the priority in use)."""
        return None

    def subtitle(self):
        """The title bar's second line: its address, then its cable tape label (the address
        first, on the tape's first color; the model is in the Details panel)."""
        address = (self.device.get("ips") or [""])[0]
        return " · ".join(x for x in (address, self.label) if x)

    def show_state(self, problems, parts, read, brief=None):
        """The bottom line: the worst problem (its own and the scan's, without the device's
        name) or OK / Not read, in that problem's color, then `parts`. `brief`: a shorter
        text for a problem, shown on the tile (the full text in the tooltip)."""
        problems = [p for p in problems if (p[1], self.id) not in Tile.suppressed]
        severity, text = _worst(problems + self.issues)
        self.key = severity if severity in ("error", "warning") else None
        state = (brief or {}).get(text) or without_name(text, self.device["name"]) or (
            "OK" if read else "Not read")
        # (every problem in the tooltip, worst first; the count of the others on the tile)
        listed = sorted({p for p in problems + self.issues if p[1]},
                        key=lambda p: -SEVERITY.get(p[0], 0))
        if len(listed) > 1:
            state += "  +%d more" % (len(listed) - 1)
        self.info.setText(state)
        self.info.setToolTip("\n".join(t for _, t in listed) or text)
        c = _colors()
        size = 11
        self.info.setStyleSheet("color: %s; font-size: %dpx;" % (
            (c[self.key] if self.key else _soft()).name(), size))
        parts = (list(parts) + ["", ""])[:2]
        foot = self.foot.layout()
        for n, (label, part) in enumerate(zip(self.parts, parts)):
            label.setText(part)
            label.setVisible(bool(part))
            label.setStyleSheet("color: %s; font-size: %dpx;" % (_soft().name(), size))
            foot.setColumnStretch(n + 1, 1 if any(parts) else 0)
        foot.setColumnStretch(0, 1)
        # (a short note on one line: its column as wide as it, up to half the tile)
        font = QFont(self.info.font())
        font.setPixelSize(size)
        self.info.setMinimumWidth(min(QFontMetrics(font).horizontalAdvance(state) + 2,
                                      self.width() // 2))
        self.update()

    def info_text(self):
        """The bottom line as text: the state, then the readings."""
        return "  ·  ".join(x for x in [self.info.text()] + [p.text() for p in self.parts]
                            if x)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.clicked.emit(self.device["id"])

    def body_colors(self):
        """The fill of its body, in order: the tile's color, then the tint while it flashes
        (just found)."""
        c = theme.shared_colors()  # (not _colors(): called for each meter drawn)
        flash = self.flash(c)
        return [c["node_body"], flash] if flash is not None else [c["node_body"]]

    def flash(self, c):
        """The tint over the tile while it flashes, or None: just found (NewDevices)."""
        if NewDevices.shared().has(self.device["id"]):
            return NewDevices.tint(c["info"])
        return None

    def head_flash(self, c):
        """The tint over the title bar and the edge while it flashes, or None (AmpTile: an
        input on a backup priority)."""
        return None

    def paintEvent(self, event):
        self._paint_flat(event)
        if not console.on() or \
                self.rect().adjusted(6, self.head_height() + 1, -6, -6).contains(event.rect()):
            return
        with QPainter(self) as p:  # Console: a gloss on the title bar, raised edges
            r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
            head = QRectF(r.x(), r.y(), r.width(), self.head_height())
            p.setClipRect(head)
            console.gloss(p, head, 6)
            p.setClipping(False)
            console.edges(p, r, 6)

    def _paint_flat(self, event):
        """The tile itself (paintEvent adds the Console style's gloss and edges)."""
        c = _colors()
        with QPainter(self) as p:
            flash = self.flash(c)  # just found, or another reason: the tile flashes
            if self.rect().adjusted(6, self.head_height() + 1, -6, -6).contains(event.rect()):
                # (only inside the body: its fill, not the title bar)
                for color in self.body_colors():
                    p.fillRect(event.rect(), color)
                return
            p.setRenderHint(QPainter.Antialiasing)
            r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
            path = QPainterPath()
            path.addRoundedRect(r, 6, 6)
            p.fillPath(path, c["node_body"])
            if flash is not None:
                p.fillPath(path, flash)
            head_rect = QRectF(r.x(), r.y(), r.width(), self.head_height())
            head = QPainterPath()
            head.addRoundedRect(head_rect, 6, 6)
            fill, ink = QBrush(c["node_head"]), _ink(c["node_head"])
            if self.kind:  # (a switch: the bar in its kind's color, as on the map)
                bar, ink = theme.bar_colors(self.kind, c)
                fill = QBrush(bar)
            parts = []  # (split tape: each later color's part of the bar, and its ink)
            x = head_rect.x() + 10
            if self.tape and self.style == "split":
                # The cable tape across the title bar, split on the diagonal (as on the map): the
                # same slant on every tile, whatever its width (that of a TILE_W wide one), the
                # first split at the same share of the width; the later colors share the rest.
                start = QPointF(head_rect.x() + 0.64 * (head_rect.width() - TILE_W), head_rect.y())
                end = start + QPointF(TILE_W, HEAD + 30)
                grad = QLinearGradient(start, end)
                grad.setColorAt(0, self.tape[0])
                step = (SPLIT_END - SPLIT) / max(1, len(self.tape) - 1)
                ats = [SPLIT + i * step for i in range(len(self.tape) - 1)]
                for i, (at, color) in enumerate(zip(ats, self.tape[1:])):
                    grad.setColorAt(at, self.tape[i])
                    grad.setColorAt(at + 0.0001, color)
                    part = _split_side(start, end, at)
                    if i + 1 < len(ats):
                        part = part.subtracted(_split_side(start, end, ats[i + 1]))
                    parts.append((part, _ink(color)))
                grad.setColorAt(1, self.tape[-1])
                fill, ink = QBrush(grad), _ink(self.tape[0])
            p.fillPath(head, fill)
            p.fillRect(QRectF(head_rect.x(), head_rect.bottom() - 8, head_rect.width(), 8), fill)
            if self.tape and self.style == "edge":
                p.save()
                p.setClipPath(path)
                band = head_rect.height() / len(self.tape)
                for i, color in enumerate(self.tape):
                    p.fillRect(QRectF(head_rect.x(), head_rect.y() + i * band, 14, band), color)
                p.restore()
                x += 12
            alarm = self.head_flash(c)
            if alarm is not None:  # (the title bar tinted, the edge in the alarm's color)
                p.fillPath(head, alarm)
                p.fillRect(QRectF(head_rect.x(), head_rect.bottom() - 8, head_rect.width(), 8),
                           alarm)
            p.setPen(QPen(c["node_border"], 1))  # (plain: a problem is in the bottom line's color)
            if alarm is not None:
                edge = QColor(alarm)
                edge.setAlpha(255 if Blinker.shared().on else 110)
                p.setPen(QPen(edge, 2))
            p.setBrush(Qt.NoBrush)
            p.drawPath(path)
            p.setPen(QPen(c["node_border"], 1))
            p.drawLine(QPointF(head_rect.x(), head_rect.bottom()),
                       QPointF(head_rect.right(), head_rect.bottom()))
            font = QFont(self.font())
            font.setPixelSize(12)
            font.setBold(True)
            width = head_rect.right() - x - 6
            badge = self.badge()
            if badge:  # (top right: a rounded label, in the priority's resistor color)
                font.setPixelSize(11)
                p.setFont(font)
                w = p.fontMetrics().horizontalAdvance(badge[0]) + 10
                box = QRectF(head_rect.right() - w - 5, head_rect.y() + 3, w, 15)
                code = badge_color(badge[0])
                if code is not None:  # (a priority: its resistor color, the edge in its text's
                    # color, black or white, whichever reads on it)
                    text_ink = _ink(code)
                    p.setPen(QPen(text_ink, 1))
                    p.setBrush(code)
                    p.drawRoundedRect(box, 4, 4)
                    p.setPen(text_ink)
                elif badge[1]:
                    p.setPen(Qt.NoPen)
                    p.setBrush(c[badge[1]])
                    p.drawRoundedRect(box, 4, 4)
                    p.setPen(c["accent_text"])
                else:
                    p.setPen(QPen(ink, 1))
                    p.setBrush(Qt.NoBrush)
                    p.drawRoundedRect(box, 4, 4)
                p.drawText(box, Qt.AlignCenter, badge[0])
                p.setBrush(Qt.NoBrush)
                width -= w + 6
            # The text in the ink that reads on the color under it: across a split tape, the part
            # over the second color in that color's ink.
            later = QPainterPath()
            for part, _ in parts:
                later = later.united(part)
            for clip, pen in ((None, ink),) if not parts else (
                    parts + [(_outside(later, head_rect), ink)]):
                p.save()
                if clip is not None:
                    p.setClipPath(clip)
                p.setPen(pen)
                font.setPixelSize(12)
                font.setBold(True)
                p.setFont(font)
                one = head_rect.height() < HEAD  # (Condense: the name, then the rest after it)
                name = p.fontMetrics().elidedText(self.device["name"], Qt.ElideRight, int(width))
                p.drawText(QRectF(x, head_rect.y() + (1 if one else 2), width, 17),
                           Qt.AlignLeft | Qt.AlignVCenter, name)
                after = p.fontMetrics().horizontalAdvance(name) + 8 if one else 0
                font.setPixelSize(10)
                font.setBold(False)
                p.setFont(font)
                if not one or width - after > 20:
                    p.drawText(QRectF(x + after, head_rect.y() + (1 if one else 18), width - after,
                                      17 if one else 14), Qt.AlignLeft | Qt.AlignVCenter,
                               p.fontMetrics().elidedText(self.subtitle(), Qt.ElideRight,
                                                          int(width - after)))
                p.restore()


class AmpTile(Tile):
    """One amplifier: a title bar (its name, cable tape label and model), its input and
    output meters, and its state and temperature. Click: its Controls page in Config.
    `resized`: its meters or height changed with a reading."""

    resized = Signal()

    def __init__(self, device, code, style, issues=()):
        super().__init__(device, code, style, issues)
        self.priority = None  # ("P2", severity, tooltip) of the inputs routed, or None
        Blinker.shared().tick.connect(self._blink)
        self.heard = {}  # {input: {slot}}: the source slots that have had signal (unica.hear)
        self.setFixedSize(TILE_W, TILE_H)  # (taller when it has names: set_reading)
        box = self.box
        row = QHBoxLayout()
        row.setSpacing(0)
        unica_amp = device.get("unica") is not None  # (Powersoft: a meter's timeline)
        self.inputs = MeterGroup("In", "In", (lambda n: self.show_meter("in", n))
                                 if unica_amp else None)
        self.outputs = MeterGroup("Out", "Out", (lambda n: self.show_meter("out", n))
                                  if unica_amp else None)
        row.addStretch(1)  # (centered: what the meters do not fill, the same on each side)
        row.addWidget(self.inputs)
        row.addSpacing(GROUP_GAP)
        row.addWidget(self.outputs)
        row.addStretch(1)
        box.addLayout(row)
        box.addWidget(self.foot)
        from .tempview import opener
        opener(self.parts[0], self.id, device["name"],  # (its temperature: the history)
               self._amp_temps if device.get("unica") is not None else None)
        self.set_reading(None)

    def contextMenuEvent(self, event):
        """Right-click a Powersoft amplifier: its Live Impedance and Temperature History."""
        d = self.device
        if d.get("unica") is None:
            return
        menu = QMenu(self)
        menu.addAction("Live Impedance…", self._live_impedance)
        menu.addAction("Temperature History…", self._amp_temps)
        menu.exec(event.globalPos())

    def _live_impedance(self):
        from .impedanceview import open_for
        d = self.device
        loads = (self.kept.get("health") or {}).get("loads") or [] if hasattr(
            self, "kept") else []
        open_for(d["unica"].get("ip") or (d.get("ips") or [None])[0], d["name"],
                 len(self.outputs.bars) or 4, 0,
                 {n: load["ohms"] for n, load in enumerate(loads) if load.get("ohms")},
                 self)

    def show_meter(self, kind, index):
        """A window with one of a Powersoft amplifier's meters over time (MeterHistory)."""
        d = self.device
        ip = (d.get("unica") or {}).get("ip") or (d.get("ips") or [None])[0]
        title = "%s %s %d Level" % (d.get("name") or "", "Out" if kind == "out" else "In",
                                    index + 1)
        powersoftview.MeterHistory(ip, kind, index, title.strip(), self.window()).show()

    def badge(self):
        return self.priority[:2] if self.priority else None

    def backup(self):
        """Whether an input went down to a backup priority (the badge red)."""
        return bool(self.priority and self.priority[1])

    def head_flash(self, c):
        """The title bar and edge flash red while an input is on a backup priority (not the
        body: a repaint there redraws every meter)."""
        return NewDevices.tint(c["error"]) if self.backup() else None

    def _blink(self, *_):
        if self.backup():  # (the title bar and the edge only, not the meters under them)
            w, h, top = self.width(), self.height(), self.head_height() + 1
            area = QRegion(0, 0, w, top)
            for strip in ((0, top, 3, h - top), (w - 3, top, 3, h - top), (0, h - 3, w, 3)):
                area = area.united(QRegion(*strip))
            self.update(area)

    def event(self, event):
        if event.type() == QEvent.ToolTip and self.badge() and \
                event.pos().y() < HEAD_ONE and event.pos().x() > self.width() - 50:
            QToolTip.showText(event.globalPos(), self.priority[2], self)
            return True
        return super().event(event)

    def _priority(self, meters):
        """The priority in use of the inputs routed to an output: the lowest of them (P1 when
        all are on their first source), red for a backup; each input's in its tooltip."""
        kept = getattr(self, "kept", {})
        sources = unica.input_sources({"inputs": kept.get("inputs"),
                                       "outputs": kept.get("outputs"), "meters": meters},
                                      self.heard)
        ranked = [s for s in sources if s.get("rank")]
        if not ranked:
            priority = None
        else:
            worst = max(ranked, key=lambda s: s["rank"])
            tip = "\n".join("In %d: P%d%s" % (s["index"], s["rank"],
                                              " · " + s["source"] if s.get("source") else "")
                            for s in ranked)
            priority = ("P%d" % worst["rank"],
                        "error" if any(s["backup"] for s in ranked) else None, tip)
        if priority != self.priority:
            self.priority = priority
            self.update()

    def set_reading(self, reading):
        """Show a reading: Powersoft (unica) or L-Acoustics (lacoustics.amp_reading). A
        reading carries only what changed (meters several times a second, health every few
        seconds): the rest is kept from the readings before, so the temperature and state
        do not come and go."""
        d = self.device
        name = d["name"]
        if reading and "error" in reading:  # (unica.Live: why it is not read; None: read)
            self.read_error = reading["error"]
        if reading:
            self.live = True
            if d.get("unica") is not None and reading.get("meters"):
                # (the slots that have had signal: a later drop from one is a backup)
                unica.hear(self.heard, reading["meters"])
                self._priority(reading["meters"])
            if self._meters_only(reading):
                return
        if reading is None:  # (what the scan found)
            ps = d.get("unica") or {}
            if ps.get("state_error") and not ps.get("dmd"):  # (as the Errors list says)
                self.read_error = ps["state_error"]
            reading = {"health": ps.get("health") or {}, "standby": ps.get("standby")} \
                if ps else d.get("lacoustics") or {}
        self.kept = dict(getattr(self, "kept", {}), **{
            k: v for k, v in reading.items()
            if v not in (None, {}, []) and k not in ("meters", "error")})
        if reading.get("meters"):
            self.kept_meters = reading["meters"]
        kept = self.kept
        meters = reading.get("meters") or {}
        kept_meters = getattr(self, "kept_meters", None) or {}
        health = (d.get("unica") or {}).get("health") or {}
        outs = unica.model_outputs((d.get("unica") or {}).get("model")) or \
            len(kept_meters.get("outputs") or []) or len(self.outputs.bars) or 4
        ins = len(kept_meters.get("inputs") or []) or len(self.inputs.bars) or outs
        if (ins, outs) != (len(self.inputs.bars), len(self.outputs.bars)):
            self.inputs.set_count(ins)
            self.outputs.set_count(outs)
            if self.width() != TILE_W:  # (widened: the meters share the room again)
                self.set_tile_width(self.width())
        if meters:
            self.inputs.set_levels(meters.get("inputs") or [], _clips(meters, "inputs"),
                                   rms=meters.get("input_rms") or ())
            levels, heats, grs = _outputs(
                meters, (self.device.get("unica") or {}).get("model"), _amp_key(self.device))
            self.outputs.set_levels(levels, _clips(meters, "outputs"), heats, grs or None)
        # The names: edited in Config, else the amplifier's (its outputs' as just read).
        shown = channelnames.names(d)
        outs_named = {**shown["out"], **{
            o.get("index"): o["name"] for o in kept.get("outputs") or []
            if isinstance(o, dict) and o.get("name")}}
        outs_named.update(channelnames.edited(d)["out"])
        self.inputs.set_names(shown["in"])
        self.outputs.set_names(outs_named)
        # The names' room: as tall as the longest name turned (up to NameTag.HEIGHT).
        font = QFont(self.font())
        font.setPixelSize(9)
        longest = max([QFontMetrics(font).horizontalAdvance(channelnames.short_name(n)) + 3
                       for n in list(shown["in"].values()) + list(outs_named.values()) if n]
                      or [0])
        room = max(NameTag.SHORT, min(NameTag.HEIGHT, longest))
        self.inputs.set_room(room)
        self.outputs.set_room(room)
        mains = None
        brief = None
        if d.get("unica") is not None or "health" in kept:
            health = kept.get("health") or {}
            problems = unica.problems(name, health, unica.model_outputs(
                (d.get("unica") or {}).get("model"))) if health else []
            if getattr(self, "read_error", None):
                problems = [("error", "Powersoft API: " + self.read_error)] + list(problems)
                # (on the tile: one short line, the full error in the tooltip; a long error
                # wrapped onto more lines made every tile taller, the page smaller)
                brief = {problems[0][1]: "API Error"}
            backup = {}
            for src in unica.input_sources({"inputs": kept.get("inputs"),  # (routed only)
                                            "outputs": kept.get("outputs"),
                                            "meters": kept_meters}, self.heard):
                if src["backup"]:  # (an input on a lower priority than its first source)
                    where = "on priority %d" % src["rank"] if src["rank"] else "on a backup"
                    backup[src["index"]] = where + (": " + src["source"] if src["source"]
                                                    else "")
                    problems = list(problems) + [("warning", "In %d %s" % (src["index"],
                                                                           where))]
            self.inputs.set_warned(backup)  # (its number amber; the source in its tooltip)
            self.outputs.set_alarms(_alarms(health))  # (thermal limiter, protection)
            temps = [t for t in (health.get("temps") or []) + [health.get("psu_temp")]
                     if isinstance(t, (int, float))]
            if "mains" in health:
                mains = not health["mains"]  # (any code: not OK)
        else:
            problems = lacoustics.amp_problems(name, kept) if kept else []
            temp = kept.get("temperature")
            temps = [temp] if isinstance(temp, (int, float)) else []
            if "mains" in (kept.get("power") or {}):
                mains = bool(kept["power"]["mains"])
        if kept.get("standby") and not _worst(list(problems) + self.issues)[1]:
            problems = list(problems) + [("info", "Standby")]  # (shown in place of OK)
        self.show_state(problems, [units.temp(max(temps)) if temps else "",
                                   "" if mains is None else "Mains OK" if mains else
                                   "Mains fault"], bool(kept), brief)
        self.box.activate()  # (its height: what it holds, the state line as filled in)
        # (as tall as the narrowest tile needs, whatever its width: a height that followed
        # the width, a wrapped error taking fewer lines when widened, made the page's fit and
        # the tiles' width take turns, the tiles jumping back and forth)
        self.setFixedHeight(max(self.box.sizeHint().height(), self.box.heightForWidth(
            TILE_W) if self.box.hasHeightForWidth() else 0))
        if (ins, outs, self.height()) != getattr(self, "shape", None):
            if getattr(self, "shape", None) is not None:
                self.resized.emit()  # (the page fitted again, once the readings settle)
            self.shape = (ins, outs, self.height())

    def _amp_temps(self):
        """A Powersoft amp's Temperature History: every sensor, as from its Status window."""
        from .statehistoryview import open_amp_temps
        d = self.device
        open_amp_temps(d["unica"].get("ip") or (d.get("ips") or [None])[0], self.id,
                       d["name"], statusview.powersoft_temps(
                           getattr(self, "kept", {}).get("health"))[1])

    def _meters_only(self, reading):
        """A reading that changes only the levels (its health, settings, channel counts and
        the sources in use as last time): the meters moved, nothing else. The rest of the
        tile is filled in again only when one of those changes."""
        meters = reading.get("meters") or {}
        rest = (tuple(sorted((k, id(v)) for k, v in reading.items() if k != "meters")),
                len(meters.get("inputs") or []), len(meters.get("outputs") or []),
                tuple(meters.get("selected") or ()),
                sum(len(slots) for slots in self.heard.values()))
        if rest != getattr(self, "rest", None):
            self.rest = rest
            return False
        self.kept_meters = meters
        self.inputs.set_levels(meters["inputs"], _clips(meters, "inputs"),
                               rms=meters.get("input_rms") or ())
        levels, heats, grs = _outputs(
                meters, (self.device.get("unica") or {}).get("model"), _amp_key(self.device))
        self.outputs.set_levels(levels, _clips(meters, "outputs"), heats, grs or None)
        return True

    def set_tile_width(self, width):
        """Wider, to fill the page (FitView._widen): the meters share the room."""
        self.setFixedWidth(width)
        count = len(self.inputs.bars) + len(self.outputs.bars)
        if count:
            # The room between the sides' margins, less the gap between In and Out, shared by
            # the meters: what does not divide evenly goes 1 px to a few of them, spread
            # across the tile, so the meters fill it to the margins.
            room = max(count * BAR_W, width - 2 * SIDE - GROUP_GAP)
            bar, extra = divmod(room, count)
            wider = {int((i + 0.5) * count / extra) for i in range(extra)}
            widths = [bar + (n in wider) for n in range(count)]
            ins = len(self.inputs.bars)
            self.inputs.set_bar_widths(widths[:ins])
            self.outputs.set_bar_widths(widths[ins:])
        self.update()


class PreampTile(Tile):
    """One Yamaha preamp (RMP-D8, Rio, Tio) read over RCP: a title bar, a meter per input
    (its Dante transmit channel's name under it), and its state and +48V count. Click: its
    Controls page in Config."""

    def __init__(self, device, issues=()):
        super().__init__(device, issues=issues)
        self.inputs = MeterGroup("In", "In")
        row = QHBoxLayout()
        row.addWidget(self.inputs)
        row.addStretch(1)
        self.box.addLayout(row)
        self.box.addWidget(self.foot)
        self.set_reading(None)

    def subtitle(self):
        reading = self.device.get("rcp") or {}
        address = (self.device.get("ips") or [""])[0]
        return " · ".join(x for x in (self.device.get("model") or reading.get("model") or "",
                                      address) if x)

    def set_reading(self, reading):
        """Show a reading (yamaharcp.py); None: the scan's."""
        if reading:
            self.live = True
            self.device = dict(self.device, rcp=reading)
        reading = self.device.get("rcp") or {}
        count = reading.get("inputs") or 8
        if len(self.inputs.bars) != count:
            self.inputs.set_count(count)
            tx = [c.get("name") if isinstance(c, dict) else c
                  for c in self.device.get("tx_channels") or []]
            names = {n: tx[n - 1] for n in range(1, min(len(tx), count) + 1) if tx[n - 1]}
            self.inputs.set_names(names)
            font = QFont(self.font())
            font.setPixelSize(9)
            longest = max([QFontMetrics(font).horizontalAdvance(channelnames.short_name(n)) + 3
                           for n in names.values()] or [0])
            self.inputs.set_room(max(NameTag.SHORT, min(NameTag.HEIGHT, longest)))
            self.setFixedWidth(max(TILE_W, 16 + count * BAR_W + 4))
        self.inputs.set_levels(reading.get("meters") or [])
        values = yamaharcp.values(reading)
        phantom = sum(1 for n in range(1, count + 1)
                      if values.get("Input %d +48V" % n, (None, ""))[1] == "On")
        self.show_state(yamaharcp.problems(self.device["name"], reading),
                        ["+48V on %d" % phantom if phantom else ""], bool(values))
        self.box.activate()
        self.setFixedHeight(self.box.sizeHint().height())


def refit_names(tile):
    """A tile laid out again after Condense is turned on or off: its meters, its names'
    room and its height."""
    for group in (getattr(tile, "inputs", None), getattr(tile, "outputs", None)):
        if isinstance(group, MeterGroup) and hasattr(group, "room"):
            group.set_room(group.room)
            group.row.relayout()
            group.layout().activate()
    margins = tile.box.contentsMargins()
    tile.box.setContentsMargins(margins.left(), tile.head_height() + 3, margins.right(),
                                margins.bottom())
    tile.box.activate()
    tile.setFixedHeight(max(tile.box.sizeHint().height(), tile.box.heightForWidth(
        TILE_W) if tile.box.hasHeightForWidth() else 0))  # (as AmpTile: not its width's)
    if hasattr(tile, "resized"):
        tile.resized.emit()  # (the page laid out again: its tiles' places)


class PreampsView(QWidget):
    """The Dante tab's preamps: a tile per preamp, in rows as wide as the page."""

    clicked = Signal(str)

    def __init__(self):
        super().__init__()
        self.tiles = {}  # {device id: PreampTile}
        self.layout_key = None
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(10)
        self.grid.setAlignment(Qt.AlignLeft | Qt.AlignTop)

    def show_preamps(self, devices, problems_only, issues):
        key = ([d["id"] for d in devices], problems_only)
        if key == self.layout_key:
            for d in devices:
                tile = self.tiles[d["id"]]
                tile.issues = list(issues.get(d["id"], ()))
                if not tile.live:
                    tile.device = d
                tile.set_reading(None)
            return
        self.layout_key = key
        for tile in self.tiles.values():
            tile.hide()
            tile.deleteLater()
        self.tiles = {}
        for d in devices:
            tile = PreampTile(d, issues.get(d["id"], ()))
            tile.clicked.connect(self.clicked)
            tile.setParent(self)
            self.tiles[d["id"]] = tile
            if problems_only and not tile.key:
                tile.hide()
        self._place()
        self.setVisible(any(t.isVisibleTo(self) for t in self.tiles.values()))

    def minimumSizeHint(self):
        """As narrow as one tile: the rows follow the page's width (not the other way)."""
        return QSize(TILE_W, super().minimumSizeHint().height())

    def _place(self):
        shown = [t for t in self.tiles.values() if not (self.layout_key[1] and not t.key)]
        for tile in shown:
            self.grid.removeWidget(tile)
        x, row, col = 0, 0, 0
        room = max(self.width(), TILE_W)
        for tile in shown:
            if col and x + tile.width() > room:
                row, col, x = row + 1, 0, 0
            self.grid.addWidget(tile, row, col, Qt.AlignLeft | Qt.AlignTop)
            x += tile.width() + 10
            col += 1

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.layout_key is not None and event.oldSize().width() != event.size().width():
            self._place()


class Battery(QWidget):
    """A transmitter's battery as five bars (None: no transmitter or not read)."""

    def __init__(self):
        super().__init__()
        self.bars = None
        self.setFixedSize(7, METER_H)

    def set_bars(self, bars):
        if bars != self.bars:
            self.bars = bars
            self.update()

    def paintEvent(self, _):
        c = _colors()
        with QPainter(self) as p:
            gap, n = 2, 5
            h = (self.height() - 2 * 4 - gap * (n - 1)) / float(n)
            color = c["error"] if self.bars is not None and self.bars <= 1 else \
                c["warning"] if self.bars == 2 else c["ok"]
            for i in range(n):  # (bar 1 at the bottom)
                y = self.height() - 4 - (i + 1) * h - i * gap
                on = self.bars is not None and i < self.bars
                p.fillRect(QRectF(0, y, self.width(), h), color if on else c["base"])
                p.setPen(QPen(c["border"], 1))
                p.drawRect(QRectF(0.5, y + 0.5, self.width() - 1, h - 1))


class Channel(QWidget):
    """One receiver channel: its name, the RF level, the audio level and the battery, then
    the antenna in use and the time left."""

    def __init__(self):
        super().__init__()
        self.setFixedWidth(CHANNEL_W)
        c = _colors()
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(3)
        self.name = QLabel()
        self.name.setStyleSheet("font-weight: 600; font-size: 10px;")
        box.addWidget(self.name)
        row = QHBoxLayout()
        row.setSpacing(3)
        self.rf = RfMeter(METER_H)
        self.rf.inset = 1
        self.rf.setFixedSize(7, METER_H)
        self.audio = Meter(METER_H)
        self.audio.inset = 1
        self.audio.setFixedSize(7, METER_H)
        self.audio.set_backdrop(lambda: _tile_colors(self.audio))
        self.battery = Battery()
        for widget in (self.rf, self.audio, self.battery):
            row.addWidget(widget)
        self.antenna = QLabel()
        self.antenna.setStyleSheet("color: %s; font-size: 9px;" % c["muted"].name())
        row.addWidget(self.antenna, 0, Qt.AlignBottom)
        row.addStretch(1)
        box.addLayout(row)
        self.time = QLabel()
        self.time.setStyleSheet("color: %s; font-size: 10px;" % c["muted"].name())
        box.addWidget(self.time)

    def set_channel(self, ch):
        """A channel of a wireless reading (wireless.py)."""
        on = bool(ch.get("tx"))
        name = ch.get("name") or "Channel %d" % ch.get("index", 0)
        self.name.setText(self.name.fontMetrics().elidedText(name, Qt.ElideRight, CHANNEL_W))
        rf = ch.get("rf")
        if rf is None and ch.get("rsqi") is not None:  # (EW-DX: signal quality, 0-100 %)
            rf = RF_FLOOR + (RF_TOP - RF_FLOOR) * ch["rsqi"] / 100.0
        self.rf.set_level(rf if on else None)
        self.audio.set_level(ch.get("audio") if on else None)
        self.battery.set_bars(ch.get("battery") if on else None)
        self.antenna.setText(ch.get("antenna") or "" if on else "")
        runtime = ch.get("runtime")
        self.time.setText(("%d h %02d min" % divmod(runtime, 60) if runtime is not None else
                           "%d %%" % ch["battery_percent"] if ch.get("battery_percent")
                           is not None else "—") if on else "No TX")
        self.setToolTip("\n".join(x for x in (
            name, ch.get("tx") or "No transmitter",
            "%.3f MHz" % ch["frequency"] if ch.get("frequency") else "",
            "RF %d dBm (antenna %s)" % (rf, ch.get("antenna") or "—")
            if on and rf is not None else "",
            "Audio %d dBFS" % ch["audio"] if on and ch.get("audio") is not None else "")
            if x))


class ReceiverTile(Tile):
    """One wireless receiver: a title bar (its name, model, band and address), a column per
    channel, and its state. Click: its Controls page in Config."""

    def __init__(self, device, issues=()):
        super().__init__(device, issues=issues)
        self.channels = []
        self.row = QHBoxLayout()
        self.row.setSpacing(10)
        self.row.addStretch(1)
        self.box.addLayout(self.row)
        self.box.addWidget(self.foot)
        self.set_reading(None)

    def subtitle(self):
        reading = self.device.get("wireless") or {}
        address = (self.device.get("ips") or [""])[0]
        return " · ".join(x for x in (self.device.get("model") or reading.get("model") or "",
                                      reading.get("band") or "", address) if x)

    def set_reading(self, reading):
        """Show a reading (wireless.py); None: the scan's."""
        if reading:
            self.live = True
        if reading is None:
            reading = self.device.get("wireless") or {}
        channels = reading.get("channels") or []
        while len(self.channels) < len(channels):
            column = Channel()
            self.row.insertWidget(len(self.channels), column)
            self.channels.append(column)
        while len(self.channels) > len(channels):
            column = self.channels.pop()
            self.row.removeWidget(column)
            column.deleteLater()
        for column, ch in zip(self.channels, channels):
            column.set_channel(ch)
        self.setFixedSize(max(TILE_W, 20 + len(channels) * (CHANNEL_W + 10) - 10), TILE_H)
        self.show_state(wireless.problems(self.device["name"], reading), [],
                        bool(channels))


class PageProxy(QGraphicsProxyWidget):
    """The page in the view: only the parts that changed are drawn again. (Qt draws the one
    rectangle around every change: most of the page when meters on all sides move.)"""

    def paint(self, painter, option, widget=None):
        page = self.widget()
        if page is None or not painter.hasClipping():
            super().paint(painter, option, widget)
            return
        # (the meters are opaque: a part is the meter alone, not the meters or names beside it)
        region = painter.clipRegion() & page.rect()
        if not region.isEmpty():
            page.render(painter, region.boundingRect().topLeft(), region)


class FitView(QGraphicsView):
    """A page scaled to fill the window, as the map is zoomed to fit: larger in a large
    window (up to MAX_SCALE), smaller in a small one (down to MIN_SCALE, then panned;
    no scroll bars).
    Zoom as on the map: Ctrl / Cmd + scroll or a pinch, around the pointer (View → Zoom In,
    Zoom Out and Zoom to Fit too)."""

    background = Signal()  # a press beside the page

    MIN_SCALE, MAX_SCALE = 0.6, 2.0
    ZOOM_MIN, ZOOM_MAX = 0.5, 4.0  # (the user's zoom, times the fitted scale)

    def __init__(self, widget, max_scale=None):
        super().__init__()
        if max_scale:
            self.MAX_SCALE = max_scale
        self.setFrameShape(QFrame.NoFrame)
        # (no scroll bars: moved with pan and zoom, or the scroll wheel; a bar shown by a
        # page a pixel too large took room, and a second bar came)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
        self.setAlignment(Qt.AlignHCenter | Qt.AlignTop)
        self.setScene(QGraphicsScene(self))
        self.widget = widget
        self.proxy = PageProxy()
        self.proxy.setWidget(widget)
        self.scene().addItem(self.proxy)
        # (only the part that changed is drawn again, not the whole page: a meter moving
        # redraws that meter)
        self.proxy.setFlag(QGraphicsItem.ItemUsesExtendedStyleOption)
        self.proxy.setCacheMode(QGraphicsItem.DeviceCoordinateCache)
        self.scale_now = 1.0
        self.paint_s = 0.0
        self.zoom = 1.0  # the user's zoom on top of the fitted scale (1: fitted)
        self.covered = 0  # the width the Details panel takes from it: fitted without it
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        accept_pinch(self)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self._fit_shown)
        self.stale = False  # changed while hidden: fitted when shown

    def _fit_shown(self):
        """Fit now, or once shown: a hidden page is not laid out for nothing."""
        self.stale = not self.isVisible()
        if not self.stale:
            self.fit()

    def changed(self, delay=0):
        """Its contents changed: fit them again (once the layout has settled; `delay` ms
        later, so several changes in a row are fitted once)."""
        if not self.timer.isActive() or delay == 0:
            self.timer.start(delay)

    def _scale_for(self, size):
        room = self.room()
        if size.width() <= 0 or size.height() <= 0:
            return 1.0
        return min((room.width() + self.covered) / size.width(), room.height() / size.height())

    def fit(self):
        """Scale the page to fill the window; a page that can arrange itself
        (column_choices, set_column_max) takes the arrangement that can be shown largest."""
        if hasattr(self.widget, "column_choices"):
            best = None
            for n in self.widget.column_choices():
                self.widget.set_column_max(n)
                self.widget.layout().activate()
                scale = min(self.MAX_SCALE, self._scale_for(self.widget.layout().sizeHint()))
                if best is None or scale > best[0] + 0.01:  # (a tie: the first choice)
                    best = (scale, n)
            if best is not None:
                self.widget.set_column_max(best[1])
        if hasattr(self.widget, "set_tile_width"):
            self._widen()
        self._shade()
        self.widget.layout().activate()
        size = self.widget.layout().sizeHint()
        scale = max(self.MIN_SCALE, min(self.MAX_SCALE, self._scale_for(size)))
        self.fitted_for = self.room()
        if (size, scale * self.zoom) == getattr(self, "fitted", None) and \
                self.widget.size() == size:
            return  # (as it is: the page is not drawn again, its tiles' cache kept)
        # (the widget can be at another size, after tiles were added or taken away: not
        # resized, its tiles are left outside the view and the page shows blank)
        self.fitted = (size, scale * self.zoom)
        self.widget.resize(size)
        self.scene().setSceneRect(QRectF(0, 0, size.width(), size.height()))
        self.scale_now = scale
        self.resetTransform()
        self.scale(self.scale_now * self.zoom, self.scale_now * self.zoom)
        self.viewport().update()  # (all of it: the gaps between tiles too, not only the tiles)

    def _widen(self):
        """The amplifier tiles as wide as fills the page's width at the scale its height
        allows (up to WIDEST times TILE_W): the page's empty sides used. The page's width
        grows in straight lines with the tiles' width, so a few tries find it (each try lays
        every tile out again)."""
        def page(width):
            self.widget.set_tile_width(width)
            self.widget.layout().activate()
            return self.widget.layout().sizeHint()
        low, high = TILE_W, int(TILE_W * WIDEST)
        size = page(low)
        room = self.room()
        scale = max(self.MIN_SCALE, min(  # (the scale fit() will take)
            self.MAX_SCALE, (room.width() + self.covered) / max(1, size.width()),
            room.height() / max(1, size.height())))
        across = (room.width() + self.covered - 4) / scale  # (the width the page may take:
        # a little short of the edge, so no scroll bar comes and goes)
        low_w, high_w = size.width(), page(high).width()
        if high_w <= across:
            return  # (the widest fits)
        for _ in range(8):
            if high - low <= 4 or high_w <= low_w:
                break
            guess = low + int((across - low_w) * (high - low) / (high_w - low_w))
            guess = max(low + 1, min(high - 1, guess))
            width = page(guess).width()
            if width > across:
                high, high_w = guess, width
            else:
                low, low_w = guess, width
                if across - width < 4:
                    break
        self.widget.set_tile_width(low)

    def mousePressEvent(self, event):
        """A press beside the page (outside its widget): `background`."""
        if event.button() == Qt.LeftButton and self.itemAt(event.position().toPoint()) is None:
            self.background.emit()
        super().mousePressEvent(event)

    def zoom_by(self, factor, at=None):
        """Zoom in (factor > 1) or out, around the pointer (or the point `at` in the
        viewport: a touch screen pinch's center), within ZOOM_MIN to ZOOM_MAX."""
        zoom = max(self.ZOOM_MIN, min(self.ZOOM_MAX, self.zoom * factor))
        if abs(zoom - self.zoom) < 1e-4:
            return
        step = zoom / self.zoom
        self.zoom = zoom
        if at is None:
            self.scale(step, step)
            return
        point = self.mapToScene(at)  # (kept under the fingers)
        self.setTransformationAnchor(QGraphicsView.NoAnchor)
        self.scale(step, step)
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        moved = self.mapFromScene(point) - at
        self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() + moved.x())
        self.verticalScrollBar().setValue(self.verticalScrollBar().value() + moved.y())

    def wheelEvent(self, event):
        """Scroll to move; with Ctrl / Cmd held (or a Windows trackpad pinch), zoom."""
        if event.modifiers() & (Qt.ControlModifier | Qt.MetaModifier):
            delta = event.angleDelta().y() or event.angleDelta().x()
            self.zoom_by(1.0015 ** delta)
            return
        super().wheelEvent(event)

    def paintEvent(self, event):
        start = time.monotonic()
        super().paintEvent(event)
        self.paint_s = time.monotonic() - start  # (how long the page took to draw)

    def viewportEvent(self, event):
        """A pinch on a Mac trackpad: zoom."""
        if event.type() == QEvent.NativeGesture and \
                event.gestureType() == Qt.ZoomNativeGesture:
            self.zoom_by(1 + event.value())
            return True
        touch = pinch(self, event)  # (a pinch on a touch screen)
        if touch is not None:
            self.zoom_by(touch[0], touch[1])
            return True
        if event.type() == QEvent.ToolTip:
            self._tooltip(event)
            return True
        return super().viewportEvent(event)

    def _tooltip(self, event):
        """The tooltip of the widget under the pointer, held to that widget's area on the
        screen. (Shown by the proxy, it kept the area in the page's own coordinates: moved
        to another tile, the first tile's tooltip stayed up.)"""
        local = self.proxy.mapFromScene(self.mapToScene(event.pos())).toPoint()
        w = self.widget.childAt(local)
        text, rect = "", QRect()
        if hasattr(w, "tip_at"):  # (a row of meters: the one under the pointer)
            text, rect = w.tip_at(w.mapFrom(self.widget, local))
        while not text and w is not None and w is not self.widget:
            text, rect = w.toolTip(), w.rect()
            if not text:
                w = w.parentWidget()
        if w is None or not text:
            QToolTip.hideText()
            return
        top = QPointF(w.mapTo(self.widget, rect.topLeft()))
        area = self.mapFromScene(self.proxy.mapToScene(QRectF(top, QSizeF(rect.size()))))
        QToolTip.showText(event.globalPos(), text, self.viewport(), area.boundingRect())

    @staticmethod
    def _page_color():
        """The page's background: in Console and Plasma the screen's color, as the map's;
        else the shade under the bar (theme alt)."""
        c = _colors()
        return QColor(c["map_bg"]) if console.on() and not console.classic() else c["alt"]

    def _shade(self):
        """The page's background (_page_color) behind the page and around it: a widget in
        a graphics scene does not take the window's style sheet."""
        alt = self._page_color()
        self.setBackgroundBrush(alt)
        palette = self.widget.palette()
        palette.setColor(self.widget.backgroundRole(), alt)
        self.widget.setPalette(palette)
        self.widget.setAutoFillBackground(True)

    def showEvent(self, event):
        super().showEvent(event)
        shade = self._page_color().name()
        if shade != getattr(self, "shaded", None):  # (the theme changed while it was hidden)
            self.shaded = shade
            self._shade()
            self.fitted = None
            self.proxy.update()  # (its tiles drawn again in the new colors)
        if self.stale:
            self.changed()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # (shown again at the size it was fitted for: as it is, not fitted and drawn again;
        # a scroll bar shown or hidden does not change room(): not fitted again, or the fit
        # and the scroll bar take turns and the tiles jump back and forth)
        if self.room() != getattr(self, "fitted_for", None):
            self.changed()

    def room(self):
        """The room the page is fitted to: the view without its scroll bars."""
        return self.maximumViewportSize()


def amp_groups(amps, profile):
    """The amplifiers in groups as the PA is seen from FOH: ([top row], [second row]), each
    [(title, [device], side)], left to right. Top: the arrays (single-letter zones), stage
    right outward-first then stage left center-first; second: the other zones under their
    side, the subs nearest the center; amplifiers the naming convention does not read last,
    in one group (side "other")."""
    groups, other = {}, []
    for d in amps:
        read = colorcode.amp_label(d.get("original_name") or d["name"], profile)
        if not read or (read["spare"] and not read.get("zone_code")):
            other.append(d)
            continue
        groups.setdefault((read.get("zone_code") or "", read["side"]), []).append(d)
    rows = ([], [])
    zones = (profile or {}).get("zones") or {}

    def rank(key):
        """Out from the center: the arrays A, B, C, ...; under them the subs first, then the
        other zones (fills, delays) in name order."""
        sub = bool(re.search(r"\bsub", str(zones.get(key[0]) or ""), re.I) or
                   re.fullmatch(r"SU?B\d*", key[0], re.I))
        return not sub, colorcode.zone_rank(key[0])

    for side in ("SR", None, "SL"):
        keys = sorted((k for k in groups if k[1] == side), key=rank)
        if side == "SR":
            keys = keys[::-1]  # (outward is to the left)
        for key in keys:
            title = "  ·  ".join(x for x in key if x)
            row = rows[0] if len(key[0]) == 1 else rows[1]
            row.append((title, sorted(groups[key], key=lambda d: L.natural_key(d["name"])),
                        side))
    if other:
        rows[1].append(("Other", sorted(other, key=lambda d: L.natural_key(d["name"])),
                        "other"))
    return rows


class AmpsView(QWidget):
    """The Amplifiers tab. `resized`: a tile's size changed with a reading."""

    clicked = Signal(str)
    resized = Signal()

    def __init__(self):
        super().__init__()
        self.tiles = {}  # {device id: AmpTile}, those not shown too (problems only)
        self.shown = set()  # (device ids)
        self.layout_key = None  # (the amplifiers and their places last laid out)
        self.grids = []  # [(a group's grid, its tiles)]
        self.column_max = COLUMN_MAX
        self.sides = {}  # {"SR" / None / "SL": its column}
        self.box = QVBoxLayout(self)
        self.box.setContentsMargins(0, 6, 0, 0)
        self.box.setSpacing(10)

    def column_choices(self):
        """The numbers of tiles in a column worth trying (FitView picks the one that fits
        the window best): 1 up to the largest group."""
        return range(1, max([len(t) for _, t in self.grids] + [1]) + 1)

    def set_column_max(self, column_max):
        """Lay every group out again in columns of `column_max` tiles."""
        self.column_max = column_max
        for grid, tiles in self.grids:
            place_tiles(grid, tiles, column_max)
            grid.invalidate()
            panel = grid.parentWidget()
            if panel is not None:
                panel.layout().invalidate()
                panel.updateGeometry()
        self.balance()
        _invalidate(self.box)

    def show_amps(self, amps, profile, codes, style, problems_only, issues=None):
        """Show the amplifiers; True when the tiles were laid out again. When the same
        amplifiers come again in the same places (a new reading of the network), the tiles
        are kept and only their state is updated, so the page is not rebuilt or scaled
        again and the tiles keep their readings."""
        issues = issues or {}
        rows = amp_groups(amps, profile)
        key = (repr([[(t, [d["id"] for d in ds], side) for t, ds, side in row]
                     for row in rows]),
               repr(sorted((i, codes.get(i)) for i in (d["id"] for d in amps))),
               style, problems_only)
        if key == self.layout_key:
            for d in amps:
                tile = self.tiles[d["id"]]
                tile.device, tile.issues = d, list(issues.get(d["id"], ()))
                tile.set_reading({} if tile.live else None)  # (not the scan's older reading)
            if not problems_only or self.shown == {i for i, t in self.tiles.items() if t.key}:
                return False
        self.layout_key = key
        for tile in self.tiles.values():
            if tile.id not in self.shown:
                tile.deleteLater()  # (the shown ones go with their panels)
        _clear(self.box)
        self.tiles = {}
        self.shown = set()
        self.grids = []
        stage = QHBoxLayout()
        stage.setSpacing(0)
        self.sides = {}
        for side in ("SR", None, "SL"):
            widget = QWidget()
            column = QVBoxLayout(widget)
            column.setContentsMargins(0, 0, 0, 0)
            column.setSpacing(10)
            self.sides[side] = widget
        lines, other = {}, None
        for r, row in enumerate(rows):
            for title, devices, side in row:
                tiles = []
                for d in devices:
                    tile = AmpTile(d, codes.get(d["id"]), style, issues.get(d["id"], ()))
                    tile.clicked.connect(self.clicked)
                    tile.resized.connect(self.resized)
                    self.tiles[d["id"]] = tile
                    if not problems_only or tile.key:
                        tiles.append(tile)
                        self.shown.add(d["id"])
                    else:  # (kept, not shown: read, so its problems are counted)
                        tile.setParent(self)
                        tile.hide()
                if not tiles:
                    continue
                if side == "other":  # (in a row under the stage, not in columns)
                    other, grid = _group(title, [], self.column_max)
                    for i, tile in enumerate(tiles):
                        grid.addWidget(tile, i // OTHER_ROW, i % OTHER_ROW,
                                       Qt.AlignTop | Qt.AlignLeft)
                    continue
                panel, grid = _group(title, tiles, self.column_max)
                self.grids.append((grid, tiles))
                line = lines.get((side, r))
                if line is None:
                    line = lines[side, r] = QHBoxLayout()
                    line.setSpacing(16)  # (between zones: wider than between tiles)
                    if side != "SL":  # (stage right and center: against the center)
                        line.addStretch(1)
                    self.sides[side].layout().addLayout(line)
                line.addWidget(panel, 0, Qt.AlignTop)
        for (side, _r), line in lines.items():
            if side != "SR":
                line.addStretch(1)
        for side, widget in self.sides.items():
            widget.layout().addStretch(1)
            if side is None and not any(k[0] is None for k in lines):
                widget.hide()
                continue
            if side == "SL" or (side is None and any(k[0] == "SR" for k in lines)):
                stage.addSpacing(CENTER_GAP)  # (the center of the stage)
            stage.addWidget(widget, 0 if side is None else 1)
        self.box.addLayout(stage)
        if other is not None:
            line = QHBoxLayout()
            line.addWidget(other, 0, Qt.AlignTop)
            line.addStretch(1)
            self.box.addLayout(line)
        self.box.addStretch(1)
        self.balance()
        return True

    def set_tile_width(self, width):
        for tile in self.tiles.values():
            tile.set_tile_width(width)
        for grid, _ in self.grids:
            grid.invalidate()
            panel = grid.parentWidget()
            if panel is not None:
                panel.layout().invalidate()
                panel.updateGeometry()
        self.balance()
        _invalidate(self.box)

    def balance(self):
        """Stage right and stage left as wide as each other, so the center of the stage is
        the center of the page."""
        sides = [self.sides.get(k) for k in ("SR", "SL") if self.sides.get(k) is not None]
        for widget in sides:
            widget.setMinimumWidth(0)
            _invalidate(widget.layout())
        width = max([w.sizeHint().width() for w in sides] + [0])
        for widget in sides:
            widget.setMinimumWidth(width)


class ReceiversView(QWidget):
    """The Wireless tab: a tile per receiver, in rows."""

    clicked = Signal(str)

    def __init__(self):
        super().__init__()
        self.tiles = {}  # {device id: ReceiverTile}, those not shown too (problems only)
        self.shown = []  # [ReceiverTile] in name order
        self.layout_key = None
        self.per_row = 3
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 6, 0, 0)
        self.grid.setSpacing(10)
        self.grid.setAlignment(Qt.AlignLeft | Qt.AlignTop)

    def column_choices(self):
        """Tiles in a row worth trying (FitView picks the one that fits best; of two as
        large, the one with more in a row)."""
        return range(max(len(self.shown), 1), 0, -1)

    def set_column_max(self, per_row):
        self.per_row = per_row
        for tile in self.shown:
            self.grid.removeWidget(tile)
        for i, tile in enumerate(self.shown):
            self.grid.addWidget(tile, i // per_row, i % per_row, Qt.AlignLeft | Qt.AlignTop)
        self.grid.invalidate()

    def show_receivers(self, devices, problems_only, issues=None):
        """Show the receivers; True when the tiles were laid out again (the same receivers
        again: only their state is updated, as the amplifiers' are)."""
        issues = issues or {}
        key = ([d["id"] for d in devices], problems_only)
        if key == self.layout_key:
            for d in devices:
                tile = self.tiles[d["id"]]
                tile.device, tile.issues = d, list(issues.get(d["id"], ()))
                tile.set_reading({} if tile.live else None)
            if not problems_only or {t.id for t in self.shown} == \
                    {i for i, t in self.tiles.items() if t.key}:
                return False
        self.layout_key = key
        for tile in self.tiles.values():
            tile.hide()
            tile.deleteLater()
        self.tiles, self.shown = {}, []
        for d in devices:
            tile = ReceiverTile(d, issues.get(d["id"], ()))
            tile.clicked.connect(self.clicked)
            tile.setParent(self)
            self.tiles[d["id"]] = tile
            if not problems_only or tile.key:
                self.shown.append(tile)
            else:
                tile.hide()
        self.set_column_max(self.per_row)
        return True


class SwitchTile(Tile):
    """One switch: a title bar (its name, model and address; in PA View its cable tape
    colors, as on the map, else the switch color) and its ports as on its front (the
    faceplate in Config, without its panel and key). Its problems in the tooltip: the ports
    show them, the outline stays plain. Click on a port: that port in the Details panel;
    double-click on its title bar: its page in Config."""

    portClicked = Signal(str, str)  # switch id, ifIndex
    cleared = Signal()  # a click off its ports

    def __init__(self, switch, model, colors, issues=(), code=None, style="split"):
        device = dict(switch, ips=[switch.get("ip")] if switch.get("ip") else [])
        super().__init__(device, code, style, issues)
        if not self.tape:
            self.kind = "switch"
        self.setCursor(Qt.ArrowCursor)
        self.box.setContentsMargins(0, HEAD + 2, 0, 4)
        self.faceplate = switches.Faceplate(key=False, body=False)
        self.faceplate.show_switch(switch, switches.connected_ports(model, switch), colors)
        self.faceplate.setFixedWidth(int(self.faceplate.panel_width))
        self.faceplate.portClicked.connect(lambda index: self.portClicked.emit(self.id, index))
        self.box.addWidget(self.faceplate)
        self.setFixedWidth(int(self.faceplate.panel_width))
        self.set_switch(switch, issues)

    def head_height(self):
        return HEAD  # (its ports under the bar: two rows always)

    def subtitle(self):
        return " · ".join(x for x in (self.device.get("model") or "",
                                      self.device.get("ip") or "") if x)

    def set_switch(self, switch, issues=()):
        """Its problems again (a new scan): in the tooltip, not on the tile."""
        self.issues = list(issues)
        severity, text = _worst(self.issues)
        self.problem = severity if severity in ("error", "warning") else None
        tip = "Double-click the title bar to open %s in Config" % switch["name"]
        self.setToolTip(tip + ("\n" + without_name(text, switch["name"]) if text else ""))
        self.update()

    def mousePressEvent(self, event):
        """Off a port (a port is the faceplate's own): the port shown is cleared."""
        if event.button() == Qt.LeftButton:
            self.cleared.emit()

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.LeftButton and event.position().y() < HEAD:
            self.clicked.emit(self.device["id"])


class SwitchesView(QWidget):
    """The Switches tab: a tile per switch (its ports as on its front), in rows, then the key
    for them all; with `table`, the table of switches under them."""

    clicked = Signal(str)
    portClicked = Signal(str, str)
    cleared = Signal()  # a click off every port: no port shown

    def __init__(self, table=None):
        super().__init__()
        self.tiles = {}
        self.shown = []
        self.layout_key = None
        self.row_width = None
        self.rates = {}  # {switch id: {ifIndex: [in, out]}} (bits/s)
        self.blink = QTimer(self)  # (the ports' activity lights: Settings → Port lights blink)
        self.blink.setInterval(70)
        self.blink.timeout.connect(self._flicker)
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 6, 0, 0)
        box.setSpacing(10)
        # The tiles in rows, left to right, a new row when the next would pass row_width
        # (switches differ in width: a grid's columns would all take the widest's).
        self.rows = QVBoxLayout()
        self.rows.setSpacing(GAP)
        box.addLayout(self.rows)
        self.key = switches.FaceplateKey()
        box.addWidget(self.key)
        if table is not None:
            box.addWidget(table)
        box.addStretch(1)

    def set_blink(self, on):
        """The ports' lights blink with their traffic, as on a switch (Settings)."""
        if on:
            self.blink.start()
        else:
            self.blink.stop()
            for tile in self.tiles.values():
                tile.faceplate.dark = set()
                tile.faceplate.update()

    def set_rates(self, rates):
        self.rates = rates or {}
        self._activity()

    def _activity(self):
        for sid, tile in self.tiles.items():
            tile.faceplate.activity = {port: sum(v or 0 for v in rx_tx)
                                       for port, rx_tx in (self.rates.get(sid) or {}).items()}

    def _flicker(self):
        if not self.isVisible():
            return
        for tile in self.shown:
            if tile.isVisible():
                tile.faceplate.flicker()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.clear_port()

    def clear_port(self):
        """No port highlighted, and `cleared` (the Details panel lets it go)."""
        self._only(None)
        self.cleared.emit()

    def _only(self, keep):
        """The port highlight on tile `keep` only (None: on none)."""
        for tile in self.tiles.values():
            if tile is not keep:
                tile.faceplate.select(None)

    def column_choices(self):
        """The row widths to try (FitView.fit): each run of tiles side by side, widest
        first."""
        widths = [t.sizeHint().width() for t in self.shown]
        if not widths:
            return [0]
        runs = {sum(widths[i:j]) + GAP * (j - i - 1)
                for i in range(len(widths)) for j in range(i + 1, len(widths) + 1)}
        return sorted((w for w in runs if w >= max(widths)), reverse=True)

    def set_column_max(self, width):
        """Lay the tiles out in rows no wider than `width` (px)."""
        self.row_width = width
        while self.rows.count():
            row = self.rows.takeAt(0).layout()
            while row is not None and row.count():
                row.takeAt(0)
        row, used = None, 0
        for tile in self.shown:
            w = tile.sizeHint().width()
            if row is None or (used and used + GAP + w > width):
                row = QHBoxLayout()
                row.setSpacing(GAP)
                row.setAlignment(Qt.AlignLeft | Qt.AlignTop)
                self.rows.addLayout(row)
                used = 0
            row.addWidget(tile, 0, Qt.AlignTop)
            used += (GAP if used else 0) + w
        for i in range(self.rows.count()):
            self.rows.itemAt(i).layout().addStretch(1)
        self.rows.invalidate()

    def show_switches(self, model, colors, problems_only, issues=None, codes=None,
                      style="split"):
        """Show the switches; True when the tiles were laid out again. `codes`: PA View's
        color code for each switch ({switch id: {"tape": [hex]}}), or None."""
        issues, codes = issues or {}, codes or {}
        found = sorted(model.get("switches") or [], key=lambda s: L.natural_key(s["name"]))
        found = [s for s in found if s.get("ports")]
        key = ([(s["id"], sorted((s.get("ports") or {}).keys())) for s in found],
               problems_only, sorted((k, tuple(v.get("tape") or ())) for k, v in codes.items()),
               style)
        if key == self.layout_key:
            for sw in found:
                self.tiles[sw["id"]].set_switch(sw, issues.get(sw["id"], ()))
            return False
        self.layout_key = key
        for tile in self.tiles.values():
            tile.hide()
            tile.deleteLater()
        self.tiles, self.shown = {}, []
        for sw in found:
            tile = SwitchTile(sw, model, colors, issues.get(sw["id"], ()), codes.get(sw["id"]),
                              style)
            tile.clicked.connect(self.clicked)
            tile.portClicked.connect(self.portClicked)
            tile.portClicked.connect(lambda _sid, _i, tile=tile: self._only(tile))
            tile.cleared.connect(self.clear_port)
            tile.setParent(self)
            self.tiles[sw["id"]] = tile
            if not problems_only or tile.problem:
                self.shown.append(tile)
            else:
                tile.hide()
        self.key.show_key(found, colors)
        self._activity()
        self.set_column_max(self.row_width or max(self.column_choices()))
        return True


def _invalidate(layout):
    """A layout and every layout in it: their sizes asked again."""
    for i in range(layout.count()):
        item = layout.itemAt(i)
        if item.layout() is not None:
            _invalidate(item.layout())
        elif item.widget() is not None and item.widget().layout() is not None:
            _invalidate(item.widget().layout())
    layout.invalidate()


def _clear(layout):
    """Empty a layout: its widgets hidden at once (deleted once the event loop runs)."""
    while layout.count():
        item = layout.takeAt(0)
        if item.widget():
            item.widget().hide()
            item.widget().deleteLater()
        elif item.layout():
            _clear(item.layout())


def place_tiles(grid, tiles, column_max):
    """A group's tiles in columns of `column_max`, in rack order down each column."""
    for tile in tiles:
        grid.removeWidget(tile)
    for i, tile in enumerate(tiles):
        grid.addWidget(tile, i % column_max, i // column_max,
                       Qt.AlignTop | Qt.AlignLeft)  # (tops in line across a row)


def _group(title, tiles, column_max=COLUMN_MAX):
    """A zone's amplifiers under its title (a section heading, no box around them: the tiles
    are boxes already), in columns of `column_max`; returns (the group, its grid)."""
    panel = QWidget()
    box = QVBoxLayout(panel)
    box.setContentsMargins(0, 0, 0, 0)
    box.setSpacing(4)
    heading = QLabel(title.upper())
    heading.setStyleSheet("color: %s; font-weight: 600;" % _colors()["muted"].name())
    box.addWidget(heading)
    grid = QGridLayout()
    grid.setSpacing(6)
    place_tiles(grid, tiles, column_max)
    box.addLayout(grid)
    box.addStretch(1)
    return panel, grid


class Table(QTableView):
    """A list of devices as a table, in the window's style (alternate rows, no grid): the
    first column bold; a problem cell in its severity's color; a device just found flashes.
    Double-click a row: `clicked(device id)`."""

    clicked = Signal(str)

    def __init__(self):
        super().__init__()
        self.data = QStandardItemModel(self)
        self.setModel(self.data)
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.setSelectionMode(QAbstractItemView.SingleSelection)
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.setAlternatingRowColors(True)
        self.setShowGrid(False)
        self.setWordWrap(False)
        self.setFrameShape(QFrame.NoFrame)
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(24)
        self.horizontalHeader().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        tablefit.fit(self)
        self.doubleClicked.connect(self._open)
        self.ids = []
        NewDevices.shared().beat.connect(self._beat)

    def _open(self, index):
        item_id = self.ids[index.row()] if 0 <= index.row() < len(self.ids) else None
        if item_id:
            self.clicked.emit(item_id)

    def show_rows(self, headers, rows):
        """rows: [(device id, [cell text], {column: severity})]. The same devices again: the
        cells are changed in place (the selection and scroll position kept)."""
        shape = (list(headers), [r[0] for r in rows], [len(r[1]) for r in rows])
        if shape != getattr(self, "shape", None):
            self.shape = shape
            empty_model(self.data)
            self.data.setHorizontalHeaderLabels(list(headers))
            for _item_id, cells, _marks in rows:
                self.data.appendRow([QStandardItem() for _ in cells])
            self.ids = [r[0] for r in rows]
        for r, (_item_id, cells, marks) in enumerate(rows):
            for i, text in enumerate(cells):
                self._cell(self.data.item(r, i), i, text, marks)
        self._beat()
        if getattr(self, "fitter", None) is not None:
            self.fitter.schedule()

    def _cell(self, item, column, text, marks):
        """One cell: cut short at STATUS_MAX (the rest in its tooltip), the name bold, a
        problem in its severity's color."""
        item.setText(text if len(text) <= STATUS_MAX else
                     text[:STATUS_MAX - 1].rstrip() + "…")
        item.setToolTip(text if len(text) > STATUS_MAX else
                        "Double-click to open its page in Config" if column == 0 else "")
        font = QFont()
        font.setBold(column == 0)
        item.setFont(font)
        severity = marks.get(column)
        item.setData(QBrush(_colors()[severity]) if severity in ("error", "warning") else None,
                     Qt.ForegroundRole)

    def _beat(self):
        """The rows of devices just found tinted (NewDevices), on the shared beat."""
        new = NewDevices.shared()
        tint = QBrush(NewDevices.tint(_colors()["info"]))
        for r, item_id in enumerate(self.ids):
            brush = tint if item_id and new.has(item_id) else None
            for i in range(self.data.columnCount()):
                item = self.data.item(r, i)
                if item is not None and item.data(Qt.BackgroundRole) != brush:
                    item.setData(brush, Qt.BackgroundRole)


def without_name(text, name):
    """A problem's text without the device's name in front ("SW-1: ..." → "..."), its first
    letter in capitals."""
    for lead in (name + ": ", name + " "):
        if text.startswith(lead):
            text = text[len(lead):]
            break
    return text[:1].upper() + text[1:]


def dante_errors(device):
    """(errors, late packets) of a Dante device: the receive and transmit errors on its
    ports (Dante status), the late timestamps on its stream inputs (Milan counters); None
    for one it does not report."""
    ports = device.get("port_errors")
    errors = sum(ports.values()) if isinstance(ports, dict) else None
    streams = (((device.get("avb") or {}).get("counters") or {}).get("streams_in")) or {}
    late = sum(int(c.get("late_timestamp") or 0) for c in streams.values()) \
        if streams else None
    return errors, late


class MonitoringPage(QWidget):
    """The Monitoring page: a tab per device type (TABS)."""

    deviceActivated = Signal(str)  # a device or switch id: its Controls page in Config
    portSelected = Signal(str, str)  # a switch id and port (ifIndex): the Details panel
    portCleared = Signal()  # a click off the ports: the port no longer shown
    # (a Powersoft amp's problems from its live health reading: device id, [(severity, text)];
    # None when its reading stops)
    healthProblems = Signal(str, object)

    def __init__(self):
        super().__init__()
        self.model = None
        self.profile = None
        self.codes = {}
        self.style = "split"
        self.switch_codes, self.switch_style = {}, "split"
        self.lives = []
        self.rates = {}  # {switch id: {port: [in, out]}} (bits/s): the latest traffic
        self._total = {name: 0 for name in TABS}  # (devices of each table's kind)
        self._current = 0
        self.ps_login = lambda ip: ("powersoft", "powersoft")
        self.la_logins = lambda ip: []
        self.bridge = _Bridge()
        self.bridge.reading.connect(self._reading)
        # The readings, applied together once a frame: each device's reader sends on its
        # own, and drawing the page for each one (30 amplifiers, 10 times a second) is more
        # than the window can draw.
        self.pending = {}
        self.frame = QTimer(self)
        self.frame.setSingleShot(True)
        self.frame.setInterval(FRAME_MS)
        self.frame.timeout.connect(self._apply_readings)
        # The top bar (the page bar strip, a line under it), then the tabs' contents in the
        # shade under a bar (#pagebody).
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        bar = PageBar()
        outer.addWidget(bar)
        body = QWidget()
        body.setObjectName("pagebody")
        body.setAttribute(Qt.WA_StyledBackground, True)
        outer.addWidget(body, 1)
        box = QVBoxLayout(body)
        self.body_box = box  # (its margins: set_screen_edges)
        box.setContentsMargins(*BODY_MARGINS)
        box.setSpacing(8)
        # The tabs centered on the page (between the device list and Details when they are
        # open); the Show list at the left and the problem count at the right. Only when the
        # page is too narrow do they move off center.
        top = QHBoxLayout()
        top.setSpacing(10)
        self.show_side = QWidget()
        left = QHBoxLayout(self.show_side)
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(8)
        left.addWidget(QLabel("Show"))
        self.show_box = QComboBox()
        self.show_box.addItem("All Devices", False)
        self.show_box.addItem("Problems Only", True)
        self.show_box.currentIndexChanged.connect(lambda _=None: self.refresh())
        left.addWidget(self.show_box)
        self.hide_names = QPushButton("Condense")
        self.hide_names.setCheckable(True)
        self.hide_names.setToolTip("Channel numbers only under the meters, the meters taller; "
                                   "each name stays in its tooltip")
        self.hide_names.toggled.connect(self._hide_names)
        self.hide_names.setStyleSheet(TOGGLE_STYLE)
        self.hide_names.setFocusPolicy(Qt.NoFocus)  # (no focus ring: toggles, as the tabs)
        left.addWidget(self.hide_names)
        top.addWidget(self.show_side)
        self.tabs_pad = QSpacerItem(0, 0, QSizePolicy.Fixed, QSizePolicy.Minimum)
        top.addItem(self.tabs_pad)
        self.tabs = Segmented([(t, "") for t in TABS], 0)
        self.tabs.changed.connect(self._tab)
        top.addWidget(self.tabs)
        top.addStretch(1)
        self.count = QLabel()
        self.count.setMinimumWidth(self.count.fontMetrics().horizontalAdvance("999 problems"))
        self.count.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        top.addWidget(self.count)
        self.top, self.page_bar = top, bar
        # The width of the Details panel beside the page (the window sets it; 0: closed).
        self.covered_width = lambda: 0
        # Too narrow for one row (Details open on a small screen): the tabs on a row of their
        # own under it, centered.
        lines = QVBoxLayout()
        lines.setSpacing(6)
        lines.addLayout(top)
        self.tabs_line = QHBoxLayout()
        lines.addLayout(self.tabs_line)
        bar.row.addLayout(lines)
        self.stack = QStackedWidget()
        self.amps = AmpsView()
        channelnames.notifier.changed.connect(self._names_changed)
        self.amps.clicked.connect(self.deviceActivated)
        self.amps.resized.connect(lambda: self.amps_view.changed(SETTLE_MS))
        self.amps_empty = EmptyState("No amplifiers", "Powersoft and L-Acoustics amplifiers "
                                     "show here after a scan finds them.")
        self.receivers = ReceiversView()
        self.receivers.clicked.connect(self.deviceActivated)
        self.receivers_empty = EmptyState(
            "No wireless receivers", "Shure ULX-D, QLX-D, SLX-D and Axient Digital, and "
            "Sennheiser EW-DX receivers show here after a scan finds them.")
        self.tables = {name: Table() for name in ("Intercom", "Dante")}
        for table in self.tables.values():
            table.clicked.connect(self.deviceActivated)
        # The Dante tab: the preamps read over Yamaha RCP as tiles, then the table.
        self.preamps = PreampsView()
        self.preamps.clicked.connect(self.deviceActivated)
        self.dante_page = QWidget()
        dante_box = QVBoxLayout(self.dante_page)
        dante_box.setContentsMargins(0, 0, 0, 0)
        dante_box.setSpacing(10)
        dante_box.addWidget(self.preamps)
        dante_box.addWidget(self.tables["Dante"], 1)
        self.switches = SwitchesView()
        self.switches.clicked.connect(self.deviceActivated)
        self.switches.portClicked.connect(self.portSelected)
        self.switches.cleared.connect(self.portCleared)
        self.amps_view = FitView(self.amps)
        self.receivers_view = FitView(self.receivers, max_scale=1.5)
        self.switches_view = FitView(self.switches, max_scale=1.5)
        self.switches_view.background.connect(self.switches.clear_port)
        from .rtaview import RtaPanel
        self.rta = RtaPanel()  # (the RTA tab: the input read only while it runs)
        self.rta_page = QWidget()
        rta_box = QVBoxLayout(self.rta_page)
        rta_box.setContentsMargins(10, 8, 10, 10)
        rta_box.addWidget(self.rta)
        for widget in (self.amps_view, self.amps_empty, self.receivers_view,
                       self.receivers_empty, self.tables["Intercom"], self.dante_page,
                       self.switches_view, self.rta_page):
            self.stack.addWidget(widget)
        box.addWidget(self.stack, 1)
        # Zoom Out, Zoom In and Zoom to Fit at the top right of the tiles, as on the map (the
        # window draws the icons in its theme).
        self.body = body
        self.buttons = QFrame(body)
        self.buttons.setObjectName("zoom")  # (the name the style sheet uses)
        row = QHBoxLayout(self.buttons)
        row.setContentsMargins(2, 2, 2, 2)
        row.setSpacing(0)
        self.zoom_buttons = {}  # icon name -> button
        for icon, tip, slot in (("minus", "Zoom Out (Ctrl/⌘ −)", lambda: self.zoom(0.8)),
                                ("plus", "Zoom In (Ctrl/⌘ +)", lambda: self.zoom(1.25)),
                                ("fit", "Zoom to Fit (Ctrl/⌘ 0)", self.zoom_to_fit)):
            button = QToolButton(self.buttons)
            button.setToolTip(tip)
            button.setAccessibleName(tip.split(" (")[0])
            button.setAutoRaise(True)
            button.setFocusPolicy(Qt.NoFocus)
            button.setFixedSize(26, 22)
            button.setIconSize(QSize(16, 16))
            button.clicked.connect(slot)
            row.addWidget(button)
            self.zoom_buttons[icon] = button
        body.installEventFilter(self)
        self.stack.currentChanged.connect(self._place_buttons)
        # The note is a bar over the bottom of the page (not in the layout): the tiles keep
        # their size when it is hidden.
        self.note = QLabel("Click a device to open its Controls page in Config", body)
        self.note.setObjectName("floatNote")
        self.note.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.note.setStyleSheet(NOTE_STYLE % {k: v.name() for k, v in _colors().items()})
        # (Hidden a few seconds after the page is first shown: the room goes to the tiles.)
        self.note_timer = QTimer(self)
        self.note_timer.setSingleShot(True)
        self.note_timer.timeout.connect(self.note.hide)
        self.offline = False  # (Work Offline: no device is read live)
        self._tab(0)

    # --- the model -------------------------------------------------------------------------

    def set_screen_edges(self, on):
        """Console, Plasma and Classic: the screen out to the page's edges (no margin of
        chassis around it); Flat: the page's margins."""
        self.body_box.setContentsMargins(*((0, 0, 0, 0) if on else BODY_MARGINS))
        # (the tiles kept off the screen's edges, inside it instead)
        for page in (self.amps, self.receivers, self.switches):
            box = page.layout()
            if not hasattr(page, "own_margins"):
                page.own_margins = box.contentsMargins()
            m = page.own_margins
            pad = SCREEN_PAD if on else 0
            box.setContentsMargins(m.left() + pad, m.top() + pad, m.right() + pad,
                                   m.bottom() + pad)
        for view in (self.amps_view, self.receivers_view, self.switches_view):
            view.changed()

    def set_model(self, model, profile=None, codes=None, style="split", switch_codes=None,
                  switch_style="split"):
        """A new map: its devices, the naming profile (zones and sides), the amplifiers'
        cable tape ({device id: {"tape": [hex], "label"}}) and the tape style; the switches'
        cable tape and its style as the map draws them (PA View), or None."""
        self.model, self.profile, self.codes = model, profile, codes or {}
        self.rta.set_model(model)
        self.switch_codes, self.switch_style = switch_codes or {}, switch_style
        self.style = style if style in dict(TAPE_STYLES) else "split"
        self.refresh()

    def set_rates(self, rates):
        """The switches' current traffic ({switch id: {port: [in, out]}}, bits/s)."""
        self.rates = rates
        self.switches.set_rates(rates)

    def wireless_receivers(self):
        return sorted((d for d in (self.model or {}).get("devices") or [] if d.get("wireless")),
                      key=lambda d: L.natural_key(d["name"]))

    def preamps_found(self):
        return sorted((d for d in (self.model or {}).get("devices") or []
                       if (d.get("rcp") or {}).get("settings")),
                      key=lambda d: L.natural_key(d["name"]))

    def set_suppressed(self, keys):
        """Errors → Suppress: the issues not shown ({(text, device id)}), on the tiles and in
        the problem count, from the scan and from the live readings."""
        Tile.suppressed = frozenset(keys)
        self.refresh()

    def _issues(self):
        issues = {}
        for issue in (self.model or {}).get("issues") or []:
            if (issue.get("text"), issue.get("device")) in Tile.suppressed:
                continue
            for key in ("device", "switch"):
                if issue.get(key):
                    issues.setdefault(issue[key], []).append((issue["severity"],
                                                              issue["text"]))
        return issues

    def amplifiers(self):
        return [d for d in (self.model or {}).get("devices") or []
                if d.get("unica") is not None or d.get("lacoustics") or
                d.get("kind") == "amplifier" or (d.get("role") or "").lower() == "amplifier"]

    def refresh(self):
        """Fill every tab again from the model."""
        problems_only = bool(self.show_box.currentData())
        issues = self._issues()
        amps = self.amplifiers()
        laid_out = self.amps.show_amps(amps, self.profile, self.codes, self.style,
                                       problems_only, issues)
        if laid_out:
            self.amps_view.changed()
        receivers = self.wireless_receivers()
        if self.receivers.show_receivers(receivers, problems_only, issues):
            self.receivers_view.changed()
            laid_out = True
        self.preamps.show_preamps(self.preamps_found(), problems_only, issues)
        counts = [len(amps), len(receivers)]
        for name in ("Intercom", "Dante"):
            headers, rows = self._dante(issues, problems_only) if name == "Dante" else \
                self._intercom(problems_only)
            self.tables[name].show_rows(headers, rows)
            counts.append(self._total[name])
        if self.switches.show_switches(self.model or {}, _colors(), problems_only, issues,
                                       self.switch_codes, self.switch_style):
            self.switches_view.changed()
        self._total["Switches"] = len(self.switches.tiles)
        counts.append(self._total["Switches"])
        for button, name, n in zip(self.tabs.buttons, TABS, counts):
            button.setText("%s (%d)" % (name, n) if n else name)
        self._place_tabs()
        self._issues_now = issues
        self._count(force=True)
        if laid_out:  # (the same devices: their live readings go on)
            self._tab(self._current)

    def _count(self, force=False):
        """The page's problem count (top right): the tiles with a problem (their live
        readings' too) and the map's other issues."""
        issues = getattr(self, "_issues_now", {})
        tiles = list(self.amps.tiles.values()) + list(self.receivers.tiles.values()) + \
            list(self.switches.tiles.values()) + list(self.preamps.tiles.values())
        tile_ids = {t.id for t in tiles}
        bad = sum(1 for tile in tiles if tile.key or getattr(tile, "problem", None))
        bad += sum(1 for k, i in issues.items()
                   if k not in tile_ids and _worst(i)[0] in ("error", "warning"))
        text = "%d problem%s" % (bad, "" if bad == 1 else "s") if bad else "No problems"
        if force or text != self.count.text():
            self.count.setText(text)
            self.count.setStyleSheet("color: %s;" % _colors()["warning" if bad else
                                                              "muted"].name())

    def _intercom(self, problems_only):
        rows, total = [], 0
        for d in sorted((self.model or {}).get("devices") or [],
                        key=lambda d: L.natural_key(d["name"])):
            data = d.get("comms")
            if not data:
                continue
            total += 1
            found = comms.problems(d["name"], data)
            severity, text = _worst(found)
            if problems_only and severity not in ("error", "warning"):
                continue
            rows.append((d["id"], [d["name"], d.get("model") or data.get("system") or "",
                                   (d.get("ips") or [""])[0],
                                   "%d" % len(data.get("beltpacks") or []),
                                   without_name(text, d["name"]) if text else "OK"],
                         {4: severity}))
        self._total["Intercom"] = total
        return ["Device", "Model", "Address", "Beltpacks", "Status"], rows

    def _dante(self, issues, problems_only):
        flows = (self.model or {}).get("flows") or []
        rows, total = [], 0
        for d in sorted((self.model or {}).get("devices") or [],
                        key=lambda d: L.natural_key(d["name"])):
            if not d.get("dante"):
                continue
            total += 1
            severity, text = _worst(issues.get(d["id"]))
            errors, late = dante_errors(d)
            if errors or late:
                severity = severity if severity == "error" else "warning"
            if problems_only and severity not in ("error", "warning"):
                continue
            role = ((d.get("clock") or {}).get("role") or "").capitalize()
            latency = d.get("latency_ms")
            tx = sum(1 for f in flows if f.get("tx") == d["id"])
            rx = sum(1 for f in flows if f.get("rx") == d["id"])
            shown = severity in ("error", "warning") and text
            rows.append((d["id"], [
                d["name"], role or "—", "%g ms" % latency if latency is not None else "—",
                "%d tx  ·  %d rx" % (tx, rx),
                "—" if errors is None else "%d" % errors,
                "—" if late is None else "%d late" % late if late else "0",
                without_name(text, d["name"]) if shown else "Online"],
                {4: "error" if errors else None, 5: "error" if late else None,
                 6: severity if shown else None}))
        self._total["Dante"] = total
        return ["Device", "Clock", "Latency", "Flows", "Errors", "Packets", "Status"], rows

    # --- tabs and live readings ------------------------------------------------------------

    def _tab(self, index):
        self._current = index
        name = TABS[index]
        if name == "Amplifiers":
            self.stack.setCurrentIndex(0 if self.amps.tiles else 1)
        elif name == "Wireless":
            self.stack.setCurrentIndex(2 if self.receivers.tiles else 3)
        else:
            self.stack.setCurrentIndex(4 + TABS.index(name) - 2)
        self.note.setText(NOTES.get(name, NOTES["Amplifiers"]))
        if self.offline:  # (offline: no note; the window's title says it)
            self.note.hide()
        self._place_buttons()
        self._start()

    def set_offline(self, on):
        """Work Offline: no device is read live (the tiles show the map's last readings);
        back online, the shown tab is read live again."""
        on = bool(on)
        if on == self.offline:
            return
        self.offline = on
        self._stop()
        for tile in self.amps.tiles.values():
            tile.read_error = None
            tile.set_reading(None)
        self.note.setText(NOTES.get(TABS[self._current], NOTES["Amplifiers"]))
        self.note_timer.stop()
        self.note.hide()
        self._place_buttons()
        self._start()

    def eventFilter(self, watched, event):
        if watched is self.body and event.type() == QEvent.Resize:
            self._place_buttons()
            self._place_tabs()
            QTimer.singleShot(0, self, self._place_tabs)  # (again once the layouts have settled)
            self.set_covered(self.covered_width())
        return super().eventFilter(watched, event)

    def _names_changed(self):
        """A channel name edited in Config: the amplifiers' tiles show it."""
        for tile in self.amps.tiles.values():
            tile.set_reading({})

    def set_covered(self, width):
        """The Details panel is open beside the page, `width` wide (0: closed): the tiles keep
        the size they have without it, and scroll under it."""
        for view in (self.amps_view, self.receivers_view, self.switches_view):
            if view.covered != width:
                view.covered = width
                view.changed()

    def _place_tabs(self):
        """The tabs at their full width, centered on the page where it leaves room for that,
        else as near it as the Show list and the problem count allow; on a row of their own
        when the page is too narrow for them beside the two."""
        tabs_w = self.tabs.sizeHint().width()
        self.tabs.setMinimumWidth(tabs_w)
        gap = self.top.spacing()
        side = self.show_side.sizeHint().width() + self.count.minimumWidth()
        # (From the page's own width: in a resize the layouts still have the old one.)
        margins = self.page_bar.row.contentsMargins()
        room = self.width() - margins.left() - margins.right()
        wrap = side + tabs_w + 3 * gap > room
        if wrap != (self.tabs_line.indexOf(self.tabs) >= 0):
            if wrap:
                self.top.removeWidget(self.tabs)
                self.tabs_line.addStretch(1)
                self.tabs_line.addWidget(self.tabs)
                self.tabs_line.addStretch(1)
            else:
                while self.tabs_line.count():
                    self.tabs_line.takeAt(0)
                self.top.insertWidget(self.top.indexOf(self.show_side) + 2, self.tabs)
        pad = 0
        if not wrap:
            center = self.width() / 2.0
            left_end = margins.left() + self.show_side.sizeHint().width() + gap  # (no spacing
            # beside a spacer item)
            right_end = margins.left() + room - self.count.minimumWidth() - gap
            pad = max(0, min(int(center - tabs_w / 2 - left_end),
                             right_end - tabs_w - left_end))
        if pad != self.tabs_pad.sizeHint().width():
            self.tabs_pad.changeSize(pad, 0, QSizePolicy.Fixed, QSizePolicy.Minimum)
            self.top.invalidate()

    def _place_buttons(self, *_args):
        """The zoom buttons EDGE from the top right of the page body, as on the map; hidden
        on a table."""
        self.buttons.setVisible(isinstance(self.stack.currentWidget(), FitView))
        self.buttons.adjustSize()
        self.buttons.move(self.body.width() - self.buttons.width() - EDGE, EDGE)
        self.buttons.raise_()
        # A bar across the bottom of the page, over the tiles (they keep their size).
        self.note.adjustSize()
        self.note.setFixedWidth(self.body.width())
        self.note.move(0, self.body.height() - self.note.height())
        self.note.raise_()

    def zoom(self, factor):
        """Zoom In / Zoom Out on the tab's tiles."""
        view = self.stack.currentWidget()
        if isinstance(view, FitView):
            view.zoom_by(factor)

    def zoom_to_fit(self):
        """Zoom to Fit: the tab's tiles fitted to the window again (the user's zoom undone)."""
        view = self.stack.currentWidget()
        if isinstance(view, FitView):
            view.zoom = 1.0
            view.fit()

    def show_tab(self, name):
        """Show a tab by name ("Wireless")."""
        self.tabs.buttons[TABS.index(name)].setChecked(True)
        self._tab(TABS.index(name))

    def showEvent(self, event):
        super().showEvent(event)
        QTimer.singleShot(0, self, self._place_tabs)  # (resized while hidden: placed again)
        if not self.offline and not self.note.isHidden() and not self.note_timer.isActive():
            self.note_timer.start(NOTE_SECONDS * 1000)
        self._start()

    def hideEvent(self, event):
        super().hideEvent(event)
        self._stop()

    def _start(self):
        """Read the amplifiers live while the Amplifiers tab is shown, the receivers while
        the Wireless tab is, the preamps while the Dante tab is."""
        self._stop()
        live_tabs = ("Amplifiers", "Wireless", "Dante")
        if self.offline or not self.isVisible() or TABS[self._current] not in live_tabs:
            return
        if TABS[self._current] == "Dante":
            for device_id, tile in self.preamps.tiles.items():
                reading = tile.device.get("rcp") or {}
                ip = reading.get("ip") or (tile.device.get("ips") or [None])[0]
                if ip and tile.isVisibleTo(self.preamps):
                    live = yamaharcp.Live(ip, reading, lambda r, device_id=device_id:
                                          self.bridge.reading.emit((device_id, r)))
                    live.start()
                    self.lives.append(live)
            return
        if TABS[self._current] == "Wireless":
            for device_id, tile in self.receivers.tiles.items():
                ip = (tile.device.get("ips") or [None])[0]
                if ip:
                    live = wireless.Live(
                        ip, (tile.device.get("wireless") or {}).get("system") or "shure",
                        lambda r, device_id=device_id: self.bridge.reading.emit(
                            (device_id, r)), every=1.0)
                    live.start()
                    self.lives.append(live)
            return
        for device_id, tile in self.amps.tiles.items():
            d = tile.device
            emit = (lambda r, device_id=device_id: self.bridge.reading.emit((device_id, r)))
            if d.get("unica") is not None:
                ip = d["unica"].get("ip") or (d.get("ips") or [None])[0]
                if ip:
                    live = unica.Live(ip, self.ps_login(ip), len(tile.outputs.bars), emit,
                                      every=FRAME_MS / 1000.0, full=10.0)  # (a frame's)
                    live.start()
                    self.lives.append(live)
            elif d.get("lacoustics"):
                ip = d["lacoustics"].get("ip") or (d.get("ips") or [None])[0]
                if ip:
                    live = lacoustics.Live(ip, self.la_logins(ip), emit, every=0.5, full=10.0)
                    live.start()
                    self.lives.append(live)

    def _stop(self):
        for live in self.lives:
            live.stop()
        if self.lives:  # (their live health no longer read: Errors goes back to the scan's)
            for device_id, tile in self.amps.tiles.items():
                if tile.device.get("unica") is not None:
                    self.healthProblems.emit(device_id, None)
        self.lives = []
        self.pending = {}

    def _reading(self, item):
        """A device's reading: applied with the others at the next frame (the newest of
        each part, in the order they came)."""
        device_id, reading = item
        if not self.lives or not reading:
            return
        before = self.pending.get(device_id) or {}
        merged = dict(before, **reading)
        if before.get("meters") and reading.get("meters") and \
                "output" in reading["meters"]:  # (Powersoft: two in one frame, their peaks)
            merged["meters"] = unica.hold_peaks(before["meters"], reading["meters"])
        self.pending[device_id] = merged
        if not self.frame.isActive():
            self.frame.start()

    def _hide_names(self, on):
        NameTag.hidden = on
        for view in (self.amps, self.preamps):
            for tile in view.tiles.values():
                refit_names(tile)
        self.refresh()

    def _apply_readings(self):
        pending, self.pending = self.pending, {}
        if not self.lives:
            return
        for device_id, reading in pending.items():
            tile = self.amps.tiles.get(device_id) or self.receivers.tiles.get(device_id) or \
                self.preamps.tiles.get(device_id)
            if tile is not None:
                tile.set_reading(reading)
                if reading.get("health") and tile.device.get("unica") is not None:
                    d = tile.device
                    statehistory.record(  # (its Temperature History, every second)
                        d["unica"].get("ip") or (d.get("ips") or [None])[0], "temps",
                        *statusview.powersoft_temps(tile.kept.get("health")))
                    self.healthProblems.emit(device_id, unica.problems(
                        d["name"], tile.kept.get("health"),
                        unica.model_outputs(d["unica"].get("model"))))
        if pending:
            self._count()
        # The next frame no sooner than the page takes to draw: drawing takes at most half
        # the time, so the window keeps up (many amplifiers on a slower computer: fewer frames).
        view = self.stack.currentWidget()
        drawn = view.paint_s if isinstance(view, FitView) else 0.0
        self.frame.setInterval(max(FRAME_MS, int(drawn * 1000)))
        # (falling and gliding meters: up to 60 frames a second, as many as keep drawing to a
        # quarter of the time: many meters on a slower computer move in fewer, larger steps
        # rather than take all of a processor)
        glensoundview.set_frame_ms(4 * drawn * 1000)
