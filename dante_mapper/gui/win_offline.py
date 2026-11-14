"""Working offline, saving and loading the routing, opening and saving maps. Part of the main
window (window.MainWindow)."""

import copy
import json
import os
import threading
import time

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QFileDialog, QMessageBox

from .. import eventlog, offline, routes, topology

from . import offlinedialogs
from .winbase import APP_NAME


class OfflineMixin:
    """Working offline, saving and loading the routing, opening and saving maps.
    (A part of window.MainWindow: its methods use the window's attributes.)"""

    # --- offline mode (Scan → Work Offline) ------------------------------------------------

    def set_offline(self, on):
        """Work offline: routing changes, virtual devices and removals apply to the map on
        screen (a design to save), not to the network. Back online: scan, compare the design
        with the network, and offer to send its routing."""
        on = bool(on)
        if on == self.offline_mode:
            return
        if on:
            self._go_offline_quietly()
            self.design_dirty = False
            if self.model is None:
                self.set_model(offline.empty_design())
            self.scan_label.setText("Working offline: changes apply to this map, not to the "
                                    "network")
            self.log_page.add([eventlog.entry("info", "Offline", "Working offline")])
        else:
            changed = self.design_dirty or any(d.get("virtual") for d in
                                               (self.raw_model or {}).get("devices", []))
            self.pending_design = copy.deepcopy(self.raw_model) if changed else None
            self.pending_name = os.path.basename(self.saved_path) if self.saved_path else \
                "The design"
            self.offline_mode = False
            self.source = None
            self._sync_offline()
            self.log_page.add([eventlog.entry("info", "Offline", "Back online: scanning")])
            self.rescan()
        self._save_event_log()

    def _go_offline_quietly(self):
        """Enter offline mode without asking or logging (an opened map, a new design)."""
        self.offline_mode = True
        self.busy.hide()
        self._sync_offline()

    def _sync_offline(self):
        """Make Work Offline's checkmark, Rescan's tooltip and the status bar match offline
        mode."""
        self.act_offline.blockSignals(True)
        self.act_offline.setChecked(self.offline_mode)
        self.act_offline.blockSignals(False)
        # Offline, Rescan goes back online (and scans).
        self.act_rescan.setToolTip("Go Online and Rescan" if self.offline_mode else
                                   self._key_tip(self.act_rescan))
        if all(hasattr(self, a) for a in ("engine_error", "interfaces", "scanning")):
            self._show_connection()

    def new_design(self):
        """Start an empty design, offline: add virtual devices, route them and save it."""
        self.saved_path = None
        self.source = None
        self._go_offline_quietly()
        self.design_dirty = True
        self.first_fit = True
        self.set_model(offline.empty_design())
        self.scan_label.setText("New offline design: add devices with Edit → Add Virtual "
                                "Device")
        self.log_page.add([eventlog.entry("info", "Offline", "New offline design")])
        self._sync_offline()

    def add_virtual(self, switch=None):
        """Add a virtual device to the design (going offline first, if online)."""
        if not self.offline_mode:
            if QMessageBox.question(
                    self, "Add Virtual Device", "Virtual devices are added offline. The map "
                    "becomes a design; the network is not changed until you go online.\n\n"
                    "Work offline now?",
                    QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Yes) != QMessageBox.Yes:
                return
            self.set_offline(True)
        dialog = offlinedialogs.AddDeviceDialog(self.raw_model, switch, self)
        if dialog.exec() != QDialog.Accepted or not dialog.device:
            return
        self.design_dirty = True
        self.set_model(self.raw_model)
        self.log_page.add([eventlog.entry("info", "Offline", "Added virtual device %s" %
                                          dialog.device["name"], device=dialog.device["id"])])
        self.select("device", dialog.device["id"], True)

    def remove_virtual(self, device_id):
        """Context menu → Remove from Design: remove a device from the offline design."""
        d = self._device(device_id)
        if d and offline.remove_device(self.raw_model, device_id):
            self.design_dirty = True
            self.set_model(self.raw_model)
            self.log_page.add([eventlog.entry("info", "Offline", "Removed %s from the design"
                                              % d["name"])])

    def _compare_design(self):
        """Back online: compare the design with the network as scanned."""
        design, self.pending_design = self.pending_design, None
        if design is None or not self.model:
            return
        result = offline.compare(design, self.model)
        dialog = offlinedialogs.CompareDialog(result, getattr(self, "pending_name", "The design"),
                                              self, self.beta_on("routing"))
        dialog.exec()
        if dialog.choice == "apply":
            self.log_page.add([eventlog.entry("info", "Offline", "Sending the design's routing: "
                                              "%d changes" % len(result["routing"]))])
            self.route_batch(result["routing"])
        elif dialog.choice == "back":
            self.raw_model = None
            self._go_offline_quietly()
            self.design_dirty = True
            self.set_model(design)
        self._save_event_log()

    # --- saving and loading the routing -------------------------------------------------

    def save_routing(self):
        """Save every connection to a file, to load again later (like Milan Manager's network
        state)."""
        if not self.model:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Save Routing", "routing.json",
                                              "Routing files (*.json)")
        if not path:
            return
        state = routes.snapshot(self.model)
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(state, f, indent=1)
        except OSError as err:
            QMessageBox.warning(self, APP_NAME, "Could not save %s:\n%s" % (path, err))
            return
        self._route_done(True, "saved %d connections to %s" % (len(state["routes"]),
                                                               os.path.basename(path)))

    def load_routing(self, path=None, ask=True):
        """Apply a saved routing to the network (or to a saved map, offline): connect what
        differs, and clear the subscriptions that the file's receivers should not have."""
        if not self.model:
            return
        if not path:
            path, _ = QFileDialog.getOpenFileName(self, "Load Routing", "",
                                                  "Routing files (*.json)")
        if not path:
            return
        try:
            with open(path, encoding="utf-8") as f:
                todo, missing = routes.changes_to_load(self.model, json.load(f))
        except (OSError, ValueError) as err:
            QMessageBox.warning(self, APP_NAME, "Could not load %s:\n%s" % (path, err))
            return
        connect = sum(1 for change in todo if change[4])
        text = "%d to connect, %d to clear" % (connect, len(todo) - connect)
        if missing:
            text += ".\n%d not on this network: %s" % (len(missing), "; ".join(missing[:5]) +
                                                       ("…" if len(missing) > 5 else ""))
        if not todo:
            if ask:
                QMessageBox.information(self, APP_NAME, "The routing already matches %s.%s"
                                        % (os.path.basename(path), "\n" + text if missing
                                           else ""))
            return
        if ask and QMessageBox.question(self, "Load Routing", "Load %s?\n%s." % (
                os.path.basename(path), text), QMessageBox.Apply | QMessageBox.Cancel,
                QMessageBox.Apply) != QMessageBox.Apply:
            return
        self.route_batch(todo)

    def route_batch(self, todo):
        """Send several routing changes, one after another (a loaded routing)."""
        if self.offline_mode or not self.engine:
            for change in todo:
                self.route(*change)
            return
        if not self._may_change("%d routing change%s" % (
                len(todo), "" if len(todo) == 1 else "s")):
            return

        def work():
            """On a background thread: send each change in turn, reporting each one."""
            changed = []
            for rx, rx_channel, tx, tx_channel, on in todo:
                request = {"rx": rx, "rx_channel": rx_channel, "tx": tx,
                           "tx_channel": tx_channel, "on": on}
                try:
                    self.routeDone.emit(True, self.engine.route(request))
                    changed.append(rx)
                except Exception as err:  # one failure must not stop the rest
                    self.routeDone.emit(False, "%s %s: %s" % (rx, rx_channel, err))
            for rx in dict.fromkeys(changed):  # each receiving device, read again
                self.reread_device(rx, wait=False)

        threading.Thread(target=work, daemon=True).start()

    def _route_done(self, ok, message):
        """A routing change completed (or failed): report it in the status bar and the Log."""
        self.mode_label.setText(("Routing: " if ok else "Routing failed: ") + message)
        self.log_page.add([eventlog.entry("info" if ok else "error", "Routing", message)])
        self._save_event_log()

    def _flow_row_clicked(self, index):
        """A row in a flows table clicked: select that flow."""
        self.select("flow", index.data(Qt.UserRole))

    def _issue_clicked(self, device_id, switch_id):
        """A problem clicked (in the sidebar or the Errors window): show its device on the
        map, or its switch's ports."""
        if device_id and self._device(device_id):
            self.tabs.setCurrentWidget(self.view)
            self.select("device", device_id, center=True)
        elif switch_id:
            self.show_switch(switch_id)

    def _log_clicked(self, device_id, switch_id):
        """A Log entry's Show on Map / Show Ports: its device on the map, or its switch's
        ports."""
        if device_id and self._device(device_id):
            self.tabs.setCurrentWidget(self.view)
            self.select("device", device_id, center=True)
        elif switch_id and any(s["id"] == switch_id for s in self.model["switches"]):
            self.show_switch(switch_id)

    # --- opening and saving maps ----------------------------------------------------------

    def open_map(self):
        """File → Open Map: choose a saved map and show it."""
        path, _ = QFileDialog.getOpenFileName(self, "Open Map", "", "Network maps (*.json)")
        if path:
            self.show_file(path)

    def show_file(self, path):
        """Show the map saved at `path` (offline: changes apply to the map), and add it to
        Open Recent."""
        try:
            with open(path) as f:
                model = json.load(f)
            if "devices" not in model or "issues" not in model:
                model = topology.build(model)
        except (OSError, ValueError, KeyError) as err:
            QMessageBox.warning(self, APP_NAME, "Could not open %s:\n%s" % (path, err))
            return
        self.source = path
        self.saved_path = path
        self._go_offline_quietly()  # a saved map is changed offline
        self._add_recent(path)
        self.first_fit = True
        self.log_last = None  # a saved map: the next scan's Log comparison starts afresh
        self.set_model(model)
        self.scan_label.setText("%s  ·  %s" % (os.path.basename(path), self._summary(model)))
        self.busy.hide()

    def save_map(self, ask=False):
        """Save the map: to the file it came from or was last saved to (Save), or a new one
        (Save As, or the first time)."""
        if not self.model:
            return
        path = self.saved_path if not ask else None
        if not path:
            name = self.saved_path or "network-map-%s.json" % time.strftime(
                "%Y-%m-%d-%H%M", time.localtime(self.model.get("generated") or time.time()))
            path, _ = QFileDialog.getSaveFileName(self, "Save Map As" if ask else "Save Map",
                                                  name, "Network maps (*.json)")
        if path:
            with open(path, "w") as f:
                json.dump(self.model, f, indent=1)
            self.saved_path = path
            self._add_recent(path)
