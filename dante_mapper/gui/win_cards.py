"""The network card chooser and the connection status. Part of the main window
(window.MainWindow)."""

import json
import os
import threading
import time

from PySide6.QtWidgets import QDialog

from .. import eventlog, netif, topology

from . import theme
from .winbase import dot_icon


class CardsMixin:
    """The network card chooser and the connection status.
    (A part of window.MainWindow: its methods use the window's attributes.)"""

    # --- network card and connection (bottom left) ------------------------------------------

    def _refresh_interfaces(self):
        """Every 10 s: list the computer's network cards again, in a thread (on Windows this
        starts PowerShell, which takes a second or more; the window must not wait for it)."""
        if getattr(self, "_listing_interfaces", False):
            return
        self._listing_interfaces = True

        def work():
            try:
                found = netif.interfaces()
            except Exception:  # unexpected output from a system tool must not break the window
                found = []
            self.interfacesFound.emit(found)
        threading.Thread(target=work, daemon=True).start()

    def choose_card(self):
        """Choose Network Card (when the app opens): on Scan, remember the card and scan on
        it; on Not Now, scan nothing until a card is chosen here or in the status bar."""
        if self.card_dialog is not None:
            return
        from .carddialog import CardDialog
        self.card_dialog = CardDialog(self, self.interfaces, self.options.get("interface"))
        try:
            if self.card_dialog.exec() != QDialog.Accepted:
                self._show_connection()
                return
            chosen = self.card_dialog.value()
        finally:
            self.card_dialog = None
        self.card_chosen = True
        self._use_card(chosen)

    def _use_card(self, chosen):
        """Remember network card `chosen`, show it in the status bar and scan on it."""
        self.options["interface"] = chosen
        self.options["demo"] = False
        self.options["load"] = None
        saved = {k: v for k, v in self.options.items() if k not in ("demo", "load")}
        self.settings.setValue("options", json.dumps(saved))
        index = self.iface_box.findData(chosen)
        if index >= 0:
            self.iface_box.blockSignals(True)
            self.iface_box.setCurrentIndex(index)
            self.iface_box.blockSignals(False)
        self._show_connection()
        self.rescan()

    def _take_interfaces(self, found):
        """The network cards listed: if they changed, refill the network card menu with the
        connected ones. A chosen card that is no longer connected: back to every card."""
        self._listing_interfaces = False
        if self.card_dialog is not None:  # the prompt is open: give it the cards too
            self.card_dialog.set_cards(found)
        chosen = self.options.get("interface") or ""
        if chosen and chosen != topology.WIRED and found and \
                not any(chosen in (i.name, i.ip) for i in found):
            self.options["interface"] = ""
            saved = {k: v for k, v in self.options.items() if k not in ("demo", "load")}
            self.settings.setValue("options", json.dumps(saved))
            self.log_page.add([eventlog.entry(
                "warning", "Scan", "Network card %s is not connected: scanning every card"
                % chosen)])
        if [(i.name, i.ip) for i in found] != [(i.name, i.ip) for i in self.interfaces] or \
                not self.iface_box.count():
            self.interfaces = found
            chosen = self.options.get("interface") or ""
            self.iface_box.blockSignals(True)  # refilling is not a choice: do not rescan
            self.iface_box.clear()
            self.iface_box.addItem("Every network card", "")
            self.iface_box.addItem("Every card except Wi-Fi", topology.WIRED)
            for i in found:
                self.iface_box.addItem("%s  ·  %s%s" % (i.name, i.ip, "  (Wi-Fi)" if i.wifi
                                                        else ""), i.name)
            index = self.iface_box.findData(chosen)
            if index < 0:  # chosen by its address rather than its name
                index = next((n + 2 for n, i in enumerate(found) if i.ip == chosen), 0)
            self.iface_box.setCurrentIndex(index)
            self.iface_box.blockSignals(False)
        self._show_connection()

    def _interface_picked(self, index):
        """A network card chosen in the status bar: remember it and scan on it."""
        chosen = self.iface_box.itemData(index) or ""
        if chosen == (self.options.get("interface") or "") and not self.options.get("demo") \
                and self.card_chosen:
            return
        self.card_chosen = True
        self._use_card(chosen)

    def connection(self):
        """(state, text) for the bottom left: "ok", "busy", "error" or "offline"."""
        if self.offline_mode:
            return "offline", "Working offline" + (
                "  ·  %s" % os.path.basename(self.saved_path) if self.saved_path else "")
        if self.engine_error:
            return "error", "Scanner not responding"
        if self.options.get("demo"):
            return "ok", "Demo network"
        if not self.card_chosen and not self.source:
            return "idle", "No network card chosen: not scanning"
        chosen = self.options.get("interface") or ""
        up = [i for i in self.interfaces if not chosen or chosen in (i.name, i.ip) or
              (chosen == topology.WIRED and not i.wifi and not i.virtual)]
        if not up:
            return "error", "Not connected" + (
                " (no wired card)" if chosen == topology.WIRED else
                " (%s)" % chosen if chosen else "")
        if self.scanning:
            return "busy", "Scanning…"
        if self.engine is None:
            return "busy", "Starting…"
        if len(up) == 1:
            net = up[0].network
            return "ok", "Connected  ·  %s/%d" % (up[0].ip, net.prefixlen)
        return "ok", "Connected  ·  %d network cards" % len(up)

    def _show_connection(self):
        """The status bar's connection light and text, as they are now."""
        state, text = self.connection()
        color = {"ok": theme.STATUS["ok"], "busy": theme.STATUS["warning"],
                 "error": theme.STATUS["error"], "offline": theme.STATUS["info"],
                 "idle": theme.STATUS["info"]}[state]
        self.conn_dot.setPixmap(dot_icon(color, 12).pixmap(12, 12))
        self.conn_dot.setToolTip({
            "ok": "Connected",
            "busy": "Scanning or starting",
            "error": "Not connected, or scanner not responding",
            "offline": "Working offline",
            "idle": "Choose a network card to scan",
        }[state])
        self.conn_label.setText(text)

    def _summary(self, m):
        """One line about map `m` for the status bar: its devices, switches and flows, and
        when it was scanned."""
        when = time.strftime("%H:%M", time.localtime(m.get("generated") or time.time()))
        n_dev, n_sw, n_flow = len(m["devices"]), len(m["switches"]), len(m["flows"])
        return "%d device%s  ·  %d switch%s  ·  %d flow%s  ·  scanned at %s" % (
            n_dev, "" if n_dev == 1 else "s", n_sw, "" if n_sw == 1 else "es",
            n_flow, "" if n_flow == 1 else "s", when)
