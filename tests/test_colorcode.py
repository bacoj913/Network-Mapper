"""The AV colour code for switches, and amplifiers' sides and boxes (colorcode.py)."""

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


class ColourCodeTest(unittest.TestCase):
    """Switches coloured by network and by their order along the signal path."""

    def test_along_the_signal_path(self):
        """FOH first (its colour alone), then the stage left amp rack (white), the stage right
        amp rack across the stage (grey), then the hang (violet); secondary the same in red."""
        colours = colorcode.assign(system())
        self.assertEqual({k: v["text"] for k, v in colours.items()}, {
            "f": "Brown", "l": "Brown / White", "r": "Brown / Grey", "h": "Brown / Violet",
            "fs": "Red", "ls": "Red / White", "rs": "Red / Grey", "hs": "Red / Violet"})
        self.assertEqual((colours["l"]["side"], colours["r"]["side"], colours["h"]["side"]),
                         ("SL", "SR", "SL"))  # MAIN-R: the audience's right, stage left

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
        # Spares are marked, in the spare colour (pink); the others are not.
        spare = colorcode.amp_label("SPARE.R", profile)
        self.assertEqual((spare["spare"], spare["spare_color"]), (True, "pink"))
        self.assertFalse(colorcode.amp_label("HANG.L.1-2", profile)["spare"])
        self.assertIsNone(colorcode.amp_label("HANG.L", profile))

    def test_not_a_profile(self):
        """A file that is not a naming profile is refused with a reason."""
        for bad in ("not json", "{}", '{"pattern": "(unclosed"}', '{"pattern": "x", "zones": 3}',
                    '{"shapes": []}', '{"shapes": [{"label": "no pattern"}]}'):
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
        colours = colorcode.assign(system(), rules)
        self.assertEqual(colours["l"]["text"], "Orange / Yellow")


if __name__ == "__main__":
    unittest.main()
