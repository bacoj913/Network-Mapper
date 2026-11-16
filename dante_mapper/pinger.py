"""Ping Times (Map → Map Overlays): each device's response time and lost replies, from one
ping every few seconds. Ping cannot measure a device's traffic (on a switched network that
traffic never passes this computer; the switches' counters show it); it shows whether a device
answers, and how quickly. Each round sends one small packet per device, a few at a time, which
has no noticeable effect on an audio network.
"""

import concurrent.futures
import threading
import time
import zlib

INTERVAL = 10.0  # seconds between rounds
KEEP = 10  # replies kept per device, from which its loss is calculated
WORKERS = 16
SLOW_MS = 20.0  # on a LAN, a slower reply than this merits a warning


def ping_once(ip, timeout=1.5):
    """One ping with the system's ping command: the time in milliseconds, or None for no reply."""
    from . import engine
    ok, text = engine.ping(ip, count=1, timeout=timeout + 1)
    if not ok:
        return None
    try:
        # engine.ping reports "1 of 1 answered · 0.4 ms average, ...": take the time after the "·".
        return float(text.split("·")[1].split("ms")[0])
    except (IndexError, ValueError):
        return None


def summary(replies):
    """(last ms or None, loss as a fraction, replies counted) from a device's recent replies
    (each ms, or None for a lost one)."""
    if not replies:
        return None, 0.0, 0
    lost = sum(1 for r in replies if r is None)
    return replies[-1], lost / len(replies), len(replies)


def text(ms, loss):
    """(text, severity: None / "warning" / "error") for a row: "0.4 ms", "3 ms · 20% lost",
    "no reply"."""
    if ms is None:
        # A device that has never answered is not flagged, because many devices do not (the
        # Windows firewall, a sleeping phone, Wi-Fi client isolation). One that has stopped
        # answering is an error.
        return "no reply", None if loss >= 1 else "error"
    shown = "%.1f ms" % ms if ms < 10 else "%d ms" % round(ms)
    if loss:
        return "%s · %d%% lost" % (shown, round(loss * 100)), "warning"
    return shown, "warning" if ms > SLOW_MS else None


def demo_replies(model, rounds=KEEP):
    """Simulated replies for the demo network, which cannot actually be pinged: fast, except that
    one amplifier drops some and the 100 Mb/s recorder is slower."""
    out = {}
    for d in model.get("devices", []):
        if not d.get("ips") or d["kind"] == "self":
            continue
        # A constant time for each device, derived from its name: 0.2 to 1 ms.
        seed = zlib.crc32(d["name"].encode()) % 40
        ms = 0.2 + seed / 50
        if d["name"] == "RECORD-PC":
            ms = 24.0
        replies = [ms] * rounds
        if d["name"] == "AMP-FILL":
            replies[3] = replies[7] = None
        for ip in d["ips"]:
            out.setdefault(ip, replies)
    return out


class Pinger:
    """Pings a list of addresses in repeated rounds, on its own thread, while running."""

    def __init__(self, ping=ping_once, interval=INTERVAL):
        """Not yet pinging. `ping(ip)` returns milliseconds or None (tests pass a stub)."""
        self.ping = ping
        self.interval = interval
        self.lock = threading.Lock()
        self.targets = []
        self.replies = {}  # IP -> [ms or None, ...] (the latest last)
        self.running = False
        self.wake = threading.Event()

    def watch(self, ips):
        """Ping these addresses from the next round on (the map's devices, as the map changes)."""
        targets = list(dict.fromkeys(ip for ip in ips if ip))
        with self.lock:
            if targets == self.targets:
                return  # the same devices: the rounds continue unchanged
            new = set(targets) - set(self.targets)
            self.targets = targets
            self.replies = {ip: r for ip, r in self.replies.items() if ip in self.targets}
        if new:
            self.wake.set()  # devices not yet pinged: start a round now

    def start(self):
        """Start the rounds on a background thread, the first one immediately (no effect if already
        running)."""
        if self.running:
            return
        self.running = True
        self.wake.set()
        threading.Thread(target=self._run, daemon=True).start()

    def stop(self):
        """Stop after the round in progress."""
        self.running = False
        self.wake.set()

    def snapshot(self):
        """A copy of every target's recent replies: {IP: [ms or None, ...]}."""
        with self.lock:
            return {ip: list(r) for ip, r in self.replies.items()}

    def round(self):
        """Ping every target once (a few at a time), and remember the replies."""
        with self.lock:
            targets = list(self.targets)
        if not targets:
            return
        with concurrent.futures.ThreadPoolExecutor(max_workers=WORKERS) as pool:
            results = dict(zip(targets, pool.map(self._safe_ping, targets)))
        with self.lock:
            for ip, ms in results.items():
                if ip in self.targets:
                    self.replies[ip] = (self.replies.get(ip, []) + [ms])[-KEEP:]

    def _safe_ping(self, ip):
        """Ping one address; any failure counts as no reply. Skipped (None) once stopped."""
        if not self.running:
            return None
        try:
            return self.ping(ip)
        except Exception:  # no ping command or an invalid address: no reply
            return None

    def _run(self):
        """Run rounds until stopped: each starts `interval` seconds after the previous one started,
        or sooner when `wake` is set (new devices to ping, or stopping)."""
        while self.running:
            self.wake.clear()
            started = time.monotonic()
            self.round()
            self.wake.wait(max(0.5, self.interval - (time.monotonic() - started)))
