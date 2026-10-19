"""The network map: switch nodes with their devices listed under them, joined by the tree of
links. Positions come from layout.py; this only draws them and handles the mouse."""

import math
import re

from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QFrame, QGraphicsItem, QGraphicsScene, QGraphicsSimpleTextItem,
                               QGraphicsView, QHBoxLayout, QToolButton)

from .. import layout as L
from . import theme
from .widgets import Blinker, issue_lines

GIGABIT = 1000
ZOOMED_OUT = 0.5  # below this scale, text is too small to read: draw the overview instead
MIN_ZOOM, MAX_ZOOM = 0.03, 4.0
MAX_FIT = 1.6  # fitting a small map to the window grows it up to this scale
FIT_MARGIN = 24  # pixels round the map when it is fitted
ROLE_TAGS = {"Router": "Router", "Wi-Fi access point": "Wi-Fi AP", "Switch": "Switch",
             "Firewall": "Firewall"}  # the tag on a network device's row


def device_tooltip(d, port_text, issues=()):
    """The hover text for a device on the map: its name, role, make and model, addresses,
    switch port and protocols, then anything wrong with it in its colour. Returns rich text."""
    lines = ["<b>%s</b>" % _esc(d["name"])]
    if d.get("role"):
        lines.append(_esc(d["role"]))
    model = " ".join(x for x in (d.get("manufacturer"), d.get("model")) if x)
    if model:
        lines.append(_esc(model))
    if d.get("ips"):
        lines.append(_esc(", ".join(d["ips"])))
    if port_text:
        # Some switches name their ports "Port 3" already: don't say "Port Port 3".
        prefix = "" if str(port_text).lower().startswith("port") else "Port "
        lines.append(prefix + _esc(port_text))
    if d.get("protocols"):
        lines.append(_esc(", ".join(d["protocols"])))
    if issues:  # what's wrong with it, in its colour
        lines.append("")
        lines.append(issue_lines(issues))
    return "<br>".join(lines)


def _esc(text):
    """Text made safe to put in a rich-text tooltip (no stray tags)."""
    return (str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


class HubItem(QGraphicsItem):
    """A switch node: header plus the panel its device rows sit on."""

    def __init__(self, hub, colors, issues):
        """Make the node for one switch, router, access point or "Network" catch-all, with its
        title, its subtitle (address and device count) and its hover text."""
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
                data.get("role") or "Network device", data.get("ip"),
                "%d devices" % len(hub.devices) if hub.devices else "") if x)
        else:
            used = len({p for _, p in hub.devices if p})
            self.subtitle = "%s  ·  %d devices" % (data.get("ip", ""), len(hub.devices))
            if not hub.devices and used == 0:
                self.subtitle = data.get("ip", "")
        self.gm = bool(data.get("gptp_grandmaster"))
        self.setToolTip(self._tooltip(data))
        self.setAcceptHoverEvents(True)

    def _tooltip(self, data):
        """The node's hover text: what it is, its address and description, what its marks
        mean, and what you can do with it."""
        hub = self.hub
        lines = ["<b>%s</b>" % _esc(self.title)]
        if hub.cloud:
            lines.append("Devices whose switch port isn't known (no managed switch reported "
                         "them)")
        elif hub.gear is not None:
            lines.append(_esc(data.get("role") or "Network device"))
        else:
            lines.append("Switch")
        if data.get("ip") and not hub.cloud:
            lines.append(_esc(data["ip"]))
        if data.get("descr"):
            lines.append(_esc(data["descr"]))
        if self.gm:
            lines.append("★ gPTP grandmaster: the clock every Milan / AVB device follows")
        if hub.devices:
            lines.append("%d device%s listed under it, by the port each is plugged into"
                         % (len(hub.devices), "" if len(hub.devices) == 1 else "s"))
        if hub.gear is not None:
            lines.append("<small>Click its title bar to select it; drag a device onto it to "
                         "put the device under it; right-click for more.</small>")
        elif not hub.cloud:
            lines.append("<small>Click its title bar to select it; right-click for its ports "
                         "and VLANs and network tools.</small>")
        return "<br>".join(lines)

    def boundingRect(self):
        """The node's outline, plus room for its selection border."""
        return self.rect.adjusted(-2, -2, 2, 2)

    def _gear_color(self):
        """The colour key of this node's kind: a router, access point or switch (managed or
        not); None for the "Network" catch-all."""
        if self.hub.cloud:
            return None
        if self.hub.gear is not None:
            return theme.gear_color_key(self.hub.data.get("role"))
        return "switch"

    def paint(self, p, option, widget=None):
        """Draw the node: its panel, its coloured title bar, and its name and subtitle (or,
        zoomed out, just its name as big as fits)."""
        c = self.c
        # How many screen pixels one map pixel takes: below ZOOMED_OUT text can't be read.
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
        if kind:  # routers, switches and access points: the whole bar in their colour
            fill, ink = theme.bar_colors(kind, c)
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
        if self.gm:
            f = QFont()
            f.setPixelSize(13)
            f.setBold(True)
            p.setFont(f)
            # The grandmaster's gold star, unless the bar's colour drowns it.
            p.setPen(c["leader"] if theme.contrast(c["leader"], fill) >= 2 else ink)
            p.drawText(QRectF(hr.right() - 26, hr.y() + 4, 18, 18), Qt.AlignCenter, "★")
            width -= 18
        # Two lines, spaced by the fonts' real heights (fonts differ between systems) and
        # centred in the header.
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
        p.setPen(ink if kind else c["muted"])  # on a coloured bar, full strength
        sub = QFontMetrics(f2).elidedText(self.subtitle, Qt.ElideRight, int(width))
        p.drawText(QRectF(x, top + h1, width, h2), Qt.AlignLeft | Qt.AlignVCenter, sub)

    def _paint_overview_title(self, p, hr, lod, ink):
        """Zoomed out: the switch's name, as big as fits, so the overview stays readable."""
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


# A VLAN whose name says it's a control / management network (a device on one gets a CTL tag).
CONTROL_VLAN = re.compile(r"control|ctrl|\bctl\b|mgmt|manage", re.I)


def rate_text(down, up):
    """"↓12 ↑3.4 Mb/s": a port's traffic in and out, in one unit."""
    top = max(down, up)
    # One unit for both numbers, picked by the bigger of the two.
    unit, div = ("Gb/s", 1e9) if top >= 1e9 else ("Mb/s", 1e6) if top >= 1e6 else \
        ("kb/s", 1e3)

    def number(v):
        """One rate in the chosen unit: whole numbers from 10 up, one decimal below."""
        x = v / div
        return "0" if x < 0.05 else "%.0f" % x if x >= 10 else "%.1f" % x
    return "↓%s ↑%s %s" % (number(down), number(up), unit)


NAME_MIN = 60  # a name keeps at least this much of the row (px), whatever else it shows
MIN_NUMBER = 40  # an overlay number with less room than this waits for hover


def cable_text(port):
    """(text, fault?) for a port's cable test: ("49 m", False), ("short at 23 m", True).
    None when the switch hasn't tested that port's cable."""
    cable = (port or {}).get("cable") or {}
    status = cable.get("status")
    if not status:
        return None
    if cable.get("min_m") is not None and status == "normal":
        low, high = cable["min_m"], cable.get("max_m") or cable["min_m"]
        return ("%d m" % round((low + high) / 2), False)
    if cable.get("fault_m") is not None:
        return ("%s at %d m" % (status, cable["fault_m"]), True)
    return (status, status != "normal")


class RowItem(QGraphicsItem):
    """One device in a switch node's list."""

    def __init__(self, device, rect, port_key, attachment, colors, severity, issues=()):
        """Make the row for a device plugged into `port_key` of its node; `severity` is its
        worst problem ("error", "warning" or None), and `issues` all of them, for the hover."""
        super().__init__()
        self.device = device
        self.c = colors
        self.rect = QRectF(rect.x, rect.y, rect.w, rect.h)
        self.state = None  # None | "selected" | "related"
        self.hover = False
        self.severity = severity
        self.attachment = attachment
        self.traffic = None  # (down, up) bit/s, from the device's side (Map Overlays)
        self.ping = None  # ("0.4 ms", None / "warning" / "error"): Map Overlays → Ping Times
        self.control = False  # on a control / management VLAN (its CTL tag)
        self.cable = None  # cable_text(...), when Cable Lengths is on
        self.setZValue(3)
        port = ""
        if attachment:
            port = attachment.get("port") or str(port_key or "")
        self.port_text = port
        self.show_port = False  # Map Overlays → Switch Ports (it's on hover either way)
        tip_port = port
        if attachment and attachment.get("speed"):
            tip_port += " · " + L.speed_text(attachment["speed"])
        if attachment and attachment.get("in_errors"):
            tip_port += " · %d input errors" % attachment["in_errors"]
        self.base_tip = device_tooltip(device, tip_port, issues)
        self.setToolTip(self.full_tip())
        if severity in ("error", "warning"):  # its light flashes, with every other
            Blinker.shared().tick.connect(self._blink)
        self.setAcceptHoverEvents(True)
        self.setCursor(Qt.PointingHandCursor)

    def full_tip(self, extra=()):
        """The row's whole hover text: the device's details, any overlay numbers (`extra`),
        then a small key to the marks this row shows."""
        lines = [self.base_tip] + list(extra)
        key = self._key()
        if key:
            lines.append("<small>" + "<br>".join(key) + "</small>")
        if self.device["kind"] == "network":
            lines.append("<small>Click to select it; right-click for more.</small>")
        else:
            lines.append("<small>Click to select it; drag it onto a router, access point or "
                         "unmanaged switch to put it there; right-click for more.</small>")
        return "<br>".join(lines)

    def _key(self):
        """What each mark on this row means, for its tooltip: only the marks it shows."""
        d, out = self.device, []
        if self.severity == "error":
            out.append("Flashing red row: an error, the kind that stops audio")
        elif self.severity == "warning":
            out.append("Flashing amber light: a warning (audio still flows)")
        if (d.get("clock") or {}).get("role") == "leader":
            out.append("★ Clock leader: the device the others keep time by")
        u = d.get("unica")
        if u:
            out.append("○ Amplifier power: " + (
                "amber, in standby" if u.get("standby") is True else
                "green, on" if u.get("standby") is False else "grey, not known"))
        meaning = {"NEW": "a virtual device you added; it isn't on the network yet",
                   "D": "Dante", "M": "Milan", "AVB": "AVB (not Milan)",
                   "CTL": "on a control / management VLAN"}
        for tag, _ in self.tags():
            if tag in meaning:
                out.append("%s: %s" % (tag, meaning[tag]))
        a = self.attachment or {}
        if a.get("in_errors"):
            out.append("Port in red: the switch counts input errors there (a bad cable or "
                       "connector?)")
        elif a.get("speed") and a["speed"] < GIGABIT:
            out.append("Port in amber: linked slower than a gigabit")
        if self.cable and self.cable[1]:
            out.append("Cable in red: the switch's cable test found a fault")
        return out

    def needed_width(self):
        """The width this row needs to show everything with its whole name (for Settings >
        Map > Card width: Fit everything). Traffic is counted at its widest, so the cards
        don't change size as the numbers do."""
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
        width = 16 + fm.horizontalAdvance(d["name"]) + 6 + 8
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
        width += sum(tfm.horizontalAdvance(t) + 10 for t, _ in self.tags()) + 2
        return width

    def tags(self):
        """The little tags left of the port: NEW (a virtual device), D (Dante), M or AVB
        (Milan / AVB), CTL (on a control network), or the network gear's kind."""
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
        if self.control:
            out.append(("CTL", c["muted"]))
        return out

    def _blink(self, _on):
        """Redraw on each beat of the shared flasher, so its light (or row) flashes."""
        try:
            self.update()  # the whole row flashes, not just its light
        except RuntimeError:  # removed with the last map
            pass

    def _flash(self):
        """An error (it stops audio: fix it now) flashes the whole row; a warning (it won't)
        leaves the row still and flashes only its light."""
        tint = QColor(self.c[self.severity])
        if self.severity != "error":
            tint.setAlpha(0)
        else:
            tint.setAlpha(110 if Blinker.shared().on else 20)
        return tint

    def _light(self):
        """The light: a warning's flashes (full, then dimmed); an error's stays lit, its whole
        row flashing instead."""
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
        (zoomed out: just a bar for the name and its status light)."""
        c = self.c
        d = self.device
        r = self.rect
        lod = option.levelOfDetailFromTransform(p.worldTransform())
        if self.severity in ("error", "warning") and self.state != "selected":
            p.fillRect(r.adjusted(1, 0, -1, 0), self._flash())  # the whole row flashes
        if self.state == "selected":
            p.fillRect(r.adjusted(1, 0, -1, 0), c["row_selected"])
        elif self.state == "related":
            p.fillRect(r.adjusted(1, 0, -1, 0), c["row_related"])
        elif self.hover:
            p.fillRect(r.adjusted(1, 0, -1, 0), c["row_hover"])
        # Kind stripe.
        p.fillRect(QRectF(r.x() + 6, r.y() + 5, 3, r.height() - 10), c.get(d["kind"], c["dante"]))
        if lod < ZOOMED_OUT:
            # Too small to read: a bar for the name, and the status dot, which still shows.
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
        # Everything is drawn; a long name is shortened to the room left (Settings > Map >
        # Card width: Fit everything makes the cards wide enough for all of it).
        small = QFont(f)
        small.setPixelSize(10)
        tags = self.tags()
        tag_font = QFont(f)
        tag_font.setPixelSize(9)
        tag_font.setBold(True)
        show_cable = bool(self.cable)
        sfm, tfm = QFontMetrics(small), QFontMetrics(tag_font)
        # The overlay numbers (traffic, ping time) get what's left once the port, marks, tags
        # and a few letters of the name have their room, shortened if they must be: a name
        # never disappears and nothing spills out of the card (all of it is on hover).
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
        fixed += sum(tfm.horizontalAdvance(t) + 10 for t, _ in tags)
        budget = r.width() - fixed - min(fm.horizontalAdvance(d["name"]), NAME_MIN)
        numbers = []  # (text, colour), port side first
        if self.traffic:
            numbers.append((rate_text(*self.traffic), c["faint"]))
        if self.ping:
            numbers.append((self.ping[0], c[self.ping[1]] if self.ping[1] else c["faint"]))
        # Right side: cable and port (each if shown), then badges to their left.
        right = r.right() - 8
        if show_cable:  # its cable, rightmost: "Port 3 · 49 m", or just "49 m"
            cable, fault = self.cable
            cw = sfm.horizontalAdvance(cable)
            p.setFont(small)
            p.setPen(c["error"] if fault else c["muted"])
            p.drawText(QRectF(right - cw, r.y(), cw, r.height()), Qt.AlignVCenter, cable)
            p.setFont(f)
            right -= cw + 5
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
        # Its traffic ("↓12 ↑3.4 Mb/s") and ping time ("0.4 ms", "no reply" in red), quiet,
        # left of the port.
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
        p.setRenderHint(QPainter.Antialiasing)
        if self.severity in ("error", "warning"):
            p.setBrush(self._light())
            p.setPen(Qt.NoPen)
            theme.draw_mark(p, QPointF(right - 4, r.center().y()), 4, self.c[self.severity])
            right -= 12
        u = d.get("unica")
        if u:
            color = c["warning"] if u.get("standby") is True else c["ok"] \
                if u.get("standby") is False else c["faint"]
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(color, 1.6))
            p.drawEllipse(QPointF(right - 4, r.center().y()), 3.5, 3.5)
            right -= 12
        clock = d.get("clock")
        if clock and clock.get("role") == "leader":
            p.setPen(c["leader"])
            p.drawText(QRectF(right - 12, r.y(), 12, r.height()), Qt.AlignCenter, "★")
            right -= 14
        f2 = tag_font
        for tag, color in reversed(tags):  # drawn right to left
            p.setFont(f2)
            w = QFontMetrics(f2).horizontalAdvance(tag) + 6
            box = QRectF(right - w, r.center().y() - 7, w, 14)
            p.setPen(QPen(color, 1))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(box, 3, 3)
            p.setPen(color)
            p.drawText(box, Qt.AlignCenter, tag)
            p.setFont(f)
            right -= w + 4
        right -= 2
        # Name.
        left = r.x() + 16
        p.setPen(c["text"])  # every name readable; the grey stripe marks the non-audio ones
        name = fm.elidedText(d["name"], Qt.ElideRight, int(right - left - 4))
        p.drawText(QRectF(left, r.y(), right - left, r.height()), Qt.AlignVCenter, name)


class LabelItem(QGraphicsSimpleTextItem):
    """A link label: hidden when zoomed out, where it would only be a smudge."""

    def paint(self, p, option, widget=None):
        """Draw the label's text, unless the map is zoomed out too far to read it."""
        if option.levelOfDetailFromTransform(p.worldTransform()) >= ZOOMED_OUT:
            super().paint(p, option, widget)


class MapScene(QGraphicsScene):
    """Everything on the map: the link lines, a node for each switch, a row for each device
    and the link labels, plus the overlays and highlights drawn over them."""

    # Routers and access points are nodes of their own (the Internet hangs under the router);
    # the original map style draws them as device cards.
    gear_nodes = True

    def __init__(self):
        """An empty map."""
        super().__init__()
        self.rows = {}
        self.hubs = {}
        self.layout = None

    def show_model(self, model, colors, show_other=True, show_labels=True,
                   aspect=L.TARGET_ASPECT):
        """Draw a whole map afresh: lay it out for a window of shape `aspect` and add its
        lines, nodes, device rows and (with `show_labels`) link labels."""
        self.clear()
        self.rows, self.hubs = {}, {}
        self.colors = colors
        self.setBackgroundBrush(QBrush(colors["map_bg"]))
        if not model:
            self.layout = None
            return
        self.layout = lay = L.build(model, show_other=show_other, aspect=aspect)
        self.links = {}  # child hub id -> its link's lines and label (for Map Overlays)
        self.ports = {(sw["id"], str(key)): port for sw in model.get("switches", [])
                      for key, port in (sw.get("ports") or {}).items()}  # (cable tests)
        vlan_names = {(sw["id"], str(vid)): v.get("name") or ""
                      for sw in model.get("switches", [])
                      for vid, v in (sw.get("vlans") or {}).items()}
        # Each device's problems, and the worst of them (an error beats a warning).
        severity, issues = {}, {}
        for issue in model["issues"]:
            if issue.get("device"):
                issues.setdefault(issue["device"], []).append(issue)
            if issue.get("device") and issue["severity"] in ("error", "warning"):
                if severity.get(issue["device"]) != "error":
                    severity[issue["device"]] = issue["severity"]
        # Lines first (under everything), then nodes, rows, labels.
        for line in lay.lines:
            path = QPainterPath()
            pts = line["points"]
            path.moveTo(*pts[0])
            for x, y in pts[1:]:
                path.lineTo(x, y)
            color, width = colors["line"], 1.5
            if line["kind"] == "link":
                link = line.get("link") or {}
                color, width = colors["link"], 2.2
                if link.get("speed") and link["speed"] < GIGABIT:
                    color = colors["warning"]
            item = self.addPath(path, QPen(color, width, Qt.SolidLine, Qt.FlatCap, Qt.MiterJoin))
            item.setZValue(0)
            if line["kind"] == "link" and line.get("link"):
                entry = self.links.setdefault(line.get("child"), {
                    "paths": [], "label": None, "line": line, "color": color, "width": width})
                entry["paths"].append(item)
        for hub in lay.hubs:
            item = HubItem(hub, colors, model["issues"])
            self.addItem(item)
            self.hubs[hub.id] = item
            for d, port in hub.devices:
                attachment = next((a for a in d["attachments"] if a["switch"] == hub.id), None)
                row = RowItem(d, lay.rows[d["id"]], port, attachment, colors,
                              severity.get(d["id"]), issues.get(d["id"], ()))
                vlan = (attachment or {}).get("vlan")
                row.control = bool(vlan) and bool(CONTROL_VLAN.search(
                    vlan_names.get((hub.id, str(vlan)), "")))
                if row.control:  # its CTL tag, explained in its hover text
                    row.setToolTip(row.full_tip())
                self.addItem(row)
                self.rows[d["id"]] = row
        if show_labels:
            f = QFont()
            f.setPixelSize(11)
            fm = QFontMetrics(f)
            for label in lay.labels:
                text = fm.elidedText(label["text"], Qt.ElideRight, int(label["max_width"]))
                item = LabelItem(text)
                item.setFont(f)
                self.addItem(item)
                item.setBrush(colors["label"])
                item.setPos(label["x"], label["y"] - fm.ascent())
                item.setZValue(1)
                if label.get("kind") == "link" and label.get("child") in self.links:
                    self.links[label["child"]].update(label=item, text=label["text"],
                                                      max_width=label["max_width"])
        # Hover text on each switch link, on its line and on its label alike.
        for item in self.links.values():
            tip = self._link_tip(item["line"])
            for path in item["paths"]:
                path.setToolTip(tip)
            if item["label"] is not None:
                item["label"].setToolTip(tip)
        b = lay.bounds
        self.setSceneRect(QRectF(b.x, b.y, b.w, b.h))

    def _link_tip(self, line):
        """A switch link's hover text: which two nodes and ports it joins, its speed, and
        what the line's colours mean."""
        link = line.get("link") or {}

        def name(hub_id):
            """A node's name, from its id."""
            hub = self.hubs.get(hub_id)
            return hub.title if hub is not None else str(hub_id or "?")
        lines = ["<b>Link: %s ↔ %s</b>" % (_esc(name(line.get("parent"))),
                                           _esc(name(line.get("child"))))]
        for end in (link.get("a"), link.get("b")):
            if end and end.get("port"):
                lines.append("%s port %s" % (_esc(name(end.get("switch"))), _esc(end["port"])))
        if link.get("speed"):
            slow = link["speed"] < GIGABIT
            lines.append("Speed: %s%s" % (L.speed_text(link["speed"]),
                                          " (slower than a gigabit: the line is amber)"
                                          if slow else ""))
        lines.append("<small>With View → Map Overlays → Link Load Colours on, the line turns "
                     "amber when the link is half used and red at 80%. Traffic (Up / Down) "
                     "adds ↓ towards the lower node and ↑ back up to the label.</small>")
        return "<br>".join(lines)

    def set_overlays(self, rates, traffic=True, load=True, cable=False, pings=None,
                     ports=False):
        """Map Overlays, on the map as drawn (nothing laid out again): each device's traffic,
        cable and ping time, and each switch link's traffic (in its label) and load (its
        colour). `rates`: {switch id: {port: [in bit/s, out bit/s]}}, as the switches count
        them; `pings`: {device id: (text, level)}, or None with Ping Times off."""
        for row in self.rows.values():
            row.show_port = ports
            a = row.attachment or {}
            r = (rates.get(a.get("switch")) or {}).get(str(a.get("if")))
            row.traffic = (r[1], r[0]) if traffic and r else None  # out of the switch: down
            port = getattr(self, "ports", {}).get((a.get("switch"), str(a.get("if"))))
            row.cable = cable_text(port) if cable and port else None
            row.ping = (pings or {}).get(row.device["id"])
            extra = []  # all of it on hover, whatever fits on the row
            if row.traffic:
                extra.append("Traffic: %s" % rate_text(*row.traffic))
            if row.ping:
                extra.append("Ping: %s" % row.ping[0])
            if row.cable:
                extra.append("Cable: %s" % row.cable[0])
            row.setToolTip(row.full_tip(extra))  # (its key says if it's on a control network)
            row.update()
        colors = getattr(self, "colors", None)
        for child, item in getattr(self, "links", {}).items():
            line = item["line"]
            link = line["link"]
            parent = line.get("parent")
            end = next((e for e in (link.get("a"), link.get("b"))
                        if e and e.get("switch") == parent), None)
            r = (rates.get(parent) or {}).get(str(end.get("if"))) if end else None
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
                text = item.get("text", "")
                if traffic and r:  # out of the upper switch: down, towards this one
                    text += "  ·  " + rate_text(r[1], r[0])
                f = item["label"].font()
                item["label"].setText(QFontMetrics(f).elidedText(
                    text, Qt.ElideRight, int(item.get("max_width") or 400)))

    def highlight(self, device_id=None, related=(), hub_id=None, hubs=()):
        """Mark a device (or switch) as selected and others as related; `hubs`: more switches
        to mark (a traced path's)."""
        for i, row in self.rows.items():
            state = "selected" if i == device_id else "related" if i in related else None
            if row.state != state:
                row.state = state
                row.update()
        for i, hub in self.hubs.items():
            sel = i == hub_id or i in hubs
            if hub.selected != sel:
                hub.selected = sel
                hub.update()

    def show_path(self, hops):
        """Network Tools → Trace Path: its two devices and its switches marked, and the
        cables between those switches in the accent colour. Returns the switch links lit."""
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
    """The map's window: shows the MapScene, zooms and pans it, keeps it fitted until you move
    it, and turns clicks, drags and right-clicks into signals."""
    reshaped = Signal()  # the window's shape changed enough to lay the map out again
    deviceClicked = Signal(str)
    deviceMenu = Signal(str, QPoint)  # right-click on a device: its id, where (on screen)
    hubMenu = Signal(str, QPoint)  # ... on a switch
    backgroundMenu = Signal(QPoint)  # ... on the map's background
    deviceDropped = Signal(str, str)  # a device dragged onto a node: device id, node id
    hubClicked = Signal(str)
    backgroundClicked = Signal()

    def __init__(self):
        """An empty map with its zoom buttons, fitted to the window until you move it."""
        self.map = MapScene()
        super().__init__(self.map)
        self.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
        self.setDragMode(QGraphicsView.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.NoAnchor)  # zoom_at() keeps the point
        self.setResizeAnchor(QGraphicsView.AnchorViewCenter)
        self.setViewportUpdateMode(QGraphicsView.SmartViewportUpdate)
        self.setFrameShape(QGraphicsView.NoFrame)
        # No scroll bars: drag, scroll or use the arrow keys to move around (and they'd sit
        # under the zoom buttons).
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._press = None
        self.overlay = None  # a widget kept at the top right, under the zoom buttons (find)
        self.overlay_left = None  # one kept at the top left (the network switch)
        self.buttons = QFrame(self)
        self.buttons.setObjectName("zoomButtons")
        self.buttons.setObjectName("zoom")  # (the name the style sheet knows)
        row = QHBoxLayout(self.buttons)
        row.setContentsMargins(4, 4, 4, 4)
        row.setSpacing(2)
        self.zoom_buttons = {}  # icon name -> button (the window draws the icons in its theme)
        for icon, tip, slot in (("minus", "Zoom Out (Ctrl/⌘ + scroll, or pinch)",
                                 lambda: self.zoom(0.8)),
                                ("plus", "Zoom In (Ctrl/⌘ + scroll, or pinch)",
                                 lambda: self.zoom(1.25)),
                                ("fit", "Zoom to Fit: the whole network (Ctrl/⌘+0)", self.fit)):
            button = QToolButton(self.buttons)
            button.setToolTip(tip)
            button.setAccessibleName(tip.split(" (")[0].split(":")[0])
            button.setAutoRaise(True)
            button.setFocusPolicy(Qt.NoFocus)
            button.setFixedSize(30, 26)
            button.setIconSize(QSize(18, 18))
            button.clicked.connect(slot)
            row.addWidget(button)
            self.zoom_buttons[icon] = button
        # Until you zoom or move the map yourself, it's kept fitted to the window: scaled to
        # whatever size shows all of it, again whenever the window or the map changes.
        self.auto_fit = True
        self.laid_out_for = None  # the window shape (aspect) the map was laid out for
        self._reshape = QTimer(self)
        self._reshape.setSingleShot(True)
        self._reshape.setInterval(150)
        self._reshape.timeout.connect(self._check_shape)

    def wheelEvent(self, event):
        """Scroll to move around the map; with Ctrl / Cmd held, zoom around the pointer."""
        # Scrolling (mouse wheel, or two fingers on a trackpad) moves around the map; with
        # Ctrl (Windows) or Cmd (Mac) held it zooms, around the pointer. (Qt reports Cmd as
        # Control on a Mac.) Windows trackpads send a pinch as Ctrl + scroll.
        if event.modifiers() & (Qt.ControlModifier | Qt.MetaModifier):
            delta = event.angleDelta().y() or event.angleDelta().x()
            self.zoom_at(1.0015 ** delta, event.position())
            return
        if self.can_pan():
            self.auto_fit = False
        super().wheelEvent(event)

    def viewportEvent(self, event):
        """Zoom on a Mac trackpad pinch; everything else as usual."""
        # A pinch on a Mac trackpad.
        if event.type() == QEvent.NativeGesture and \
                event.gestureType() == Qt.ZoomNativeGesture:
            self.zoom_at(1 + event.value(), event.position())
            return True
        return super().viewportEvent(event)

    def make_room(self):
        """Let the map move anywhere in the window, at any zoom, by giving it a window's worth
        of room on every side: so zooming keeps the point under the pointer where it is, even
        while the map is smaller than the window."""
        scale = self.transform().m11() or 1
        view = self.viewport().rect()
        margin = max(view.width(), view.height()) / scale
        self.setSceneRect(self.map.sceneRect().adjusted(-margin, -margin, margin, margin))

    def can_pan(self):
        """True when the map is bigger than the window, so there's somewhere to move to."""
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
        """Scale the map to the window: all of it, as big as fits (a small map grows, up to
        MAX_FIT; a big one shrinks to its overview). Stays fitted until you zoom or pan."""
        self.auto_fit = True
        if self.map.layout is None or not self.map.layout.hubs:
            return
        rect = self.map.sceneRect()  # the map itself (the view's rect has room round it)
        view = self.viewport().rect()
        if rect.width() <= 0 or rect.height() <= 0 or view.width() < 50 or view.height() < 50:
            return
        scale = min((view.width() - 2 * FIT_MARGIN) / rect.width(),
                    (view.height() - 2 * FIT_MARGIN) / rect.height(), MAX_FIT)
        self.resetTransform()
        self.scale(scale, scale)
        self.make_room()
        self.centerOn(rect.center())

    def show_start(self):
        """The first view of a map: all of it, fitted to the window."""
        self.fit()

    def aspect(self):
        """The window's shape (width : height), for laying the map out to fill it."""
        view = self.viewport().rect()
        if view.width() < 50 or view.height() < 50:
            return L.TARGET_ASPECT
        return min(max(view.width() / view.height(), 0.4), 4.0)

    def resizeEvent(self, event):
        """Keep the buttons in their corners and, while fitted, the map fitted to the window."""
        super().resizeEvent(event)
        self._place_overlays()
        if self.auto_fit:
            self.fit()
            self._reshape.start()  # once the resizing stops, see if the map wants a new shape

    def set_overlay(self, widget):
        """Keep `widget` (the find box) at the top right, under the zoom buttons."""
        self.overlay = widget
        self._place_overlays()

    def set_overlay_left(self, widget):
        """Keep `widget` (the network switch) at the top left."""
        self.overlay_left = widget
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
        """Once resizing stops: ask for a new layout if the window's shape is now quite
        different from the one the map was laid out for."""
        if self.auto_fit and self.laid_out_for and \
                abs(math.log(self.aspect() / self.laid_out_for)) > 0.15:
            self.reshaped.emit()

    def center_on(self, device_id):
        """Scroll the map to a device or switch, zooming in to a readable size if it's too
        small."""
        row = self.map.rows.get(device_id) or self.map.hubs.get(device_id)
        if row:
            self.auto_fit = False
            if self.transform().m11() < 0.6:  # too small to read: zoom in to readable
                self.resetTransform()
                self.scale(0.9, 0.9)
                self.make_room()
            self.centerOn(row.rect.center())

    def pulse(self, device_id):
        """Point something out: a ring round it that flashes three times (Show on Map)."""
        row = self.map.rows.get(device_id) or self.map.hubs.get(device_id)
        if not row:
            return
        ring = self.map.addRect(row.rect.adjusted(-4, -3, 4, 3),
                                QPen(self.map.colors["accent"], 3), QBrush(Qt.NoBrush))
        ring.setZValue(20)
        steps = iter(range(6))

        def step():
            """One beat of the ring: shown, hidden, ... then removed."""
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
        """Right-click: ask for the menu of the device, switch or background under the pointer."""
        scene_pos = self.mapToScene(event.pos())
        for item in self.map.items(scene_pos):
            if isinstance(item, RowItem):
                self.deviceMenu.emit(item.device["id"], event.globalPos())
                return
            if isinstance(item, HubItem):
                self.hubMenu.emit(item.hub.id, event.globalPos())
                return
        self.backgroundMenu.emit(event.globalPos())

    def mousePressEvent(self, event):
        """Remember where the press was; on a device, get ready to drag it."""
        self._press = event.position()
        # Pressing on a device starts dragging it (to put it under a switch), not the map.
        self._dragging = None
        if event.button() == Qt.LeftButton:
            for item in self.map.items(self.mapToScene(event.position().toPoint())):
                if isinstance(item, RowItem):
                    self._dragging = item
                    self.setDragMode(QGraphicsView.NoDrag)
                    break
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        """While dragging a device, highlight the node it would drop onto."""
        drag = getattr(self, "_dragging", None)
        if drag is not None and self._press is not None and \
                (event.position() - self._press).manhattanLength() > 6:
            self.viewport().setCursor(Qt.ClosedHandCursor)
            target = self._hub_at(event.position())
            self.map.highlight(device_id=drag.device["id"],
                               hub_id=target.hub.id if target is not None else None)
        super().mouseMoveEvent(event)

    def _hub_at(self, pos):
        """The node under `pos` (in the window), or None."""
        for item in self.map.items(self.mapToScene(pos.toPoint())):
            if isinstance(item, HubItem):
                return item
        return None

    def mouseReleaseEvent(self, event):
        """Finish a click or drag: drop a dragged device on a node, or select what was clicked
        (a device, a node's title bar, or nothing)."""
        drag = getattr(self, "_dragging", None)
        self._dragging = None
        self.setDragMode(QGraphicsView.ScrollHandDrag)
        self.viewport().unsetCursor()
        if drag is not None and self._press is not None and \
                (event.position() - self._press).manhattanLength() > 6:
            target = self._hub_at(event.position())
            self._press = None
            super().mouseReleaseEvent(event)
            if target is not None and target.hub.id != drag.device["id"]:
                self.deviceDropped.emit(drag.device["id"], target.hub.id)
            else:
                self.deviceClicked.emit(drag.device["id"])  # dropped nowhere: just select it
            return
        super().mouseReleaseEvent(event)
        if self._press is not None and (event.position() - self._press).manhattanLength() > 4:
            self.auto_fit = False  # dragged the map somewhere: leave it there
        if self._press is None or (event.position() - self._press).manhattanLength() > 4:
            return
        self._press = None
        scene_pos = self.mapToScene(event.position().toPoint())
        for item in self.map.items(scene_pos):
            if isinstance(item, RowItem):
                self.deviceClicked.emit(item.device["id"])
                return
            if isinstance(item, HubItem) and item.rect.contains(scene_pos) and \
                    scene_pos.y() < item.rect.y() + L.HEAD_H:
                self.hubClicked.emit(item.hub.id)
                return
        self.backgroundClicked.emit()
