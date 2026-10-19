"""Ping Times (View → Map Overlays): each device's response time and lost replies, from one
ping every few seconds. Ping can't measure a device's traffic (that never passes this
computer on a switched network: the switches' counters show it); it shows whether a device
answers, and how quickly. One small packet per device per round, a few at a time: nothing an
audio network notices.
"""

import concurrent.futures
import threading
import time
import zlib

INTERVAL = 10.0  # seconds between rounds
KEEP = 10  # replies remembered per device, for its loss
WORKERS = 16
SLOW_MS = 20.0  # slower than this on a LAN: worth a look
STOPPED_AFTER = 3  # pings missed in a row by a device that was answering: an error


def ping_once(ip, timeout=1.5):
    """One ping with the computer's own ping: milliseconds, or None for no reply."""
    from . import engine
    ok, text = engine.ping(ip, count=1, timeout=timeout + 1)
    if not ok:
        return None
    try:
        # engine.ping says "1 of 1 answered · 0.4 ms average, ...": the time after the "·".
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


def stopped(replies, misses=STOPPED_AFTER):
    """True if a device that was answering has missed its last `misses` pings (one that has
    never answered isn't counted: many devices don't)."""
    return len(replies) >= misses and all(r is None for r in replies[-misses:]) and \
        any(r is not None for r in replies)


def text(ms, loss):
    """(what to show, how bad: None / "warning" / "error") for a row: "0.4 ms", "3 ms · 20%
    lost", "no reply"."""
    if ms is None:
        # Never answered: many devices don't (Windows' firewall, a phone asleep, Wi-Fi that
        # keeps its clients apart), so it's quiet. Stopped answering: that's the red one.
        return "no reply", None if loss >= 1 else "error"
    shown = "%.1f ms" % ms if ms < 10 else "%d ms" % round(ms)
    if loss:
        return "%s · %d%% lost" % (shown, round(loss * 100)), "warning"
    return shown, "warning" if ms > SLOW_MS else None


def demo_replies(model, rounds=KEEP):
    """Made-up replies for the demo network (it isn't really there to ping): quick, with one
    amplifier dropping some, and its 100 Mb/s recorder slower."""
    out = {}
    for d in model.get("devices", []):
        if not d.get("ips") or d["kind"] == "self":
            continue
        # A steady time for each device, from its name: 0.2 to 1 ms.
        seed = zlib.crc32(d["name"].encode()) % 40
        ms = 0.2 + seed / 50
        if d["name"] == "RECORD-PC":
            ms = 24.0
        replies = [ms] * rounds
        if d["name"] == "AMP-FILL":
            replies[3] = replies[7] = None
        out[d["ips"][0]] = replies
    return out


class Pinger:
    """Pings a list of addresses round after round, in a thread of its own, while on."""

    def __init__(self, ping=ping_once, interval=INTERVAL):
        """Not pinging yet. `ping(ip)` gives milliseconds or None (tests pass a fake one)."""
        self.ping = ping
        self.interval = interval
        self.lock = threading.Lock()
        self.targets = []
        self.replies = {}  # IP -> [ms or None, ...] (the latest last)
        self.running = False
        self.wake = threading.Event()

    def watch(self, ips):
        """Ping these from the next round (the map's devices, as it changes)."""
        targets = list(dict.fromkeys(ip for ip in ips if ip))
        with self.lock:
            if targets == self.targets:
                return  # the same devices: the rounds go on as they were
            new = set(targets) - set(self.targets)
            self.targets = targets
            self.replies = {ip: r for ip, r in self.replies.items() if ip in self.targets}
        if new:
            self.wake.set()  # devices not pinged yet: a round now

    def start(self):
        """Start the rounds in a background thread, the first one at once (does nothing if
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
        except Exception:  # no ping command, a bad address: no reply
            return None

    def _run(self):
        """Round after round until stopped: the next one `interval` after this one started, or
        sooner when wake is set (new devices to ping, or stopping)."""
        while self.running:
            self.wake.clear()
            started = time.monotonic()
            self.round()
            self.wake.wait(max(0.5, self.interval - (time.monotonic() - started)))
