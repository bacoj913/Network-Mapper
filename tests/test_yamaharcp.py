import socket
import time
import unittest

from dante_mapper import topology, yamaharcp


class FakePreamp:
    """A Yamaha preamp over RCP: answers get / set / devinfo, and sends meters."""

    def __init__(self, model="RMP-D8", inputs=8):
        self.model = model
        self.values = {}
        for x in range(inputs):
            self.values[("IO:Current/InCh/HAGain", x)] = 20 + x
            self.values[("IO:Current/InCh/48VOn", x)] = x % 2
            self.values[("IO:Current/InCh/HPFOn", x)] = 0
            self.values[("IO:Current/InCh/HPFFreq", x)] = 800
        self.values[("IO:Current/Dev/MuteOn", 0)] = 0
        self.sent = []
        self.out = b""
        self.inputs = inputs

    def __call__(self, address, timeout):  # (as socket.create_connection)
        return self

    def settimeout(self, _):
        pass

    def sendall(self, data):
        for line in data.decode().splitlines():
            self.sent.append(line)
            self.out += (self.answer(line.split()) + "\n").encode()

    def answer(self, w):
        if w[0] == "devinfo":
            return 'OK devinfo %s "%s"' % (w[1], {"productname": self.model,
                                                  "devicename": "SB-1"}[w[1]])
        if w[0] == "devstatus":
            return 'OK devstatus %s "%s"' % (w[1], "normal" if w[1] == "runmode" else "none")
        if w[0] == "get":
            key = (w[1], int(w[2]))
            if key not in self.values:
                return "ERROR get %s UnknownAddress" % w[1]
            return "OK get %s %s 0 %d" % (w[1], w[2], self.values[key])
        if w[0] == "set":
            self.values[(w[1], int(w[2]))] = int(w[4])
            return "OK set %s %s 0 %s" % (w[1], w[2], w[4])
        if w[0] == "mtrstart":
            return "NOTIFY mtr %s mtr %s" % (w[1], " ".join(
                "%02x" % (126 - 20 - i) for i in range(self.inputs)))
        return "OK %s" % " ".join(w)

    def recv(self, _):
        if not self.out:
            time.sleep(0.05)
            raise socket.timeout()
        data, self.out = self.out, b""
        return data

    def close(self):
        pass


class RcpTest(unittest.TestCase):
    def test_models(self):
        self.assertTrue(yamaharcp.is_preamp("RMP-D8"))
        self.assertTrue(yamaharcp.is_preamp("Rio3224-D2"))
        self.assertTrue(yamaharcp.is_preamp(None, "Y001-Yamaha-Rio1608-D2-0a1b2c"))
        self.assertFalse(yamaharcp.is_preamp("CL5", "FOH-CONSOLE"))
        self.assertEqual(yamaharcp.input_count("RMP-D8"), 8)
        self.assertEqual(yamaharcp.input_count("Rio3224-D2"), 32)
        self.assertEqual(yamaharcp.input_count("Tio1608-D"), 16)

    def test_read(self):
        fake = FakePreamp()
        reading = yamaharcp.read("192.0.2.40", "RMP-D8", connect=fake)
        self.assertEqual(reading["model"], "RMP-D8")
        self.assertEqual(reading["name"], "SB-1")
        self.assertEqual(reading["inputs"], 8)
        values = yamaharcp.values(reading)
        self.assertEqual(values["Input 1 Gain"], ("Input 1", "20 dB"))
        self.assertEqual(values["Input 2 +48V"][1], "On")
        self.assertEqual(values["Input 3 HPF Freq"][1], "80 Hz")
        self.assertEqual(values["Mute"], ("Device", "Off"))
        self.assertEqual(yamaharcp.choices(reading, "Input 1 Gain")[0], "-6 dB")
        self.assertIn("125 Hz", yamaharcp.choices(reading, "Input 1 HPF Freq"))

    def test_send(self):
        fake = FakePreamp()
        reading = yamaharcp.read("192.0.2.40", "RMP-D8", connect=fake)
        yamaharcp.send("192.0.2.40", reading, "Input 4 Gain", "35 dB", connect=fake)
        self.assertEqual(fake.values[("IO:Current/InCh/HAGain", 3)], 35)
        yamaharcp.send("192.0.2.40", reading, "Input 1 HPF Freq", "118 Hz", connect=fake)
        self.assertEqual(fake.values[("IO:Current/InCh/HPFFreq", 0)], 1180)
        with self.assertRaises(yamaharcp.RcpError):
            yamaharcp.send("192.0.2.40", reading, "Input 1 Gain", "90 dB", connect=fake)

    def test_notify_and_meters(self):
        reading = {"inputs": 4, "settings": [["Input 1", "Input 1 +48V", "Off"]]}
        self.assertTrue(yamaharcp.apply(reading, yamaharcp.split(
            "NOTIFY set IO:Current/InCh/48VOn 0 0 1")))
        self.assertEqual(reading["settings"][0][2], "On")
        yamaharcp.apply(reading, yamaharcp.split(
            "NOTIFY mtr IO:Current/Dev/InputLevel mtr 7e 6a 00 70 50 50"))
        self.assertEqual(reading["meters"], [0.0, -20.0, None, -14.0])
        changes = yamaharcp.changes("SB-1", {"settings": [["Input 1", "Input 1 +48V", "Off"]]},
                                    reading)
        self.assertEqual(changes, [("info", "SB-1: Input 1 +48V Off → On")])

    def test_live(self):
        fake = FakePreamp()
        got = []
        reading = yamaharcp.read("192.0.2.40", "RMP-D8", connect=fake)
        live = yamaharcp.Live("192.0.2.40", reading, got.append, connect=fake)
        live.start()
        for _ in range(40):
            if any(r.get("meters") and r["meters"][0] is not None for r in got):
                break
            time.sleep(0.05)
        live.stop()
        self.assertTrue(any(r["meters"][0] == -20.0 for r in got))

    def test_scan_reads_preamps(self):
        raw = {"devices": {"sb": {"name": "SB-1", "host": "sb-1.local", "ips": ["192.0.2.40"],
                                  "services": {"cmc": {"txt": {"model": "RMP-D8"}}}},
                           "foh": {"name": "FOH", "host": "foh.local", "ips": ["192.0.2.10"],
                                   "services": {"cmc": {"txt": {"model": "CL5"}}}}}}
        asked = []

        def read(ip, model):
            asked.append(ip)
            return {"system": "rcp", "model": model, "inputs": 8, "settings": []}
        topology._read_rcp(raw, lambda *_: None, read)
        self.assertEqual(asked, ["192.0.2.40"])
        self.assertEqual(raw["rcp"]["192.0.2.40"]["model"], "RMP-D8")

    def test_control_needs_beta(self):
        """Changes on a preamp's page only with Settings → Beta → Yamaha preamp control."""
        import os
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication, QTableView
        from dante_mapper.gui import switches
        QApplication.instance() or QApplication([])

        def table(model):
            view = QTableView()
            view.setModel(model)
            return view
        page = switches.SwitchesPage(table)
        d = {"id": "sb", "rcp": {"ip": "192.0.2.40", "settings": [["Mute", "Off"]]}}
        page.gs_note = {}
        try:
            switches.set_preamp_control(False)
            self.assertFalse(page._editing(d))
            page._gs_send(d, "Mute", "On")  # (refused: nothing sent)
            self.assertEqual(page.gs_note, {})
            switches.set_preamp_control(True)
            self.assertTrue(page._editing(d))
        finally:
            switches.set_preamp_control(False)


if __name__ == "__main__":
    unittest.main()
