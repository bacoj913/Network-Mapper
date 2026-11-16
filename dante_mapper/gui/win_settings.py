"""Settings, and changing devices (Settings → Beta). Part of the main window (window.MainWindow)."""

import json
import threading
import time

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMessageBox

from .. import company, eventlog, layout as L, logins

from . import bridgewindow, settingsdialog
from .settingsdialog import SettingsDialog
from .widgets import Blinker
from .winbase import _main_ip, APP_NAME, CalmStyle, POWER_CHECK_SECONDS, REREAD_DELAY, WORKSPACES


class SettingsMixin:
    """Settings, and changing devices (Settings → Beta).
    (A part of window.MainWindow: its methods use the window's attributes.)"""

    # --- Settings ---------------------------------------------------------------------------

    def _load_prefs(self):
        """Settings' own values (settingsdialog.PREFS), as stored, over their defaults. Some
        were stored under older names before Settings held them all."""
        prefs = dict(settingsdialog.PREFS)
        older = {"dark": "dark", "vibrant": "vibrant", "colorblind": "colorblind",
                 "look": "look", "cards": "cards",
                 "audio_only": "audio_only", "show_internet": "show_internet",
                 "link_labels": "show_link_labels",
                 "network_view": "network_view", "workspace": "workspace",
                 "pa_view": "pa_view", "use_naming_profile": "use_naming_profile",
                 "color_code": "color_code"}
        for key, default in settingsdialog.PREFS.items():
            name = older.get(key, "pref_" + key)
            value = self.settings.value(name)
            if value is None:
                continue
            if isinstance(default, bool):
                prefs[key] = value in (True, "true", "1", 1)
            elif isinstance(default, int):
                try:
                    prefs[key] = int(value)
                except (TypeError, ValueError):
                    pass
            else:
                prefs[key] = str(value)
        # Before Beta had a checkbox for each feature, one "Allow changes to devices" covered
        # them all.
        if self.settings.value("pref_beta_routing") is None and \
                self.settings.value("pref_allow_changes") in (True, "true", "1", 1):
            prefs["beta_routing"] = prefs["beta_bridge"] = True
        return prefs

    def _comms_on(self, options):
        """Whether intercom systems are read: Settings → Beta → Intercom Systems, with Beta on
        (and always on the intercom demo, --demo comms, which exists to show them)."""
        return bool(options.get("demo") == "comms" or
                    (self.prefs.get("beta") and options.get("comms")))

    def apply_prefs(self, values, initial=False):
        """Put Settings' values into effect (and store them)."""
        old = dict(self.prefs)
        self.prefs.update(values)
        p = self.prefs
        for key in ("startup", "start_default", "auto_rescan", "card_width", "text_size",
                    "blink", "tooltip_delay",
                    "track_offline", "keep_log", "log_limit", "show_notes", "beta",
                    "beta_routing", "beta_device",
                    "beta_bridge", "confirm_changes", "round_corners", "vlan_labels",
                    "port_tags"):
            self.settings.setValue("pref_" + key, p[key])
        app = QApplication.instance()
        L.set_card_width(p["card_width"])
        # Text size: the app's font, scaled from the size it started with.
        window_class = type(self)  # (MainWindow: one starting size for every window)
        if not hasattr(window_class, "_base_font_size"):
            window_class._base_font_size = app.font().pointSizeF()
        font = app.font()
        font.setPointSizeF(window_class._base_font_size * settingsdialog.text_scale(
            p["text_size"]))
        app.setFont(font)
        CalmStyle.wake_ms = settingsdialog.tooltip_ms(p["tooltip_delay"])
        Blinker.shared().set_enabled(bool(p["blink"]))
        eventlog.LIMIT = int(p["log_limit"])
        self.auto_timer.stop()
        if int(p["auto_rescan"]) > 0:
            self.auto_timer.start(int(p["auto_rescan"]) * 1000)
        if not p["track_offline"] and self.offline:
            self.dismiss_offline()
        self.act_bridge.setVisible(self.beta_on("bridge"))  # each Beta feature separately
        if (old.get("beta"), old.get("beta_device")) != (p.get("beta"), p.get("beta_device")):
            self.switches_page.rebuild_panel()  # (Config: a Dante device's settings editable)
        self.act_cable.setVisible(bool(p["beta"]))
        if self.model and old.get("beta") != p["beta"]:
            self._apply_overlays()  # cable lengths appear and disappear with Beta
        if self.bridge_window is not None:
            if not self.beta_on("bridge"):
                self.bridge_window.close()
            self.bridge_window.set_network(self.model, self.beta_on("bridge"))
        # Settings → Map → Rounded line corners, and Ports (TRUNK and LAG tags): also at
        # startup.
        radius = 8 if p["round_corners"] else 0
        if self.view.map.corner_radius != radius or \
                self.view.map.port_tags != bool(p.get("port_tags", True)):
            self.view.map.corner_radius = radius
            self.view.map.port_tags = bool(p.get("port_tags", True))
            if self.model:
                self._redraw()
        if initial:
            return
        # The settings that the menus also hold: set through their actions, so that the menus
        # and Settings agree.
        self.act_dark.setChecked(bool(p["dark"]))
        self.act_vibrant.setChecked(bool(p["vibrant"]))
        if (p["look"], p["cards"]) != (self.look, self.cards):  # Appearance → Look, Map Cards
            self.look, self.cards = p["look"], p["cards"]
            self.settings.setValue("look", self.look)
            self.settings.setValue("cards", self.cards)
            self.apply_theme()
        if bool(p["colorblind"]) != self.colorblind:
            self.set_colorblind(bool(p["colorblind"]))
        self.act_labels.setChecked(bool(p["link_labels"]))
        if self.act_audio.isChecked() != bool(p["audio_only"]):
            self.act_audio.setChecked(bool(p["audio_only"]))
            self._audio_only()
        if self.act_internet.isChecked() != bool(p["show_internet"]):
            self.act_internet.setChecked(bool(p["show_internet"]))
            self._internet_toggled()
        if old.get("vlan_labels") != p["vlan_labels"] and self.raw_model:
            self.set_model(self.raw_model)  # the VLAN labels, everywhere
        if (self.settings.value("color_code", "") or "") != p["color_code"]:
            self.settings.setValue("color_code", p["color_code"])
            if self.model and self.act_pa.isChecked():
                self._redraw()
        if self.act_use_profile.isChecked() != bool(p["use_naming_profile"]):
            self.act_use_profile.setChecked(bool(p["use_naming_profile"]))
            self._use_profile_toggled()
        if self.act_pa.isChecked() != bool(p["pa_view"]):
            self.set_view("pa" if p["pa_view"] else "audio")
        if p["network_view"] in self.net_actions:
            self.net_actions[p["network_view"]].setChecked(True)
        if p["workspace"] != self.settings.value("workspace", "Default"):
            self.use_workspace(p["workspace"])
        if old.get("card_width") != p["card_width"] and self.model:
            self._redraw()
        if self.model and (old.get("show_notes") != p["show_notes"] or
                           old.get("text_size") != p["text_size"]):
            self._fill_issues()
            self._fill_devices()
        was = bool(old.get("beta") and old.get("beta_routing"))
        if was != self.changes_allowed():
            self.log_page.add([eventlog.entry(
                "warning" if self.changes_allowed() else "info", "Settings",
                "Routing changes on the network allowed (Beta)" if self.changes_allowed()
                else "Routing changes off: the network's routing is read only")])
            self._save_event_log()

    def prefs_now(self):
        """Settings' current values (the menus can change some of them)."""
        p = dict(self.prefs)
        p.update(dark=self.dark, vibrant=self.vibrant, colorblind=self.colorblind,
                 look=self.look, cards=self.cards,
                 link_labels=self.act_labels.isChecked(), audio_only=self.act_audio.isChecked(),
                 show_internet=self.act_internet.isChecked(),
                 network_view=self.network_view,
                 workspace=self.settings.value("workspace", "Default"),
                 pa_view=self.act_pa.isChecked(),
                 use_naming_profile=self.act_use_profile.isChecked(),
                 color_code=self.settings.value("color_code", "") or "")
        return p

    def own_window(self, window):
        """Show `window` (made without a parent) as a window of its own, closed with the main
        window."""
        if window not in self.side_windows:
            self.side_windows.append(window)
            window.destroyed.connect(lambda *_: self.side_windows.remove(window)
                                     if window in self.side_windows else None)
        window.show()
        window.raise_()
        window.activateWindow()
        return window

    def edit_settings(self, page="General"):
        """Open Settings (a window of its own) on `page`; on OK, apply the values, and scan
        again if the scan settings changed."""
        if self.settings_window is not None:  # already open: bring it forward on that page
            self.settings_window.show_page(page)
            self.own_window(self.settings_window)
            return
        dialog = SettingsDialog(dict(self.options, **self.prefs_now()), self, page,
                                list(WORKSPACES))
        self.settings_window = dialog
        dialog.accepted.connect(lambda: self._settings_ok(dialog))

        def closed(*_):
            self.settings_window = None
            dialog.deleteLater()
        dialog.finished.connect(closed)
        self.own_window(dialog)

    def _settings_ok(self, dialog):
        """Settings → OK: apply the values, and scan again if the scan settings changed."""
        self.apply_prefs(dialog.values())
        chosen = dialog.options()
        if not self.prefs.get("beta"):
            chosen["cable_test"] = "off"  # it writes to the switches
        chosen["link_delay"] = bool(self.prefs.get("beta"))  # (see rescan)
        chosen["comms"] = self._comms_on(chosen)
        if all(self.options.get(k) == v for k, v in chosen.items()):
            return  # no scan setting changed: no need to scan again
        self.card_chosen = True  # (Settings → Scan shows the network card)
        self.options.update(chosen)
        self.options["demo"] = False
        self.options["load"] = None
        saved = {k: v for k, v in self.options.items() if k not in ("demo", "load")}
        self.settings.setValue("options", json.dumps(saved))
        self.log_page.add([eventlog.entry("info", "Settings", "Scan settings changed")])
        self._save_event_log()
        self.iface_box.clear()  # show the card chosen in Settings
        self._refresh_interfaces()
        if not self.offline_mode:
            self.rescan()

    def _auto_rescan(self):
        """Settings → Rescan automatically: scan again if nothing else is in progress."""
        if self.engine and not self.offline_mode and not self.scanning and not self.source:
            self.rescan()

    # --- changing devices (Settings → Beta) -------------------------------------------------

    def show_bridge(self):
        """The built-in Dante ↔ Milan bridge (Settings → Beta)."""
        if not self.beta_on("bridge"):
            return
        if self.bridge_window is None:
            self.bridge_window = bridgewindow.BridgeWindow(None)
            self.bridge_window.changed.connect(
                lambda config: self.settings.setValue("bridge_config", json.dumps(config)))
            try:
                config = json.loads(self.settings.value("bridge_config", "") or "null")
            except ValueError:
                config = None
            if not config:  # new: at the Dante devices' sample rate
                rates = [d.get("sample_rate") for d in (self.model or {}).get("devices", [])
                         if d.get("dante") and d.get("sample_rate") in (48000, 96000)]
                config = {"rate": max(set(rates), key=rates.count)} if rates else {}
            self.bridge_window.show_config(config)
        devices = (self.model or {}).get("devices", [])
        me = next((d for d in devices if d["id"] == "self"), None) or \
            next((d for d in devices if d["kind"] == "self"), {})
        self.bridge_window.set_network(self.model, self.beta_on("bridge"), {
            "ip": _main_ip(me) if me else None,
            "mac": (me.get("macs") or [None])[0] if me else None})
        self.own_window(self.bridge_window)

    def beta_on(self, feature):
        """Whether a Beta feature is on: Settings → Beta, and that feature's own checkbox there
        ("routing": changing routing on the network; "bridge"; "cable": cable tests)."""
        if not self.prefs.get("beta"):
            return False
        if feature == "cable":
            return (self.options or {}).get("cable_test", "off") != "off"
        return bool(self.prefs.get("beta_" + feature))

    def changes_allowed(self):
        """Whether the app may change routing on the network (Settings → Beta → Change routing
        on the network). Flash Front Panel is always allowed: it changes nothing."""
        return self.beta_on("routing")

    def amp_power(self, device_ids, on):
        """Turn Powersoft amplifiers on, or put them in standby (their HTTPS API, as the
        Armonia button does), each with its own login. Results go to the Log."""
        amps = [d for d in map(self._device, device_ids) if d and d.get("unica")]
        if not amps:
            return
        names = [d["name"] for d in amps]
        what = "%s %s" % ("Turn on" if on else "Put in standby",
                          names[0] if len(names) == 1 else "%d amplifiers" % len(names))
        if self.offline_mode:
            self.device_settings_logged("error", "%s: work online to change a device" % what)
            return
        if not self._may_change(what, "device"):
            return
        options = company.apply_options(dict(self.options), self.active_company())
        resolved = logins.resolve(options.get("logins"), self.model)
        jobs = []
        for d in amps:
            ip = d["unica"].get("ip") or d["ips"][0]
            user, password = logins.credentials(resolved, "powersoft", ip,
                                                options.get("unica_user") or "powersoft",
                                                options.get("unica_password") or "powersoft")
            jobs.append((d["id"], d["name"], ip, user, password))
        self.mode_label.setText("Sending: %s…" % what)

        def run():
            from .. import unica
            for device_id, name, ip, user, password in jobs:
                try:
                    unica.set_standby(ip, not on, user, password)
                    # Read it again until it reports the change (an amplifier takes a few
                    # seconds), so the map shows what it actually did.
                    deadline = time.monotonic() + POWER_CHECK_SECONDS
                    while True:
                        standby = unica.read_standby(ip, user, password)
                        if standby == (not on) or time.monotonic() > deadline:
                            break
                        time.sleep(1.0)
                    self.ampPowerRead.emit(device_id, standby)
                    if standby == (not on):
                        self.deviceSettingsDone.emit("info", "%s: %s (%s)" % (
                            name, "in standby" if standby else "on", ip))
                    else:
                        self.deviceSettingsDone.emit("warning", "%s: still %s after %d s (%s)"
                                                     % (name, "in standby" if standby else "on",
                                                        POWER_CHECK_SECONDS, ip))
                except Exception as err:  # HTTP, TLS, login and JSON errors
                    self.deviceSettingsDone.emit("error", "%s: %s" % (name, err))
        threading.Thread(target=run, daemon=True).start()

    def reread_device(self, device_id, wait=True):
        """Read a device again after the app changed one of its settings (routing, Device
        Settings), so the map shows what it actually did, not what was asked. `wait`: on a
        thread of its own (else on the calling thread, which is not the window's)."""
        engine = self.engine
        if not engine or self.offline_mode or not hasattr(engine, "reread"):
            return

        def work():
            time.sleep(REREAD_DELAY)  # (the device applies the change first)
            try:
                engine.reread(device_id)
            except Exception as err:  # rereading only confirms: the change was sent
                self.deviceSettingsDone.emit("warning", "Could not read %s again: %s"
                                             % (device_id, err))
        if wait:
            threading.Thread(target=work, daemon=True).start()
        else:
            work()

    def amp_power_read(self, device_id, standby):
        """An amplifier's power state, read back after Turn On or Standby: shown at once on
        the map and in the tables (no rescan of the whole network)."""
        changed = False
        for model in (self.raw_model, self.model):
            for d in (model or {}).get("devices", []):
                if d["id"] == device_id and d.get("unica") is not None:
                    d["unica"] = dict(d["unica"], standby=standby)
                    changed = True
        if changed and self.raw_model:
            self.set_model(self.raw_model)

    def open_device_settings(self, device_id):
        """Device Settings…: a Dante device's name, channel names, audio, clock and network
        settings (devicesettings.py)."""
        d = next((x for x in (self.model or {}).get("devices", []) if x["id"] == device_id),
                 None)
        if d is None:
            return
        from .devicesettings import DeviceSettingsDialog
        dialog = DeviceSettingsDialog(self, d)
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        self.own_window(dialog)

    def _config_settings_panel(self, device):
        """A Dante device's settings in the Config tab: the Device Settings panel, one page per
        section button; read only unless Settings → Beta → Change device settings is on."""
        from .devicesettings import DeviceSettingsPanel
        panel = DeviceSettingsPanel(self, device, tabs=False)
        panel.set_editable(self.beta_on("device") and not device.get("virtual"),
                           "Read only. To change these settings, turn on Settings → Beta → "
                           "Change device settings.")
        return panel

    def device_settings_logged(self, severity, message):
        """A Device Settings change's result, in the Log and the status bar."""
        self.mode_label.setText(message)
        self.log_page.add([eventlog.entry(severity, "Device Settings", message)])
        self._save_event_log()

    def _may_change(self, what, feature="routing"):
        """True if `what` may be sent to the network now; if not, explain why (once, with a
        button that opens Settings) and log it. `feature`: "routing", or "device" (device
        settings)."""
        allowed = self.changes_allowed() if feature == "routing" else self.beta_on(feature)
        if not allowed:
            box_name = "Change routing on the network" if feature == "routing" else \
                "Change device settings"
            kind = "routing changes" if feature == "routing" else "device settings changes"
            self.mode_label.setText("%s: %s are off (Settings → Beta)" % (what, kind))
            self.log_page.add([eventlog.entry(
                "warning", "Settings", "Not sent: %s. %s are off: turn on Settings → Beta → %s"
                % (what, kind.capitalize(), box_name))])
            self._save_event_log()
            told = "_told_locked_" + feature
            if not getattr(self, told, False):
                setattr(self, told, True)
                box = QMessageBox(QMessageBox.Information, APP_NAME,
                                  "%s are off.\n\n%s changes a device on the network. Turn on "
                                  "Settings → Beta → %s, or work offline to edit a design."
                                  % (kind.capitalize(), what, box_name),
                                  QMessageBox.Close, self)
                open_settings = box.addButton("Open Beta Settings", QMessageBox.AcceptRole)
                box.exec()
                if box.clickedButton() is open_settings:
                    self.edit_settings("Beta")
            return False
        if self.prefs.get("confirm_changes"):
            return QMessageBox.question(self, APP_NAME, "%s?" % what,
                                        QMessageBox.Yes | QMessageBox.Cancel,
                                        QMessageBox.Yes) == QMessageBox.Yes
        return True
