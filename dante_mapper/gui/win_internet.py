"""The ISP / WAN node on the map. Part of the main window (window.MainWindow)."""

import html

from .. import eventlog, wan

from .winbase import INTERNET


class InternetMixin:
    """The ISP / WAN node on the map.
    (A part of window.MainWindow: its methods use the window's attributes.)"""

    # --- the ISP node (Settings → Map → ISP / WAN) -----------------------------------------

    def _internet_state(self):
        """What is currently known about the WAN connection (simulated for the demo; nothing
        when offline or on a saved map)."""
        if self.options.get("demo"):
            return dict(wan.DEMO)
        if self.offline_mode or self.source:
            return {}
        return self.wan.state()

    def _internet_title(self, state):
        """The ISP node's name, with the provider: "ISP · Demo ISP"."""
        return "ISP · %s" % state["isp"] if state.get("isp") else "ISP"

    def _internet_subtitle(self, state):
        """The ISP node's line under its name: the WAN address and latency, or a note that
        the WAN is down."""
        if state.get("up") is False:
            return "WAN down: no response"
        parts = ["WAN " + state["ip"] if state.get("ip") else None]
        if state.get("ms") is not None:
            parts.append("%.0f ms" % state["ms"] + (" · %d%% lost" % round(state["loss"] * 100)
                                                    if state.get("loss") else ""))
        return "  ·  ".join(p for p in parts if p) or "Checking…"

    def _with_internet(self, model):
        """The map's model with the ISP node under the router (Settings → Map → ISP / WAN),
        when there is a router and the network is live (or the demo)."""
        if not model or not self.act_internet.isChecked() or self.offline_mode or \
                self.source or not self.view.map.gear_nodes:
            return model
        router = next((d for d in model["devices"] if d["kind"] == "network" and
                       (d.get("role") or "") == "Router"), None)
        if router is None:
            return model
        state = self._internet_state()
        self.wan_shown = (self._internet_title(state), self._internet_subtitle(state))
        node = {"id": INTERNET, "name": self.wan_shown[0], "kind": "network",
                "role": "Internet",
                "ips": [state["ip"]] if state.get("ip") else [], "attachments": [], "macs": [],
                "subtitle": self.wan_shown[1]}
        link = {"a": {"switch": router["id"], "if": None, "port": "WAN"},
                "b": {"switch": INTERNET, "if": None, "port": None}, "speed": None,
                "source": "gear"}
        return dict(model, devices=list(model["devices"]) + [node],
                    links=list(model["links"]) + [link])

    def _internet_toggled(self, *_args):
        """ISP / WAN turned on or off: remember it, start or stop monitoring, and redraw."""
        self.settings.setValue("show_internet", self.act_internet.isChecked())
        self._watch_internet()
        if self.model:
            self._redraw()

    def _watch_internet(self):
        """Monitor the WAN connection while the ISP node is shown on a live network."""
        live = self.act_internet.isChecked() and self.model and not self.offline_mode and \
            not self.source and not self.options.get("demo") and self.view.map.gear_nodes
        if live:
            if self.wan.running:
                self.wan.refresh_info()
            self.wan.start()
        else:
            self.wan.stop()

    def _take_internet(self):
        """The WAN connection's latest state, onto the ISP node, and its outages and recoveries
        into the Log (every poll)."""
        for severity, text in self.wan.take_events():
            self.log_page.add([eventlog.entry(severity, "WAN", text)])
            self._save_event_log()
        item = self.view.map.hubs.get(INTERNET)
        if item is None:
            return
        state = self._internet_state()
        shown = (self._internet_title(state), self._internet_subtitle(state))
        if shown != self.wan_shown:  # the provider's name arrives shortly after the map
            self.wan_shown = shown
            item.title, item.subtitle = shown
            item.hub.data.update(name=shown[0], subtitle=shown[1])
            item.setToolTip(item._tooltip(item.hub.data))
            item.update()

    def _internet_html(self):
        """The Details panel for the ISP node: (title, HTML)."""
        state = self._internet_state()
        rows = [("WAN Status", "Down: no response" if state.get("up") is False else
                 "Up" if state.get("up") or state.get("ms") is not None else "Checking…"),
                ("WAN Address", state.get("ip") or "Unknown"),
                ("ISP", state.get("isp") or "Unknown"),
                ("Location", state.get("place") or ""),
                ("Latency", "%.0f ms" % state["ms"] if state.get("ms") is not None
                 else ""),
                ("Packet Loss", "%d%% of recent pings" % round(state["loss"] * 100)
                 if state.get("loss") else "")]
        body = "".join("<tr><td style='color:%s'>%s</td><td>%s</td></tr>" % (
            self.colors["muted"].name(), k, html.escape(str(v))) for k, v in rows if v)
        note = ("<p style='color:%s'>WAN address and ISP: ipinfo.io, once per scan. "
                "Latency: ping to 1.1.1.1 and 8.8.8.8 every 10 s.</p>"
                % self.colors["muted"].name())
        return "ISP", "<table>%s</table>%s" % (body, note)

    def _show_addresses(self, on):
        """Show IP Addresses: each device on the map by its address instead of its name."""
        self.settings.setValue("show_addresses", bool(on))
        self._apply_overlays()
        if self.prefs.get("card_width") == "fit" and self._fit_cards():
            self._redraw()  # (cards as wide as the longest address)
        self.view.map.update()

    def _audio_only(self, *_args):
        """Audio devices only: the map, the Devices table and Find show only audio devices."""
        self._redraw()
        if self.model:
            self._fill_devices()
            self._fill_issues()
