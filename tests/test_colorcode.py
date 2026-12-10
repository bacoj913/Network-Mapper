"""The AV color code for switches, and amplifiers' sides and boxes (colorcode.py)."""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from dante_mapper import colorcode  # noqa: E402

# A made-up naming convention, for the tests: ZONE.SIDE.CABLE.BOXES ("MAIN.L.2.3-4").
FICTIONAL = json.dumps({
    "name": "Test convention",
    "pattern": r"^(?P<zone>[A-Z]+)\.(?P<side>[LR])\.(?P<cable>\d+)(?:\.(?P<boxes>\d+-\d+))?$",
    "label": "{zone} {side}{cable} {boxes}",
    "zones": {"MAIN": "Main", "SUB": "Sub"}})


def system():
    """An end-stage system: FOH drive rack → stage left amp rack → stage right amp rack and
    the stage left hang, on both networks."""
    names = [("f", "FOH-DRIVE-PRI", "primary"), ("fs", "FOH-DRIVE-SEC", "secondary"),
             ("l", "SL-AMP-PRI", "primary"), ("ls", "SL-AMP-SEC", "secondary"),
             ("r", "SR-AMP-PRI", "primary"), ("rs", "SR-AMP-SEC", "secondary"),
             ("h", "MAIN-R-HANG-PRI", "primary"), ("hs", "MAIN-R-HANG-SEC", "secondary")]
    pairs = [("f", "l"), ("l", "r"), ("l", "h"), ("fs", "ls"), ("ls", "rs"), ("ls", "hs")]
    return {"switches": [{"id": i, "name": n, "network": net} for i, n, net in names],
            "links": [{"a": {"switch": a}, "b": {"switch": b}} for a, b in pairs]}


class ColorCodeTest(unittest.TestCase):
    """Switches colored by network, side or zone, and order along the signal path."""

    def test_racks_hangs_and_foh(self):
        """FOH its network color alone; the amp racks at the ends of the cross-stage their
        side's color (stage left blue, stage right red); the hang the next color along the
        signal path (white); secondary the same on red."""
        colors = colorcode.assign(system())
        self.assertEqual({k: v["text"] for k, v in colors.items()}, {
            "f": "Brown", "l": "Brown / Blue", "r": "Brown / Red", "h": "Brown / White",
            "fs": "Red", "ls": "Red / Blue", "rs": "Red / Red", "hs": "Red / White"})
        self.assertEqual((colors["l"]["side"], colors["r"]["side"], colors["h"]["side"]),
                         ("SL", "SR", "SL"))  # MAIN-R: the audience's right, stage left

    def test_in_the_round(self):
        """Each zone's switch takes the zone's color (clockwise in resistor order)."""
        model = {"switches": [{"id": i, "name": n, "network": "primary"} for i, n in
                              [("f", "FOH-PRI"), ("1", "Z1-HANG-PRI"), ("2", "Z2-HANG-PRI"),
                               ("3", "Z3-HANG-PRI")]],
                 "links": [{"a": {"switch": "f"}, "b": {"switch": z}} for z in "123"]}
        colors = colorcode.assign(model)
        self.assertEqual([colors[z]["text"] for z in "f123"],
                         ["Brown", "Brown / Brown", "Brown / Red", "Brown / Orange"])

    def test_second_color_by_hand(self):
        """A second color set by hand (by switch name) wins; "" sets none."""
        model = system()
        model["switches"].append({"id": "d", "name": "DELAY-RACK-PRI", "network": "primary"})
        model["links"].append({"a": {"switch": "l"}, "b": {"switch": "d"}})
        rules = colorcode.merged({"switch_colors": {"delay-rack-pri": "green", "SL-AMP-PRI": ""}})
        colors = colorcode.assign(model, rules)
        self.assertEqual(colors["d"]["text"], "Brown / Green")
        self.assertEqual(colors["l"]["text"], "Brown")

    def test_network_from_the_name_when_unknown(self):
        """Without a known network, PRI / SEC in the name decides."""
        self.assertEqual(colorcode.family({"name": "AMP-SEC"}), "secondary")
        self.assertEqual(colorcode.family({"name": "AMP-PRI"}), "primary")
        self.assertEqual(colorcode.family({"name": "AMP-SEC", "network": "primary"}),
                         "primary")

    def test_sides_and_zones(self):
        """Stage left and right; zones and compass points clockwise in resistor order; a "SW"
        is a switch, not south-west."""
        side = colorcode.side_of
        self.assertEqual(side("SL-AMP"), ("SL", "blue"))
        self.assertEqual(side("Stage Right Amp"), ("SR", "red"))
        self.assertEqual(side("ZONE 1 HANG"), ("Z1", "brown"))
        self.assertEqual(side("Z3-HANG"), ("Z3", "orange"))
        self.assertEqual(side("N-HANG"), ("N", "brown"))
        self.assertEqual(side("EAST HANG"), ("E", "orange"))
        self.assertIsNone(side("SW-FOH"))
        self.assertIsNone(side("HANG SW"))
        stage = dict(colorcode.DEFAULTS, left_right="stage")
        self.assertEqual(side("MAIN-L", stage), ("SL", "blue"))

    def test_amp_labels_need_a_profile(self):
        """Without a naming profile, no amplifier name is read (labels are set by hand)."""
        self.assertIsNone(colorcode.amp_label("MAIN.L.2.3-4", None))

    def test_amp_labels_from_a_profile(self):
        """A naming profile (here a made-up convention, "MAIN.L.2.3-4") reads amplifier names:
        the boxes they drive and their side."""
        profile = colorcode.load_profile(FICTIONAL)
        label = colorcode.amp_label
        self.assertEqual(label("MAIN.L.2.3-4", profile)["label"], "MAIN L2 3&4")
        self.assertEqual(label("MAIN.L.2.3-4", profile)["zone"], "Main")
        self.assertEqual(label("main.l.2.3-4", profile)["side"], "SR")  # the audience's left
        self.assertEqual(label("SUB.R.1", profile)["side"], "SL")
        self.assertIsNone(label("LA12X SR 1", profile))  # not in the convention
        stage = dict(colorcode.DEFAULTS, left_right="stage")
        self.assertEqual(label("SUB.R.1", profile, stage)["side"], "SR")

    def test_several_name_shapes(self):
        """A convention with several name shapes: the first that fits labels the name."""
        profile = colorcode.load_profile(json.dumps({"shapes": [
            {"pattern": r"^(?P<zone>HANG)\.(?P<side>[LR])\.(?P<boxes>\d+-\d+)$",
             "label": "{zone} {side} {boxes}"},
            {"pattern": r"^SPARE\.(?P<side>[LR])$", "label": "Spare {side}", "spare": True}]}))
        self.assertEqual(colorcode.amp_label("HANG.L.1-2", profile)["label"], "HANG L 1&2")
        self.assertEqual(colorcode.amp_label("SPARE.R", profile)["label"], "Spare R")
        # Spares are marked, in the spare color (pink); the others are not.
        spare = colorcode.amp_label("SPARE.R", profile)
        self.assertEqual((spare["spare"], spare["spare_color"]), (True, "pink"))
        self.assertFalse(colorcode.amp_label("HANG.L.1-2", profile)["spare"])
        self.assertIsNone(colorcode.amp_label("HANG.L", profile))

    def test_cable_tape_and_fanout_label(self):
        """The cable's colors: its number in the resistor code, then the zone's own color
        (a made-up convention, MAIN and SIDE, SIDE adding white); the label written with
        them; colors a shape lists itself; spares pink."""
        profile = colorcode.load_profile(json.dumps({
            "zone_colors": {"SIDE": "white"},
            "shapes": [
                {"pattern": r"^(?P<zone>MAIN|SIDE)\.(?P<side>[LR])(?P<cable>\d+)\."
                            r"(?P<boxes>\d+-\d+)$", "label": "{tape} {boxes}"},
                {"pattern": r"^SUB\.(?P<side>[LR])\.AIR$", "label": "Flown Sub",
                 "tape": ["brown", "red"]},
                {"pattern": r"^HOT\.(?P<side>[LR])$", "label": "Hot Spare", "spare": True}]}))
        label = colorcode.amp_label
        main = label("MAIN.L1.1-2", profile)
        self.assertEqual((main["label"], main["tape"]), ("BRN 1&2", ["brown"]))
        self.assertEqual(label("MAIN.L2.1-2", profile)["label"], "RED 1&2")
        side = label("SIDE.L1.3-4", profile)
        self.assertEqual((side["label"], side["tape"]), ("BRN/WHT 3&4", ["brown", "white"]))
        sub = label("SUB.R.AIR", profile)
        self.assertEqual((sub["label"], sub["tape"]), ("Flown Sub", ["brown", "red"]))
        hot = label("HOT.L", profile)
        self.assertEqual((hot["label"], hot["tape"], hot["spare"]), ("Hot Spare", ["pink"], True))

    def test_tape_from_box_pair(self):
        """A shape with "tape_from": "boxes": the first color is the box pair's (1&2 brown,
        3&4 red, 5&6 orange), the second the zone's (made-up zones and colors)."""
        profile = colorcode.load_profile(json.dumps({
            "zone_colors": {"MAIN": "violet", "N": "green"},
            "shapes": [{"pattern": r"^(?P<zone>MAIN|SIDE|N)\.(?P<side>[LR])(?P<cable>\d+)\."
                                   r"(?P<boxes>\d+-\d+)$",
                        "label": "{tape} {boxes}", "tape_from": "boxes"}]}))
        label = colorcode.amp_label
        self.assertEqual(label("MAIN.L1.1-2", profile)["tape"], ["brown", "violet"])
        self.assertEqual(label("MAIN.L4.3-4", profile)["tape"], ["red", "violet"])
        self.assertEqual(label("N.R2.5-6", profile)["label"], "ORG/GRN 5&6")
        self.assertEqual(label("SIDE.L1.7-8", profile)["tape"], ["yellow"])  # no zone color

    def test_switch_color_from_its_amps(self):
        """With stripe_from_amps, a switch whose amps are all in one zone takes that zone's
        color; a switch with amps of two zones keeps its usual color."""
        profile = colorcode.load_profile(json.dumps({
            "zone_colors": {"MAIN": "violet", "SIDE": "green"},
            "pattern": r"^(?P<zone>MAIN|SIDE)\.(?P<side>[LR])(?P<cable>\d+)$",
            "label": "{tape}"}))
        model = system()
        model["devices"] = [
            {"name": "MAIN.R1", "attachments": [{"switch": "h"}, {"switch": "hs"}]},
            {"name": "MAIN.R2", "attachments": [{"switch": "h"}]},
            {"name": "MAIN.L1", "attachments": [{"switch": "l"}]},
            {"name": "SIDE.L1", "attachments": [{"switch": "l"}]}]
        rules = dict(colorcode.DEFAULTS, stripe_from_amps=True)
        colors = colorcode.assign(model, rules, profile)
        self.assertEqual((colors["h"]["stripe"], colors["hs"]["stripe"]), ("violet", "violet"))
        self.assertEqual(colors["l"]["stripe"], "blue")  # two zones: the side color
        self.assertNotEqual(colorcode.assign(model, colorcode.DEFAULTS, profile)["h"]["stripe"],
                            "violet")  # off by default

    def test_profile_reads_l_and_r_as_stage_sides(self):
        """A profile with "left_right": "stage" reads L as stage left."""
        profile = colorcode.load_profile(json.loads(FICTIONAL) | {"left_right": "stage"})
        self.assertEqual(colorcode.amp_label("MAIN.L.2.3-4", profile)["side"], "SL")

    def test_not_a_profile(self):
        """A file that is not a naming profile is refused with a reason."""
        for bad in ("not json", "{}", '{"pattern": "(unclosed"}', '{"pattern": "x", "zones": 3}',
                    '{"shapes": []}', '{"shapes": [{"label": "no pattern"}]}',
                    '{"pattern": "x", "zone_colors": []}'):
            with self.assertRaises(ValueError):
                colorcode.load_profile(bad)

    def test_settings_over_the_defaults(self):
        """Saved settings replace the defaults they name, and only those."""
        rules = colorcode.merged({"primary": "orange", "palette": {"brown": "#000001"},
                                  "sequence": ["yellow"], "bogus": 1})
        self.assertEqual((rules["primary"], rules["secondary"]), ("orange", "red"))
        self.assertEqual(rules["palette"]["brown"], "#000001")
        self.assertEqual(rules["palette"]["red"], colorcode.PALETTE["red"])
        self.assertNotIn("bogus", rules)
        colors = colorcode.assign(system(), rules)
        self.assertEqual(colors["l"]["text"], "Orange / Blue")
        self.assertEqual(colors["h"]["text"], "Orange / Yellow")


if __name__ == "__main__":
    unittest.main()


class SideTest(unittest.TestCase):
    def test_left_right_in_names(self):
        """L or R as a part of the name, with a number after it or between dots: the
        audience's left is stage right."""
        for name in ("AMP-MAIN-L", "MAIN.L.2", "AMP_L1", "FILL-L3"):
            self.assertEqual(colorcode.side_of(name)[0], "SR", name)
        for name in ("SUB.R", "AMP-R2"):
            self.assertEqual(colorcode.side_of(name)[0], "SL", name)
        for name in ("LR-MIX", "AMP 12", "DELAY-TOWER"):
            self.assertIsNone(colorcode.side_of(name), name)


class NameExamplesTest(unittest.TestCase):
    """An amplifier name that follows no name format: examples of the formats for its zone."""

    def test_examples_for_the_zone(self):
        profile = colorcode.load_profile(json.dumps({"shapes": [
            {"pattern": r"^(?P<zone>MAIN)\.(?P<side>[LR])\.(?P<cable>\d+)$",
             "about": "A hang: MAIN.L.2 → BRN"},
            {"pattern": r"^(?P<zone>LOW)-(?P<side>[LR])-RACK$",
             "about": "Low racks: LOW-L-RACK → LOW RACK", "tape": ["green", "white"]}]}))
        self.assertIsNone(colorcode.amp_label("LOW-R1", profile))
        self.assertEqual(colorcode.name_examples("LOW-R1", profile), ["LOW-L-RACK"])
        self.assertEqual(colorcode.name_examples("XYZ", profile), ["MAIN.L.2", "LOW-L-RACK"])
        self.assertEqual(colorcode.name_examples("LOW-R1", None), [])
