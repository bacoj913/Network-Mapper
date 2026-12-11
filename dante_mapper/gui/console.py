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

from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, QSizeF, Qt, QTimer
from PySide6.QtGui import QColor, QImage, QLinearGradient, QPainter, QPainterPath, QPen, \
    QPixmap, QPolygonF, QRadialGradient
from PySide6.QtWidgets import QAbstractItemView, QGraphicsEffect, QGraphicsView, QHeaderView, \
    QWidget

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


# Plasma (always dark): the chassis near black; the screens black, lit orange.
PLASMA_PICK = "background: #5a2008; color: #ffd6b8;"
PLASMA_STRIPE = ("#140905", "#24120a", "#040100")
PLASMA_KEY = ("background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #4a423d, "
              "stop:0.5 #332d29, stop:1 #241f1c); border: 1px solid #0c0a09; "
              "border-top-color: #5f5650; border-left-color: #4d4540; "
              "border-bottom-color: #060504; border-right-color: #100d0b; color: #ffc49a;")
PLASMA_HOVER = "stop:0 #554c46, stop:0.5 #3c3530, stop:1 #2b2521"
# Plasma on the slate chassis (Dark theme off): cream keys, dark labels.
SLATE_KEY = ("background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #ebe6d8, "
             "stop:0.5 #d8d2c1, stop:1 #bfb8a5); border: 1px solid #23262a; "
             "border-top-color: #f6f2e8; border-left-color: #e2ddcf; "
             "border-bottom-color: #1a1c1f; border-right-color: #3a3d42; color: #1d1f22;")
SLATE_HOVER = "stop:0 #f3efe4, stop:0.5 #e2dccc, stop:1 #cbc4b2"
SLATE_INK = "#1d1f22"  # the keys' labels and icons
SLATE_BAR = "stop:0 #5a616b, stop:1 #454b53"
SLATE_HI, SLATE_LO = "#6c747e", "#1d2024"


def on():
    """Whether the Console style (or Plasma, built on it) is in use."""
    return theme.MODE.get("style") in ("console", "plasma")


def plasma():
    """Whether the Plasma style is in use."""
    return theme.MODE.get("style") == "plasma"


def slate():
    """Whether Plasma is on its slate chassis (Dark theme off)."""
    return plasma() and bool(theme.MODE.get("slate"))


def key_ink():
    """The color of the keys' icons: dark on Plasma's cream keys, else None (the text color)."""
    return SLATE_INK if slate() else None


def _key(dark):
    return SLATE_KEY if slate() else PLASMA_KEY if plasma() else KEY[dark]


def _hover(dark):
    return SLATE_HOVER if slate() else PLASMA_HOVER if plasma() else HOVER[dark]


def _stripe(dark):
    return PLASMA_STRIPE if plasma() else STRIPE[dark]


def _assets(dark):
    """The scroll bars' arrows and checkered track, drawn once per theme into a folder of their
    own: {"a_up", "a_down", "a_left", "a_right", "checker": path} (style sheets take images
    only as files; each arrow has an @2x copy for Retina screens)."""
    folder = os.path.join(tempfile.gettempdir(), "network-mapper-console-%s-%d" % (
        "dark" if dark else "light", os.getuid() if hasattr(os, "getuid") else 0))
    os.makedirs(folder, exist_ok=True)
    ink = QColor(ARROW[dark])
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
    check = QImage(2, 2, QImage.Format_RGB32)
    a, b = (QColor(x) for x in CHECKER[dark])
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
    values = dict(c, key=_key(dark), hover=_hover(dark), lit=LIT, sunk=SUNK[dark],
                  bezel=BEZEL[dark], pick=PLASMA_PICK if plasma() else PICK[dark],
                  bar=SLATE_BAR if slate() else BAR[dark],
                  hi=SLATE_HI if slate() else HI[dark], lo=SLATE_LO if slate() else LO[dark],
                  stripe=stripe[0], ehi=stripe[1], elo=stripe[2],
                  size=SCROLL, **_assets(dark))
    return """
QPushButton, QComboBox, QToolButton[segment="true"], QHeaderView::section { %(key)s }
QPushButton:hover, QComboBox:hover, QToolButton[segment="true"]:hover {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, %(hover)s); }
QPushButton:pressed, QPushButton:default, QToolButton[segment="true"]:checked,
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
QToolBar QToolButton { %(key)s padding: 3px; }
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
QTabBar::tab:hover { background: qlineargradient(x1:0, y1:0, x2:0, y2:1, %(hover)s); }
QTabBar::tab:selected { %(lit)s }
""" % values


def segmented(c, dark, padding="4px 8px"):
    """The style sheet of a row of tab keys (the page tabs; Primary / Secondary / Both): raised
    keys side by side, the chosen one lit. `c`: the theme's colors by key, as names."""
    return ("QToolButton { %s padding: %s; margin: 0; border-radius: 0px; }"
            "QToolButton#first { border-top-left-radius: 2px; border-bottom-left-radius: 2px; }"
            "QToolButton#last { border-top-right-radius: 2px;"
            " border-bottom-right-radius: 2px; }"
            "QToolButton:hover { background: qlineargradient(x1:0, y1:0, x2:0, y2:1, %s); }"
            "QToolButton:checked { %s }"
            "QToolButton:disabled { color: %s; }" % (_key(dark), padding, _hover(dark), LIT,
                                                     c["faint"]))


def _alpha(name, alpha):
    color = QColor(name)
    color.setAlphaF(alpha)
    return color


def raised(p, rect, radius, fill=None):
    """A module on the chassis: a soft shadow under its bottom edge and, given a fill, its face
    lit from above."""
    dark = theme.is_dark()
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


def gloss(p, rect, radius):
    """A title bar's gloss: lighter at the top, a little darker under its middle."""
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
    """A grid drawn as a screen: its base, then every other row as an embossed stripe between
    its two grid lines (rect: the rows' area)."""
    c = theme.shared_colors()
    dark = theme.is_dark()
    stripe, light, shade = (QColor(x) for x in _stripe(dark))
    p.fillRect(rect, c["base"])
    rows = int(rect.height() // row_height)
    for n in range(1, rows, 2):
        y = rect.y() + top_offset + n * row_height
        p.fillRect(QRectF(rect.x(), y + 1, rect.width(), row_height - 1), stripe)
        p.fillRect(QRectF(rect.x(), y + 1, rect.width(), 1), light)
        p.fillRect(QRectF(rect.x(), y + row_height - 1, rect.width(), 1), shade)


# --- CRT glass over the screens ------------------------------------------------------------

_GLASS = {}  # (width, height, dark, ratio) -> the glass, drawn once for each size


def _glass(width, height, dark, ratio=1.0):
    """A screen's glass, as a CRT's: faint scan lines, the edges and corners darker as the
    glass curves away, its corners rounded, a soft reflection across the top."""
    key = (width, height, dark, ratio, plasma())
    if key in _GLASS:
        return _GLASS[key]
    if plasma():
        _GLASS[key] = _plasma_glass(width, height, ratio)
        return _GLASS[key]
    if len(_GLASS) > 32:
        _GLASS.clear()
    image = QImage(max(1, int(width * ratio)), max(1, int(height * ratio)),
                   QImage.Format_ARGB32_Premultiplied)
    image.setDevicePixelRatio(ratio)
    image.fill(Qt.transparent)
    rect = QRectF(0, 0, width, height)
    p = QPainter(image)
    p.setRenderHint(QPainter.Antialiasing)
    # Scan lines: a faint dark line every 3 px.
    line = _alpha("#000000", .10 if dark else .05)
    for y in range(0, height, 3):
        p.fillRect(QRectF(0, y, width, 1), line)
    # The edges and corners darker: the glass curving away.
    center = rect.center()
    vignette = QRadialGradient(center, math.hypot(width, height) / 2)
    vignette.setColorAt(0, _alpha("#000000", 0))
    vignette.setColorAt(.62, _alpha("#000000", 0))
    vignette.setColorAt(1, _alpha("#000000", .42 if dark else .22))
    p.fillRect(rect, vignette)
    for start, end in ((rect.topLeft(), QPointF(0, 14)), (rect.bottomLeft(),
                                                          QPointF(0, height - 14)),
                       (rect.topLeft(), QPointF(14, 0)), (rect.topRight(),
                                                          QPointF(width - 14, 0))):
        edge = QLinearGradient(start, end)
        edge.setColorAt(0, _alpha("#000000", .30 if dark else .14))
        edge.setColorAt(1, _alpha("#000000", 0))
        p.fillRect(rect, edge)
    # A reflection across the top, curved with the glass.
    shine = QPainterPath()
    shine.addEllipse(QRectF(-width * .15, -height * .55, width * 1.3, height * .95))
    glow = QLinearGradient(rect.topLeft(), QPointF(0, height * .4))
    glow.setColorAt(0, _alpha("#ffffff", .10 if dark else .16))
    glow.setColorAt(1, _alpha("#ffffff", 0))
    p.fillPath(shine, glow)
    # The corners rounded: the bezel's color outside the curve.
    radius = min(16.0, min(width, height) / 8)
    corners = QPainterPath()
    corners.addRect(rect)
    inside = QPainterPath()
    inside.addRoundedRect(rect, radius, radius)
    p.fillPath(corners.subtracted(inside), QColor(LO[dark]))
    p.end()
    _GLASS[key] = image
    return image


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
    # The cells: dark rows every 3 px, dark columns every 3 px (each lit cell 2 x 2 px).
    for y in range(2, height, 3):
        p.fillRect(QRectF(0, y, width, 1), _alpha("#000000", .15))
    for x in range(2, width, 3):
        p.fillRect(QRectF(x, 0, 1, height), _alpha("#000000", .08))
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
    for start, end in ((rect.topLeft(), QPointF(0, 10)), (rect.bottomLeft(),
                                                          QPointF(0, height - 10)),
                       (rect.topLeft(), QPointF(10, 0)), (rect.topRight(),
                                                          QPointF(width - 10, 0))):
        edge = QLinearGradient(start, end)
        edge.setColorAt(0, _alpha("#000000", .45))
        edge.setColorAt(1, _alpha("#000000", 0))
        p.fillRect(rect, edge)
    p.fillRect(QRectF(3, 0, width - 6, 1), _alpha("#ffd2b0", .18))
    corners = QPainterPath()
    corners.addRect(rect)
    inside = QPainterPath()
    inside.addRoundedRect(rect, 3, 3)
    p.setRenderHint(QPainter.Antialiasing)
    p.fillPath(corners.subtracted(inside), QColor(LO[True]))
    p.end()
    return image


def crt(p, rect):
    """Draw the CRT glass over `rect` (a screen drawn by the caller: a grid)."""
    if not on() or rect.width() < 8 or rect.height() < 8:
        return
    ratio = p.device().devicePixelRatioF() if p.device() else 1.0
    image = _glass(int(rect.width()), int(rect.height()), theme.is_dark(), ratio)
    p.drawImage(QPointF(rect.x(), rect.y()), image)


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
        self.setGeometry(self.over.geometry() if self.over is not self.parent()
                         else self.parent().rect())
        self.raise_()

    def eventFilter(self, obj, event):
        if event.type() in (QEvent.Resize, QEvent.Move, QEvent.Show):
            self._place()
        return False

    def paintEvent(self, event):
        if not on():
            return
        with QPainter(self) as p:
            p.setClipRegion(event.region())
            crt(p, QRectF(self.rect()))
            if plasma():
                # The dither: a fine grain that moves, most visible in the dark parts.
                frame, offset = self.grain
                p.drawTiledPixmap(QRectF(self.rect()), QPixmap.fromImage(_dither(frame)), offset)
                if time.monotonic() < self.dim_until:  # (a flicker: the screen dips)
                    p.fillRect(self.rect(), _alpha("#000000", self.dim))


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
        return False


_SCREENS = []


def install(app):
    """Watch for screens being shown (once per application)."""
    if not _SCREENS:
        _SCREENS.append(_Screens())
        app.installEventFilter(_SCREENS[0])
