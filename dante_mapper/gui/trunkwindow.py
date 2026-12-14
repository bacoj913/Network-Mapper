"""Trunk Mode (Settings → Beta): the Trunk Addresses window, an address's details sheet, and
the controller that applies the list in the background and logs each step.

The address table is laid out like QLab's Network Outputs: one row per address, with a menu
in each cell that has choices. Its columns are fitted to the window by tablefit (text that
does not fit is elided, with the full text in a tooltip), and its row heights follow the text
size, so it scales as the other tables do.
"""

import ipaddress
import json
import threading

from PySide6.QtCore import QEvent, QObject, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (QColor, QCursor, QIcon, QKeySequence, QPainter, QPixmap,
                           QShortcut)
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QComboBox, QDialog, QFileDialog,
                               QFrame, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QMenu, QMessageBox, QPushButton, QSpinBox,
                               QStackedWidget, QStyle, QStyledItemDelegate, QStyleOptionViewItem,
                               QTableWidget, QTableWidgetItem, QToolTip, QVBoxLayout, QWidget)

from .. import company, trunk
from . import tablefit, theme
from .settingsdialog import _note

(C_ON, C_IP, C_VLAN, C_NAME, C_TYPE, C_IF, C_VIF, C_CONF, C_MASK, C_ROUTER,
 C_STATUS) = range(11)
COLUMNS = ("On", "IP Address", "VLAN", "Name", "Type", "Physical Interface", "VLAN Interface",
           "Configure IPv4", "Subnet Mask", "Router", "Status")
STATUS_BUTTONS = (("info", "ⓘ", "Details"), ("remove", "⊗", "Remove"))  # (at its right end)
_COMBO_SPACE = []  # (measured once: combo_space)


def combo_space():
    """The width a drop-down (or a menu button) needs beyond its text: its frame, padding and
    arrow, measured on a real one in this style, so it is right on macOS, Windows and Linux
    alike (macOS's drop-downs are wider than the others')."""
    if not _COMBO_SPACE:
        sample = "M" * 10
        widths = []
        for editable in (False, True):
            box = QComboBox()
            box.setEditable(editable)
            box.addItem(sample)
            widths.append(box.sizeHint().width() - box.fontMetrics().horizontalAdvance(sample))
            box.deleteLater()
        button = QPushButton(sample)
        button.setMenu(QMenu(button))
        widths.append(button.sizeHint().width() -
                      button.fontMetrics().horizontalAdvance(sample))
        button.deleteLater()
        _COMBO_SPACE.append(max(34, *widths) + 4)
    return _COMBO_SPACE[0]


class _WheelScrolls(QObject):
    """Sends the wheel over a closed table drop-down to the table, so scrolling the list
    does not change the drop-down it passes over."""

    def eventFilter(self, obj, event):
        if event.type() != QEvent.Wheel or obj.view().isVisible():
            return False
        w = obj.parentWidget()
        while w is not None and not isinstance(w, QAbstractItemView):
            w = w.parentWidget()
        if w is not None:
            QApplication.sendEvent(w.viewport(), event)
        return True


WHEEL_SCROLLS = _WheelScrolls()


SEVERITY_COLOR = {"error": "error", "warning": "warning", "ok": "text", "info": "muted"}


def known_vlans(vlan_labels, company_data=None):
    """{VLAN ID: {"label", "color", "usage"}} from Settings → Switches → VLANs (its JSON text)
    and the company profile; your own entry replaces the profile's."""
    out = {}
    for vid, info in ((company_data or {}).get("vlan_info") or {}).items():
        if str(vid).isdigit():
            out[int(vid)] = dict(info)
    try:
        own = json.loads(vlan_labels or "{}")
    except ValueError:
        own = {}
    for vid, value in (own or {}).items():
        if str(vid).isdigit():
            out[int(vid)] = company.vlan_entry(value)
    return out


_SWATCHES = {}


def swatch(color, size=12):
    """A small square of a color, for menus and cells (an empty icon for no color). Made once
    for each color and kept."""
    key = (color or "", size)
    if key not in _SWATCHES:
        _SWATCHES[key] = _swatch(color, size)
    return _SWATCHES[key]


def _swatch(color, size):
    pix = QPixmap(size * 2, size * 2)
    pix.setDevicePixelRatio(2)
    pix.fill(Qt.transparent)
    c = QColor(color or "")
    if c.isValid():
        with QPainter(pix) as p:
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(QColor(0, 0, 0, 90))
            p.setBrush(c)
            p.drawRoundedRect(1, 1, size - 2, size - 2, 2, 2)
    return QIcon(pix)


def vlan_text(vid, vlans):
    """"101  Dante Primary" for the VLAN menu."""
    label = (vlans.get(vid) or {}).get("label")
    return "%d  %s" % (vid, label) if label else str(vid)


# --- Cell editors ----------------------------------------------------------------------------

def only_default(dialog, ok):
    """Make `ok` the dialog's one default button: a button that has had focus is otherwise
    drawn as the default too on macOS, and Return would press it."""
    for button in dialog.findChildren(QPushButton):
        button.setAutoDefault(button is ok)
        button.setDefault(button is ok)


def fit_list(box):
    """Make a drop-down's open list as wide as its longest entry (with its color swatch and
    a scroll bar), however narrow the box is: the entries are never shortened."""
    metrics = box.view().fontMetrics()
    widest = max((metrics.horizontalAdvance(box.itemText(n)) for n in range(box.count())),
                 default=0)
    icon = box.iconSize().width() + 8 if any(
        not box.itemIcon(n).isNull() for n in range(box.count())) else 0
    box.view().setMinimumWidth(widest + icon + 48)  # (margins, check mark, scroll bar)


class ComboDelegate(QStyledItemDelegate):
    """A drop-down in a cell, open all the time (a persistent editor). `choices(row)` gives
    [(text, value, icon or None)]; `editable`: text can be typed (the VLAN column)."""

    def __init__(self, window, choices, editable=False):
        super().__init__(window.table)
        self.window, self.choices, self.editable = window, choices, editable
        self._widest = {}

    def sizeHint(self, option, index):
        size = super().sizeHint(option, index)
        choices = self.choices(index.row())
        key = (id(choices), len(choices))
        if key not in self._widest:  # (measured once for each list of choices)
            texts = [t for t, _v, _i in choices] or [index.data() or ""]
            self._widest = {key: max(option.fontMetrics.horizontalAdvance(t) for t in texts)}
        widest = self._widest[key]
        return QSize(widest + combo_space() + 18,
                     max(size.height(), option.fontMetrics.height() + 12))

    def createEditor(self, parent, option, index):
        box = QComboBox(parent)
        box.setEditable(self.editable)
        box.setFocusPolicy(Qt.StrongFocus)
        box.installEventFilter(WHEEL_SCROLLS)
        for text, value, icon in self.choices(index.row()):
            if icon is not None:
                box.addItem(icon, text, value)
            else:
                box.addItem(text, value)
        if self.editable:
            box.setInsertPolicy(QComboBox.NoInsert)
            box.lineEdit().editingFinished.connect(lambda: self.commitData.emit(box))

            def chosen(n):
                self.commitData.emit(box)
                value = box.itemData(n)
                box.setEditText(str(value))  # (the box shows the number; its list, the labels)
            box.activated.connect(chosen)
        else:
            box.activated.connect(lambda _n: self.commitData.emit(box))
        fit_list(box)
        return box

    def setEditorData(self, box, index):
        value = index.data(Qt.UserRole)
        n = box.findData(value)
        if n >= 0:
            box.setCurrentIndex(n)
        elif self.editable:
            box.setCurrentIndex(-1)
        if self.editable:
            box.setEditText(index.data() or "")
            box.lineEdit().setCursorPosition(0)

    def setModelData(self, box, model, index):
        if self.editable:
            text = box.currentText().strip()
            n = box.currentIndex()
            value = box.itemData(n) if n >= 0 and box.itemText(n) == text else \
                _vlan_number(text)
        else:
            value = box.currentData()
        self.window.set_cell(index.row(), index.column(), value)

    def updateEditorGeometry(self, editor, option, index):
        editor.setGeometry(option.rect.adjusted(2, 2, -2, -2))


class StatusDelegate(QStyledItemDelegate):
    """The Status cell: its text, then ⓘ (Details) and ⊗ (Remove) at its right end."""

    def __init__(self, window):
        super().__init__(window.table)
        self.window = window

    @staticmethod
    def button_width(metrics):
        return max(metrics.horizontalAdvance(g) for _k, g, _t in STATUS_BUTTONS) + 10

    def buttons(self, rect, metrics):
        """[(key, glyph, tooltip, QRect)], right to left from the cell's right end."""
        w = self.button_width(metrics)
        out, right = [], rect.right() - 2
        for key, glyph, tip in reversed(STATUS_BUTTONS):
            out.insert(0, (key, glyph, tip, QRect(right - w + 1, rect.top(), w, rect.height())))
            right -= w
        return out

    def hit(self, rect, metrics, x):
        """The button at x in a cell drawn in `rect` ("info", "remove"), or None."""
        for key, _g, _t, area in self.buttons(rect, metrics):
            if area.left() <= x <= area.right():
                return key
        return None

    def sizeHint(self, option, index):
        size = super().sizeHint(option, index)
        return QSize(size.width() + 2 * self.button_width(option.fontMetrics) + 4,
                     size.height())

    def paint(self, painter, option, index):
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        text = opt.text
        opt.text = ""
        style = opt.widget.style() if opt.widget else None
        if style is not None:
            style.drawControl(QStyle.CE_ItemViewItem, opt, painter, opt.widget)
        metrics = opt.fontMetrics
        buttons = self.buttons(opt.rect, metrics)
        room = opt.rect.adjusted(4, 0, -(opt.rect.right() - buttons[0][3].left() + 4), 0)
        painter.save()
        painter.setFont(opt.font)
        fg = index.data(Qt.ForegroundRole)
        painter.setPen(fg.color() if hasattr(fg, "color") else opt.palette.text().color())
        painter.drawText(room, Qt.AlignLeft | Qt.AlignVCenter,
                         metrics.elidedText(text, Qt.ElideRight, room.width()))
        painter.setPen(self.window.colors["text"])
        for _key, glyph, _tip, area in buttons:
            painter.drawText(area, Qt.AlignCenter, glyph)
        painter.restore()

    def helpEvent(self, event, view, option, index):
        """Over ⓘ or ⊗: what it does; elsewhere: the status in full."""
        key = self.hit(option.rect, option.fontMetrics, event.pos().x())
        tip = next((t for k, _g, t in STATUS_BUTTONS if k == key), None)
        if tip is not None:
            QToolTip.showText(event.globalPos(), tip, view)
            return True
        return super().helpEvent(event, view, option, index)


class TypeDelegate(QStyledItemDelegate):
    """The Type cell: a button with a menu grouped like QLab's (Audio, Lighting …)."""

    def __init__(self, window):
        super().__init__(window.table)
        self.window = window
        self._widest = None

    def sizeHint(self, option, index):
        size = super().sizeHint(option, index)
        if self._widest is None:  # (measured once)
            widest = max(option.fontMetrics.horizontalAdvance(t) for _c, items in trunk.TYPES
                         for t in items)
            self._widest = min(widest, option.fontMetrics.horizontalAdvance("M" * 13))
        return QSize(self._widest + combo_space() + 18,
                     max(size.height(), option.fontMetrics.height() + 12))

    def createEditor(self, parent, option, index):
        button = QPushButton(parent)
        button.setAutoDefault(False)  # (Return presses OK, not the focused cell's button)
        button.setObjectName("trunkType")
        button.setStyleSheet("text-align: left; padding: 2px 8px;")
        menu = QMenu(button)
        row = index.row()

        def pick(value):
            self.window.set_cell(row, C_TYPE, value)
            self._label(button, value or "None")
        menu.addAction("None", lambda: pick(""))
        menu.addSeparator()
        for category, items in trunk.TYPES:
            sub = menu.addMenu(category)
            for item in items:
                action = sub.addAction(item, lambda v=item: pick(v))
                action.setCheckable(True)
                action.setChecked(item == index.data(Qt.UserRole))
        button.setMenu(menu)
        return button

    def setEditorData(self, button, index):
        self._label(button, index.data(Qt.UserRole) or "None")

    def _label(self, button, text):
        """The button's text, elided to its width (the full text in its tooltip)."""
        button.setProperty("full", text)
        room = button.width() - combo_space() - 4
        button.setText(button.fontMetrics().elidedText(text, Qt.ElideRight, max(room, 10)))
        button.setToolTip(text)

    def setModelData(self, button, model, index):
        pass  # (set by the menu)

    def updateEditorGeometry(self, editor, option, index):
        editor.setGeometry(option.rect.adjusted(2, 2, -2, -2))
        self._label(editor, editor.property("full") or index.data(Qt.UserRole) or "None")


def _pair(*widgets):
    """Controls side by side in one row of a group."""
    box = QWidget()
    h = QHBoxLayout(box)
    h.setContentsMargins(0, 0, 0, 0)
    h.setSpacing(6)
    for w in widgets:
        h.addWidget(w)
    return box


def _group(rows, colors):
    """A rounded group of label / value rows, as macOS's settings sheets show them. `rows`:
    [(label, widget or text)]."""
    frame = QFrame()
    frame.setObjectName("trunkGroup")
    frame.setStyleSheet("#trunkGroup { background: %s; border-radius: 8px; }" %
                        colors["panel"].name())
    v = QVBoxLayout(frame)
    v.setContentsMargins(12, 2, 12, 2)
    v.setSpacing(0)
    for n, (label, value) in enumerate(rows):
        if n:
            line = QFrame()
            line.setFixedHeight(1)
            line.setStyleSheet("background: %s;" % colors["border"].name())
            v.addWidget(line)
        h = QHBoxLayout()
        h.setContentsMargins(0, 6, 0, 6)
        h.addWidget(QLabel(label))
        h.addStretch(1)
        if isinstance(value, QWidget):
            h.addWidget(value)
        else:
            text = QLabel(value)
            text.setObjectName("emptyDetail")
            text.setTextInteractionFlags(Qt.TextSelectableByMouse)
            h.addWidget(text)
        v.addLayout(h)
    return frame


# --- The details sheet -------------------------------------------------------------------------

class DetailsDialog(QDialog):
    """One address's settings, laid out like macOS Network → Details: TCP/IP, DNS and
    Hardware on the left, each one's settings on the right. OK writes them into the row."""

    PAGES = ("TCP/IP", "DNS", "Hardware")

    def __init__(self, parent, row, context):
        super().__init__(parent)
        self.row = dict(row)
        self.context = context
        self.setWindowTitle("VLAN %s Details" % (row.get("vlan") or ""))
        colors = theme.colors(theme.is_dark())
        self.colors = colors
        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 10, 14, 12)
        body = QHBoxLayout()
        body.setSpacing(16)
        # The sidebar, as macOS's: the VLAN and its state at the top, then the pages.
        side = QFrame()
        side.setObjectName("trunkSide")
        side.setStyleSheet("#trunkSide { background: %s; border-radius: 8px; }"
                           % colors["panel"].name())
        side.setFixedWidth(max(200, self.fontMetrics().horizontalAdvance("M" * 13)))
        sv = QVBoxLayout(side)
        sv.setContentsMargins(10, 12, 10, 10)
        sv.setSpacing(2)
        title = QLabel("VLAN %s" % (row.get("vlan") or "?"))
        font = title.font()
        font.setPointSizeF(font.pointSizeF() * 1.15)
        font.setBold(True)
        title.setFont(font)
        sv.addWidget(title)
        parts = (row.get("name") or "No Name", row.get("interface") or "")
        sub = QLabel(" · ".join(x for x in parts if x))
        sub.setStyleSheet("color: %s;" % colors["muted"].name())
        sv.addWidget(sub)
        severity, text = context.get("status") or ("info", "")
        color = (colors["ok"] if severity == "ok" else
                 colors[SEVERITY_COLOR.get(severity, "muted")]).name()
        word = {"ok": "No problems", "warning": "Warning", "error": "Problem"}.get(severity)
        dot = QLabel("<span style='color: %s'>●</span> %s" % (color, word or "Not checked"))
        dot.setStyleSheet("color: %s;" % colors["muted"].name())
        sv.addWidget(dot)
        sv.addSpacing(10)
        self.list = QListWidget()
        self.list.setObjectName("trunkPages")
        self.list.setStyleSheet(
            "QListWidget#trunkPages { background: transparent; border: none; outline: none; }"
            " QListWidget#trunkPages::item { padding: 0 8px; border-radius: 6px; }"
            " QListWidget#trunkPages::item:selected { background: %s; color: %s; }"
            % (colors["accent"].name(), colors["accent_text"].name()))
        for name in self.PAGES:
            item = QListWidgetItem(name)
            item.setSizeHint(QSize(0, self.fontMetrics().height() + 12))
            self.list.addItem(item)
        sv.addWidget(self.list, 1)
        body.addWidget(side)
        right = QVBoxLayout()
        right.setSpacing(6)
        # A problem: the whole message above the page, word-wrapped (never widening it).
        state = QLabel(text)
        state.setWordWrap(True)
        state.setStyleSheet("color: %s;" % color)
        state.setVisible(bool(text) and severity in ("warning", "error"))
        self.status_label = state
        right.addWidget(state)
        if text and severity in ("warning", "error"):
            right.addSpacing(4)
        self.stack = QStackedWidget()
        self.stack.addWidget(self._tcpip())
        self.stack.addWidget(self._dns())
        self.stack.addWidget(self._hardware())
        right.addWidget(self.stack, 1)
        body.addLayout(right, 1)
        outer.addLayout(body, 1)
        outer.addSpacing(6)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        ok = QPushButton("OK")
        ok.setDefault(True)
        ok.clicked.connect(self._ok)
        buttons.addWidget(cancel)
        buttons.addWidget(ok)
        outer.addLayout(buttons)
        only_default(self, ok)
        self.list.currentRowChanged.connect(self.stack.setCurrentIndex)
        self.list.setCurrentRow(0)
        self.resize(max(720, self.sizeHint().width()), max(460, self.sizeHint().height()))

    def _section(self, layout, text, first=False):
        """An UPPERCASE section heading (the design language's), above a group."""
        if not first:
            layout.addSpacing(8)
        label = QLabel(text.upper())
        label.setStyleSheet("color: %s; font-weight: 600;" % self.colors["muted"].name())
        layout.addWidget(label)
        layout.addSpacing(2)

    def _field(self, text, placeholder=""):
        edit = QLineEdit(text or "")
        edit.setPlaceholderText(placeholder)
        edit.setAlignment(Qt.AlignRight)
        edit.setMinimumWidth(self.fontMetrics().horizontalAdvance("255.255.255.255/32") + 24)
        return edit

    def _tcpip(self):
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(0, 0, 0, 0)
        self.configure = QComboBox()
        for key, text in trunk.CONFIGURE:
            self.configure.addItem(text, key)
        self.configure.setCurrentIndex(max(0, self.configure.findData(self.row["configure"])))
        self.ip = self._field(self.row.get("ip"), "192.0.2.250 or 192.0.2.250/24")
        self.ip.setToolTip("Slash notation sets the subnet mask: 192.0.2.250/24")
        self.mask = self._field(self.row.get("mask"), "255.255.255.0 or /24")
        self.router = self._field(self.row.get("router"), "None")
        self.ip.editingFinished.connect(self._split)
        self.configure.currentIndexChanged.connect(self._configure_changed)
        self.configure.setSizeAdjustPolicy(QComboBox.AdjustToContents)
        self._section(v, "IPv4", first=True)
        v.addWidget(_group([("Configure IPv4", self.configure), ("IP Address", self.ip),
                            ("Subnet Mask", self.mask), ("Router", self.router)], self.colors))
        self.hint = _note("")
        v.addWidget(self.hint)
        sub = self.context.get("company")
        if sub is not None:  # (the company profile's subnet for this VLAN and type)
            rows = [("Subnet", "%s · %s" % (sub["name"], sub["subnet"]))]
            if sub["gateway"]:
                rows.append(("Gateway", sub["gateway"]))
            rows.append(("Range for This Computer", ", ".join(
                "%s – %s" % r for r in sub["computer"]) or "None: set the address Manually"))
            self._section(v, "Company Profile")
            v.addWidget(_group(rows, self.colors))
        seen = self.context.get("networks") or []
        self._section(v, "Seen on This VLAN")
        v.addWidget(_group([
            ("Free Addresses", self.context.get("free") or "None known"),
            ("Networks", ", ".join(str(n) for n, _c in seen) or "None yet"),
            ("Devices", str(self.context.get("devices", 0)))], self.colors))
        v.addStretch(1)
        self._configure_changed()
        return page

    def _split(self):
        try:
            ip, mask = trunk.split_slash(self.ip.text(), self.mask.text())
        except ValueError as err:
            QMessageBox.warning(self, "IP Address", str(err))
            return
        self.ip.setText(ip)
        self.mask.setText(mask)

    def _configure_changed(self, *_args):
        kind = self.configure.currentData()
        manual = kind in ("dhcp_manual", "manual")
        for edit in (self.ip, self.mask, self.router):
            edit.setReadOnly(not manual)
            edit.setEnabled(kind != "off")
        self.hint.setText({
            "dhcp": "The DHCP server gives the address. With no answer, a self-assigned "
                    "169.254 address is used.",
            "dhcp_manual": "This address, with the DNS and other settings from DHCP.",
            "auto": "The top free address of the subnet the scan saw on this VLAN.",
            "manual": "The app checks the address is free (ARP) before it adds it.",
            "off": "No address on this VLAN."}.get(kind, ""))

    def _list(self, title, values, placeholder):
        box = QWidget()
        v = QVBoxLayout(box)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        self._section(v, title, first=True)
        # As macOS's: the list in a rounded group, + and − at its foot.
        frame = QFrame()
        frame.setObjectName("trunkGroup")
        frame.setStyleSheet("#trunkGroup { background: %s; border-radius: 8px; }"
                            % self.colors["panel"].name())
        fv = QVBoxLayout(frame)
        fv.setContentsMargins(4, 4, 4, 4)
        fv.setSpacing(2)
        items = QListWidget()
        items.setStyleSheet("QListWidget { background: transparent; border: none; }")
        for value in values or []:
            item = QListWidgetItem(value)
            item.setFlags(item.flags() | Qt.ItemIsEditable)
            items.addItem(item)
        items.setFixedHeight(self.fontMetrics().height() * 6)
        fv.addWidget(items)
        empty = QLabel("None: from DHCP" if title == "DNS Servers" else "None")
        empty.setStyleSheet("color: %s; padding: 4px 6px;" % self.colors["muted"].name())
        line = QFrame()
        line.setFixedHeight(1)
        line.setStyleSheet("background: %s;" % self.colors["border"].name())
        fv.addWidget(line)
        row = QHBoxLayout()
        row.setSpacing(2)
        add, remove = QPushButton("+"), QPushButton("−")
        for b in (add, remove):
            b.setFlat(True)
            b.setFixedSize(28, 24)
            b.setStyleSheet("QPushButton { padding: 0px; border: none; background: "
                            "transparent; font-weight: 600; } QPushButton:hover { "
                            "background: %s; border-radius: 6px; }"
                            % self.colors["row_hover"].name())
            row.addWidget(b)
        row.addStretch(1)
        fv.addLayout(row)
        v.addWidget(frame)

        def shown():  # (an empty list says so)
            empty.setVisible(items.count() == 0)
            items.setVisible(items.count() > 0)
        fv.insertWidget(1, empty)
        items.model().rowsInserted.connect(shown)
        items.model().rowsRemoved.connect(shown)
        shown()

        def added():
            item = QListWidgetItem(placeholder)
            item.setFlags(item.flags() | Qt.ItemIsEditable)
            items.addItem(item)
            items.editItem(item)
        add.clicked.connect(added)
        remove.clicked.connect(lambda: items.takeItem(items.currentRow()))
        return box, items

    def _dns(self):
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(0, 0, 0, 0)
        box, self.dns = self._list("DNS Servers", self.row.get("dns"), "192.0.2.1")
        v.addWidget(box)
        v.addSpacing(8)
        box, self.search = self._list("Search Domains", self.row.get("search"), "show.lan")
        v.addSpacing(8)
        v.addWidget(box)
        v.addWidget(_note("Used only for names in these domains, on this VLAN."))
        v.addStretch(1)
        return page

    def _hardware(self):
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(0, 0, 0, 0)
        self.parent_box = QComboBox()
        for name, label in self.context.get("interfaces") or []:
            self.parent_box.addItem(label, name)
        self.parent_box.setCurrentIndex(max(0, self.parent_box.findData(
            self.row.get("interface"))))
        self.vlan = QComboBox()
        self.vlan.setEditable(True)
        vlans = self.context.get("vlans") or {}
        for vid in sorted(vlans):
            self.vlan.addItem(swatch((vlans[vid] or {}).get("color")), vlan_text(vid, vlans),
                              vid)
        self.vlan.setEditText(str(self.row.get("vlan") or ""))
        self.mtu_mode = QComboBox()
        self.mtu_mode.addItems(["Automatically", "Manually"])
        self.mtu = QSpinBox()
        self.mtu.setRange(*trunk.MTU_RANGE)
        self.mtu.setValue(int(self.row.get("mtu") or 1500))
        self.mtu_mode.setCurrentIndex(1 if self.row.get("mtu") else 0)
        self.mtu.setEnabled(bool(self.row.get("mtu")))
        self.mtu_mode.currentIndexChanged.connect(lambda n: self.mtu.setEnabled(n == 1))
        self._section(v, "Interface", first=True)
        v.addWidget(_group([("Physical Interface", self.parent_box), ("VLAN", self.vlan),
                            ("MAC Address", self.context.get("mac") or "Unknown"),
                            ("MTU", _pair(self.mtu_mode, self.mtu))], self.colors))
        v.addStretch(1)
        return page

    def _ok(self):
        self._split()
        r = self.row
        r["configure"] = self.configure.currentData()
        r["ip"], r["router"] = self.ip.text().strip(), self.router.text().strip()
        try:
            r["mask"] = trunk.mask_text(self.mask.text()) if self.mask.text().strip() else ""
        except ValueError:
            QMessageBox.warning(self, "Subnet Mask", "%s is not a subnet mask" %
                                self.mask.text())
            return
        r["dns"] = [self.dns.item(n).text().strip() for n in range(self.dns.count())
                    if self.dns.item(n).text().strip()]
        r["search"] = [self.search.item(n).text().strip() for n in range(self.search.count())
                       if self.search.item(n).text().strip()]
        r["interface"] = self.parent_box.currentData() or r.get("interface")
        text = self.vlan.currentText().strip()
        n = self.vlan.currentIndex()
        r["vlan"] = self.vlan.itemData(n) if n >= 0 and self.vlan.itemText(n) == text else \
            _vlan_number(text)
        r["mtu"] = self.mtu.value() if self.mtu_mode.currentIndex() == 1 else 0
        self.accept()


def _vlan_number(text):
    """The VLAN ID at the start of typed text ("101", "101  Dante Primary"), else the text."""
    first = str(text or "").strip().split(" ")[0]
    return int(first) if first.isdigit() else str(text or "").strip()


# --- The Trunk Addresses window ---------------------------------------------------------------

class AddressesWindow(QDialog):
    """The address list, as a table like QLab's Network Outputs. Apply and OK check the list
    (errors stop it, warnings are confirmed) and emit `done(interfaces, rows)`."""

    done = Signal(object, object)

    def __init__(self, parent, interfaces, rows, controller=None, model=None, vlans=None,
                 physical=None, subnets=None):
        super().__init__(parent)
        self.setWindowTitle("Trunk Addresses")
        self.subnets = subnets or []  # (the company profile's: company.subnets)
        self.interfaces = [dict(p) for p in interfaces or []]
        self.rows = [dict(r) for r in trunk.clean(rows)]
        self.controller = controller
        self.model = model
        self.vlans = vlans or {}
        self.physical = {p["name"]: p for p in physical or []}
        self.colors = theme.colors(theme.is_dark())
        self.problems = []
        self.filling = False
        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 10, 14, 10)
        top = QHBoxLayout()
        new = QPushButton("New Address")
        new.setToolTip("⌘N / Ctrl+N")
        new.clicked.connect(self.new_address)
        QShortcut(QKeySequence.New, self, self.new_address)
        top.addWidget(new)
        found = QPushButton("Add Found VLANs")
        found.setToolTip("A row for each VLAN the scan found on the switch port of a physical "
                         "interface, that the list does not have yet (added off)")
        found.clicked.connect(self.add_found)
        top.addWidget(found)
        every = QPushButton("Add All VLANs")
        every.setToolTip("A row for each VLAN in Settings → Switches → VLANs, the company "
                         "profile and the scanned switches, that the list does not have yet "
                         "(added off)")
        every.clicked.connect(self.add_all)
        top.addWidget(every)
        top.addWidget(_note("One row per address. A VLAN can have more than one address. "
                            "Double-click a row for its details."), 1)
        for text, on in (("Enable All", True), ("Disable All", False)):
            button = QPushButton(text)
            button.setToolTip("Turn every row %s" % ("on" if on else "off"))
            button.clicked.connect(lambda _=False, on=on: self.set_all(on))
            top.addWidget(button)
        outer.addLayout(top)
        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(list(COLUMNS))
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setFrameShape(QFrame.NoFrame)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.DoubleClicked |
                                   QAbstractItemView.EditKeyPressed)
        self.table.setItemDelegateForColumn(C_VLAN, ComboDelegate(
            self, self._vlan_choices, editable=True))
        self.table.setItemDelegateForColumn(C_TYPE, TypeDelegate(self))
        self.table.setItemDelegateForColumn(C_IF, ComboDelegate(self, self._if_choices))
        self.table.setItemDelegateForColumn(C_CONF, ComboDelegate(
            self, lambda _r: [(t, k, None) for k, t in trunk.CONFIGURE]))
        self.status_delegate = StatusDelegate(self)
        self.table.setItemDelegateForColumn(C_STATUS, self.status_delegate)
        self.table.itemChanged.connect(self._item_changed)
        self.table.cellClicked.connect(self._clicked)
        self.table.cellDoubleClicked.connect(self._double_clicked)
        for c, tip in ((C_IP, "Type 192.0.2.250/24 to set the mask too"),
                       (C_MASK, "255.255.255.0, /24 or 24"),
                       (C_ROUTER, "Kept for this VLAN; never the default route")):
            self.table.model().setHeaderData(c, Qt.Horizontal, tip, Qt.ToolTipRole)
        self.table.setWordWrap(False)  # (text that does not fit is elided, as in other tables)
        tablefit.fit(self.table, floors=self._floor)
        outer.addWidget(self.table, 1)
        bottom = QHBoxLayout()
        imp, exp = QPushButton("Import…"), QPushButton("Export…")
        imp.clicked.connect(self.import_list)
        exp.clicked.connect(self.export_list)
        bottom.addWidget(imp)
        bottom.addWidget(exp)
        self.summary = _note("Gray values come from DHCP or the scan. Status in red is a "
                             "problem.")
        bottom.addWidget(self.summary, 1)
        cancel, self.apply_button, ok = (QPushButton("Cancel"), QPushButton("Apply"),
                                         QPushButton("OK"))
        ok.setDefault(True)
        cancel.clicked.connect(self.reject)
        self.apply_button.clicked.connect(lambda: self.finish(close=False))
        ok.clicked.connect(lambda: self.finish(close=True))  # (not clicked's False)
        bottom.addWidget(cancel)
        bottom.addWidget(self.apply_button)
        bottom.addWidget(ok)
        outer.addLayout(bottom)
        only_default(self, ok)
        self.fill()
        # The narrowest the window may be: every column at its fitted minimum (so the columns
        # always fit, at any text size); it opens wide enough for every column in full.
        floor, natural = self._widths()
        margin = outer.contentsMargins().left() + outer.contentsMargins().right() + 24
        self.setMinimumWidth(floor + margin)
        self.timer = QTimer(self)
        self.timer.setInterval(4000)
        self.timer.timeout.connect(self._refresh_status)
        if controller is not None:
            controller.statusChanged.connect(self._show_status)
            self.timer.start()
            controller.refresh()
        screen = self.screen().availableGeometry().width() if self.screen() else 1600
        self.resize(max(self.minimumWidth(), min(natural + margin, screen - 80)),
                    max(320, self.fontMetrics().height() * 22))

    # The least width that keeps each drop-down readable: its usual text and its arrow.
    FLOOR_TEXT = {C_VLAN: "000000", C_TYPE: "Dante Sec", C_IF: "en00", C_CONF: "Using DHCP",
                  C_IP: "000.000.000.000", C_STATUS: "Not applied ⓘ ⊗"}

    def _floor(self, column):
        text = self.FLOOR_TEXT.get(column)
        if text is None:
            return None
        extra = combo_space() + 14 if column in (C_VLAN, C_TYPE, C_IF, C_CONF) else 14
        if column == C_VLAN:
            extra += 18  # (the color swatch)
        return max(self.fontMetrics().horizontalAdvance(text) + extra,
                   tablefit.header_width(self.table, column))

    def _widths(self):
        """(narrowest, natural) total width of the columns, as tablefit fits them."""
        t = self.table
        natural, floor = 0, 0
        for c in range(t.columnCount()):
            want = max(t.sizeHintForColumn(c), tablefit.header_width(t, c),
                       t.horizontalHeader().minimumSectionSize())
            least = self._floor(c) or max(tablefit.FIRST_COLUMN if c == 0 else
                                          tablefit.MIN_COLUMN, tablefit.header_width(t, c))
            natural += want
            floor += min(want, least)
        return floor, natural

    # Rows ------------------------------------------------------------------------------------

    def add_found(self):
        """Add Found VLANs: a row for each VLAN tagged on this computer's switch port that
        the list lacks, off and on DHCP, its name and type from the VLAN's label."""
        have = {trunk.vlan_of(r) for r in self.rows}
        first = self.interfaces[0]["name"] if self.interfaces else ""
        added = 0
        for vid, name in trunk.trunk_vlans(self.model):
            if vid in have:
                continue
            label = name or (self.vlans.get(vid) or {}).get("label") or ""
            self.rows.append(trunk.new_address(on=False, vlan=vid, name=label,
                                               interface=first, configure="dhcp",
                                               type=trunk.guess_type(label, (
                                                   self.vlans.get(vid) or {}).get("usage")),
                                               _found=True))
            added += 1
        if not added:
            QMessageBox.information(
                self, "Add Found VLANs", "No other VLANs were found on the switch port. "
                "The scan finds them once it has read the switch.")
            return
        self.fill()

    def add_all(self):
        """Add All VLANs: a row for every VLAN the app knows (its settings, the company
        profile, the scanned switches) that the list lacks, off and on DHCP."""
        have = {trunk.vlan_of(r) for r in self.rows}
        first = self.interfaces[0]["name"] if self.interfaces else ""
        on_trunk = dict(trunk.trunk_vlans(self.model))
        names = dict(on_trunk)
        for sw in (self.model or {}).get("switches") or []:
            for vid, info in (sw.get("vlans") or {}).items():
                if str(vid).isdigit() and 1 <= int(vid) <= 4094:
                    names.setdefault(int(vid), (info or {}).get("name") or "")
        for vid in self.vlans:
            names.setdefault(vid, "")
        added = 0
        for vid in sorted(names):
            if vid in have or vid == 1:  # (VLAN 1: the switches' default, not a show VLAN)
                continue
            info = self.vlans.get(vid) or {}
            label = info.get("label") or names[vid] or ""
            self.rows.append(trunk.new_address(
                on=False, vlan=vid, name=label, interface=first, configure="dhcp",
                type=trunk.guess_type(label, info.get("usage")),
                _found=True if vid in on_trunk else "Not on the trunk port"))
            added += 1
        if not added:
            QMessageBox.information(self, "Add All VLANs", "The list has every known VLAN.")
            return
        self.fill()

    def set_all(self, on):
        """Enable All / Disable All: every row on or off."""
        for r in self.rows:
            r["on"] = on
        self.fill()

    def _vlan_choices(self, _row):
        if getattr(self, "_vlan_list", None) is None:  # (the known VLANs do not change)
            self._vlan_list = [(vlan_text(v, self.vlans), v,
                                swatch((self.vlans[v] or {}).get("color")))
                               for v in sorted(self.vlans)]
        return self._vlan_list

    def _if_choices(self, _row):
        return [(p["name"], p["name"], None) for p in self.interfaces]

    def _vif(self, i):
        r = self.rows[i]
        placed = (self.controller.placed if self.controller else {}) or {}
        key = trunk.row_key(r)
        if key in placed:
            return placed[key]
        vid = trunk.vlan_of(r)
        if not vid or not r.get("interface"):
            return ""
        return trunk.vlan_interface(trunk.sys.platform, r["interface"], vid,
                                    self.controller.links if self.controller else {})[0]

    def fill(self):
        """Show the rows (each cell from its row's values)."""
        self.filling = True
        rows = self.table.verticalHeader()
        rows.setSectionResizeMode(QHeaderView.Fixed)  # (sized once at the end, not per cell)
        self.table.setUpdatesEnabled(False)
        try:
            self.table.setRowCount(len(self.rows))
            for i in range(len(self.rows)):
                self._fill_row(i)
        finally:
            rows.setSectionResizeMode(QHeaderView.ResizeToContents)
            self.table.setUpdatesEnabled(True)
            self.filling = False
        self._check()

    def _item(self, i, c, text, value=None, editable=False, gray=False):
        item = self.table.item(i, c)
        if item is None:
            item = QTableWidgetItem()
            self.table.setItem(i, c, item)
        item.setText(text)
        item.setData(Qt.UserRole, value)
        flags = Qt.ItemIsEnabled | Qt.ItemIsSelectable
        if editable:
            flags |= Qt.ItemIsEditable
        item.setFlags(flags)
        item.setForeground(self.colors["muted"] if gray else self.colors["text"])
        return item

    def _fill_row(self, i):
        r = self.rows[i]
        on = self._item(i, C_ON, "")
        on.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsUserCheckable)
        on.setCheckState(Qt.Checked if r.get("on") else Qt.Unchecked)
        vid = trunk.vlan_of(r)
        vlan = self._item(i, C_VLAN, str(r.get("vlan") or ""), vid or r.get("vlan"))
        vlan.setIcon(swatch((self.vlans.get(vid) or {}).get("color")) if vid else QIcon())
        self._item(i, C_NAME, r.get("name") or "", editable=True)
        self._item(i, C_TYPE, r.get("type") or "None", r.get("type") or "")
        self._item(i, C_IF, r.get("interface") or "", r.get("interface") or "")
        self._item(i, C_VIF, self._vif(i), gray=True)
        self._item(i, C_CONF, trunk.CONFIGURE_TEXT[r["configure"]], r["configure"])
        manual = r["configure"] in ("dhcp_manual", "manual")
        ip, mask = r.get("ip") or "", r.get("mask") or ""
        if not manual and self.controller is not None:
            got = self.controller.address_of(r)
            if got[0]:
                ip, mask = got
        if r["configure"] == "off":
            ip = mask = ""
        self._item(i, C_IP, ip, editable=r["configure"] != "off", gray=not manual)
        self._item(i, C_MASK, mask if ip else "", editable=r["configure"] != "off",
                   gray=not manual)
        self._item(i, C_ROUTER, r.get("router") or "", editable=r["configure"] != "off",
                   gray=not manual)
        for c in (C_VLAN, C_TYPE, C_IF, C_CONF):
            self.table.openPersistentEditor(self.table.item(i, c))
        if self.table.item(i, C_STATUS) is None:
            self._item(i, C_STATUS, "")

    def set_cell(self, i, c, value):
        """A drop-down or menu chose `value` for row i's column c."""
        if not 0 <= i < len(self.rows):
            return
        r = self.rows[i]
        if c == C_VLAN:
            r["vlan"] = _vlan_number(value) if not isinstance(value, int) else value
            info = self.vlans.get(trunk.vlan_of(r)) or {}
            if info.get("label") and (not r.get("name") or r.get("_auto_name")):
                r["name"], r["_auto_name"] = info["label"], True
            # The type from the VLAN's label or usage, unless one was chosen by hand.
            guess = trunk.guess_type(info.get("label"), info.get("usage"))
            if guess and (not r.get("type") or r.get("_auto_type")):
                r["type"], r["_auto_type"] = guess, True
        elif c == C_TYPE:
            r["type"] = value or ""
            r.pop("_auto_type", None)
            if value and (not r.get("name") or r.get("_auto_name")):
                r["name"], r["_auto_name"] = value, True
        elif c == C_IF:
            r["interface"] = value
        elif c == C_CONF:
            r["configure"] = value
            r["on"] = r["on"] or value != "off"
        r.pop("_found", None)
        self.filling = True
        try:
            self._fill_row(i)
        finally:
            self.filling = False
        self._check()

    def _item_changed(self, item):
        if self.filling:
            return
        i, c = item.row(), item.column()
        r = self.rows[i]
        text = item.text().strip()
        if c == C_ON:
            r["on"] = item.checkState() == Qt.Checked
            if r["on"] and r["configure"] == "off":
                r["configure"] = "dhcp"
        elif c == C_NAME:
            r["name"] = text
            r.pop("_auto_name", None)
        elif c == C_IP:
            try:
                ip, mask = trunk.split_slash(text, r.get("mask"))
            except ValueError as err:
                QMessageBox.warning(self, "IP Address", str(err))
                ip, mask = r.get("ip"), r.get("mask")
            r["ip"], r["mask"] = ip, mask
            if ip and r["configure"] in ("dhcp", "auto"):
                r["configure"] = "manual"  # (an address typed in: it is set by hand)
        elif c == C_MASK:
            try:
                r["mask"] = trunk.mask_text(text) if text else ""
            except ValueError:
                QMessageBox.warning(self, "Subnet Mask", "%s is not a subnet mask" % text)
        elif c == C_ROUTER:
            r["router"] = text
        else:
            return
        r.pop("_found", None)
        self.filling = True
        try:
            self._fill_row(i)
        finally:
            self.filling = False
        self._check()

    def _clicked(self, i, c, x=None):
        """A click on ⓘ (Details) or ⊗ (Remove) in the Status cell; `x` in the cell's
        coordinates (the pointer's when not given)."""
        if c != C_STATUS:
            return
        rect = self.table.visualRect(self.table.model().index(i, c))
        if x is None:
            x = self.table.viewport().mapFromGlobal(QCursor.pos()).x()
        else:
            x += rect.left()
        key = self.status_delegate.hit(rect, self.table.fontMetrics(), x)
        if key == "info":
            self.details(i)
        elif key == "remove":
            self.remove(i)

    def _double_clicked(self, i, c):
        if c == C_STATUS:
            rect = self.table.visualRect(self.table.model().index(i, c))
            x = self.table.viewport().mapFromGlobal(QCursor.pos()).x()
            if self.status_delegate.hit(rect, self.table.fontMetrics(), x):
                return  # (ⓘ and ⊗ act on one click)
        if c not in (C_NAME, C_IP, C_MASK, C_ROUTER, C_ON):
            self.details(i)

    def new_address(self):
        """A new row: the next VLAN after the selected row's, on its interface."""
        i = self.table.currentRow()
        base = self.rows[i] if 0 <= i < len(self.rows) else None
        first = self.interfaces[0]["name"] if self.interfaces else ""
        row = trunk.new_address(interface=(base or {}).get("interface") or first,
                                vlan=(base or {}).get("vlan") or "")
        self.rows.append(row)
        self.table.setRowCount(len(self.rows))
        self.filling = True
        try:
            self._fill_row(len(self.rows) - 1)
        finally:
            self.filling = False
        self.table.selectRow(len(self.rows) - 1)
        self._check()

    def remove(self, i):
        del self.rows[i]
        self.table.removeRow(i)
        self._check()

    def context(self, i):
        """What the details sheet shows besides the row: status, what the scan saw."""
        r = self.rows[i]
        seen = trunk.networks_seen(self.model, trunk.vlan_of(r)) if trunk.vlan_of(r) else []
        used = set(trunk.used_addresses(self.model))
        free = next((trunk.free_range(n, used) for n, _c in seen if not n.is_link_local), "")
        info = self.table.item(i, C_STATUS)
        mac = (self.physical.get(r.get("interface")) or {}).get("mac")
        return {"status": (info.data(Qt.UserRole) or "info", info.text()) if info else None,
                "networks": seen, "free": free,
                "devices": len(trunk.vlan_devices(self.model, trunk.vlan_of(r) or -1)),
                "interfaces": [(p["name"], (self.physical.get(p["name"]) or {}).get("label") or
                                p["name"]) for p in self.interfaces],
                "vlans": self.vlans, "mac": mac,
                "company": trunk.company_subnet(r, self.subnets)}

    def details(self, i):
        sheet = DetailsDialog(self, self.rows[i], self.context(i))
        if sheet.exec() == QDialog.Accepted:
            self.rows[i] = sheet.row
            self.rows[i].pop("_found", None)
            self.filling = True
            try:
                self._fill_row(i)
            finally:
                self.filling = False
            self._check()

    # Checks and status -----------------------------------------------------------------------

    def _check(self):
        """Show each row's first problem in its Status (errors and warnings in color);
        otherwise its status now."""
        known = trunk.used_addresses(self.model)
        cards = self.controller.cards() if self.controller else []
        self.problems = trunk.check(self.rows, self.interfaces, known, cards,
                                    subnets=self.subnets)
        self._show_status()

    def _refresh_status(self):
        if self.controller is not None:
            self.controller.refresh()

    def _show_status(self, *_args):
        first = {}
        for severity, i, text in self.problems:
            if i is not None and (i not in first or severity == "error" and
                                  first[i][0] != "error"):
                first[i] = (severity, text.split(": ", 1)[-1])
        now = self.controller.statuses(self.rows) if self.controller else \
            [("info", "Not applied")] * len(self.rows)
        self.filling = True
        try:
            for i, r in enumerate(self.rows):
                if r.get("_found"):
                    severity, text = "info", (r["_found"] if isinstance(r["_found"], str)
                                              else "Found on the trunk")
                else:
                    severity, text = first.get(i) or (now[i] if i < len(now) else
                                                      ("info", ""))
                item = self._item(i, C_STATUS, text, severity)
                item.setToolTip(text)
                color = {"error": "error", "warning": "warning"}.get(severity)
                item.setForeground(self.colors[color] if color else
                                   self.colors["muted" if severity == "info" else "text"])
        finally:
            self.filling = False
        general = [t for s, i, t in self.problems if i is None]
        self.summary.setText(general[0] if general else
                             "Gray values come from DHCP or the scan. Status in red is a "
                             "problem.")
        self.summary.setStyleSheet("color: %s;" % self.colors["warning"].name()
                                   if general else "")

    def set_live(self, live):
        """Whether Apply and OK change this computer now (Trunk Mode on), or only keep the
        list (Trunk Mode off)."""
        self.apply_button.setToolTip("Add these addresses now; the window stays open" if live
                                     else "Trunk Mode is off: the list is kept, and applied "
                                     "when Use trunk mode is on")

    def finish(self, close=True):
        """OK and Apply: stop on errors, confirm warnings, fill "Automatically from scan"
        rows, then hand the list back (it is applied when Trunk Mode is on). Apply keeps the
        window open, so Status shows the result."""
        self.table.setFocus()  # (a cell being typed in: its text is kept)
        rows = list(self.rows)
        for r in rows:
            for key in [k for k in r if k.startswith("_")]:
                del r[key]
        taken = [r.get("ip") for r in rows if r.get("ip")]
        for n, r in enumerate(rows):
            if r.get("on") and r["configure"] == "auto":
                filled, why = trunk.choose(r, self.model, taken, self.subnets)
                if why and not r.get("ip"):
                    QMessageBox.warning(self, "Trunk Addresses", "VLAN %s: %s" % (
                        r.get("vlan"), why))
                    return
                if not why:
                    rows[n] = filled
                    taken.append(filled["ip"])
        known = trunk.used_addresses(self.model)
        cards = self.controller.cards() if self.controller else []
        problems = trunk.check(rows, self.interfaces, known, cards, subnets=self.subnets)
        errors = [t for s, _i, t in problems if s == "error"]
        warnings = [t for s, _i, t in problems if s == "warning"]
        if errors:
            QMessageBox.warning(self, "Trunk Addresses", "Fix these first:\n\n• " +
                                "\n• ".join(errors))
            return
        if warnings and QMessageBox.question(
                self, "Trunk Addresses", "Apply anyway?\n\n• " + "\n• ".join(warnings),
                QMessageBox.Apply | QMessageBox.Cancel) != QMessageBox.Apply:
            return
        self.rows = rows
        self.done.emit([dict(p) for p in self.interfaces], [dict(r) for r in rows])
        if close:
            self.accept()
        else:
            self.fill()

    # Import / Export -------------------------------------------------------------------------

    def export_list(self):
        path, _ = QFileDialog.getSaveFileName(self, "Export Addresses", "Trunk Addresses.json",
                                              "Address list (*.json)")
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write(trunk.export_text(self.interfaces, [
                    {k: v for k, v in r.items() if not k.startswith("_")} for r in self.rows]))
        except OSError as err:
            QMessageBox.warning(self, "Export Addresses", "Not saved: %s" % err)

    def import_list(self):
        path, _ = QFileDialog.getOpenFileName(self, "Import Addresses", "",
                                              "Address list (*.json)")
        if not path:
            return
        try:
            with open(path, encoding="utf-8") as f:
                interfaces, rows = trunk.import_text(f.read())
        except (OSError, ValueError) as err:
            QMessageBox.warning(self, "Import Addresses", "Not imported: %s" % err)
            return
        names = {p["name"] for p in self.interfaces}
        missing = sorted({r["interface"] for r in rows} - names)
        if missing and self.interfaces:
            # (another computer's interface names: put those rows on this one's first)
            for r in rows:
                if r["interface"] in missing:
                    r["interface"] = self.interfaces[0]["name"]
            QMessageBox.information(self, "Import Addresses", "%s is not on this computer: "
                                    "those rows use %s. Check them." % (
                                        ", ".join(missing), self.interfaces[0]["name"]))
        elif not self.interfaces:
            self.interfaces = interfaces
        self.rows = rows
        self.fill()


# --- The controller ------------------------------------------------------------------------------

class TrunkController(QObject):
    """Applies the address list in the background, keeps where each row was placed, and reads
    the status of the VLAN interfaces. Every step goes to the Log (`logged`) and to the
    Trunk Mode log file."""

    logged = Signal(str, str)  # (severity, text)
    finished = Signal(bool, object)  # (ok, [(severity, text)])
    statusChanged = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.placed = {}  # row key -> VLAN interface
        self.rows = []
        self.links = {}
        self.arp = {}
        self.physical = []
        self.applied = False
        self.last = None  # (interfaces, rows) of the last change applied
        self.busy = False
        self._thread = None
        self._reading = False
        self._lock = threading.Lock()

    def cards(self):
        """This computer's cards with an address (for the overlap check)."""
        from .. import netif
        try:
            return netif.interfaces()
        except Exception:  # noqa: BLE001 (a card list that cannot be read: no check)
            return []

    def refresh(self):
        """Read the interfaces and the ARP cache again, in the background."""
        if self._reading:
            return
        self._reading = True

        def read():
            try:
                links = trunk.read_links()
                arp = trunk.arp_table()
                physical = trunk.physical_interfaces(links=links)
            except Exception as err:  # noqa: BLE001 (logged; the status stays as it was)
                trunk.write_log("WARNING: status not read: %s" % err)
                links, arp, physical = self.links, self.arp, self.physical
            with self._lock:
                self.links, self.arp, self.physical = links, arp, physical
            self._reading = False
            self.statusChanged.emit()
        threading.Thread(target=read, daemon=True).start()

    def statuses(self, rows):
        placed = {i: self.placed.get(trunk.row_key(r)) for i, r in enumerate(rows)}
        placed = {i: v for i, v in placed.items() if v}
        with self._lock:
            return trunk.status(rows, placed, self.links, self.arp, self.applied)

    def address_of(self, row):
        iface = self.placed.get(trunk.row_key(row))
        if not iface:
            return "", ""
        with self._lock:
            return trunk.row_address(0, row, {0: iface}, self.links)

    def apply(self, interfaces, rows):
        """Add the list's addresses (one administrator prompt), in the background."""
        if self.busy:
            self.logged.emit("warning", "A Trunk Mode change is already running")
            return
        self.busy = True
        rows = [dict(r) for r in trunk.clean(rows)]

        def run():
            try:
                ok, placed, entries = trunk.apply(
                    rows, interfaces, log=lambda s, t: self.logged.emit(s, t))
            except Exception as err:  # noqa: BLE001 (any failure is logged and shown)
                ok, placed, entries = False, {}, [("error", "Trunk Mode not applied: %s" % err)]
                self.logged.emit("error", entries[0][1])
                trunk.write_log("ERROR: %s" % err)
            self.placed = {trunk.row_key(rows[i]): v for i, v in placed.items()}
            self.rows = rows
            self.applied = ok
            self.last = ([dict(p) for p in interfaces], rows) if ok else None
            self.busy = False
            self.finished.emit(ok, entries)
            self.refresh()
        self._thread = threading.Thread(target=run, daemon=True)
        self._thread.start()

    def is_applied(self, interfaces, rows):
        """Whether this list is the one applied now (no second change, no second prompt)."""
        return self.applied and self.last == ([dict(p) for p in interfaces],
                                              [dict(r) for r in trunk.clean(rows)])

    def has_changes(self):
        """Whether Trunk Mode's addresses (this session's or an earlier one's) are on this
        computer."""
        if self.applied:
            return True
        try:
            return bool(trunk.leftovers(links=self.links or None))
        except Exception:  # noqa: BLE001 (not readable: nothing known to remove)
            return False

    def clear_now(self):
        """Remove everything Trunk Mode added and wait for it (the app is quitting). Returns
        True when removed or when there was nothing to remove."""
        if self._thread is not None:  # (a change still running: it ends first)
            self._thread.join(120)
        if not self.has_changes():
            return True
        if self.applied:
            try:
                if trunk.cleanup_running():
                    return True  # (it removes them as the app ends: no password prompt)
            except Exception:  # noqa: BLE001 (not known: remove them here)
                pass
        ok = trunk.clear(log=lambda s, t: self.logged.emit(s, t))
        if ok:
            self.placed, self.applied, self.last = {}, False, None
        return ok

    def clear(self):
        """Remove everything Trunk Mode added (Trunk Mode turned off), in the background."""
        if not self.has_changes():
            return

        def run():
            ok = trunk.clear(log=lambda s, t: self.logged.emit(s, t))
            if ok:
                self.placed, self.applied, self.last = {}, False, None
            self.refresh()
        threading.Thread(target=run, daemon=True).start()


def interfaces_from(prefs):
    """The interface list and address list saved in Settings."""
    def load(key):
        try:
            value = json.loads(prefs.get(key) or "[]")
        except ValueError:
            value = []
        return value if isinstance(value, list) else []
    interfaces = [p for p in load("trunk_interfaces") if isinstance(p, dict) and p.get("name")]
    return interfaces, trunk.clean(load("trunk_addresses"))


def address_count(rows, name):
    """How many rows are on an interface (Settings' interface table)."""
    return sum(1 for r in rows if r.get("interface") == name)


def ip_sort_key(text):
    try:
        return int(ipaddress.IPv4Address(text))
    except ValueError:
        return 0
