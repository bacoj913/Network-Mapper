"""The toolbar's icons, drawn in code: simple line icons in the theme's text colour, sharp on
Retina and ordinary screens alike (no image files to ship)."""

import os
import tempfile

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap


def _paths(name):
    """The icon's strokes on a 24 x 24 grid."""
    p = QPainterPath()
    if name == "refresh":  # a circular arrow
        p.arcMoveTo(QRectF(4, 4, 16, 16), 60)
        p.arcTo(QRectF(4, 4, 16, 16), 60, 300)
        p.moveTo(17.5, 3.5)
        p.lineTo(18.2, 7.9)
        p.lineTo(13.8, 8.4)
    elif name == "flash":  # a light bulb with rays: make the device's lights flash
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
    elif name in ("down", "up"):  # a chevron: combo boxes and spin boxes
        y1, y2 = (9, 15) if name == "down" else (15, 9)
        p.moveTo(7, y1)
        p.lineTo(12, y2)
        p.lineTo(17, y1)
    elif name == "settings":  # a slider pair
        p.moveTo(4, 8)
        p.lineTo(20, 8)
        p.moveTo(4, 16)
        p.lineTo(20, 16)
        p.addEllipse(QPointF(9, 8), 2.3, 2.3)
        p.addEllipse(QPointF(15, 16), 2.3, 2.3)
    return p


def icon(name, color, size=24):
    """A QIcon of `name` in `color`, at 1x and 2x."""
    result = QIcon()
    for scale in (1, 2):
        pix = QPixmap(size * scale, size * scale)
        pix.setDevicePixelRatio(scale)
        pix.fill(Qt.transparent)
        painter = QPainter(pix)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.scale(size / 24, size / 24)
        painter.setPen(QPen(QColor(color), 1.7, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        painter.setBrush(Qt.NoBrush)
        painter.drawPath(_paths(name))
        painter.end()
        result.addPixmap(pix)
    return result


def image_file(name, color, size=12):
    """The icon drawn to a PNG file (for a style sheet's image: url(...)), at 2x. Its path,
    with forward slashes."""
    folder = os.path.join(tempfile.gettempdir(), "network-mapper-icons")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, "%s-%s-%d.png" % (name, color.lstrip("#"), size))
    if not os.path.exists(path):
        pix = QPixmap(size * 2, size * 2)
        pix.fill(Qt.transparent)
        painter = QPainter(pix)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.scale(size * 2 / 24, size * 2 / 24)
        painter.setPen(QPen(QColor(color), 2.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        painter.drawPath(_paths(name))
        painter.end()
        pix.save(path)  # kept, so each icon is drawn only once per colour and size
    return path.replace("\\", "/")
