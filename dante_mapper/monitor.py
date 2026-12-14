"""Monitoring the network between scans, as Dante Controller's and Milan Manager's event logs
do: the application keeps listening and logs events as they occur, without rescanning.

    Dante heartbeats    every Dante device sends them continuously to 224.0.0.233:8708: when a
                        device's heartbeats stop, it is offline (within seconds); when they
                        resume, it is back online; a device not seen before is new
    PTP                 the clock leader's Sync / Announce on 224.0.1.129: a new leader, or none
    Milan / AVB ADP     entities advertise that they are available (restarting the count after
                        a reboot) or departing; one that stops advertising is offline
    Milan / AVB ACMP    stream connections and disconnections answered to any controller (Hive,
                        Milan Manager, this application): all ACMP reaches every station
    Switch traffic      each managed switch's byte counters, every few seconds: each port's
                        inbound and outbound rate, for the map (as in Milan Manager)
    Changes             notifications that a device has changed, so that the map reads that
                        device again (cli.State.refresh), as Dante Controller, Milan Manager and
                        Hive do: Dante's control notifications (multicast 224.0.0.231:8702), and
                        a Milan / AVB entity's unsolicited notifications (which it was asked to
                        send) and stream connections
    Dante status        on the same group, each Dante device's own report: its clock (locked,
                        leader or follower, preferred leader), link speed and addresses, each
                        port's receive and transmit errors, redundancy, sample rate and
                        encoding (and changes waiting for a reboot), AES67, a Dante Domain
                        Manager lock (dantestatus.py). The latest of each is kept for the map;
                        changes are logged. Each Dante device is asked for its status once
                        after each scan, not repeatedly. Port error counts come from the
                        heartbeats every device already sends
    Neighbors          the switch this computer is connected to, announcing itself over LLDP or
                        CDP every 30 to 60 s: its name, model, address and local port (gear.py)
    Presence            a ping to every device and switch on the map: audio devices, switches
                        and other network equipment every second, everything else every 10 s.
                        One that was answering and misses three in a row is offline (a phone or
                        tablet is "not responding", because such devices sleep); when it
                        answers again, it is back online. Devices that never answer ping (many
                        do not) are not assessed.

Tracker holds the logic (without sockets, so that it can be tested alone); Monitor runs the
listeners. Events are the Log's entries (eventlog.entry), each with a "seq" so that the
application takes each one once, and a "state" ("offline" or "online") for those that change a
device's state.
"""

import concurrent.futures
import socket
import threading
import time

from . import arc, dantestatus, eventlog, hosts, icmp, netif, ptp

HEARTBEAT_TIMEOUT = 6.0  # seconds without a Dante heartbeat: offline, at most
HEARTBEAT_GAPS = 3  # ... or sooner: this many of the device's own heartbeat intervals
HEARTBEAT_MIN = 2.5  # ... but never under this many seconds
HEARTBEAT_SAME = 0.2  # s: a heartbeat this soon after the last is a copy (another card, a
#                        burst), not counted in the device's interval
HEARTBEATS_TO_TRUST = 2  # heartbeats required before silence counts as offline
LEADER_TIMEOUT = 6.0  # seconds without the clock leader
ADP_GRACE = 2.0  # seconds allowed beyond an entity's own valid time
KEEP = 500  # events kept for the application to collect
RATE_INTERVAL = 5.0  # seconds between readings of the switches' byte counters
PRESENCE_INTERVAL = 0.3  # seconds between pings to audio devices, switches and network devices
PING_WAIT = 0.25  # seconds to wait for the replies (a few milliseconds on a local network)
OTHER_EVERY = 10  # all other devices are pinged every this many rounds (every 3 s)
TICK = 0.2  # seconds between evaluations of silence (offline devices, lost clocks)
MISSES = 3  # consecutive pings missed by a device that was answering: offline, when also
PING_SILENCE = 4.0  # ... no reply for this many seconds (an amplifier busy serving its meters
#                     drops some pings), and no Dante heartbeat from it in HEARTBEAT_MIN
AUDIO_KINDS = ("dante", "amplifier", "avb", "network")  # (with "network": routers, APs, …)
DEAF_RETRY = 10.0  # s: at most this often, the groups joined again while no heartbeat at all
#                   is heard (a card down and up loses its membership: every device goes silent)
DANTE_NOTICES = ("224.0.0.231", 8702)  # where Dante devices announce their changes


class Rates:
    """Each switch port's traffic from its byte counters: two readings give a rate."""

    def __init__(self):
        """Start with no readings."""
        self.last = {}  # (switch, port) -> (in bytes, out bytes, time)
        self.rates = {}  # switch -> {port: [in bit/s, out bit/s]}

    def sample(self, switch, octets, now, bits=64):
        """A reading of a switch's counters ({port: (in, out)}) at `now` (seconds)."""
        wrap = 2 ** bits
        rates = self.rates.setdefault(switch, {})
        for port, (rx, tx) in octets.items():
            before = self.last.get((switch, port))
            self.last[(switch, port)] = (rx, tx, now)
            if not before or now <= before[2]:
                continue
            seconds = now - before[2]
            moved = []
            for new, old in ((rx, before[0]), (tx, before[1])):
                delta = new - old
                # A counter that decreased either wrapped around or the switch restarted. Only a
                # 32-bit counter near its maximum (last quarter) can have wrapped within a few
                # seconds: continue counting past zero. Otherwise it restarted from zero, so
                # its whole value is new.
                if delta < 0:
                    delta = new + wrap - old if bits == 32 and old > wrap * 0.75 else new
                moved.append(delta * 8 / seconds)
            rates[str(port)] = moved

    def snapshot(self):
        """A copy of the latest rates: {switch: {port: [in bit/s, out bit/s]}}."""
        return {switch: dict(ports) for switch, ports in self.rates.items()}


AUDIO_BITS = 32  # a Dante or AVB sample on the wire (24 bits in 32), before packet overhead
OVERHEAD = 1.25  # approximate packet overhead at 1 ms (Dante) / 125 µs (AVB) packets


def demo_rates(model, now=None):
    """Simulated traffic for the demo network, derived from its routing: each subscription's
    channels at its sample rate, at both ends of each flow, and each switch link carrying the
    traffic that crosses it (with slight variation, as real counters show)."""
    import math
    now = time.time() if now is None else now
    devices = {d["id"]: d for d in model["devices"]}
    switches = {s["id"]: s for s in model["switches"]}
    port_of = {}
    for d in model["devices"]:
        for a in d.get("attachments") or []:
            if a.get("network", "primary") == "primary":
                port_of[d["id"]] = (a["switch"], str(a.get("if")))
                break
    rates = {}

    def add(switch, port, rx=0.0, tx=0.0):
        """Add traffic to one switch port's [in, out] (ignored if the switch or port is unknown)."""
        ip = switches.get(switch, {}).get("ip")
        if ip and port not in (None, "None"):
            cell = rates.setdefault(ip, {}).setdefault(port, [0.0, 0.0])
            cell[0] += rx
            cell[1] += tx
    for flow in model["flows"]:
        tx, rx = devices.get(flow["tx"]), devices.get(flow["rx"])
        if not tx or not rx:
            continue
        rate = rx.get("sample_rate") or tx.get("sample_rate") or 48000
        bps = len(flow["channels"]) * rate * AUDIO_BITS * OVERHEAD
        if flow.get("transport") == "avb":
            # AVB streams carry 8 channels each.
            bps = 8 * rate * AUDIO_BITS * OVERHEAD * len(flow["channels"]) / 8
        if flow["tx"] in port_of:
            add(*port_of[flow["tx"]], rx=bps)  # into the switch from the transmitter
        if flow["rx"] in port_of:
            add(*port_of[flow["rx"]], tx=bps)  # out of the switch to the receiver
    # The traffic crossing each switch link in both directions: about half of the total on the
    # far switch's ports, split 40/60 so that the two directions differ.
    for link in model.get("links") or []:
        a, b = link["a"], link["b"]
        load = sum(sum(p) for p in rates.get(switches.get(b["switch"], {}).get("ip"), {})
                   .values()) / 2
        add(a["switch"], str(a.get("if")), rx=load * 0.4, tx=load * 0.6)
        add(b["switch"], str(b.get("if")), rx=load * 0.6, tx=load * 0.4)
    wobble = 1 + 0.03 * math.sin(now / 3)  # a slow +/- 3% variation, as on a live network
    return {ip: {port: [v[0] * wobble, v[1] * wobble] for port, v in ports.items()}
            for ip, ports in rates.items()}


class Tracker:
    """Turns what the listeners receive into events."""

    def __init__(self):
        """Start empty: no names, nothing received, no events."""
        self.seq = 0
        self.events = []
        self.names = {}  # IP -> (device id, name), from the last map
        self.entities = {}  # entity id -> (device id, name)
        self.heard = {}  # IP -> [last time, times heard]
        self.gaps = {}  # IP -> its usual interval between heartbeats (smoothed), seconds
        self.offline = set()  # IPs now offline
        self.leaders = {}  # clock key -> (leader MAC, last time)
        self.leader_names = {}  # MAC -> name
        self.lost_leader = set()
        self.advertised = {}  # entity id -> {"last", "valid", "index"}
        self.adp_offline = set()
        # Presence: IP -> {"ref": {"device": id} or {"switch": id}, "name", "often", "sleeps"}
        self.watched = {}
        self.answers = {}  # IP -> {"ever": answered at least once, "misses": in a row}
        # Devices that reported a change, to be read again: ("dante", IP) or
        # ("avb", entity id)
        self.changed = set()
        # Each Dante device's own status (dantestatus.py): IP -> {kind: values}
        self.status = {}

    # --- the map: names for what is received ----------------------------------------------

    def know(self, model):
        """The devices on the latest map: their names, for the events."""
        self.names = {}
        self.entities = {}
        self.leader_names = {}
        for d in (model or {}).get("devices", []):
            for ip in d.get("ips") or []:
                self.names[ip] = (d["id"], d["name"])
            for mac in d.get("macs") or []:
                self.leader_names[mac] = d["name"]
            entity = (d.get("avb") or {}).get("entity_id")
            if entity:
                self.entities[entity] = (d["id"], d["name"])
        # Presence: every device and switch with an address (not this computer).
        before = getattr(self, "watched", {})
        self.watched = {}
        for d in (model or {}).get("devices", []):
            if d.get("kind") in ("self", "group") or not d.get("ips"):
                continue
            self.watched[d["ips"][0]] = {
                "ref": {"device": d["id"]}, "name": d["name"],
                "often": d.get("kind") in AUDIO_KINDS,
                "sleeps": d.get("role") == "Phone / tablet",
                "dante": bool(d.get("dante"))}
        for s in (model or {}).get("switches", []):
            if s.get("ip"):
                self.watched[s["ip"]] = {"ref": {"switch": s["id"]}, "name": s["name"],
                                         "often": True, "sleeps": False}
        self.answers = {ip: a for ip, a in self.answers.items() if ip in self.watched}
        # Offline at an address it no longer has: on the new map at another address (a new
        # address from DHCP, a router moved to another network), it is back.
        now_at = {w["ref"].get("device") or w["ref"].get("switch"): ip
                  for ip, w in self.watched.items()}
        for ip in list(self.offline):
            old = before.get(ip)
            if old is None or ip in self.watched:
                continue
            self.offline.discard(ip)
            key = old["ref"].get("device") or old["ref"].get("switch")
            new_ip = now_at.get(key) or next(
                (i for i, w in self.watched.items() if w["name"] == old["name"]), None)
            if new_ip:
                self._add("ok", old["name"], "Back online (now at %s)" % new_ip,
                          state="online", **self.watched[new_ip]["ref"])

    def _name(self, ip):
        """The (device id, name) for an IP on the map, or (None, the IP) if it is not on the map."""
        return self.names.get(ip, (None, ip))

    def _add(self, severity, source, text, state=None, **refs):
        """Log an event, numbered with the next "seq"; only the last KEEP events are kept."""
        self.seq += 1
        entry = eventlog.entry(severity, source, text, **refs)
        entry["seq"] = self.seq
        if state:
            entry["state"] = state
        self.events.append(entry)
        del self.events[:-KEEP]

    # --- what the listeners receive ---------------------------------------------------------

    def heartbeat(self, ip, now):
        """A Dante heartbeat from `ip` at `now`: logs a device coming back online, or a new one."""
        seen = self.heard.setdefault(ip, [now, 0])
        if seen[1] and now - seen[0] < HEARTBEAT_SAME and ip not in self.offline:
            seen[0] = now  # (a copy: heard, but not a new interval)
            return
        if seen[1]:  # its interval between heartbeats (smoothed), for its own timeout
            gap = now - seen[0]
            self.gaps[ip] = gap if ip not in self.gaps else 0.8 * self.gaps[ip] + 0.2 * gap
        seen[0] = now
        seen[1] += 1
        device_id, name = self._name(ip)
        if ip in self.offline:
            self.offline.discard(ip)
            self._add("ok", name, "Back online (Dante heartbeat at %s)" % ip, state="online",
                      device=device_id)
        elif seen[1] == 1 and ip not in self.names and self.names:
            self._add("info", ip, "New Dante device at %s (adding it to the map)" % ip)

    def clock(self, key, leader, now, network=None):
        """A Sync / Announce from `leader` (its MAC) in clock domain `key`, sent on `network`
        (its subnet). Each network is a clock domain of its own: a leader on each of two VLANs
        (a Dante network and an intercom's AES67 network) is not a change."""
        if network:
            key = "%s on %s" % (key, network)
        before = self.leaders.get(key)
        self.leaders[key] = (leader, now)
        if key in self.lost_leader:
            self.lost_leader.discard(key)
            self._add("ok", "Clock", "Clock leader heard again: %s (%s)" % (
                self.leader_names.get(leader, leader), key))
        elif before and before[0] != leader:
            self._add("warning", "Clock", "Clock leader changed: %s → %s (%s)" % (
                self.leader_names.get(before[0], before[0]),
                self.leader_names.get(leader, leader), key))

    def adp(self, entity, message_type, available_index, valid_time, now):
        """An ADP advertisement: available (0) or departing (1)."""
        device_id, name = self.entities.get(entity, (None, "AVB entity %s" % entity))
        seen = self.advertised.get(entity)
        if message_type == 1:  # departing
            if entity not in self.adp_offline:
                self.adp_offline.add(entity)
                self._add("error", name, "Left the network (AVB entity departing)",
                          state="offline", device=device_id)
            return
        self.advertised[entity] = {"last": now, "valid": valid_time, "index": available_index}
        if entity in self.adp_offline:
            self.adp_offline.discard(entity)
            self._add("ok", name, "Back online (AVB entity available)", state="online",
                      device=device_id)
        elif seen and available_index < seen["index"]:
            self._add("warning", name, "Restarted (its available index was reset)",
                      device=device_id)
            self.mark("avb", entity)  # read it again (and request its change notifications again)
        elif seen is None and entity not in self.entities and self.entities:
            self._add("info", name, "New AVB entity on the network")

    def acmp(self, kind, listener, listener_uid, talker, talker_uid, status):
        """A CONNECT_RX / DISCONNECT_RX response, whichever controller sent the command."""
        if status != 0:
            return  # a failed attempt: the requesting controller reports it
        rx_id, rx_name = self.entities.get(listener, (None, listener))
        tx_name = self.entities.get(talker, (None, talker))[1]
        self.mark("avb", listener)  # its stream inputs changed: read them again
        if kind == "connect":
            text = "Stream in %d ← %s stream out %d (connected)" % (
                listener_uid, tx_name, talker_uid)
        else:
            text = "Stream in %d disconnected" % listener_uid
        self._add("info", rx_name, text, device=rx_id)

    def dante_status(self, ip, kind, values):
        """A Dante device's status message: kept, and its changes logged (clock lock, link
        speed, settings waiting for a reboot, a Dante Domain Manager lock)."""
        old = self.status.setdefault(ip, {}).get(kind)
        self.status[ip][kind] = values
        if old == values or ip not in self.names:
            return
        device_id, name = self._name(ip)

        def add(severity, text):
            self._add(severity, name, text, device=device_id)
        if kind == dantestatus.KIND_CLOCK:
            was = (old or {}).get("synchronized")
            if values["synchronized"] and was is False:
                add("ok", "Clock synchronized again")
            elif not values["synchronized"] and was is not False:
                servo = values.get("servo_state") or "state unknown"
                add("warning", "Clock not synchronized (%s)" % servo)
            if old and old.get("role") != values.get("role") and values.get("role"):
                add("info", "Now clock %s" % values["role"])
        elif kind == dantestatus.KIND_INTERFACES:
            # (A change only: the first report is the scan's, in Errors: "reports a 100 Mb/s
            # link". Logged here too, it was the same warning twice.)
            speed = values.get("link_speed")
            if speed and speed < 1000 and old and speed != old.get("link_speed"):
                add("warning", "Linked at %d Mb/s (the device's report)" % speed)
            if values.get("reboot_required") and not (old or {}).get("reboot_required"):
                add("warning", "Network settings changed: they apply after a reboot")
        elif kind in (dantestatus.KIND_SAMPLE_RATE, dantestatus.KIND_ENCODING):
            label = "Sample rate" if kind == dantestatus.KIND_SAMPLE_RATE else "Encoding"
            if values["requested"] and values["requested"] != values["current"] and \
                    values["requested"] != (old or {}).get("requested"):
                add("warning", "%s change to %s waits for a reboot" % (label, values["requested"]))
        elif kind == dantestatus.KIND_AES67:
            if values["configured"] != values["current"]:
                after = "on" if values["configured"] else "off"
                add("warning", "AES67 %s after a reboot" % after)
        elif kind == dantestatus.KIND_STATISTICS:
            before = {p["interface"]: p for p in (old or {}).get("ports") or []}
            redundant = (self.status[ip].get(dantestatus.KIND_INTERFACES) or {}).get(
                "redundant")
            for port in values.get("ports") or []:
                last = before.get(port["interface"])
                for key, label in (("rx_errors", "receive"), ("tx_errors", "transmit")):
                    if last and port[key] > last[key]:
                        add("warning", "%d new %s errors on its %s port (%d since it started)"
                            % (port[key] - last[key], label, port["interface"], port[key]))
                if port["interface"] == "secondary" and redundant and last is not None:
                    if not port["speed"] and last["speed"]:
                        add("warning", "Secondary link down (the device's report)")
                    elif port["speed"] and not last["speed"]:
                        add("ok", "Secondary link up again (%d Mb/s)" % port["speed"])
        elif kind == dantestatus.KIND_LOCK and values.get("locked") is not None:
            before = (old or {}).get("locked")
            # (A first report: only a lock is news; "not locked" is not a change from "locked".)
            if values["locked"] and before is not True:
                add("info", "Locked by Dante Domain Manager")
            elif not values["locked"] and before is True:
                add("info", "No longer locked by Dante Domain Manager")

    def heartbeat_counters(self, ip, counters):
        """A heartbeat's port counters (dantestatus.parse_heartbeat): kept as the device's
        statistics, each port's link speed carried over from its last status report (the
        heartbeat has none)."""
        old = self.status.get(ip, {}).get(dantestatus.KIND_STATISTICS) or {}
        speeds = {p["interface"]: p.get("speed") for p in old.get("ports") or []}
        ports = [dict(p, speed=speeds.get(p["interface"])) for p in counters["ports"]]
        self.dante_status(ip, dantestatus.KIND_STATISTICS,
                          {"errors_supported": True, "ports": ports})

    def mark(self, kind, key):
        """Record that a device changed ("dante" and its IP, or "avb" and its entity id)."""
        self.changed.add((kind, key))

    def take_changed(self):
        """The devices that changed since the previous call (which are then cleared)."""
        changed, self.changed = self.changed, set()
        return changed

    def presence(self, pinged, answered, now=None):
        """A round of pings at `now` (time.monotonic): `pinged` are the addresses pinged,
        `answered` those that replied. Offline: MISSES in a row and no reply for PING_SILENCE
        seconds, unless its Dante heartbeat is still heard."""
        now = time.monotonic() if now is None else now
        for ip in pinged:
            watch = self.watched.get(ip)
            if watch is None:
                continue
            seen = self.answers.setdefault(ip, {"ever": False, "misses": 0, "at": now})
            if ip in answered:
                seen["ever"], seen["misses"], seen["at"] = True, 0, now
                if ip in self.offline:
                    self.offline.discard(ip)
                    self._add("ok", watch["name"], "Back online (answering at %s)" % ip,
                              state="online", **watch["ref"])
                continue
            if not seen["ever"]:
                continue  # never answered: it may not answer ping at all
            seen["misses"] += 1
            heard = self.heard.get(ip)
            if heard and heard[1] and now - heard[0] < HEARTBEAT_MIN:
                continue  # (its heartbeat is heard: on the network, only not answering ping)
            if seen["misses"] >= MISSES and now - seen.get("at", now) >= PING_SILENCE and \
                    ip not in self.offline:
                self.offline.add(ip)
                if watch["sleeps"]:
                    self._add("warning", watch["name"], "Not responding at %s (asleep or "
                              "offline)" % ip, state="offline", **watch["ref"])
                else:
                    self._add("error", watch["name"], "Went offline (not responding at %s)"
                              % ip, state="offline", **watch["ref"])

    def presence_targets(self, round_number):
        """The addresses to ping in this round: the often-watched ones every round, the rest
        every OTHER_EVERY rounds."""
        return [ip for ip, w in self.watched.items()
                if w["often"] or round_number % OTHER_EVERY == 0]

    # --- elapsed time -----------------------------------------------------------------------

    def tick(self, now):
        """Evaluate silence up to `now`: devices offline, a clock leader lost."""
        for ip, (last, count) in self.heard.items():
            if ip in self.offline or count < HEARTBEATS_TO_TRUST:
                continue
            # Silent for three of its own heartbeat intervals (within HEARTBEAT_MIN and
            # HEARTBEAT_TIMEOUT): offline, as quickly as Dante Controller shows it.
            timeout = min(HEARTBEAT_TIMEOUT, max(HEARTBEAT_MIN, HEARTBEAT_GAPS *
                                                 self.gaps.get(ip, HEARTBEAT_TIMEOUT)))
            if now - last > timeout:
                self.offline.add(ip)
                device_id, name = self._name(ip)
                self._add("error", name, "Went offline (no Dante heartbeat for %.1f s)"
                          % (now - last), state="offline", device=device_id)
        for key, (leader, last) in self.leaders.items():
            if key not in self.lost_leader and now - last > LEADER_TIMEOUT:
                self.lost_leader.add(key)
                self._add("error", "Clock", "No clock leader heard for %d s (%s; last %s)" % (
                    LEADER_TIMEOUT, key, self.leader_names.get(leader, leader)))
        for entity, seen in self.advertised.items():
            if entity not in self.adp_offline and now - seen["last"] > seen["valid"] + \
                    ADP_GRACE:
                self.adp_offline.add(entity)
                device_id, name = self.entities.get(entity, (None, "AVB entity %s" % entity))
                self._add("error", name, "Went offline (stopped advertising itself)",
                          state="offline", device=device_id)

    def since(self, seq):
        """The events after number `seq`, oldest first."""
        return [e for e in self.events if e["seq"] > seq]


class Monitor:
    """The listeners, each on its own thread, feeding a Tracker."""

    def __init__(self, log=None):
        """Not yet listening; `log` receives reports of problems with the listeners."""
        self.tracker = Tracker()
        # Every listener thread and the application's requests share the tracker and the traffic
        # rates, and hold this lock while reading or changing them.
        self.lock = threading.Lock()
        self.running = False
        self.paused = False  # (the window offline: nothing sent to the network; listening only)
        self.threads = []
        self.log = log or (lambda line: None)
        self.interface_ips = None
        self.joins = 0  # (raised when the groups are to be joined again: _rejoin)
        self.avb_interfaces = []
        self.switches = []
        self.traffic = Rates()
        self.neighbors = {}  # interface name -> what its switch announces (gear.parse_lldp)
        self._macs = {}  # IP -> (this computer's MAC on the card that reaches it, time found)

    def watch(self, model, interface_ips=None, avb_interfaces=(), switches=(),
              neighbors=False):
        """Start listening (once), and take the latest map's names. `switches`: (IP, read
        community) of each managed switch, for its traffic. `neighbors`: also listen for
        LLDP / CDP on the interfaces in `avb_interfaces` (Settings → Switches). Each Dante
        device on the map is asked for its status once (after each scan)."""
        dante_ips = [d["ips"][0] for d in (model or {}).get("devices", [])
                     if d.get("dante") and d.get("ips") and not d.get("virtual")]
        if dante_ips and not self.paused:
            threading.Thread(target=self._ask_status, args=(dante_ips,), daemon=True).start()
        with self.lock:
            self.tracker.know(model)
            self.switches = list(switches)
            if self.running:
                if interface_ips is not None and interface_ips != self.interface_ips:
                    self.interface_ips = interface_ips  # (other cards: the groups joined on
                    self.joins += 1                     # them by each listener)
                return
            self.running = True
            self.interface_ips = interface_ips
            self.avb_interfaces = list(avb_interfaces)
        for target in (self._heartbeats, self._clock, self._ticks, self._traffic,
                       self._presence, self._dante_notices):
            self._thread(target)
        for interface in self.avb_interfaces:
            self._thread(self._avb, interface)
            if neighbors:
                self._thread(self._neighbors, interface)

    def status_snapshot(self):
        """Each Dante device's latest status: {IP: {kind: values}} (a copy)."""
        with self.lock:
            return {ip: dict(kinds) for ip, kinds in self.tracker.status.items()}

    def _host_mac(self, ip):
        """This computer's MAC on the card that reaches `ip` (kept for 60 s)."""
        from . import dantesettings
        mac, found = self._macs.get(ip, (None, 0))
        if mac is None or time.monotonic() - found > 60:
            mac = dantesettings.DeviceSettings(ip)._host_mac()
            self._macs[ip] = (mac, time.monotonic())
        return mac

    def _ask_status(self, ips):
        """Ask each Dante device in `ips` once for its status (clock, interfaces, link speed,
        errors, sample rate, encoding, AES67). The answers arrive on 224.0.0.231:8702."""
        from . import dantesettings
        for ip in ips:
            try:
                mac = self._host_mac(ip)
                with self.lock:
                    clock = self.tracker.status.get(ip, {}).get(dantestatus.KIND_CLOCK)
                packets = dantestatus.status_requests(mac, 0x6100,
                                                      dantestatus.clock_profile(clock))
                sock = netif.udp_socket(ip)
                try:
                    for packet in packets:
                        sock.sendto(packet, (ip, dantesettings.arc.SETTINGS_PORT))
                finally:
                    sock.close()
            except (dantesettings.SettingsError, OSError):
                continue
            time.sleep(0.05)

    def _thread(self, target, *args):
        """Start `target` on a background thread and keep a reference to it."""
        thread = threading.Thread(target=target, args=args, daemon=True)
        thread.start()
        self.threads.append(thread)

    def stop(self):
        """Stop listening: each listener thread ends within about a second."""
        self.running = False

    def events(self, since=0):
        """The events after number `since`, for the application to collect."""
        with self.lock:
            return self.tracker.since(since)

    def rates(self):
        """{switch IP: {port: [in bit/s, out bit/s]}}, as counted by the switch."""
        with self.lock:
            return self.traffic.snapshot()

    def _traffic(self):
        """Every RATE_INTERVAL seconds, read each switch's byte counters over SNMP."""
        from . import snmp
        while self.running:
            started = time.monotonic()
            if self.paused:  # (offline: the switches are not read)
                time.sleep(1.0)
                continue
            for ip, community in list(self.switches):
                try:
                    octets, bits = snmp.read_octets(snmp.SnmpClient(ip, community, timeout=1.0))
                except Exception:  # a switch that does not answer shows no traffic
                    continue
                with self.lock:
                    self.traffic.sample(ip, octets, time.monotonic(), bits)
            time.sleep(max(0.5, RATE_INTERVAL - (time.monotonic() - started)))

    def _presence(self):
        """Every PRESENCE_INTERVAL seconds, ping the devices and switches due (see
        Tracker.presence)."""
        sweeper = icmp.Sweeper()
        round_number = 0
        try:
            while self.running:
                started = time.monotonic()
                if self.paused:  # (offline: no device is pinged)
                    time.sleep(1.0)
                    continue
                try:
                    with self.lock:
                        targets = self.tracker.presence_targets(round_number)
                        dante = {ip for ip in targets
                                 if (self.tracker.watched.get(ip) or {}).get("dante")}
                    answered = sweeper.sweep(targets, timeout=PING_WAIT) if targets else set()
                    # A Dante device that does not answer ping (some do not, or not on every
                    # card): asked its name over Dante control instead, from its own card.
                    answered |= self._dante_answers(dante - answered)
                    with self.lock:
                        self.tracker.presence(targets, answered, time.monotonic())
                except Exception as err:  # (one bad round must not stop the presence check)
                    if not self.running:
                        break
                    self.log("Monitoring: presence check: %s" % err)
                round_number += 1
                time.sleep(max(0.1, PRESENCE_INTERVAL - (time.monotonic() - started)))
        finally:
            sweeper.close()

    @staticmethod
    def _dante_answers(ips):
        """The addresses among `ips` whose Dante device answers a name request (one quick
        request each, together)."""
        if not ips:
            return set()

        def answers(ip):
            try:
                arc.ArcClient(ip, timeout=PING_WAIT, retries=0).device_name()
                return True
            except (arc.ArcError, OSError):
                return False
        ips = list(ips)
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(16, len(ips))) as pool:
            return {ip for ip, ok in zip(ips, pool.map(answers, ips)) if ok}

    def _udp(self, port, group):
        """A UDP socket on `port` that has joined multicast `group`, sharing the port with other
        programs (Dante Controller may also be listening)."""
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if hasattr(socket, "SO_REUSEPORT"):
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
            sock.bind(("", port))
            netif.join_group(sock, group, self.interface_ips)
            sock.settimeout(0.5)
        except OSError:
            sock.close()  # (a port in use: not left open)
            raise
        return sock

    def _rejoin(self, socks_groups, done):
        """Join each (socket, group) again on the cards of the latest scan when asked (self.joins
        raised past `done`: other cards, or the heartbeats lost); returns the joins done."""
        joins = self.joins
        if joins != done:
            for sock, group in socks_groups:
                netif.rejoin_group(sock, group, self.interface_ips)
        return joins

    def _dante_notices(self):
        """Listen for Dante devices announcing a change (a subscription, a name, a sample rate):
        each is marked to be read again."""
        try:
            sock = self._udp(DANTE_NOTICES[1], DANTE_NOTICES[0])
        except OSError as err:
            self.log("Monitoring: Dante change notifications unavailable (%s)" % err)
            return
        joined = self.joins
        with sock:
            while self.running:
                joined = self._rejoin([(sock, DANTE_NOTICES[0])], joined)
                try:
                    data, (ip, _) = sock.recvfrom(2048)
                except (socket.timeout, OSError):
                    continue
                status = dantestatus.parse(data)
                with self.lock:
                    if status is not None:
                        self.tracker.dante_status(ip, *status)
                        continue  # (a status report, not a change to read)
                    if ip in self.tracker.names:
                        self.tracker.mark("dante", ip)

    def _heartbeats(self):
        """Listen for Dante heartbeats and pass each to the tracker."""
        try:
            sock = self._udp(hosts.HEARTBEAT_PORT, hosts.HEARTBEAT_GROUP)
        except OSError as err:
            self.log("Monitoring: Dante heartbeats unavailable (%s)" % err)
            with self.lock:  # (in the Log too: devices going offline are then found by ping)
                self.tracker._add("warning", "Monitoring", "Dante heartbeats cannot be heard "
                                  "(UDP port %d in use by another program?): devices going "
                                  "offline are found by ping and Dante control instead (%s)"
                                  % (hosts.HEARTBEAT_PORT, err))
            return
        joined = self.joins
        last_any, asked = 0.0, 0.0
        with sock:
            while self.running:
                joined = self._rejoin([(sock, hosts.HEARTBEAT_GROUP)], joined)
                now = time.monotonic()
                # Heard before, and now no heartbeat from any device: the card has lost the
                # membership (down and up), not every device gone at once: joined again.
                if last_any and now - last_any > HEARTBEAT_MIN and now - asked > DEAF_RETRY:
                    asked = now
                    self.joins += 1
                try:
                    data, (ip, _) = sock.recvfrom(2048)
                except (socket.timeout, OSError):
                    continue
                last_any = time.monotonic()
                counters = dantestatus.parse_heartbeat(data)
                with self.lock:
                    self.tracker.heartbeat(ip, time.monotonic())
                    if counters:
                        self.tracker.heartbeat_counters(ip, counters)

    def _clock(self):
        """Listen for PTP Sync (v1) and Announce (v2) messages and pass each clock leader received
        to the tracker."""
        socks = []
        for port in ptp.PTP_PORTS:
            try:
                socks.append(self._udp(port, ptp.PTP_GROUP))
            except OSError as err:
                self.log("Monitoring: PTP port %d could not be opened (%s)" % (port, err))
        if not socks:
            return
        import select
        joined = self.joins
        try:
            while self.running:
                joined = self._rejoin([(s, ptp.PTP_GROUP) for s in socks], joined)
                ready, _, _ = select.select(socks, [], [], 0.5)
                for sock in ready:
                    try:
                        packet, (ip, _) = sock.recvfrom(2048)
                    except OSError:
                        continue
                    msg = ptp.parse(packet)
                    if not msg:
                        continue
                    if msg["version"] == 1 and msg["control"] == ptp.V1_SYNC:
                        key = "PTPv1 %s" % (msg["subdomain"] or "_DFLT")
                    elif msg["version"] == 2 and msg["message_type"] == ptp.V2_ANNOUNCE:
                        key = "PTPv2 domain %d" % msg["domain"]
                    else:
                        continue
                    with self.lock:
                        self.tracker.clock(key, msg["source"], time.monotonic(),
                                           netif.network_of(ip))
        finally:
            for sock in socks:
                sock.close()

    def _avb(self, interface):
        """Listen for Milan / AVB frames on one network interface (raw Ethernet)."""
        from . import avb
        try:
            transport = avb.open_transport(interface)
        except Exception as err:  # no raw Ethernet access: AVB is not monitored
            self.log("Monitoring: AVB on %s unavailable (%s)" % (interface.name, err))
            return
        try:
            while self.running:
                frame = transport.recv(0.5)
                if not frame or len(frame) < 15:
                    continue
                # Skip the Ethernet header (14 bytes, or 18 with a VLAN tag).
                pdu = frame[14:]
                if frame[12:14] == b"\x81\x00":  # VLAN tagged
                    pdu = frame[18:]
                self.handle_avb(pdu, time.monotonic())
        finally:
            transport.close()

    def _neighbors(self, interface):
        """Listen for LLDP and CDP on one network interface: what the switch it is connected to
        announces about itself."""
        from . import avb, gear
        try:
            transport = avb.open_transport(interface, "neighbors")
        except Exception as err:  # no raw Ethernet access: not received
            self.log("Monitoring: LLDP / CDP on %s unavailable (%s)" % (interface.name, err))
            return
        try:
            while self.running:
                frame = transport.recv(0.5)
                info = frame and gear.parse_neighbor(frame)
                if info:
                    with self.lock:
                        self.neighbors[interface.name] = gear.merge_neighbor(
                            self.neighbors.get(interface.name), info)
        finally:
            transport.close()

    def snapshot_neighbors(self):
        """{interface: what its switch announces}, as received so far."""
        with self.lock:
            return {k: dict(v) for k, v in self.neighbors.items()}

    def handle_avb(self, pdu, now):
        """One AVDECC message (ADP, AECP or ACMP, without the Ethernet header): pass the relevant
        parts to the tracker."""
        from . import avb
        if not pdu:
            return
        if pdu[0] == avb.SUBTYPE_ADP:
            msg = avb.parse_adp(pdu)
            if msg and msg["message_type"] in (avb.ADP_AVAILABLE, avb.ADP_DEPARTING):
                with self.lock:
                    self.tracker.adp(msg["entity_id"], msg["message_type"],
                                     msg["available_index"], msg["valid_time"], now)
        elif pdu[0] == avb.SUBTYPE_AECP:
            msg = avb.parse_aecp(pdu)
            # An entity's unsolicited response: something about it changed.
            if msg and msg[0] == avb.AECP_AEM_RESPONSE and avb.is_unsolicited(msg[5]):
                with self.lock:
                    self.tracker.mark("avb", msg[2].hex())
        elif pdu[0] == avb.SUBTYPE_ACMP:
            msg = avb.parse_acmp(pdu)
            kind = msg and {avb.ACMP_CONNECT_RX_RESPONSE: "connect",
                            avb.ACMP_DISCONNECT_RX_RESPONSE: "disconnect"}.get(
                                msg["message_type"])
            if kind:
                with self.lock:
                    self.tracker.acmp(kind, msg["listener"], msg["listener_unique_id"],
                                      msg["talker"], msg["talker_unique_id"], msg["status"])

    def _ticks(self):
        """Every TICK seconds, let the tracker evaluate silence (offline devices, lost
        clocks)."""
        while self.running:
            time.sleep(TICK)
            with self.lock:
                self.tracker.tick(time.monotonic())
