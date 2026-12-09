"""Monitoring: the whole network at a glance, by device type. Each device's own pages stay in
Config; a click on a device here opens its Controls page there.

Tabs:

    Amplifiers  each amplifier as a tile with a title bar like the map's switches (its cable
                tape as a diagonal split or down the left edge: Settings → PA View →
                Monitoring Tape), its input and output meters, its state and temperature.
                Laid out as the PA is seen from FOH: stage right on the left, stage left on
                the right, the first zone (A) nearest the center and the others outward;
                zones that are not arrays (subs, fills, delays) in a second row under their
                side. The zones and sides come from the company profile's naming convention.
    Wireless    every receiver's channels (wirelessmonitor.MonitorPage).
    Intercom    every intercom system: its state and problems.
    Dante       every Dante device: clock, latency, flows and problems.
    Switches    every switch: ports up, errors, CPU and its worst problem.

Amplifiers and receivers are read live only while their tab is shown."""

from PySide6.QtCore import QObject, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QComboBox, QFrame, QGraphicsScene, QGraphicsView, QGridLayout,
                               QHBoxLayout, QLabel, QScrollArea, QStackedWidget, QVBoxLayout,
                               QWidget)

from .. import colorcode, comms, lacoustics, layout as L, unica, units
from . import theme
from .glensoundview import Meter, Panel
from .widgets import EmptyState, LabelFlash, NewDevices, Segmented

TABS = ("Amplifiers", "Wireless", "Intercom", "Dante", "Switches")
TAPE_STYLES = (("split", "Split (Diagonal)"), ("edge", "Edge"))
HEAD = 34  # an amplifier tile's title bar
TILE_W, TILE_H = 236, 156
METER_H = 50
CENTER_GAP = 40  # px between stage right and stage left
COLUMN_MAX = 6  # amplifiers in a column before a zone's group takes a second column
SEVERITY = {"error": 3, "warning": 2, "info": 1}
STATUS_MAX = 90  # characters of a table cell before it is cut short (the rest in its tooltip)


def _colors():
    return theme.colors(theme.is_dark())


def _ink(color):
    """White or near-black text, whichever reads better on `color`."""
    white, black = QColor("#ffffff"), QColor("#111111")
    return white if theme.contrast(white, color) >= theme.contrast(black, color) else black


def _worst(problems):
    """(severity, text) of the worst of [(severity, text)], or (None, "")."""
    if not problems:
        return None, ""
    return max(problems, key=lambda p: SEVERITY.get(p[0], 0))


class _Bridge(QObject):
    reading = Signal(object)  # (device id, reading)


class MeterBar(QWidget):
    """One channel of an amplifier: its meter and its number; its name in the tooltip."""

    def __init__(self, kind, number):
        super().__init__()
        self.kind, self.number = kind, number
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(2)
        self.meter = Meter(METER_H)
        self.meter.setFixedSize(7, METER_H)
        box.addWidget(self.meter, 0, Qt.AlignHCenter)
        self.label = QLabel(str(number))
        self.label.setAlignment(Qt.AlignCenter)
        self.label.setStyleSheet("color: %s; font-size: 9px;" % _colors()["muted"].name())
        box.addWidget(self.label)
        self.setFixedWidth(11)
        self.set_name("")

    def set_level(self, db):
        self.meter.set_level(db)

    def set_name(self, name):
        self.setToolTip("%s %d%s" % (self.kind, self.number, " (%s)" % name if name else ""))


class MeterGroup(QWidget):
    """An amplifier's inputs or outputs: a caption ("In", "Out") over a meter for each."""

    def __init__(self, caption, kind):
        super().__init__()
        self.kind, self.bars = kind, []
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(2)
        title = QLabel(caption)
        title.setStyleSheet("color: %s; font-size: 9px;" % _colors()["muted"].name())
        box.addWidget(title)
        self.row = QHBoxLayout()
        self.row.setSpacing(2)
        box.addLayout(self.row)

    def set_count(self, count):
        while len(self.bars) > count:
            bar = self.bars.pop()
            self.row.removeWidget(bar)
            bar.deleteLater()
        while len(self.bars) < count:
            bar = MeterBar(self.kind, len(self.bars) + 1)
            self.row.addWidget(bar)
            self.bars.append(bar)

    def set_levels(self, levels):
        for n, bar in enumerate(self.bars):
            bar.set_level(levels[n] if n < len(levels) else None)

    def set_names(self, names):
        for n, bar in enumerate(self.bars):
            bar.set_name(names.get(n + 1, ""))


class AmpTile(QWidget):
    """One amplifier: a title bar (its name, cable tape label and model), its input and
    output meters, and its state and temperature. Click: its Controls page in Config."""

    clicked = Signal(str)

    def __init__(self, device, code, style, issues=()):
        super().__init__()
        self.device, self.style = device, style
        self.id = device["id"]
        self.issues = list(issues)  # [(severity, text)]: the scan's problems for it
        self.tape = [QColor(c) for c in (code or {}).get("tape") or []]
        self.label = (code or {}).get("label") or ""
        self.key = None
        self.live = False  # (read live: the scan's reading is older)
        self.setFixedSize(TILE_W, TILE_H)
        self.setCursor(Qt.PointingHandCursor)
        NewDevices.shared().beat.connect(self.update)
        self.setToolTip("Open %s's Controls page in Config" % device["name"])
        box = QVBoxLayout(self)
        box.setContentsMargins(10, HEAD + 6, 10, 6)
        box.setSpacing(4)
        row = QHBoxLayout()
        row.setSpacing(10)
        self.inputs = MeterGroup("In", "In")
        self.outputs = MeterGroup("Out", "Out")
        row.addWidget(self.inputs)
        row.addWidget(self.outputs)
        row.addStretch(1)
        box.addLayout(row)
        self.info = QLabel()
        box.addWidget(self.info)
        self.set_reading(None)

    def set_reading(self, reading):
        """Show a reading: Powersoft (unica) or L-Acoustics (lacoustics.amp_reading). A
        reading carries only what changed (meters several times a second, health every few
        seconds): the rest is kept from the readings before, so the temperature and state
        do not come and go."""
        d = self.device
        name = d["name"]
        if reading:
            self.live = True
        if reading is None:  # (what the scan found)
            ps = d.get("unica") or {}
            reading = {"health": ps.get("health") or {}, "standby": ps.get("standby")} \
                if ps else d.get("lacoustics") or {}
        self.kept = dict(getattr(self, "kept", {}), **{
            k: v for k, v in reading.items() if v not in (None, {}, []) and k != "meters"})
        if reading.get("meters"):
            self.kept_meters = reading["meters"]
        kept = self.kept
        meters = reading.get("meters") or {}
        kept_meters = getattr(self, "kept_meters", None) or {}
        health = (d.get("unica") or {}).get("health") or {}
        outs = len(kept_meters.get("outputs") or []) or len(health.get("temps") or []) \
            or len(self.outputs.bars) or 4
        ins = len(kept_meters.get("inputs") or []) or len(self.inputs.bars) or outs
        self.inputs.set_count(ins)
        self.outputs.set_count(outs)
        if meters:
            self.inputs.set_levels(meters.get("inputs") or [])
            self.outputs.set_levels(meters.get("outputs") or [])
        self.outputs.set_names({o.get("index"): o.get("name") or ""
                                for o in kept.get("outputs") or [] if isinstance(o, dict)})
        mains = None
        if d.get("unica") is not None or "health" in kept:
            health = kept.get("health") or {}
            problems = unica.problems(name, health) if health else []
            temps = [t for t in (health.get("temps") or []) + [health.get("psu_temp")]
                     if isinstance(t, (int, float))]
            if "mains" in health:
                mains = health["mains"] not in unica.MAINS
        else:
            problems = lacoustics.amp_problems(name, kept) if kept else []
            temp = kept.get("temperature")
            temps = [temp] if isinstance(temp, (int, float)) else []
            if "mains" in (kept.get("power") or {}):
                mains = bool(kept["power"]["mains"])
        severity, text = _worst(list(problems) + self.issues)
        self.key = severity if severity in ("error", "warning") else None
        state = text.split(": ", 1)[-1].capitalize() if text else "OK" if kept else "Not read"
        if kept.get("standby") and not text:
            state = "Standby"
        parts = [state, units.temp(max(temps)) if temps else "",
                 "" if mains is None else "Mains OK" if mains else "Mains fault"]
        self.info.setText("  ·  ".join(x for x in parts if x))
        self.info.setToolTip(text)
        c = _colors()
        self.info.setStyleSheet("color: %s; font-size: 11px;" % (
            c[self.key] if self.key else c["muted"]).name())
        self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.clicked.emit(self.device["id"])

    def paintEvent(self, _):
        c = _colors()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(r, 6, 6)
        p.fillPath(path, c["node_body"])
        if NewDevices.shared().has(self.device["id"]):  # just found: the tile flashes
            p.fillPath(path, NewDevices.tint(c["info"]))
        head_rect = QRectF(r.x(), r.y(), r.width(), HEAD)
        head = QPainterPath()
        head.addRoundedRect(head_rect, 6, 6)
        fill, ink = QBrush(c["node_head"]), _ink(c["node_head"])
        x = head_rect.x() + 10
        if self.tape and self.style == "split":
            # The cable tape across the title bar, split on the diagonal (as on the map).
            grad = QLinearGradient(head_rect.topLeft(),
                                   QPointF(head_rect.right(), head_rect.bottom() + 30))
            grad.setColorAt(0, self.tape[0])
            grad.setColorAt(0.64, self.tape[0])
            grad.setColorAt(0.6401, self.tape[-1])
            grad.setColorAt(1, self.tape[-1])
            fill, ink = QBrush(grad), _ink(self.tape[0])
        p.fillPath(head, fill)
        p.fillRect(QRectF(head_rect.x(), head_rect.bottom() - 8, head_rect.width(), 8), fill)
        if self.tape and self.style == "edge":
            p.save()
            p.setClipPath(path)
            band = head_rect.height() / len(self.tape)
            for i, color in enumerate(self.tape):
                p.fillRect(QRectF(head_rect.x(), head_rect.y() + i * band, 14, band), color)
            p.restore()
            x += 12
        p.setPen(QPen(c[self.key] if self.key else c["node_border"], 2 if self.key else 1))
        p.setBrush(Qt.NoBrush)
        p.drawPath(path)
        p.setPen(QPen(c["node_border"], 1))
        p.drawLine(QPointF(head_rect.x(), head_rect.bottom()),
                   QPointF(head_rect.right(), head_rect.bottom()))
        font = QFont(self.font())
        font.setPixelSize(12)
        font.setBold(True)
        p.setFont(font)
        p.setPen(ink)
        width = head_rect.right() - x - 6
        p.drawText(QRectF(x, head_rect.y() + 3, width, 15), Qt.AlignLeft | Qt.AlignVCenter,
                   p.fontMetrics().elidedText(self.device["name"], Qt.ElideRight, int(width)))
        font.setPixelSize(10)
        font.setBold(False)
        p.setFont(font)
        address = (self.device.get("ips") or [""])[0]
        sub = "  ·  ".join(x for x in (self.label, self.device.get("model") or "", address) if x)
        p.drawText(QRectF(x, head_rect.y() + 17, width, 13), Qt.AlignLeft | Qt.AlignVCenter,
                   p.fontMetrics().elidedText(sub, Qt.ElideRight, int(width)))


class FitView(QGraphicsView):
    """A page scaled to fill the window, as the map is zoomed to fit: larger in a large
    window (up to MAX_SCALE), smaller in a small one (down to MIN_SCALE, then scrolled)."""

    MIN_SCALE, MAX_SCALE = 0.6, 2.0

    def __init__(self, widget):
        super().__init__()
        self.setFrameShape(QFrame.NoFrame)
        self.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
        self.setAlignment(Qt.AlignHCenter | Qt.AlignTop)
        self.setScene(QGraphicsScene(self))
        self.widget = widget
        self.proxy = self.scene().addWidget(widget)
        self.scale_now = 1.0
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.fit)

    def changed(self):
        """Its contents changed: fit them again (once the layout has settled)."""
        self.timer.start(0)

    def _scale_for(self, size):
        room = self.viewport().size()
        if size.width() <= 0 or size.height() <= 0:
            return 1.0
        return min(room.width() / size.width(), room.height() / size.height())

    def fit(self):
        """Scale the page to fill the window; a page that can arrange itself
        (column_choices, set_column_max) takes the arrangement that can be shown largest."""
        if hasattr(self.widget, "column_choices"):
            best = None
            for n in self.widget.column_choices():
                self.widget.set_column_max(n)
                self.widget.layout().activate()
                scale = self._scale_for(self.widget.layout().sizeHint())
                if best is None or scale > best[0] + 0.01:
                    best = (scale, n)
            if best is not None:
                self.widget.set_column_max(best[1])
        self.widget.layout().activate()
        size = self.widget.layout().sizeHint()
        self.widget.resize(size)
        self.scene().setSceneRect(QRectF(0, 0, size.width(), size.height()))
        self.scale_now = max(self.MIN_SCALE, min(self.MAX_SCALE, self._scale_for(size)))
        self.resetTransform()
        self.scale(self.scale_now, self.scale_now)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.changed()


def amp_groups(amps, profile):
    """The amplifiers in groups as the PA is seen from FOH: ([top row], [second row]), each
    [(title, [device])], left to right. Top: the arrays (single-letter zones), stage right
    outward-first then stage left center-first; second: the other zones under their side;
    amplifiers the naming convention does not read last, in one group."""
    groups, other = {}, []
    for d in amps:
        read = colorcode.amp_label(d.get("original_name") or d["name"], profile)
        if not read or (read["spare"] and not read.get("zone_code")):
            other.append(d)
            continue
        groups.setdefault((read.get("zone_code") or "", read["side"]), []).append(d)
    rows = ([], [])
    for side in ("SR", None, "SL"):
        keys = sorted((k for k in groups if k[1] == side),
                      key=lambda k: colorcode.zone_rank(k[0]))
        if side == "SR":
            keys = keys[::-1]  # (outward is to the left)
        for key in keys:
            title = "  ·  ".join(x for x in key if x)
            row = rows[0] if len(key[0]) == 1 else rows[1]
            row.append((title, sorted(groups[key], key=lambda d: L.natural_key(d["name"])),
                        side))
    if other:
        rows[1].append(("Other", sorted(other, key=lambda d: L.natural_key(d["name"])), None))
    return rows


class AmpsView(QWidget):
    """The Amplifiers tab."""

    clicked = Signal(str)

    def __init__(self):
        super().__init__()
        self.tiles = {}  # {device id: AmpTile}, those not shown too (problems only)
        self.shown = set()  # (device ids)
        self.layout_key = None  # (the amplifiers and their places last laid out)
        self.grids = []  # [(a group's grid, its tiles)]
        self.column_max = COLUMN_MAX
        self.box = QVBoxLayout(self)
        self.box.setContentsMargins(0, 6, 0, 0)
        self.box.setSpacing(10)

    def column_choices(self):
        """The numbers of tiles in a column worth trying (FitView picks the one that fits
        the window best): 1 up to the largest group."""
        return range(1, max([len(t) for _, t in self.grids] + [1]) + 1)

    def set_column_max(self, column_max):
        """Lay every group out again in columns of `column_max` tiles."""
        self.column_max = column_max
        for grid, tiles in self.grids:
            place_tiles(grid, tiles, column_max)
            grid.invalidate()
            panel = grid.parentWidget()
            if panel is not None:
                panel.layout().invalidate()
                panel.updateGeometry()
        for i in range(self.box.count()):
            item = self.box.itemAt(i)
            if item.layout() is not None:
                item.layout().invalidate()
        self.box.invalidate()

    def show_amps(self, amps, profile, codes, style, problems_only, issues=None):
        """Show the amplifiers; True when the tiles were laid out again. When the same
        amplifiers come again in the same places (a new reading of the network), the tiles
        are kept and only their state is updated, so the page is not rebuilt or scaled
        again and the tiles keep their readings."""
        issues = issues or {}
        rows = amp_groups(amps, profile)
        key = (repr([[(t, [d["id"] for d in ds], side) for t, ds, side in row]
                     for row in rows]),
               repr(sorted((i, codes.get(i)) for i in (d["id"] for d in amps))),
               style, problems_only)
        if key == self.layout_key:
            for d in amps:
                tile = self.tiles[d["id"]]
                tile.device, tile.issues = d, list(issues.get(d["id"], ()))
                tile.set_reading({} if tile.live else None)  # (not the scan's older reading)
            if not problems_only or self.shown == {i for i, t in self.tiles.items() if t.key}:
                return False
        self.layout_key = key
        for tile in self.tiles.values():
            if tile.id not in self.shown:
                tile.deleteLater()  # (the shown ones go with their panels)
        while self.box.count():
            item = self.box.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
            elif item.layout():
                _clear(item.layout())
        self.tiles = {}
        self.shown = set()
        self.grids = []
        for row in rows:
            if not row:
                continue
            line = QHBoxLayout()
            line.setSpacing(10)
            sides = [g[2] for g in row]
            for n, (title, devices, side) in enumerate(row):
                if n and sides[n - 1] != "SL" and side == "SL":
                    line.addSpacing(CENTER_GAP)  # (the center of the stage)
                tiles = []
                for d in devices:
                    tile = AmpTile(d, codes.get(d["id"]), style, issues.get(d["id"], ()))
                    tile.clicked.connect(self.clicked)
                    self.tiles[d["id"]] = tile
                    if not problems_only or tile.key:
                        tiles.append(tile)
                        self.shown.add(d["id"])
                    else:  # (kept, not shown: read, so its problems are counted)
                        tile.setParent(self)
                        tile.hide()
                if tiles:
                    panel, grid = _group(title, tiles, self.column_max)
                    self.grids.append((grid, tiles))
                    line.addWidget(panel, 0, Qt.AlignTop)
            line.addStretch(1)
            self.box.addLayout(line)
        self.box.addStretch(1)
        return True


def _clear(layout):
    while layout.count():
        item = layout.takeAt(0)
        if item.widget():
            item.widget().deleteLater()
        elif item.layout():
            _clear(item.layout())


def place_tiles(grid, tiles, column_max):
    """A group's tiles in columns of `column_max`, in rack order down each column."""
    for tile in tiles:
        grid.removeWidget(tile)
    for i, tile in enumerate(tiles):
        grid.addWidget(tile, i % column_max, i // column_max)


def _group(title, tiles, column_max=COLUMN_MAX):
    """A zone's amplifiers under its title, in columns of `column_max`; returns (the panel,
    its grid)."""
    panel = Panel()
    box = QVBoxLayout(panel)
    box.setContentsMargins(10, 8, 10, 10)
    box.setSpacing(6)
    heading = QLabel(title)
    heading.setStyleSheet("font-weight: 600;")
    box.addWidget(heading)
    grid = QGridLayout()
    grid.setSpacing(6)
    place_tiles(grid, tiles, column_max)
    box.addLayout(grid)
    box.addStretch(1)
    return panel, grid


class Table(QWidget):
    """A list of devices as a grid: a header row, then a row each, the first column bold;
    a problem cell in its severity's color. Click a row's name: `clicked(device id)`."""

    clicked = Signal(str)

    def __init__(self):
        super().__init__()
        self.box = QVBoxLayout(self)
        self.box.setContentsMargins(0, 6, 0, 0)
        self.grid = None
        self.flash = LabelFlash(lambda: _colors()["info"], self)

    def show_rows(self, headers, rows):
        """rows: [(device id, [cell text], {column: severity})]."""
        if self.grid is not None:
            _clear(self.grid)
            self.box.removeItem(self.grid)
        _clear(self.box)
        c = _colors()
        self.grid = QGridLayout()
        self.grid.setHorizontalSpacing(28)
        self.grid.setVerticalSpacing(8)
        for i, text in enumerate(headers):
            label = QLabel(text)
            label.setStyleSheet("color: %s; font-weight: 600;" % c["muted"].name())
            self.grid.addWidget(label, 0, i)
        flashing = {}
        for r, (item_id, cells, marks) in enumerate(rows, 1):
            for i, text in enumerate(cells):
                label = QLabel(text if len(text) <= STATUS_MAX else
                               text[:STATUS_MAX - 1].rstrip() + "…")
                if len(text) > STATUS_MAX:
                    label.setToolTip(text)
                style = []
                if i == 0:
                    style.append("font-weight: 600;")
                    if item_id:
                        label.setCursor(Qt.PointingHandCursor)
                        label.setToolTip("Open its page in Config")
                        label.mousePressEvent = (lambda _e, item_id=item_id:
                                                 self.clicked.emit(item_id))
                if marks.get(i) in ("error", "warning"):
                    style.append("color: %s;" % c[marks[i]].name())
                label.setStyleSheet(" ".join(style))
                self.grid.addWidget(label, r, i)
                flashing.setdefault(item_id, []).append(label)
        self.grid.setColumnStretch(len(headers), 1)
        self.box.addLayout(self.grid)
        self.flash.set(flashing)  # (a device just found: its row flashes)
        self.box.addStretch(1)


class MonitoringPage(QWidget):
    """The Monitoring page: a tab per device type (TABS)."""

    deviceActivated = Signal(str)  # a device or switch id: its Controls page in Config

    def __init__(self, wireless_page):
        super().__init__()
        self.model = None
        self.profile = None
        self.codes = {}
        self.style = "split"
        self.lives = []
        self._current = 0
        self.ps_login = lambda ip: ("powersoft", "powersoft")
        self.la_logins = lambda ip: []
        self.bridge = _Bridge()
        self.bridge.reading.connect(self._reading)
        box = QVBoxLayout(self)
        box.setContentsMargins(14, 10, 14, 10)
        box.setSpacing(8)
        top = QHBoxLayout()
        top.addWidget(QLabel("Show"))
        self.show_box = QComboBox()
        self.show_box.addItem("All Devices", False)
        self.show_box.addItem("Problems Only", True)
        self.show_box.currentIndexChanged.connect(lambda _=None: self.refresh())
        top.addWidget(self.show_box)
        top.addSpacing(10)
        self.tabs = Segmented([(t, "") for t in TABS], 0)
        self.tabs.set_ring()
        self.tabs.changed.connect(self._tab)
        top.addWidget(self.tabs)
        top.addStretch(1)
        self.count = QLabel()
        top.addWidget(self.count)
        box.addLayout(top)
        self.stack = QStackedWidget()
        self.amps = AmpsView()
        self.amps.clicked.connect(self.deviceActivated)
        self.amps_empty = EmptyState("No amplifiers", "Powersoft and L-Acoustics amplifiers "
                                     "show here after a scan finds them.")
        self.wireless = wireless_page
        self.tables = {name: Table() for name in TABS[2:]}
        for table in self.tables.values():
            table.clicked.connect(self.deviceActivated)
        self.amps_view = FitView(self.amps)
        for widget in (self.amps_view, self.amps_empty, self.wireless,
                       *[self._scroll(t) for t in self.tables.values()]):
            self.stack.addWidget(widget)
        box.addWidget(self.stack, 1)
        self.note = QLabel("Click a device to open its Controls page in Config")
        self.note.setStyleSheet("color: %s;" % _colors()["muted"].name())
        box.addWidget(self.note)
        self._tab(0)

    def _scroll(self, widget):
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        scroll.setWidget(widget)
        return scroll

    # --- the model -------------------------------------------------------------------------

    def set_model(self, model, profile=None, codes=None, style="split"):
        """A new map: its devices, the naming profile (zones and sides), the amplifiers'
        cable tape ({device id: {"tape": [hex], "label"}}) and the tape style."""
        self.model, self.profile, self.codes = model, profile, codes or {}
        self.style = style if style in dict(TAPE_STYLES) else "split"
        self.refresh()

    def amplifiers(self):
        return [d for d in (self.model or {}).get("devices") or []
                if d.get("unica") is not None or d.get("lacoustics") or
                d.get("kind") == "amplifier" or (d.get("role") or "").lower() == "amplifier"]

    def refresh(self):
        """Fill every tab again from the model."""
        problems_only = bool(self.show_box.currentData())
        issues = {}
        for issue in (self.model or {}).get("issues") or []:
            for key in ("device", "switch"):
                if issue.get(key):
                    issues.setdefault(issue[key], []).append((issue["severity"],
                                                              issue["text"]))
        amps = self.amplifiers()
        laid_out = self.amps.show_amps(amps, self.profile, self.codes, self.style,
                                       problems_only, issues)
        if laid_out:
            self.amps_view.changed()
        self.tables["Intercom"].show_rows(*self._intercom(problems_only))
        self.tables["Dante"].show_rows(*self._dante(issues, problems_only))
        self.tables["Switches"].show_rows(*self._switches(issues, problems_only))
        amp_ids = set(self.amps.tiles)
        bad = sum(1 for tile in self.amps.tiles.values() if tile.key)
        bad += sum(1 for k, i in issues.items()
                   if k not in amp_ids and _worst(i)[0] in ("error", "warning"))
        self.count.setText("%d problem%s" % (bad, "" if bad == 1 else "s") if bad else
                           "No problems")
        self.count.setStyleSheet("color: %s;" % _colors()["warning" if bad else
                                                          "muted"].name())
        if laid_out:  # (the same amplifiers: their live readings go on)
            self._tab(self._current)

    def _intercom(self, problems_only):
        rows = []
        for d in sorted((self.model or {}).get("devices") or [],
                        key=lambda d: L.natural_key(d["name"])):
            data = d.get("comms")
            if not data:
                continue
            found = comms.problems(d["name"], data)
            severity, text = _worst(found)
            if problems_only and severity not in ("error", "warning"):
                continue
            rows.append((d["id"], [d["name"], d.get("model") or data.get("system") or "",
                                   (d.get("ips") or [""])[0],
                                   "%d" % len(data.get("beltpacks") or []),
                                   text.split(": ", 1)[-1] if text else "OK"],
                         {4: severity}))
        return ["Device", "Model", "Address", "Beltpacks", "Status"], rows

    def _dante(self, issues, problems_only):
        flows = (self.model or {}).get("flows") or []
        rows = []
        for d in sorted((self.model or {}).get("devices") or [],
                        key=lambda d: L.natural_key(d["name"])):
            if not d.get("dante"):
                continue
            severity, text = _worst(issues.get(d["id"]))
            if problems_only and severity not in ("error", "warning"):
                continue
            role = ((d.get("clock") or {}).get("role") or "").capitalize()
            latency = d.get("latency_ms")
            tx = sum(1 for f in flows if f.get("tx") == d["id"])
            rx = sum(1 for f in flows if f.get("rx") == d["id"])
            rows.append((d["id"], [d["name"], role or "—",
                                   "%g ms" % latency if latency is not None else "—",
                                   "%d tx  ·  %d rx" % (tx, rx),
                                   text if text else "OK"], {4: severity}))
        return ["Device", "Clock", "Latency", "Flows", "Status"], rows

    def _switches(self, issues, problems_only):
        rows = []
        for s in sorted((self.model or {}).get("switches") or [],
                        key=lambda s: L.natural_key(s["name"])):
            severity, text = _worst(issues.get(s["id"]))
            if problems_only and severity not in ("error", "warning"):
                continue
            ports = s.get("ports") or {}
            ports = list(ports.values()) if isinstance(ports, dict) else ports
            up = sum(1 for p in ports if p.get("up"))
            errors = sum((p.get("in_errors") or 0) + ((p.get("stats") or {}).get("out_errors")
                                                      or 0) for p in ports)
            cpu = (s.get("health") or {}).get("cpu")
            rows.append((s["id"], [s["name"], s.get("ip") or "", "%d of %d up" % (up, len(ports)),
                                   "%d" % errors, "" if cpu is None else "%d %%" % cpu,
                                   text if text else "OK"],
                         {3: "error" if errors else None, 5: severity}))
        return ["Switch", "Address", "Ports", "Errors", "CPU", "Status"], rows

    # --- tabs and live readings ------------------------------------------------------------

    def _tab(self, index):
        self._current = index
        name = TABS[index]
        if name == "Amplifiers":
            self.stack.setCurrentIndex(0 if self.amps.tiles else 1)
        elif name == "Wireless":
            self.stack.setCurrentIndex(2)
        else:
            self.stack.setCurrentIndex(3 + TABS.index(name) - 2)
        self.note.setVisible(name != "Wireless")
        self._start()

    def show_tab(self, name):
        """Show a tab by name ("Wireless")."""
        self.tabs.buttons[TABS.index(name)].setChecked(True)
        self._tab(TABS.index(name))

    def showEvent(self, event):
        super().showEvent(event)
        self._start()

    def hideEvent(self, event):
        super().hideEvent(event)
        self._stop()

    def _start(self):
        """Read the amplifiers live while the Amplifiers tab is shown."""
        self._stop()
        if not self.isVisible() or TABS[self._current] != "Amplifiers":
            return
        for device_id, tile in self.amps.tiles.items():
            d = tile.device
            emit = (lambda r, device_id=device_id: self.bridge.reading.emit((device_id, r)))
            if d.get("unica") is not None:
                ip = d["unica"].get("ip") or (d.get("ips") or [None])[0]
                if ip:
                    live = unica.Live(ip, self.ps_login(ip), len(tile.outputs.bars), emit,
                                      every=0.2, full=10.0)
                    live.start()
                    self.lives.append(live)
            elif d.get("lacoustics"):
                ip = d["lacoustics"].get("ip") or (d.get("ips") or [None])[0]
                if ip:
                    live = lacoustics.Live(ip, self.la_logins(ip), emit, every=0.5, full=10.0)
                    live.start()
                    self.lives.append(live)

    def _stop(self):
        for live in self.lives:
            live.stop()
        self.lives = []

    def _reading(self, item):
        device_id, reading = item
        tile = self.amps.tiles.get(device_id)
        if tile is not None and self.lives:
            tile.set_reading(reading)
