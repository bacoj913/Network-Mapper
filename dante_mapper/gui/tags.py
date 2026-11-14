"""The small tags on the map (D, M, AVB, CTL, a VLAN's number): their font, width and drawing,
the same on a device's row and on a router's card."""

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainterPath, QPen

HEIGHT = 13  # px: a tag's height
GAP = 4  # px: between two tags


def font(base=None):
    """A tag's font: 9 px, bold (in `base`'s family, if given)."""
    f = QFont(base) if base is not None else QFont()
    f.setPixelSize(9)
    f.setBold(True)
    return f


def width(metrics, text):
    """A tag's width: its letters plus padding, at least square."""
    return max(round(metrics.tightBoundingRect(text).width()) + 8, 14)


def draw(painter, right, center_y, text, color, filled, tag_font, metrics):
    """Draw a tag with its right edge at `right`, centered on `center_y`: a rounded box (filled
    in `color`, or its outline), the letters in white or black on a filled one, else in
    `color`. Returns its width."""
    w = width(metrics, text)
    # The box on whole pixels, so that its 1 px border is sharp.
    box = QRectF(round(right - w) + 0.5, round(center_y - 7) + 0.5, w - 1, HEIGHT)
    painter.setPen(QPen(color, 1))
    painter.setBrush(color if filled else Qt.NoBrush)
    painter.drawRoundedRect(box, 3, 3)
    # The letters as an outline, centered on its exact bounds: the font's measurements are
    # those of its small hinted size, which differ from the letters drawn when zoomed in (on
    # macOS especially), and leave them off center.
    letters = QPainterPath()
    letters.addText(0, 0, tag_font, text)
    bounds = letters.boundingRect()
    letters.translate(box.center().x() - bounds.center().x(),
                      box.center().y() - bounds.center().y())
    painter.setPen(Qt.NoPen)
    painter.fillPath(letters, (QColor("#ffffff") if color.lightness() < 140 else
                               QColor("#000000")) if filled else color)
    return w
