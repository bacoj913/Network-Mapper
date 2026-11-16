"""View modes as plugins: Network View, PA View, Comms View and Lighting View.

A view is a way of looking at the same network for one department. Each is a plugin: a class
derived from View, registered with register(). The window lists the registered views in its
Map menu and toolbar, shows the map as the selected view says, and keeps a workspace for each
view (its panels, page, network shown and overlays), so that switching views brings back how
that view was last left. See docs/view-plugins.md.

A view says:

    key           a short, fixed identifier ("audio", "pa"), used in saved settings
    title         its name in the menu ("Network View")
    icon          an icon name from gui/icons.py
    about         one sentence for its tooltip
    shortcut      its keyboard shortcut, or None
    pa_layout     True to lay the map out as a PA seen from FOH (PA View)
    shows(d)      whether a device belongs on this view's map, Devices table and Find
    workspace     its default workspace (as WORKSPACES in gui/window.py), used until the user
                  changes it

and it can add to the window (each hook does nothing unless the view defines it):

    map_codes(window)                  what the map draws for this view (PA View's color
                                       code), or None
    device_menu(window, device, menu)  items in a device's right-click menu
    details_rows(window, device)       rows in a device's Details: [(label, HTML)]
    settings_title                     the title of its page in Settings, or None; the page
                                       is settings_page(dialog, form), Restore Defaults is
                                       settings_restore(dialog), and settings_values(dialog)
                                       returns its settings

Network View is registered here; PA View (pa.py), Comms View (comms.py) and Lighting View
(lighting.py) register themselves the same way, as a view for another department would.
"""

_REGISTRY = {}  # key -> View instance, in registration order


class View:
    """A view mode. Derive from it, set the attributes and register() the class."""

    key = ""
    title = ""
    icon = "audio"
    about = ""
    shortcut = None
    pa_layout = False
    workspace = {"status": True, "details": True, "page": "Network"}
    settings_title = None

    def shows(self, device):
        """Whether `device` (a map model device) belongs in this view. Every device, unless a
        view says otherwise."""
        return True

    def map_codes(self, window):
        """What the map draws for this view beyond the ordinary map (PA View: its color
        code), or None."""
        return None

    def device_menu(self, window, device, menu):
        """Add this view's items to a device's right-click menu."""

    def details_rows(self, window, device):
        """This view's rows in a device's Details: [(label, HTML)]."""
        return []

    def settings_page(self, dialog, form):
        """Build this view's page in Settings (when settings_title is set)."""

    def settings_restore(self, dialog):
        """Restore Defaults on this view's Settings page."""

    def settings_values(self, dialog):
        """This view's settings from its Settings page: {setting: value}."""
        return {}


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
    """Every registered view, in registration order (Network View first)."""
    return list(_REGISTRY.values())


def get(key):
    """The view registered under `key`, else Network View."""
    return _REGISTRY.get(key) or _REGISTRY[DEFAULT]


DEFAULT = "audio"


@register
class AudioView(View):
    """The network as it is: every device on its switch port."""

    key = "audio"
    title = "Network View"
    icon = "audio"
    about = "Every device on its switch port"


# The other built-in views (each registers itself), after Network View.
from . import pa, comms, lighting  # noqa: E402

BUILT_IN = (pa, comms, lighting)
