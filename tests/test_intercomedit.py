"""Intercom changes (#67): the values that can be changed, their choices, a reading with
changes in it, how each is sent (against a stand-in station), the Offline and Online plan that
pushes them, and the Config page's editing."""

import copy
import http.server
import importlib.util
import json
import os
import socket
import sys
import threading
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from dante_mapper import ccm, comms, demo, greengo, intercomedit, resolve, rrcs  # noqa: E402

HAVE_QT = importlib.util.find_spec("PySide6") is not None


class Station:
    """A stand-in Clear-Com station: records each change; asks for a login when `token`."""

    def __init__(self, token=None):
        sent = self.sent = []
        need = token

        class Handler(http.server.BaseHTTPRequestHandler):
            def _take(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if need and self.headers.get("Authorization") != "Bearer " + need:
                    self.send_response(401)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                sent.append((self.command, self.path, json.loads(body or b"null")))
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")
            do_POST = do_PUT = _take

            def log_message(self, *args):
                pass
        self.server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.ip = "127.0.0.1:%d" % self.server.server_address[1]

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class ValuesTest(unittest.TestCase):
    def setUp(self):
        self.reading = demo.arcadia_reading()

    def test_values(self):
        values = intercomedit.values(self.reading)
        self.assertEqual(values["HBP-01 Role"][1], "Stage Left")
        self.assertEqual(values["Stage Left Key A"][1], "Production")
        self.assertEqual(values["FOH Engineer Key 2"][1], "Video")
        self.assertEqual(values["2W A Channels"][1], "Production")
        self.assertEqual(intercomedit.writable(self.reading, "Stage Left Key A"), (True, ""))

    def test_choices(self):
        self.assertIn("Camera Op", intercomedit.choices(self.reading, "HBP-01 Role"))
        self.assertEqual(intercomedit.choices(self.reading, "Stage Left Key A"),
                         ["Unassigned", "Production", "Video"])
        self.assertEqual(intercomedit.choices(self.reading, "2W A Channels")[0], "None")

    def test_apply(self):
        out = intercomedit.apply(self.reading, {"HBP-01 Role": "Camera Op",
                                                "Stage Left Key A": "Video",
                                                "2W A Channels": "None"})
        values = intercomedit.values(out)
        self.assertEqual(values["HBP-01 Role"][1], "Camera Op")
        self.assertEqual(values["Stage Left Key A"][1], "Video")
        self.assertEqual(values["2W A Channels"][1], "None")
        self.assertEqual(intercomedit.values(self.reading)["HBP-01 Role"][1], "Stage Left")

    def test_not_writable(self):
        """A FreeSpeak II base's keys are set in CCM only."""
        base = {"system": "ccm", "roles": [{"id": 1, "label": "Director", "type": "FSII-BP",
                                            "keys": [{"key": 1, "channel_names": ["Prod"]}]}],
                "beltpacks": [], "stations": [], "ports": [], "channels": []}
        self.assertEqual(intercomedit.writable(base, "Director Key A"),
                         (False, "Keys are set in CCM on this station."))


class SendTest(unittest.TestCase):
    def setUp(self):
        self.reading = demo.arcadia_reading()
        self.station = Station()

    def tearDown(self):
        self.station.close()

    def test_send(self):
        ip = self.station.ip
        intercomedit.send(ip, self.reading, "HBP-01 Role", "Camera Op")
        intercomedit.send(ip, self.reading, "Stage Left Key A", "Video")
        intercomedit.send(ip, self.reading, "2W A Channels", "Video")
        sent = self.station.sent
        self.assertEqual(sent[0], ("POST", "/api/1/devices/1/endpoints/20/changeassociation",
                                   {"gid": "e20", "association": {"gid": "r6"}}))
        self.assertEqual(sent[1][:2], ("PUT", "/api/2/keysets"))
        self.assertEqual(sent[1][2]["105"]["settings"]["keysets"][0]["entities"],
                         [{"res": "/api/1/connections/2", "type": 0}])
        self.assertEqual([x[1] for x in sent[2:]], [
            "/api/1/devices/1/interfaces/0/ports/1/leave",
            "/api/1/devices/1/interfaces/0/ports/1/join"])

    def test_unknown_choice(self):
        with self.assertRaises(ccm.CcmError):
            intercomedit.send(self.station.ip, self.reading, "HBP-01 Role", "Nobody")


class LoginTest(unittest.TestCase):
    def test_logs_in(self):
        """A station that asks for a login: logged in with the logins a reading tries."""
        station = Station(token="T1")
        tried = []

        def log_in(ip, user, password, timeout):
            tried.append(user)
            if user != "ops":
                raise ccm.CcmError("login refused", 401)
            return "T1"
        try:
            comms.send_change(station.ip, demo.arcadia_reading(), "HBP-01 Role", "Camera Op",
                              logins=[{"kind": "ccm", "ip": station.ip, "user": "ops",
                                       "password": "x"}], log_in=log_in)
        finally:
            station.close()
            ccm._TOKENS.pop(station.ip, None)
        self.assertEqual(tried[-1], "ops")
        self.assertEqual(len(station.sent), 1)


class PlanTest(unittest.TestCase):
    def test_push_intercom(self):
        """A changed Clear-Com value is pushed (Send) from the Offline and Online window."""
        live = {"devices": [{"id": "a", "name": "ARCADIA", "kind": "intercom",
                             "ips": ["192.0.2.40"], "comms": demo.arcadia_reading()}],
                "switches": []}
        design = copy.deepcopy(live)
        design["devices"][0]["comms"] = intercomedit.apply(
            live["devices"][0]["comms"], {"HBP-01 Role": "Camera Op"})
        design["base"] = resolve.snapshot(live)
        pages = resolve.compare(design, live)
        rows = [r for r in pages["Intercom Settings"] if r["change"]]
        self.assertEqual([(r["label"], r["offline"], r["online"], r["choice"], r["can_push"])
                          for r in rows], [("HBP-01 Role", "Camera Op", "Stage Left", "push",
                                            True)])
        todo = resolve.plan(pages, live)
        self.assertEqual([t[:4] for t in todo["push_intercom"]],
                         [("192.0.2.40", "ARCADIA", "HBP-01 Role", "Camera Op")])


class RiedelTest(unittest.TestCase):
    """Riedel Artist through RRCS: each output port's sources (crosspoints)."""

    def setUp(self):
        self.reading = demo.artist_reading()

    def test_values(self):
        values = intercomedit.values(self.reading)
        self.assertEqual(values["Partyline A Sources"][1], "Director Panel")
        self.assertEqual(values["Producer Panel Sources"][1], "None")
        self.assertIn("Camera CCU", intercomedit.choices(self.reading, "Partyline A Sources"))
        out = intercomedit.apply(self.reading, {"Partyline A Sources": "Camera CCU"})
        self.assertEqual(intercomedit.values(out)["Partyline A Sources"][1], "Camera CCU")

    def test_send(self):
        """The old crosspoint killed, the new one set (net, node, port each side)."""
        calls = []

        class Server:
            def __getattr__(self, method):
                return lambda key, *args: calls.append((method, args)) or [key, 0]
        real = rrcs.Client
        rrcs.Client = lambda host, port=rrcs.PORT, timeout=3.0, server=None: real(
            host, port, timeout, Server())
        try:
            intercomedit.send("192.0.2.30", self.reading, "Partyline A Sources", "Camera CCU")
        finally:
            rrcs.Client = real
        self.assertEqual(calls, [("KillXp", (1, 2, 1, 1, 2, 17)),
                                 ("SetXp", (1, 2, 18, 1, 2, 17))])

    def test_refused(self):
        class Server:
            def __getattr__(self, method):
                return lambda key, *args: [key, 5]
        with self.assertRaises(rrcs.RrcsError):
            rrcs.set_xp("192.0.2.30", "1.2.1", "1.2.17", server=Server())

    def test_crosspoints(self):
        answer = [{"ErrorCode": 0, "XP Count": 2, "XP#1": [1, 2, 1, 1, 2, 17],
                   "XP#2": [1, 2, 18, 1, 2, 1]}]
        self.assertEqual(rrcs.parse_crosspoints(answer),
                         [{"src": "1.2.1", "dst": "1.2.17"}, {"src": "1.2.18", "dst": "1.2.1"}])


class GreenGoTest(unittest.TestCase):
    """Green-GO through its OSC remote script: each channel's listen and level, and the main
    and program levels, in dB."""

    def test_values_and_send(self):
        listener = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        listener.bind(("127.0.0.1", 0))
        listener.settimeout(2)
        reading = {"system": "greengo", "port": listener.getsockname()[1],
                   "channels": {1: {"listen": 1, "level": -6}}, "level_main": -3}
        values = intercomedit.values(reading)
        self.assertEqual((values["Channel 1 Listen"][1], values["Channel 1 Level"][1],
                          values["Main Level"][1]), ("On", "-6 dB", "-3 dB"))
        self.assertIn("12 dB", intercomedit.choices(reading, "Channel 1 Level"))
        out = intercomedit.apply(reading, {"Channel 1 Level": "-10 dB", "Main Level": "0 dB"})
        self.assertEqual((out["channels"][1]["level"], out["level_main"]), (-10, 0))
        try:
            intercomedit.send("127.0.0.1", reading, "Channel 1 Listen", "Off")
            intercomedit.send("127.0.0.1", reading, "Channel 1 Level", "-10 dB")
            intercomedit.send("127.0.0.1", reading, "Main Level", "0 dB")
            got = [greengo.parse(listener.recvfrom(512)[0]) for _ in range(3)]
        finally:
            listener.close()
        self.assertEqual(got, [("/ggo/cmd/channel/listen", [0, 1]),
                               ("/ggo/cmd/channel/level", [-10, 1]),
                               ("/ggo/cmd/level/main", [0])])


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class ConfigTest(unittest.TestCase):
    """Config: Allow changes makes the values editable; a change is kept until it is sent,
    shown in the accent color with the value it replaces."""

    def test_edit(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication, QComboBox, QTableView
        from dante_mapper import topology
        from dante_mapper.gui import switches, theme
        QApplication.instance() or QApplication([])

        def table(model):
            view = QTableView()
            view.setModel(model)
            return view
        page = switches.SwitchesPage(table)
        model = topology.build(demo.raw_for("comms"))
        page.show()
        page.show_model(model, theme.colors(True))
        arcadia = next(d for d in model["devices"] if d["name"] == "ARCADIA")
        page.show_switch(arcadia["id"])
        self.assertTrue(page.edit_bar.isVisible())
        page._other_section(page.other_names.index("Beltpacks"))
        self.assertFalse(page.device_table.findChildren(QComboBox))
        page.allow_box.setChecked(True)  # (the section shown again, editable)
        combos = page.device_table.findChildren(QComboBox)
        self.assertEqual(len(combos), 2)
        page._set_change("HBP-01 Role", "Camera Op", "Stage Left")
        QApplication.processEvents()
        self.assertEqual(page.intercom_edits[arcadia["id"]], {"HBP-01 Role": "Camera Op"})
        self.assertEqual(page.edit_status.text(), "1 change")
        self.assertTrue(page.review_button.isEnabled())
        page._set_change("HBP-01 Role", "Stage Left", "Stage Left")  # (back as it was)
        QApplication.processEvents()
        self.assertNotIn(arcadia["id"], page.intercom_edits)
        page.sent_changes(arcadia["id"], {"HBP-01 Role": "Stage Left"})
        self.assertFalse(page.undo_button.isHidden())
        # Green-GO: Listen and Level per channel; Riedel: each output port's sources.
        for name, section, count in (("GGO-MCX-FOH", "Channels", 6),
                                     ("ARTIST-1024", "Crosspoints", 6)):
            d = next(x for x in model["devices"] if x["name"] == name)
            page.show_switch(d["id"])
            page._other_section(page.other_names.index(section))
            QApplication.processEvents()
            table = page.device_table
            shown = [table.indexWidget(table.model().index(r, c))
                     for r in range(table.model().rowCount())
                     for c in range(table.model().columnCount())]
            self.assertEqual(sum(1 for w in shown if w is not None and w.findChild(QComboBox)),
                             count, name)


if __name__ == "__main__":
    unittest.main()
