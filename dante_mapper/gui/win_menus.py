"""The right-click menus. Part of the main window (window.MainWindow)."""

import json

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QAbstractItemView, QApplication, QMenu

from .. import roles, topology

from . import switches
from .winbase import _main_ip, KIND_NAMES, natural_key


class MenusMixin:
    """The right-click menus.
    (A part of window.MainWindow: its methods use the window's attributes.)"""

    # --- context menus ----------------------------------------------------------------------

    @staticmethod
    def _copy(text):
        """Put `text` on the clipboard."""
        QApplication.clipboard().setText(text)

    @staticmethod
    def _open_web(ip):
        """Open the device's web page (http://ip/) in the browser."""
        QDesktopServices.openUrl(QUrl("http://%s/" % ip))

    def _device_menu(self, device_id, pos, show=True):
        """A device's context menu at `pos`. Returns the chosen action, or the menu itself if
        `show` is False (for the self-test)."""
        d = self._device(device_id)
        if not d:
            return
        self.select("device", device_id)
        menu = QMenu(self)
        # Its name, and its front panel.
        menu.addAction("Rename…", lambda: self.rename(device_id))
        if d["kind"] in topology.AUDIO_KINDS and self.act_pa.isChecked():
            menu.addAction("Set Cable Tape…", lambda: self.set_cable_tape(device_id))
        if d.get("original_name"):
            menu.addAction("Restore Name “%s”" % d["original_name"], lambda: self.set_label(d, ""))
        flash = menu.addAction("Flash Front Panel", self.flash)
        flash.setEnabled(bool(d.get("identify")))
        if d.get("unica"):
            menu.addAction("Turn On", lambda: self.amp_power([device_id], True))
            menu.addAction("Standby", lambda: self.amp_power([device_id], False))
        if d.get("dante"):
            settings = menu.addAction("Device Settings…",
                                      lambda: self.open_device_settings(device_id))
            settings.setEnabled(bool(d.get("ips")) and not d.get("virtual"))
        # Network Tools, on this device.
        tools = menu.addMenu("Network Tools")
        for text, kind in (("Ping", "ping"), ("Traceroute", "traceroute"),
                           ("Look Up Name", "lookup")):
            act = tools.addAction(text, lambda k=kind: self.tool(k, d["name"], _main_ip(d)))
            act.setEnabled(bool(d.get("ips")))
        tools.addSeparator()
        tools.addAction("Trace Path To…", lambda: self.trace_path(device_id))
        # Move Under: draw it under a router, access point or unmanaged switch on the map.
        gear = [g for g in self.model["devices"] if g["kind"] == "network" and g["id"] != d["id"]]
        if gear and d["kind"] != "network":
            move = menu.addMenu("Move Under")
            for g in sorted(gear, key=lambda g: natural_key(g["name"])):
                kind = roles.display(g.get("role")) or KIND_NAMES["network"]
                act = move.addAction("%s  (%s)" % (g["name"], kind),
                                     lambda g=g: self.place(d, g))
                act.setCheckable(True)
                act.setChecked(d.get("placed_under") == g["id"])
            if d.get("placed_under"):
                move.addSeparator()
                move.addAction("Restore Original Location", lambda: self.place(d, None))
        # Groups: checked for the groups that it belongs to.
        groups = self.groups()
        in_groups = menu.addMenu("Groups")
        for name in sorted(groups, key=natural_key):
            act = in_groups.addAction(name, lambda on, name=name: self.set_in_group(name, d, on))
            act.setCheckable(True)
            act.setChecked(self.label_key(d) in groups[name])
        if groups:
            in_groups.addSeparator()
        in_groups.addAction("New Group with This Device…", lambda: self.new_group([d["id"]]))
        # Copy, and its web pages.
        menu.addSeparator()
        menu.addAction("Copy Name", lambda: self._copy(d["name"]))
        ips, macs = d.get("ips") or [], d.get("macs") or []
        if ips:
            menu.addAction("Copy IP Address" + ("es" if len(ips) > 1 else ""),
                           lambda: self._copy(", ".join(ips)))
        if macs:
            menu.addAction("Copy MAC Address" + ("es" if len(macs) > 1 else ""),
                           lambda: self._copy(", ".join(macs)))
        if ips:
            menu.addSeparator()
            for ip in ips:
                menu.addAction("Open Web Page (%s)" % ip, lambda ip=ip: self._open_web(ip))
        # Where else to see it.
        menu.addSeparator()
        on_map = menu.addAction("Show on Map", lambda: self.show_on_map(device_id))
        on_map.setEnabled(device_id in self.view.map.rows or device_id in self.view.map.hubs)
        menu.addAction("Show in Devices", lambda: self._show_in_devices(device_id))
        if self.offline_mode:
            menu.addSeparator()
            menu.addAction("Remove from Design", lambda: self.remove_virtual(device_id))
        if switches.config_has(self.model, device_id):
            menu.addAction("Show Config", lambda: self.show_switch(device_id))
        if d["attachments"]:
            menu.addAction("Show Switch Port", lambda: self.show_switch(
                topology.primary_attachment(d)["switch"],
                topology.primary_attachment(d).get("if")))
        return menu.exec(pos) if show else menu

    def moved(self):
        """The switches dragged on the map: {switch id: (dx, dy)} from where the layout puts
        them, each moving everything under it too."""
        try:
            found = json.loads(self.settings.value("map_moved") or "{}")
        except (TypeError, ValueError):
            return {}
        return {k: tuple(v) for k, v in found.items()
                if isinstance(v, list) and len(v) == 2} if isinstance(found, dict) else {}

    def _hub_moved(self, hub_id, dx, dy):
        """A switch dragged by its title bar: keep it there (with everything under it), added
        to any earlier move, and draw the map again with its lines following."""
        moved = self.moved()
        old = moved.get(hub_id, (0, 0))
        moved[hub_id] = (round(old[0] + dx), round(old[1] + dy))
        self.settings.setValue("map_moved", json.dumps(moved))
        self._redraw()

    def reset_moved(self, hub_id=None):
        """Put one dragged switch (`hub_id`), or every one, back where the layout puts it."""
        moved = self.moved()
        if hub_id is None:
            moved = {}
        else:
            moved.pop(hub_id, None)
        self.settings.setValue("map_moved", json.dumps(moved))
        self._redraw(fit=hub_id is None)

    def _device_dropped(self, device_id, hub_id):
        """A device dragged onto a node on the map: place it under that node, if it is a
        router, access point or unmanaged switch (managed switches report their ports
        themselves)."""
        d, gear = self._device(device_id), self._device(hub_id)
        if d and gear and gear["kind"] == "network" and d["kind"] != "network":
            self.place(d, gear)
            self.select("device", device_id)
        elif d:
            self.mode_label.setText("Drop on a router, access point or unmanaged switch to place "
                                    "the device there")

    def show_on_map(self, device_id):
        """Show the map, centered on the device, which is selected and briefly flashes a ring
        so that it can be seen."""
        self.tabs.setCurrentWidget(self.view)
        self.select("device", device_id, True)
        QTimer.singleShot(50, lambda: self.view.pulse(device_id))

    def _show_in_devices(self, device_id):
        """Show the Devices page, with the device's row selected and in view, and the table
        focused (so that the selection is shown at full strength)."""
        self.search_field.clear()
        self.tabs.setCurrentIndex(1)
        for row in range(self.devices_proxy.rowCount()):
            index = self.devices_proxy.index(row, 0)
            if index.data(Qt.UserRole) == device_id:
                self.devices_table.selectRow(row)
                self.devices_table.scrollTo(index, QAbstractItemView.PositionAtCenter)
                self.devices_table.setFocus()
                self.select("device", device_id)
                break

    def _hub_menu(self, hub_id, pos, show=True):
        """A switch's context menu at `pos` (network equipment drawn as a node receives the
        device menu, the network node the background menu). Returns as _device_menu does."""
        if hub_id.startswith("__net"):
            return self._background_menu(pos, show)
        if self._device(hub_id) and not any(s["id"] == hub_id for s in self.model["switches"]):
            return self._device_menu(hub_id, pos, show)
        s = next((x for x in self.model["switches"] if x["id"] == hub_id), None)
        if not s:
            return
        self.select("hub", hub_id)
        menu = QMenu(self)
        menu.addAction("Ports and VLANs…", lambda: self.show_switch(hub_id))
        if s.get("ip"):
            tools = menu.addMenu("Network Tools")
            for text, kind in (("Ping", "ping"), ("Traceroute", "traceroute"),
                               ("Look Up Name", "lookup")):
                tools.addAction(text, lambda k=kind: self.tool(k, s["name"], s["ip"]))
        if self.offline_mode:
            menu.addAction("Add Virtual Device Here…", lambda: self.add_virtual(hub_id))
        if hub_id in self.moved():
            menu.addAction("Reset Position", lambda: self.reset_moved(hub_id))
        menu.addSeparator()
        menu.addAction("Copy Name", lambda: self._copy(s["name"]))
        menu.addAction("Copy IP Address", lambda: self._copy(s["ip"]))
        if s.get("mac"):
            menu.addAction("Copy MAC Address", lambda: self._copy(s["mac"]))
        menu.addSeparator()
        menu.addAction("Open Web Page (%s)" % s["ip"], lambda: self._open_web(s["ip"]))
        return menu.exec(pos) if show else menu

    def _background_menu(self, pos, show=True):
        """The map background's context menu: zoom, find, rescan, offline design and export.
        Returns as _device_menu does."""
        menu = QMenu(self)
        for act in (self.act_fit, self.act_zoom_in, self.act_zoom_out, self.act_reset_moved):
            menu.addAction(act)
        menu.addSeparator()
        menu.addAction(self.act_find)
        menu.addAction(self.act_rescan)
        menu.addSeparator()
        menu.addAction(self.act_add_virtual)
        menu.addAction(self.act_offline)
        menu.addSeparator()
        menu.addAction(self.act_export)
        return menu.exec(pos) if show else menu

    def _link_clicked(self, link):
        """A link clicked in the Details panel: "rename:<id>" renames a device, "switch:<id>"
        shows a switch's ports, "config:<section>:<id>" a device's section in Config."""
        if link.startswith("rename:"):
            self.rename(link[len("rename:"):])
        elif link.startswith("switch:"):
            self.show_switch(link[len("switch:"):])
        elif link.startswith("config:"):  # "config:<section>:<device id>"
            section, _, item_id = link[len("config:"):].partition(":")
            self.switches_page.show_device_section(item_id, section)
            self.tabs.setCurrentWidget(self.switches_page)
