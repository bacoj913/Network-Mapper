"""Watching between scans (monitor.py): what is heard, turned into the Log's events."""

import os
import struct
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from dante_mapper import avb, cli, demo, engine, monitor, pinger, routes, topology  # noqa: E402
from dante_mapper.bridge import milan  # noqa: E402


class TrackerTest(unittest.TestCase):
    """The Tracker on its own: heartbeats and clocks turned into events."""
    def setUp(self):
        """A tracker that knows the demo map's devices."""
        self.t = monitor.Tracker()
        self.model = topology.build(demo.raw())
        self.t.know(self.model)
        self.ids = {d["name"]: d["id"] for d in self.model["devices"]}

    def texts(self):
        """The events so far as (source, text, state)."""
        return [(e["source"], e["text"], e.get("state")) for e in self.t.events]

    def test_fast_heartbeats_offline_after_the_minimum(self):
        """A device sending four heartbeats a second is offline after HEARTBEAT_MIN of
        silence, not sooner."""
        for n in range(8):
            self.t.heartbeat("192.168.10.33", n * 0.25)
        self.t.tick(1.75 + 2.4)
        self.assertEqual(self.t.events, [])
        self.t.tick(1.75 + 2.6)
        self.assertEqual([e.get("state") for e in self.t.events], ["offline"])

    def test_copied_heartbeats(self):
        """Each heartbeat heard twice (through two cards) does not shorten the device's
        interval: one a second is not offline after a second of silence."""
        for second in range(6):
            self.t.heartbeat("192.168.10.33", second)
            self.t.heartbeat("192.168.10.33", second + 0.01)
        self.t.tick(5.01 + 1.0)
        self.assertEqual(self.t.events, [])
        self.t.tick(5.01 + 3.1)
        self.assertEqual([e.get("state") for e in self.t.events], ["offline"])

    def test_heartbeats(self):
        """A silent device goes offline once, comes back, and a device heard only once is never
        offline."""
        for second in range(4):  # AMP-SUB's heartbeats, then silence
            self.t.heartbeat("192.168.10.33", second)
            self.t.tick(second)
        self.assertEqual(self.t.events, [])
        self.t.tick(3 + 2.9)  # (one heartbeat a second: offline after three seconds' silence)
        self.assertEqual(self.t.events, [])
        self.t.tick(3 + 3.1)
        self.assertEqual(self.texts(), [("AMP-SUB", "Went offline (no Dante heartbeat for 3.1 s)",
                                         "offline")])
        self.assertEqual(self.t.events[0]["device"], self.ids["AMP-SUB"])
        self.assertEqual(self.t.events[0]["severity"], "error")
        self.t.tick(30)  # said once, not every second
        self.assertEqual(len(self.t.events), 1)
        self.t.heartbeat("192.168.10.33", 31)
        self.assertEqual(self.texts()[-1], ("AMP-SUB", "Back online (Dante heartbeat at "
                                            "192.168.10.33)", "online"))
        # A device heard once (a stray packet) is not trusted enough to be "offline".
        self.t.heartbeat("192.168.10.123", 40)
        self.assertEqual(self.texts()[-1][1], "New Dante device at 192.168.10.123 (adding it "
                                              "to the map)")
        self.t.tick(60)
        self.assertFalse(any(e["source"] == "192.168.10.123" and "offline" in e["text"]
                             for e in self.t.events))
        self.assertEqual(self.texts()[-1][:2], ("AMP-SUB", "Went offline (no Dante heartbeat "
                                                "for 29.0 s)"))  # silent again since 31
        self.assertEqual([e["seq"] for e in self.t.events], [1, 2, 3, 4])
        self.assertEqual(len(self.t.since(2)), 2)

    def test_clock(self):
        """A clock leader changing, going silent and coming back are each logged."""
        self.t.clock("PTPv1 _DFLT", "00:1d:c1:10:00:10", 0)
        self.t.clock("PTPv1 _DFLT", "00:1d:c1:10:00:10", 1)
        self.assertEqual(self.t.events, [])
        self.t.clock("PTPv1 _DFLT", "00:1d:c1:20:00:20", 2)
        self.assertEqual(self.texts(), [("Clock", "Clock leader changed: FOH-CONSOLE → "
                                         "STAGEBOX-1 (PTPv1 _DFLT)", None)])
        self.t.tick(2 + monitor.LEADER_TIMEOUT + 1)
        self.assertIn("No clock leader heard", self.texts()[-1][1])
        self.t.clock("PTPv1 _DFLT", "00:1d:c1:20:00:20", 20)
        self.assertEqual(self.texts()[-1][1], "Clock leader heard again: STAGEBOX-1 "
                                              "(PTPv1 _DFLT)")

    def test_clock_on_two_networks(self):
        """A leader in the same domain on each of two networks (a Dante VLAN and an
        intercom's AES67 VLAN, both heard) is not a change, however their messages
        interleave; a new leader on one network is."""
        for t in range(4):
            self.t.clock("PTPv2 domain 0", "00:1d:c1:00:00:01", t, "192.168.10.0/24")
            self.t.clock("PTPv2 domain 0", "00:1d:c1:00:00:02", t, "10.0.0.0/16")
        self.assertEqual(self.t.events, [])
        self.t.clock("PTPv2 domain 0", "00:1d:c1:00:00:03", 5, "10.0.0.0/16")
        self.assertEqual(len(self.t.events), 1)
        self.assertIn("(PTPv2 domain 0 on 10.0.0.0/16)", self.t.events[0]["text"])


class PresenceTest(unittest.TestCase):
    """The presence check: every device and switch pinged; one that was answering and stops
    is offline at once (after three misses), and back when it answers."""

    def setUp(self):
        """A tracker that knows the demo map."""
        self.t = monitor.Tracker()
        self.model = topology.build(demo.raw())
        self.t.know(self.model)

    def ip_of(self, name):
        """A device's or switch's address on the demo map."""
        for d in self.model["devices"] + self.model["switches"]:
            if d["name"] == name:
                return (d.get("ips") or [d.get("ip")])[0]

    def test_audio_and_switches_every_round_others_less_often(self):
        """Audio devices, switches and network gear are pinged every round; the rest every
        OTHER_EVERY rounds."""
        every = set(self.t.presence_targets(1))
        self.assertIn(self.ip_of("AMP-SUB"), every)
        self.assertIn(self.ip_of("SW-FOH"), every)
        self.assertNotIn(self.ip_of("office-printer.venue.lan"), every)
        self.assertIn(self.ip_of("office-printer.venue.lan"), self.t.presence_targets(0))

    def test_offline_after_three_misses_and_back(self):
        """A switch that answered, then misses three in a row: offline (once); answering:
        back."""
        ip = self.ip_of("SW-FOH")
        self.t.presence([ip], {ip}, 0.0)
        for n in range(2):
            self.t.presence([ip], set(), 0.3 * (n + 1))
        self.assertEqual(self.t.events, [])  # two misses: not yet
        for n in range(3, 13):  # (missed for 3.6 s: not yet; then 4 s)
            self.t.presence([ip], set(), 0.3 * n)
        self.assertEqual(self.t.events, [])
        for n in range(14, 17):
            self.t.presence([ip], set(), 0.3 * n)
        offline = [e for e in self.t.events if e.get("state") == "offline"]
        self.assertEqual(len(offline), 1)
        self.assertEqual((offline[0]["severity"], offline[0]["switch"]), ("error", ip and
                         next(s["id"] for s in self.model["switches"] if s["ip"] == ip)))
        self.t.presence([ip], {ip}, 6.0)
        self.assertEqual(self.t.events[-1]["state"], "online")

    def test_heard_by_heartbeat_is_not_offline(self):
        """A Dante device that stops answering ping but whose heartbeat is still heard (an
        amplifier busy with its meters) is not called offline."""
        ip = self.ip_of("AMP-SUB")
        self.t.presence([ip], {ip}, 0.0)
        for n in range(1, 30):
            self.t.heartbeat(ip, 0.3 * n)
            self.t.presence([ip], set(), 0.3 * n)
        self.assertEqual([e for e in self.t.events if e.get("state") == "offline"], [])

    def test_moved_to_another_address_is_back(self):
        """Offline at its old address, then on a new map at another one (a router moved to
        another network): back online, at its new address."""
        ip = self.ip_of("venue-gateway.venue.lan")
        self.t.presence([ip], {ip}, 0.0)
        for n in range(1, 4):
            self.t.presence([ip], set(), 2.0 * n)
        router = next(d for d in self.model["devices"] if d["name"] == "venue-gateway.venue.lan")
        router["ips"] = ["10.20.0.1"]
        self.t.know(self.model)
        self.assertEqual(self.t.events[-1]["state"], "online")
        self.assertIn("now at 10.20.0.1", self.t.events[-1]["text"])
        self.assertNotIn(ip, self.t.offline)

    def test_never_answered_is_not_judged(self):
        """A device that has never answered ping (many do not) is never called offline."""
        ip = self.ip_of("AMP-SUB")
        for _ in range(10):
            self.t.presence([ip], set())
        self.assertEqual(self.t.events, [])

    def test_heartbeat_and_ping_say_it_once(self):
        """A Dante device found offline by ping is not logged offline again by its heartbeats
        stopping."""
        ip = self.ip_of("AMP-SUB")
        for second in range(4):
            self.t.heartbeat(ip, second)
        self.t.presence([ip], {ip}, 4.0)
        for n in range(1, 4):
            self.t.presence([ip], set(), 4.0 + 2.0 * n)
        self.t.tick(20)
        self.assertEqual(len([e for e in self.t.events if e.get("state") == "offline"]), 1)


class IcmpTest(unittest.TestCase):
    """Building echo requests and reading replies, with and without the IPv4 header."""

    def test_packets(self):
        """A request's checksum checks out; a reply is known with or without its IP header."""
        from dante_mapper import icmp
        packet = icmp.echo_request(0x1234, 7)
        self.assertEqual(icmp.checksum(packet), 0)
        reply = bytes([0, 0]) + packet[2:]
        self.assertTrue(icmp.is_reply(reply))
        self.assertTrue(icmp.is_reply(bytes([0x45]) + bytes(19) + reply))
        self.assertFalse(icmp.is_reply(packet))

    def test_sweep_without_a_socket(self):
        """With no ICMP socket, the system's ping command is used for each address."""
        from dante_mapper import icmp
        sweeper = icmp.Sweeper()
        sweeper.tried = True  # as if no socket could be opened
        old = engine.ping
        engine.ping = lambda ip, count=1, timeout=1: (ip == "10.0.0.1", "")
        try:
            self.assertEqual(sweeper.sweep(["10.0.0.1", "10.0.0.2"]), {"10.0.0.1"})
        finally:
            engine.ping = old


class SweepCardsTest(unittest.TestCase):
    """Each address is pinged from its own card: one socket per card, bound to that card's
    address (macOS otherwise sends every 169.254 ping out of one card)."""

    def test_one_socket_per_card(self):
        from dante_mapper import icmp

        class Fake:
            made = []

            def __init__(self):
                self.bound, self.sent = None, []
                Fake.made.append(self)

            def bind(self, address):
                self.bound = address[0]

            def sendto(self, packet, address):
                self.sent.append(address[0])

            def fileno(self):
                return -1

            def close(self):
                pass
        cards = {"169.254.3.10": "169.254.16.5", "10.100.0.2": "10.100.0.50"}
        old, platform = icmp.open_socket, icmp.sys.platform
        icmp.open_socket = Fake
        icmp.sys.platform = "linux"  # (a Mac test machine has no en17 or en20 to hold to)
        try:
            sweeper = icmp.Sweeper(source_for=cards.get)
            sweeper.sweep(list(cards), timeout=0)
        finally:
            icmp.open_socket, icmp.sys.platform = old, platform
        sent = {f.bound: f.sent for f in Fake.made if f.sent}
        self.assertEqual(sent, {"169.254.16.5": ["169.254.3.10"],
                                "10.100.0.50": ["10.100.0.2"]})

    def test_link_local_from_every_card(self):
        """A link-local device is pinged from every card with a link-local address (one
        network to the routing table, but different cables): a 4th card must not make it
        look offline."""
        from dante_mapper import icmp

        class Fake:
            made = []

            def __init__(self):
                self.bound, self.sent = None, []
                Fake.made.append(self)

            def bind(self, address):
                self.bound = address[0]

            def setsockopt(self, *args):
                pass

            def sendto(self, packet, address):
                self.sent.append(address[0])

            def fileno(self):
                return -1

            def close(self):
                pass
        old, platform = icmp.open_socket, icmp.sys.platform
        icmp.open_socket = Fake
        icmp.sys.platform = "linux"  # (a Mac test machine has no en17 or en20 to hold to)
        try:
            sweeper = icmp.Sweeper(
                source_for=lambda ip: "169.254.16.5",
                link_local_sources=lambda ip: [("169.254.16.5", "en17"),
                                               ("169.254.40.9", "en20")]
                if ip.startswith("169.254.") else [])
            sweeper.sweep(["169.254.20.74", "10.100.0.2"], timeout=0)
        finally:
            icmp.open_socket, icmp.sys.platform = old, platform
        sent = {f.bound: f.sent for f in Fake.made if f.sent}
        self.assertEqual(sent, {"169.254.16.5": ["169.254.20.74", "10.100.0.2"],
                                "169.254.40.9": ["169.254.20.74"]})


class AvbTest(unittest.TestCase):
    """ADP and ACMP, as packets off the wire, through Monitor.handle_avb."""

    def setUp(self):
        """A monitor that knows the demo map, and MILAN-AMP-1's entity id."""
        self.m = monitor.Monitor()
        self.model = topology.build(demo.raw())
        self.m.tracker.know(self.model)
        self.amp = "001b92fffe000071"  # MILAN-AMP-1

    def adp(self, index, now, departing=False):
        """Pass the monitor an ADP advertisement from MILAN-AMP-1 (available, or departing) at
        `now`."""
        pdu = milan.adp_available(self.amp, "001b920000000001", 1, 2, available_index=index)
        if departing:
            pdu = bytes([pdu[0], (pdu[1] & 0xF0) | avb.ADP_DEPARTING]) + pdu[2:]
        self.m.handle_avb(pdu, now)

    def texts(self):
        """The events so far as (source, text, state)."""
        return [(e["source"], e["text"], e.get("state")) for e in self.m.tracker.events]

    def test_adp(self):
        """An entity restarting, departing, coming back and going silent are each logged."""
        self.adp(5, 0)
        self.adp(6, 2)
        self.assertEqual(self.texts(), [])
        self.adp(1, 4)  # counting from the start again: it rebooted
        self.assertEqual(self.texts(), [("MILAN-AMP-1", "Restarted (its available index "
                                         "was reset)", None)])
        self.adp(2, 6, departing=True)
        self.assertEqual(self.texts()[-1], ("MILAN-AMP-1", "Left the network (AVB entity "
                                            "departing)", "offline"))
        self.adp(3, 8)
        self.assertEqual(self.texts()[-1][2], "online")
        self.m.tracker.tick(8 + 62 + monitor.ADP_GRACE + 1)  # past its valid time
        self.assertEqual(self.texts()[-1], ("MILAN-AMP-1", "Went offline (stopped advertising "
                                            "itself)", "offline"))

    def test_acmp(self):
        """A successful CONNECT_RX response from any controller is logged as a connection."""
        talker = "001b92fffe000072"  # AVB-STAGEBOX
        pdu = bytearray(avb.acmp_command(avb.ACMP_CONNECT_RX_COMMAND, bytes(8),
                                         bytes.fromhex(talker), 1, bytes.fromhex(self.amp), 0,
                                         7))
        pdu[1] = (pdu[1] & 0xF0) | avb.ACMP_CONNECT_RX_RESPONSE  # the answer, success
        self.m.handle_avb(bytes(pdu), 0)
        self.assertEqual(self.texts(), [("MILAN-AMP-1", "Stream in 0 ← AVB-STAGEBOX stream out "
                                         "1 (connected)", None)])


class RereadTest(unittest.TestCase):
    """After the app changes a device's setting, that device alone is read again."""

    def test_reread_one_device(self):
        state = cli.State(engine.args_from({}))
        state.raw = demo.raw()
        state.model = topology.build(state.raw)
        asked = []
        state.refresh = lambda wanted: asked.append(sorted(wanted)) or []
        ids = {d["name"]: d for d in state.model["devices"]}
        state.refreshed[("dante", ids["AMP-SUB"]["ips"][0])] = 1e12  # (read just now)
        state.reread(ids["AMP-SUB"]["id"])
        switch = state.model["switches"][0]
        state.reread(switch["id"])
        state.reread("no-such-device")
        self.assertEqual(asked, [[("dante", ids["AMP-SUB"]["ips"][0])],
                                 [("switch", switch["ip"])]])


class AmpPowerTest(unittest.TestCase):
    """Between scans, each amplifier's power state is read again: a change (its front panel,
    an Armonia button) is logged and shown."""

    def test_read_amps(self):
        state = cli.State(engine.args_from({}))
        state.raw = demo.raw()
        state.raw["unica"]["192.168.10.31"]["standby"] = False
        state.model = topology.build(state.raw)
        state._publish = lambda why: setattr(state, "published", why)
        now = {"192.168.10.31": True, "192.168.10.33": True}  # AMP-MAIN-L went to standby

        def read(ip, user, password):
            if ip not in now:
                raise OSError("no answer")
            return now[ip]
        self.assertEqual(state.read_amps(read), ["AMP-MAIN-L"])
        self.assertTrue(state.raw["unica"]["192.168.10.31"]["standby"])
        self.assertEqual(state.published, "Updated: AMP-MAIN-L")
        self.assertEqual(state.monitor.tracker.events[-1]["text"], "In standby")
        # AMP-MAIN-R never answers: reported on the second read in a row.
        self.assertEqual(state.read_amps(read), ["AMP-MAIN-R"])
        info = state.raw["unica"]["192.168.10.32"]
        self.assertIn("no answer", info["state_error"])
        event = state.monitor.tracker.events[-1]
        self.assertEqual(event["severity"], "error")  # (a real fault, not a warning)
        self.assertTrue(event["text"].startswith("Powersoft API not answering"))
        state.model = topology.build(state.raw)
        self.assertTrue(any("AMP-MAIN-R: Powersoft API not answering" in i["text"]
                            for i in state.model["issues"]))
        self.assertEqual(state.read_amps(read), [])  # (no change: nothing published)
        now["192.168.10.32"] = True  # (answering again)
        self.assertEqual(state.read_amps(read), ["AMP-MAIN-R"])
        self.assertNotIn("state_error", info)
        self.assertIn("Powersoft API answering again",
                      [e["text"] for e in state.monitor.tracker.events[-2:]])

    def test_health_now(self):
        """Errors → Clear: the amp's health is read at the next power read (not the next 30 s
        health read), the map published again, and its issues carry that read's time."""
        state = cli.State(engine.args_from({}))
        state.raw = demo.raw()
        state.model = topology.build(state.raw)
        state._publish = lambda why: None
        info = state.raw["unica"]["192.168.10.31"]
        reads = []
        kw = dict(read=lambda ip, user, password: info.get("standby"),
                  read_health=lambda ip, user, password: reads.append(ip) or info["health"],
                  read_sources=lambda ip, n, user, password, heard: info.get("sources"))
        state.read_amps(**kw)  # (the health read: the first of every 10)
        state.read_amps(**kw)
        self.assertEqual(reads.count("192.168.10.31"), 1)
        amp = next(d for d in state.model["devices"] if "192.168.10.31" in d.get("ips", []))
        state.refresh = lambda wanted: []
        state.reread(amp["id"])
        self.assertIn(amp["name"], state.read_amps(**kw))
        self.assertEqual(reads.count("192.168.10.31"), 2)
        self.assertNotIn("192.168.10.31", state.health_now)
        self.assertTrue(info["health_read"])

    def test_health_miss_retried(self):
        """An amplifier whose health the scan could not read (a timeout) is read again at the
        next health read, and its fault reaches the map's issues."""
        state = cli.State(engine.args_from({}))
        state.raw = demo.raw()
        info = state.raw["unica"]["192.168.10.31"]
        health = dict(info.pop("health"), fan=3)
        info["health_error"] = "timed out"
        state.model = topology.build(state.raw)
        state._publish = lambda why: None
        amp = next(d for d in state.model["devices"] if "192.168.10.31" in d.get("ips", []))
        state.read_amps(read=lambda ip, user, password: info.get("standby"),
                        read_health=lambda ip, user, password: health,
                        read_sources=lambda ip, n, user, password, heard: info.get("sources"))
        self.assertNotIn("health_error", info)
        self.assertEqual(info["health"]["fan"], 3)
        issues = topology.build(state.raw)["issues"]
        self.assertTrue(any("fan broken" in i["text"] and i.get("device") == amp["id"]
                            for i in issues))

    def test_scan_miss_retried(self):
        """An amplifier whose API missed the scan's standby read (a timeout) is read again
        between scans, and its Config page kept; one locked by DDM (409) is not asked."""
        from dante_mapper import unica
        from dante_mapper.gui import switches
        state = cli.State(engine.args_from({}))
        state.raw = demo.raw()
        info = state.raw["unica"]["192.168.10.31"]
        info.pop("standby", None)
        info.pop("health", None)
        info["state_error"] = "timed out"
        state.model = topology.build(state.raw)
        state._publish = lambda why: None
        device = next(d for d in state.model["devices"] if d.get("unica") is info or
                      (d.get("unica") or {}).get("ip") == "192.168.10.31")
        self.assertTrue(switches._powersoft_read(device))  # (the page kept)
        self.assertTrue(unica.retry_state(info))
        self.assertFalse(unica.retry_state({"state_error": "HTTP Error 409: Conflict"}))
        self.assertFalse(unica.retry_state({"state_error": "Not answering Powersoft "
                                                           "discovery"}))
        asked = []

        def read(ip, user, password):  # (the others as they were: no change)
            asked.append(ip)
            return state.raw["unica"][ip].get("standby") or False
        self.assertEqual(state.read_amps(read), ["AMP-MAIN-L"])
        self.assertIn("192.168.10.31", asked)
        self.assertFalse(info["standby"])
        self.assertNotIn("state_error", info)
        self.assertIn("health", info)  # (read from now on, as after a scan)
        self.assertNotIn("On", [e["text"] for e in state.monitor.tracker.events])

    def test_source_swap_logged(self):
        """An input that goes to a backup source (Dante lost, on Analog) is logged, and again
        when it is back on its first priority."""
        state = cli.State(engine.args_from({}))
        state.raw = demo.raw()
        state.model = topology.build(state.raw)
        state._publish = lambda why: setattr(state, "published", why)
        info = state.raw["unica"]["192.168.10.31"]
        now = [dict(s) for s in info["sources"]]
        now[0].update(source="Analog 1", rank=4, backup=True)
        reads = iter([now, info["sources"]])

        def read_sources(ip, outputs, user, password, heard=None):
            if ip != "192.168.10.31":
                raise OSError("no answer")
            return next(reads)
        for expect in ("warning", "info"):
            state._amp_reads = -1  # (the health read this time)
            self.assertIn("AMP-MAIN-L", state.read_amps(
                lambda ip, *a: state.raw["unica"][ip]["standby"],
                lambda ip, *a: state.raw["unica"][ip]["health"],
                read_sources=read_sources))
            event = state.monitor.tracker.events[-1]
            self.assertEqual(event["severity"], expect)
            self.assertTrue(event["text"].endswith("In 1 on priority 4: Analog 1"))


class DiscoverTest(unittest.TestCase):
    """Between scans: a device that joins goes onto the map, without scanning again."""

    def test_joins(self):
        """New devices join the map, routing changes since the scan are kept, and each is asked
        once."""
        state = cli.State(engine.args_from({}))
        state.raw = demo.raw()
        state.model = topology.build(state.raw)
        # A routing change made after the scan: kept when the map is built again.
        ids = {d["name"]: d["id"] for d in state.model["devices"]}
        action = routes.plan(state.model, ids["AMP-SUB"], "In 2", ids["FOH-CONSOLE"], "L")
        routes.apply(state.model, action)
        state.routed.append(action)
        before = len(state.model["devices"])
        read = []

        def arc_read(ip):
            """A fake Dante control read: every new device is a NEW-RIO."""
            read.append(ip)
            return {"arc_name": "NEW-RIO", "counts": {"tx": 16, "rx": 16}, "errors": []}
        joined = state.discover(arp={"192.168.10.77": "00:1d:c1:99:00:77",
                                     "192.168.10.33": "00:1d:c1:31:00:03"},  # AMP-SUB: known
                                heard=["192.168.10.200", "192.168.10.33"], read=arc_read)
        self.assertEqual(joined, ["NEW-RIO", "192.168.10.77"])
        self.assertEqual(read, ["192.168.10.200"])  # known devices are not asked
        names = {d["name"]: d for d in state.model["devices"]}
        self.assertIn("NEW-RIO", names)
        self.assertTrue(any("192.168.10.77" in d["ips"] for d in state.model["devices"]))
        self.assertEqual(len(state.model["devices"]), before + 2)
        sub = next(c for f in state.model["flows"] if f["rx_name"] == "AMP-SUB"
                   for c in f["channels"] if c["rx"] == "In 2")
        self.assertEqual(sub["tx"], "L")
        # Asked once: nothing new, nothing done.
        self.assertEqual(state.discover(arp={"192.168.10.77": "00:1d:c1:99:00:77"},
                                        heard=["192.168.10.200"], read=arc_read), [])
        self.assertEqual(read, ["192.168.10.200"])


class PauseTest(unittest.TestCase):
    """Offline: the scanner sends nothing to the network between scans."""

    def test_paused_does_nothing(self):
        from unittest import mock
        state = cli.State(engine.args_from({}))
        state.monitor.running = True
        eng = engine.LocalEngine()
        eng.state = state
        eng.pause(True)
        calls, rounds = [], []

        def sleep(_):
            rounds.append(1)
            if len(rounds) > 12:
                state.monitor.running = False
        with mock.patch.object(state, "refresh", lambda *a: calls.append("refresh")), \
                mock.patch.object(state, "discover", lambda *a: calls.append("discover")), \
                mock.patch.object(cli.time, "sleep", sleep):
            state._discovering()
        self.assertEqual(calls, [])
        eng.pause(False)
        self.assertFalse(state.monitor.paused)


class RefreshTest(unittest.TestCase):
    """Between scans: a device that says it changed is read again, and the map shows the
    change, without a rescan (as Dante Controller, Milan Manager and Hive do)."""

    def setUp(self):
        """A scanner holding the demo's scan, as if it had just scanned."""
        import copy
        self.state = cli.State(engine.args_from({}))
        self.state.raw = demo.raw()
        self.state.model = topology.build(self.state.raw)
        self.copy = copy.deepcopy

    def sub_in_1(self):
        """What AMP-SUB's In 1 takes on the map now: (transmit channel, device)."""
        sub = next(d for d in self.state.model["devices"] if d["name"] == "AMP-SUB")
        channel = next(c for c in sub["rx_channels"] if c["name"] == "In 1")
        return channel.get("tx_channel"), channel.get("tx_device")

    def test_dante_change_notice(self):
        """A Dante device's change notice: read again at once; its new subscription shows."""
        raw_sub = next(d for d in self.state.raw["devices"].values()
                       if "192.168.10.33" in d["ips"])
        info = self.copy(raw_sub["arc"])
        info["rx_channels"][0].update(tx_channel="L", tx_device="FOH-CONSOLE")
        read = []

        def arc_read(ip, port):
            """A fake Dante control read: AMP-SUB now takes FOH-CONSOLE L on In 1."""
            read.append(ip)
            return info
        self.state.monitor.tracker.mark("dante", "192.168.10.33")
        wanted = self.state.due(100.0)
        self.assertEqual(wanted, {("dante", "192.168.10.33")})  # only what changed
        self.assertEqual(self.state.refresh(wanted, read_dante=arc_read), ["AMP-SUB"])
        self.assertEqual(self.sub_in_1(), ("L", "FOH-CONSOLE"))
        # Read again with nothing different: the map is not built again.
        model = self.state.model
        self.assertEqual(self.state.refresh({("dante", "192.168.10.33")}, read_dante=arc_read),
                         [])
        self.assertIs(self.state.model, model)

    def test_traffic_rates_alone(self):
        """A status report that differs only in traffic rates (new in every heartbeat) does
        not update the map; a new error count does."""
        def report(errors, bps):
            """One device's statistics, with one port."""
            return {"192.0.2.10": {"statistics": {"ports": [
                {"rx_errors": errors, "tx_errors": 0, "speed": 1000,
                 "tx_bps": bps, "rx_bps": bps}]}}}
        self.state.raw["dante_status"] = report(0, 1000)
        tracker = self.state.monitor.tracker
        tracker.status.clear()
        tracker.status.update(report(0, 52000))
        self.assertNotIn("device status", self.state.refresh(set()))
        tracker.status.clear()
        tracker.status.update(report(3, 52000))
        self.assertIn("device status", self.state.refresh(set()))

    def test_slow_rounds(self):
        """Off by default: Dante and AVB devices are not read again on a timer."""
        self.assertFalse(engine.DEFAULTS["reread_audio"])
        self.state.args.reread_audio = False
        self.assertEqual(self.state.due(0.0), set())  # (the rounds count from here)
        self.assertNotIn(("dante", "192.168.10.33"), self.state.due(cli.AUDIO_SECONDS + 1))
        self.assertIn(("switch", "192.168.10.2"), self.state.due(cli.SWITCH_SECONDS + 1))

    def test_slow_rounds_on(self):
        """Nothing is read straight after the scan; every device is after the round time."""
        self.state.args.reread_audio = True
        self.assertEqual(self.state.due(0.0), set())
        later = self.state.due(cli.AUDIO_SECONDS + 1)
        self.assertIn(("dante", "192.168.10.33"), later)
        self.assertNotIn(("switch", "192.168.10.2"), later)
        self.assertIn(("switch", "192.168.10.2"), self.state.due(cli.SWITCH_SECONDS + 1))

    def test_switch_port_move(self):
        """A device moved to another switch port: the switch's table, read again, moves it."""
        sw = self.state.raw["switches"][0]
        new = self.copy(sw)
        mac, port = next(iter(new["fdb"].items()))
        other = next(p for p in new["ports"] if str(p) != str(port))
        new["fdb"][mac] = other
        changed = self.state.refresh({("switch", sw["ip"])},
                                     read_switch=lambda ip, community: self.copy(new))
        self.assertEqual(changed, [sw["name"]])
        self.assertEqual(self.state.raw["switches"][0]["fdb"][mac], other)

    def test_avb_unsolicited(self):
        """A Milan entity's unsolicited notification marks it to be read again."""
        from dante_mapper import avb
        t = self.state.monitor.tracker
        entity = bytes.fromhex("001b92fffe000071")
        body = struct.pack(">H", avb.CMD_SET_CONTROL | avb.UNSOLICITED) + \
            bytes(6)
        pdu = avb.control_header(avb.SUBTYPE_AECP, avb.AECP_AEM_RESPONSE, 0, 10 + len(body),
                                 entity) + bytes(8) + bytes(2) + body
        self.state.monitor.handle_avb(pdu, 0)
        self.assertEqual(t.take_changed(), {("avb", "001b92fffe000071")})
        # An answer to a controller's own question is not a change.
        body = struct.pack(">H", avb.CMD_SET_CONTROL) + bytes(6)
        pdu = avb.control_header(avb.SUBTYPE_AECP, avb.AECP_AEM_RESPONSE, 0, 10 + len(body),
                                 entity) + bytes(8) + bytes(2) + body
        self.state.monitor.handle_avb(pdu, 0)
        self.assertEqual(t.take_changed(), set())


class StatusViewTest(unittest.TestCase):
    def test_clock_ports(self):
        """A clock report's ports (state names, not dicts) pass through; the traffic rates of
        an interface report are left out."""
        status = {"192.0.2.10": {
            "clock": {"ports": ["leader", "disabled"], "role": "leader"},
            "interfaces": {"ports": [{"interface": 0, "tx_bps": 5, "rx_errors": 0}]}}}
        view = cli._status_view(status)["192.0.2.10"]
        self.assertEqual(view["clock"]["ports"], ["leader", "disabled"])
        self.assertEqual(view["interfaces"]["ports"], [{"interface": 0, "rx_errors": 0}])


class PingerTest(unittest.TestCase):
    """Map Overlays → Ping Times: replies remembered per device, shown as time and loss."""

    def test_rounds(self):
        """Rounds of pings are kept per device and shown as time and loss; gone devices are
        forgotten."""
        answers = {"10.0.0.1": [0.4, 0.5, None], "10.0.0.2": [None, None, None]}
        p = pinger.Pinger(ping=lambda ip: answers[ip].pop(0))
        p.running = True  # rounds by hand, no thread
        p.watch(["10.0.0.1", "10.0.0.2", "10.0.0.1", None])
        for _ in range(3):
            p.round()
        replies = p.snapshot()
        self.assertEqual(replies["10.0.0.1"], [0.4, 0.5, None])
        ms, loss, count = pinger.summary(replies["10.0.0.1"])
        self.assertEqual((ms, round(loss, 2), count), (None, 0.33, 3))
        # Stopped answering: red. Never answered (many devices do not): quiet.
        self.assertEqual(pinger.text(ms, loss), ("no reply", "error"))
        self.assertEqual(pinger.text(*pinger.summary(replies["10.0.0.2"])[:2]),
                         ("no reply", None))
        self.assertEqual(pinger.text(0.42, 0), ("0.4 ms", None))
        self.assertEqual(pinger.text(3, 0.2), ("3.0 ms · 20% lost", "warning"))
        self.assertEqual(pinger.text(25, 0), ("25 ms", "warning"))
        p.watch(["10.0.0.2"])  # a device gone from the map: forgotten
        self.assertEqual(list(p.snapshot()), ["10.0.0.2"])

    def test_ping_once_reads_the_time(self):
        """ping_once reads the time out of engine.ping's answer, and None when there is no
        answer."""
        from unittest import mock
        with mock.patch.object(engine, "ping", return_value=(
                True, "1 of 1 answered · 0.7 ms average, 0.7 ms slowest")):
            self.assertEqual(pinger.ping_once("10.0.0.1"), 0.7)
        with mock.patch.object(engine, "ping", return_value=(False, "no answer")):
            self.assertIsNone(pinger.ping_once("10.0.0.1"))


class LiveHeartbeatTest(unittest.TestCase):
    """The real listener, on this computer's own multicast: heard, then silent."""

    def test_heard_then_offline(self):
        """Heartbeats sent to this computer's own multicast are heard, then their silence logged."""
        import socket
        import time
        m = monitor.Monitor()
        m.watch({"devices": []}, None, [])
        try:
            time.sleep(0.4)
            sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
            sender.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, 1)
            sender.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
            try:
                for _ in range(3):
                    sender.sendto(bytes(32), (monitor.hosts.HEARTBEAT_GROUP,
                                              monitor.hosts.HEARTBEAT_PORT))
                    time.sleep(0.2)
            except OSError as err:
                self.skipTest("no multicast here: %s" % err)
            finally:
                sender.close()
            deadline = time.monotonic() + 2
            while not m.tracker.heard and time.monotonic() < deadline:
                time.sleep(0.1)
            if not m.tracker.heard:
                self.skipTest("this computer's multicast does not loop back")
            ip = next(iter(m.tracker.heard))
            deadline = time.monotonic() + monitor.HEARTBEAT_TIMEOUT + 4
            while time.monotonic() < deadline and not any(
                    e.get("state") == "offline" for e in m.events()):
                time.sleep(0.2)
            self.assertIn((ip, "offline"), [(e["source"], e.get("state")) for e in m.events()])
        finally:
            m.stop()


if __name__ == "__main__":
    unittest.main()


class RejoinTest(unittest.TestCase):
    def test_groups_joined_again_on_other_cards(self):
        """The multicast groups are joined again only when asked: other cards at a scan (the
        same cards: not joined again)."""
        from unittest import mock
        m = monitor.Monitor()
        m.running = True  # (listening: a later scan only updates the cards)
        m.interface_ips = ["192.0.2.10", "198.51.100.10"]
        sock = object()
        with mock.patch.object(monitor.netif, "rejoin_group") as rejoin:
            done = m._rejoin([(sock, "224.0.0.233")], m.joins)
            m.watch(None, ["192.0.2.10", "198.51.100.10"])  # (the same cards)
            m.watch(None, None)  # (no card chosen this time: the cards are kept)
            self.assertEqual(m._rejoin([(sock, "224.0.0.233")], done), done)
            rejoin.assert_not_called()
            m.watch(None, ["192.0.2.10"])
            m._rejoin([(sock, "224.0.0.233")], done)
            rejoin.assert_called_once_with(sock, "224.0.0.233", ["192.0.2.10"])
        m.running = False

    def test_rejoin_ignores_errors(self):
        """Joining where the membership is held, or on a card that is gone, is no error."""
        import socket
        from dante_mapper import netif
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            netif.rejoin_group(sock, "224.0.0.233", ["203.0.113.250"])
        finally:
            sock.close()
