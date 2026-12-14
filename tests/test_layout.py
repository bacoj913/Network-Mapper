"""Tests for the map's layout and the app window. From the project folder (network-mapper):
python -m unittest discover -s tests"""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from dante_mapper import demo, layout, topology  # noqa: E402

# The window's tests need Qt: import it only to see whether it is installed.
try:
    import PySide6
    del PySide6  # not used here (and deleting it tells pyflakes the import is meant)
    HAVE_QT = True
except ImportError:
    HAVE_QT = False


def scenarios():
    """The networks every layout test draws: {name: raw scan}, from the demo to 600 devices."""
    no_switches = demo.raw()
    no_switches["switches"] = []
    return {
        "demo": demo.raw(),
        "no switches": no_switches,
        "270 devices, 20 switches, core/distribution/edge": demo.large(shape="tree"),
        "270 devices, 20 switches, all under one core": demo.large(shape="star"),
        "270 devices, 20 switches, no links known": demo.large(shape="nolinks"),
        "600 devices, 40 switches": demo.large(switches=40, devices=600, shape="star"),
    }


class LayoutTest(unittest.TestCase):
    """Laying the map out (no window needed)."""
    def test_every_scenario_draws_cleanly(self):
        """Every scenario lays out with nothing overlapping, and every device is shown exactly
        once."""
        for name, raw in scenarios().items():
            model = topology.build(raw)
            for show_other in (True, False):
                with self.subTest(name, show_other=show_other):
                    lay = layout.build(model, show_other=show_other)
                    self.assertEqual(layout.check(lay), [])
                    shown = [d["id"] for d in model["devices"]
                             if show_other or d["kind"] not in layout.HIDDEN_KINDS]
                    gear = [h.id for h in lay.hubs if h.gear is not None]
                    self.assertEqual(sorted(list(lay.rows) + gear), sorted(shown))  # each once

    def test_big_networks_fit_a_screen(self):
        """Big networks are not one long strip: at most ROW_MAX switches side by side under a
        switch, then the next row."""
        for shape in ("tree", "star", "nolinks"):
            lay = layout.build(topology.build(demo.large(shape=shape)))
            aspect = lay.bounds.w / lay.bounds.h
            self.assertTrue(0.5 < aspect < 4.5, "%s: %.2f" % (shape, aspect))
            for hub in lay.hubs:
                self.assertTrue(all(len(r) <= layout.ROW_MAX for r in hub.child_rows))

    def test_same_layout_in_any_window(self):
        """One tree is laid out the same way whatever the window's shape: the switches under
        a switch do not move between rows when the window changes."""
        model = topology.build(demo.large(shape="tree"))
        places = []
        for aspect in (0.8, 1.5, 2.5):
            lay = layout.build(model, aspect=aspect)
            self.assertEqual(layout.check(lay), [])
            places.append({h.id: (h.rect.x, h.rect.y) for h in lay.hubs})
        self.assertEqual(places[0], places[1])
        self.assertEqual(places[1], places[2])

    def test_separate_trees_take_the_window_shape(self):
        """Separate trees are arranged in the shape of the window, wide or tall."""
        model = topology.build(demo.large(shape="nolinks"))
        wide = layout.build(model, aspect=2.5)
        tall = layout.build(model, aspect=0.8)
        self.assertGreater(wide.bounds.w / wide.bounds.h, tall.bounds.w / tall.bounds.h)

    def test_tree_hangs_from_the_core(self):
        """A core / distribution / edge network is drawn as a tree from the core switch."""
        lay = layout.build(topology.build(demo.large(shape="tree")))
        roots = [h for h in lay.hubs if h.parent is None]
        self.assertEqual([h.data["name"] for h in roots], ["SW-CORE"])
        dist = [h for h in lay.hubs if h.data["name"].startswith("SW-DIST")]
        self.assertTrue(all(h.parent is roots[0] for h in dist))
        self.assertTrue(all(c.parent in dist for h in dist for c in h.children))

    def test_router_on_top_without_managed_switches(self):
        """With no managed switches, the router is at the top with the other gear under it."""
        # A home or office network nobody reads over SNMP: the router at the top, the other
        # network gear under it, and the devices whose port is not known listed in it.
        raw = demo.raw()
        raw["switches"] = []
        lay = layout.build(topology.build(raw))
        roots = [h for h in lay.hubs if h.parent is None]
        self.assertEqual([h.data["name"] for h in roots], ["venue-gateway.venue.lan"])
        under = sorted(h.data["name"] for h in roots[0].children)
        self.assertEqual(under, ["u6-lite-foh.venue.lan"])
        self.assertIn("AMP-MAIN-L", [d["name"] for d, _ in roots[0].devices])
        self.assertFalse([h for h in lay.hubs if h.cloud])
        self.assertEqual(layout.check(lay), [])

    def test_separate_networks_drawn_apart(self):
        """Two cards on two separate networks (office Wi-Fi and the show network): the
        office router does not take the show network's devices."""
        raw = demo.raw()
        raw["switches"] = []
        raw["interfaces"] = [
            {"name": "en0", "ip": "192.168.1.99", "netmask": "255.255.255.0"},
            {"name": "en7", "ip": "192.168.10.99", "netmask": "255.255.255.0"}]
        lay = layout.build(topology.build(raw))
        roots = {h.data["name"]: h for h in lay.hubs if h.parent is None}
        self.assertEqual(sorted(roots), ["Network  ·  192.168.10.0/24 (en7)",
                                         "venue-gateway.venue.lan"])
        router = roots["venue-gateway.venue.lan"]
        self.assertEqual([h.data["name"] for h in router.children], ["u6-lite-foh.venue.lan"])
        self.assertNotIn("AMP-MAIN-L", [d["name"] for d, _ in router.devices])
        show = roots["Network  ·  192.168.10.0/24 (en7)"]
        self.assertIn("AMP-MAIN-L", [d["name"] for d, _ in show.devices])
        self.assertNotIn(show, router.children)
        self.assertEqual(layout.check(lay), [])

    def test_audio_only_keeps_the_router_on_top(self):
        """With one switch and most devices behind the router, the router stays the top."""
        # A home network: one switch read over SNMP, the router on one of its ports with most
        # of the devices behind it, no clock leader on the switch. Hiding the devices that
        # are not audio must not make the switch the top.
        model = topology.build(demo.raw())
        foh = next(s for s in model["switches"] if s["name"] == "SW-FOH")
        model["switches"] = [foh]
        model["links"] = []
        model["devices"] = [d for d in model["devices"]
                            if d["attachments"] and d["attachments"][0]["switch"] == foh["id"]
                            and d.get("role") != "Wi-Fi access point"]
        for d in model["devices"]:
            d["attachments"] = d["attachments"][:1]
            if d.get("clock"):
                d["clock"] = dict(d["clock"], role="follower")
        for show in (True, False):
            lay = layout.build(model, show_other=show)
            roots = [h for h in lay.hubs if h.parent is None]
            self.assertEqual([h.data["name"] for h in roots], ["venue-gateway.venue.lan"], show)
            self.assertEqual(layout.check(lay), [])

    def test_gear_on_a_switch_port_has_its_devices(self):
        """Gear on a switch port (the router) holds the devices behind it, the access point too."""
        # The router and access point are on SW-FOH port 8 with the office: the office is
        # behind the router, the access point too.
        lay = layout.build(topology.build(demo.raw()))
        hubs = {h.data["name"]: h for h in lay.hubs}
        gateway = hubs["venue-gateway.venue.lan"]
        self.assertEqual(gateway.parent.data["name"], "SW-FOH")
        self.assertEqual(gateway.downlink["if"], 8)
        self.assertIn("office-printer.venue.lan", [d["name"] for d, _ in gateway.devices])
        self.assertIs(hubs["u6-lite-foh.venue.lan"].parent, gateway)

    def test_gateway_in_line_with_the_clock_leader(self):
        """The default gateway on the clock leader's switch is drawn beside that switch, in
        line with it (not under it), in every view."""
        model = topology.build(demo.raw())
        for pa in (False, True):
            lay = layout.build(model, pa=pa)
            hubs = {h.data["name"]: h for h in lay.hubs}
            foh, gateway = hubs["SW-FOH"], hubs["venue-gateway.venue.lan"]
            self.assertIn(gateway, foh.right, pa)
            self.assertEqual(gateway.rect.y, foh.rect.y, pa)
            up = next(ln for ln in lay.lines if ln.get("child") == gateway.id)
            self.assertEqual(up["points"], [(foh.rect.right, foh.rect.y + layout.HEAD_H / 2),
                                            (gateway.rect.x,
                                             gateway.rect.y + layout.HEAD_H / 2)], pa)
            self.assertEqual(layout.check(lay), [], pa)

    def test_router_not_the_gateway_also_in_line(self):
        """A router on the clock leader's switch that is not this computer's gateway (its
        DHCP lease not yet renewed) is drawn beside the switch too."""
        model = topology.build(demo.raw())
        for d in model["devices"]:
            if d.get("role") == "Router":
                d["gateway"] = False
        lay = layout.build(model)
        hubs = {h.data["name"]: h for h in lay.hubs}
        self.assertIn(hubs["venue-gateway.venue.lan"], hubs["SW-FOH"].right)

    def test_second_clock_leader_does_not_move_the_root(self):
        """A second clock leader that is not a Dante device (an intercom's AES67 clock), on
        a switch whose name sorts first, does not take the top: the Dante clock leader's
        switch stays there, with the default gateway beside it."""
        model = topology.build(demo.raw())
        ids = {s["name"]: s["id"] for s in model["switches"]}
        other = next(d for d in model["devices"] if d["attachments"] and
                     d["attachments"][0]["switch"] == ids["SW-STAGE"])
        other.update(dante=False, clock={"role": "leader", "version": "PTPv2",
                                         "domain": "_DFLT"})
        for s in model["switches"]:
            if s["id"] == ids["SW-STAGE"]:
                s["name"] = "A-STAGE"  # (ahead of SW-FOH by name)
        lay = layout.build(model)
        hubs = {h.data["name"]: h for h in lay.hubs}
        self.assertIsNone(hubs["SW-FOH"].parent)
        self.assertIn(hubs["venue-gateway.venue.lan"], hubs["SW-FOH"].right)

    def test_device_placed_by_hand_under_gear(self):
        """A device placed under some gear by hand is drawn there."""
        model = topology.build(demo.raw())
        ap = next(d for d in model["devices"] if d["name"] == "u6-lite-foh.venue.lan")
        for d in model["devices"]:
            if d["name"] == "TALKBACK":
                d["placed_under"] = ap["id"]
        lay = layout.build(model)
        hub = next(h for h in lay.hubs if h.id == ap["id"])
        self.assertIn("TALKBACK", [d["name"] for d, _ in hub.devices])
        self.assertEqual(layout.check(lay), [])

    def test_switch_links_are_labeled(self):
        """Links between switches, and to the router, are labeled with their ports and speed."""
        lay = layout.build(topology.build(demo.raw()))  # a link on each network
        # Switch to switch, on each network (and SW-STAGE to SW-MON); and the router's port.
        self.assertEqual(sorted(lb["text"] for lb in lay.labels),
                         ["Port 10 ↔ Port 10  ·  1 Gb/s", "Port 8  ·  1 Gb/s"] +
                         ["Port 9 ↔ Port 9  ·  1 Gb/s"] * 2)

    def test_clock_leader_on_top(self):
        """Without a router, the tree starts at the clock leader's switch (FOH), not at the
        switch in the middle (the stage left rack that feeds stage right and the delays)."""
        model = topology.build(demo.raw_for("pa"))
        names = {s["id"]: s["name"] for s in model["switches"]}
        roots = [names[h.id] for h in layout.build(model).hubs
                 if h.parent is None and h.id in names]
        self.assertEqual(roots[0], "FOH-DRIVE-PRI")

    def test_internet_on_top_of_the_router(self):
        """The Internet is the top of the map when the router is the top anyway; when the
        router hangs off a switch further down, it hangs from the router and the switches
        keep their shape."""
        def internet(model, router_id):
            node = {"id": "__internet", "name": "Internet", "kind": "network",
                    "role": "Internet", "ips": [], "attachments": [], "macs": []}
            link = {"a": {"switch": router_id, "if": None, "port": "WAN"},
                    "b": {"switch": "__internet", "if": None, "port": None}, "speed": None}
            return dict(model, devices=model["devices"] + [node],
                        links=model["links"] + [link])
        # The demo: the router is on an SW-FOH access port.
        model = topology.build(demo.raw())
        router = next(d["id"] for d in model["devices"] if d.get("role") == "Router")
        hubs = {h.id: h for h in layout.build(internet(model, router)).hubs}
        self.assertIs(hubs["__internet"].parent, hubs[router])
        top = [h.id for h in layout.build(model).hubs if h.parent is None]
        self.assertEqual([h.id for h in hubs.values() if h.parent is None], top)
        # No managed switches: the router is the top, so the Internet goes above it.
        raw = demo.raw()
        raw["switches"] = []
        model = topology.build(raw)
        router = next(d["id"] for d in model["devices"] if d.get("role") == "Router")
        hubs = {h.id: h for h in layout.build(internet(model, router)).hubs}
        self.assertIsNone(hubs["__internet"].parent)
        self.assertIs(hubs[router].parent, hubs["__internet"])

    def test_dragged_switch_moves_its_group(self):
        """A switch moved by hand takes its devices and the switches below it along; the link
        up to it bends to reach it; ids no longer on the map are ignored."""
        model = topology.build(demo.large(shape="tree"))
        plain = layout.build(model)
        hub = next(h for h in plain.hubs if h.parent is not None and
                   any(c.devices for c in h.children))
        below = next(c for c in hub.children if c.devices)
        lay = layout.build(model, moved={hub.id: (300, 120), "gone": (5, 5)})
        dx, dy = lay.moved[hub.id]  # (pushed sideways if it landed on another card)
        self.assertEqual(dy, 120)
        moved = {h.id: h for h in lay.hubs}
        for h in (hub, below):
            self.assertEqual((moved[h.id].rect.x - h.rect.x, moved[h.id].rect.y - h.rect.y),
                             (dx, dy))
        device = below.devices[0][0]["id"]  # a device two levels down moves too
        self.assertEqual(lay.rows[device].x - plain.rows[device].x, dx)
        up = next(ln for ln in lay.lines if ln.get("child") == hub.id)
        # Straight down from the parent's rail, which reaches across to it.
        (x0, y0), (x1, y1) = up["points"]
        self.assertEqual(x0, x1)
        self.assertTrue(any(ln["kind"] == "rail" and ln["points"][0][1] == y0 and
                            ln["points"][0][0] <= x0 <= ln["points"][-1][0] for ln in lay.lines))
        # Moved up above the rail instead: reached with a bend.
        high = layout.build(model, moved={hub.id: (300, -400)})
        self.assertEqual(len(next(ln for ln in high.lines if ln.get("child") == hub.id)
                             ["points"]), 4)
        inside = next(ln for ln in lay.lines if ln.get("child") == below.id)
        self.assertEqual(len(inside["points"]), 2)  # within the group: moved, not bent
        self.assertGreaterEqual(lay.bounds.right, max(h.rect.right for h in lay.hubs))

    def test_dragged_switch_kept_clear(self):
        """A switch dropped on another card is pushed sideways until it overlaps none (a move
        saved on an earlier map can land on a card the new layout put there)."""
        model = topology.build(demo.raw())
        plain = layout.build(model)
        a, b = [h for h in plain.hubs if h.parent is not None][:2]
        lay = layout.build(model, moved={a.id: (b.rect.x - a.rect.x + 10,
                                                b.rect.y - a.rect.y + 10)})
        for h in lay.hubs:
            for k in lay.hubs:
                if h is not k:
                    self.assertFalse(h.rect.x < k.rect.right and k.rect.x < h.rect.right and
                                     h.rect.y < k.rect.bottom and k.rect.y < h.rect.bottom,
                                     (h.id, k.id))

    def test_empty(self):
        """An empty map lays out with nothing in it, without errors."""
        model = topology.build(demo.raw())
        model.update({"devices": [], "switches": [], "links": [], "flows": []})
        lay = layout.build(model)
        self.assertEqual(lay.rows, {})
        self.assertEqual(layout.check(lay), [])

    def test_check_finds_problems(self):
        """check() finds two boxes drawn on top of each other."""
        lay = layout.build(topology.build(demo.raw()))
        a, b = lay.hubs[0], lay.hubs[1]
        b.rect = layout.Rect(a.rect.x + 5, a.rect.y + 5, b.rect.w, b.rect.h)
        self.assertTrue(any("overlaps" in p for p in layout.check(lay)))


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class EmptyModelTest(unittest.TestCase):
    """Emptying a table's model never leaves Qt to delete an item Python still has a wrapper
    for (a later object at the same address would come back as that dead item: a map line
    turning into a table cell, now and then)."""

    def test_rows_and_read_headers_go_back_to_python(self):
        """Rows and a header someone has read are handed to Python, not deleted by Qt."""
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        import shiboken6
        from PySide6.QtGui import QStandardItem, QStandardItemModel
        from PySide6.QtWidgets import QApplication
        from dante_mapper.gui.widgets import empty_model
        QApplication.instance() or QApplication([])
        model = QStandardItemModel()
        model.setHorizontalHeaderLabels(["Name", "IP"])
        model.appendRow([QStandardItem("AMP-SUB"), QStandardItem("192.168.10.33")])
        header = model.horizontalHeaderItem(0)  # a wrapper the model keeps alive
        cell = model.item(0, 1)
        self.assertFalse(shiboken6.ownedByPython(header))
        empty_model(model)
        self.assertEqual((model.rowCount(), model.columnCount()), (0, 0))
        self.assertTrue(shiboken6.ownedByPython(header))
        self.assertTrue(shiboken6.ownedByPython(cell))
        self.assertEqual((header.text(), cell.text()), ("Name", "192.168.10.33"))


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class StartFromDefaultsTest(unittest.TestCase):
    """Start with default settings each time: everything saved goes but logins, saved
    workspaces, labels and the like."""

    def test_keeps_logins_and_workspaces_only(self):
        """The look, panels, overlays and scan settings go; logins and workspaces stay."""
        import json
        from PySide6.QtCore import QSettings
        from dante_mapper.gui.window import start_from_defaults
        with tempfile.TemporaryDirectory() as tmp:
            settings = QSettings(os.path.join(tmp, "s.ini"), QSettings.IniFormat)
            values = {"pref_start_default": True, "workspaces": "{}", "labels": "{}",
                      "dark": False, "overlay_ports": True, "show_internet": True,
                      "workspace": "Map Only", "windowState": b"x", "pref_text_size": "large",
                      "options": json.dumps({"interface": "en7", "duration": 9,
                                             "read_community": "secret",
                                             "logins": [{"user": "a"}]})}
            for key, value in values.items():
                settings.setValue(key, value)
            start_from_defaults(settings)
            self.assertEqual(sorted(settings.allKeys()),
                             ["labels", "options", "pref_start_default", "workspaces"])
            self.assertEqual(json.loads(settings.value("options")),
                             {"read_community": "secret", "logins": [{"user": "a"}]})


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class AppWindowTest(unittest.TestCase):
    """The real window, drawn off screen: the demo, then 270 devices on 20 switches."""

    def test_selftest(self):
        """The window draws the demo and a big network off screen, and saves both pictures."""
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QSettings
        from dante_mapper.gui import window
        QSettings.setDefaultFormat(QSettings.IniFormat)
        with tempfile.TemporaryDirectory() as tmp:
            QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, tmp)
            picture = os.path.join(tmp, "app.png")
            self.assertEqual(window.run({"demo": True}, selftest=picture), 0)
            self.assertGreater(os.path.getsize(picture), 10000)
            self.assertTrue(os.path.exists(picture.replace(".png", "-large.png")))


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class CardPromptTest(unittest.TestCase):
    """Each time the app opens, the network card is chosen before anything is scanned."""

    def setUp(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        QApplication.instance() or QApplication([])

    def cards(self):
        from collections import namedtuple
        Card = namedtuple("Card", "name ip wifi")
        return [Card("en0", "192.168.1.20", True), Card("en7", "10.0.0.5", False)]

    def test_dialog_keeps_last_card(self):
        from dante_mapper.gui.carddialog import CardDialog
        dialog = CardDialog(None, self.cards(), "en7")
        self.assertEqual(dialog.card.count(), 4)
        self.assertEqual(dialog.value(), "en7")
        self.assertEqual(CardDialog(None, self.cards(), "10.0.0.5").value(), "en7")
        self.assertEqual(CardDialog(None, [], "en7").value(), "")
        late = CardDialog(None, [], "en7")  # the cards listed after the prompt opened
        late.set_cards(self.cards())
        self.assertEqual(late.value(), "en7")

    def test_enter_scans(self):
        """Enter presses Scan, also while the card menu has the focus."""
        from PySide6.QtCore import QEvent, Qt
        from PySide6.QtGui import QKeyEvent
        from PySide6.QtWidgets import QApplication, QDialog
        from dante_mapper.gui.carddialog import CardDialog
        dialog = CardDialog(None, self.cards(), "en7")
        dialog.show()
        dialog.card.setFocus()
        QApplication.sendEvent(dialog.card, QKeyEvent(QEvent.KeyPress, Qt.Key_Return,
                                                      Qt.NoModifier))
        self.assertEqual((dialog.result(), dialog.value()), (QDialog.Accepted, "en7"))

    def test_no_scan_until_chosen(self):
        from PySide6.QtCore import QSettings
        from dante_mapper.gui import window
        QSettings.setDefaultFormat(QSettings.IniFormat)
        with tempfile.TemporaryDirectory() as tmp:
            QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, tmp)
            win = window.MainWindow({})
            scans, asked = [], []

            class Engine:
                def scan(self, options):
                    scans.append(options)

                def status(self, *args, **kwargs):
                    return {}

                def close(self):
                    pass
            win.engine = Engine()
            win.choose_card = lambda: asked.append(True)
            win.rescan()
            self.assertEqual((scans, asked), ([], [True]))
            self.assertEqual(win.connection()[0], "idle")
            win.card_chosen = True  # (Scan in the prompt)
            win._use_card("en7")
            self.assertEqual(scans[-1]["interface"], "en7")
            win.close()


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class FlowsDoubleClickTest(unittest.TestCase):
    """Flows: double-clicking a device's name opens that device (its Device Settings)."""

    def test_heading_double_click_names_the_device(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from dante_mapper.gui import routing
        QApplication.instance() or QApplication([])
        model = topology.build(demo.raw())
        view = routing.RoutingView()
        view.show_model(model)
        opened = []
        view.deviceDoubleClicked.connect(opened.append)
        view.verticalHeader().sectionDoubleClicked.emit(0)
        view.horizontalHeader().sectionDoubleClicked.emit(0)
        view.verticalHeader().sectionDoubleClicked.emit(10 ** 6)  # (no such row)
        ids = {d["id"] for d in model["devices"]}
        self.assertEqual(len(opened), 2)
        self.assertTrue(set(opened) <= ids)
        self.assertEqual(opened, [view.routing.rows[0][0], view.routing.cols[0][0]])


class PortGroupTest(unittest.TestCase):
    """Devices on one switch port: under a header row ("Port 7 · 2 devices"), indented; a
    closed group shows only its header row."""

    def test_group(self):
        model = topology.build(demo.raw())
        lay = layout.build(model)
        hub = next(h for h in lay.hubs if sum(1 for d, p in h.devices if p) >= 2)
        (one, port), (two, _) = [(d, p) for d, p in hub.devices if p][:2]
        a = next(a for a in two["attachments"] if a["switch"] == hub.id)
        b = next(a for a in one["attachments"] if a["switch"] == hub.id)
        a["if"], a["port"] = b["if"], b.get("port")
        lay = layout.build(model)
        header = [i for i in lay.rows if "#group:" in i]
        self.assertEqual(len(header), 1)
        self.assertTrue({one["id"], two["id"]} <= lay.indented)
        self.assertLess(lay.rows[header[0]].y, lay.rows[one["id"]].y)
        h = next(h for h in lay.hubs if h.id == hub.id)
        name = next(d["name"] for d, p in h.devices if d.get("group_header"))
        self.assertTrue(name.endswith("· 2 devices"), name)
        kinds = next(d["member_kinds"] for d, p in h.devices if d.get("group_header"))
        self.assertEqual(sorted(kinds), sorted([one["kind"], two["kind"]]))  # (#94)
        key = next(d["group_key"] for d, p in h.devices if d.get("group_header"))
        lay = layout.build(dict(model, rows_closed=[key]))
        self.assertNotIn(one["id"], lay.rows)
        self.assertNotIn(two["id"], lay.rows)
        self.assertEqual(len([i for i in lay.rows if "#group:" in i]), 1)

    def test_group_on_unread_switch(self):
        """A switch not read (a gear card): its MAC group gets one header row, and no row
        is left blank."""
        raw = demo.raw()
        raw["switches"] = []
        raw["interfaces"] = [{"name": n, "ip": ip, "netmask": "255.255.255.0",
                              "mac": "a4:83:e7:00:00:16"}
                             for n, ip in (("en16", "10.0.94.10"), ("vlan0", "192.0.2.10"),
                                           ("vlan5", "198.51.100.10"))]
        raw["neighbors"] = {"en16": {"protocol": "LLDP", "name": "SW-A", "port": "0/7",
                                     "address": "10.0.94.100", "addresses": ["10.0.94.100"],
                                     "chassis_mac": "28:94:01:00:00:2e"}}
        raw["switch_errors"] = {"10.0.94.100": "no answer"}
        lay = layout.build(topology.build(raw))
        hub = next(h for h in lay.hubs if h.data["name"] == "SW-A")
        ids = [d["id"] for d, _ in hub.devices]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(sum(1 for d, _ in hub.devices if d.get("group_header")), 1)
        tops = [lay.rows[i].y for i in ids]
        self.assertEqual(len(tops), len(set(tops)))

    def test_gap_after_group(self):
        """An open group's last row, then a small gap, then the next row."""
        model = topology.build(demo.raw())
        lay = layout.build(model)
        hub = next(h for h in lay.hubs if sum(1 for d, p in h.devices if p) >= 3)
        (one, _), (two, _), (three, _) = [(d, p) for d, p in hub.devices if p][:3]
        b = next(a for a in one["attachments"] if a["switch"] == hub.id)
        a = next(a for a in two["attachments"] if a["switch"] == hub.id)
        a["if"], a["port"] = b["if"], b.get("port")
        h = next(h for h in layout.build(model).hubs if h.id == hub.id)
        lay = layout.build(model)
        rows = [d["id"] for d, _ in h.devices]
        after = rows[rows.index(two["id"] if rows.index(two["id"]) > rows.index(one["id"])
                                else one["id"]) + 1]
        self.assertIn(after, h.gap_before)
        before = rows[rows.index(after) - 1]
        self.assertEqual(lay.rows[after].y - lay.rows[before].y,
                         lay.rows[before].h + layout.GROUP_GAP)


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class FlowsDomainTest(unittest.TestCase):
    """Flows: Milan / AVB chosen on a network with none stays chosen (its empty note)."""

    def test_milan_chosen(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from dante_mapper.gui import routing
        QApplication.instance() or QApplication([])
        raw = demo.raw()
        raw["avb"] = {"entities": [], "errors": []}
        model = topology.build(raw)
        for d in model["devices"]:
            d.pop("avb", None)
        view = routing.RoutingView()
        page = routing.RoutingPage(view)
        view.show_model(model)
        page.domain.buttons[1].click()
        self.assertEqual(view.routing.domain, "avb")
        self.assertIs(page.stack.currentWidget(), page.empty)
        self.assertEqual(page.empty.title.text(), "No Milan or AVB devices")


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class SwitchesPageTest(unittest.TestCase):
    """Switches page: a switch found but not read is listed; a switch read over SSH shows its
    configuration with passwords hidden."""

    def setUp(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication, QTableView
        from dante_mapper.gui import switches, theme
        QApplication.instance() or QApplication([])

        def table(model):
            view = QTableView()
            view.setModel(model)
            return view
        self.page = switches.SwitchesPage(table)
        self.colors = theme.colors(True)

    def test_dante_settings(self):
        """A Dante device in Config: its settings under Device, Channels and Network (the
        Device Settings panel), read only unless Beta allows changes."""
        from PySide6.QtWidgets import QPushButton
        from dante_mapper.gui.devicesettings import DeviceSettingsPanel
        model = topology.build(demo.raw_for("comms"))
        for d in model["devices"]:
            d["ips"] = []  # (nothing is read from the network)
        made = []

        def panel(device, editable=False):
            p = DeviceSettingsPanel(None, device, tabs=False)
            p.set_editable(editable, "Read only.")
            made.append(p)
            return p
        self.page.settings_panel = panel
        self.page.show()
        self.page.show_model(model, self.colors)
        amp = next(d for d in model["devices"] if d["name"] == "AMP-FILL")
        self.page.show_switch(amp["id"])
        self.assertEqual(self.page.other_names, ["Device", "Channels", "Network"])
        self.page._other_section(1)
        self.assertIsNotNone(self.page.panel)
        self.assertEqual(self.page.panel.pages.currentIndex(), 1)
        self.assertFalse(any(b.isEnabled() for b in self.page.panel.findChildren(QPushButton)))
        # Another device: the panel is made again for it; a switch: no panel.
        base = next(d for d in model["devices"] if d["name"] == "FS-II-BASE")
        self.page.show_switch(base["id"])
        self.assertIn("Dante Channels", self.page.other_names)
        self.page.show_switch(model["switches"][0]["id"])
        self.assertIsNone(self.page.panel)

    def test_nothing_selected(self):
        """With nothing selected, Config shows its Device list (Select a device) and a note;
        selecting a switch shows it."""
        model = topology.build(demo.raw_for("comms"))
        self.page.show()
        self.page.show_model(model, self.colors)
        self.assertEqual(self.page.picker.currentIndex(), -1)
        self.assertIsNone(self.page.current())
        self.assertTrue(self.page.choose.isVisible())
        self.assertTrue(self.page.picker.isVisible())
        self.page.show_switch(model["switches"][0]["id"])
        self.assertFalse(self.page.choose.isVisible())
        self.assertIsNotNone(self.page.current())

    def test_unread_switch_listed(self):
        raw = demo.raw()
        raw["switches"] = []
        raw["neighbors"] = {"en0": {"protocol": "LLDP", "name": "SW-STAGE", "port": "0/2",
                                    "address": "192.168.10.97",
                                    "addresses": ["192.168.10.97"]}}
        raw["switch_errors"] = {"192.168.10.97": "no answer at 192.168.10.97 (tried "
                                                 "community public)"}
        model = topology.build(raw)
        self.page.show_model(model, self.colors)
        names = [self.page.picker.itemText(i) for i in range(self.page.picker.count())]
        self.assertIn("SW-STAGE  (not read)", names)
        self.page.picker.setCurrentIndex(names.index("SW-STAGE  (not read)"))
        text = self.page.unread_note.text()
        self.assertIn("Found, but not read", text)
        self.assertIn("did not answer SNMP", text)
        self.assertIn("en0 on port 0/2", text)
        self.assertTrue(self.page.unread_note.isVisibleTo(self.page))
        self.assertFalse(self.page.scroll.isVisibleTo(self.page))

    def test_config_section(self):
        model = topology.build(demo.raw())
        sw = model["switches"][0]
        self.assertEqual(sw["running_config"], "")
        sw["running_config"] = topology.hide_passwords(
            'username "admin" password abc123 level 15\nsnmp-server community "x1" ro\n')
        self.assertNotIn("abc123", sw["running_config"])
        self.assertNotIn("x1", sw["running_config"])
        self.page.show_model(model, self.colors)
        self.page.show_switch(sw["id"])
        self.assertIn("password ****", self.page.config_text.text())


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class OwnWindowsTest(unittest.TestCase):
    """Settings, Device Settings and Errors are windows of their own, not inside the main
    window: no parent, Settings does not block the app, and all close with the main window."""

    def test_windows_of_their_own(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QSettings
        from PySide6.QtWidgets import QApplication
        from dante_mapper.gui import window
        app = QApplication.instance() or QApplication([])
        QSettings.setDefaultFormat(QSettings.IniFormat)
        with tempfile.TemporaryDirectory() as tmp:
            QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, tmp)
            win = window.MainWindow({"demo": True})
            model = topology.build(demo.raw())
            win.set_model(model)
            win.edit_settings("Scan")
            settings = win.settings_window
            self.assertIsNone(settings.parent())
            self.assertFalse(settings.isModal())
            win.edit_settings("Beta")
            self.assertIs(win.settings_window, settings)
            self.assertEqual(settings.list.currentItem().text(), "Beta")
            settings.reject()
            self.assertIsNone(win.settings_window)
            amp = next(d for d in model["devices"] if d["name"] == "AMP-SUB")
            win.open_device_settings(amp["id"])
            win.show_errors()
            opened = [w for w in win.side_windows if w.isVisible()]
            self.assertEqual(sorted(w.windowTitle() for w in opened),
                             ["Device Settings: AMP-SUB", "Errors"])
            self.assertTrue(all(w.parent() is None for w in opened))
            win.close()
            app.processEvents()
            import shiboken6  # (Device Settings is deleted when it closes)
            self.assertFalse([w for w in opened if shiboken6.isValid(w) and w.isVisible()])


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class VlanOverlayTest(unittest.TestCase):
    """View → Map Overlays → VLANs: the VLAN and CTL tags on device rows, on and off."""

    def test_vlan_tags_toggle(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QSettings
        from PySide6.QtWidgets import QApplication
        from dante_mapper.gui import window
        QApplication.instance() or QApplication([])
        QSettings.setDefaultFormat(QSettings.IniFormat)
        with tempfile.TemporaryDirectory() as tmp:
            QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, tmp)
            win = window.MainWindow({"demo": True})
            win.set_model(topology.build(demo.raw()))
            row = next(iter(win.view.map.rows.values()))
            row.vlan_tag, row.control = ("101", "#3366CC", "Show Audio"), True

            def texts():
                return [t[0] for t in row.tags()]
            self.assertTrue(win.act_vlans.isChecked())  # (on by default)
            win._apply_overlays()
            self.assertTrue({"101", "CTL"} <= set(texts()))
            win.act_vlans.setChecked(False)
            self.assertFalse({"101", "CTL"} & set(texts()))
            self.assertIn("101", row.full_tip())  # (still on hover)
            win.close()


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class SameDeviceTest(unittest.TestCase):
    """Right-click → Same Device As…: two devices shown as one, kept across scans (by MAC);
    Separate Devices undoes it."""

    def test_same_device_as(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from unittest import mock
        from PySide6.QtCore import QSettings
        from PySide6.QtWidgets import QApplication, QInputDialog
        from dante_mapper.gui import window
        QApplication.instance() or QApplication([])
        QSettings.setDefaultFormat(QSettings.IniFormat)
        with tempfile.TemporaryDirectory() as tmp:
            QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, tmp)
            win = window.MainWindow({"demo": "comms"})
            win.set_model(topology.build(demo.raw_for("comms")))
            base = next(d for d in win.model["devices"] if d["name"] == "FS-II-BASE")
            arcadia = next(d for d in win.model["devices"] if d["name"] == "ARCADIA")
            menu = win._device_menu(base["id"], None, show=False)
            self.assertIn("Same Device As…", [a.text() for a in menu.actions()])
            choice = "ARCADIA  (%s)" % ", ".join(arcadia["ips"])
            with mock.patch.object(QInputDialog, "getItem", return_value=(choice, True)):
                win.same_device_as(base["id"])
            names = [d["name"] for d in win.model["devices"]]
            self.assertNotIn("ARCADIA", names)
            one = win._device(base["id"])
            self.assertEqual(one["joined"]["name"], "ARCADIA")
            self.assertIn("Same Device As", win._device_html(one))
            win.set_model(topology.build(demo.raw_for("comms")))  # (a rescan: still one)
            self.assertNotIn("ARCADIA", [d["name"] for d in win.model["devices"]])
            menu = win._device_menu(base["id"], None, show=False)
            self.assertIn("Separate Devices", [a.text() for a in menu.actions()])
            win.separate_devices(base["id"])
            self.assertIn("ARCADIA", [d["name"] for d in win.model["devices"]])
            win.close()


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class FinishEditingTest(unittest.TestCase):
    """Typing still in a table cell (Save or OK clicked without leaving it: on a Mac a button
    takes no focus) is kept; a Profile Manager login with no device is reported, not dropped."""

    def test_open_cell(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import (QApplication, QLineEdit, QTableWidget,
                                       QTableWidgetItem, QVBoxLayout, QWidget)
        from dante_mapper.gui.widgets import finish_editing
        app = QApplication.instance() or QApplication([])
        window = QWidget()
        table = QTableWidget(1, 2)
        QVBoxLayout(window).addWidget(table)
        table.setItem(0, 0, QTableWidgetItem(""))
        window.show()
        window.activateWindow()
        table.setCurrentCell(0, 0)
        table.editItem(table.item(0, 0))
        for _ in range(5):
            app.processEvents()
        editors = [e for e in table.findChildren(QLineEdit) if e.isVisible()]
        if not editors:
            self.skipTest("no cell editor on this platform")
        editors[0].setText("STATION-1")
        finish_editing(window)
        self.assertEqual(table.item(0, 0).text(), "STATION-1")
        window.close()

    def test_login_without_device(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from unittest import mock
        from PySide6.QtWidgets import QApplication, QMessageBox
        from dante_mapper.gui import profilemanager
        QApplication.instance() or QApplication([])
        manager = profilemanager.ManagerWindow()
        manager._add_login({"device": "", "kind": "ccm", "user": "admin", "password": "x"})
        with mock.patch.object(QMessageBox, "warning") as warned:
            self.assertIsNone(manager._ready())
        self.assertIn("login 1 has a user or password but no device", warned.call_args[0][2])
        manager.close()


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class ProfileManagerUseTest(unittest.TestCase):
    """A CCM login added in the Profile Manager: Use in This App makes it the profile in use,
    shown in Show Contents by its kind's name, its password hidden."""

    def test_use_in_this_app(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QSettings
        from PySide6.QtWidgets import QApplication
        from dante_mapper.gui import profileview, window
        QApplication.instance() or QApplication([])
        QSettings.setDefaultFormat(QSettings.IniFormat)
        with tempfile.TemporaryDirectory() as tmp:
            QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, tmp)
            win = window.MainWindow({"demo": True})
            win.open_profile_manager()
            manager = win.profile_manager
            manager._add_login({"device": "STATION-1", "kind": "ccm", "user": "admin",
                                "password": "secret"})
            manager.use_here()
            self.assertEqual([(x["device"], x["kind"]) for x in win.company["logins"]],
                             [("STATION-1", "ccm")])
            tabs = dict((t[0], t[2]) for t in profileview.tabs_for(win.company_data))
            self.assertEqual(tabs["Logins"], [{"Device": "STATION-1", "Kind": "Clear-Com CCM",
                                               "User": "admin",
                                               "Password": profileview.HIDDEN}])
            manager.close()
            win.close()


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class ConfigPickTest(unittest.TestCase):
    """A device chosen in Config's pop-up menu stays chosen through a live update (it was put
    back to the device selected on the map); a port picked in the list is kept, shown on the
    front panel, and the page does not move."""

    def test_pick_and_update(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QSettings
        from PySide6.QtWidgets import QApplication
        from dante_mapper.gui import switches, window
        app = QApplication.instance() or QApplication([])
        QSettings.setDefaultFormat(QSettings.IniFormat)
        with tempfile.TemporaryDirectory() as tmp:
            QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, tmp)
            raw = demo.raw_for("comms")
            win = window.MainWindow({"demo": "comms"})
            win.resize(1400, 800)
            win.show()
            win.set_model(topology.build(raw))

            def settle():
                for _ in range(15):
                    app.processEvents()
            base = next(d["id"] for d in win.model["devices"] if d["name"] == "FS-II-BASE")
            win.select("device", base)
            page = win.switches_page
            win.tabs.setCurrentWidget(page)
            settle()
            # A device clicked in the side bar while on Config: its page there, still Config.
            other = next(d["id"] for d, _ in switches.config_devices(win.model)
                         if d["id"] != base)
            win._sidebar_device(other)
            settle()
            self.assertIs(win.tabs.currentWidget(), page)
            self.assertEqual(page.picker.currentData(), other)
            sw = win.model["switches"][0]["id"]
            page.picker.setCurrentIndex(page.picker.findData(sw))
            page.picker.activated.emit(page.picker.currentIndex())
            settle()
            table = page.ports_table
            table.clicked.emit(table.model().index(3, 2))
            port = str(table.model().index(3, 0).data(switches.PORT_ROLE))
            self.assertEqual(str(page.faceplate.selected), port)
            bar = page.scroll.verticalScrollBar()
            bar.setValue(bar.maximum() // 2)
            where = bar.value()
            raw["switches"][0]["ports"][1]["in_errors"] = 99999  # (an update that changes it)
            win.set_model(topology.build(raw))
            settle()
            self.assertEqual(page.picker.currentData(), sw)
            self.assertEqual([i.row() for i in table.selectionModel().selectedRows()], [3])
            self.assertEqual(bar.value(), where)
            win.close()


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class PortErrorsTest(unittest.TestCase):
    """A port's details and errors: double-click it in the Ports table, in Statistics, on the
    front panel, or its problem in the sidebar: the Port Details window, with each error
    counter and what it usually means."""

    @staticmethod
    def window_text(page):
        from PySide6.QtWidgets import QLabel
        window = getattr(page, "port_window", None)
        if window is None:
            return ""
        return "\n".join(w.text() for w in window.findChildren(QLabel))

    def test_port_errors(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QPointF, QSettings, Qt
        from PySide6.QtWidgets import QApplication
        from dante_mapper.gui import sidebar, window
        app = QApplication.instance() or QApplication([])
        QSettings.setDefaultFormat(QSettings.IniFormat)
        with tempfile.TemporaryDirectory() as tmp:
            QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, tmp)
            raw = demo.raw()
            stage = next(s for s in raw["switches"] if s["name"] == "SW-STAGE")
            stage["ports"][6].setdefault("stats", {})["fcs_errors"] = 1300
            win = window.MainWindow({"demo": True})
            win.show()
            win.set_model(topology.build(raw))
            item = next(
                win.sidebar.sections["problems"].child(i)
                for i in range(win.sidebar.sections["problems"].childCount())
                if "Port 6: input errors" in win.sidebar.sections["problems"].child(i).text(0))
            win.sidebar._double_clicked(item)
            for _ in range(10):
                app.processEvents()
            page = win.switches_page
            self.assertIs(win.tabs.currentWidget(), page)
            text = self.window_text(page)
            self.assertIn("FCS (CRC) Errors", text)
            self.assertIn("1,300", text)
            self.assertIn("faulty cable", text)
            self.assertIn("Port 6", page.port_window.windowTitle())

            def row_of(table, port):
                return next(r for r in range(table.model().rowCount())
                            if str(table.model().index(r, 0).data(sidebar.Qt.UserRole + 2))
                            == port)
            for table in (page.stats_table, page.ports_table):
                page.port_window.close()
                page.port_window = None
                handler = page._stats_double_clicked if table is page.stats_table else \
                    page._port_double_clicked
                handler(table.model().index(row_of(table, "6"), 1))
                self.assertIn("Input Errors", self.window_text(page))
            # The front panel: a double-click on a port.
            page.port_window.close()
            page.port_window = None
            entry = next(e for e in page.faceplate.ports if e[0] == "6")
            spot = QPointF(entry[3].center()) * page.faceplate.scale()
            seen = []
            page.faceplate.portActivated.connect(seen.append)
            from PySide6.QtGui import QMouseEvent
            from PySide6.QtCore import QEvent
            page.faceplate.mouseDoubleClickEvent(QMouseEvent(
                QEvent.MouseButtonDblClick, spot, spot, Qt.LeftButton, Qt.LeftButton,
                Qt.NoModifier))
            self.assertEqual(seen, ["6"])
            self.assertIn("Input Errors", self.window_text(page))
            win.close()


class PortDetailsTest(unittest.TestCase):
    """The Port Details window's content (no window needed)."""

    def test_sections(self):
        from dante_mapper.gui import portdetails
        sw = {"name": "SW-1", "vlans": {"10": {"name": "Dante"}}, "ports": {}}
        port = {"name": "Port 3", "up": True, "speed": 100, "duplex": "half",
                "mode": "trunk", "untagged": [10], "pvid": 10, "tagged": [20, 30],
                "poe": {"enabled": True, "status": "delivering power", "power_w": 6.5},
                "qos_trust": "DSCP", "in_errors": 12,
                "stats": {"in_ucast": 1000, "out_ucast": 2000, "fcs_errors": 0}}
        counters = (("in_errors", "port", "Input Errors", "Any error."),
                    ("fcs_errors", "stats", "FCS (CRC) Errors", "A bad cable."),
                    ("late_collisions", "stats", "Late Collisions", "Duplex."))
        got = dict(portdetails.sections(sw, "3", port, [("AMP-1", "dev-amp-1")], counters))
        self.assertIn(("Speed", "100 Mb/s half duplex", "warn"), got["Link"])
        self.assertIn(("Native VLAN", "10  Dante", None), got["VLANs"])
        self.assertIn(("Tagged VLANs", "20\n30", None), got["VLANs"])
        self.assertIn(("PoE Power", "6.5 W", None), got["PoE and QoS"])
        self.assertEqual(got["Connected To"], [("", "AMP-1", None)])
        self.assertIn(("Unicast", "1,000 / 2,000", None), got["Traffic (In / Out)"])
        # Errors: each counter the switch reports, red when not zero; one it does not
        # report is left out.
        self.assertEqual(got["Errors"], [("Input Errors", "12", "bad", "Any error."),
                                         ("FCS (CRC) Errors", "0", None, "A bad cable.")])


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class OpenFromMapTest(unittest.TestCase):
    """Double-click a device on the map: its page in Config; a switch's title bar: the
    switch's. A device's issues are listed at the bottom of its Details."""

    def test_double_click(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QSettings
        from PySide6.QtWidgets import QApplication
        from dante_mapper.gui import window
        app = QApplication.instance() or QApplication([])
        QSettings.setDefaultFormat(QSettings.IniFormat)
        with tempfile.TemporaryDirectory() as tmp:
            QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, tmp)
            win = window.MainWindow({"demo": True})
            win.show()
            win.set_model(topology.build(demo.raw()))
            app.processEvents()
            fill = next(d for d in win.model["devices"] if d["name"] == "AMP-FILL")
            win.view.deviceOpened.emit(fill["id"])
            app.processEvents()
            self.assertIs(win.tabs.currentWidget(), win.switches_page)
            self.assertEqual(win.switches_page.picker.currentData(), fill["id"])
            sw = win.model["switches"][0]
            win.view.hubOpened.emit(sw["id"])
            app.processEvents()
            self.assertEqual(win.switches_page.picker.currentData(), sw["id"])
            # Issues: at the bottom of Details, in their colors, without the name in front.
            mine = [i for i in win.model["issues"] if i.get("device") == fill["id"]]
            self.assertTrue(mine)
            html = win._device_html(fill)
            self.assertIn("<h4>Issues</h4>", html)
            if fill.get("via"):  # (the card it is reached through)
                self.assertIn("Reached From", html)
            self.assertGreater(html.index("<h4>Issues</h4>"), html.index("Rename"))
            # File → Save As: the choice (map or routing), then where; a map is saved as a
            # design (opened again, Go Online compares it with the network).
            from unittest import mock
            from PySide6.QtWidgets import QDialog, QFileDialog
            from dante_mapper.gui import offlinedialogs
            path = os.path.join(tmp, "show.nmmap")
            with mock.patch.object(offlinedialogs.SaveAsDialog, "exec",
                                   return_value=QDialog.Accepted), \
                    mock.patch.object(QFileDialog, "getSaveFileName",
                                      return_value=(path, "")) as asked:
                win.act_save_as.trigger()
            self.assertTrue(asked.called)
            with open(path) as f:
                self.assertTrue(json.load(f).get("offline"))
            self.assertEqual(win.act_save_as.text(), "Save As…")
            win.close()


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class PanelsKeepWidthTest(unittest.TestCase):
    """A device with many sections in Config does not make the pages wider: the sidebar and
    the Details panel keep their widths (they were squeezed on every page)."""

    def test_config_row(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QSettings, Qt
        from PySide6.QtWidgets import QApplication
        from dante_mapper.gui import window
        app = QApplication.instance() or QApplication([])
        QSettings.setDefaultFormat(QSettings.IniFormat)
        with tempfile.TemporaryDirectory() as tmp:
            QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, tmp)
            win = window.MainWindow({"demo": "comms"})
            win.resize(1200, 800)
            win.show()
            win.set_model(topology.build(demo.raw_for("comms")))

            def settle():
                for _ in range(10):
                    app.processEvents()
            settle()
            before = win.status_dock.width(), win.details_dock.width()
            base = next(d for d in win.model["devices"] if d["name"] == "FS-II-BASE")
            win.switches_page.show_switch(base["id"])
            win.tabs.setCurrentWidget(win.switches_page)
            settle()
            win.tabs.setCurrentIndex(0)
            settle()
            self.assertEqual((win.status_dock.width(), win.details_dock.width()), before)
            # Workspace → Reset to Default: the panels at their first widths again.
            win.resizeDocks([win.status_dock, win.details_dock], [120, 180], Qt.Horizontal)
            settle()
            win.use_workspace("Default")
            settle()
            self.assertEqual((win.status_dock.width(), win.details_dock.width()),
                             window.DOCK_WIDTHS)
            win.close()


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class FlashKeepsVlanColorTest(unittest.TestCase):
    """A Devices row that flashes (an error) or whose light flashes (a warning) keeps its VLAN
    Label cell's color."""

    def test_vlan_color(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QSettings
        from PySide6.QtGui import QStandardItem
        from PySide6.QtWidgets import QApplication
        from dante_mapper.gui import theme, window
        from dante_mapper.gui.switches import paint_vlan
        QApplication.instance() or QApplication([])
        QSettings.setDefaultFormat(QSettings.IniFormat)
        with tempfile.TemporaryDirectory() as tmp:
            QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, tmp)
            win = window.MainWindow({"demo": True})
            win.blinking_rows, rows = [], []
            for severity in ("error", "warning"):
                row = [QStandardItem(x) for x in ("NAME", "1 problem", "Dante")]
                paint_vlan(row[2], "#2563eb")
                rows.append(row)
                win.blinking_rows.append((row, theme.STATUS[severity]))
            for on in (True, False, True):
                win._blink_rows(on)
                for row in rows:
                    self.assertEqual(row[2].background().color().name(), "#2563eb")
            self.assertGreater(rows[0][0].background().color().alpha(), 0)  # (error: flashes)
            win.close()


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class EditCopyTest(unittest.TestCase):
    """Edit → Copy (⌘C; on a Mac the menu acts before the widget): the text selected in the
    widget with focus, not the selected device."""

    def test_copy(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from unittest import mock
        from PySide6.QtCore import QSettings, Qt
        from PySide6.QtWidgets import QApplication, QLabel, QSpinBox
        from dante_mapper.gui import window
        app = QApplication.instance() or QApplication([])
        QSettings.setDefaultFormat(QSettings.IniFormat)
        with tempfile.TemporaryDirectory() as tmp:
            QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, tmp)
            win = window.MainWindow({"demo": True})
            win.set_model(topology.build(demo.raw()))
            win.select("device", win.model["devices"][0]["id"])
            label = QLabel("Not read: /api/1/devices/1/liveStatus: refused")
            label.setTextInteractionFlags(Qt.TextSelectableByMouse)
            label.setSelection(0, 8)
            with mock.patch.object(QApplication, "focusWidget", return_value=label):
                win._edit("copy")
            self.assertEqual(app.clipboard().text(), "Not read")
            box = QSpinBox()
            box.setRange(1, 65535)
            box.setValue(8000)
            box.lineEdit().selectAll()
            with mock.patch.object(QApplication, "focusWidget", return_value=box):
                win._edit("copy")
            self.assertEqual(app.clipboard().text(), "8000")
            win.close()


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class PickedDevicesTest(unittest.TestCase):
    """Command- or Shift-click on the map selects several devices; their menu adds them to a
    group, or shows them as one device (Same Device)."""

    def test_picked(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QPoint, QSettings
        from PySide6.QtWidgets import QApplication
        from dante_mapper.gui import window
        QApplication.instance() or QApplication([])
        QSettings.setDefaultFormat(QSettings.IniFormat)
        with tempfile.TemporaryDirectory() as tmp:
            QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, tmp)
            win = window.MainWindow({"demo": True})
            win.set_model(topology.build(demo.raw()))
            one, two, three = [d for d in win.model["devices"]
                               if d.get("macs") and d["id"] in win.view.map.rows][:3]
            win.select("device", one["id"])
            win.add_to_selection(two["id"])
            win.add_to_selection(three["id"])
            self.assertEqual(win.picked, [one["id"], two["id"], three["id"]])
            self.assertEqual(win.view.map.rows[one["id"]].state, "selected")
            self.assertEqual(win.view.map.rows[three["id"]].state, "selected")
            win.add_to_selection(three["id"])  # (again: taken out)
            self.assertEqual(win.picked, [one["id"], two["id"]])
            menu = win._device_menu(one["id"], QPoint(), show=False)
            texts = [a.text() for a in menu.actions()]
            self.assertIn("Same Device", texts)
            self.assertIn("Add to Group", texts)
            win.same_device([one["id"], two["id"]])
            self.assertEqual(len(win.same_devices()), 1)
            self.assertFalse(any(d["id"] == two["id"] for d in win.model["devices"]) and
                             any(d["id"] == one["id"] for d in win.model["devices"]))
            win.select("device", one["id"])  # a plain click: one device again
            self.assertEqual(win.picked, [])
            # Shift-click: the range from the last device clicked, in map order.
            order = list(win.view.map.rows)
            win.select("device", order[1])
            win.select_range(order[4])
            self.assertEqual(win.picked, order[1:5])
            win.select_range(order[2])  # (the end moves; the start stays)
            self.assertEqual(win.picked, order[1:3])
            win.select_range(order[0])  # (before the start)
            self.assertEqual(sorted(win.picked), sorted(order[0:2]))
            win.close()


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class AddLoginTest(unittest.TestCase):
    """Settings → Device Logins → Add Login lists the Clear-Com stations, and a login for one
    is a Clear-Com CCM login."""

    def test_ccm_stations(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from unittest import mock
        from PySide6.QtCore import QSettings
        from PySide6.QtWidgets import QApplication, QInputDialog
        from dante_mapper.gui import window
        QApplication.instance() or QApplication([])
        QSettings.setDefaultFormat(QSettings.IniFormat)
        with tempfile.TemporaryDirectory() as tmp:
            QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, tmp)
            win = window.MainWindow({"demo": "comms"})
            win.set_model(topology.build(demo.raw_for("comms")))
            dialog = window.SettingsDialog(dict(win.options, **win.prefs_now()), win,
                                           "Device Logins")
            kinds = dialog._login_kinds()
            self.assertEqual((kinds["ARCADIA"], kinds["FS-II-BASE"]), ("ccm", "ccm"))
            self.assertEqual(kinds["ECLIPSE-HX"], "standard")  # (FreeSpeak on Eclipse: no CCM)
            switch = win.model["switches"][0]["name"]
            self.assertEqual(kinds[switch], "snmp")
            # Every device with an address is listed: amplifiers, stations, switches first.
            others = [d["name"] for d in win.model["devices"] if d.get("ips")]
            self.assertTrue(set(others) <= set(kinds))
            names = list(kinds)
            self.assertLess(names.index("ARCADIA"), names.index(switch))
            with mock.patch.object(QInputDialog, "getItem", return_value=("ARCADIA", True)):
                dialog._add_login()
            self.assertEqual(dialog.login_rows()[-1]["kind"], "ccm")
            dialog.close()
            win.close()


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class ErrorsWindowScrollTest(unittest.TestCase):
    """The Errors window keeps its scroll position when a scan updates it."""

    def test_scroll_kept(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from dante_mapper.gui.errorswindow import ErrorsWindow
        app = QApplication.instance() or QApplication([])
        model = topology.build(demo.raw())
        model["issues"] = model["issues"] * 8  # (enough to scroll)
        win = ErrorsWindow()
        win.resize(500, 200)
        win.show()
        win.show_model(model)
        app.processEvents()
        self.assertEqual(win.count(), len(model["issues"]))
        self.assertTrue(win.lines[0].startswith("Error"))  # (worst first)
        bar = win.list.verticalScrollBar()
        self.assertGreater(bar.maximum(), 0)
        bar.setValue(bar.maximum() // 2)
        where = bar.value()
        first = win.list.item(0, 2)
        win.show_model(model)  # the same issues: nothing changes
        self.assertEqual(bar.value(), where)
        self.assertIs(win.list.item(0, 2), first)
        more = dict(model, issues=model["issues"] + [
            {"severity": "info", "text": "One more problem"}])
        win.show_model(more)  # one more issue: one row added at its place, the rest stay
        app.processEvents()
        self.assertEqual(bar.value(), where)
        self.assertIs(win.list.item(0, 2), first)
        self.assertEqual(win.count(), len(more["issues"]))
        self.assertIn("One more problem", win.text())
        win.show_model(model)  # solved: its row goes
        self.assertNotIn("One more problem", win.text())
        self.assertEqual(win.count(), len(model["issues"]))
        win.close()


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class MenuRolesTest(unittest.TestCase):
    """On a Mac, Qt moves an item named "Config…" or "Settings…" to the application menu as
    Preferences: only Settings is Preferences, and no item is left to Qt's guess."""

    def test_roles(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QSettings
        from PySide6.QtGui import QAction
        from PySide6.QtWidgets import QApplication, QMenu
        from dante_mapper.gui import window
        QApplication.instance() or QApplication([])
        QSettings.setDefaultFormat(QSettings.IniFormat)
        with tempfile.TemporaryDirectory() as tmp:
            QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, tmp)
            win = window.MainWindow({"demo": True})
            bar = getattr(win, "shared_menu_bar", None) or win.menuBar()
            roles = {"(menu) " + a.text(): a.menuRole() for a in bar.actions()}
            for menu in bar.findChildren(QMenu):
                menu.aboutToShow.emit()  # (items added as a menu opens)
                for action in menu.actions():
                    if action.text():
                        roles[action.text().replace("&", "")] = action.menuRole()
            self.assertEqual(roles["Config"], QAction.NoRole)  # (the page, in the View menu)
            self.assertEqual(roles["Settings…"], QAction.PreferencesRole)
            self.assertNotIn(QAction.TextHeuristicRole, roles.values())
            preferences = [t for t, r in roles.items() if r == QAction.PreferencesRole]
            self.assertEqual(preferences, ["Settings…"])
            win.close()


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class RefillWidthsTest(unittest.TestCase):
    """A table refilled with the same headings keeps its column widths at once (they do not
    flash to the default width until the next fit), the user's own widths included."""

    def test_devices_refill(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QSettings
        from PySide6.QtWidgets import QApplication
        from dante_mapper.gui import window
        app = QApplication.instance() or QApplication([])
        QSettings.setDefaultFormat(QSettings.IniFormat)
        with tempfile.TemporaryDirectory() as tmp:
            QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, tmp)
            win = window.MainWindow({"demo": True})
            win.resize(2600, 800)  # (wide: the columns get their contents' widths)
            win.show()
            win.set_model(topology.build(demo.raw()))
            win.tabs.setCurrentIndex(window.PAGES.index("Devices"))

            def settle():
                for _ in range(10):
                    app.processEvents()
            settle()
            header = win.devices_table.horizontalHeader()

            def widths():
                return [header.sectionSize(c) for c in range(header.count())]
            before = widths()
            win._fill_devices()
            self.assertEqual(widths(), before)  # (at once: no event processed between)
            # New contents (a live update): the columns stay where they are.
            win.model["devices"][0]["ips"] = ["fe80::1234:5678:9abc:def0"]  # (a wider IP)
            win._fill_devices()
            settle()
            self.assertEqual(widths(), before)
            # Fit Columns to Window: fitted to the contents now shown.
            win.devices_table.fitter.reset()
            self.assertNotEqual(widths(), before)
            # Another width: fitted again.
            fitted = widths()
            win.resize(1400, 800)
            settle()
            self.assertNotEqual(widths(), fitted)
            # Widths the user chose are kept.
            fitter = win.devices_table.fitter
            fitter.user_sized = True
            header.resizeSection(0, 250)
            fitter._remember()
            win._fill_devices()
            self.assertEqual(header.sectionSize(0), 250)
            win.close()


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class IntercomRolesTest(unittest.TestCase):
    """Details for an intercom device: who has each role and its keys; the link opens the
    Roles section in Config, drawn as a list of roles and the selected one's keys."""

    def test_roles_in_details(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QSettings
        from PySide6.QtWidgets import QApplication
        from dante_mapper.gui import window
        QApplication.instance() or QApplication([])
        QSettings.setDefaultFormat(QSettings.IniFormat)
        with tempfile.TemporaryDirectory() as tmp:
            QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, tmp)
            win = window.MainWindow({"demo": "comms"})
            win.set_model(topology.build(demo.raw_for("comms")))
            arcadia = next(d for d in win.model["devices"] if d["name"] == "ARCADIA")
            html = win._device_html(arcadia)
            self.assertIn("<b>FOH Engineer</b>", html)
            self.assertIn("HRM-FOH", html)
            self.assertIn("Key 1: Production<br>Key 2: Video", html)
            self.assertIn("Not assigned", html)  # (the Spare role)
            odin = next(d for d in win.model["devices"] if d["name"] == "OMNEO-ODIN")
            self.assertIn("<h4>Role</h4>Main station", win._device_html(odin))
            win.show()
            self.assertNotIn("Role Settings", win._device_html(arcadia))
            win._link_clicked("config:Roles:%s" % arcadia["id"])
            QApplication.processEvents()
            page = win.switches_page
            self.assertIs(win.tabs.currentWidget(), page)
            self.assertEqual((page.picker.currentData(), page.other_section),
                             (arcadia["id"], "Roles"))
            # Roles: the list of roles and the selected one's keys, not a table.
            self.assertFalse(page.device_table.isVisible())
            self.assertIsNotNone(page.view)
            self.assertTrue(page.view.current())  # (the first role, selected)

            def choose(name):
                item = next(page.view.tree.topLevelItem(i)
                            for i in range(page.view.tree.topLevelItemCount())
                            if page.view.tree.topLevelItem(i).text(0) == name)
                page.view.tree.setCurrentItem(item)
            from dante_mapper.gui import ccmview
            choose("FOH Engineer")
            grid = next(g for g in page.view.findChildren(ccmview.KeyGrid)
                        if g.isVisibleTo(page.view))
            self.assertEqual(grid.group.button(0).text(), "Production")
            # The role chosen is kept when the page is filled again.
            choose("Video Director")
            page._other_section(page.other_names.index("Roles"))
            self.assertEqual(page.view.current(), "Video Director")
            win.close()


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class TapeDialogTest(unittest.TestCase):
    """Set Cable Tape: both colors and the label in one window."""

    def test_two_colors(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from dante_mapper.gui.tapedialog import TapeDialog
        QApplication.instance() or QApplication([])
        dialog = TapeDialog("AMP-1", ["brown", "red"], "")
        self.assertEqual(dialog.tape(), ["brown", "red"])
        self.assertEqual(dialog.fanout_label(), "BRN/RED")
        dialog.second.setCurrentIndex(0)  # (none)
        self.assertEqual(dialog.tape(), ["brown"])
        dialog.label.setText("BRN 1&2")
        self.assertEqual(dialog.fanout_label(), "BRN 1&2")
        self.assertEqual(TapeDialog("X").tape(), [])

    def test_four_colors(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from dante_mapper.gui.tapedialog import TapeDialog
        QApplication.instance() or QApplication([])
        dialog = TapeDialog("AMP-1", ["brown", "gray", "red", "blue"], "")
        self.assertEqual(len(dialog.combos), 4)
        self.assertEqual(dialog.tape(), ["brown", "gray", "red", "blue"])
        self.assertEqual(dialog.fanout_label(), "BRN/GRY/RED/BLU")
        dialog.combos[1].setCurrentIndex(0)  # (a gap: the colors after it close up)
        self.assertEqual(dialog.tape(), ["brown", "red", "blue"])


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class HideUnresolvedTest(unittest.TestCase):
    """Hide Unresolved Devices: off by default; on, the map and Devices leave them out."""

    def test_toggle(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QSettings
        from PySide6.QtWidgets import QApplication
        from dante_mapper.gui import window
        QApplication.instance() or QApplication([])
        QSettings.setDefaultFormat(QSettings.IniFormat)
        with tempfile.TemporaryDirectory() as tmp:
            QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, tmp)
            win = window.MainWindow({"demo": True})
            model = topology.build(demo.raw())
            win.set_model(model)
            hidden = {d["id"] for d in model["devices"] if topology.unresolved(d)}
            self.assertTrue(hidden)
            self.assertFalse(win.act_unresolved.isChecked())
            self.assertTrue(hidden <= set(win.view.map.rows))
            win.act_unresolved.setChecked(True)
            self.assertFalse(hidden & set(win.view.map.rows))
            self.assertTrue(all(win.audio_only(d) for d in model["devices"]
                                if d["id"] in hidden))
            win.close()


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class ViewMenuTest(unittest.TestCase):
    """The View pop-up menu: Network View, PA View and Comms View."""

    def test_views(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QSettings
        from PySide6.QtWidgets import QApplication
        from dante_mapper.gui import window
        QApplication.instance() or QApplication([])
        QSettings.setDefaultFormat(QSettings.IniFormat)
        with tempfile.TemporaryDirectory() as tmp:
            QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, tmp)
            win = window.MainWindow({"demo": True})
            model = topology.build(demo.raw())
            amp = next(d for d in model["devices"] if d["name"] == "AMP-FILL")
            amp.update(name="FS-II BASE", manufacturer="Clear-Com")
            win.set_model(model)
            self.assertEqual([win.view_box.itemText(i) for i in range(win.view_box.count())],
                             ["Network View", "Audio View", "PA View", "Comms View"])
            everything = len(win.view.map.rows)
            win.set_view("audio_devices")  # (Audio View: Network View, audio devices only)
            self.assertTrue(win.act_audio.isChecked())
            self.assertEqual(win.view_box.currentText(), "Audio View")
            self.assertLess(len(win.view.map.rows), everything)
            win.set_view("audio")
            self.assertFalse(win.act_audio.isChecked())
            self.assertEqual(len(win.view.map.rows), everything)
            win.set_view("comms")
            # (the demo's own intercoms too: FS-II-BASE and OMNEO-ODIN)
            self.assertEqual(sorted(win.view.map.rows),
                             [amp["id"], "dev-fs-ii-base", "dev-omneo-odin", "self"])
            self.assertFalse(win.act_pa.isChecked())
            win.act_pa.trigger()  # (Ctrl+Shift+P: PA View, then back to Network View)
            self.assertEqual((win.view_mode, win.view_box.currentText()), ("pa", "PA View"))
            win.act_pa.trigger()
            self.assertEqual(win.view_mode, "audio")
            self.assertEqual(len(win.view.map.rows), everything)
            win.use_workspace("PA System")
            self.assertEqual(win.view_mode, "pa")
            win.close()


class PaSystemLayoutTest(unittest.TestCase):
    """PA View: FOH on top, stage right left and stage left right, the cross-stage
    rack beside the one feeding it, and devices listed again under their secondary switch."""

    def test_distribution_switch_takes_its_racks_side(self):
        """A switch with no amps on it, feeding the SR racks, is on the SR side (left), not
        at the right end with other network equipment."""
        from types import SimpleNamespace
        from dante_mapper import layout as L

        def hub(name, place=None, children=()):
            return SimpleNamespace(data={"name": name}, place=place, children=list(children),
                                   left=[], right=[])
        sl_rack = hub("SW-1", {"side": "SL", "zone": None})
        sr_rack = hub("SW-2", {"side": "SR", "zone": None})
        feed = hub("SW-3", None, [sr_rack])
        access = hub("SW-4")
        ordered = [h.data["name"] for h in L._pa_sorted([sl_rack, access, feed])]
        self.assertEqual(ordered, ["SW-3", "SW-1", "SW-4"])

    def test_access_point_next_to_its_uplink(self):
        """An access point under an SL switch is on the SL side nearest the center (first);
        under an SR switch, on the SR side nearest the center (last)."""
        from types import SimpleNamespace
        from dante_mapper import layout as L

        def hub(name, place=None, parent=None):
            return SimpleNamespace(data={"name": name}, place=place, children=[], left=[],
                                   right=[], parent=parent)
        for side, expected in (("SL", ["AP", "SW-A", "SW-B"]), ("SR", ["SW-B", "SW-A", "AP"])):
            feed = hub("FEED", {"side": side, "zone": None})
            racks = [hub("SW-A", {"side": side, "zone": "A"}, feed),
                     hub("SW-B", {"side": side, "zone": "B"}, feed), hub("AP", None, feed)]
            self.assertEqual([h.data["name"] for h in L._pa_sorted(racks)], expected, side)

    def test_end_stage(self):
        """FOH-DRIVE at the top; SR-AMP left of SL-AMP, level with it, fed from SL-AMP as every
        switch is fed; the delay rack below; nothing overlapping."""
        from dante_mapper import demo, layout as L, topology
        model = topology.network_model(topology.build(demo.raw_for("pa")), "primary")
        lay = L.build(model, pa=True)
        at = {h.data["name"]: h.rect for h in lay.hubs}
        self.assertLess(at["FOH-DRIVE-PRI"].y, at["SL-AMP-PRI"].y)
        self.assertEqual(at["SR-AMP-PRI"].y, at["SL-AMP-PRI"].y)
        self.assertLess(at["SR-AMP-PRI"].right, at["SL-AMP-PRI"].x)
        self.assertGreater(at["DELAY-RACK-PRI"].y, at["SL-AMP-PRI"].bottom)
        across = [line for line in lay.lines if line.get("in_line")]
        self.assertEqual(len(across), 1)
        # Straight across between the headers: from the side of SL-AMP's header to the side
        # of SR-AMP's (a line along a rail ran over the rail of the switch that feeds both).
        start, end = across[0]["points"][0], across[0]["points"][-1]
        self.assertEqual(start, (at["SL-AMP-PRI"].x, at["SL-AMP-PRI"].y + L.HEAD_H / 2))
        self.assertEqual(end, (at["SR-AMP-PRI"].right, at["SR-AMP-PRI"].y + L.HEAD_H / 2))
        self.assertEqual(len(across[0]["points"]), 2)
        self.assertEqual(L.check(lay), [])
        # No two lines run over each other.
        segments = []
        for line in lay.lines:
            pts = line["points"]
            segments += [(a, b) for a, b in zip(pts, pts[1:])]
        for i, (a, b) in enumerate(segments):
            for c, d in segments[i + 1:]:
                if a[1] == b[1] == c[1] == d[1]:  # (level, at one height)
                    overlap = min(max(a[0], b[0]), max(c[0], d[0])) - \
                        max(min(a[0], b[0]), min(c[0], d[0]))
                    self.assertLessEqual(overlap, 0, (a, b, c, d))
        # Dragged lower, it still reaches the rack's header.
        sr = next(h.id for h in lay.hubs if h.data["name"] == "SR-AMP-PRI")
        moved = L.build(model, pa=True, moved={sr: (0, 60)})
        line = next(line for line in moved.lines if line.get("in_line"))
        self.assertEqual(line["points"][-1][1], at["SR-AMP-PRI"].y + 60 + L.HEAD_H / 2)

    def test_copies_and_tall_rows(self):
        """A device listed again under another switch (keyed device@switch), and a tall row
        for a device with a fanout label."""
        from dante_mapper import demo, layout as L, topology
        model = topology.build(demo.raw_for("pa"))
        amp = next(d for d in model["devices"] if d["name"] == "LA12X SL 1")
        sec = next(s["id"] for s in model["switches"] if s["name"] == "SL-AMP-SEC")
        lay = L.build(model, pa=True, tall=[amp["id"]], copies=[(amp["id"], sec, False)])
        self.assertEqual(lay.rows[amp["id"]].h, L.TALL_ROW_H)
        copy = lay.rows["%s@%s" % (amp["id"], sec)]
        self.assertEqual(copy.h, L.TALL_ROW_H)
        self.assertIs(lay.row_hub["%s@%s" % (amp["id"], sec)].id, sec)


class DeviceSettingsLateResultTest(unittest.TestCase):
    """A result that arrives after Device Settings closed: no crash ("Signal source has been
    deleted"), and a change's result still reaches the Log."""

    def test_after_close(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QCoreApplication, QEvent, QObject
        from PySide6.QtWidgets import QApplication
        QApplication.instance() or QApplication([])
        from dante_mapper.gui.devicesettings import DeviceSettingsDialog

        class Window(QObject):
            def __init__(self):
                super().__init__()
                self.logged = []

            def device_settings_logged(self, severity, message):
                self.logged.append((severity, message))
        window = Window()
        model = topology.build(demo.raw())
        device = dict(next(d for d in model["devices"] if d["name"] == "AMP-FILL"), ips=[])
        dialog = DeviceSettingsDialog(window, device)
        results = dialog.results
        dialog.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        results.read_done.emit({"sample_rate": 48000})  # (it raised before)
        results.done.emit("info", "Sent: latency 1 ms")
        self.assertEqual(window.logged, [("info", "Sent: latency 1 ms")])


class PortTagsTest(unittest.TestCase):
    """TRUNK and LAG tags: a device on a trunk or LAG port, and Settings → Map → Ports."""

    def test_rule(self):
        from dante_mapper.gui import mapview
        self.assertEqual(mapview.port_mode_tag({"mode": "trunk", "lag": None}), "TRUNK")
        self.assertEqual(mapview.port_mode_tag({"mode": "trunk", "lag": "po1"}), "LAG")
        self.assertIsNone(mapview.port_mode_tag({"mode": "access"}))
        self.assertIsNone(mapview.port_mode_tag(None))

    def test_on_the_map(self):
        """The laptop demo's own card is on a trunk management port: TRUNK, unless off."""
        from PySide6.QtWidgets import QApplication
        QApplication.instance() or QApplication([])
        from dante_mapper.gui import mapview, theme
        model = topology.build(demo.raw_for("laptop"))
        for on in (True, False):
            scene = mapview.MapScene()
            scene.port_tags = on
            scene.show_model(model, theme.colors(True))
            tagged = sorted(r.device["name"] for r in scene.rows.values()
                            if "TRUNK" in [t[0] for t in r.tags()])
            self.assertEqual(tagged, ["This computer (en6)"] if on else [])


class SnapTest(unittest.TestCase):
    """A switch beside another, dropped near its header line, snaps into line with it."""

    def test_snap(self):
        from PySide6.QtWidgets import QApplication
        QApplication.instance() or QApplication([])
        from dante_mapper.gui import mapview, theme
        scene = mapview.MapScene()
        scene.show_model(topology.build(demo.raw_for("laptop")), theme.colors(True))
        line = next(x for x in scene.layout.lines if x.get("in_line"))
        self.assertEqual(scene.snap(line["child"], 40, 10), (40, 0))
        self.assertEqual(scene.snap(line["child"], 40, -10), (40, 0))
        self.assertEqual(scene.snap(line["child"], 40, 80), (40, 80))  # far off: left there
        self.assertEqual(scene.snap(line["parent"], 40, 10), (40, 10))


class DragGroupTest(unittest.TestCase):
    """Dragging a switch moves the same switches the layout moves on the drop: those below it
    and those beside it in line (PA View: the stage right rack beside stage left)."""

    def test_in_line_switch_moves_with_it(self):
        from PySide6.QtWidgets import QApplication
        QApplication.instance() or QApplication([])
        from dante_mapper.gui import mapview, theme
        scene = mapview.MapScene()
        scene.show_model(topology.build(demo.raw_for("pa")), theme.colors(True),
                         pa={"switches": {}, "amps": {}})
        line = next(x for x in scene.layout.lines if x.get("in_line"))
        ids, _items = scene.group(line["parent"])
        self.assertIn(line["child"], ids)
        moved = layout.shifts(scene.layout.hubs, {line["parent"]: (50, 20)})
        self.assertEqual(ids, {k for k, d in moved.items() if d != (0, 0)})


class InLineLabelTest(unittest.TestCase):
    """The label of a link between switches side by side stays on the link when one is
    dragged, wherever it goes."""

    def test_label_follows(self):
        model = topology.build(demo.raw_for("laptop"))
        line = next(x for x in layout.build(model).lines if x.get("in_line"))
        for move in ((300, 0), (-900, 0), (200, 80), (-700, -60)):
            with self.subTest(move=move):
                lay = layout.build(model, moved={line["child"]: move})
                points = next(x["points"] for x in lay.lines if x.get("in_line"))
                label = next(x for x in lay.labels if x.get("child") == line["child"])
                xs = [p[0] for p in points]
                self.assertTrue(min(xs) < label["x"] < max(xs), (label, points))
                self.assertIn(label["y"] + 9, [p[1] for p in points])
                self.assertLessEqual(label["x"] + label["max_width"], max(xs))


class RoundedCornersTest(unittest.TestCase):
    """layout.join_corners: every right-angle corner belongs to one line, so it is rounded."""

    def test_no_square_corners(self):
        """The tree, PA View and a dragged switch: no square corner is left, the
        lines come back one for one, and with square corners chosen nothing changes."""
        model = topology.build(demo.raw())
        pa = topology.network_model(topology.build(demo.raw_for("pa")), "primary")
        sr = None
        for lay in (layout.build(model), layout.build(pa, pa=True)):
            self.assertTrue(layout.square_corners(lay.lines))  # drawn as is: square corners
            joined = layout.join_corners(lay.lines, 8)
            self.assertEqual(len(joined), len(lay.lines))
            self.assertEqual(layout.square_corners(joined), [])
            self.assertEqual([x["points"] for x in layout.join_corners(lay.lines, 0)],
                             [x["points"] for x in lay.lines])
            sr = sr or next((h.id for h in lay.hubs if h.data["name"] == "SR-AMP-PRI"), None)
        moved = layout.build(pa, pa=True, moved={sr: (40, 90)})
        self.assertEqual(layout.square_corners(layout.join_corners(moved.lines, 8)), [])


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class AmpLiveHealthTest(unittest.TestCase):
    """A Powersoft amp's live health (its Monitoring tile) replaces its last health read's
    issues in Errors, and the scan's come back when the live reading stops."""

    def test_live_health_issues(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QSettings
        from PySide6.QtWidgets import QApplication
        from dante_mapper.gui import window
        app = QApplication.instance() or QApplication([])
        QSettings.setDefaultFormat(QSettings.IniFormat)
        with tempfile.TemporaryDirectory() as tmp:
            QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, tmp)
            win = window.MainWindow({"demo": True})
            raw = demo.raw()
            amp_ip = next(ip for ip in raw["unica"])
            raw["unica"][amp_ip]["health"] = dict(raw["unica"][amp_ip]["health"], fan=2)
            win.set_model(topology.build(raw))
            amp = next(d for d in win.model["devices"] if amp_ip in d.get("ips", []))

            def texts():
                return [i["text"] for i in win.model["issues"] if i.get("device") == amp["id"]]
            self.assertTrue(any("fan stuck" in t for t in texts()))
            fault = [("error", "%s: fan fan broken" % amp["name"])]
            win.monitoring_page.healthProblems.emit(amp["id"], fault)
            self.assertIn(fault[0][1], texts())
            self.assertFalse(any("fan stuck" in t for t in texts()))  # (stale: replaced)
            win.set_model(topology.build(raw))  # (a new map: the live reading kept)
            self.assertIn(fault[0][1], texts())
            win.monitoring_page.healthProblems.emit(amp["id"], None)
            self.assertNotIn(fault[0][1], texts())
            self.assertTrue(any("fan stuck" in t for t in texts()))
            win.close()
            app.processEvents()
