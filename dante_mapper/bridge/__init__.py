"""A Dante ↔ Milan / AVB bridge built into the app (beta; groundwork).

Dante and Milan can't hear each other: Dante's own transport is Audinate's, and Milan streams are
IEEE 1722 on AVB. The bridge sits between them on this computer:

    Dante devices ──AES67──▶  bridge  ──AAF (Milan talker streams)──▶ Milan listeners
    Dante devices ◀──AES67──  bridge  ◀──AAF (Milan listener streams)── Milan talkers

    config      what it bridges: its name, sample rate, channels each way, AES67 addresses
    aes67       the Dante side's packets: SDP, SAP announcements, RTP with L24 audio
    milan       the Milan side's: the entity model, ADP advertisement, AAF audio
    readiness   what's in place and what isn't, from the scan

Built so far: the settings, the packets both sides will use (with tests), and the checklist.
Still to come (docs/bridge.md): the Milan entity's controller-facing side (AECP, ACMP, MSRP), the
audio engine on both sides, and the clocking between Dante's PTP and AVB's gPTP. Until then
Bridge.start() refuses, saying what's missing.
"""

from .config import BridgeConfig
from . import readiness


class BridgeNotReady(RuntimeError):
    def __init__(self, missing):
        super().__init__("; ".join("%s: %s" % (c["title"], c["detail"]) for c in missing))
        self.missing = missing


class Bridge:
    def __init__(self, config=None):
        self.config = config if isinstance(config, BridgeConfig) else \
            BridgeConfig.from_dict(config)
        self.running = False

    def check(self, model, allow_changes, raw_ok=None):
        return readiness.checks(self.config, model, allow_changes, raw_ok)

    def start(self, model, allow_changes):
        """Start bridging, or raise BridgeNotReady with what's missing (for now, at least the
        parts not built yet)."""
        results = self.check(model, allow_changes)
        missing = readiness.blocking(results)
        if missing:
            raise BridgeNotReady(missing)
        raise BridgeNotReady([{"key": "engine", "state": "todo", "title": "Audio engine",
                               "detail": "not built yet"}])

    def stop(self):
        self.running = False


__all__ = ["Bridge", "BridgeConfig", "BridgeNotReady", "readiness"]
