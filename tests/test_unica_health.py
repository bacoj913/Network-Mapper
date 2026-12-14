"""Powersoft amplifiers' health (#97): the slow status update read over the amplifier's
socket.io WebSocket (against a stand-in), its issues and Log entries, and Config → Health."""

import importlib.util
import json
import math
import os
import sys
import time
import unittest
import urllib.error

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from dante_mapper import demo, topology, unica  # noqa: E402

SLOWS = {"ext_state": {"fan": 0, "mains": 0, "power_supply": 0, "generic_hw_fault": 0,
                       "moderate_over_temperature": 1, "high_over_temperature": 0,
                       "output_channels": [{"protection": False,
                                            "protection_thermal_limiting": True}, {}]},
         "ali": {"temp_trasf_pfc_peak": 61.25},
         "ampli": [{"temp_ch_a_peak": 70.0, "temp_ch_b_peak": 72.5}]}


class FakeSocket:
    """The amplifier's side of socket.io: open, a fast meter, a ping, then the slow meter."""

    def __init__(self, *args):
        self.args = args
        self.sent = []
        self.queue = ['0{"sid":"x","pingInterval":25000}', "40",
                      '42["status-update",{"payload":{"readings":{"meters":{}}}}]', "2",
                      '42["status-update",{"payload":{"readings":{"slows":%s}}}]'
                      % json.dumps(SLOWS)]

    def receive(self):
        return self.queue.pop(0)

    def send(self, text):
        self.sent.append(text)

    def settimeout(self, seconds):
        pass

    def close(self):
        pass


class DumpMetersTest(unittest.TestCase):
    def test_dump(self):
        """Each meter update written as a JSON line; the slow meter left out."""
        import tempfile

        class Feed(FakeSocket):
            def receive(self):
                if not self.queue:
                    self.queue.append('42["status-update",{"payload":{"readings":'
                                      '{"meters":{"output_process":[{"meter_v_post_peak":'
                                      '1.5}]}}}}]')
                return self.queue.pop(0)
        with tempfile.TemporaryDirectory() as folder:
            out = os.path.join(folder, "m.jsonl")
            count = unica.dump_meters("192.0.2.31", out, 0.05, connect=lambda *a: Feed())
            with open(out) as f:
                lines = [json.loads(line) for line in f]
        self.assertEqual(count, len(lines))
        self.assertGreater(count, 1)
        self.assertEqual(lines[0]["meters"], {})
        self.assertEqual(lines[1]["meters"]["output_process"][0]["meter_v_post_peak"], 1.5)


class RecordTest(unittest.TestCase):
    def test_record(self):
        """Record Meters: each update written while recording, none after."""
        import tempfile
        live = unica.Live("192.0.2.31", ("u", "p"), 4, lambda r: None)
        with tempfile.TemporaryDirectory() as folder:
            out = os.path.join(folder, "m.jsonl")
            live.record(out)
            live._record({"output_process": [{"meter_v_post_peak": 2.0}]})
            live._record({})
            self.assertEqual(live.finish_record(), 2)
            live._record({})  # (not recording: not written)
            self.assertIsNone(live.finish_record())
            with open(out) as f:
                lines = [json.loads(line) for line in f]
        self.assertEqual(lines[0]["meters"]["output_process"][0]["meter_v_post_peak"], 2.0)
        self.assertEqual(len(lines), 2)


class HealthTest(unittest.TestCase):
    def test_read(self):
        made = []

        def connect(*args):
            made.append(FakeSocket(*args))
            return made[-1]
        health = unica.read_health("192.0.2.31", "powersoft", "pw", connect=connect)
        self.assertEqual(made[0].sent, ["40", "3"])
        _, port, _, path, headers = made[0].args
        self.assertEqual((port, path.split("?")[0]), (4843, "/socket.io/"))
        self.assertTrue(headers[0][1].startswith("Basic "))
        self.assertEqual((health["psu_temp"], health["temps"]), (61.2, [70.0, 72.5]))
        self.assertTrue(health["moderate"])
        self.assertTrue(health["outputs"][0]["thermal"])

    def test_problems_and_changes(self):
        health = unica.parse_slows(SLOWS)
        self.assertEqual(unica.problems("AMP-1", health), [
            ("warning", "AMP-1: near its maximum temperature (72.5 °C)"),
            ("warning", "AMP-1: Out 1 thermal limiter on")])
        cool = dict(health, moderate=False, outputs=[{}, {}])
        self.assertEqual(unica.changes("AMP-1", health, cool), [
            ("info", "AMP-1: cleared: near its maximum temperature (72.5 °C)"),
            ("info", "AMP-1: cleared: Out 1 thermal limiter on")])
        # The temperature changing while the flag stays on: nothing new for the Log.
        warmer = dict(health, temps=[70.0, 74.0])
        self.assertEqual(unica.changes("AMP-1", health, warmer), [])
        self.assertEqual(unica.last_temp(health), "; last read at 72.5 °C")
        self.assertEqual(unica.last_temp(None), "")
        bad = dict(cool, fan=2, mains=6, hw_fault=True)
        self.assertEqual([s for s, _ in unica.problems("AMP-1", bad)],
                         ["error", "error", "error"])
        self.assertIn(("error", "AMP-1: fan fault code 2: fan stuck"),
                      unica.problems("AMP-1", bad))
        self.assertEqual(unica.fan_text(3), "Fault code 3: fan broken")
        self.assertEqual(unica.fan_text(9), "Fault code 9: fan fault")
        self.assertEqual(unica.fan_text(0), "")
        self.assertIn(("error", "AMP-1: mains fault code 6: no mains"),
                      unica.problems("AMP-1", bad))

    def test_every_code_reported(self):
        """No code the amplifier sends is lost: an unlisted mains or power supply code, and
        a status field not read, each reach the problems (the Errors list and the Log)."""
        slows = {"ext_state": {"fan": 7, "mains": 9, "power_supply": 4, "new_alarm": 2,
                               "quiet_flag": 0,
                               "output_channels": [{"protection": False, "odd_fault": True}]}}
        health = unica.parse_slows(slows)
        self.assertEqual(health["unread"], [("new_alarm", 2), ("Out 1 odd_fault", True)])
        texts = [t for _, t in unica.problems("AMP-1", health)]
        self.assertIn("AMP-1: fan fault code 7: fan fault", texts)
        self.assertIn("AMP-1: mains fault code 9: mains fault", texts)
        self.assertIn("AMP-1: power supply fault code 4", texts)
        self.assertIn("AMP-1: status new_alarm = 2", texts)
        self.assertIn("AMP-1: status Out 1 odd_fault = True", texts)
        self.assertEqual(unica.mains_state(2), ("error", "Fault code 2: mains undervoltage"))
        self.assertIsNone(unica.mains_state(0))

    def test_range_checks(self):
        """The outputs' alarms (false: out of range) are logged, not active issues (load
        monitor and load detect together: an error); the normal
        values, standby, the output_process readings and the inputs' pilot tone are not;
        outputs beyond the model's are not."""
        good = {"pilot_tone_voltage": True, "load_monitor": True, "load_detect": True}
        bad = {"pilot_tone_voltage": False, "load_monitor": False, "load_detect": False}
        one = dict(bad, load_detect=True)  # (load monitor alone: logged only)
        slows = {"ext_state": {"standby": 1, "output_channels": [good, bad, one] + [bad] * 5,
                               "input_channels": [{"pilot_tone_detect": True},
                                                  {"pilot_tone_detect": False}]},
                 "output_process": [
                     {"pilot_tone_validity": True, "pilot_tone_detected": False,
                      "nominal_impedance_validity": False, "detected_nominal_impedence": False},
                     {"pilot_tone_validity": True, "pilot_tone_detected": True,
                      "pilot_tone_impedance_validity": True,
                      "pilot_tone_detected_impedence": False,
                      "nominal_impedance_validity": True,
                      "detected_nominal_impedence": False}]}
        health = unica.parse_slows(slows)
        self.assertEqual(health["unread"], [])  # (standby: listed, not a fault)
        blown = "load monitor and load detect out of range (blown driver?)"
        self.assertEqual(unica.problems("AMP-1", health, 4), [  # (both: an active error)
            ("error", "AMP-1: Out 2 " + blown), ("error", "AMP-1: Out 4 " + blown)])
        texts = [t for _, t in unica.problems("AMP-1", health, 4, logged=True)]
        self.assertEqual(texts, [
            "AMP-1: Out 2 " + blown,
            "AMP-1: Out 2 pilot tone voltage out of range",
            "AMP-1: Out 2 load monitor out of range",
            "AMP-1: Out 2 load detect out of range",
            "AMP-1: Out 3 pilot tone voltage out of range",
            "AMP-1: Out 3 load monitor out of range",
            "AMP-1: Out 4 " + blown,
            "AMP-1: Out 4 pilot tone voltage out of range",
            "AMP-1: Out 4 load monitor out of range",
            "AMP-1: Out 4 load detect out of range"])
        self.assertEqual(len(unica.problems("AMP-1", health, logged=True)), 7 * 4 - 2)

    def test_debug_tools(self):
        """Record Meters: only with Settings → Show debug tools."""
        from dante_mapper.gui import powersoftview as P
        page = P.PowersoftPage({"outputs": [{"index": 1}], "meters": {}}, editable=False)
        self.assertTrue(page.record_key.isHidden())
        P.set_debug_tools(True)
        self.assertFalse(page.record_key.isHidden())
        P.set_debug_tools(False)
        self.assertTrue(page.record_key.isHidden())

    def test_status_alarms(self):
        """The Status window's Alarms grid: each output's alarms, a problem in its color."""
        from dante_mapper.gui import statusview
        good = {"pilot_tone_voltage": True, "load_monitor": True, "load_detect": True}
        health = unica.parse_slows({"ext_state": {"output_channels": [
            good, dict(good, load_detect=False, protection=True)] + [good] * 6}})
        rows, columns, cells = statusview.powersoft_alarms(health, 2)
        self.assertEqual(columns, ["Out 1", "Out 2"])
        self.assertEqual(len(rows), len(statusview.POWERSOFT_ALARMS))
        self.assertEqual(cells[("load_detect", 0)], ("OK", None))
        self.assertEqual(cells[("load_detect", 1)], ("Out", "warning"))
        self.assertEqual(cells[("protection", 1)], ("On", "error"))
        self.assertEqual(statusview.powersoft_alarms(None), ([(k, n) for k, n, _, _ in
                                                              statusview.POWERSOFT_ALARMS],
                                                             [], {}))

    def test_status_inputs(self):
        """The Status window's Inputs grid: the priority and source in use, and the switching
        settings as read."""
        from dante_mapper.gui import statusview
        sources = {unica.SRC.format(n=0, k=k): v for k, v in enumerate((2, 0, -1, -1))}
        order = {unica.PRIORITY.format(n=0, k=k): k for k in range(4)}
        values = dict(sources, **order)
        values.update({unica.BACKUP_ON.format(n=0): True, unica.MANUAL.format(n=0): -1,
                       unica.DEFAULT_PRIORITY.format(n=0): 0})
        reading = unica.parse_controls(values, 1)
        self.assertEqual(reading["inputs"][0]["manual"], -1)
        reading["meters"] = {"selected": [1], "present": [[True, True, False, False]]}
        rows, columns, cells = statusview.powersoft_inputs(reading, 1)
        self.assertEqual(columns, ["In 1"])
        self.assertEqual(cells[("rank", 0)], ("P2", "warning"))
        self.assertEqual(cells[("source", 0)], ("Analog 1", None))
        self.assertEqual(cells[("slot", 0)], ("Src 2", None))
        self.assertEqual(cells[("backup", 0)], ("On", None))
        self.assertEqual(cells[("manual", 0)], ("-1", None))
        self.assertEqual(cells[("default_priority", 0)], ("0", None))
        self.assertNotIn(("secondary_manual", 0), cells)
        self.assertNotIn(("pilot_tone", 0), cells)  # (no health read yet)
        reading["health"] = {"inputs": [{"pilot_tone": False}]}
        cells = statusview.powersoft_inputs(reading, 1)[2]
        self.assertEqual(cells[("pilot_tone", 0)], ("None", None))

    def test_status_device(self):
        """The Status window's Amplifier grid: every device-wide status field the API sends,
        and any field it does not list."""
        from dante_mapper.gui import statusview
        health = unica.parse_slows({"ext_state": {
            "moderate_over_temperature": True, "high_over_temperature": False, "fan": 2,
            "mains": 1, "power_supply": 1, "standby": False, "generic_hw_fault": False,
            "new_flag": 3}})
        rows, columns, cells = statusview.powersoft_device(health)
        self.assertEqual(columns, ["Amp"])
        self.assertEqual(cells[("temperature", 0)], ("Warm", "warning"))  # (no sensor read)
        health["temps"], health["psu_temp"] = [50.0, 61.0], 55.0
        from dante_mapper import units
        self.assertEqual(statusview.powersoft_device(health)[2][("temperature", 0)],
                         (units.temp(61.0) + " · Module 1 B", "warning"))  # (the hottest)
        _, sensors, temps = statusview.powersoft_temps(health)  # (its timeline)
        self.assertEqual(sensors, ["Hottest", "Module 1 A", "Module 1 B", "Power Supply"])
        self.assertEqual(temps[("temps", 0)], ("61", "warning"))  # (°C: the graph's)
        self.assertEqual(temps[("temps", 2)], ("61", None))
        self.assertNotIn("sensor_0", dict(statusview.powersoft_device(health)[0]))
        self.assertEqual(cells[("fan", 0)], ("Stuck", "error"))
        self.assertEqual(cells[("mains", 0)], ("Near Over", "warning"))
        self.assertEqual(cells[("psu", 0)], ("Limiter", "warning"))
        self.assertEqual(cells[("hw_fault", 0)], ("OK", None))
        self.assertEqual(cells[("standby", 0)], ("Off", None))
        self.assertIn(("unread_0", "New flag"), rows)
        self.assertEqual(cells[("unread_0", 0)], ("3", "warning"))
        self.assertEqual(statusview.powersoft_device(None)[1], [])

    def test_gpio(self):
        """GPIO: read, shown, written, a pin set both ways found, a sent change kept."""
        values = {unica.GPI_STANDBY: 1, unica.GPI_VCA.format(n=0): 2,
                  unica.GPI_MUTE.format(n=0): -1, unica.GPO_GENERAL.format(n=0): 1,
                  unica.GPO_GENERAL.format(n=2): 4, unica.GPO_TYPE.format(n=2): 5}
        gpio = unica.parse_gpio(values)
        self.assertEqual(gpio["standby"], 1)
        self.assertEqual(gpio["vca"][:2], [2, None])
        self.assertEqual(gpio["gpo"][2], {"function": 4, "channel": 5})
        self.assertIsNone(unica.parse_gpio({}))
        shown = unica.gpio_values(gpio)
        self.assertEqual(shown["GPI Standby"], "GPI 2")
        self.assertEqual(shown["Speaker 1 VCA"], "GPI 3")
        self.assertEqual(shown["Speaker 1 Mute"], "None")
        self.assertEqual(shown["GPO 1 Function"], "Standby")
        self.assertEqual(shown["GPO 3 Function"], "Input Pilot Tone")
        self.assertEqual(shown["GPO 3 Channel"], "Ch 6")
        self.assertEqual(unica.gpio_conflicts(gpio), [3])  # (GPI 3 and GPO 3)
        self.assertEqual(unica.write_payload("Speaker 2 Mute", "GPI 4"), [
            {"id": unica.GPI_MUTE.format(n=1), "data": {"type": "INT", "intValue": 3}}])
        self.assertEqual(unica.write_payload("GPI Standby", "None")[0]["data"]["intValue"], -1)
        self.assertEqual(unica.write_payload("GPO 7 Function", "GND"), [
            {"id": unica.GPO_GENERAL.format(n=6), "data": {"type": "INT", "intValue": 3}}])
        self.assertEqual(unica.write_payload("GPO 1 Channel", "Ch 8")[0]["data"]["intValue"],
                         7)
        for label, text in (("GPI Standby", "GPI 9"), ("GPO 1 Function", "Loud")):
            with self.assertRaises(ValueError):
                unica.write_payload(label, text)
        controls = {"gpio": gpio}
        self.assertTrue(unica.gpio_change(controls, "Speaker 1 Mute", "GPI 5"))
        self.assertTrue(unica.gpio_change(controls, "GPO 1 Function", "Not Configured"))
        self.assertFalse(unica.gpio_change(controls, "Output 1 Gain", "0 dB"))
        self.assertEqual((gpio["mute"][0], gpio["gpo"][0]["function"]), (4, -1))

    def test_map_issues(self):
        model = topology.build(demo.raw_for("comms"))
        texts = [i["text"] for i in model["issues"]]
        self.assertTrue(any("near its maximum temperature" in t for t in texts))

    @unittest.skipUnless(importlib.util.find_spec("PySide6"), "PySide6 not installed")
    def test_config_section(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from dante_mapper.gui import switches
        model = topology.build(demo.raw_for("comms"))
        amp = next(d for d in model["devices"] if (d.get("unica") or {}).get("health") and
                   d["unica"]["health"]["moderate"])
        health = next(s for s in switches.device_sections(amp, model) if s["name"] == "Health")
        self.assertEqual(health["rows"][0][0][0], "Power Supply")
        self.assertIn(("Thermal limiter on", "warn"), [r[2] for r in health["rows"]])
        # Temperatures by module (A and B sides), then each output's state.
        labels = [r[0][0] for r in health["rows"]]
        self.assertEqual(labels[1:3], ["Module 1 A", "Module 1 B"])
        self.assertEqual([x for x in labels if x.startswith("Out ")],
                         ["Out %d" % n for n in range(1, unica.model_outputs(
                             amp["unica"]["model"]) + 1)])

    def test_gpio_tab_before_read(self):
        """A Powersoft amp's GPIO tab is shown before its GPIO settings are read."""
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from dante_mapper.gui import switches
        d = {"id": "a9", "name": "AMP-9", "kind": "amplifier", "ips": ["192.0.2.19"],
             "unica": {"model": "X4L", "standby": False, "controls": {}}}
        names = [s["name"] for s in switches.device_sections(d, {"devices": [d]})]
        self.assertEqual(names[:2], ["Controls", "GPIO"])


class MetersTest(unittest.TestCase):
    def test_parse_meters(self):
        """A fast meter: each input's selected source under full scale, each output under
        clip from its headroom, its limiter and clip, the DSP load."""
        meters = unica.parse_meters({
            "source_selection": [{"selected_backup": 1, "meter_peak_0": 0.0,
                                  "meter_peak_1": unica.DBU_PEAK_V * 10 ** (
                                      (-12 + unica.INPUT_FULL_DBU) / 20.0),
                                  "signal_clipping_active": False}],
            "output_process": [{"meter_headroom": 10.0, "signal_clipping": False,
                                "user_gain_reduction_total": 0.5, "signal_presence": True},
                               {"meter_headroom": 0.0}],
            "dsp_tskmgr": {"dsp_load_avg": 39.7}})
        self.assertAlmostEqual(meters["inputs"][0], -12.0, places=3)
        self.assertAlmostEqual(meters["outputs"][0], -20.0, places=3)
        self.assertIsNone(meters["outputs"][1])  # (no headroom given: nothing shown)
        self.assertEqual((meters["output"][0]["limit"], meters["output"][0]["reduction"]),
                         (True, -6.0))
        self.assertEqual(meters["dsp_load"], 40)

    def test_hold_peaks(self):
        """Updates between readings: each level at its highest, a clip kept, the most gain
        reduction, so a transient between readings still shows."""
        def meters(peak, volts, clip, gain):
            return unica.parse_meters({
                "source_selection": [{"selected_backup": 0, "meter_peak_0": peak,
                                      "signal_clipping_active": clip}],
                "output_process": [{"meter_v_post_peak": volts, "meter_headroom": 10.0,
                                    "signal_clipping": clip,
                                    "user_gain_reduction_total": gain}]})
        loud, quiet = meters(2.0, 80.0, True, 0.5), meters(0.1, 5.0, False, 1.0)
        held = unica.hold_peaks(unica.hold_peaks(None, loud), quiet)
        self.assertEqual(held["inputs"], loud["inputs"])
        self.assertEqual(held["input_clip"], [True])
        state = held["output"][0]
        self.assertEqual((state["volts"], state["clip"], state["limiter"]), (80.0, True, -6.0))
        self.assertEqual(unica.hold_peaks(None, quiet), quiet)

    def test_meter_rate(self):
        """The meter updates a second, counted over RATE_S; nothing until that time is up."""
        import time
        live = unica.Live("192.0.2.5", ("u", "p"), 4, lambda r: None, every=0, measure=True)
        self.assertIsNone(live._count())
        live.counted = (time.monotonic() - unica.RATE_S, 49)
        self.assertAlmostEqual(live._count(), 50 / unica.RATE_S, delta=0.5)
        self.assertIsNone(live._count())  # (counting again)

    def test_every_update(self):
        """every=0: each update is passed on."""
        got = []
        live = unica.Live("192.0.2.5", ("u", "p"), 4, got.append, every=0)
        for n in range(5):
            live._update(meters={"n": n})
        self.assertEqual(len(got), 5)

    def test_input_rms(self):
        """The amp's own RMS of each input's source in use: a full-scale sine (RMS 0.7746 V
        at the reference) reads 0 dBFS."""
        full = 0.7746 * 10 ** (unica.INPUT_FULL_DBU / 20.0)
        meters = unica.parse_meters({"source_selection": [
            {"selected_backup": 1, "meter_rms_1": full, "meter_rms_0": 0.0},
            {"selected_backup": 0, "meter_rms_0": full / 10}, {"selected_backup": 0}]})
        self.assertAlmostEqual(meters["input_rms"][0], 0.0, places=3)
        self.assertAlmostEqual(meters["input_rms"][1], -20.0, places=3)
        self.assertIsNone(meters["input_rms"][2])

    def test_limiter_and_clamp(self):
        """The limiters' gain reduction and the current clamp's, each in dB; the larger one
        is "reduction"."""
        meters = unica.parse_meters({"output_process": [
            {"user_gain_reduction_total": 0.5, "soa_gain_reduction_current_clamp_limiter": 0.25},
            {"user_gain_reduction_total": 1.0, "soa_gain_reduction_current_clamp_limiter": 1.0},
            {}]})
        first, second, third = meters["output"]
        self.assertEqual((first["limiter"], first["clamp"], first["reduction"]),
                         (-6.0, -12.0, -12.0))
        self.assertEqual((second["limiter"], second["clamp"], second["limit"]), (0.0, 0.0, False))
        self.assertEqual((third["limiter"], third["clamp"]), (0.0, 0.0))

    def test_rated_volts(self):
        """Each model's maximum unclipped output voltage, from its data sheet."""
        for model, volts in (("8L-4K", 160.0), ("4XL-12K", 195.0), ("Unica 16K4", 220.0),
                             ("X8", 175.0), ("X4L", 300.0), ("Quattrocanali 4804", 139.0),
                             ("Ottocanali 8K4", 90.0), ("X4", None), ("", None)):
            self.assertEqual(unica.rated_volts(model), volts, model)

    def test_each_limiter(self):
        """Each limiter the amp sends, in dB; the one reducing the most is named; the RMS
        voltage and current read; held updates keep each limiter at its most."""
        meters = unica.parse_meters({"output_process": [
            {"user_gain_reduction_thermal_limiter": 0.5, "user_gain_reduction_clip_limiter": 1.0,
             "user_gain_reduction_total": 0.5, "soa_gain_reduction_total": 0.25,
             "meter_v_post_rms": 2.0, "meter_i_post_rms": 0.5},
            {"user_gain_reduction_power_limiter": 1.0}]})
        first, second = meters["output"]
        self.assertEqual(first["limiters"], {"clip": 0.0, "thermal": -6.0, "total": -6.0,
                                             "soa_total": -12.0})
        self.assertEqual(first["active"], "Thermal")
        self.assertEqual(first["reduction"], -12.0)
        self.assertEqual((first["volts_rms"], first["amps_rms"]), (2.0, 0.5))
        self.assertEqual((second["limiters"], second["active"]), ({"power": 0.0}, None))
        later = unica.parse_meters({"output_process": [
            {"user_gain_reduction_thermal_limiter": 1.0,
             "user_gain_reduction_power_limiter": 0.5}]})
        held = unica.hold_peaks(meters, later)["output"][0]
        self.assertEqual((held["limiters"]["thermal"], held["limiters"]["power"]), (-6.0, -6.0))

    def test_line_level_sine(self):
        """The input meters' reference: SMPTE, a +4 dBu sine (1.228 V RMS, 1.736 V peak, as the
        amp reports it) at -20 dBFS; EBU (the default), a 0 dBu sine at -18 dBFS; a full-scale
        sine at 0 dBFS in both."""
        try:
            for name, cases in (("smpte", ((4.0, -20.0), (24.0, 0.0))),
                                ("ebu", ((0.0, -18.0), (18.0, 0.0)))):
                unica.set_reference(name)
                for dbu, dbfs in cases:
                    peak = 0.7746 * 10 ** (dbu / 20.0) * 2 ** 0.5
                    meters = unica.parse_meters({"source_selection": [
                        {"selected_backup": 0, "meter_peak_0": peak}]})
                    self.assertAlmostEqual(meters["inputs"][0], dbfs, places=2)
        finally:
            unica.set_reference("ebu")
        self.assertEqual(unica.INPUT_FULL_DBU, 18.0)


class ControlsTest(unittest.TestCase):
    def test_read_controls(self):
        sent = []

        def post(ip, payload, user, password, timeout):
            sent.append(payload)
            keys = [v["id"] for v in payload["action"]["values"]]
            data = {unica.CONTROL_KEYS["Name"].format(n=0): {"type": 10, "stringValue": "Low"},
                    unica.CONTROL_KEYS["Gain"].format(n=0): {"type": 20, "floatValue": 0.5},
                    unica.CONTROL_KEYS["Mute"].format(n=0): {"type": 40, "boolValue": True},
                    unica.CONTROL_KEYS["Polarity"].format(n=0): {"type": 40,
                                                                 "boolValue": False},
                    unica.CONTROL_KEYS["Delay"].format(n=0): {"type": 20, "floatValue": 0.004},
                    unica.STANDBY_ID: {"type": 40, "boolValue": False},
                    unica.GPI_STANDBY: {"type": 30, "intValue": -1}}
            return {"payload": {"action": {"type": 20, "values": [
                {"id": k, "result": 10 if k in data else 20, "data": data.get(k, {})}
                for k in keys]}}}
        original = unica._post
        unica._post = post
        try:
            reading = unica.read_controls("192.0.2.31", 2)
        finally:
            unica._post = original
        self.assertEqual(sent[0]["action"]["type"], "READ")
        self.assertEqual(len(sent[0]["action"]["values"]),
                         14 + 2 * 9 + 3 * 2 + 2 * 4 + 2 + 2 * 6 + 2 * 7 +  # (+ matrix, GPIO)
                         2 * (5 + 4))  # (+ backup triggers: threshold, pilot tone)
        first, second = reading["outputs"]
        self.assertEqual((first["index"], first["name"], first["gain"], first["mute"],
                          first["invert"], first["delay"]), (1, "Low", -6.0, True, False, 4))
        self.assertEqual((second["gain"], second["mute"]), (None, None))
        self.assertEqual((reading["standby"], reading["standby_gpi"]), (False, -1))
        self.assertEqual(unica.values(reading), {
            "Output 1 Gain": "-6 dB", "Output 1 Mute": "On", "Output 1 Polarity": "Off",
            "Output 1 Delay": "4 ms", "Standby": "Off"})

    def test_input_sources(self):
        """Each input's sources and priorities (read) and the source in use (meters): its
        priority, and a backup source when not the first priority's."""
        values = {unica.SRC.format(n=0, k=k): v for k, v in enumerate((2, 0, -1, -1))}
        values.update({unica.PRIORITY.format(n=0, k=k): v for k, v in enumerate((0, 1, 2, 3))})
        values[unica.BACKUP_ON.format(n=0)] = True
        values[unica.MATRIX_GAIN.format(n=0, k=0)] = 1.0  # (In 1 to Out 1, In 2 to Out 2)
        values[unica.MATRIX_GAIN.format(n=1, k=1)] = 1.0
        reading = unica.parse_controls(values, 2)
        self.assertEqual(reading["inputs"], [{"index": 1,
                                              "sources": ["Dante 1", "Analog 1", None, None],
                                              "priority": [0, 1, 2, 3], "backup": True,
                                              "thresholds": [None] * 4,
                                              "manual": None, "secondary_manual": None,
                                              "default_priority": None, "threshold_on": None,
                                              "pilot_on": None, "pilot_low": None,
                                              "pilot_high": None, "pilot_freq": None}])
        meters = unica.parse_meters({"source_selection": [{"selected_backup": 1}]})
        self.assertEqual(meters["selected"], [1])
        self.assertEqual(unica.input_sources(dict(reading, meters=meters), {1: {0}}), [
            {"index": 1, "source": "Analog 1", "rank": 2, "backup": True}])
        meters = unica.parse_meters({"source_selection": [{"selected_backup": 0}]})
        self.assertEqual(unica.input_sources(dict(reading, meters=meters)), [
            {"index": 1, "source": "Dante 1", "rank": 1, "backup": False}])
        meters = unica.parse_meters({"source_selection": [{"selected_backup": 3}]})
        self.assertEqual(unica.input_sources(dict(reading, meters=meters)), [])  # (no source)
        # Analog 2 in slot 0, Dante 1 in slot 2; slot 2 first, then 3, 1, 0. selected_backup
        # is the slot: 2 is Dante 1 on priority 1; 0 is Analog 2 on priority 4, a backup.
        values = {unica.SRC.format(n=0, k=k): v for k, v in enumerate((4, -1, 2, -1))}
        values.update({unica.PRIORITY.format(n=0, k=k): v for k, v in enumerate((2, 3, 1, 0))})
        values[unica.MATRIX_GAIN.format(n=0, k=0)] = 1.0
        values[unica.MATRIX_GAIN.format(n=1, k=1)] = 1.0
        reading = unica.parse_controls(values, 2)
        meters = unica.parse_meters({"source_selection": [
            {"selected_backup": 2, "signal_presence_active": True}]})
        self.assertEqual(meters["present"], [True])
        self.assertEqual(unica.input_sources(dict(reading, meters=meters)), [
            {"index": 1, "source": "Dante 1", "rank": 1, "backup": False}])
        meters = unica.parse_meters({"source_selection": [
            {"selected_backup": 0, "signal_presence_active": True}]})
        self.assertEqual(unica.input_sources(dict(reading, meters=meters), {1: {2}}), [
            {"index": 1, "source": "Analog 2", "rank": 4, "backup": True}])
        # No signal on any source (it reports slot 0): no source in use, not a backup.
        meters = unica.parse_meters({"source_selection": [
            {"selected_backup": 0, "signal_presence_active": False}]})
        self.assertEqual(unica.input_sources(dict(reading, meters=meters)), [])

    def test_model_outputs(self):
        """The output count by the model's name; None when not known (then what the amplifier
        reports is used)."""
        for model, count in (("8L-4K", 8), ("4XL-12K", 4),
                             ("X4", 4), ("X8", 8), ("X4L", 4), ("Quattrocanali 4804", 4),
                             ("Ottocanali 12K4", 8), ("Duecanali 4804", 2),
                             ("Mezzo 604 A", 4), ("T302", 2), ("Other", None), (None, None)):
            self.assertEqual(unica.model_outputs(model), count, model)

    def test_controls_page_count_by_model(self):
        """An X4 that reports eight temperatures still gets four strips."""
        from dante_mapper.gui import switches
        reading = switches._powersoft_reading(
            {"model": "X4", "health": {"temps": [40.0] * 8},
             "controls": {"outputs": [{"index": n} for n in range(1, 9)]}})
        self.assertEqual([o["index"] for o in reading["outputs"]], [1, 2, 3, 4])
        self.assertEqual(len(reading["meters"]["outputs"]), 4)

    def test_matrix(self):
        """The inputs the matrix sends to each output; an input sent nowhere has no priority
        shown."""
        values = {unica.SRC.format(n=n, k=0): 2 for n in range(2)}
        values.update({unica.PRIORITY.format(n=n, k=k): k for n in range(2) for k in range(4)})
        values.update({unica.MATRIX_GAIN.format(n=n, k=k): 0.00099 for n in range(2)
                       for k in range(2)})
        values[unica.MATRIX_GAIN.format(n=0, k=0)] = 1.0
        values[unica.MATRIX_GAIN.format(n=1, k=0)] = 0.5
        values[unica.MATRIX_GAIN.format(n=1, k=1)] = 1.0
        values[unica.MATRIX_MUTE.format(n=1, k=1)] = True  # (a muted crosspoint)
        reading = unica.parse_controls(values, 2)
        self.assertEqual([o["sources"] for o in reading["outputs"]], [[1], [1]])
        self.assertEqual(unica.routed_inputs(reading), {1})
        meters = unica.parse_meters({"source_selection": [{"selected_backup": 0}] * 2})
        self.assertEqual([s["index"] for s in unica.input_sources(dict(reading, meters=meters))],
                         [1])
        self.assertIsNone(unica.parse_controls({}, 2)["outputs"][0]["sources"])
        matrix = reading["matrix"]
        self.assertEqual(matrix["gains"], [[0.0, None], [-6.0, 0.0]])  # (2, 2: muted)
        self.assertEqual(matrix["mutes"], [[False, False], [False, True]])
        self.assertIsNone(unica.parse_controls({}, 2)["matrix"])
        self.assertEqual(unica.write_payload("Matrix Out 2 In 1 Mute", "On"), [
            {"id": unica.MATRIX_MUTE.format(n=1, k=0),
             "data": {"type": "BOOL", "boolValue": True}}])
        sent = unica.write_payload("Matrix Out 1 In 2 Gain", "-6 dB")[0]
        self.assertEqual(sent["id"], unica.MATRIX_GAIN.format(n=0, k=1))
        self.assertAlmostEqual(sent["data"]["floatValue"], 0.501, places=3)
        self.assertLess(unica.write_payload("Matrix Out 1 In 2 Gain", "Off")[0]["data"][
            "floatValue"], unica.MATRIX_OFF)
        with self.assertRaises(ValueError):
            unica.write_payload("Matrix Out 1 In 2 Gain", "+6 dB")

    def test_write_payload(self):
        (gain,) = unica.write_payload("Output 2 Gain", "-6 dB")
        self.assertEqual(gain["id"], unica.CONTROL_KEYS["Gain"].format(n=1))
        self.assertAlmostEqual(gain["data"]["floatValue"], 0.501, places=3)
        self.assertIn("InputProcess", gain["id"])  # (the channel gain)
        (speaker,) = unica.write_payload("Output 2 Speaker Gain", "-6 dB")
        self.assertEqual(speaker["id"], unica.CONTROL_KEYS["Speaker Gain"].format(n=1))
        self.assertIn("PreOutputProcess", speaker["id"])
        (mute,) = unica.write_payload("Output 1 Mute", "On")
        self.assertEqual(mute["data"], {"type": "BOOL", "boolValue": True})
        (delay,) = unica.write_payload("Output 4 Delay", "12 ms")
        self.assertAlmostEqual(delay["data"]["floatValue"], 0.012)
        (standby,) = unica.write_payload("Standby", "Off")
        self.assertEqual((standby["id"], standby["data"]["boolValue"]),
                         (unica.STANDBY_ID, False))
        for label, value in (("Output 1 Gain", "+20 dB"), ("Output 1 Delay", "150 ms"),
                             ("Output 9 Mute", "On"), ("Output 1 Volume", "3")):
            with self.assertRaises(ValueError):
                unica.write_payload(label, value)

    def test_channel_controls(self):
        """Beta: mute, polarity and delay on the channel (System Processing), up to 2 s."""
        unica.set_channel_controls(True)
        try:
            (mute,) = unica.write_payload("Output 1 Mute", "On")
            self.assertIn("InputProcess", mute["id"])
            (delay,) = unica.write_payload("Output 1 Delay", "500 ms")
            self.assertTrue(delay["id"].endswith("InDelay/Value"))
            self.assertAlmostEqual(delay["data"]["floatValue"], 0.5)
        finally:
            unica.set_channel_controls(False)
        (mute,) = unica.write_payload("Output 1 Mute", "On")
        self.assertIn("/OutputProcess/", mute["id"])
        with self.assertRaises(ValueError):
            unica.write_payload("Output 1 Delay", "500 ms")

    def test_live_meters(self):
        readings = []

        def connect(*args):
            sock = FakeSocket(*args)
            sock.queue[2] = ('42["status-update",{"payload":{"readings":{"meters":'
                             '{"output_process":[{"meter_headroom":2.0}]}}}}]')
            return sock
        live = unica.Live("192.0.2.31", ("powersoft", "pw"), 1, readings.append,
                          every=0.0, connect=connect)
        live.threads = live.threads[:1]  # (the meters only: no HTTPS here)
        live.start()
        live.threads[0].join(0.5)
        live.stop()
        self.assertTrue(readings)
        self.assertAlmostEqual(readings[0]["meters"]["outputs"][0], -6.02, places=2)
        self.assertEqual(readings[-1]["health"]["temps"], [70.0, 72.5])

    def test_meters_between_readings_skipped(self):
        """Meters that come before the next reading is due are not parsed; health always is."""
        readings = []

        def connect(*args):
            sock = FakeSocket(*args)
            sock.queue[2:3] = ['42["status-update",{"payload":{"readings":{"meters":'
                               '{"output_process":[{"meter_headroom":%s}]}}}}]' % room
                               for room in (2.0, 4.0)]
            return sock
        live = unica.Live("192.0.2.31", ("powersoft", "pw"), 1, readings.append,
                          every=60.0, connect=connect)
        live.threads = live.threads[:1]
        live.start()
        live.threads[0].join(0.5)
        live.stop()
        self.assertEqual(len(readings), 1)  # (the second meters skipped; health not yet due)
        self.assertAlmostEqual(live.reading["meters"]["outputs"][0], -6.02, places=2)
        self.assertEqual(live.reading["health"]["temps"], [70.0, 72.5])


class DumpSourcesTest(unittest.TestCase):
    def test_settings_and_source_selection(self):
        from unittest import mock

        class FakeSocket:
            def __init__(self):
                self.messages = ["0{}", "40", '42["status-update", {"payload": {"readings": '
                                 '{"meters": {"source_selection": [{"selected_backup": 0}]}}}}]']

            def settimeout(self, _):
                pass

            def receive(self):
                return self.messages.pop(0)

            def send(self, _):
                pass

            def close(self):
                pass

        with mock.patch.object(unica, "read_values", return_value={"k": 2}), \
                mock.patch.object(unica, "_status_socket", return_value=FakeSocket()):
            out = unica.dump_sources("192.0.2.10", channels=1)
        self.assertEqual(out["settings"], {"k": 2})
        self.assertEqual(out["source_selection"], [{"selected_backup": 0}])


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(importlib.util.find_spec("PySide6"), "needs PySide6")
class VoltsScaleTest(unittest.TestCase):
    """Config → Controls in volts: the output scale is fixed (the same marks whatever the
    signal); the meter's height is the voltage, its color how close the output is to clip."""

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_fixed_scale(self):
        from dante_mapper.gui import powersoftview as P
        outputs = [{"index": 1, "name": "", "gain": 0.0, "mute": False, "invert": False,
                    "delay": 0}]

        def reading(volts, headroom, clip=False):
            return {"outputs": outputs, "meters": unica.parse_meters({"output_process": [
                {"meter_v_post_peak": volts, "meter_headroom": headroom,
                 "signal_clipping": clip}]})}
        page = P.PowersoftPage(reading(0.004, 21000.0), editable=False)
        page._unit(1)
        scale, meter = page.scales["outputs"][0], page.meters["outputs"][0]
        marks = list(scale.marks)
        self.assertEqual([t for _, t in marks], ["200", "100", "50", "20", "10", "3",
                                                 "1"])
        for volts, headroom in ((10.0, 9.0), (0.005, 30000.0), (90.0, 1.0)):
            page.refresh(reading(volts, headroom))
            self.assertEqual(scale.marks, marks)  # (never moves)
        self.assertAlmostEqual(meter.level, P.volts_db(90.0))
        self.assertAlmostEqual(meter.heat, P.volts_db(90.0))  # (model not known: 200 V)
        self.assertEqual(meter.heat_key, "ok")
        page.model = "X8"  # (175 V: amber from half of it)
        page.refresh(reading(90.0, 1.0))
        self.assertAlmostEqual(meter.heat, 20 * math.log10(90.0 / 175.0))
        self.assertEqual(meter.heat_key, "warning")  # (red only when the amp says it clips)
        page.refresh(reading(40.0, 1.0))
        self.assertEqual(meter.heat_key, "ok")
        page.refresh(reading(90.0, 1.0, clip=True))
        self.assertEqual(meter.heat_key, "error")
        page._unit(0)  # back to dB: outputs in dBu, from the same voltage
        self.assertEqual([t for _, t in scale.marks], ["+40", "+30", "+20", "+10", "0", "-12"])
        self.assertAlmostEqual(dict((t, db) for db, t in scale.marks)["+10"],
                               P.volts_db(unica.DBU_PEAK_V * 10 ** 0.5))
        self.assertAlmostEqual(meter.level, P.volts_db(90.0))
        page.deleteLater()
        P.PowersoftPage.unit_volts = False

    def test_gain_reduction_panel(self):
        """A row for each limiter the amp sends, a column for each output; the strip names the
        limiter reducing; the meter's tooltip has it and the RMS readings."""
        from dante_mapper.gui import powersoftview as P
        outputs = [{"index": n, "name": "", "gain": 0.0, "mute": False, "invert": False,
                    "delay": 0} for n in (1, 2)]
        page = P.PowersoftPage({"outputs": outputs, "meters": {}}, editable=False)
        self.assertTrue(page.reduction.isHidden())
        self.assertFalse(page.reduction_note.isHidden())
        page.refresh({"outputs": outputs, "meters": unica.parse_meters({"output_process": [
            {"user_gain_reduction_thermal_limiter": 0.5, "user_gain_reduction_power_limiter": 1,
             "meter_v_post_rms": 2.0, "meter_i_post_rms": 0.5},
            {"user_gain_reduction_thermal_limiter": 1.0}]})})
        grid = page.reduction
        self.assertTrue(page.reduction_window.isHidden())  # (until its button is pressed)
        page.reduction_key.click()
        self.assertTrue(page.reduction_window.isVisible())
        self.assertEqual(grid.rows, [("power", "Power"), ("thermal", "Thermal")])
        self.assertEqual(grid.columns, ["Out 1", "Out 2"])
        self.assertEqual((grid.cells[("thermal", 0)], grid.cells[("power", 1)]), (-6.0, None))
        self.assertFalse(grid.isHidden())
        self.assertIn("Thermal limiter reducing", page.meters["outputs"][0].toolTip())
        self.assertIn("RMS 2.0 V", page.meters["outputs"][0].toolTip())
        self.assertIn("Thermal Limit", page.marks[1].toolTip())
        page.reduction_window.close()
        page.deleteLater()

    def test_peak_from_volts_only(self):
        """The output meter's peak hold follows the voltage, never the headroom level."""
        from dante_mapper.gui import powersoftview as P
        outputs = [{"index": 1, "name": "", "gain": 0.0, "mute": False, "invert": False,
                    "delay": 0}]
        reading = {"outputs": outputs, "meters": unica.parse_meters({"output_process": [
            {"meter_v_post_peak": 0.5, "meter_headroom": 7.0}]})}
        page = P.PowersoftPage(reading, editable=False)
        page.refresh(reading)
        meter = page.meters["outputs"][0]
        self.assertAlmostEqual(meter.peak[0], P.volts_db(0.5))
        page.deleteLater()

    def test_reduction_history(self):
        """Each limiter's gain reduction kept over time: a point on each change, else one a
        second; clicking a value opens its timeline."""
        from dante_mapper.gui import powersoftview as P
        from PySide6.QtCore import Qt
        ip = "192.0.2.77"

        def meters(gain):
            return unica.parse_meters({"output_process": [
                {"user_gain_reduction_thermal_limiter": gain}]})
        for t, gain in ((100.0, 1.0), (100.1, 1.0), (101.5, 1.0), (102.0, 0.5),
                        (102.1, 0.5)):
            unica.note_reductions(ip, meters(gain), now=t)
        self.assertEqual(unica.reduction_history(ip, "thermal", 0),
                         [(100.0, 0.0), (101.5, 0.0), (102.0, -6.0)])
        self.assertEqual(unica.reduction_history(ip, "thermal", 0, since=101.8),
                         [(101.5, 0.0), (102.0, -6.0)])  # (with the point before)
        self.assertEqual(P.ReductionGraph.depth([(0, -3.0)]), 12.0)
        self.assertEqual(P.ReductionGraph.depth([(0, -30.0)]), 48.0)
        outputs = [{"index": 1, "name": "", "gain": 0.0, "mute": False, "invert": False,
                    "delay": 0}]
        page = P.PowersoftPage({"outputs": outputs, "meters": meters(0.5), "ip": ip},
                               editable=False)
        page.refresh({"outputs": outputs, "meters": meters(0.5), "ip": ip})
        opened = []
        page.reduction.opened.connect(lambda key, n: opened.append((key, n)))
        from PySide6.QtCore import QPointF
        from PySide6.QtTest import QTest
        grid = page.reduction
        QTest.mouseClick(grid, Qt.LeftButton, pos=QPointF(
            grid.LABEL_W + 5, grid.HEAD_H + 5).toPoint())
        self.assertEqual(opened, [("thermal", 0)])
        window = next(w for w in P.OPEN_WINDOWS if isinstance(w, P.ReductionHistory))
        self.assertIsNotNone(window)
        self.assertEqual(window.windowTitle(), "Out 1 Thermal Gain Reduction")
        window.close()
        page.deleteLater()

    def test_level_history(self):
        """Each meter's level kept: a point each LEVEL_STEP with its highest peak and RMS;
        a click on a meter opens its timeline; the history exports as CSV."""
        import tempfile
        from PySide6.QtCore import QPointF, Qt
        from PySide6.QtTest import QTest
        from dante_mapper.gui import powersoftview as P
        ip = "192.0.2.78"

        def meters(peak, volts):
            return unica.parse_meters({
                "source_selection": [{"selected_backup": 0, "meter_peak_0": peak,
                                      "meter_rms_0": peak / 2}],
                "output_process": [{"meter_v_post_peak": volts}]})
        for t, peak, volts in ((10.0, 1.0, 2.0), (10.2, 2.0, 1.0), (10.6, 0.5, 0.5),
                               (11.2, 0.5, 0.5)):
            unica.note_levels(ip, meters(peak, volts), now=t)
        points = unica.level_history(ip, "in", 0)
        self.assertEqual([t for t, _, _ in points], [10.0, 10.6, 11.2])
        self.assertAlmostEqual(points[0][1], meters(2.0, 1.0)["inputs"][0])  # (the highest)
        out = unica.level_history(ip, "out", 0)
        self.assertAlmostEqual(out[0][1], 20 * math.log10(2.0 / unica.DBU_PEAK_V))
        self.assertIsNone(out[0][2])  # (no RMS voltage read)
        self.assertEqual(unica.level_history(ip, "in", 0, since=10.5)[0][0], 10.6)
        ring = unica.LevelRing(size=3)
        for t in range(6):
            ring.add(t, float(t), None)
        self.assertEqual([t for t, _, _ in ring.points()], [2, 3, 4, 5])  # (oldest dropped)
        outputs = [{"index": 1, "name": "", "gain": 0.0, "mute": False, "invert": False,
                    "delay": 0}]
        reading = {"outputs": outputs, "meters": meters(1.0, 2.0), "ip": ip}
        page = P.PowersoftPage(reading, editable=False)
        meter = page.meters["outputs"][0]
        QTest.mouseClick(meter, Qt.LeftButton, pos=QPointF(5, meter.height() - 20).toPoint())
        window = next(w for w in P.OPEN_WINDOWS if isinstance(w, P.MeterHistory))
        QTest.mouseClick(page.meters["outputs"][0], Qt.LeftButton,
                         pos=QPointF(5, meter.height() - 20).toPoint())
        self.assertEqual(sum(isinstance(w, P.MeterHistory) for w in P.OPEN_WINDOWS), 2)
        page.deleteLater()  # (the page made again: its windows stay open)
        from PySide6.QtWidgets import QApplication
        QApplication.processEvents()
        from PySide6.QtCore import QCoreApplication, QEvent
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        self.assertTrue(window.isVisible())
        self.assertEqual(window.windowTitle(), "Out 1 Level")
        path = os.path.join(tempfile.mkdtemp(), "out.csv")
        self.assertEqual(window.write_csv(path), len(out))
        with open(path, encoding="utf-8") as f:
            lines = f.read().splitlines()
        self.assertEqual(lines[0], "Time,Peak (dBu),RMS (dBu)")
        self.assertTrue(lines[1].endswith(",%.1f," % out[0][1]))
        graph = window.graph  # (the cursor over the graph: the time and values there)
        graph.resize(600, 240)
        now = time.time()
        graph.span = 60
        unica.note_levels(ip, meters(1.0, 2.0), now=now - 30)
        unica.note_levels(ip, meters(1.0, 2.0), now=now - 29)
        area = graph.area()
        graph.hover = area.left() + area.width() * .6  # (24 s ago)
        self.assertAlmostEqual(graph.hover_time(now), now - 24, places=1)
        peak, _ = graph.values_at(now - 24, now)
        self.assertAlmostEqual(peak, 20 * math.log10(2.0 / unica.DBU_PEAK_V), places=1)
        graph._hovered()
        self.assertIn("Peak", window.readout.text())
        self.assertTrue(graph.property("screen"))
        P.close_windows()

    def test_meter_updates_shown(self):
        from dante_mapper.gui import powersoftview as P
        page = P.PowersoftPage({"outputs": [], "meters": {}}, editable=False)
        self.assertEqual(page.info_text({"meter_rate": 24.5})["Meter Updates"],
                         "24.5/s")
        self.assertEqual(page.info_text({})["Meter Updates"], "")
        page.deleteLater()

    def test_record_key(self):
        from dante_mapper.gui import powersoftview as P
        page = P.PowersoftPage({"outputs": [], "meters": {}}, editable=False)
        pressed = []
        page.recordMeters.connect(lambda: pressed.append(True))
        self.assertTrue(page.record_key.isEnabled())  # (not a change: Allow changes off)
        page.record_key.click()
        self.assertEqual(pressed, [True])
        page.set_recording(True)
        self.assertEqual(page.record_key.text(), "Recording…")
        page.set_recording(False, "104 updates saved to a.jsonl")
        self.assertEqual(page.record_key.text(), "Record Meters")
        self.assertFalse(page.record_note.isHidden())
        page.deleteLater()

    def test_input_marks_in_dbu(self):
        from dante_mapper.gui import glensoundview as G
        G.set_meter_unit("dBu", "smpte")
        try:
            self.assertEqual(G.mark_text(-24), "0")
            self.assertEqual(G.mark_text(0), "24")
            G.set_meter_unit("dBu", "ebu")
            self.assertEqual(G.mark_text(-18), "0")
            self.assertEqual(G.mark_text(0), "18")
        finally:
            G.set_meter_unit("dBFS", "ebu")
        self.assertEqual(G.mark_text(-24), "-24")


@unittest.skipUnless(importlib.util.find_spec("PySide6"), "needs PySide6")
class GainFollowsTest(unittest.TestCase):
    """Config → Controls: a gain changed elsewhere (ArmoníaPlus) shows even while its box has
    the focus; a value the user is typing there is kept."""

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_focused_box_follows(self):
        from dante_mapper.gui import powersoftview as P

        def reading(gain):
            return {"outputs": [{"index": 1, "name": "", "gain": gain, "mute": False,
                                 "invert": False, "delay": 0}], "meters": {}}
        page = P.PowersoftPage(reading(0.0), editable=True)
        page.refresh(reading(0.0))
        combo = page.controls["Output 1 Gain"]
        combo.lineEdit().hasFocus = lambda: True  # (clicked: it keeps the focus)
        page.refresh(reading(-6.0))
        self.assertEqual(combo.currentText(), "-6 dB")
        combo.setEditText("-9")  # (being typed, not sent yet)
        page.refresh(reading(-3.0))
        self.assertEqual(combo.currentText(), "-9")
        combo.lineEdit().hasFocus = lambda: False
        page.refresh(reading(-0.1))
        self.assertEqual(combo.currentText(), "0 dB")
        page.deleteLater()


@unittest.skipUnless(importlib.util.find_spec("PySide6"), "needs PySide6")
class OnButtonTest(unittest.TestCase):
    """Config → Controls: Mute is an ON button, lit while the output is on."""

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_lit_when_on(self):
        from dante_mapper.gui import powersoftview as P
        reading = {"outputs": [{"index": 1, "name": "", "gain": 0.0, "mute": True,
                                "invert": False, "delay": 0}], "meters": {}}
        page = P.PowersoftPage(reading, editable=True)
        button = page.controls["Output 1 Mute"]
        self.assertFalse(button.isChecked())  # (muted: dark)
        sent = []
        page.changed.connect(lambda label, value: sent.append((label, value)))
        button.click()  # (on: unmuted)
        self.assertEqual(sent, [("Output 1 Mute", "Off")])
        page.show_value("Output 1 Mute", "On")
        self.assertFalse(button.isChecked())
        page.deleteLater()

    def test_matrix_kept_while_read(self):
        """Another amplifier chosen: its matrix grid is on the page at once (the last one read
        from it, else an empty grid of its size), not hidden until the values come."""
        from dante_mapper.gui import powersoftview as P
        outputs = [{"index": n, "name": ""} for n in (1, 2)]
        page = P.PowersoftPage({"outputs": outputs, "meters": {}, "ip": "192.0.2.61"},
                               editable=False)
        self.assertFalse(page.matrix.isHidden())
        self.assertTrue(page.matrix.matrix.get("unread"))
        self.assertEqual(page.matrix_note.text(), "Reading…")
        read = {"gains": [[0.0, None], [None, -3.0]], "mutes": [[False] * 2] * 2,
                "input_mutes": [False] * 2}
        page.refresh({"outputs": outputs, "meters": {}, "ip": "192.0.2.61", "matrix": read})
        page.deleteLater()
        again = P.PowersoftPage({"outputs": outputs, "meters": {}, "ip": "192.0.2.61"},
                                editable=False)
        self.assertEqual(again.matrix.matrix, read)
        self.assertTrue(again.matrix_note.isHidden())
        again.deleteLater()
        P.MATRIX_CACHE.clear()


class SourcesTest(unittest.TestCase):
    """An input on a backup source is a warning, logged when it starts and when it clears."""

    def test_read_sources(self):
        from unittest import mock
        values = {unica.SRC.format(n=0, k=k): v for k, v in enumerate((4, -1, 2, -1))}
        values.update({unica.PRIORITY.format(n=0, k=k): v for k, v in enumerate((2, 3, 1, 0))})
        values[unica.MATRIX_GAIN.format(n=0, k=0)] = 1.0

        def connect(*args):
            sock = FakeSocket(*args)
            sock.queue[2] = ('42["status-update",{"payload":{"readings":{"meters":'
                             '{"source_selection":[{"selected_backup":0,'
                             '"signal_presence_active":true}]}}}}]')
            return sock
        with mock.patch.object(unica, "read_values", return_value=values):
            # (Dante 1, slot 2, heard before: a drop from it)
            sources = unica.read_sources("192.0.2.31", 1, connect=connect, heard={1: {2}})
            # (never heard: an analog-only rig, no warning)
            quiet = unica.read_sources("192.0.2.31", 1, connect=connect, heard={})
        self.assertEqual(sources, [{"index": 1, "source": "Analog 2", "rank": 4,
                                    "backup": True}])
        self.assertFalse(quiet[0]["backup"])
        self.assertEqual(unica.source_problems("AMP-1", sources), [
            ("warning", "AMP-1: In 1 on priority 4: Analog 2")])
        back = [dict(sources[0], source="Dante 1", rank=1, backup=False)]
        self.assertEqual(unica.source_problems("AMP-1", back), [])
        self.assertEqual(unica.changes("AMP-1", back, sources, unica.source_problems), [
            ("warning", "AMP-1: In 1 on priority 4: Analog 2")])
        self.assertEqual(unica.changes("AMP-1", sources, back, unica.source_problems), [
            ("info", "AMP-1: cleared: In 1 on priority 4: Analog 2")])

    def test_routing(self):
        """No backup while the routing is not read; an input the matrix does not use is left
        out."""
        reading = {"inputs": [{"index": 1, "sources": ["Analog 1", None, "Dante 1", None],
                               "priority": [2, 3, 1, 0]},
                              {"index": 2, "sources": ["Analog 2", None, "Dante 2", None],
                               "priority": [2, 3, 1, 0]}],
                   "meters": unica.parse_meters({"source_selection": [
                       {"selected_backup": 0, "signal_presence_active": True,
                        "meter_peak_0": 0.5}] * 2})}
        heard = {1: {2}, 2: {2}}
        self.assertEqual([s["backup"] for s in unica.input_sources(reading, heard)],
                         [False, False])  # (routing not read)
        reading["outputs"] = [{"sources": [1]}]
        self.assertEqual([(s["index"], s["backup"]) for s in
                          unica.input_sources(reading, heard)], [(1, True)])
        self.assertEqual(unica.hear({}, reading["meters"]), {1: {0}, 2: {0}})

    def test_errors_list(self):
        from dante_mapper import demo, topology
        texts = [i["text"] for i in topology.build(demo.raw())["issues"]]
        self.assertIn("AMP-MAIN-R: In 1 on priority 4: Analog 1", texts)
        self.assertFalse([t for t in texts if t.startswith("AMP-MAIN-L: In ")])


class SourceWriteTest(unittest.TestCase):
    """A source changed from the Sources panel: its slot written as an INT."""

    def test_payload_and_values(self):
        self.assertEqual(unica.write_payload("In 1 Source 3", "Dante 1"), [
            {"id": unica.SRC.format(n=0, k=2), "data": {"type": "INT", "intValue": 2}}])
        self.assertEqual(unica.write_payload("In 2 Source 1", "None")[0]["data"]["intValue"],
                         -1)
        self.assertEqual(unica.write_payload("In 1 Source 1", "Analog 2")[0]["data"]
                         ["intValue"], 4)
        with self.assertRaises(ValueError):
            unica.write_payload("In 1 Source 1", "Radio 1")
        reading = {"inputs": [{"index": 1, "sources": ["Analog 2", None, "Dante 1", None]}]}
        self.assertEqual(unica.values(reading)["In 1 Source 3"], "Dante 1")
        self.assertEqual(unica.values(reading)["In 1 Source 2"], "None")
        self.assertEqual(unica.source_choices(2)[:3], ["None", "Dante 1", "Dante 2"])

    def test_grid(self):
        import os
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        QApplication.instance() or QApplication([])
        from dante_mapper.gui.powersoftview import SourceGrid
        grid = SourceGrid()
        inputs = [{"index": 1, "sources": ["Analog 2", None, "Dante 1", None],
                   "priority": [2, 3, 1, 0]}]
        grid.set_inputs(inputs, {1: {"index": 1, "rank": 1, "backup": False}}, 4)
        self.assertEqual(grid._slots(inputs[0]), [2, 3, 1, 0])  # (P1 is slot 2: Dante 1)
        self.assertEqual(grid._name(inputs[0], grid._slots(inputs[0])[3]), "Analog 2")
        self.assertEqual(grid.sizeHint().height(), grid.HEAD_H + grid.CELL_H + 1)
        grid.grab()  # (drawn without error)


class CardTest(unittest.TestCase):
    def test_requests_try_each_card(self):
        """The HTTPS API and the status socket connect through netif.connect (each card on
        the amplifier's network in turn), not the one card the routing table picks."""
        from unittest import mock
        from dante_mapper import netif
        calls = []

        def connect(host, port, timeout=None):
            calls.append((host, port))
            raise OSError("no answer")
        with mock.patch.object(netif, "connect", connect):
            with self.assertRaises(OSError):
                unica._post("192.0.2.31", {}, "powersoft", "pw", 1.0)
            with self.assertRaises(OSError):
                unica._status_socket("192.0.2.31", "powersoft", "pw", 1.0)
        self.assertEqual(calls, [("192.0.2.31", unica.PORT)] * 2)

    def test_live_reports_why(self):
        """A read that fails puts why in the reading's "error"; cleared once it is read."""
        readings = []

        def connect(*args):
            raise TimeoutError("timed out")
        live = unica.Live("192.0.2.31", ("powersoft", "pw"), 1, readings.append,
                          every=0.0, connect=connect)
        live.threads = live.threads[:1]
        live.start()
        live.threads[0].join(0.3)
        self.assertEqual(readings[0]["error"], "No answer (timed out)")
        self.assertEqual(len(readings), 1)  # (the same error again: not sent again)
        live._failed("meters", None)
        live.stop()
        self.assertIsNone(readings[-1]["error"])
        self.assertEqual(unica.read_error(PermissionError("192.0.2.31: login refused")),
                         "login refused")

    def test_live_reports_read_at_once(self):
        """A new reader that reads at once says so (error None) in its first reading: a tile
        kept from an earlier reader that failed does not keep that reader's error."""
        readings = []
        live = unica.Live("192.0.2.31", ("powersoft", "pw"), 1, readings.append, every=0.0)
        live._failed("settings", None)
        live._update(standby=False)
        self.assertEqual(readings, [{"error": None, "standby": False}])


class DiscoveryMissTest(unittest.TestCase):
    """A Powersoft amplifier in the Dante records that missed the discovery broadcast: asked
    at its own address; still silent, it is kept as not answering, with its error."""

    DEVICES = {
        "amp-a": {"ips": ["192.0.2.31"], "services": {"arc": {"txt": {"mf": "Powersoft"}}}},
        "amp-b": {"ips": ["192.0.2.41"], "services": {"arc": {"txt": {"mf": "Powersft"}}}},
        "desk": {"ips": ["192.0.2.50"], "services": {"arc": {"txt": {"mf": "Yamaha"}}}}}

    def _missed(self, reply):
        asked = []

        def discover(duration, targets=()):
            asked.extend(targets)
            return reply
        found = {"192.0.2.31": {"ip": "192.0.2.31", "addresses": ["192.0.2.31"],
                                "model": "X8", "serial": "X8000031"}}
        lines = []
        old, unica.discover = unica.discover, discover
        try:
            topology._unica_missed(found, self.DEVICES, lambda ip: False, lines.append)
        finally:
            unica.discover = old
        return found, asked, lines

    def test_asked_directly(self):
        found, asked, lines = self._missed({"192.0.2.41": {
            "ip": "192.0.2.41", "addresses": ["192.0.2.41"], "model": "X4L",
            "firmware": "1.6.2", "serial": "X4L00041"}})
        self.assertEqual(asked, ["192.0.2.41"])  # (only the Powersoft one that missed)
        self.assertEqual(found["192.0.2.41"]["serial"], "X4L00041")
        self.assertIn("1 answered, 0 not answering", lines[-1])

    def test_still_silent(self):
        found, _, lines = self._missed({})
        self.assertEqual(found["192.0.2.41"]["state_error"], "Not answering Powersoft discovery")
        self.assertIn("(192.0.2.41)", lines[-1])

    def test_model_from_last_answer(self):
        """Silent now, but it answered an earlier discovery: its model is kept, so its
        outputs are known."""
        unica.KNOWN["192.0.2.41"] = {"model": "X4L", "firmware": "1.6.2",
                                     "serial": "X4L00041"}
        try:
            found, _, _ = self._missed({})
        finally:
            unica.KNOWN.pop("192.0.2.41")
        self.assertEqual(found["192.0.2.41"]["model"], "X4L")
        self.assertEqual(found["192.0.2.41"]["state_error"], "Not answering Powersoft discovery")
        self.assertEqual(unica.model_outputs(found["192.0.2.41"]["model"]), 4)

    def test_warning_on_its_device(self):
        raw = demo.raw()
        ip, info = next(iter(raw["unica"].items()))
        raw["unica"][ip] = {"ip": ip, "addresses": list(info.get("addresses") or [ip]),
                            "state_error": "timed out"}
        model = topology.build(raw)
        amp = next(d for d in model["devices"] if ip in d["ips"])
        self.assertEqual(amp["kind"], "amplifier")
        self.assertTrue(any("Powersoft API not answering (timed out)" in i["text"] and
                            i["severity"] == "error"
                            for i in model["issues"] if i.get("device") == amp["id"]))


class FewerOutputsTest(unittest.TestCase):
    """An amplifier asked for more outputs than it has answers HTTP 400: asked again with 4,
    then 2."""

    def _reader(self, has):
        asked = []

        def read(count):
            asked.append(count)
            if count > has:
                raise urllib.error.HTTPError("https://192.0.2.41:4843/am", 400,
                                             "Bad Request", {}, None)
            return {"outputs": count}
        return read, asked

    def test_four_outputs(self):
        read, asked = self._reader(4)
        self.assertEqual(unica.fewer_outputs(read, 8), ({"outputs": 4}, 4))
        self.assertEqual(asked, [8, 4])

    def test_two_outputs(self):
        read, asked = self._reader(2)
        self.assertEqual(unica.fewer_outputs(read, 8)[1], 2)
        self.assertEqual(asked, [8, 4, 2])

    def test_other_errors_not_retried(self):
        asked = []

        def read(count):
            asked.append(count)
            raise urllib.error.HTTPError("https://192.0.2.41:4843/am", 401, "Unauthorized",
                                         {}, None)
        with self.assertRaises(urllib.error.HTTPError):
            unica.fewer_outputs(read, 8)
        self.assertEqual(asked, [8])

    def test_still_refused(self):
        read, asked = self._reader(0)
        with self.assertRaises(urllib.error.HTTPError):
            unica.fewer_outputs(read, 8)
        self.assertEqual(asked, [8, 4, 2])


class LineOutputTest(unittest.TestCase):
    """Line level detection: clip at a few volts, seen from the voltage and headroom;
    metered as dB under clip. Speaker outputs stay on the volts scale."""

    def setUp(self):
        from dante_mapper import unica
        self.unica = unica
        unica.CLIP_ESTIMATES.clear()
        unica.LINE_SAVED.clear()

    def test_line_outputs(self):
        # (as recorded: 0.37 V peak, 17.4 dB under clip; a silent output says nothing)
        states = [{"volts": 0.372, "headroom": 17.4}, {"volts": 0.0004, "headroom": 90.0}]
        clip = self.unica.line_clip("192.0.2.31", states)
        self.assertAlmostEqual(clip, 2.75, delta=0.05)
        from dante_mapper.gui import powersoftview as pv
        self.assertEqual(pv.output_level(states[0], clip), -17.4)
        self.assertEqual(pv.output_heat(0.372, "X8", states[0], clip), -17.4)
        # (silence later: still line outputs)
        self.assertAlmostEqual(self.unica.line_clip("192.0.2.31", [states[1]]), 2.75,
                               delta=0.05)
        # (after a restart: the clip saved; a quiet output, 50 dB under clip, counts)
        self.unica.CLIP_ESTIMATES.clear()
        self.assertAlmostEqual(self.unica.line_clip("192.0.2.31", []), 2.75, delta=0.05)
        quiet = [{"volts": 0.1, "headroom": 49.0}]
        self.assertAlmostEqual(self.unica.line_clip("192.0.2.34", quiet), 28.2, delta=0.1)

    def test_line_marks(self):
        from dante_mapper.gui import powersoftview as pv
        clip = self.unica.DBU_PEAK_V * 10 ** (7 / 20.0)  # (clip at +7 dBu)
        try:
            pv.set_line_meter("dBu")  # (the default)
            marks = dict((label, db) for db, label in pv.line_marks(clip))
            self.assertAlmostEqual(marks["+6"], -1.0)
            self.assertAlmostEqual(marks["0"], -7.0)
            self.assertNotIn("+12", marks)
            self.assertIn("+7.0 dBu", pv.line_tip(clip))
            pv.set_line_meter("clip")
            self.assertEqual(pv.line_marks(clip)[0], (0.0, "0"))
            volts = dict((label, db) for db, label in pv.line_marks(clip, volts=True))
            self.assertAlmostEqual(volts["1"], 20 * math.log10(1 / clip))
            self.assertNotIn("5", volts)  # (over clip)
            self.assertIn("V peak", pv.line_tip(clip, volts=True))
        finally:
            pv.set_line_meter("dBu")

    def test_speaker_outputs(self):
        states = [{"volts": 40.0, "headroom": 12.0}]
        self.assertIsNone(self.unica.line_clip("192.0.2.32", states))
        self.assertIsNone(self.unica.line_clip("192.0.2.33", []))
        from dante_mapper.gui import powersoftview as pv
        self.assertEqual(pv.output_level(states[0]), pv.volts_db(40.0))


class LoadRowsTest(unittest.TestCase):
    """Status: the Load rows stay when no output's impedance is valid (load detect out)."""

    def test_rows_kept(self):
        from dante_mapper.gui import statusview
        alarms = statusview.powersoft_alarms({"outputs": [{}] * 4}, 4)
        reading = {"health": {"loads": [{"ohms": None, "in_range": True}] * 4}}
        rows, _, cells = statusview.with_loads(alarms, reading, 4)
        self.assertIn(("load", "Load"), rows)
        self.assertEqual(cells[("load", 0)], ("—", None))


class SpeakerAndLoadTest(unittest.TestCase):
    """Speakers, load checks, live impedance, and the slow meter's mains, processor and
    load fields (UNICA API: Amplifier settings → Speakers; Special commands → Live
    impedance; Unsolicited events → Slow meters)."""

    def test_slows_extra(self):
        health = unica.parse_slows({
            "ali": {"mains_n_phases": 1.0, "v_mains_rms": 229.5, "i_mains_rms": 3.2,
                    "active_power_peak": 640.0},
            "arm_info_slow": {"cpu_usage": 44, "memory_usage": 25, "disk_free_mb": 3946.7},
            "output_process": [
                {"detection_nominal_impedence_rms": 7.6, "nominal_impedance_validity": True,
                 "detected_nominal_impedence": True},
                {"detection_nominal_impedence_rms": 0.0, "nominal_impedance_validity": False,
                 "detected_nominal_impedence": False}]})
        self.assertEqual(health["power"], {"phases": 1.0, "volts": 229.5, "amps": 3.2,
                                           "watts_peak": 640.0})
        self.assertEqual(health["system"], {"cpu": 44.0, "memory": 25.0,
                                            "disk_free_mb": 3946.7})
        self.assertEqual(health["loads"][0]["ohms"], 7.6)
        self.assertTrue(health["loads"][0]["in_range"])
        self.assertIsNone(health["loads"][1]["ohms"])  # (not valid)
        self.assertFalse(health["loads"][1]["in_range"])

    def test_fast_meter_ohms(self):
        out = unica.parse_meters({"output_process": [
            {"nominal_impedence": 8.1}, {"meter_v_post_rms": 20.0, "meter_i_post_rms": 2.5},
            {"meter_v_post_rms": 0.01, "meter_i_post_rms": 0.001}]})["output"]
        self.assertEqual([o["ohms"] for o in out], [8.1, 8.0, None])

    def test_speakers(self):
        L, out = unica.LAYOUT, unica.OUT.format(n=0)
        values = {L + "Connections": "0 1 2 3", L + "SpeakerName-0/Name": "Main L",
                  L + "Speaker-0/BrandName": "Example", L + "Speaker-0/ModelName": "LA-12",
                  L + "Speaker-0/Type": 0, L + "Speaker-1/BrandName": "Speaker Brand",
                  L + "Speaker-1/Type": 3, out + "NominalImpedance/Enable/Value": True,
                  out + "NominalImpedance/Low/Value": 2.0,
                  out + "NominalImpedance/High/Value": 16.0}
        parsed = unica.parse_speakers(values, 2)
        self.assertEqual(len(parsed["speakers"]), 1)  # (speaker 2: the API's defaults)
        self.assertEqual(parsed["speakers"][0]["type"], "Line Array")
        self.assertEqual(parsed["speakers"][0]["model"], "LA-12")
        self.assertEqual(parsed["checks"][0]["nominal"], {"on": True, "low": 2.0, "high": 16.0,
                                                          "freq": None})
        self.assertIsNone(parsed["checks"][1]["nominal"]["on"])
        self.assertEqual(len(unica.speaker_keys(2)), 1 + 2 * (9 + 12))

    def test_live_impedance(self):
        reply = {"payload": {"type": 200, "specialAction": {
            "type": 400, "getLiveImpedanceResponse": {
                "frequency": [20, 100, 1000], "magnitude": [12.0, 6.5, 8.0],
                "phase": [30.0, -5.0, 10.0], "variance": [0.1, 0.0, 0.2], "channel": 1}}}}
        curve = unica.parse_live_impedance(reply)
        self.assertEqual(curve["channel"], 1)
        self.assertEqual(curve["points"][1], (100.0, 6.5, -5.0, 0.0))
        with self.assertRaises(ValueError):
            unica.parse_live_impedance({"payload": {}})


class BackupTriggerTest(unittest.TestCase):
    """What sends an input to its next priority, and its signal and pilot tone on each
    source slot, as the amp reports them."""

    def test_triggers(self):
        values = {unica.THRESHOLD_ON.format(n=0): True,
                  unica.THRESHOLD.format(n=0, k=0): 0.7746 * 10 ** (-40 / 20.0),
                  unica.PILOT_KEYS[0][1].format(n=0): True,
                  unica.PILOT_KEYS[3][1].format(n=0): 20000.0,
                  unica.SRC.format(n=0, k=0): 2}
        i = unica.parse_controls(values, 1)["inputs"][0]
        self.assertEqual(i["thresholds"][0], -40.0)
        self.assertTrue(i["threshold_on"] and i["pilot_on"])
        from dante_mapper.gui import statusview
        _, _, cells = statusview.powersoft_inputs({"inputs": [i], "health": {
            "slot_pilot": [[True, False, None, None]]}}, 1)
        self.assertEqual(cells[("trigger", 0)][0], "Threshold -40 dBu, pilot tone 20000 Hz")
        self.assertEqual(cells[("slot_pilot", 0)][0], "●○")

    def test_amp_signal_flags(self):
        meters = unica.parse_meters({"source_selection": [
            {"selected_backup": 0, "meter_peak_0": 0.0, "meter_peak_1": 0.5,
             "signal_presence_0": 1.0, "signal_presence_1": 0.0}]})
        self.assertEqual(unica.hear({}, meters), {1: {0}})  # (the amp's flags, not levels)
        health = unica.parse_slows({"source_selection": [
            {"pilot_tone_detected_actual_0": True, "pilot_tone_detected_actual_1": False}]})
        self.assertEqual(health["slot_pilot"], [[True, False, None, None]])


class DspLoadTest(unittest.TestCase):
    """The Status window's Amplifier grid: DSP load and peak."""

    def test_dsp_rows(self):
        from dante_mapper.gui import statusview
        meters = unica.parse_meters({"dsp_tskmgr": {"dsp_load_avg": 40.0,
                                                    "dsp_load_peak": 65.0}})
        rows, _, cells = statusview.with_power(([], ["Amp"], {}), {"meters": meters})
        self.assertEqual([r[1] for r in rows], ["DSP Load", "DSP Peak"])
        self.assertEqual(cells[("dsp_peak", 0)][0], "65 %")
