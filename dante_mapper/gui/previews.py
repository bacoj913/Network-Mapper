"""Live previews of the app's windows: each opens one real window on its own, with data from a
saved map, and is rebuilt when its code is saved (python -m dante_mapper.gui.preview <name>).

The data: the map saved at private/preview.nmmap (or the path in NM_PREVIEW_MAP), kept on
this computer only (private/ and *.nmmap are never committed); else the demo network.

Each preview is a QWidget class holding the real window (shown inside it, not as a window of
its own), so that pyside-widget-reloader can make it again after a change."""

import json
import os

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QVBoxLayout, QWidget

# (The windows' classes imported here, not when each preview is made: the reloader watches
# the files whose classes this module imports, so saving any of them rebuilds the preview.)
from . import theme
from .bridgewindow import BridgeWindow
from .bugdialog import BugDialog
from .carddialog import CardDialog
from .clockpage import ClockPage
from .connections import ConnectionsPage
from .errorswindow import ErrorsWindow
from .keydialog import KeyDialog
from .logpage import LogPage
from .mapview import MapView
from .offlinedialogs import AddDeviceDialog
from .portdetails import PortDetailsWindow
from .profilemanager import ManagerWindow
from .resolvewindow import ResolveWindow
from .routing import RoutingPage, RoutingView
from .settingsdialog import PREFS, SettingsDialog
from .switches import SwitchesPage
from .tapedialog import TapeDialog
from .toolswindow import ToolsWindow
from .tour import Welcome as WelcomeDialog
from .window import MainWindow

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
MAP_FILE = os.path.join(ROOT, "private", "preview.nmmap")


def map_path():
    """The saved map the previews show, or None (the demo network)."""
    path = os.environ.get("NM_PREVIEW_MAP") or MAP_FILE
    return path if os.path.isfile(path) else None


def sample_model():
    """The map the previews show: the saved map, else the demo network."""
    from .. import offline, topology
    path = map_path()
    if path:
        with open(path, encoding="utf-8") as f:
            model = json.load(f)
        if offline.file_kind(model) == "scan":
            model = topology.build(model)
        return model
    from .. import demo
    return topology.build(demo.raw())


def colors():
    return theme.colors(theme.is_dark())


def table(model):
    """A table as the main window makes them."""
    return MainWindow._table(None, model)


def first(items, test=lambda x: True):
    return next((x for x in items or [] if test(x)), None)


class Preview(QWidget):
    """One window, shown inside the preview. Subclasses give make() (the window)."""

    def __init__(self):
        super().__init__()
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        self.model = sample_model()
        shown = self.make()
        shown.setWindowFlags(Qt.Widget)  # (inside the preview, not a window of its own)
        box.addWidget(shown)
        self.shown = shown

    def make(self):
        raise NotImplementedError


# --- dialogs ----------------------------------------------------------------------------

class CableTape(Preview):
    def make(self):
        amp = first(self.model.get("devices"), lambda d: d.get("role") == "Amplifier") or \
            first(self.model.get("devices")) or {"name": "AMP-1"}
        return TapeDialog(amp["name"], ["brown", "red"], "")


class NetworkCard(Preview):
    def make(self):
        from .. import netif
        return CardDialog(None, netif.interfaces())


class VendorKey(Preview):
    def make(self):
        return KeyDialog(None, "Import Company Profile", "Vendor key:", confirm=True)


class ReportBug(Preview):
    def make(self):
        return BugDialog()


class NetworkTools(Preview):
    def make(self):
        w = ToolsWindow()
        d = first(self.model.get("devices"), lambda d: d.get("ips")) or {"ips": ["192.0.2.1"]}
        w.add("Ping %s" % d["ips"][0], ["Reply in 0.4 ms", "Reply in 0.3 ms"])
        return w


class AddVirtualDevice(Preview):
    def make(self):
        return AddDeviceDialog(self.model)


class Errors(Preview):
    def make(self):
        w = ErrorsWindow()
        w.show_model(self.model)
        return w


class PortDetails(Preview):
    def make(self):
        sw = first(self.model.get("switches"), lambda s: s.get("ports")) or \
            {"name": "SW-1", "ports": {"1": {"name": "1"}}}
        ports = sw.get("ports") or {}
        index = next(iter(ports), "1")
        return PortDetailsWindow(sw, index, ports.get(index) or {}, [], {})


class Bridge(Preview):
    def make(self):
        return BridgeWindow()


class Welcome(Preview):
    def make(self):
        return WelcomeDialog()


class Settings(Preview):
    def make(self):
        return SettingsDialog(dict(PREFS))


class ProfileManager(Preview):
    def make(self):
        return ManagerWindow()


class OfflineOnline(Preview):
    def make(self):
        return ResolveWindow(self.model, self.model, "The design")


# --- pages of the main window ------------------------------------------------------------

class Map(Preview):
    def make(self):
        view = MapView()
        view.map.show_model(self.model, colors())
        return view


class Devices(Preview):
    def make(self):
        from PySide6.QtGui import QStandardItem, QStandardItemModel
        data = QStandardItemModel()
        data.setHorizontalHeaderLabels(["Name", "Model", "IP"])
        for d in self.model.get("devices") or []:
            data.appendRow([QStandardItem(str(d.get(k) or "")) for k in ("name", "model")] +
                           [QStandardItem(", ".join(d.get("ips") or []))])
        return table(data)


class Flows(Preview):
    def make(self):
        view = RoutingView()
        view.show_model(self.model)
        return RoutingPage(view)


class Connections(Preview):
    def make(self):
        page = ConnectionsPage()
        page.canvas.show_model(self.model, colors())
        return page


class Clock(Preview):
    def make(self):
        page = ClockPage(table)
        page.show_model(self.model, colors())
        return page


class Config(Preview):
    def make(self):
        page = SwitchesPage(table)
        page.show_model(self.model, colors())
        return page


class Log(Preview):
    def make(self):
        page = LogPage(lambda: None)
        page.set_entries([])
        return page


class MainWindowPreview(Preview):
    def make(self):
        w = MainWindow({"demo": True})  # (no scan: the demo network, or the saved map)
        path = map_path()
        if path:
            w.show_file(path)
        return w


# Names in the VS Code task's list -> preview class.
PREVIEWS = {
    "Main Window": MainWindowPreview, "Map": Map, "Devices": Devices, "Flows": Flows,
    "Connections": Connections, "Clock": Clock, "Config": Config, "Log": Log,
    "Settings": Settings, "Company Profile Manager": ProfileManager,
    "Offline and Online": OfflineOnline, "Errors": Errors, "Port Details": PortDetails,
    "Add Virtual Device": AddVirtualDevice, "Cable Tape": CableTape,
    "Network Card": NetworkCard, "Vendor Key": VendorKey, "Report a Bug": ReportBug,
    "Network Tools": NetworkTools, "Bridge": Bridge, "Welcome": Welcome,
}
