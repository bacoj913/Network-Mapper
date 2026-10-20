"""A Dante ↔ Milan / AVB bridge built into the application (Beta; groundwork only).

Dante and Milan cannot exchange audio directly: Dante uses Audinate's own transport, and Milan
streams are IEEE 1722 on AVB. The bridge runs on this computer, between the two:

    Dante devices ──AES67──▶  bridge  ──AAF (Milan talker streams)──▶ Milan listeners
    Dante devices ◀──AES67──  bridge  ◀──AAF (Milan listener streams)── Milan talkers

    config      what it bridges: its name, sample rate, channels each way, AES67 addresses
    aes67       the Dante side's packets: SDP, SAP announcements, RTP with L24 audio
    milan       the Milan side's packets: the entity model, ADP advertisement, AAF audio
    readiness   what is in place and what is not, according to the scan

Implemented: the settings, the packets both sides will use (with tests), and the checklist.
Not yet implemented (docs/bridge.md): the Milan entity's controller-facing side (AECP, ACMP,
MSRP), the audio engine on both sides, and the clocking between Dante's PTP and AVB's gPTP.
Until then, Bridge.start() refuses and states what is missing.
"""

from .config import BridgeConfig
from . import readiness


class BridgeNotReady(RuntimeError):
    """The bridge cannot start yet; `missing` lists the checklist items that prevent it."""
    def __init__(self, missing):
        """The message lists each missing item as "title: detail"."""
        super().__init__("; ".join("%s: %s" % (c["title"], c["detail"]) for c in missing))
        self.missing = missing


class Bridge:
    """The Dante ↔ Milan bridge: its settings, and (once built) the bridging itself."""
    def __init__(self, config=None):
        """Take the settings as a BridgeConfig or its dict (None for the defaults); not running."""
        self.config = config if isinstance(config, BridgeConfig) else \
            BridgeConfig.from_dict(config)
        self.running = False

    def check(self, model, allow_changes, raw_ok=None):
        """The checklist for this bridge on the scanned network (see readiness.checks)."""
        return readiness.checks(self.config, model, allow_changes, raw_ok)

    def start(self, model, allow_changes):
        """Start bridging, or raise BridgeNotReady listing what is missing (for now, at least the
        parts not yet built)."""
        results = self.check(model, allow_changes)
        missing = readiness.blocking(results)
        if missing:
            raise BridgeNotReady(missing)
        raise BridgeNotReady([{"key": "engine", "state": "todo", "title": "Audio engine",
                               "detail": "Not yet built."}])

    def stop(self):
        """Stop bridging."""
        self.running = False


__all__ = ["Bridge", "BridgeConfig", "BridgeNotReady", "readiness"]
