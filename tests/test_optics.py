"""SFP modules' wavelength and latch colour, from how the switch describes them."""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from dante_mapper.switchconfig import optic  # noqa: E402


class OpticTest(unittest.TestCase):
    """switchconfig.optic reads a module's description."""

    def test_bidi_pair(self):
        """A one-fibre bidirectional pair: the end sending 1310 nm is blue, the other
        (1490 or 1550 nm) yellow."""
        up = optic("1000BASE-BX10-U SFP 1310nm")
        self.assertEqual((up["wavelength"], up["colour"], up["bidi"]), (1310, "blue", True))
        self.assertEqual(optic("1000BASE-BX10-D SFP")["colour"], "yellow")
        self.assertEqual(optic("1000BASE-BX-D 1490nm")["colour"], "yellow")
        self.assertEqual(optic("SFP BiDi TX1550/RX1310")["wavelength"], 1550)

    def test_other_modules(self):
        """Multimode black; long-reach single-mode blue; CWDM by wavelength; ports and other
        parts are not optics."""
        self.assertEqual(optic("1000BASE-SX SFP")["colour"], "black")
        self.assertEqual(optic("1000BASE-SX SFP")["fibre"], "multimode")
        self.assertEqual(optic("10GBASE-LR SFP+")["colour"], "blue")
        self.assertEqual(optic("CWDM SFP 1570nm")["colour"], "orange")
        self.assertIsNone(optic("Gi1/0/1"))
        self.assertIsNone(optic("Power supply 1"))


if __name__ == "__main__":
    unittest.main()
