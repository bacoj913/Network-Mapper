"""The RTA (real-time analyzer): the spectrum of audio received by Dante Virtual Soundcard on
this computer, as 1/3 octave bands, 1/6 octave bands or a smoothed FFT line, in dBFS.

Levels: a full-scale sine reads 0 dBFS in its band (peak-referenced, as a console's meters);
pink noise reads the same in every 1/3 octave band. The spectrum is averaged over AVERAGE_S
(as an RTA's Slow response)."""

import importlib
import math
import re

try:
    import numpy as np
except ImportError:  # (the RTA off; the rest of the app runs without it)
    np = None

SIZE = 16384  # samples a spectrum is taken over (0.34 s at 48 kHz: 2.9 Hz resolution)
AVERAGE_S = 0.5  # s: the spectrum's average (an exponential average, as an RTA's Slow)
FLOOR = -100.0  # dBFS: the lowest level shown
LOW, HIGH = 20.0, 20000.0  # Hz: the range shown
LINE_POINTS = 240  # points along the FFT line (log spaced)
LINE_SMOOTH = 1 / 12  # octave: the FFT line's smoothing
# The displays: 1/3 octave bands, 1/6 octave bands, the FFT line.
DISPLAYS = (("third", "1/3 Octave"), ("sixth", "1/6 Octave"), ("line", "FFT Line"))
# Dante Virtual Soundcard (or Dante Via) by its model or name.
SOFTWARE_DANTE = re.compile(r"virtual soundcard|dante via|\bdvs\b", re.I)


NO_NUMPY = "The RTA needs numpy and PySide6-Addons: run pip install -r requirements.txt"


def available():
    """Whether the RTA can run (numpy and Qt's audio input installed)."""
    if np is None:
        return False
    try:
        importlib.import_module("PySide6.QtMultimedia")
    except ImportError:
        return False
    return True


def centers(display):
    """The band centers (Hz) for 1/3 or 1/6 octave bands (base 2, from 1 kHz), 20 Hz to
    20 kHz; for the FFT line, LINE_POINTS log-spaced frequencies."""
    if display == "line":
        step = math.log(HIGH / LOW) / (LINE_POINTS - 1)
        return [LOW * math.exp(i * step) for i in range(LINE_POINTS)]
    per = 3 if display == "third" else 6
    out = []
    for k in range(-40 * per // 3, 40):
        f = 1000.0 * 2 ** (k / per)
        if LOW / 2 ** (0.5 / per) <= f <= HIGH * 2 ** (0.5 / per):
            out.append(f)
    return out


def label(f):
    """A frequency as an RTA labels it: 31.5, 63, 125, 1k, 2.5k, 16k."""
    nominal = (16, 20, 25, 31.5, 40, 50, 63, 80, 100, 125, 160, 200, 250, 315, 400, 500, 630,
               800, 1000, 1250, 1600, 2000, 2500, 3150, 4000, 5000, 6300, 8000, 10000, 12500,
               16000, 20000)
    f = min(nominal, key=lambda n: abs(math.log(n / f)))
    if f >= 1000:
        k = f / 1000
        return "%gk" % (round(k, 1) if k < 10 else round(k))
    return "%g" % f


def db(power):
    """Power (mean square, relative to full scale) as dBFS: a full-scale sine is 0."""
    return max(FLOOR, 10 * math.log10(max(2 * power, 1e-30)))


class Analyzer:
    """Each channel's spectrum, from blocks of samples as they arrive (feed)."""

    def __init__(self, rate, channels, size=SIZE):
        self.rate, self.channels, self.size = rate, channels, size
        self.buffer = np.zeros((size, channels), dtype=np.float32)
        self.filled = 0  # samples in the buffer (until it is full once)
        self.new = 0  # samples since the last spectrum
        self.window = np.hanning(size).astype(np.float32)
        # (Parseval: each bin's power as mean square, a Hann window's energy taken out)
        self.scale = 2.0 / (size * float(np.sum(self.window ** 2)))
        self.power = None  # (bins, channels): the averaged power spectrum
        self.freqs = np.fft.rfftfreq(size, 1.0 / rate)
        self._bands = {}

    def feed(self, samples):
        """Take `samples` (frames x channels, floats -1 to 1). A spectrum is taken every
        quarter of SIZE (75 % overlap)."""
        samples = np.asarray(samples, dtype=np.float32)
        if samples.ndim == 1:
            samples = samples.reshape(-1, self.channels)
        n = len(samples)
        if n >= self.size:
            self.buffer[:] = samples[-self.size:]
        else:
            self.buffer = np.roll(self.buffer, -n, axis=0)
            self.buffer[-n:] = samples
        self.filled = min(self.size, self.filled + n)
        self.new += n
        if self.filled == self.size and self.new >= self.size // 4:
            self._spectrum(self.new)
            self.new = 0

    def _spectrum(self, step):
        spectrum = np.fft.rfft(self.buffer * self.window[:, None], axis=0)
        power = (np.abs(spectrum) ** 2) * self.scale
        power[0] *= 0.5  # (DC and Nyquist are not doubled)
        power[-1] *= 0.5
        if self.power is None:
            self.power = power
        else:  # (the exponential average: AVERAGE_S long, whatever the step)
            keep = math.exp(-step / (self.rate * AVERAGE_S))
            self.power = keep * self.power + (1 - keep) * power

    def levels(self, channel, display):
        """A channel's spectrum for a display: a level (dBFS) at each of centers(display),
        or None before the first spectrum."""
        if self.power is None or not 0 <= channel < self.channels:
            return None
        power = self.power[:, channel]
        return [db(float(np.sum(power[lo:hi]))) for lo, hi in self._edges(display)]

    def _edges(self, display):
        """Each point's bins: [first, last + 1) for its band (the line: LINE_SMOOTH wide)."""
        if display not in self._bands:
            half = 0.5 / 3 if display == "third" else 0.5 / 6 if display == "sixth" \
                else LINE_SMOOTH / 2
            rows = []
            for f in centers(display):
                lo = int(np.searchsorted(self.freqs, f * 2 ** -half))
                hi = int(np.searchsorted(self.freqs, f * 2 ** half))
                if hi <= lo:  # (narrower than a bin: the nearest bin)
                    lo = int(np.argmin(np.abs(self.freqs - f)))
                    hi = lo + 1
                rows.append((lo, hi))
            self._bands[display] = np.array(rows, dtype=np.int64)
        return self._bands[display]


def dvs_device(model):
    """Dante Virtual Soundcard on this computer, as the scan found it (its receive channels),
    or None."""
    found = [d for d in (model or {}).get("devices") or []
             if d.get("rx_channels") and SOFTWARE_DANTE.search(
                 " ".join(str(d.get(k) or "") for k in ("model", "name", "product")))]
    mine = [d for d in found if d.get("local") or d.get("self") or d.get("on_this_computer")]
    return (mine or found or [None])[0]


def channel_names(model, count):
    """A name for each of `count` input channels: its number, then what DVS receives on it
    ("3 · AMP-L ← Out 3@FOH-CONSOLE"), from the scan's view of Dante Virtual Soundcard."""
    names = ["%d" % (n + 1) for n in range(count)]
    dvs = dvs_device(model)
    for ch in (dvs or {}).get("rx_channels") or []:
        n = (ch.get("number") or 0) - 1
        if 0 <= n < count:
            text = "%d · %s" % (n + 1, ch.get("name") or n + 1)
            if ch.get("tx_device"):
                text += " ← %s@%s" % (ch.get("tx_channel") or "?", ch["tx_device"])
            names[n] = text
    return names


def channels_for(model, device):
    """The input channels (0-based) on which DVS receives what `device` (an amp) receives:
    the same transmit channel subscribed on both."""
    sources = {((ch.get("tx_device") or "").lower(), (ch.get("tx_channel") or "").lower())
               for ch in (device or {}).get("rx_channels") or [] if ch.get("tx_device")}
    dvs = dvs_device(model)
    out = []
    for ch in (dvs or {}).get("rx_channels") or []:
        key = ((ch.get("tx_device") or "").lower(), (ch.get("tx_channel") or "").lower())
        if ch.get("tx_device") and key in sources and ch.get("number"):
            out.append(ch["number"] - 1)
    return sorted(set(out))
