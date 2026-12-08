# Network Mapper

Network Mapper is a desktop application for macOS and Windows that draws a map of an audio
network. It discovers **Dante**, **AVB** and **Milan** devices and **Powersoft** amplifiers,
shows the switch port and link speed of each one, and displays the links between switches, the
clock leader and every audio flow. Its interface follows the conventions of Dante Controller and
Milan Manager, and it is designed for large systems of hundreds of devices on dozens of
switches.

![Network Mapper](docs/screenshot.png)

Network Mapper can also **flash a device's front panel** to help you locate it in the rack.
With beta features turned on, it can also change routing and test cables.

**Contents:**
[Installation](#installation) ·
[Interface overview](#interface-overview) ·
[The pages](#the-pages) ·
[The map](#the-map) ·
[Network Tools](#network-tools) ·
[The ISP node](#the-isp-node) ·
[Errors and the Log](#errors-and-the-log) ·
[Settings](#settings) ·
[Beta features](#beta-features) ·
[Working offline](#working-offline) ·
[Exports](#exports) ·
[Keyboard shortcuts](#keyboard-shortcuts) ·
[Configuring your switches](#configuring-your-switches) ·
[Data sources](#data-sources) ·
[Diagnostic checks](#diagnostic-checks) ·
[Command line](#command-line) ·
[Building the apps](#building-the-apps) ·
[Troubleshooting](#troubleshooting)

For information about working on the code, see [docs/developing.md](docs/developing.md). The
plan for the Dante ↔ Milan bridge is described in [docs/bridge.md](docs/bridge.md).

---

## Installation

### Download

Download the application from the [Releases](../../releases) page, or from the latest run under
**Actions → Build apps**:

| Computer | Installer | Without installing |
|---|---|---|
| Mac with Apple Silicon (M1 and later), macOS 14 or later | `NetworkMapper-macOS-AppleSilicon.pkg` | `NetworkMapper-macOS-AppleSilicon.dmg` (drag to Applications) |
| Mac with an Intel processor, macOS 14 or later | `NetworkMapper-macOS-Intel.pkg` | `NetworkMapper-macOS-Intel.dmg` (drag to Applications) |
| Windows 10 or 11 (Windows 11 on ARM runs it through x64 emulation) | `NetworkMapper-Windows-Setup.exe` | `NetworkMapper-Windows.exe` |
| Linux, 64-bit (Ubuntu, Debian) | `NetworkMapper-Linux-x86_64.deb` | `NetworkMapper-Linux-x86_64.AppImage` (most distributions) |

The installers put Network Mapper with the other applications (Applications on a Mac, Program
Files on Windows, `/opt/network-mapper` on Linux), add it to the Start menu or applications
menu, open company profiles (`.nmprofile`), maps (`.nmmap`) and offline designs (`.nmdesign`)
with it, and can be removed like any other application: Windows → Settings → Apps; Linux →
`sudo apt remove network-mapper`; Mac → drag it from Applications to the Trash. A running Network Mapper is closed before it is updated or
removed. The Windows installer also lets the app's discovery through Windows Firewall and
offers to download Npcap (for Milan / AVB); the Mac installer sets up Milan / AVB access.

### Updates

The app checks for a newer release at start-up and once a day (Settings → General →
**Check for updates automatically**; **Include beta releases** adds the betas). A newer
release opens a window with its What's New and **Download and Install**. The download is
checked against its checksum before it is installed, and the app reopens afterwards (on a
Mac, Installer opens; on Linux with the `.deb`, the software installer opens). **Help → Check
for Updates…** checks now, and **Help → What's New** shows this version's notes. The first
start of a new version shows its What's New.

On the very first start, the app offers a short tour of the window; **Help → Take the Tour**
shows it again.

To identify your Mac, choose Apple menu → **About This Mac**. "Chip: Apple M…" indicates Apple
Silicon.

### On a Mac

1. Open the `.dmg` and drag **Network Mapper** to **Applications**.
2. Open the application. The first time, macOS reports that it cannot check the application for
   malicious software, because the application is not signed with a paid Apple developer
   certificate. Click **Done**, then go to **System Settings → Privacy & Security**, scroll
   down, and click **Open Anyway** next to "Network Mapper". This step is required only once.
3. On first launch, the application offers to set up **Milan / AVB access** (see below). The
   `.pkg` installer has already set it up.
4. If macOS asks whether to allow Network Mapper to find devices on your local network, click
   **Allow**.

#### Milan / AVB access (one-time, Mac only)

Milan and AVB devices communicate over raw Ethernet, which macOS restricts to administrators.
As with Wireshark, the application therefore asks for your password **once** to grant access,
and does not ask again.

- If Wireshark is installed, access is already configured and the application does not ask.
- **Not Now** maps all other devices.
- **Scan → Set Up Milan / AVB Access** performs the setup later; **Scan → Remove Milan / AVB
  Access** reverses it.

The setup adds you to the `access_bpf` group and installs a start-up job
(`/Library/LaunchDaemons/com.networkmapper.chmodbpf.plist`, which runs
`/Library/Application Support/Network Mapper/ChmodBPF`) that allows that group to open the
packet filter devices, `/dev/bpf*`. This is the same mechanism as Wireshark's ChmodBPF. From
your next login, the application performs all scanning under your own account. For the session
in which you complete the setup, it instead starts its scanner as a separate root process. That
process responds only to the application (on 127.0.0.1, using a random key supplied at start)
and stops when the application quits.

### On Windows

1. For AVB and Milan devices, Npcap is needed. The installer offers to download it from
   npcap.com and starts its own setup (its license does not allow including it); with the
   one-file app, install [Npcap](https://npcap.com/#download) yourself. It is free, and the
   default options are correct. Without Npcap, all other functions still work.
2. Run `NetworkMapper-Windows.exe`. Because the application is not signed, Windows SmartScreen
   reports that it "protected your PC". Click **More info → Run anyway**.
3. The installer adds a Windows Firewall rule for the app (all network types). With the
   one-file app, if Windows Firewall prompts you, allow the application on **private networks**. It must be
   able to receive the devices' announcements. If the prompt was closed, or the scan finds
   nothing: **Windows Security → Firewall & network protection → Allow an app through
   firewall → Change settings**, and tick **Private** for Network Mapper (or remove its entry
   and run the app again to get the prompt back). The network must also be set to **Private**
   in Windows' network settings, not Public.
4. For Milan / AVB, run the app as administrator (right-click → **Run as administrator**).
5. **Help → Show Log File** opens the folder of the app's log
   (`%LOCALAPPDATA%\Network Mapper\Network Mapper.log`): what each scan found and any
   crash. Send it with a problem report.

### From the source code

The downloadable applications contain everything they need (Qt, SSH for switches, the
encryption for SNMPv3 and locked company profiles): nothing is installed with the Terminal. Each
build checks this (`--check-deps`). Only Npcap, for Milan / AVB on Windows, is installed
separately: its license does not allow other applications to include it.

Running from source requires Python 3.10 or later and Qt for Python. macOS's own `python3` is
3.9, which is too old: install Python from python.org (or `brew install python@3.13`).
`sh packaging/setup-env.sh` (VS Code: **Set up: Python environment**) makes `.venv` with the
newest Python 3.10+ it finds and installs the requirements; pip reporting that PySide6 6.12
cannot be found means the Python used is older than 3.10.

```
cd Network-Mapper
python3 -m pip install -r requirements.txt
python3 -m dante_mapper --demo              # the app, on a made-up 96 kHz show network
python3 -m dante_mapper --demo pa           # a made-up PA system (PA View)
python3 -m dante_mapper --demo laptop       # a laptop on two cards, on one switch
python3 -m dante_mapper --demo comms        # every intercom system read (Config page)
python3 -m dante_mapper                     # the app, scanning
python3 -m dante_mapper --json map.json     # scan once and save the map, no window
python3 -m dante_mapper --check-deps        # every package the app needs is installed
```

On a Mac, the application offers the one-time Milan / AVB access setup, as the built
application does. On Windows, install Npcap for AVB. To also receive the clock leader (PTP uses
ports 319 and 320) when running from the command line, run as root / administrator.

#### In VS Code

1. Install [VS Code](https://code.visualstudio.com) and
   [Python 3.10 or later](https://www.python.org/downloads/). The `python3` supplied with Xcode
   is version 3.9, which is too old. On a Mac, also run `xcode-select --install` once to install
   git.
2. Obtain the code: use **File → Open Folder…** on a copy
   (`git clone https://github.com/bacoj913/Network-Mapper.git`), or use **Clone Git
   Repository…** on the VS Code start page. Install the Python extension when prompted.
3. Run **Terminal → Run Task… → Set up: Python environment** once. This creates `.venv` and
   installs Qt. When VS Code asks, select `.venv` as the interpreter (or run **Python: Select
   Interpreter**).
4. Open **Run and Debug** (the play button in the sidebar), select a configuration and press ▶
   (or F5):

   | Configuration | What it runs |
   |---|---|
   | **Network Mapper** | The application, scanning every network card |
   | **Network Mapper: demo network** | The made-up show network; no hardware is required |
   | **Network Mapper: choose a network card** | Prompts for the card (`en0`, `Ethernet 2`, or its IP address) |
   | **Scan once to scan.json (no window)** | A scan without the window, written to `scan.json` |
   | **Tests** | The tests, in the terminal (they are also available in the **Testing** panel) |

   On Windows, run VS Code as administrator for AVB / Milan, and install
   [Npcap](https://npcap.com).
5. **Terminal → Run Build Task** (⇧⌘B on macOS, Ctrl+Shift+B on Windows) builds the app. It
   makes `.venv` if needed, installs what the build needs, runs the tests, builds, opens the
   built app on the demo network to check it, and packages it in `dist/`:
   `NetworkMapper-macOS-AppleSilicon.dmg` (or `-Intel.dmg`) on a Mac, `NetworkMapper-Windows.exe`
   on Windows. **Open the built app** runs it. The Mac build makes the app for the Mac it runs
   on; the Windows build needs a Windows computer. No GitHub Actions minutes are used.

---

## Interface overview

### The toolbar

- **On the left** are icon buttons (hover over each to see its name): **Sidebar**,
  **Settings** and **Rescan**; the **View** pop-up menu (Network View, Audio View, PA View,
  Comms View). Flash Front Panel is in Details, a device's right-click menu and Scan (Ctrl+I).
- **In the center** are the eight pages: Network, Config, Devices, Flows, Connections,
  Clock, Wireless and Log (⌘1–⌘8 (macOS) / Ctrl+1–Ctrl+8 (Windows)).
- **On the right** is the search field (⌘F (macOS) / Ctrl+F (Windows)). On the map, it finds a
  device; in Devices, Flows, Connections and Log, it filters the displayed content.

### The sidebar (left)

The sidebar provides navigation, similar to the sidebars in Finder and Mail. Click a section's
heading to collapse or expand it. To hide the entire sidebar, use the toolbar's sidebar button
or **View → Sidebar** (⌃⌘S (macOS) / Ctrl+Alt+S (Windows)).

- **Errors**: items that require attention, each shown in the color of its severity. Click an
  item to go to it. See [Errors and the Log](#errors-and-the-log).
- **Groups**: your quick-select groups. Select a group to show only its devices on every page
  (the map, Devices, Flows); select **All Devices** to show all devices again.
  - To create a group, right-click here (**New Group…**) or on a device (**Groups → New Group
    with This Device…**).
  - To add or remove devices, use a device's **Groups** menu.
  - Groups are stored by MAC address, as labels are.
- **Devices**: every device, by type. Click a device to locate it on the map.
- **Switches and Routers**: selecting a switch opens its ports and VLANs; selecting a router or
  access point selects it on the map.

### Details (right)

The Details panel shows the current selection:

- a **device**, with every subscription;
- a **switch**: model, firmware, VLANs, trunks, every port in use with its VLANs, and a link to
  its Config page;
- a **flow**.

Selecting a device also highlights the devices it sends to and receives from. Click an empty
area of any page to close the Details panel. If you close the Details panel yourself (**View →
Details**, or the Map Only workspace), the selection is shown in a small Details window instead.

### The status bar (bottom left)

Each time the application opens, **Choose Network Card** asks for the card to scan on, with the
last one used selected. Nothing is scanned until a card is chosen: **Not Now** leaves the
application idle until a card is chosen in the status bar.

- The **network card** being scanned. Select another card there to scan it, or click **…** to
  open all scan settings.
- The connection state: connected (green), scanning (amber), not connected (red), or no network
  card chosen (blue).

### Menus

- **File**: new offline design, open and save maps, Save / Load Routing, Import / Remove
  Company Profile, Company Profile Manager, Export.
- **Edit**: undo, copy, Find, Rename Device, Add Virtual Device, Clear Log.
- **Scan**: Rescan, Work Offline, Settings, Flash Front Panel, Scan Log (the scanner's own
  messages) and, on a Mac, Set Up / Remove Milan / AVB Access.
- **Network Tools**: Ping, Traceroute, Look Up Name, Trace Path. See
  [Network Tools](#network-tools).
- **View**: the pages; Network (Primary / Secondary / Both); zoom; the views (Network View,
  Audio View, PA View, Comms View) and Map Overlays; the panels, the Errors window, the Dante ↔ Milan Bridge and Show Toolbar; full
  screen. The application's appearance (theme, colors, text size) is set in **Settings →
  Appearance**.
- **Workspace**: your saved layouts. See [Workspaces](#workspaces).
- **Help**: this page, Keyboard Shortcuts (a list of every shortcut), Report a Bug… (saves a
  report file, then opens an email with it attached and a GitHub issue).

### Common tasks

- **Rescan** scans the network again (⌘R (macOS) / F5 (Windows)). This is normally
  unnecessary, because the map updates itself, as Dante Controller, Milan Manager and Hive do
  (see [Keeping up to date](#keeping-up-to-date)). Rescan is provided as a fallback.
- **Flash Front Panel** blinks the selected device's front panel (⌘I (macOS) / Ctrl+I
  (Windows)). See [Flash a device](#flash-a-device).
- **Rename a device**: right-click it on the map or in Devices, click **Rename…** in Details,
  or press F2. Your label is stored by the device's MAC address, so it persists across rescans
  and IP address changes. The device's own name remains visible in Details and Find; clearing
  the label restores it.
- **Audio View** (the View pop-up menu, Map menu, ⇧⌘A (macOS) / Ctrl+Shift+A (Windows)) shows only
  the audio devices and the network's own equipment (routers, access points, switches). It
  hides computers, printers, phones and other devices on the map, in Devices and in Find.
- **Hide Unresolved Devices** (the tag button beside the map's zoom buttons, Map menu, ⇧⌘U
  (macOS) / Ctrl+Shift+U (Windows), off by default) hides the devices that could not be named: those known only by their address or
  MAC, or by their manufacturer and address ("Netgear (10.0.0.9)"). Audio devices, network
  equipment and devices you have renamed are always shown.
- **Comms View** (the toolbar's View pop-up menu, Map menu, ⇧⌘C (macOS) / Ctrl+Shift+C
  (Windows)) shows only the intercom devices: Clear-Com and HME, RTS and Telex, Riedel,
  Green-GO and Pliant (by their maker, model or name; a Bosch device only as an RTS product such as OMNEO, ODIN, ROAMEO
  or a KP keypanel), with the switches and network equipment they are on. **Network View** is the
  ordinary map.
- **PA View** (the toolbar's View pop-up menu, Map menu, ⇧⌘P (macOS) / Ctrl+Shift+P
  (Windows): it switches between PA View and Network View) lays the map out as a
  PA seen from FOH, in the AV industry color code. FOH or the drive rack is at the top, stage
  right on the left and stage left on the right. An amp rack fed across the stage sits beside
  the rack that feeds it. Each switch header shows its cable tape and side tag. The first color
  is the network (primary brown, secondary red). The second color is the side for an amp rack
  (blue for stage left, red for stage right) or the zone in the round. Each amplifier row shows
  the colors of the cable it feeds, with the fanout label under its name ("BRN 1&2"). The
  colors come from the amplifier name and the **Amp Names** formats in your company profile
  (**File → Import Company Profile…**, see [docs/naming-profiles.md](docs/naming-profiles.md))
  or set by hand (right-click → **Set Cable Tape…**: a first and an optional second color, and
  the fanout label, in one window; **Clear** removes them). An amplifier whose name matches no
  format says so in Details, with example names of the formats for its zone. With **Both** networks shown, every amplifier is listed
  under its secondary switch too, and one missing from the secondary network is shown there
  grayed, marked *missing*. Other devices keep their usual rows.
- **Company profiles, locked with a vendor key**: one file with a company's naming
  convention, switch logins (SNMP communities, SNMPv3 users), device logins and PA View
  settings. It fills in what the user has not set; the user's own settings come first. A
  company writes it with the **Company Profile Manager** (**File → Company Profile
  Manager…**, or `python -m dante_mapper.profilemanager`) and locks it with a vendor key, so
  that the file reveals nothing and opens only with the key (AES-256-GCM). **File → Import
  Company Profile…** asks for the key once; the profile and key are then kept in that
  computer's settings. **File → Use Company Profile** turns it off and on without forgetting
  it. Its passwords are not shown in Settings or written to maps, exports or the Log. See
  [docs/company-profiles.md](docs/company-profiles.md).
- **Tables sort naturally**: numbers are sorted as numbers, so IP addresses, ports and names
  such as "AMP-2" and "AMP-10" appear in the correct order.
- **The application retains all settings and state** between sessions.

#### Save and load routing

**File → Save Routing** and **Load Routing** store every connection in a file, similar to
Milan Manager's network state.

- You can load the file on another day, or after someone has changed the routing. The
  application makes the connections that differ and clears the channels that the file's
  receivers should not have.
- Receivers that the file does not name are left unchanged.
- Before making changes, the application reports how many changes are required and which
  devices are not on this network.
- Loading onto the network requires **Change routing on the network** (see
  [Beta features](#beta-features)).
- On a saved map, loading edits the map. You can plan a show's routing offline, use **Save
  Map**, and load it onto the live network later.

#### Workspaces

The **Workspace** menu (or **Settings → Workspace**) offers the following:

- **Default**: both side panels.
- **Map Only**: no side panels.
- **Troubleshooting**: both panels, on the Devices page.
- **PA System**: both panels, the map in PA View, both networks shown.
- **Your own**: **Save Workspace…** stores which panels are shown and their sizes, the page,
  Primary / Secondary / Both, the filters, PA View and whether the company
  profile is used.

**Settings → PA View** holds the PA View settings: on or off, its style
(cable tape, or split header), each class's color (primary, secondary, stage left, stage
right, spares, amplifiers with no cable color), what L and R in names mean, the **Secondary
Colors** of switches (**By Switch**, set by hand for a switch such as a delay rack; else **By
Switch Zone**, Z1 to Z8 or a compass point in its name, optionally the company profile's amp
zone colors; else **By Order From FOH**), the amplifier rows (the "Boxes not set" placeholder, listing devices under their
secondary switch too), the palette, and Import… / Export… of the whole color code. A company
profile's PA View settings sit under these. The company profile (with its **Amp Names** formats)
is in **Settings → General**; it and its vendor key belong to the computer. Saved workspaces
keep whether PA View is on and the profile is used.

The Details panel opens automatically when you select an item.

To open the application in the same state every time, select **Settings → General → Start with
default settings each time**. At each start, the application then discards the window layout,
panels, overlays, filters, theme, scan settings and the Log, and opens in the Default
workspace. It retains your device logins and switch passwords, your saved workspaces, custom
labels, placements, groups and Open Recent.

#### Appearance

- **Dark Theme** (**Settings → Appearance**) switches between the dark and light themes.
- **Vibrant Colors** (**Settings → Appearance**) shows routers, switches and access points with
  header bars in their full color; when it is off, a more subdued tint is used.
- **Color-blind mode** (**Settings → Appearance**) replaces the colors with a set that is
  distinguishable regardless of the type of color blindness (the Okabe and Ito palette, which
  does not place red against green). Errors become vermillion and warnings yellow, and their
  marks also change shape: errors are squares and warnings are triangles, wherever a status
  light is shown.
- Every color is verified to be clearly legible against its background in both themes.

---

## The pages

### Network map

Each switch is a node with its devices listed beneath it, showing name, port and status.

- Switches are arranged as a tree beneath the switch they connect to. The top is the switch of
  the clock leader (★), else a switch named FOH or DRIVE, else the switch in the middle of the
  network. On a venue network whose router is in the middle, the router is at the top.
- Each link leaves the side of a switch and enters the top of the switch beneath it, labeled
  with the ports and speed.
- The map is laid out to match the shape of the window and scaled to fill it. It continues to
  fit as you resize the window or rescan. Once you zoom or pan, the map remains in that
  position until you press **Zoom to Fit**.

See [The map](#the-map) for more information.

### Devices

Every device is listed in one table. Click a column heading to sort; the search field filters
the table. Long text is truncated, and the full text is shown on hover.

- **First**, the most frequently needed information: name, **status** (its errors and warnings,
  in color, each shown in full on hover; sort by status to see the most severe first), type
  and protocol, IP address, switch and port, model.
- **Next**: sample rate, clock (leader or follower, and whether an AVB / Milan device's media
  clock is locked or unlocked, as shown in Hive), channels and power.
- **Last**, the network details: speed, VLAN, secondary, MAC.

### Flows

The routing grid, as in Dante Controller and Milan Manager.

- **Dante** and **Milan / AVB** each have a separate grid, because they cannot route to each
  other without a bridge.
- Transmitters are listed across the top and receivers down the side. A receiver's channels
  are the audio it takes from the network: on a stagebox they feed its outputs; on an
  amplifier, its inputs.
- Each device expands into its channels (or AVB streams). Click a device's name to collapse it
  to one row or expand it again.
- Devices are always sorted by name, and channels in their own order. Making or breaking a
  connection never moves a row or column, and the grid retains its scroll position.
- **Ctrl-click** (⌘-click on a Mac), as in Dante Controller: on a crosspoint between two
  channels, routes a diagonal from it (that channel, then each next receive channel from each
  next transmit channel, while both devices have one). Where two devices meet, routes channel
  1 to 1, 2 to 2, and so on; if they already have subscriptions between them, clears them
  all.

The grid displays the following:

- **A tick** where a receive channel is subscribed to a transmit channel: green when audio is
  flowing, amber or red when it is not.
- **A receive channel with a problem** also indicates it on its own row: the row is shown in
  amber or red, the problem is named at the right ("● Unresolved"), and the full description is
  shown on hover. The device's row indicates the problem as well.
- **A dot** where two devices' own rows intersect indicates that audio is routed between them.
  Click it for the details.

To change routing:

- Click the intersection of a receive channel and a transmit channel to connect them; click it
  again to disconnect them.
- This requires **Settings → Beta → Change routing on the network**, or working offline.
- The application sends a Dante subscription (ARC, to the receiver) or an AVB / Milan stream
  connection (ACMP `CONNECT_RX` / `DISCONNECT_RX`, to the listener).
- Each change is recorded in the Log.
- On a saved map, changes edit the map (offline editing); **Save Map** stores them.

### Connections

An overview of which devices send to which, similar to Milan Manager's overview.

- Talkers are listed on the left and listeners on the right, with a line for each connection
  in its status color.
- Two dots on each device indicate whether it is on the primary and the secondary network.
- **Streams** draws one line per pair of devices; **Channels** expands every device into its
  channels, with one line each.
- In **Channels**, drag a talker's channel onto a listener's channel to connect them, and
  right-click a line to disconnect it (with routing changes turned on, or offline).
- Hover over a device to highlight its connections; click the device, or a line, for the
  details.

### Clock

The clocks that the audio is synchronized to.

- **A card for each clock domain**:
  - Dante PTP: its leader, whether that is the preferred leader, how many devices follow it,
    and the sample rates in use.
  - Milan / AVB gPTP: its grandmaster (often an AVB switch), its followers, and how many media
    clocks are locked.
- **The clock problems**, in their severity colors.
- **Every clocked device**: its role (★ leader), domain, leader or grandmaster, sample rate (a
  rate that differs from the rest is shown in amber) and media clock (unlocked is shown in
  red). Click a device for its details.

### Config

This page shows the configuration of one device at a time: a switch, an intercom device or a
Dante device. Choose it in the **Device** list, or select it anywhere in the app (on the map,
in Devices, in Details): the page follows the selection. A device's right-click menu has
**Show Config**. The page was called Switches in earlier versions; saved workspaces still open
on it.

For a switch, the page is sized to fit the window. Columns with no content are hidden; long
names are shortened, with the full text shown on hover. Select one of five sections with the
segmented control beside the switch's name:

- **Ports**: every port (shown as **Port 6**; the switch's own name for it, such as Gi1/0/6,
  and its description are shown on hover), with:
  - the connected device, link state and speed (half duplex is flagged);
  - **access or trunk**, the **native (untagged) VLAN** (in the VLAN's color) and **tagged
    VLANs**;
  - LAG, PoE, cable, flow control, EEE, QoS trust, errors and drops.

  The **front panel** above the table shows every port in its physical position on the switch.
  - Green indicates a link at one gigabit or faster, amber a slower link, and gray no link.
  - A red frame indicates errors, a bar indicates a trunk or LAG, and ⚡ indicates PoE.
  - A band across a port's top shows its untagged VLAN's color (Settings → Switches → VLANs,
    or the company profile's); the key below lists the colored VLANs in use.
  - Hover over a port for its details; click it to locate it in the table.
- **Statistics**: each port's unicast, multicast and broadcast packets in and out since the
  switch started, its discards and errors, and the proportion of broadcast traffic in what it
  receives (amber above 1%, which may indicate a loop or an excessively chatty device).
- **VLANs**: every VLAN with its untagged and tagged ports, IGMP snooping and querier.
- **Health**: CPU, uptime, PoE usage, and every sensor the switch reports (ENTITY-SENSOR-MIB).
  - Temperatures (amber above 70 °C), fans (amber when stopped), voltages.
  - Transmitted and received light levels of SFP optics (amber below −14 dBm received, which
    indicates a dirty or long fiber).
  - Each warning is also listed in Errors.
- **Running Config**: the running configuration of a switch read over SSH, as the switch
  reports it, with passwords and SNMP communities hidden. A switch read over SNMP has none.

Switches found but not read (heard over LLDP or CDP, or found by Netgear or Ubiquiti
discovery) are listed too, marked **(not read)**: the page shows what is known about the
switch, this computer's port on it, and why it could not be read.

A switch that restarted between scans (indicated by a decrease in its uptime) is recorded in
the Log.

For an intercom device, the sections depend on the system (see
[Intercom systems](#intercom-systems)). For a Dante device, its settings, as in the Device
Settings window (right-click it → **Device Settings…**):

- **Device**: name, sample rate, encoding, latency, preferred leader, AES67, reboot.
- **Channels**: transmit and receive channel names.
- **Network**: redundant or switched, and each interface's address.

They are read only unless **Settings → Beta → Change device settings** is on. On a device that
is also an intercom device, they follow its own sections as **Dante**, **Dante Channels** and
**Dante Network**.

#### Intercom systems

A beta feature: turn it on in **Settings → Beta → Intercom Systems → Read intercom systems**
(with **Enable beta features** on). Network Mapper then reads intercom systems after each scan,
and the live state of beltpacks and gateways every 5 seconds between scans. Everything is read
only. The intercom demo (`--demo comms`) always shows them.

| System | Read with | Config sections |
|---|---|---|
| Clear-Com FreeSpeak II base, HelixNet, LQ, Arcadia, FreeSpeak Edge | CCM, the station's web page interface (HTTP, port 80); Arcadia and FreeSpeak Edge with a login | **Beltpacks** (role, transceiver, battery, time left, link, RSSI, talking), **Stations** (remote stations, speaker stations, panels: role, state), **Transceivers**, **Channels** (members, talking, call), **Roles** (the beltpacks and stations that have each role, its keys), **Role Settings** (each key's channels and settings, and the role's other settings), **Ports** (2-wire, 4-wire, station, program, GPI / GPO) |
| Riedel Artist, and Bolero in integrated mode | RRCS, on the gateways in Settings → Beta → **RRCS Gateways** | **Gateway** (net name, version, state), **Frames**, **Ports** (panels, beltpacks, 2-wire, 4-wire: address, type, keys, state), **Conferences**, **Panel Keys**, **IFBs**, **Groups**, **Trunk Lines** |
| Riedel SmartPanel | its WebSocket (`ws://PANEL/websocket`), on every Riedel device that is not an RRCS gateway | **Panel** (type, serial number, firmware, health, Artist connection), **Network** (Media 1 and 2, Config, Expansion), **Clock** (PTP), **Alarms** |
| Riedel Bolero, standalone | Bonjour (its web page), SAP (its AES67 streams) | **Antenna** (with a link to its web page), **Streams** |
| RTS ODIN and other OMNEO devices, any AES70 device | AES70 (OCA), on the port it announces (`_oca._tcp`) | **Device**: manufacturer, model, firmware, serial number, state |
| Green-GO (MCX, BPX, Q4WR, SI, …) | OSC, through Green-GO's OSC remote script | **Channels** 1 to 6 (talk, call, cue, listen, level), **Levels** |
| Clear-Com FreeSpeak II on an Eclipse frame (E-IPA), Pliant CrewCom | Identified only | **Device**, with the reason it cannot be read |

Notes:

- A FreeSpeak II base's CCM interface has no login: anyone who can reach the station can
  change it. Keep the station on the production network, away from guest networks.
- An Arcadia or FreeSpeak Edge asks for a login. In **Settings → Device Logins**, set
  **Clear-Com CCM User** and **Password** for every station, or add a login for one station
  (its name or IP address, **Clear-Com CCM**, its user and password), which comes first. A
  company profile can hold both. Without any, the factory login (admin / admin) is tried. A refused login is reported: "login refused".
- A station that refuses HTTP is read over HTTPS. It presents its own certificate, which
  cannot be checked: the login is sent encrypted, but to whatever answers at that address.
- Green-GO answers only with its OSC remote script loaded on the device, and this computer's
  address set as the script's `remoteIP`. The control port (8000 unless changed in the script)
  is set in Settings → Beta → **Green-GO OSC Port**. Wireless beltpacks and antennas (WBPX,
  WAA) do not run scripts.
- The Details panel of a CCM station lists its roles, who has each one and its keys, with
  links to **Roles** and **Role Settings** in Config. An AES70 device shows its own role.
- Bolero in standalone mode keeps its beltpacks, their roles and keys on each antenna's web
  page, with no interface to read them. In integrated mode they are Artist ports, read over
  RRCS.
- RRCS record fields are not fully documented. To check what a gateway answers, run
  `python -m dante_mapper.rrcs ADDRESS`: it prints each method's field names and record
  counts, never their values.
- A station with separate management and Dante ports (an Arcadia set up that way) is on
  the map twice, once per port. Right-click one → **Same Device As…** and choose the other to
  show them as one device (kept by MAC address; **Separate Devices** undoes it). Or turn on
  **Settings → Beta → Intercom Systems → Join a station with its Dante port**: a Clear-Com
  Dante port that does not answer CCM is joined with the station when the map has one of
  each.
- Beltpacks are not on the map: they connect by radio, not to a switch port. Their base
  station, and the transceivers and antennas on the network, are on the map.
- Bolero's AES67 streams are announced every 30 seconds: they appear within half a minute of a
  scan. Bolero needs a PTPv2 clock leader; a network with Bolero antennas and none is reported.
- FreeSpeak II on an Eclipse frame is configured in EHX only, and Pliant CrewCom with CrewWare
  over USB: neither has a network interface to read.

Reported in Errors: a beltpack battery under 20%, a beltpack radio link under 30%, a
transceiver offline, an RRCS gateway not connected to Artist, a SmartPanel not connected to
Artist, with a health warning, an active alarm or its Media 1 link down, and a device that
could not be read. Recorded in the Log between scans: a beltpack, station or transceiver going offline or
coming back, a low battery, and a beltpack or station taking another role.

### Log

The network's history, similar to the event logs in Dante Controller and Milan Manager. See
[Errors and the Log](#errors-and-the-log).

---

## The map

### Colors and symbols

| On the map | Means |
|---|---|
| Colored bar at the left of a row | Blue: Dante. Orange: amplifier. Green: AVB / Milan. Gray: other device |
| Port on the right of a row (Switch Ports overlay) | Amber: slower than one gigabit (for example, 100 Mb/s). Red: the port has input errors |
| ★ | Clock leader (on a switch: the gPTP grandmaster, an AVB switch) |
| ● red / amber | A problem with that device (see its status) |
| ○ green / amber | Powersoft amplifier on / in standby |
| **D** / **M** / **AVB** | A Dante device / a Milan device / an AVB device |
| **CTL** | On a control network (a VLAN named control, ctrl, mgmt, …) |
| **TRUNK** / **LAG** | On a switch port that carries several VLANs (a trunk) / that is in a link aggregation group. Also on a router's card. **Settings → Map → Ports** turns them off |
| **NEW** | A virtual device added to an offline design |
| **Router** (pink) | A router. The router this computer uses as its default gateway is labeled "Router (default gateway)" |
| **Switch** (steel blue) | A switch, managed or unmanaged |
| **Wi-Fi AP** (terracotta) | A wireless access point |
| **ISP** (sky blue) | The internet service provider beyond the default gateway (see [The ISP node](#the-isp-node)) |

Routers, switches and access points are the network's own equipment. Each type has its own
color on its node and tag, and Audio Devices Only continues to show them.

A device with an **error** flashes its entire row; a device with only **warnings** flashes only
its status light (see [Errors](#errors)). Flashing lights can be turned off in **Settings →
Appearance**.

### Navigation

- **Zoom to Fit**: use the four-corners button at the top right of the map (beside − and +),
  the Map menu, or ⌘0 (macOS) / Ctrl+0 (Windows).
- **Zoom**: pinch on a trackpad, or use ⌘ + scroll (macOS) / Ctrl + scroll (Windows); the map
  zooms around the pointer. You can also press **−** / **+**.
- **Pan**: drag the map, scroll (with two fingers on a trackpad; Shift + scroll to move
  horizontally), or use the arrow keys.
- **Find a device**: press ⌘F (macOS) / Ctrl+F (Windows) and type part of a name, IP address,
  MAC address, model, manufacturer or port. The map moves to the first match and highlights
  the others. Press Enter for the next match, Shift+Enter for the previous match, and Esc to
  close.
- **Show on Map / in Devices / Its Switch Port** (in a device's context menu): the relevant page
  opens and highlights the device. On the map, a ring flashes around it; in Devices, its row is
  selected; in Switches, its port is selected in the table and on the front panel.
- The current selection is retained through each new scan.

### Right-click menus

- **A device**: rename, flash, copy its name / IP / MAC, open its web page, show it on the map,
  in Devices or on its switch's ports, Groups, Network Tools.
- **A switch**: its ports and VLANs, copy its address, open its web page, Network Tools (and,
  offline, **Add Virtual Device Here…**).
- **The map**: zoom, find, rescan, export.
- **Status**: copy.

### Placing a device under a switch

The application cannot determine the ports of switches it cannot read (those without SNMP).
You can place devices manually:

- Drag a device onto an unmanaged switch, access point or router on the map, or right-click it
  and choose **Move Under**.
- The placement is stored by MAC address. **Restore Original Location** reverses it.
- Devices whose port is unknown are listed under the router.

### Arranging the map

To arrange the map yourself, drag a switch by its title bar. Everything under it moves with
it: its devices, and the switches below it with their devices. The lines follow while you
drag, and the link to the switch above bends to reach the new position. Line corners are
rounded; for square corners, turn off **Settings → Map → Rounded line corners**.

- The positions are stored, and remain after a rescan or restart.
- To return a single switch to its original position, right-click it and choose **Reset
  Position**. To return all of them, choose **Map → Reset Switch Positions**, or right-click
  the map background.
- Dragging a device (rather than a switch) still places it under a switch, as described above.

### Map Overlays

Open **Map → Map Overlays**. Each overlay is turned on and off independently, and its state is
retained.

- **Switch Ports** (off by default): each device's port on its row ("Port 5"), in amber when
  slower than one gigabit and in red with input errors. When the overlay is off, the port is
  still shown on hover and in Details.
- **VLANs** (on by default): each device's VLAN tag on its row, in the VLAN's color, and
  **CTL** for a control VLAN. Off: the VLAN is still shown on hover and in the Details panel.
- **Traffic (Up / Down)**: each device's traffic ("↓12 ↑3.4 Mb/s") beside its port, and each
  switch link's traffic in both directions above the link. The values come from the switches'
  byte counters, read over SNMP every 5 s while the application is monitoring.
- **Link Load Colors**: a switch link turns amber above half of its capacity and red above
  80%.
- **Ping Times** (off by default): each device's response time ("0.4 ms"), in amber when slow
  or losing replies. "No reply" is shown in red when a device stops responding, and in gray for
  a device that has never responded. Many devices do not respond to pings (for example, because
  of the Windows firewall, a phone in sleep mode, or Wi-Fi client isolation, which Meraki and
  other venue Wi-Fi networks often use). A device that stops responding is shown in Errors and
  the Log regardless of whether Ping Times is on (see [The Log page](#the-log-page)). While the
  overlay is on, the application sends one small ping per device every 10 s.
  (Ping cannot show traffic; see [Why speeds need switches](#why-speeds-need-switches).)
- **Cable Lengths** (Beta): each device's cable length ("49 m"), or its fault in red, from the
  switches' cable tests; for Milan / AVB devices, an approximate length ("≈ 12 m") derived from
  the link delay measured by the clock protocol (see [Cable lengths](#cable-lengths)).
- **Link Labels** (off by default): the ports and speed on each switch link ("Port 9 ↔
  Port 9 · 1 Gb/s"). When the overlay is off, they are shown on hover.

A row always retains its port, marks, tags and at least the beginning of its name. The values
occupy the remaining space and are shortened if necessary (the full text is shown on hover).

### Card width

**Settings → Map → Card width** sets the width of each switch's card:

- **Standard** or **Wide** (long names are shortened);
- **Fit contents**: each card is as wide as its longest row requires, and grows and shrinks
  as overlays are turned on and off.

---

## Network Tools

Network Tools has its own menu (between Scan and View), and is also available as **Network
Tools** in the context menu of a device or switch. Each tool operates on the current selection,
or prompts for an address or name.

- **Ping…** (⇧⌘P (macOS) / Ctrl+Shift+P (Windows)): sends four pings using the computer's own
  `ping`, and reports whether the target answered and how quickly ("4 of 4 answered · 0.4 ms
  average, 1.1 ms slowest").
- **Traceroute…**: lists the routers on the path to the target, hop by hop, with their times.
  This is useful for internet destinations, or for a device on another subnet.
- **Look Up Name…**: returns the name for an address, or the address for a name.
- **Trace Path To…** (⇧⌘T (macOS) / Ctrl+Shift+T (Windows)): shows the path from the selected
  device to a device you select, switch by switch and port by port, for example:
  `FOH-CONSOLE → SW-FOH (Port 1 → Port 9) → SW-STAGE (Port 9 → Port 5) → AMP-SUB`.
  - The switches and cables along the path are highlighted on the map, and the hops are listed.
  - The trace follows the network currently shown (primary or secondary).
  - **Clear Path**, or selecting another item, removes the highlight.

Results are collected in the Network Tools window (**Show Results**; use **Copy** to transfer
them elsewhere), and each result is recorded in the Log. The tools only read the network, so
they are always available.

---

## The ISP node

The ISP node represents the internet service provider (ISP) beyond the default gateway, and is
joined to the gateway router on its WAN link. When the router is at the top of the network
(the usual case), the node appears at the top of the map; when the router is connected to a
switch further down, the node hangs from the router so that the switch layout is preserved. Its
name shows the provider (for example, "ISP · Comcast Cable"; the demo shows "Demo ISP"). The
line beneath it shows the WAN (public) address and latency ("WAN 203.0.113.45 · 9 ms"), or
"WAN down: no response".

- The node is off by default. Turn it on in **Settings → Map → ISP / WAN**, or with ⇧⌘I (macOS) /
  Ctrl+Shift+I (Windows). The setting is retained.
- Click the node for the details.
- The WAN address and ISP are obtained from **ipinfo.io**, queried once per scan (one HTTPS
  request; no information about your network is sent). If that request fails (for example,
  because a Python installation without its certificates cannot verify HTTPS), the application
  queries **ip-api.com** over plain HTTP instead.
- The latency is measured by pinging **1.1.1.1** and **8.8.8.8** every 10 s.
- The WAN going down (no response three consecutive times) and recovering are recorded in the
  Log.
- The node is not available in the original map style (the `original-map-style` branch), which
  has no router node to attach it to.

---

## Errors and the Log

### Errors

The **Errors** list in the sidebar shows items that require attention, each in the color of
its severity. Click an item to go to it.

- A device with an **error** (a condition that stops audio now, such as a failed subscription,
  no clock leader, or a device offline) flashes its entire row on the map, in the sidebar and
  in Devices.
- A device with only **warnings** (conditions that do not stop audio, such as a slow link,
  input errors or drops) flashes only its status light.
- **Errors window**: double-click an error, or choose **View → Errors Window** (⇧⌘E (macOS) /
  Ctrl+Shift+E (Windows)). The window shows every error in full and updates with each scan.
- Right-click an error and choose **Show in Log** to show it in the Log.
- A device that has **gone offline** remains an error here and in the Errors window until it
  returns, even though it is no longer on the map. If it was disconnected intentionally,
  right-click it and choose **Clear This Offline Device**, or **Clear All Offline Devices**.

### Keeping up to date

After the first scan, the map updates itself; rescanning is not necessary:

- **Dante devices** announce changes (a subscription, a name, a sample rate) on Dante's
  notification multicast (224.0.0.231:8702). The device that changed is read again
  immediately over Dante control, and the map shows the change.
- **Milan / AVB devices** are asked at each scan to report their changes (ATDECC unsolicited
  notifications, as used by Milan Manager and Hive). A device that changes is read again
  immediately, as is a listener whose stream is connected or disconnected by any controller.
- **Switches**: the port assignment of each device is read again every 60 s, so a device moved
  to another port moves on the map.
- **Optional safeguard**: with **Read Dante and AVB devices again every 30 s** on (Settings →
  Scan, off by default), every Dante and AVB device is also read again every 30 s, in case a
  notification was missed. Only changed items are redrawn on the map.
- New devices joining, and any device or switch going offline, are shown within seconds (see
  [The Log page](#the-log-page)).

### The Log page

The Log continues to listen between scans and records events as they occur. No rescan is
required.

**Live events** (within seconds):

- A Dante device going offline when its heartbeats stop, and coming back online.
- **Any device or switch going offline**: every device and switch on the map is pinged in the
  background. Audio devices, switches, routers and access points are pinged every second, and
  all other devices every 10 s. A device that was responding and misses three consecutive pings
  is considered offline (after about 3 s for audio devices and switches); it is considered back
  online as soon as it responds. A phone or tablet is reported as "not responding (asleep or
  offline)", as a warning, because such devices sleep. A device that has never responded to
  ping (many do not, because of the Windows firewall or Wi-Fi client isolation) is not
  evaluated in this way.
- **A new device joining**: the device appears on the map within seconds, without a rescan, as
  in Dante Controller. A Dante device detected by its heartbeat is read for its name and
  channels; any other new address is named by reverse DNS.
- The clock leader changing, or no clock leader being detected.
- An AVB / Milan entity departing, restarting, or no longer advertising itself.
- AVB stream connections made or broken by any controller (Hive, Milan Manager, this
  application).
- A device that goes offline is shown as offline immediately, on the map, in Devices and in
  Errors, until it is detected again.

**Between scans**:

- The first scan lists every device and switch found, and every problem. Subsequent scans list
  every change.
- At startup, the application compares the network with the last scan it recorded, even from an
  earlier session, so it reports what changed while it was closed.
- Problems appearing and clearing (including problems the devices report themselves).
- Devices and switches going offline and coming back online; a switch restarting.
- The clock leader changing.
- Increases in switch ports' input errors and output discards.
- Increases in Milan / AVB devices' own error counters (lost media lock, lost packets, late
  timestamps, link down, …), and a device restarting (its counters restart from 0).

**Also recorded**: the scanner's own warnings (a switch not responding, AVB not searched, a
cable test failing) and your own actions: rescans, routing changes, flashes and settings.

**Reading the Log**:

- Each severity has its own color, on the row and on the event itself: red for errors, amber
  for warnings, blue for information, and green when a problem clears.
- You can show all events, errors and warnings, or errors only. The search field filters the
  Log.
- Double-click an entry for a window with all of it (time, severity, source, full text), with **Copy** and **Show on Map** (or **Show Ports**) for its device or switch.
- **Export CSV** saves the entries currently shown.
- The last 1000 entries are retained between sessions (this can be changed in **Settings →
  Errors & Log**).

**Clear Log** (the Log's **Clear** button, or **Edit → Clear Log**):

- Empties the Log.
- Also removes errors that are only counts so far (a switch port's input errors or discards,
  since switch counters only increase) from the Errors list and Errors window. Each such error
  returns if its count increases again.
- Problems that still apply (a device offline, an unresolved subscription, a VLAN mismatch, a
  slow port) remain until they are resolved.

---

## Settings

**Settings** (⌘, (macOS) / Ctrl+, (Windows)) is organized like System Settings on a Mac, with a
page for each area:

| Page | What it sets |
|---|---|
| **General** | The action taken when the application opens (scan after the network card is chosen, open the last map, or start a new offline design); starting with default settings each time; automatic rescanning (never, or every 30 s to 15 min); the company profile (use, import, remove, **Show Contents…**, **Profile Manager…**) |
| **Appearance** | Dark theme, Vibrant colors, Color-blind mode, text size, flashing lights on or off, tooltip delay |
| **Workspace** | Select a workspace, save the current layout as a workspace, delete your own workspaces |
| **Map** | Link labels, Audio Devices Only, the network shown, card width |
| **PA View** | On or off, its style, the color of each class, L and R in names, switches' secondary colors (by switch, by switch zone, by order from FOH), amplifier rows, the palette |
| **Scan** | The network card (every card, **every card except Wi-Fi**, or one card; with one card chosen, devices seen through other cards are left out) and the secondary network's card; the listening duration; AVB / Milan; probing every address on the subnet (each card's own /24
at most, skipping addresses already in the ARP cache, paced at 100 packets per second per
network so that small devices are not overrun); querying Powersoft amplifiers for their on or standby state; **Remove devices that do not answer on Rescan** (off by default: a Rescan pings the devices known only from this computer's ARP cache, which keeps unplugged devices for minutes, and removes those that do not answer); **Read Dante and AVB devices again every 30 s** (off by default) |
| **Switches** | **Find switches and other network equipment automatically** (on by default), the **Read community** used to find them, **Additional switches** for any switch that is not found automatically, **VLANs** (a label, color and usage note for each VLAN number, such as 4000 Management; the label is shown on the Config page, Details and exports, the color on the Config page and as a tag on each device's row on the map; the company profile's VLANs are listed in gray), the **SNMPv3** user (authentication and privacy), and **SSH / Telnet**: read a switch that does not answer SNMP over its command line (on by default), **Also try Telnet** (off by default), and the switch **User** and **Password** |
| **Device Logins** | The user and password for Powersoft amplifiers; the user and password for Clear-Com CCM stations (Arcadia, FreeSpeak Edge) without a login of their own; logins for specific devices (by name or IP address): Powersoft, Switch (SNMPv2c), Switch (SNMPv3), Switch (SSH / Telnet), Clear-Com CCM |
| **Errors & Log** | Keeping devices that went offline in Errors; notes (blue) in the Errors list; the number of Log entries to keep |
| **Beta** | Each beta feature, turned on individually (see [Beta features](#beta-features)) |

- **Restore Defaults** restores the current page to its default settings.
- **Device Logins** can hold an amplifier's own user and password, a switch's own read and
  write communities, or a Clear-Com station's CCM login. They are stored on this computer and sent only to the device they belong
  to. A switch's own login takes precedence over the passwords on the Switches and Beta pages.

---

## Beta features

Beta features are functional but new. Use them only on a network that you can restore if a
problem occurs. **Until you turn a beta feature on, the application only reads the network.**

Turn beta features on in **Settings → Beta → Enable beta features**, then select the features
you want. Each feature can be enabled individually:

- **Change routing on the network**. This enables:
  - Flows: click to subscribe or clear a Dante channel, or to connect an AVB / Milan stream.
  - Connections: drag to connect, right-click to disconnect.
  - **File → Load Routing** onto the network.
  - When going back online: Apply Design Routing.
  - **Ask before each change** adds a confirmation to every change.
- **Change device settings**: right-click a Dante device → **Device Settings…** (see
  [Dante device settings](#dante-device-settings-beta)), and Powersoft amplifiers' **Turn On**
  and **Standby** (see [below](#powersoft-amplifiers-on-and-standby-beta)). **Ask before each change** applies here
  too.
- **Cable tests**: measure cable lengths with the switches' own cable tester.
  - **Test**: "Ports with no link only" (safe during a show) or "All ports" (each device's link
    drops for about 2 s).
  - **Write community**: the switches' SNMP write community (the Netgear default is "private").
    Reading a switch never requires it.
  - See [Cable lengths](#cable-lengths) for details.
- **Intercom systems**: read Clear-Com, Riedel, RTS / OMNEO and Green-GO systems, shown in
  the Config page (see [Intercom systems](#intercom-systems)). Read only. **RRCS Gateways**:
  the Riedel Artist gateways to read; **Green-GO OSC Port**: the port of Green-GO's OSC
  remote script.
- **Dante ↔ Milan Bridge**: enables **View → Dante ↔ Milan Bridge** (see
  [below](#dante--milan-bridge-beta-groundwork)).

When a feature is off, the corresponding actions are refused, with a note in the status bar and
the Log (and, the first time, a message with a button that opens the Beta settings). Cable tests
and the bridge are not offered at all.

**Always available, without beta features:**

- **Flash Front Panel**: it only blinks a device's lights.
- **Working offline**: it changes your design, not the network.
- **Network Tools**: they only read the network.

### Dante device settings (beta)

Right-click a Dante device → **Device Settings…**. The window has three tabs, and each setting
has its own **Apply** button. Every change is written to the Log.

| Tab | Settings |
|---|---|
| Device | **Rename**, **Reset Name**; sample rate (44.1 to 192 kHz), encoding (PCM 16, 24 or 32), latency (0.25 to 5 ms; the window reads the device's current values and range); preferred leader; AES67 mode; **Reboot…** |
| Channels | Transmit and receive channel names: edit names, then **Apply Names**; **Reset Selected** restores the default names |
| Network | Redundant or switched; each interface's address: DHCP or static (IP address, subnet mask, gateway, DNS server) |

- Changes are sent with Dante's own control messages (UDP 4440 and 8700), as Dante Controller
  sends them, from the network card that reaches the device.
- AES67, the network mode and addresses take effect after a reboot. A wrong static address
  can make a device unreachable from this computer: check the subnet first.
- A device locked by Dante Domain Manager refuses these changes.
- The map shows the new name, channel names, sample rate and latency after the next scan
  (the window starts one).
- The window shows the encoding, AES67 and preferred leader the device reports (see [Dante
  device status](#dante-device-status)); a control marked "Not reported" has no report yet.

### Powersoft amplifiers: on and standby (beta)

Right-click a Powersoft amplifier → **Turn On** or **Standby**; right-click a group in the
sidebar → **Turn On Amplifiers** or **Standby Amplifiers** for every amplifier in it. This
requires **Settings → Beta → Change device settings**. The command is the one the Armonia power
button sends (the amplifier's HTTPS API, port 4843), with the amplifier's login from
**Settings → Device Logins**. After each command the application reads the state back and
writes it to the Log. A refused login (401) or an amplifier controlled by an ArmoniaPlus system
(409) is reported there.

Discovery sends Powersoft's discovery request from each network card, from port 50004 as the
Armonia button does. An amplifier that answers from more than one address (its control and Dante
interfaces) is one device, matched to its Dante device by any of those addresses.

### Dante device status

Dante devices report their own status on Dante's status multicast (224.0.0.231, port 8702),
which the application listens to while monitoring: what a device announces is shown within
about a second. Port error counts come from the heartbeats every Dante device sends
continuously (224.0.0.233, port 8708), so no requests are sent for them. Each device is asked
for the rest of its status (link speed included) once after each scan, and not again until the
next scan. From these reports:

- **Clock**: whether the device is synchronized, leader or follower, preferred leader, and its
  clock source. Checked against the PTP the application hears itself: a device that reports
  itself leader while another leader is heard, or that PTP shows in a different role, is listed
  in Errors.
- **Link speed**: checked against its switch port when the switch is read; without a managed
  switch, a link under 1 Gb/s is listed.
- **Each port's statistics**: receive and transmit errors since the device started (listed in
  Errors and Details; new errors are logged as they appear), each port's link speed (checked
  against its switch port on that network), and a redundant device's secondary link going down
  and coming back.
- **Changes waiting for a reboot**: sample rate, encoding, AES67, redundancy and addresses.
- **Dante Domain Manager lock**.

Changes are written to the Log as they arrive; current problems are in Errors. **Device
Settings…** shows the reported encoding, AES67 and preferred leader.

### Dante ↔ Milan bridge (beta, groundwork)

**View → Dante ↔ Milan Bridge** configures a bridge built into the application. Dante devices
in AES67 mode connect through this computer to Milan / AVB devices, and in the reverse
direction. The bridge window shows:

- the bridge's settings (name, sample rate, channels in each direction, AES67 addresses);
- a readiness checklist based on the scan (Dante devices and their clock, the sample rate,
  Milan devices and the gPTP grandmaster, raw Ethernet access);
- every bridged channel;
- what the bridge will announce on each side: the AES67 streams' SDP, and the Milan entity.

This is groundwork. The audio engine, the controller-facing side of the Milan entity, and the
clocking between the two sides have not yet been implemented, so **Start** remains disabled.
The plan is described in [docs/bridge.md](docs/bridge.md).

---

## Flash a device

Select a device and press **Flash Front Panel** (⌘I (macOS) / Ctrl+I (Windows)), or right-click
the device and choose **Flash Front Panel**.

| Device | Method |
|---|---|
| Dante | Dante's identify command (UDP 8700). The device determines how long it flashes |
| Powersoft Unica | The amplifier API's `BLINK`, then `BLINK_OFF` after 10 s |
| AVB / Milan | `SET_CONTROL` on the entity's IDENTIFY control: on, then off after 10 s |

A Powersoft amplifier with Dante receives both commands. Flashing only blinks lights, so it is
always available, even with beta features off.

---

## Working offline

Similar to the offline mode in Dante Controller and Milan Manager, working offline lets you
work on a system with no devices connected, or change a live system without affecting it.

- **Scan → Work Offline** (⇧⌘O (macOS) / Ctrl+Shift+O (Windows)) converts the map on screen into
  a design. Routing changes (Flows, Connections) are applied to the design, not to the devices.
  Nothing is sent, and the network is not scanned.
- An opened saved map is always offline.
- **File → New Offline Design** (⇧⌘N (macOS) / Ctrl+Shift+N (Windows)) starts an empty design.
- **Edit → Add Virtual Device…** (⇧⌘D (macOS) / Ctrl+Shift+D (Windows), or right-click a switch
  and choose **Add Virtual Device Here…**) adds a device that is not yet on the network.
  - Select common equipment (a Yamaha CL5, Rio3224-D2, RedNet A16R, L-Acoustics LA12X, …), or
    set the manufacturer, model, Dante or Milan / AVB, its channels or streams, and the switch
    port it connects to.
  - The device is marked **NEW** on the map and is routed like any other device.
  - To remove a device, right-click it and choose **Remove from Design**.
- **File → Save Map** saves the design so that you can open it again later.
- **Going back online** (choosing Work Offline again, or Rescan) scans the network and then
  compares the design with it: missing devices, extra devices, devices of a different model,
  and routing that differs.
  - **Apply Design Routing** connects and clears channels and streams to match the design,
    skipping devices that are not present. (This requires Change routing on the network.)
  - **Return to Design** returns to the design.

Working offline is not a beta feature. It is always available, because it changes only your
design.

---

## Exports

**File → Export** saves tables for Excel, Numbers or Google Sheets, as an Excel workbook
(.xlsx) or CSV:

| Export | Contents |
|---|---|
| **Routing Table** | Every receive channel and AVB / Milan stream input: the transmitter and channel it receives (or none), Dante or Milan / AVB, its status |
| **Devices** | Every device: type, protocols, manufacturer, model, IP and MAC addresses, switch and port, VLAN, speed, sample rate, clock, channels, errors and warnings |
| **Switch Ports** | Every port: link state, speed, access or trunk, its VLANs, PoE, input errors, output discards, the cable test, and the connected device |
| **VLANs** | Every VLAN on every switch: name, untagged and tagged ports, IGMP snooping and querier |
| **Clocks** | Every device's clock: Dante PTP or gPTP, leader or follower, domain, media clock lock |
| **Errors** | Every current problem: severity, location, description |
| **Everything (Excel Workbook)** | All of the above, one sheet each, in a single workbook (⇧⌘X) |
| **Log…** | The Log, as currently shown, to Excel or CSV |
| **Picture of the Map…** | A PNG image of the map (⌘E) |

Workbooks have a bold header row that remains in view, with filters. Rows are in natural order
(names and addresses are sorted with their numbers in order).

### Network Report (PDF)

**File → Export → Network Report (PDF)** presents the network on several landscape A4 pages,
for handover or to keep with a show file:

- a summary (devices by kind, switches, flows, clock leader, sample rates, problems) with an
  image of the map;
- every problem, most severe first;
- the switches: model, firmware, address, uptime, CPU, hottest sensor, SFP optics;
- the devices;
- the routing;
- the VLANs.

---

## Keyboard shortcuts

**Help → Keyboard Shortcuts** lists every shortcut. The principal shortcuts are:

| Action | Mac | Windows |
|---|---|---|
| Pages: Network … Log | ⌘1 – ⌘8 | Ctrl+1 – Ctrl+8 |
| Rescan | ⌘R | F5 or Ctrl+R |
| Find a device / filter | ⌘F | Ctrl+F |
| Find next / previous | ⌘G / ⇧⌘G (or Enter / Shift+Enter in the field) | F3 / Shift+F3 (or Enter / Shift+Enter) |
| Flash the selected device | ⌘I | Ctrl+I |
| Rename the selected device | F2 | F2 |
| Zoom to Fit | ⌘0 | Ctrl+0 |
| Zoom in / out | ⌘+ / ⌘− | Ctrl++ / Ctrl+− |
| Audio View | ⇧⌘A | Ctrl+Shift+A |
| PA View | ⇧⌘P | Ctrl+Shift+P |
| ISP node | ⇧⌘I | Ctrl+Shift+I |
| Sidebar | ⌃⌘S | Ctrl+Alt+S |
| Errors window | ⇧⌘E | Ctrl+Shift+E |
| Ping | ⇧⌘P | Ctrl+Shift+P |
| Trace Path To… | ⇧⌘T | Ctrl+Shift+T |
| Work Offline | ⇧⌘O | Ctrl+Shift+O |
| New Offline Design | ⇧⌘N | Ctrl+Shift+N |
| Add Virtual Device | ⇧⌘D | Ctrl+Shift+D |
| Save Routing / Load Routing | ⇧⌘R / ⇧⌘L | Ctrl+Shift+R / Ctrl+Shift+L |
| Open / Save / Save As map | ⌘O / ⌘S / ⇧⌘S | Ctrl+O / Ctrl+S / Ctrl+Shift+S |
| Export everything (workbook) | ⇧⌘X | Ctrl+Shift+X |
| Picture of the map | ⌘E | Ctrl+E |
| Settings | ⌘, | Ctrl+, |

On the map, pinch or use ⌘ + scroll (macOS) / Ctrl + scroll (Windows) to zoom; drag, scroll or
use the arrow keys to pan.

---

## Configuring your switches

### Turn on SNMP and LLDP

**Turn on SNMP (read-only, v2c or v3) and LLDP on your managed switches.** No other
configuration is required for the application to find them.

- **No switch list needs to be maintained.** Each scan queries every address it finds, and the
  router, to determine whether it is a switch. It then reads the switches that those switches
  detect over LLDP.
- **Read community** (**Settings → Switches**) is the switches' **SNMP read community**. It is
  tried first, followed by "public".
- **SNMPv3** (**Settings → Switches**): user, authentication (MD5, SHA, SHA-224 to SHA-512) and
  privacy (DES, AES-128), with their passwords. When a user is set, it is tried before the
  communities. A switch with its own SNMPv3 user takes a **Switch (SNMPv3)** login in
  **Settings → Device Logins** (user, auth password, privacy password; the protocols are those
  on the Config page). Cable tests on an SNMPv3 switch use the same user. The passwords are
  stored on this computer only; maps keep only the user name.
- **Additional switches** (**Settings → Switches**) is needed only for a switch that is not found
  automatically: `192.168.10.2` or `192.168.10.2@read-password`.
- A switch that the application finds provides the map with its ports, VLANs, IGMP, PoE, the
  port assignment of each device, and the live up / down speeds.

**Without SNMP**, network equipment is still found and named, but its ports are not shown
(they require SNMP). All of the following methods are enabled by **Settings → Switches → Find
switches and other network equipment automatically**, and none of them changes anything on a device:

- **LLDP / CDP**: the switch this computer is connected to announces itself every 30 to 60 s.
  It is added to the map as a switch, with its name and model, and with this computer beneath
  it; Details (for This computer) shows the switch and port it is connected to. Devices reached
  through that card, on no switch read over SNMP, are placed beneath it too. With two cards,
  this computer is shown once per card ("This computer (en0)"), each under its own switch. If
  the switch's management address is not on the card's subnet (a Netgear M4250 with no DHCP
  uses 169.254.100.100), Errors says so: its ports cannot be read until the switch, or this
  computer, has an address on the other's subnet. A card can carry both: for example a
  169.254.x.x/16 address for link-local Dante and a 10.x.x.x address for switch management on
  the same cable (macOS: System Settings → Network → ⋯ → Duplicate Service, Manually; Windows:
  the adapter's IPv4 Properties → Advanced → IP addresses → Add). These announcements are received in the
  background (this requires the same raw Ethernet access as AVB).
- **Netgear smart switches** (GS305E, GS308E, GS308EP, …) respond to Netgear's own discovery
  broadcast with their model, name and firmware.
- **Ubiquiti / UniFi** switches, access points and gateways respond to Ubiquiti's discovery with
  the same information.
- **Web page and SSH greeting**: after each scan, devices that no other method identified are
  queried for their web page title (often the model, for example "NETGEAR GS308EP") and their
  SSH greeting.
- **Milan clock path**: each Milan device reports the AVB switches its clock passes through
  (ATDECC `GET_AS_PATH`). The switch it is connected to is added to the map, with the device
  beneath it.
- Without switches, devices are listed under the router, with flows and clock, but without
  ports or speeds. The Log shows which community was tried.
- **Write community** (**Settings → Beta → Cable tests**) is the switches' **SNMP write
  community**. It is required only for cable tests.

### Notes on specific switches

- **Cisco Meraki**: switches and security appliances respond to SNMP only after it has been
  enabled in the Dashboard (**Network-wide → General → SNMP**, v2c, with a community). Enter
  that community in **Settings → Switches → Read community**.
- **Netgear M4250**: a factory M4250 has SNMP on but no SNMP community, so it does not answer
  until one is added. Either add a read-only SNMP v1/v2 community (**SNMP → Community
  Configuration**) that permits the laptop's address, or an SNMPv3 user (**SNMP → SNMPv3 →
  User Configuration**, SHA and AES-128), and leave LLDP on (the default); or let the
  application read it over its command line (below). The VLANs, trunks, IGMP querier, EEE and
  QoS trust are then shown on the Config page. A port with an inbound service policy
  (`service-policy in`, which can classify Dante's DSCP values itself) is not reported for
  trusting 802.1p instead of DSCP.
- **Management address**: the switch announces it over LLDP (some M4250 firmware labels it
  "reserved" on its LLDP page; it is read as IPv4). The laptop must reach that address: on an
  access port of the audio VLAN it cannot reach a management address on another VLAN unless a
  router connects them.

### Switches that do not answer SNMP

A switch found by LLDP, by Netgear discovery or listed in **Additional switches** that does
not answer SNMP is read over its command line (**Settings → Switches → SSH / Telnet**, on by
default). The application logs in, enters privileged mode (`enable`), and reads `show
sysinfo`, `show version`, `show interfaces status all`, `show mac-addr-table all`, `show lldp
remote-device` and `show running-config` (VLANs, native VLANs, IGMP snooping and querier, QoS
trust and service policies). Only
`show` commands are sent. The logins are tried in this order: the login the switch accepted
last time; the company profile's standard logins (when switches are ticked for them); the
factory login (admin, no password); then the switch's own **Switch (SSH / Telnet)** login in
**Device Logins**, the **User** and **Password** in **Settings → Switches**, and the company
profile's switch logins.

Luminex GigaCore switches (second generation) are read over their REST API instead, with the
same logins (user admin): name, model, ports (legend, link and speed, enabled, protected),
groups (shown as VLANs, with their names and colors), trunks, PoE and the active profile.
Only GET requests are sent. Devices are not yet placed under a GigaCore's ports: run
`python -m dante_mapper.gigacore ADDRESS` to see which API paths your switch answers (field
names only, never values) and send the result. First-generation GigaCores are not read yet.

- SSH uses the `paramiko` package (in `requirements.txt` and in the built applications).
- A factory Netgear M4250 has SSH off and Telnet on. **Also try Telnet** allows Telnet, which
  sends the password unencrypted: use it on an isolated show network only.
- A switch read this way is read again at the next scan, not every few seconds, and has no
  traffic or port statistics (those are SNMP counters).
- Written for the Netgear FASTPATH command line (M4250, M4300, M4350); other switches whose
  command line prints the same tables work as well.
- **Unmanaged switches** between managed switches: the devices behind an unmanaged switch are
  shown on the managed port it is connected to, each in its own row. You can also
  [place devices under it manually](#placing-a-device-under-a-switch).

### Cable lengths

Cable lengths come from two sources and are shown with the Cable Lengths overlay (Beta):

**From Milan / AVB devices (no switch access required).** Every AVB link continuously measures
its own delay for the clock protocol (gPTP peer-delay packets). The application queries each
Milan device for this value (ATDECC GET_AVB_INFO) and converts it into a length at
approximately 5.1 ns per meter, shown as "≈ 12 m". The result is approximate, within about
±8 m, because of the limited timestamp resolution: it can distinguish a 10 m run from an 80 m
run, but not 10 m from 15 m. It applies only to AVB links (each Milan device's cable to its
switch port), it reads only what the device measures in any case, and it is likely the method
Milan Manager uses to show cable lengths. A switch's own cable test of the same port takes
precedence.

**From the switches' cable tester.** With **Settings → Beta → Cable tests** on, the application
uses the switches' own cable tester (Netgear M4250, M4300 and other FASTPATH switches). A test
writes to the switch.

- The test reports each cable's length and any open or short circuit, shown on the Config
  page (Cable), in Details, and on the map with the Cable Lengths overlay.
- It requires the switches' **write password** (their SNMP write community; the Netgear default
  is "private").
- **By default, only ports with no link are tested**, which is safe during a show. A cable
  connected at one end only is still measured.
- **All ports** briefly interrupts each device's link (for about 2 s), so use this option
  before the show.
- Links to other switches are never tested, because doing so would disconnect everything behind
  them.
- Results are retained for ten minutes, or until the port's link state changes.
- Status warns of open circuits, short circuits and cables longer than 90 m.

### Redundant networks (Dante and Milan primary / secondary)

- Provide the laptop with a network card on each network, and ensure that the switches on both
  networks are found.
- The secondary network is the card on 172.31.x (Dante's default secondary range), or the card
  selected in **Settings → Scan** (`--secondary` on the command line).
- The map has **Primary | Secondary | Both** at its top left. This control is always present;
  without a secondary network, Secondary and Both are dimmed and indicate the reason.
- Devices gains a Secondary column, and Details shows the network of each port.
- Status warns when:
  - the two networks are cabled together or meet on one switch (on the same VLAN);
  - redundancy lost: a Milan device with redundancy is detected on one network only;
  - primary link down: a device is on the secondary network only;
  - secondary link down: a device is on the primary network only.

### AVB / Milan

AVB / Milan discovery requires raw Ethernet access: on a Mac, the one-time
[Milan / AVB access setup](#milan--avb-access-one-time-mac-only); on Windows, Npcap.

### Device makers

- Manufacturers are identified from the MAC address. The application includes the IEEE's
  complete list of manufacturers' MAC prefixes (if Wireshark or nmap is installed, it also uses
  their more recent list).
- A device that does not provide its own name is shown with its manufacturer and address:
  "Ubiquiti (192.168.1.23)".
- A MAC address identifies only the manufacturer, not a name. Names come from mDNS, DNS,
  NetBIOS and Dante itself.
- Some manufacturers, including RME and Allen & Heath, have no MAC prefix of their own. Their
  devices are identified by the manufacturer and model they report.

### Why speeds need switches

On a switched network, a device's traffic travels directly from switch port to switch port and
never passes through this computer. The application therefore cannot measure it directly: the
up / down speeds on the map come only from the switches' byte counters, read over SNMP.

**Ping Times** shows different information: whether a device responds, and how quickly. It
cannot show a device's traffic.

---

## Data sources

| What | Source |
|---|---|
| **Switches** and their ports | SNMPv2c or SNMPv3: `sysName`, `ifName`, `ifHighSpeed`, `ifOperStatus`, `ifInErrors` |
| **Links between switches** | LLDP neighbors. Without LLDP, the port on which each switch has learned the other's MAC address |
| **The port each device is on** | The switches' MAC tables (Q-BRIDGE / BRIDGE MIB), matched against each device's MAC address |
| **Addresses of devices on another VLAN or across a router** | The ARP tables of the switches and routers read over SNMP (IP-MIB `ipNetToMediaPhysAddress`, or `ipNetToPhysicalPhysAddress`). This computer's own ARP cache comes first |
| **Switch configuration**: VLANs, tagged / untagged ports, native VLAN (PVID), LAGs, port descriptions, duplex, PoE, model, firmware | SNMP, standard MIBs: Q-BRIDGE (`dot1qVlanStaticTable`, `dot1qPvid`), IEEE 802.3 LAG, IF-MIB `ifAlias`, EtherLike duplex, POWER-ETHERNET, ENTITY |
| **Switch health**: sensors, CPU, uptime | ENTITY-SENSOR-MIB and the standard MIBs |
| **Netgear M4250 / M4300 extras**: IGMP snooping and querier per VLAN, flow control, Energy Efficient Ethernet, QoS trust mode, model, firmware, cable tests | Netgear's FASTPATH MIBs (`NETGEAR-SWITCHING-MIB` 1.3.6.1.4.1.4526.10.1, `NETGEAR-GREENETHERNET-PRIVATE-MIB` .10.55, `NETGEAR-QOS-COS-MIB` .10.3.3) |
| **Dante devices**: name, model, IP address, channels, sample rate | mDNS (`_netaudio-arc`, `-cmc`, `-chan`) and Dante's heartbeat multicast, then Dante's control protocol on UDP 4440. Across a router, where mDNS and heartbeats do not reach: each address in the switches' and routers' ARP tables is asked its Dante name over UDP 4440 (one small packet, at most 512 addresses), and those that answer are read the same way. The router must let UDP 4440 through |
| **AVB and Milan devices**: name, firmware, serial number, streams, Milan version | IEEE 1722.1 over raw Ethernet: ADP discovery, AECP descriptors, Milan's `GET_MILAN_INFO` |
| **Powersoft amplifiers** and their on / standby state | Unica discovery on UDP 8004, and Powersoft's third-party HTTPS API on port 4843 |
| **Audio flows** | Dante receive subscriptions, and AVB listener stream bindings (ACMP `GET_RX_STATE`) |
| **Clock** | PTP v1 / v2 on 224.0.1.129 for Dante; for AVB, each device's gPTP grandmaster |
| **Milan error counters** | The counters each Milan / AVB device maintains itself (AECP `GET_COUNTERS`) |
| **Every other device** | Every mDNS service on the network, a sweep of each subnet, the switches' MAC tables, reverse DNS |
| **The type of each other device** | The default gateway; the services it advertises over mDNS; its host name; the manufacturer in its MAC address; for network equipment, LLDP / CDP, Netgear (NSDP, UDP 63322 / 63324) and Ubiquiti (UDP 10001) discovery, its web page title (HTTP / HTTPS) and SSH greeting, and Milan devices' clock paths (`GET_AS_PATH`) |
| **Names of other devices** | mDNS, UPnP / SSDP, NetBIOS, host name, reverse DNS (see below) |
| **The type of each audio device** | Its manufacturer and model, matched against a list of common equipment (see below) |
| **The ISP node** | ipinfo.io once per scan; pings to 1.1.1.1 and 8.8.8.8 every 10 s |

Further details:

- **Milan error counters**: on every input stream, media lock lost, interruptions, lost
  packets, late, early and uncertain timestamps, and unsupported formats; on each network link
  (both links on a redundant device), link down, CRC errors and gPTP grandmaster changes; on the
  media clock, lock lost. Details lists any counter above zero, and the Log records each
  increase between scans (and a restart, when the counters restart from 0).
- **The type of each other device**: router, Wi-Fi access point, switch, printer, NAS, smart
  home device, TV, phone or computer.
- **Names of other devices**: the best available of the friendly name in the device's mDNS
  record (for example, a Chromecast's "Living Room TV"), its UPnP / SSDP description (TVs,
  speakers, routers, Amazon and Sonos devices; this also provides the manufacturer and model),
  its service names, its NetBIOS name (Windows PCs, NAS), its host name and reverse DNS. Names
  that consist only of an ID are used last.
- **The type of each audio device**: console, stagebox / I/O, amplifier, wireless receiver,
  microphone, DSP, intercom, loudspeaker, adapter or computer. The type is determined from the
  manufacturer and model the device reports (Dante devices in mDNS; Milan / AVB devices in their
  own entity model, read over AVB). Otherwise, the device's name is used ("STAGEBOX-2",
  "FOH-CONSOLE"). The list covers:
  - Yamaha (CL, QL, TF, RIVAGE, DM, Rio / Tio / RSio, PC-D amps, MRX / MTX, ADECIA, DZR);
  - L-Acoustics (LA4X, LA12X, LA7.16i, LA2Xi, P1, L-ISA);
  - d&b audiotechnik (D20 / D40 / D80, 5D / 10D / 30D / 40D, DS10, DS100);
  - Focusrite (RedNet A16R, D64R, MP8R, PCIeNX, Red interfaces);
  - Allen & Heath, DiGiCo, Midas / Behringer, Avid, PreSonus, Meyer Sound, Adamson, MOTU,
    RME, Shure, Sennheiser, QSC, Biamp, Powersoft, Lab.gruppen, Riedel, Clear-Com, …;
  - Audinate's AVIO adapters and Dante Virtual Soundcard are identified by their product names.

**What it changes:** nothing, unless you request it. Apart from flashing, the application only
reads: it never changes a subscription, a stream, a device setting, an amplifier or a switch's
configuration, unless you turn on a [beta feature](#beta-features) (routing changes, cable
tests) and use it.

**Credits:** Dante's control protocol is not published. The packet layouts are taken from the
public-domain [network-audio-controller](https://github.com/chris-ritsen/network-audio-controller)
project. AVB / Milan support follows IEEE 1722.1 and the Avnu Milan specification. Powersoft's
blink command is taken from the notes in the MIT-licensed
[Bitfocus Companion Powersoft module](https://github.com/bitfocus/companion-module-powersoft-amplifiers).
The application is built with [Qt for Python](https://doc.qt.io/qtforpython-6/) (PySide6,
LGPL).

---

## Diagnostic checks

Every problem is shown in Errors, in the device's status, and in the Log.

**Audio and devices**

- Failed subscriptions, with Dante's reason (unresolved, no more flows, bandwidth, clock
  domain, latency, …).
- Devices that do not respond to Dante control, and Unica amplifiers with no matching Dante
  device.
- AVB streams bound to a talker that is not on the network.
- A transmitter sending more than 4 unicast flows (a multicast flow would carry them as one).
- Devices offline (an error), and devices restarting.
- Increases in Milan / AVB devices' own error counters.

**Clock**

- No PTP clock leader detected (and, in the Log, the leader changing or disappearing).
- More than one Dante clock leader in the same PTP domain.
- AVB devices following different gPTP grandmasters (a gPTP island, caused by a non-AVB switch
  or link).
- Devices at a sample rate different from the rest.
- Media clocks not locked (shown in red on the Clock page).

**Links and ports**

- A device on a 100 Mb/s port, or a switch link slower than 1 Gb/s.
- Ports with input errors (usually caused by a cable).
- Half-duplex ports.
- Frames dropped on egress to a Dante device.
- Cable faults (open circuits, short circuits) and cables longer than 90 m (with cable tests
  on).

**Switch configuration**

- A VLAN tagged on one end of a switch-to-switch link but not the other (the VLAN does not
  cross the link).
- A different native VLAN at each end of a link.
- A link that is part of a LAG at one end only.
- Dante devices on more than one VLAN (they can only see each other within one VLAN).
- A VLAN with IGMP snooping on and no querier anywhere (multicast flows stop after several
  minutes).
- A port the switch has shut down (BPDU guard, storm control, link flap...), with the reason,
  and a loop detected by loop protection (Netgear).
- Energy Efficient Ethernet (EEE) on for an audio device's port or a switch link (Netgear).
- A Dante device's port not trusting DSCP (Netgear).
- A PoE budget more than 90 % used.
- Switch health: excessive temperature (above 70 °C), a stopped fan, an SFP receiving too little
  light (below −14 dBm), a busy CPU; a switch restarting.

**Redundant networks**

- The primary and secondary networks cabled together, or meeting on one switch (same VLAN).
- Redundancy lost: a Milan device with redundancy detected on one network only.
- Primary link down: a device on the secondary network only.
- Secondary link down: a device on the primary network only.

---

## Command line

```
python3 -m dante_mapper [options]
```

| Option | Description |
|---|---|
| `--demo` | Open a made-up network: the show network; `pa`, a PA system; `laptop`, a laptop on two cards (Dante and management VLANs) with Dante Virtual Soundcard, a travel router and a Netgear M4250 |
| `--load map.nmmap` | Open a saved map or offline design (`.nmmap`, `.nmdesign`, or an older `.json`) |
| `--json map.json` | Scan once, save the map, and exit (no window; Qt is not required) |
| `--interface en7` | Scan only this network card (name or IP address). Default: every card |
| `--secondary en8` | The card on the secondary (redundant) network, if it is not found automatically |
| `--switch IP` or `IP@community` | Also read this managed switch over SNMP. Repeat for each switch |
| `--no-find-switches` | Read only the `--switch` switches, instead of querying every address found |
| `--read-community NAME` | The SNMP read community used to find switches (followed by public). Default: public |
| `--snmp-user NAME` | The SNMPv3 user, tried before the communities. Passwords: the `NM_SNMP_AUTH_PASSWORD` and `NM_SNMP_PRIV_PASSWORD` environment variables |
| `--snmp-auth SHA` | SNMPv3 authentication: MD5, SHA, SHA-224, SHA-256, SHA-384 or SHA-512. Default: SHA |
| `--snmp-priv AES-128` | SNMPv3 privacy: DES or AES-128. Default: AES-128 |
| `--cable-test off\|unused\|all` | Cable tests: off (default), ports with no link, or every port (each link drops for ~2 s) |
| `--write-community NAME` | The switches' SNMP write community, for `--cable-test`. Default: private |
| `--duration 4` | Seconds to listen for devices and clocks (default 4) |
| `--no-avb` | Do not search for AVB / Milan devices |
| `--no-comms` | Do not read intercom systems |
| `--rrcs HOST[:PORT],...` | Riedel Artist: the RRCS gateways to read (port 8193 unless given) |
| `--greengo-port PORT` | Green-GO: the port of the OSC remote script (default 8000) |
| `--no-sweep` | Do not probe every address on the subnet |
| `--no-unica-state` | Do not query Powersoft amplifiers for their standby state |
| `--unica-user`, `--unica-password` | Powersoft login (`powersoft` / `powersoft` by default) |

Run as root / administrator to also find the clock leader (PTP uses ports 319 and 320) and
AVB / Milan devices (raw Ethernet).

---

## Building the apps

GitHub Actions builds the applications (`.github/workflows/build.yml`) on Windows, an Apple
Silicon Mac, an Intel Mac and Linux, each with its installer: `-Setup.exe` (Inno Setup,
`packaging/windows_installer.iss`), `.pkg`, and `.deb` (`packaging/linux_package.py`), beside the
`.exe`, `.dmg` and AppImage that need no installing. On each platform, the workflow:

- checks the code from the source (see [docs/developing.md](docs/developing.md));
- builds the application, which excludes the tests, and verifies that it opens;
- performs a real scan and, on macOS, tests the root helper;
- installs the app with its installer, checks the installed app, and removes it again (Windows
  and Linux; on macOS it checks the installer holds the app).

The workflow runs only when started manually: on the **Actions** page, choose **Build apps →
Run workflow**, select the branch, and enter a version to publish a release (or leave it empty
to build only).

For a quicker build of one platform, run **Quick Build: Windows**, **Quick Build: macOS Apple
Silicon**, **Quick Build: macOS Intel** or **Quick Build: Linux** instead. It builds the app
only (no tests, self-test or installers) and publishes it as a beta (pre-release) on the
Releases page, `beta-quick-<platform>`, replaced by the next quick build of that platform: a
`.exe` on Windows, a `.zip` with the `.app` on macOS, a `.tar.gz` on Linux. **Nightly Build**
runs the Quick Build of Windows, macOS Apple Silicon and Linux in one run, started by hand.

**Build** chooses what the run builds:

- **Main**: the branch selected (usually `main`). Enter a version in **Release** to publish it.
- **Beta**: a pull request, to try it before merging it. Enter its number in **Pull request
  number**. Its files are named `…-Beta-PR<number>`, and it is published as the pre-release
  `beta-pr-<number>` on the **Releases** page; building it again replaces that pre-release.
- **Main and Beta**: both in the same run. A release of the main build never includes the
  beta files, and a failed beta build does not stop it.

To build the application on your own computer (VS Code: **Terminal → Run Build Task**):

```
python3 packaging/build.py          # macOS
py -3 packaging\build.py            # Windows
```

It sets up `.venv`, runs the tests, builds, checks that the app opens and packages it in
`dist/` (a `.dmg` on macOS, `NetworkMapper-Windows.exe` on Windows). `--skip-tests` leaves the
tests out.

If **Run workflow** fails within seconds and the job has no log, GitHub did not start a
runner. Check **Settings → Billing and plans** on GitHub (Actions spending limit or payment
method); macOS runners use minutes at ten times the Linux rate. See [docs/developing.md](docs/developing.md) for more
information.

---

## Troubleshooting

**No devices found**

- mDNS and AVB do not cross subnet or VLAN boundaries, so the laptop must be connected to the
  audio network itself.
- Every network card is scanned, so a second card on the secondary Dante network is also
  supported.
- If Windows Firewall prompted you, ensure that the application is allowed on private networks.
- On a Mac, ensure that you clicked **Allow** when macOS asked about the local network (**System
  Settings → Privacy & Security → Local Network**).

**No switches (devices listed under the router, no ports or speeds)**

- Turn on SNMP (v2c or v3) and LLDP on the switches.
- Verify that **Settings → Switches → Read community** matches the switches' SNMP read
  community, or that the SNMPv3 user, protocols and passwords match the switch. The Log shows
  what was tried. For a switch under **Additional switches**, it also shows why an SNMPv3 user
  was refused (unknown user, wrong authentication password, decryption error).
- Meraki: SNMP must first be enabled in the Dashboard (see
  [Notes on specific switches](#notes-on-specific-switches)).
- If a switch is still not found, enter its address in **Settings → Switches → Additional switches**.

**No AVB / Milan devices**

- Mac: run **Scan → Set Up Milan / AVB Access**.
- Windows: install [Npcap](https://npcap.com/#download).
- From source: on Windows, run as administrator; on Linux, run as root.
- Verify that **Settings → Scan → Find Milan / AVB devices** is on.

**"The app needs PySide6"** when running from source: run
`python3 -m pip install -r requirements.txt` with Python 3.10 or later (Xcode's Python 3.9 is
too old). Without Qt, `--json map.json` still scans and saves the map.

**macOS does not open the application**: go to **System Settings → Privacy & Security → Open
Anyway** (see [On a Mac](#on-a-mac)). **Windows SmartScreen**: click **More info → Run anyway**.

**Clicking in Flows has no effect, or reports "refused"**: routing changes are a beta feature.
Turn on **Settings → Beta → Change routing on the network**.

**No cable lengths**: Milan / AVB devices provide their cable lengths when Beta is on. For other
devices, turn on **Settings → Beta → Cable tests**, verify the Write community, and ensure that
the switch has a cable tester (Netgear M4250, M4300 and other FASTPATH switches). Ports with a
link are tested only with **All ports**.

**No speeds on the map**: speeds come only from managed switches (see
[Why speeds need switches](#why-speeds-need-switches)), and Traffic must be turned on in **Map →
Map Overlays**.
