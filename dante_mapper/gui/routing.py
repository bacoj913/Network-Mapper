"""The Flows page: a routing grid like Dante Controller's and Milan Manager's.

Transmitters across the top, receivers down the side, each device opened into its channels (or
AVB streams). A tick where a receive channel is subscribed to a transmit channel: green when the
audio flows, amber for a warning, red when it fails. Where two devices' own rows meet, a mark
says whether anything is routed between them and how it's doing. Click a device's name to close
it to one row, or open it again. Click where a receive channel meets a transmit channel to
connect them, and again to disconnect (Dante subscriptions, AVB / Milan stream connections).
"""

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QPointF, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QAbstractItemView, QHeaderView, QStackedWidget,
                               QStyledItemDelegate, QTableView, QVBoxLayout, QWidget)

from . import theme
from .widgets import EmptyState, PageBar, Segmented

# How bad a status is, so the worst of several can be shown.
RANK = {"ok": 0, "none": 0, "progress": 1, "warning": 2, "error": 3}
MARK_ROLE = Qt.UserRole + 1  # (severity, whole device or channel) of a crosspoint, or None
DEVICE_ROLE = Qt.UserRole + 2  # True on a device's own row or column
STATUS_ROLE = Qt.UserRole + 3  # a receive channel's problem: (severity, "Unresolved"), or None


def natural(text):
    """Channel and device names in number order: 2 before 10, In 9 before In 10."""
    import re
    return re.sub(r"\d+", lambda m: m.group().zfill(8), str(text).lower())


def status_color(severity):
    """The status colour for a severity: green for fine, amber for a warning or one still
    connecting, red for an error."""
    return QColor(theme.STATUS.get({"none": "ok", "progress": "warning"}.get(severity, severity),
                                   theme.STATUS["warning"]))


class RoutingModel(QAbstractTableModel):
    """The grid's data: a row for each receiver and its channels, a column for each transmitter
    and its channels, and what's routed where."""
    def __init__(self):
        """An empty grid, showing Dante until told otherwise."""
        super().__init__()
        self.tx_devices, self.rx_devices = [], []  # [(id, name, [channel names])]
        self.links = {}  # (rx id, rx channel, tx id, tx channel) -> (status text, severity)
        self.closed_tx, self.closed_rx = set(), set()  # devices closed to one row
        self.filter = ""
        self.rows, self.cols = [], []  # [(device id, channel or None)]
        self.names = {}
        self.domain = "dante"  # or "avb"
        self.extra_tx, self.extra_rx = {}, {}  # channels flows named, kept between scans

    # --- data -------------------------------------------------------------------------

    def load(self, model):
        """A map's routing, for the domain chosen (Dante, or Milan / AVB: they can't route to
        each other without a bridge, so each has its own grid). Devices in name order and
        channels in their own order, always: a change of routing never moves a row or
        column, and a channel once shown keeps its place."""
        self.beginResetModel()
        avb_domain = self.domain == "avb"
        tx_channels, rx_channels = {}, {}
        self.names = {d["id"]: d["name"] for d in model["devices"]}
        for d in model["devices"]:
            avb = d.get("avb") or {}
            if avb_domain:
                if avb.get("talker_streams"):
                    tx_channels[d["id"]] = ["Stream out %d" % i
                                            for i in range(avb["talker_streams"])]
                if avb.get("listener_streams"):
                    rx_channels[d["id"]] = ["Stream in %d" % i
                                            for i in range(avb["listener_streams"])]
            elif d.get("dante"):
                tx_channels[d["id"]] = list(d.get("tx_channels") or [])
                rx_channels[d["id"]] = [c["name"] for c in d.get("rx_channels") or []]
        self.links = {}
        for flow in model["flows"]:
            if (flow.get("transport") == "avb") != avb_domain:
                continue
            self.names.setdefault(flow["tx"], flow["tx_name"])
            self.names.setdefault(flow["rx"], flow["rx_name"])
            for ch in flow["channels"]:
                self.links[(flow["rx"], ch["rx"], flow["tx"], ch["tx"])] = (
                    "%s ← %s %s: %s" % (ch["rx"], flow["tx_name"], ch["tx"], ch["status"]),
                    ch["severity"], ch["status"])
                self.extra_tx.setdefault(flow["tx"], set()).add(ch["tx"])
                self.extra_rx.setdefault(flow["rx"], set()).add(ch["rx"])

        def channels(own, extra, dev):
            """A device's channels for the grid, in a fixed order."""
            # Its own channels in its order, then any a subscription named that it didn't
            # list (kept from earlier scans too, so they don't come and go).
            listed = own.get(dev, [])
            more = sorted((c for c in extra.get(dev, ()) if c not in listed), key=natural)
            return listed + more

        def order(ids):
            """Device ids in name order (2 before 10)."""
            return sorted(ids, key=lambda i: natural(self.names.get(i, i)))
        tx_ids = set(tx_channels) | {i for i in self.extra_tx if i in self.names}
        rx_ids = set(rx_channels) | {i for i in self.extra_rx if i in self.names}
        self.tx_devices = [(i, self.names.get(i, i), channels(tx_channels, self.extra_tx, i))
                           for i in order(tx_ids)]
        self.rx_devices = [(i, self.names.get(i, i), channels(rx_channels, self.extra_rx, i))
                           for i in order(rx_ids)]
        self.tx_devices = [t for t in self.tx_devices if t[2]]
        self.rx_devices = [r for r in self.rx_devices if r[2]]
        self._rebuild()
        self.endResetModel()

    def set_domain(self, domain, model):
        """Switch between the Dante grid and the Milan / AVB grid, and fill it from `model`."""
        self.domain = domain
        self.extra_tx, self.extra_rx = {}, {}
        if model:
            self.load(model)

    def _rebuild(self):
        """Work out the rows and columns shown, from the devices, which are closed, and the
        filter."""
        words = self.filter.lower().split()

        def shown(name):
            """True if the name has every word of the filter."""
            return all(w in name.lower() for w in words)
        self.rows, self.cols = [], []
        for dev, name, channels in self.rx_devices:
            if shown(name):
                self.rows.append((dev, None))
                if dev not in self.closed_rx:
                    self.rows += [(dev, ch) for ch in channels]
        for dev, name, channels in self.tx_devices:
            if shown(name) or not words:
                self.cols.append((dev, None))
                if dev not in self.closed_tx:
                    self.cols += [(dev, ch) for ch in channels]

    def set_filter(self, text):
        """Show only the devices (receivers and transmitters) whose names have every word of
        `text`."""
        self.beginResetModel()
        self.filter = text
        self._rebuild()
        self.endResetModel()

    def toggle(self, orientation, section):
        """Open or close a device (a click on its name)."""
        entries, closed = (self.cols, self.closed_tx) if orientation == Qt.Horizontal else \
            (self.rows, self.closed_rx)
        if not 0 <= section < len(entries):
            return
        dev, channel = entries[section]
        if channel is not None:
            return
        self.beginResetModel()
        closed.symmetric_difference_update({dev})
        self._rebuild()
        self.endResetModel()

    def set_all(self, opened):
        """Open (or close) every device."""
        self.beginResetModel()
        self.closed_tx = set() if opened else {d for d, _, _ in self.tx_devices}
        self.closed_rx = set() if opened else {d for d, _, _ in self.rx_devices}
        self._rebuild()
        self.endResetModel()

    def is_open(self, orientation, dev):
        """True if a device is opened into its channels (not closed to one row)."""
        return dev not in (self.closed_tx if orientation == Qt.Horizontal else self.closed_rx)

    def cell(self, row, col):
        """(count of subscriptions, worst severity, tooltip lines) where row meets col."""
        rx_dev, rx_ch = self.rows[row]
        tx_dev, tx_ch = self.cols[col]
        count, worst, tips = 0, None, []
        for (r_dev, r_ch, t_dev, t_ch), (text, severity, _) in self.links.items():
            if r_dev != rx_dev or t_dev != tx_dev:
                continue
            if (rx_ch is not None and r_ch != rx_ch) or (tx_ch is not None and t_ch != tx_ch):
                continue
            count += 1
            tips.append(text)
            if worst is None or RANK.get(severity, 2) > RANK.get(worst, 0):
                worst = severity
        return count, worst, tips

    def rx_problem(self, dev, channel):
        """(worst severity, [what's wrong]) of a receiver's channel (or, channel None, of the
        whole device): only warnings and errors; (None, []) if it's fine."""
        worst, lines = None, []
        for (r_dev, r_ch, _, _), (text, severity, _) in self.links.items():
            if r_dev != dev or (channel is not None and r_ch != channel):
                continue
            if RANK.get(severity, 2) < RANK["progress"]:
                continue
            lines.append(text)
            if worst is None or RANK.get(severity, 2) > RANK.get(worst, 0):
                worst = severity
        return worst, lines

    def rx_status(self, dev, channel):
        """A receive channel's problem in a word or two, for its row: "Unresolved", say."""
        worst = None
        for (r_dev, r_ch, _, _), (_, severity, status) in self.links.items():
            if r_dev == dev and r_ch == channel and RANK.get(severity, 2) >= RANK["progress"]:
                if worst is None or RANK.get(severity, 2) > RANK.get(worst[0], 0):
                    worst = (severity, status.split(":")[0].strip())
        return worst

    # --- Qt model -----------------------------------------------------------------------

    def rowCount(self, parent=QModelIndex()):
        """One row per receiver and receive channel shown."""
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        """One column per transmitter and transmit channel shown."""
        return 0 if parent.isValid() else len(self.cols)

    def data(self, index, role=Qt.DisplayRole):
        """A crosspoint's mark, whether it's on a device's own row or column, and its hover
        text."""
        if not index.isValid():
            return None
        rx_ch, tx_ch = self.rows[index.row()][1], self.cols[index.column()][1]
        if role == MARK_ROLE:
            count, worst, _ = self.cell(index.row(), index.column())
            return (worst, rx_ch is None or tx_ch is None) if count else None
        if role == DEVICE_ROLE:
            return rx_ch is None or tx_ch is None
        if role == Qt.ToolTipRole:
            return self._cell_tip(index.row(), index.column())
        return None

    def _cell_tip(self, row, col):
        """A crosspoint's hover text: what's routed there and how it's doing, what the mark's
        colour means, and what a click does."""
        count, _, tips = self.cell(row, col)
        rx_dev, rx_ch = self.rows[row]
        tx_dev, tx_ch = self.cols[col]
        rx_name, tx_name = self.names.get(rx_dev, rx_dev), self.names.get(tx_dev, tx_dev)
        unit = "stream" if self.domain == "avb" else "channel"
        if rx_ch is not None and tx_ch is not None:  # one channel meets another
            if not count:
                return "%s %s ← %s %s\nClick to connect them." % (rx_name, rx_ch, tx_name,
                                                                  tx_ch)
            return "\n".join(tips) + "\nTick: green when the audio flows, amber for a " \
                "warning, red when it fails. Click to disconnect."
        if not count:
            return "Nothing routed from %s to %s. Click a device's name to open it into " \
                "its %ss, then click where two %ss meet to connect them." % (
                    tx_name, rx_name, unit, unit)
        head = "%s ← %s\n" % (rx_name, tx_name)
        return head + "\n".join(tips[:12]) + ("\n…" if len(tips) > 12 else "") + \
            "\nThe dot sums up every %s routed between them, in the worst one's colour. " \
            "Click for the flow's details." % unit

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        """A row or column heading: its text (a device's with ▾ open or ▸ closed), font, colour
        (a receiver with a problem in its colour), status word and hover text."""
        entries = self.cols if orientation == Qt.Horizontal else self.rows
        if not 0 <= section < len(entries):
            return None
        dev, channel = entries[section]
        opened = self.is_open(orientation, dev)
        if role == Qt.DisplayRole:
            if channel is None:
                return ("▾ " if opened else "▸ ") + self.names.get(dev, dev)
            return ("    " if orientation == Qt.Vertical else "") + channel
        if role == Qt.FontRole and channel is None:
            f = QFont()
            f.setBold(True)
            return f
        if role == DEVICE_ROLE:
            return channel is None
        if orientation == Qt.Vertical and role in (Qt.ForegroundRole, Qt.ToolTipRole,
                                                   STATUS_ROLE):
            worst, lines = self.rx_problem(dev, channel)
            if role == Qt.ForegroundRole:  # a receiver with a problem: its row in its colour
                return status_color(worst) if worst else None
            if role == STATUS_ROLE:
                return self.rx_status(dev, channel) if channel is not None else None
            head = self._header_tip(orientation, dev, channel, opened)
            if lines:
                head += "\nIn red or amber: a subscription here has an error or a warning:"
            return head + ("\n" + "\n".join(lines[:12]) if lines else "")
        if role == Qt.ToolTipRole:
            return self._header_tip(orientation, dev, channel, opened)
        return None

    def _header_tip(self, orientation, dev, channel, opened):
        """A row or column heading's hover text: which device (or channel) it is, which way
        its audio goes, and what a click on a device's name does."""
        name = self.names.get(dev, dev)
        unit = "stream" if self.domain == "avb" else "channel"
        if orientation == Qt.Horizontal:
            side = "talker" if self.domain == "avb" else "transmitter"
        else:
            side = "listener" if self.domain == "avb" else "receiver"
        if channel is None:
            return "%s (%s): click to %s its %ss." % (name, side, "hide" if opened else "show",
                                                      unit)
        if orientation == Qt.Horizontal:
            return "%s %s: a transmit %s. Its column's ticks are the receive %ss taking " \
                "audio from it." % (name, channel, unit, unit)
        return "%s %s: a receive %s. A tick along its row shows what it takes audio from." % (
            name, channel, unit)


class MarkDelegate(QStyledItemDelegate):
    """A crosspoint: a tick in a status-coloured disc where channels are routed; where a
    device's own row or column meets, a smaller dot (something routed between those two)."""

    def __init__(self, view):
        """A delegate that draws the marks for the grid `view`."""
        super().__init__(view)
        self.view = view

    def paint(self, painter, option, index):
        """Draw a crosspoint: its shading on a device's row or column, then its tick or dot."""
        painter.save()
        palette = self.view.palette()
        if index.data(DEVICE_ROLE):
            painter.fillRect(option.rect, palette.alternateBase())
        mark = index.data(MARK_ROLE)
        if mark:
            severity, summary = mark
            color = status_color(severity)
            painter.setRenderHint(painter.RenderHint.Antialiasing)
            c = QRectF(option.rect).center()
            r = min(option.rect.width(), option.rect.height()) / 2 - (6 if summary else 4)
            painter.setPen(Qt.NoPen)
            painter.setBrush(color)
            painter.drawEllipse(c, r, r)
            if not summary:  # a white tick in the disc, sized to it
                tick = QPainterPath(QPointF(c.x() - r * 0.5, c.y()))
                tick.lineTo(c.x() - r * 0.12, c.y() + r * 0.4)
                tick.lineTo(c.x() + r * 0.55, c.y() - r * 0.4)
                painter.setPen(QPen(QColor("#ffffff"), 1.8, Qt.SolidLine, Qt.RoundCap,
                                    Qt.RoundJoin))
                painter.setBrush(Qt.NoBrush)
                painter.drawPath(tick)
        painter.restore()


class TopHeader(QHeaderView):
    """Transmitters across the top, their names turned on end like Dante Controller's."""

    def __init__(self, parent=None):
        """A clickable heading with narrow, fixed-width columns."""
        super().__init__(Qt.Horizontal, parent)
        self.setSectionsClickable(True)
        self.setDefaultSectionSize(26)
        self.setMinimumSectionSize(22)
        self.setSectionResizeMode(QHeaderView.Fixed)

    def sizeHint(self):
        """Tall enough for a transmitter's name turned on end."""
        return QSize(super().sizeHint().width(), 150)

    def paintSection(self, painter, rect, index):
        """Draw one transmitter or channel heading, its name reading upwards."""
        painter.save()
        model = self.model()
        device = model.headerData(index, Qt.Horizontal, DEVICE_ROLE) if model else False
        painter.fillRect(rect, self.palette().alternateBase() if device else
                         self.palette().window())
        painter.setPen(self.palette().mid().color())
        painter.drawLine(rect.topRight(), rect.bottomRight())
        text = model.headerData(index, Qt.Horizontal) if model else ""
        font = model.headerData(index, Qt.Horizontal, Qt.FontRole) if model else None
        if font:
            painter.setFont(font)
        painter.setPen(self.palette().windowText().color())
        # Turn the text on end: from the section's bottom, reading upwards, centred across.
        painter.translate(rect.x() + rect.width() / 2 + 5, rect.bottom() - 6)
        painter.rotate(-90)
        painter.drawText(QRect(0, -rect.width(), rect.height() - 10, rect.width()),
                         Qt.AlignLeft | Qt.AlignVCenter,
                         painter.fontMetrics().elidedText(str(text or ""), Qt.ElideRight,
                                                          rect.height() - 12))
        painter.restore()


class SideHeader(QHeaderView):
    """Receivers down the side: device rows shaded, their channels under them."""

    def __init__(self, parent=None):
        """The receivers' heading, down the left."""
        super().__init__(Qt.Vertical, parent)

    def paintSection(self, painter, rect, index):
        """Draw one receiver or channel heading, with its problem (if any) at the right."""
        model = self.model()
        device = model.headerData(index, Qt.Vertical, DEVICE_ROLE) if model else False
        painter.save()
        painter.fillRect(rect, self.palette().alternateBase() if device else
                         self.palette().window())
        painter.setPen(self.palette().mid().color())
        painter.drawLine(rect.bottomLeft(), rect.bottomRight())
        font = model.headerData(index, Qt.Vertical, Qt.FontRole) if model else None
        if font:
            painter.setFont(font)
        color = model.headerData(index, Qt.Vertical, Qt.ForegroundRole) if model else None
        painter.setPen(color or self.palette().windowText().color())
        text = str(model.headerData(index, Qt.Vertical) or "") if model else ""
        inner = rect.adjusted(8, 0, -6, 0)
        status = model.headerData(index, Qt.Vertical, STATUS_ROLE) if model else None
        if status:  # what's wrong with this channel, at the right: "● Unresolved"
            severity, word = status
            small = QFont(painter.font())
            small.setPointSizeF(small.pointSizeF() * 0.85)
            metrics = QFontMetrics(small)
            word = metrics.elidedText(word, Qt.ElideRight, int(inner.width() * 0.55))
            width = metrics.horizontalAdvance(word)
            painter.save()
            painter.setFont(small)
            painter.setPen(status_color(severity))
            painter.drawText(QRect(inner.right() - width, inner.top(), width, inner.height()),
                             Qt.AlignRight | Qt.AlignVCenter, word)
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setBrush(status_color(severity))
            painter.setPen(Qt.NoPen)
            painter.drawEllipse(QPointF(inner.right() - width - 8, inner.center().y() + 0.5),
                                3.5, 3.5)
            painter.restore()
            inner.setRight(inner.right() - width - 16)
        painter.drawText(inner, Qt.AlignLeft | Qt.AlignVCenter,
                         painter.fontMetrics().elidedText(text, Qt.ElideRight, inner.width()))
        painter.restore()


class CornerLabels(QWidget):
    """The grid's top-left corner: transmitters across, receivers down (for Dante and for
    Milan / AVB alike). A receiver's channels are what it takes from the network: a
    stagebox's receive channels feed its outputs, an amplifier's its inputs."""

    def __init__(self, view):
        """The corner labels over the grid `view`'s corner."""
        super().__init__(view)
        self.view = view
        # Not see-through to the mouse, so it can show its key on hover (a click on it does
        # nothing either way: the grid's own corner button is off).
        self.setToolTip(
            "Transmitters (talkers) across the top, receivers (listeners) down the side. A "
            "tick where a receive channel meets a transmit channel: green when the audio "
            "flows, amber for a warning, red when it fails. A dot where two devices' own rows "
            "meet sums up everything routed between them. Click a device's name to open or "
            "close it; click a crosspoint to connect or disconnect.")

    def paintEvent(self, _event):
        """Draw the corner: "Transmitters →" at the top right, "↓ Receivers" at the bottom
        left."""
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        palette = self.view.palette()
        p.fillRect(self.rect(), palette.window())
        p.setPen(palette.mid().color())
        p.drawLine(self.rect().topRight(), self.rect().bottomRight())
        p.drawLine(self.rect().bottomLeft(), self.rect().bottomRight())
        out, into = "Transmitters  →", "↓  Receivers"
        f = QFont()
        f.setBold(True)
        p.setFont(f)
        p.setPen(palette.windowText().color())
        r = self.rect().adjusted(10, 8, -10, -8)
        p.drawText(r, Qt.AlignRight | Qt.AlignTop, out)
        p.drawText(r, Qt.AlignLeft | Qt.AlignBottom, into)


class RoutingView(QTableView):
    """The routing grid itself: the model, its two headings, the marks and the corner."""
    def __init__(self):
        """An empty grid; a click on a device's name opens or closes it."""
        super().__init__()
        self.routing = RoutingModel()
        self.setModel(self.routing)
        self.setHorizontalHeader(TopHeader(self))
        self.horizontalHeader().sectionClicked.connect(
            lambda s: self.routing.toggle(Qt.Horizontal, s))
        self.setVerticalHeader(SideHeader(self))
        side = self.verticalHeader()
        side.setSectionsClickable(True)
        side.setDefaultSectionSize(24)
        side.setSectionResizeMode(QHeaderView.Fixed)
        side.setFixedWidth(240)
        side.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        side.sectionClicked.connect(lambda s: self.routing.toggle(Qt.Vertical, s))
        self.setSelectionMode(QAbstractItemView.NoSelection)
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.setShowGrid(True)
        self.setCornerButtonEnabled(False)
        self.setItemDelegate(MarkDelegate(self))
        self.setMouseTracking(True)
        self.corner = CornerLabels(self)
        self.model_shown = None

    def show_model(self, model):
        """A map's routing; where you'd scrolled to stays put (a rescan or a routing change
        doesn't move the grid)."""
        self.model_shown = model
        h, v = self.horizontalScrollBar().value(), self.verticalScrollBar().value()
        self.routing.load(model)
        self.horizontalScrollBar().setValue(h)
        self.verticalScrollBar().setValue(v)

    def set_domain(self, domain):
        """Show the Dante grid or the Milan / AVB grid ("dante" or "avb")."""
        self.routing.set_domain(domain, self.model_shown)
        self.corner.update()

    def updateGeometries(self):
        """Lay out the grid as usual, then keep the corner labels over the corner."""
        super().updateGeometries()
        if not hasattr(self, "corner"):  # while it's being made
            return
        # The corner over the receivers' names and under the transmitters' names.
        self.corner.setGeometry(0, 0, self.verticalHeader().width() + self.frameWidth(),
                                self.horizontalHeader().height() + self.frameWidth())
        self.corner.raise_()

    def set_filter(self, text):
        """The search field: only the devices whose names have these words."""
        self.routing.set_filter(text)


class RoutingPage(QWidget):
    """The Flows page: a thin bar (Dante / Milan · AVB) over the grid, or what to expect when
    there's no audio routing to show. Dante and Milan / AVB each have their own grid: they
    can't route to each other without a bridge."""

    def __init__(self, view):
        """The page for the grid `view`, with its Dante / Milan · AVB switch."""
        super().__init__()
        self.view = view
        bar = PageBar()
        self.domain = Segmented((
            ("Dante", "The Dante routing grid: transmit channels across, receive channels "
                      "down (greyed out when the scan found no Dante devices)"),
            ("Milan / AVB", "The Milan / AVB grid: talkers' streams out across, listeners' "
                            "streams in down (greyed out when the scan found none)")))
        self.domain.changed.connect(
            lambda i: (view.set_domain(("dante", "avb")[i]), self._update()))
        bar.row.addWidget(self.domain)
        bar.row.addStretch(1)
        self.empty = EmptyState(
            "No audio routing to show",
            "Dante, Milan and AVB devices and their routing show here once a scan finds them.")
        self.stack = QStackedWidget()
        self.stack.addWidget(view)
        self.stack.addWidget(self.empty)
        view.routing.modelReset.connect(self._update)
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)
        box.addWidget(bar)
        box.addWidget(self.stack, 1)
        self._update()

    def has(self, domain):
        """True if the map shown has any devices to route in `domain` ("dante" or "avb")."""
        model = self.view.model_shown
        if not model:
            return False
        if domain == "avb":
            return any((d.get("avb") or {}).get("talker_streams") or
                       (d.get("avb") or {}).get("listener_streams") for d in model["devices"])
        return any(d.get("dante") for d in model["devices"])

    def _update(self):
        """Grey out a domain with nothing in it, switch to the other if need be, and show the
        grid or the empty page."""
        dante, avb = self.has("dante"), self.has("avb")
        for button, there in zip(self.domain.buttons, (dante, avb)):
            button.setEnabled(there)
        # Show the domain there is, if the one picked has nothing.
        if self.view.routing.domain == "dante" and not dante and avb:
            self.domain.buttons[1].setChecked(True)
            self.view.set_domain("avb")
            return
        if self.view.routing.domain == "avb" and not avb and dante:
            self.domain.buttons[0].setChecked(True)
            self.view.set_domain("dante")
            return
        grid = self.view.routing
        nothing = not grid.tx_devices and not grid.rx_devices
        self.stack.setCurrentWidget(self.empty if nothing else self.view)
