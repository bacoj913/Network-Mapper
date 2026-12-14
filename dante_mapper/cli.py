"""Network Mapper: the command line, and the scanner helper that the application uses.

    python -m dante_mapper                       open the application (requires PySide6)
    python -m dante_mapper --demo                open the application on a simulated network
    python -m dante_mapper --load map.json       open the application on a saved map
    python -m dante_mapper --json map.json       scan once, write the map as JSON, and exit
    python -m dante_mapper --switch 10.0.0.2     also read a managed switch over SNMP (public)
    python -m dante_mapper --switch 10.0.0.2@mycommunity --switch 10.0.0.3
    python -m dante_mapper --interface en7       scan only this network interface (IP or name)

Run as root / administrator to also find the clock leader (PTP uses ports 319 and 320) and
Milan / AVB devices (raw Ethernet).

--helper runs only the scanner, for the macOS application: started as root with the
administrator password, it answers the application window over a private connection on
127.0.0.1 that requires the key in the NM_TOKEN environment variable.
"""

import argparse
import copy
import json
import os
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import (arc, avb, comms, demo, engine, gear, hosts, logins, monitor, netif, routes, snmp,
               temphistory, topology, unica, usm)

IDENTIFY_SECONDS = 10
DISCOVER_SECONDS = 5  # seconds between searches for devices that joined since the scan
AMP_SECONDS = 3  # seconds between readings of the Powersoft amplifiers' power state
HEALTH_EVERY = 10  # their health (temperatures, fans, protection) every 10th reading (30 s)
COMMS_SECONDS = 5  # seconds between readings of the intercom systems (beltpacks, gateways)
# Reading devices again without a rescan (see State.refresh): each device that reported a change
# immediately (but not more often than REFRESH_GAP), and periodically: switches' port tables (a
# device moved to another port) every SWITCH_SECONDS, and, when Settings → Scan turns it on
# (reread_audio, off by default), Dante and AVB devices every AUDIO_SECONDS, in case a change
# notification was missed.
REFRESH_GAP = 2.0
AUDIO_SECONDS = 30
SWITCH_SECONDS = 60

APP_ID = "dante-mapper"


def log_path():
    """The app's log file: the scanner's lines and any crash, when there is no console to print
    them to (the built app). Windows: %LOCALAPPDATA%\\Network Mapper; macOS: ~/Library/Logs."""
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        return os.path.join(base, "Network Mapper", "Network Mapper.log")
    if sys.platform == "darwin":
        return os.path.expanduser("~/Library/Logs/Network Mapper.log")
    return os.path.expanduser("~/.cache/network-mapper/network-mapper.log")


LOG_LIMIT = 2_000_000  # bytes: the log starts again when it is larger
_log_started = False


def to_log(text):
    """Add text to the log file, with the time (quietly does nothing if it cannot)."""
    global _log_started
    path = log_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if not _log_started:
            _log_started = True
            if os.path.exists(path) and os.path.getsize(path) > LOG_LIMIT:
                os.remove(path)
        with open(path, "a", encoding="utf-8") as f:
            f.write("%s  %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), text))
    except OSError:
        pass


class LogStream:
    """sys.stderr in the built app, which has no console (PyInstaller sets it to None): what is
    written goes to the log file, line by line, so that no write to it can stop the app."""

    def __init__(self):
        self.part = ""

    def write(self, text):
        try:
            lines = (self.part + str(text)).split("\n")
            self.part = lines.pop()
            for line in lines:
                if line.strip():
                    to_log(line)
        except Exception:  # (never raises)
            pass
        return len(text or "")

    def flush(self):
        pass

    def isatty(self):
        return False


def out(line):
    """print(), but safe in a windowed application, where there may be no console: there, the
    line goes to the log file (log_path)."""
    if sys.stdout is None:
        to_log(line)
        return
    try:
        print(line, flush=True)
    except (AttributeError, OSError, ValueError):
        to_log(line)


class State:
    """Everything the scanner holds between requests: the settings, the latest map, the log, and
    the monitor that watches the network between scans."""
    def __init__(self, args):
        """Start with the command-line (or application) settings and no map."""
        self.args = args
        self.lock = threading.Lock()
        self.model = None
        self.scanning = False
        self.log = []
        self.server = None
        self.last_seen = time.monotonic()  # when the application window last made a request
        # Monitoring between scans (as in Dante Controller's event log): see monitor.py.
        self.monitor = monitor.Monitor(lambda line: self.say(line))
        self.temps = temphistory.History()  # (every amplifier's and switch's temperatures)
        self.switch_reads = []  # (IP, read community) of the switches the last scan read
        # Between scans, as in Dante Controller, devices that join are added to the map (see
        # discover). The last scan's raw results, the addresses already tried, and the routing
        # changes made since (so that a rebuilt map keeps them).
        self.raw = None
        self.tried = set()
        self.heard_tried = set()  # switches heard over LLDP and tried over SNMP
        self.cli_errors = []  # the last command-line read that failed (see _heard_cli)
        self.routed = []
        self.discovering = False
        self.refreshed = {}  # (kind, key) -> when it was last read again
        self.round_from = {}  # (kind, key) -> when the slow rounds started counting for it

    def say(self, line):
        """Print a line and keep it in the short log that the window shows (the last 50 lines)."""
        out(line)
        self.log = (self.log + [line])[-50:]

    def apply(self, options):
        """Take scan settings from the application (see engine.DEFAULTS)."""
        from . import engine
        self.args = engine.args_from(options)

    def quit(self):
        """Stop the helper's web server (from another thread, so that this request can complete)."""
        self.say("Quitting")
        if self.server:
            threading.Thread(target=self.server.shutdown, daemon=True).start()

    def identify(self, device_id):
        """Flash a device's lights by every method it supports. Returns a description."""
        model = self.model or {}
        device = next((d for d in model.get("devices", []) if d["id"] == device_id), None)
        if not device:
            raise ValueError("No such device")
        if not device.get("identify"):
            raise ValueError("%s cannot be flashed from this computer" % device["name"])
        if self.args.demo:
            return "Demo network: %s would flash (%s)" % (
                device["name"], ", ".join(device["identify"]))
        done, errors = [], []
        if "dante" in device["identify"]:
            try:
                arc.identify(device["ips"][0])
                done.append("Dante")
            except OSError as err:
                errors.append("Dante: %s" % err)
        if "unica" in device["identify"]:
            try:
                # (The address the amplifier answered discovery from: its Dante address may
                # be another.)
                ip = (device.get("unica") or {}).get("ip") or device["ips"][0]
                user, password = logins.credentials(
                    getattr(self.args, "logins", None), "powersoft", ip,
                    self.args.unica_user, self.args.unica_password)
                unica.blink(ip, True, user, password)
                done.append("Unica")
                # Unica blinks until told to stop: turn it off again after IDENTIFY_SECONDS.
                threading.Timer(IDENTIFY_SECONDS, self._quietly, (
                    unica.blink, ip, False, user, password)).start()
            except Exception as err:  # HTTP, TLS and JSON errors
                errors.append("Unica: %s" % err)
        if "avb" in device["identify"]:
            info = device["avb"]
            interface = netif.find(info["interface"])
            if interface:
                entity = {"entity_id": info["entity_id"], "mac": info["mac"],
                          "identify_control_index": info.get("identify_control_index")}
                threading.Thread(target=self._quietly, args=(
                    avb.identify, interface, entity, IDENTIFY_SECONDS), daemon=True).start()
                done.append("AVB")
            else:
                errors.append("AVB: interface %s is no longer available" % info["interface"])
        if not done:
            raise ValueError("; ".join(errors))
        self.say("Identify %s (%s)" % (device["name"], ", ".join(done)))
        return "%s is flashing (%s)%s" % (
            device["name"], ", ".join(done), "; " + "; ".join(errors) if errors else "")

    def route(self, request):
        """Connect or clear one receive channel or stream, as the routing grid requests:
        {"rx", "rx_channel", "tx", "tx_channel", "on"}. Returns a description."""
        if not self.model:
            raise ValueError("no map is loaded yet")
        action = routes.plan(self.model, str(request.get("rx")), str(request.get("rx_channel")),
                             request.get("tx") and str(request["tx"]),
                             request.get("tx_channel") and str(request["tx_channel"]),
                             bool(request.get("on", True)))
        if not self.args.demo:
            routes.send(action, netif.find)
        routes.apply(self.model, action)
        self.routed.append(action)
        # Read the receiver again shortly, to show its routing as the device reports it.
        rx = next((d for d in self.model["devices"] if d["id"] == action.get("rx_id")), None)
        if rx and (rx.get("avb") or {}).get("entity_id"):
            self.monitor.tracker.mark("avb", rx["avb"]["entity_id"])
        elif rx and rx.get("ips"):
            self.monitor.tracker.mark("dante", rx["ips"][0])
        self.model["generated"] = time.time()  # a changed map: the window reloads it
        self.say("Routing: %s" % action["text"])
        return action["text"]

    def rates(self):
        """Each switch port's current traffic: {switch IP: {port: [in bit/s, out bit/s]}} (for the
        demo, derived from its routing)."""
        if self.args.demo and self.model:
            return monitor.demo_rates(self.model)
        return self.monitor.rates()

    def _watch(self):
        """Continue listening between scans (heartbeats, clock, AVB), with this map's names."""
        try:
            interfaces = topology.pick_interfaces(self.args.interface)
            if self.args.interface and not interfaces:
                return  # the chosen card is not connected: nothing to watch (see scan)
            ips = [i.ip for i in interfaces if i.name != "default"] or None
            avb_interfaces = [i for i in interfaces if i.mac] if not self.args.no_avb else []
            # (IP, read community) of every switch the scan read, listed or found: their
            # traffic, every few seconds.
            switches = list(self.switch_reads)
            self.monitor.watch(self.model, ips, avb_interfaces, switches,
                               neighbors=not getattr(self.args, "no_find_switches", False))
            if not self.discovering and not self.args.demo and not self.args.load:
                self.discovering = True
                threading.Thread(target=self._discovering, daemon=True).start()
        except Exception as err:  # monitoring is supplementary: it must never break a scan
            self.say("Monitoring: %s" % err)

    def _switch_credential(self, switch):
        """The community or SNMPv3 user to read a switch on the map with again."""
        return logins.switch_credential(
            switch, getattr(self.args, "logins", None) or [],
            getattr(self.args, "read_community", None) or "public",
            getattr(self.args, "snmp_v3", None) or {})

    def discover(self, arp=None, heard=None, read=None):
        """Add devices that joined since the scan to the map without rescanning: a Dante device
        detected by its heartbeat is read over Dante control (its name, channels), and any
        other new address (from this computer's ARP table) is named by reverse DNS. Returns
        the devices that joined. `arp`, `heard`, `read`: for tests (the ARP table, the
        heartbeat IPs, the function that reads a Dante device)."""
        raw = self.raw
        if not raw or not self.model or self.scanning or self.args.demo:
            return []
        known = {ip for d in self.model["devices"] for ip in d.get("ips") or []}
        known |= {s.get("ip") for s in self.model.get("switches", [])}
        if heard is None:
            heard = [ip for ip, (_, count) in list(self.monitor.tracker.heard.items())
                     if count >= monitor.HEARTBEATS_TO_TRUST]
        read = read or (lambda ip: arc.ArcClient(ip).read_all())
        joined = []
        for ip in heard:
            if ip in known or ip in self.tried:
                continue
            self.tried.add(ip)
            info = read(ip)
            if "arc_name" in info:  # it answers Dante control: a Dante device
                raw["devices"]["heartbeat-" + ip] = {
                    "host": ip, "name": None, "ips": [ip], "services": {}, "tx_channels": [],
                    "heartbeat": True, "arc": info}
                joined.append(info["arc_name"])
        if arp is None:  # the chosen card's entries only (Settings → Scan → Network card)
            card = getattr(self.args, "interface", None)
            table = topology.arp_table(topology.pick_interfaces(card) if card else None)
        else:
            table = arp
        new = {ip: mac for ip, mac in table.items()
               if ip not in known and ip not in raw.get("arp", {}) and ip not in self.tried}
        if new:
            self.tried.update(new)
            raw.setdefault("arp", {}).update(new)
            names = hosts.dns_names(list(new), timeout=1.5) if arp is None else {}
            raw.setdefault("names", {}).update(names)
            joined += [names.get(ip) or ip for ip in sorted(new)]
        if not joined or self.scanning:
            return []
        self._publish("Joined the network: %s" % ", ".join(joined[:8]) +
                      (" and %d more" % (len(joined) - 8) if len(joined) > 8 else ""))
        return joined

    def _publish(self, why):
        """Rebuild the map from the raw results (changed since the scan) and make it the map that
        the application shows."""
        self.raw["dante_status"] = self.monitor.status_snapshot()
        model = topology.build(self.raw)
        for action in self.routed:  # routing changes made since the scan are kept
            try:
                routes.apply(model, action)
            except Exception:  # the device is no longer present: the change no longer applies
                pass
        model["generated"] = time.time()
        keep_name_case(model, self.model)
        self.model = model
        self.monitor.tracker.know(model)
        notes = self.temps.note_model(model)  # (its temperatures kept; a change logged)
        with self.monitor.lock:
            for device_id, name, text in notes:
                self.monitor.tracker._add("info", name, text, device=device_id)
        self.say(why)

    def due(self, now):
        """What to read again now: every device that reported a change, and the slow rounds
        (every switch every SWITCH_SECONDS, and every Dante and AVB device every AUDIO_SECONDS
        when reread_audio is on).
        A set of (kind, key): ("dante", IP), ("avb", entity id), ("switch", IP)."""
        raw = self.raw or {}
        wanted = self.monitor.tracker.take_changed()
        rounds = []
        if getattr(self.args, "reread_audio", False):
            rounds += [("dante", ip, AUDIO_SECONDS) for d in raw.get("devices", {}).values()
                       for ip in (d.get("ips") or [])[:1]]
            rounds += [("avb", e["entity_id"], AUDIO_SECONDS)
                       for e in (raw.get("avb") or {}).get("entities", [])]
        rounds += [("switch", s["ip"], SWITCH_SECONDS) for s in raw.get("switches", [])
                   if s.get("ip")]
        for kind, key, every in rounds:
            # The rounds count from the scan (or the first check): nothing immediately after it.
            since = self.refreshed.get((kind, key)) or self.round_from.setdefault((kind, key),
                                                                                  now)
            if now - since >= every:
                wanted.add((kind, key))
        return {k for k in wanted if k not in self.refreshed or
                now - self.refreshed[k] >= REFRESH_GAP}

    def refresh(self, wanted, read_dante=None, read_avb=None, read_switch=None):
        """Read these devices again ((kind, key) as due() returns them) and, if anything about
        them changed, publish the map again. Returns the names of the changed devices. The
        reader arguments are for tests."""
        raw = self.raw
        if not raw or self.scanning or self.args.demo or self.args.load:
            return []
        read_dante = read_dante or (lambda ip, port: arc.ArcClient(ip, port).read_all())
        read_avb = read_avb or self._read_avb
        read_switch = read_switch or (lambda ip, community: snmp.read_switch(
            snmp.SnmpClient(ip, community), lambda *_: None))
        now = time.monotonic()
        changed = []
        by_ip = {}
        for d in raw.get("devices", {}).values():
            for ip in d.get("ips") or []:
                by_ip.setdefault(ip, d)
        entities = {e["entity_id"]: e for e in (raw.get("avb") or {}).get("entities", [])}
        avb_wanted = []
        for kind, key in sorted(wanted):
            self.refreshed[(kind, key)] = now
            try:
                if kind == "dante" and key in by_ip:
                    device = by_ip[key]
                    port = (device.get("services") or {}).get("arc", {}).get("port",
                                                                             arc.ARC_PORT)
                    info = read_dante(key, port)
                    if "arc_name" not in info:
                        continue  # no answer: offline, which the monitor reports
                    if _dante_view(info) != _dante_view(device.get("arc") or {}):
                        device["arc"] = info
                        changed.append(info["arc_name"])
                        self._forget_routing(ips=[key])
                elif kind == "avb" and key in entities:
                    avb_wanted.append(entities[key])
                elif kind == "switch":
                    old = next((s for s in raw.get("switches", []) if s.get("ip") == key), None)
                    if old is None or old.get("read_by") == "cli":
                        continue  # (one read over its command line is read again by a scan)
                    new = read_switch(key, self._switch_credential(old))
                    if _switch_view(new) != _switch_view(old):
                        for port, data in new.get("ports", {}).items():
                            # Keep what the scan measured that a plain read does not (cables).
                            for k, v in (old.get("ports", {}).get(port) or {}).items():
                                data.setdefault(k, v)
                        old.update(fdb=new.get("fdb", {}), ports=new.get("ports", {}),
                                   lldp=new.get("lldp", []))
                        changed.append(old.get("name") or key)
            except Exception as err:  # rereading is supplementary: the map stays unchanged
                self.say("Reading %s again: %s" % (key, err))
        if avb_wanted:
            for fresh in read_avb(avb_wanted):
                old = entities.get(fresh["entity_id"])
                if old is not None and _avb_view(fresh) != _avb_view(old):
                    old.update(fresh)
                    changed.append(fresh.get("name") or fresh["entity_id"])
                    self._forget_routing(entity=fresh["entity_id"])
        # Dante devices' own status reports (the monitor keeps the latest): a change is shown.
        status = self.monitor.status_snapshot()
        if _status_view(status) != _status_view(raw.get("dante_status") or {}):
            changed.append("device status")
        if changed and not self.scanning:
            self._publish("Updated: %s" % ", ".join(changed[:8]) +
                          (" and %d more" % (len(changed) - 8) if len(changed) > 8 else ""))
        return changed

    def reread(self, device_id):
        """Read one device again now (after the app changed one of its settings, to show what
        it actually did): a Dante device over Dante control, a Milan / AVB device over AVDECC,
        a switch over SNMP. Returns the names of what changed (the map is published again if
        anything did)."""
        model = self.model or {}
        wanted = set()
        switch = next((s for s in model.get("switches", []) if s["id"] == device_id), None)
        if switch and switch.get("ip"):
            wanted.add(("switch", switch["ip"]))
        device = next((d for d in model.get("devices", []) if d["id"] == device_id), None)
        if device:
            if device.get("dante"):
                wanted |= {("dante", ip) for ip in (device.get("ips") or [])[:1]}
            if (device.get("avb") or {}).get("entity_id"):
                wanted.add(("avb", device["avb"]["entity_id"]))
            for ip in device.get("ips") or []:  # (a Powersoft amp: its health at the next
                # power read, a few seconds away, not at the next 30 s health read)
                if "health" in ((self.raw or {}).get("unica") or {}).get(ip, {}):
                    self.__dict__.setdefault("health_now", set()).add(ip)
        for key in wanted:  # (now, whenever it was last read)
            self.refreshed.pop(key, None)
        return self.refresh(wanted) if wanted else []

    def take_neighbors(self, heard):
        """Add what the switches this computer is connected to announce (LLDP / CDP, received by
        the monitor) to the map when it is new or changed."""
        raw = self.raw
        if not raw or not heard or self.scanning or self.args.demo or self.args.load:
            return False
        # Every address each switch (by chassis MAC) has announced on any card: a switch
        # announces a different address on each port (a Netgear M4250: its management address
        # on a trunk, 192.168.0.239 on an access port), and each card's frames arrive at their
        # own time; with all of them, either card's frame alone gives the same map entry.
        memory = self.__dict__.setdefault("switch_addresses", {})
        for record in heard.values():
            chassis = record.get("chassis_mac")
            if chassis:
                known = memory.setdefault(chassis, [])
                known += [a for a in record.get("addresses") or [] if a not in known]
        heard = {card: gear.merge_neighbor(record, dict(
            record, addresses=memory.get(record.get("chassis_mac"), [])))
            for card, record in heard.items()}
        if heard == raw.get("neighbors"):
            return False
        raw["neighbors"] = heard
        self._publish("Plugged into: %s" % ", ".join(
            "%s %s" % (n.get("name") or n.get("address") or "a switch", n.get("port") or "")
            for n in heard.values()))
        if not getattr(self.args, "no_find_switches", False):
            threading.Thread(target=self._quietly, args=(self.read_heard, heard),
                             daemon=True).start()
        return True

    def _heard_cli(self, raw, addresses, read=None):
        """A switch heard over LLDP that does not answer SNMP: read it over its command line,
        at each address it announced, when Settings allows. True if read. `read`: for tests."""
        cli = getattr(self.args, "switch_cli", None)
        if not cli:
            return False
        read = read or (lambda ip: topology.read_cli(
            ip, getattr(self.args, "logins", None) or [], cli, self.say))
        errors = []
        for ip in addresses:
            try:
                raw["switches"].append(read(ip))
                raw.get("switch_errors", {}).pop(ip, None)
                return True
            except Exception as err:  # CliError, or anything unexpected from a switch
                errors.append("%s: %s" % (ip, err))
        self.cli_errors = errors
        return False

    def _reread_heard(self, raw):
        """After a scan: read the switches last heard over LLDP again (an LS10 over its HTTP
        API, else SNMP), once the scan has finished."""
        for _ in range(50):
            if not self.scanning:
                break
            time.sleep(0.2)
        if raw is self.raw:
            self.read_heard(raw.get("neighbors") or {})

    def _lacoustics_known(self):
        """The L-Acoustics addresses of the last map (LS10s read over their HTTP API, amps and
        P1s read or not), kept for the next scans: asked again even when this computer's
        address changed and they are in no table."""
        known = getattr(self, "lacoustics_seen", None) or set()
        model = self.model or {}
        known |= {s["ip"] for s in model.get("switches") or []
                  if s.get("read_over") == "HTTP API" and s.get("ip")}
        known |= {ip for d in model.get("devices") or []
                  if d.get("lacoustics") or d.get("lacoustics_unread")
                  for ip in d.get("ips") or []}
        self.lacoustics_seen = known
        return sorted(known)

    def _heard_lacoustics(self, raw, heard, addresses, read=None):
        """An L-Acoustics switch heard over LLDP (an LS10: no SNMP): read over its HTTP API.
        True if read. `read`: for tests."""
        from . import lacoustics
        text = " ".join(str(heard.get(k) or "") for k in ("platform", "descr", "name"))
        if not str(heard.get("chassis_mac") or "").lower().startswith(lacoustics.OUI) and \
                "l-acoustics" not in text.lower() and "ls10" not in text.lower():
            return False
        read = read or (lambda ip: topology.read_lacoustics_switch(
            ip, getattr(self.args, "logins", None) or [], self.say,
            self._standard("lacoustics")))
        for ip in addresses:
            try:
                switch = read(ip)
            except lacoustics.LAcousticsError as err:
                self.say("  Switch %s: HTTP API: %s" % (ip, err))
                if err.status in (401, 403):
                    raw.setdefault("switch_errors", {})[ip] = "HTTP API: %s" % err
                    return True
                continue
            if switch is not None:
                raw["switches"].append(switch)
                raw.get("switch_errors", {}).pop(ip, None)
                return True
        return False

    def read_heard(self, heard, probe=None, read=None):
        """Read the switches this computer heard over LLDP / CDP as managed switches (SNMP), with
        the configured community or SNMPv3 user; one that does not answer is listed in Errors,
        with what was tried. `probe`, `read`: for tests."""
        probe = probe or (lambda ip, tries: snmp.probe(ip, tries, timeout=1.0))
        read = read or (lambda ip, credential: snmp.read_switch(
            snmp.SnmpClient(ip, credential), lambda *_: None))
        raw = self.raw
        known = {s.get("ip") for s in raw.get("switches", [])}
        changed = []
        for n in heard.values():
            # Each management address it announced (one per VLAN), the real one first.
            addresses = list(dict.fromkeys([a for a in [n.get("address")] +
                                            list(n.get("addresses") or []) if a]))
            if not addresses or known & set(addresses) or addresses[0] in self.heard_tried:
                continue
            self.heard_tried.add(addresses[0])
            answer = tries = None
            for ip in addresses:
                tries = logins.snmp_candidates(
                    getattr(self.args, "logins", None) or [], ip,
                    getattr(self.args, "read_community", None) or "public",
                    getattr(self.args, "snmp_v3", None) or {})
                answer = probe(ip, tries)
                if answer:
                    break
            ip = ip if answer else addresses[0]
            if not answer and self._heard_lacoustics(raw, n, addresses):
                changed.append(n.get("name") or addresses[0])
                continue
            if not answer and self._heard_cli(raw, addresses):
                changed.append(n.get("name") or addresses[0])
                continue
            if not answer:
                raw.setdefault("switch_errors", {})[ip] = (
                    "no answer at %s (tried %s). Turn on SNMP on the switch, or set its "
                    "community or SNMPv3 user in Settings → Switches%s" % (
                        " or ".join(addresses), ", ".join(
                            str(t) if isinstance(t, usm.User) else "community %s" % t
                            for t in tries), ". Command line: " + "; ".join(self.cli_errors)
                        if getattr(self, "cli_errors", None) else ""))
                self.cli_errors = []
                changed.append(n.get("name") or ip)
                continue
            try:
                switch = read(ip, answer[0])
            except (snmp.SnmpError, OSError) as err:
                raw.setdefault("switch_errors", {})[ip] = str(err)
                changed.append(n.get("name") or ip)
                continue
            switch.update(logins.stored(answer[0]))
            raw["switches"].append(switch)
            self.switch_reads.append((ip, answer[0]))
            changed.append(switch.get("name") or ip)
        if changed and raw is self.raw and not self.scanning:
            self._publish("Read over SNMP: %s" % ", ".join(changed))
        return changed

    def identify_gear(self, ask=None):
        """After a scan, query the devices that nothing else identified for their web page's
        title and SSH greeting (gear.py), and add the results to the map. `ask`: for tests."""
        raw, model = self.raw, self.model
        if not raw or not model or self.args.demo or self.args.load or \
                getattr(self.args, "no_find_switches", False):
            return {}
        unknown = [d["ips"][0] for d in model["devices"] if d.get("ips") and (
            (d["kind"] == "other" and not d.get("role")) or
            (d["kind"] == "network" and not d.get("model")))]
        roles = {d["ips"][0]: d for d in model["devices"] if d.get("ips")}

        def tries_for(ip):  # (a page asking for a login: the login logic's order)
            d = roles.get(ip) or {}
            kind = "router" if d.get("role") == "Router" or d.get("gateway") else \
                "switch" if d.get("role") == "Switch" else "other"
            mine = (self.args.switch_cli or {}).get("logins") if kind == "switch" else []
            return logins.candidates(getattr(self.args, "logins", None), kind, ip, None,
                                     self._standard(kind), mine)
        # Riedel devices (their MAC) are also tried as an Artist frame's controller.
        riedel = {d["ips"][0] for d in model["devices"] if d.get("ips") and any(
            (m or "").lower().startswith(gear.RIEDEL_OUI) for m in d.get("macs") or [])}
        found = (ask or (lambda ips: gear.identify_all(ips, tries_for=tries_for,
                                                       artist=riedel)))(unknown[:256])
        for ip, info in (found or {}).items():
            login = info.pop("web_login_used", None)
            if login:
                kind = "router" if (roles.get(ip) or {}).get("role") == "Router" else "other"
                logins.worked(kind, ip, login)
        if found and raw is self.raw and not self.scanning:
            raw.setdefault("web", {}).update(found)
            self._publish("Identified by web page or SSH: %d device%s" % (
                len(found), "" if len(found) == 1 else "s"))
        return found

    def _read_avb(self, entities):
        """Read these AVB entities again, each on the network interface where the scan found it."""
        cards = {i.name: i for i in topology.pick_interfaces(self.args.interface)}
        fresh = []
        for name in {e.get("interface") for e in entities}:
            card = cards.get(name)
            if card is None:
                continue
            try:
                fresh += [dict(e, interface=name) for e in avb.reread(
                    card, [e for e in entities if e.get("interface") == name],
                    bool(getattr(self.args, "link_delay", False)),
                    not getattr(self.args, "no_find_switches", False))]
            except (avb.AvbError, OSError) as err:
                self.say("Reading AVB devices again: %s" % err)
        return fresh

    def _forget_routing(self, ips=(), entity=None):
        """A device read again shows its actual routing: changes made to it from this application
        no longer need to be applied over the scan."""
        ids = {d["id"] for d in (self.model or {}).get("devices", [])
               if set(d.get("ips") or []) & set(ips) or
               (entity and (d.get("avb") or {}).get("entity_id") == entity)}
        self.routed = [a for a in self.routed if a.get("rx_id") not in ids]

    def _discovering(self):
        """While monitoring: every second, read the changed devices again (see refresh); every
        few seconds, search for devices that joined since the scan."""
        tick = 0
        while self.monitor.running:
            time.sleep(1.0)
            if self.monitor.paused:  # (the window offline: no device is read or searched for)
                continue
            tick += 1
            try:
                self.refresh(self.due(time.monotonic()))
                self.take_neighbors(self.monitor.snapshot_neighbors())
                if tick % DISCOVER_SECONDS == 0:
                    self.discover()
                if tick % AMP_SECONDS == 0 and not getattr(self, "reading_amps", False):
                    self.reading_amps = True  # (one round at a time: each read may wait)
                    threading.Thread(target=self._amps_quietly, daemon=True).start()
                if tick % COMMS_SECONDS == 0 and not getattr(self, "reading_comms", False) \
                        and self._comms_live():
                    self.reading_comms = True
                    threading.Thread(target=self._comms_quietly, daemon=True).start()
            except Exception as err:  # monitoring must never stop the scanner
                self.say("Monitoring for changes: %s" % err)

    def _amps_quietly(self):
        try:
            self.read_amps()
        except Exception as err:  # monitoring must never stop the scanner
            self.say("Reading the amplifiers' power: %s" % err)
        finally:
            self.reading_amps = False

    def read_amps(self, read=None, read_health=None, read_lacoustics=None,
                  read_sources=None):
        """Read each Powersoft amplifier's power state again (it can be changed from its front
        panel, an Armonia button or ArmoniaPlus between scans): a change is logged and the
        map published again. Returns the names of the amplifiers that changed. `read(ip, user,
        password)`, `read_health(ip, user, password)`, `read_sources(ip, outputs, user,
        password, heard)`: for tests."""
        raw = self.raw
        self._amp_reads = getattr(self, "_amp_reads", -1) + 1
        if not raw or self.scanning or self.args.demo or self.args.load:
            return []
        from . import unica
        read = read or (lambda ip, user, password: unica.read_standby(
            ip, user, password, timeout=2.0))
        names = {ip: d["name"] for d in (self.model or {}).get("devices", [])
                 for ip in d.get("ips") or []}
        ids = {ip: d["id"] for d in (self.model or {}).get("devices", [])
               for ip in d.get("ips") or []}
        changed = []
        powersoft = {} if getattr(self.args, "no_unica_state", False) else \
            (raw.get("unica") or {})
        for ip, info in list(powersoft.items()):
            if info.get("standby") is None and not unica.retry_state(info):
                continue  # never read (locked by DDM, not found): not asked
            user, password = logins.credentials(
                getattr(self.args, "logins", None), "powersoft", ip,
                self.args.unica_user, self.args.unica_password)
            try:
                standby = read(ip, user, password)
            except Exception as err:  # (busy, or its API stopped answering)
                if self._api_missed(ip, info, unica.read_error(err)):
                    changed.append(names.get(ip, ip))
                    with self.monitor.lock:
                        self.monitor.tracker._add(
                            "error", names.get(ip, ip), "Powersoft API not answering (%s)%s"
                            % (info["state_error"], unica.last_temp(info.get("health"))),
                            device=ids.get(ip))
                continue
            if self._api_missed(ip, info, None):  # (answering again)
                changed.append(names.get(ip, ip))
                with self.monitor.lock:
                    self.monitor.tracker._add("info", names.get(ip, ip),
                                              "Powersoft API answering again",
                                              device=ids.get(ip))
            if standby != info.get("standby"):
                first = info.get("standby") is None  # (its API missed the scan's read)
                info["standby"] = standby
                name = names.get(ip, ip)
                changed.append(name)
                if first:  # (its health read from now on too, as after a scan)
                    info.setdefault("health", None)
                else:
                    with self.monitor.lock:
                        self.monitor.tracker._add("info", name,
                                                  "In standby" if standby else "On",
                                                  device=ids.get(ip))
            # Its health every HEALTH_EVERY reads (about 30 s): each problem that starts or
            # clears is logged.
            now = ip in getattr(self, "health_now", ())  # (asked for: Errors → Clear)
            # (an amplifier whose health the scan could not read is tried again: one timeout
            # during the scan must not hide its faults from Errors until the next scan)
            if ("health" in info or "health_error" in info) and \
                    (now or self._amp_reads % HEALTH_EVERY == 0):
                try:
                    health = (read_health or unica.read_health)(ip, user, password)
                except Exception:  # (busy: read again next time)
                    continue
                if info.pop("health_error", None) is not None:
                    info.setdefault("health", None)
                    changed.append(names.get(ip, ip))
                if now:
                    self.health_now.discard(ip)
                info["health_read"] = time.time()  # (an issue cleared before it comes back)
                name = names.get(ip, ip)
                if now:  # (published again: a cleared issue shown if still reported)
                    changed.append(name)
                channels = unica.model_outputs(info.get("model"))
                notes = unica.changes(name, info.get("health"), health,
                                      lambda n, h: unica.problems(n, h, channels, logged=True))
                if health != info.get("health"):
                    info["health"] = health
                    if notes:
                        changed.append(name)
                line = self.temps.note(ids.get(ip), name, temphistory.powersoft(health))
                with self.monitor.lock:
                    for severity, text in notes + ([("info", line)] if line else []):
                        self.monitor.tracker._add(severity, name, text, device=ids.get(ip))
                # The source each input is on: an input that goes to a backup (or back).
                if "sources" in info:
                    try:
                        # (the source slots heard since the first read: a drop from one is
                        # a backup)
                        self.unica_heard = getattr(self, "unica_heard", {})
                        heard = self.unica_heard.setdefault(ip, {})
                        sources = (read_sources or unica.read_sources)(
                            ip, unica.model_outputs(info.get("model")) or 8, user, password,
                            heard=heard)
                    except Exception:  # (busy: read again next time)
                        continue
                    notes = unica.changes(name, info.get("sources"), sources,
                                          unica.source_problems)
                    if sources != info.get("sources"):
                        info["sources"] = sources
                        if notes:
                            changed.append(name)
                    with self.monitor.lock:
                        for severity, text in notes:
                            self.monitor.tracker._add(severity, name, text,
                                                      device=ids.get(ip))
        changed += self.read_lacoustics_amps(names, ids, read_lacoustics)
        changed += self.read_receivers(names, ids)
        changed = list(dict.fromkeys(changed))  # (each once)
        if changed and not self.scanning:
            self._publish("Updated: %s" % ", ".join(changed))
        return changed

    API_MISSES = 2  # (reads in a row an amplifier's API does not answer: then reported)

    def _api_missed(self, ip, info, error):
        """An amplifier's API read: `error` (why it failed) or None (it answered). True when
        that changes what is reported: not answering API_MISSES times in a row (its
        "state_error", an error in Errors), or answering again after that."""
        misses = self.__dict__.setdefault("api_misses", {})
        if error is None:
            misses.pop(ip, None)
            if info.get("state_error") and "409" not in info["state_error"]:
                del info["state_error"]
                return True
            return False
        misses[ip] = misses.get(ip, 0) + 1
        if misses[ip] >= self.API_MISSES and not info.get("state_error"):
            info["state_error"] = error
            return True
        return False

    def read_lacoustics_amps(self, names, ids, read=None):
        """Each L-Acoustics amplifier's reading again, every HEALTH_EVERY reads (about 30 s):
        each problem that starts or clears, standby, a preset loaded and an output muted are
        logged. Returns the names that changed. `read(ip)`: for tests."""
        from . import lacoustics
        raw = self.raw
        if self._amp_reads % HEALTH_EVERY:
            return []
        read = read or (lambda ip: topology.read_lacoustics_device(
            ip, getattr(self.args, "logins", None) or [], lambda *_: None,
            self._standard("lacoustics"), timeout=2.0)[1])
        changed = []
        for ip, old in list((raw.get("lacoustics") or {}).items()):
            try:
                new = read(ip)
            except Exception:  # offline or busy: the presence check reports it
                continue
            if not new:
                continue
            name = names.get(ip, ip)
            notes = lacoustics.amp_changes(name, old, new)
            if temphistory._number(new.get("temperature")):
                line = self.temps.note(ids.get(ip), name,
                                       {"Amplifier": float(new["temperature"])})
                notes = list(notes) + ([("info", line)] if line else [])
            if new != old:
                raw["lacoustics"][ip] = new
                if notes:
                    changed.append(name)
            with self.monitor.lock:
                for severity, text in notes:
                    self.monitor.tracker._add(severity, name, text, device=ids.get(ip))
        return changed

    def read_receivers(self, names, ids, read=None):
        """#68: each wireless receiver's channels again, every HEALTH_EVERY reads: a battery
        that runs low, a transmitter lost, clipping, as each starts or clears. Returns the
        names that changed. `read(ip, system)`: for tests."""
        from . import wireless
        raw = self.raw
        if self._amp_reads % HEALTH_EVERY or not raw.get("wireless"):
            return []
        read = read or (lambda ip, system: wireless.read(ip, system))
        changed = []
        for ip, old in list(raw["wireless"].items()):
            try:
                new = read(ip, old.get("system") or "shure")
            except Exception:  # offline or busy: the presence check reports it
                continue
            wireless.HISTORY.add(ip, new)  # (the Timeline, between scans)
            name = names.get(ip, ip)
            before = {t for _, t in wireless.problems(name, old)}
            now = wireless.problems(name, new)
            notes = [(sev, t) for sev, t in now if t not in before]
            still = {t for _, t in now}
            notes += [("info", t.replace(name + " ", name + " cleared: ", 1))
                      for _, t in wireless.problems(name, old) if t not in still]
            if new != old:
                raw["wireless"][ip] = new
                if notes:
                    changed.append(name)
            with self.monitor.lock:
                for severity, text in notes:
                    self.monitor.tracker._add(severity, name, text, device=ids.get(ip))
        return changed

    def _comms_live(self):
        """Whether any intercom system is read between scans (a thread is started only then)."""
        raw = self.raw or {}
        return not (self.args.demo or self.args.load or getattr(self.args, "no_comms", False)) \
            and any(comms.live(r) for r in (raw.get("comms") or {}).values())

    def _comms_quietly(self):
        try:
            self.reread_comms()
        except Exception as err:  # monitoring must never stop the scanner
            self.say("Reading the intercom systems: %s" % err)
        finally:
            self.reading_comms = False

    def _standard(self, kind):
        """The standard logins for a kind of device, when it is ticked for them."""
        return logins.standard_for(kind, getattr(self.args, "standard_logins", None),
                                   getattr(self.args, "standard_for", None))

    def _ccm_login(self):
        """The CCM login for stations without their own: (user, password), or None."""
        user = getattr(self.args, "ccm_user", "") or ""
        return (user, getattr(self.args, "ccm_password", "") or "") if user else None

    def check_paths(self, check=None):
        """After a scan: the path checks (pathcheck.py: MTU, full-size packets, routing),
        added to the map. `check(model, cards)`: for tests."""
        from . import pathcheck
        raw, model = self.raw, self.model
        if not raw or not model or self.args.demo or self.args.load:
            return {}
        found = (check or pathcheck.check)(model, raw.get("interfaces") or [])
        if raw is not self.raw or self.scanning:
            return found  # a new scan started meanwhile: it checks again
        raw["path_check"] = found
        if any(found.values()):
            self._publish("Path checks: %d problems" % sum(len(v) for v in found.values()))
        return found

    def read_comms(self, read=None, sap=None):
        """After a scan: read the intercom systems on the map (comms.py) and publish the map
        again with their readings; with a Bolero antenna on the map, listen for its AES67
        streams (SAP, every 30 s) in the background. Returns the readings. `read(ip, system)`,
        `sap()`: for tests."""
        raw, model = self.raw, self.model
        if not raw or not model or self.args.demo or self.args.load or \
                getattr(self.args, "no_comms", False):
            return {}
        servers = comms.rrcs_servers(getattr(self.args, "rrcs", ""))
        found = comms.read_all(model, raw, servers, getattr(self.args, "greengo_port", 8000),
                               read=read, logins=getattr(self.args, "logins", None),
                               ccm_login=self._ccm_login(),
                               standard=self._standard("ccm"))
        if raw is not self.raw or self.scanning:
            return found  # a new scan started meanwhile: its own reading follows
        raw["comms"] = found
        if found:
            self._publish("Read intercom systems: %d" % len(found))
        if any(s == "bolero" for _, s, _ in comms.candidates(self.model, raw)):
            if sap is not None:
                raw["sap"] = sap()
            else:
                threading.Thread(target=self._listen_sap, args=(raw,), daemon=True).start()
        return found

    def _listen_sap(self, raw):
        """Bolero's AES67 streams, heard over SAP for half a minute, added to the map."""
        try:
            card = (topology.pick_interfaces(self.args.interface) or [None])[0]
            streams = comms.listen_sap(interface_ip=getattr(card, "ip", None))
        except OSError as err:
            self.say("Listening for AES67 streams (SAP): %s" % err)
            return
        if raw is self.raw and not self.scanning:
            raw["sap"] = streams
            heard = sum(len(v) for v in streams.values())
            self._publish("AES67 streams heard (SAP): %d" % heard)

    def reread_comms(self, read=None):
        """Between scans: read the intercom systems with a live state again (beltpacks,
        transceivers, gateways): each change is logged, and the map published again. Returns
        the names of the devices that changed. `read(ip, system)`: for tests."""
        raw = self.raw
        if not raw or self.scanning or self.args.demo or self.args.load or \
                getattr(self.args, "no_comms", False):
            return []
        read = read or (lambda ip, system: comms.read_one(
            ip, system, raw, getattr(self.args, "greengo_port", 8000), timeout=2.0,
            logins=getattr(self.args, "logins", None), ccm_login=self._ccm_login(),
            standard=self._standard("ccm")))
        names = {ip: d["name"] for d in (self.model or {}).get("devices", [])
                 for ip in d.get("ips") or []}
        ids = {ip: d["id"] for d in (self.model or {}).get("devices", [])
               for ip in d.get("ips") or []}
        changed = []
        for ip, old in list((raw.get("comms") or {}).items()):
            if not comms.live(old):
                continue
            new = read(ip, old["system"])
            if new.get("error"):
                continue  # offline or busy: the presence check reports a device that left
            name = names.get(ip.partition(":")[0], ip)
            device = ids.get(ip.partition(":")[0])
            if old["system"] == "artist":  # (the agent's computer: the reading is Artist's)
                name = "Artist"
                device = next((e["device"] for e in (self.model or {}).get("comms") or []
                               if e["ip"] == ip and e["system"] == "artist"), None)
            notes = comms.changes(name, old, new)
            if _comms_view(old) != _comms_view(new):
                raw["comms"][ip] = new
                changed.append(name)
            with self.monitor.lock:
                for severity, text in notes:
                    self.monitor.tracker._add(severity, name, text, device=device)
        if changed and raw is self.raw and not self.scanning:
            self._publish("Updated: %s" % ", ".join(changed))
        return changed

    def _quietly(self, call, *args):
        """Run a background call (an identify, or turning it off), logging any error instead of
        raising it."""
        try:
            call(*args)
        except Exception as err:  # a background identify must not stop the server
            self.say("Identify: %s" % err)

    def _partial(self, raw):
        """The map so far, while a scan runs: each device shown as soon as it is found. On a
        rescan, the last scan's results with this scan's so far on top: the map changes only
        where something changed (devices gone are removed when the scan ends). Marked
        "partial": the Log compares only finished maps."""
        if getattr(self, "raw", None):
            raw = overlay(self.raw, raw)
        try:
            model = topology.build(copy.deepcopy(dict(raw, dante_status=(
                self.monitor.status_snapshot()))))
        except Exception as err:  # (a map not yet complete: shown at the end instead)
            self.say("  (map so far not shown: %s)" % err)
            return
        model["partial"] = True
        keep_name_case(model, self.model)
        self.model = model

    def scan(self):
        """Scan the network (or load the demo or a saved map) and build the map. Does nothing if a
        scan is already running; afterwards, monitors the network between scans."""
        # Requests arrive on many threads: the lock makes "is a scan running? if not, start
        # one" a single step, so that two rescans cannot both start.
        with self.lock:
            if self.scanning:
                return
            self.scanning = True
        try:
            if self.args.demo:
                raw = demo.raw_for(self.args.demo)
            elif self.args.load:
                with open(self.args.load) as f:
                    loaded = json.load(f)
                self.model = loaded if "devices" in loaded and "issues" in loaded else \
                    topology.build(loaded)
                return
            else:
                raw = topology.scan(
                    interface_ip=self.args.interface, switches=self.args.switch,
                    duration=self.args.duration, unica_user=self.args.unica_user,
                    unica_password=self.args.unica_password,
                    read_unica_state=not self.args.no_unica_state,
                    find_avb=not self.args.no_avb, sweep=not self.args.no_sweep, log=self.say,
                    secondary=getattr(self.args, "secondary", None),
                    cable_test=getattr(self.args, "cable_test", "off"),
                    write_community=getattr(self.args, "write_community", None) or "private",
                    device_logins=getattr(self.args, "logins", None) or [],
                    find_switches=not getattr(self.args, "no_find_switches", False),
                    read_community=getattr(self.args, "read_community", None) or "public",
                    link_delay=bool(getattr(self.args, "link_delay", False)),
                    snmp_v3=getattr(self.args, "snmp_v3", None) or {},
                    prune=bool(getattr(self.args, "prune_missing", False)),
                    switch_cli=getattr(self.args, "switch_cli", None),
                    progress=self._partial, powersoft_standard=self._standard("powersoft"),
                    lacoustics_known=self._lacoustics_known(),
                    directout_hosts=getattr(self.args, "directout", "") or "")
            if getattr(self.args, "no_comms", False):  # (a demo's intercom readings too)
                raw.pop("comms", None)
                raw.pop("sap", None)
            elif self.raw and not self.args.demo:
                # The last intercom readings (station names, address roles) and AES67 streams,
                # until read_comms reads them again: the names do not change on each scan.
                for key in ("comms", "sap"):
                    if self.raw.get(key) and not raw.get(key):
                        raw[key] = self.raw[key]
            self.switch_reads = [(s["ip"], self._switch_credential(s))
                                 for s in raw.get("switches", [])
                                 if s.get("ip") and s.get("read_by") != "cli"]
            # The switches this computer last heard over LLDP: kept (they announce every 30 s)
            # and read again below, as on the first scan.
            if self.raw and self.raw.get("neighbors") and not raw.get("neighbors") and \
                    not self.args.demo:
                raw["neighbors"] = self.raw["neighbors"]
            self.raw, self.tried, self.routed = raw, set(), []
            self.heard_tried = set()  # switches heard over LLDP and tried over SNMP
            self.refreshed, self.round_from = {}, {}
            raw["dante_status"] = self.monitor.status_snapshot()
            model = topology.build(raw)
            keep_name_case(model, self.model)
            self.model = model
            self.say("Map ready: %d devices, %d switches, %d flows, %d issues" % (
                len(self.model["devices"]), len(self.model["switches"]),
                len(self.model["flows"]), len(self.model["issues"])))
            self._watch()
            if not self.args.demo:  # the slow part of naming equipment, after the map is shown
                threading.Thread(target=self._quietly, args=(self.identify_gear,),
                                 daemon=True).start()
                threading.Thread(target=self._quietly, args=(self.read_comms,),
                                 daemon=True).start()
                threading.Thread(target=self._quietly, args=(self.check_paths,),
                                 daemon=True).start()
                if raw.get("neighbors") and not getattr(self.args, "no_find_switches", False):
                    threading.Thread(target=self._quietly, args=(self._reread_heard, raw),
                                     daemon=True).start()
        finally:
            self.scanning = False


def keep_name_case(model, previous):
    """A device named in lower case where the last map had the same name with capitals keeps
    the capitals (an mDNS cache can answer in lower case): its name does not change from one
    scan to the next."""
    if not previous:
        return
    cased = {d["name"].lower(): d["name"] for d in previous.get("devices") or []
             if d.get("name") and not d["name"].islower()}
    for d in model.get("devices") or []:
        name = d.get("name") or ""
        if name.islower() and name in cased:
            d["name"] = cased[name]
            if (d.get("host") or "").islower() and d["host"].startswith(name):
                d["host"] = cased[name] + d["host"][len(name):]


def overlay(base, new):
    """Scan results `new` (so far) laid over the last scan's `base`: each table merged key by
    key, switches by address, an empty list from `new` not taking the place of a full one."""
    merged = dict(base)
    for key, value in new.items():
        old = base.get(key)
        if isinstance(value, dict) and isinstance(old, dict):
            merged[key] = dict(old, **value)
        elif key == "switches" and isinstance(old, list):
            by_ip = {s.get("ip"): s for s in old}
            by_ip.update({s.get("ip"): s for s in value or []})
            merged[key] = list(by_ip.values())
        elif isinstance(value, list) and not value and old:
            continue
        else:
            merged[key] = value
    return merged


def _status_view(status):
    """Dante devices' status reports as the map uses them: without their traffic rates (bits
    a second, new in every heartbeat), which would rebuild the map with each refresh."""
    def ports(values):
        """The values with each port's traffic rates left out."""
        if not isinstance(values, dict) or "ports" not in values:
            return values
        return dict(values, ports=[  # (the clock report's ports are state names)
            {k: v for k, v in port.items() if k not in ("tx_bps", "rx_bps")}
            if isinstance(port, dict) else port for port in values.get("ports") or []])
    return {ip: {kind: ports(values) for kind, values in kinds.items()}
            for ip, kinds in status.items()}


def _dante_view(info):
    """The relevant parts of a Dante device read over ARC, to detect changes: its name,
    channel counts and receive channels (with their subscriptions)."""
    return (info.get("arc_name"), info.get("tx_count"), info.get("rx_count"),
            json.dumps(info.get("rx_channels"), sort_keys=True, default=str))


def _switch_view(switch):
    """The relevant parts of a switch read, to detect changes: which MAC is on which port,
    each port's speed and link, and its LLDP neighbors (not its counters)."""
    ports = {p: (d.get("speed"), d.get("up")) for p, d in (switch.get("ports") or {}).items()}
    return json.dumps([switch.get("fdb"), ports, switch.get("lldp")], sort_keys=True,
                      default=str)


def _comms_view(result):
    """The relevant parts of an intercom reading, to detect changes: everything but the
    station's uptime."""
    return json.dumps({k: v for k, v in result.items() if k != "uptime"}, sort_keys=True,
                      default=str)


def _avb_view(entity):
    """The relevant parts of an AVB entity read, to detect changes (not its counters)."""
    return json.dumps({k: v for k, v in entity.items() if k not in (
        "counters", "errors", "notifies", "available_index", "valid_time")},
        sort_keys=True, default=str)


class Server(ThreadingHTTPServer):
    """The helper's web server: one thread per request, so a long scan never blocks the window."""
    # On Windows, SO_REUSEADDR lets a second program take a port that is in use.
    allow_reuse_address = sys.platform != "win32"
    daemon_threads = True


def make_handler(state, token=None):
    """Build the request handler for the helper's private web API, bound to this scanner state.
    Every request must carry `token` in its X-Token header (when there is one)."""
    # The helper's API, all JSON, all requiring the X-Token key:
    #   GET  /api/topology?since=N  the map, whether scanning, the log, events after N, rates
    #   POST /api/rescan    {"options": {...}}  start a scan (with new settings)
    #   POST /api/route     {"rx", "rx_channel", "tx", "tx_channel", "on"}  route a channel
    #   POST /api/identify  {"device": id}  flash a device's lights
    #   POST /api/quit      stop the helper
    class Handler(BaseHTTPRequestHandler):
        """Answers the application window's requests (see the API notes in make_handler)."""
        def log_message(self, *_):
            """Log nothing: the window makes a request every second, which would flood the
            console."""
            pass

        def _send(self, code, body, kind):
            """Send a complete reply that the window must never cache."""
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, value, code=200):
            """Send a value as a JSON reply."""
            self._send(code, json.dumps(value).encode(), "application/json")

        def _allowed(self):
            """Check that the request carries the correct key, and refuse it (403) if not. Returns
            whether the request is allowed."""
            if token and self.headers.get("X-Token") != token:
                self._drain()
                self._send(403, b"wrong key", "text/plain")
                return False
            return True

        def _drain(self):
            """Read a refused request's body first: closing with it unread resets the
            connection on Windows, and the client sees no answer."""
            try:
                self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 65536))
            except (ValueError, OSError):
                pass

        def _body(self):
            """The request's JSON body as a dict (at most 64 KB read; empty means {})."""
            length = int(self.headers.get("Content-Length") or 0)
            return json.loads(self.rfile.read(min(length, 65536)) or b"{}")

        def do_GET(self):
            """GET /api/topology: the map, scan state, log, events since `?since=` and traffic
            rates; GET /api/temps?id=: a device's temperatures over time."""
            if not self._allowed():
                return
            state.last_seen = time.monotonic()
            if self.path.split("?", 1)[0] == "/api/topology":
                query = urllib.parse.parse_qs(self.path.partition("?")[2])
                try:
                    since = int((query.get("since") or ["0"])[0])
                except ValueError:
                    since = 0
                self._json({"app": APP_ID, "scanning": state.scanning, "model": state.model,
                            "log": state.log[-200:], "events": state.monitor.events(since),
                            "rates": state.rates()})
            elif self.path.split("?", 1)[0] == "/api/temps":  # (a device's temperatures)
                query = urllib.parse.parse_qs(self.path.partition("?")[2])
                self._json(state.temps.get((query.get("id") or [""])[0]))
            else:
                self._send(404, b"not found", "text/plain")

        def do_POST(self):
            """POST /api/rescan, /api/quit, /api/route, /api/reread and /api/identify, each with
            a JSON body."""
            if not self._allowed():
                return
            state.last_seen = time.monotonic()
            # JSON only: a web page cannot make a browser send such a request here unprompted.
            if not (self.headers.get("Content-Type") or "").startswith("application/json"):
                self._drain()
                self._send(415, b"JSON only", "text/plain")
                return
            try:
                request = self._body()
            except ValueError:
                self._send(400, b"bad JSON", "text/plain")
                return
            if self.path == "/api/rescan":
                if isinstance(request.get("options"), dict):
                    state.apply(request["options"])
                threading.Thread(target=state.scan, daemon=True).start()
                self._json({"started": True}, 202)
            elif self.path == "/api/pause":
                state.monitor.paused = bool(request.get("paused"))
                self._json({"ok": True})
            elif self.path == "/api/quit":
                self._json({"ok": True})
                state.quit()
            elif self.path == "/api/route":
                try:
                    self._json({"ok": True, "message": state.route(request)})
                except (ValueError, avb.AvbError, arc.ArcError, OSError) as err:
                    self._json({"ok": False, "message": str(err)}, 400)
            elif self.path == "/api/reread":
                try:
                    self._json({"ok": True, "changed": state.reread(str(request.get("device")))})
                except (ValueError, avb.AvbError, arc.ArcError, OSError) as err:
                    self._json({"ok": False, "message": str(err)}, 400)
            elif self.path == "/api/identify":
                try:
                    self._json({"ok": True, "message": state.identify(str(request.get("device")))})
                except (ValueError, avb.AvbError, OSError) as err:
                    self._json({"ok": False, "message": str(err)}, 400)
            else:
                self._send(404, b"not found", "text/plain")

    return Handler


def options_from(args):
    """The application's scan settings from the command line (see engine.DEFAULTS)."""
    return {"interface": args.interface or "", "secondary": args.secondary or "",
            "cable_test": args.cable_test, "write_community": args.write_community,
            "link_delay": args.link_delay, "reread_audio": args.reread_audio,
            "switches": list(args.switch),
            "duration": args.duration, "unica_user": args.unica_user,
            "unica_password": args.unica_password, "unica_state": not args.no_unica_state,
            "avb": not args.no_avb, "sweep": not args.no_sweep, "demo": args.demo,
            "load": args.load, "find_switches": not args.no_find_switches,
            "read_community": args.read_community, "snmp_v3": _snmp_v3(args),
            "switch_cli": not args.no_switch_cli, "switch_telnet": args.telnet,
            "switch_login": _switch_login(args), "comms": not args.no_comms,
            "rrcs_servers": args.rrcs, "greengo_port": args.greengo_port,
            "directout_hosts": args.directout}


def _switch_login(args):
    """The switch login from the command line; the password comes from the environment
    (NM_SWITCH_PASSWORD), not the command line."""
    if not getattr(args, "switch_user", None):
        return {}
    return {"user": args.switch_user, "password": os.environ.get("NM_SWITCH_PASSWORD", "")}


def _snmp_v3(args):
    """The default SNMPv3 user from the command line; the passwords come from the environment
    (NM_SNMP_AUTH_PASSWORD, NM_SNMP_PRIV_PASSWORD), not the command line."""
    if not getattr(args, "snmp_user", None):
        return {}
    return {"user": args.snmp_user, "auth": args.snmp_auth, "priv": args.snmp_priv,
            "auth_password": os.environ.get("NM_SNMP_AUTH_PASSWORD", ""),
            "priv_password": os.environ.get("NM_SNMP_PRIV_PASSWORD", "")}


# What the application needs, each with what uses it (requirements.txt installs them; the
# downloadable applications contain them).
DEPENDENCIES = (
    ("PySide6.QtWidgets", "the window (Qt)"),
    ("paramiko", "reading switches over SSH"),
    ("cryptography.hazmat.primitives.ciphers.aead", "locked company profiles (AES-GCM)"),
    ("cryptography.hazmat.primitives.kdf.pbkdf2", "locked company profiles (key derivation)"),
    ("cryptography.hazmat.decrepit.ciphers.algorithms", "SNMPv3 with DES privacy"),
    ("cryptography.hazmat.primitives.ciphers.algorithms", "SNMPv3 with AES privacy"),
)


def check_deps(target="-"):
    """Import every package the application needs and report each (to `target`, a file, or
    the console with "-"). Returns 0 if all load, 1 if one does not."""
    import importlib
    lines, missing = [], 0
    for module, use in DEPENDENCIES:
        try:
            importlib.import_module(module)
            lines.append("ok       %s (%s)" % (module, use))
        except Exception as err:  # ImportError, or a library inside it that does not load
            missing += 1
            lines.append("MISSING  %s (%s): %s" % (module, use, err))
    text = "\n".join(lines) + "\n"
    if target == "-":
        out(text.rstrip())
    else:
        with open(target, "w", encoding="utf-8") as f:
            f.write(text)
    return 1 if missing else 0


def main(argv=None):
    """Read the command line, then scan to JSON, run the helper, or open the application.
    Returns the exit code."""
    parser = argparse.ArgumentParser(prog="dante_mapper", description="Network Mapper")
    parser.add_argument("--interface", help="IPv4 address or name of the network interface "
                        "to scan (default: every interface)")
    parser.add_argument("--secondary", help="the network interface (name or IPv4 address) on the "
                        "secondary (redundant) network, if it is not detected automatically")
    parser.add_argument("--cable-test", choices=("off", "unused", "all"), default="off",
                        help="measure cable lengths with the switches' cable tester: on ports "
                        "with no link (unused), or on every port, interrupting each link for "
                        "about 2 s (all)")
    parser.add_argument("--write-community", default="private",
                        help="the switches' SNMP write community, for --cable-test")
    parser.add_argument("--switch", action="append", default=[],
                        help="managed switch to read over SNMP: IP or IP@community; "
                        "repeat for each switch")
    parser.add_argument("--no-find-switches", action="store_true",
                        help="read only the switches given with --switch, instead of asking "
                        "every address found whether it is a switch")
    parser.add_argument("--read-community", default="public",
                        help="the SNMP read community used to find switches (in addition to "
                        "public)")
    parser.add_argument("--snmp-user", help="SNMPv3 user for the switches (passwords: "
                        "NM_SNMP_AUTH_PASSWORD and NM_SNMP_PRIV_PASSWORD)")
    parser.add_argument("--snmp-auth", choices=sorted(usm.AUTH), default="SHA",
                        help="SNMPv3 authentication protocol (default SHA)")
    parser.add_argument("--snmp-priv", choices=usm.PRIV, default="AES-128",
                        help="SNMPv3 privacy protocol (default AES-128)")
    parser.add_argument("--no-switch-cli", action="store_true",
                        help="do not read a switch that does not answer SNMP over SSH")
    parser.add_argument("--telnet", action="store_true",
                        help="also try Telnet for such a switch (the password is sent "
                        "unencrypted)")
    parser.add_argument("--switch-user", help="switch login for SSH / Telnet (password: "
                        "NM_SWITCH_PASSWORD); the factory login admin is tried after it")
    parser.add_argument("--duration", type=float, default=4.0,
                        help="seconds to listen for devices and clocks (default 4)")
    parser.add_argument("--unica-user", default="powersoft")
    parser.add_argument("--unica-password", default="powersoft")
    parser.add_argument("--no-unica-state", action="store_true",
                        help="do not ask Unica amplifiers whether they are in standby")
    parser.add_argument("--link-delay", action="store_true",
                        help="ask Milan devices for their measured link delay, to estimate "
                        "cable lengths (a Beta feature in the application)")
    parser.add_argument("--reread-audio", action="store_true",
                        help="read every Dante and AVB device again every %d s, in case a change "
                        "notification was missed" % AUDIO_SECONDS)
    parser.add_argument("--no-comms", action="store_true",
                        help="do not read intercom systems (Clear-Com CCM, Riedel, AES70, "
                        "Green-GO)")
    parser.add_argument("--rrcs", default="", metavar="HOST[:PORT],...",
                        help="Riedel Artist: the RRCS gateways to read (default port %d)"
                        % 8193)
    parser.add_argument("--directout", default="", metavar="HOST,...",
                        help="DirectOut PRODIGY / MAVEN: control addresses to read, besides "
                        "the ones found by name")
    parser.add_argument("--greengo-port", type=int, default=8000,
                        help="Green-GO: the port of the OSC remote script (default 8000)")
    parser.add_argument("--no-avb", action="store_true",
                        help="do not search for Milan / AVB devices")
    parser.add_argument("--no-sweep", action="store_true",
                        help="do not probe every address on the subnet for other devices")
    parser.add_argument("--json", metavar="FILE", help="scan once, write the map as JSON, and exit")
    parser.add_argument("--load", metavar="FILE", help="open a map saved as JSON")
    parser.add_argument("--demo", nargs="?", const="show", metavar="pa|laptop|FILE",
                        help="open a simulated network: the show network; \"pa\", a full PA "
                        "system; \"laptop\", a laptop on two cards; or a PA system described "
                        "in a JSON file")
    # The macOS application's root scanner (see the module docstring).
    parser.add_argument("--helper", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--port", type=int, default=0, help=argparse.SUPPRESS)
    parser.add_argument("--idle-quit", type=float, help=argparse.SUPPRESS)
    # Used by the application's build check: draw the window, save an image of it, and quit.
    parser.add_argument("--selftest", metavar="PNG", help=argparse.SUPPRESS)
    # Used by the release build: open the window, then close automatically after this many
    # seconds (a check that a built application starts).
    parser.add_argument("--quit-after", type=float, metavar="SECONDS", help=argparse.SUPPRESS)
    parser.add_argument("files", nargs="*", metavar="PROFILE",
                        help="company profiles (.nmprofile) to import when the window opens "
                        "(a profile double-clicked in Explorer or the file manager)")
    parser.add_argument("--check-deps", metavar="FILE", nargs="?", const="-",
                        help="check that every package the application needs loads, report it "
                        "(to FILE, else the console) and exit (1 if one is missing)")
    args = parser.parse_args(argv)
    if args.check_deps:
        return check_deps(args.check_deps)
    args.snmp_v3 = _snmp_v3(args)
    args.switch_cli = engine.switch_cli({"switch_cli": not args.no_switch_cli,
                                         "switch_telnet": args.telnet,
                                         "switch_login": _switch_login(args)})

    state = State(args)
    if args.json:
        state.scan()
        state.read_comms()
        with open(args.json, "w") as f:
            json.dump(state.model, f, indent=1)
        out("Wrote %s" % args.json)
        # Done: the monitoring threads (started with the map) are stopped and the process
        # ends here, so that none of them writes to the console while Python shuts down (a
        # fatal error: "could not acquire lock for <stdout> at interpreter shutdown").
        state.monitor.stop()
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(0)
    if args.helper:
        return run_helper(state, args)
    try:
        from .gui import window
    except ImportError as err:
        out("The application requires PySide6 (pip install PySide6-Essentials): %s\n"
            "Without it, use --json map.json to scan and save the map." % err)
        return 2
    return window.run(options_from(args), selftest=args.selftest, quit_after=args.quit_after,
                      files=opened_files(args.files))


def opened_files(paths):
    """The files the app was opened with that it opens: existing company profiles
    (.nmprofile), maps (.nmmap), offline designs (.nmdesign) and older .json files. Anything
    else is left alone (a debugger, VS Code's for one, can leave its own folder on the command
    line)."""
    return [p for p in paths or () if os.path.isfile(p) and
            p.lower().endswith((".nmprofile", ".nmmap", ".nmdesign", ".json"))]


def run_helper(state, args):
    """Run the scanner as the macOS application's helper: answer its window on 127.0.0.1 until
    told to quit (or, with --idle-quit, until the window has closed). Returns the exit code."""
    try:
        server = Server(("127.0.0.1", args.port), make_handler(state, os.environ.get("NM_TOKEN")))
    except OSError as err:
        out("The helper cannot listen on port %d: %s" % (args.port, err))
        return 1
    state.server = server
    if args.idle_quit:
        threading.Thread(target=_quit_when_idle, args=(state, args.idle_quit),
                         daemon=True).start()
    out("Scanner helper on 127.0.0.1:%d" % server.server_address[1])
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def _quit_when_idle(state, seconds):
    """Stop once the application has made no request for `seconds` (it requests every second)."""
    while True:
        time.sleep(2)
        if not state.scanning and time.monotonic() - state.last_seen > seconds:
            state.say("The application window has closed; stopping")
            state.quit()
            return
