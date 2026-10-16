"""Colours for the app: a dark theme (the default, easy on the eyes at a dark control position)
and a light one. Qt's Fusion style looks the same on macOS and Windows."""

from PySide6.QtGui import QColor, QPalette

DARK = {
    "window": "#1e2127", "base": "#16181d", "alt": "#1b1e24", "panel": "#23272e",
    "text": "#e3e6eb", "muted": "#8f97a6", "faint": "#5d6472", "border": "#343a45",
    "accent": "#4c8dff", "accent_text": "#ffffff",
    "map_bg": "#14161a", "grid": "#1a1d22",
    "node_head": "#2b313b", "node_body": "#20242b", "node_border": "#3c4452",
    "row_hover": "#2a303a", "row_selected": "#2c4a7c", "row_related": "#26364f",
    "line": "#5c6676", "link": "#7d8ba3", "label": "#9aa3b2",
}
LIGHT = {
    "window": "#eef0f3", "base": "#ffffff", "alt": "#f6f7f9", "panel": "#ffffff",
    "text": "#1d2330", "muted": "#5f6878", "faint": "#9aa1ad", "border": "#d3d8df",
    "accent": "#2f6fe0", "accent_text": "#ffffff",
    "map_bg": "#f4f5f7", "grid": "#eceef1",
    "node_head": "#e4e8ee", "node_body": "#ffffff", "node_border": "#b9c0cb",
    "row_hover": "#eef2f8", "row_selected": "#cfe0ff", "row_related": "#e3ecfb",
    "line": "#98a2b3", "link": "#6d7a90", "label": "#5f6878",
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
