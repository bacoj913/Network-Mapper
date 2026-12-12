"""The network map: switch nodes with their devices listed beneath them, joined by the tree of
links. Positions come from layout.py; this module only draws them and handles the mouse."""

from .. import units
import math
import re

from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (QBrush, QColor, QFont, QFontMetrics, QLinearGradient, QPainter,
                           QPainterPath, QPen)
from PySide6.QtWidgets import (QFrame, QGraphicsItem, QGraphicsScene, QGraphicsSimpleTextItem,
                               QGraphicsView, QHBoxLayout, QToolButton)

from .. import health, layout as L, roles, topology
from . import console, theme
from .widgets import Blinker, NewDevices, accept_pinch, issue_lines, pinch

GIGABIT = 1000
SNAP = 24  # px: a switch dropped this close to the header line of the switch beside it snaps
DRAG_START = 6  # px (Manhattan) the pointer moves before a press becomes a drag
# into line with it
LINE_WIDTH = 2.0  # px: every line on the map (links, rails, trunks)
ZOOMED_OUT = 0.25  # below this scale (12 px names drawn 3 px high) names cannot be read:
# draw the overview instead
MIN_ZOOM, MAX_ZOOM = 0.03, 4.0
MAX_FIT = 1.6  # fitting a small map to the window grows it up to this scale
FIT_MARGIN = 24  # pixels around the map when it is fitted
ROLE_TAGS = {"Router": "Router", "Wi-Fi access point": "Wi-Fi AP", "Switch": "Switch",
             "Firewall": "Firewall"}  # the tag on a network device's row


def device_tooltip(d, port_text, issues=()):
    """The tooltip for a device on the map, in rich text: its name, then "IP · switch
    port · speed", then its issues, each in its color."""
    lines = ["<b>%s</b>" % _esc(d["name"])]
    facts = [", ".join(d.get("ips") or [])]
    if port_text:
        # Some switches already name their ports "Port 3": avoid "Port Port 3".
        prefix = "" if str(port_text).lower().startswith("port") else "Port "
        facts.append(prefix + port_text)
    facts = [x for x in facts if x]
    if facts:
        lines.append(_esc(" · ".join(facts)))
    if issues:  # its issues, each in its color
        lines.append(issue_lines(issues, short_for=d["name"]))
    return "<br>".join(lines)


def _esc(text):
    """Text escaped for use in a rich-text tooltip (no stray tags)."""
    return (str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


class HubItem(QGraphicsItem):
    """A switch node: the header, plus the panel that holds its device rows."""

    def __init__(self, hub, colors, issues):
        """Make the node for one switch, router, access point or "Network" catch-all, with its
        title, its subtitle (address and device count) and its tooltip."""
        super().__init__()
        self.hub = hub
        self.c = colors
        self.selected = False
        r = hub.rect
        self.rect = QRectF(r.x, r.y, r.w, r.h)
        self.setPos(0, 0)
        self.setZValue(2)
        data = hub.data
        self.title = data["name"]
        if hub.cloud:
            self.subtitle = "%d devices" % len(hub.devices)
        elif data.get("subtitle"):  # its own (the Internet node's: provider, address, time)
            self.subtitle = data["subtitle"]
        elif hub.gear is not None:  # a router, access point or unmanaged switch
            self.subtitle = "  ·  ".join(x for x in (
                roles.role_text(data) or "Network device", data.get("ip"),
                "%d devices" % len(hub.devices) if hub.devices else "") if x)
        else:
            used = len({p for _, p in hub.devices if p})
            self.subtitle = "%s  ·  %d devices" % (data.get("ip", ""), len(hub.devices))
            if not hub.devices and used == 0:
                self.subtitle = data.get("ip", "")
        self.gm = bool(data.get("gptp_grandmaster"))
        self.tags = []  # a router's VLAN on its switch port, and CTL: (text, color, filled)
        self.show_vlan = True  # (Map → Map Overlays → VLANs)
        self.health = None  # Map Overlays → Health: (state, text) of a read switch
        self.temp = ""  # Map Overlays → Health: its hottest temperature ("51 °C")
        # PA View: its color code {"tape": [colors], "side", "side_color", "text"}.
        self.pa = None
        self.setToolTip(self._tooltip(data))
        self.setAcceptHoverEvents(True)
        # (drawn once into a picture, kept until it changes: a pan or a drag moves the
        # picture, about 4 times faster than drawing each row again)
        self.setCacheMode(QGraphicsItem.DeviceCoordinateCache)

    def hoverMoveEvent(self, event):
        """Over its title bar (which drags it): the open hand; elsewhere, the arrow."""
        on_bar = event.pos().y() < self.rect.y() + L.HEAD_H
        self.setCursor(Qt.OpenHandCursor if on_bar else Qt.ArrowCursor)
        super().hoverMoveEvent(event)

    def _tooltip(self, data):
        """The node's tooltip: its name, then its kind and address, then its description,
        and ★ if it is the gPTP grandmaster."""
        hub = self.hub
        lines = ["<b>%s</b>" % _esc(self.title)]
        if hub.cloud:
            lines.append("Switch port unknown")
        elif data.get("subtitle"):  # the Internet: its address and response time
            lines.append(_esc(data["subtitle"]))
        else:
            kind = (roles.role_text(data) or "Network device") if hub.gear is not None \
                else "Switch"
            lines.append(_esc(" · ".join(x for x in (kind, data.get("ip")) if x)))
        if data.get("descr") and data["descr"] != data.get("role"):
            lines.append(_esc(data["descr"]))
        if self.gm:
            lines.append("★ gPTP grandmaster")
        return "<br>".join(lines)

    def boundingRect(self):
        """The node's outline, plus room for its selection border (and, below it, for the
        Console style's shadow)."""
        return self.rect.adjusted(-2, -2, 2, 6 if console.on() else 2)

    def _gear_color(self):
        """The color key of this node's kind: a router, access point or switch (managed or
        not); None for the "Network" catch-all."""
        if self.hub.cloud:
            return None
        if self.hub.gear is not None:
            return theme.gear_color_key(self.hub.data.get("role"))
        return "switch"

    def paint(self, p, option, widget=None):
        """Draw the node (paint_flat); the Console style raises it off the map, with a gloss
        on its title bar."""
        if not console.on():
            return self.paint_flat(p, option, widget)
        console.raised(p, QRectF(self.rect), 6)
        self.paint_flat(p, option, widget)
        head = QRectF(self.rect.x(), self.rect.y(), self.rect.width(), L.HEAD_H)
        p.save()
        p.setClipRect(head)
        console.gloss(p, head, 6)
        p.restore()
        console.edges(p, QRectF(self.rect), 6)

    def paint_flat(self, p, option, widget=None):
        """Draw the node: its panel, its colored title bar, and its name and subtitle (or,
        when zoomed out, only its name, as large as fits)."""
        c = self.c
        # Screen pixels per map pixel: below ZOOMED_OUT, text cannot be read.
        lod = option.levelOfDetailFromTransform(p.worldTransform())
        p.setRenderHint(QPainter.Antialiasing)
        path = QPainterPath()
        path.addRoundedRect(self.rect, 6, 6)
        p.fillPath(path, c["node_body"])
        # The header: a rounded box, its bottom corners squared off over the list. (Two
        # separate fills: a path of the two overlapping shapes can leave the overlap unfilled.)
        hr = QRectF(self.rect.x(), self.rect.y(), self.rect.width(), L.HEAD_H)
        head = QPainterPath()
        head.addRoundedRect(hr, 6, 6)
        kind = self._gear_color()
        fill, ink = c["node_head"], c["text"]
        if kind:  # routers, switches and access points: the whole bar in their color
            fill, ink = theme.bar_colors(kind, c)
        split = bool(self.pa) and self.pa.get("style") == "split"
        if split:
            # PA System, split header: the bar in the tape's colors (the network's, then the
            # second color on a slant at the right), the text in whichever of white and
            # black reads best on the first.
            tape = [QColor(t) for t in self.pa["tape"]]
            grad = QLinearGradient(hr.topLeft(), QPointF(hr.right(), hr.bottom() + 40))
            grad.setColorAt(0, tape[0])
            grad.setColorAt(0.64, tape[0])
            grad.setColorAt(0.6401, tape[-1])
            grad.setColorAt(1, tape[-1])
            fill = QBrush(grad)
            white, black = QColor("#ffffff"), QColor("#111111")
            ink = white if theme.contrast(white, tape[0]) >= theme.contrast(black, tape[0]) \
                else black
        p.fillPath(head, fill)
        if self.hub.devices:
            p.fillRect(QRectF(hr.x(), hr.bottom() - 8, hr.width(), 8), fill)
        pen = QPen(c["accent"] if self.selected else c["node_border"], 2 if self.selected else 1)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        p.drawPath(path)
        if self.hub.devices:
            p.setPen(QPen(c["node_border"], 1))
            p.drawLine(QPointF(hr.x(), hr.bottom()), QPointF(hr.right(), hr.bottom()))
        if lod < ZOOMED_OUT:
            self._paint_overview_title(p, hr, lod, ink)
            return
        # Title and subtitle.
        x = hr.x() + 12
        width = hr.width() - 24
        if self.pa:
            # The cable tape down the header's left edge (two colors split top to bottom),
            # unless the whole header is in its colors; and the side tag at its right.
            if not split:
                tape = self.pa["tape"]
                band = hr.height() / len(tape)
                p.save()
                # Clipped to the card's outline (rounded at the top left only, the header's
                # bottom corners being square over the list).
                p.setClipPath(path)
                for i, color in enumerate(tape):
                    p.fillRect(QRectF(hr.x(), hr.y() + i * band, 17, band), QColor(color))
                p.restore()
                x += 14
                width -= 14
            if self.pa.get("side"):
                tag = QFont()
                tag.setPixelSize(10)
                tag.setBold(True)
                tw = QFontMetrics(tag).horizontalAdvance(self.pa["side"]) + 10
                box = QRectF(hr.right() - tw - 8 - (20 if self.gm else 0), hr.y() + 7, tw, 15)
                p.setPen(QPen(QColor(0, 0, 0, 110), 1))
                p.setBrush(QColor(self.pa["side_color"]))
                p.drawRoundedRect(box, 4, 4)
                p.setFont(tag)
                p.setPen(QColor("#ffffff"))
                p.drawText(box, Qt.AlignCenter, self.pa["side"])
                width -= tw + 6
        if self.gm:
            f = QFont()
            f.setPixelSize(13)
            f.setBold(True)
            p.setFont(f)
            # The grandmaster's gold star, unless it lacks contrast against the bar's color.
            under = QColor(self.pa["tape"][-1]) if split else fill
            p.setPen(c["leader"] if theme.contrast(c["leader"], under) >= 2 else ink)
            p.drawText(QRectF(hr.right() - 26, hr.y() + 4, 18, 18), Qt.AlignCenter, "★")
            width -= 18
        # Its VLAN and CTL (Map Overlays → VLANs) and TRUNK or LAG, at the right, as on a row.
        shown = [t for t in self.tags if self.show_vlan or t[0] in ("TRUNK", "LAG")]
        if shown:
            tag_font = QFont()
            tag_font.setPixelSize(10)
            tag_font.setBold(True)
            right = hr.right() - 8 - (20 if self.gm else 0)
            for text, color, filled in shown:
                w = _tag_w(QFontMetrics(tag_font), text)
                box = QRectF(round(right - w) + 0.5, round(hr.y() + 7) + 0.5, w - 1, 13)
                p.setPen(QPen(color, 1))
                p.setBrush(color if filled else Qt.NoBrush)
                p.drawRoundedRect(box, 3, 3)
                p.setFont(tag_font)
                p.setPen((QColor("#ffffff") if color.lightness() < 140 else QColor("#000000"))
                         if filled else color)
                p.drawText(box, Qt.AlignCenter, text)
                right -= w + 4
                width -= w + 4
        # Two lines, spaced by the fonts' real heights (fonts differ between systems) and
        # centered in the header.
        f = QFont()
        f.setPixelSize(13)
        f.setBold(True)
        f2 = QFont()
        f2.setPixelSize(11)
        h1, h2 = QFontMetrics(f).height(), QFontMetrics(f2).height()
        top = hr.y() + max(2, (hr.height() - h1 - h2) / 2)
        p.setFont(f)
        p.setPen(ink)
        name = QFontMetrics(f).elidedText(("☁  " if self.hub.cloud else "") + self.title,
                                          Qt.ElideRight, int(width))
        p.drawText(QRectF(x, top, width, h1), Qt.AlignLeft | Qt.AlignVCenter, name)
        p.setFont(f2)
        p.setPen(ink if kind else c["muted"])  # on a colored bar, full strength
        subtitle = self.subtitle
        if self.health and self.health[0]:
            # Health: its temperature at the right of the subtitle line in its state's color
            # (a light when no temperature is read); a problem in a few words before the
            # subtitle (first: a long subtitle is cut off, the problem never)
            if self.health[1] != self.temp and self.health[1] != "OK":
                subtitle = self.health[1] + ("  ·  " + subtitle if subtitle else "")
            if self.temp:
                tw = QFontMetrics(f2).horizontalAdvance(self.temp)
                p.setPen(c[self.health[0]] if self.health[0] != "ok" else ink)
                p.drawText(QRectF(hr.right() - 8 - tw, top + h1, tw, h2),
                           Qt.AlignRight | Qt.AlignVCenter, self.temp)
                p.setPen(ink if kind else c["muted"])
                width -= tw + 10
            else:
                p.save()
                p.setRenderHint(QPainter.Antialiasing)
                p.setPen(QPen(QColor(255, 255, 255, 200), 1.2))
                p.setBrush(c[self.health[0]])
                p.drawEllipse(QPointF(hr.right() - 14, top + h1 + h2 / 2), 4.5, 4.5)
                p.restore()
                width -= 16
        sub = QFontMetrics(f2).elidedText(subtitle, Qt.ElideRight, int(width))
        p.drawText(QRectF(x, top + h1, width, h2), Qt.AlignLeft | Qt.AlignVCenter, sub)

    def _paint_overview_title(self, p, hr, lod, ink):
        """Zoomed out: the switch's name, as large as fits, so the overview remains readable."""
        f = QFont()
        f.setBold(True)
        # Grow the font as the map shrinks (so it looks about 75% of normal on screen), but
        # never taller than the title bar; then shrink it until the name fits across.
        size = min(13 / lod * 0.75, (hr.height() - 6))
        f.setPixelSize(max(8, int(size)))
        fm = QFontMetrics(f)
        while f.pixelSize() > 8 and fm.horizontalAdvance(self.title) > hr.width() - 16:
            f.setPixelSize(f.pixelSize() - 1)
            fm = QFontMetrics(f)
        p.setFont(f)
        p.setPen(self.c["leader"] if self.gm and ink == self.c["text"] else ink)
        text = fm.elidedText(self.title, Qt.ElideRight, int(hr.width() - 16))
        p.drawText(QRectF(hr.x() + 8, hr.y(), hr.width() - 16, hr.height()),
                   Qt.AlignLeft | Qt.AlignVCenter, text)


# A VLAN named as a control / management network (a device on one gets a CTL tag).
CONTROL_VLAN = re.compile(r"control|ctrl|\bctl\b|mgmt|manage", re.I)


def rate_text(down, up):
    """"↓12 ↑3.4 Mb/s": a port's traffic in and out, always in Mb/s so every label reads
    alike (a full gigabit link shows as 1000)."""
    def number(v):
        """One rate in Mb/s: whole numbers from 10 up, one decimal below, 0 when idle."""
        x = v / 1e6
        if x == 0:
            return "0"
        if x < 0.05:
            return "<0.1"
        return "%.0f" % x if x >= 10 else "%.1f" % x
    return "↓%s ↑%s Mb/s" % (number(down), number(up))


NAME_MIN = 60  # a name keeps at least this much of the row (px), whatever else it shows
MIN_NUMBER = 40  # an overlay number with less room than this waits for hover


def cable_text(port):
    """(text, fault?) for a port's cable test: ("49 m", False), ("short at 23 m", True).
    None when the switch has not tested that port's cable."""
    cable = (port or {}).get("cable") or {}
    status = cable.get("status")
    if not status:
        return None
    if cable.get("source") == "gptp":  # from gPTP's link delay: approximate
        return ("≈ " + units.length(cable["min_m"]), False)
    if cable.get("min_m") is not None and status == "normal":
        low, high = cable["min_m"], cable.get("max_m") or cable["min_m"]
        return (units.length((low + high) / 2), False)
    if cable.get("fault_m") is not None:
        return ("%s at %s" % (status, units.length(cable["fault_m"])), True)
    return (status, status != "normal")


class RowItem(QGraphicsItem):
    """One device in a switch node's list."""

    def __init__(self, device, rect, port_key, attachment, colors, severity, issues=()):
        """Make the row for a device connected to `port_key` of its node; `severity` is its
        worst issue ("error", "warning" or None), and `issues` lists all of them (tooltip)."""
        super().__init__()
        self.device = device
        self.c = colors
        self.rect = QRectF(rect.x, rect.y, rect.w, rect.h)
        self.state = None  # None | "selected" | "related"
        self.hover = False
        self.ports_open = False  # its ports shown under it (a device with several)
        self.indented = False  # in a group under a header row (one switch port or MAC)
        self.closed = False  # a header row: its group closed
        self.tags_on_header = False  # in a group: its port tags drawn on the header row
        self.shared = None  # a header row: a row of its group, whose port tags it draws
        self.severity = severity
        self.attachment = attachment
        self.traffic = None  # (down, up) bit/s, from the device's side (Map Overlays)
        self.ping = None  # ("0.4 ms", None / "warning" / "error"): Map Overlays → Ping Times
        self.control = False  # on a control / management VLAN (its CTL tag)
        self.port_mode = None  # "TRUNK" or "LAG": its switch port (Settings → Map)
        self.vlan_tag = None  # (VLAN number, color, label): a colored VLAN's own tag
        self.cable = None  # cable_text(...), when Cable Lengths is on
        # PA View: {"tape": [colors], "label", "hand", "spare_color"} (an
        # amplifier's cable colors and fanout label, either may be missing); None otherwise.
        self.pa = None
        self.pa_band = False  # a group header in PA View: the wide band down its edge
        self.health = None  # Map Overlays → Health: (state, text), state None for plain
        self.setZValue(3)
        port = ""
        if attachment:
            port = attachment.get("port") or str(port_key or "")
        self.port_text = port
        self.show_port = False  # Map Overlays → Switch Ports (always in the tooltip)
        tip_port = port
        if attachment and attachment.get("speed"):
            tip_port += " · " + L.speed_text(attachment["speed"])
        if attachment and attachment.get("in_errors"):
            tip_port += " · %d input errors" % attachment["in_errors"]
        self.base_tip = device_tooltip(device, tip_port, issues)
        self.setToolTip(self.full_tip())
        if severity in ("error", "warning"):  # its light flashes, in step with the others
            Blinker.shared().tick.connect(self._blink)
        self.setAcceptHoverEvents(True)
        # (drawn once into a picture, kept until it changes: a pan or a drag moves the
        # picture, about 4 times faster than drawing each row again)
        self.setCacheMode(QGraphicsItem.DeviceCoordinateCache)
        self.setCursor(Qt.PointingHandCursor)

    def shown_name(self):
        """The name drawn on the row: the device's name, or with Show IP Addresses on, its
        address (its MAC when it has no address)."""
        d = self.device
        if getattr(self, "show_address", False):
            return (d.get("ips") or [None])[0] or (d.get("macs") or [None])[0] or d["name"]
        return d["name"]

    def full_tip(self, extra=()):
        """The row's full tooltip: the device's details, any overlay numbers (`extra`) on
        one line, then the meaning of this row's marks and tags."""
        lines = [self.base_tip]
        if extra:
            lines.append(" · ".join(extra))
        key = self._key()
        if key:
            lines.append("<small>" + " · ".join(key) + "</small>")
        return "<br>".join(lines)

    def _key(self):
        """A brief key to the marks and tags this row shows."""
        d, out = self.device, []
        if (d.get("clock") or {}).get("role") == "leader":
            out.append("★ Clock leader")
        u = d.get("unica")
        if u:
            out.append("○ Amplifier in standby" if u.get("standby") is True else
                       "○ Amplifier on" if u.get("standby") is False else
                       "○ Amplifier state unknown")
        meaning = {"NEW": "virtual, not on the network", "D": "Dante", "M": "Milan",
                   "AVB": "AVB", "CTL": "on a control network",
                   "TRUNK": "its switch port carries several VLANs (trunk)",
                   "LAG": "its switch port is in a link aggregation group"}
        tags = ["%s: %s" % (tag, meaning[tag]) for tag, *_ in self.tags() if tag in meaning]
        if self.vlan_tag:
            vid, _, label = self.vlan_tag
            tags.append("%s: VLAN %s%s" % (vid, vid, " (%s)" % label if label else ""))
        if tags:
            out.append(" · ".join(tags))
        a = self.attachment or {}
        if not a.get("in_errors") and a.get("speed") and a["speed"] < GIGABIT:
            out.append("Amber port: below 1 Gb/s")
        return out

    def needed_width(self):
        """The width this row needs to show everything with its full name (for Settings →
        Map → Card Width: Fit Contents). Traffic is measured at its widest, so the cards
        do not change size as the numbers change."""
        d = self.device
        f = QFont()
        f.setPixelSize(12)
        fm = QFontMetrics(f)
        small = QFont(f)
        small.setPixelSize(10)
        sfm = QFontMetrics(small)
        tag_font = QFont(f)
        tag_font.setPixelSize(9)
        tag_font.setBold(True)
        tfm = QFontMetrics(tag_font)
        # The same pieces, in the same sizes and gaps, as paint() lays out.
        width = 16 + fm.horizontalAdvance(self.shown_name()) + 6 + 8
        if self.port_text and self.show_port:
            width += fm.horizontalAdvance(self.port_text) + 8
        if self.cable:
            width += sfm.horizontalAdvance(self.cable[0]) + 5
        if self.traffic:
            width += sfm.horizontalAdvance("↓000 ↑000 Mb/s") + 8
        if self.ping:
            width += sfm.horizontalAdvance(self.ping[0]) + 8
        width += 12 if self.severity in ("error", "warning") else 0
        width += 12 if d.get("unica") else 0
        width += 14 if (d.get("clock") or {}).get("role") == "leader" else 0
        width += sum(_tag_w(tfm, t) + 4 for t, *_ in self.tags()) + 2
        return width

    def tags(self):
        """The small tags to the left of the port: NEW (a virtual device), D (Dante), M or AVB
        (Milan / AVB), CTL (on a control network), or the network device's kind."""
        d, c = self.device, self.c
        if d.get("virtual"):
            return [("NEW", c["info"])]
        if d["kind"] == "network":
            return [(ROLE_TAGS.get(d.get("role"), "Net"), c[theme.gear_color_key(
                d.get("role"))])]
        out = []
        if d.get("dante") or "Dante" in (d.get("protocols") or []):
            out.append(("D", c["dante"]))
        if any(x in ("Milan", "AVB") for x in d.get("protocols") or []):
            out.append(("M" if "Milan" in d["protocols"] else "AVB", c["avb"]))
        if not self.tags_on_header:
            out += self.port_tags()
        return out

    def port_tags(self):
        """The tags of its switch port: CTL, its VLAN and TRUNK or LAG. In a group whose rows
        all have the same ones, they are drawn once, on the group's header row."""
        c, out = self.c, []
        if self.control and getattr(self, "show_vlan", True):
            out.append(("CTL", c["muted"]))
        if self.vlan_tag and getattr(self, "show_vlan", True):  # its VLAN, in its color
            out.append((self.vlan_tag[0], QColor(self.vlan_tag[1]), True))
        if self.port_mode:  # its switch port: a trunk or a LAG (as on the front panel)
            out.append((self.port_mode, c["multicast"] if self.port_mode == "LAG" else
                        c["info"]))
        return out

    def _blink(self, _on):
        """Redraw on each beat of the shared flasher, so its light (or row) flashes."""
        try:
            self.update()  # the whole row flashes, not only its light
        except RuntimeError:  # removed with the last map
            pass

    def _flash(self):
        """An error (it stops audio and needs attention now) flashes the whole row; a warning
        (it does not stop audio) leaves the row still and flashes only its light."""
        tint = QColor(self.c[self.severity])
        if self.severity != "error":
            tint.setAlpha(0)
        else:
            tint.setAlpha(110 if Blinker.shared().on else 20)
        return tint

    def _light(self):
        """The light: a warning's light flashes (full, then dimmed); an error's stays lit, and
        its whole row flashes instead."""
        color = QColor(self.c[self.severity])
        if self.severity == "warning" and not Blinker.shared().on:
            color.setAlpha(60)
        return color

    def boundingRect(self):
        """The row's own rectangle."""
        return self.rect

    def hoverEnterEvent(self, event):
        """Shade the row while the pointer is on it."""
        self.hover = True
        self.update()

    def hoverLeaveEvent(self, event):
        """Unshade the row when the pointer leaves."""
        self.hover = False
        self.update()

    def paint(self, p, option, widget=None):
        """Draw the row: its shading, kind stripe, name, tags, marks, overlay numbers and port
        (when zoomed out: only a bar for the name, and its status light)."""
        c = self.c
        d = self.device
        r = self.rect
        lod = option.levelOfDetailFromTransform(p.worldTransform())
        if d.get("missing") or topology.in_standby(d):
            p.setOpacity(0.45)  # grayed out: expected but not found (PA View), or in standby
        if self.health and self.health[0] and self.state != "selected":
            # Health: the row tinted in its state's color (an error's still flashes over it).
            tint = QColor(c[self.health[0]])
            tint.setAlpha(28 if self.health[0] == "ok" else 50)
            p.fillRect(r.adjusted(1, 0, -1, 0), tint)
        if self.severity in ("error", "warning") and self.state != "selected":
            p.fillRect(r.adjusted(1, 0, -1, 0), self._flash())  # the whole row flashes
        elif NewDevices.shared().has(d.get("copy_of", d["id"])) and self.state != "selected":
            p.fillRect(r.adjusted(1, 0, -1, 0), NewDevices.tint(c["info"]))  # just found
        if self.state == "selected":
            p.fillRect(r.adjusted(1, 0, -1, 0), c["row_selected"])
        elif self.state == "related":
            p.fillRect(r.adjusted(1, 0, -1, 0), c["row_related"])
        elif self.hover:
            p.fillRect(r.adjusted(1, 0, -1, 0), c["row_hover"])
        # Kind stripe; in PA View, a wider one down the row's edge: an amplifier's
        # cable colors (split top to bottom), else its kind's color (gray for an amplifier
        # with no cable colors).
        if self.pa is not None:
            tape = self.pa.get("tape") or [c["faint"] if self.pa.get("amp") else
                                           c.get(d["kind"], c["dante"])]
            band = (r.height() - 2) / len(tape)
            for i, color in enumerate(tape):
                p.fillRect(QRectF(r.x() + 1, r.y() + 1 + i * band, 8, band), QColor(color))
        elif d.get("group_header") and (self.pa_band or self.closed and d.get("member_kinds")):
            # #94: a closed group's stripe is the blend of the colors of the devices in it;
            # in PA View, as wide as its rows' bands (an open group's in gray).
            colors = [QColor(c.get(k, c["dante"])) for k in d.get("member_kinds") or []]
            mix = QColor(sum(x.red() for x in colors) // len(colors),
                         sum(x.green() for x in colors) // len(colors),
                         sum(x.blue() for x in colors) // len(colors)) \
                if colors and self.closed else QColor(c["faint"])
            p.fillRect(QRectF(r.x() + 1, r.y() + 1, 8, r.height() - 2) if self.pa_band else
                       QRectF(r.x() + 6, r.y() + 5, 3, r.height() - 10), mix)
        else:
            p.fillRect(QRectF(r.x() + 6, r.y() + 5, 3, r.height() - 10),
                       c.get(d["kind"], c["dante"]))
        if d.get("group_header") and lod >= ZOOMED_OUT:
            # Devices on one switch port, or with one MAC: a triangle and "Port 7 · 3 devices".
            f = QFont()
            f.setPixelSize(12)
            p.setFont(f)
            p.setPen(c["muted"])
            p.drawText(QRectF(r.x() + 14, r.y(), 12, r.height()), Qt.AlignCenter,
                       "▸" if self.closed else "▾")
            right = r.right() - 8
            if self.shared is not None:  # the port tags its rows share
                tag_font = QFont(f)
                tag_font.setPixelSize(9)
                tag_font.setBold(True)
                p.setRenderHint(QPainter.Antialiasing)
                right = _draw_tags(p, self.shared.port_tags(), r, right, tag_font, f)
                p.setPen(c["muted"])
            room = int(right - 8 - (r.x() + 14 + TRIANGLE_W))
            p.drawText(QRectF(r.x() + 14 + TRIANGLE_W, r.y(), room, r.height()),
                       Qt.AlignVCenter, QFontMetrics(f).elidedText(
                           d["name"], Qt.ElideRight, room))
            return
        if lod < ZOOMED_OUT:
            # Too small to read: a bar for the name, and the status light, which remains visible.
            bar = c["faint"] if d["kind"] in ("other", "group") else c["muted"]
            p.fillRect(QRectF(r.x() + 16, r.center().y() - 2, r.width() * 0.5, 4), bar)
            if self.severity in ("error", "warning"):
                p.fillRect(QRectF(r.right() - 22, r.y() + 4, 14, r.height() - 8),
                           self._light())
            return
        f = QFont()
        f.setPixelSize(12)
        p.setFont(f)
        fm = QFontMetrics(f)
        # Everything is drawn; a long name is shortened to fit the remaining space (Settings →
        # Map → Card Width: Fit Contents makes the cards wide enough for all of it).
        small = QFont(f)
        small.setPixelSize(10)
        tags = self.tags()
        tag_font = QFont(f)
        tag_font.setPixelSize(9)
        tag_font.setBold(True)
        show_cable = bool(self.cable)
        sfm, tfm = QFontMetrics(small), QFontMetrics(tag_font)
        # The overlay numbers (traffic, ping time) get the space that remains once the port,
        # marks, tags and a few letters of the name are placed, shortened if necessary: a name
        # never disappears and nothing overflows the card (the tooltip shows everything).
        port_shown = fm.elidedText(self.port_text, Qt.ElideLeft, 52) \
            if self.port_text and self.show_port else ""
        fixed = 8 + 16 + 4 + 2
        if port_shown:
            fixed += fm.horizontalAdvance(port_shown) + 8
        if show_cable:
            fixed += sfm.horizontalAdvance(self.cable[0]) + 5
        fixed += 12 if self.severity in ("error", "warning") else 0
        fixed += 12 if d.get("unica") else 0
        fixed += 14 if (d.get("clock") or {}).get("role") == "leader" else 0
        fixed += sum(_tag_w(tfm, t) + 4 for t, *_ in tags)
        budget = r.width() - fixed - min(fm.horizontalAdvance(self.shown_name()), NAME_MIN)
        numbers = []  # (text, color), port side first
        if self.traffic:
            numbers.append((rate_text(*self.traffic), c["faint"]))
        if self.ping:
            numbers.append((self.ping[0], c[self.ping[1]] if self.ping[1] else c["faint"]))
        if d.get("missing"):
            numbers = [("missing", c["error"])]
        if self.health and self.health[1]:  # Health: its state in a few words, first
            numbers.insert(0, (self.health[1], c[self.health[0]] if self.health[0] != "ok"
                               else c["muted"]))
        # Right side, the old order reversed so the Dante / Milan tag is at the right edge
        # and nothing moves it: tags, marks, traffic and ping, port, cable.
        right = r.right() - 8
        p.setRenderHint(QPainter.Antialiasing)
        right = _draw_tags(p, tags, r, right, tag_font, f)
        clock = d.get("clock")
        if clock and clock.get("role") == "leader":
            p.setPen(c["leader"])
            p.drawText(QRectF(right - 12, r.y(), 12, r.height()), Qt.AlignCenter, "★")
            right -= 14
        u = d.get("unica")
        if u:
            color = c["warning"] if u.get("standby") is True else c["ok"] \
                if u.get("standby") is False else c["faint"]
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(color, 1.6))
            p.drawEllipse(QPointF(right - 4, r.center().y()), 3.5, 3.5)
            right -= 12
        if self.severity in ("error", "warning"):
            p.setBrush(self._light())
            p.setPen(Qt.NoPen)
            theme.draw_mark(p, QPointF(right - 4, r.center().y()), 4, self.c[self.severity])
            right -= 12
        right -= 2
        # Its traffic ("↓12 ↑3.4 Mb/s") and ping time ("0.4 ms"; "no reply", red once it stops
        # replying), in secondary text, to the left of the tags and marks, which therefore
        # keep their place as the numbers change.
        for text, color in numbers:
            if budget < MIN_NUMBER:
                break
            text = sfm.elidedText(text, Qt.ElideRight, int(budget - 8))
            tw = sfm.horizontalAdvance(text)
            p.setFont(small)
            p.setPen(color)
            p.drawText(QRectF(right - tw, r.y(), tw, r.height()), Qt.AlignVCenter, text)
            p.setFont(f)
            right -= tw + 8
            budget -= tw + 8
        if port_shown:
            a = self.attachment or {}
            port_color = c["muted"]  # amber: slower than a gigabit; red: input errors
            if a.get("in_errors"):
                port_color = c["error"]
            elif a.get("speed") and a["speed"] < GIGABIT:
                port_color = c["warning"]
            text = port_shown
            w = fm.horizontalAdvance(text)
            p.setPen(port_color)
            p.drawText(QRectF(right - w, r.y(), w, r.height()), Qt.AlignVCenter, text)
            right -= w + 8
        if show_cable:  # its cable, leftmost of these: "49 m", or "short at 23 m"
            cable, fault = self.cable
            cw = sfm.horizontalAdvance(cable)
            p.setFont(small)
            p.setPen(c["error"] if fault else c["muted"])
            p.drawText(QRectF(right - cw, r.y(), cw, r.height()), Qt.AlignVCenter, cable)
            p.setFont(f)
            right -= cw + 8
        # Name; a device with several network ports: a triangle that shows them under it.
        left = r.x() + 16 + (INDENT if self.indented else 0)
        if d.get("ports") and not d.get("port_row"):
            p.setPen(c["muted"])
            p.drawText(QRectF(left - 2, r.y(), 12, r.height()), Qt.AlignCenter,
                       "▾" if self.ports_open else "▸")
            left += TRIANGLE_W
        elif d.get("port_row"):  # (one of those ports: indented, in secondary text)
            left += TRIANGLE_W + 4
            p.setPen(c["muted"])
            p.drawText(QRectF(left, r.y(), right - left, r.height()), Qt.AlignVCenter,
                       fm.elidedText(self.shown_name(), Qt.ElideRight, int(right - left - 4)))
            return
        p.setPen(c["text"])  # every name is readable; the gray stripe marks non-audio devices
        name = fm.elidedText(self.shown_name(), Qt.ElideRight, int(right - left - 4))
        label = (self.pa or {}).get("label")
        placeholder = not label and (self.pa or {}).get("placeholder")
        if not label and not placeholder:
            p.drawText(QRectF(left, r.y(), right - left, r.height()), Qt.AlignVCenter, name)
            return
        # PA System: the name, and under it the fanout label ("BRN 1&2"; pink for a spare,
        # ✎ when set by hand).
        p.drawText(QRectF(left, r.y() + 2, right - left, 17), Qt.AlignVCenter, name)
        chip_font = QFont(f)
        chip_font.setPixelSize(10)
        chip_font.setBold(True)
        cfm = QFontMetrics(chip_font)
        if placeholder:  # no label yet: a dashed place for one (right-click → Set Cable Tape…)
            chip_font.setBold(False)
            chip_font.setItalic(True)
            cfm = QFontMetrics(chip_font)
            text = cfm.elidedText("Boxes not set", Qt.ElideRight, int(right - left - 10))
            box = QRectF(left, r.y() + 19, cfm.horizontalAdvance(text) + 10, 14)
            p.setPen(QPen(c["faint"], 1, Qt.DashLine))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(box, 3, 3)
            p.setFont(chip_font)
            p.setPen(c["muted"])
            p.drawText(box, Qt.AlignCenter, text)
            return
        text = ("✎ " if self.pa.get("hand") else "") + label
        text = cfm.elidedText(text, Qt.ElideRight, int(right - left - 10))
        box = QRectF(left, r.y() + 19, cfm.horizontalAdvance(text) + 10, 14)
        spare = self.pa.get("spare_color")
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(spare) if spare else c["row_hover"])
        p.drawRoundedRect(box, 3, 3)
        p.setFont(chip_font)
        p.setPen(QColor("#ffffff") if spare else c["text"])
        p.drawText(box, Qt.AlignCenter, text)


def port_mode_tag(attachment):
    """"LAG" for a device on a LAG member port, "TRUNK" on a port that carries tagged VLANs,
    else None (an access port, or not known)."""
    a = attachment or {}
    if a.get("lag"):
        return "LAG"
    return "TRUNK" if a.get("mode") == "trunk" else None


def _draw_tags(p, tags, r, right, tag_font, f):
    """Draw row tags right to left from `right` (the first at the right edge), centered on
    row rectangle `r`; returns the x left of the last one."""
    f2 = tag_font
    for tag, color, *filled in tags:
        p.setFont(f2)
        # Centered on the letters' own outline (not the font's line height, which differs
        # between systems and leaves the letter off center), the box on whole pixels so
        # its 1 px border is sharp, and at least square.
        w = _tag_w(QFontMetrics(f2), tag)
        box = QRectF(round(right - w) + 0.5, round(r.center().y() - 7) + 0.5, w - 1, 13)
        p.setPen(QPen(color, 1))
        p.setBrush(color if filled else Qt.NoBrush)
        p.drawRoundedRect(box, 3, 3)
        # The letters as an outline, centered on its exact bounds: the font's measurements
        # are those of its small hinted size, which differ from the letters drawn when
        # zoomed in (on macOS especially), and leave them off center.
        letters = QPainterPath()
        letters.addText(0, 0, f2, tag)
        bounds = letters.boundingRect()
        letters.translate(box.center().x() - bounds.center().x(),
                          box.center().y() - bounds.center().y())
        p.setPen(Qt.NoPen)
        p.fillPath(letters, (QColor("#ffffff") if color.lightness() < 140 else
                             QColor("#000000")) if filled else color)
        p.setFont(f)
        right -= w + 4
    return right


def _tag_w(metrics, tag):
    """A row tag's width (D, M, AVB, CTL...): its letters plus padding, at least square."""
    return max(round(metrics.tightBoundingRect(tag).width()) + 8, 14)


TRIANGLE_W = 12  # the triangle before a name that shows the device's ports
INDENT = 12  # a row in a group under a header row


def _device_id(row):
    """The id of the device a row shows (a copy's row, its original's)."""
    return row.device.get("copy_of", row.device["id"])


class LabelItem(QGraphicsSimpleTextItem):
    """A link label: hidden when zoomed out too far for it to be legible."""

    def paint(self, p, option, widget=None):
        """Draw the label's text, unless the map is zoomed out too far to read it."""
        if option.levelOfDetailFromTransform(p.worldTransform()) >= ZOOMED_OUT:
            super().paint(p, option, widget)


class MapScene(QGraphicsScene):
    """The map's contents: the link lines, a node for each switch, a row for each device and
    the link labels, plus the overlays and highlights drawn over them."""

    # Routers and access points are nodes of their own (the Internet appears under the
    # router); the original map style draws them as device cards.
    gear_nodes = True
    # Settings → Map → Rounded line corners: the radius of each corner, 0 for square ones.
    corner_radius = 8
    port_tags = True  # TRUNK and LAG tags on devices and routers (Settings → Map)

    def __init__(self):
        """An empty map."""
        super().__init__()
        self.rows = {}
        self.hubs = {}
        self.layout = None
        NewDevices.shared().beat.connect(self._new_beat)

    def _new_beat(self):
        """The rows of devices just found flash (NewDevices): redraw them."""
        try:
            for row in self.rows.values():
                row.update()
        except RuntimeError:  # (a map being replaced)
            pass

    def show_model(self, model, colors, show_other=True, show_labels=True,
                   aspect=L.TARGET_ASPECT, moved=None, pa=None):
        """Redraw the whole map: lay it out for a window of shape `aspect` and add its lines,
        nodes, device rows and (with `show_labels`) link labels. `moved`: {switch id: (dx, dy)},
        the switches dragged on the map (layout.apply_moves). `pa`: PA View,
        {"switches": {switch id: its color code}, "amps": {device id: its tape and label}}
        (see the window's _pa_codes); None for the ordinary map."""
        self.clear()
        self.rows, self.hubs = {}, {}
        self.preview_items = []  # (cleared with everything else)
        self.colors = colors
        self.setBackgroundBrush(QBrush(colors["map_bg"]))
        if not model:
            self.layout = None
            return
        amps = (pa or {}).get("amps") or {}
        self.layout = lay = L.build(model, show_other=show_other, aspect=aspect, moved=moved,
                                    pa=pa is not None,
                                    tall=[i for i, a in amps.items()
                                          if a.get("label") or a.get("placeholder")],
                                    copies=(pa or {}).get("copies") or (),
                                    places=(pa or {}).get("places"))
        self.copies = {}  # PA System, both networks: a device's row again under another switch
        self.links = {}  # child hub id -> its link's lines and label (for Map Overlays)
        self.ports = {(sw["id"], str(key)): port for sw in model.get("switches", [])
                      for key, port in (sw.get("ports") or {}).items()}  # (cable tests)
        vlan_names = {(sw["id"], str(vid)): " ".join((v.get("label") or "", v.get("name") or ""))
                      for sw in model.get("switches", [])
                      for vid, v in (sw.get("vlans") or {}).items()}
        # Each device's issues, and the worst of them (an error outranks a warning).
        severity, issues = {}, {}
        for issue in model["issues"]:
            if issue.get("device"):
                issues.setdefault(issue["device"], []).append(issue)
            if issue.get("device") and issue["severity"] in ("error", "warning"):
                if severity.get(issue["device"]) != "error":
                    severity[issue["device"]] = issue["severity"]
        self.device_issues = issues  # (Map Overlays → Health)
        self.switch_issues = {}
        for issue in model["issues"]:
            if issue.get("switch"):
                self.switch_issues.setdefault(issue["switch"], []).append(issue)
        self.switch_data = {sw["id"]: sw for sw in model.get("switches", [])}
        # Lines first (beneath everything), then nodes, rows and labels.
        self.line_items = []  # (layout line, its drawn path), to redraw one while dragging
        self.label_items = []  # (layout label, its drawn text, where it was drawn)
        drawn = L.join_corners(lay.lines, self.corner_radius)
        for line, shown in zip(lay.lines, drawn):
            path = self.line_path(shown["points"])
            # One color and one width for every line, so that where a link turns into a rail
            # the corner joins cleanly; a link under 1 Gb/s in the warning color.
            color, width = colors["link"], LINE_WIDTH
            if line["kind"] == "link":
                link = line.get("link") or {}
                if link.get("speed") and link["speed"] < GIGABIT:
                    color = colors["warning"]
            item = self.addPath(path, QPen(color, width, Qt.SolidLine, Qt.FlatCap, Qt.MiterJoin))
            item.setZValue(0)
            self.line_items.append((line, item))
            if line["kind"] == "link" and line.get("link"):
                entry = self.links.setdefault(line.get("child"), {
                    "paths": [], "label": None, "line": line, "color": color, "width": width})
                entry["paths"].append(item)
        for hub in lay.hubs:
            item = HubItem(hub, colors, model["issues"])
            if pa is not None:
                code = (pa.get("switches") or {}).get(hub.id)
                item.pa = dict(code, style=pa.get("style") or "tape") if code else None
            if hub.gear is not None:  # a router on a switch port: that port's VLAN, as a row's
                switch_ids = {sw["id"] for sw in model.get("switches", [])}
                a = next((a for a in hub.gear.get("attachments") or []
                          if a.get("switch") in switch_ids), None)
                vlan = (a or {}).get("vlan")
                if vlan is not None:  # (as a row's: its VLAN when it has a color, and CTL)
                    ink = theme.bar_colors(item._gear_color() or "switch", colors)[1]
                    info = (model.get("vlan_info") or {}).get(str(vlan)) or {}
                    tag = [(str(vlan), QColor(info["color"]), True)] \
                        if QColor(info.get("color") or "").isValid() else []
                    # (drawn from the right, as a row's: "99 CTL", the VLAN first)
                    control = CONTROL_VLAN.search(vlan_names.get((a["switch"], str(vlan)), ""))
                    item.tags = ([("CTL", ink, False)] if control else []) + tag
                mode = port_mode_tag(a)
                if mode and self.port_tags:  # its port: TRUNK or LAG, left of its VLAN
                    # (filled: an outline in its color does not show on a colored header)
                    item.tags = item.tags + [(mode, colors["multicast"] if mode == "LAG" else
                                              colors["info"], True)]
            self.addItem(item)
            self.hubs[hub.id] = item
            groups = []  # [(header row, [its rows])]
            for d, port in hub.devices:
                attachment = next((a for a in d["attachments"] if a["switch"] == hub.id), None)
                row = RowItem(d, lay.rows[d["id"]], port, attachment, colors,
                              severity.get(d["id"]), issues.get(d["id"], ()))
                row.ports_open = d.get("copy_of", d["id"]) in set(model.get("ports_open") or ())
                row.indented = d["id"] in lay.indented
                if d.get("group_header"):
                    row.closed = d["group_key"] in set(model.get("rows_closed") or ())
                    row.setToolTip("Click to close or open this group")
                    row.pa_band = pa is not None  # (PA View: the wide band, as its rows have)
                    self.addItem(row)
                    self.copies[d["id"]] = row  # (not a device)
                    groups.append((row, []))
                    continue
                if row.indented and groups and not d.get("port_row"):
                    groups[-1][1].append(row)
                if pa is not None:
                    row.pa = amps.get(d.get("copy_of", d["id"]), {})
                vlan = (attachment or {}).get("vlan")
                row.control = bool(vlan) and bool(CONTROL_VLAN.search(
                    vlan_names.get((hub.id, str(vlan)), "")))
                info = (model.get("vlan_info") or {}).get(str(vlan)) if vlan is not None \
                    else None
                if info and QColor(info.get("color") or "").isValid():
                    row.vlan_tag = (str(vlan), info["color"], info.get("label") or "")
                row.port_mode = port_mode_tag(attachment) if self.port_tags else None
                if row.control or row.vlan_tag or row.port_mode:  # explained in its tooltip
                    row.setToolTip(row.full_tip())
                self.addItem(row)
                if d.get("copy_of"):
                    if d.get("missing"):
                        row.setToolTip(
                            "<b>%s</b><br>Not on this network: link to %s down or not "
                            "connected." % (_esc(d["name"]), _esc(hub.data["name"])))
                    self.copies[d["id"]] = row
                    continue
                self.rows[d["id"]] = row
            for header, members in groups:  # port tags all its rows share: on the header
                shared = {(m.control, m.vlan_tag, m.port_mode) for m in members}
                if members and len(shared) == 1 and members[0].port_tags():
                    header.shared = members[0]
                    for m in members:
                        m.tags_on_header = True
        # Each switch link's label: its ports and speed with link labels on, its traffic with
        # Map Overlays → Traffic (set_overlays), or nothing.
        f = QFont()
        f.setPixelSize(11)
        fm = QFontMetrics(f)
        for label in lay.labels:
            text = fm.elidedText(label["text"], Qt.ElideRight, int(label["max_width"])) \
                if show_labels else ""
            item = LabelItem(text)
            item.setFont(f)
            self.addItem(item)
            item.setBrush(colors["label"])
            item.setPos(label["x"], label["y"] - fm.ascent())
            item.setZValue(1)
            self.label_items.append((label, item, item.pos()))
            if label.get("kind") == "link" and label.get("child") in self.links:
                self.links[label["child"]].update(label=item, text=label["text"],
                                                  max_width=label["max_width"],
                                                  pos=item.pos(), ports=show_labels)
        # A tooltip on each switch link, on both its line and its label.
        for item in self.links.values():
            tip = self._link_tip(item["line"])
            for path in item["paths"]:
                path.setToolTip(tip)
            if item["label"] is not None:
                item["label"].setToolTip(tip)
        b = lay.bounds
        self.setSceneRect(QRectF(b.x, b.y, b.w, b.h))

    def line_path(self, points):
        """A line through `points`, its corners rounded (corner_radius) or square."""
        path = QPainterPath()
        path.moveTo(*points[0])
        radius = self.corner_radius
        for i in range(1, len(points)):
            x, y = points[i]
            if radius <= 0 or i == len(points) - 1:
                path.lineTo(x, y)
                continue
            # Stop short of the corner, curve round it, and carry on from the other side:
            # never more than half of either segment, so short ones still meet.
            (px, py), (nx, ny) = points[i - 1], points[i + 1]
            before = math.hypot(x - px, y - py)
            after = math.hypot(nx - x, ny - y)
            r = min(radius, before / 2, after / 2)
            if r <= 0.5:
                path.lineTo(x, y)
                continue
            path.lineTo(x - (x - px) / before * r, y - (y - py) / before * r)
            path.quadTo(x, y, x + (nx - x) / after * r, y + (ny - y) / after * r)
        return path

    def needed_widths(self):
        """Each switch card's width to show its fullest row in full: {switch id: width}
        (for Settings → Map → Card Width: Fit Contents)."""
        widths = {}
        for hub in (self.layout.hubs if self.layout else ()):
            rows = [self.rows.get(d["id"]) or self.copies.get(d["id"]) for d, _ in hub.devices]
            widths[hub.id] = max((r.needed_width() for r in rows
                                  if hasattr(r, "needed_width")), default=0)
        return widths

    def group(self, hub_id):
        """What moves when a switch is dragged: its node and everything under it (its devices,
        the switches below it and beside it in line, with theirs), as (their ids, their
        items): the same switches the layout moves (layout.shifts)."""
        lay = self.layout
        top = next((h for h in (lay.hubs if lay else []) if h.id == hub_id), None)
        if top is None:
            return set(), []
        hubs, todo = [], [top]
        while todo:
            hub = todo.pop()
            hubs.append(hub)
            todo.extend(hub.children + getattr(hub, "left", []) + getattr(hub, "right", []))
        items = [self.hubs[h.id] for h in hubs if h.id in self.hubs]
        # (its rows: devices, group header rows and PA View's second rows)
        rows = [self.rows.get(d["id"]) or self.copies.get(d["id"]) for h in hubs
                for d, _ in h.devices]
        items += [row for row in rows if row is not None]
        return {h.id for h in hubs}, items

    def snap(self, hub_id, dx, dy):
        """(dx, dy) for switch `hub_id` dragged by (dx, dy), its y moved to put it back in line
        with the switch beside it when it is dropped near that line (SNAP), so the link
        between their headers stays straight, without a step."""
        for line in (self.layout.lines if self.layout else ()):
            if line.get("in_line") and line.get("child") == hub_id:
                off = line["points"][-1][1] + dy - line["points"][0][1]
                if abs(off) < SNAP:
                    return dx, dy - off
        return dx, dy

    def drag_preview(self, hub_id, ids, items, dx, dy):
        """While switch `hub_id` is dragged: its group (`ids`, `items`) drawn moved by
        (dx, dy), with the lines routed and the link labels placed as they will be when it is
        dropped."""
        for item in items:
            item.setPos(dx, dy)
        lay = self.layout
        moved = dict(lay.moved)
        old = moved.get(hub_id, (0, 0))
        moved[hub_id] = (old[0] + dx, old[1] + dy)
        lines = L.join_corners(L.route(lay.base_lines, L.shifts(lay.hubs, moved)),
                               self.corner_radius)
        for i, (_line, item) in enumerate(self.line_items):
            item.setPath(self.line_path(lines[i]["points"]) if i < len(lines) else
                         QPainterPath())
        # A rail the move makes necessary (beyond those drawn): drawn for now, until the drop.
        for item in getattr(self, "preview_items", []):
            self.removeItem(item)
        self.preview_items = []
        for line in lines[len(self.line_items):]:
            item = self.addPath(self.line_path(line["points"]),
                                QPen(self.colors["link"], LINE_WIDTH, Qt.SolidLine, Qt.FlatCap,
                                     Qt.MiterJoin))
            item.setZValue(0)
            self.preview_items.append(item)
        in_line = {x["child"]: x["points"] for x in lines if x.get("in_line")}
        for label, item, pos in self.label_items:
            place = in_line.get(label.get("child")) if label.get("kind") == "link" else None
            place = L.in_line_label(place) if place else None
            if place:  # (along the link as it now runs: either end may be moving)
                item.setPos(pos.x() + place[0] - label["x"], pos.y() + place[1] - label["y"])
            elif label.get("child") in ids:
                item.setPos(pos.x() + dx, pos.y() + dy)

    def _link_tip(self, line):
        """A switch link's tooltip: the two ports it joins, then its speed."""
        link = line.get("link") or {}

        def name(hub_id):
            """A node's name, from its id."""
            hub = self.hubs.get(hub_id)
            return hub.title if hub is not None else str(hub_id or "?")
        ends = []
        for end in (link.get("a"), link.get("b")):
            if end:
                ends.append(name(end.get("switch")) + (" " + str(end["port"])
                                                       if end.get("port") else ""))
        if len(ends) < 2:
            ends = [name(line.get("parent")), name(line.get("child"))]
        lines = [_esc(" ↔ ".join(ends))]
        if link.get("speed"):
            slow = link["speed"] < GIGABIT
            lines.append(L.speed_text(link["speed"]) + (" (amber: below 1 Gb/s)" if slow else ""))
        return "<br>".join(lines)

    def set_overlays(self, rates, traffic=True, load=True, cable=False, pings=None,
                     ports=False, vlans=True, addresses=False, health_on=False,
                     device_traffic=True):
        """Apply Map Overlays to the map as drawn (without a new layout): each device's
        traffic, cable and ping time, and each switch link's traffic (in its label) and load (its
        color). `rates`: {switch id: {port: [in bit/s, out bit/s]}}, as the switches count
        them; `pings`: {device id: (text, level)}, or None with Ping Times off;
        `device_traffic` False: traffic on the links between switches only, not on the rows."""
        for hub_id, hub in getattr(self, "hubs", {}).items():
            hub.show_vlan = vlans
            sw = getattr(self, "switch_data", {}).get(hub_id)
            hub.health = health.switch(sw, self.switch_issues.get(hub_id, ())) \
                if health_on and sw else None
            hub.temp = health.switch_temp(sw) if hub.health else ""
            hub.update()
        for row in list(self.rows.values()) + list(getattr(self, "copies", {}).values()):
            row.show_port = ports
            row.show_vlan = vlans  # (its VLAN tag and CTL: Map → Map Overlays → VLANs)
            row.show_address = addresses  # (Show IP Addresses: its address for its name)
            a = row.attachment or {}
            r = (rates.get(a.get("switch")) or {}).get(str(a.get("if")))
            # (out of the switch: downstream)
            row.traffic = (r[1], r[0]) if traffic and device_traffic and r else None
            port = getattr(self, "ports", {}).get((a.get("switch"), str(a.get("if"))))
            row.cable = cable_text(port) if cable and port else None
            row.ping = (pings or {}).get(row.device["id"]) or (
                None if row.device.get("port_row") else
                (pings or {}).get(row.device.get("copy_of")))
            dev_id = row.device.get("copy_of") or row.device["id"]
            row.health = health.device(row.device, getattr(self, "device_issues", {}).get(
                dev_id, ())) if health_on and not row.device.get("group_header") and \
                not row.device.get("port_row") else None
            extra = []  # everything in the tooltip, whatever fits on the row
            if row.traffic:
                extra.append(rate_text(*row.traffic))
            if row.ping:
                extra.append("ping %s" % row.ping[0])
            if row.cable:
                extra.append("cable %s" % row.cable[0])
            row.setToolTip(row.full_tip(extra))
            row.update()
        colors = getattr(self, "colors", None)
        for child, item in getattr(self, "links", {}).items():
            line = item["line"]
            link = line["link"]
            parent = line.get("parent")
            end = next((e for e in (link.get("a"), link.get("b"))
                        if e and e.get("switch") == parent), None)
            r = None
            if end and parent in rates:  # a switch that reports traffic: an idle port reads 0
                r = rates[parent].get(str(end.get("if"))) or [0.0, 0.0]
            color, width = item["color"], item["width"]
            if load and r and link.get("speed") and colors:
                # The busier direction, as a share of the link's speed (Mb/s to bit/s).
                used = max(r) / (link["speed"] * 1e6)
                if used >= 0.8:
                    color, width = colors["error"], width + 1.2
                elif used >= 0.5:
                    color, width = colors["warning"], width + 0.6
            for path in item["paths"]:
                pen = path.pen()
                pen.setColor(color)
                pen.setWidthF(width)
                path.setPen(pen)
            if item["label"] is not None:
                # Every link label in the same form: its ports and speed ("Port 9 ↔ Port 9 ·
                # 1 Gb/s"), with its traffic on a separate line above, so neither is shortened.
                label = item["label"]
                fm = QFontMetrics(label.font())
                lines = []
                if traffic and r:  # out of the upper switch: downstream, towards this one
                    lines.append(rate_text(r[1], r[0]))
                if item.get("ports"):  # link labels on
                    lines.append(fm.elidedText(item.get("text", ""), Qt.ElideRight,
                                               int(item.get("max_width") or 400)))
                pos = item.get("pos") or label.pos()
                label.setPos(pos.x(), pos.y() - fm.lineSpacing() * (len(lines) - 1)
                             if lines else pos.y())
                label.setText("\n".join(lines))

    def highlight(self, device_id=None, related=(), hub_id=None, hubs=(), also=()):
        """Mark a device (or switch) as selected and others as related; `hubs`: additional
        switches to mark (those on a traced path); `also`: more selected devices
        (Command-click)."""
        for i, row in self.rows.items():
            state = "selected" if i == device_id or i in also else \
                "related" if i in related else None
            if row.state != state:
                row.state = state
                row.update()
        for i, hub in self.hubs.items():
            sel = i == hub_id or i in hubs
            if hub.selected != sel:
                hub.selected = sel
                hub.update()

    def show_path(self, hops):
        """Network Tools → Trace Path: mark its two devices and its switches, and draw the
        cables between those switches in the accent color. Returns the number of links lit."""
        ids = [h["id"] for h in hops if h["kind"] == "switch"]
        ends = [h["id"] for h in hops if h["kind"] == "device"]
        self.highlight(device_id=ends[0], related=set(ends[1:]), hubs=set(ids))
        lit = 0
        colors = getattr(self, "colors", None)
        for one, two in zip(ids, ids[1:]):
            for child, parent in ((two, one), (one, two)):
                item = self.links.get(child)
                if item and item["line"].get("parent") == parent and colors:
                    for path in item["paths"]:
                        pen = path.pen()
                        pen.setColor(colors["accent"])
                        pen.setWidthF(item["width"] + 1.6)
                        path.setPen(pen)
                    lit += 1
                    break
        return lit


class MapView(QGraphicsView):
    """The map's view: shows the MapScene, zooms and pans it, keeps it fitted until the user
    moves it, and turns clicks, drags and right-clicks into signals."""
    reshaped = Signal()  # the window's shape changed enough to lay the map out again
    deviceClicked = Signal(str)
    portsToggled = Signal(str)  # the triangle on a device with several ports: its id
    groupToggled = Signal(str)  # a header row (devices on one port or MAC): its group key
    deviceAdded = Signal(str)  # Command-click: added to or removed from the selection
    deviceRange = Signal(str)  # Shift-click: every device from the last one clicked to this one
    deviceMenu = Signal(str, QPoint)  # right-click on a device: its id and the position (on screen)
    hubMenu = Signal(str, QPoint)  # ... on a switch
    backgroundMenu = Signal(QPoint)  # ... on the map's background
    deviceDropped = Signal(str, str)  # a device dragged onto a node: device id, node id
    hubMoved = Signal(str, float, float)  # a switch dragged by its title bar: id, dx, dy
    dragEnded = Signal()  # a drag finished or canceled (the window redraws if it waited)
    hubClicked = Signal(str)
    deviceOpened = Signal(str)  # a device double-clicked: open it (in Config)
    hubOpened = Signal(str)  # a switch's title bar double-clicked
    backgroundClicked = Signal()

    def __init__(self):
        """An empty map with its zoom buttons, fitted to the window until the user moves it."""
        self.map = MapScene()
        super().__init__(self.map)
        self.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
        self.setDragMode(QGraphicsView.ScrollHandDrag)
        self.viewport().setCursor(Qt.ArrowCursor)  # (the mode's open hand only while panning)
        self.setTransformationAnchor(QGraphicsView.NoAnchor)  # zoom_at() keeps the point
        self.setResizeAnchor(QGraphicsView.AnchorViewCenter)
        self.setViewportUpdateMode(QGraphicsView.SmartViewportUpdate)
        self.setFrameShape(QGraphicsView.NoFrame)
        accept_pinch(self)
        # No scroll bars: drag, scroll or use the arrow keys to move around (scroll bars would
        # also sit under the zoom buttons).
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._press = None
        self.overlay = None  # a widget kept at the top right, under the zoom buttons (find)
        self.overlay_left = None  # one kept at the top left (the network switch)
        self.buttons = QFrame(self)
        self.buttons.setObjectName("zoomButtons")
        self.buttons.setObjectName("zoom")  # (the name the style sheet uses)
        row = QHBoxLayout(self.buttons)
        row.setContentsMargins(2, 2, 2, 2)
        row.setSpacing(0)
        self.zoom_buttons = {}  # icon name -> button (the window draws the icons in its theme)
        for icon, tip, slot in (("minus", "Zoom Out (Ctrl/⌘ −)", lambda: self.zoom(0.8)),
                                ("plus", "Zoom In (Ctrl/⌘ +)", lambda: self.zoom(1.25)),
                                ("fit", "Zoom to Fit (Ctrl/⌘ 0)", self.fit)):
            button = QToolButton(self.buttons)
            button.setToolTip(tip)
            button.setAccessibleName(tip.split(" (")[0].split(":")[0])
            button.setAutoRaise(True)
            button.setFocusPolicy(Qt.NoFocus)
            button.setFixedSize(26, 22)
            button.setIconSize(QSize(16, 16))
            button.clicked.connect(slot)
            row.addWidget(button)
            self.zoom_buttons[icon] = button
        # Until the user zooms or moves the map, it is kept fitted to the window: scaled to
        # show all of it, again whenever the window or the map changes.
        self.auto_fit = True
        # the width the Details panel takes from it (0: none): it is fitted as if no panel
        self.covered_width = lambda: 0
        self.laid_out_for = None  # the window shape (aspect) the map was laid out for
        self._reshape = QTimer(self)
        self._reshape.setSingleShot(True)
        self._reshape.setInterval(150)
        self._reshape.timeout.connect(self._check_shape)
        self._drag_to = None  # (the newest pointer position while a switch is dragged)
        self._dragging = self._moving = None  # a device, or a switch, pressed on to drag
        self._press = None
        self._started = False  # the pointer moved past DRAG_START: a drag, not a click
        self._drag_timer = QTimer(self)
        self._drag_timer.setSingleShot(True)
        self._drag_timer.setInterval(16)
        self._drag_timer.timeout.connect(self._drag_frame)

    def wheelEvent(self, event):
        """Scroll to move around the map; with Ctrl / Cmd held, zoom around the pointer."""
        # Scrolling (mouse wheel, or two fingers on a trackpad) moves around the map; with
        # Ctrl (Windows) or Cmd (Mac) held, it zooms around the pointer. (Qt reports Cmd as
        # Control on a Mac.) Windows trackpads send a pinch as Ctrl + scroll.
        if event.modifiers() & (Qt.ControlModifier | Qt.MetaModifier):
            delta = event.angleDelta().y() or event.angleDelta().x()
            self.zoom_at(1.0015 ** delta, event.position())
            return
        if self.can_pan():
            self.auto_fit = False
        super().wheelEvent(event)

    def viewportEvent(self, event):
        """Zoom on a Mac trackpad pinch; handle all other events as usual."""
        # A pinch on a Mac trackpad.
        if event.type() == QEvent.NativeGesture and \
                event.gestureType() == Qt.ZoomNativeGesture:
            self.zoom_at(1 + event.value(), event.position())
            return True
        touch = pinch(self, event)  # (a pinch on a touch screen)
        if touch is not None:
            self.zoom_at(touch[0], QPointF(touch[1]))
            return True
        return super().viewportEvent(event)

    def make_room(self):
        """Let the map move almost anywhere in the window, at any zoom, by adding space on every
        side, so that zooming keeps the point under the pointer in place, even
        while the map is smaller than the window."""
        scale = self.transform().m11() or 1
        view = self.viewport().rect()
        # (three quarters of the window: a quarter of it always on the map, so a fast pan
        # cannot move the map out of the window)
        across, down = 0.75 * view.width() / scale, 0.75 * view.height() / scale
        self.setSceneRect(self.map.sceneRect().adjusted(-across, -down, across, down))

    def can_pan(self):
        """True when the map is larger than the window, so it can be panned."""
        return self.horizontalScrollBar().maximum() > self.horizontalScrollBar().minimum() or \
            self.verticalScrollBar().maximum() > self.verticalScrollBar().minimum()

    def zoom(self, factor):
        """Zoom around the middle of the window (the zoom buttons and keys)."""
        self.zoom_at(factor, QPointF(self.viewport().rect().center()))

    def zoom_at(self, factor, pos):
        """Zoom by `factor`, keeping the point of the map under `pos` (in the window) there."""
        scale = self.transform().m11()
        factor = min(max(factor, MIN_ZOOM / scale), MAX_ZOOM / scale)
        if abs(factor - 1) < 1e-4:
            return
        self.auto_fit = False
        # Scale, then scroll so the map point that was under the pointer is under it again.
        point = self.mapToScene(pos.toPoint())
        self.scale(factor, factor)
        self.make_room()
        center = QPointF(self.viewport().rect().center())
        self.centerOn(point - (pos - center) / (scale * factor))

    def fit(self):
        """Scale the map to show all of it, as large as fits (a small map grows, up to MAX_FIT;
        a large one shrinks to its overview). It stays fitted until the user zooms or pans."""
        self.auto_fit = True
        if self.map.layout is None or not self.map.layout.hubs:
            return
        rect = self.map.sceneRect()  # the map itself (the view's rectangle has space around it)
        covered = self.covered_width()
        view = self.viewport().rect().adjusted(0, 0, covered, 0)  # (as if no panel)
        if rect.width() <= 0 or rect.height() <= 0 or view.width() < 50 or view.height() < 50:
            return
        scale = min((view.width() - 2 * FIT_MARGIN) / rect.width(),
                    (view.height() - 2 * FIT_MARGIN) / rect.height(), MAX_FIT)
        self.resetTransform()
        self.scale(scale, scale)
        self.make_room()
        # (centered on the window without the panel: the map stays where it was, its right
        # side under the panel)
        self.centerOn(rect.center() - QPointF(covered / 2.0 / scale, 0))

    def covered_changed(self):
        """The Details panel opened or closed: the map keeps the size and place it has
        without it."""
        if self.auto_fit:
            self.fit()

    def show_start(self):
        """The first view of a map: all of it, fitted to the window."""
        self.fit()

    def aspect(self):
        """The window's shape (width : height), for laying the map out to fill it."""
        covered = self.covered_width()
        view = self.viewport().rect().adjusted(0, 0, covered, 0)  # (as if no panel)
        if view.width() < 50 or view.height() < 50:
            return L.TARGET_ASPECT
        return min(max(view.width() / view.height(), 0.4), 4.0)

    def resizeEvent(self, event):
        """Keep the buttons in their corners and, while fitted, the map fitted to the window."""
        super().resizeEvent(event)
        self._place_overlays()
        if self.auto_fit:
            self.fit()
            self._reshape.start()  # once resizing stops, check whether the map needs a new layout
        else:
            self.make_room()  # (the room to pan for the new window size)

    def set_overlay(self, widget):
        """Keep `widget` (the find box) at the top right, under the zoom buttons."""
        self.overlay = widget
        self._place_overlays()

    def set_overlay_left(self, widget):
        """Keep `widget` (the network switch) at the top left."""
        self.overlay_left = widget
        self._place_overlays()

    def place_overlays(self):
        """Put the buttons and overlays in their corners again (after a button is added)."""
        self._place_overlays()

    def _place_overlays(self):
        """Put the zoom buttons and the overlay widgets in their corners."""
        # Zoom buttons at the top right, the find box under them, the network switch top left.
        self.buttons.adjustSize()
        self.buttons.move(self.width() - self.buttons.width() - 12, 12)
        self.buttons.raise_()
        if self.overlay is not None:
            self.overlay.adjustSize()
            self.overlay.move(self.width() - self.overlay.width() - 12,
                              12 + self.buttons.height() + 8)
            self.overlay.raise_()
        if self.overlay_left is not None:
            self.overlay_left.adjustSize()
            self.overlay_left.move(12, 12)
            self.overlay_left.raise_()

    def _check_shape(self):
        """Once resizing stops: request a new layout if the window's shape now differs
        considerably from the one the map was laid out for."""
        if self.auto_fit and self.laid_out_for and \
                abs(math.log(self.aspect() / self.laid_out_for)) > 0.15:
            self.reshaped.emit()

    def center_on(self, device_id):
        """Scroll the map to a device or switch, zooming in to a readable size if it is too
        small."""
        row = self.map.rows.get(device_id) or self.map.hubs.get(device_id)
        if row:
            self.auto_fit = False
            if self.transform().m11() < 0.6:  # too small to read: zoom in to a readable size
                self.resetTransform()
                self.scale(0.9, 0.9)
                self.make_room()
            self.centerOn(row.rect.center())

    def pulse(self, device_id):
        """Highlight an item with a ring around it that flashes three times (Show on Map)."""
        row = self.map.rows.get(device_id) or self.map.hubs.get(device_id)
        if not row:
            return
        ring = self.map.addRect(row.rect.adjusted(-4, -3, 4, 3),
                                QPen(self.map.colors["accent"], 3), QBrush(Qt.NoBrush))
        ring.setZValue(20)
        steps = iter(range(6))

        def step():
            """One beat of the ring: shown, hidden, and so on, then removed."""
            try:
                n = next(steps)
            except StopIteration:
                timer.stop()
                if ring.scene() is not None:
                    self.map.removeItem(ring)
                return
            if ring.scene() is not None:
                ring.setVisible(n % 2 == 0)
        timer = QTimer(self)
        timer.timeout.connect(step)
        timer.start(260)

    def contextMenuEvent(self, event):
        """Right-click: request the menu of the device, switch or background under the pointer."""
        scene_pos = self.mapToScene(event.pos())
        for item in self.map.items(scene_pos):
            if isinstance(item, RowItem):
                self.deviceMenu.emit(_device_id(item), event.globalPos())
                return
            if isinstance(item, HubItem):
                self.hubMenu.emit(item.hub.id, event.globalPos())
                return
        self.backgroundMenu.emit(event.globalPos())

    def dragging(self):
        """True while a device or a switch is pressed on to drag (the window waits to redraw
        the map until it is dropped)."""
        return self._dragging is not None or self._moving is not None

    def _past_start(self, pos):
        """True once the pointer has moved past DRAG_START since the press; it stays a drag
        from then on, even back near where it started."""
        if not self._started and self._press is not None and \
                (pos - self._press).manhattanLength() > DRAG_START:
            self._started = True
        return self._started

    def cancel_drag(self):
        """Put a dragged switch back, clear a dragged device's highlight, and end the drag."""
        moving, drag = self._moving, self._dragging
        self._drag_timer.stop()
        self._drag_to = None
        self._dragging = self._moving = None
        self._press, self._started = None, False
        self.setDragMode(QGraphicsView.ScrollHandDrag)
        self.viewport().setCursor(Qt.ArrowCursor)
        if moving is not None:
            self.map.drag_preview(moving[0].hub.id, *moving[1], 0, 0)
        if drag is not None:
            self.map.highlight()
        if moving is not None or drag is not None:
            self.dragEnded.emit()

    def keyPressEvent(self, event):
        """Esc while dragging: cancel the drag."""
        if event.key() == Qt.Key_Escape and self.dragging():
            self.cancel_drag()
            return
        super().keyPressEvent(event)

    def mousePressEvent(self, event):
        """Remember the press position; on a device, prepare to drag it."""
        if self.dragging():  # (another button pressed during a drag: cancel it)
            self.cancel_drag()
            return
        self._press = event.position()
        self._started = False
        # Pressing on a device starts dragging it (to move it under a switch), not the map.
        self._dragging = None
        self._moving = None  # a switch dragged by its title bar: (its node, its group)
        if event.button() == Qt.LeftButton:
            scene_pos = self.mapToScene(event.position().toPoint())
            for item in self.map.items(scene_pos):
                if isinstance(item, RowItem) and not item.device.get("group_header"):
                    self._dragging = item
                    self.setDragMode(QGraphicsView.NoDrag)
                    break
                if isinstance(item, HubItem) and \
                        scene_pos.y() < item.rect.y() + L.HEAD_H:
                    # Its title bar: drag the switch, with everything under it.
                    self._moving = (item, self.map.group(item.hub.id), scene_pos)
                    self.setDragMode(QGraphicsView.NoDrag)
                    break
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        """While a device is dragged, highlight the node it would be dropped onto."""
        if self.dragging() and not event.buttons() & Qt.LeftButton:
            # (the release was lost: outside the window, or to a menu)
            self.cancel_drag()
            return
        moving = self._moving
        if moving is not None and self._past_start(event.position()):
            self.viewport().setCursor(Qt.ClosedHandCursor)
            # (drawn at most once a frame, at the newest position: the pointer sends moves
            # faster than the map can be drawn, and the switch fell behind it)
            self._drag_to = event.position()
            if not self._drag_timer.isActive():
                self._drag_timer.start()
            return
        drag = self._dragging
        if drag is not None and self._past_start(event.position()):
            self.viewport().setCursor(Qt.ClosedHandCursor)
            target = self._hub_at(event.position())
            self.map.highlight(device_id=_device_id(drag),
                               hub_id=target.hub.id if target is not None else None)
        super().mouseMoveEvent(event)

    def _drag_frame(self):
        """Draw the dragged switch's group at the newest pointer position."""
        moving = self._moving
        if moving is None or self._drag_to is None:
            return
        delta = self.mapToScene(self._drag_to.toPoint()) - moving[2]
        # The group moves as one, its lines and link labels following.
        dx, dy = self.map.snap(moving[0].hub.id, delta.x(), delta.y())
        self.map.drag_preview(moving[0].hub.id, *moving[1], dx, dy)

    def _hub_at(self, pos):
        """The node under `pos` (in the window), or None."""
        for item in self.map.items(self.mapToScene(pos.toPoint())):
            if isinstance(item, HubItem):
                return item
        return None

    def mouseDoubleClickEvent(self, event):
        """Double-click a device or a switch's title bar: open it (in Config)."""
        scene_pos = self.mapToScene(event.position().toPoint())
        for item in self.map.items(scene_pos):
            if isinstance(item, RowItem):
                if not item.device.get("group_header"):
                    self.deviceOpened.emit(_device_id(item))
                return
            if isinstance(item, HubItem) and item.rect.contains(scene_pos) and \
                    scene_pos.y() < item.rect.y() + L.HEAD_H:
                self.hubOpened.emit(item.hub.id)
                return
        super().mouseDoubleClickEvent(event)

    def mouseReleaseEvent(self, event):
        """Finish a click or drag; then the arrow again (the drag mode puts back its open
        hand)."""
        self._release(event)
        self.viewport().setCursor(Qt.ArrowCursor)

    def _release(self, event):
        """Finish a click or drag: drop a dragged device on a node, or select what was clicked
        (a device, a node's title bar, or nothing)."""
        drag, moving, started = self._dragging, self._moving, self._started
        self._drag_timer.stop()
        self._drag_to = None
        self._dragging = self._moving = None
        self._started = False
        self.setDragMode(QGraphicsView.ScrollHandDrag)
        if drag is not None or moving is not None:
            # (after the drop is handled: the window redraws if it waited for the drop)
            QTimer.singleShot(0, self.dragEnded.emit)
        if moving is not None and started:
            delta = self.mapToScene(event.position().toPoint()) - moving[2]
            self._press = None
            self.auto_fit = False  # keep the view where it is when the map is redrawn
            super().mouseReleaseEvent(event)
            self.hubMoved.emit(moving[0].hub.id,
                               *self.map.snap(moving[0].hub.id, delta.x(), delta.y()))
            return
        if drag is not None and started:
            target = self._hub_at(event.position())
            self._press = None
            super().mouseReleaseEvent(event)
            if target is not None and target.hub.id != _device_id(drag):
                self.deviceDropped.emit(_device_id(drag), target.hub.id)
            else:
                self.deviceClicked.emit(_device_id(drag))  # not dropped on a node: select it
            return
        super().mouseReleaseEvent(event)
        if self._press is not None and (event.position() - self._press).manhattanLength() > 4:
            self.auto_fit = False  # the map was dragged: leave it there
        if self._press is None or (event.position() - self._press).manhattanLength() > 4:
            return
        self._press = None
        scene_pos = self.mapToScene(event.position().toPoint())
        for item in self.map.items(scene_pos):
            if isinstance(item, RowItem):
                if item.device.get("group_header"):
                    self.groupToggled.emit(item.device["group_key"])
                elif item.device.get("ports") and not item.device.get("port_row") and \
                        scene_pos.x() < item.rect.x() + 16 + TRIANGLE_W:
                    self.portsToggled.emit(_device_id(item))
                elif event.modifiers() & Qt.ShiftModifier:
                    self.deviceRange.emit(_device_id(item))
                elif event.modifiers() & Qt.ControlModifier:
                    self.deviceAdded.emit(_device_id(item))  # (Command is Control in Qt)
                else:
                    self.deviceClicked.emit(_device_id(item))
                return
            if isinstance(item, HubItem) and item.rect.contains(scene_pos) and \
                    scene_pos.y() < item.rect.y() + L.HEAD_H:
                self.hubClicked.emit(item.hub.id)
                return
        self.backgroundClicked.emit()
