"""The Flows page: a routing grid like Dante Controller's and Milan Manager's.

Transmitters across the top, receivers down the side, each device opened into its channels (or
AVB streams). A tick where a receive channel is subscribed to a transmit channel: green when the
audio flows, amber for a warning, red when it fails. Where two devices' own rows meet, a mark
says whether anything is routed between them and how it's doing. Click a device's name to close
it to one row, or open it again. Click where a receive channel meets a transmit channel to
connect them, and again to disconnect (Dante subscriptions, AVB / Milan stream connections).
"""

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QPointF, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QPainterPath, QPen
from PySide6.QtWidgets import (QAbstractItemView, QHeaderView, QStackedWidget,
                               QStyledItemDelegate, QTableView, QVBoxLayout, QWidget)

from . import theme
from .widgets import EmptyState, PageBar, Segmented

RANK = {"ok": 0, "none": 0, "progress": 1, "warning": 2, "error": 3}
MARK_ROLE = Qt.UserRole + 1  # (severity, whole device or channel) of a crosspoint, or None
DEVICE_ROLE = Qt.UserRole + 2  # True on a device's own row or column


def status_color(severity):
    return QColor(theme.STATUS.get({"none": "ok", "progress": "warning"}.get(severity, severity),
                                   theme.STATUS["warning"]))


class RoutingModel(QAbstractTableModel):
    def __init__(self):
        super().__init__()
        self.tx_devices, self.rx_devices = [], []  # [(id, name, [channel names])]
        self.links = {}  # (rx id, rx channel, tx id, tx channel) -> (status text, severity)
        self.closed_tx, self.closed_rx = set(), set()  # devices closed to one row
        self.filter = ""
        self.rows, self.cols = [], []  # [(device id, channel or None)]
        self.names = {}

    # --- data -------------------------------------------------------------------------

    def load(self, model):
        self.beginResetModel()
        tx_channels, rx_channels = {}, {}
        self.names = {d["id"]: d["name"] for d in model["devices"]}
        for d in model["devices"]:
            if d.get("dante"):
                tx_channels[d["id"]] = list(d.get("tx_channels") or [])
                rx_channels[d["id"]] = [c["name"] for c in d.get("rx_channels") or []]
            avb = d.get("avb") or {}
            if avb.get("talker_streams"):
                tx_channels.setdefault(d["id"], []).extend(
                    "Stream out %d" % i for i in range(avb["talker_streams"]))
            if avb.get("listener_streams"):
                rx_channels.setdefault(d["id"], []).extend(
                    "Stream in %d" % i for i in range(avb["listener_streams"]))
        self.links = {}
        for flow in model["flows"]:
            self.names.setdefault(flow["tx"], flow["tx_name"])
            self.names.setdefault(flow["rx"], flow["rx_name"])
            for ch in flow["channels"]:
                self.links[(flow["rx"], ch["rx"], flow["tx"], ch["tx"])] = (
                    "%s ← %s %s: %s" % (ch["rx"], flow["tx_name"], ch["tx"], ch["status"]),
                    ch["severity"])
                if ch["tx"] not in tx_channels.setdefault(flow["tx"], []):
                    tx_channels[flow["tx"]].append(ch["tx"])
                if ch["rx"] not in rx_channels.setdefault(flow["rx"], []):
                    rx_channels[flow["rx"]].append(ch["rx"])

        routed_tx = {k[2] for k in self.links}
        routed_rx = {k[0] for k in self.links}

        def order(ids, routed):  # devices with routing first, then by name
            return sorted(ids, key=lambda i: (i not in routed, self.names.get(i, i).lower()))
        self.tx_devices = [(i, self.names.get(i, i), tx_channels[i])
                           for i in order(tx_channels, routed_tx) if tx_channels[i]]
        self.rx_devices = [(i, self.names.get(i, i), rx_channels[i])
                           for i in order(rx_channels, routed_rx) if rx_channels[i]]
        self._rebuild()
        self.endResetModel()

    def _rebuild(self):
        words = self.filter.lower().split()

        def shown(name):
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
        return dev not in (self.closed_tx if orientation == Qt.Horizontal else self.closed_rx)

    def cell(self, row, col):
        """(count of subscriptions, worst severity, tooltip lines) where row meets col."""
        rx_dev, rx_ch = self.rows[row]
        tx_dev, tx_ch = self.cols[col]
        count, worst, tips = 0, None, []
        for (r_dev, r_ch, t_dev, t_ch), (text, severity) in self.links.items():
            if r_dev != rx_dev or t_dev != tx_dev:
                continue
            if (rx_ch is not None and r_ch != rx_ch) or (tx_ch is not None and t_ch != tx_ch):
                continue
            count += 1
            tips.append(text)
            if worst is None or RANK.get(severity, 2) > RANK.get(worst, 0):
                worst = severity
        return count, worst, tips

    # --- Qt model -----------------------------------------------------------------------

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.cols)

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        rx_ch, tx_ch = self.rows[index.row()][1], self.cols[index.column()][1]
        if role == MARK_ROLE:
            count, worst, _ = self.cell(index.row(), index.column())
            return (worst, rx_ch is None or tx_ch is None) if count else None
        if role == DEVICE_ROLE:
            return rx_ch is None or tx_ch is None
        if role == Qt.ToolTipRole:
            count, _, tips = self.cell(index.row(), index.column())
            if not count:
                return None
            head = "" if rx_ch is not None and tx_ch is not None else \
                "%s ← %s\n" % (self.names.get(self.rows[index.row()][0]),
                               self.names.get(self.cols[index.column()][0]))
            return head + "\n".join(tips[:12]) + ("\n…" if len(tips) > 12 else "")
        return None

    def headerData(self, section, orientation, role=Qt.DisplayRole):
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
        if role == Qt.ToolTipRole:
            return "%s — click to %s its channels" % (
                self.names.get(dev, dev), "hide" if opened else "show") \
                if channel is None else "%s %s" % (self.names.get(dev, dev), channel)
        return None


class MarkDelegate(QStyledItemDelegate):
    """A crosspoint: a tick in a status-coloured disc where channels are routed; where a
    device's own row or column meets, a smaller dot (something routed between those two)."""

    def __init__(self, view):
        super().__init__(view)
        self.view = view

    def paint(self, painter, option, index):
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
            if not summary:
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
        super().__init__(Qt.Horizontal, parent)
        self.setSectionsClickable(True)
        self.setDefaultSectionSize(26)
        self.setMinimumSectionSize(22)
        self.setSectionResizeMode(QHeaderView.Fixed)

    def sizeHint(self):
        return QSize(super().sizeHint().width(), 150)

    def paintSection(self, painter, rect, index):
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
        super().__init__(Qt.Vertical, parent)

    def paintSection(self, painter, rect, index):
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
        painter.setPen(self.palette().windowText().color())
        text = str(model.headerData(index, Qt.Vertical) or "") if model else ""
        inner = rect.adjusted(8, 0, -6, 0)
        painter.drawText(inner, Qt.AlignLeft | Qt.AlignVCenter,
                         painter.fontMetrics().elidedText(text, Qt.ElideRight, inner.width()))
        painter.restore()


class RoutingView(QTableView):
    def __init__(self):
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

    def show_model(self, model):
        self.routing.load(model)

    def set_filter(self, text):
        self.routing.set_filter(text)


class RoutingPage(QWidget):
    """The Flows page: a thin bar (Channels / Devices) over the grid, or what to expect when
    there's no audio routing to show."""

    def __init__(self, view):
        super().__init__()
        self.view = view
        bar = PageBar()
        self.show_mode = Segmented((("Channels", "Every device opened into its channels"),
                                    ("Devices", "One row and column per device")))
        self.show_mode.changed.connect(lambda i: view.routing.set_all(i == 0))
        bar.row.addWidget(self.show_mode)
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

    def _update(self):
        grid = self.view.routing
        nothing = not grid.tx_devices and not grid.rx_devices
        self.stack.setCurrentWidget(self.empty if nothing else self.view)
