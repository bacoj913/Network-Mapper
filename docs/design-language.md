# Design Language

How Network Mapper looks and reads. Follow it for every new window, page and control. The
values here come from `dante_mapper/gui/theme.py`, `widgets.py` and `layout.py`: use those
names in code, never new color values.

## Principles

- Dense and readable: an engineer at FOH or in an amp rack scans it quickly, often in a dark
  room. More rows on screen, short labels, no decoration.
- Flat, rounded, understated, like a current macOS or Windows 11 app (Qt's Fusion style
  under a style sheet; it looks the same on both).
- One look everywhere: a new page reuses the Details panel, the section heading, the
  segmented control and the list-and-detail layout below, not its own.
- Color means status or kind, never decoration.
- For a maker's own device pages (Clear-Com Roles, Assignments, Ports), follow the maker's
  layout (the Arcadia web UI) drawn in this app's style.

## Themes

Dark is the default; Light is the other. Each color has a key; use `theme.colors(dark)[key]`
(or `%(key)s` in a style sheet).

| Key | Dark | Light | Use |
|---|---|---|---|
| window | #1e2127 | #eef0f3 | window and page background |
| base | #16181d | #ffffff | tables, lists, text fields |
| alt | #1b1e24 | #f6f7f9 | alternate table rows |
| panel | #23272e | #ffffff | buttons, combo boxes, menus, tooltips |
| text | #f2f4f7 | #10141c | text |
| muted | #ccd2dc | #3e4655 | secondary text, headings, column headers |
| faint | #a3acba | #596170 | disabled text, placeholders, scroll bars |
| border | #3a404b | #cdd2da | borders and separators (1 px) |
| accent | #4c8dff | #2f6fe0 | selection, the default button, checked segment, focus, links |
| accent_text | #ffffff | #ffffff | text on accent |
| row_hover | #2a303a | #eef2f8 | hover |
| row_selected | #264577 | #cfe0ff | selected row |
| row_related | #24334a | #e3ecfb | rows related to the selection |
| map_bg | #14161a | #f4f5f7 | map background |
| node_head / node_body / node_border | #2b313b / #20242b / #3c4452 | #e4e8ee / #ffffff / #b9c0cb | map cards |
| line / link / label | #7d889a / #a3afc2 / #d0d6df | #7a8597 / #4d5a6e / #3e4655 | map lines and their labels |

## Status and kind colors

Saturated hues, no pastels. `theme.set_mode()` fits each to the theme so that it is readable as
text (contrast 4.5 or more); error and warning are kept as they are.

| Key | Color | Use |
|---|---|---|
| ok | #22b35e | working, online |
| warning | #e09a1a | warnings, drops and discards |
| error | #e24b4b | errors, offline, faults |
| info | #3b82f6 | notes |
| leader | #facc15 | clock leader (★) |
| dante / unicast | #3b82f6 | Dante devices, unicast flows |
| multicast | #c026d3 | multicast flows |
| amplifier | #f97316 | amplifiers |
| avb | #14b8a6 | AVB / Milan |
| other / group | #94a3b8 | other devices, groups |
| router / network | #ec4899 | routers, firewalls, other network gear |
| switch | #8b5cf6 | switches |
| access_point | #84cc16 | Wi-Fi access points |
| internet | #0ea5e9 | the internet |

- Color-blind mode (Settings) uses the Okabe-Ito set (`theme.COLORBLIND`): errors vermilion,
  warnings yellow, OK bluish green; error marks are squares and warning marks triangles
  (`theme.shape`), so they differ by more than color.
- Vibrant (default): a switch, router or access point header is its kind's color at full
  strength with the most readable text (`theme.bar_colors`). Off: the header is tinted.
- No round dots for severity. A row with an error or warning is tinted in that color (the
  side bar, the Log); an error's row on the map flashes.

## Type

- The system font at the app's text size (Settings → Text Size scales it). No fixed fonts
  except for addresses in a monospace-friendly table when needed.
- Tooltips 12 px. Empty-state titles 17 px, 600 weight. A detail pane's title bold at 1.15 × the text size.
- Section headings: UPPERCASE, muted, 600 weight, 8–10 px above (`DETAILS`, `ERRORS`,
  `LINK`, `VLANS`, `KEYS`).
- Settings group headings: sentence or Title Case, 600 weight, 10 px above (`_heading`).
- Notes under a setting: muted, word-wrapped (`_note`, object name `emptyDetail`).
- Column headers: muted, 600 weight.

## Spacing and shape

- Corner radius: 6 px for buttons, fields, combo boxes and tooltips; 8 px for menus and group
  boxes; 5 px for segmented controls; 3 px for progress bars and scroll handles.
- Form grids: 14 px between columns, 3 px between rows; window margins 14 px sides, 10 px top.
- List-and-detail pages: 16 px between the list and the detail; the list 240 px wide.
- Table cells 2 px × 4 px padding; headers 4 px × 8 px.
- Borders 1 px in `border`. No shadows, no gradients.

## Controls

- **Buttons:** panel background, 1 px border; the default button is accent with white text.
  Hover row_hover, pressed row_selected.
- **Segmented control** (`widgets.Segmented`): page and section switchers (Primary /
  Secondary / Both; Config sections; Roles / Assignments / Ports). The checked segment is
  accent. Segments keep their natural width (no stretching); the row ends with a stretch.
- **Combo boxes, spin boxes, fields:** 6 px radius, accent border on focus. Number boxes use
  `widgets.number_box` for their width.
- **Tables and lists:** no outer border, alternate rows, hover and selection colors above.
  Status in a cell is colored text (error red, warning amber). The Log tints a whole row
  with an error or warning.
- **Checkboxes:** sentence case; the detail goes in a tooltip or a note under it.
- **Menus:** panel background, 8 px radius, accent selection.
- **Empty states** (`widgets.EmptyState`): a 17 px title and one muted line saying what to do.
- **Feedback on a click:** a button that does something invisible (Copy All) shows it, e.g.
  "✓ Copied" in the ok color for a moment.
- **Blinking** (`widgets.Blinker`): only to locate something (Flash Front Panel, a selected
  port), and only when Settings → Blink is on.

## Layouts

- **Main window:** the page bar (Network, Devices, Flows, Connections, Clock, Config, Log) as a
  segmented control at the top center; the sidebar (Errors, Groups, Devices) on the left; the
  Details panel on the right; the status bar at the bottom (network card, connection, scan
  type, counts, scan time).
- **Details panel:** the device name as its title; a label / value grid (Type, Model, Host
  Name, IP, Reached From, MAC, Switch Port, Services, …); rows without a value are left
  out; actions as links (Rename…); Issues at the bottom.
- **Config pages:** a Device menu and section buttons on one row, a muted summary line under
  them ("model · firmware · address · counts"), then the section.
- **Config and Monitoring:** their top row in the page bar strip (window color, a 1 px border
  line under it), the tabs in the middle; the page under it in `alt`, a shade apart.
- **Monitoring tiles:** drawn as the map's switch cards (a title bar, one box). The outline
  is always plain: a problem shows as colored text (the bottom line), never as a colored
  box. A switch tile shows its ports as in Config, without a panel of its own (no box in a
  box), one key for the page, and no problem text: that goes in the tooltip and, for a
  port clicked, the Details panel; the port shows the problem.
- **List and detail** (Clear-Com Roles, Assignments, Ports; `ccmview.ListDetail`): a grouped
  list on the left (muted bold group headings, a short muted note per item, red for Offline),
  the selected item on the right: a bold title (1.15 × the text size), a muted subtitle, then UPPERCASE
  sections with label / value grids.
- **Detail windows** (Port Details): the same sections and grids, scrollable, size and
  position remembered.
- **Settings:** the page list on the left (selection in accent), a form on the right; labels
  on the left in Title Case, checkboxes in sentence case with notes under them.

## Map

- Switch cards 230 px wide (Wide: 290 px); header 42 px with name and address; device rows
  24 px (36 px with a second line); 4 px under the last row.
- Gaps: 34 px between neighboring subtrees, 76 px down to the next level, 110 px between
  separate trees.
- Each row: a 3 px stripe on the left in the device's kind color (PA View: an 8 px band in
  the amplifier's cable tape colors), the name, then tags at
  the right: VLAN number (filled, in the VLAN's color), `D` (Dante), `CTL` (on a control /
  management network), `TRUNK` or `LAG` (outlined), status mark, ★ clock leader.
- A device with joined ports, and a switch port with several devices, collapse into one row
  with a ▸ triangle ("Port 4 · 4 devices").
- Links are lines in `line` with small labels in `link` ("Port 25 · 1 Gb/s",
  "Port 24 ↔ Port 9").
- PA View: the map seen from FOH, stage right on the left.

## Words

Follow `CLAUDE.md`: short, technical, the audio and network engineer's terms (switch, port,
link, VLAN, SNMP community, stage left / stage right, amp rack, fanout, primary / secondary
network); Title Case for menu items, buttons, form labels, column headers, headings and window
titles; sentence case for checkboxes and notes; American spelling; Offline / Online; no casual
or marketing wording. Values read as engineers write them: "1 Gb/s", "48000 Hz", "1 ms",
"64 transmit · 64 receive", separators " · ".
