# View plugins

A view is a way of looking at the same network for one department. Each view is a plugin. Four
are built in:

- **Network View**: every device on its switch port.
- **PA View**: the map laid out as a PA seen from FOH, in the color code (cable tape, amp
  names, its own Settings page).
- **Comms View**: intercom devices (Clear-Com / HME, RTS / Telex, Riedel) and the network
  equipment. Ctrl+Shift+C.
- **Lighting View**: lighting consoles, nodes and fixtures (ETC, MA Lighting, ChamSys,
  Avolites, Luminex and other makers; grandMA, Eos, Hog, MagicQ; Art-Net, sACN, DMX; devices
  named "LIGHTING" or "LX") and the network equipment. Smart home lights are not shown.
  Ctrl+Shift+J.

## For users

- Choose the view from the **View** pop-up menu in the toolbar, or from the **View** menu.
  ⇧⌘P (macOS) / Ctrl+Shift+P (Windows) switches between PA View and Network View.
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
class VideoView(views.View):
    key = "video"                    # fixed: saved settings refer to it
    title = "Video View"             # its name in the menu (Title Case)
    icon = "audio"                   # an icon name from gui/icons.py
    about = "Video devices: NDI and Dante AV"
    shortcut = None                  # a keyboard shortcut, or None
    workspace = {"status": True, "details": True, "page": "Network"}

    def shows(self, device):
        """Whether a device belongs on this view's map, Devices table and Find."""
        return "ndi" in (device.get("model") or "").lower() or \
            device["kind"] in ("network", "self")
```

| Attribute | Meaning |
|---|---|
| `key` | A short, fixed identifier, used in the saved settings ("audio", "pa") |
| `title` | Its name in the Map menu and the toolbar's View pop-up menu |
| `icon` | An icon name from `gui/icons.py` |
| `about` | One sentence, for its tooltip |
| `pa_layout` | True to lay the map out as a PA seen from FOH |
| `workspace` | Its default workspace (as `WORKSPACES` in `gui/window.py`) |
| `shortcut` | Its keyboard shortcut, or None |
| `shows(device)` | Whether a device belongs in this view (default: every device) |

A view can also add to the window (each hook does nothing unless the view defines it):

| Hook | Meaning |
|---|---|
| `map_codes(window)` | What the map draws for this view (PA View: its color code), or None |
| `device_menu(window, device, menu)` | Items in a device's right-click menu |
| `details_rows(window, device)` | Rows in a device's Details: `[(label, HTML)]` |
| `settings_title`, `settings_page(dialog, form)`, `settings_restore(dialog)`, `settings_values(dialog)` | Its own page in Settings |

The built-in views are in `dante_mapper/views/`: `pa.py`, `comms.py` and `lighting.py`.

Settings kept by the window: `view_mode` (the view shown) and `view_spaces` (each view's
workspace as last left). Settings from before views were plugins (`pa_view` on) open PA View.

## Next steps

- Views from outside the application (a folder of plugin files): not planned until there is a
  need, since a plugin runs with the application's access to the network.
