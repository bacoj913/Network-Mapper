import unittest

from dante_mapper import colorcode


def amp(name, switch):
    return {"id": name, "name": name, "kind": "amplifier",
            "attachments": [{"switch": switch, "port": 1}]}


class SwitchSideFromAmps(unittest.TestCase):
    def model(self, *amps):
        return {"switches": [{"id": "s1", "name": "SW-RACK-A"}, {"id": "s2", "name": "SW-SL"}],
                "devices": list(amps), "links": []}

    def test_side_from_amps(self):
        out = colorcode.assign(self.model(amp("AMP-SR-1", "s1"), amp("AMP-SR-2", "s1")))
        self.assertEqual(out["s1"]["side"], "SR")
        self.assertEqual(out["s1"]["side_color"], colorcode.DEFAULTS["stage_right"])

    def test_mixed_amps_give_none(self):
        out = colorcode.assign(self.model(amp("AMP-SR-1", "s1"), amp("AMP-SL-1", "s1")))
        self.assertIsNone(out["s1"]["side"])

    def test_name_wins(self):
        out = colorcode.assign(self.model(amp("AMP-SR-1", "s2")))
        self.assertEqual(out["s2"]["side"], "SL")


if __name__ == "__main__":
    unittest.main()
