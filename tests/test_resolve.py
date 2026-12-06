"""Offline and online as a three-way merge (resolve.py): matching, which side changed, the
defaults, Merge / Push / Pull All, and what applying pushes and pulls."""

import copy
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from dante_mapper import demo, offline, resolve, routes, topology  # noqa: E402


def device(model, name):
    return next(d for d in model["devices"] if routes.dante_name(d) == name)


def rows(pages, page, group=None, label=None):
    return [r for r in pages[page] if r["change"] and (group is None or r["group"] == group)
            and (label is None or r["label"] == label)]


class ResolveTest(unittest.TestCase):
    def setUp(self):
        self.live = topology.build(demo.raw())
        self.design = offline.as_design(self.live, now=1.0)

    def test_unchanged(self):
        """A design compared with the network it was taken from: nothing to do."""
        self.assertEqual(resolve.counts(resolve.compare(self.design, self.live)), (0, 0))

    def test_three_way(self):
        """Changed offline: Push. Changed online: Pull. Changed on both: a conflict."""
        device(self.design, "AMP-FILL")["latency_ms"] = 2.0  # offline
        device(self.live, "AMP-SUB")["latency_ms"] = 5.0  # online
        device(self.design, "AMP-MAIN-L")["sample_rate"] = 48000  # both, differently
        device(self.live, "AMP-MAIN-L")["sample_rate"] = 44100
        pages = resolve.compare(self.design, self.live)
        fill = rows(pages, "Device Settings", "AMP-FILL", "Latency")[0]
        sub = rows(pages, "Device Settings", "AMP-SUB", "Latency")[0]
        main = rows(pages, "Device Settings", "AMP-MAIN-L", "Sample Rate")[0]
        self.assertEqual((fill["change"], fill["choice"], fill["offline"], fill["online"]),
                         ("offline", "push", "2 ms", "1 ms"))
        self.assertEqual((sub["change"], sub["choice"]), ("online", "pull"))
        self.assertEqual((main["change"], main["choice"]), ("both", None))
        self.assertEqual(resolve.counts(pages), (1, 3))
        self.assertIsNone(resolve.state(pages["Device Settings"]))  # (a conflict: a mix)
        main["choice"] = "pull"
        self.assertEqual(resolve.state(pages["Device Settings"]), None)
        resolve.merge_all(pages, "pull")
        self.assertEqual(resolve.state(pages["Device Settings"]), "pull")

    def test_no_base(self):
        """An older design (no base): every difference is a conflict."""
        self.design.pop("base")
        device(self.design, "AMP-FILL")["latency_ms"] = 2.0
        pages = resolve.compare(self.design, self.live)
        self.assertEqual(rows(pages, "Device Settings", "AMP-FILL")[0]["change"], "both")

    def test_matching(self):
        """Matched by name, else by MAC (renamed online), else the user's choice; the rest
        offline only or online only."""
        renamed = device(self.live, "AMP-FILL")
        renamed["name"] = renamed["original_name"] = "AMP-FILL-2"
        gone = device(self.live, "AMP-SUB")
        self.live["devices"].remove(gone)
        pages = resolve.compare(self.design, self.live)
        by = {(r["pair"]["offline"] or {}).get("name"): r for r in pages["Devices"]}
        self.assertEqual((by["AMP-FILL"]["how"], by["AMP-FILL"]["pair"]["online"]["name"]),
                         ("mac", "AMP-FILL-2"))
        self.assertEqual((by["AMP-SUB"]["kind"], by["AMP-SUB"]["choice"]),
                         ("offline only", "keep"))
        # The user matches AMP-SUB to another device: chosen.
        pages = resolve.compare(self.design, self.live, {"amp-sub": "amp-main-r"})
        by = {(r["pair"]["offline"] or {}).get("name"): r for r in pages["Devices"]}
        self.assertEqual((by["AMP-SUB"]["how"], by["AMP-SUB"]["pair"]["online"]["name"]),
                         ("chosen", "AMP-MAIN-R"))
        # A renamed device: its name differs, changed online (Pull by default).
        name = rows(pages, "Device Settings", "AMP-FILL-2", "Name")[0]
        self.assertEqual((name["offline"], name["online"], name["choice"]),
                         ("AMP-FILL", "AMP-FILL-2", "pull"))

    def test_routing_push_and_pull(self):
        """A route changed offline is pushed to the network; one changed online is pulled into
        the design."""
        flow = self.design["flows"][0]
        rx = next(d for d in self.design["devices"] if d["id"] == flow["rx"])
        channel = flow["channels"][0]["rx"]
        routes.apply(self.design, routes.plan(self.design, rx["id"], channel, None, None,
                                              False))
        pages = resolve.compare(self.design, self.live)
        row = rows(pages, "Routing", routes.dante_name(rx), channel)[0]
        self.assertEqual((row["change"], row["choice"], row["offline"]),
                         ("offline", "push", None))
        todo = resolve.plan(pages, self.live)
        self.assertIn((rx["id"], channel, None, None, False), todo["push_routes"])
        # Pull instead: the design gets the network's route back.
        row["choice"] = "pull"
        todo = resolve.plan(pages, self.live)
        design = self.design
        resolve.pull(design, self.live, todo)
        again = resolve.compare(design, self.live)
        self.assertFalse(rows(again, "Routing", routes.dante_name(rx), channel))

    def test_settings_push_plan_and_pull(self):
        device(self.design, "AMP-FILL")["latency_ms"] = 2.0
        device(self.live, "AMP-SUB")["latency_ms"] = 5.0
        pages = resolve.compare(self.design, self.live)
        todo = resolve.plan(pages, self.live)
        self.assertIn(("192.168.10.34", "AMP-FILL", "Latency", "set_latency", (2.0,)),
                      todo["push_settings"])
        lines = resolve.pull(self.design, self.live, todo)
        self.assertEqual(device(self.design, "AMP-SUB")["latency_ms"], 5.0)
        self.assertTrue(any("AMP-SUB Latency" in line for line in lines))

    def test_switch_and_intercom_pull_only(self):
        """Switch and intercom settings can be pulled, not pushed."""
        live = topology.build(demo.raw_for("comms"))
        design = offline.as_design(live, now=1.0)
        sw = live["switches"][0]
        vid = next(iter(sw["vlans"]))
        sw["vlans"][vid] = dict(sw["vlans"][vid], name="RENAMED")
        pages = resolve.compare(design, live)
        row = rows(pages, "Switch Settings", label="VLAN %s Name" % vid)[0]
        self.assertEqual((row["change"], row["choice"], row["can_push"]),
                         ("online", "pull", False))
        resolve.merge_all(pages, "push")
        self.assertEqual(row["choice"], "pull")  # (cannot be pushed: stays)
        resolve.pull(design, live, resolve.plan(pages, live))
        self.assertEqual(design["switches"][0]["vlans"][vid]["name"], "RENAMED")

    def test_devices_add_and_remove(self):
        gone = device(self.live, "AMP-SUB")
        self.live["devices"].remove(gone)
        extra = copy.deepcopy(device(self.live, "AMP-FILL"))
        extra.update(id="dev-new", name="NEW-AMP", original_name="NEW-AMP",
                     macs=["00:00:00:00:99:01"])
        self.live["devices"].append(extra)
        pages = resolve.compare(self.design, self.live)
        for r in pages["Devices"]:
            if r["kind"] == "offline only":
                r["choice"] = "remove"
        resolve.pull(self.design, self.live, resolve.plan(pages, self.live))
        names = {d["name"] for d in self.design["devices"]}
        self.assertNotIn("AMP-SUB", names)
        self.assertIn("NEW-AMP", names)  # (Add: the default for a device online only)


if __name__ == "__main__":
    unittest.main()


class VirtualDeviceTest(unittest.TestCase):
    """Virtual devices going online: routes that wait for a device, a virtual device matched to
    the real one (channels by number), saved matches, and waiting routes offered later."""

    def setUp(self):
        self.live = topology.build(demo.raw())
        self.design = offline.as_design(self.live, now=1.0)
        fill, foh = device(self.design, "AMP-FILL"), device(self.design, "FOH-CONSOLE")
        self.foh_ch = foh["tx_channels"][2]
        self.virtual = offline.add_device(self.design, "NEW-PLAYBACK", tx=2, rx=2)
        routes.apply(self.design, routes.plan(self.design, fill["id"], "In 1",
                                              self.virtual["id"], "02", True))
        routes.apply(self.design, routes.plan(self.design, self.virtual["id"], "01",
                                              foh["id"], self.foh_ch, True))

    def add_rack(self):
        """PB-RACK on the network: the device NEW-PLAYBACK becomes (another name)."""
        rack = copy.deepcopy(device(self.live, "AMP-SUB"))
        rack.update(id="dev-pb", name="PB-RACK", original_name="PB-RACK",
                    macs=["02:00:00:00:00:99"], tx_channels=["Out L", "Out R"])
        for ch in rack["rx_channels"]:
            ch.update(tx_device=None, tx_channel=None)
        self.live["devices"].append(rack)
        return rack

    def test_waiting(self):
        """Not on the network: its routes wait (Keep), are kept by plan(), never pushed."""
        pages = resolve.compare(self.design, self.live)
        waits = [r for r in pages["Routing"] if r["change"] == "waiting"]
        self.assertEqual(sorted((r["group"], r["label"], r["choice"], r["can_push"])
                                for r in waits),
                         [("AMP-FILL", "In 1", "keep", False),
                          ("NEW-PLAYBACK", "01", "keep", False)])
        self.assertEqual(resolve.counts(pages)[0], 0)
        todo = resolve.plan(pages, self.live)
        self.assertEqual(todo["push_routes"], [])
        self.assertEqual(sorted(r["rx"] for r in todo["waiting"]), ["AMP-FILL", "NEW-PLAYBACK"])
        playback = next(r for r in todo["waiting"] if r["rx"] == "NEW-PLAYBACK")
        self.assertEqual((playback["rx_number"], playback["tx"]), (1, "FOH-CONSOLE"))
        fill = next(r for r in todo["waiting"] if r["rx"] == "AMP-FILL")
        self.assertEqual((fill["tx"], fill["tx_number"]), ("NEW-PLAYBACK", 2))
        # Push All leaves them kept; Pull drops the route from the design.
        resolve.merge_all(pages, "push")
        self.assertTrue(all(r["choice"] == "keep" for r in waits))
        for r in waits:
            r["choice"] = "pull"
        resolve.pull(self.design, self.live, resolve.plan(pages, self.live))
        self.assertFalse(routes.dante_name(device(self.design, "AMP-FILL")) in [
            r["group"] for r in resolve.compare(self.design, self.live)["Routing"]
            if r["change"] == "waiting"])

    def test_matched_by_number(self):
        """Matched to PB-RACK: channels by number; both routes pushed; channel names
        pulled; the device name a conflict."""
        rack = self.add_rack()
        pages = resolve.compare(self.design, self.live, {"new-playback": "pb-rack"})
        todo = resolve.plan(pages, self.live)
        self.assertIn(("dev-amp-fill", "In 1", rack["id"], "Out R", True), todo["push_routes"])
        self.assertIn((rack["id"], "In 1", "dev-foh-console", self.foh_ch, True),
                      todo["push_routes"])
        self.assertEqual(todo["waiting"], [])
        tx = rows(pages, "Device Settings", "PB-RACK", "Tx Channel 01")[0]
        self.assertEqual((tx["change"], tx["choice"]), ("online", "pull"))
        name = rows(pages, "Device Settings", "PB-RACK", "Name")[0]
        self.assertEqual(name["change"], "both")

    def test_saved_match(self):
        """A match kept in the design is used without choosing it again."""
        self.add_rack()
        self.design["matches"] = {"new-playback": "pb-rack"}
        pages = resolve.compare(self.design, self.live)
        pair = next(r for r in pages["Devices"]
                    if r["pair"]["offline"] and r["pair"]["offline"]["name"] == "NEW-PLAYBACK")
        self.assertEqual((pair["how"], pair["pair"]["online"]["name"]), ("chosen", "PB-RACK"))

    def test_channel_with_space(self):
        """A source channel named with a space ("Out R") is still pushed."""
        rack = self.add_rack()
        design = offline.as_design(self.live, now=2.0)
        fill = device(design, "AMP-FILL")
        routes.apply(design, routes.plan(design, fill["id"], "In 1", rack["id"], "Out R", True))
        todo = resolve.plan(resolve.compare(design, self.live), self.live)
        self.assertIn((fill["id"], "In 1", rack["id"], "Out R", True), todo["push_routes"])

    def test_ready_later(self):
        """A kept route is ready when a scan finds its devices (by name; a virtual device's
        channels by number); the window then shows only those routes, to push."""
        todo = resolve.plan(resolve.compare(self.design, self.live), self.live)
        waiting = todo["waiting"]
        self.assertEqual(resolve.ready(waiting, self.live), [])
        rack = self.add_rack()
        rack.update(name="NEW-PLAYBACK", original_name="NEW-PLAYBACK")
        found = resolve.ready(waiting, self.live)
        self.assertEqual(sorted(c for _r, c in found), sorted([
            ("dev-amp-fill", "In 1", rack["id"], "Out R", True),
            (rack["id"], "In 1", "dev-foh-console", self.foh_ch, True)]))
        design = resolve.waiting_design(self.live, found)
        pages = resolve.compare(design, self.live)
        changed = [r for p in pages.values() for r in p if r["change"]]
        self.assertEqual(sorted((r["group"], r["label"], r["choice"]) for r in changed),
                         [("AMP-FILL", "In 1", "push"), ("NEW-PLAYBACK", "In 1", "push")])
        self.assertEqual(len(resolve.plan(pages, self.live)["push_routes"]), 2)

    def test_split_source(self):
        self.assertEqual(resolve.split_source("PB-RACK Out R"), ("PB-RACK", "Out R"))
        self.assertEqual(resolve.split_source("MY RACK Out R", ["MY RACK"]),
                         ("MY RACK", "Out R"))
        self.assertEqual(resolve.split_source(""), ("", ""))
