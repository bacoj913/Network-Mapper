"""The RTA (real-time analyzer) of audio received by Dante Virtual Soundcard on this
computer: each channel's spectrum in octave bands (1/1 to 1/24) or as a smoothed FFT line, its
level over time, a spectrograph, and the transfer function (magnitude and coherence) of a
measurement channel against a reference channel.

Levels: a full-scale sine reads 0 dBFS in its band (peak-referenced, as a console's meters);
pink noise reads the same in every 1/3 octave band. The spectrum is averaged over AVERAGE_S
(as an RTA's Slow response); the transfer function over TRANSFER_S."""

import collections
import importlib
import math
import re
import time

try:
    import numpy as np
except ImportError:  # (the RTA off; the rest of the app runs without it)
    np = None

SIZE = 16384  # samples a spectrum is taken over (0.34 s at 48 kHz: 2.9 Hz resolution)
AVERAGE_S = 0.5  # s: the spectrum's average (an exponential average, as an RTA's Slow)
TRANSFER_S = 2.0  # s: the transfer function's average (longer: a steadier coherence)
FLOOR = -100.0  # dBFS: the lowest level shown
LOW, HIGH = 20.0, 20000.0  # Hz: the range shown
LINE_POINTS = 240  # points along the FFT line (log spaced)
LINE_SMOOTH = 1 / 12  # octave: the FFT line's smoothing
# The resolutions (bands per octave; the FFT line: LINE_POINTS points, 1/12 octave smoothed).
DISPLAYS = (("octave", "1/1 Octave"), ("third", "1/3 Octave"), ("sixth", "1/6 Octave"),
            ("twelfth", "1/12 Octave"), ("24th", "1/24 Octave"), ("line", "FFT Line"))
PER_OCTAVE = {"octave": 1, "third": 3, "sixth": 6, "twelfth": 12, "24th": 24}
LEVEL_EVERY = 0.05  # s between the level timeline's points
LEVEL_S = 60.0  # s of level kept (the timeline)
SPECTRO_S = 20.0  # s of spectra kept (the spectrograph)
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
    """The band centers (Hz) for 1/n octave bands (base 2, from 1 kHz), 20 Hz to 20 kHz; for
    the FFT line, LINE_POINTS log-spaced frequencies."""
    if display == "line":
        step = math.log(HIGH / LOW) / (LINE_POINTS - 1)
        return [LOW * math.exp(i * step) for i in range(LINE_POINTS)]
    per = PER_OCTAVE.get(display, 3)
    out = []
    for k in range(-10 * per, 5 * per + 1):
        f = 1000.0 * 2 ** (k / per)
        if LOW / 2 ** (0.5 / per) <= f <= HIGH * 2 ** (0.5 / per):
            out.append(f)
    return out


def width(display):
    """A band's width in octaves (the FFT line: its smoothing)."""
    return 1.0 / PER_OCTAVE[display] if display in PER_OCTAVE else LINE_SMOOTH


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
    """Each channel's spectrum, level history and spectra history, and one pair's transfer
    function, from blocks of samples as they arrive (feed)."""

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
        # The level timeline: (time, [dBFS of each channel]) every LEVEL_EVERY s.
        self.level_history = collections.deque(maxlen=int(LEVEL_S / LEVEL_EVERY))
        self._square = np.zeros(channels, dtype=np.float64)  # (since the last point)
        self._counted = 0
        # The spectrograph: (time, [channels x LINE_POINTS] dBFS, float16) at each spectrum.
        self.spectra = collections.deque(maxlen=int(SPECTRO_S * rate / (size // 4)) + 1)
        # The transfer function of one pair (set_pair): its averaged cross spectra.
        self.pair = None  # (reference, measurement) channels
        self.delay = None  # samples the measurement is behind the reference (None: find it)
        self.gxx = self.gyy = self.gxy = None

    def feed(self, samples):
        """Take `samples` (frames x channels, floats -1 to 1). A spectrum is taken every
        quarter of SIZE (75 % overlap)."""
        samples = np.asarray(samples, dtype=np.float32)
        if samples.ndim == 1:
            samples = samples.reshape(-1, self.channels)
        n = len(samples)
        self._levels(samples)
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

    def _levels(self, samples):
        """The level timeline: each channel's mean square every LEVEL_EVERY s, as dBFS."""
        every = max(1, int(self.rate * LEVEL_EVERY))
        at = 0
        while at < len(samples):
            take = min(len(samples) - at, every - self._counted)
            part = samples[at:at + take].astype(np.float64)
            self._square += np.sum(part * part, axis=0)
            self._counted += take
            at += take
            if self._counted >= every:
                mean = self._square / self._counted
                self.level_history.append((time.monotonic(), [db(float(v)) for v in mean]))
                self._square[:] = 0
                self._counted = 0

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
        # The spectrograph: this spectrum (not averaged) along the FFT line, every channel.
        lines = self._bands_power(power, "line")
        self.spectra.append((time.monotonic(), np.maximum(
            FLOOR, 10 * np.log10(np.maximum(2 * lines, 1e-30))).T.astype(np.float16)))
        if self.pair is not None:
            self._transfer(spectrum, step)

    # --- the spectrum ------------------------------------------------------------------

    def levels(self, channel, display):
        """A channel's spectrum for a display: a level (dBFS) at each of centers(display),
        or None before the first spectrum."""
        if self.power is None or not 0 <= channel < self.channels:
            return None
        bands = self._bands_power(self.power[:, channel:channel + 1], display)[:, 0]
        return [db(float(v)) for v in bands]

    def _bands_power(self, power, display):
        """The power (bins x channels) summed in each band of `display` (bands x channels)."""
        edges = self._edges(display)
        total = np.vstack([np.zeros((1, power.shape[1])), np.cumsum(power, axis=0)])
        return total[edges[:, 1]] - total[edges[:, 0]]

    def _edges(self, display):
        """Each point's bins: [first, last + 1) for its band (the line: LINE_SMOOTH wide)."""
        if display not in self._bands:
            half = width(display) / 2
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

    # --- the transfer function ---------------------------------------------------------

    def set_pair(self, reference, measurement):
        """Measure `measurement` against `reference` (channels; None: stop): the averages
        start again, and the delay between them is found again."""
        pair = None if reference is None or measurement is None else (reference, measurement)
        if pair != self.pair:
            self.pair = pair
            self.gxx = self.gyy = self.gxy = None
            self.delay = None

    def find_delay(self):
        """Find the delay again (the next spectrum), and start the averages again."""
        self.delay = None
        self.gxx = self.gyy = self.gxy = None

    def delay_ms(self):
        return None if self.delay is None else 1000.0 * self.delay / self.rate

    def _transfer(self, spectrum, step):
        ref, meas = self.pair
        if not (0 <= ref < self.channels and 0 <= meas < self.channels):
            return
        x, y = spectrum[:, ref], spectrum[:, meas]
        if self.delay is None:  # (the peak of their cross-correlation)
            corr = np.fft.irfft(np.conj(x) * y, self.size)
            if not np.any(corr):
                return
            lag = int(np.argmax(np.abs(corr)))
            self.delay = lag if lag < self.size // 2 else lag - self.size
        # The measurement brought back in time by the delay, so that the two line up.
        y = y * np.exp(2j * np.pi * self.freqs * self.delay / self.rate)
        gxx, gyy, gxy = np.abs(x) ** 2, np.abs(y) ** 2, np.conj(x) * y
        if self.gxx is None:
            self.gxx, self.gyy, self.gxy = gxx, gyy, gxy
        else:
            keep = math.exp(-step / (self.rate * TRANSFER_S))
            self.gxx = keep * self.gxx + (1 - keep) * gxx
            self.gyy = keep * self.gyy + (1 - keep) * gyy
            self.gxy = keep * self.gxy + (1 - keep) * gxy

    def transfer(self, display):
        """The pair's transfer function in `display`'s bands: ([magnitude dB],
        [coherence 0 to 1]), or None before it is measured."""
        if self.gxx is None:
            return None
        edges = self._edges(display)

        def sums(a):
            total = np.concatenate([[0], np.cumsum(a)])
            return total[edges[:, 1]] - total[edges[:, 0]]
        sxx, syy, sxy = sums(self.gxx), sums(self.gyy), sums(self.gxy)
        tiny = 1e-30
        magnitude = 20 * np.log10(np.maximum(np.abs(sxy), tiny) / np.maximum(sxx, tiny))
        coherence = np.abs(sxy) ** 2 / np.maximum(sxx * syy, tiny)
        return ([float(v) for v in magnitude],
                [float(min(1.0, max(0.0, v))) for v in coherence])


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
