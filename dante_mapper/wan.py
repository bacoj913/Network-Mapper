"""The Internet node (View → Internet): this network's WAN connection, above its router.

    public IP and ISP       requested once per scan from ipinfo.io (one HTTPS request; no
                            information about the network is sent), or ip-api.com if that fails
    response time and loss  a ping to two well-known public resolvers every 10 s
    down / back up          logged when neither has answered three times in a row, and when
                            one answers again
"""

import json
import threading
import time
import urllib.request

from . import pinger

TARGETS = ("1.1.1.1", "8.8.8.8")  # Cloudflare's and Google's resolvers: up when the Internet is
INTERVAL = 10.0
DOWN_AFTER = 3  # consecutive rounds with no answer from either target
INFO_URL = "https://ipinfo.io/json"
FALLBACK_URL = "http://ip-api.com/json/?fields=status,query,isp,org,city,countryCode"


def _get_json(url, timeout):
    """The (small) JSON response from `url`."""
    request = urllib.request.Request(url, headers={"Accept": "application/json",
                                                   "User-Agent": "NetworkMapper"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read() or b"{}")


def _from_ipinfo(data):
    """ipinfo.io's response as {"ip", "isp", "place"}. Its "org" is, for example, "AS13335
    Cloudflare, Inc."; the ISP is that without the AS number."""
    org = data.get("org") or ""
    parts = org.split(" ", 1)
    isp = parts[1] if len(parts) == 2 and parts[0].upper().startswith("AS") else org
    place = ", ".join(x for x in (data.get("city"), data.get("country")) if x)
    return {"ip": data.get("ip") or "", "isp": isp, "place": place}


def _from_ip_api(data):
    """ip-api.com's response as {"ip", "isp", "place"}."""
    if data.get("status") not in (None, "success"):
        return {}
    place = ", ".join(x for x in (data.get("city"), data.get("countryCode")) if x)
    return {"ip": data.get("query") or "", "isp": data.get("isp") or data.get("org") or "",
            "place": place}


def public_info(timeout=4.0, fetch=None):
    """{"ip", "isp", "place"} for this network's Internet connection, or {} when offline. From
    ipinfo.io over HTTPS; if that fails (for example, a Python installation without its
    certificates, which cannot verify HTTPS), from ip-api.com over plain HTTP instead. Either
    is one small request that discloses only this network's public address."""
    sources = [(fetch, _from_ipinfo)] if fetch else [
        (lambda: _get_json(INFO_URL, timeout), _from_ipinfo),
        (lambda: _get_json(FALLBACK_URL, timeout), _from_ip_api)]
    for get, read in sources:
        try:
            info = read(get())
        except Exception:  # offline, blocked or a captive portal: try the next source
            continue
        if info.get("ip") or info.get("isp"):
            return info
    return {}


DEMO = {"ip": "203.0.113.45", "isp": "Demo ISP", "place": "Demo City, GB",
        "ms": 9.4, "loss": 0.0, "up": True}


class WanWatch:
    """Whether the Internet answers, and how quickly, measured in rounds on its own thread."""

    def __init__(self, ping=pinger.ping_once, interval=INTERVAL):
        """Not yet watching. `ping(ip)` returns milliseconds or None (tests pass a stub)."""
        self.ping = ping
        self.interval = interval
        self.lock = threading.Lock()
        self.replies = []  # the best time of each round (ms, or None when neither answered)
        self.misses = 0
        self.up = None  # unknown until the first round
        self.events = []  # (severity, text), collected by the window
        self.info = {}
        self.running = False
        self.wake = threading.Event()

    def start(self, lookup=True):
        """Start the rounds on a background thread; with `lookup`, request the public IP first."""
        if self.running:
            return
        self.running = True
        threading.Thread(target=self._run, args=(lookup,), daemon=True).start()

    def stop(self):
        """Stop after the round in progress."""
        self.running = False
        self.wake.set()

    def refresh_info(self):
        """Request the public IP and ISP again (on each scan)."""
        threading.Thread(target=lambda: self._set_info(public_info()), daemon=True).start()

    def _set_info(self, info):
        """Keep the public IP and ISP from the latest lookup (unless it found nothing)."""
        with self.lock:
            self.info = info or self.info

    def round(self):
        """Ping each target once and keep the faster reply; record the WAN going down (after
        DOWN_AFTER rounds without a reply) or coming back up."""
        times = [t for t in (self.ping(ip) for ip in TARGETS) if t is not None]
        best = min(times) if times else None
        with self.lock:
            self.replies = (self.replies + [best])[-pinger.KEEP:]
            if best is None:
                self.misses += 1
                if self.misses >= DOWN_AFTER and self.up is not False:
                    self.up = False
                    self.events.append(("error", "WAN down: no response from %s for %d s"
                                        % (" or ".join(TARGETS), DOWN_AFTER * self.interval)))
            else:
                self.misses = 0
                if self.up is False:
                    self.events.append(("ok", "WAN up again (%.0f ms)" % best))
                self.up = True

    def state(self):
        """{"ip", "isp", "place", "ms", "loss", "up"}: what the Internet node shows."""
        with self.lock:
            ms, loss, _ = pinger.summary(self.replies)
            return dict(self.info, ms=ms, loss=loss, up=self.up)

    def take_events(self):
        """The events since the previous call, [(severity, text)], for the window's Log."""
        with self.lock:
            events, self.events = self.events, []
            return events

    def _run(self, lookup):
        """Run rounds every `interval` seconds until stopped."""
        if lookup:
            self._set_info(public_info())
        while self.running:
            started = time.monotonic()
            self.round()
            self.wake.wait(max(0.5, self.interval - (time.monotonic() - started)))
            self.wake.clear()
