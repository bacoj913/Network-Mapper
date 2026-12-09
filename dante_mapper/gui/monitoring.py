"""Monitoring: the whole network at a glance, by device type. Each device's own pages stay in
Config; a click on a device here opens its Controls page there.

Tabs:

    Amplifiers  each amplifier as a tile with a title bar like the map's switches (its cable
                tape as a diagonal split or down the left edge: Settings → PA View →
                Monitoring Tape), its output meters, its state and temperature. Laid out as
                the PA is seen from FOH: stage right on the left, stage left on the right, the
                first zone (A) nearest the center and the others outward; zones that are not
                arrays (subs, fills, delays) in a second row under their side. The zones and
                sides come from the company profile's naming convention.
    Wireless    every receiver's channels (wirelessmonitor.MonitorPage).
    Intercom    every intercom system: its state and problems.
    Dante       every Dante device: clock, latency, flows and problems.
    Switches    every switch: ports up, errors, CPU and its worst problem.

Amplifiers and receivers are read live only while their tab is shown."""

from PySide6.QtCore import QObject, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QComboBox, QGridLayout, QHBoxLayout, QLabel, QScrollArea,
                               QStackedWidget, QVBoxLayout, QWidget)

from .. import colorcode, comms, lacoustics, layout as L, unica, units
from . import theme
from .glensoundview import Meter, Panel
from .widgets import EmptyState, LabelFlash, NewDevices, Segmented

TABS = ("Amplifiers", "Wireless", "Intercom", "Dante", "Switches")
TAPE_STYLES = (("split", "Split (Diagonal)"), ("edge", "Edge"))
HEAD = 34  # an amplifier tile's title bar
TILE_W, TILE_H = 184, 124
METER_H = 50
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


class AmpTile(QWidget):
    """One amplifier: a title bar (its name, cable tape label and model), its output meters,
    and its state and temperature. Click: its Controls page in Config."""

    clicked = Signal(str)

    def __init__(self, device, code, style, issues=()):
        super().__init__()
        self.device, self.style = device, style
        self.issues = list(issues)  # [(severity, text)]: the scan's problems for it
        self.tape = [QColor(c) for c in (code or {}).get("tape") or []]
        self.label = (code or {}).get("label") or ""
        self.key = None
        self.setFixedSize(TILE_W, TILE_H)
        self.setCursor(Qt.PointingHandCursor)
        NewDevices.shared().beat.connect(self.update)
        self.setToolTip("Open %s's Controls page in Config" % device["name"])
        box = QVBoxLayout(self)
        box.setContentsMargins(10, HEAD + 6, 10, 6)
        box.setSpacing(4)
        self.row = QHBoxLayout()
        self.row.setSpacing(3)
        self.meters = []
        box.addLayout(self.row)
        self.info = QLabel()
        box.addWidget(self.info)
        self.set_reading(None)

    def _outputs(self, count):
        while len(self.meters) < count:
            meter = Meter(METER_H)
            meter.setFixedSize(9, METER_H)
            self.row.addWidget(meter)
            self.meters.append(meter)
        if self.row.count() == len(self.meters):
            self.row.addStretch(1)

    def set_reading(self, reading):
        """Show a reading: Powersoft (unica) or L-Acoustics (lacoustics.amp_reading)."""
        d = self.device
        name = d["name"]
        if reading is None:  # (what the scan found)
            ps = d.get("unica") or {}
            reading = {"health": ps.get("health") or {}} if ps else d.get("lacoustics") or {}
        levels = (reading.get("meters") or {}).get("outputs") or []
        count = len(levels) or len(((d.get("unica") or {}).get("health") or {}).get("temps")
                                   or []) or 4
        self._outputs(count)
        for n, meter in enumerate(self.meters):
            meter.set_level(levels[n] if n < len(levels) else None)
        if d.get("unica") is not None or "health" in reading:
            health = reading.get("health") or {}
            problems = unica.problems(name, health) if health else []
            temps = [t for t in (health.get("temps") or []) + [health.get("psu_temp")]
                     if isinstance(t, (int, float))]
        else:
            problems = lacoustics.amp_problems(name, reading) if reading else []
            temp = reading.get("temperature")
            temps = [temp] if isinstance(temp, (int, float)) else []
        severity, text = _worst(list(problems) + self.issues)
        self.key = severity if severity in ("error", "warning") else None
        state = text.split(": ", 1)[-1].capitalize() if text else "OK" if reading else "Not read"
        temp_text = units.temp(max(temps)) if temps else ""
        self.info.setText("  ·  ".join(x for x in (state, temp_text) if x))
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
        sub = "  ·  ".join(x for x in (self.label, self.device.get("model") or "") if x)
        p.drawText(QRectF(x, head_rect.y() + 17, width, 13), Qt.AlignLeft | Qt.AlignVCenter,
                   p.fontMetrics().elidedText(sub, Qt.ElideRight, int(width)))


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
        self.tiles = {}
        self.box = QVBoxLayout(self)
        self.box.setContentsMargins(0, 6, 0, 0)
        self.box.setSpacing(10)

    def show_amps(self, amps, profile, codes, style, problems_only, issues=None):
        while self.box.count():
            item = self.box.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
            elif item.layout():
                _clear(item.layout())
        self.tiles = {}
        for row in amp_groups(amps, profile):
            if not row:
                continue
            line = QHBoxLayout()
            line.setSpacing(10)
            sides = [g[2] for g in row]
            for n, (title, devices, side) in enumerate(row):
                if n and sides[n - 1] != "SL" and side == "SL":
                    line.addStretch(1)  # (the center of the stage)
                tiles = []
                for d in devices:
                    tile = AmpTile(d, codes.get(d["id"]), style,
                                   (issues or {}).get(d["id"], ()))
                    tile.clicked.connect(self.clicked)
                    self.tiles[d["id"]] = tile
                    if not problems_only or tile.key:
                        tiles.append(tile)
                    else:
                        tile.deleteLater()
                if tiles:
                    line.addWidget(_group(title, tiles), 0, Qt.AlignTop)
            if "SL" not in sides:
                line.addStretch(1)
            self.box.addLayout(line)
        self.box.addStretch(1)


def _clear(layout):
    while layout.count():
        item = layout.takeAt(0)
        if item.widget():
            item.widget().deleteLater()
        elif item.layout():
            _clear(item.layout())


def _group(title, tiles):
    """A zone's amplifiers under its title, in columns of COLUMN_MAX."""
    panel = Panel()
    box = QVBoxLayout(panel)
    box.setContentsMargins(10, 8, 10, 10)
    box.setSpacing(6)
    heading = QLabel(title)
    heading.setStyleSheet("font-weight: 600;")
    box.addWidget(heading)
    grid = QGridLayout()
    grid.setSpacing(6)
    for i, tile in enumerate(tiles):
        grid.addWidget(tile, i % COLUMN_MAX, i // COLUMN_MAX)
    box.addLayout(grid)
    box.addStretch(1)
    return panel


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
        for widget in (self._scroll(self.amps), self.amps_empty, self.wireless,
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
        self.amps.show_amps(amps, self.profile, self.codes, self.style, problems_only, issues)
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
                    live = unica.Live(ip, self.ps_login(ip), len(tile.meters), emit,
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
