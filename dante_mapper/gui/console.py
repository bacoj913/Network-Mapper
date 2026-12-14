"""Settings → Appearance → Style → Console: the app drawn as a mixing console. A gray (light)
or charcoal (dark) chassis; raised keys, lit orange when on; lists, fields and the map sunk in
as blue LCD screens; modules (map cards, Monitoring tiles, channel strips) raised off the
chassis with a gloss on their title bars; classic scroll bars.

theme.py holds the palettes (CONSOLE_LIGHT, CONSOLE_DARK) and calls `sheet` for the style
sheet; the pages call `raised`, `edges` and `gloss` when `on()`."""

import os
import tempfile

import math
import random
import time

from PySide6.QtCore import QEvent, QMargins, QObject, QPoint, QPointF, QRectF, QSizeF, Qt, QTimer
from PySide6.QtGui import QColor, QImage, QLinearGradient, QPainter, QPainterPath, QPen, \
    QPixmap, QPolygonF, QRadialGradient
from PySide6.QtWidgets import QAbstractItemView, QAbstractScrollArea, QGraphicsEffect, \
    QGraphicsView, QHeaderView, QTableView, QTreeView, QWidget

from . import theme

# The colors of the 3D edges, by theme (dark: True).
KEY = {  # a raised key: a face lit from above, a light top edge, a dark bottom edge
    False: ("background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #eceef1, "
            "stop:0.5 #d3d7dc, stop:1 #b4b9c1); border: 1px solid #686e78; "
            "border-top-color: #f4f5f7; border-left-color: #dfe2e6; "
            "border-bottom-color: #4a4f57; border-right-color: #5d636c;"),
    True: ("background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #545a63, "
           "stop:0.5 #3e434a, stop:1 #2f3339); border: 1px solid #16181b; "
           "border-top-color: #6c727b; border-left-color: #5a6069; "
           "border-bottom-color: #0d0e10; border-right-color: #14161a; color: #e6eaef;")}
HOVER = {False: "stop:0 #f4f5f7, stop:0.5 #dde0e4, stop:1 #c0c5cc",
         True: "stop:0 #5f666f, stop:0.5 #484e56, stop:1 #383c43"}
LIT = ("background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #ffc49a, "
       "stop:0.5 #f68a4c, stop:1 #e0581e); color: #2a1206; border: 1px solid #9c3f14; "
       "border-top-color: #ffd9bd; border-bottom-color: #7a2c0a;")
SUNK = {  # a field or list set into the chassis: dark top edge, light bottom edge
    False: ("border: 1px solid #7b818b; border-top-color: #4a4f57; border-left-color: "
            "#5d636c; border-bottom-color: #f2f4f6; border-right-color: #e3e6ea;"),
    True: ("border: 1px solid #16181b; border-top-color: #0a0b0d; border-left-color: "
           "#101215; border-bottom-color: #4e545d; border-right-color: #3e434a;")}
BEZEL = {  # a screen's recessed edge (the map, the sidebar, Details)
    False: ("border: 2px solid #7b818b; border-top-color: #5d636c; border-left-color: "
            "#6a7079; border-bottom-color: #eef0f3; border-right-color: #dde0e4;"),
    True: ("border: 2px solid #16181b; border-top-color: #0c0d0f; border-left-color: "
           "#121417; border-bottom-color: #4e545d; border-right-color: #3e434a;")}
PICK = {False: "background: #1f3550; color: #d6e7f0;",
        True: "background: #2f6a94; color: #ffffff;"}
BAR = {False: "stop:0 #cdd1d7, stop:1 #aeb3bb", True: "stop:0 #3d424a, stop:1 #2a2e34"}
HI = {False: "#e8eaee", True: "#4e545d"}
LO = {False: "#7b818b", True: "#0d0e10"}
# Alternate rows embossed: the stripe, its light top edge and its dark bottom edge.
STRIPE = {False: ("#c4d9e6", "#eef6fb", "#9fb6c6"), True: ("#14304a", "#24496a", "#07131d")}
ARROW = {False: "#1c2533", True: "#e6eaef"}
CHECKER = {False: ("#e4e7eb", "#b7bcc4"), True: ("#3a3f46", "#24282e")}
SCROLL = 17  # px: a classic scroll bar's width and the size of its arrow buttons


# Console's keys: a video switcher's. Light gray translucent caps with a bright top edge and a
# tall dark bottom edge (the key's height), on either chassis; lit, the cap glows from
# inside in the accent (orange or blue). The channel On keys stay the console's orange
# (channel_lit).
SWITCHER_KEY = ("background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #ffffff, "
                "stop:0.14 #f0f2f5, stop:0.55 #dce0e5, stop:0.88 #c3c8cf, stop:1 #a9afb7); "
                "color: #1c2533; border: 1px solid #5d636c; border-top-color: #ffffff; "
                "border-left-color: #e6e9ed; border-right-color: #868c95; "
                "border-bottom: 3px solid #3e434a; border-radius: 4px;")
SWITCHER_HOVER = "stop:0 #ffffff, stop:0.14 #f6f7f9, stop:0.55 #e6e9ed, stop:0.88 #cfd4da, " \
    "stop:1 #b6bcc4"
SWITCHER_LIT = ("background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #f2f8ff, "
                "stop:0.16 #bcdcff, stop:0.55 #66acff, stop:1 #2d74e6); color: #041a3d; "
                "border: 1px solid #1d4fa8; border-top-color: #e8f3ff; "
                "border-left-color: #a9cdfb; border-right-color: #1d4fa8; "
                "border-bottom: 3px solid #143b80; border-radius: 4px;")
SWITCHER_LIT_ORANGE = ("background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #fff5ee, "
                       "stop:0.16 #ffd3b2, stop:0.55 #ff9c5e, stop:1 #e8642a); "
                       "color: #2a1206; border: 1px solid #9c3f14; "
                       "border-top-color: #fff0e4; border-left-color: #ffc9a3; "
                       "border-right-color: #9c3f14; border-bottom: 3px solid #7a2c0a; "
                       "border-radius: 4px;")


# Plasma (always dark): the chassis near black; the screens black, lit orange.
PLASMA_PICK = "background: #5a2008; color: #ffd6b8;"
PLASMA_STRIPE = ("#140905", "#24120a", "#040100")
# Its keys: black glass, as the screens, with amber legends; on, the key glows ember orange.
PLASMA_KEY = ("background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #5a3e2e, "
              "stop:0.45 #36231a, stop:0.55 #2a1a12, stop:1 #170c07); "
              "border: 1px solid #000000; border-top-color: #8a6450; "
              "border-left-color: #5e4234; border-bottom-color: #000000; "
              "border-right-color: #0a0503; color: #ffb27a;")
PLASMA_HOVER = "stop:0 #6a4a38, stop:0.45 #422b20, stop:0.55 #331f16, stop:1 #1d0f09"
PLASMA_LIT = ("background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #2a0e04, "
              "stop:0.5 #5a2008, stop:1 #8a3410); color: #ffe2c8; border: 1px solid #ff6a20; "
              "border-top-color: #000000; border-left-color: #1a0802; "
              "border-bottom-color: #ffa060;")  # (pressed in, glowing)
# Plasma on the slate chassis (Dark theme off): cream keys, dark labels.
SLATE_KEY = ("background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #ebe6d8, "
             "stop:0.5 #d8d2c1, stop:1 #bfb8a5); border: 1px solid #23262a; "
             "border-top-color: #f6f2e8; border-left-color: #e2ddcf; "
             "border-bottom-color: #1a1c1f; border-right-color: #3a3d42; color: #1d1f22;")
SLATE_HOVER = "stop:0 #f3efe4, stop:0.5 #e2dccc, stop:1 #cbc4b2"
SLATE_INK = "#1d1f22"  # the keys' labels and icons
SLATE_BAR = "stop:0 #5a616b, stop:1 #454b53"
SLATE_HI, SLATE_LO = "#6c747e", "#1d2024"


# Classic (light only): the late-90s desktop. Gray keys with 3D edges (white top and left,
# dark bottom and right), pressed in when on; white screens sunk in; navy selection.
CLASSIC_KEY = ("background: #c0c0c0; color: #000000; border: 2px solid #404040; "
               "border-top-color: #ffffff; border-left-color: #ffffff;")
CLASSIC_HOVER = "stop:0 #c0c0c0, stop:1 #c0c0c0"  # (no hover in the period)
CLASSIC_LIT = ("background: #e0e0e0; color: #000000; border: 2px solid #ffffff; "
               "border-top-color: #404040; border-left-color: #404040;")
CLASSIC_SUNK = ("border: 2px solid #ffffff; border-top-color: #808080; "
                "border-left-color: #808080;")
CLASSIC_TITLE = "#000080"  # a Windows title bar: navy, white bold text
CLASSIC_PICK = "background: #000080; color: #ffffff;"
CLASSIC_BAR = "stop:0 #c0c0c0, stop:1 #c0c0c0"
CLASSIC_HI, CLASSIC_LO = "#ffffff", "#808080"
CLASSIC_CHECKER = ("#ffffff", "#c0c0c0")


def on():
    """Whether the Console style (or Plasma or Classic, built on it) is in use."""
    return theme.MODE.get("style") in ("console", "plasma", "classic")


def tube():
    """Whether the CRT style is in use: the Console style with curved tube screens over it
    (theme.OVERLAYS)."""
    return theme.MODE.get("overlay") == "crt"


def classic():
    """Whether the Classic style is in use."""
    return theme.MODE.get("style") == "classic"


def plasma():
    """Whether the Plasma style is in use."""
    return theme.MODE.get("style") == "plasma"


def slate():
    """Whether Plasma is on its slate chassis (Dark theme off)."""
    return plasma() and bool(theme.MODE.get("slate"))


def key_ink():
    """The color of the keys' icons: dark on Plasma's cream keys, else None (the text color)."""
    return SLATE_INK if slate() else None


def lit():
    """The style's lit key (a style sheet's declarations): for keys styled on their own."""
    return _lit()


def switcher():
    """Whether the keys are video switcher keys: Console and CRT, with either accent."""
    return theme.MODE.get("style") == "console"


def blue():
    """Whether Console (or CRT) has the Blue accent: keys lit blue."""
    return switcher() and theme.MODE.get("accent") == "blue"


def channel_lit():
    """A channel's On key lit: always the console's orange (the Blue accent keeps it)."""
    return LIT if switcher() else _lit()


def _default():
    """The default button (OK): the lit key, except in Plasma, whose lit key is pressed in;
    there the plain key, so OK does not look stuck down."""
    return PLASMA_KEY if plasma() and not slate() else _lit()


def _key(dark):
    if switcher():  # (the earlier key, as tall as a lit switcher key: its thick base)
        return KEY[dark] + " border-bottom-width: 3px; border-radius: 4px;"
    return CLASSIC_KEY if classic() else SLATE_KEY if slate() else PLASMA_KEY if plasma() \
        else KEY[dark]


def _hover(dark):
    return CLASSIC_HOVER if classic() else SLATE_HOVER if slate() else PLASMA_HOVER \
        if plasma() else HOVER[dark]


def _lit():
    if switcher():
        return SWITCHER_LIT if blue() else SWITCHER_LIT_ORANGE
    return CLASSIC_LIT if classic() else PLASMA_LIT if plasma() and not slate() else LIT


def _stripe(dark):
    if classic():  # (no stripes: plain white rows)
        return ("#ffffff", "#ffffff", "#ffffff")
    return PLASMA_STRIPE if plasma() else STRIPE[dark]


def _assets(dark):
    """The scroll bars' arrows and checkered track, drawn once per theme into a folder of their
    own: {"a_up", "a_down", "a_left", "a_right", "checker": path} (style sheets take images
    only as files; each arrow has an @2x copy for Retina screens)."""
    folder = os.path.join(tempfile.gettempdir(), "network-mapper-console-%s-%d" % (
        "classic" if classic() else "dark" if dark else "light",
        os.getuid() if hasattr(os, "getuid") else 0))
    os.makedirs(folder, exist_ok=True)
    ink = QColor("#000000" if classic() else ARROW[dark])
    shapes = {"a_up": ((7, 4), [(0, 4), (7, 4), (3.5, 0)]),
              "a_down": ((7, 4), [(0, 0), (7, 0), (3.5, 4)]),
              "a_left": ((4, 7), [(4, 0), (4, 7), (0, 3.5)]),
              "a_right": ((4, 7), [(0, 0), (0, 7), (4, 3.5)])}
    out = {}
    for key, (size, points) in shapes.items():
        path = os.path.join(folder, key + ".png")
        for scale, name in ((1, path), (2, path.replace(".png", "@2x.png"))):
            image = QImage(size[0] * scale, size[1] * scale, QImage.Format_ARGB32)
            image.fill(0)
            with QPainter(image) as p:
                p.setRenderHint(QPainter.Antialiasing)
                p.scale(scale, scale)
                p.setPen(Qt.NoPen)
                p.setBrush(ink)
                p.drawPolygon(QPolygonF([QPointF(*pt) for pt in points]))
            image.save(name)
        out[key] = path.replace(os.sep, "/")
    tick = os.path.join(folder, "tick.png")  # (Classic: a checked box's tick)
    for scale, name in ((1, tick), (2, tick.replace(".png", "@2x.png"))):
        image = QImage(9 * scale, 9 * scale, QImage.Format_ARGB32)
        image.fill(0)
        with QPainter(image) as p:
            p.scale(scale, scale)
            p.setPen(QPen(QColor("#000000"), 2))
            p.drawPolyline(QPolygonF([QPointF(1.5, 4.5), QPointF(3.5, 6.5), QPointF(7.5, 2)]))
        image.save(name)
    out["tick"] = tick.replace(os.sep, "/")
    check = QImage(2, 2, QImage.Format_RGB32)
    a, b = (QColor(x) for x in (CLASSIC_CHECKER if classic() else CHECKER[dark]))
    for x in range(2):
        for y in range(2):
            check.setPixelColor(x, y, a if (x + y) % 2 == 0 else b)
    out["checker"] = os.path.join(folder, "checker.png").replace(os.sep, "/")
    check.save(out["checker"])
    return out


def sheet(c, dark):
    """The style sheet added after theme.stylesheet's (whose corners it squares to 2 px):
    keys, lit keys, sunk fields and lists, screens, chassis bars, classic scroll bars and
    embossed alternate rows. `c`: the theme's colors by key, as names."""
    stripe = _stripe(dark)
    old = classic()
    values = dict(c, key=_key(dark), hover=_hover(dark), lit=_lit(), default=_default(),
                  sunk=CLASSIC_SUNK if old else SUNK[dark],
                  bezel=CLASSIC_SUNK if old else BEZEL[dark],
                  pick=CLASSIC_PICK if old else PLASMA_PICK if plasma() else PICK[dark],
                  bar=CLASSIC_BAR if old else SLATE_BAR if slate() else BAR[dark],
                  hi=CLASSIC_HI if old else SLATE_HI if slate() else HI[dark],
                  lo=CLASSIC_LO if old else SLATE_LO if slate() else LO[dark],
                  stripe=stripe[0], ehi=stripe[1], elo=stripe[2],
                  size=SCROLL, r=corner(), **_assets(dark))
    return """
QPushButton, QComboBox, QToolButton[segment="true"], QHeaderView::section { %(key)s }
QPushButton:default { %(default)s }
QPushButton:hover, QComboBox:hover, QToolButton[segment="true"]:hover {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, %(hover)s); }
QPushButton:pressed, QToolButton[segment="true"]:checked,
QListWidget#settingsList::item:selected { %(lit)s }
QToolButton[segment="true"]:checked { border-left-width: 1px; }
QLineEdit, QSpinBox, QDoubleSpinBox, QPlainTextEdit, QTextEdit { %(sunk)s
    background: %(base)s; }
QTreeView, QTableView, QListView { %(sunk)s }
MapView { %(bezel)s }
Sidebar, DetailsPanel { background: %(base)s; %(bezel)s }
DetailsPanel QTextBrowser { background: %(base)s; border: none; }
QMenu::item:selected, QTableView::item:selected, QTreeView::item:selected,
QListView::item:selected { %(pick)s }
QHeaderView::section { color: %(text)s; }
QMenuBar, QStatusBar, QWidget#pagebar { background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
    %(bar)s); border-top: 1px solid %(hi)s; border-bottom: 1px solid %(lo)s; }
QToolBar { background: qlineargradient(x1:0, y1:0, x2:0, y2:1, %(bar)s);
    border-bottom: 1px solid %(lo)s; }
QToolBar QToolButton { %(key)s padding: 3px; border-radius: %(r)s; }
QToolBar QToolButton:checked { %(lit)s }
QCheckBox::indicator { width: 13px; height: 13px; background: %(base)s; %(sunk)s }
QCheckBox::indicator:checked { %(lit)s }
QGroupBox { background: qlineargradient(x1:0, y1:0, x2:0, y2:1, %(bar)s);
    border: 1px solid %(lo)s; border-top-color: %(hi)s; }
QSlider::handle:vertical { %(key)s }
QScrollBar:vertical { width: %(size)dpx; margin: %(size)dpx 0 %(size)dpx 0; border: none;
    background: %(alt)s; }
QScrollBar:horizontal { height: %(size)dpx; margin: 0 %(size)dpx 0 %(size)dpx; border: none;
    background: %(alt)s; }
QScrollBar::add-page, QScrollBar::sub-page { background: url(%(checker)s); }
QScrollBar::handle { %(key)s border-radius: 0px; margin: 0px; }
QScrollBar::handle:vertical { min-height: 20px; }
QScrollBar::handle:horizontal { min-width: 20px; }
QScrollBar::sub-line:vertical { %(key)s border-radius: 0px; height: %(size)dpx;
    width: %(size)dpx; subcontrol-position: top; subcontrol-origin: margin; }
QScrollBar::add-line:vertical { %(key)s border-radius: 0px; height: %(size)dpx;
    width: %(size)dpx; subcontrol-position: bottom; subcontrol-origin: margin; }
QScrollBar::sub-line:horizontal { %(key)s border-radius: 0px; width: %(size)dpx;
    height: %(size)dpx; subcontrol-position: left; subcontrol-origin: margin; }
QScrollBar::add-line:horizontal { %(key)s border-radius: 0px; width: %(size)dpx;
    height: %(size)dpx; subcontrol-position: right; subcontrol-origin: margin; }
QScrollBar::sub-line:pressed, QScrollBar::add-line:pressed { %(sunk)s background: %(alt)s; }
QScrollBar::up-arrow:vertical { image: url(%(a_up)s); width: 7px; height: 4px; }
QScrollBar::down-arrow:vertical { image: url(%(a_down)s); width: 7px; height: 4px; }
QScrollBar::left-arrow:horizontal { image: url(%(a_left)s); width: 4px; height: 7px; }
QScrollBar::right-arrow:horizontal { image: url(%(a_right)s); width: 4px; height: 7px; }
QTableView, QTreeView, QListView { alternate-background-color: %(base)s; }
QTableView::item:alternate, QTreeView::item:alternate, QListView::item:alternate {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 %(ehi)s, stop:0.08 %(stripe)s,
    stop:0.92 %(stripe)s, stop:1 %(elo)s); }
QTableView::item:alternate:selected, QTreeView::item:alternate:selected,
QListView::item:alternate:selected { %(pick)s }
QTabBar::tab { %(key)s padding: 4px 12px; margin-right: -1px; border-radius: 0px; }
QTabBar::tab:first { border-top-left-radius: %(r)s; border-bottom-left-radius: %(r)s; }
QTabBar::tab:last { border-top-right-radius: %(r)s; border-bottom-right-radius: %(r)s; }
QTabBar::tab:only-one { border-radius: %(r)s; }
QTabBar::tab:hover { background: qlineargradient(x1:0, y1:0, x2:0, y2:1, %(hover)s); }
QTabBar::tab:selected { %(lit)s }
""" % values + (CLASSIC_EXTRA % values if old else "") + (SWITCHER_EXTRA if switcher() else "")


# Switcher keys are larger caps than a console's keys.
SWITCHER_EXTRA = """
QPushButton { padding: 5px 14px; min-height: 16px; }
"""


# Classic: the default button outlined in black (not pressed in), list selections navy.
CLASSIC_EXTRA = """
QPushButton:default { %(key)s border-bottom-color: #000000; border-right-color: #000000; }
QPushButton:pressed { %(lit)s }
QListWidget#settingsList::item:selected { %(pick)s }
QCheckBox::indicator:checked { background: #ffffff; %(sunk)s image: url(%(tick)s); }
"""


def segmented(c, dark, padding="4px 8px"):
    """The style sheet of a row of tab keys (the page tabs; Primary / Secondary / Both): raised
    keys side by side, the chosen one lit. `c`: the theme's colors by key, as names."""
    return ("QToolButton { %(key)s padding: %(pad)s; margin: 0; border-radius: 0px; }"
            "QToolButton#first { border-top-left-radius: %(r)s;"
            " border-bottom-left-radius: %(r)s; }"
            "QToolButton#last { border-top-right-radius: %(r)s;"
            " border-bottom-right-radius: %(r)s; }"
            "QToolButton:hover { background: qlineargradient(x1:0, y1:0, x2:0, y2:1, %(hover)s); }"
            "QToolButton:checked { %(lit)s }"
            "QToolButton:disabled { color: %(faint)s; }"
            % {"key": _key(dark), "pad": padding, "r": corner(), "hover": _hover(dark),
               "lit": _lit(), "faint": c["faint"]})


def corner():
    """Every key's and tab's corner radius: 2 px; square in Classic; 4 px in Console and CRT
    (switcher keys)."""
    return "0px" if classic() else "4px" if switcher() else "2px"


def keys(c, dark):
    """The style sheet of a group of separate keys (the map's and Monitoring's zoom keys):
    each raised, with the corner radius of every key; the group's frame not drawn."""
    return ("QFrame#zoom { border: none; background: transparent; }"
            "QFrame#zoomDivider { background: transparent; }"
            "QToolButton { %(key)s padding: 0; border-radius: %(r)s; }"
            "QToolButton:hover { background: qlineargradient(x1:0, y1:0, x2:0, y2:1, %(hover)s); }"
            "QToolButton:pressed, QToolButton:checked { %(lit)s }"
            % {"key": _key(dark), "r": corner(), "hover": _hover(dark), "lit": _lit()})


def _alpha(name, alpha):
    color = QColor(name)
    color.setAlphaF(alpha)
    return color


def raised(p, rect, radius, fill=None):
    """A module on the chassis: a soft shadow under its bottom edge and, given a fill, its face
    lit from above."""
    dark = theme.is_dark()
    if classic():  # (no shadows in the period: a flat face)
        if fill is not None:
            p.fillRect(rect, QColor(fill))
        return
    p.save()
    p.setRenderHint(QPainter.Antialiasing)
    for offset, alpha in ((3, .10), (2, .16), (1, .22)):
        shadow = QPainterPath()
        shadow.addRoundedRect(rect.translated(0, offset), radius, radius)
        p.fillPath(shadow, _alpha("#000000", alpha * (1.6 if dark else 1)))
    if fill is not None:
        face = QPainterPath()
        face.addRoundedRect(rect, radius, radius)
        grad = QLinearGradient(rect.topLeft(), rect.bottomLeft())
        base = QColor(fill)
        grad.setColorAt(0, base.lighter(135 if dark else 112))
        grad.setColorAt(1, base.darker(108))
        p.fillPath(face, grad)
    p.restore()


def edges(p, rect, radius, mark=None):
    """A module's outline: a light top edge and a dark bottom edge; `mark` (a QColor): an
    error's or warning's outline in its color instead."""
    dark = theme.is_dark()
    if classic():
        _bevel(p, rect, mark)
        return
    p.save()
    p.setRenderHint(QPainter.Antialiasing)
    p.setBrush(Qt.NoBrush)
    inner = rect.adjusted(0.5, 0.5, -0.5, -0.5)
    path = QPainterPath()
    path.addRoundedRect(inner, radius, radius)
    if mark is not None:
        p.setPen(QPen(mark, 2))
    else:
        grad = QLinearGradient(inner.topLeft(), inner.bottomLeft())
        grad.setColorAt(0, _alpha("#ffffff", .30 if dark else .95))
        grad.setColorAt(.12, _alpha("#ffffff", 0))
        grad.setColorAt(.88, _alpha("#000000", 0))
        grad.setColorAt(1, _alpha("#000000", .75 if dark else .45))
        p.setPen(QPen(grad, 1.2))
    p.drawPath(path)
    p.restore()


def _bevel(p, rect, mark=None):
    """Classic: a square 3D edge, white top and left, dark bottom and right (two pixels each,
    as the period's windows); `mark`: an error's or warning's outline in its color instead."""
    r = rect.toRect() if hasattr(rect, "toRect") else rect
    p.save()
    p.setRenderHint(QPainter.Antialiasing, False)
    if mark is not None:
        p.setPen(QPen(mark, 2))
        p.setBrush(Qt.NoBrush)
        p.drawRect(r.adjusted(1, 1, -1, -1))
    else:
        for inset, light, dark in ((0, "#ffffff", "#404040"), (1, "#dfdfdf", "#808080")):
            x0, y0 = r.left() + inset, r.top() + inset
            x1, y1 = r.right() - inset, r.bottom() - inset
            p.setPen(QColor(light))
            p.drawLine(x0, y0, x1, y0)
            p.drawLine(x0, y0, x0, y1)
            p.setPen(QColor(dark))
            p.drawLine(x0, y1, x1, y1)
            p.drawLine(x1, y0, x1, y1)
    p.restore()


def gloss(p, rect, radius):
    """A title bar's gloss: lighter at the top, a little darker under its middle."""
    if classic():  # (flat in the period)
        return
    dark = theme.is_dark()
    p.save()
    p.setRenderHint(QPainter.Antialiasing)
    path = QPainterPath()
    path.addRoundedRect(rect, radius, radius)
    grad = QLinearGradient(rect.topLeft(), rect.bottomLeft())
    grad.setColorAt(0, _alpha("#ffffff", .16 if dark else .38))
    grad.setColorAt(.5, _alpha("#ffffff", .06))
    grad.setColorAt(.51, _alpha("#000000", 0))
    grad.setColorAt(1, _alpha("#000000", .22 if dark else .10))
    p.fillPath(path, grad)
    p.restore()


def module(p, rect, radius, fill, mark=None):
    """A raised module with its edges (raised, then edges)."""
    raised(p, rect, radius, fill)
    edges(p, rect, radius, mark)


def screen_rows(p, rect, row_height, top_offset=0):
    """A grid drawn as a screen: its base, then every other row as a stripe between its two
    grid lines (rect: the rows' area). No embossed edges: beside the grid lines they read as
    doubled lines."""
    c = theme.shared_colors()
    stripe = QColor(_stripe(theme.is_dark())[0])
    p.fillRect(rect, c["base"])
    rows = int(rect.height() // row_height)
    for n in range(1, rows, 2):
        y = rect.y() + top_offset + n * row_height
        p.fillRect(QRectF(rect.x(), y + 1, rect.width(), row_height - 1), stripe)


# --- CRT glass over the screens ------------------------------------------------------------

_GLASS = {}  # (width, height, dark, ratio) -> the glass, drawn once for each size
CORNER_R = 6  # px: a screen's rounded corners (small: text at a corner is not hidden)
CORNER_SOFT = 2  # px: the soft edge where a screen's rounded corner meets the bezel


def _glass(width, height, dark, ratio=1.0):
    """A screen's glass: the CRT style's glass without its bezel (the phosphor mask, scan
    lines, the corners darker, a small highlight), its corners slightly rounded."""
    key = (width, height, dark, ratio, plasma(), tube())
    if key in _GLASS:
        return _GLASS[key]
    if plasma():
        _GLASS[key] = _plasma_glass(width, height, ratio)
        return _GLASS[key]
    if tube():
        _GLASS[key] = _tube_glass(width, height, dark, ratio)
        return _GLASS[key]
    if len(_GLASS) > 32:
        _GLASS.clear()
    image = QImage(max(1, int(width * ratio)), max(1, int(height * ratio)),
                   QImage.Format_ARGB32_Premultiplied)
    image.setDevicePixelRatio(ratio)
    image.fill(Qt.transparent)
    rect = QRectF(0, 0, width, height)
    p = QPainter(image)
    _tube_face(p, width, height, dark, ratio)  # (the CRT's glass, without its bezel)
    p.setRenderHint(QPainter.Antialiasing)
    # The corners rounded: the bezel's color outside the curve, its edge soft (the glass
    # curving into the bezel), not a hard cut.
    radius = min(CORNER_R, min(width, height) / 8)
    corners = QPainterPath()
    corners.addRect(rect)
    bezel = QColor(LO[dark])
    for i in range(CORNER_SOFT, -1, -1):
        inside = QPainterPath()
        inside.addRoundedRect(rect, radius + i, radius + i)
        bezel.setAlphaF(.18 if i else 1.0)
        p.fillPath(corners.subtracted(inside), bezel)
    p.end()
    _GLASS[key] = image
    return image


def _tube_shape(rect, bow, radius):
    """A CRT's visible face: a rectangle whose sides bow outward (the tube's curve seen
    through the bezel), its corners rounded and pulled in."""
    x0, y0, x1, y1 = rect.left(), rect.top(), rect.right(), rect.bottom()
    r = radius
    path = QPainterPath(QPointF(x0 + r, y0 + bow))
    path.quadTo(QPointF((x0 + x1) / 2, y0 - bow), QPointF(x1 - r, y0 + bow))  # (top)
    path.quadTo(QPointF(x1 - bow * .2, y0 + bow * .2), QPointF(x1 - bow, y0 + r))
    path.quadTo(QPointF(x1 + bow, (y0 + y1) / 2), QPointF(x1 - bow, y1 - r))  # (right)
    path.quadTo(QPointF(x1 - bow * .2, y1 - bow * .2), QPointF(x1 - r, y1 - bow))
    path.quadTo(QPointF((x0 + x1) / 2, y1 + bow), QPointF(x0 + r, y1 - bow))  # (bottom)
    path.quadTo(QPointF(x0 + bow * .2, y1 - bow * .2), QPointF(x0 + bow, y1 - r))
    path.quadTo(QPointF(x0 - bow, (y0 + y1) / 2), QPointF(x0 + bow, y0 + r))  # (left)
    path.quadTo(QPointF(x0 + bow * .2, y0 + bow * .2), QPointF(x0 + r, y0 + bow))
    path.closeSubpath()
    return path


def _tube_curve(width, height):
    """A tube's face on a screen this size: (how far its sides bow, its corners' radius)."""
    short = min(width, height)
    return max(1.0, min(10.0, short * .02)), max(3.0, min(22.0, short * .07))


def tube_inset(width, height):
    """px: how far in a screen's content starts in the CRT style, so the tube's curved
    edge, corners and inner shadow cover only the margin, never the content."""
    bow, radius = _tube_curve(width, height)
    return int(math.ceil(bow * 2 + radius * .35))


def refresh_screens():
    """Each screen fitted to the style again (after a style change): its content inside
    the tube in CRT, to its edges otherwise."""
    _forget_glasses()
    for glass in _GLASSES:
        glass._place()
        glass.update()


_TEXTURE = {}  # (width, height, dark, ratio) -> the screen's texture, drawn once per size
TEXTURE_LIT = .035  # dark: how much the lit scan lines and the phosphor mask light up black


def _texture(width, height, dark, ratio=1.0):
    """The tube's phosphor mask (fine RGB stripes) and scan lines (every 3 screen pixels, 2
    lit, 1 dark; on a standard screen, scan lines only, every 2), for Console and CRT. Dark:
    light, drawn in Screen mode (crt), so they show on the dark background and hardly at
    all on light text; light: dark lines over the light background, which mark dark text as
    little."""
    key = (width, height, dark, ratio)
    if key in _TEXTURE:
        return _TEXTURE[key]
    if len(_TEXTURE) > 32:
        _TEXTURE.clear()
    image = QImage(max(1, int(width * ratio)), max(1, int(height * ratio)),
                   QImage.Format_ARGB32_Premultiplied)
    image.setDevicePixelRatio(ratio)
    image.fill(Qt.transparent)
    p = QPainter(image)
    fine = ratio >= 2  # (a standard screen, 1x to 1.75x: no phosphor mask, which crosshatches
    # there, and fainter scan lines every 2 screen pixels, which a fractional scale does not
    # turn into uneven, thick bands)
    if fine:
        stripes = ("#ff2020", "#20ff40", "#3040ff")
        for x in range(0, int(width * ratio)):
            p.fillRect(QRectF(x / ratio, 0, 1 / ratio, height),
                       _alpha(stripes[x % 3], TEXTURE_LIT if dark else .02))
    pitch = 3 if fine else 2
    if dark:  # (the lit lines)
        line = _alpha("#ffffff", TEXTURE_LIT if fine else TEXTURE_LIT * 1.6)
        rows = (y for y in range(int(height * ratio)) if y % pitch != pitch - 1)
    else:  # (the dark gaps between them)
        line = _alpha("#000000", .10 if fine else .09)
        rows = range(pitch - 1, int(height * ratio), pitch)
    for y in rows:
        p.fillRect(QRectF(0, y / ratio, width, 1 / ratio), line)
    p.end()
    _TEXTURE[key] = image
    return image


def _tube_face(p, width, height, dark, ratio):
    """The tube's glass over a screen's face, without its bezel: the light falling off
    toward the corners, a small soft highlight (Console and CRT; the phosphor mask and scan
    lines are _texture's)."""
    rect = QRectF(0, 0, width, height)
    p.setRenderHint(QPainter.Antialiasing)
    # The light falling off toward the edges and, most, the corners.
    fall = QRadialGradient(rect.center(), math.hypot(width, height) / 2)
    fall.setColorAt(0, _alpha("#000000", 0))
    fall.setColorAt(.55, _alpha("#000000", 0))
    fall.setColorAt(.85, _alpha("#000000", .25 if dark else .12))
    fall.setColorAt(1, _alpha("#000000", .6 if dark else .3))
    p.fillRect(rect, fall)
    # A small soft highlight up and to the left, as a room light on curved glass.
    p.save()
    p.translate(width * .26, height * .16)
    p.scale(width * .22, height * .12)
    spot = QRadialGradient(QPointF(0, 0), 1)
    spot.setColorAt(0, _alpha("#ffffff", (.07 if ratio >= 2 else .11) if dark else .10))
    spot.setColorAt(1, _alpha("#ffffff", 0))
    p.fillRect(QRectF(-1, -1, 2, 2), spot)
    p.restore()


def _tube_glass(width, height, dark, ratio=1.0):
    """The CRT style's glass (Console with an overlay): a picture tube seen through its
    bezel. Its face bowed with rounded corners pulled in, an inner shadow where the glass
    meets the bezel, the phosphor mask (fine RGB stripes) and scan lines, the light falling
    off toward the corners, a small soft highlight on the glass. Nothing light across the
    middle: the content under it is not washed out."""
    image = QImage(max(1, int(width * ratio)), max(1, int(height * ratio)),
                   QImage.Format_ARGB32_Premultiplied)
    image.setDevicePixelRatio(ratio)
    image.fill(Qt.transparent)
    rect = QRectF(0, 0, width, height)
    short = min(width, height)
    p = QPainter(image)
    _tube_face(p, width, height, dark, ratio)
    # The face: bowed sides, rounded corners; the bezel outside it, an inner shadow inside.
    bow, radius = _tube_curve(width, height)
    face = _tube_shape(rect.adjusted(bow, bow, -bow, -bow), bow, radius)
    outside = QPainterPath()
    outside.addRect(rect)
    p.fillPath(outside.subtracted(face), QColor(LO[dark]))
    p.setClipPath(face)
    shadow = max(2.0, min(10.0, short * .03))
    for k in range(6, 0, -1):  # (the glass sunk into the bezel: dark at its edge)
        p.setPen(QPen(_alpha("#000000", (.10 if dark else .06)), shadow * k / 3))
        p.setBrush(Qt.NoBrush)
        p.drawPath(face)
    p.end()
    return image


EDGE_PART = .12  # the edges' shading reaches at most this part of a screen's short side


def _edge(width, height, most):
    """How far (px) a screen's edges shade in: `most`, less on a narrow screen (a meter)."""
    return max(1.0, min(most, min(width, height) * EDGE_PART))


def _edges(rect, depth):
    """The four edge gradients' start and end points, `depth` deep."""
    return ((rect.topLeft(), QPointF(0, depth)),
            (rect.bottomLeft(), QPointF(0, rect.height() - depth)),
            (rect.topLeft(), QPointF(depth, 0)),
            (rect.topRight(), QPointF(rect.width() - depth, 0)))


def _plasma_glass(width, height, ratio=1.0):
    """A plasma screen's glass: flat (no curve), the plasma cells a visible dark grid, light
    spilling orange from the panel, a tinted glass sheet in front with a diagonal reflection,
    the edges falling off into the bezel, a lit top edge, the corners barely rounded."""
    image = QImage(max(1, int(width * ratio)), max(1, int(height * ratio)),
                   QImage.Format_ARGB32_Premultiplied)
    image.setDevicePixelRatio(ratio)
    image.fill(Qt.transparent)
    rect = QRectF(0, 0, width, height)
    p = QPainter(image)
    # The cells: dark rows and columns every 3 screen pixels (each lit cell 2 x 2), fine
    # whatever the zoom and the display's scale.
    for y in range(2, int(height * ratio), 3):
        p.fillRect(QRectF(0, y / ratio, width, 1 / ratio), _alpha("#000000", .15))
    for x in range(2, int(width * ratio), 3):
        p.fillRect(QRectF(x / ratio, 0, 1 / ratio, height), _alpha("#000000", .08))
    # Light spilling from the panel: an orange haze, strongest toward the top.
    haze = QRadialGradient(QPointF(width * .5, height * .2), max(width, height) * .8)
    haze.setColorAt(0, _alpha("#ff6a20", .10))
    haze.setColorAt(1, _alpha("#ff6a20", 0))
    p.fillRect(rect, haze)
    # The glass in front: a diagonal reflection across the upper left.
    sheen = QLinearGradient(QPointF(0, 0), QPointF(width * .6, height * .6))
    sheen.setColorAt(0, _alpha("#ffffff", .07))
    sheen.setColorAt(.35, _alpha("#ffffff", .035))
    sheen.setColorAt(.36, _alpha("#ffffff", 0))
    p.fillRect(rect, sheen)
    # The edges falling off into the bezel, and the glass's lit top edge.
    for start, end in _edges(rect, _edge(width, height, 10)):
        edge = QLinearGradient(start, end)
        edge.setColorAt(0, _alpha("#000000", .45))
        edge.setColorAt(1, _alpha("#000000", 0))
        p.fillRect(rect, edge)
    p.fillRect(QRectF(3, 0, width - 6, 1), _alpha("#ffd2b0", .18))
    corners = QPainterPath()
    corners.addRect(rect)
    inside = QPainterPath()
    radius = min(3, min(width, height) / 8)
    inside.addRoundedRect(rect, radius, radius)
    p.setRenderHint(QPainter.Antialiasing)
    p.fillPath(corners.subtracted(inside), QColor(LO[True]))
    p.end()
    return image


def crt(p, rect):
    """Draw the CRT glass over `rect` (a screen drawn by the caller: a grid)."""
    if not on() or classic() or rect.width() < 8 or rect.height() < 8:
        return
    ratio = p.device().devicePixelRatioF() if p.device() else 1.0
    dark, size = theme.is_dark(), (int(rect.width()), int(rect.height()))
    if not plasma():  # (the mask and scan lines first; dark: lighter, not darker)
        p.save()
        if dark:
            p.setCompositionMode(QPainter.CompositionMode_Screen)
        p.drawImage(QPointF(rect.x(), rect.y()), _texture(*size, dark, ratio))
        p.restore()
    p.drawImage(QPointF(rect.x(), rect.y()), _glass(*size, dark, ratio))


HEADER_MIN = 6  # px: a viewport further down than this has a header above it


class Glass(QWidget):
    """The CRT glass over a screen (the map, a list, the sidebar, Details): a widget on top,
    as large as the screen's viewport, that lets the mouse through."""

    def __init__(self, screen, over):
        super().__init__(screen)
        self.over = over  # (the viewport, or the screen itself)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WA_NoSystemBackground)
        self.setFocusPolicy(Qt.NoFocus)
        over.installEventFilter(self)
        self.dim_until, self.dim = 0.0, 0.0  # (Plasma: a flicker, until then, and how deep)
        self.grain = (0, QPointF())  # (Plasma: the dither frame shown, and its offset)
        self.next_grain = 0.0  # (when the dither moves next on this screen)
        self._place()
        self.show()  # (made after its screen was shown: hidden until shown)
        _GLASSES.append(self)
        self.destroyed.connect(_forget_glasses)

    def _place(self):
        """Over the whole screen, its rounded corners in the screen's corners (over its
        scroll bars too); below a table's or list's header, which is not glass."""
        screen = self.parent().rect()
        if self.over is not self.parent():
            area = self.parent()
            margins = area.viewportMargins() if isinstance(area, QAbstractScrollArea) \
                else QMargins()
            top = self.over.geometry().y() - margins.top()  # (CRT's margin not a header)
            if top > HEADER_MIN:  # (a header above the viewport: start under it)
                screen.setTop(top)
            bar = getattr(area, "verticalScrollBar", lambda: None)()
            if bar is not None and bar.isVisible():  # (the screen ends at its scroll bar,
                # its edge not under the bar; the bar's x in the screen's coordinates: it
                # sits in a container of its own, where its own x is 0)
                screen.setRight(bar.mapTo(area, QPoint(0, 0)).x() - 1)
        self.setGeometry(screen)
        self.raise_()
        self._inset()

    def _inset(self):
        """CRT: the screen's content kept inside the tube's face (viewport margins), so the
        curved edge covers only the margin; none in the other styles."""
        area = self.parent()
        if not isinstance(area, QAbstractScrollArea) or self.over is area:
            return
        # (A table or tree places its headers in its viewport margins: never changed here, or
        # its headers move out of sight.)
        if isinstance(area, (QTableView, QTreeView)):
            return
        m = tube_inset(area.width(), area.height()) if tube() else 0
        if area.viewportMargins() != QMargins(m, m, m, m):
            area.setViewportMargins(m, m, m, m)

    def eventFilter(self, obj, event):
        if event.type() in (QEvent.Resize, QEvent.Move, QEvent.Show):
            self._place()
        return False

    def paintEvent(self, event):
        if not on():
            return
        area = self.parent().screen_rect() if self.over is self.parent() and \
            hasattr(self.parent(), "screen_rect") else QRectF(self.rect())
        if area.width() < 1 or area.height() < 1:
            return
        with QPainter(self) as p:
            p.setClipRegion(event.region())
            crt(p, area)
            if plasma():
                # The dither: a fine grain that moves, most visible in the dark parts.
                frame, offset = self.grain
                tile = QPixmap.fromImage(_dither(frame))  # (its grains one screen pixel)
                tile.setDevicePixelRatio(self.devicePixelRatioF())
                p.drawTiledPixmap(area, tile, offset)
                if time.monotonic() < self.dim_until:  # (a flicker: the screen dips)
                    p.fillRect(area, _alpha("#000000", self.dim))


GLOW = .2  # the halo's strength (0: none)
TRAIL = .45  # the strength of a phosphor trail as it starts
TRAIL_TIME = 1.0  # s: how long a trail takes to fade
FLICKER = (.03, .09)  # how far a flicker dims a screen (at random between)
FLICKER_S = (.08, .3)  # s: how long a flicker lasts (at random between)
FLICKER_EVERY = (30, 120)  # s between flickers (at random between)
GRAIN_EVERY = (.6, 2.5)  # s between dither moves, each screen on its own (at random between)
TICK = 200  # ms: how often the screens are checked for a move


def _blur(pixmap, scale):
    """`pixmap` blurred: made `scale` times smaller, then as large again."""
    small = pixmap.scaled(max(1, pixmap.width() // scale), max(1, pixmap.height() // scale),
                          Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    return small.scaled(pixmap.size(), Qt.IgnoreAspectRatio, Qt.SmoothTransformation)


class Glow(QGraphicsEffect):
    """Plasma: the lit text and lines glow a little (their light spread into a tight halo,
    screened over the screen), and what goes dark leaves a short orange trail, as phosphor
    lag."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.last = None  # the last frame, small (QImage)
        self.trail, self.trail_at = None, 0.0

    def draw(self, painter):
        self.drawSource(painter)
        if not plasma():
            return
        pixmap = self.sourcePixmap(Qt.LogicalCoordinates)
        if pixmap.isNull():
            return
        ratio = pixmap.devicePixelRatio() or 1.0
        target = QRectF(self.sourceBoundingRect(Qt.LogicalCoordinates).topLeft(),
                        QSizeF(pixmap.width() / ratio, pixmap.height() / ratio))
        painter.save()
        painter.setCompositionMode(QPainter.CompositionMode_Screen)  # (lit parts brighten most)
        painter.setOpacity(GLOW)
        halo = _blur(pixmap, 2)  # (a tight halo: the edges stay defined)
        painter.drawPixmap(target, halo, QRectF(halo.rect()))
        trail = self._trail(pixmap)
        if trail is not None:
            age = time.monotonic() - self.trail_at
            painter.setOpacity(TRAIL * (1 - age / TRAIL_TIME))
            painter.drawImage(target, trail, QRectF(trail.rect()))
            QTimer.singleShot(60, self.update)  # (the next step of its fade)
        painter.restore()

    def _trail(self, pixmap):
        """What was lit in the last frame and is dark now (a QImage, at half size), while it
        fades; else None."""
        now = time.monotonic()
        small = pixmap.toImage().scaled(max(1, pixmap.width() // 2),
                                        max(1, pixmap.height() // 2)).convertToFormat(
            QImage.Format_ARGB32_Premultiplied)
        last, self.last = self.last, small
        if last is not None and last.size() == small.size() and last != small:
            gone = QImage(small)  # max(last, now) - now: the parts that went dark
            with QPainter(gone) as p:
                p.setCompositionMode(QPainter.CompositionMode_Lighten)
                p.drawImage(0, 0, last)
                p.setCompositionMode(QPainter.CompositionMode_Difference)
                p.drawImage(0, 0, small)
            self.trail, self.trail_at = gone, now
        if self.trail is not None and now - self.trail_at >= TRAIL_TIME:
            self.trail = None
        return self.trail


_GLOWS = []  # every screen's Glow (on only in Plasma: restyle)


def _glow(viewport):
    """Give a screen its Glow (off outside Plasma)."""
    effect = Glow(viewport)
    effect.setEnabled(plasma())
    viewport.setGraphicsEffect(effect)
    _GLOWS.append(effect)


def restyle():
    """The style changed: the screens' Glow, dither and flicker on in Plasma, off otherwise."""
    for effect in list(_GLOWS):
        try:
            effect.setEnabled(plasma())
        except RuntimeError:  # (its screen is gone)
            _GLOWS.remove(effect)
    _animator().run(plasma())


_GLASSES = []  # every screen's Glass
_DITHER = []  # the dither's frames (tiles of grain), made once


def _forget_glasses(*_args):
    """Drop the glasses whose screens are gone."""
    for glass in list(_GLASSES):
        try:
            glass.isVisible()
        except RuntimeError:
            _GLASSES.remove(glass)


def _dither(n):
    """Dither frame `n`: a 64 px tile of sparse dark and orange grains."""
    if not _DITHER:
        rng = random.Random(7)
        for _ in range(4):
            tile = QImage(64, 64, QImage.Format_ARGB32_Premultiplied)
            tile.fill(Qt.transparent)
            for _dot in range(260):
                tile.setPixelColor(rng.randrange(64), rng.randrange(64),
                                   _alpha("#000000", .22) if rng.random() < .6
                                   else _alpha("#ff7a30", .10))
            _DITHER.append(tile)
    return _DITHER[n]


def _update(widget):
    """Repaint `widget`, if it is still there."""
    try:
        widget.update()
    except RuntimeError:
        pass


class _Animator(QObject):
    """Plasma's motion, at random so that it does not pulse: each visible screen's dither
    moves on its own every GRAIN_EVERY seconds, to a random frame and place; every
    FLICKER_EVERY seconds one screen flickers, FLICKER deep for FLICKER_S seconds."""

    def __init__(self):
        super().__init__()
        self.timer = QTimer(self)
        self.timer.setInterval(TICK)
        self.timer.timeout.connect(self._tick)
        self.next_flicker = 0.0

    def run(self, on):
        if on and not self.timer.isActive():
            self.next_flicker = time.monotonic() + random.uniform(*FLICKER_EVERY)
            self.timer.start()
        elif not on:
            self.timer.stop()

    def _tick(self):
        _forget_glasses()
        shown = [g for g in _GLASSES if g.isVisible()]
        now = time.monotonic()
        if now >= self.next_flicker and shown:
            self.next_flicker = now + random.uniform(*FLICKER_EVERY)
            glass = random.choice(shown)
            glass.dim = random.uniform(*FLICKER)
            glass.dim_until = now + random.uniform(*FLICKER_S)
            glass.update()
            QTimer.singleShot(int((glass.dim_until - now) * 1000) + 20,
                              lambda g=glass: _update(g))
        for glass in shown:
            if now >= glass.next_grain:
                glass.next_grain = now + random.uniform(*GRAIN_EVERY)
                glass.grain = (random.randrange(4), QPointF(random.randrange(64),
                                                            random.randrange(64)))
                glass.update()


_ANIMATORS = []


def _animator():
    """The one _Animator (made with the first screen)."""
    if not _ANIMATORS:
        _ANIMATORS.append(_Animator())
    return _ANIMATORS[0]


class _Screens(QObject):
    """Puts the glass on each screen as it is first shown: the map, the lists and tables,
    the sidebar and the text of Details (not the lists of a drop-down menu)."""

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Show and isinstance(obj, QWidget) and \
                not getattr(obj, "_glass", None):
            name = type(obj).__name__
            if isinstance(obj, (QAbstractItemView, QGraphicsView)):
                if obj.window().windowType() in (Qt.Popup, Qt.ToolTip) or \
                        isinstance(obj, QHeaderView) or \
                        obj.objectName() == "qt_scrollarea_viewport":  # (headers: no glass)
                    return False
                obj._glass = Glass(obj, obj.viewport())
                _glow(obj.viewport())
            elif name == "DetailsPanel":  # (its text only: not the title and keys above it)
                obj._glass = Glass(obj.body, obj.body.viewport())
                _glow(obj.body.viewport())
            elif obj.property("screen") and not _in_scene(obj):
                # (a widget drawn as a screen: an amp's meters, its Sources and Matrix grids;
                # not one on a page drawn in a scene, under that page's own glass)
                obj._glass = Glass(obj, obj)
                _glow(obj)
        return False


_SCREENS = []


def _in_scene(widget):
    """Whether `widget` is on a page shown in a graphics scene (Monitoring's tiles)."""
    while widget is not None:
        if widget.graphicsProxyWidget() is not None:
            return True
        widget = widget.parentWidget()
    return False


def install(app):
    """Watch for screens being shown (once per application)."""
    if not _SCREENS:
        _SCREENS.append(_Screens())
        app.installEventFilter(_SCREENS[0])
