"""Wireless receivers (#68): Shure command strings, Sennheiser Sound Control, problems, the
scan step and the Config pages. Made-up receivers and values only."""

import json
import os
import socket
import sys
import threading
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from dante_mapper import demo, topology, wireless  # noqa: E402

SHURE_ALL = (
    "< REP MODEL {ULXD4Q} >< REP FW_VER {2.7.6} >< REP RF_BAND {G50} >"
    "< REP DEVICE_ID {RX-FOH} >"
    "< REP 1 CHAN_NAME {LEAD VOX                       } >< REP 1 FREQUENCY 470125 >"
    "< REP 1 AUDIO_GAIN 030 >< REP 1 AUDIO_MUTE OFF >< REP 1 TX_TYPE ULXD2 >"
    "< REP 1 BATT_BARS 001 >< REP 1 BATT_RUN_TIME 00024 >< REP 1 RF_ANTENNA AX >"
    "< REP 1 RX_RF_LVL 080 >< REP 1 AUDIO_LVL 050 >"
    "< REP 2 CHAN_NAME {SPARE} >< REP 2 FREQUENCY 478200 >< REP 2 AUDIO_GAIN 018 >"
    "< REP 2 AUDIO_MUTE ON >< REP 2 TX_TYPE UNKNOWN >< REP 2 BATT_BARS 255 >"
    "< REP 2 BATT_RUN_TIME 65535 >< SAMPLE 2 ALL XX 000 000 >")


class ShureTest(unittest.TestCase):
    def test_reading(self):
        r = wireless.shure_reading(wireless.shure_parse(SHURE_ALL))
        self.assertEqual((r["model"], r["band"], r["device_id"]), ("ULXD4Q", "G50", "RX-FOH"))
        one, two = r["channels"]
        self.assertEqual(one["name"], "LEAD VOX")
        self.assertAlmostEqual(one["frequency"], 470.125)
        self.assertEqual((one["gain"], one["mute"], one["tx"]), (12, False, "ULXD2"))
        self.assertEqual((one["battery"], one["runtime"], one["antenna"]), (1, 24, "A"))
        self.assertEqual((one["rf"], one["audio"]), (-48, 0))
        self.assertEqual((two["tx"], two["battery"], two["runtime"], two["mute"]),
                         (None, None, None, True))

    def test_commands(self):
        self.assertEqual(wireless.shure_command("Channel 2 Mute", "On"),
                         "< SET 2 AUDIO_MUTE ON >")
        self.assertEqual(wireless.shure_command("Channel 1 Gain", "+12 dB"),
                         "< SET 1 AUDIO_GAIN 030 >")
        self.assertEqual(wireless.shure_command("Channel 1 Name", "BV 1"),
                         "< SET 1 CHAN_NAME {BV 1} >")
        self.assertEqual(wireless.shure_command("Channel 3 Frequency", "472.350 MHz"),
                         "< SET 3 FREQUENCY 472350 >")
        self.assertEqual(wireless.shure_command("Identify", "On"), "< SET 0 FLASH ON >")
        for label, value in (("Channel 1 Gain", "+50 dB"), ("Channel 1 Frequency", "90"),
                             ("Channel 1 Name", "{x}")):
            with self.assertRaises(ValueError):
                wireless.shure_command(label, value)

    def test_read_and_send_over_tcp(self):
        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen(4)
        port = server.getsockname()[1]
        got = []

        def serve():
            for _ in range(2):
                conn, _ = server.accept()
                text = conn.recv(4096).decode()
                got.append(text)
                if "GET 0 ALL" in text:
                    conn.sendall(SHURE_ALL.encode())
                conn.close()
        threading.Thread(target=serve, daemon=True).start()
        self.addCleanup(server.close)
        r = wireless.shure_read("127.0.0.1", port=port)
        self.assertEqual(len(r["channels"]), 2)
        wireless.shure_query("127.0.0.1", wireless.shure_command("Channel 1 Mute", "On"),
                             port=port, wait=0.2)
        self.assertIn("< SET 1 AUDIO_MUTE ON >", got[-1])


class SennheiserTest(unittest.TestCase):
    def test_read_and_message(self):
        server = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        server.bind(("127.0.0.1", 0))
        port = server.getsockname()[1]
        answers = {
            "device": {"device": {"identity": {"product": "EW-DX EM 2", "version": "3.0.1",
                                               "serial": "1234567890"}}},
            "rx1": {"rx1": {"name": "HOST", "frequency": 550000, "gain": 6, "mute": False}},
            "rx2": {"rx2": {"name": "CH 2", "frequency": 551000, "gain": 0, "mute": False}},
            "mates": {"mates": {"tx1": {"type": "EW-DX SKM", "battery": {"gauge": 15,
                                                                         "lifetime": 20}}}},
            "m": {"m": {"rx1": {"rsqi": 80, "divi": 2, "af": -20}}}}

        def serve():
            for _ in range(len(answers)):
                data, addr = server.recvfrom(65536)
                key = next(iter(json.loads(data.decode())))
                server.sendto(json.dumps(answers[key]).encode(), addr)
        threading.Thread(target=serve, daemon=True).start()
        self.addCleanup(server.close)
        r = wireless.ewdx_read("127.0.0.1", port=port)
        self.assertEqual(r["model"], "EW-DX EM 2")
        host = r["channels"][0]
        self.assertEqual((host["name"], host["tx"], host["antenna"]),
                         ("HOST", "EW-DX SKM", "B"))
        self.assertAlmostEqual(host["frequency"], 550.0)
        self.assertEqual((host["battery_percent"], host["runtime"], host["audio"]),
                         (15, 20, -20))
        self.assertEqual(wireless.ewdx_message("Channel 1 Mute", "On"), {"rx1": {"mute": True}})
        self.assertEqual(wireless.ewdx_message("Channel 2 Frequency", "551.200"),
                         {"rx2": {"frequency": 551200}})

    def test_no_answer_names_legacy_mode(self):
        server = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        server.bind(("127.0.0.1", 0))  # (bound, never answers)
        self.addCleanup(server.close)
        with self.assertRaises(wireless.WirelessError) as err:
            wireless.ewdx_read("127.0.0.1", timeout=0.3, port=server.getsockname()[1])
        self.assertIn("Legacy Mode", str(err.exception))


class TimelineAndFrequenciesTest(unittest.TestCase):
    def test_history(self):
        h = wireless.History(keep=100)
        r = wireless.shure_reading(wireless.shure_parse(SHURE_ALL))
        h.add("192.0.2.40", r, when=1000)
        h.add("192.0.2.40", r, when=1200)  # (the first is now older than it keeps)
        self.assertEqual(h.channels(), [("192.0.2.40", 1), ("192.0.2.40", 2)])
        rows = h.get(("192.0.2.40", 1))
        self.assertEqual(len(rows), 1)
        when, rf, audio, battery, antenna, tx = rows[0]
        self.assertEqual((rf, audio, battery, antenna, tx), (-48, 0, 20, "A", True))
        self.assertEqual(h.get(("192.0.2.40", 2))[0][1:4], (None, None, None))

    def test_coordination(self):
        self.assertEqual((wireless.tv_channel(470.125), wireless.tv_channel(534.65),
                          wireless.tv_channel(800.0)), (14, 24, None))

        def rx(chans):
            return {"system": "shure", "band": "G50", "model": "ULXD4Q",
                    "channels": [{"index": i + 1, "name": n, "frequency": f}
                                 for i, (n, f) in enumerate(chans)]}
        rows = wireless.coordination([("RX-A", rx([("LEAD", 470.125), ("BV", 470.250)])),
                                      ("RX-B", rx([("TALK", 534.650), ("HOST", 534.650)]))])
        self.assertEqual([r["frequency"] for r in rows], [470.125, 470.25, 534.65, 534.65])
        self.assertEqual(rows[0]["result"], "Too close to RX-A BV (125 kHz)")
        self.assertTrue(rows[2]["result"].startswith("Same frequency as RX-B"))
        alone = wireless.coordination([("RX-A", rx([("LEAD", 470.125), ("BV", 472.35)]))])
        self.assertEqual({r["result"] for r in alone}, {"Compatible"})
        # 2 x 470.500 - 471.000 = 470.000: 3rd order on a carrier 40 kHz away.
        imd = wireless.coordination([
            ("RX-A", rx([("A", 470.500), ("B", 471.000), ("C", 470.040)]))])
        c = next(r for r in imd if r["name"] == "C")
        self.assertEqual(c["result"], "Intermod 3rd order: 2×RX-A A − RX-A B, 40 kHz off")
        # 3 transmitters: 470.500 + 473.000 - 471.200 = 472.300, 10 kHz from D.
        three = wireless.coordination([
            ("RX-A", rx([("A", 470.500), ("B", 473.000), ("C", 471.200), ("D", 472.310)]))])
        d = next(r for r in three if r["name"] == "D")
        self.assertTrue(d["result"].startswith("Intermod 3rd order: RX-A A + RX-A B − RX-A C"),
                        d["result"])
        self.assertTrue(d["result"].endswith("10 kHz off"))


class ProblemsTest(unittest.TestCase):
    def test_problems(self):
        r = wireless.shure_reading(wireless.shure_parse(SHURE_ALL))
        out = wireless.problems("RX-FOH", r)
        self.assertIn(("warning", "RX-FOH LEAD VOX: battery low (24 min left)"), out)
        self.assertIn(("warning", "RX-FOH LEAD VOX: audio clipping"), out)
        self.assertIn(("warning", "RX-FOH SPARE: no transmitter"), out)
        r["channels"][1]["name"] = "CH 2"  # (a default name: an unused channel)
        self.assertFalse([t for _, t in wireless.problems("RX-FOH", r) if "CH 2" in t])
        r["channels"][0]["runtime"] = 0
        self.assertIn(("error", "RX-FOH LEAD VOX: battery empty"),
                      wireless.problems("RX-FOH", r))


class ScanTest(unittest.TestCase):
    def test_scan_step_and_map(self):
        raw = demo.raw()
        ip = "192.168.10.40"  # (the demo's ULXD-RX)
        raw["arp"][ip] = "00:0e:dd:00:00:40"
        raw["arp"]["192.168.10.41"] = "00:1b:66:00:00:41"  # (a Sennheiser: no answer)
        said = []

        def read(address, system):
            if system == "sennheiser":
                raise wireless.WirelessError("timed out. " + wireless.LEGACY_NOTE)
            return wireless.shure_reading(wireless.shure_parse(SHURE_ALL))
        topology._read_wireless(raw, said.append, read=read)
        self.assertIn(ip, raw["wireless"])
        self.assertIn("192.168.10.41", raw["wireless_errors"])
        model = topology.build(raw)
        d = next(d for d in model["devices"] if ip in d["ips"])
        self.assertEqual(d["wireless"]["model"], "ULXD4Q")
        texts = [i["text"] for i in model["issues"] if i.get("device") == d["id"]]
        self.assertTrue(any("battery low" in t for t in texts))


class FakeSocket:
    """A WebSocket stand-in: its messages, then a timeout."""

    def __init__(self, messages):
        self.messages = list(messages)
        self.sent = []

    def send(self, text):
        self.sent.append(json.loads(text))

    def receive(self):
        if self.messages:
            return self.messages.pop(0)
        raise socket.timeout("timed out")

    def settimeout(self, seconds):
        pass

    def close(self):
        pass


class AstralTest(unittest.TestCase):
    """Sound Devices Astral (experimental): values under the names lynx-network reads."""

    def setUp(self):
        wireless.ASTRAL_FOUND.clear()

    def test_channels(self):
        found = wireless.astral_channels({"telemetry": [
            {"rxId": 2, "txName": "LAV 2", "batteryPercent": 55, "rfRssi": -61,
             "audioDbfs": -18, "txGainDb": 6},
            {"channel": 1, "name": "HOST", "clip": True},
            {"name": "no channel"}]})
        self.assertEqual([c["index"] for c in found], [2, 1])
        two = found[0]
        self.assertEqual((two["name"], two["battery_percent"], two["battery"], two["rf"],
                          two["gain"], two["tx"]), ("LAV 2", 55, 2, -61, 6, "Astral TX"))
        self.assertEqual(found[1]["audio"], 0.0)
        self.assertEqual(wireless.astral_channels("text"), [])

    def test_read(self):
        tried = []

        def connect(ip, port, timeout):
            tried.append(port)
            if port == 80:
                raise OSError("refused")
            return sock
        sock = FakeSocket(["not json", json.dumps({"channels": [{"id": 1, "battery": 90}]}),
                           json.dumps({"rxId": 1, "rssi": -50})])
        r = wireless.astral_read("192.0.2.30", connect=connect, listen=0.3)
        self.assertEqual(tried, [80, 8080])
        self.assertEqual(sock.sent[0]["command"], "subscribe")
        self.assertTrue(r["experimental"])
        self.assertEqual(len(r["channels"]), 1)
        self.assertEqual((r["channels"][0]["battery_percent"], r["channels"][0]["rf"]),
                         (90, -50))
        self.assertEqual(wireless.ASTRAL_FOUND["192.0.2.30"], 8080)

    def test_nothing_read(self):
        with self.assertRaises(wireless.WirelessError) as caught:
            wireless.astral_read("192.0.2.30", connect=lambda *a: FakeSocket(["{}"]),
                                 listen=0.1)
        self.assertIn("Astral not read", str(caught.exception))
        with self.assertRaises(wireless.WirelessError):
            wireless.send("192.0.2.30", "astral", "Channel 1 Gain", "+6 dB")

    def test_scan_step(self):
        """An Astral found by mDNS is never contacted by a scan (the experimental reader
        stopped an Astral's web app); it is listed on the Wireless tab with a note."""
        raw = demo.raw()
        raw["mdns_hosts"]["Astral_XX0000000001.local"] = {
            "host": "Astral_XX0000000001.local", "ips": ["192.168.10.80"],
            "services": ["_astral"], "names": ["Astral_XX0000000001"], "txt": {},
            "ports": {"_astral": 8443}}
        asked = []

        def read(ip, system):
            asked.append((ip, system))
            return wireless.shure_reading(wireless.shure_parse(SHURE_ALL))
        topology._read_wireless(raw, lambda text: None, read=read)
        self.assertNotIn("astral", [system for _, system in asked])
        model = topology.build(raw)
        d = next(d for d in model["devices"] if "192.168.10.80" in d["ips"])
        self.assertEqual(d["wireless"]["system"], "astral")
        self.assertEqual(d["wireless"]["channels"], [])
        self.assertTrue(any("Astral" in i["text"] for i in model["issues"]
                            if i.get("device") == d["id"]))

    def test_never_automatic(self):
        """wireless.read (the Wireless Monitor's polls) does not contact an Astral."""
        with self.assertRaises(wireless.WirelessError):
            wireless.read("192.0.2.30", "astral")


class RecorderTest(unittest.TestCase):
    def test_urls(self):
        from dante_mapper import astral
        pages = {"http://192.0.2.30/": '<script src="/app.js"></script>'
                                       '<script src="http://198.51.100.1/x.js"></script>',
                 "http://192.0.2.30/app.js": 'new WebSocket("/live"); '
                                             'x="ws://" + location.host; '
                                             'y="ws://192.0.2.30:9000/data"'}
        urls = astral.websocket_urls("192.0.2.30", get=lambda u: pages.get(u, ""))
        self.assertEqual(urls, [("192.0.2.30", 9000, "/data"), ("192.0.2.30", 80, "/live")])
        self.assertEqual(astral.websocket_urls("192.0.2.30", get=lambda u: ""),
                         [("192.0.2.30", 80, "/")])

    def test_record(self):
        from dante_mapper import astral, smartpanel

        def connect(host, port, path, timeout):
            if path != "/live":
                raise smartpanel.SmartPanelError("no WebSocket at %s" % path)
            return FakeSocket(['{"a": 1}'])
        page = {"http://192.0.2.30/": 'new WebSocket("/live"); new WebSocket("/other")'}
        result = astral.record("192.0.2.30", seconds=0.3, get=lambda u: page.get(u, ""),
                               connect=connect)
        sockets = {(s["port"], s["path"]): s for s in result["sockets"]}
        self.assertEqual([m["text"] for m in sockets[(80, "/live")]["messages"]], ['{"a": 1}'])
        self.assertIn("error", sockets[(80, "/other")])
        self.assertTrue(any("1 messages" in line for line in astral.summary(result)))


@unittest.skipUnless(os.environ.get("QT_QPA_PLATFORM") or sys.platform != "linux",
                     "needs a display")
class ConfigTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        """One application for every test (kept, so it outlives their widgets)."""
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_astral_page(self):
        """An Astral's page: its note, and no changes (read only)."""
        from PySide6.QtWidgets import QApplication, QLabel
        from dante_mapper.gui.wirelessview import WirelessPage
        QApplication.instance() or QApplication([])
        reading = {"system": "astral", "model": "Astral", "experimental": True,
                   "channels": [], "note": wireless.ASTRAL_NOTE}
        page = WirelessPage(reading, editable=True)
        self.assertTrue(any(w.text() == wireless.ASTRAL_NOTE
                            for w in page.findChildren(QLabel)))
        self.assertFalse(any(w.isEnabled() for w in page.controls.values()))
        page.deleteLater()

    def test_sections(self):
        from PySide6.QtWidgets import QApplication
        from dante_mapper.gui import switches
        from dante_mapper.gui.wirelessview import WirelessPage
        QApplication.instance() or QApplication([])
        reading = wireless.shure_reading(wireless.shure_parse(SHURE_ALL))
        d = {"id": "rx", "name": "RX-FOH", "kind": "dante", "ips": ["192.0.2.40"], "macs": [],
             "attachments": [], "wireless": reading}
        sections = switches.device_sections(d)
        names = [x["name"] for x in sections]
        self.assertEqual(names[:1] + names[3:5], ["Controls", "Channels", "Receiver"])
        page = sections[0]["view"](None)
        self.assertIsInstance(page, WirelessPage)
        got = []
        page.set_editable(True)
        page.changed.connect(lambda label, value: got.append((label, value)))
        page.controls["Channel 1 Mute"].setChecked(True)
        self.assertEqual(got, [("Channel 1 Mute", "On")])
        self.assertIn((d, "Wireless"), switches.config_devices({"devices": [d]}))
        self.assertEqual(names[1:3], ["Timeline", "Frequencies"])
        wireless.HISTORY.add("192.0.2.40", reading)
        timeline = sections[1]["view"](None)
        self.assertEqual(sorted(timeline.lanes), [("192.0.2.40", 1), ("192.0.2.40", 2)])
        frequencies = sections[2]["view"](None)
        self.assertEqual(frequencies.table.rowCount(), 2)


@unittest.skipUnless(os.environ.get("QT_QPA_PLATFORM") or sys.platform != "linux",
                     "needs a display")
class MonitorTest(unittest.TestCase):
    """The Wireless page and Network Tools → Wireless Monitor: every receiver's strips, each
    strip's edge in its problem's color, changes sent only with Allow changes."""

    def test_monitor(self):
        from unittest import mock
        from PySide6.QtWidgets import QApplication
        from dante_mapper.gui.wirelessmonitor import MonitorPage
        app = QApplication.instance() or QApplication([])
        reading = wireless.shure_reading(wireless.shure_parse(SHURE_ALL))
        page = MonitorPage()
        self.assertFalse(page.empty.isHidden())
        page.set_receivers([("rx", "RX-FOH", "192.0.2.40", reading)])
        self.assertTrue(page.empty.isHidden())
        self.assertEqual(page.online.text(), "1 receiver online")
        strips = page.pages["rx"]
        self.assertEqual(set(strips.frame.marks.values()), {"warning"})  # (both channels)
        self.assertFalse(strips.controls["Channel 1 Mute"].isEnabled())
        page.allow_box.setChecked(True)
        self.assertTrue(strips.controls["Channel 1 Mute"].isEnabled())
        sent = []
        with mock.patch.object(wireless, "send", lambda *a: sent.append(a)):
            strips.controls["Channel 1 Mute"].setChecked(True)
            for _ in range(50):
                app.processEvents()
                if page.undo.isVisible() or sent and "Sent" in page.note.text():
                    break
                import time
                time.sleep(0.02)
        self.assertEqual(sent, [("192.0.2.40", "shure", "Channel 1 Mute", "On")])
        self.assertTrue(page.note.text().startswith("Sent: RX-FOH Channel 1 Mute"))

    def test_window_has_the_page(self):
        from PySide6.QtWidgets import QApplication
        from dante_mapper.gui import window
        from dante_mapper.gui.wirelessmonitor import MonitorWindow
        QApplication.instance() or QApplication([])
        self.assertIn("Monitoring", window.PAGES)  # (its Wireless tab: the wireless page)
        self.assertEqual(MonitorWindow().windowTitle(), "Wireless Monitor")
        import tempfile
        from PySide6.QtCore import QSettings
        QSettings.setDefaultFormat(QSettings.IniFormat)
        with tempfile.TemporaryDirectory() as tmp:
            QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, tmp)
            win = window.MainWindow({"demo": True})
            win.show()
            button = win.page_buttons[window.PAGES.index("Monitoring")]
            win.set_model(topology.build(demo.raw()))
            self.assertFalse(button.isHidden())  # (always: the switcher fits, centered)
            raw = demo.raw()
            raw["wireless"] = {"192.168.10.40": wireless.shure_reading(
                wireless.shure_parse(SHURE_ALL))}
            win.set_model(topology.build(raw))
            self.assertFalse(button.isHidden())
            self.assertEqual([r[1] for r in win.receivers()], ["ULXD-RX"])
            self.assertEqual(list(win.monitoring_page.receivers.tiles),
                             [win.receivers()[0][0]])
            win.close()


if __name__ == "__main__":
    unittest.main()
