"""L-Acoustics HTTP API (lacoustics.py): an LS10 read as a switch (ports, LLDP neighbors,
health), the reader against a stand-in device, the LLDP hook, and the map: amps placed on
their LS10 by its LLDP, and the amps' clock path tied to that LS10 (any number of LS10s)."""

import http.server
import json
import os
import sys
import threading
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from dante_mapper import cli, demo, engine, lacoustics, topology  # noqa: E402


def ls10_data(name="LS10-A", mac="00:1B:92:00:5A:10", neighbors=None, mains=True,
              gm="0x001B92FFFE000001"):
    """A made-up LS10 data model: port 3 up (an amp heard over LLDP), port 9 up with a gPTP
    error, the others down."""
    ports = []
    for n in range(1, 11):
        up = n in (3, 9)
        ports.append({"index": n, "enable": True, "error_count": 2 if n == 9 else 0,
                      "link": {"state": "up" if up else "down", "speed": "1000",
                               "duplex": "full"},
                      "status": {"report": "error" if n == 9 else ("ok" if up else "idle"),
                                 "error": "pdelay" if n == 9 else "none", "warning": "none"},
                      "rstp": {"state": "forwarding", "role": "designated"},
                      "gptp": {"capable": n != 9, "pdelay": 510 if up else 0},
                      "bandwidth": {"max": 750000, "used": 6000 if n == 3 else 0}})
    lldp = [{"chassis_id": "", "ip": "0.0.0.0", "system_desc": "", "port_desc": ""}
            for _ in range(10)]
    for port, (chassis, ip) in (neighbors or {}).items():
        lldp[port - 1] = {"chassis_id": chassis, "ip": ip, "system_desc": "LA7.16",
                          "port_desc": "AVB 1"}
    return {"info": {"name": "LS10", "firmware_version": "2.17.0.8", "serial": "1700000001",
                     "mac": mac, "unit_name": name},
            "bridge": {"port": ports, "error": False, "gptp": {"gm_id": gm}},
            "lldp": {"port": lldp},
            "power": {"status": {"mains": mains, "inp24v": False, "out24v": True,
                                 "internal": True}},
            "monitor": {"state": "READY", "error": "ok"}}


class ParseTest(unittest.TestCase):
    def test_switch(self):
        sw = lacoustics.ls10_switch("192.0.2.53", ls10_data(neighbors={
            3: ("00:1B:92:00:10:01", "192.0.2.61")}), topology.link_meters)
        self.assertEqual((sw["name"], sw["mac"], sw["read_over"]),
                         ("LS10-A", "00:1b:92:00:5a:10", "HTTP API"))
        self.assertEqual(len(sw["ports"]), 10)
        p3 = sw["ports"]["3"]
        self.assertTrue(p3["up"])
        self.assertEqual((p3["speed"], p3["duplex"]), (1000, "full"))
        self.assertEqual(p3["cable"]["source"], "gptp")
        self.assertFalse(sw["ports"]["1"]["up"])
        self.assertEqual(sw["fdb"], {"00:1b:92:00:10:01": 3})
        self.assertEqual(sw["lldp"][0]["addresses"], ["192.0.2.61"])
        sensors = {s["name"]: s for s in sw["health"]["sensors"]}
        self.assertTrue(sensors["Mains Power"]["ok"])
        self.assertTrue(sensors["24 V Input"]["ok"])  # (a backup supply: off is not a fault)
        self.assertEqual(sensors["Device State"]["text"], "Ready")

    def test_problems(self):
        # (port 9: an amp heard over LLDP, gPTP not running: a problem)
        sw = lacoustics.ls10_switch("192.0.2.53", ls10_data(mains=False, neighbors={
            9: ("00:1b:92:00:10:09", "192.0.2.69")}))
        out = lacoustics.port_problems(sw)
        self.assertIn(("error", "LS10-A Port 9: port error (gPTP peer delay too long: cable "
                                "too long, or a non-AVB switch between)"), out)
        self.assertTrue(any("Port 9: gPTP not running" in t for _, t in out))
        issues = []
        topology._check_health(dict(sw, id="ls10"), issues)
        self.assertTrue(any("Mains Power: Off" in i["text"] for i in issues))

    def test_no_gptp_toward_a_computer(self):
        """Port 9 up without gPTP and no AVB device heard on it (this computer, a switch that
        is not AVB): not a problem."""
        sw = lacoustics.ls10_switch("192.0.2.53", ls10_data())
        self.assertFalse([t for _, t in lacoustics.port_problems(sw) if "gPTP not" in t])


class _Handler(http.server.BaseHTTPRequestHandler):
    data = {}
    refuse = False

    def do_GET(self):
        if self.refuse:
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Digest realm="api", nonce="abc", qop="auth"')
            self.end_headers()
            return
        node = self.data
        for part in [p for p in self.path.split("/")[2:] if p]:
            node = node[part]
        body = json.dumps(node).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass


class ControlTest(unittest.TestCase):
    """The Controls page's changes, sent over the HTTP API, and the amplifier kept read."""

    def serve(self):
        posted = []

        class H(_Handler):
            data = amp_data()

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                posted.append((self.path, json.loads(self.rfile.read(length))))
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")
        server = http.server.HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_address[1], posted

    def test_changes(self):
        self.assertEqual(lacoustics.change("Output 2 Gain", "-3.5 dB"),
                         ("/api/control/dsp/output/2/gain", -3.5))
        self.assertEqual(lacoustics.change("Output 13 Mute", "On"),
                         ("/api/control/dsp/output/13/mute", True))
        self.assertEqual(lacoustics.change("Output 1 Polarity", "Off"),
                         ("/api/control/dsp/output/1/invert", False))
        self.assertEqual(lacoustics.change("Output 4 Delay", "480 smp"),
                         ("/api/control/dsp/output/4/delay", 480))
        self.assertEqual(lacoustics.change("Standby", "On"), ("/api/power/standby", True))
        self.assertEqual(lacoustics.change("Identify", "On"), ("/api/hmi/identify", True))
        for label, value in (("Output 1 Gain", "+20 dB"), ("Output 1 Volume", "800"),
                             ("Output 1 Name", "x")):
            with self.assertRaises(ValueError):
                lacoustics.change(label, value)

    def test_send_and_values(self):
        port, posted = self.serve()
        lacoustics.send("127.0.0.1", "Output 2 Mute", "On", port=port)
        self.assertEqual(posted, [("/api/control/dsp/output/2/mute", True)])
        reading = lacoustics.amp_reading("192.0.2.70", amp_data(mute=True))
        values = lacoustics.values(reading)
        self.assertEqual(values["Output 1 Mute"], "On")
        self.assertTrue(values["Output 1 Gain"].endswith(" dB"))
        self.assertEqual(lacoustics.change_text("Output 1 Mute", "Off", "On"),
                         "Output 1 Mute: Off → On")

    @unittest.skipUnless(os.environ.get("QT_QPA_PLATFORM") or sys.platform != "linux",
                         "needs a display")
    def test_controls_section(self):
        """An amplifier read over its HTTP API: Controls first in Config, its page of strips."""
        from PySide6.QtWidgets import QApplication
        from dante_mapper.gui import switches
        from dante_mapper.gui.lacousticsview import LAcousticsPage
        QApplication.instance() or QApplication([])
        reading = lacoustics.amp_reading("192.0.2.70", amp_data())
        d = {"id": "amp", "name": "AMP-A", "kind": "avb", "ips": ["192.0.2.70"], "macs": [],
             "attachments": [], "lacoustics": reading}
        sections = switches.device_sections(d)
        names = [x["name"] for x in sections]
        self.assertLess(names.index("Controls"), names.index("Amplifier"))
        self.assertLess(names.index("Controls"), names.index("Health"))
        self.assertLess(names.index("Health"), names.index("Amplifier"))
        health = [[c[0] for c in row] for row in sections[names.index("Health")]["rows"]]
        self.assertIn("Temperature", [row[0] for row in health])
        self.assertIn("Output 1", [row[0] for row in health])
        page = sections[names.index("Controls")]["view"](None)
        self.assertIsInstance(page, LAcousticsPage)
        self.assertIn("Output 1 Gain", page.controls)

    def test_live(self):
        port, _ = self.serve()
        got = threading.Event()
        readings = []

        def callback(r):
            readings.append(r)
            if len(readings) >= 3:
                got.set()
        live = lacoustics.Live("127.0.0.1", [], callback, every=0.05, port=port)
        live.start()
        self.assertTrue(got.wait(5))
        live.stop()
        self.assertTrue(readings[-1]["outputs"])


@unittest.skipUnless(os.environ.get("QT_QPA_PLATFORM") or sys.platform != "linux",
                     "needs a display")
class SettingsPageTest(unittest.TestCase):
    """Config → an L-Acoustics device → Settings and Actions: a change checked, asked about
    when risky, sent; Undo Last Send puts back the value from before."""

    def setUp(self):
        from unittest import mock
        from PySide6.QtWidgets import QApplication, QTableView
        from dante_mapper.gui import lacousticssettings, switches
        self.app = QApplication.instance() or QApplication([])

        def table(model):
            view = QTableView()
            view.setModel(model)
            return view
        self.page = switches.SwitchesPage(table)
        self.posted = []
        patch = mock.patch.object(lacoustics, "post", lambda ip, path, body, *a, **k:
                                  self.posted.append((path, body)))
        patch.start()
        self.addCleanup(patch.stop)
        data = amp_data()
        data["info"]["name"] = "LA12X"
        data["input"] = {"source": {"select": "network"}}
        data["network"] = {"redundancy": {"select": True}}
        lacousticssettings.CACHE["192.0.2.70"] = data
        self.addCleanup(lacousticssettings.CACHE.pop, "192.0.2.70", None)
        self.target = {"id": "amp", "name": "AMP-A", "ips": ["192.0.2.70"],
                       "lacoustics": {"ip": "192.0.2.70"}}
        self.page.shown_device = self.target
        self.page.allow_changes = True
        self.page.view = lacousticssettings.LAcousticsSettingsPage(data, editable=True,
                                                                   area="Inputs")

    def wait(self, n):
        import time
        end = time.monotonic() + 5
        while len(self.posted) < n and time.monotonic() < end:
            self.app.processEvents()
            time.sleep(0.01)
        for _ in range(20):
            self.app.processEvents()

    def test_set_and_undo(self):
        self.page._la_set(self.target, "/input/source/select", "xlr")
        self.wait(1)
        self.assertEqual(self.posted, [("/api/input/source/select", "xlr")])
        self.assertTrue(self.page.gs_note["amp"][0].startswith("Sent: "))
        self.page._undo_last_send()
        self.wait(2)
        self.assertEqual(self.posted[-1], ("/api/input/source/select", "network"))

    def test_checked_and_asked(self):
        self.page._la_set(self.target, "/input/source/select", "nowhere")
        self.assertIn("not one of", self.page.gs_note["amp"][0])
        self.page._confirm = lambda what, why: False  # (asked first: Cancel)
        self.page._la_set(self.target, "/network/redundancy/select", "Off")
        self.page._la_run(self.target, "/power/reboot", True)
        self.wait(0)
        self.assertEqual(self.posted, [])
        self.page._confirm = lambda what, why: True
        self.page._la_run(self.target, "/configuration/load", 3)
        self.wait(1)
        self.assertEqual(self.posted, [("/api/configuration/load", 3)])

    def test_p1_strips(self):
        """A P1's Controls: a strip per input and output from its data model; a change is
        sent by its path, as a setting's."""
        from dante_mapper.gui.lacousticssettings import LAcousticsStripsPage

        def ch(n, **extra):
            return [dict({"index": i, "name": "", "mute": False, "polarity": "NORMAL",
                          "gain": 0.0}, **extra) for i in range(1, n + 1)]
        data = {"info": {"name": "P1"},
                "input": {"settings": {"avb": ch(2), "mic": ch(1, preamp_gain="24dB")}},
                "output": {"settings": {"ana": ch(2, mux="AVB_1")}},
                "level": {"avb": {"input": [{"index": 1, "peak": -12.0}]}}}
        page = LAcousticsStripsPage(data, editable=True)
        self.assertIn("/input/settings/avb/2/gain", page.entries)
        self.assertIn("/input/settings/mic/1/preamp_gain", page.entries)
        self.assertIn("/output/settings/ana/1/mux", page.entries)
        self.assertEqual(page.meters["/level/avb/input/1/peak"].level, -12.0)
        got = []
        page.changed.connect(lambda path, text: got.append((path, text)))
        page.editors["/output/settings/ana/2/polarity"].setChecked(True)
        self.assertEqual(got, [("/output/settings/ana/2/polarity", "INVERTED")])
        self.assertEqual(lacoustics.parse(page.entries[got[0][0]], got[0][1]), "INVERTED")


class PresetTest(unittest.TestCase):
    def test_preset_names(self):
        """The active preset by number and name from the library; 0: none loaded."""
        data = amp_data()
        data["configuration"] = {"active": {"index": 3, "modified": True},
                                 "library": [{"index": 1, "name": "", "used": False},
                                             {"index": 3, "name": "MAIN", "used": True}]}
        r = lacoustics.amp_reading("192.0.2.70", data)
        self.assertEqual(lacoustics.preset_text(r), "3 · MAIN (modified)")
        self.assertEqual(lacoustics.preset_choices(data), [(1, "1 (empty)"), (3, "3 · MAIN")])
        data["configuration"]["active"] = {"index": 0}
        r = lacoustics.amp_reading("192.0.2.70", data)
        self.assertEqual(lacoustics.preset_text(r), "None loaded")


class StaleLldpTest(unittest.TestCase):
    def test_down_port_entry_ignored(self):
        """An LLDP entry on a port whose link is down is left over: not a neighbor."""
        sw = lacoustics.ls10_switch("192.0.2.53", ls10_data(
            "LS10-A", "00:1b:92:00:5a:10", {3: ("00:1b:92:00:40:10", "192.0.2.101"),
                                            5: ("00:1b:92:00:40:20", "192.0.2.102")}))
        self.assertEqual([n["local_if"] for n in sw["lldp"]], [3])
        self.assertNotIn("00:1b:92:00:40:20", sw["fdb"])


class ReaderTest(unittest.TestCase):
    def serve(self, refuse=False):
        handler = type("H", (_Handler,), {"data": ls10_data(), "refuse": refuse})
        server = http.server.HTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_address[1]

    def test_read(self):
        port = self.serve()
        data, login = lacoustics.read("127.0.0.1", lacoustics.FACTORY_LOGINS, port=port)
        self.assertIsNone(login)  # (authentication off: no login needed)
        self.assertTrue(lacoustics.is_switch(data))
        self.assertEqual(lacoustics.get("127.0.0.1", "/api/info/name", port=port), "LS10")

    def test_refused(self):
        port = self.serve(refuse=True)
        with self.assertRaises(lacoustics.LAcousticsError) as err:
            lacoustics.read("127.0.0.1", [("admin", "wrong")], timeout=1.0, port=port)
        self.assertIn("login refused", str(err.exception))

    def test_logins(self):
        tries = topology.lacoustics_logins(
            [{"kind": "lacoustics", "ip": "192.0.2.53", "user": "tech",
              "password": "made-up"}], "192.0.2.53")
        self.assertEqual(tries[:2], list(lacoustics.FACTORY_LOGINS))
        self.assertIn(("tech", "made-up"), tries)
        from dante_mapper import company, logins
        self.assertIn("lacoustics", logins.KINDS)
        self.assertIn("lacoustics", company.LOGIN_KINDS)


class HeardTest(unittest.TestCase):
    def test_ls10_heard_over_lldp(self):
        state = cli.State(engine.args_from({}))
        raw = {"switches": [], "switch_errors": {"192.0.2.53": "no answer"}}
        heard = {"chassis_mac": "00:1b:92:00:5a:10", "platform": "LS10"}

        def read(ip):
            return lacoustics.ls10_switch(ip, ls10_data())
        self.assertTrue(state._heard_lacoustics(raw, heard, ["192.0.2.53"], read))
        self.assertEqual(raw["switches"][0]["name"], "LS10-A")
        self.assertNotIn("192.0.2.53", raw["switch_errors"])
        self.assertFalse(state._heard_lacoustics(raw, {"chassis_mac": "28:94:01:00:00:01",
                                                       "platform": "M4250"}, ["192.0.2.9"]))


class RereadTest(unittest.TestCase):
    def test_reread_after_scan(self):
        """After a scan, the switches last heard over LLDP are read again."""
        state = cli.State(engine.args_from({}))
        raw = {"neighbors": {"en16": {"address": "192.0.2.53", "chassis_mac":
                                      "00:1b:92:00:5a:10"}}}
        state.raw, state.scanning = raw, False
        seen = []
        state.read_heard = lambda heard: seen.append(heard)
        state._reread_heard(raw)
        self.assertEqual(seen, [raw["neighbors"]])


class MapTest(unittest.TestCase):
    def raw(self, two=False):
        raw = demo.raw()
        raw["switches"] = []
        # (two different amps: the demo's MILAN-AMP-1 is one amp on two networks)
        amps = [e for e in raw["avb"]["entities"]
                if e["entity_name"] in ("LA12X-SIDEFILL", "LA7.16-FRONTFILL")]
        clock = {}
        for n, amp in enumerate(amps[:2]):
            ls10 = "001b92fffe00abc%d" % (n if two else 0)  # (each LS10's own clock identity)
            amp["as_path"] = ["0011220000ff0003", ls10]
            clock[amp["entity_name"]] = ls10
        a, b = amps[0], amps[1]
        if two:  # two LS10s, each with one amp heard over LLDP
            raw["switches"].append(lacoustics.ls10_switch("192.0.2.53", ls10_data(
                "LS10-A", "00:1b:92:00:5a:10", {3: (a["mac"], "")})))
            raw["switches"].append(lacoustics.ls10_switch("192.0.2.54", ls10_data(
                "LS10-B", "00:1b:92:00:8b:10", {3: (b["mac"], "")})))
        else:  # one LS10, only amp A heard over LLDP; B (no LLDP) has the same clock path
            raw["switches"].append(lacoustics.ls10_switch("192.0.2.53", ls10_data(
                "LS10-A", "00:1b:92:00:5a:10", {3: (a["mac"], "")})))
        return raw, a, b

    def switch_of(self, model, name):
        d = next(d for d in model["devices"] if d["name"] == name)
        sw = {s["id"]: s["name"] for s in model["switches"]}
        return [(sw.get(a["switch"]), a.get("if")) for a in d["attachments"]]

    def test_one_ls10(self):
        raw, a, b = self.raw()
        model = topology.build(raw)
        self.assertEqual(self.switch_of(model, a["entity_name"]), [("LS10-A", 3)])
        self.assertEqual(self.switch_of(model, b["entity_name"]), [("LS10-A", None)])
        self.assertFalse([d for d in model["devices"] if d["id"].startswith("avb-bridge-")])

    def test_port_mac_is_the_amp(self):
        """The LS10's LLDP names the amp by its built-in switch port's MAC (next to its own) and
        its model only: that is the amp already on the map, on that port, with no second
        "LA12X" device."""
        raw, a, b = self.raw()
        # (the demo's amps have consecutive MACs: these two are apart, as real amps are)
        a["mac"], b["mac"] = "00:1b:92:00:40:10", "00:1b:92:00:60:20"
        port_mac = "00:1b:92:00:40:12"  # (amp A's built-in switch port)
        raw["switches"][0] = lacoustics.ls10_switch("192.0.2.53", ls10_data(
            "LS10-A", "00:1b:92:00:5a:10", {3: (port_mac, "")}))
        model = topology.build(raw)
        self.assertEqual(self.switch_of(model, a["entity_name"]), [("LS10-A", 3)])
        self.assertEqual(self.switch_of(model, b["entity_name"]), [("LS10-A", None)])
        self.assertFalse([d for d in model["devices"] if d["name"] == "LA7.16"])
        self.assertFalse([d for d in model["devices"] if d["id"] == "mac-" + port_mac.replace(
            ":", "")])

    def test_two_ls10s(self):
        raw, a, b = self.raw(two=True)
        model = topology.build(raw)
        self.assertEqual(self.switch_of(model, a["entity_name"]), [("LS10-A", 3)])
        self.assertEqual(self.switch_of(model, b["entity_name"]), [("LS10-B", 3)])
        self.assertFalse([d for d in model["devices"] if d["id"].startswith("avb-bridge-")])

    def test_behind_unread_ls10(self):
        """A read switch (an M4250) puts both amps on port 1 by its MAC table, where it hears
        an LS10 over LLDP that this computer cannot read: the LS10 from the amps' clock path
        is on port 1, the amps under it."""
        raw, a, b = self.raw()
        for amp in (a, b):  # (the core switch is not an AVB switch: not on the clock path)
            amp["as_path"] = amp["as_path"][1:]
        raw["switches"] = [{
            "ip": "192.0.2.100", "name": "SW-CORE", "descr": "Managed switch",
            "mac": "28:94:01:00:00:2e",
            "ports": {i: {"name": "0/%d" % i, "speed": 1000, "up": True, "in_errors": 0}
                      for i in range(1, 9)},
            "fdb": {a["mac"]: 1, b["mac"]: 1, "00:1b:92:00:5a:10": 1},
            "lldp": [{"local_if": 1, "chassis": "00:1b:92:00:5a:10", "port": "1",
                      "sys_name": "LS10", "addresses": ["192.0.2.53"]}]}]
        model = topology.build(raw)
        bridge = next(d for d in model["devices"] if d["name"] == "LS10")
        self.assertEqual(bridge.get("gear_role"), "Switch")
        self.assertFalse([d for d in model["devices"] if d["id"].startswith("avb-bridge-")])
        self.assertEqual([(x["switch"], x["if"]) for x in bridge["attachments"]],
                         [(model["switches"][0]["id"], 1)])
        for amp in (a, b):
            d = next(d for d in model["devices"] if d["name"] == amp["entity_name"])
            self.assertEqual(d["attachments"], [])
            self.assertEqual(d.get("behind"), bridge["id"])

    def test_read_switch_on_top(self):
        """Two AVB switches found on the read switch's port 1 (one behind the other): the read
        switch is the top of the map, not the AVB switch with the most links."""
        from dante_mapper import layout
        raw, a, b = self.raw()
        a["as_path"], b["as_path"] = ["001b92fffe00abc0"], ["001b92fffe00abc0",
                                                            "001b92fffe00bcd0"]
        raw["switches"] = [{
            "ip": "192.0.2.100", "name": "SW-CORE", "descr": "Managed switch",
            "mac": "28:94:01:00:00:2e",
            "ports": {i: {"name": "0/%d" % i, "speed": 1000, "up": True, "in_errors": 0}
                      for i in range(1, 9)},
            "fdb": {a["mac"]: 1, b["mac"]: 1, "00:1b:92:00:5a:10": 1},
            "lldp": [{"local_if": 1, "chassis": "00:1b:92:00:5a:10", "port": "1",
                      "sys_name": "LS10", "addresses": ["192.0.2.53"]}]}]
        model = topology.build(raw)
        # (two AVB switches on the port's clock paths: which one the LS10 heard on the port
        # is, is not known; it is not taken to be either)
        ls10 = next(d for d in model["devices"] if d["name"] == "LS10")
        self.assertNotEqual(ls10.get("gear_role"), "Switch")
        self.assertEqual(len([d for d in model["devices"]
                              if d["id"].startswith("avb-bridge-")]), 2)
        lay = layout.build(model)
        core = next(h for h in lay.hubs if h.data["name"] == "SW-CORE")
        found = [h for h in lay.hubs if h.data["name"].startswith(("AVB switch", "LS10"))]
        self.assertTrue(found)
        self.assertTrue(all(core.rect.y < h.rect.y for h in found))

    def test_switch_read_twice(self):
        """An LS10 read twice in one scan: one switch, its problems listed once."""
        raw, a, b = self.raw()
        raw["switches"].append(dict(raw["switches"][0]))
        model = topology.build(raw)
        self.assertEqual([s["name"] for s in model["switches"]], ["LS10-A"])
        texts = [i["text"] for i in model["issues"]]
        self.assertEqual(len(texts), len(set(texts)))

    def test_no_supply_fault_in_standby(self):
        data = amp_data(smps=False)
        data["power"]["standby"] = True
        r = lacoustics.amp_reading("192.0.2.70", data)
        self.assertTrue(r["standby"])
        self.assertFalse([t for _, t in lacoustics.amp_problems("AMP-A", r)
                          if "power supply" in t])

    def test_amp_named_by_its_reading(self):
        """An amp read over its HTTP API that AVB did not find (named "L-Acoustics (address)"
        from its MAC): named and typed from its reading."""
        raw, a, b = self.raw()
        raw["arp"]["192.0.2.103"] = "00:1b:92:00:71:30"
        reading = lacoustics.amp_reading("192.0.2.103", amp_data())
        raw["lacoustics"] = {"192.0.2.103": reading}
        model = topology.build(raw)
        d = next(d for d in model["devices"] if "192.0.2.103" in (d.get("ips") or []))
        self.assertEqual(d["name"], reading["name"])
        self.assertNotEqual(d["kind"], "other")

    def test_amp_named_by_model_over_lldp(self):
        """An amp an LS10 heard over LLDP ("LA12X", its model alone) and read over its HTTP
        API: named from its reading."""
        raw, a, b = self.raw()
        raw["switches"] = [lacoustics.ls10_switch("192.0.2.53", ls10_data(
            "LS10-A", "00:1b:92:00:5a:10", {3: ("00:1b:92:00:71:40", "192.0.2.104")}))]
        raw["switches"][0]["lldp"][0]["sys_name"] = "LA12X"
        reading = lacoustics.amp_reading("192.0.2.104", amp_data())
        raw["lacoustics"] = {"192.0.2.104": reading}
        model = topology.build(raw)
        d = next(d for d in model["devices"] if "192.0.2.104" in (d.get("ips") or []))
        self.assertEqual(d["name"], reading["name"])

    def chain(self, core=True):
        """A core switch read over SNMP (port 1 to LS10-A), LS10-A (the gPTP grandmaster) and
        LS10-B under it; or the LS10s alone."""
        raw, a, b = self.raw()
        macs = ("00:1b:92:00:aa:10", "00:1b:92:00:bb:10")
        gm = "0x001B92FFFE00AA10"  # (LS10-A's own clock identity)
        first = {3: (macs[1], "192.0.2.52")}
        if core:
            first[9] = ("28:94:01:00:00:2e", "192.0.2.100")
        raw["switches"] = [
            lacoustics.ls10_switch("192.0.2.51", ls10_data("LS10-A", macs[0], first, gm=gm)),
            lacoustics.ls10_switch("192.0.2.52", ls10_data("LS10-B", macs[1], {
                9: (macs[0], "192.0.2.51")}, gm=gm))]
        if core:
            raw["switches"].insert(0, {
                "ip": "192.0.2.100", "name": "SW-CORE", "descr": "Managed switch",
                "mac": "28:94:01:00:00:2e",
                "ports": {i: {"name": "0/%d" % i, "speed": 1000, "up": True, "in_errors": 0}
                          for i in range(1, 9)},
                "fdb": {macs[0]: 1},
                "lldp": [{"local_if": 1, "chassis": macs[0], "port": "9", "sys_name": "LS10",
                          "addresses": ["192.0.2.51"]}]})
        from dante_mapper import layout
        model = topology.build(raw)
        return model, {h.data["name"]: h for h in layout.build(model).hubs}

    def test_lead_switch_on_top(self):
        """The core switch on top, the grandmaster LS10 beside it (in line), LS10-B under the
        grandmaster."""
        model, hubs = self.chain()
        self.assertTrue(next(s for s in model["switches"]
                             if s["name"] == "LS10-A")["gptp_grandmaster"])
        core, gm, other = hubs["SW-CORE"], hubs["LS10-A"], hubs["LS10-B"]
        self.assertEqual(core.rect.y, gm.rect.y)
        self.assertGreater(gm.rect.x, core.rect.x)
        self.assertGreater(other.rect.y, gm.rect.y)
        self.assertIs(other.parent, gm)

    def test_grandmaster_on_top_without_a_lead_switch(self):
        model, hubs = self.chain(core=False)
        self.assertLess(hubs["LS10-A"].rect.y, hubs["LS10-B"].rect.y)

    def test_this_computer_on_ls10_port(self):
        """This computer's card hears an LS10 (read over its HTTP API) on port 3 over LLDP;
        the LS10's table does not list the card (macOS sends no LLDP): the card is on port 3."""
        raw, a, b = self.raw()
        raw["interfaces"] = [{"name": "en17", "ip": "192.0.2.130", "netmask": "255.255.255.0",
                              "mac": "a4:83:e7:00:00:17"},
                             {"name": "vlan5", "ip": "198.51.100.130",
                              "netmask": "255.255.255.0", "mac": "a4:83:e7:00:00:17"}]
        raw["switches"] = [lacoustics.ls10_switch("192.0.2.53", ls10_data(
            "LS10-A", "00:1b:92:00:5a:10", {}))]
        # (its port ID a MAC, its number in the port description)
        raw["neighbors"] = {"en17": {"protocol": "LLDP", "name": "LS10-A", "port_descr": "3",
                                     "port": "00:1b:92:00:5a:13",
                                     "address": "192.0.2.53", "addresses": ["192.0.2.53"],
                                     "chassis_mac": "00:1b:92:00:5a:10"}}
        model = topology.build(raw)
        # (a device reached through en17 that no table lists: on that LS10, its port unknown)
        raw["arp"]["192.0.2.254"] = "48:21:0b:00:00:26"
        raw["arp_cards"] = {"192.0.2.254": "en17"}
        model = topology.build(raw)
        other = next(d for d in model["devices"] if "192.0.2.254" in (d.get("ips") or []))
        self.assertEqual([(x["switch"], x["port"]) for x in other["attachments"]],
                         [("sw-192-0-2-53", "Port unknown")])
        for card in ("en17", "vlan5"):  # (vlan5 on en17: the same port)
            mine = next(d for d in model["devices"] if d.get("card") == card)
            self.assertEqual([(x["switch"], x["if"]) for x in mine["attachments"]],
                             [("sw-192-0-2-53", 3)], card)

    def test_reached_through_card_keeps_its_ls10(self):
        """Both amps answer through en17 (on LS10-A): each still on the LS10 whose LLDP table
        lists it, not on LS10-A with its port unknown."""
        raw, a, b = self.raw(two=True)
        raw["interfaces"] = [{"name": "en17", "ip": "192.0.2.130", "netmask": "255.255.255.0",
                              "mac": "a4:83:e7:00:00:17"}]
        raw["neighbors"] = {"en17": {"protocol": "LLDP", "name": "LS10-A", "port": "9",
                                     "address": "192.0.2.53", "addresses": ["192.0.2.53"],
                                     "chassis_mac": "00:1b:92:00:5a:10"}}
        raw["arp"]["192.0.2.101"], raw["arp"]["192.0.2.102"] = a["mac"], b["mac"]
        raw["arp_cards"] = {"192.0.2.101": "en17", "192.0.2.102": "en17"}
        model = topology.build(raw)
        self.assertEqual(self.switch_of(model, a["entity_name"]), [("LS10-A", 3)])
        self.assertEqual(self.switch_of(model, b["entity_name"]), [("LS10-B", 3)])


class UnreadTest(unittest.TestCase):
    """An L-Acoustics device not read over its HTTP API has a Config page that says why."""

    def test_why(self):
        from dante_mapper.gui import switches
        raw, a, b = MapTest().raw()
        raw["switches"] = []
        raw["arp"]["192.0.2.71"] = "00:1b:92:00:71:10"
        raw["lacoustics_failed"] = {"192.0.2.71": "timed out"}
        model = topology.build(raw)
        failed = next(d for d in model["devices"] if "192.0.2.71" in (d.get("ips") or []))
        self.assertIn("timed out", failed["lacoustics_unread"])
        self.assertTrue(switches.config_has(model, failed["id"]))
        self.assertIn("timed out", switches.unread_html(model, failed))
        amp = next(d for d in model["devices"] if d["name"] == a["entity_name"])
        self.assertTrue(amp.get("lacoustics_unread"))
        self.assertIn(amp, switches.unread_devices(model))


class ScanTest(unittest.TestCase):
    """The scan reads each L-Acoustics address it can find: from the ARP table, from a read
    switch's LLDP table, and from each LS10 read in turn (the chain of LS10s and amps)."""

    def test_follows_lldp(self):
        raw = {"arp": {}, "switches": [{
            "ip": "192.0.2.100", "name": "SW-CORE", "mac": "28:94:01:00:00:2e", "ports": {},
            "fdb": {}, "lldp": [{"local_if": 1, "chassis": "00:1b:92:00:5a:10",
                                 "sys_name": "LS10", "addresses": ["192.0.2.53"]}]}]}
        ls10 = lacoustics.ls10_switch("192.0.2.53", ls10_data(
            "LS10-A", "00:1b:92:00:5a:10", {9: ("00:1b:92:00:5b:10", "192.0.2.54"),
                                            3: ("00:1b:92:00:40:10", "192.0.2.101")}))
        asked, said = [], []

        def read(ip):
            asked.append(ip)
            if ip == "192.0.2.53":
                return ls10, None
            if ip == "192.0.2.101":
                return None, lacoustics.amp_reading(ip, amp_data())
            raise lacoustics.LAcousticsError("no answer")
        topology._read_lacoustics(raw, [], said.append, read=read)
        self.assertEqual(asked, ["192.0.2.53", "192.0.2.101", "192.0.2.54"])
        self.assertIn(ls10, raw["switches"])
        self.assertIn("192.0.2.101", raw["lacoustics"])
        self.assertTrue(any("192.0.2.54" in line and "no answer" in line for line in said))
        self.assertNotIn("192.0.2.54", raw.get("lacoustics_errors") or {})

    def test_known_addresses(self):
        """An address read in an earlier scan is asked again, though in no table now; the
        scanner keeps the last map's L-Acoustics addresses."""
        asked = []

        def read(ip):
            asked.append(ip)
            raise lacoustics.LAcousticsError("no answer")
        topology._read_lacoustics({"arp": {}}, [], lambda _: None, read=read,
                                  known=["192.0.2.70"])
        self.assertEqual(asked, ["192.0.2.70"])
        scanner = cli.State.__new__(cli.State)
        scanner.model = {"switches": [{"ip": "192.0.2.53", "read_over": "HTTP API"},
                                      {"ip": "192.0.2.100", "read_over": "SNMP"}],
                         "devices": [{"ips": ["192.0.2.101"], "lacoustics": {"model": "LA12X"}},
                                     {"ips": ["192.0.2.102"], "lacoustics_unread": "no answer"},
                                     {"ips": ["192.0.2.9"]}]}
        self.assertEqual(scanner._lacoustics_known(),
                         ["192.0.2.101", "192.0.2.102", "192.0.2.53"])
        scanner.model = {}
        self.assertIn("192.0.2.53", scanner._lacoustics_known())  # (kept)


def amp_data(mute=False, clip=False, smps=True):
    """A made-up LA12X data model: 4 outputs, output 2 over temperature, two streams with the
    secondary of stream 1 in a reservation fault."""
    outputs = [{"index": n, "state": "ok", "clip": clip and n == 1, "limit": False,
                "temperature_state": "over" if n == 2 else "ok",
                "errors": {"over_temp": n == 2, "short_circuit": False}} for n in range(1, 5)]
    control = [{"index": n, "mute": mute and n == 1, "gain": -3.0, "delay": 48, "volume": 600,
                "invert": False} for n in range(1, 5)]
    return {"info": {"name": "LA12X", "firmware_version": "2.17.0.8", "serial": "1600000001",
                     "mac": "00:1b:92:00:40:10", "unit_name": "AMP-A",
                     "avdecc_entity_id": "0x001b92fffe004010"},
            "monitor": {"state": "READY", "error": "ok", "temperature": 41,
                        "fuse_protect": "ok", "output": outputs},
            "power": {"standby": False, "status": {"smps": smps}},
            "control": {"dsp": {"output": control}},
            "level": {"dsp": {"input": [{"index": 1, "peak": -18.5}],
                              "output": [{"index": n, "peak": -20.0} for n in range(1, 5)]}},
            "clock": {"source": {"type": "avb", "status": "locked", "locked": True}},
            "ptp": {"primary": {"gm_id": "0x001B92FFFE000001"}},
            "network": {"redundancy": {"active": True}},
            "avb": {"input": {"audio_stream": [
                {"index": 1, "status": "WARNING",
                 "primary": {"state": "CONNECTED", "status": {"error": "NONE"}},
                 "secondary": {"state": "ERROR", "status": {"error": "RESERVATION"}}}]}},
            "configuration": {"active": {"index": 3}}, "layout": {"active": {"name": "KARA"}}}


class AmpTest(unittest.TestCase):
    def test_reading_and_problems(self):
        r = lacoustics.amp_reading("192.0.2.70", amp_data())
        self.assertEqual((r["model"], r["name"], r["preset"], r["layout"]),
                         ("LA12X", "AMP-A", 3, "KARA"))
        self.assertEqual(len(r["outputs"]), 4)
        self.assertEqual(r["outputs"][1]["errors"], ["over temperature"])
        self.assertEqual(r["outputs"][0]["gain"], -3.0)
        self.assertEqual(r["meters"]["outputs"], [-20.0] * 4)
        out = lacoustics.amp_problems("AMP-A", r)
        self.assertIn(("error", "AMP-A output 2: over temperature"), out)
        self.assertIn(("error", "AMP-A output 2: over temperature"), out)
        self.assertFalse([t for _, t in out if t.endswith("temperature over")])  # (once)
        self.assertIn(("warning", "AMP-A: stream input 1 secondary: bandwidth reservation "
                                  "fault"), out)
        bad = lacoustics.amp_reading("192.0.2.70", amp_data(smps=False))
        self.assertIn(("error", "AMP-A: power supply fault"),
                      lacoustics.amp_problems("AMP-A", bad))

    def test_changes(self):
        old = lacoustics.amp_reading("192.0.2.70", amp_data())
        new = lacoustics.amp_reading("192.0.2.70", amp_data(mute=True, smps=False))
        out = lacoustics.amp_changes("AMP-A", old, new)
        self.assertIn(("info", "AMP-A: output 1 muted"), out)
        self.assertIn(("error", "AMP-A: power supply fault"), out)
        self.assertIn(("info", "AMP-A: power supply fault cleared"),
                      lacoustics.amp_changes("AMP-A", new, old))

    def test_on_the_map_and_in_config(self):
        from dante_mapper.gui import switches
        raw = demo.raw()
        amp = next(e for e in raw["avb"]["entities"] if e["entity_name"] == "LA12X-SIDEFILL")
        data = amp_data()
        data["info"]["avdecc_entity_id"] = "0x" + amp["entity_id"]
        raw["lacoustics"] = {"192.0.2.70": lacoustics.amp_reading("192.0.2.70", data)}
        model = topology.build(raw)
        d = next(x for x in model["devices"] if x["name"] == "LA12X-SIDEFILL")
        self.assertEqual(d["lacoustics"]["layout"], "KARA")
        self.assertTrue(any(i["text"] == "LA12X-SIDEFILL output 2: over temperature" and
                            i.get("device") == d["id"] for i in model["issues"]))
        self.assertIn((d, "L-Acoustics"), switches.config_devices(model))
        names = [s["name"] for s in switches.device_sections(d, model)]
        for name in ("Amplifier", "Outputs", "Streams"):
            self.assertIn(name, names)

    def test_logged_every_30_s(self):
        state = cli.State(engine.args_from({}))
        old = lacoustics.amp_reading("192.0.2.70", amp_data())
        state.raw = {"lacoustics": {"192.0.2.70": old}}
        state._amp_reads = 0
        new = lacoustics.amp_reading("192.0.2.70", amp_data(mute=True))
        changed = state.read_lacoustics_amps({"192.0.2.70": "AMP-A"}, {"192.0.2.70": "a"},
                                             lambda ip: new)
        self.assertEqual(changed, ["AMP-A"])
        self.assertIs(state.raw["lacoustics"]["192.0.2.70"], new)


class NetworkTest(unittest.TestCase):
    """Primary and secondary LS10s on one management subnet: told apart by the gPTP
    grandmaster they follow (the amps' secondary one) and the amps' own ports."""

    def raw(self):
        raw = demo.raw()
        raw["switches"] = []
        raw["interfaces"] = [{"name": "en16", "ip": "192.0.2.10", "netmask": "255.255.255.0",
                              "mac": "a4:83:e7:00:00:16"}]
        amp = next(e for e in raw["avb"]["entities"] if e["entity_name"] == "LA12X-SIDEFILL")
        amp["mac"] = "00:1b:92:00:40:10"
        raw["switches"] = [
            lacoustics.ls10_switch("192.0.2.53", ls10_data(
                "LS10-PRI", "00:1b:92:00:5a:10", {3: ("00:1b:92:00:40:12", "")},
                gm="0x001B92FFFE00AAAA")),
            lacoustics.ls10_switch("192.0.2.52", ls10_data(
                "LS10-SEC", "00:1b:92:00:6b:20", {3: ("00:1b:92:00:40:13", "")},
                gm="0x001B92FFFE00BBBB"))]
        data = amp_data()
        data["info"]["mac"] = amp["mac"]
        data["info"]["avdecc_entity_id"] = "0x" + amp["entity_id"]
        data["ptp"] = {"primary": {"gm_id": "0x001B92FFFE00AAAA"},
                       "secondary": {"gm_id": "0x001B92FFFE00BBBB"}}
        raw["lacoustics"] = {"192.0.2.70": lacoustics.amp_reading("192.0.2.70", data)}
        return raw, amp

    def test_split_by_grandmaster(self):
        raw, amp = self.raw()
        model = topology.build(raw)
        nets = {s["name"]: s["network"] for s in model["switches"]}
        self.assertEqual(nets, {"LS10-PRI": "primary", "LS10-SEC": "secondary"})
        d = next(x for x in model["devices"] if x["name"] == "LA12X-SIDEFILL")
        sw = {s["id"]: s["name"] for s in model["switches"]}
        self.assertEqual(sorted((sw[a["switch"]], a["network"]) for a in d["attachments"]),
                         [("LS10-PRI", "primary"), ("LS10-SEC", "secondary")])

    def test_split_by_amp_ports(self):
        """No grandmaster known: the amp's port 2 neighbor is the secondary LS10."""
        raw, amp = self.raw()
        reading = raw["lacoustics"]["192.0.2.70"]
        reading["clock"]["grandmaster"] = {}
        reading["lldp"] = [{"local_if": 1, "chassis": "00:1b:92:00:5a:10", "addresses": []},
                           {"local_if": 2, "chassis": "00:1b:92:00:6b:20", "addresses": []}]
        for sw in raw["switches"]:
            sw["info"]["gptp_grandmaster"] = ""
        model = topology.build(raw)
        nets = {s["name"]: s["network"] for s in model["switches"]}
        self.assertEqual(nets, {"LS10-PRI": "primary", "LS10-SEC": "secondary"})

    def test_adp_interface(self):
        from dante_mapper import avb
        import struct
        pdu = bytearray(68)
        pdu[0] = avb.SUBTYPE_ADP
        pdu[54:56] = struct.pack(">H", 1)
        self.assertEqual(avb.parse_adp(bytes(pdu))["interface_index"], 1)


if __name__ == "__main__":
    unittest.main()
