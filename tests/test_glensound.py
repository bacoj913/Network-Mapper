"""Glensound (GS protocol): packets, the reader against a stand-in Divine, settings of each
model, sending a change, the issues and Log entries, and the Config sections."""

import os
import socket
import struct
import sys
import threading
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from dante_mapper import comms, glensound as gs, intercomedit  # noqa: E402
from dante_mapper.gui import switches  # noqa: E402
from dante_mapper.gui.glensoundview import GlensoundPage  # noqa: E402
from PySide6.QtWidgets import QApplication, QCheckBox  # noqa: E402

APP = QApplication.instance() or QApplication([])


def info_payload(product=gs.DIVINE, name=b"Divine-Test"):
    return gs.INFO.pack(0x1203, 0, 0, product, 0, 1, 0, 0, 0x0102030405060000,
                        b"Divine-0a0b0c", name, b"") + bytes(8)


def divine_report():
    flags = 0b0000101  # LF Cut on, Dark Mode off, Mix Buttons on
    eq = 2 << 4  # Ch 1: Normal
    priorities = 1 | (2 << 3)  # P1 Ch 1, P2 Ch 2, P3 None
    return struct.pack("<IIHBB4b4B12B4x", flags, eq, priorities, 1, 7, -12, 0, 4, 0,
                       0, 5, 0, 40, 77, 2, 1, 0, 3, 2, 1, 1, 0b11111110, 0b0001, 80, 2)


def device_report(flags=0b010101):
    return struct.pack("<IBBBBBBHI", 48000, 2, 0, 0, 0, 0, 0, 0, flags)


def block(kind, content):
    return struct.pack("<BBH", kind, 0, len(content) // 4) + content


def reply(opcode, payload=b"", flags=0):
    return gs.HEADER.pack(gs.MAGIC, gs.HEADER.size + len(payload), opcode, flags, 0x01) + payload


class FakeDevice:
    """A Glensound device on 127.0.0.1 that answers unicast (as with exclusive access)."""

    def __init__(self, product=gs.DIVINE, password=b"", reports=None, status=None):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.product, self.password = product, gs.password_bytes(password)
        self.reports = reports if reports is not None else \
            block(1, device_report()) + block(4, divine_report())
        self.status = status if status is not None else \
            struct.pack("<I4B", 2, 0, 0, 0, 0) + bytes(4) + bytes(8) + bytes([64, 95, 20, 0])
        self.controls = []
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        while True:
            try:
                data, sender = self.sock.recvfrom(2048)
            except OSError:
                return
            magic, _, opcode, _, _ = gs.HEADER.unpack_from(data)
            valid = bytes(a ^ b for a, b in zip(magic, gs.MAGIC)) == self.password
            flags = (gs.PASSWORD_VALID | gs.ACCESS_GRANTED) if valid else 0
            if opcode == gs.GET_INFO:
                self.sock.sendto(reply(gs.INFO_OP, info_payload(self.product)), sender)
            elif opcode == gs.GET_CONFIG:
                self.sock.sendto(reply(gs.CONFIG, bytes(8), flags), sender)
            elif opcode == gs.GET_REPORT and valid:
                self.sock.sendto(reply(gs.REPORT, self.reports), sender)
            elif opcode == gs.GET_STATUS and valid:
                self.sock.sendto(reply(gs.STATUS, self.status), sender)
            elif opcode == gs.SET_CONTROL and valid:
                self.controls.append(data[gs.HEADER.size:])

    def close(self):
        self.sock.close()


def read(device, logins=None):
    try:
        return gs.read("127.0.0.1", device.port, timeout=1.0, logins=logins, multicast=False,
                       wait=1.0)
    finally:
        device.close()


class PacketTest(unittest.TestCase):
    def test_header(self):
        p = gs.packet(gs.GET_INFO)
        self.assertEqual(p[:8], gs.MAGIC)
        self.assertEqual(len(p), 16)
        self.assertEqual(struct.unpack_from("<H", p, 8)[0], 16)
        secret = gs.packet(gs.GET_CONFIG, password="abc")
        self.assertEqual(bytes(a ^ b for a, b in zip(secret[:8], gs.MAGIC)),
                         b"abc\x00\x00\x00\x00\x00")

    def test_info(self):
        i = gs.parse_info(info_payload())
        self.assertEqual((i["model"], i["firmware"], i["name"]), ("Divine", "1.2.3",
                                                                  "Divine-Test"))
        legacy = gs.parse_info(info_payload(gs.DARK1616M)[:120])
        self.assertEqual(legacy["model"], "DARK1616M")

    def test_words(self):
        self.assertEqual(gs.temperature(20), 54.0)
        self.assertEqual(gs.temperature(0xF0), 36.0)
        self.assertEqual(gs.trim_text(-64), "-32 dB")
        self.assertEqual(gs.trim_text(63), "+15.75 dB")
        self.assertEqual(gs.spark_level(104), "0 dB")
        self.assertEqual(gs.pan_text(-3), "Left 3")


class ReaderTest(unittest.TestCase):
    def test_divine(self):
        r = read(FakeDevice())
        self.assertEqual(r["system"], "glensound")
        self.assertEqual(r["model"], "Divine")
        self.assertEqual(r["sample_rate"], 48000)
        self.assertEqual(r["links"], [True, False])
        self.assertTrue(r["locked"])
        self.assertEqual(r["temperature"], 54.0)
        v = {label: text for _, label, text in r["settings"]}
        self.assertEqual(v["Volume"], "75%")
        self.assertEqual(v["Mix"], "Ch 1")
        self.assertEqual(v["LF Cut"], "On")
        self.assertEqual(v["Dark Mode"], "Off")
        self.assertEqual(v["Channel 1 Trim"], "-6 dB")
        self.assertEqual(v["Channel 4 Delay"], "40 ms")
        self.assertEqual(v["Channel 1 Speech Filter"], "On")
        self.assertEqual(v["Priority 2"], "Ch 2")
        self.assertEqual(v["Mix Ch 1 EQ"], "Normal")
        self.assertEqual(v["Mix Ch 1"], "On")
        self.assertEqual(v["Lineup"], "-24 dBFS")
        self.assertEqual(v["Meter Mode"], "Colors")
        self.assertEqual(v["Brightness"], "80%")
        self.assertEqual(v["Speaker Group"], "2")
        self.assertEqual(v["DAC Filter"], "Normal")
        self.assertNotIn("password", r)

    def test_password(self):
        r = read(FakeDevice(password=b"secret"))
        self.assertFalse(r["password_ok"])
        self.assertEqual(r["settings"], [])
        self.assertIn(("info", "D: password refused: set it in Settings → Device Logins "
                               "(Glensound)"), gs.problems("D", r))
        r = read(FakeDevice(password=b"secret"),
                 [{"kind": "glensound", "device": "127.0.0.1", "password": "secret"}])
        self.assertTrue(r["password_ok"])
        gs._PASSWORDS.clear()

    def test_send(self):
        device = FakeDevice()
        r = gs.read("127.0.0.1", device.port, timeout=1.0, multicast=False, wait=1.0)
        gs.send("127.0.0.1", r, "Volume", "50%", port=device.port)
        gs.send("127.0.0.1", r, "Channel 2 Trim", "+1 dB", port=device.port)
        for _ in range(50):
            if len(device.controls) == 2:
                break
            threading.Event().wait(0.02)
        device.close()
        self.assertEqual(device.controls, [bytes([14, 64, 0, 0]), bytes([8, 1, 4, 0])])
        with self.assertRaises(gs.GlensoundError):
            gs.send("127.0.0.1", r, "Volume", "loud", port=device.port)


class ModelTest(unittest.TestCase):
    def test_spark(self):
        ui = struct.pack("<HH", 1 | (2 << 4), 0b01) + struct.pack("<" + "Bb" * 8, *(
            [104, -3] + [0, 0] * 7)) + bytes([0b0010]) + bytes(3)
        r = gs.build(gs.parse_info(info_payload(gs.SPARK)), gs.PASSWORD_VALID,
                     {1: device_report(), 4: ui, 5: bytes([18, 0b11, 0, 0])}, None)
        v = {label: text for _, label, text in r["settings"]}
        self.assertEqual(v["Mic Gain"], "10 dB")
        self.assertEqual(v["Phantom Power"], "On")
        self.assertEqual(v["Compressor"], "On")
        self.assertEqual(v["Cue 1 Level"], "0 dB")
        self.assertEqual(v["Cue 1 Pan"], "Left 3")
        self.assertEqual(v["Cue 1 Pot Mode"], "Limited")
        self.assertEqual(v["PGM Mode"], "Momentary")
        self.assertEqual(v["TB1 Mode"], "Toggle")
        self.assertEqual(v["TB1 Mutes PGM"], "On")
        self.assertEqual(gs._setting(r, "Cue 2 Pan").encode("Right 7"), bytes([9, 7, 1, 0]))

    def test_dark8mai(self):
        status = struct.pack("<I4B", 2, 0, 0, 0, 0) + bytes(8) + bytes([11, 6, 0, 0, 0, 0, 0,
                                                                       0]) + \
            struct.pack("<HH", 2 | (3 << 2) | (1 << 4), 0)
        r = gs.build(gs.parse_info(info_payload(gs.DARK8MAI)), gs.PASSWORD_VALID,
                     {1: device_report()}, gs.parse_status(gs.DARK8MAI, status))
        v = {label: text for _, label, text in r["settings"]}
        self.assertEqual((v["Input 1 Mode"], v["Input 1 Gain"]), ("Dynamic", "43 dB"))
        self.assertEqual((v["Input 2 Mode"], v["Input 2 Gain"]), ("Phantom", "28 dB"))
        self.assertEqual((v["Input 3 Mode"], v["Input 3 Gain"]), ("Line", "-9 dB"))
        # The gains to choose from follow the mode (a mode changed first counts).
        changed = intercomedit.apply(r, {"Input 3 Mode": "Dynamic"})
        self.assertIn("61 dB", intercomedit.choices(changed, "Input 3 Gain"))
        self.assertEqual(intercomedit.choices(r, "Input 3 Gain")[-1], "+9 dB")

    def test_dark1616m(self):
        mic = bytes(4 * 16)
        mic = bytes([0, 3, 17, 17]) + mic[4:]
        mic += struct.pack("<I", 1 | (3 << 2)) + bytes([0b1, 0, 0, 0])
        status = struct.pack("<I4B", 2, 0, 0, 0, 0) + bytes(4) + bytes(32) + \
            bytes([0b11, 0b10, 0, 0])
        r = gs.build(gs.parse_info(info_payload(gs.DARK1616M)), gs.PASSWORD_VALID,
                     {1: device_report(), 4: struct.pack("<HH", 2 | (1 << 2), 0), 5: mic},
                     gs.parse_status(gs.DARK1616M, status))
        v = {label: text for _, label, text in r["settings"]}
        self.assertEqual((v["Input 1 Mode"], v["Input 1 Gain"]), ("Line", "0 dB"))
        self.assertEqual(v["Inputs 1-2 Source"], "Digital")
        self.assertEqual(v["Inputs 3-4 Source"], "Analog")
        self.assertEqual(v["Inputs 1-2 Pairing"], "Stereo")
        self.assertEqual(r["aes3_locked"], ["1-2", "3-4"])
        self.assertEqual(r["digital"], ["3-4"])

    def test_paradiso(self):
        r = gs.build(gs.parse_info(info_payload(gs.PARADISO)), gs.PASSWORD_VALID,
                     {1: device_report()}, None)
        self.assertEqual(r["model"], "Paradiso")
        self.assertEqual(r["settings"], [])


class MapTest(unittest.TestCase):
    def reading(self, **kw):
        r = gs.build(gs.parse_info(info_payload()), gs.PASSWORD_VALID | gs.ACCESS_GRANTED,
                     {1: device_report(), 4: divine_report()},
                     gs.parse_status(gs.DIVINE, struct.pack("<I4B", 2, 0, 0, 0, 0) + bytes(4)
                                     + bytes([64, 95, 255, 30, 64, 120, 70, 18])
                                     + bytes([64, 95, 20, 0])))
        r.update(kw)
        return r

    def test_classify(self):
        self.assertEqual(comms.classify({"manufacturer": "Glensound", "name": "D1"}),
                         "glensound")
        self.assertEqual(comms.classify({"manufacturer": "Glensoun", "model": "Glensoun"}),
                         "glensound")
        self.assertEqual(comms.classify({"name": "SPK-1", "services": ["glensoun"]}),
                         "glensound")
        self.assertTrue(comms.live(self.reading()))

    def test_probe(self):
        """A Dante device not otherwise recognized is asked GetInfo: no answer, not kept."""
        model = {"devices": [{"id": "a", "name": "SPK-1", "kind": "dante", "dante": True,
                              "manufacturer": "Audinate", "ips": ["192.0.2.31"]}]}
        self.assertEqual(comms.candidates(model, {}), [("192.0.2.31", comms.PROBE_GLENSOUND,
                                                        "a")])
        # An amplifier, or a device another maker names, is not asked.
        for other in ({"kind": "amplifier", "manufacturer": "Audinate"},
                      {"kind": "dante", "manufacturer": "Powersoft"},
                      {"kind": "dante", "model": "Powersft UNICADEP"}):
            model["devices"][0].update(other)
            self.assertEqual(comms.candidates(model, {}), [])
            model["devices"][0] = {"id": "a", "name": "SPK-1", "dante": True,
                                   "ips": ["192.0.2.31"]}
        # No answer at all (the address is not reachable): nothing to show.

        def unreachable(*args, **kwargs):
            raise OSError("no route to host")
        kept, comms.glensound.read = comms.glensound.read, unreachable
        try:
            self.assertIsNone(comms.read_one("192.0.2.31", comms.PROBE_GLENSOUND, {}))
        finally:
            comms.glensound.read = kept
        quiet = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        quiet.bind(("127.0.0.1", 0))
        try:
            with self.assertRaises(gs.NotGlensound):
                gs.read("127.0.0.1", quiet.getsockname()[1], timeout=0.2, multicast=False)
        finally:
            quiet.close()

    def test_issues_and_log(self):
        hot = self.reading(locked=False, temperature=88.0)
        out = comms.problems("D1", hot)
        self.assertIn(("warning", "D1: clock not locked"), out)
        self.assertIn(("warning", "D1: temperature 88 °C"), out)
        new = self.reading(links=[False, False], locked=False)
        new["settings"] = [row if row[1] != "Volume" else [row[0], row[1], "50%"]
                           for row in new["settings"]]
        log = comms.changes("D1", self.reading(), new)
        self.assertIn(("warning", "D1: Primary link down"), log)
        self.assertIn(("warning", "D1: clock lost lock"), log)
        self.assertIn(("info", "D1: Volume 75% → 50%"), log)

    def test_edits(self):
        r = self.reading()
        self.assertEqual(intercomedit.writable(r, "Volume"), (True, ""))
        self.assertFalse(intercomedit.writable(dict(r, password_ok=False), "Volume")[0])
        self.assertEqual(len(intercomedit.choices(r, "Mix")), 7)
        changed = intercomedit.apply(r, {"Mix": "Ch 3+4"})
        self.assertEqual(gs.values(changed)["Mix"][1], "Ch 3+4")
        self.assertEqual(gs.values(r)["Mix"][1], "Ch 1")

    def test_config_sections(self):
        """Controls (the strips: a view, its settings kept as rows for search), then Status."""
        d = {"comms": self.reading(), "model": "Divine",
             "rx_channels": [{"number": 1, "name": "PGM L"}]}
        found = switches.device_sections(d)
        self.assertEqual([s["name"] for s in found], ["Controls", "Status"])
        sections = {s["name"]: s for s in found}
        rows = dict((row[0][0], row[1][0]) for row in sections["Status"]["rows"])
        self.assertEqual(rows["Sample Rate"], "48 kHz")
        self.assertEqual(rows["Links"], "Primary Up, Secondary Down")
        self.assertEqual(rows["Temperature"], "54 °C")
        self.assertIn(["Volume", "75%"], [[a[0], b[0]] for a, b in sections["Controls"]["rows"]])
        page = sections["Controls"]["view"](None)
        self.assertEqual(page.names, {1: "PGM L"})
        paradiso = dict(self.reading(), product_id=gs.PARADISO, settings=[])
        self.assertEqual([s["name"] for s in switches.device_sections({"comms": paradiso})],
                         ["Status"])

    def test_model_on_map(self):
        model = {"devices": [{"id": "a", "name": "D1", "kind": "dante", "dante": True,
                              "manufacturer": "Glensoun", "model": "Glensoun",
                              "ips": ["192.0.2.30"]}]}
        comms.attach(model, {"comms": {"192.0.2.30": self.reading()}}, lambda *a, **k: None)
        self.assertEqual(model["devices"][0]["model"], "Divine")
        self.assertEqual(model["comms"][0]["title"], "Glensound")


class PageTest(unittest.TestCase):
    """The strips of each model: meters, controls, faders, refresh and Allow changes."""

    def test_divine(self):
        r = MapTest().reading()
        page = GlensoundPage(r, {1: "PGM L"}, editable=False)
        self.assertEqual(len(page.meters), 8)
        self.assertEqual(r["meters"][:2], [-32.0, -47.5])
        self.assertEqual(page.meters[0][1].level, -32.0)
        self.assertFalse(page.controls["Volume"].isEnabled())
        page.set_editable(True)
        sent = []
        page.changed.connect(lambda label, value: sent.append((label, value)))
        fader, options = page.faders["Volume"]
        fader.setValue(options.index("50%"))
        self.assertEqual(page.controls["Volume"].currentText(), "50%")
        fader.sliderReleased.emit()
        page.controls["LF Cut"].setChecked(False)
        self.assertEqual(sent, [("Volume", "50%"), ("LF Cut", "Off")])
        # The device's own change (its front-panel pot) is shown, not sent again.
        newer = gs.merge(r, {"settings": [["Speaker", "Volume", "20%"]], "meters": [0.0] * 8})
        page.refresh(newer)
        self.assertEqual(page.controls["Volume"].currentText(), "20%")
        self.assertEqual(page.meters[7][1].level, 0.0)
        self.assertEqual(len(sent), 2)
        self.assertIn("background", page.heads["In 1"].styleSheet())

    def test_other_models(self):
        spark = gs.build(gs.parse_info(info_payload(gs.SPARK)), gs.PASSWORD_VALID, {
            1: device_report(), 4: bytes(24), 5: bytes(4)}, None)
        page = GlensoundPage(spark)
        self.assertIn("Cue 1 Level", page.faders)
        self.assertIn("Mic Gain", page.faders)
        self.assertIsInstance(page.controls["Phantom Power"], QCheckBox)
        status = struct.pack("<I4B", 2, 0, 0, 0, 0) + bytes(8) + bytes(8) + struct.pack(
            "<HH", 0x5555, 0)
        dark = gs.build(gs.parse_info(info_payload(gs.DARK8MAI)), gs.PASSWORD_VALID,
                        {1: device_report()}, gs.parse_status(gs.DARK8MAI, status))
        page = GlensoundPage(dark, {1: "Mic 1"})
        self.assertEqual(len(page.faders["Input 1 Gain"][1]), 7)  # (Line)
        # Input 1 changed to Dynamic: its gains follow.
        page.refresh(gs.merge(dark, {"settings": [["Inputs", "Input 1 Mode", "Dynamic"]]}))
        self.assertEqual(len(page.faders["Input 1 Gain"][1]), 18)
        mic = bytes(64) + struct.pack("<I", 0) + bytes(4)
        big = gs.build(gs.parse_info(info_payload(gs.DARK1616M)), gs.PASSWORD_VALID,
                       {1: device_report(), 4: bytes(4), 5: mic}, None)
        page = GlensoundPage(big)
        self.assertEqual(len(page.meters), 32)
        self.assertIn("Inputs 1-2 Source", page.controls)


class LiveTest(unittest.TestCase):
    def test_live(self):
        """The live link asks for the reports and status and passes each newer reading on."""
        device = FakeDevice()
        r = gs.read("127.0.0.1", device.port, timeout=1.0, multicast=False, wait=1.0)
        got = threading.Event()
        readings = []
        live = gs.Live("127.0.0.1", dict(r, port=device.port),
                       lambda reading: (readings.append(reading), got.set()))
        live.start()
        try:
            self.assertTrue(got.wait(2.0))
        finally:
            live.stop()
            device.close()
        self.assertEqual(gs.values(readings[-1])["Volume"][1], "75%")
        self.assertEqual(len(readings[-1]["meters"]), 8)

    def test_merge_keeps_unread(self):
        r = MapTest().reading()
        out = gs.merge(r, {"settings": [["Speaker", "Volume", "10%"]]})
        self.assertEqual(gs.values(out)["Volume"][1], "10%")
        self.assertEqual(gs.values(out)["Mix"][1], "Ch 1")
        self.assertEqual(out["settings"][0][1], "Volume")


class PeakHold(unittest.TestCase):
    def test_measured_rms(self):
        """RMS input meters: the device's own RMS shown as read, when it sends one."""
        from PySide6.QtWidgets import QApplication
        from dante_mapper.gui import glensoundview as G
        QApplication.instance() or QApplication([])
        meter = G.Meter(100)
        meter.input = True
        G.Meter.rms = True
        try:
            meter.set_level(-6.0, rms=-20.0)
            self.assertEqual(meter.level, -20.0)
        finally:
            G.Meter.rms = False
        meter.set_level(-6.0, rms=-20.0)  # (PPM: the peak)
        self.assertEqual(meter.level, -6.0)

    def test_hold_keeps_the_highest_peak(self):
        from unittest import mock
        from PySide6.QtWidgets import QApplication
        from dante_mapper.gui import glensoundview as G
        QApplication.instance() or QApplication([])
        meter = G.Meter(100)
        meter.follows_hold = True  # (a Monitoring meter)
        with mock.patch.object(G.time, "monotonic", side_effect=[0.0, 10.0, 20.0]):
            meter.set_level(-6.0)
            G.Meter.hold = True
            try:
                meter.set_level(-30.0)
            finally:
                G.Meter.hold = False
            self.assertEqual(meter.peak[0], -6.0)
            meter.set_level(-30.0)  # (hold off: the old peak drops)
            self.assertEqual(meter.peak[0], -30.0)

    def test_peak_in_its_sections_color(self):
        """A meter in volts (its bar one color, from its heat): the peak line in the color of
        the section it is in, in each style."""
        from PySide6.QtGui import QColor
        from dante_mapper.gui import glensoundview as G, theme
        meter = G.Meter(160)
        meter.resize(14, 160)
        meter.set_level(-1.5, heat=-40.0)  # (the peak, in the red section)
        meter.set_level(-40.0, heat=-40.0)  # (the bar low and green)
        red = QColor(theme.shared_colors()["error"])
        try:
            for style in ("solid", "segmented"):
                G.set_meter_style(style)
                image = meter.grab().toImage()
                y = round(G._y(-1.5, meter._geometry()["h"], meter.inset) +
                          meter._geometry()["room"])
                near = [image.pixelColor(7, y + dy) for dy in range(-2, 3)]
                self.assertTrue(any(abs(q.red() - red.red()) < 40 and
                                    abs(q.green() - red.green()) < 40 for q in near),
                                (style, [q.name() for q in near], red.name()))
        finally:
            G.set_meter_style("solid")

    def test_smooth_fall(self):
        """Smooth Fall: up at once; down at FALL_DB_S, a step each frame, to the reading."""
        from unittest import mock
        from PySide6.QtWidgets import QApplication
        from dante_mapper.gui import glensoundview as G
        QApplication.instance() or QApplication([])
        meter = G.Meter(100)
        G.set_meter_fall(True)
        try:
            meter.set_level(-6.0)
            meter.set_level(-30.0)
            self.assertEqual(meter.level, -6.0)  # (not down yet)
            G._FALL["last"] = 0.0
            with mock.patch.object(G.time, "monotonic", return_value=0.1):
                G._fall_step()
            self.assertAlmostEqual(meter.level, -6.0 - G.FALL_DB_S * 0.1)
            for n in range(1, 40):
                with mock.patch.object(G.time, "monotonic", return_value=0.1 + n * 0.1):
                    G._fall_step()
            self.assertEqual(meter.level, -30.0)  # (landed on the reading)
            self.assertNotIn(meter, G._FALLING)
            meter.set_level(-20.0)
            meter.set_level(-3.0)
            self.assertEqual(meter.level, -3.0)  # (up: at once)
            meter.set_level(-40.0)
            G.set_meter_fall(False)  # (off: at the reading now)
            self.assertEqual(meter.level, -40.0)
        finally:
            G.set_meter_fall(False)

    def test_moved_meter_drawn_only_when_it_shows(self):
        """A falling or gliding meter is drawn again only when its bar moves a pixel (Solid)
        or a segment (LCD): most frames move it less, and drawing them took most of the
        CPU."""
        from unittest import mock
        from PySide6.QtWidgets import QApplication
        from dante_mapper.gui import glensoundview as G
        QApplication.instance() or QApplication([])
        meter = G.Meter(150)
        meter.setFixedSize(11, 150)
        meter.level = -20.0
        try:
            for style in ("solid", "lcd"):
                G.set_meter_style(style)
                with mock.patch.object(meter, "update") as update:
                    meter.move_to(-20.01)  # (less than a pixel)
                    update.assert_not_called()
                    meter.move_to(-30.0)
                    update.assert_called()
                self.assertEqual(meter.level, -30.0)
                meter.level = -20.0
        finally:
            G.set_meter_style("solid")

    def test_rms_inputs(self):
        """Input Meters RMS: an input's meter shows the average power of the last 300 ms
        (rising and falling slowly); peak hold keeps the peak; other meters stay PPM."""
        from unittest import mock
        from PySide6.QtWidgets import QApplication
        from dante_mapper.gui import glensoundview as G
        QApplication.instance() or QApplication([])
        inp, out = G.Meter(), G.Meter()
        inp.input = True
        clock = [100.0]
        try:
            G.set_meter_input("rms")
            with mock.patch.object(G.time, "monotonic", lambda: clock[0]):
                for m in (inp, out):
                    m.set_level(-40.0)
                clock[0] += 0.1
                for m in (inp, out):
                    m.set_level(-10.0)
                self.assertEqual(inp.level, -40.0)  # (it moves from here, frame by frame)
                self.assertIn(inp, G._GLIDING)
                levels = []
                for _ in range(3):
                    clock[0] += 0.033
                    G._fall_step()
                    levels.append(inp.level)
            self.assertEqual(out.level, -10.0)
            self.assertEqual(levels, sorted(levels))  # (rising smoothly)
            self.assertLess(levels[-1], -13.0)  # (28 % of the way in power after 0.1 s)
            self.assertGreater(levels[0], -40.0)
            self.assertEqual(inp.peak[0], -10.0)
            G.set_meter_input("ppm")
            inp.set_level(-20.0)
            self.assertEqual(inp.level, -20.0)
        finally:
            G.set_meter_input("ppm")

    def test_faders_follow_style(self):
        """A fader beside a meter takes the meter style's era; Solid: the app's own."""
        from PySide6.QtWidgets import QApplication
        from dante_mapper.gui import glensoundview as G, lacousticsview
        QApplication.instance() or QApplication([])
        fader = lacousticsview.Fader()
        try:
            G.set_meter_style("plasma")
            self.assertIn("#ff4a12", fader.styleSheet())
            G.set_meter_style("lcd")
            self.assertIn("#9fae8a", fader.styleSheet())
            G.set_meter_style("solid")
            self.assertEqual(fader.styleSheet(), "")
            self.assertTrue(lacousticsview.Fader().styleSheet() == "")
        finally:
            G.set_meter_style("solid")

    def test_styles_draw(self):
        """Every Meter Style draws, with and without a level, in a heat (volts) meter too."""
        from PySide6.QtGui import QPixmap
        from PySide6.QtWidgets import QApplication
        from dante_mapper.gui import glensoundview as G, settingsdialog
        QApplication.instance() or QApplication([])
        meter = G.Meter(120)
        try:
            for style, _ in settingsdialog.METER_STYLES:
                G.set_meter_style(style)
                for level, heat in ((None, None), (-12.0, None), (-1.5, None), (-20.0, -2.0)):
                    meter.set_level(level, heat=heat)
                    image = QPixmap(meter.size())
                    meter.render(image)
                    self.assertFalse(image.toImage().isNull(), style)
        finally:
            G.set_meter_style("solid")

    def test_color_lcd_sections(self):
        """Color LCD: one bar, green at the bottom, amber between LINEUP and HOT, red at the
        top; the unlit travel dim."""
        from PySide6.QtWidgets import QApplication
        from dante_mapper.gui import glensoundview as G
        QApplication.instance() or QApplication([])
        lit = G._strip("lcd_color", "lit", 10, 120, (20, 50), 1.0)
        dark = G._strip("lcd_color", "dark", 10, 120, (20, 50), 1.0)
        green, amber, red = (lit.pixelColor(4, y) for y in (117, 36, 4))  # (off the grid)
        self.assertGreater(green.green(), 2 * green.red())
        self.assertGreater(amber.red(), 150)
        self.assertGreater(amber.green(), 100)
        self.assertGreater(red.red(), 3 * red.green())
        self.assertLess(dark.pixelColor(4, 117).green(), 60)

    def test_device_clip_flag(self):
        """A device's own clip flag decides the clip light, not the meter's clip level."""
        from PySide6.QtWidgets import QApplication
        from dante_mapper.gui import glensoundview as G
        QApplication.instance() or QApplication([])
        meter = G.Meter(100)
        meter.set_level(-0.5, clip=False)  # (over CLIP, the amplifier not clipping)
        self.assertFalse(meter.latched)
        meter.set_level(-6.0, clip=True)
        self.assertTrue(meter.latched)
        other = G.Meter(100)
        other.set_level(-0.5)  # (no flag: from the level)
        self.assertTrue(other.latched)


if __name__ == "__main__":
    unittest.main()
