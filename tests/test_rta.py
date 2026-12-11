"""The RTA (rta.py, gui/rtaview.py): levels in dBFS, bands, channel names, the panel."""

import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from dante_mapper import rta  # noqa: E402

RATE = 48000
MODEL = {"devices": [
    {"name": "DVS-LAPTOP", "model": "Dante Virtual Soundcard", "rx_channels": [
        {"number": 1, "name": "01", "tx_device": "FOH-CONSOLE", "tx_channel": "Main L"},
        {"number": 2, "name": "02", "tx_device": "FOH-CONSOLE", "tx_channel": "Main R"},
        {"number": 3, "name": "03"}]},
    {"name": "AMP-1", "model": "X8", "rx_channels": [
        {"number": 1, "name": "In 1", "tx_device": "FOH-CONSOLE", "tx_channel": "Main R"}]}]}


def _feed(analyzer, x, block=2048):
    for i in range(0, len(x), block):
        analyzer.feed(x[i:i + block])


class LevelsTest(unittest.TestCase):
    def test_full_scale_sine_is_0_dbfs(self):
        """A full-scale 1 kHz sine reads 0 dBFS in the 1 kHz band; -20 dBFS at 100 Hz."""
        t = np.arange(RATE * 2) / RATE
        x = np.stack([np.sin(2 * np.pi * 1000 * t), 0.1 * np.sin(2 * np.pi * 100 * t)], 1)
        a = rta.Analyzer(RATE, 2)
        _feed(a, x)
        third = a.levels(0, "third")
        top = max(range(len(third)), key=lambda i: third[i])
        self.assertAlmostEqual(rta.centers("third")[top], 1000.0)
        self.assertAlmostEqual(third[top], 0.0, delta=0.2)
        self.assertAlmostEqual(max(a.levels(1, "sixth")), -20.0, delta=0.3)
        self.assertAlmostEqual(max(a.levels(0, "line")), 0.0, delta=0.3)

    def test_pink_noise_flat_in_thirds(self):
        """Pink noise reads within a few dB in every 1/3 octave band above 100 Hz."""
        rng = np.random.default_rng(1)
        w = rng.standard_normal(RATE * 4)
        f = np.fft.rfft(w)
        fr = np.fft.rfftfreq(len(w), 1 / RATE)
        f[1:] /= np.sqrt(fr[1:])
        f[0] = 0
        x = np.fft.irfft(f, len(w))
        a = rta.Analyzer(RATE, 1)
        _feed(a, (x / np.max(np.abs(x)) * 0.5).reshape(-1, 1))
        levels = [v for c, v in zip(rta.centers("third"), a.levels(0, "third")) if c > 100]
        self.assertLess(max(levels) - min(levels), 4.0)

    def test_nothing_before_a_spectrum(self):
        a = rta.Analyzer(RATE, 1)
        self.assertIsNone(a.levels(0, "third"))
        self.assertIsNone(a.levels(5, "third"))


class BandsTest(unittest.TestCase):
    def test_bands(self):
        """31 bands in 1/3 octave, 61 in 1/6, 20 Hz to 20 kHz; labels as an RTA has them."""
        self.assertEqual(len(rta.centers("third")), 31)
        self.assertEqual(len(rta.centers("sixth")), 61)
        self.assertEqual(len(rta.centers("line")), rta.LINE_POINTS)
        self.assertEqual([rta.label(f) for f in rta.centers("third")[:4]],
                         ["20", "25", "31.5", "40"])
        self.assertEqual(rta.label(rta.centers("third")[-1]), "20k")
        self.assertEqual(rta.label(2500), "2.5k")


class ChannelsTest(unittest.TestCase):
    def test_names(self):
        """Each channel: its number, DVS's channel name and what it receives."""
        names = rta.channel_names(MODEL, 4)
        self.assertEqual(names[0], "1 · 01 ← Main L@FOH-CONSOLE")
        self.assertEqual(names[2], "3 · 03")
        self.assertEqual(names[3], "4")

    def test_amp_sources(self):
        """An amp's channels: those on which DVS receives what the amp receives."""
        self.assertEqual(rta.channels_for(MODEL, MODEL["devices"][1]), [1])
        self.assertEqual(rta.channels_for({"devices": []}, MODEL["devices"][1]), [])


class PanelTest(unittest.TestCase):
    def test_panel(self):
        """The panel: overlaid in one graph, side by side in one each, an amp's only."""
        from PySide6.QtWidgets import QApplication
        from dante_mapper.gui import rtaview
        QApplication.instance() or QApplication([])
        panel = rtaview.RtaPanel()
        panel.set_model(MODEL)
        panel._choose(1, True)
        self.assertEqual(len(panel.graphs), 1)
        self.assertEqual(len(panel.graphs[0].channels), 2)
        panel.layout_box.setCurrentIndex(1)
        self.assertEqual(len(panel.graphs), 2)
        panel.set_only([1])
        self.assertEqual(panel.chosen, [1])
        self.assertEqual(len(panel.channel_menu.actions()), 1)
        graph = panel.graphs[0]
        graph.resize(400, 200)
        graph.set_levels({1: [-40.0] * 31})
        self.assertFalse(graph.grab().isNull())


if __name__ == "__main__":
    unittest.main()
