"""Network Mapper: the command line, and the scanner helper the app talks to.

    python -m dante_mapper                       open the app (needs PySide6)
    python -m dante_mapper --demo                open the app on a made-up network
    python -m dante_mapper --load map.json       open the app on a saved map
    python -m dante_mapper --json map.json       scan once, write the map as JSON, and stop
    python -m dante_mapper --switch 10.0.0.2     also read a managed switch over SNMP (public)
    python -m dante_mapper --switch 10.0.0.2@mycommunity --switch 10.0.0.3
    python -m dante_mapper --interface en7       only scan this network card (IP or name)

Run as root / administrator to also find the clock leader (PTP uses ports 319 and 320) and
AVB / Milan devices (raw Ethernet).

--helper runs just the scanner, for the macOS app: started as root with the administrator
password, it answers the app's window over a private connection on 127.0.0.1 that needs the key
in the NM_TOKEN environment variable.
"""

import argparse
import json
import os
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import (arc, avb, demo, gear, hosts, logins, monitor, netif, routes, snmp, topology,
               unica)

IDENTIFY_SECONDS = 10
DISCOVER_SECONDS = 5  # between looks for devices that joined since the scan
# Reading devices again without a rescan (see State.refresh): each one that said it changed
# at once (but not more often than REFRESH_GAP), and every device anyway now and then, in case
# a change notice was missed: Dante and AVB devices every AUDIO_SECONDS, switches' port
# tables (a device moved to another port) every SWITCH_SECONDS.
REFRESH_GAP = 2.0
AUDIO_SECONDS = 30
SWITCH_SECONDS = 60

APP_ID = "dante-mapper"


def out(line):
    """print(), but safe in a windowed app where there may be no console."""
    try:
        print(line, flush=True)
    except (AttributeError, OSError, ValueError):
        pass


class State:
    """Everything the scanner knows between requests: the settings, the latest map, the log, and
    the monitor that keeps watching the network between scans."""
    def __init__(self, args):
        """Start with the command-line (or app) settings and no map yet."""
        self.args = args
        self.lock = threading.Lock()
        self.model = None
        self.scanning = False
        self.log = []
        self.server = None
        self.last_seen = time.monotonic()  # when the app window last asked for anything
        # Watching between scans (like Dante Controller's event log): see monitor.py.
        self.monitor = monitor.Monitor(lambda line: self.say(line))
        self.switch_reads = []  # (IP, read community) of the switches the last scan read
        # Between scans, like Dante Controller: devices that join are added to the map (see
        # discover). The last scan's raw results, what's been tried, and the routing changes
        # made since (so a map built again keeps them).
        self.raw = None
        self.tried = set()
        self.routed = []
        self.discovering = False
        self.refreshed = {}  # (kind, key) -> when it was last read again
        self.round_from = {}  # (kind, key) -> when the slow rounds started counting for it

    def say(self, line):
        """Print a line and keep it in the short log the app window shows (the last 50 lines)."""
        out(line)
        self.log = (self.log + [line])[-50:]

    def apply(self, options):
        """Take scan settings from the app (see engine.DEFAULTS)."""
        from . import engine
        self.args = engine.args_from(options)

    def quit(self):
        """Stop the helper's web server (from another thread, so this request can still answer)."""
        self.say("Quitting")
        if self.server:
            threading.Thread(target=self.server.shutdown, daemon=True).start()

    def identify(self, device_id):
        """Flash a device's lights by every way it supports. Returns what was done."""
        model = self.model or {}
        device = next((d for d in model.get("devices", []) if d["id"] == device_id), None)
        if not device:
            raise ValueError("no such device")
        if not device.get("identify"):
            raise ValueError("%s can't be flashed from here" % device["name"])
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
                user, password = logins.credentials(
                    getattr(self.args, "logins", None), "powersoft", device["ips"][0],
                    self.args.unica_user, self.args.unica_password)
                unica.blink(device["ips"][0], True, user, password)
                done.append("Unica")
                # Unica blinks until told to stop: switch it off again after a while.
                threading.Timer(IDENTIFY_SECONDS, self._quietly, (
                    unica.blink, device["ips"][0], False, user, password)).start()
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
                errors.append("AVB: interface %s is gone" % info["interface"])
        if not done:
            raise ValueError("; ".join(errors))
        self.say("Identify %s (%s)" % (device["name"], ", ".join(done)))
        return "%s is flashing (%s)%s" % (
            device["name"], ", ".join(done), "; " + "; ".join(errors) if errors else "")

    def route(self, request):
        """Connect or clear one receive channel or stream, as the routing grid asks:
        {"rx", "rx_channel", "tx", "tx_channel", "on"}. Returns what was done."""
        if not self.model:
            raise ValueError("no map yet")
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
        self.model["generated"] = time.time()  # a changed map: the window takes it again
        self.say("Routing: %s" % action["text"])
        return action["text"]

    def rates(self):
        """Each switch port's traffic now: {switch IP: {port: [in bit/s, out bit/s]}} (the
        demo's worked out from its routing)."""
        if self.args.demo and self.model:
            return monitor.demo_rates(self.model)
        return self.monitor.rates()

    def _watch(self):
        """Keep listening between scans (heartbeats, clock, AVB), with this map's names."""
        try:
            interfaces = topology.pick_interfaces(self.args.interface)
            ips = [i.ip for i in interfaces if i.name != "default"] or None
            avb_interfaces = [i for i in interfaces if i.mac] if not self.args.no_avb else []
            # (IP, read community) of every switch the scan read, listed or found: their
            # traffic, every few seconds.
            switches = list(self.switch_reads)
            self.monitor.watch(self.model, ips, avb_interfaces, switches,
                               neighbours=not getattr(self.args, "no_find_switches", False))
            if not self.discovering and not self.args.demo and not self.args.load:
                self.discovering = True
                threading.Thread(target=self._discovering, daemon=True).start()
        except Exception as err:  # watching is extra: never let it spoil a scan
            self.say("Watching: %s" % err)

    def discover(self, arp=None, heard=None, read=None):
        """Devices that joined since the scan, onto the map without scanning again: a Dante
        device heard by its heartbeat is read over Dante control (its name, channels), any
        other new address (from this computer's ARP table) is named by reverse DNS. Returns
        what joined. `arp`, `heard`, `read`: for tests (the ARP table, the heartbeat IPs, how
        to read a Dante device)."""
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
            if "arc_name" in info:  # answers Dante control: a Dante device
                raw["devices"]["heartbeat-" + ip] = {
                    "host": ip, "name": None, "ips": [ip], "services": {}, "tx_channels": [],
                    "heartbeat": True, "arc": info}
                joined.append(info["arc_name"])
        table = topology.arp_table() if arp is None else arp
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
        """Build the map again from the raw results (changed since the scan) and make it the
        map the app shows."""
        model = topology.build(self.raw)
        for action in self.routed:  # routing changed since the scan stays changed
            try:
                routes.apply(model, action)
            except Exception:  # a device that's gone: that change no longer applies
                pass
        model["generated"] = time.time()
        self.model = model
        self.monitor.tracker.know(model)
        self.say(why)

    def due(self, now):
        """What to read again now: every device that said it changed, and the slow rounds
        (every Dante and AVB device every AUDIO_SECONDS, every switch every SWITCH_SECONDS).
        A set of (kind, key): ("dante", IP), ("avb", entity id), ("switch", IP)."""
        raw = self.raw or {}
        wanted = self.monitor.tracker.take_changed()
        rounds = [("dante", ip, AUDIO_SECONDS) for d in raw.get("devices", {}).values()
                  for ip in (d.get("ips") or [])[:1]]
        rounds += [("avb", e["entity_id"], AUDIO_SECONDS)
                   for e in (raw.get("avb") or {}).get("entities", [])]
        rounds += [("switch", s["ip"], SWITCH_SECONDS) for s in raw.get("switches", [])
                   if s.get("ip")]
        for kind, key, every in rounds:
            # The rounds count from the scan (or the first look): nothing straight after it.
            since = self.refreshed.get((kind, key)) or self.round_from.setdefault((kind, key),
                                                                                  now)
            if now - since >= every:
                wanted.add((kind, key))
        return {k for k in wanted if k not in self.refreshed or
                now - self.refreshed[k] >= REFRESH_GAP}

    def refresh(self, wanted, read_dante=None, read_avb=None, read_switch=None):
        """Read these devices again ((kind, key) as due() gives them) and, if anything about
        them changed, show the map again. Returns the names of what changed. The readers are
        for tests."""
        raw = self.raw
        if not raw or not wanted or self.scanning or self.args.demo or self.args.load:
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
                        continue  # no answer: offline, which the watching reports
                    if _dante_view(info) != _dante_view(device.get("arc") or {}):
                        device["arc"] = info
                        changed.append(info["arc_name"])
                        self._forget_routing(ips=[key])
                elif kind == "avb" and key in entities:
                    avb_wanted.append(entities[key])
                elif kind == "switch":
                    old = next((s for s in raw.get("switches", []) if s.get("ip") == key), None)
                    if old is None:
                        continue
                    new = read_switch(key, old.get("community") or "public")
                    if _switch_view(new) != _switch_view(old):
                        for port, data in new.get("ports", {}).items():
                            # Keep what the scan measured that a plain read doesn't (cables).
                            for k, v in (old.get("ports", {}).get(port) or {}).items():
                                data.setdefault(k, v)
                        old.update(fdb=new.get("fdb", {}), ports=new.get("ports", {}),
                                   lldp=new.get("lldp", []))
                        changed.append(old.get("name") or key)
            except Exception as err:  # reading again is extra: the map stays as it was
                self.say("Reading %s again: %s" % (key, err))
        if avb_wanted:
            for fresh in read_avb(avb_wanted):
                old = entities.get(fresh["entity_id"])
                if old is not None and _avb_view(fresh) != _avb_view(old):
                    old.update(fresh)
                    changed.append(fresh.get("name") or fresh["entity_id"])
                    self._forget_routing(entity=fresh["entity_id"])
        if changed and not self.scanning:
            self._publish("Updated: %s" % ", ".join(changed[:8]) +
                          (" and %d more" % (len(changed) - 8) if len(changed) > 8 else ""))
        return changed

    def take_neighbours(self, heard):
        """What the switches this computer is plugged into announce (LLDP / CDP, heard by the
        monitor), onto the map when it's new or changed."""
        raw = self.raw
        if not raw or not heard or self.scanning or self.args.demo or self.args.load:
            return False
        if heard == raw.get("neighbours"):
            return False
        raw["neighbours"] = heard
        self._publish("Plugged into: %s" % ", ".join(
            "%s %s" % (n.get("name") or n.get("address") or "a switch", n.get("port") or "")
            for n in heard.values()))
        return True

    def identify_gear(self, ask=None):
        """After a scan: the devices nothing named as anything, asked for their web page's
        title and SSH greeting (gear.py), onto the map. `ask`: for tests."""
        raw, model = self.raw, self.model
        if not raw or not model or self.args.demo or self.args.load or \
                getattr(self.args, "no_find_switches", False):
            return {}
        unknown = [d["ips"][0] for d in model["devices"] if d.get("ips") and (
            (d["kind"] == "other" and not d.get("role")) or
            (d["kind"] == "network" and not d.get("model")))]
        found = (ask or gear.identify_all)(unknown[:256])
        if found and raw is self.raw and not self.scanning:
            raw.setdefault("web", {}).update(found)
            self._publish("Identified by web page or SSH: %d device%s" % (
                len(found), "" if len(found) == 1 else "s"))
        return found

    def _read_avb(self, entities):
        """Read these AVB entities again, each on the network card the scan found it on."""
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
        """A device read again shows its routing as it really is: changes made from here to
        it no longer need applying over the scan."""
        ids = {d["id"] for d in (self.model or {}).get("devices", [])
               if set(d.get("ips") or []) & set(ips) or
               (entity and (d.get("avb") or {}).get("entity_id") == entity)}
        self.routed = [a for a in self.routed if a.get("rx_id") not in ids]

    def _discovering(self):
        """While watching: every second, read again the devices that changed (see refresh);
        every few seconds, look for devices that joined since the scan."""
        tick = 0
        while self.monitor.running:
            time.sleep(1.0)
            tick += 1
            try:
                self.refresh(self.due(time.monotonic()))
                self.take_neighbours(self.monitor.snapshot_neighbours())
                if tick % DISCOVER_SECONDS == 0:
                    self.discover()
            except Exception as err:  # never let watching kill the scanner
                self.say("Watching for changes: %s" % err)

    def _quietly(self, call, *args):
        """Run a background call (an identify, or switching it off), logging any error instead of
        raising it."""
        try:
            call(*args)
        except Exception as err:  # a background identify must not kill the server
            self.say("Identify: %s" % err)

    def scan(self):
        """Scan the network (or load the demo or a saved map) and build the map. Does nothing if a
        scan is already running; afterwards keeps watching between scans."""
        # Requests arrive on many threads: the lock makes "is a scan running? if not, start
        # one" a single step, so two rescans can't both start.
        with self.lock:
            if self.scanning:
                return
            self.scanning = True
        try:
            if self.args.demo:
                raw = demo.raw()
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
                    link_delay=bool(getattr(self.args, "link_delay", False)))
            self.switch_reads = [(s["ip"], s.get("community") or "public")
                                 for s in raw.get("switches", []) if s.get("ip")]
            self.raw, self.tried, self.routed = raw, set(), []
            self.refreshed, self.round_from = {}, {}
            self.model = topology.build(raw)
            self.say("Map ready: %d devices, %d switches, %d flows, %d issues" % (
                len(self.model["devices"]), len(self.model["switches"]),
                len(self.model["flows"]), len(self.model["issues"])))
            self._watch()
            if not self.args.demo:  # the slow part of naming gear, after the map is shown
                threading.Thread(target=self._quietly, args=(self.identify_gear,),
                                 daemon=True).start()
        finally:
            self.scanning = False


def _dante_view(info):
    """What matters of a Dante device read over ARC, to see whether it changed: its name,
    channel counts and receive channels (with their subscriptions)."""
    return (info.get("arc_name"), info.get("tx_count"), info.get("rx_count"),
            json.dumps(info.get("rx_channels"), sort_keys=True, default=str))


def _switch_view(switch):
    """What matters of a switch read, to see whether it changed: which MAC is on which port,
    each port's speed and link, and its LLDP neighbours (not its counters)."""
    ports = {p: (d.get("speed"), d.get("up")) for p, d in (switch.get("ports") or {}).items()}
    return json.dumps([switch.get("fdb"), ports, switch.get("lldp")], sort_keys=True,
                      default=str)


def _avb_view(entity):
    """What matters of an AVB entity read, to see whether it changed (not its counters)."""
    return json.dumps({k: v for k, v in entity.items() if k not in (
        "counters", "errors", "notifies", "available_index", "valid_time")},
        sort_keys=True, default=str)


class Server(ThreadingHTTPServer):
    """The helper's web server: one thread per request, so a long scan never blocks the window."""
    # On Windows, SO_REUSEADDR lets a second program take a port that's in use.
    allow_reuse_address = sys.platform != "win32"
    daemon_threads = True


def make_handler(state, token=None):
    """Build the request handler for the helper's private web API, bound to this scanner state.
    Every request must carry `token` in its X-Token header (when there is one)."""
    # The helper's API, all JSON, all needing the X-Token key:
    #   GET  /api/topology?since=N  the map, whether scanning, the log, events after N, rates
    #   POST /api/rescan    {"options": {...}}  start a scan (with new settings)
    #   POST /api/route     {"rx", "rx_channel", "tx", "tx_channel", "on"}  route a channel
    #   POST /api/identify  {"device": id}  flash a device's lights
    #   POST /api/quit      stop the helper
    class Handler(BaseHTTPRequestHandler):
        """Answers the app window's requests (see the API notes in make_handler)."""
        def log_message(self, *_):
            """Keep quiet: the window asks every second, which would flood the console."""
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
            """Check the request carries the right key; refuse it (403) if not. Returns whether
            allowed."""
            if token and self.headers.get("X-Token") != token:
                self._send(403, b"wrong key", "text/plain")
                return False
            return True

        def _body(self):
            """The request's JSON body as a dict (at most 64 KB read; empty means {})."""
            length = int(self.headers.get("Content-Length") or 0)
            return json.loads(self.rfile.read(min(length, 65536)) or b"{}")

        def do_GET(self):
            """GET /api/topology: the map, scan state, log, events since `?since=` and traffic
            rates."""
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
            else:
                self._send(404, b"not found", "text/plain")

        def do_POST(self):
            """POST /api/rescan, /api/quit, /api/route and /api/identify, each with a JSON body."""
            if not self._allowed():
                return
            state.last_seen = time.monotonic()
            # JSON only: something a web page can't make a browser send here unasked.
            if not (self.headers.get("Content-Type") or "").startswith("application/json"):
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
            elif self.path == "/api/quit":
                self._json({"ok": True})
                state.quit()
            elif self.path == "/api/route":
                try:
                    self._json({"ok": True, "message": state.route(request)})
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
    """The app's scan settings from the command line (see engine.DEFAULTS)."""
    return {"interface": args.interface or "", "secondary": args.secondary or "",
            "cable_test": args.cable_test, "write_community": args.write_community,
            "link_delay": args.link_delay,
            "switches": list(args.switch),
            "duration": args.duration, "unica_user": args.unica_user,
            "unica_password": args.unica_password, "unica_state": not args.no_unica_state,
            "avb": not args.no_avb, "sweep": not args.no_sweep, "demo": args.demo,
            "load": args.load, "find_switches": not args.no_find_switches,
            "read_community": args.read_community}


def main(argv=None):
    """Read the command line, then scan to JSON, run the helper, or open the app. Returns the
    exit code."""
    parser = argparse.ArgumentParser(prog="dante_mapper", description="Network Mapper")
    parser.add_argument("--interface", help="IPv4 address or name of the network card to "
                        "scan (default: every network card)")
    parser.add_argument("--secondary", help="the network card (name or IPv4 address) on the "
                        "secondary (redundant) network, if it isn't found by itself")
    parser.add_argument("--cable-test", choices=("off", "unused", "all"), default="off",
                        help="measure cable lengths with the switches' cable tester: on ports "
                        "with no link (unused), or on every port, dropping each link ~2 s (all)")
    parser.add_argument("--write-community", default="private",
                        help="the switches' SNMP write community, for --cable-test")
    parser.add_argument("--switch", action="append", default=[],
                        help="managed switch to read over SNMP v2c: IP or IP@community. "
                        "Repeat for each switch")
    parser.add_argument("--no-find-switches", action="store_true",
                        help="read only the --switch ones, instead of asking every address "
                        "found whether it's a switch")
    parser.add_argument("--read-community", default="public",
                        help="the SNMP read community switches are found with (and public)")
    parser.add_argument("--duration", type=float, default=4.0,
                        help="seconds to listen for devices and clocks (default 4)")
    parser.add_argument("--unica-user", default="powersoft")
    parser.add_argument("--unica-password", default="powersoft")
    parser.add_argument("--no-unica-state", action="store_true",
                        help="don't ask Unica amplifiers whether they're in standby")
    parser.add_argument("--link-delay", action="store_true",
                        help="ask Milan devices for their measured link delay, for rough cable "
                        "lengths (the app's Beta)")
    parser.add_argument("--no-avb", action="store_true",
                        help="don't search for AVB / Milan devices")
    parser.add_argument("--no-sweep", action="store_true",
                        help="don't probe every address on the subnet for other devices")
    parser.add_argument("--json", metavar="FILE", help="scan once, write the map as JSON, exit")
    parser.add_argument("--load", metavar="FILE", help="open a map saved as JSON")
    parser.add_argument("--demo", action="store_true", help="open a made-up network")
    # The macOS app's root scanner (see the module docstring).
    parser.add_argument("--helper", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--port", type=int, default=0, help=argparse.SUPPRESS)
    parser.add_argument("--idle-quit", type=float, help=argparse.SUPPRESS)
    # Used by the app's build check: draw the window, save a picture of it, and quit.
    parser.add_argument("--selftest", metavar="PNG", help=argparse.SUPPRESS)
    # Used by the release build: open the window, then close on its own after this many
    # seconds (a check that a built app starts).
    parser.add_argument("--quit-after", type=float, metavar="SECONDS", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    state = State(args)
    if args.json:
        state.scan()
        with open(args.json, "w") as f:
            json.dump(state.model, f, indent=1)
        out("Wrote %s" % args.json)
        return 0
    if args.helper:
        return run_helper(state, args)
    try:
        from .gui import window
    except ImportError as err:
        out("The app needs PySide6 (pip install PySide6-Essentials): %s\n"
            "Without it, --json map.json scans and saves the map." % err)
        return 2
    return window.run(options_from(args), selftest=args.selftest, quit_after=args.quit_after)


def run_helper(state, args):
    """Run the scanner as the macOS app's helper: answer its window on 127.0.0.1 until told to
    quit (or until the window has gone, with --idle-quit). Returns the exit code."""
    try:
        server = Server(("127.0.0.1", args.port), make_handler(state, os.environ.get("NM_TOKEN")))
    except OSError as err:
        out("Helper can't listen on port %d: %s" % (args.port, err))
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
    """Stop once the app hasn't asked for anything for `seconds` (it asks every second)."""
    while True:
        time.sleep(2)
        if not state.scanning and time.monotonic() - state.last_seen > seconds:
            state.say("The app has gone; stopping")
            state.quit()
            return
