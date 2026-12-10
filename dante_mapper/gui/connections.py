"""The Connections page: which devices send to which, like Milan Manager's overview.

Talkers (devices that transmit) are listed on the left, listeners (devices that receive) on the
right, with a line for each connection between them in its status color: green when audio
flows, amber for a warning, red when it fails. Two dots on each device show whether it is on the
primary and the secondary network.

    Streams     one line per pair of devices (a Dante flow, an AVB stream connection)
    Channels    each device expanded into its channels, one line per channel. Drag a talker's
                channel onto a listener's channel to connect them; right-click a line to
                disconnect it.

Hover over a device to highlight its connections; click it to show its details, or click a line
to show the flow's details.
"""

import math

from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QMenu, QScrollArea, QStackedWidget, QVBoxLayout, QWidget

from . import theme
from .widgets import EmptyState, NewDevices, PageBar, Segmented

CARD_W = 270
HEAD_H = 46
CHANNEL_H = 22
GAP = 10
MARGIN = 24
TITLE_H = 34
MIN_MIDDLE = 220


class Card:
    """One device's card on the canvas: a talker on the left or a listener on the right, with
    its channels (or streams) listed when expanded."""
    def __init__(self, device, side, channels):
        """A card for `device` on `side` ("tx" or "rx"), placed later by the canvas."""
        self.device = device
        self.side = side  # "tx" or "rx"
        self.channels = channels
        self.rect = QRectF()

    def channel_y(self, name, opened):
        """The point where a line meets this card: the channel's row when the card is expanded,
        otherwise the middle of its heading."""
        if opened and name in self.channels:
            i = self.channels.index(name)
            return self.rect.y() + HEAD_H + i * CHANNEL_H + CHANNEL_H / 2
        return self.rect.y() + HEAD_H / 2


class ConnectionsCanvas(QWidget):
    """The canvas: talker cards, listener cards and the lines between them, with hover, click
    and drag-to-connect."""
    deviceClicked = Signal(str)
    flowClicked = Signal(int)
    routeRequested = Signal(str, str, str, str, bool)  # rx, rx channel, tx, tx channel, on
    built = Signal()  # the devices shown changed
    backgroundClicked = Signal()  # a click on an empty area

    def __init__(self):
        """An empty canvas, in the Streams view."""
        super().__init__()
        self.setMouseTracking(True)
        NewDevices.shared().beat.connect(self.update)  # (a card just found flashes)
        self.model = None
        self.channels_mode = False
        self.filter = ""
        self.colors = theme.colors(True)
        self.talkers, self.listeners = [], []
        self.lines = []  # (path, flow index, channel or None, severity, tx id, rx id)
        self.hover = None  # device id under the mouse
        self.drag = None  # (talker card, channel name) being dragged
        self.drag_to = None

    # --- data -----------------------------------------------------------------------------

    def show_model(self, model, colors=None):
        """Show a map's devices and connections, in `colors` (the theme's) if given."""
        self.model = model
        if colors:
            self.colors = colors
        self._build()

    def set_filter(self, text):
        """The search field: show only devices whose name, make, model or role match."""
        self.filter = text
        self._build()

    def set_channels_mode(self, on):
        """Switch between the Streams view (False) and the Channels view (True)."""
        self.channels_mode = on
        self._build()

    def _build(self):
        """Build the talker and listener cards from the map and the filter, then place them."""
        self.talkers, self.listeners = [], []
        if not self.model:
            self.update()
            self.built.emit()
            return
        tx_channels, rx_channels = {}, {}
        for d in self.model["devices"]:
            avb = d.get("avb") or {}
            if d.get("dante") and d.get("tx_channels"):
                tx_channels[d["id"]] = list(d["tx_channels"])
            if d.get("dante") and d.get("rx_channels"):
                rx_channels[d["id"]] = [c["name"] for c in d["rx_channels"]]
            if avb.get("talker_streams"):
                tx_channels.setdefault(d["id"], []).extend(
                    "Stream out %d" % i for i in range(avb["talker_streams"]))
            if avb.get("listener_streams"):
                rx_channels.setdefault(d["id"], []).extend(
                    "Stream in %d" % i for i in range(avb["listener_streams"]))
        for flow in self.model["flows"]:  # channels named by a flow but not listed
            for ch in flow["channels"]:
                if ch["tx"] not in tx_channels.setdefault(flow["tx"], []):
                    tx_channels[flow["tx"]].append(ch["tx"])
                if ch["rx"] not in rx_channels.setdefault(flow["rx"], []):
                    rx_channels[flow["rx"]].append(ch["rx"])
        by_id = {d["id"]: d for d in self.model["devices"]}
        words = self.filter.lower().split()

        def shown(d):
            """True if the device matches every word of the filter."""
            text = " ".join(str(x) for x in (d["name"], d.get("manufacturer"), d.get("model"),
                                             d.get("role")) if x).lower()
            return all(w in text for w in words)

        def order(ids):
            """The ids of the devices shown, always in name order: making or breaking a
            connection moves nothing."""
            return sorted((i for i in ids if i in by_id and shown(by_id[i])),
                          key=lambda i: by_id[i]["name"].lower())
        self.talkers = [Card(by_id[i], "tx", tx_channels[i]) for i in order(tx_channels)]
        self.listeners = [Card(by_id[i], "rx", rx_channels[i]) for i in order(rx_channels)]
        self._place()
        self.built.emit()

    def _card_h(self, card):
        """A card's height: its heading, plus a row per channel in the Channels view."""
        return HEAD_H + (len(card.channels) * CHANNEL_H if self.channels_mode else 0)

    def _place(self):
        """Stack the talkers on the left and the listeners on the right, at least as wide as
        the window, then work out the lines."""
        width = max(self.parent().width() if self.parent() else 0,
                    2 * CARD_W + 2 * MARGIN + MIN_MIDDLE)
        y_end = TITLE_H + MARGIN
        for cards, x in ((self.talkers, MARGIN), (self.listeners, width - MARGIN - CARD_W)):
            y = TITLE_H + MARGIN / 2
            for card in cards:
                card.rect = QRectF(x, y, CARD_W, self._card_h(card))
                y += card.rect.height() + GAP
            y_end = max(y_end, y + MARGIN)
        self.setMinimumSize(width, int(y_end))
        self.resize(width, int(y_end))
        self._lines()
        self.update()

    def _lines(self):
        """A curve for each flow (Streams) or each channel of each flow (Channels) between the
        cards shown."""
        self.lines = []
        if not self.model:  # (no map yet: the window resized before the first scan)
            return
        tx_cards = {c.device["id"]: c for c in self.talkers}
        rx_cards = {c.device["id"]: c for c in self.listeners}
        for index, flow in enumerate(self.model["flows"]):
            tx, rx = tx_cards.get(flow["tx"]), rx_cards.get(flow["rx"])
            if not tx or not rx:
                continue
            if self.channels_mode:
                for ch in flow["channels"]:
                    self.lines.append((self._curve(tx, ch["tx"], rx, ch["rx"]), index, ch,
                                       ch["severity"], flow["tx"], flow["rx"]))
            else:
                self.lines.append((self._curve(tx, None, rx, None), index, None,
                                   flow["severity"], flow["tx"], flow["rx"]))

    def _curve(self, tx, tx_channel, rx, rx_channel):
        """The curve from a talker's channel (or heading) to a listener's."""
        start = QPointF(tx.rect.right(), tx.channel_y(tx_channel, self.channels_mode))
        end = QPointF(rx.rect.left(), rx.channel_y(rx_channel, self.channels_mode))
        # An S-curve: it leaves the talker and reaches the listener horizontally, bending midway.
        bend = max(60.0, (end.x() - start.x()) / 2)
        path = QPainterPath(start)
        path.cubicTo(QPointF(start.x() + bend, start.y()), QPointF(end.x() - bend, end.y()), end)
        return path

    # --- drawing --------------------------------------------------------------------------

    def paintEvent(self, _event):
        """Draw the column titles, the lines (the hovered device's on top), the cards and any
        line being dragged."""
        c = self.colors
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            p.fillRect(self.rect(), c["map_bg"])
            title = QFont()
            title.setPixelSize(11)
            title.setBold(True)
            p.setFont(title)
            p.setPen(c["muted"])
            right_x = self.width() - MARGIN - CARD_W
            p.drawText(QRectF(MARGIN, 8, CARD_W, 20), Qt.AlignLeft | Qt.AlignVCenter,
                       "TALKERS (%d)" % len(self.talkers))
            p.drawText(QRectF(right_x, 8, CARD_W, 20), Qt.AlignLeft | Qt.AlignVCenter,
                       "LISTENERS (%d)" % len(self.listeners))
            if not self.talkers and not self.listeners:
                p.drawText(self.rect().adjusted(0, TITLE_H, 0, 0), Qt.AlignHCenter | Qt.AlignTop,
                           "No devices match the filter")
                return
            # Lines beneath the cards; the hovered device's on top (sorted last), the others faded.
            for path, _, _, severity, tx, rx in sorted(
                    self.lines, key=lambda line: self.hover in (line[4], line[5])):
                color = QColor(theme.STATUS.get({"none": "ok", "progress": "warning"}.get(
                    severity, severity), theme.STATUS["warning"]))
                if self.hover and self.hover not in (tx, rx):
                    color.setAlpha(50)
                p.setPen(QPen(color, 2.2 if self.hover in (tx, rx) else 1.6))
                p.setBrush(Qt.NoBrush)
                p.drawPath(path)
            for card in self.talkers + self.listeners:
                self._paint_card(p, card)
            if self.drag and self.drag_to:
                card, channel = self.drag
                start = QPointF(card.rect.right(), card.channel_y(channel, True))
                p.setPen(QPen(c["accent"], 2, Qt.DashLine))
                p.drawLine(start, self.drag_to)

    def _paint_card(self, p, card):
        """Draw one card: its name, make and model, its two network dots and, when expanded,
        its channels."""
        c = self.colors
        d = card.device
        hovered = self.hover == d["id"]
        path = QPainterPath()
        path.addRoundedRect(card.rect, 6, 6)
        p.fillPath(path, c["node_body"])
        if NewDevices.shared().has(d["id"]):  # just found: the card flashes
            p.fillPath(path, NewDevices.tint(c["info"]))
        p.setPen(QPen(c["accent"] if hovered else c["node_border"], 1.5 if hovered else 1))
        p.setBrush(Qt.NoBrush)
        p.drawPath(path)
        head = QRectF(card.rect.x(), card.rect.y(), card.rect.width(), HEAD_H)
        name_font = QFont()
        name_font.setPixelSize(13)
        name_font.setBold(True)
        small = QFont()
        small.setPixelSize(11)
        x = head.x() + 12
        width = head.width() - 52
        p.setFont(name_font)
        p.setPen(c["text"])
        p.drawText(QRectF(x, head.y() + 6, width, 18), Qt.AlignLeft | Qt.AlignVCenter,
                   QFontMetrics(name_font).elidedText(d["name"], Qt.ElideRight, int(width)))
        p.setFont(small)
        p.setPen(c["muted"])
        sub = " · ".join(x for x in (d.get("manufacturer"), d.get("model") or d.get("role"))
                         if x)
        p.drawText(QRectF(x, head.y() + 24, width, 16), Qt.AlignLeft | Qt.AlignVCenter,
                   QFontMetrics(small).elidedText(sub, Qt.ElideRight, int(width)))
        # Primary and secondary network: two dots, as in Milan Manager.
        networks = d.get("networks") or ["primary"]
        for i, net in enumerate(("primary", "secondary")):
            on = net in networks
            p.setPen(Qt.NoPen)
            p.setBrush(c["ok"] if on else c["faint"])
            p.drawEllipse(QPointF(head.right() - 26 + i * 12, head.center().y()), 4, 4)
        if self.channels_mode and card.channels:
            p.setPen(QPen(c["node_border"], 1))
            p.drawLine(QPointF(head.x(), head.bottom()), QPointF(head.right(), head.bottom()))
            p.setFont(small)
            for i, name in enumerate(card.channels):
                row = QRectF(head.x() + 12, head.bottom() + i * CHANNEL_H, head.width() - 24,
                             CHANNEL_H)
                if self.drag and self.drag[0] is card and self.drag[1] == name:
                    p.fillRect(row.adjusted(-12, 0, 12, 0), c["row_selected"])
                p.setPen(c["text"])
                p.drawText(row, (Qt.AlignRight if card.side == "tx" else Qt.AlignLeft) |
                           Qt.AlignVCenter, name)

    # --- mouse ----------------------------------------------------------------------------

    def _card_at(self, pos):
        """The card under `pos`, or None."""
        for card in self.talkers + self.listeners:
            if card.rect.contains(pos):
                return card
        return None

    def _channel_at(self, card, pos):
        """The channel of `card` under `pos` (Channels view only), or None."""
        if not self.channels_mode or pos.y() < card.rect.y() + HEAD_H:
            return None
        i = int((pos.y() - card.rect.y() - HEAD_H) // CHANNEL_H)  # its channel rows, from the top
        return card.channels[i] if 0 <= i < len(card.channels) else None

    def _line_at(self, pos):
        """The connection line nearest `pos`, if one is within 6 pixels, or None."""
        # Check 41 points along each curve; the closest within 6 pixels is chosen.
        best, best_d = None, 6.0
        for line in self.lines:
            path = line[0]
            for step in range(41):
                point = path.pointAtPercent(step / 40)
                dist = math.hypot(point.x() - pos.x(), point.y() - pos.y())
                if dist < best_d:
                    best, best_d = line, dist
        return best

    def mouseMoveEvent(self, event):
        """Follow a drag, highlight the hovered device's lines, and set the tooltip."""
        pos = event.position()
        if self.drag:
            self.drag_to = pos
            self.update()
            return
        card = self._card_at(pos)
        hover = card.device["id"] if card else None
        if hover != self.hover:
            self.hover = hover
            self.update()
        self.setToolTip(self._tip_at(pos, card))

    def _tip_at(self, pos, card):
        """The tooltip for the item under `pos`: a device card (or one of its channels) or a
        connection line; "" over an empty area."""
        if card:
            return self._card_tip(card, self._channel_at(card, pos))
        line = self._line_at(pos)
        if not line:
            return ""
        flow = self.model["flows"][line[1]]
        ch = line[2]
        if ch:  # in Dante Controller's style: "In 1@AMP-SUB ← L@FOH-CONSOLE" above its status
            return "%s@%s ← %s@%s\n%s" % (ch["rx"], flow["rx_name"], ch["tx"],
                                          flow["tx_name"], ch["status"])
        count = len(flow["channels"])
        return "%s ← %s\n%d channel%s" % (flow["rx_name"], flow["tx_name"], count,
                                          "" if count == 1 else "s")

    def _card_tip(self, card, channel):
        """A device card's tooltip: over a channel, "L@FOH-CONSOLE"; elsewhere, the networks
        it is on (as its two dots show)."""
        d = card.device
        if channel:
            return "%s@%s" % (channel, d["name"])
        networks = d.get("networks") or ["primary"]
        on = [n.capitalize() for n in ("primary", "secondary") if n in networks]
        return "Dots: %s network%s" % (" and ".join(on) or "No", "s" if len(on) > 1 else "")

    def leaveEvent(self, _event):
        """Stop highlighting a device when the pointer leaves."""
        if self.hover:
            self.hover = None
            self.update()

    def mousePressEvent(self, event):
        """Start dragging a talker's channel, offer to disconnect a right-clicked line, or
        select the clicked device or flow."""
        pos = event.position()
        card = self._card_at(pos)
        if event.button() == Qt.LeftButton and card and card.side == "tx":
            channel = self._channel_at(card, pos)
            if channel:
                self.drag, self.drag_to = (card, channel), pos
                return
        if event.button() == Qt.RightButton:
            line = None if card else self._line_at(pos)
            if line and line[2]:
                flow = self.model["flows"][line[1]]
                ch = line[2]
                menu = QMenu(self)
                menu.addAction("Disconnect %s %s ← %s %s" % (
                    flow["rx_name"], ch["rx"], flow["tx_name"], ch["tx"]),
                    lambda: self.routeRequested.emit(flow["rx"], ch["rx"], flow["tx"],
                                                     ch["tx"], False))
                menu.exec(event.globalPosition().toPoint())
            return
        if card:
            self.deviceClicked.emit(card.device["id"])
            return
        line = self._line_at(pos)
        if line:
            self.flowClicked.emit(line[1])
        elif event.button() == Qt.LeftButton:
            self.backgroundClicked.emit()

    def mouseReleaseEvent(self, event):
        """End a drag: if dropped on a listener's channel, request a connection between the two."""
        if not self.drag:
            return
        (tx_card, tx_channel), self.drag, self.drag_to = self.drag, None, None
        card = self._card_at(event.position())
        if card and card.side == "rx":
            rx_channel = self._channel_at(card, event.position())
            if rx_channel:
                self.routeRequested.emit(card.device["id"], rx_channel, tx_card.device["id"],
                                         tx_channel, True)
        self.update()


class ConnectionsPage(QWidget):
    """The canvas in a scroll area, below a narrow bar (Streams / Channels), or an empty state
    when there are no audio devices."""

    def __init__(self):
        """The page, in the Streams view."""
        super().__init__()
        self.canvas = ConnectionsCanvas()
        bar = PageBar()
        self.mode = Segmented((
            ("Streams", "One line for each pair of devices"),
            ("Channels", "One line for each channel; drag to connect, right-click to "
                         "disconnect")))
        self.mode.changed.connect(lambda i: self.canvas.set_channels_mode(i == 1))
        self.mode_buttons = self.mode.buttons
        bar.row.addWidget(self.mode)
        bar.row.addStretch(1)
        self.scroll = QScrollArea()
        self.scroll.setWidget(self.canvas)
        self.scroll.setWidgetResizable(False)
        self.scroll.setFrameShape(QScrollArea.NoFrame)
        self.scroll.setAlignment(Qt.AlignHCenter | Qt.AlignTop)
        self.scroll.viewport().installEventFilter(self)  # follow its width as it changes
        self.empty = EmptyState(
            "No audio devices",
            "Connections appear here after a scan.")
        self.stack = QStackedWidget()
        self.stack.addWidget(self.scroll)
        self.stack.addWidget(self.empty)
        self.canvas.built.connect(self._update)
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)
        box.addWidget(bar)
        box.addWidget(self.stack, 1)
        self._update()

    def _update(self):
        """Show the canvas, or the empty state when the map has no audio devices."""
        nothing = not self.canvas.talkers and not self.canvas.listeners and \
            not self.canvas.filter
        self.stack.setCurrentWidget(self.empty if nothing else self.scroll)

    def eventFilter(self, watched, event):
        """Place the cards again when the scroll area's width changes, so that they fill it."""
        if watched is self.scroll.viewport() and event.type() == QEvent.Resize:
            self.canvas._place()
        return super().eventFilter(watched, event)

    def sizeHint(self):
        """A comfortable starting size."""
        return QSize(900, 600)
