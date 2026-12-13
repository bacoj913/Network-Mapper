"""Glensound device pages in the Config tab, laid out like Glensound Controller and drawn in this
app's style: a strip per channel or mix (meter, then its settings in rows that line up across
the strips), the output strip, then the device's other settings as a form.

Values come from a reading (glensound.py: reading["settings"], reading["meters"] in dBFS) and
are refreshed while the page is open (glensound.Live); each change is emitted as
changed(label, value), the label as in glensound.settings_for."""

import math
import time
import weakref

from PySide6.QtCore import QLineF, QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (QBrush, QColor, QFont, QImage, QLinearGradient, QPainter,
                           QPainterPath, QPen)
from PySide6.QtWidgets import (QCheckBox, QComboBox, QCompleter, QFrame, QGridLayout,
                               QHBoxLayout, QLabel, QSlider, QVBoxLayout, QWidget)

from .. import glensound
from . import console, theme
from .settingsdialog import _heading, _note

FLOOR = -60.0  # dBFS at the bottom of a meter
SCALE = (0, -6, -12, -18, -24, -36, -48)
HOT, LINEUP = -3.0, -18.0  # red from -3 dBFS, amber from the lineup level
HOLD = 2.0  # s a peak (and a clip) is held before it drops to the level
HEAT_AMBER = -6.0  # dB under clip: a meter colored by its heat (an amp output) amber from here
CLIP = -1.0  # dBFS: a channel at or over it clips (its name red for HOLD seconds)
GR_RANGE = 24.0  # dB: a gain reduction bar's travel (full at GR_RANGE dB or more)
GR_PART = 0.16  # of a meter's width: each gain reduction bar (2 px at least)


STYLE = {"meters": "solid", "unit": "dBFS"}  # (Settings → Meter Style, Meter Unit)
# Meter Style: solid, segmented (LED segments), lcd (dark segments on a backlight),
# lcd_color (a color LCD: green, amber and red segments on a dark panel), plasma_segmented
# (fine orange segments) or plasma (a glowing bar, red blocks above HOT).
RMS_S = 0.3  # s: an RMS input meter's average (Settings → Input Meters), as a VU meter
FALL_DB_S = 13.0  # dB a second a level falls with Smooth Fall on (a peak meter's return)
LCD = {"panel": QColor("#9fae8a"), "ink": QColor("#1d2418")}  # (backlight, segments)
PLASMA = {"panel": QColor("#0b0503"), "border": QColor("#2a2a2a"),
          "mark": QColor(120, 90, 40), "lead": QColor(255, 210, 150, 150),
          "lead_off": QColor(255, 210, 150, 0)}
# Color LCD (a TFT screen, as a digital console's): its backlit panel, and the bar's colors
# along its length (green, amber from LINEUP, red from HOT; lit, unlit)
COLOR_LCD = {"panel": QColor("#161b1f"), "ok": (QColor("#3ad45a"), QColor(58, 212, 90, 22)),
             "warning": (QColor("#ffc22e"), QColor(255, 194, 46, 22)),
             "error": (QColor("#ff3b30"), QColor(255, 59, 48, 26))}
LCD_BLEND = 6  # px: where one color of the Color LCD's bar fades into the next
LCD_GRID = 3  # screen pixels: the pitch of the Color LCD's pixel grid
# px a segment + its gap (plasma: the red cells above HOT; under it the bar is whole)
PITCH = {"lcd": 3, "lcd_color": 1, "plasma_segmented": 3, "plasma": 4}
_STRIPS = {}  # (style, size, scale, ...) -> {"lit", "dark", "red"}: a meter's travel drawn
# whole, lit and unlit, once per size (a paint copies the part it needs)


def set_meter_unit(unit, reference=None):
    """The meters' marks in dBFS or dBu (Settings → Meter Unit), and their reference, "ebu" or
    "smpte" (Settings → Meter Reference), if given."""
    from .. import unica
    full = unica.INPUT_FULL_DBU
    if reference is not None:
        unica.set_reference(reference)
    if unit != STYLE["unit"] or full != unica.INPUT_FULL_DBU:
        STYLE["unit"] = unit
        from PySide6.QtWidgets import QApplication
        for widget in QApplication.allWidgets():
            if isinstance(widget, Scale):
                widget.update()


def mark_text(db):
    """A scale mark's text for a level in dBFS, in the unit chosen."""
    from .. import unica  # (dBu at 0 dBFS: Settings → Meter Reference)
    return "%g" % (db + unica.INPUT_FULL_DBU) if STYLE["unit"] == "dBu" else "%g" % db


def set_meter_fall(on):
    """Smooth Fall: a level that drops falls at FALL_DB_S, drawn each frame, instead of
    jumping down with the next reading. (No setting now: off; kept for later.)"""
    Meter.fall = bool(on)
    if not on:
        for meter in list(_FALLING):
            _land(meter)


def set_meter_input(mode):
    """Input meters (Meter.input) as PPM (the peak) or RMS (the average power of the last
    RMS_S, from the peak readings): Settings → Input Meters."""
    Meter.rms = mode == "rms"


GR_SHOWN = {"limiter": True, "clamp": True}  # (Settings → Output Meters)


def set_meter_gr(limiter, clamp):
    """The output meters' gain reduction bars shown: the limiter's, the current clamp's
    (Settings → Output Meters)."""
    shown = {"limiter": bool(limiter), "clamp": bool(clamp)}
    if shown != GR_SHOWN:
        GR_SHOWN.update(shown)
        from PySide6.QtWidgets import QApplication
        for widget in QApplication.allWidgets():
            if isinstance(widget, Meter) and widget.gr is not None:
                widget.update()


_FALLING = {}  # meter -> the level it falls to
_GLIDING = set()  # RMS input meters moving toward their last reading, a step each frame
_FALL = {"timer": None, "last": 0.0, "ms": 16}  # (16 ms: about 60 frames a second)


def _fall_to(meter, db):
    _FALLING[meter] = db
    _frames()


def _glide(meter):
    _GLIDING.add(meter)
    _frames()


def _frames():
    """The frame timer on (Smooth Fall and RMS): it stops when nothing moves."""
    timer = _FALL["timer"]
    if timer is None:
        timer = _FALL["timer"] = QTimer()
        timer.setTimerType(Qt.PreciseTimer)  # (a coarse timer can wait 5 % longer each frame)
        timer.setInterval(_FALL["ms"])
        timer.timeout.connect(_fall_step)
    if not timer.isActive():
        _FALL["last"] = time.monotonic()
        timer.start()


def set_frame_ms(ms):
    """The time between frames of falling and gliding meters (Smooth Fall, RMS): 16 ms
    (about 60 frames a second) or longer (Monitoring: a page that takes longer to draw)."""
    _FALL["ms"] = max(16, int(ms))
    if _FALL["timer"] is not None and _FALL["timer"].interval() != _FALL["ms"]:
        _FALL["timer"].setInterval(_FALL["ms"])


def _land(meter):
    """The meter at its reading now (falling stopped)."""
    db = _FALLING.pop(meter, None)
    try:
        if meter.level != db:
            meter.level = db
            meter.update()
    except RuntimeError:  # (deleted)
        pass


def _fall_step():
    now = time.monotonic()
    step = FALL_DB_S * min(0.2, now - _FALL["last"])
    _FALL["last"] = now
    for meter, db in list(_FALLING.items()):
        try:
            level = max(db, meter.level - step) if meter.level is not None else db
            meter.move_to(level)
        except RuntimeError:  # (deleted)
            _FALLING.pop(meter, None)
            continue
        if level <= db:
            _FALLING.pop(meter, None)
    for meter in list(_GLIDING):
        try:
            level = meter._advance(now)
            if level is None or not Meter.rms:
                _GLIDING.discard(meter)
                continue
            if abs(level - 10 * math.log10(max(meter.target, 1e-12))) < 0.05:
                _GLIDING.discard(meter)  # (there: still until the next reading)
            if level != meter.level:
                meter.move_to(level)
        except RuntimeError:  # (deleted)
            _GLIDING.discard(meter)
    if not _FALLING and not _GLIDING:
        _FALL["timer"].stop()


def set_meter_style(style):
    """Every meter, and every fader beside one, in a style (Settings → Meter Style)."""
    if style != STYLE["meters"]:
        STYLE["meters"] = style
        from PySide6.QtWidgets import QApplication
        for widget in QApplication.allWidgets():
            if isinstance(widget, Meter):
                widget.update()
            elif widget.property("meter_fader"):
                style_fader(widget)


def _fader_handle(body, line, edge):
    """A fader cap: `body` with a `line` across its middle, a 1 px `edge`."""
    return ("QSlider::handle:vertical { height: 22px; margin: 0px -8px; border-radius: 2px; "
            "border: 1px solid %s; background: qlineargradient(x1: 0, y1: 0, x2: 0, y2: 1, "
            "stop: 0 %s, stop: 0.44 %s, stop: 0.45 %s, stop: 0.55 %s, stop: 0.56 %s, "
            "stop: 1 %s); }" % (edge, body, body, line, line, body, body))


def _fader_track(track, fill, edge):
    return ("QSlider::groove:vertical { width: 6px; background: %s; border: 1px solid %s; "
            "border-radius: 1px; } QSlider::add-page:vertical { width: 6px; background: %s; "
            "border-radius: 1px; } " % (track, edge, fill))


_PLASMA_FADER = _fader_track(
    PLASMA["panel"].name(),
    "qlineargradient(x1: 0, y1: 0, x2: 1, y2: 0, stop: 0 #6a0e00, stop: 0.3 #ff4a12, "
    "stop: 0.5 #ffb27a, stop: 0.7 #ff4a12, stop: 1 #6a0e00)", PLASMA["border"].name()) + \
    _fader_handle("#121212", "#ff3b1a", "#3a3a3a")
# A fader in each meter style's era (Solid: the app's own, from its style sheet): its track,
# its fill under the cap, and its cap.
FADERS = {
    "segmented": _fader_track("#151515", "#2f8f3a", "#333333") +
    _fader_handle("#3a3a3a", "#f2f2f2", "#555555"),
    "lcd": _fader_track(LCD["ink"].name(), LCD["panel"].name(), "#5d6852") +
    _fader_handle("#c9c8bd", LCD["ink"].name(), "#7d7c72"),
    "lcd_color": _fader_track(COLOR_LCD["panel"].name(), "#3ee05a", "#2a3230") +
    _fader_handle("#2a2f2e", "#e6f2ea", "#4a5452"),
    "plasma_segmented": _PLASMA_FADER,
    "plasma": _PLASMA_FADER,
}


def style_fader(fader):
    """A fader beside a meter, drawn in the meter style's era (FADERS); kept so as the style
    changes (set_meter_style)."""
    fader.setProperty("meter_fader", True)
    fader.setStyleSheet(FADERS.get(STYLE["meters"], ""))


INSET = 7  # px above and below a meter's travel (room for the scale's end marks)
LIGHT_H = 3  # px: the clip light at the top of a meter
RADIUS = 1.5  # px: a meter's corners (nearly square, as a console's meters)


def _y(db, height, inset=INSET):
    """Where a level is on a meter of this height: the top 24 dB get most of the travel."""
    frac = max(0.0, min(1.0, (db - FLOOR) / -FLOOR))
    return inset + (height - 2 * inset) * (1 - frac ** 1.6)


def _cut(y, height, hot, pitch, style):
    """Where the lit part of a cached meter starts (y from the top of its travel): on a
    segment's edge, a segment lit when its middle is at or under the level; Plasma's bar
    whole under HOT, its red cells above."""
    if style == "plasma":
        if y >= hot:
            return max(0, round(y))
        bottom = hot
    else:
        bottom = height
    lit = int((bottom - (pitch - 1) / 2.0 - y) // pitch) + 1  # (segments lit, from the bottom)
    return max(0, bottom - max(0, lit) * pitch)


def _gr_colors(style, c, key):
    """A gain reduction bar's (lit, unlit) colors in a meter style: `key` "warning" (the
    limiter) or "error" (the current clamp)."""
    if style == "lcd":  # (one ink: the bars' places tell them apart)
        lit, dark = QColor(LCD["ink"]), QColor(LCD["ink"])
        lit.setAlphaF(0.88)
        dark.setAlphaF(0.07)
        return lit, dark
    if style == "lcd_color":
        return COLOR_LCD[key]
    if style.startswith("plasma"):
        return (QColor("#ff8a2a") if key == "warning" else QColor("#ff2b14"),
                QColor("#3a1608"))
    lit, dark = QColor(c[key]), QColor(c[key])
    dark.setAlphaF(0.16 if style == "segmented" else 0.14)
    return lit, dark


def _strip(style, kind, width, height, hot, scale):
    """One cached meter travel (Meter._strips): `kind` lit, dark or red."""
    image = QImage(max(1, round(width * scale)), max(1, round(height * scale)),
                   QImage.Format_ARGB32_Premultiplied)
    image.setDevicePixelRatio(scale)
    with QPainter(image) as p:
        if style == "lcd":
            image.fill(LCD["panel"])
            ink = QColor(LCD["ink"])
            ink.setAlphaF(0.07 if kind == "dark" else 0.88)
            for y in range(height, 0, -3):  # (a segment 2 px, a 1 px gap, from the bottom)
                p.fillRect(QRectF(1, y - 2, width - 2, 2), ink)
        elif style == "lcd_color":
            _color_lcd_strip(p, image, kind, width, height, hot, scale)
        elif style == "plasma_segmented":
            image.fill(PLASMA["panel"])
            for y in range(height, 0, -3):  # (2 px cells, a 1 px gap the cell's glow fills)
                red = kind == "red" or y - 2 < hot
                color = QColor("#3a1608") if kind == "dark" else \
                    QColor("#ff2b14") if red else QColor("#ff8a2a")
                gap = QColor(color)
                gap.setAlphaF(0.55 if kind == "dark" else 0.4)
                p.fillRect(QRectF(0, y - 2, width, 2), color)
                p.fillRect(QRectF(0, y - 3, width, 1), gap)
        else:
            _plasma_strip(p, image, kind, width, height, hot, scale)
    return image


def _color_lcd_strip(p, image, kind, width, height, zones, scale):
    """Color LCD: one smooth bar, green to amber to red along its length (red whole for a
    volts meter over HOT), the unlit part the backlight faintly tinted, a fine pixel grid."""
    image.fill(COLOR_LCD["panel"])
    hot, lineup = zones
    shade = 0 if kind == "lit" else 1
    if kind == "red":
        bar = QBrush(COLOR_LCD["error"][0])
    else:
        bar = QLinearGradient(0, height, 0, 0)

        def at(y):
            return min(1.0, max(0.0, (height - y) / float(max(1, height))))
        for y, zone in ((lineup + LCD_BLEND / 2, "ok"), (lineup - LCD_BLEND / 2, "warning"),
                        (hot + LCD_BLEND / 2, "warning"), (hot - LCD_BLEND / 2, "error")):
            bar.setColorAt(at(y), COLOR_LCD[zone][shade])
        bar.setColorAt(0, COLOR_LCD["ok"][shade])
        bar.setColorAt(1, COLOR_LCD["error"][shade])
    p.fillRect(QRectF(0, 0, width, height), bar)  # (the whole width: meters side by side
    # only the 1 px line between them apart)
    if kind != "dark":  # (the lit pixels' light: a soft glow at the bar's sides)
        glow = QLinearGradient(0, 0, width, 0)
        for x, alpha in ((0, 60), (0.5, 0), (1, 60)):
            glow.setColorAt(x, QColor(0, 0, 0, alpha))
        p.fillRect(QRectF(0, 0, width, height), glow)
    grid = QColor(0, 0, 0, 34 if kind != "dark" else 18)  # (faint: a texture, not segments)
    for y in range(LCD_GRID - 1, int(height * scale), LCD_GRID):  # (in screen pixels)
        p.fillRect(QRectF(0, y / scale, width, 1 / scale), grid)
    for x in range(LCD_GRID - 1, int(width * scale), LCD_GRID):
        p.fillRect(QRectF(x / scale, 0, 1 / scale, height), grid)


def _plasma_strip(p, image, kind, width, height, hot, scale):
    """Plasma: a bar glowing orange with a pale core and dim red edges, fine cell lines, a
    soft bloom; red cells above HOT."""
    image.fill(PLASMA["panel"])

    def across(colors):
        grad = QLinearGradient(0, 0, width, 0)
        for at, rgb in zip((0.0, 0.18, 0.5, 0.82, 1.0), colors):
            grad.setColorAt(at, QColor(*rgb))
        return grad
    orange = ((120, 18, 4), (235, 70, 14), (255, 150, 60), (235, 70, 14), (120, 18, 4))
    red = ((110, 8, 4), (240, 30, 18), (255, 90, 60), (240, 30, 18), (110, 8, 4))
    dark = ((28, 12, 8), (40, 17, 10), (46, 20, 12), (40, 17, 10), (28, 12, 8))
    dark_red = ((30, 8, 6), (44, 12, 8), (52, 14, 10), (44, 12, 8), (30, 8, 6))
    body = across(dark if kind == "dark" else red if kind == "red" else orange)
    cells = across(dark_red if kind == "dark" else red)
    p.fillRect(QRectF(0, hot, width, height - hot), body)
    y = hot
    while y - 3 >= 0:  # (the red cells, 3 px and a 1 px gap)
        p.fillRect(QRectF(0, y - 3, width, 3), cells)
        y -= 4
    p.setCompositionMode(QPainter.CompositionMode_Multiply)
    line = QColor(170, 170, 170) if kind == "dark" else QColor(200, 200, 200)
    for y in range(hot, height, 2):  # (the plasma's cells: a darker line every 2 px)
        p.fillRect(QRectF(0, y, width, 1), line)
    if kind == "dark":
        return
    p.end()
    w, h = image.width(), image.height()
    blur = image.scaled(max(1, w // 3), max(1, h // 3), Qt.IgnoreAspectRatio,
                        Qt.SmoothTransformation).scaled(w, h, Qt.IgnoreAspectRatio,
                                                        Qt.SmoothTransformation)
    blur.setDevicePixelRatio(scale)
    p.begin(image)
    p.setCompositionMode(QPainter.CompositionMode_Plus)
    p.setOpacity(0.45)  # (the bloom: the bar's glow over itself)
    p.drawImage(0, 0, blur)


METERS = weakref.WeakSet()  # (every meter: clear_clips)


def clear_clips():
    """Clear every latched clip light (Monitoring → Clear Clips)."""
    for meter in list(METERS):
        try:
            if meter.latched:
                meter.latched = False
                meter.setToolTip("")
                meter.update()
        except RuntimeError:  # (deleted)
            pass


class Meter(QWidget):
    """A vertical peak meter in dBFS (None: no signal read), with a clip light at the top: red
    from the first clip until clicked. `clipped(bool)`: the channel reached CLIP, or HOLD
    seconds after it last did, it no longer has."""

    hold = False  # Peak hold (Settings → Meters): Monitoring's meters keep their highest peak
    follows_hold = False  # (a Monitoring meter: Meter.hold applies; Config's do not)
    fall = False  # Smooth Fall: set_meter_fall (no setting now: off)
    rms = False  # input meters as RMS (Settings → Input Meters): set_meter_input
    input = False  # an input's meter: RMS when Meter.rms
    power = None  # (RMS: the average power, and when it was last moved)
    target = None  # (RMS: the power of the last reading, which the average moves toward)
    host = None  # (a widget that draws it, in place of its own paint: MeterRow in Monitoring)
    gr = None  # (limiter dB, current clamp dB): two gain reduction bars at its right side
    badge = None  # (text, color key): a label across the meter ("TH", "PROT")

    clipped = Signal(bool)
    opened = Signal()  # (a click on the meter, away from its clip light: with `timeline` on)

    def __init__(self, height=150):
        super().__init__()
        self.setProperty("screen", True)  # (Console, Plasma: glass over it, console.py)
        self.level = None
        self.peak = None  # (dB, when): the peak hold
        self.clip_at = None  # (when it last clipped)
        self.clipping = False
        self.latched = False  # (the clip light: on from a clip until clicked)
        METERS.add(self)
        self.timeline = False  # (a click opens its timeline: set_timeline)
        self.light_room = 0  # (px added above the travel for the clip light, where the inset
        # has no room for it: set with the meter's height)
        self.heat = None  # (dB under clip that sets the color, when the height is another unit)
        self.heat_key = None  # (its color from the heat: "error" only while it clips)
        self.marks = SCALE  # (the dB levels marked on it)
        self.inset = INSET  # (px above and below its travel: 1 where no scale is beside it)
        self.joined = (False, False)  # (left, right): joined to its neighbors, as one block
        self.backdrop = None  # (a function giving the colors behind it: set_backdrop)
        self.setFixedSize(12, height)

    def set_backdrop(self, colors):
        """Fill its own background with `colors()` (drawn in order): an opaque meter, so a new
        level redraws the meter only, not the widget behind it (Monitoring's tiles)."""
        self.backdrop = colors
        self.setAttribute(Qt.WA_OpaquePaintEvent, colors is not None)

    def _advance(self, now):
        """The average power moved toward the last reading up to `now` (as a VU meter's
        ballistics: an exponential average with time constant RMS_S), in dB."""
        if self.power is None or self.target is None:
            return None
        mix = 1 - math.exp(-max(0.0, now - self.power[1]) / RMS_S)
        self.power = (self.power[0] + mix * (self.target - self.power[0]), now)
        return 10 * math.log10(max(self.power[0], 1e-12))

    def _rms(self, db, now):
        """An RMS input meter's level now, in dB (None with no level); from here it moves
        toward the new reading a step each frame (_fall_step), not once a reading."""
        if db is None:
            self.power = self.target = None
            _GLIDING.discard(self)
            return None
        if self.power is None:
            self.power, self.target = (10 ** (db / 10.0), now), 10 ** (db / 10.0)
            return db
        level = self._advance(now)
        self.target = 10 ** (db / 10.0)
        _glide(self)
        return level

    def set_level(self, db, heat=None, clip=None, rms=None):
        """The level shown; `heat`: dB under clip that sets its color instead (a meter in
        volts: its height is the voltage, its color how close the output is to clip); `clip`:
        the device's own clip flag, in place of CLIP (None: the device sends none)."""
        now = time.monotonic()
        peak = self.peak
        if db is None:
            peak = None
        elif peak is None or db >= peak[0] or \
                (not (Meter.hold and self.follows_hold) and now - peak[1] > HOLD):
            peak = (db, now)  # (the highest level of the last HOLD seconds, and when)
        clips = bool(clip if clip is not None else
                     db is not None and (db if heat is None else heat) >= CLIP)  # (volts: heat)
        # (a meter colored by its heat: red only while it clips, amber from HEAT_AMBER under
        # clip, else green)
        key = None if heat is None else "error" if clips else "warning" if heat > HEAT_AMBER \
            else "ok"
        if clips:
            self.clip_at = now
            if not self.latched:
                self.latched = True
                self.setToolTip("Clipped: click the light to clear it")
                self.update()
        clipping = self.clip_at is not None and now - self.clip_at <= HOLD
        if clipping != self.clipping:
            self.clipping = clipping
            self.clipped.emit(clipping)
        measured = rms  # (the device's own RMS: shown as read, in place of the average)
        rms = Meter.rms and self.input
        if rms and measured is not None:
            shown = db = measured
        else:
            shown = db = self._rms(db, now) if rms else db
        if rms:
            pass  # (moves smoothly toward the reading: no Smooth Fall on top)
        elif Meter.fall and db is not None and self.level is not None and db < self.level:
            shown = self.level  # (from here it falls to db: _fall_step)
            _fall_to(self, db)
        elif self in _FALLING:
            del _FALLING[self]
        if (shown, key, peak) != (self.level, self.heat_key, self.peak):
            self.level, self.heat_key, self.peak = shown, key, peak
            self.update()
        self.heat = heat

    def move_to(self, db):
        """The level now `db`, drawn again only where that shows: falling or gliding, most
        frames move a meter by less than a pixel or a segment (drawn for nothing, they took
        most of the CPU)."""
        before = self._drawn(self.level)
        self.level = db
        if self._drawn(db) != before:
            self.update()

    def _drawn(self, db):
        """Where the level `db` is drawn, in the meter's style: its pixel row (Solid), or the
        segment or cell it lights up to."""
        if db is None:
            return None
        h = self._geometry()["h"]
        y = _y(db, h, self.inset)
        style = STYLE["meters"]
        if style in PITCH:
            top, bottom = round(_y(0.0, h, self.inset)), round(_y(FLOOR, h, self.inset))
            hot = round(_y(HOT, h, self.inset)) - top
            return _cut(y - top, bottom - top, hot, PITCH[style], style)
        if style == "segmented":
            top, bottom = round(_y(0.0, h, self.inset)), round(_y(FLOOR, h, self.inset))
            pitch = 4 if bottom - top > 80 else 3
            return int((bottom - (pitch - 1) / 2.0 - y) // pitch)
        return round(y)

    def _light(self):
        """How far the meter's outline reaches over its travel for the clip light, the top of
        the meter (0: no room for one)."""
        if self.light_room:
            return self.light_room
        return LIGHT_H + 1 if self.inset >= LIGHT_H + 2 else 0

    def update(self, *args):
        """Drawn again: by its host when it has one (Monitoring draws a tile's meters in one
        widget), else as any widget."""
        if self.host is not None:
            self.host.part_changed(self)
        else:
            super().update(*args)

    def press_at(self, y):
        """A click at `y`: on a latched clip light, it clears it (True)."""
        if self.latched and self._light() and y <= self.light_room + self.inset + 1:
            self.latched = False  # (cleared)
            self.setToolTip("")
            self.update()
            return True
        return False

    def mousePressEvent(self, event):
        if self.press_at(event.position().y()):
            event.accept()
            return
        if self.timeline and event.button() == Qt.LeftButton:  # (its level over time)
            self.opened.emit()
            event.accept()
            return
        event.ignore()  # (elsewhere: the page's or tile's click)

    def set_timeline(self, on):
        """A click on the meter emits opened() (its timeline), the cursor a pointing hand."""
        self.timeline = on
        self.setCursor(Qt.PointingHandCursor if on else Qt.ArrowCursor)

    def set_marks(self, marks):
        """The dB levels marked on the meter (None: the dB scale's)."""
        self.marks = marks or SCALE
        self.update()

    def set_gr(self, gr):
        """Gain reduction bars: (limiter dB, current clamp dB), each 0 or less; None: none."""
        if gr is not None:
            gr = tuple(round(min(0.0, v or 0.0), 1) for v in gr)
        if gr != self.gr:
            self.gr = gr
            self.update()

    def set_badge(self, badge):
        """A label across the meter: (text, color key), or None."""
        if badge != self.badge:
            self.badge = badge
            self.update()

    def _geometry(self):
        """What a paint draws that changes only with the meter's size and look: its outline,
        the level's sides, the clip light's rectangle and line, and where each level of the
        scale is (worked out once: meters are drawn many times a second)."""
        ext, room, h = self._light(), self.light_room, self.height() - self.light_room
        bars = [n for n, kind in enumerate(("limiter", "clamp")) if GR_SHOWN[kind]] \
            if self.gr is not None else []  # (the gain reduction bars shown: 0 limiter, 1 clamp)
        key = (self.width(), self.height(), self.inset, room, ext, self.joined, self.marks,
               tuple(bars))
        if getattr(self, "geo", (None,))[0] == key:
            return self.geo[1]
        left, right = self.joined
        # (joined on the right: its right border falls outside; the next meter's left border
        # is the line between them; corners square on a joined side)
        well = QRectF(0, 0, self.width(), h).adjusted(
            0.5, self.inset - 0.5 - ext, 1.5 if right else -0.5, -self.inset + 0.5)
        path = QPainterPath()
        path.addRoundedRect(well, RADIUS, RADIUS)
        for joined, x in ((left, well.left()), (right, well.center().x())):
            if joined:
                square = QPainterPath()
                square.addRect(QRectF(x, well.top(), well.width() / 2, well.height()))
                path = path.united(square)
        # The level's sides: the whole inside of the meter, up to its border (in a block, up to
        # the lines between the meters: no gap between them).
        x0 = 1
        x1 = self.width() if right else self.width() - 1
        line = self.inset - 1  # (the pixel row of the 1 px line under the clip light)
        geo = {"room": room, "h": h, "path": path, "x0": x0, "x1": x1, "ext": ext,
               "light": QRectF(x0, well.top() + 0.5, x1 - x0, line - well.top() - 0.5),
               "light_line": (QPointF(0, line + 0.5), QPointF(self.width(), line + 0.5)),
               "floor": round(_y(FLOOR, h, self.inset)),
               # (each color's zone: from its low level up to its high, and where those are)
               "zones": [(low, high, round(_y(low, h, self.inset)),
                          round(_y(high, h, self.inset)), key)
                         for low, high, key in ((FLOOR, LINEUP, "ok"), (LINEUP, HOT, "warning"),
                                                (HOT, 0.0, "error"))],
               "marks": [QLineF(1, y, self.width() - 1, y) for y in
                         (round(_y(db, h, self.inset)) + 0.5 for db in self.marks)
                         if self.inset < y < h - self.inset]}
        if bars:  # (the level narrower: the bars at its right, a line before each)
            gw = max(2, round(self.width() * GR_PART))
            top, bottom = round(_y(0.0, h, self.inset)), round(_y(FLOOR, h, self.inset))
            geo["x1"] = x1 - len(bars) * (gw + 1)
            geo["gr"] = [(QRectF(geo["x1"] + 1 + n * (gw + 1), top, gw, bottom - top), bar)
                         for n, bar in enumerate(bars)]
            geo["marks"] = [QLineF(line.x1(), line.y1(), geo["x1"], line.y2())
                            for line in geo["marks"]]
        self.geo = (key, geo)
        return geo

    def paintEvent(self, _):
        with QPainter(self) as p:
            self.paint_on(p)

    def paint_on(self, p):
        """Draw the meter with `p` at its origin (its own paint, or its host's)."""
        # As a progress bar is drawn (the design language): its well in base with a 1 px
        # border, nearly square corners, the level inside it; a mark at each level of the scale.
        for color in self.backdrop() if self.backdrop else ():
            p.fillRect(self.rect(), color)
        p.setRenderHint(QPainter.Antialiasing)
        c = theme.shared_colors()
        geo = self._geometry()
        h, path, x0, x1 = geo["h"], geo["path"], geo["x0"], geo["x1"]
        border = QPen(c["border"], 1)
        p.translate(0, geo["room"])
        style = STYLE["meters"]
        p.fillPath(path, LCD["panel"] if style == "lcd" else COLOR_LCD["panel"]
                   if style == "lcd_color" else PLASMA["panel"]
                   if style.startswith("plasma") else c["base"])
        p.save()
        if style in PITCH:  # (the cached styles draw inside the border: no clip path, which
            # makes each copied image slow to draw)
            p.setClipRect(QRectF(x0, geo["light"].top(), geo["light"].right() - x0, h))
        else:
            p.setClipPath(path)
        if geo["ext"]:  # (the clip light: the top of the meter, a line under it)
            light = QColor(c["error"])
            if not self.latched:
                light.setAlphaF(0.16)
            p.fillRect(geo["light"], light)
            p.setPen(border)
            p.drawLine(*geo["light_line"])
        draw = {"segmented": self._segments, "lcd": self._cached, "lcd_color": self._cached,
                "plasma_segmented": self._cached, "plasma": self._cached}.get(style)
        if draw is not None:
            draw(p, c, geo["x0"], geo["x1"], h)
            self._gr(p, c, geo)
            p.restore()
            if style.startswith("plasma"):
                border = QPen(PLASMA["border"], 1)
            p.setPen(border)
            p.setBrush(Qt.NoBrush)
            p.drawPath(path)
            self._badge(p, c, geo)
            return
        level = self.level
        if level is not None:
            top = round(_y(level, h, self.inset))  # (on whole pixels: crisp edges)
            if self.heat_key is not None:  # (one color, from the heat)
                key = self.heat_key
                p.fillRect(QRectF(x0, top, x1 - x0, geo["floor"] - top), c[key])
            else:
                for low, high, y_low, y_high, key in geo["zones"]:
                    if level <= low:
                        continue
                    y1 = max(top, y_high) if level > high else top
                    p.fillRect(QRectF(x0, y1, x1 - x0, y_low - y1), c[key])
        peak = self.peak
        if peak is not None and peak[0] > (level or FLOOR) and peak[0] > FLOOR:
            # (the peak hold: a 2 px line in the color of the section it is in, also on a
            # meter in volts, whose bar is one color)
            key = "error" if peak[0] > HOT else "warning" if peak[0] > LINEUP else "ok"
            p.fillRect(QRectF(x0, round(_y(peak[0], h, self.inset)), x1 - x0, 2), c[key])
        p.setPen(border)
        p.drawLines(geo["marks"])  # (over the level, so that they show with signal too)
        self._gr(p, c, geo)
        p.restore()
        p.setPen(border)
        p.setBrush(Qt.NoBrush)
        p.drawPath(path)
        self._badge(p, c, geo)

    def _gr(self, p, c, geo):
        """The gain reduction bars: the limiter's (amber) and the current clamp's (red), each
        from the top down by its reduction, a line before each; drawn in the meter style."""
        if self.gr is None or "gr" not in geo:
            return
        style = STYLE["meters"]
        line = QColor(LCD["ink"]) if style == "lcd" else PLASMA["border"] \
            if style.startswith("plasma") else QColor(c["border"])
        if style == "lcd":
            line.setAlphaF(0.35)
        scale = max(1.0, abs(p.deviceTransform().m11()))
        for rect, n in geo["gr"]:
            db = self.gr[n]
            p.fillRect(QRectF(rect.left() - 1, rect.top(), 1, rect.height()), line)
            depth = round(rect.height() * min(1.0, -db / GR_RANGE)) if db < 0 else 0
            depth = max(1, depth) if db < 0 else 0
            lit, dark = _gr_colors(style, c, "warning" if n == 0 else "error")
            pitch = {"segmented": 4 if rect.height() > 80 else 3, "lcd": 3,
                     "plasma_segmented": 3}.get(style)
            if pitch:  # (segments from the top, lit down to the reduction, as the meter's)
                size = pitch - 1
                y = rect.top()
                while y + size <= rect.bottom() + 0.5:
                    on = y + size / 2.0 < rect.top() + depth
                    p.fillRect(QRectF(rect.left(), y, rect.width(), size), lit if on else dark)
                    y += pitch
                continue
            p.fillRect(rect, dark)
            if depth:
                bar = QRectF(rect.left(), rect.top(), rect.width(), depth)
                if style == "plasma":  # (a pale core, dim edges, as the plasma bar)
                    glow = QLinearGradient(bar.left(), 0, bar.right(), 0)
                    edge = QColor(lit).darker(170)
                    glow.setColorAt(0, edge)
                    glow.setColorAt(0.5, QColor(lit).lighter(125))
                    glow.setColorAt(1, edge)
                    p.fillRect(bar, glow)
                else:
                    p.fillRect(bar, lit)
            if style in ("lcd_color", "plasma"):  # (the screen's fine grid, as the meter's)
                grid = QColor(0, 0, 0, 34 if style == "lcd_color" else 90)
                step = LCD_GRID if style == "lcd_color" else PITCH["plasma"] * scale
                y = step - 1
                while y < rect.height() * scale:
                    p.fillRect(QRectF(rect.left(), rect.top() + y / scale, rect.width(),
                                      1 / scale), grid)
                    y += step

    def _badge(self, p, c, geo):
        """The badge: its text turned along the meter, on a dark band, in its color."""
        if not self.badge:
            return
        text, key = self.badge
        font = QFont(self.font())
        font.setPixelSize(7 if self.width() < 14 else 8)
        font.setBold(True)
        p.save()
        p.setFont(font)
        width = p.fontMetrics().horizontalAdvance(text) + 4
        top, bottom = round(_y(0.0, geo["h"], self.inset)), \
            round(_y(FLOOR, geo["h"], self.inset))
        middle = (top + bottom) / 2.0
        band = QRectF(geo["x0"], middle - width / 2.0, geo["x1"] - geo["x0"], width)
        p.fillRect(band, QColor(0, 0, 0, 170))
        p.translate(band.center())
        p.rotate(-90)
        p.setPen(c[key])
        p.drawText(QRectF(-width / 2.0, -band.width() / 2.0, width, band.width()),
                   Qt.AlignCenter, text)
        p.restore()

    def _levels(self, h):
        """Where the level and the peak are (None: not shown), and the top and bottom of the
        travel."""
        top, bottom = round(_y(0.0, h, self.inset)), round(_y(FLOOR, h, self.inset))
        level = _y(self.level, h, self.inset) if self.level is not None else None
        peak = _y(self.peak[0], h, self.inset) \
            if self.peak is not None and self.peak[0] > FLOOR else None
        return top, bottom, level, peak

    def _strips(self, style, width, height, hot, scale):
        """The travel of a meter in `style` drawn whole: lit, unlit and lit red (a volts
        meter over HOT), as images at the scale it is shown at (made once per size)."""
        key = (style, width, height, hot, scale)
        strips = _STRIPS.get(key)
        if strips is None:
            if len(_STRIPS) > 200:  # (sizes no longer shown)
                _STRIPS.clear()
            strips = _STRIPS[key] = {kind: _strip(style, kind, width, height, hot, scale)
                                     for kind in ("lit", "dark", "red")}
        return strips

    def _cached(self, p, c, x0, x1, h):
        """LCD, Plasma Segmented and Plasma: the unlit travel, then the lit part from the
        level down (whole segments), the peak's segment, and Plasma's bright leading edge."""
        style = STYLE["meters"]
        top, bottom, level, peak = self._levels(h)
        hot = round(_y(HOT, h, self.inset)) - top
        zones = (hot, round(_y(LINEUP, h, self.inset)) - top) if style == "lcd_color" else hot
        scale = round(max(1.0, abs(p.deviceTransform().m11())) * 4) / 4.0
        width, height = x1 - x0, bottom - top
        strips = self._strips(style, width, height, zones, scale)
        lit = strips["red" if self.heat_key == "error" else "lit"]
        p.drawImage(QRectF(x0, top, width, height), strips["dark"],
                    QRectF(0, 0, width * scale, height * scale))

        def copy(y0, y1, source):
            y0, y1 = max(0, y0), min(height, y1)
            if y1 > y0:
                p.drawImage(QRectF(x0, top + y0, width, y1 - y0), source,
                            QRectF(0, y0 * scale, width * scale, (y1 - y0) * scale))
        pitch = PITCH[style]
        if level is not None:
            cut = _cut(level - top, height, hot, pitch, style)
            copy(cut, height, lit)
            if style == "plasma" and cut < height:  # (the bright end of the bar)
                lead = QLinearGradient(0, top + cut, 0, top + cut + 8)
                lead.setColorAt(0, PLASMA["lead"])
                lead.setColorAt(1, PLASMA["lead_off"])
                p.fillRect(QRectF(x0 + 1, top + cut, width - 2, min(8, height - cut)), lead)
        if peak is not None:
            cut = _cut(peak - top, height, hot, pitch, style)
            copy(cut, cut + (2 if style == "plasma" and cut > hot or style == "lcd_color"
                             else pitch - 1),
                 strips["lit"])  # (in its section's color, as the unlit travel)
        if style == "plasma" and level is not None:
            for line in self._geometry()["marks"]:  # (the scale's marks lit in the bar)
                if line.y1() > level and line.y1() < bottom:
                    p.fillRect(QRectF(x0 + 1, line.y1() - 0.5, width - 2, 1), PLASMA["mark"])

    def _segments(self, p, c, x0, x1, h):
        """Segmented style: the travel as a column of LED segments, lit up to the level (and
        the peak's), the rest dim in their own color, as a vintage LED meter."""
        top, bottom = round(_y(0.0, h, self.inset)), round(_y(FLOOR, h, self.inset))
        pitch = 4 if bottom - top > 80 else 3  # (a segment and a 1 px gap)
        hot, lineup = _y(HOT, h, self.inset), _y(LINEUP, h, self.inset)
        level = _y(self.level, h, self.inset) if self.level is not None else None
        peak = _y(self.peak[0], h, self.inset) \
            if self.peak is not None and self.peak[0] > FLOOR else None
        y = bottom
        while y - (pitch - 1) >= top - 0.5:
            rect = QRectF(x0, y - (pitch - 1), x1 - x0, pitch - 1)
            mid = rect.center().y()
            zone = "error" if mid < hot else "warning" if mid < lineup else "ok"
            lit = level is not None and mid >= level
            held = peak is not None and y - pitch < peak <= y  # (its band, gap included:
            # one segment for the peak, never two; in its section's color)
            if self.heat_key is not None and lit:
                zone = self.heat_key
            color = QColor(c[zone])
            if not lit and not held:
                color.setAlphaF(0.16)
            p.fillRect(rect, color)
            y -= pitch


class Scale(QWidget):
    """The dB marks beside the meters."""

    def __init__(self, height=150):
        super().__init__()
        self.setFixedHeight(height)
        self.setMinimumWidth(20)
        self.text = None  # (each mark's text from its dB: set_text for another unit)
        self.marks = None  # [(dB, text)] in place of the dB scale's marks (set_marks)
        self.unit_tip = ""  # (its tooltip, for marks in another unit)

    def set_text(self, text):
        """Each mark's text from its dB level (volts, for one; None: the meter unit's)."""
        self.text = text
        self.update()

    def set_marks(self, marks):
        """Marks of another unit at their own levels, [(dB, text)] (None: the dB scale)."""
        self.marks = marks
        self.update()

    def paintEvent(self, _):
        with QPainter(self) as p:
            c = theme.colors(theme.is_dark())
            p.setPen(c["muted"])
            font = p.font()
            font.setPixelSize(9)
            p.setFont(font)
            h = self.height()
            self.setToolTip(self.unit_tip or "Levels in %s" % STYLE["unit"])
            for db, text in self.marks or [(db, (self.text or mark_text)(db)) for db in SCALE]:
                # (the top mark kept within the meter's well; the bottom one centered on its line)
                top = max(INSET - 0.5, min(_y(db, h) - 5.5, h - 11))
                p.drawText(QRectF(0, top, self.width() - 1, 11), Qt.AlignRight | Qt.AlignVCenter,
                           text)


def choice_box(options, value, width=None):
    """A typeable list of a setting's values (only those can be entered)."""
    combo = QComboBox()
    combo.setEditable(True)
    combo.setInsertPolicy(QComboBox.NoInsert)
    combo.addItems(options)
    completer = QCompleter(options, combo)
    completer.setFilterMode(Qt.MatchContains)
    completer.setCaseSensitivity(Qt.CaseInsensitive)
    combo.setCompleter(completer)
    combo.setEditText(value or "")
    combo.lineEdit().setCursorPosition(0)  # (its start shown, not its end)
    combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
    combo.setMinimumContentsLength(4)
    if width:
        combo.setFixedWidth(width)
    return combo


class Strips(QFrame):
    """The strips' grid, each strip (column 1 on) on a rounded panel like a console strip."""

    def paintEvent(self, event):
        grid = self.layout()
        if grid is None:
            return
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            c = theme.colors(theme.is_dark())
            p.setBrush(c["alt"])
            last = grid.rowCount() - 1
            marks = getattr(self, "marks", {})  # (column -> "error" / "warning": its edge's color)
            for col in range(1, grid.columnCount() - 1):
                rect = grid.cellRect(0, col).united(grid.cellRect(last, col))
                if not rect.isValid():
                    continue
                if console.on():  # (a raised module; a problem's outline in its color)
                    console.module(p, QRectF(rect).adjusted(-3, -5, 3, 4), 6, c["alt"],
                                   c[marks[col]] if col in marks else None)
                    continue
                p.setPen(QPen(c[marks[col]], 2) if col in marks else QPen(c["border"], 1))
                p.drawRoundedRect(QRectF(rect).adjusted(-3, -5, 3, 5), 8, 8)


class Panel(QFrame):
    """A group of settings on a rounded panel, as the strips are drawn."""

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            c = theme.colors(theme.is_dark())
            if console.on():
                console.module(p, QRectF(self.rect()).adjusted(1, 1, -1, -4), 6, c["alt"])
                return
            p.setPen(c["border"])
            p.setBrush(c["alt"])
            p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 8, 8)


class GlensoundPage(QWidget):
    """One Glensound device: its strips and settings."""

    changed = Signal(str, str)
    selectedChanged = Signal(str)  # (a section view's signal: nothing is selected here)
    module = glensound  # (its choices and values; a subclass for another protocol)

    def __init__(self, reading, channel_names=None, editable=True):
        """`channel_names`: {channel number: Dante channel name} for the strips."""
        super().__init__()
        self.reading = reading
        self.values = {row[1]: row[2] for row in reading.get("settings") or []}
        self.names = channel_names or {}
        self.meters = []  # [(meter index, Meter)]
        self.controls = {}  # {label: QCheckBox or QComboBox}
        self.faders = {}  # {label: (fader, its values)}
        self.heads = {}  # {mix: its strip heading} (the Divine's selected mix)
        self.strip = 104  # px: a strip's width
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 4, 0, 0)
        box.setSpacing(10)
        self._build(box)
        box.addStretch(1)
        self.set_meters(reading.get("meters") or [])
        self.set_editable(editable)

    def _build(self, box):
        build = {glensound.DIVINE: self._divine, glensound.SPARK: self._spark,
                 glensound.DARK8MAI: self._dark8mai,
                 glensound.DARK1616M: self._dark1616m}.get(self.reading.get("product_id"))
        if build:
            build(box)
        else:
            box.addWidget(_note("Glensound's protocol has no settings for this model: its "
                                "status is under Status."))

    @staticmethod
    def has_page(reading):
        """Whether a reading's model has strips (else only its Status is shown)."""
        return reading.get("product_id") in (glensound.DIVINE, glensound.SPARK,
                                             glensound.DARK8MAI, glensound.DARK1616M)

    # --- building blocks ----------------------------------------------------------------

    def _control(self, label, width=None):
        """The control for a setting: a checkbox for On / Off, else a typeable list."""
        if label not in self.values:
            return None
        options = self.module.choices(self.reading, label)
        if options == ["Off", "On"]:
            box = QCheckBox()
            box.setChecked(self.values[label] == "On")
            box.toggled.connect(lambda on, label=label: self._emit(label, "On" if on else "Off"))
        else:
            box = choice_box(options, self.values[label], width)

            def chosen(_=None, box=box, label=label):
                options = [box.itemText(i) for i in range(box.count())]
                text = box.currentText().strip()
                match = next((o for o in options if o.lower() == text.lower()), None)
                if match is None:
                    self._show(label, self.values[label])
                else:
                    self._emit(label, match)
            box.activated.connect(chosen)
            box.lineEdit().editingFinished.connect(chosen)
        self.controls[label] = box
        return box

    def _emit(self, label, value):
        if value != self.values.get(label):
            self.values[label] = value
            self._show(label, value)
            self.changed.emit(label, value)

    def _show(self, label, value):
        """Put a value in a setting's control and fader without sending it."""
        box = self.controls.get(label)
        if isinstance(box, QCheckBox):
            box.blockSignals(True)
            box.setChecked(value == "On")
            box.blockSignals(False)
        elif box is not None and not box.lineEdit().hasFocus():
            box.blockSignals(True)
            box.setEditText(value)
            box.lineEdit().setCursorPosition(0)
            box.blockSignals(False)
        if label in self.faders:
            fader, options = self.faders[label]
            if value in options and not fader.isSliderDown():
                fader.blockSignals(True)
                fader.setValue(options.index(value))
                fader.blockSignals(False)
        if label == "Mix":
            self._mark_mix(value)

    def _fader(self, label):
        """A vertical fader through a setting's values (a trim, a gain, a volume), beside its
        meter; its value box is the setting's control under the strip. Sent on release."""
        if label not in self.values:
            return None
        options = self.module.choices(self.reading, label)
        fader = QSlider(Qt.Vertical)
        style_fader(fader)
        fader.setRange(0, len(options) - 1)
        fader.setFixedHeight(Meter().height() - 2 * INSET + 2)  # (as tall as the meter's well)
        fader.setValue(options.index(self.values[label]) if self.values[label] in options
                       else 0)
        fader.setToolTip(label)

        def moved(v, label=label):
            box = self.controls.get(label)
            values = self.faders[label][1]
            if box is not None and v < len(values):
                box.setEditText(values[v])
                box.lineEdit().setCursorPosition(0)

        def released(fader=fader, label=label):
            values = self.faders[label][1]
            self._emit(label, values[fader.value()])
        fader.valueChanged.connect(moved)
        fader.sliderReleased.connect(released)
        self.faders[label] = (fader, options)
        return fader

    def _strips(self, box, columns, rows, faders=None):
        """A grid of strips: `columns` [(number, name, [meter indexes])], `rows` [(row label,
        [setting label or None per column])], `faders` {column: the setting a fader beside
        its meters changes}."""
        faders = {col: self._fader(label) for col, label in (faders or {}).items()}
        frame = Strips()
        grid = QGridLayout(frame)
        grid.setContentsMargins(0, 6, 4, 6)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(4)
        for col, (number, name, meters) in enumerate(columns, 1):
            head = QLabel("<b>%s</b>" % number)
            head.setAlignment(Qt.AlignCenter)
            self.heads[number] = head
            grid.addWidget(head, 0, col, Qt.AlignHCenter)
            sub = QLabel(name)
            sub.setObjectName("emptyDetail")
            sub.setAlignment(Qt.AlignCenter)
            sub.setFixedWidth(self.strip)
            sub.setToolTip(name)
            grid.addWidget(sub, 1, col, Qt.AlignHCenter)
            pair = QHBoxLayout()
            pair.setSpacing(2)
            pair.addStretch(1)
            for index in meters:
                meter = Meter()
                self.meters.append((index, meter))
                pair.addWidget(meter)
            if faders.get(col - 1):
                pair.addSpacing(4)  # (6 px from its meter, as on the amp page)
                pair.addWidget(faders[col - 1])
            if not meters and not faders.get(col - 1):
                pair.addSpacing(Meter().height())  # (keeps the rows below in line)
            pair.addStretch(1)
            grid.addLayout(pair, 2, col)
        if any(m for _, _, m in columns):
            grid.addWidget(Scale(), 2, 0)
        for r, (title, labels) in enumerate(rows, 3):
            if not any(label in self.values for label in labels if label):
                continue
            text = QLabel(title)
            text.setObjectName("emptyDetail")
            grid.addWidget(text, r, 0, Qt.AlignRight | Qt.AlignVCenter)
            for col, label in enumerate(labels, 1):
                control = self._control(label, self.strip) if label else None
                if control is not None:
                    grid.addWidget(control, r, col, Qt.AlignHCenter)
        grid.setColumnStretch(len(columns) + 1, 1)
        box.addWidget(frame)
        return grid

    def _form(self, title, items):
        """A settings group on a rounded panel like the strips: a heading, then label /
        control rows. `items`: setting labels, or (text, label) to show other text."""
        group = Panel()
        lay = QVBoxLayout(group)
        lay.setContentsMargins(12, 8, 12, 8)
        lay.setSpacing(6)
        lay.addWidget(_heading(title))
        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(6)
        r = 0
        for item in items:
            text, label = item if isinstance(item, tuple) else (item, item)
            if label not in self.values:
                continue
            grid.addWidget(QLabel(text), r, 0)
            grid.addWidget(self._control(label, 120), r, 1, Qt.AlignLeft)
            r += 1
        lay.addLayout(grid)
        lay.addStretch(1)
        return group

    def _forms(self, box, groups):
        row = QHBoxLayout()
        row.setContentsMargins(0, 6, 0, 0)
        row.setSpacing(12)
        for title, items in groups:
            labels = [i[1] if isinstance(i, tuple) else i for i in items]
            if any(label in self.values for label in labels):
                row.addWidget(self._form(title, items))
        row.addStretch(1)
        box.addLayout(row)

    def _mark_mix(self, mix):
        """The Divine's selected mix: its strip heading in the accent color."""
        c = theme.colors(theme.is_dark())
        for name, head in self.heads.items():
            selected = mix is not None and name == _mix_heading(mix)
            head.setStyleSheet(theme.corners(
                "background: %s; color: %s; border-radius: 5px; padding: 1px 6px;"
                % (c["accent"].name(), c["accent_text"].name())) if selected else "")
            head.setToolTip("The mix the speaker plays" if selected else "")

    # --- live values --------------------------------------------------------------------

    def set_meters(self, levels):
        """Levels in dBFS (None: no signal), by the device's meter index."""
        for index, meter in self.meters:
            meter.set_level(levels[index] if index is not None and index < len(levels)
                            else None)

    def refresh(self, reading):
        """A newer reading (the device's own changes, the front panel, another controller):
        meters and values updated, except a control being changed here."""
        self.reading = reading
        self.set_meters(reading.get("meters") or [])
        for label, (_, value) in self.module.values(reading).items():
            if label in self.controls and value != self.values.get(label):
                self.values[label] = value
                self._choices_changed(label)
                self._show(label, value)

    def _choices_changed(self, label):
        """A DARK input's gains follow its mode: the gain's list and fader are updated."""
        if not label.endswith(" Mode"):
            return
        gain = label[:-len(" Mode")] + " Gain"
        options = self.module.choices(self.reading, gain)
        box = self.controls.get(gain)
        if isinstance(box, QComboBox):
            box.blockSignals(True)
            box.clear()
            box.addItems(options)
            box.completer().model().setStringList(options)
            box.setEditText(self.values.get(gain, ""))
            box.blockSignals(False)
        if gain in self.faders:
            fader = self.faders[gain][0]
            fader.blockSignals(True)
            fader.setRange(0, len(options) - 1)
            self.faders[gain] = (fader, options)
            fader.blockSignals(False)

    def set_editable(self, on, why="Tick Allow changes to change values"):
        """Controls usable only with Allow changes (the meters keep moving)."""
        for widget in list(self.controls.values()) + [f for f, _ in self.faders.values()]:
            widget.setEnabled(on)
            if not on:
                widget.setToolTip(why)

    # --- models -------------------------------------------------------------------------

    def _divine(self, box):
        mixes = glensound.MIXES[1:]
        columns = [(_mix_heading(mix), self.names.get(i + 1, "") if i < 4 else "Mix", [i])
                   for i, mix in enumerate(mixes)] + [("Out", "Speaker", [7])]

        def per_input(what):
            return ["Channel %d %s" % (n, what) for n in range(1, 5)] + [None] * 4

        self._strips(box, columns, [
            ("Mix On", ["Mix %s" % m for m in mixes] + [None]),
            ("EQ", ["Mix %s EQ" % m for m in mixes] + [None]),
            ("Level", per_input("Trim")[:7] + ["Volume"]),
            ("Delay", per_input("Delay")),
            ("Speech", per_input("Speech Filter")),
        ], {0: "Channel 1 Trim", 1: "Channel 2 Trim", 2: "Channel 3 Trim",
            3: "Channel 4 Trim", 7: "Volume"})
        self._mark_mix(self.values.get("Mix"))
        self._forms(box, [
            ("Output", ["Mix", "LF Cut", "Phase Invert", "DAC Filter", "Speaker Group"]),
            ("Levels", ["Lineup", "Volume Boost", "Volume Limit", "Min Volume"]),
            ("Priority", ["Priority 1", "Priority 2", "Priority 3", "Solo Dim", "Min Solo"]),
            ("Panel", ["Front Pot", "Mix Buttons", "Rear Buttons", "Dark Mode", "Meter Mode",
                       "Brightness", "Power Save"])])

    def _spark(self, box):
        # Meters: 0-7 the Dante outputs (the microphone on output 1), 8-15 the Dante inputs
        # (cues 1-4 on inputs 1-4). The other channels have no meter of their own.
        channels = glensound.SPARK_CHANNELS
        columns = [("Mic", "Microphone", [0])] + [
            (ch, self.names.get(i + 1, "") if i < 4 else "", [8 + i] if i < 4 else [])
            for i, ch in enumerate(channels)]
        self._strips(box, columns, [
            ("Level", ["Mic Gain"] + ["%s Level" % ch for ch in channels]),
            ("Pan", [None] + ["%s Pan" % ch for ch in channels]),
            ("Pot Mode", [None] + ["%s Pot Mode" % ch for ch in channels]),
            ("Phantom", ["Phantom Power"] + [None] * 8),
            ("Compressor", ["Compressor"] + [None] * 8),
        ], {0: "Mic Gain", **{i + 1: "%s Level" % ch for i, ch in enumerate(channels)}})
        self._forms(box, [
            ("Buttons", ["PGM Mode", "TB1 Mode", "TB2 Mode", "TB3 Mode", "TB1 Mutes PGM",
                         "TB2 Mutes PGM", "TB3 Mutes PGM"]),
            ("Locks", ["Mic Gain Lock", "Phantom Power Lock"]),
            ("Audio", ["ADC Filter", "DAC Filter"])])

    def _dark(self, box, inputs, meters):
        columns = [("In %d" % (i + 1), self.names.get(i + 1, ""), meters(i))
                   for i in range(inputs)]
        self._strips(box, columns, [
            ("Mode", ["Input %d Mode" % (i + 1) for i in range(inputs)]),
            ("Gain", ["Input %d Gain" % (i + 1) for i in range(inputs)]),
        ], {i: "Input %d Gain" % (i + 1) for i in range(inputs)})

    def _dark8mai(self, box):
        self._dark(box, 8, lambda i: [i])
        self._forms(box, [("Audio", ["ADC Filter"])])

    def _dark1616m(self, box):
        # Meters: 0-15 the inputs (to the Dante outputs), 16-31 the outputs (from the Dante
        # inputs): a strip shows both.
        self.strip = 84
        self._dark(box, 16, lambda i: [i, 16 + i])
        pairs = ["Inputs %d-%d" % (2 * p + 1, 2 * p + 2) for p in range(8)]
        self._forms(box, [
            ("Sources", [(p, p + " Source") for p in pairs]),
            ("Pairing", [(p, p + " Pairing") for p in pairs]),
            ("Audio", ["ADC Filter", "DAC Filter"])])

    def sizeHint(self):
        return QSize(900, super().sizeHint().height())


def _mix_heading(mix):
    """A Divine mix as its strip is headed: "Ch 1" -> "In 1", "Ch 1+2" -> "1+2"."""
    rest = mix[3:]
    return "In %s" % rest if rest.isdigit() else rest.replace("-", "–")


class PreampPage(GlensoundPage):
    """A Yamaha preamp (RMP-D8, Rio, Tio) over RCP: a strip per input with its meter and
    gain fader, +48V, HPF and HPF frequency; the device's mute under the strips."""

    from .. import yamaharcp as module

    def _build(self, box):
        inputs = self.reading.get("inputs") or 8
        if inputs > 8:
            self.strip = 84  # (as the DARK1616M's)
        columns = [("In %d" % n, self.names.get(n, ""), [n - 1]) for n in range(1, inputs + 1)]
        self._strips(box, columns, [
            ("Gain", ["Input %d Gain" % n for n in range(1, inputs + 1)]),
            ("+48V", ["Input %d +48V" % n for n in range(1, inputs + 1)]),
            ("HPF", ["Input %d HPF" % n for n in range(1, inputs + 1)]),
            ("HPF Freq", ["Input %d HPF Freq" % n for n in range(1, inputs + 1)]),
        ], {n - 1: "Input %d Gain" % n for n in range(1, inputs + 1)})
        self._forms(box, [("Device", ["Mute"])])

    @staticmethod
    def has_page(reading):
        return bool(reading.get("settings"))
