"""Colours for the app: a dark theme (the default, easy on the eyes at a dark control position)
and a light one. Qt's Fusion style looks the same on macOS and Windows."""

from PySide6.QtGui import QColor, QPalette

from . import icons

DARK = {
    "window": "#1e2127", "base": "#16181d", "alt": "#1b1e24", "panel": "#23272e",
    "text": "#eef0f4", "muted": "#b2b9c5", "faint": "#7d8696", "border": "#3a404b",
    "accent": "#4c8dff", "accent_text": "#ffffff",
    "map_bg": "#14161a", "grid": "#1a1d22",
    "node_head": "#2b313b", "node_body": "#20242b", "node_border": "#3c4452",
    "row_hover": "#2a303a", "row_selected": "#2c4a7c", "row_related": "#26364f",
    "line": "#6f7a8c", "link": "#93a1b8", "label": "#bcc4d0",
}
LIGHT = {
    "window": "#eef0f3", "base": "#ffffff", "alt": "#f6f7f9", "panel": "#ffffff",
    "text": "#141923", "muted": "#4a5262", "faint": "#7a8291", "border": "#cdd2da",
    "accent": "#2f6fe0", "accent_text": "#ffffff",
    "map_bg": "#f4f5f7", "grid": "#eceef1",
    "node_head": "#e4e8ee", "node_body": "#ffffff", "node_border": "#b9c0cb",
    "row_hover": "#eef2f8", "row_selected": "#cfe0ff", "row_related": "#e3ecfb",
    "line": "#8a95a7", "link": "#5c6a80", "label": "#4a5262",
}
# Status colours, the same in both themes.
STATUS = {
    "ok": "#22a861", "warning": "#e09a1a", "error": "#e24b4b", "info": "#4c8dff",
    "dante": "#4c8dff", "amplifier": "#f06a2c", "avb": "#18b0a0", "other": "#8892a2",
    "group": "#8892a2", "network": "#e0709a", "self": "#22a861", "leader": "#e8b923",
    "unicast": "#4c8dff", "multicast": "#a368e8",
    # Network gear, each kind its own colour: routers pink, switches steel blue, access
    # points terracotta (the rest keep "network").
    "router": "#e0709a", "switch": "#6fa8c8", "access_point": "#d98b5f",
}
GEAR_COLORS = {"Router": "router", "Firewall": "router", "Switch": "switch",
               "Wi-Fi access point": "access_point"}


def gear_color_key(role):
    """The colour key for a piece of network gear by its role ("Router", "Switch", …)."""
    return GEAR_COLORS.get(role or "", "network")


def colors(dark):
    c = dict(DARK if dark else LIGHT)
    c.update(STATUS)
    return {k: QColor(v) for k, v in c.items()}


def palette(dark):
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
    """One look for every standard widget, in the theme's colours: flat, rounded, quiet, like
    a current Mac or Windows 11 app (Qt's own Fusion look is from another era). `c` is
    colors() as names ("#rrggbb")."""
    return """
QWidget { color: %(text)s; }
QMainWindow, QDialog { background: %(window)s; }
QMainWindow::separator { background: %(border)s; width: 1px; height: 1px; }
QToolTip { background: %(panel)s; color: %(text)s; border: 1px solid %(border)s;
           border-radius: 6px; padding: 4px 6px; }

QPushButton { background: %(panel)s; border: 1px solid %(border)s; border-radius: 6px;
              padding: 4px 14px; min-height: 18px; }
QPushButton:hover { background: %(row_hover)s; }
QPushButton:pressed { background: %(row_selected)s; }
QPushButton:default { background: %(accent)s; border-color: %(accent)s;
                      color: %(accent_text)s; }
QPushButton:disabled { color: %(faint)s; }
QPushButton:focus { border-color: %(accent)s; }

QLineEdit, QSpinBox, QDoubleSpinBox, QPlainTextEdit, QTextEdit {
    background: %(base)s; border: 1px solid %(border)s; border-radius: 6px; padding: 3px 6px;
    selection-background-color: %(accent)s; selection-color: %(accent_text)s; }
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QPlainTextEdit:focus,
QTextEdit:focus { border-color: %(accent)s; }
QComboBox { background: %(panel)s; border: 1px solid %(border)s; border-radius: 6px;
            padding: 3px 8px; min-height: 18px; }
QComboBox:hover { background: %(row_hover)s; }
QComboBox:focus { border-color: %(accent)s; }
QComboBox::drop-down { border: none; width: 20px; }
QComboBox::down-arrow { image: url(%(down_arrow)s); width: 10px; height: 10px; }
QSpinBox::up-button, QDoubleSpinBox::up-button, QSpinBox::down-button,
QDoubleSpinBox::down-button { border: none; background: transparent; width: 16px; }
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
QDockWidget { border: none; }

QWidget#pagebar { background: %(window)s; border-bottom: 1px solid %(border)s; }
QToolButton[segment="true"] { border: 1px solid %(border)s; background: %(panel)s;
    color: %(text)s; padding: 2px 12px; border-left-width: 0; }
QToolButton[segment="true"]#first { border-left-width: 1px; border-top-left-radius: 5px;
    border-bottom-left-radius: 5px; }
QToolButton[segment="true"]#last { border-top-right-radius: 5px;
    border-bottom-right-radius: 5px; }
QToolButton[segment="true"]:hover { background: %(row_hover)s; }
QToolButton[segment="true"]:checked { background: %(accent)s; color: %(accent_text)s;
    border-color: %(accent)s; }
QToolButton[segment="true"]:disabled { color: %(faint)s; background: %(window)s; }
QLabel#emptyTitle { color: %(text)s; font-size: 17px; font-weight: 600; }
QLabel#emptyDetail { color: %(muted)s; }
""" % dict(c, down_arrow=icons.image_file("down", c["muted"]),
           up_arrow=icons.image_file("up", c["muted"]))
