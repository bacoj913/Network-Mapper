"""Scan pacing (#34): the discovery sweeps (the switch search, ping sweeps, the Glensound
probe) send at most RATE packets a second in all, in bursts of at most BURST, however many
threads send. A device or switch on a busy show network then sees a steady trickle rather
than a burst from 64 threads at once. Reading a known device (an SNMP walk of a switch, a
Dante device's settings) is not paced.

    from . import pacing
    pacing.pace()          # before each discovery packet

The limit is a generic cell rate: each packet is due one interval (1 / RATE) after the one
before, with up to BURST packets early. The native core (rust/nm_core) does the same with a
wait that ends on time (an operating system's sleep can overshoot by milliseconds, notably on
Windows); without it, Pacer below is used."""

import threading
import time

RATE = 100.0  # packets a second, all discovery sweeps together
BURST = 10  # packets that may go at once after a pause


class Pacer:
    """At most `rate` calls a second (bursts of `burst`), for any number of threads."""

    def __init__(self, rate=RATE, burst=BURST, clock=time.monotonic, sleep=time.sleep):
        self.interval = 1.0 / rate
        self.tolerance = self.interval * max(0, burst - 1)
        self.due = 0.0  # when the next packet is due without a burst
        self.lock = threading.Lock()
        self.clock, self.sleep = clock, sleep

    def wait(self):
        """Wait until the next packet may go."""
        with self.lock:
            now = self.clock()
            due = max(self.due, now)
            self.due = due + self.interval
            delay = due - self.tolerance - now
        if delay > 1e-6:  # (not a rounding remainder)
            self.sleep(delay)


try:
    from nm_core import Pacer as _NativePacer  # (the native core: rust/nm_core)
except ImportError:
    _NativePacer = None


def make(rate=RATE, burst=BURST):
    """A pacer: the native one when the native core is installed."""
    return (_NativePacer or Pacer)(rate, burst)


_SCAN = make()


def pace():
    """Wait for the next discovery packet's turn."""
    _SCAN.wait()


def set_rate(rate=RATE, burst=BURST):
    """Change the limit (packets a second, burst)."""
    global _SCAN
    _SCAN = make(rate, burst)
