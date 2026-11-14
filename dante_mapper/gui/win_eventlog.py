"""The event log (the Log page). Part of the main window (window.MainWindow)."""

import json
import os
import time

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QFileDialog, QMessageBox

from .. import eventlog, exports

from .winbase import APP_NAME


class EventLogMixin:
    """The event log (the Log page).
    (A part of window.MainWindow: its methods use the window's attributes.)"""

    # --- the event log -----------------------------------------------------------------------

    def log_scan(self, model, scanner_lines=()):
        """Record a new scan in the Log: what changed since the previous scan (on the first
        scan since the app started, since the last scan it saw, even in an earlier session), the
        scanner's own warnings, and an entry for a rescan that the user requested."""
        if self.log_last is not None and \
                self.log_last.get("generated") == model.get("generated"):
            return
        new = eventlog.scanner_entries(scanner_lines, self.scanner_seen, model.get("generated"))
        before = self.log_last
        # The first scan in this session: compare with the last session's map, but only when
        # the Log is kept between sessions (otherwise each session starts afresh, with nothing
        # from before: no devices "went offline" since the last session).
        if before is None and self.prefs.get("keep_log"):
            try:
                before = json.loads(self.settings.value("log_last_model", "") or "null")
            except ValueError:
                before = None
            if before:
                new.append(eventlog.entry(
                    "info", "Scan", "Scanned: %s. Since %s:" % (
                        eventlog.summary(model), time.strftime(
                            "%d %b %H:%M", time.localtime(before.get("generated") or 0))),
                    when=model.get("generated")))
        elif getattr(self, "log_rescan", False):
            new.append(eventlog.entry("info", "Scan", "Rescanned: %s" % eventlog.summary(model),
                                      when=model.get("generated")))
        self.log_rescan = False
        # What the monitoring already logged as it happened is not logged again by the scan.
        heard = self.live_reported
        new += [e for e in eventlog.changes(before, model)
                if not (e.get("device") in heard and (
                    (heard[e["device"]] == "offline" and e["text"].startswith("Went offline")) or
                    (heard[e["device"]] == "online" and e["text"].startswith("Online"))))]
        self.live_reported = {}
        self._track_offline(before, model)
        self.log_last = model
        if not self.source:  # a live scan: what the next session compares with
            self.settings.setValue("log_last_model", json.dumps(eventlog.compact(model)))
        if new:
            self.log_page.add(new)
            self._save_event_log()

    def _track_offline(self, before, model):
        """Devices that went offline remain in Errors (the sidebar and the Errors window) until
        they return or the user clears them: they are removed from the map, but not forgotten."""
        if not self.prefs.get("track_offline", True):  # Settings → Errors & Log
            return
        now = {d["id"] for d in model["devices"]}
        changed = False
        for dev_id, o in list(self.offline.items()):
            # Returned, or present under another id (renamed, or merged with another entry for
            # the same device: a switch heard over LLDP and found by its address).
            if dev_id in now or eventlog.still_present(o, model["devices"]):
                del self.offline[dev_id]
                changed = True
        for d in (before or {}).get("devices") or []:
            if d["id"] not in now and d.get("kind") != "self" and d["id"] not in self.offline \
                    and not eventlog.still_present(d, model["devices"]):
                self.offline[d["id"]] = {
                    "name": d["name"], "about": eventlog._about(d), "ips": d.get("ips") or [],
                    "macs": d.get("macs") or [],
                    "since": model.get("generated") or time.time()}
                changed = True
        if changed:
            self._save_offline()

    def _save_offline(self):
        """Remember the devices that went offline (for the next session)."""
        self.settings.setValue("offline_devices", json.dumps(self.offline))

    def offline_issues(self):
        """An error for each device that went offline (see _track_offline)."""
        return [{"severity": "error", "offline": dev_id,
                 "text": "%s went offline%s at %s" % (
                     o["name"], o["about"], time.strftime("%d %b %H:%M",
                                                          time.localtime(o["since"])))}
                for dev_id, o in sorted(self.offline.items(), key=lambda x: -x[1]["since"])]

    def dismiss_offline(self, dev_id=None):
        """Stop showing a device that went offline (or every such device, with None): it went
        offline intentionally."""
        if dev_id is None:
            self.offline.clear()
        else:
            self.offline.pop(dev_id, None)
        self._save_offline()
        if self.model:
            self._fill_issues()

    def _log_cleared(self):
        """Clear Log also clears the errors that record events: devices that went offline, and
        the counts so far (a port's input errors, its discards: switch counters only ever
        increase, so each error returns if its count rises again). Problems that the latest scan
        still finds (an unresolved subscription, a VLAN mismatch, a slow port) remain until they
        are resolved."""
        self._save_event_log()
        self.offline.clear()
        self._save_offline()
        if self.live_issues:
            self.live_issues.clear()
            if self.raw_model:
                self.set_model(self.raw_model)
        for issue in (self.model or {}).get("issues", []):
            if issue.get("counter"):
                self.counter_baseline[issue["counter"]["key"]] = issue["counter"]["value"]
        self.settings.setValue("counter_baseline", json.dumps(self.counter_baseline))
        if self.model:
            self._fill_issues()

    def _counted_again(self, issue):
        """False for a counter's error that was cleared with the Log and has not increased
        since."""
        counter = issue.get("counter")
        if not counter:
            return True
        return counter["value"] > self.counter_baseline.get(counter["key"], -1)

    def _with_offline(self, model):
        """The map, its issues preceded by the devices that went offline (without the counts
        cleared with the Log that have not increased since)."""
        issues = self.offline_issues() + [i for i in model["issues"] if self._counted_again(i)]
        if not self.prefs.get("show_notes", True):  # Settings → Errors & Log
            issues = [i for i in issues if i["severity"] in ("error", "warning")]
        return dict(model, issues=issues)

    def _save_event_log(self):
        """Remember the Log (for the next session)."""
        self.settings.setValue("event_log", json.dumps(eventlog.keep(self.log_page.entries)))

    def _save_log_csv(self, entries):
        """Export the Log (the entries it shows) to Excel or CSV."""
        path, chosen = QFileDialog.getSaveFileName(
            self, "Export Log", "network-log.xlsx",
            "Excel workbooks (*.xlsx);;CSV files (*.csv)")
        if not path:
            return
        as_csv = path.lower().endswith(".csv") or "CSV" in (chosen or "")
        if as_csv and not path.lower().endswith(".csv"):
            path = os.path.splitext(path)[0] + ".csv"
        try:
            if as_csv:
                with open(path, "w", newline="", encoding="utf-8-sig") as f:
                    f.write(eventlog.to_csv(entries))
            else:
                if not path.lower().endswith(".xlsx"):
                    path += ".xlsx"
                with open(path, "wb") as f:
                    f.write(exports.to_xlsx([("Log", eventlog.to_table(entries))]))
        except OSError as err:
            QMessageBox.warning(self, APP_NAME, "Could not save %s:\n%s" % (path, err))

    def show_switch(self, switch_id, port=None):
        """The Switches page, on this switch's ports and VLANs (and on one port, selected in
        the table and on the front panel view)."""
        self.tabs.setCurrentWidget(self.switches_page)  # (first: it fills the page)
        self.switches_page.show_switch(switch_id)
        self.select("hub", switch_id)
        if port is not None:
            QTimer.singleShot(0, lambda: self.switches_page.select_port(port))
