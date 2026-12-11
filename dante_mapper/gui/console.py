"""Settings → Appearance → Style → Console: the app drawn as a mixing console. A gray (light)
or charcoal (dark) chassis; raised keys, lit orange when on; lists, fields and the map sunk in
as blue LCD screens; modules (map cards, Monitoring tiles, channel strips) raised off the
chassis with a gloss on their title bars; classic scroll bars.

theme.py holds the palettes (CONSOLE_LIGHT, CONSOLE_DARK) and calls `sheet` for the style
sheet; the pages call `raised`, `edges` and `gloss` when `on()`."""

import os
import tempfile

import math

from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QLinearGradient, QPainter, QPainterPath, QPen, \
    QPolygonF, QRadialGradient
from PySide6.QtWidgets import QAbstractItemView, QGraphicsView, QHeaderView, QWidget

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


def on():
    """Whether the Console style is in use."""
    return theme.MODE.get("style") == "console"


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
    values = dict(c, key=KEY[dark], hover=HOVER[dark], lit=LIT, sunk=SUNK[dark],
                  bezel=BEZEL[dark], pick=PICK[dark], bar=BAR[dark], hi=HI[dark], lo=LO[dark],
                  stripe=STRIPE[dark][0], ehi=STRIPE[dark][1], elo=STRIPE[dark][2],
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
            "QToolButton:disabled { color: %s; }" % (KEY[dark], padding, HOVER[dark], LIT,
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
    stripe, light, shade = (QColor(x) for x in STRIPE[dark])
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
    key = (width, height, dark, ratio)
    if key in _GLASS:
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
        self._place()
        self.show()  # (made after its screen was shown: hidden until shown)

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
            elif name == "DetailsPanel":  # (its text only: not the title and keys above it)
                obj._glass = Glass(obj.body, obj.body.viewport())
        return False


_SCREENS = []


def install(app):
    """Watch for screens being shown (once per application)."""
    if not _SCREENS:
        _SCREENS.append(_Screens())
        app.installEventFilter(_SCREENS[0])
