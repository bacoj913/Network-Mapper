"""The toolbar icons, drawn in code: simple line icons in the theme's text color, sharp on
both Retina and standard screens (no image files to ship)."""

import os
import tempfile

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QIconEngine, QPainter, QPainterPath, QPen, QPixmap

# Every vector icon created, kept permanently: Qt and Python then never disagree over which
# deletes an icon's drawing code, and the same icon is not created twice. (A few dozen at most.)
_MADE = {}


class VectorEngine(QIconEngine):
    """An icon defined by drawing code, not an image: redrawn at whatever size and screen
    resolution it is shown at, so it is sharp everywhere (an image is scaled up on a Retina
    screen). `draw(painter, rect)` draws it to fill `rect`."""

    def __init__(self, draw):
        """An icon drawn by `draw`."""
        super().__init__()
        self.draw = draw

    def paint(self, painter, rect, mode, state):
        """Draw the icon centered in `rect`, square (never stretched to a wider or taller
        space), faded when disabled."""
        side = min(rect.width(), rect.height())
        square = QRectF(rect.x() + (rect.width() - side) / 2,
                        rect.y() + (rect.height() - side) / 2, side, side)
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        if mode == QIcon.Disabled:
            painter.setOpacity(0.4)
        self.draw(painter, square)
        painter.restore()

    def actualSize(self, size, mode, state):
        """The size it is drawn at within `size`: square."""
        side = min(size.width(), size.height())
        return QSize(side, side)

    def pixmap(self, size, mode, state):
        """A pixmap of the icon, `size` pixels across, for any caller that requests one."""
        return self.scaledPixmap(size, mode, state, 1.0)

    def scaledPixmap(self, size, mode, state, scale):
        """A pixmap of the icon for a screen with `scale` pixels per point (2 on Retina)."""
        pix = QPixmap(QSize(max(1, round(size.width() * scale)),
                            max(1, round(size.height() * scale))))
        pix.setDevicePixelRatio(scale)
        pix.fill(Qt.transparent)
        with QPainter(pix) as painter:
            self.paint(painter, QRectF(0, 0, size.width(), size.height()).toRect(), mode, state)
            # (paint keeps it square and centered, whatever the size asked for)
            return pix

    def clone(self):
        """A copy (Qt requests one when an icon is copied and changed)."""
        return VectorEngine(self.draw)


def vector_icon(key, draw):
    """The vector icon drawn by `draw(painter, rect)`, created once per `key`."""
    if key not in _MADE:
        engine = VectorEngine(draw)
        _MADE[key] = (engine, QIcon(engine))
    return _MADE[key][1]


def _paths(name):
    """The icon's strokes on a 24 x 24 grid."""
    p = QPainterPath()
    if name == "refresh":  # a circular arrow
        p.arcMoveTo(QRectF(4, 4, 16, 16), 60)
        p.arcTo(QRectF(4, 4, 16, 16), 60, 300)
        p.moveTo(17.5, 3.5)
        p.lineTo(18.2, 7.9)
        p.lineTo(13.8, 8.4)
    elif name == "flash":  # a light bulb with rays: flash the device's lights
        p.addEllipse(QRectF(7.5, 5, 9, 9))
        p.moveTo(10, 14)
        p.lineTo(10, 17)
        p.lineTo(14, 17)
        p.lineTo(14, 14)
        p.moveTo(10.5, 19.5)
        p.lineTo(13.5, 19.5)
        for x1, y1, x2, y2 in ((12, 1, 12, 2.5), (4.2, 4.2, 5.3, 5.3), (19.8, 4.2, 18.7, 5.3),
                               (2, 9.5, 3.5, 9.5), (22, 9.5, 20.5, 9.5)):
            p.moveTo(x1, y1)
            p.lineTo(x2, y2)
    elif name == "audio":  # a waveform: audio devices only
        for x, h in ((4, 4), (8, 10), (12, 16), (16, 8), (20, 12)):
            p.moveTo(x, 12 - h / 2)
            p.lineTo(x, 12 + h / 2)
    elif name == "unresolved":  # a tag with a question mark: devices with no name
        p.moveTo(3.5, 7)
        p.lineTo(14, 7)
        p.lineTo(20.5, 12)
        p.lineTo(14, 17)
        p.lineTo(3.5, 17)
        p.closeSubpath()
        p.moveTo(7.5, 10.5)
        p.cubicTo(7.5, 8.6, 11.5, 8.6, 11.5, 10.5)
        p.cubicTo(11.5, 11.8, 9.5, 11.8, 9.5, 13)
        p.moveTo(9.5, 14.6)
        p.lineTo(9.5, 15)
    elif name == "address":  # a tag with an address's dots: devices by IP address
        p.moveTo(3.5, 7)
        p.lineTo(14, 7)
        p.lineTo(20.5, 12)
        p.lineTo(14, 17)
        p.lineTo(3.5, 17)
        p.closeSubpath()
        for x in (7, 10, 13):
            p.moveTo(x, 12)
            p.lineTo(x + 0.01, 12)
    elif name == "pa":  # a line-array hang (a J of boxes under its frame): PA View
        p.moveTo(5, 3.5)
        p.lineTo(17, 3.5)
        for i, dx in enumerate((0, 0, 0.8, 2.2)):
            p.addRect(QRectF(6 + dx, 5.5 + i * 4, 10, 3))
    elif name == "globe":  # the internet
        p.addEllipse(QRectF(3.5, 3.5, 17, 17))
        p.addEllipse(QRectF(8, 3.5, 8, 17))
        p.moveTo(3.5, 12)
        p.lineTo(20.5, 12)
    elif name == "search":  # a magnifying glass
        p.addEllipse(QRectF(4, 4, 11, 11))
        p.moveTo(13.2, 13.2)
        p.lineTo(19.5, 19.5)
    elif name == "sidebar":  # a window with its sidebar: show or hide the sidebar
        p.addRoundedRect(QRectF(3, 5, 18, 14), 2.5, 2.5)
        p.moveTo(9, 5)
        p.lineTo(9, 19)
        for y in (8.5, 11, 13.5):
            p.moveTo(5, y)
            p.lineTo(7, y)
    elif name == "fit":  # four corners: zoom to fit
        for x, y, dx, dy in ((4, 4, 1, 1), (20, 4, -1, 1), (4, 20, 1, -1), (20, 20, -1, -1)):
            p.moveTo(x + 5 * dx, y)
            p.lineTo(x, y)
            p.lineTo(x, y + 5 * dy)
        p.addRoundedRect(QRectF(9, 9, 6, 6), 1, 1)
    elif name in ("plus", "minus"):  # zoom in / out
        p.moveTo(6, 12)
        p.lineTo(18, 12)
        if name == "plus":
            p.moveTo(12, 6)
            p.lineTo(12, 18)
    elif name in ("down", "up"):  # a chevron: pop-up menus and spin boxes
        y1, y2 = (9, 15) if name == "down" else (15, 9)
        p.moveTo(7, y1)
        p.lineTo(12, y2)
        p.lineTo(17, y1)
    elif name == "online":  # two opposing arrows: push and pull (go online / offline)
        p.moveTo(4, 8.5)
        p.lineTo(19, 8.5)
        p.moveTo(15.5, 5)
        p.lineTo(19, 8.5)
        p.lineTo(15.5, 12)
        p.moveTo(20, 15.5)
        p.lineTo(5, 15.5)
        p.moveTo(8.5, 12)
        p.lineTo(5, 15.5)
        p.lineTo(8.5, 19)
    elif name == "settings":  # a slider pair
        p.moveTo(4, 8)
        p.lineTo(20, 8)
        p.moveTo(4, 16)
        p.lineTo(20, 16)
        p.addEllipse(QPointF(9, 8), 2.3, 2.3)
        p.addEllipse(QPointF(15, 16), 2.3, 2.3)
    return p


def icon(name, color, size=24):
    """The icon `name` in `color`, as a vector icon (sharp at any size and on any screen).
    `size` is kept for compatibility; the icon fills whatever space it is given."""
    def draw(painter, rect):
        """Its strokes, from the 24 x 24 grid scaled to `rect`."""
        painter.translate(rect.topLeft())
        painter.scale(rect.width() / 24, rect.height() / 24)
        painter.setPen(QPen(QColor(color), 1.7, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        painter.setBrush(Qt.NoBrush)
        painter.drawPath(_paths(name))
    return vector_icon(("line", name, str(color)), draw)


def image_file(name, color, size=12):
    """The icon drawn to PNG files for a style sheet's image: url(...), which accepts only
    image files: one at 1x, and "@2x" and "@3x" copies that Qt selects on Retina and
    higher-density screens, so that it is as sharp as the vector icons. Returns the 1x file's
    path, with forward slashes."""
    folder = os.path.join(tempfile.gettempdir(), "network-mapper-icons")
    os.makedirs(folder, exist_ok=True)
    # ("-v2": earlier versions saved a 2x image under the plain name, which must not be
    # reused.)
    stem = os.path.join(folder, "%s-%s-%d-v2" % (name, color.lstrip("#"), size))
    path = stem + ".png"
    for scale in (1, 2, 3):
        target = path if scale == 1 else "%s@%dx.png" % (stem, scale)
        if os.path.exists(target):
            continue  # kept, so that each is drawn only once per color and size
        pix = QPixmap(size * scale, size * scale)
        pix.fill(Qt.transparent)
        with QPainter(pix) as painter:
            painter.setRenderHint(QPainter.Antialiasing)
            painter.scale(size * scale / 24, size * scale / 24)
            painter.setPen(QPen(QColor(color), 2.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            painter.drawPath(_paths(name))
            pix.save(target)
    return path.replace("\\", "/")
