# View plugins

A view is a way of looking at the same network for one department: **Audio View** (every device
on its switch port) and **PA View** (the map laid out as a PA seen from FOH, in the color code)
are built in; **Comms View** and **Lighting View** are planned. Each view is a plugin.

## For users

- Choose the view from the **View** pop-up menu in the toolbar, or from the **View** menu.
  ⇧⌘P (macOS) / Ctrl+Shift+P (Windows) switches between PA View and Audio View.
- Each view keeps its own workspace: the panels and their sizes, the page, the network shown
  (Primary, Secondary or Both) and the filters. Switching views puts back how that view was
  last left. A view opened for the first time uses its default workspace (PA View: the map,
  with both networks).
- A saved workspace (**Workspace** menu) remembers its view too.

## For developers

A view is a class derived from `views.View`, registered with `views.register` (it can be used
as a decorator). The window lists every registered view in the order registered.

```python
from dante_mapper import views


@views.register
class LightingView(views.View):
    key = "lighting"                 # fixed: saved settings refer to it
    title = "Lighting View"          # its name in the menu (Title Case)
    icon = "flash"                   # an icon name from gui/icons.py
    about = "Lighting consoles, nodes and fixtures on the network"
    workspace = {"status": True, "details": True, "page": "Network"}

    def shows(self, device):
        """Whether a device belongs on this view's map, Devices table and Find."""
        return device.get("role") in ("Lighting console", "Lighting node") or \
            device["kind"] == "network"
```

| Attribute | Meaning |
|---|---|
| `key` | A short, fixed identifier, used in the saved settings ("audio", "pa") |
| `title` | Its name in the View menu and pop-up menu |
| `icon` | An icon name from `gui/icons.py` |
| `about` | One sentence, for its tooltip |
| `pa_layout` | True to lay the map out as a PA seen from FOH |
| `workspace` | Its default workspace (as `WORKSPACES` in `gui/window.py`) |
| `shows(device)` | Whether a device belongs in this view (default: every device) |

Settings kept by the window: `view_mode` (the view shown) and `view_spaces` (each view's
workspace as last left). Settings from before views were plugins (`pa_view` on) open PA View.

## Next steps

- **Comms View** and **Lighting View**: decide with their departments which devices each shows
  (the roles in `roles.py`), what its map should emphasize, and its default workspace.
- A view's own overlays and Details: today a view chooses its devices, its layout and its
  workspace; the overlays and the Details panel are shared.
- Views from outside the application (a folder of plugin files): not planned until there is a
  need, since a plugin runs with the application's access to the network.
