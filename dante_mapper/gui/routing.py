"""The Flows page: a routing grid like Dante Controller's and Milan Manager's.

Transmitters are listed across the top and receivers down the side, each device expanded into
its channels (or AVB streams). A tick marks a receive channel subscribed to a transmit channel:
green when audio flows, amber for a warning, red when it fails. Where two devices' own rows
meet, a mark shows whether anything is routed between them and its status. Click a device's name
to collapse it to one row, or to expand it again. Click where a receive channel meets a transmit
channel to connect them, and again to disconnect them (Dante subscriptions, Milan / AVB stream
connections).
"""

from PySide6.QtCore import (QAbstractTableModel, QEvent, QModelIndex, QPointF, QRect, QRectF,
                            QSize, Qt,
                            Signal)
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QAbstractItemView, QHeaderView, QStackedWidget,
                               QStyledItemDelegate, QTableView, QVBoxLayout, QWidget)

from . import theme
from .widgets import EmptyState, PageBar, Segmented

# The rank of each status, so that the worst of several can be shown.
RANK = {"ok": 0, "none": 0, "progress": 1, "warning": 2, "error": 3}
MARK_ROLE = Qt.UserRole + 1  # (severity, whole device or channel) of a crosspoint, or None
DEVICE_ROLE = Qt.UserRole + 2  # True on a device's own row or column
STATUS_ROLE = Qt.UserRole + 3  # a receive channel's issue: (severity, "Unresolved"), or None


def natural(text):
    """A sort key for channel and device names in numeric order: 2 before 10, In 9 before In 10."""
    import re
    return re.sub(r"\d+", lambda m: m.group().zfill(8), str(text).lower())


def status_color(severity):
    """The status color for a severity: green for OK, amber for a warning or a connection in
    progress, red for an error."""
    return QColor(theme.STATUS.get({"none": "ok", "progress": "warning"}.get(severity, severity),
                                   theme.STATUS["warning"]))


class RoutingModel(QAbstractTableModel):
    """The grid's data: a row for each receiver and its channels, a column for each transmitter
    and its channels, and the routing between them."""
    def __init__(self):
        """An empty grid, showing Dante until another domain is set."""
        super().__init__()
        self.tx_devices, self.rx_devices = [], []  # [(id, name, [channel names])]
        self.links = {}  # (rx id, rx channel, tx id, tx channel) -> (status text, severity)
        self.closed_tx, self.closed_rx = set(), set()  # devices collapsed to one row
        self.filter = ""
        self.rows, self.cols = [], []  # [(device id, channel or None)]
        self.names = {}
        self.domain = "dante"  # or "avb"
        self.extra_tx, self.extra_rx = {}, {}  # channels named by flows, kept between scans

    # --- data -------------------------------------------------------------------------

    def load(self, model):
        """Load a map's routing for the selected domain (Dante, or Milan / AVB: they cannot
        route to each other without a bridge, so each has its own grid). Devices are always in
        name order and channels in their own order: a routing change never moves a row or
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
                    "%s ← %s@%s: %s" % (ch["rx"], ch["tx"], flow["tx_name"], ch["status"]),
                    ch["severity"], ch["status"])
                self.extra_tx.setdefault(flow["tx"], set()).add(ch["tx"])
                self.extra_rx.setdefault(flow["rx"], set()).add(ch["rx"])

        def channels(own, extra, dev):
            """A device's channels for the grid, in a fixed order."""
            # Its own channels in its order, then any that a subscription named but the device
            # did not list (kept from earlier scans as well, so they do not come and go).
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
        """Work out the rows and columns shown, from the devices, which ones are collapsed,
        and the filter."""
        words = self.filter.lower().split()

        def shown(name):
            """True if the name contains every word of the filter."""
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
        """Show only the devices (receivers and transmitters) whose names contain every word
        of `text`."""
        self.beginResetModel()
        self.filter = text
        self._rebuild()
        self.endResetModel()

    def toggle(self, orientation, section):
        """Expand or collapse a device (a click on its name)."""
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
        """Expand (or collapse) every device."""
        self.beginResetModel()
        self.closed_tx = set() if opened else {d for d, _, _ in self.tx_devices}
        self.closed_rx = set() if opened else {d for d, _, _ in self.rx_devices}
        self._rebuild()
        self.endResetModel()

    def is_open(self, orientation, dev):
        """True if a device is expanded into its channels (not collapsed to one row)."""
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
        """(worst severity, [issue texts]) of a receiver's channel (or, with channel None, of
        the whole device): only warnings and errors; (None, []) if there are none."""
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
        """A receive channel's issue in a word or two, for its row: for example, "Unresolved"."""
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
        """A crosspoint's mark, whether it is on a device's own row or column, and its
        tooltip."""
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
        """A crosspoint's tooltip, as in Dante Controller: "In 1@AMP-SUB ← L@FOH" above its
        status; where two devices meet, the number of channels and the worst issue."""
        count, worst, tips = self.cell(row, col)
        rx_dev, rx_ch = self.rows[row]
        tx_dev, tx_ch = self.cols[col]
        rx_name, tx_name = self.names.get(rx_dev, rx_dev), self.names.get(tx_dev, tx_dev)
        if rx_ch is not None and tx_ch is not None:  # one channel meets another
            status = self.links.get((rx_dev, rx_ch, tx_dev, tx_ch), (None, None, None))[2]
            return "%s@%s ← %s@%s\n%s" % (rx_ch, rx_name, tx_ch, tx_name,
                                          status or "Not connected")
        if not count:
            return None
        unit = "stream" if self.domain == "avb" else "channel"
        lines = ["%s ← %s" % (rx_name, tx_name),
                 "%d %s%s" % (count, unit, "" if count == 1 else "s")]
        problems = [t for t, (_, severity, _) in zip(tips, self._cell_links(row, col))
                    if RANK.get(severity, 2) >= RANK["warning"]]
        if problems:
            lines.append(problems[0] + (" (+%d more)" % (len(problems) - 1)
                                        if len(problems) > 1 else ""))
        return "\n".join(lines)

    def _cell_links(self, row, col):
        """The links counted at a crosspoint, in the same order cell() lists them."""
        rx_dev, rx_ch = self.rows[row]
        tx_dev, tx_ch = self.cols[col]
        return [value for (r_dev, r_ch, t_dev, t_ch), value in self.links.items()
                if r_dev == rx_dev and t_dev == tx_dev and (rx_ch is None or r_ch == rx_ch)
                and (tx_ch is None or t_ch == tx_ch)]

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        """A row or column heading: its text (a device's with ▾ expanded or ▸ collapsed), font,
        color (a receiver with an issue in its color), status word and tooltip."""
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
            if role == Qt.ForegroundRole:  # a receiver with an issue: its row in the issue's color
                return status_color(worst) if worst else None
            if role == STATUS_ROLE:
                return self.rx_status(dev, channel) if channel is not None else None
            head = self._header_tip(orientation, dev, channel, opened)
            more = "\n…" if len(lines) > 3 else ""
            return head + ("\n" + "\n".join(lines[:3]) + more if lines else "")
        if role == Qt.ToolTipRole:
            return self._header_tip(orientation, dev, channel, opened)
        return None

    def _header_tip(self, orientation, dev, channel, opened):
        """A row or column heading's tooltip: the device's name, or "In 1@AMP-SUB" for a
        channel."""
        name = self.names.get(dev, dev)
        return name if channel is None else "%s@%s" % (channel, name)


# The grid as Dante Controller draws it: every heading and crosspoint its own box, with a dark
# gutter between them; devices' headings lighter, with a boxed + / − to expand or collapse.
GUTTER = 1  # px of gutter on each side of a box
CELL = 26  # px: crosspoints are square


def grid_colors():
    """The grid's colors from the theme: gutter, cell, channel heading, device heading,
    expander and tree lines."""
    dark = theme.is_dark()
    c = theme.colors(dark)
    # (The gutter darker than the boxes: the map's background in the dark theme, the border
    # color in the light one.)
    return {"gutter": c["map_bg"] if dark else c["border"], "cell": c["window"],
            "hover": c["row_related"], "channel": c["panel"],
            "device": c["node_head"], "line": c["faint"], "text": c["text"]}


def draw_expander(painter, center, opened, color):
    """A boxed + (collapsed) or − (expanded), 11 px, centered on `center`."""
    painter.save()
    painter.setRenderHint(QPainter.Antialiasing, False)
    painter.setPen(QPen(color, 1))
    painter.setBrush(Qt.NoBrush)
    x, y = int(center.x()) - 5, int(center.y()) - 5
    painter.drawRect(QRect(x, y, 10, 10))
    painter.drawLine(x + 3, y + 5, x + 7, y + 5)
    if not opened:
        painter.drawLine(x + 5, y + 3, x + 5, y + 7)
    painter.restore()


def draw_glyph(painter, rect, opened, color):
    """A plain + or − in a crosspoint where two devices meet (no routing between them)."""
    painter.save()
    painter.setRenderHint(QPainter.Antialiasing, False)
    painter.setPen(QPen(color, 1))
    c = rect.center()
    painter.drawLine(c.x() - 4, c.y(), c.x() + 4, c.y())
    if not opened:
        painter.drawLine(c.x(), c.y() - 4, c.x(), c.y() + 4)
    painter.restore()


class MarkDelegate(QStyledItemDelegate):
    """A crosspoint: a tick in a status-colored disc where channels are routed; where a
    device's own row or column meets another, a smaller dot (routing between the two)."""

    def __init__(self, view):
        """A delegate that draws the marks for the grid `view`."""
        super().__init__(view)
        self.view = view

    def paint(self, painter, option, index):
        """Draw a crosspoint as Dante Controller does: a box in its gutter; routed, a square
        in its status color with a tick; where two devices meet, a smaller square when they
        are routed, else + or − (both expanded)."""
        painter.save()
        g = grid_colors()
        painter.fillRect(option.rect, g["gutter"])
        box = option.rect.adjusted(GUTTER, GUTTER, -GUTTER, -GUTTER)
        row, col = getattr(self.view, "hot", (-1, -1))
        painter.fillRect(box, g["hover"] if index.row() == row or index.column() == col
                         else g["cell"])
        model = index.model()
        rows, cols = getattr(model, "rows", None), getattr(model, "cols", None)
        both = False
        opened = True
        if rows and cols and index.row() < len(rows) and index.column() < len(cols):
            (rx, rx_ch), (tx, tx_ch) = rows[index.row()], cols[index.column()]
            both = rx_ch is None and tx_ch is None
            if both:
                opened = model.is_open(Qt.Vertical, rx) and model.is_open(Qt.Horizontal, tx)
        mark = index.data(MARK_ROLE)
        if mark:
            severity, summary = mark
            color = status_color(severity)
            side = min(box.width(), box.height()) - (10 if summary else 2)
            square = QRect(0, 0, side, side)
            square.moveCenter(box.center())
            painter.fillRect(square, color)
            if not summary:  # a tick in the square
                painter.setRenderHint(painter.RenderHint.Antialiasing)
                c = QRectF(square).center()
                r = min(square.width(), square.height()) / 2
                tick = QPainterPath(QPointF(c.x() - r * 0.5, c.y()))
                tick.lineTo(c.x() - r * 0.12, c.y() + r * 0.4)
                tick.lineTo(c.x() + r * 0.55, c.y() - r * 0.4)
                painter.setPen(QPen(QColor("#ffffff"), 1.8, Qt.SolidLine, Qt.RoundCap,
                                    Qt.RoundJoin))
                painter.setBrush(Qt.NoBrush)
                painter.drawPath(tick)
        elif both:
            draw_glyph(painter, box, opened, g["line"])
        painter.restore()


class TopHeader(QHeaderView):
    """The transmitters across the top, their names rotated as in Dante Controller."""

    def __init__(self, parent=None):
        """A clickable heading with narrow, fixed-width columns."""
        super().__init__(Qt.Horizontal, parent)
        self.setSectionsClickable(True)
        # (Without the app's header padding, which would make the columns wider than the
        # rows: crosspoints are square.)
        self.setStyleSheet("QHeaderView::section { padding: 0px; }")
        self.setMinimumSectionSize(CELL)
        self.setDefaultSectionSize(CELL)
        self.setSectionResizeMode(QHeaderView.Fixed)

    def sizeHint(self):
        """Tall enough for a transmitter's rotated name."""
        return QSize(super().sizeHint().width(), 150)

    def paintSection(self, painter, rect, index):
        """Draw one transmitter or channel heading, its name reading upwards."""
        painter.save()
        model = self.model()
        device = model.headerData(index, Qt.Horizontal, DEVICE_ROLE) if model else False
        g = grid_colors()
        painter.fillRect(rect, g["gutter"])
        box = rect.adjusted(GUTTER, GUTTER, -GUTTER, -GUTTER)
        text = str(model.headerData(index, Qt.Horizontal) or "") if model else ""
        room = rect.height() - 12
        hot = getattr(self.parent(), "hot", (-1, -1))[1] == index
        if device:  # a lighter box, its expander at the top
            painter.fillRect(box, g["hover"] if hot else g["device"])
            opened = text.startswith("▾")
            text = text[2:]
            draw_expander(painter, QPointF(box.center().x(), box.top() + 9), opened, g["line"])
            if opened:  # (the tree line over its channels starts here)
                painter.setPen(QPen(g["line"], 1))
                painter.drawLine(box.center().x() + 6, rect.top() + 9, rect.right(),
                                 rect.top() + 9)
            room -= 18
        else:  # its channel, under its device on a tree line
            painter.fillRect(box.adjusted(0, 22, 0, 0), g["hover"] if hot else g["channel"])
            painter.setPen(QPen(g["line"], 1))
            painter.drawLine(rect.left(), rect.top() + 9, rect.right(), rect.top() + 9)
            painter.drawLine(rect.center().x(), rect.top() + 9, rect.center().x(),
                             rect.top() + 21)
        font = model.headerData(index, Qt.Horizontal, Qt.FontRole) if model else None
        if font:
            painter.setFont(font)
        painter.setPen(g["text"])
        # Rotate the text: from the section's bottom, reading upwards, centered horizontally
        # (once turned, the text's box spans the column's width either side of its center).
        painter.translate(rect.x() + rect.width() / 2, rect.bottom() - 6)
        painter.rotate(-90)
        painter.drawText(QRect(0, -(rect.width() // 2), room, rect.width()),
                         Qt.AlignLeft | Qt.AlignVCenter,
                         painter.fontMetrics().elidedText(text, Qt.ElideRight, room))
        painter.restore()


class SideHeader(QHeaderView):
    """The receivers down the side: device rows shaded, their channels beneath them."""

    def __init__(self, parent=None):
        """The receivers' heading, on the left."""
        super().__init__(Qt.Vertical, parent)

    def paintSection(self, painter, rect, index):
        """Draw one receiver or channel heading, with its issue (if any) on the right."""
        model = self.model()
        device = model.headerData(index, Qt.Vertical, DEVICE_ROLE) if model else False
        painter.save()
        g = grid_colors()
        painter.fillRect(rect, g["gutter"])
        box = rect.adjusted(GUTTER, GUTTER, -GUTTER, -GUTTER)
        text = str(model.headerData(index, Qt.Vertical) or "") if model else ""
        hot = getattr(self.parent(), "hot", (-1, -1))[0] == index
        if device:  # a lighter box, its expander at the left
            painter.fillRect(box, g["hover"] if hot else g["device"])
            opened = text.startswith("▾")
            text = text[2:]
            draw_expander(painter, QPointF(box.left() + 10, box.center().y()), opened,
                          g["line"])
            inner = rect.adjusted(22, 0, -6, 0)
        else:  # its channel, under its device on a tree line
            painter.fillRect(box.adjusted(22, 0, 0, 0), g["hover"] if hot else g["channel"])
            painter.setPen(QPen(g["line"], 1))
            x = rect.left() + 11
            painter.drawLine(x, rect.top(), x, rect.bottom())
            painter.drawLine(x, rect.center().y(), x + 8, rect.center().y())
            text = text.strip()
            inner = rect.adjusted(30, 0, -6, 0)
        font = model.headerData(index, Qt.Vertical, Qt.FontRole) if model else None
        if font:
            painter.setFont(font)
        color = model.headerData(index, Qt.Vertical, Qt.ForegroundRole) if model else None
        painter.setPen(color or g["text"])
        status = model.headerData(index, Qt.Vertical, STATUS_ROLE) if model else None
        if status:  # this channel's issue, on the right: "● Unresolved"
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
    """The grid's top-left corner: transmitters across, receivers down (for both Dante and
    Milan / AVB). A receiver's channels are those it receives from the network: a stagebox's
    receive channels feed its outputs, and an amplifier's feed its inputs."""

    def __init__(self, view):
        """The corner labels over the grid `view`'s corner."""
        super().__init__(view)
        self.view = view
        # Not transparent to the mouse, so that it can show its color key as a tooltip (a
        # click on it does nothing either way: the grid's own corner button is disabled).
        self.setToolTip("✓ green: OK · amber: warning · red: failed")

    def paintEvent(self, _event):
        """Draw the corner: "Transmitters →" at the top right, "↓ Receivers" at the bottom
        left."""
        with QPainter(self) as p:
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
    """The routing grid: the model, its two headings, the marks and the corner."""

    # A device's name (or one of its channels) double-clicked: its device id.
    deviceDoubleClicked = Signal(str)

    def __init__(self):
        """An empty grid; a click on a device's name expands or collapses it, a double-click
        opens it (deviceDoubleClicked)."""
        super().__init__()
        self.routing = RoutingModel()
        self.setModel(self.routing)
        self.setHorizontalHeader(TopHeader(self))
        self.horizontalHeader().sectionClicked.connect(
            lambda s: self.routing.toggle(Qt.Horizontal, s))
        self.setVerticalHeader(SideHeader(self))
        side = self.verticalHeader()
        side.setSectionsClickable(True)
        side.setDefaultSectionSize(CELL)
        side.setSectionResizeMode(QHeaderView.Fixed)
        side.setFixedWidth(240)
        side.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        side.sectionClicked.connect(lambda s: self.routing.toggle(Qt.Vertical, s))
        self.horizontalHeader().sectionDoubleClicked.connect(
            lambda s: self._double_clicked(self.routing.cols, s))
        side.sectionDoubleClicked.connect(lambda s: self._double_clicked(self.routing.rows, s))
        self.setSelectionMode(QAbstractItemView.NoSelection)
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.setShowGrid(False)  # (each crosspoint draws its own box and gutter)
        self.setCornerButtonEnabled(False)
        self.setItemDelegate(MarkDelegate(self))
        self.setMouseTracking(True)
        self.corner = CornerLabels(self)
        self.model_shown = None
        # The row and column under the mouse, highlighted across the grid and in both
        # headings (as Dante Controller does), from the grid or either heading.
        self.hot = (-1, -1)
        for widget in (self.viewport(), self.horizontalHeader().viewport(),
                       self.verticalHeader().viewport()):
            widget.setMouseTracking(True)
            widget.installEventFilter(self)

    def eventFilter(self, watched, event):
        """The mouse over the grid or a heading: highlight its row and column."""
        if event.type() == QEvent.MouseMove:
            pos = event.position().toPoint()
            row, col = -1, -1
            if watched is self.viewport():
                row, col = self.rowAt(pos.y()), self.columnAt(pos.x())
            elif watched is self.horizontalHeader().viewport():
                col = self.horizontalHeader().logicalIndexAt(pos.x())
            elif watched is self.verticalHeader().viewport():
                row = self.verticalHeader().logicalIndexAt(pos.y())
            self._set_hot(row, col)
        elif event.type() == QEvent.Leave:
            self._set_hot(-1, -1)
        return super().eventFilter(watched, event)

    def _set_hot(self, row, col):
        if (row, col) == self.hot:
            return
        self.hot = (row, col)
        self.viewport().update()
        self.horizontalHeader().viewport().update()
        self.verticalHeader().viewport().update()

    def _double_clicked(self, entries, section):
        """A heading double-clicked: its device."""
        if 0 <= section < len(entries):
            self.deviceDoubleClicked.emit(str(entries[section][0]))

    def show_model(self, model):
        """Show a map's routing, keeping the scroll position (a rescan or a routing change
        does not move the grid)."""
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
        if not hasattr(self, "corner"):  # while it is being constructed
            return
        # The corner sits beside the receivers' names and below the transmitters' names.
        self.corner.setGeometry(0, 0, self.verticalHeader().width() + self.frameWidth(),
                                self.horizontalHeader().height() + self.frameWidth())
        self.corner.raise_()

    def set_filter(self, text):
        """The search field: show only the devices whose names contain these words."""
        self.routing.set_filter(text)


class RoutingPage(QWidget):
    """The Flows page: a narrow bar (Dante / Milan · AVB) above the grid, or an empty state
    when there is no audio routing to show. Dante and Milan / AVB each have their own grid: they
    cannot route to each other without a bridge."""

    def __init__(self, view):
        """The page for the grid `view`, with its Dante / Milan · AVB switch."""
        super().__init__()
        self.view = view
        bar = PageBar()
        self.domain = Segmented((("Dante", "Dante transmitters and receivers"),
                                 ("Milan / AVB", "Milan / AVB talkers and listeners")))
        self.chosen = False  # True once the user chooses Dante or Milan / AVB
        self.domain.changed.connect(self._picked)
        bar.row.addWidget(self.domain)
        bar.row.addStretch(1)
        self.empty = EmptyState(
            "No audio routing",
            "Routing appears here after a scan.")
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

    def _picked(self, index):
        """Dante or Milan / AVB chosen: show it, whether or not it is empty."""
        self.chosen = True
        self.view.set_domain(("dante", "avb")[index])
        self._update()

    def _update(self):
        """Show the grid, or the empty state when the domain shown has nothing to route.
        Until the user chooses a domain, show the one that has devices."""
        dante, avb = self.has("dante"), self.has("avb")
        if self.chosen:
            pass  # the user's choice stands, even when it is empty
        elif self.view.routing.domain == "dante" and not dante and avb:
            self.domain.buttons[1].setChecked(True)
            self.view.set_domain("avb")
            return
        elif self.view.routing.domain == "avb" and not avb and dante:
            self.domain.buttons[0].setChecked(True)
            self.view.set_domain("dante")
            return
        grid = self.view.routing
        nothing = not grid.tx_devices and not grid.rx_devices
        if grid.domain == "avb":
            self.empty.title.setText("No Milan or AVB devices")
            self.empty.detail.setText("Milan / AVB talkers, listeners and streams appear here "
                                      "after a scan.")
        else:
            self.empty.title.setText("No Dante devices")
            self.empty.detail.setText("Dante transmitters, receivers and subscriptions appear "
                                      "here after a scan.")
        self.stack.setCurrentWidget(self.empty if nothing else self.view)
