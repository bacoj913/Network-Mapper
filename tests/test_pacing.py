"""Scan pacing (pacing.py): bursts up to BURST, then one packet per interval, from any number
of threads."""

import os
import sys
import threading
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from dante_mapper import pacing  # noqa: E402


class FakeClock:
    def __init__(self):
        self.now = 100.0
        self.slept = []

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(round(seconds, 6))


class PacerTest(unittest.TestCase):
    def test_burst_then_steady(self):
        c = FakeClock()
        p = pacing.Pacer(rate=100, burst=3, clock=c.clock, sleep=c.sleep)
        for _ in range(6):
            p.wait()
        # Three at once, then each one interval (10 ms) after the one before.
        self.assertEqual(c.slept, [0.01, 0.02, 0.03])

    def test_pause_refills(self):
        c = FakeClock()
        p = pacing.Pacer(rate=100, burst=2, clock=c.clock, sleep=c.sleep)
        p.wait(), p.wait(), p.wait()
        c.now += 1.0  # (a second without packets: a full burst again)
        p.wait(), p.wait()
        self.assertEqual(c.slept, [0.01])

    def test_threads(self):
        """Many threads together keep to the rate (a real clock)."""
        p = pacing.Pacer(rate=200, burst=5)
        import time
        start = time.monotonic()
        threads = [threading.Thread(target=lambda: [p.wait() for _ in range(5)])
                   for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        # 40 packets, 5 at once: at least 35 intervals of 5 ms.
        self.assertGreaterEqual(time.monotonic() - start, 0.17)

    def test_module(self):
        pacing.set_rate(1000, 50)
        try:
            pacing.pace()
        finally:
            pacing.set_rate()
        self.assertAlmostEqual(pacing._SCAN.interval, 1 / pacing.RATE)


@unittest.skipUnless(pacing._NativePacer, "the native core (rust/nm_core) is not installed")
class NativeTest(unittest.TestCase):
    def test_same_limit(self):
        import time
        p = pacing._NativePacer(200, 5)
        self.assertAlmostEqual(p.interval, 0.005)
        start = time.monotonic()
        threads = [threading.Thread(target=lambda: [p.wait() for _ in range(5)])
                   for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        elapsed = time.monotonic() - start
        self.assertGreaterEqual(elapsed, 0.17)  # (35 intervals of 5 ms)
        self.assertLess(elapsed, 0.5)
        self.assertIs(type(pacing.make()), pacing._NativePacer)
        with self.assertRaises(ValueError):
            pacing._NativePacer(0, 1)


if __name__ == "__main__":
    unittest.main()
