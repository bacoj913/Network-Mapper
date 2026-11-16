"""Network Tools (ping, trace route and the rest) and flashing a device. Part of the main window
(window.MainWindow)."""

import threading

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QInputDialog

from .. import company, eventlog, logins, nettools

from . import toolswindow
from .winbase import _main_ip, natural_key


class ToolsMixin:
    """Network Tools (ping, trace route and the rest) and flashing a device.
    (A part of window.MainWindow: its methods use the window's attributes.)"""

    # --- Network Tools ----------------------------------------------------------------------

    def _tools_window(self):
        """The Network Tools results window, created the first time it is needed."""
        if self.tools_window is None:
            self.tools_window = toolswindow.ToolsWindow(None)
        return self.own_window(self.tools_window)

    def _tool_target(self, title):
        """(name, address) for a tool: the selected device or switch, otherwise an address
        that the user enters."""
        if self.selected and self.model:
            kind, item_id = self.selected
            d = self._device(item_id) if kind == "device" else None
            s = next((x for x in self.model["switches"] if x["id"] == item_id), None)
            if d and d.get("ips"):
                return d["name"], _main_ip(d)
            if s and s.get("ip"):
                return s["name"], s["ip"]
        text, ok = QInputDialog.getText(self, title, "IP address or host name:")
        text = text.strip()
        return (text, text) if ok and text else (None, None)

    def tool(self, kind, name=None, ip=None):
        """Network Tools: "ping", "traceroute" or "lookup", on `ip` (otherwise the selection,
        otherwise an address that the user enters). The result goes to the Network Tools window
        and the Log."""
        title = {"ping": "Ping", "traceroute": "Traceroute", "lookup": "Look Up Name"}[kind]
        if ip is None:
            name, ip = self._tool_target(title)
            if not ip:
                return
        if kind == "ping":
            self.ping(name, ip)
            return
        if self.offline_mode and kind == "traceroute":
            self.details.show_note("Working offline: go back online to trace a route.")
            return
        heading = "%s %s%s" % (title, name, " (%s)" % ip if ip != name else "")
        self.mode_label.setText("%s…" % heading)
        demo = bool(self.options.get("demo")) and ip.startswith(("192.168.", "172.31."))

        def work():
            """On a background thread: run the lookup or traceroute, then report back through
            toolDone."""
            if kind == "lookup":
                text, ok = nettools.lookup(ip if ip != name or not demo else name)
                if demo:
                    text, ok = "%s is %s (demo network)" % (ip, name), True
                self.toolDone.emit(heading, [text], ok)
                return
            hops = [(1, ip, 0.4)] if demo else nettools.traceroute(ip)
            if isinstance(hops, str):
                self.toolDone.emit(heading, [hops], False)
                return
            self.toolDone.emit(heading, ["%2d  %-16s %s" % (
                hop, address or "*", "%.1f ms" % ms if ms is not None else "no response")
                for hop, address, ms in hops], bool(hops) and hops[-1][1] == ip)

        threading.Thread(target=work, daemon=True).start()

    def _tool_done(self, title, lines, ok):
        """A network tool finished: its lines go to the results window, and a summary to the
        status bar and the Log."""
        self._tools_window().add(title, lines)
        self._tools_window().show_now()
        summary = lines[0] if len(lines) == 1 else "%d hops%s" % (
            len(lines), "" if ok else ", destination not reached")
        self.mode_label.setText("%s: %s" % (title, summary))
        self.log_page.add([eventlog.entry("info" if ok else "warning", "Network Tools",
                                          "%s: %s" % (title, summary))])
        self._save_event_log()

    def trace_path(self, from_id=None):
        """Network Tools → Trace Path To…: the path from a device (the selected one) to
        another that the user chooses, switch by switch and port by port: highlighted on the
        map, and listed in the results."""
        if not self.model:
            return
        if from_id is None and self.selected and self.selected[0] == "device":
            from_id = self.selected[1]
        start = self._device(from_id) if from_id else None
        if not start:
            self.mode_label.setText("Trace Path: select a device first")
            return
        others = sorted((d for d in self.model["devices"] if d["id"] != from_id and
                         d.get("attachments")), key=lambda d: natural_key(d["name"]))
        if not others:
            return
        name, ok = QInputDialog.getItem(self, "Trace Path", "From %s to:" % start["name"],
                                        [d["name"] for d in others], 0, False)
        if not ok:
            return
        end = next(d for d in others if d["name"] == name)
        hops = nettools.path(self.model, from_id, end["id"],
                             "secondary" if self.network_view == "secondary" else "primary")
        title = "Trace Path %s → %s" % (start["name"], end["name"])
        if not hops:
            self.toolDone.emit(title, ["No path: a device's switch port is unknown, or the "
                                       "switches are not linked"], False)
            return
        self.path = hops
        self.act_clear_path.setEnabled(True)
        self.view.map.show_path(hops)
        self.details.show_note(nettools.path_text(hops))
        lines = []
        for hop in hops:
            if hop["kind"] == "switch":
                lines.append("%s: in %s, out %s" % (hop["name"], hop["in"] or "?",
                                                    hop["out"] or "?"))
            else:
                lines.append(hop["name"])
        self.toolDone.emit(title, lines, True)

    def clear_path(self):
        """Network Tools → Clear Path: remove the traced path and restore the map's own
        colors."""
        if self.path is None:
            return
        self.path = None
        self.act_clear_path.setEnabled(False)
        self._apply_overlays()  # the links' own colors back
        self._highlight()

    def _ping_done(self, name, text, reached):
        """A ping finished: its result goes to the results window, the Details panel, the
        status bar and the Log."""
        self._tools_window().add("Ping %s" % name, [text])
        message = "Ping %s: %s" % (name, text)
        self.details.show_note(message)
        self.mode_label.setText(message)
        self.log_page.add([eventlog.entry("info" if reached else "warning", "Ping", message)])
        self._save_event_log()

    def _flash_done(self, message):
        """A Flash Front Panel request finished: the device's response goes to the Details
        panel and the Log."""
        self.details.show_note(message)
        self.log_page.add([eventlog.entry("info", "Flash", message)])
        self._save_event_log()

    def rescan(self, forced=False):
        """Ask the scanner for a new scan with the current options (when offline, go back
        online instead, which scans). `forced`: the user asked for it (Rescan)."""
        if self.offline_mode:  # Rescan while offline: go back online (and compare)
            self.act_offline.setChecked(False)
            return
        if not self.engine:
            return
        if not self.card_chosen and not self.options.get("demo"):
            self.choose_card()  # (it scans once a card is chosen)
            return
        self.source = None
        options = dict(self.options)
        options["load"] = None
        # Logins given by device name: the address that device was found at.
        # The company profile fills in what Settings leaves unset (its logins after yours).
        options = company.apply_options(options, self.active_company())
        options["logins"] = logins.resolve(options.get("logins"), self.model)
        if not self.prefs.get("beta"):
            options["cable_test"] = "off"  # it writes to the switches (Settings → Beta)
        # Milan devices' link delay (Beta's cable lengths): never requested with Beta off.
        options["link_delay"] = bool(self.prefs.get("beta"))
        options["comms"] = self._comms_on(options)
        # Settings → Scan: only a rescan the user asks for removes devices that do not answer.
        options["prune_missing"] = bool(forced and options.get("prune_missing"))
        if not options.get("demo"):
            options["demo"] = False
        self.engine.scan(options)
        self.poll()

    def poll(self):
        """Every 0.7 s: ask the scanner for its status. Shows its progress, and takes a new map
        when there is one, and the events, traffic, pings and WAN state since the last poll."""
        # A saved map or offline design on screen: the scanner's results are not needed.
        if not self.engine or self.source or self.offline_mode:
            return
        try:
            status = self.engine.status()
        except (OSError, ValueError) as err:
            self.scan_label.setText("Scanner not responding: %s" % err)
            self.busy.hide()
            self.engine_error = str(err)
            self._show_connection()
            return
        self.engine_error = None
        self.log = status.get("log", [])
        scanning = status.get("scanning")
        if bool(scanning) != self.scanning:
            self.scanning = bool(scanning)
            self._show_connection()
        self.busy.setVisible(bool(scanning))
        self.act_rescan.setEnabled(not scanning)
        if scanning:
            self.scan_label.setText(self.log[-1].strip() if self.log else "Scanning…")
        elif status.get("model"):
            self.scan_label.setText(self._summary(status["model"]))
        # The generation increases with each finished scan: a new map to show.
        if status.get("generation") != self.generation and status.get("model"):
            self.generation = status["generation"]
            self.log_scan(status["model"], status.get("log") or [])
            self.set_model(status["model"])
            if self.pending_design is not None:  # back online from a design: compare
                QTimer.singleShot(0, self._compare_design)
        self.take_events(status.get("events") or [])
        self.take_rates(status.get("rates") or {})
        self._take_pings()
        self._take_internet()

    # --- flashing a device ----------------------------------------------------------------

    def flash(self):
        """Flash the selected device's front panel (identify), so that it can be located in
        the rack."""
        if not self.selected or self.selected[0] != "device" or not self.engine:
            return
        device_id = self.selected[1]
        if self.offline_mode:
            self.details.show_note("Working offline: go back online to flash devices.")
            return
        self.details.show_note("Sending…")

        def work():
            """On a background thread: send the identify, then report back through flashDone."""
            try:
                message = self.engine.identify(device_id)
            except Exception as err:  # network errors, a helper process that has exited
                message = str(err)
            self.flashDone.emit(message)

        threading.Thread(target=work, daemon=True).start()
