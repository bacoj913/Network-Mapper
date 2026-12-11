"""Audio in, for the RTA: one input device (Dante Virtual Soundcard, by default) read while
any RTA is running, its samples fed to one rta.Analyzer that every RTA reads."""

from PySide6.QtCore import QObject, Signal
try:
    from PySide6.QtMultimedia import QAudioFormat, QAudioSource, QMediaDevices
except ImportError:  # (PySide6-Addons not installed: the RTA off, the app runs)
    QAudioFormat = QAudioSource = QMediaDevices = None

from .. import rta

np = rta.np  # (None without numpy: the RTA then shows rta.NO_NUMPY and reads nothing)

RATE = 48000  # Hz: asked for (the device's own rate if it has another)
MAX_CHANNELS = 64  # the most input channels read (DVS has up to 64 receive channels)
DTYPES = {QAudioFormat.Int16: (np.int16, 32768.0), QAudioFormat.Int32: (np.int32, 2.0 ** 31),
          QAudioFormat.Float: (np.float32, 1.0), QAudioFormat.UInt8: (np.uint8, 128.0)} \
    if np is not None and QAudioFormat is not None else {}


def devices():
    """The computer's audio inputs: [(id, name, channels)], Dante Virtual Soundcard first."""
    if QMediaDevices is None:
        return []
    out = [(bytes(d.id()), d.description(), min(MAX_CHANNELS, d.maximumChannelCount()))
           for d in QMediaDevices.audioInputs()]
    return sorted(out, key=lambda d: not rta.SOFTWARE_DANTE.search(d[1] or "") and
                  "dante" not in (d[1] or "").lower())


class Capture(QObject):
    """The input being read: start(device id) and stop(), by the RTAs that want it (held:
    stopped when none does)."""

    changed = Signal()  # started, stopped, or another device
    failed = Signal(str)  # it could not be read: why

    def __init__(self):
        super().__init__()
        self.source = self.io = self.analyzer = None
        self.device_id, self.name, self.channels = None, "", 0
        self.holders = set()
        self.error = ""

    def running(self):
        return self.source is not None

    def hold(self, who, device_id=None):
        """`who` (an RTA) wants the input: read it (`device_id`, or the first in devices())."""
        self.holders.add(who)
        if device_id is not None and device_id != self.device_id:
            self.stop()
        if not self.running():
            self.start(device_id)

    def release(self, who):
        """`who` no longer wants the input: stopped when no RTA does."""
        self.holders.discard(who)
        if not self.holders:
            self.stop()

    def start(self, device_id=None):
        inputs = {bytes(d.id()): d for d in QMediaDevices.audioInputs()}
        if not inputs:
            self.error = "No audio input found. Start Dante Virtual Soundcard."
            self.failed.emit(self.error)
            self.changed.emit()
            return
        if device_id not in inputs:
            device_id = devices()[0][0]
        device = inputs[device_id]
        fmt = QAudioFormat()
        fmt.setSampleRate(RATE)
        fmt.setChannelCount(max(1, min(MAX_CHANNELS, device.maximumChannelCount())))
        fmt.setSampleFormat(QAudioFormat.Float)
        if not device.isFormatSupported(fmt):
            fmt = device.preferredFormat()
            fmt.setChannelCount(max(1, min(MAX_CHANNELS, device.maximumChannelCount())))
        if fmt.sampleFormat() not in DTYPES:
            fmt.setSampleFormat(QAudioFormat.Int16)
        self.format = fmt
        self.source = QAudioSource(device, fmt, self)
        self.io = self.source.start()
        if self.io is None:
            self.source = None
            self.error = "%s could not be read (on a Mac: allow Network Mapper in System " \
                "Settings → Privacy & Security → Microphone)." % device.description()
            self.failed.emit(self.error)
            self.changed.emit()
            return
        self.error = ""
        self.device_id, self.name = device_id, device.description()
        self.channels = fmt.channelCount()
        self.analyzer = rta.Analyzer(fmt.sampleRate(), self.channels)
        self.io.readyRead.connect(self._read)
        self.changed.emit()

    def stop(self):
        if self.source is not None:
            self.source.stop()
            self.source.deleteLater()
        self.source = self.io = None
        self.changed.emit()

    def _read(self):
        if self.io is None:
            return
        data = bytes(self.io.readAll())
        dtype, full = DTYPES[self.format.sampleFormat()]
        width = np.dtype(dtype).itemsize * self.channels
        data = data[:len(data) - len(data) % width]
        if not data:
            return
        samples = np.frombuffer(data, dtype=dtype).astype(np.float32)
        if dtype is np.uint8:
            samples -= 128.0
        self.analyzer.feed((samples / full).reshape(-1, self.channels))


_CAPTURE = []


def capture():
    """The one input the RTAs share."""
    if not _CAPTURE:
        _CAPTURE.append(Capture())
    return _CAPTURE[0]
