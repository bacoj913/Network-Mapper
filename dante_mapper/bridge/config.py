"""The bridge's settings: its name, its sample rate, and the number of channels in each direction.

    to_milan    channels from Dante devices to Milan / AVB devices: the bridge receives them as
                AES67 streams (sent by Dante devices in AES67 mode) and offers them as Milan
                talker streams, to which Milan listeners connect
    to_dante    channels from Milan / AVB devices to Dante devices: the bridge is a Milan
                listener and sends what it receives as AES67 streams, announced over SAP, to
                which Dante devices subscribe

Each side moves audio in streams of up to 8 channels (Dante's AES67 streams take at most 8;
Milan's base formats are 8 channels), so the channels are grouped in eights.
"""

import ipaddress
import re

RATES = (48000, 96000)  # the rates common to Milan's base formats and Dante's AES67 mode
CHANNELS_PER_STREAM = 8
MAX_CHANNELS = 64  # each way
AES67_RANGE = ipaddress.ip_network("239.69.0.0/16")  # Dante's AES67 multicast range
DEFAULTS = {"name": "NM-BRIDGE", "rate": 48000, "to_milan": 8, "to_dante": 8,
            "multicast": "239.69.83.1", "port": 5004, "dante_interface": "",
            "avb_interface": ""}


class BridgeConfig:
    """The bridge's settings, with DEFAULTS for anything not given (unknown keys are ignored)."""
    def __init__(self, **values):
        """Take the settings as keyword arguments (see DEFAULTS), converted to the correct types."""
        v = dict(DEFAULTS)
        v.update({k: values[k] for k in values if k in DEFAULTS})
        self.name = str(v["name"]).strip()
        self.rate = int(v["rate"])
        self.to_milan = int(v["to_milan"])
        self.to_dante = int(v["to_dante"])
        self.multicast = str(v["multicast"]).strip()
        self.port = int(v["port"])
        self.dante_interface = v["dante_interface"] or ""
        self.avb_interface = v["avb_interface"] or ""

    @classmethod
    def from_dict(cls, data):
        """The settings from a saved dict (None or {} for the defaults)."""
        return cls(**(data or {}))

    def to_dict(self):
        """The settings as a dict, to save as JSON."""
        return {"name": self.name, "rate": self.rate, "to_milan": self.to_milan,
                "to_dante": self.to_dante, "multicast": self.multicast, "port": self.port,
                "dante_interface": self.dante_interface, "avb_interface": self.avb_interface}

    def problems(self):
        """The problems with the settings themselves (not the network); [] if there are none."""
        out = []
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,30}", self.name):
            out.append("Name: up to 31 letters, digits and hyphens (as in Dante names)")
        if self.rate not in RATES:
            out.append("Sample rate: 48 or 96 kHz (the rates both sides support)")
        for label, count in (("Dante → Milan", self.to_milan), ("Milan → Dante", self.to_dante)):
            if not 0 <= count <= MAX_CHANNELS:
                out.append("%s: 0 to %d channels" % (label, MAX_CHANNELS))
        if not self.to_milan and not self.to_dante:
            out.append("No channels in either direction")
        try:
            first = ipaddress.ip_address(self.multicast)
            last = first + max(0, self.streams_to_dante() - 1)
            if first not in AES67_RANGE or last not in AES67_RANGE:
                out.append("Multicast: in Dante's AES67 range, 239.69.0.0 to 239.69.255.255")
        except ValueError:
            out.append("Multicast: an IPv4 address such as 239.69.83.1")
        if not 1024 <= self.port <= 65535:
            out.append("Port: 1024 to 65535")
        return out

    def streams_to_milan(self):
        """How many streams carry the channels to Milan: one per 8 channels, rounded up."""
        return -(-self.to_milan // CHANNELS_PER_STREAM)

    def streams_to_dante(self):
        """How many streams carry the channels to Dante: one per 8 channels, rounded up."""
        return -(-self.to_dante // CHANNELS_PER_STREAM)

    def streams(self, direction):
        """The streams in one direction ("to_milan" or "to_dante"): [{"index", "first" channel
        (1-based), "channels", "name", and for to_dante the stream's "multicast" address}]."""
        total = self.to_milan if direction == "to_milan" else self.to_dante
        out = []
        # -(-a // b) is a / b rounded up: 9 channels need 2 streams.
        for index in range(-(-total // CHANNELS_PER_STREAM)):
            first = index * CHANNELS_PER_STREAM + 1
            count = min(CHANNELS_PER_STREAM, total - first + 1)
            stream = {"index": index, "first": first, "channels": count,
                      "name": "%s %s %d" % (self.name, "Out" if direction == "to_milan"
                                            else "Dante", index + 1)}
            if direction == "to_dante":
                try:
                    stream["multicast"] = str(ipaddress.ip_address(self.multicast) + index)
                except ValueError:
                    stream["multicast"] = None
            out.append(stream)
        return out

    def channel_map(self):
        """Every bridged channel: [(direction, bridge channel, where it comes from, where it
        goes)], as the two sides of the bridge name them."""
        rows = []
        for stream in self.streams("to_milan"):
            for i in range(stream["channels"]):
                n = stream["first"] + i
                rows.append(("to_milan", n, "AES67 in %d (from Dante)" % n,
                             "Stream out %d, channel %d" % (stream["index"], i + 1)))
        for stream in self.streams("to_dante"):
            for i in range(stream["channels"]):
                n = stream["first"] + i
                rows.append(("to_dante", n, "Stream in %d, channel %d" % (stream["index"], i + 1),
                             "%s %02d (AES67, to Dante)" % (self.name, n)))
        return rows
