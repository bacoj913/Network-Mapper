"""Comms View, as a view plugin: the intercom devices (Clear-Com / HME, RTS / Telex, Riedel,
Green-GO, Pliant) with the network equipment they are on. Which devices count:
topology.comms_device."""

from .. import topology
from . import View, register


@register
class CommsView(View):
    """Intercom devices only."""

    key = "comms"
    title = "Comms View"
    icon = "audio"
    about = "Intercom devices: Clear-Com / HME, RTS / Telex, Riedel, Green-GO, Pliant"
    shortcut = "Ctrl+Shift+C"

    def shows(self, device):
        return topology.comms_device(device) or device["kind"] in ("network", "self")
