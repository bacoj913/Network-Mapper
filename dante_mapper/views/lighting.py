"""Lighting View, as a view plugin: lighting consoles, nodes and fixtures with the network
equipment they are on. Which devices count: topology.lighting_device."""

from .. import topology
from . import View, register


@register
class LightingView(View):
    """Lighting control only."""

    key = "lighting"
    title = "Lighting View"
    icon = "lighting"
    about = "Lighting consoles, nodes and fixtures: ETC, MA Lighting, ChamSys, Art-Net, sACN"
    shortcut = "Ctrl+Shift+J"

    def shows(self, device):
        return topology.lighting_device(device) or device["kind"] in ("network", "self")
