"""The original map style, drawn with Qt: switch faceplates with their port squares, a card for
each device joined to its port by a cable coloured by speed, cables from port to port between
switches, and audio flows as arrows. Positions come from classic.py."""

import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (QBrush, QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen,
                           QPolygonF)
from PySide6.QtWidgets import QGraphicsPathItem

from .. import classic as C
from . import mapview as MV
from . import theme

GIGABIT = 1000
ZOOMED_OUT = 0.3  # the cards are big: keep their text down to this scale


class Label(MV.LabelItem):
    def paint(self, p, option, widget=None):
        if option.levelOfDetailFromTransform(p.worldTransform()) >= ZOOMED_OUT:
            super(MV.LabelItem, self).paint(p, option, widget)


def _path(commands):
    path = QPainterPath()
    for cmd in commands:
        if cmd[0] == "M":
            path.moveTo(cmd[1], cmd[2])
        elif cmd[0] == "L":
            path.lineTo(cmd[1], cmd[2])
        else:
            path.cubicTo(*cmd[1:])
    return path


class SwitchItem(MV.HubItem):
    """A switch faceplate: name, address, and a square for each port in use."""

    def __init__(self, hub, colors, issues, links, show_labels):
        super().__init__(hub, colors, issues)
        self.links = links
        self.show_labels = show_labels
        uplinks = set()
        for link in links:
            for end in (link["a"], link["b"]):
                if end["switch"] == hub.id and end["if"] is not None:
                    uplinks.add(str(end["if"]))
        self.uplinks = uplinks

    def paint(self, p, option, widget=None):
        c = self.c
        r = self.rect
        lod = option.levelOfDetailFromTransform(p.worldTransform())
        p.setRenderHint(QPainter.Antialiasing)
        path = QPainterPath()
        path.addRoundedRect(r, 30 if self.hub.cloud else 6, 30 if self.hub.cloud else 6)
        p.fillPath(path, c["node_head"])
        p.setPen(QPen(c["accent"] if self.selected else c["link"], 2 if self.selected else 1.2))
        p.drawPath(path)
        f = QFont()
        f.setPixelSize(13)
        f.setBold(True)
        if self.hub.cloud:
            p.setFont(f)
            p.setPen(c["text"])
            p.drawText(QRectF(r.x(), r.y() + 14, r.width(), 22), Qt.AlignCenter, "☁  " + self.title)
            f.setBold(False)
            f.setPixelSize(11)
            p.setFont(f)
            p.setPen(c["muted"])
            p.drawText(QRectF(r.x(), r.y() + 38, r.width(), 18), Qt.AlignCenter,
                       "Not seen on a managed switch port" if self.links is not None and
                       self.hub.data["name"] != "Network" else
                       "Add your switches in Settings → Scan to see ports")
            return
        if lod < ZOOMED_OUT:
            self._paint_overview_title(p, QRectF(r.x(), r.y(), r.width(), 40), lod, c["text"])
        else:
            p.setFont(f)
            p.setPen(c["leader"] if self.gm else c["text"])
            fm = QFontMetrics(f)
            title = fm.elidedText(("★ " if self.gm else "") + self.title, Qt.ElideRight,
                                  int(r.width() * 0.6))
            p.drawText(QRectF(r.x() + 12, r.y() + 8, r.width() * 0.62, 18),
                       Qt.AlignLeft | Qt.AlignVCenter, title)
            f.setBold(False)
            f.setPixelSize(11)
            p.setFont(f)
            p.setPen(c["muted"])
            p.drawText(QRectF(r.x() + r.width() * 0.5, r.y() + 8, r.width() * 0.5 - 12, 18),
                       Qt.AlignRight | Qt.AlignVCenter, self.hub.data.get("ip", ""))
        # Port squares.
        ports = self.hub.data.get("ports") or {}
        total = len(self.hub.ports) * (C.PORT_W + C.PORT_GAP) - C.PORT_GAP
        x = self.hub.cx - total / 2
        small = QFont()
        small.setPixelSize(9)
        label_ports = self.show_labels and len(self.hub.ports) <= 28 and lod >= ZOOMED_OUT
        for key in self.hub.ports:
            info = ports.get(key, {})
            box = QRectF(x, r.bottom() - 26, C.PORT_W, 13)
            if key in self.uplinks:
                fill, edge = c["info"], c["info"]
            elif key not in self.hub.used:
                fill = c["faint"] if info.get("up") is False else c["map_bg"]
                edge = c["faint"]
            elif info.get("speed") and info["speed"] < GIGABIT:
                fill, edge = c["warning"], c["warning"]
            else:
                fill, edge = c["ok"], c["ok"]
            if info.get("in_errors") and key in self.hub.used:
                fill, edge = c["error"], c["error"]
            p.setPen(QPen(edge, 1))
            p.setBrush(fill)
            p.drawRoundedRect(box, 2, 2)
            if label_ports:
                p.setFont(small)
                p.setPen(c["muted"])
                p.drawText(QRectF(x - 4, r.bottom() - 13, C.PORT_W + 8, 12), Qt.AlignCenter,
                           C.short_port(info.get("name") or key))
            x += C.PORT_W + C.PORT_GAP


class CardItem(MV.RowItem):
    """A device card: name, model, address, channels and rate; badges for clock and power."""

    def paint(self, p, option, widget=None):
        c = self.c
        d = self.device
        r = self.rect
        lod = option.levelOfDetailFromTransform(p.worldTransform())
        p.setRenderHint(QPainter.Antialiasing)
        if d["kind"] == "group":  # a stack of cards
            for off in (6, 3):
                stack = QPainterPath()
                stack.addRoundedRect(r.translated(off, -off), 7, 7)
                p.fillPath(stack, c["node_body"])
                p.setPen(QPen(c["node_border"], 1))
                p.drawPath(stack)
        path = QPainterPath()
        path.addRoundedRect(r, 7, 7)
        fill = c["row_selected"] if self.state == "selected" else c["row_related"] \
            if self.state == "related" else c["row_hover"] if self.hover else c["node_body"]
        p.fillPath(path, fill)
        if self.severity in ("error", "warning") and self.state != "selected":
            p.fillPath(path, self._flash())  # the whole card flashes, not just its light
        p.setPen(QPen(c["accent"] if self.state == "selected" else c["node_border"],
                      2 if self.state == "selected" else 1))
        p.drawPath(path)
        stripe = QPainterPath()
        stripe.addRoundedRect(QRectF(r.x(), r.y(), 5, r.height()), 2, 2)
        p.fillPath(stripe, c.get(d["kind"], c["dante"]))
        if lod < ZOOMED_OUT:
            bar = c["faint"] if d["kind"] in ("other", "group") else c["muted"]
            p.fillRect(QRectF(r.x() + 14, r.y() + 16, r.width() * 0.6, 8), bar)
            if self.severity in ("error", "warning"):
                p.fillRect(QRectF(r.right() - 24, r.bottom() - 30, 14, 14), self._light())
            return
        x = r.x() + 14
        f = QFont()
        f.setPixelSize(12)
        f.setBold(True)
        fm = QFontMetrics(f)
        # Badges, top right.
        bx = r.right() - 10
        badges = []
        clock = d.get("clock")
        if clock and clock.get("role") == "leader":
            badges.append(("★", c["leader"]))
        elif clock:
            badges.append(("◷", c["muted"]))
        u = d.get("unica")
        if u:
            badges.append(("●", c["warning"] if u.get("standby") is True else c["ok"]
                           if u.get("standby") is False else c["faint"]))
        bf = QFont()
        bf.setPixelSize(13)
        bf.setBold(True)
        p.setFont(bf)
        for text, color in badges:
            p.setPen(color)
            p.drawText(QRectF(bx - 14, r.y() + 6, 14, 18), Qt.AlignRight | Qt.AlignVCenter, text)
            bx -= 16
        p.setFont(f)
        p.setPen(c["text"] if d["kind"] not in ("other", "group") else c["muted"])
        p.drawText(QRectF(x, r.y() + 6, bx - x - 4, 18), Qt.AlignLeft | Qt.AlignVCenter,
                   fm.elidedText(d["name"], Qt.ElideRight, int(bx - x - 4)))
        f.setBold(False)
        f.setPixelSize(11)
        fm = QFontMetrics(f)
        p.setFont(f)
        p.setPen(c["muted"])
        if d["kind"] == "group":
            line1 = "Behind one port: click to list"
        else:
            line1 = " ".join(t for t in (d.get("manufacturer"), d.get("model")) if t) or \
                d.get("host") or ("This computer" if d["kind"] == "self" else
                                  ("Milan" if (d.get("avb") or {}).get("milan") else "AVB") +
                                  " entity" if d.get("avb") else "")
        address = ", ".join(d.get("ips") or []) or ", ".join(d.get("macs") or [])
        if d.get("tx_count") is not None:
            io = ("%s out · %s in streams" if d["kind"] == "avb" else "%s×%s ch") % (
                d["tx_count"], d["rx_count"])
        else:
            io = ""
        rate = "%g kHz" % (d["sample_rate"] / 1000) if d.get("sample_rate") else ""
        width = int(r.width() - 24)
        for i, text in enumerate((line1, address, " · ".join(t for t in (io, rate) if t))):
            p.drawText(QRectF(x, r.y() + 26 + i * 16, width, 16), Qt.AlignLeft | Qt.AlignVCenter,
                       fm.elidedText(text or "", Qt.ElideRight, width))
        protocols = [t for t in d.get("protocols") or [] if t != "Unica"]
        if protocols:
            tf = QFont()
            tf.setPixelSize(10)
            tf.setBold(True)
            p.setFont(tf)
            p.setPen(c["avb"] if any(t in ("Milan", "AVB") for t in protocols) else c["dante"])
            p.drawText(QRectF(r.x(), r.bottom() - 18, r.width() - 10, 14),
                       Qt.AlignRight | Qt.AlignVCenter, " · ".join(protocols))
        if self.severity in ("error", "warning"):
            p.setPen(Qt.NoPen)
            p.setBrush(self._light())  # flashes, with every other error light
            theme.draw_mark(p, QPointF(r.right() - 12, r.bottom() - 30), 5, c[self.severity])


def draw(scene, model, colors, show_other=True, show_labels=True, show_flows=True):
    """Fill `scene` (a MapScene) with the map in the original style."""
    lay = C.build(model, show_other=show_other)
    scene.layout = lay
    severity, issues = {}, {}
    for issue in model["issues"]:
        if issue.get("device"):
            issues.setdefault(issue["device"], []).append(issue)
        if issue.get("device") and issue["severity"] in ("error", "warning"):
            if severity.get(issue["device"]) != "error":
                severity[issue["device"]] = issue["severity"]
    # Cables, under everything.
    for wire in lay.wires:
        a = wire.get("attachment") or {}
        style = Qt.SolidLine
        if wire["kind"] == "trunk":
            link = wire.get("link") or {}
            color = colors["warning"] if link.get("speed") and link["speed"] < GIGABIT \
                else colors["info"]
            width = 3
        else:
            color = colors["line"]
            if a.get("in_errors"):
                color, style = colors["error"], Qt.DashLine
            elif a.get("speed") and a["speed"] < GIGABIT:
                color = colors["warning"]
            elif a.get("speed"):
                color = colors["ok"]
            width = 1.8
            if wire["kind"] == "secondary" or wire.get("cloud"):
                style = Qt.DashLine
        item = QGraphicsPathItem(_path(wire["path"]))
        item.setPen(QPen(color, width, style, Qt.RoundCap))
        item.setZValue(0)
        scene.addItem(item)
        if wire["kind"] == "trunk" and wire.get("link"):  # Map Overlays: its traffic and load
            scene.links.setdefault(wire["child"], {"paths": [], "label": None, "line": wire,
                                                   "color": color, "width": width}
                                   )["paths"].append(item)
    for hub in lay.hubs:
        item = SwitchItem(hub, colors, model["issues"], model["links"], show_labels)
        scene.addItem(item)
        scene.hubs[hub.id] = item
        for d, port in hub.devices:
            attachment = next((a for a in d["attachments"] if a["switch"] == hub.id), None)
            card = CardItem(d, lay.rows[d["id"]], port, attachment, colors,
                            severity.get(d["id"]), issues.get(d["id"], ()))
            scene.addItem(card)
            scene.rows[d["id"]] = card
    # Labels: with Link Labels on, every one; off, only the switch-to-switch cables' (empty
    # but there for their traffic, from Map Overlays → Traffic).
    f = QFont()
    f.setPixelSize(10)
    fm = QFontMetrics(f)
    for label in lay.labels:
        trunk = label.get("kind") == "trunk" and label.get("child") in scene.links
        if not show_labels and not trunk:
            continue
        text = label["text"] if show_labels else ""
        item = Label(text)
        item.setFont(f)
        item.setBrush(colors["label"])
        w = fm.horizontalAdvance(text)
        x = label["x"] - (w / 2 if label["anchor"] == "middle" else 0)
        item.setPos(x, label["y"] - fm.ascent())
        item.setZValue(1)
        scene.addItem(item)
        if trunk:
            scene.links[label["child"]].update(label=item, text=label["text"], max_width=400,
                                               pos=item.pos(), ports=show_labels)
    if show_flows:
        _draw_flows(scene, model, lay, colors)
    b = lay.bounds
    scene.setSceneRect(QRectF(b.x, b.y, b.w, b.h))


def _draw_flows(scene, model, lay, colors):
    """Each flow an arrow from the transmitter's card to the receiver's, arcing below them;
    the more channels, the thicker."""
    flows = model["flows"]
    most = max([len(f["channels"]) for f in flows] + [1])
    f = QFont()
    f.setPixelSize(10)
    f.setBold(True)
    for idx, flow in enumerate(flows):
        a, b = lay.rows.get(flow["tx"]), lay.rows.get(flow["rx"])
        if not a or not b:
            continue
        x1, y1 = a.cx + ((idx % 5) - 2) * 7, a.bottom
        x2, y2 = b.cx + ((idx % 3) - 1) * 9, b.bottom + 2
        sag = min(260, 40 + math.hypot(x2 - x1, y2 - y1) * 0.25)
        if flow["severity"] == "error":
            color = colors["error"]
        elif flow.get("transport") in ("multicast", "avb"):
            color = colors[flow["transport"]] if flow["transport"] in colors else colors["avb"]
        else:
            color = colors["unicast"]
        color = QColor(color)  # a copy: the colours are shared
        color.setAlpha(200)
        width = 1.5 + 3.5 * math.sqrt(len(flow["channels"]) / most)
        path = QPainterPath(QPointF(x1, y1))
        path.cubicTo(x1, y1 + sag, x2, y2 + sag, x2, y2)
        item = QGraphicsPathItem(path)
        item.setPen(QPen(color, width, Qt.SolidLine, Qt.RoundCap))
        item.setZValue(0.5)
        unit = "stream" if flow.get("transport") == "avb" else "ch"
        count = len(flow["channels"])
        item.setToolTip("%s → %s: %d %s%s" % (flow["tx_name"], flow["rx_name"], count, unit,
                                              "s" if unit == "stream" and count > 1 else ""))
        scene.addItem(item)
        # Arrowhead at the receiver, pointing up into the card.
        head = QPolygonF([QPointF(x2, y2), QPointF(x2 - 6, y2 + 11), QPointF(x2 + 6, y2 + 11)])
        arrow = scene.addPolygon(head, QPen(Qt.NoPen), QBrush(color))
        arrow.setZValue(0.6)
        label = Label("%d %s" % (count, unit))
        label.setFont(f)
        label.setBrush(color)
        label.setPos((x1 + x2) / 2 - 12, (y1 + y2) / 2 + sag * 0.75 - 6)
        label.setZValue(1)
        scene.addItem(label)
