"""The Monitoring page (gui/monitoring.py): amplifiers by side and zone, and the tables."""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from dante_mapper import colorcode  # noqa: E402

APP = QApplication.instance() or QApplication([])

from dante_mapper.gui import monitoring  # noqa: E402

# A made-up naming convention: ZONE.SIDE CABLE.BOXES ("A.L1.1-2").
PROFILE = colorcode.load_profile(json.dumps({
    "zone_colors": {"B": "white", "SUB": "green"},
    "shapes": [{"pattern": r"^(?P<zone>A|B|SUB)\.(?P<side>[LR])(?P<cable>\d+)\."
                           r"(?P<boxes>\d+-\d+)$",
                "label": "{tape} {boxes}", "tape_from": "boxes"}]}))


def amp(name, health=None):
    """A made-up Powersoft amplifier."""
    return {"id": "id-" + name, "name": name, "kind": "amplifier", "model": "X4",
            "ips": ["192.0.2.%d" % (10 + len(name))], "unica": {"health": health or {}}}


def model():
    """Amplifiers on both sides, an intercom system, a Dante device and a switch (all
    made-up)."""
    amps = [amp(n) for n in ("A.L1.1-2", "A.L2.3-4", "B.L1.1-2", "A.R1.1-2", "B.R1.1-2",
                             "SUB.L1.1-2", "AMP-X")]
    return {"devices": amps + [
        {"id": "pack", "name": "PACK-BASE", "kind": "other", "comms": {"system": "Test"}},
        {"id": "dante1", "name": "STAGE-IO", "kind": "dante", "dante": True,
         "clock": {"role": "leader"}, "latency_ms": 1.0}],
        "switches": [{"id": "sw1", "name": "SW-101", "ip": "192.0.2.1",
                      "ports": {"1": {"name": "Port 1", "up": True},
                                "2": {"name": "Port 2", "up": False}}}],
        "flows": [], "issues": [{"severity": "error", "device": "dante1",
                                 "text": "STAGE-IO: clock not locked"}]}


class AmpGroupsTest(unittest.TestCase):
    """The amplifiers as the PA is seen from FOH."""

    def test_order(self):
        top, second = monitoring.amp_groups(model()["devices"][:7], PROFILE)
        # Arrays on top: one side outward-first, then the other center-first.
        self.assertEqual([g[0] for g in top], ["B  ·  SR", "A  ·  SR", "A  ·  SL", "B  ·  SL"])
        self.assertEqual([d["name"] for d in top[1][1]], ["A.L1.1-2", "A.L2.3-4"])
        # Other zones under their side; names the convention does not read last.
        self.assertEqual([g[0] for g in second], ["SUB  ·  SR", "Other"])

    def test_subs_nearest_the_center(self):
        profile = colorcode.load_profile(json.dumps({
            "zones": {"SB": "Subs", "FF": "Front fill"},
            "pattern": r"^(?P<zone>A|SB|FF)\.(?P<side>[LR])(?P<cable>\d+)\.(?P<boxes>\d+-\d+)$",
            "label": "{boxes}"}))
        amps = [amp(n) for n in ("FF.L1.1-2", "SB.L1.1-2", "FF.R1.1-2", "SB.R1.1-2")]
        _top, second = monitoring.amp_groups(amps, profile)
        # Seen from FOH: stage right (L) on the left, its subs at its right edge (the
        # center); stage left's subs at its left edge.
        self.assertEqual([g[0] for g in second], ["FF  ·  SR", "SB  ·  SR", "SB  ·  SL",
                                                  "FF  ·  SL"])

    def test_without_a_profile(self):
        top, second = monitoring.amp_groups(model()["devices"][:2], None)
        self.assertEqual(top, [])
        self.assertEqual([g[0] for g in second], ["Other"])


class PageTest(unittest.TestCase):
    """The page filled from a map, and its tabs."""

    def setUp(self):
        self.page = monitoring.MonitoringPage()
        codes = {"id-A.L1.1-2": {"tape": ["#8b4513"], "label": "BRN 1&2"}}
        self.page.set_model(model(), PROFILE, codes)

    def tearDown(self):
        """Delete the page now (left to the interpreter's exit, Qt can crash there)."""
        from PySide6.QtCore import QCoreApplication, QEvent
        self.page._stop()
        self.page.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)

    def test_note_floats(self):
        """The bottom note floats over the page: hiding it does not resize the tiles."""
        body = self.page.body
        self.assertIs(self.page.note.parent(), body)
        self.assertEqual(body.layout().indexOf(self.page.note), -1)

    def test_amplifiers(self):
        self.assertEqual(len(self.page.amps.tiles), 7)
        tile = self.page.amps.tiles["id-A.L1.1-2"]
        self.assertEqual((tile.label, tile.style), ("BRN 1&2", "split"))
        self.assertEqual(self.page.stack.currentIndex(), 0)

    def test_tape_style(self):
        self.page.set_model(model(), PROFILE, {}, "edge")
        self.assertEqual(self.page.amps.tiles["id-A.L1.1-2"].style, "edge")
        self.page.set_model(model(), PROFILE, {}, "unknown")
        self.assertEqual(self.page.style, "split")

    def test_amp_problem(self):
        tile = self.page.amps.tiles["id-A.L1.1-2"]
        tile.set_reading({"health": {"temps": [95.0], "faults": ["Thermal protection"]}})
        self.assertIn("95", tile.info_text())

    def test_tables_and_count(self):
        self.page.show_tab("Dante")
        self.assertEqual(self.page.stack.currentIndex(), 4 + 1)
        self.assertEqual(self.page.count.text(), "1 problem")
        self.page.show_box.setCurrentIndex(1)  # Problems Only
        self.assertEqual(len(self.page.amps.tiles), 7)  # (read, but only problems shown)
        self.assertEqual(self.page.stack.currentIndex(), 5)  # (the tab is kept)

    def test_temperature_kept_between_readings(self):
        """Meters come several times a second, health every few seconds: the temperature
        stays shown between them."""
        tile = self.page.amps.tiles["id-A.L1.1-2"]
        tile.set_reading({"health": {"temps": [52.0], "mains": 0}})
        self.assertIn("52", tile.info_text())
        self.assertIn("Mains OK", tile.info_text())
        tile.set_reading({"meters": {"outputs": [-20.0, -18.0, -60.0, -60.0]}})
        self.assertIn("52", tile.info_text())

    def test_meters_in_and_out(self):
        tile = self.page.amps.tiles["id-A.L1.1-2"]
        tile.set_reading({"meters": {"inputs": [-20.0, -30.0],
                                     "outputs": [-10.0, -12.0, -60.0, -60.0]}})
        self.assertEqual((len(tile.inputs.bars), len(tile.outputs.bars)), (2, 4))
        tile.set_reading({"outputs": [{"index": 1, "name": "Main L"}]})
        self.assertEqual(tile.outputs.bars[0].toolTip(), "Out 1 (Main L)")

    def test_same_amps_not_laid_out_again(self):
        """A new reading of the network with the same amplifiers keeps the tiles (and their
        readings): the page is not rebuilt, scaled again or its live readings restarted."""
        tile = self.page.amps.tiles["id-A.L1.1-2"]
        tile.set_reading({"health": {"temps": [52.0]}})
        fits, starts = [], []
        self.page.amps_view.changed = lambda: fits.append(1)
        self.page._start = lambda: starts.append(1)
        codes = {"id-A.L1.1-2": {"tape": ["#8b4513"], "label": "BRN 1&2"}}
        self.page.set_model(model(), PROFILE, codes)
        self.assertIs(self.page.amps.tiles["id-A.L1.1-2"], tile)
        self.assertIn("52", tile.info_text())
        self.assertEqual((fits, starts), ([], []))
        self.page.set_model(model(), PROFILE, {}, "edge")  # (a change: laid out again)
        self.assertEqual(fits, [1])
        self.assertIsNot(self.page.amps.tiles["id-A.L1.1-2"], tile)

    def test_sides_as_wide_as_each_other(self):
        """The center of the stage is the center of the page."""
        sides = self.page.amps.sides
        self.assertEqual(sides["SR"].minimumWidth(), sides["SL"].minimumWidth())
        self.assertGreater(sides["SR"].minimumWidth(), 0)

    def test_note_hides(self):
        page = self.page
        page.show()
        self.assertTrue(page.note_timer.isActive())
        page.note_timer.timeout.emit()
        self.assertTrue(page.note.isHidden())

    def test_tab_counts(self):
        texts = [b.text() for b in self.page.tabs.buttons]
        self.assertEqual(texts, ["Amplifiers (7)", "Wireless", "Intercom (1)", "Dante (1)",
                                 "Switches (1)", "RTA"])

    def test_receivers(self):
        data = model()
        data["devices"].append({
            "id": "rx1", "name": "RX-1", "model": "ULXD4Q", "ips": ["192.0.2.40"],
            "wireless": {"system": "shure", "model": "ULXD4Q", "band": "G50", "channels": [
                {"index": 1, "name": "VOX 1", "tx": "ULXD2", "battery": 4, "runtime": 310,
                 "antenna": "A", "rf": -60, "audio": -20},
                {"index": 2, "name": "VOX 2", "tx": "ULXD2", "battery": 1, "runtime": 20,
                 "antenna": "B", "rf": -70, "audio": -30}]}})
        self.page.set_model(data, PROFILE, {})
        tile = self.page.receivers.tiles["rx1"]
        self.assertEqual(len(tile.channels), 2)
        self.assertEqual(tile.channels[0].time.text(), "5 h 10 min")
        self.assertEqual(tile.channels[0].battery.bars, 4)
        self.assertEqual(tile.key, "warning")  # (VOX 2's battery is low)
        self.assertIn("VOX 2: battery low", tile.info_text())
        self.assertEqual(tile.subtitle(), "ULXD4Q · G50 · 192.0.2.40")
        self.assertEqual(self.page.tabs.buttons[1].text(), "Wireless (1)")
        self.page.show_tab("Wireless")
        self.assertEqual(self.page.stack.currentIndex(), 2)
        tile.set_reading({"channels": [{"index": 1, "name": "VOX 1", "tx": None}]})
        self.assertEqual(tile.channels[0].time.text(), "No TX")
        self.assertEqual(len(tile.channels), 1)

    def test_dante_errors_and_late_packets(self):
        device = {"port_errors": {"primary": 2, "secondary": 1},
                  "avb": {"counters": {"streams_in": {"0": {"late_timestamp": 12},
                                                      "1": {"late_timestamp": 0}}}}}
        self.assertEqual(monitoring.dante_errors(device), (3, 12))
        self.assertEqual(monitoring.dante_errors({}), (None, None))
        headers, rows = self.page._dante({}, False)
        self.assertEqual(headers[-3:], ["Errors", "Packets", "Status"])
        self.assertEqual(rows[0][1][-3:-1], ["—", "—"])  # (not reported)
        self.assertEqual(monitoring.without_name("SW-1: weak light", "SW-1"), "Weak light")
        self.assertEqual(monitoring.without_name("SW-1 Port 6 drops", "SW-1"), "Port 6 drops")

    def test_zoom(self):
        self.page.show_tab("Amplifiers")
        view = self.page.amps_view
        self.page.zoom(1.25)
        self.assertAlmostEqual(view.zoom, 1.25)
        self.page.zoom(100)
        self.assertEqual(view.zoom, view.ZOOM_MAX)
        self.page.zoom_to_fit()
        self.assertEqual(view.zoom, 1.0)

    def test_switch_tile(self):
        tile = self.page.switches.tiles["sw1"]
        self.assertFalse(hasattr(tile, "outputs"))
        self.assertIsNone(tile.key)  # (the outline stays plain)
        self.assertIn("Double-click", tile.toolTip())

    def test_switch_port_and_title(self):
        tile = self.page.switches.tiles["sw1"]
        ports, opened = [], []
        self.page.portSelected.connect(lambda sid, index: ports.append((sid, index)))
        self.page.deviceActivated.connect(opened.append)
        tile.faceplate.portClicked.emit("1")
        self.assertEqual(ports, [("sw1", "1")])
        self.assertEqual(opened, [])  # (a port: the Details panel, not Config)
        tile.clicked.emit("sw1")  # (a double-click on its title bar)
        self.assertEqual(opened, ["sw1"])

    def test_switch_rows(self):
        """Switch tiles fill rows left to right, a new row when the next would not fit."""
        view = self.page.switches
        choices = list(view.column_choices())
        self.assertEqual(choices, sorted(choices, reverse=True))
        view.set_column_max(min(choices))  # (the narrowest: the widest tile alone)
        self.assertGreaterEqual(view.rows.count(), 1)
        for i in range(view.rows.count()):
            row = view.rows.itemAt(i).layout()
            tiles = [row.itemAt(j).widget() for j in range(row.count())
                     if row.itemAt(j).widget()]
            used = sum(t.sizeHint().width() for t in tiles) + 10 * (len(tiles) - 1)
            self.assertTrue(len(tiles) == 1 or used <= min(choices))

    def test_amp_address_first(self):
        tile = self.page.amps.tiles["id-A.L1.1-2"]
        self.assertTrue(tile.subtitle().startswith((tile.device.get("ips") or ["?"])[0]))

    def test_click_opens_config(self):
        seen = []
        self.page.deviceActivated.connect(seen.append)
        self.page.amps.tiles["id-A.L1.1-2"].clicked.emit("id-A.L1.1-2")
        self.assertEqual(seen, ["id-A.L1.1-2"])

    def test_not_read_live_when_hidden(self):
        self.page.show_tab("Amplifiers")
        self.assertEqual(self.page.lives, [])

    def test_empty(self):
        self.page.set_model(None)
        self.assertEqual(self.page.stack.currentIndex(), 1)


class AmpTempsTest(unittest.TestCase):
    """A Powersoft amp tile's temperature opens Temperature History with every sensor, from
    the engine's readings when the tile has none of its own."""

    def test_tile_opens_every_sensor(self):
        from dante_mapper.gui import statehistoryview, tempview
        page = monitoring.MonitoringPage()
        page.set_model(model(), PROFILE, {})
        tile = page.amps.tiles["id-A.L1.1-2"]
        sensors = {"Module 1 A": [(1000.0, 60.0)], "Module 1 B": [(1000.0, 64.0)],
                   "Power Supply": [(1000.0, 50.0)]}
        before = tempview.FETCH
        tempview.FETCH = lambda source: {"sensors": sensors} if source == tile.id else {}
        try:
            import time
            sensors = {k: [(time.time() - 60, c) for _, c in v] for k, v in sensors.items()}
            window = None
            opened = []
            real = statehistoryview.open_amp_temps
            statehistoryview.open_amp_temps = lambda *a, **k: opened.append(real(*a, **k))
            try:
                tile._amp_temps()
            finally:
                statehistoryview.open_amp_temps = real
            window = opened[0]
            graph = window.graph
            self.assertEqual(graph.columns, ["Hottest", "Module 1 A", "Module 1 B",
                                             "Power Supply"])
            now = time.time()
            values = graph.values_at(now, now)
            self.assertEqual(values[0], graph.shown(64.0))
            self.assertEqual(graph.hottest_at(values), "Module 1 B")
            window.close()
        finally:
            tempview.FETCH = before
            page._stop()
            page.deleteLater()


class SettingsTest(unittest.TestCase):

    def test_default_tape_is_split(self):
        from dante_mapper.gui import settingsdialog
        self.assertEqual(settingsdialog.PREFS["monitor_tape"], "split")
        self.assertEqual(monitoring.TAPE_STYLES[0], ("split", "Split (Diagonal)"))


if __name__ == "__main__":
    unittest.main()


class PortBlinkTest(unittest.TestCase):
    """Switches: a port's light flickers with its traffic, as on a switch's front."""

    def test_flicker(self):
        from dante_mapper.gui import switches
        face = switches.Faceplate(key=False, body=False)
        face.activity = {"1": 5e8, "2": 0.0}
        face.flicker(chance=lambda p: True)
        self.assertEqual(face.dark, {"1"})  # (a port with no traffic stays lit)
        face.flicker(chance=lambda p: False)
        self.assertEqual(face.dark, set())
        seen = []
        face.flicker(chance=lambda p: seen.append(p) or False)
        self.assertTrue(0.15 < seen[0] <= 0.75)  # (busier: more often dark)


class AmpTileTest(unittest.TestCase):
    """An amplifier tile: a reading that changes only the meters moves only the meters."""

    def test_height_not_from_width(self):
        """A tile's height does not follow its width: a long error that wraps to fewer lines
        when widened made the page's fit and the tiles' width take turns (the tiles jumped)."""
        d = {"id": "a1", "name": "AMP-1", "kind": "amplifier", "ips": ["192.0.2.10"],
             "unica": {"health": {"temps": [40.0] * 4},
                       "state_error": "No answer (timed out); HTTP Error 409: Conflict"}}
        tile = monitoring.AmpTile(d, None, "split")
        tile.set_reading(None)
        narrow = tile.height()
        tile.set_tile_width(int(monitoring.TILE_W * 2))
        tile.set_reading(None)
        self.assertEqual(tile.height(), narrow)

    def test_meters_only(self):
        d = {"id": "a1", "name": "AMP-1", "kind": "amplifier", "ips": ["192.0.2.10"],
             "unica": {"health": {"temps": [40.0] * 4}}}
        tile = monitoring.AmpTile(d, None, "split")
        health = {"temps": [40.0] * 4}
        tile.set_reading({"health": health, "meters": {"inputs": [-20.0] * 4,
                                                       "outputs": [-20.0] * 4}})
        self.assertFalse(tile._meters_only({"health": {"temps": [41.0] * 4},
                                            "meters": {"inputs": [-10.0] * 4,
                                                       "outputs": [-10.0] * 4}}))
        reading = {"health": {"temps": [41.0] * 4}, "meters": {"inputs": [-6.0] * 4,
                                                               "outputs": [-6.0] * 4}}
        self.assertFalse(tile._meters_only(reading))  # (the same health again: the meters)
        reading = dict(reading, meters={"inputs": [-3.0] * 4, "outputs": [-3.0] * 4})
        self.assertTrue(tile._meters_only(reading))
        self.assertEqual(tile.inputs.bars[0].meter.level, -3.0)
        reading = dict(reading, meters=dict(reading["meters"], selected=[1, 0, 0, 0]))
        self.assertFalse(tile._meters_only(reading))  # (a source changed: the whole tile)


class AmpOutputsTest(unittest.TestCase):
    """A Powersoft amplifier's outputs on its tile: the level from the peak voltage (the
    Config page's volts scale), colored by the voltage against the model's maximum, gain
    reduction bars, and each output's thermal limiter and protection on its meter and
    number."""

    def test_levels_from_volts(self):
        from dante_mapper import unica
        from dante_mapper.gui import powersoftview
        meters = unica.parse_meters({"output_process": [
            {"meter_v_post_peak": 20.0, "meter_headroom": 2.0,
             "user_gain_reduction_total": 0.5, "soa_gain_reduction_current_clamp_limiter": 1.0}]})
        levels, heats, grs = monitoring._outputs(meters, "X8")
        self.assertAlmostEqual(levels[0], powersoftview.volts_db(20.0))
        self.assertAlmostEqual(heats[0], -18.84, places=2)  # (20 V against the X8's 175 V)
        self.assertAlmostEqual(monitoring._outputs(meters)[1][0], -20.0)  # (model not known)
        self.assertEqual(grs, [(-6.0, 0.0)])
        self.assertEqual(monitoring._outputs({"outputs": [-12.0]}), ([-12.0], (), ()))

    def test_meter_timeline(self):
        """A Powersoft amplifier's meters open their timeline on a click; others' do not."""
        d = {"id": "a2", "name": "AMP-2", "kind": "amplifier", "ips": ["192.0.2.11"],
             "unica": {"model": "X4L", "health": {}}}
        tile = monitoring.AmpTile(d, None, "split")
        tile.set_reading({"meters": {"inputs": [-20.0] * 4, "outputs": [-20.0] * 4}})
        self.assertTrue(tile.outputs.bars and all(b.meter.timeline for b in tile.outputs.bars))
        opened = []
        tile.show_meter = lambda kind, n: opened.append((kind, n))
        tile.outputs.bars[1].meter.opened.emit()
        self.assertEqual(opened, [("out", 1)])
        other = monitoring.AmpTile(dict(d, id="a3", unica=None), None, "split")
        self.assertFalse(any(b.meter.timeline for b in other.outputs.bars))

    def test_clear_clips(self):
        from dante_mapper.gui import glensoundview as G
        meters = [G.Meter(80), G.Meter(80)]
        for meter in meters:
            meter.latched = True
        G.clear_clips()
        self.assertFalse(any(m.latched for m in meters))

    def test_priority_badge(self):
        """The priority in use always shown; a backup flashes the title bar red."""
        d = {"id": "a4", "name": "AMP-4", "kind": "amplifier", "ips": ["192.0.2.12"],
             "unica": {"model": "X4L", "health": {}}}
        tile = monitoring.AmpTile(d, None, "split")
        self.assertIsNone(tile.badge())
        tile.priority = ("P1", None, "In 1: P1")
        self.assertEqual(tile.badge(), ("P1", None))
        self.assertFalse(tile.backup())
        self.assertIsNone(tile.head_flash(monitoring._colors()))
        tile.priority = ("P2", "error", "In 1: P2")
        self.assertTrue(tile.backup())
        # The title bar and edge flash, not the body (a body repaint redraws every meter).
        self.assertIsNotNone(tile.head_flash(monitoring._colors()))
        self.assertIsNone(tile.flash(monitoring._colors()))
        # Its background in the resistor color code: P1 brown, P2 red, P4 yellow.
        self.assertEqual(monitoring.badge_color("P1").name(), "#7a4a1e")
        self.assertEqual(monitoring.badge_color("P2").name(), "#d42020")
        self.assertEqual(monitoring.badge_color("P4").name(), "#f2d200")
        self.assertIsNone(monitoring.badge_color("PROT"))

    def test_alarms(self):
        d = {"id": "a1", "name": "AMP-1", "kind": "amplifier", "ips": ["192.0.2.10"],
             "unica": {"model": "X4L", "health": {}}}
        tile = monitoring.AmpTile(d, None, "split")
        outputs = [{}, {"thermal": True}, {"protection": True}, {"unrecoverable": True}]
        health = {"temps": [60.0] * 4, "outputs": outputs}
        tile.set_reading({"health": health, "meters": {"inputs": [-20.0] * 4,
                                                       "outputs": [-20.0] * 4}})
        bars = tile.outputs.bars
        self.assertEqual([b.meter.badge for b in bars],
                         [None, ("TH", "warning"), ("PROT", "error"), ("PROT", "error")])
        self.assertEqual([b.label.alarm for b in bars], [None, "warning", "error", "error"])
        self.assertIn("thermal limiter on", bars[1].toolTip())
        bars[2].meter.set_gr((-6.0, -30.0))
        self.assertEqual(bars[2].meter.gr, (-6.0, -30.0))
        bars[2].meter.resize(20, 80)
        self.assertFalse(bars[2].meter.grab().isNull())

    def test_peak_hold_monitoring_only(self):
        """Peak (Monitoring) holds Monitoring's meters only, not Config's."""
        import time
        from dante_mapper.gui import glensoundview as G
        config, tile = G.Meter(80), G.Meter(80)
        tile.follows_hold = True
        G.Meter.hold = True
        try:
            for meter in (config, tile):
                meter.set_level(-3.0)
                meter.peak = (-3.0, time.monotonic() - 10)  # (long ago)
                meter.set_level(-30.0)
            self.assertEqual(config.peak[0], -30.0)
            self.assertEqual(tile.peak[0], -3.0)
        finally:
            G.Meter.hold = False

    def test_bars_shown(self):
        """Settings → Output Meters: each gain reduction bar on or off."""
        from dante_mapper.gui import glensoundview as G
        meter = G.Meter(80)
        meter.resize(22, 80)
        meter.set_gr((-6.0, -3.0))
        try:
            self.assertEqual([n for _r, n in meter._geometry()["gr"]], [0, 1])
            G.set_meter_gr(False, True)
            self.assertEqual([n for _r, n in meter._geometry()["gr"]], [1])
            G.set_meter_gr(False, False)
            self.assertNotIn("gr", meter._geometry())
            self.assertFalse(meter.grab().isNull())
        finally:
            G.set_meter_gr(True, True)


class NameLabelTest(unittest.TestCase):
    """Names under the meters: a subscribed input without its device, initials when too long;
    Condense leaves the numbers and gives their room to the meters."""

    def test_short_names(self):
        from dante_mapper.gui import channelnames
        self.assertEqual(channelnames.short_name("PA LEFT@CONSOLE-A"), "PA LEFT")
        self.assertEqual(channelnames.initials("PA LEFT"), "PAL")
        self.assertEqual(channelnames.initials("SUB ARRAY L2"), "SUBAL2")
        self.assertEqual(channelnames.initials("02"), "02")

    def test_hide_names(self):
        group = monitoring.MeterGroup("In", "In")
        group.set_count(2)
        group.set_names({1: "PA LEFT@CONSOLE-A"})
        group.set_room(20)
        bar = group.bars[0]
        self.assertEqual(bar.label.height(), 20)
        self.assertIn("PA LEFT@CONSOLE-A", bar.toolTip())
        try:
            monitoring.NameTag.hidden = True
            group.set_room(group.room)
            self.assertEqual(bar.label.height(), monitoring.NameTag.SHORT)
            self.assertEqual(bar.meter.height(), monitoring.METER_H + bar.meter.light_room +
                             monitoring.NameTag.HEIGHT - monitoring.NameTag.SHORT)
        finally:
            monitoring.NameTag.hidden = False


class FitTest(unittest.TestCase):
    def test_refit_resizes_the_page(self):
        """A refit at the same size and scale still puts the page back at that size: resized
        meanwhile (tiles added and taken away), its tiles were left outside the view and the
        page showed blank."""
        from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget
        page = QWidget()
        label = QLabel("AMP-MAIN-L")
        label.setFixedSize(200, 100)
        QVBoxLayout(page).addWidget(label)
        view = monitoring.FitView(page)
        view.resize(400, 200)
        view.fit()
        size = page.size()
        page.resize(size.width() * 3, size.height())
        view.fit()
        self.assertEqual(page.size(), size)

    def test_scroll_bar_does_not_refit(self):
        """A scroll bar shown or hidden (by the fit, or an overlay bar on a Mac) does not fit
        the page again: else the fit and the scroll bar take turns and the tiles jump back
        and forth."""
        from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget
        page = QWidget()
        QVBoxLayout(page).addWidget(QLabel("AMP-MAIN-L"))
        view = monitoring.FitView(page)
        view.resize(400, 200)
        view.show()
        view.fit()
        view.timer.stop()
        view.zoom_by(3.0)  # (larger than the view: its scroll bars shown)
        QApplication.processEvents()
        self.assertTrue(view.verticalScrollBar().isVisible())
        self.assertFalse(view.timer.isActive())
        view.resize(300, 200)  # (the window resized: fitted again)
        QApplication.processEvents()
        QApplication.processEvents()
        self.assertEqual(view.fitted_for, view.room())
        self.assertEqual(view.room().width(), 300)
        view.close()


class PinchTest(unittest.TestCase):
    def test_touch_screen_pinch_zooms(self):
        """A two-finger pinch on a touch screen (Windows) zooms the page."""
        from PySide6.QtCore import QPointF
        from PySide6.QtWidgets import QGestureEvent, QLabel, QPinchGesture, QVBoxLayout, QWidget
        page = QWidget()
        label = QLabel("AMP-MAIN-L")
        label.setFixedSize(300, 200)
        QVBoxLayout(page).addWidget(label)
        view = monitoring.FitView(page)
        view.resize(400, 300)
        view.fit()
        gesture = QPinchGesture()
        gesture.setScaleFactor(1.5)
        gesture.setChangeFlags(QPinchGesture.ScaleFactorChanged)
        gesture.setCenterPoint(QPointF(view.viewport().mapToGlobal(
            view.viewport().rect().center())))
        event = QGestureEvent([gesture])
        self.assertTrue(view.viewportEvent(event))
        self.assertAlmostEqual(view.zoom, 1.5)
        # The map: the same.
        from dante_mapper.gui import mapview
        view = mapview.MapView()
        view.resize(400, 300)
        before = view.transform().m11()
        event = QGestureEvent([gesture])
        self.assertTrue(view.viewportEvent(event))
        self.assertAlmostEqual(view.transform().m11(), before * 1.5)


class TooltipTest(unittest.TestCase):
    def test_tooltip_of_widget_under_pointer(self):
        """A scaled page's tooltip is the one of the widget under the pointer, held to that
        widget's area on the screen."""
        from unittest import mock
        from PySide6.QtCore import QEvent, QPoint
        from PySide6.QtGui import QHelpEvent
        from PySide6.QtWidgets import QHBoxLayout, QLabel, QWidget
        page = QWidget()
        row = QHBoxLayout(page)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        for name in ("AMP-MAIN-L", "AMP-MAIN-R"):
            label = QLabel(name)
            label.setFixedSize(100, 50)
            label.setToolTip("Open %s's Controls page in Config" % name)
            row.addWidget(label)
        view = monitoring.FitView(page)
        view.resize(400, 100)
        view.fit()
        shown = []
        with mock.patch.object(monitoring.QToolTip, "showText",
                               lambda pos, text, w, rect: shown.append((text, rect))):
            for x in (50, 150):  # (page coordinates: the first label, then the second)
                at = view.mapFromScene(view.proxy.mapToScene(QPoint(x, 25)))
                view.viewportEvent(QHelpEvent(QEvent.ToolTip, at, view.mapToGlobal(at)))
        self.assertEqual([t for t, _r in shown],
                         ["Open AMP-MAIN-L's Controls page in Config",
                          "Open AMP-MAIN-R's Controls page in Config"])
        self.assertTrue(shown[1][1].contains(view.mapFromScene(
            view.proxy.mapToScene(QPoint(150, 25)))))
