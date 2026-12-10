"""The app's colors: a dark theme (the default, comfortable at a dark control position) and a
light one. Qt's Fusion style looks the same on macOS and Windows."""

from PySide6.QtGui import QColor, QPalette

from . import icons

DARK = {
    "window": "#1e2127", "base": "#16181d", "alt": "#1b1e24", "panel": "#23272e",
    "text": "#f2f4f7", "muted": "#ccd2dc", "faint": "#a3acba", "border": "#3a404b",
    "accent": "#4c8dff", "accent_text": "#ffffff",
    "map_bg": "#14161a", "grid": "#1a1d22",
    "node_head": "#2b313b", "node_body": "#20242b", "node_border": "#3c4452",
    "row_hover": "#2a303a", "row_selected": "#264577", "row_related": "#24334a",
    "line": "#7d889a", "link": "#a3afc2", "label": "#d0d6df",
}
LIGHT = {
    "window": "#eef0f3", "base": "#ffffff", "alt": "#f6f7f9", "panel": "#ffffff",
    "text": "#10141c", "muted": "#3e4655", "faint": "#596170", "border": "#cdd2da",
    "accent": "#2f6fe0", "accent_text": "#ffffff",
    "map_bg": "#f4f5f7", "grid": "#eceef1",
    "node_head": "#e4e8ee", "node_body": "#ffffff", "node_border": "#b9c0cb",
    "row_hover": "#eef2f8", "row_selected": "#cfe0ff", "row_related": "#e3ecfb",
    "line": "#7a8597", "link": "#4d5a6e", "label": "#3e4655",
}
# Status and kind colors: clear, saturated hues (no pastels). set_mode() fits them to the
# theme, so that each is readable as text on its background, and substitutes the color-blind
# set when required.
NORMAL = {
    "ok": "#22b35e", "warning": "#e09a1a", "error": "#e24b4b", "info": "#3b82f6",
    "dante": "#3b82f6", "amplifier": "#f97316", "avb": "#14b8a6", "other": "#94a3b8",
    "group": "#94a3b8", "network": "#ec4899", "self": "#22b35e", "leader": "#facc15",
    "unicast": "#3b82f6", "multicast": "#c026d3",
    # Network equipment, each kind in its own color: routers pink, switches violet, access
    # points lime (other kinds use "network").
    "router": "#ec4899", "switch": "#8b5cf6", "access_point": "#84cc16", "internet": "#0ea5e9",
}
# Color-blind safe (the Okabe-Ito palette, distinguishable with any type of color blindness):
# no red against green; errors vermilion, warnings yellow, OK bluish green.
COLORBLIND = {
    "ok": "#009e73", "warning": "#f0e442", "error": "#d55e00", "info": "#0072b2",
    "dante": "#0072b2", "amplifier": "#e69f00", "avb": "#cc79a7", "other": "#999999",
    "group": "#999999", "network": "#aa4499", "self": "#009e73", "leader": "#f0e442",
    "unicast": "#0072b2", "multicast": "#aa4499",
    "router": "#aa4499", "switch": "#56b4e9", "access_point": "#999933", "internet": "#44aa99",
}
STATUS = dict(NORMAL)  # the colors currently in use (set_mode changes them in place)
MODE = {"dark": True, "colorblind": False, "vibrant": True}
_SHARED = {}  # shared_colors by theme (dark: True)
READABLE = 4.5  # the minimum contrast of every status color against its theme's backgrounds
KEEP = ("error", "warning")  # left unchanged (outside color-blind mode)


def luminance(color):
    """A color's relative luminance, 0 (black) to 1 (white), as WCAG defines it."""
    def channel(v):
        v /= 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    c = QColor(color)
    return 0.2126 * channel(c.red()) + 0.7152 * channel(c.green()) + \
        0.0722 * channel(c.blue())


def contrast(a, b):
    """The WCAG contrast ratio of two colors: 1 (the same) to 21 (black on white)."""
    la, lb = sorted((luminance(a), luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def readable(color, backgrounds, ratio=READABLE):
    """`color`, lightened (on dark backgrounds) or darkened (on light ones) only as much as
    needed to be readable on all of them; its hue is preserved."""
    c = QColor(color)
    dark = luminance(backgrounds[0]) < 0.2
    h, s, lightness, _ = c.getHslF()
    h = max(h, 0)  # a gray has no hue (-1)
    for _ in range(100):
        if all(contrast(c, bg) >= ratio for bg in backgrounds):
            break
        lightness = min(1, lightness + 0.01) if dark else max(0, lightness - 0.01)
        c = QColor.fromHslF(h, s, lightness)
    return c.name()


def fitted(dark, colorblind):
    """The status colors for a theme, each readable on its backgrounds."""
    base = DARK if dark else LIGHT
    backgrounds = [base[k] for k in ("base", "window", "panel", "node_body", "node_head",
                                     "row_hover", "row_related")]
    source = COLORBLIND if colorblind else NORMAL
    return {k: v if k in KEEP and not colorblind else readable(v, backgrounds)
            for k, v in source.items()}


def set_mode(dark, colorblind=None, vibrant=None):
    """Fit the status colors to a theme (and to color-blind mode and vibrant bars, if
    given)."""
    MODE["dark"] = dark
    if colorblind is not None:
        MODE["colorblind"] = bool(colorblind)
    if vibrant is not None:
        MODE["vibrant"] = bool(vibrant)
    STATUS.update(fitted(dark, MODE["colorblind"]))
    _SHARED.clear()


def is_dark():
    """Whether the dark theme is on (set_mode)."""
    return bool(MODE.get("dark", True))


def bar_colors(kind, c):
    """The header bar color of a router, switch or access point, and its text color.
    Vibrant (the default): the kind's color at full strength, with the most readable text on
    it (white, or near-black on light colors). Otherwise: the theme's header, tinted with that
    color, and the theme's text. `c` is colors()."""
    if not MODE["vibrant"]:
        base, tint = c["node_head"], c[kind]
        mix = 0.3 if base.lightness() < 128 else 0.22
        return QColor(*(round(a * (1 - mix) + b * mix) for a, b in (
            (base.red(), tint.red()), (base.green(), tint.green()),
            (base.blue(), tint.blue())))), c["text"]
    vivid = QColor((COLORBLIND if MODE["colorblind"] else NORMAL)[kind])
    deeper = QColor(readable(vivid, ["#ffffff"]))
    if vivid.lightnessF() - deeper.lightnessF() <= 0.12:  # still vivid with white text on it
        return deeper, QColor("#ffffff")
    return vivid, QColor("#111418")


def shape(color):
    """In color-blind mode an error's mark is a square and a warning's a triangle, so that
    they differ by more than color; otherwise every mark is a round dot."""
    if not MODE["colorblind"]:
        return "circle"
    rgb = QColor(color).name()
    return {QColor(STATUS["error"]).name(): "square",
            QColor(STATUS["warning"]).name(): "triangle"}.get(rgb, "circle")


def draw_mark(p, center, radius, color):
    """A status mark (see shape) in `color`, with the painter's current pen."""
    from PySide6.QtCore import QPointF, QRectF
    from PySide6.QtGui import QPolygonF
    kind = shape(color)
    if kind == "square":
        r = radius * 0.9
        p.drawRect(QRectF(center.x() - r, center.y() - r, 2 * r, 2 * r))
    elif kind == "triangle":
        r = radius * 1.15
        p.drawPolygon(QPolygonF([QPointF(center.x(), center.y() - r),
                                 QPointF(center.x() + r, center.y() + r * 0.8),
                                 QPointF(center.x() - r, center.y() + r * 0.8)]))
    else:
        p.drawEllipse(center, radius, radius)


set_mode(True)  # the dark theme's colors until Settings specifies otherwise
# Network equipment roles -> the color key of their header bars.
GEAR_COLORS = {"Router": "router", "Firewall": "router", "Switch": "switch",
               "Wi-Fi access point": "access_point", "Internet": "internet"}


def gear_color_key(role):
    """The color key for a network device by its role ("Router", "Switch", …)."""
    return GEAR_COLORS.get(role or "", "network")


def colors(dark):
    """Every color of a theme (its own and the status colors) as QColors, by key."""
    c = dict(DARK if dark else LIGHT)
    c.update(STATUS if dark == MODE["dark"] else fitted(dark, MODE["colorblind"]))
    return {k: QColor(v) for k, v in c.items()}


def shared_colors():
    """colors(is_dark()), made once per theme and mode: for code that paints many times a
    second (meters). Shared: the QColors in it are not to be changed (copy one first)."""
    dark = is_dark()
    shared = _SHARED.get(dark)
    if shared is None:  # (set_mode empties it: the status colors change there)
        shared = _SHARED[dark] = colors(dark)
    return shared


def palette(dark):
    """A QPalette in a theme's colors, for widgets the style sheet does not reach."""
    c = colors(dark)
    p = QPalette()
    p.setColor(QPalette.Window, c["window"])
    p.setColor(QPalette.WindowText, c["text"])
    p.setColor(QPalette.Base, c["base"])
    p.setColor(QPalette.AlternateBase, c["alt"])
    p.setColor(QPalette.ToolTipBase, c["panel"])
    p.setColor(QPalette.ToolTipText, c["text"])
    p.setColor(QPalette.Text, c["text"])
    p.setColor(QPalette.Button, c["panel"])
    p.setColor(QPalette.ButtonText, c["text"])
    p.setColor(QPalette.BrightText, c["error"])
    p.setColor(QPalette.Highlight, c["accent"])
    p.setColor(QPalette.HighlightedText, c["accent_text"])
    p.setColor(QPalette.Link, c["accent"])
    p.setColor(QPalette.PlaceholderText, c["faint"])
    for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText):
        p.setColor(QPalette.Disabled, role, c["faint"])
    return p


def stylesheet(c):
    """A consistent appearance for every standard widget, in the theme's colors: flat,
    rounded and understated, like a current macOS or Windows 11 app (Qt's own Fusion style is
    dated). `c` is colors() as names ("#rrggbb")."""
    return """
QWidget { color: %(text)s; }
QMainWindow, QDialog { background: %(window)s; }
QMainWindow::separator { background: %(border)s; width: 1px; height: 1px; }
QToolTip { background: %(panel)s; color: %(text)s; border: 1px solid %(border)s;
           border-radius: 6px; padding: 1px 4px; margin: 0px; font-size: 12px;
           font-weight: normal; }

QPushButton { background: %(panel)s; border: 1px solid %(border)s; border-radius: 6px;
              padding: 4px 14px; min-height: 18px; }
QPushButton:hover { background: %(row_hover)s; }
QPushButton:pressed { background: %(row_selected)s; }
QPushButton:default { background: %(accent)s; border-color: %(accent)s;
                      color: %(accent_text)s; }
QPushButton:disabled, QPushButton:default:disabled { color: %(faint)s;
    background: %(window)s; border-color: %(border)s; }
QPushButton:focus { border-color: %(accent)s; }

QLineEdit, QSpinBox, QDoubleSpinBox, QPlainTextEdit, QTextEdit {
    background: %(base)s; border: 1px solid %(border)s; border-radius: 6px; padding: 3px 6px;
    selection-background-color: %(accent)s; selection-color: %(accent_text)s; }
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QPlainTextEdit:focus,
QTextEdit:focus { border-color: %(accent)s; }
QComboBox { background: %(panel)s; border: 1px solid %(border)s; border-radius: 6px;
            padding: 3px 24px 3px 8px; min-height: 18px; }
QComboBox:hover { background: %(row_hover)s; }
QComboBox:focus { border-color: %(accent)s; }
QComboBox::drop-down { border: none; width: 20px; }
QComboBox::down-arrow { image: url(%(down_arrow)s); width: 10px; height: 10px; }
QSpinBox, QDoubleSpinBox { padding: 3px 22px 3px 8px; min-height: 18px; }
QSpinBox::up-button, QDoubleSpinBox::up-button { subcontrol-origin: border;
    subcontrol-position: top right; border: none; background: transparent; width: 18px;
    margin: 2px 2px 0 0; }
QSpinBox::down-button, QDoubleSpinBox::down-button { subcontrol-origin: border;
    subcontrol-position: bottom right; border: none; background: transparent; width: 18px;
    margin: 0 2px 2px 0; }
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow { image: url(%(up_arrow)s); width: 9px;
                                              height: 9px; }
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow { image: url(%(down_arrow)s); width: 9px;
                                                  height: 9px; }
QComboBox QAbstractItemView { background: %(panel)s; border: 1px solid %(border)s;
                              selection-background-color: %(accent)s;
                              selection-color: %(accent_text)s; outline: none; }

QTableView, QTreeView, QListView { background: %(base)s; alternate-background-color: %(alt)s;
    border: none; gridline-color: %(border)s; outline: none;
    selection-background-color: %(row_selected)s; selection-color: %(text)s; }
QTableView::item, QTreeView::item, QListView::item { padding: 2px 4px; }
QTableView::item:hover, QTreeView::item:hover, QListView::item:hover {
    background: %(row_hover)s; }
QTableView::item:selected, QTreeView::item:selected, QListView::item:selected {
    background: %(row_selected)s; color: %(text)s; }
QHeaderView { background: %(window)s; border: none; }
QHeaderView::section { background: %(window)s; color: %(muted)s; font-weight: 600;
    border: none; border-bottom: 1px solid %(border)s; border-right: 1px solid %(border)s;
    padding: 4px 8px; }
QHeaderView::section:last { border-right: none; }
QTableCornerButton::section { background: %(window)s; border: none;
                              border-bottom: 1px solid %(border)s; }

QScrollBar:vertical { background: transparent; width: 10px; margin: 2px; }
QScrollBar:horizontal { background: transparent; height: 10px; margin: 2px; }
QScrollBar::handle { background: %(faint)s; border-radius: 3px; min-height: 24px;
                     min-width: 24px; }
QScrollBar::handle:hover { background: %(muted)s; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; border: none; }
QScrollBar::add-page, QScrollBar::sub-page { background: none; }

QMenu { background: %(panel)s; border: 1px solid %(border)s; border-radius: 8px;
        padding: 4px; }
QMenu::item { padding: 5px 22px 5px 22px; border-radius: 4px; }
QMenu::item:selected { background: %(accent)s; color: %(accent_text)s; }
QMenu::item:disabled { color: %(faint)s; }
QMenu::separator { height: 1px; background: %(border)s; margin: 4px 8px; }
QMenuBar { background: %(window)s; }
QMenuBar::item { padding: 4px 10px; background: transparent; border-radius: 4px; }
QMenuBar::item:selected { background: %(row_hover)s; }

QTabWidget::pane { border: none; }
QStatusBar { background: %(window)s; border-top: 1px solid %(border)s; }
QStatusBar::item { border: none; }
QProgressBar { background: %(alt)s; border: none; border-radius: 3px; max-height: 6px; }
QProgressBar::chunk { background: %(accent)s; border-radius: 3px; }
QGroupBox { border: 1px solid %(border)s; border-radius: 8px; margin-top: 14px;
            padding: 10px 8px 8px 8px; }
QGroupBox::title { subcontrol-origin: margin; left: 10px; color: %(muted)s; }
QSlider::groove:vertical { width: 4px; background: %(border)s; border-radius: 2px; }
QSlider::add-page:vertical { width: 4px; background: %(accent)s; border-radius: 2px; }
QSlider::handle:vertical { height: 22px; margin: 0px -8px; border-radius: 2px;
                           border: 1px solid %(border)s;
                           background: qlineargradient(x1: 0, y1: 0, x2: 0, y2: 1,
                               stop: 0 %(faint)s, stop: 0.44 %(faint)s, stop: 0.45 %(text)s,
                               stop: 0.55 %(text)s, stop: 0.56 %(faint)s, stop: 1 %(faint)s); }
QDockWidget { border: none; }

QWidget#pagebar { background: %(window)s; border-bottom: 1px solid %(border)s; }
QWidget#pagebody { background: %(alt)s; }
QWidget#pagebody QScrollArea, QWidget#pagebody QScrollArea > QWidget > QWidget,
QWidget#pagebody QStackedWidget { background: transparent; }
QWidget#pagebody QGraphicsView { background: %(alt)s; border: none; }
QToolButton[segment="true"] { border: 1px solid %(border)s; background: %(panel)s;
    color: %(text)s; padding: 2px 12px; border-left-width: 0; }
QToolButton[segment="true"]#first { border-left-width: 1px; border-top-left-radius: 5px;
    border-bottom-left-radius: 5px; }
QToolButton[segment="true"]#last { border-top-right-radius: 5px;
    border-bottom-right-radius: 5px; }
QToolButton[segment="true"]:hover { background: %(row_hover)s; }
QToolButton[segment="true"]:checked { background: %(accent)s; color: %(accent_text)s;
    border-color: %(accent)s; }
QToolButton[segment="true"][beforeChecked="true"] { border-right-width: 0;
    padding-right: 13px; }
QToolButton[segment="true"]:checked { border-left-width: 1px; padding-left: 11px; }
QToolButton[segment="true"]#first:checked { padding-left: 12px; }
QToolButton[segment="true"][ring="true"]:checked { background: %(panel)s; color: %(text)s;
    border-color: %(accent)s; }
QToolButton[segment="true"]:disabled { color: %(faint)s; background: %(window)s; }
QToolButton[more="true"]::menu-indicator { image: none; width: 0px; }
QListWidget#settingsList { background: %(window)s; border: none;
    border-right: 1px solid %(border)s; padding: 6px 0; outline: none; }
QListWidget#settingsList::item { padding: 0 12px; margin: 1px 8px; border-radius: 6px; }
QListWidget#settingsList::item:selected { background: %(accent)s; color: %(accent_text)s; }
QComboBox:disabled, QLineEdit:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled,
QPlainTextEdit:disabled { color: %(faint)s; background: %(window)s; }
QCheckBox:disabled, QLabel:disabled { color: %(faint)s; }
/* Plain labels (QLabel itself, not a subclass used as a control): text that can be selected
   and copied, links still working. Set here, not by an application-wide event filter: one
   written in Python runs for every event, also while Qt deletes widgets, and that crashed. */
.QLabel { qproperty-textInteractionFlags: "TextSelectableByMouse|LinksAccessibleByMouse"; }
QLabel#emptyTitle { color: %(text)s; font-size: 17px; font-weight: 600; }
QLabel#emptyDetail { color: %(muted)s; }
""" % dict(c, down_arrow=icons.image_file("down", c["muted"]),
           up_arrow=icons.image_file("up", c["muted"]))
