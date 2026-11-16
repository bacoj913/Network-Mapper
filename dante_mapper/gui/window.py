"""The app's main window.

    Network      the map: switches with their devices, and the links between them
    Devices      every device in a sortable, searchable table
    Flows        every audio flow (Dante subscriptions and AVB stream bindings), as a grid
    Connections  talkers on the left, listeners on the right, a line for each connection
    Clock        PTP leaders and gPTP grandmasters, their followers, sample rates and lock
    Config       the selected device's configuration: a managed switch's ports (VLANs tagged /
                 untagged, trunks, LAGs, PoE) and VLANs; an intercom system's beltpacks,
                 channels and ports; a Dante device's settings
    Log          errors and events, from scan to scan

On the left, the sidebar lists errors, groups, devices and switches; on the right, the Details
panel shows the selected device, switch or flow, with Flash Front Panel. The scanner runs in
the background (engine.py).
"""

import html
import json
import os
import re
import sys
import threading
import time

from PySide6.QtCore import QEvent, QSettings, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (QAction, QBrush, QColor, QDesktopServices, QImage, QKeySequence,
                           QPainter, QStandardItem)
from PySide6.QtWidgets import (QApplication, QDialog, QFileDialog, QLabel, QMainWindow,
                               QMessageBox, QPlainTextEdit, QTableView, QVBoxLayout)

from .. import (__version__, bugreport, colorcode, company, engine, eventlog, exports,
                layout as L, netif, pinger, profilelock, report, roles, routes, topology)

from . import errorswindow, keydialog, mapview, theme
from .settingsdialog import SettingsDialog
from . import switches
from .switches import OWN_COLOR_ROLE, paint_vlan
from .widgets import Blinker, empty_model, issue_lines
from .winbase import (_avb_error_counts, _main_ip, _media_clock, _vlan_text, APP_NAME, CalmStyle,
                      COLUMN_CAPS, DetailsPanel, DEVICE_COLUMN_TIPS, DEVICE_COLUMNS, device_text,
                      DockTitle, dot_icon, esc, EXPORT_TITLES, HELP_URL, INTERNET, KEEP_AT_START,
                      KEEP_OPTIONS, KIND_NAMES, KNOWN_NAMES, MAX_COLUMN, natural_key, PAGES,
                      PLACEHOLDERS, POWER_CHECK_SECONDS, REREAD_DELAY, SORT_ROLE,
                      start_from_defaults, STATE_VERSION, TABLE_PAGES, VIEWS, WORKSPACES)
from .win_avb import AvbAccessMixin
from .win_build import BuildMixin
from .win_cards import CardsMixin
from .win_details import DetailsMixin
from .win_eventlog import EventLogMixin
from .win_find import FindMixin
from .win_internet import InternetMixin
from .win_labels import LabelsMixin
from .win_menus import MenusMixin
from .win_offline import OfflineMixin
from .win_settings import SettingsMixin
from .win_tools import ToolsMixin
from .win_workspaces import WorkspacesMixin

# (the shared names, from winbase, are used from here by other modules too)
__all__ = [
    "SettingsDialog",
    "APP_NAME", "PAGES", "PLACEHOLDERS", "HELP_URL", "KIND_NAMES", "esc", "_vlan_text",
    "dot_icon", "INTERNET", "_main_ip", "_media_clock", "_avb_error_counts", "DetailsPanel",
    "DockTitle", "SORT_ROLE", "EXPORT_TITLES", "DEVICE_COLUMNS", "DEVICE_COLUMN_TIPS",
    "TABLE_PAGES", "REREAD_DELAY", "POWER_CHECK_SECONDS", "KNOWN_NAMES", "MAX_COLUMN",
    "COLUMN_CAPS", "STATE_VERSION", "VIEWS", "WORKSPACES", "natural_key", "device_text",
    "KEEP_AT_START", "KEEP_OPTIONS", "start_from_defaults", "MainWindow", "CalmStyle",
    "render_scene", "run"]


class MainWindow(BuildMixin, AvbAccessMixin, ToolsMixin, CardsMixin, OfflineMixin,
                 EventLogMixin, LabelsMixin, MenusMixin, InternetMixin, FindMixin, DetailsMixin,
                 SettingsMixin, WorkspacesMixin, QMainWindow):
    """The app's main window: the pages (Network, Devices, Flows, …), the sidebar and the
    Details panel, the menus and toolbar, and the scanner behind them."""

    engineReady = Signal(object, str)
    interfacesFound = Signal(list)  # from the thread that lists the network cards
    flashDone = Signal(str)  # from the thread that sent the identify
    deviceSettingsDone = Signal(str, str)  # (severity, message), from a device change thread
    ampPowerRead = Signal(str, bool)  # (device id, in standby), read back after a change
    pingDone = Signal(str, str, bool)  # name, result, reached (from the ping's thread)
    toolDone = Signal(str, object, bool)  # title, result lines, ok (Network Tools' threads)
    routeDone = Signal(bool, str)  # from the thread that sent a routing change

    def __init__(self, options):
        """Load the saved settings and options (`options` from the command line take
        precedence), build the window, and start polling the scanner."""
        super().__init__()
        self.settings = QSettings()  # the app's own (organization and name set in run())
        # Settings saved by earlier versions under their old names.
        for old, new in (("colour_code", "color_code"),):
            if self.settings.contains(old) and not self.settings.contains(new):
                self.settings.setValue(new, self.settings.value(old))
            self.settings.remove(old)
        if self.settings.value("pref_start_default") in (True, "true", "1", 1):
            start_from_defaults(self.settings)
        self.options = dict(engine.DEFAULTS)
        saved = self.settings.value("options")
        if saved:
            try:
                self.options.update(json.loads(saved))
            except (TypeError, ValueError):
                pass
        if self.settings.value("prune_default_on") is None:  # (on by default since 2026-11)
            self.options["prune_missing"] = True
            self.settings.setValue("prune_default_on", True)
            self.settings.setValue("options", json.dumps(
                {k: v for k, v in self.options.items() if k not in ("demo", "load")}))
        for key, value in options.items():
            if value not in (None, "", [], False) or key in ("demo", "load"):
                self.options[key] = value
        # A card saved from an earlier session that is not connected now (a USB adapter
        # unplugged, or renamed by macOS from en16 to en17): scan every card instead.
        self.card_not_found = None
        saved_card = self.options.get("interface")
        if saved_card and not options.get("interface") and not self.options.get("demo") and \
                not self.options.get("load") and not topology.pick_interfaces(saved_card):
            self.card_not_found = saved_card
            self.options["interface"] = ""
        self.dark = self.settings.value("dark", True, type=bool)
        self.prefs = self._load_prefs()
        eventlog.LIMIT = int(self.prefs["log_limit"])
        # Devices that went offline, listed in Errors until they return (from the last session
        # only with Settings → Errors & Log → Keep the Log and Errors when the app closes).
        try:
            self.offline = json.loads(self.settings.value("offline_devices", "{}") or "{}") \
                if self.prefs["keep_log"] else {}
        except ValueError:
            self.offline = {}
        self.colorblind = self.settings.value("colorblind", False, type=bool)
        self.vibrant = self.settings.value("vibrant", True, type=bool)
        theme.set_mode(self.dark, self.colorblind, self.vibrant)
        self.engine = None
        self.model = self.raw_model = None
        self.generation = -1
        self.selected = None  # ("device"|"hub"|"flow", id)
        self.source = None  # the path of an opened map, while one is shown
        # Events heard between scans (the scanner keeps listening: see monitor.py), and the
        # live errors they cause: a device offline, until it is heard again.
        self.event_seq = 0
        self.live_issues = {}  # device id -> issue
        self.live_reported = {}  # device id -> "offline" / "online": the scan need not log it
        # Offline mode: changes apply to the map on screen (a design), not to the network.
        # Clear Log: each counter's value at that time (a switch port's input errors, its
        # discards); its error is shown again only if the count increases. Problems that still
        # apply remain.
        try:
            self.counter_baseline = json.loads(self.settings.value("counter_baseline", "{}")
                                               or "{}")
        except ValueError:
            self.counter_baseline = {}
        self.offline_mode = False
        self.design_dirty = False  # changed since going offline
        self.pending_design = None  # when going back online: the design, to compare with the scan
        self.saved_path = None  # where Save writes: the map last opened or saved
        self.first_fit = True
        self.setWindowTitle(APP_NAME)
        self.resize(1440, 900)
        self._build()
        self._click_off_everywhere()
        Blinker.shared().tick.connect(self._blink_rows)
        self.engineReady.connect(self._engine_ready)
        self.flashDone.connect(self._flash_done)
        self.deviceSettingsDone.connect(self.device_settings_logged)
        self.ampPowerRead.connect(self.amp_power_read)
        self.pingDone.connect(self._ping_done)
        self.toolDone.connect(self._tool_done)
        self.routeDone.connect(self._route_done)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.timer.start(300)  # (a device going offline is shown within about a second)
        self.auto_timer = QTimer(self)  # Settings → General → Rescan automatically
        self.auto_timer.timeout.connect(self._auto_rescan)
        self.apply_prefs(self.prefs, initial=True)
        geometry = self.settings.value("geometry")
        if geometry is not None:
            self.restoreGeometry(geometry)
        state = self.settings.value("windowState")
        # The layout saved by this version (a panel closed in an older version stays shown),
        # otherwise the default.
        if state is None or not self.restoreState(state, STATE_VERSION):
            for dock in (self.status_dock, self.details_dock):
                dock.show()
        for dock in (self.status_dock, self.details_dock):
            dock.setFloating(False)

    # --- the engine -----------------------------------------------------------------------

    def set_engine(self, eng, mode):
        """Give the window its scanner (`mode` describes it for the status bar). Safe to call
        from any thread."""
        self.engineReady.emit(eng, mode)

    def _engine_ready(self, eng, mode):
        """The scanner is ready: open what Settings → Startup specifies (a saved map, a new
        design) or start the first scan."""
        self.engine = eng
        self.mode_label.setText(mode)
        self._show_connection()
        startup = self.prefs["startup"]
        last = (self._recent() or [""])[0]
        if self.options.get("load"):
            self.show_file(self.options["load"])
        elif startup == "design" and not self.options.get("demo"):
            self.new_design()
        elif startup == "last" and last and os.path.exists(last) and \
                not self.options.get("demo"):
            self.show_file(last)
        else:
            self.rescan()

    # --- showing a map --------------------------------------------------------------------

    def take_rates(self, rates):
        """The switches' current traffic ({switch IP: {port: [in, out]}}), onto the map."""
        if not self.model:
            return
        by_ip = {s.get("ip"): s["id"] for s in self.model["switches"]}
        rates = {by_ip[ip]: ports for ip, ports in rates.items() if ip in by_ip}
        if rates != self.rates:
            had = {k for k, ports in self.rates.items() for p in ports}
            self.rates = rates
            self._apply_overlays()
            # Card width "Fit contents": traffic appearing on a row can make it the widest.
            if had != {k for k, ports in rates.items() for p in ports} and \
                    self.prefs.get("card_width") == "fit" and self._fit_cards():
                self._redraw()

    def _overlays_changed(self, *_args):
        """A Map Overlays item was turned on or off: remember them all and redraw them."""
        for key, act in (("overlay_traffic", self.act_traffic), ("overlay_load", self.act_load),
                         ("overlay_cable", self.act_cable), ("overlay_ping", self.act_ping),
                         ("overlay_ports", self.act_ports), ("overlay_vlans", self.act_vlans)):
            self.settings.setValue(key, act.isChecked())
        self._ping_targets()
        self._apply_overlays()
        if self.prefs.get("card_width") == "fit" and self.model and self._fit_cards():
            self._redraw()  # the rows now need another width

    def _fit_cards(self):
        """Card width "Fit contents": True if the cards need another width (set here) for
        the widest row to be shown in full."""
        rows = getattr(self.view.map, "rows", {}).values()
        need = max((row.needed_width() for row in rows if hasattr(row, "needed_width")),
                   default=0)
        before = L.NODE_W
        L.set_card_width("fit", need)
        return abs(L.NODE_W - before) > 1

    def _apply_overlays(self):
        """Draw the overlays that are on (traffic, link load, cables, pings, ports) onto the
        map, keeping a traced path highlighted."""
        scene = self.view.map
        if hasattr(scene, "set_overlays"):  # (the map style draws them)
            scene.set_overlays(self.rates, self.act_traffic.isChecked(),
                               self.act_load.isChecked(),
                               self.act_cable.isChecked() and bool(self.prefs.get("beta")),
                               self.pings if self.act_ping.isChecked() else None,
                               self.act_ports.isChecked(), self.act_vlans.isChecked(),
                               self.act_addresses.isChecked())
            if self.path:  # the traced path remains highlighted through new traffic
                scene.show_path(self.path)

    def _ping_targets(self):
        """Ping Times on: ping the map's devices (the demo's times are simulated); off: stop."""
        live = self.act_ping.isChecked() and self.model and not self.offline_mode and \
            not self.source and not self.options.get("demo")
        if live:
            self.pinger.watch([_main_ip(d) for d in self.model["devices"]
                               if d.get("ips") and d["kind"] != "self"])
            self.pinger.start()
        else:
            self.pinger.stop()
        if not self.act_ping.isChecked():
            self.pings = {}
        self._take_pings()

    def _take_pings(self):
        """The latest ping times onto the map (every poll, while Ping Times is on)."""
        if not self.act_ping.isChecked() or not self.model:
            return
        if self.options.get("demo"):
            replies = pinger.demo_replies(self.model)
        elif self.offline_mode or self.source:
            replies = {}
        else:
            replies = self.pinger.snapshot()
        pings = {}
        for d in self.model["devices"]:
            ip = _main_ip(d) if d.get("ips") else None
            if ip in replies and replies[ip]:
                ms, loss, _ = pinger.summary(replies[ip])
                pings[d["id"]] = pinger.text(ms, loss)
        if pings != self.pings:
            self.pings = pings
            self._apply_overlays()
            if self.prefs.get("card_width") == "fit" and self._fit_cards():
                self._redraw()

    def take_events(self, events):
        """The events heard since the last poll (in the order they occurred), into the Log. A
        device going offline or returning changes its state at once (map, Devices, Errors),
        without waiting for a scan."""
        new = [e for e in events if e.get("seq", 0) > self.event_seq]
        if not new or self.offline_mode:
            return
        self.event_seq = max(e["seq"] for e in new)
        self.log_page.add([{k: v for k, v in e.items() if k not in ("seq", "state")}
                           for e in new])
        self._save_event_log()
        changed = False
        for e in new:
            # A device, or a switch (the presence check watches those too).
            ref = "device" if e.get("device") else "switch"
            device = e.get(ref)
            if not device or e.get("state") not in ("offline", "online"):
                continue
            self.live_reported[device] = e["state"]
            if e["state"] == "offline":
                self.live_issues[device] = {"severity": e.get("severity") or "error",
                                            ref: device, "live": True,
                                            "text": "%s: %s" % (e["source"], e["text"])}
            else:
                self.live_issues.pop(device, None)
            changed = True
        if changed and self.raw_model:
            self.set_model(self.raw_model)

    def set_model(self, model):
        """Show a new map (`model`, as scanned) on every page, with the user's labels and
        groups and the live errors heard since; the selection is kept if it still exists."""
        self.raw_model = model  # as scanned; self.model has the user's labels on it
        self.model = self._labeled(model)
        ids = {d["id"] for d in self.model["devices"]} | \
            {s["id"] for s in self.model.get("switches", [])}
        live = [i for device, i in self.live_issues.items() if device in ids]
        if live:  # heard since the scan: a device that is now offline
            self.model = dict(self.model, issues=live + list(self.model["issues"]))
        if self.group:
            self._group_now = self.group_ids(self.group)
        self._redraw(fit=self.first_fit)
        self.first_fit = False
        self._ping_targets()  # the devices to ping, as the map has them now
        self._watch_internet()
        self._refresh_pages(TABLE_PAGES)  # (the one shown now; the others when shown)
        self.connections_page.canvas.show_model(self._grouped(self.model), self.colors)
        self._fill_issues()
        if self.selected:
            self.select(*self.selected, center=False)
        else:
            self.select(None, None)

    def _redraw(self, *_args, fit=False):
        """Draw the map again (for the network shown, the group, Audio Devices Only, Link
        Labels and the window's shape); `fit` zooms it to fit afterwards."""
        self.settings.setValue("audio_only", self.act_audio.isChecked())
        self.settings.setValue("hide_unresolved", self.act_unresolved.isChecked())
        self.settings.setValue("show_link_labels", self.act_labels.isChecked())
        # (PA View turned on or off directly: the view follows.)
        if self.act_pa.isChecked() != (self.view_mode == "pa"):
            self.view_mode = "pa" if self.act_pa.isChecked() else "audio"
            self._show_view()
        self.settings.setValue("pa_view", self.act_pa.isChecked())
        self.settings.setValue("view_mode", self.view_mode)
        aspect = self.view.aspect()
        view = self._network_switch()
        moved = self.moved()
        self.act_reset_moved.setEnabled(bool(moved))
        pa = self._pa_codes() if self.act_pa.isChecked() and self.model else None
        self.view.map.show_model(self._with_internet(self._grouped(
                                     topology.network_model(self.model, view))),
                                 self.colors, show_other=not self.act_audio.isChecked(),
                                 show_labels=self.act_labels.isChecked(), aspect=aspect,
                                 moved=moved, pa=pa)
        self.view.laid_out_for = aspect
        self._apply_overlays()  # traffic, load and cables onto the newly drawn map
        if self.prefs.get("card_width") == "fit" and self._fit_cards():
            self.view.map.show_model(self._with_internet(self._grouped(
                                         topology.network_model(self.model, view))),
                                     self.colors, show_other=not self.act_audio.isChecked(),
                                     show_labels=self.act_labels.isChecked(), aspect=aspect,
                                     moved=moved, pa=pa)
            self._apply_overlays()
        self.view.make_room()  # the map may have changed size
        if fit or self.view.auto_fit:  # a new map, or one kept zoomed to fit: fit it again
            QTimer.singleShot(0, self.view.show_start)
        if self.selected:
            self._highlight()

    # -- PA View: the color code ------------------------------------------------------

    def color_rules(self):
        """The color code's rules: the defaults, with what Settings has saved over them."""
        try:
            saved = json.loads(self.settings.value("color_code", "") or "{}")
        except ValueError:
            saved = {}
        company = self.active_company() or {}
        rules = colorcode.merged(saved if isinstance(saved, dict) else {},
                                 company.get("color_code"))
        return colorcode.amp_zone_colors(rules, company.get("naming"))

    def active_company(self):
        """The company profile when it is imported and in use, else None."""
        if getattr(self, "company", None) is None or not hasattr(self, "act_use_profile"):
            return None
        return self.company if self.act_use_profile.isChecked() else None

    def load_naming_profile(self):
        """The imported company profile (Import Company Profile…) and its naming convention,
        or None. A locked one is opened with the vendor key kept with it."""
        data = self.settings.value("naming_profile", "") or ""
        try:
            if data and profilelock.is_locked(data):
                data = profilelock.unlock(data, self.settings.value("naming_profile_key", ""))
            self.company = company.load(data) if data else None
            self.company_data = company.parse(data) if data else None  # (Show Contents…)
        except ValueError:
            self.company = self.company_data = None
        self.naming_profile = (self.company or {}).get("naming")
        self.act_remove_profile.setEnabled(self.company is not None)
        self.act_use_profile.setEnabled(self.company is not None)
        if self.company is not None:
            self.act_use_profile.setText("Use Company Profile: %s" % (
                self.company.get("name") or "imported"))
        else:
            self.act_use_profile.setText("Use Company Profile")
        return self.company

    def _use_profile_toggled(self):
        """File → Use Company Profile: the profile's naming, logins and defaults used, or not
        (it stays imported, with its key). Logins take effect at the next scan."""
        self.settings.setValue("use_naming_profile", self.act_use_profile.isChecked())
        if self.raw_model:
            self.set_model(self.raw_model)  # (its VLAN labels too)

    def show_profile_contents(self):
        """Settings → General → Company Profile → Show Contents…: what the profile holds."""
        from . import profileview
        if self.company_data:
            contents = profileview.ProfileContents(self.company_data, None)
            contents.setAttribute(Qt.WA_DeleteOnClose)
            self.own_window(contents)

    def open_profile_manager(self):
        """File → Company Profile Manager…: write and lock a company profile."""
        from . import profilemanager
        if self.profile_manager is None:
            self.profile_manager = profilemanager.ManagerWindow(self.settings)
        self.profile_manager.show()
        self.profile_manager.raise_()
        self.profile_manager.activateWindow()

    def import_profile(self):
        """File → Import Company Profile…: a company's naming convention, switch logins and
        defaults (a JSON file, see docs/company-profiles.md), kept in this computer's
        settings. A plain naming profile is accepted too."""
        path, _ = QFileDialog.getOpenFileName(
            self, "Import Company Profile", "",
            "Company profile (*.nmprofile *.json);;All files (*)")
        if not path:
            return
        key = ""
        try:
            with open(path, encoding="utf-8") as f:
                data = f.read()
            text = data
            if profilelock.is_locked(data):
                # A company's locked profile: it opens only with the vendor key, asked once.
                key = keydialog.ask_key(self, "Import Company Profile")
                if key is None:
                    return
                text = profilelock.unlock(data, key)
            profile = company.load(text)
        except (OSError, ValueError) as err:
            QMessageBox.warning(self, "Import Company Profile", str(err))
            return
        self.settings.setValue("naming_profile", data)
        self.settings.setValue("naming_profile_key", key)
        self.load_naming_profile()
        self.log_page.add([eventlog.entry(
            "info", "Settings", "Company profile imported: %s (%s)" % (
                profile.get("name") or os.path.basename(path), company.summary(profile)))])
        if self.model:
            self._redraw()

    def remove_profile(self):
        """File → Remove Company Profile: forget the imported profile and its key."""
        self.settings.remove("naming_profile")
        self.settings.remove("naming_profile_key")
        self.load_naming_profile()
        self.log_page.add([eventlog.entry("info", "Settings", "Company profile removed")])
        if self.model:
            self._redraw()

    def _amp_tapes(self):
        """The cable colors set by hand (Set Cable Tape…): {amplifier MAC: {"tape": [color
        names], "label"}}."""
        try:
            saved = json.loads(self.settings.value("amp_tapes", "") or "{}")
        except ValueError:
            saved = {}
        saved = saved if isinstance(saved, dict) else {}
        if self.options.get("demo") == "pa" and self.model:  # the demo's, under your own
            from .. import demo
            for d in self.model["devices"]:
                if d["name"] in demo.PA_TAPES and d.get("macs"):
                    saved.setdefault(d["macs"][0], demo.PA_TAPES[d["name"]])
        return saved

    def _pa_codes(self):
        """PA View's color code for the map: {"switches": {switch id: {"tape":
        [colors], "side", "side_color", "text"}}, "amps": {device id: {"tape", "label",
        "hand", "spare_color"}}}, the colors as drawn (hex). An amplifier's comes from the
        colors set by hand, else its name read with the naming profile."""
        rules = self.color_rules()

        def hex_of(name):
            """A color name as drawn."""
            return colorcode.hex_of(name, rules)
        switches = {}
        for switch_id, code in colorcode.assign(self.model, rules).items():
            switches[switch_id] = {
                "tape": [hex_of(c) for c in (code["base"], code["stripe"]) if c],
                "side": code["side"],
                "side_color": hex_of(code["side_color"]) if code["side_color"] else None,
                "text": code["text"]}
        by_hand = self._amp_tapes()
        amps = {}
        for d in self.model["devices"]:
            # Any audio device: the naming profile says which names are amplifiers'.
            if d["kind"] not in topology.AUDIO_KINDS:
                continue
            if d["kind"] == "amplifier" or (d.get("role") or "").lower() == "amplifier":
                # No cable colors yet: the no-tape stripe, and (if wanted) a place for its
                # label.
                amps[d["id"]] = {"amp": True, "tape": [hex_of(rules["no_tape"])],
                                 "placeholder": bool(rules["placeholder"])}
            hand = next((by_hand[m] for m in d.get("macs") or [] if m in by_hand), None)
            if hand:
                amps[d["id"]] = {"tape": [hex_of(c) for c in hand.get("tape") or []],
                                 "label": hand.get("label") or "", "hand": True,
                                 "spare_color": None, "amp": True}
                continue
            read = colorcode.amp_label(
                d.get("original_name") or d["name"],
                self.naming_profile if self.act_use_profile.isChecked() else None, rules)
            if read and (read["tape"] or read["label"] != d["name"]):
                amps[d["id"]] = {"tape": [hex_of(c) for c in read["tape"]],
                                 "label": read["label"], "hand": False,
                                 "spare_color": hex_of(read["spare_color"])
                                 if read["spare_color"] else None, "amp": True}
        try:
            style = json.loads(self.settings.value("color_code", "") or "{}").get("style")
        except (ValueError, AttributeError):
            style = None
        return {"switches": switches, "amps": amps,
                "copies": self._pa_copies() if rules["secondary_rows"] else [],
                "style": style or "tape"}

    def _pa_copies(self):
        """PA System, both networks: each device on both is listed under its secondary switch
        too; one on the primary only, in a rack whose secondary switch has the others, is
        listed there grayed, as missing. [(device id, switch id, missing)]."""
        if self._network_switch() != "both" or not topology.has_secondary(self.model):
            return []
        names = {s["id"]: s["name"] for s in self.model["switches"]}
        twins = {}  # primary switch id → its secondary twin's (by name: -PRI → -SEC)
        by_name = {n.upper(): i for i, n in names.items()}
        for i, n in names.items():
            twin = by_name.get(re.sub(r"PRI(MARY)?\b", lambda m: "SEC" if m.group(0) ==
                                      "PRI" else "SECONDARY", n.upper()))
            if twin and twin != i:
                twins[i] = twin
        copies, on_twin = [], set()
        for d in self.model["devices"]:
            atts = [a for a in d["attachments"] if a["switch"] in names]
            first = next((a for a in atts if a.get("network") != "secondary"), None)
            for a in atts:
                if a is not first and a.get("network") == "secondary":
                    copies.append((d["id"], a["switch"], False))
                    on_twin.add(a["switch"])
        for d in self.model["devices"]:
            atts = [a for a in d["attachments"] if a["switch"] in names]
            if len(atts) == 1 and atts[0].get("network") != "secondary" and \
                    twins.get(atts[0]["switch"]) in on_twin:
                copies.append((d["id"], twins[atts[0]["switch"]], True))
        return copies

    def set_cable_tape(self, device_id):
        """Set Cable Tape…: an amplifier's cable colors and fanout label, by hand (for one
        whose name does not follow the amp name formats, such as a Milan amplifier), in one
        window: one or two colors and the label. Kept by its MAC address; Clear forgets them."""
        d = self._device(device_id)
        if not d or not d.get("macs"):
            return
        tapes = self._amp_tapes()
        mine = next((tapes[m] for m in d["macs"] if m in tapes), {})
        from .tapedialog import TapeDialog
        dialog = TapeDialog(d["name"], mine.get("tape"), mine.get("label") or "")
        if dialog.exec() != QDialog.Accepted:
            return
        for m in d["macs"]:
            tapes.pop(m, None)
        tape = dialog.tape()
        if tape and not dialog.cleared:  # (no color, or Clear: the tape is removed)
            tapes[d["macs"][0]] = {"tape": tape, "label": dialog.fanout_label()}
        self.settings.setValue("amp_tapes", json.dumps(tapes))
        if self.model:
            self._redraw()

    def _refresh_pages(self, pages):
        """These pages (of TABLE_PAGES) show the latest map: the one shown, now; the others
        when they are next shown (page_now). Rebuilding every page on every update (a live
        event, a device read again) is most of a redraw on a large network.
        fill_hidden_pages: every page at once (the self-test, which reads hidden pages)."""
        stale = getattr(self, "stale_pages", set())
        stale |= set(pages)
        self.stale_pages = stale
        shown = PAGES[self.tabs.currentIndex()] if hasattr(self, "tabs") else None
        for page in list(stale):
            if page == shown or getattr(self, "fill_hidden_pages", False):
                self.page_now(page)

    def page_now(self, page):
        """Fill `page` from the latest map if it is not yet (see _refresh_pages)."""
        if page not in getattr(self, "stale_pages", set()) or not self.model:
            return
        self.stale_pages.discard(page)
        if page == "Devices":
            self._fill_devices_now()
        elif page == "Flows":
            self.routing_view.show_model(self._grouped(self.model))
        elif page == "Config":
            self.switches_page.show_model(self.model, self.colors)
        elif page == "Clock":
            self.clock_page.show_model(self.model, self.colors)

    def _fill_devices(self):
        """The Devices table from the latest map (now if it is shown, see _refresh_pages)."""
        self._refresh_pages({"Devices"})

    def devices_table_now(self):
        """The Devices table, filled from the latest map if it is not yet."""
        self.page_now("Devices")

    def _fill_devices_now(self):
        """Fill the Devices table from the map: a row per device shown, its problems in the
        Status column, the rows with errors flashing."""
        m = self.devices_model
        empty_model(m)
        redundant = topology.has_secondary(self.model)
        columns = [c for c in DEVICE_COLUMNS if redundant or c != "Secondary"]
        m.setHorizontalHeaderLabels(columns)
        for i, column in enumerate(columns):  # (set again with the headers, on every refill)
            if column in DEVICE_COLUMN_TIPS:
                m.setHeaderData(i, Qt.Horizontal, DEVICE_COLUMN_TIPS[column], Qt.ToolTipRole)
        switches = {s["id"]: s["name"] for s in self.model["switches"]}
        vlan_info = self.vlan_info()
        vlan_labels = {k: v.get("label", "") for k, v in vlan_info.items()}
        severity = self._severity()
        # Each device's errors and warnings, for its Status cell and tooltips.
        self.blinking_rows = []
        problems = {}
        for issue in self.model["issues"]:
            if issue.get("device") and issue["severity"] in ("error", "warning"):
                problems.setdefault(issue["device"], []).append(issue)
        for d in self.model["devices"]:
            if self.audio_only(d) or (self.group is not None and d["id"] not in self._group_now):
                continue
            # The values, column by column (a Powersoft amplifier's power from its own API).
            a = topology.primary_attachment(d)
            second = next((x for x in d["attachments"] if x.get("network") == "secondary"), None)
            clock = d.get("clock") or {}
            u = d.get("unica") or {}
            power = "Standby" if u.get("standby") is True else "On" if u.get("standby") is \
                False else ("DMD" if u.get("dmd") else "") if u else ""
            mine = problems.get(d["id"], [])
            errors = sum(1 for i in mine if i["severity"] == "error")
            warnings = len(mine) - errors
            status = ", ".join(x for x in (
                "%d error%s" % (errors, "" if errors == 1 else "s") if errors else "",
                "%d warning%s" % (warnings, "" if warnings == 1 else "s") if warnings else "")
                if x) or "OK"
            by_column = {
                "Name": d["name"], "Status": status,
                "Type": "  ·  ".join(x for x in (roles.role_text(d), ", ".join(
                    p for p in d.get("protocols") or [] if p in ("Dante", "Milan", "AVB")))
                    if x) or KIND_NAMES.get(d["kind"], ""),
                "Model": " ".join(x for x in (d.get("manufacturer"), d.get("model")) if x),
                "IP": _main_ip(d), "MAC": ", ".join(d.get("macs") or []),
                "Switch": "  ".join(x for x in (switches.get(a.get("switch"), ""),
                                                a.get("port") or "") if x),
                "VLAN": _vlan_text(a), "Speed": L.speed_text(a.get("speed")),
                "VLAN Label": vlan_labels.get(str(a.get("vlan"))) or "" if a.get("vlan") is not None
                else "",
                "Secondary": ("%s %s" % (switches.get(second["switch"], ""), second["port"]))
                if second else ("Seen" if "secondary" in (d.get("networks") or []) else ""),
                "Channels": "%s × %s" % (d["tx_count"], d["rx_count"])
                if d.get("tx_count") is not None else "",
                "Rate": str(d["sample_rate"]) if d.get("sample_rate") else "",
                "Clock": " · ".join(x for x in (
                    ("★ Leader" if clock.get("role") == "leader" else "Follower") if clock
                    else "", _media_clock(d)) if x),
                "Power": power,
            }
            # The row: each cell knows its device (UserRole) and sorts naturally (SORT_ROLE).
            values = [by_column[c] for c in columns]
            row = []
            for v in values:
                item = QStandardItem(v)
                item.setData(d["id"], Qt.UserRole)
                item.setData(natural_key(v), SORT_ROLE)
                if v:
                    item.setToolTip(v)  # in full, if the column truncates it
                if topology.in_standby(d):  # an amplifier in standby: grayed out
                    item.setForeground(self.colors["faint"])
                row.append(item)
            row[columns.index("IP")].setToolTip(", ".join(d.get("ips") or []))
            if a.get("vlan") is not None:  # the VLAN's color and usage
                info = vlan_info.get(str(a["vlan"])) or {}
                paint_vlan(row[columns.index("VLAN Label")], info.get("color"))
                if info.get("usage"):
                    row[columns.index("VLAN Label")].setToolTip(info["usage"])
            # Abbreviated cells, spelled out (a fact or a few words, no more).
            media = _media_clock(d)
            cell_tips = {
                "Clock": "<br>".join(x for x in (
                    ("★ PTP clock leader" if clock.get("role") == "leader" else
                     "PTP clock follower") if clock else "",
                    "Media clock %s" % media.lower() if media else "") if x),
                "Power": "Controlled by ArmoniaPlus DMD" if power == "DMD" else "",
                "Channels": "%s transmit × %s receive" % (d["tx_count"], d["rx_count"])
                if d.get("tx_count") is not None else "",
                "Secondary": "Seen on the secondary network; port unknown"
                if by_column["Secondary"] == "Seen" else "",
            }
            for column, tip in cell_tips.items():
                if tip and column in columns:
                    row[columns.index(column)].setToolTip(tip)
            sev = severity.get(d["id"])
            if sev:
                row[0].setIcon(dot_icon(theme.STATUS[sev]))
            if sev:  # only a problem receives a color and a light; "OK" stays plain
                row[1].setIcon(dot_icon(theme.STATUS[sev]))
                row[1].setForeground(QColor(theme.STATUS[sev]))
            else:
                row[1].setForeground(self.colors["muted"])
            row[1].setData("%d %s" % ({"error": 0, "warning": 1}.get(sev, 2), status), SORT_ROLE)
            if mine:
                row[1].setToolTip(issue_lines(mine))
                row[0].setToolTip("<b>%s</b><br>%s" % (html.escape(d["name"]),
                                                       issue_lines(mine)))
            if sev:  # the Status light flashes, in step with all the others (see _blink_rows)
                self.blinking_rows.append((row, theme.STATUS[sev]))
            m.appendRow(row)
        # A new scan: the selected device remains selected.
        if self.selected and self.selected[0] == "device":
            for row in range(self.devices_proxy.rowCount()):
                if self.devices_proxy.index(row, 0).data(Qt.UserRole) == self.selected[1]:
                    self.devices_table.selectRow(row)
                    break

    def _blink_rows(self, on):
        """Devices with an error (which stops audio and needs attention now) flash their whole
        row; devices with a warning (which does not), only their Status light."""
        for row, color in getattr(self, "blinking_rows", []):
            error = color == theme.STATUS["error"]
            dim = QColor(color)
            dim.setAlpha(255 if on or error else 60)
            row[1].setIcon(dot_icon(dim))
            if not error:
                continue  # (a warning: only its Status light, never the row's colors)
            tint = QColor(color)
            tint.setAlpha(90 if on else 20)
            for item in row:
                if item.data(OWN_COLOR_ROLE):
                    continue  # a cell with its own color (VLAN Label) keeps it
                item.setBackground(QBrush(tint))

    def _fill_flows(self):
        """The Flows grid (now if shown, see _refresh_pages) and the Connections page from the
        map (only the group shown)."""
        self._refresh_pages({"Flows"})
        if self.model:
            self.connections_page.canvas.show_model(self._grouped(self.model), self.colors)

    def _connection_clicked(self, index):
        """A line on the Connections page: that flow's details."""
        flow = self.connections_page.canvas.model["flows"][index]
        for i, f in enumerate(self.model["flows"]):
            if f is flow:
                return self.select("flow", i)

    def _fill_issues(self):
        """Fill the sidebar: problems, groups, devices by type, switches (and the Errors
        window, if it is open)."""
        if self.errors_window is not None and self.errors_window.isVisible():
            self.errors_window.show_model(self._with_offline(self.model))
        if self.bridge_window is not None and self.bridge_window.isVisible():
            self.bridge_window.set_network(self.model, self.beta_on("bridge"))
        self.sidebar.show_model(
            self._with_offline(self.model), self._severity(),
            lambda d: roles.display(d.get("role")) or KIND_NAMES.get(d["kind"], "Other"),
            lambda d: not self.audio_only(d) and d["kind"] != "self",
            {name: sorted(self.group_ids(name)) for name in self.groups()})

    def _severity(self):
        """{device id: "error" or "warning"}: each device's most severe problem on this map."""
        out = {}
        for issue in self.model["issues"] if self.model else []:
            if issue.get("device") and issue["severity"] in ("error", "warning"):
                if out.get(issue["device"]) != "error":
                    out[issue["device"]] = issue["severity"]
        return out

    # --- selection ------------------------------------------------------------------------

    def select(self, kind, item_id, center=False):
        """Select an item and show it in the Details panel and on the map: `kind` is "device",
        "hub" (a switch, or the network) or "flow", or None for no selection; `center` moves the
        map to it."""
        if kind == "hub" and not item_id.startswith("__net") and self.model and \
                not any(s["id"] == item_id for s in self.model["switches"]) and \
                self._device(item_id):
            kind = "device"  # a router, access point or switch drawn as a node of its own
        if self.path and (kind, item_id) != self.selected:
            self.path = None  # selecting another item removes the traced path
            self.act_clear_path.setEnabled(False)
            self._apply_overlays()
        self.selected = (kind, item_id) if kind else None
        if kind in ("device", "hub") and switches.config_has(self.model, item_id):
            self.switches_page.show_switch(item_id)  # the Config page follows the selection
        page = self._page()
        if page != "Network":
            pass  # (the panel stays as the user set it for this page)
        elif kind and self.details_user_hidden:
            self._details_popout()  # the user closed the panel: a separate window instead
        elif kind and not self.details_dock.isVisible():
            self.details_dock.show()  # an item is selected: show its details
        self.act_flash.setEnabled(False)
        self.act_rename.setEnabled(False)
        if not self.model or not kind:
            self.details.show_html("No Selection", "<p style='color:%s'>Select a device, a "
                                   "switch or a flow.</p>" % self.colors["muted"].name())
            self.view.map.highlight()
            return
        if kind == "device":
            d = self._device(item_id)
            if not d:
                return self.select(None, None)
            can_flash = bool(d.get("identify"))
            self.act_flash.setEnabled(can_flash)
            self.act_rename.setEnabled(True)
            self.details.show_html(d["name"], self._device_html(d), flash=can_flash)
            if center:
                self.view.center_on(item_id)
        elif kind == "hub" and item_id == INTERNET:
            self.details.show_html(*self._internet_html())
        elif kind == "hub":
            if not item_id.startswith("__net") and \
                    not any(s["id"] == item_id for s in self.model["switches"]):
                return self.select(None, None)  # gone since the last scan
            self.details.show_html(*self._hub_html(item_id))
        elif kind == "flow":
            f = self.model["flows"][int(item_id)]
            self.details.show_html("%s → %s" % (f["tx_name"], f["rx_name"]), self._flow_html(f))
        self._highlight()

    def _details_by_user(self, shown):
        """View → Details: the user shows or closes the panel. While it is closed, the
        selection is shown in a small window instead; when it is shown again, the Details
        content returns to the panel. On another page, it adds the panel to that page or
        removes it."""
        if self._page() != "Network":
            self.details_pages = (self.details_pages | {self._page()}) if shown else \
                (self.details_pages - {self._page()})
            self.settings.setValue("detailsPages", sorted(self.details_pages))
            if shown and self.details_dock.widget() is not self.details:
                self.details_dock.setWidget(self.details)
            return
        self.details_user_hidden = not shown
        if shown:
            if self.details_dock.widget() is not self.details:
                self.details_dock.setWidget(self.details)
            if self.details_popup is not None:
                self.details_popup.hide()

    def _details_popout(self):
        """Show the Details content in a small floating window (used while the user has closed
        the panel)."""
        if self.details_popup is None:
            self.details_popup = QDialog(self, Qt.Tool)
            self.details_popup.setWindowTitle("Details")
            self.details_popup.resize(340, 460)
            QVBoxLayout(self.details_popup).setContentsMargins(6, 6, 6, 6)
            top_right = self.mapToGlobal(self.rect().topRight())
            self.details_popup.move(top_right.x() - 360, top_right.y() + 90)
        if self.details.parent() is not self.details_popup:
            self.details_popup.layout().addWidget(self.details)  # moves it out of the panel
        self.details_popup.show()

    def _clicked_off(self):
        """A click on the map's background: clear the selection and hide the Details panel (it
        returns with the next selection)."""
        self.select(None, None)
        self.details_dock.hide()
        if self.details_popup is not None:
            self.details_popup.hide()

    def _highlight(self):
        """Highlight the selection on the map, with the devices it sends to or receives from
        (or the traced path, while there is one)."""
        if self.path and self.model:  # a traced path remains highlighted until cleared
            self.view.map.show_path(self.path)
            return
        if not self.selected or not self.model:
            self.view.map.highlight()
            return
        kind, item_id = self.selected
        if kind == "device":
            related = {f["tx"] for f in self.model["flows"] if f["rx"] == item_id} | \
                {f["rx"] for f in self.model["flows"] if f["tx"] == item_id}
            related |= set(self.find_matches)  # tint every device found
            if item_id in self.view.map.hubs:
                self.view.map.highlight(hub_id=item_id, related=related)
            else:
                self.view.map.highlight(device_id=item_id, related=related)
        elif kind == "hub":
            self.view.map.highlight(hub_id=item_id)
        elif kind == "flow":
            f = self.model["flows"][int(item_id)]
            self.view.map.highlight(device_id=f["rx"], related={f["tx"]})

    def _device(self, device_id):
        """The device with this id on the map, or None."""
        return next((d for d in self.model["devices"] if d["id"] == device_id), None)

    def _device_row_clicked(self, index):
        """A row in the Devices table clicked: select that device."""
        self.select("device", index.data(Qt.UserRole))

    def _device_row_double_clicked(self, index):
        """A row in the Devices table double-clicked: show that device on the map."""
        self.tabs.setCurrentWidget(self.view)
        self.select("device", index.data(Qt.UserRole), center=True)

    def _routing_device_opened(self, device_id):
        """A device's name double-clicked in Flows: its Device Settings (a Dante device), as in
        Dante Controller; otherwise its details."""
        d = self._device(device_id)
        if d is None:
            return
        self.select("device", device_id)
        if d.get("dante") and d.get("ips") and not d.get("virtual"):
            self.open_device_settings(device_id)

    def _routing_clicked(self, index):
        """A crosspoint in the routing grid. Between two channels (or streams): connect them,
        or disconnect them if they are connected, as in Dante Controller and Milan Manager.
        Between devices: that flow's details."""
        grid = self.routing_view.routing
        rx, rx_channel = grid.rows[index.row()]
        tx, tx_channel = grid.cols[index.column()]
        if QApplication.keyboardModifiers() & Qt.ControlModifier:  # (⌘ on a Mac)
            return self._route_many(rx, rx_channel, tx, tx_channel)
        if rx_channel is not None and tx_channel is not None:
            on = not routes.connected(self.model, rx, rx_channel, tx, tx_channel)
            self.route(rx, rx_channel, tx, tx_channel, on)
            return
        for i, f in enumerate(self.model["flows"]):
            if f["rx"] == rx and f["tx"] == tx:
                return self.select("flow", i)
        if self._device(rx):
            self.select("device", rx)

    def _route_many(self, rx, rx_channel, tx, tx_channel):
        """Ctrl-click (⌘-click) in the routing grid, as in Dante Controller. On a crosspoint
        between two channels: a diagonal from it (that channel, then each next receive channel
        from each next transmit channel, while both devices have one). Where two devices meet
        (or a device and a channel): channel 1 to 1, 2 to 2, … from there; or, when the two
        already have subscriptions between them, clear them all."""
        grid = self.routing_view.routing
        rx_list = next((c for i, _, c in grid.rx_devices if i == rx), [])
        tx_list = next((c for i, _, c in grid.tx_devices if i == tx), [])
        if not rx_list or not tx_list:
            return
        if rx_channel is None and tx_channel is None:
            linked = {r: t for (r_dev, r, t_dev, t) in grid.links if r_dev == rx and t_dev == tx}
            if linked:
                return self.route_batch([(rx, r, tx, linked[r], False)
                                         for r in rx_list + sorted(set(linked) - set(rx_list))
                                         if r in linked])
        i = rx_list.index(rx_channel) if rx_channel in rx_list else 0
        j = tx_list.index(tx_channel) if tx_channel in tx_list else 0
        todo = [(rx, r, tx, t, True) for r, t in zip(rx_list[i:], tx_list[j:])
                if not routes.connected(self.model, rx, r, tx, t)]
        if todo:
            self.route_batch(todo)

    def route(self, rx, rx_channel, tx, tx_channel, on=True):
        """Connect a receive channel (or stream input) to a transmit channel, or clear it. On
        a saved map, this edits the map (offline editing); otherwise it is sent to the device."""
        try:
            action = routes.plan(self.model, rx, rx_channel, tx, tx_channel, on)
        except routes.RouteError as err:
            return self._route_done(False, str(err))
        if self.offline_mode or not self.engine:
            routes.apply(self.raw_model, action)
            self.design_dirty = True
            self.set_model(self.raw_model)
            return self._route_done(True, action["text"] + " (offline: Save Map to keep it)")
        if not self._may_change("Routing: %s" % action["text"]):
            return
        self.mode_label.setText("Routing: %s…" % action["text"])
        request = {"rx": rx, "rx_channel": rx_channel, "tx": tx, "tx_channel": tx_channel,
                   "on": on}

        def work():
            """On a background thread: send the change, then report back through routeDone;
            then read the receiving device again, to show what it actually did."""
            try:
                self.routeDone.emit(True, self.engine.route(request))
            except Exception as err:  # network errors, a helper process that has exited
                self.routeDone.emit(False, "%s: %s" % (action["text"], err))
                return
            self.reread_device(rx, wait=False)

        threading.Thread(target=work, daemon=True).start()

    # --- recent maps, edit commands, the window -------------------------------------------

    def _add_recent(self, path):
        """Put `path` first in Open Recent (ten at most)."""
        recent = [p for p in self._recent() if p != path]
        self.settings.setValue("recent", json.dumps([path] + recent[:9]))

    def _recent(self):
        """The paths in Open Recent, newest first."""
        try:
            return [p for p in json.loads(self.settings.value("recent") or "[]")
                    if isinstance(p, str)]
        except (TypeError, ValueError):
            return []

    def _fill_recent(self):
        """Fill File → Open Recent (the maps that still exist) when it opens."""
        self.recent_menu.clear()
        recent = [p for p in self._recent() if os.path.exists(p)]
        for path in recent:
            self.recent_menu.addAction(os.path.basename(path),
                                       lambda p=path: self.show_file(p)).setToolTip(path)
        if recent:
            self.recent_menu.addSeparator()
        clear = self.recent_menu.addAction("Clear Menu",
                                           lambda: self.settings.setValue("recent", "[]"))
        clear.setEnabled(bool(recent))

    def _edit(self, command):
        """Undo, Cut, Copy, … on the widget that has keyboard focus: a text field handles the
        command itself. Copy with a device selected and no text field focused: the device's
        name, IP addresses and MAC addresses."""
        widget = QApplication.focusWidget()
        # (On a Mac the menu's shortcut comes first, before the widget sees the key: every
        # widget that holds text is handled here.) A number box or editable pop-up menu: its
        # text field.
        if widget is not None and not hasattr(widget, command) and \
                callable(getattr(widget, "lineEdit", None)) and widget.lineEdit() is not None:
            widget = widget.lineEdit()
        if isinstance(widget, QLabel):  # selectable text (a note, a "Not read" line)
            if command == "copy" and widget.hasSelectedText():
                self._copy(widget.selectedText())
            elif command == "selectAll" and \
                    widget.textInteractionFlags() & Qt.TextSelectableByMouse:
                widget.setSelection(0, len(widget.text()))
        elif widget is not None and hasattr(widget, command) and \
                not isinstance(widget, (QTableView, mapview.MapView)):
            getattr(widget, command)()
        elif command == "copy" and isinstance(widget, QTableView) and \
                widget.currentIndex().isValid():
            row = widget.currentIndex().row()
            model = widget.model()
            self._copy("\t".join(str(model.index(row, c).data() or "")
                                 for c in range(model.columnCount())))
        elif command == "copy" and self.selected and self.selected[0] == "device":
            d = self._device(self.selected[1])
            if d:
                self._copy("\t".join([d["name"], ", ".join(d.get("ips") or []),
                                      ", ".join(d.get("macs") or [])]))

    def _find_again(self, step):
        """Edit → Find Next / Previous: the next match (`step` 1) or the one before (-1)."""
        if not self.find_matches:
            self.find()
        else:
            self._find_step(step)

    def _toggle_full_screen(self):
        """View → Enter / Exit Full Screen."""
        if self.isFullScreen():
            self.showNormal()
        else:
            self.showFullScreen()

    def changeEvent(self, event):
        """Keep the Full Screen menu item's wording consistent with the window's state."""
        if event.type() == QEvent.WindowStateChange and hasattr(self, "act_full"):
            self.act_full.setText("Exit Full Screen" if self.isFullScreen() else
                                  "Enter Full Screen")
        super().changeEvent(event)

    def _zoom_window(self):
        """Window → Zoom: maximize the window, or restore it."""
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()

    def show_shortcuts(self):
        """Help → Keyboard Shortcuts: every action's shortcut, in a message box."""
        mac = sys.platform == "darwin"
        rows = []
        for act in self.findChildren(QAction):
            keys = act.shortcut().toString(QKeySequence.NativeText)
            if keys and act.text():
                rows.append((act.text().replace("&", ""), keys))
        rows.sort()
        html = "<table cellspacing=6>%s</table>" % "".join(
            "<tr><td>%s</td><td><b>%s</b></td></tr>" % (esc(t), esc(k)) for t, k in rows)
        html += ("<p>To zoom the map, pinch, or hold %s and scroll. To move around the map, "
                 "drag or scroll.</p>" % ("⌘" if mac else "Ctrl"))
        QMessageBox.information(self, "Keyboard Shortcuts", html)

    def export_table(self, name=None):
        """Export a table (or, with name None, every table as a workbook): Excel or CSV."""
        if not self.model:
            return
        stamp = time.strftime("%Y-%m-%d", time.localtime(self.model.get("generated")
                                                         or time.time()))
        base = (name or "network").lower().replace(" ", "-")
        filters = "Excel workbooks (*.xlsx)" if name is None else \
            "Excel workbooks (*.xlsx);;CSV files (*.csv)"
        path, chosen = QFileDialog.getSaveFileName(
            self, "Export %s" % (EXPORT_TITLES[name].rstrip("…") if name else "Everything"),
            "%s-%s.xlsx" % (base, stamp), filters)
        if not path:
            return
        self.write_export(path, name, csv_chosen="CSV" in (chosen or ""))

    def write_export(self, path, name=None, csv_chosen=False):
        """Write an export to `path`: a CSV of one table if `path` ends .csv (or CSV was
        chosen), else an Excel workbook."""
        if name is None:
            sheets = exports.all_tables(self.model)
        else:
            sheets = [(name, exports.table(self.model, name))]
        as_csv = name is not None and (path.lower().endswith(".csv") or csv_chosen)
        if as_csv and not path.lower().endswith(".csv"):
            path = os.path.splitext(path)[0] + ".csv"
        elif not as_csv and not path.lower().endswith(".xlsx"):
            path = os.path.splitext(path)[0] + ".xlsx"
        try:
            if as_csv:
                with open(path, "w", newline="", encoding="utf-8-sig") as f:  # Excel-friendly
                    f.write(exports.to_csv(*sheets[0][1]))
            else:
                with open(path, "wb") as f:
                    f.write(exports.to_xlsx(sheets))
        except OSError as err:
            QMessageBox.warning(self, APP_NAME, "Could not save %s:\n%s" % (path, err))
            return None
        rows = sum(len(t[1]) for _, t in sheets)
        message = "Exported %s (%d rows) to %s" % (name or "everything", rows,
                                                   os.path.basename(path))
        self.mode_label.setText(message)
        self.log_page.add([eventlog.entry("info", "Export", message)])
        self._save_event_log()
        return path

    def export_report(self):
        """File → Export → Network Report: ask for a location, then write the PDF."""
        if not self.model:
            return
        stamp = time.strftime("%Y-%m-%d", time.localtime(self.model.get("generated")
                                                         or time.time()))
        path, _ = QFileDialog.getSaveFileName(self, "Export Network Report",
                                              "network-report-%s.pdf" % stamp,
                                              "PDF documents (*.pdf)")
        if path:
            self.write_report(path)

    def write_report(self, path):
        """File → Export → Network Report: the network on a few A4 pages, as a PDF."""
        from PySide6.QtCore import QMarginsF, QSizeF
        from PySide6.QtGui import QPageLayout, QPageSize, QPdfWriter, QTextDocument
        if not path.lower().endswith(".pdf"):
            path += ".pdf"
        picture = render_scene(self.view.map)
        if picture.width() > 2400:  # sharp on paper, without an excessive file size
            picture = picture.scaledToWidth(2400, Qt.SmoothTransformation)
        writer = QPdfWriter(path)
        writer.setPageLayout(QPageLayout(QPageSize(QPageSize.A4), QPageLayout.Landscape,
                                         QMarginsF(12, 12, 12, 12), QPageLayout.Millimeter))
        writer.setResolution(96)
        writer.setTitle("Network Report")
        writer.setCreator(APP_NAME)
        doc = QTextDocument()
        doc.addResource(QTextDocument.ImageResource, QUrl("map.png"), picture)
        page = writer.pageLayout().paintRectPixels(writer.resolution())
        doc.setPageSize(QSizeF(page.width(), page.height()))
        width = int(page.width() - 20)
        if picture.width():  # the picture on the first page, under the summary
            width = int(min(width, (page.height() - 250) * picture.width() / picture.height()))
        title = "Network Report%s" % (" — %s" % self.source if self.source else "")
        doc.setHtml(report.html(self.model, title, issues=self._report_issues()).replace(
            "width='1000'", "width='%d'" % width))
        doc.print_(writer)
        del writer  # finishes the file
        if not os.path.exists(path):
            QMessageBox.warning(self, APP_NAME, "Could not save %s" % path)
            return None
        message = "Exported the network report to %s" % os.path.basename(path)
        self.mode_label.setText(message)
        self.log_page.add([eventlog.entry("info", "Export", message)])
        self._save_event_log()
        return path

    def _report_issues(self):
        """The problems as the Errors section currently lists them (live ones included)."""
        return list(self.model.get("issues") or [])

    def export_picture(self):
        """File → Export → Picture of the Map: the whole map as a PNG."""
        if not self.model:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Export Picture of the Map",
                                              "network-map.png", "PNG images (*.png)")
        if path:
            render_scene(self.view.map).save(path)

    def show_errors(self):
        """The Errors window: every problem in full, beside the map; it is updated with each
        scan."""
        if self.errors_window is None:
            self.errors_window = errorswindow.ErrorsWindow(None)
            self.errors_window.activated.connect(self._issue_clicked)
            self.errors_window.showInLog.connect(self.errors_in_log)
        self.errors_window.show_model(self._with_offline(self.model))
        self.own_window(self.errors_window)

    def errors_in_log(self):
        """The Log, showing errors and warnings only."""
        self.tabs.setCurrentWidget(self.log_page)
        self.log_page.show_box.setCurrentIndex(1)

    def show_log(self):
        """Scan → Scan Log: the scanner's own log of the last scan, in a window."""
        dialog = QDialog(None)
        dialog.setWindowTitle("Scan Log")
        dialog.resize(700, 480)
        text = QPlainTextEdit("\n".join(getattr(self, "log", [])))
        text.setReadOnly(True)
        QVBoxLayout(dialog).addWidget(text)
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        self.own_window(dialog)

    def report_bug(self):
        """Help → Report a Bug…: describe the problem, save the report file, then open an
        email with it attached and a GitHub issue (as chosen)."""
        from .bugdialog import BugDialog
        dialog = BugDialog(self.settings.value("bug_send_to") or "",
                           self.settings.value("bug_email") not in (False, "false"),
                           self.settings.value("bug_issue") not in (False, "false"))
        if not dialog.exec():
            return
        values = dialog.values()
        self.settings.setValue("bug_send_to", values["send_to"])
        self.settings.setValue("bug_email", values["email"])
        self.settings.setValue("bug_issue", values["issue"])
        start = os.path.join(os.path.expanduser("~/Desktop") if os.path.isdir(
            os.path.expanduser("~/Desktop")) else os.path.expanduser("~"),
            bugreport.default_name())
        path, _ = QFileDialog.getSaveFileName(None, "Save Bug Report", start,
                                              "Bug reports (*.zip)")
        if not path:
            return
        if not path.lower().endswith(".zip"):
            path += ".zip"
        try:
            self.write_bug_report(path, values["description"], values["include_map"])
        except OSError as e:
            QMessageBox.warning(None, "Report a Bug", "The report could not be saved: %s" % e)
            return
        self.mode_label.setText("Bug report saved: %s" % path)
        if values["issue"]:
            QDesktopServices.openUrl(QUrl(bugreport.issue_url(HELP_URL, values["description"],
                                                              __version__)))
        if values["email"]:
            self._email_bug_report(path, values)
        elif not values["issue"]:
            self._reveal(path)

    def write_bug_report(self, path, description="", include_map=False):
        """Save the bug report file (see bugreport). Returns the names of the files in it."""
        from .. import cli
        settings = {}
        for key in self.settings.allKeys():
            if key in ("geometry", "windowState", "event_log") or key.startswith("bug_"):
                continue
            value = self.settings.value(key)
            if isinstance(value, (str, int, float, bool, list, dict)) or value is None:
                settings[key] = value
        settings["prefs"] = dict(self.prefs)
        secrets = bugreport.secret_values(settings)
        text = bugreport.report_text(
            description, __version__, cards=[i.to_dict() for i in self.interfaces],
            errors=self.sidebar.problem_texts(), scan_log=getattr(self, "log", []),
            settings=settings)
        events = eventlog.to_csv(self.log_page.entries) if self.log_page.entries else ""
        return bugreport.write_zip(path, text, cli.log_path(), events,
                                   self.model if include_map and self.model else None,
                                   secrets)

    def _email_bug_report(self, path, values):
        """A new email with the report attached, in the system's mail program; if it cannot
        take the file, an email without it and the file shown in its folder."""
        subject = bugreport.subject(values["description"])
        body = bugreport.email_body(values["description"], __version__)
        result = []
        worker = threading.Thread(target=lambda: result.append(bugreport.email_with_file(
            path, values["send_to"], subject, body)), daemon=True)
        worker.start()
        waited = [0]

        def check():
            waited[0] += 1
            if not result and waited[0] < 300:  # (up to 150 s: the mail program may ask)
                QTimer.singleShot(500, check)
            elif not (result and result[0]):
                QDesktopServices.openUrl(QUrl(bugreport.mailto_url(
                    values["send_to"], subject,
                    bugreport.email_body(values["description"], __version__, path))))
                self._reveal(path)
        QTimer.singleShot(500, check)

    def _reveal(self, path):
        """Show the file in its folder (selected, on a Mac)."""
        import subprocess
        try:
            if sys.platform == "darwin":
                subprocess.Popen(["open", "-R", path], **netif.hidden())
                return
        except OSError:
            pass
        QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.dirname(path)))

    def show_log_file(self):
        """Help → Show Log File: the folder of the app's log (the scanner's lines and any crash,
        written when the app has no console), for a problem report."""
        from .. import cli
        path = cli.log_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.dirname(path)))
        self.mode_label.setText("Log file: %s" % path)

    def about(self):
        """Help → About Network Mapper: the app's name and version."""
        QMessageBox.about(self, APP_NAME, "<b>%s %s</b><p>Maps Dante, Milan / AVB and "
                          "Powersoft audio networks: switches, devices, clocks and audio "
                          "flows.</p>"
                          % (APP_NAME, __version__))

    def closeEvent(self, event):
        """Stop the background monitors, remember the window's layout, and close the
        scanner."""
        self.pinger.stop()
        self.wan.stop()
        if not self.prefs.get("keep_log"):  # the next session starts with an empty Log
            for key in ("event_log", "offline_devices"):
                self.settings.remove(key)
        self.settings.setValue("geometry", self.saveGeometry())
        self.settings.setValue("windowState", self.saveState(STATE_VERSION))
        if self.engine:
            self.engine.close()
        for window in list(self.side_windows) + list(self.log_page.entry_windows):
            window.close()  # (windows of their own close with it)
        super().closeEvent(event)


def render_scene(scene, scale=1.0):
    """The whole of a graphics scene (the map) as a picture, `scale` times its size.
    Returns a QImage."""
    rect = scene.sceneRect()
    image = QImage(max(1, int(rect.width() * scale)), max(1, int(rect.height() * scale)),
                   QImage.Format_ARGB32)
    image.fill(scene.backgroundBrush().color())
    p = QPainter(image)
    p.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
    scene.render(p)
    p.end()
    return image


def _start_engine(window, options):
    """Choose the scanner. On a Mac, Milan / AVB requires the packet filter devices: if the
    user can already open them (set up once by this app, or by Wireshark), everything is
    scanned as the user, without a password; if not, the app offers the one-time setup (once:
    "Not Now" is remembered, and Scan → Set Up Milan / AVB Access performs it later)."""
    if options.get("demo") or options.get("load"):
        window.set_engine(engine.LocalEngine(), "Demo network" if options.get("demo")
                          else "Saved map")
        return
    if sys.platform == "darwin" and os.geteuid() != 0:
        if engine.bpf_ready():
            window.set_engine(engine.LocalEngine(), "Full scan (Milan / AVB included)")
            return
        if window.settings.value("avb_setup") != "declined":
            QTimer.singleShot(300, window.offer_avb_setup)
            return
        window.set_engine(engine.LocalEngine(), "No Milan / AVB: Scan → Set Up Milan / AVB "
                                                "Access")
        return
    admin = (os.geteuid() == 0) if hasattr(os, "geteuid") else True
    window.set_engine(engine.LocalEngine(), "Full scan" if admin else
                      "Not running as root: no Milan / AVB or clock leader")


def run(options, selftest=None, quit_after=None):
    """Start the app: show the main window and its scanner, and run until it closes. With
    `selftest`, run the GUI self-test instead (from the source code only: the downloadable
    apps do not include it). With `quit_after` (seconds), close automatically: the release
    build's check that a built app opens. Returns the exit code."""
    if sys.stdout is None:  # the built app (no console): a crash goes to the log file
        def logged(kind, value, tb):
            import traceback
            from .. import cli
            cli.to_log("Crash:\n" + "".join(traceback.format_exception(kind, value, tb)))
        sys.excepthook = logged
        from .. import __version__ as version, cli
        cli.to_log("Network Mapper %s started (%s)" % (version, sys.platform))
        threading.excepthook = lambda args: logged(args.exc_type, args.exc_value,
                                                   args.exc_traceback)
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setApplicationName(APP_NAME)
    app.setOrganizationName("NetworkMapper")
    app.setStyle(CalmStyle("Fusion"))
    if selftest:
        try:
            from . import selftest as st
        except ImportError:
            print("The self-test is not included in this build. Run it from the source code.")
            return 2
        return st.run(app, options, selftest)
    window = MainWindow(options)
    window.show()
    _start_engine(window, options)
    if quit_after:
        QTimer.singleShot(int(float(quit_after) * 1000), window.close)
    return app.exec()
