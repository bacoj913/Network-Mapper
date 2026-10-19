"""The Internet node (View → Internet): this network's way out, above its router.

    public IP and provider  asked once a scan from ipinfo.io (one HTTPS request; nothing about
                            the network is sent), or ip-api.com if that fails
    response time and loss  a ping to two well-known public resolvers every 10 s
    down / back up          when neither has answered three times running, and when one does
                            again: into the Log
"""

import json
import threading
import time
import urllib.request

from . import pinger

TARGETS = ("1.1.1.1", "8.8.8.8")  # Cloudflare's and Google's resolvers: up when the internet is
INTERVAL = 10.0
DOWN_AFTER = 3  # rounds with no answer from either
INFO_URL = "https://ipinfo.io/json"
FALLBACK_URL = "http://ip-api.com/json/?fields=status,query,isp,org,city,countryCode"


def _get_json(url, timeout):
    """A small JSON answer from `url`."""
    request = urllib.request.Request(url, headers={"Accept": "application/json",
                                                   "User-Agent": "NetworkMapper"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read() or b"{}")


def _from_ipinfo(data):
    """ipinfo.io's answer as {"ip", "isp", "place"}. Its "org" is "AS13335 Cloudflare,
    Inc.": the provider without its AS number."""
    org = data.get("org") or ""
    parts = org.split(" ", 1)
    isp = parts[1] if len(parts) == 2 and parts[0].upper().startswith("AS") else org
    place = ", ".join(x for x in (data.get("city"), data.get("country")) if x)
    return {"ip": data.get("ip") or "", "isp": isp, "place": place}


def _from_ip_api(data):
    """ip-api.com's answer as {"ip", "isp", "place"}."""
    if data.get("status") not in (None, "success"):
        return {}
    place = ", ".join(x for x in (data.get("city"), data.get("countryCode")) if x)
    return {"ip": data.get("query") or "", "isp": data.get("isp") or data.get("org") or "",
            "place": place}


def public_info(timeout=4.0, fetch=None):
    """{"ip", "isp", "place"} for this network's internet connection, or {} offline. From
    ipinfo.io over HTTPS; if that fails (a Python without its certificates installed, say,
    which can't check HTTPS), from ip-api.com over plain HTTP instead. Either is one small
    request that tells the service only this network's public address."""
    sources = [(fetch, _from_ipinfo)] if fetch else [
        (lambda: _get_json(INFO_URL, timeout), _from_ipinfo),
        (lambda: _get_json(FALLBACK_URL, timeout), _from_ip_api)]
    for get, read in sources:
        try:
            info = read(get())
        except Exception:  # offline, blocked, a captive portal: try the next, else not known
            continue
        if info.get("ip") or info.get("isp"):
            return info
    return {}


DEMO = {"ip": "203.0.113.45", "isp": "Venue Fibre", "place": "Demo City, GB",
        "ms": 9.4, "loss": 0.0, "up": True}


class WanWatch:
    """Whether the internet answers, and how quickly, round after round, in its own thread."""

    def __init__(self, ping=pinger.ping_once, interval=INTERVAL):
        """Not watching yet. `ping(ip)` gives milliseconds or None (tests pass a fake one)."""
        self.ping = ping
        self.interval = interval
        self.lock = threading.Lock()
        self.replies = []  # the best time each round (ms, or None: neither answered)
        self.misses = 0
        self.up = None  # unknown until the first round
        self.events = []  # (severity, text): the window takes them
        self.info = {}
        self.running = False
        self.wake = threading.Event()

    def start(self, lookup=True):
        """Start the rounds in a background thread; `lookup`: also ask for the public IP first."""
        if self.running:
            return
        self.running = True
        threading.Thread(target=self._run, args=(lookup,), daemon=True).start()

    def stop(self):
        """Stop after the round in progress."""
        self.running = False
        self.wake.set()

    def refresh_info(self):
        """Ask for the public IP and provider again (each scan)."""
        threading.Thread(target=lambda: self._set_info(public_info()), daemon=True).start()

    def _set_info(self, info):
        """Keep the public IP and provider just looked up (unless the lookup found nothing)."""
        with self.lock:
            self.info = info or self.info

    def round(self):
        """Ping each target once and keep the quicker reply; log the internet going down (after
        DOWN_AFTER silent rounds) or coming back."""
        times = [t for t in (self.ping(ip) for ip in TARGETS) if t is not None]
        best = min(times) if times else None
        with self.lock:
            self.replies = (self.replies + [best])[-pinger.KEEP:]
            if best is None:
                self.misses += 1
                if self.misses >= DOWN_AFTER and self.up is not False:
                    self.up = False
                    self.events.append(("error", "Internet down: no answer from %s for %d s"
                                        % (" or ".join(TARGETS), DOWN_AFTER * self.interval)))
            else:
                self.misses = 0
                if self.up is False:
                    self.events.append(("ok", "Internet back (%.0f ms)" % best))
                self.up = True

    def state(self):
        """{"ip", "isp", "place", "ms", "loss", "up"}: what the Internet node shows."""
        with self.lock:
            ms, loss, _ = pinger.summary(self.replies)
            return dict(self.info, ms=ms, loss=loss, up=self.up)

    def take_events(self):
        """The events since last asked, [(severity, text)], for the window's Log."""
        with self.lock:
            events, self.events = self.events, []
            return events

    def _run(self, lookup):
        """Round after round until stopped, every `interval` seconds."""
        if lookup:
            self._set_info(public_info())
        while self.running:
            started = time.monotonic()
            self.round()
            self.wake.wait(max(0.5, self.interval - (time.monotonic() - started)))
            self.wake.clear()
