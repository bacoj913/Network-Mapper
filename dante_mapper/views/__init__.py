"""View modes as plugins: Audio View, PA View, and later Comms View, Lighting View, ….

A view is a way of looking at the same network for one department. Each is a plugin: a class
derived from View, registered with register(). The window lists the registered views in its
View menu and toolbar, shows the map as the selected view says, and keeps a workspace for each
view (its panels, page, network shown and overlays), so that switching views brings back how
that view was last left. See docs/view-plugins.md.

A view says:

    key           a short, fixed identifier ("audio", "pa"), used in saved settings
    title         its name in the menu ("Audio View")
    icon          an icon name from gui/icons.py
    about         one sentence for its tooltip
    pa_layout     True to lay the map out as a PA seen from FOH (PA View)
    shows(d)      whether a device belongs on this view's map, Devices table and Find
    workspace     its default workspace (as WORKSPACES in gui/window.py), used until the user
                  changes it

The built-in views are registered below; a view for another department registers itself the
same way.
"""

_REGISTRY = {}  # key -> View instance, in registration order


class View:
    """A view mode. Derive from it, set the attributes and register() the class."""

    key = ""
    title = ""
    icon = "audio"
    about = ""
    pa_layout = False
    workspace = {"status": True, "details": True, "page": "Network"}

    def shows(self, device):
        """Whether `device` (a map model device) belongs in this view. Every device, unless a
        view says otherwise."""
        return True


def register(view_class):
    """Add a view (a View subclass) to the registry; its key must be new. Returns the class,
    so that it can be used as a decorator."""
    view = view_class()
    if not view.key or not view.title:
        raise ValueError("a view needs a key and a title")
    if view.key in _REGISTRY:
        raise ValueError("a view with the key %r is already registered" % view.key)
    _REGISTRY[view.key] = view
    return view_class


def views():
    """Every registered view, in registration order (Audio View first)."""
    return list(_REGISTRY.values())


def get(key):
    """The view registered under `key`, else Audio View."""
    return _REGISTRY.get(key) or _REGISTRY[DEFAULT]


DEFAULT = "audio"


@register
class AudioView(View):
    """The network as it is: every device on its switch port."""

    key = "audio"
    title = "Audio View"
    icon = "audio"
    about = "Every device on its switch port"


@register
class PaView(View):
    """The map laid out as a PA seen from FOH, in the AV industry color code."""

    key = "pa"
    title = "PA View"
    icon = "pa"
    about = "The map laid out as a PA seen from FOH, in the color code"
    pa_layout = True
    workspace = {"status": True, "details": True, "page": "Network", "network": "both"}
