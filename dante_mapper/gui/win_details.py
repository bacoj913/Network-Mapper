"""The Details panel's content. Part of the main window (window.MainWindow)."""

import re

from .. import colorcode, comms, layout as L, roles, topology

from . import theme
from .winbase import _avb_error_counts, _vlan_text, esc


class DetailsMixin:
    """The Details panel's content.
    (A part of window.MainWindow: its methods use the window's attributes.)"""

    # --- details --------------------------------------------------------------------------

    def _kv(self, rows):
        """A two-column HTML table of (label, value) rows for the Details panel; empty values
        are left out."""
        muted = self.colors["muted"].name()
        cells = "".join("<tr><td style='color:%s;padding:2px 12px 2px 0'>%s</td><td>%s</td></tr>"
                        % (muted, esc(k), v) for k, v in rows if v not in (None, ""))
        return "<table cellspacing=0>%s</table>" % cells

    def _chip(self, text, color):
        """A colored square and its text, as HTML, for the row of badges at the top of the
        Details panel."""
        return "<span style='color:%s'>■</span>&nbsp;%s&nbsp;&nbsp;" % (color, esc(text))

    def _roles_html(self, d):
        """An intercom device's roles for the Details panel: each role, the beltpacks and
        stations that have it, and its keys; with links to Roles and Role Settings in Config.
        An AES70 device's own role. "" for other devices."""
        info = d.get("comms") or {}
        if info.get("system") == "aes70" and info.get("role"):
            return "<h4>Role</h4>%s" % esc(info["role"])
        roles_ = info.get("roles") or []
        if info.get("system") != "ccm" or not roles_:
            return ""
        S = theme.STATUS
        html = "<h4>Roles</h4><table cellspacing=0>"
        for r in roles_:
            holders = comms.role_holders(info, r.get("label"))
            keys = "<br>".join(esc(comms.key_text(k, options=False))
                               for k in r.get("keys") or [])
            html += ("<tr><td style='padding:1px 10px 1px 0; vertical-align:top'><b>%s</b></td>"
                     "<td style='padding:1px 0'>%s%s</td></tr>") % (
                esc(r.get("label") or ""),
                esc(", ".join(holders)) if holders else
                "<span style='color:%s'>Not assigned</span>" % S["other"],
                "<br><span style='color:%s'>%s</span>" % (S["other"], keys) if keys else "")
        return html + ("</table><p><a href='config:Roles:%s'>Show Roles</a> · "
                       "<a href='config:Role Settings:%s'>Show Role Settings</a></p>") % (
            esc(d["id"]), esc(d["id"]))

    def _device_html(self, d):
        """The Details panel for device `d`, as HTML: badges (clock, protocols, power), its
        addresses and switch ports, counters, what it sends to and what it receives."""
        S = theme.STATUS
        chips = []
        clock = d.get("clock")
        if clock:
            where = "gPTP domain %s" % clock["domain"] if clock["version"] == "gPTP" else \
                "PTPv%s %s" % (clock["version"], clock.get("domain") or "")
            chips.append(self._chip(("★ Clock leader" if clock["role"] == "leader" else
                                     "Clock follower") + " (%s)" % where, S["leader"] if
                                    clock["role"] == "leader" else S["other"]))
        if d.get("clock_reported") and not clock:  # (the device's own report, PTP not heard)
            chips.append(self._chip(("★ Clock leader" if d["clock_reported"] == "leader" else
                                     "Clock follower") + " (device report)",
                                    S["leader"] if d["clock_reported"] == "leader" else
                                    S["other"]))
        if d.get("clock_sync") is False:
            chips.append(self._chip("Clock not synchronized", S["warning"]))
        for port, count in sorted((d.get("port_errors") or {}).items()):
            if count:
                chips.append(self._chip("%d errors on %s port" % (count, port), S["warning"]))
        for p in d.get("protocols") or []:
            if p in ("Milan", "AVB"):
                cert = d.get("avb") and d["avb"].get("milan")
                chips.append(self._chip(p + (" " + re.sub(r"(\.0)+$", "", cert["certification"]) if
                                             p == "Milan" and cert and cert.get("certification")
                                             else ""), S["avb"]))
            elif p == "Dante":
                chips.append(self._chip("Dante", S["dante"]))
        u = d.get("unica")
        if u:
            chips.append(self._chip("Standby" if u.get("standby") is True else "On" if
                                    u.get("standby") is False else ("ArmoniaPlus DMD" if
                                                                    u.get("dmd") else
                                                                    "Power unknown"),
                                    S["warning"] if u.get("standby") else S["ok"]))
        if d["kind"] == "self":
            chips.append(self._chip("This computer", S["self"]))
        if d.get("virtual"):
            chips.append(self._chip("Virtual device: added offline, not yet on the network",
                                    S["info"]))
        switches = {s["id"]: s["name"] for s in self.model["switches"]}
        redundant = topology.has_secondary(self.model)
        cables = {(s["id"], str(i)): p.get("cable") for s in self.model["switches"]
                  for i, p in s["ports"].items() if p.get("cable")}
        ports = "<br>".join("%s%s %s%s%s%s" % (
            ("%s: " % (a.get("network") or "?").capitalize()) if redundant else "",
            esc(switches.get(a["switch"], a["switch"])), esc(a["port"]),
            " · cable %s" % esc(topology.cable_text(cables[(a["switch"], str(a["if"]))]))
            if (a["switch"], str(a["if"])) in cables else "",
            " · " + L.speed_text(a["speed"]) if a.get("speed") else "",
            " · <span style='color:%s'>%d errors</span>" % (S["error"], a["in_errors"])
            if a.get("in_errors") else "") for a in d["attachments"])
        # Row labels in Title Case, like the Devices table's column headers.
        rows = [
            ("Original Name", esc(d["original_name"]) if d.get("original_name") else ""),
            ("Name", "From an earlier scan (not named in this one)"
             if d.get("remembered_name") else ""),
            ("Type", esc(roles.role_text(d))),
            ("Model", esc(" ".join(x for x in (d.get("manufacturer"), d.get("model")) if x))),
            ("Host Name", esc(d.get("host") or "")),
            ("IP", esc(", ".join(d.get("ips") or []))),
            ("DHCP Server", "Yes" if d.get("dhcp_server") else ""),
            ("MAC", esc(", ".join(d.get("macs") or []))),
            ("Switch Port", ports or ("Not found on a switch port" if self.model["switches"]
                                      else "No switches read")),
            ("Channels", "%s transmit · %s receive" % (d["tx_count"], d["rx_count"])
             if d.get("tx_count") is not None and d["kind"] != "avb" else ""),
            ("Sample Rate", "%d Hz" % d["sample_rate"] if d.get("sample_rate") else ""),
            ("Latency", "%g ms" % d["latency_ms"] if d.get("latency_ms") else ""),
            # Network equipment identified without SNMP (gear.py), and this computer's own
            # switch port.
            ("Firmware", esc(d["firmware"]) if d.get("firmware") and d["kind"] in (
                "other", "network") else ""),
            ("Identified By", esc(d.get("found_by") or "")),
            ("Web Page", esc((d.get("web") or {}).get("web_title") or "")),
            ("SSH", esc((d.get("web") or {}).get("ssh") or "")),
            ("Connected To", "<br>".join(esc("%s, %s (%s, heard over %s)" % (
                link["switch"], link["port"] or "port not reported", link["card"],
                link["protocol"])) for link in d.get("uplinks") or [])),
        ]
        if u:
            rows.append(("Powersoft", esc("%s · firmware %s · serial %s" % (
                u.get("model", ""), u.get("firmware", "?"), u.get("serial", "?")))))
            if u.get("state_error"):
                rows.append(("Powersoft API", esc(u["state_error"])))
        # An amplifier whose name follows none of the company's amp name formats: why it has
        # no cable colors in PA View, with examples of the formats for its zone.
        profile = self.naming_profile if self.act_use_profile.isChecked() else None
        if profile and (u or d.get("role") == "Amplifier") and \
                not any(m in self._amp_tapes() for m in d.get("macs") or []) and \
                colorcode.amp_label(d.get("original_name") or d["name"], profile) is None:
            examples = colorcode.name_examples(d.get("original_name") or d["name"], profile)
            like = " (for example %s)" % ", ".join(examples[:3]) if examples else ""
            rows.append(("Amp Names", esc(
                "Name matches no amp name format%s, so it has no cable colors. Rename it, "
                "or use Set Cable Tape…" % like)))
        a = d.get("avb")
        if a:
            rows += [("Entity ID", esc(a["entity_id"])),
                     ("Streams", "%s out · %s in" % (a["talker_streams"], a["listener_streams"])),
                     ("Firmware", esc(a.get("firmware") or "")),
                     ("Serial Number", esc(a.get("serial") or "")),
                     ("Group", esc(a.get("group") or "")),
                     ("gPTP Grandmaster", esc(a.get("gptp_grandmaster_mac") or
                                              a.get("gptp_grandmaster") or ""))]
            counted = _avb_error_counts(a.get("counters"))
            if counted:
                rows.append(("Errors Since Start", "<br>".join(
                    "<span style='color:%s'>●</span> %s" % (S[sev], esc(text))
                    for sev, text in counted)))
        if d.get("services"):
            rows.append(("Services", esc(", ".join(s.lstrip("_") for s in d["services"]))))
        if d.get("members"):
            rows.append(("Devices", "<br>".join(esc("%s  %s  %s" % (
                m["name"], ", ".join(m.get("ips") or []), m.get("manufacturer") or ""))
                for m in d["members"])))
        if d.get("errors"):
            rows.append(("Errors", "<span style='color:%s'>%s</span>" % (
                S["error"], esc("; ".join(d["errors"])))))
        html = "<p>%s</p>%s<p><a href='rename:%s'>%s</a></p>" % (
            "".join(chips), self._kv(rows), esc(d["id"]),
            "Change Label…" if d.get("original_name") else "Rename…")
        html += self._roles_html(d)
        sends = [f for f in self.model["flows"] if f["tx"] == d["id"]]
        if sends:
            html += "<h4>Sends To</h4>" + "<br>".join(
                "%s · %d %s" % (esc(f["rx_name"]), len(f["channels"]),
                                "streams" if f["transport"] == "avb" else "ch") for f in sends)
        subs = [c for c in d.get("rx_channels") or [] if c.get("tx_device")]
        if subs:
            html += "<h4>Receives (%d of %d)</h4><table cellspacing=0>" % (
                len(subs), len(d["rx_channels"]))
            for c in subs:
                color = S.get(c["severity"], S["warning"]) if c["severity"] != "ok" else S["ok"]
                html += ("<tr><td style='padding:1px 10px 1px 0'>%s</td><td style='padding-right:"
                         "10px'>%s@%s</td><td><span style='color:%s'>●</span> %s</td></tr>" % (
                             esc(c["name"]), esc(c["tx_channel"]), esc(c["tx_device"]), color,
                             esc(c["status_text"])))
            html += "</table>"
        avb_in = [f for f in self.model["flows"] if f["rx"] == d["id"] and
                  f["transport"] == "avb"]
        for f in avb_in:
            html += "<h4>Milan / AVB Stream Inputs</h4>" + "<br>".join(
                "%s ← %s %s · %s" % (esc(c["rx"]), esc(f["tx_name"]), esc(c["tx"]),
                                     esc(c["status"])) for c in f["channels"])
        return html

    def _hub_html(self, hub_id):
        """The Details panel for a switch (or the "network" node): (title, HTML) with its
        model, VLANs and the ports in use."""
        if hub_id.startswith("__net"):
            card = hub_id.partition(":")[2]  # (one per network when there are several)
            n = sum(1 for d in self.model["devices"] if not d["attachments"] and
                    (not card or d.get("via") == (None if card == "other" else card)))
            subnet = next((s["subnet"] for s in self.model.get("subnets") or []
                           if s["card"] == card), None)
            return ("Network" + ("  ·  %s (%s)" % (subnet, card) if subnet else ""),
                    "<p>%d device%s not on a managed switch port.</p><p>Enable "
                    "SNMP on your switches (community or SNMPv3 user: <b>Settings → Switches</b>) "
                    "to show each device's port.</p>" % (n, "" if n == 1 else "s"))
        s = next(x for x in self.model["switches"] if x["id"] == hub_id)
        info = s.get("info") or {}
        trunks = [p.get("name") or i for i, p in s["ports"].items() if p.get("mode") == "trunk"]
        rows = [("Model", esc(" ".join(x for x in (info.get("vendor"), info.get("model")) if x))),
                ("Firmware", esc(info.get("firmware") or "")),
                ("IP", esc(s["ip"])), ("MAC", esc(s.get("mac") or "")),
                ("Location", esc(info.get("location") or "")),
                ("Description", esc((s.get("descr") or "")[:200]) if not info.get("model")
                 else ""),
                ("VLANs", esc(", ".join(
                    " ".join(p for p in (str(v), x.get("name") or "", "(%s)" % x["label"]
                                         if x.get("label") else "") if p)
                    for v, x in s.get("vlans", {}).items()))),
                ("Trunks", esc(", ".join(trunks))),
                ("gPTP", "★ Grandmaster" if s.get("gptp_grandmaster") else "")]
        html = self._kv(rows) + "<p><a href='switch:%s'>All Ports and VLANs…</a></p>" % esc(
            hub_id) + "<h4>Ports in Use</h4><table cellspacing=0>"
        on_port = {}
        for d in self.model["devices"]:
            for a in d["attachments"]:
                if a["switch"] == hub_id:
                    on_port.setdefault(str(a["if"]), []).append(d["name"])
        names = {x["id"]: x["name"] for x in self.model["switches"]}
        for link in self.model["links"]:
            for end, other in ((link["a"], link["b"]), (link["b"], link["a"])):
                if end["switch"] == hub_id:
                    on_port.setdefault(str(end["if"]), []).insert(
                        0, "↔ " + names.get(other["switch"], other["switch"]))
        for port in sorted(on_port, key=lambda p: int(p) if p.isdigit() else 10 ** 9):
            info = s["ports"].get(port, {})
            speed = "Down" if info.get("up") is False else L.speed_text(info.get("speed"))
            if info.get("in_errors"):
                speed += " <span style='color:%s'>%d errors</span>" % (
                    theme.STATUS["error"], info["in_errors"])
            vlan = _vlan_text({"vlan": topology.native_vlan(info), "mode": info.get("mode"),
                               "tagged": info.get("tagged") or []})
            html += ("<tr><td style='padding:1px 10px 1px 0'>%s</td><td style='padding-right:"
                     "10px'>%s</td><td style='padding-right:10px'>%s</td><td>%s</td></tr>"
                     % (esc(info.get("name") or port), speed, esc(vlan),
                        esc(", ".join(on_port[port]))))
        return s["name"], html + "</table>"

    def _flow_html(self, f):
        """The Details panel for flow `f`, as HTML: its transport, status and channels."""
        transport = {"unicast": "Unicast", "multicast": "Multicast", "avb": "Milan / AVB"}
        status = {"ok": "OK", "error": "Error", "warning": "Warning", "info": "Note"}
        rows = [("Transport", esc(transport.get(f["transport"], f["transport"] or "—"))),
                ("Status", esc(status.get(f["severity"], f["severity"])))]
        html = self._kv(rows) + "<h4>Channels</h4><table cellspacing=0>"
        for c in f["channels"]:
            html += ("<tr><td style='padding:1px 10px 1px 0'>%s</td><td style='padding-right:"
                     "10px'>→ %s</td><td>%s</td></tr>" % (esc(c["tx"]), esc(c["rx"]),
                                                          esc(c["status"])))
        return html + "</table>"
