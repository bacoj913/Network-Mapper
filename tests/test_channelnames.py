"""Amplifier channel names: edited in Config (kept by MAC address), else the amplifier's."""
import importlib.util
import os
import tempfile
import unittest


@unittest.skipUnless(importlib.util.find_spec("PySide6"), "needs PySide6")
class ChannelNamesTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QSettings
        cls.settings = QSettings(os.path.join(tempfile.mkdtemp(), "t.ini"), QSettings.IniFormat)

    def setUp(self):
        self.settings.clear()
        self.d = {"macs": ["02:00:00:00:00:01"],
                  "unica": {"controls": {"outputs": [{"index": 1, "name": "LF A"},
                                                     {"index": 2, "name": ""}]}},
                  "rx_channels": [{"number": 1, "name": "IN 1"}, {"number": 2, "name": "IN 2"}]}

    def test_amp_first(self):
        from dante_mapper.gui import channelnames as C
        self.assertEqual(C.names(self.d, self.settings),
                         {"in": {1: "IN 1", 2: "IN 2"}, "out": {1: "LF A"}})

    def test_edited_over_amp(self):
        from dante_mapper.gui import channelnames as C
        C.rename(self.d, "out", 1, "MAIN L", self.settings)
        C.rename(self.d, "in", 2, "SUB FEED", self.settings)
        shown = C.names(self.d, self.settings)
        self.assertEqual(shown["out"][1], "MAIN L")
        self.assertEqual(shown["in"], {1: "IN 1", 2: "SUB FEED"})
        C.rename(self.d, "out", 1, "", self.settings)  # (back to the amplifier's own)
        self.assertEqual(C.names(self.d, self.settings)["out"][1], "LF A")

    def test_apply(self):
        from dante_mapper.gui import channelnames as C
        reading = {"outputs": [{"index": 1}, {"index": 2}],
                   "meters": {"inputs": [None] * 4}}
        shown = C.apply(self.d, reading, self.settings)
        self.assertEqual([o["name"] for o in shown["outputs"]], ["LF A", ""])
        self.assertEqual(shown["input_names"], ["IN 1", "IN 2", "", ""])


@unittest.skipUnless(importlib.util.find_spec("PySide6"), "needs PySide6")
class SubscribedInputs(unittest.TestCase):
    def test_source_shown_as_channel_at_device(self):
        from dante_mapper.gui import channelnames
        d = {"name": "AMP-1", "rx_channels": [
            {"number": 1, "name": "IN 1", "tx_channel": "01", "tx_device": "DANTE-TX"},
            {"number": 2, "name": "IN 2"},
            {"number": 3, "name": "IN 3", "tx_channel": "05", "tx_device": "."}]}
        self.assertEqual(channelnames.dante_inputs(d),
                         {1: "01@DANTE-TX", 2: "IN 2", 3: "05@AMP-1"})


if __name__ == "__main__":
    unittest.main()
