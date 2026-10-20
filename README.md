# Network Mapper

Network Mapper is a desktop app for Mac and Windows that draws a map of an audio network. It
finds **Dante**, **AVB** and **Milan** devices and **Powersoft** amplifiers, shows which switch
port each one is on and how fast, and shows the links between switches, the clock leader and
every audio flow. It looks and feels like Dante Controller and Milan Manager, and it's built
for big systems: hundreds of devices on dozens of switches.

![Network Mapper](docs/screenshot.png)

It can also **flash a device's front panel** so you can find it in the rack. With beta
features turned on, it can change routing and test cables too.

**Contents:**
[Get it and run it](#get-it-and-run-it) ·
[A quick tour](#a-quick-tour) ·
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
[Setting up your switches](#getting-the-most-out-of-it-setting-up-your-switches) ·
[What it reads](#what-it-reads-and-how) ·
[What it checks](#what-it-checks) ·
[Command line](#command-line) ·
[Building the apps](#building-the-apps) ·
[Troubleshooting](#troubleshooting)

Working on the code? See [docs/developing.md](docs/developing.md). The Dante ↔ Milan bridge
plan is in [docs/bridge.md](docs/bridge.md).

---

## Get it and run it

### Download

Get the app from the [Releases](../../releases) page (or the latest run under
**Actions → Build apps**):

| Computer | File |
|---|---|
| Mac with Apple Silicon (M1 and later), macOS 14 or newer | `NetworkMapper-macOS-AppleSilicon.dmg` |
| Mac with an Intel processor, macOS 14 or newer | `NetworkMapper-macOS-Intel.dmg` |
| Windows 10 or 11 (Windows 11 on ARM runs it through its x64 emulation) | `NetworkMapper-Windows.exe` |

Not sure which Mac you have? Apple menu → **About This Mac**. "Chip: Apple M…" means Apple
Silicon.

### On a Mac

1. Open the `.dmg` and drag **Network Mapper** to **Applications**.
2. Open it. The first time, macOS says it can't check the app for malicious software (the app
   isn't signed with a paid Apple developer certificate). Click **Done**, then go to
   **System Settings → Privacy & Security**, scroll down, and click **Open Anyway** next to
   "Network Mapper". You only do this once.
3. The first time, it offers to set up **Milan / AVB access** (see below).
4. If macOS asks to let Network Mapper find devices on your local network, click **Allow**.

#### Milan / AVB access (one-time, Mac only)

Milan and AVB devices talk in raw Ethernet, which macOS keeps for administrators. So, like
Wireshark, the app asks for your password **once** to let you use it, and never again.

- If Wireshark is installed, this is already done and it doesn't ask at all.
- **Not Now** maps everything else.
- **Scan → Set Up Milan / AVB Access** does it later; **Scan → Remove Milan / AVB Access**
  undoes it.

What it does: it puts you in the `access_bpf` group and installs a start-up job
(`/Library/LaunchDaemons/com.networkmapper.chmodbpf.plist`, running
`/Library/Application Support/Network Mapper/ChmodBPF`) that lets that group open the packet
filter devices, `/dev/bpf*`. This is what Wireshark's ChmodBPF does. From your next login, the
app scans everything as you. For the session you set it up in, it starts its scanner as a
separate root process instead. That process only answers the app (on 127.0.0.1, with a random
key it's given at start) and stops when the app quits.

### On Windows

1. For AVB and Milan devices, install [Npcap](https://npcap.com/#download) first (free; the
   default options are right). Without it, everything else still works.
2. Run `NetworkMapper-Windows.exe`. Windows SmartScreen says it "protected your PC", because
   the app isn't signed: click **More info → Run anyway**.
3. If Windows Firewall asks, allow it on **private networks**. It needs to hear the devices'
   announcements.

### From the source code

You need Python 3.10 or newer and Qt for Python:

```
cd Network-Mapper
python3 -m pip install -r requirements.txt
python3 -m dante_mapper --demo              # the app, on a made-up 96 kHz show network
python3 -m dante_mapper                     # the app, scanning
python3 -m dante_mapper --json map.json     # scan once and save the map, no window
```

On a Mac, the app offers the one-time Milan / AVB access setup, just like the built app. On
Windows, install Npcap for AVB. To also hear the clock leader (PTP uses ports 319 and 320) from
the command line, run as root / administrator.

#### In VS Code

1. Install [VS Code](https://code.visualstudio.com) and
   [Python 3.10 or newer](https://www.python.org/downloads/). (The `python3` that comes with
   Xcode is 3.9: too old.) On a Mac, also run `xcode-select --install` once, for git.
2. Get the code: **File → Open Folder…** on a copy
   (`git clone https://github.com/bacoj913/Network-Mapper.git`), or **Clone Git Repository…**
   on VS Code's start page. Install the Python extension when it offers.
3. **Terminal → Run Task… → Set up: Python environment** (once). This makes `.venv` and
   installs Qt. When VS Code asks, use `.venv` as the interpreter (or run
   **Python: Select Interpreter**).
4. Open **Run and Debug** (the play button in the sidebar), pick a configuration and press ▶
   (or F5):

   | Configuration | What it runs |
   |---|---|
   | **Network Mapper** | The app, scanning every network card |
   | **Network Mapper: demo network** | The made-up show network, no hardware needed |
   | **Network Mapper: choose a network card** | Asks for the card (`en0`, `Ethernet 2`, or its IP) |
   | **Scan once to scan.json (no window)** | A scan without the window, written to `scan.json` |
   | **Tests** | The tests, in the terminal (they're also in the **Testing** panel) |

   On Windows, run VS Code as administrator for AVB / Milan (and install
   [Npcap](https://npcap.com)).
5. **Terminal → Run Task… → Build the app** makes the Mac app or Windows `.exe` in `dist/`
   (**Open the built app** runs it). It's the same build as **Run workflow** on GitHub,
   without using Actions minutes.

---

## A quick tour

### The toolbar

- **At the left**, icon buttons (hover for their names): **Sidebar**, **Settings**,
  **Rescan**, **Audio Devices Only** and **Flash**.
- **In the middle**, the seven pages: Network, Devices, Flows, Connections, Clock, Switches,
  Log (Ctrl/⌘ 1–7).
- **At the right**, the search field (Ctrl/⌘ F). On the map it finds a device; in Devices,
  Flows, Connections and Log it filters what's shown.

### The sidebar (left)

For getting around, like Finder's or Mail's. Each section folds away with a click on its
heading. The whole sidebar hides with the toolbar's sidebar button or **View → Sidebar**
(⌃⌘S on a Mac, Ctrl+Alt+S on Windows).

- **Errors**: what's worth a look, each in its severity's colour. Click one to go to it. See
  [Errors and the Log](#errors-and-the-log).
- **Groups**: your quick-select groups. Pick one and every page (the map, Devices, Flows)
  shows only its devices; **All Devices** shows everything again.
  - Make a group with a right-click here (**New Group…**) or on a device
    (**Groups → New Group with This Device…**).
  - Add devices or take them out from a device's **Groups** menu.
  - Groups are kept by MAC address, like labels.
- **Devices**: every device, by type. Click one to find it on the map.
- **Switches and Routers**: a switch opens its ports and VLANs; a router or access point is
  selected on the map.

### Details (right)

Shows whatever you select:

- a **device**, with every subscription;
- a **switch**: model, firmware, VLANs, trunks, every port in use with its VLANs, and a link
  to its Switches page;
- a **flow**.

Selecting a device also tints the devices it sends to and receives from. Click an empty part
of any page to put Details away again. If you close the Details pane yourself (View →
Details, or the Map Only workspace), what you select shows in a small Details window instead.

### The status bar (bottom left)

- The **network card** being scanned. Pick another there to scan it, or click **…** for all
  the scan settings.
- Whether it's connected (green), scanning (amber) or not connected (red).

### Menus

- **File**: new offline design, open and save maps, Save / Load Routing, Export.
- **Edit**: undo, copy, Find, Rename Device, Add Virtual Device, Clear Log.
- **Scan**: Rescan, Work Offline, Settings, Flash, Scan Log (the scanner's own messages), and
  on a Mac, Set Up / Remove Milan / AVB Access.
- **Network Tools**: Ping, Traceroute, Look Up Name, Trace Path. See
  [Network Tools](#network-tools).
- **View**: the pages; Network (Primary / Secondary / Both); zoom; Audio Devices Only and Map
  Overlays; the panels, the Errors window, the Dante ↔ Milan Bridge and Show Toolbar;
  full screen. How the app looks (theme, colours, text size) is in Settings → Appearance.
- **Workspace**: your saved layouts. See [Workspaces](#workspaces).
- **Help**: this page, Keyboard Shortcuts (every shortcut in one list), Report a Problem.

### Everyday things

- **Rescan** scans again (F5; ⌘R on a Mac). You shouldn't need it: the map keeps itself up
  to date, as Dante Controller, Milan Manager and Hive do (see
  [Keeping up to date](#keeping-up-to-date)). It's there as a fallback.
- **Flash** blinks the selected device's front panel (Ctrl+I; ⌘I on a Mac). See
  [Flash a device](#flash-a-device).
- **Rename a device**: right-click it on the map or in Devices, **Rename…** in Details, or
  F2. Your label is kept by the device's MAC address, so it survives rescans and new IPs. Its
  own name stays in Details and Find; an empty label goes back to it.
- **Audio Devices Only** (toolbar, View menu, Ctrl/⌘ Shift A) shows only the audio devices and the
  network's own gear (routers, access points, switches). It hides computers, printers, phones
  and the rest, on the map, in Devices and in Find.
- **Tables sort naturally**: numbers as numbers, so IP addresses, ports and names like
  "AMP-2" and "AMP-10" come in the right order.
- **The app remembers everything** between runs.

#### Save and load routing

**File → Save Routing** and **Load Routing** keep every connection in a file, like Milan
Manager's network state.

- Load it on another day, or after someone has changed things. The app connects what differs
  and clears the channels the file's receivers shouldn't have.
- Receivers the file doesn't name are left alone.
- First, it tells you how many changes that is and which devices aren't on this network.
- Loading onto the network needs **Change routing on the network** (see
  [Beta features](#beta-features)).
- On a saved map it edits the map: plan a show's routing offline, **Save Map**, and load it
  onto the real network later.

#### Workspaces

The **Workspace** menu (or Settings → Workspace):

- **Default**: both side panels.
- **Map Only**: no side panels.
- **Troubleshooting**: both panels, on the Devices page.
- **Your own**: **Save Workspace…** keeps which panels show and their sizes, the page,
  Primary / Secondary / Both, and the filters.

Details opens by itself when you select something.

To open the same way every time, tick **Settings → General → Start with default settings
each time**. Each start then forgets the window layout, panels, overlays, filters, theme, scan
settings and the Log, and opens in the Default workspace. It keeps your device logins and
switch passwords, your saved workspaces, custom labels, placements, groups and Open Recent.

#### Appearance

- **Dark Theme** (Settings → Appearance) switches between dark and light.
- **Vibrant Colours** (Settings → Appearance): routers, switches and access points get header bars in their full
  colour; off, a quieter tint.
- **Colour-blind mode** (Settings → Appearance) swaps the colours for a set anyone can tell
  apart, whatever their colour blindness (Okabe and Ito's: no red against green). Errors turn
  vermillion and warnings yellow, and their marks change shape too: errors are squares and
  warnings triangles, everywhere a status light shows.
- Every colour is checked to read clearly on its background in both themes.

---

## The pages

### Network map

Each switch is a node with its devices listed under it: name, port and status.

- Switches hang under the switch they connect to, as a tree, with the top switch at the top in
  the middle.
- Each link leaves the side of a switch and goes into the top of the switch under it,
  labelled with the ports and speed.
- The map is laid out in the shape of the window and scaled to fill it. It keeps fitting as
  you resize the window or rescan. Once you zoom or move it, it stays where you put it until
  you press **Zoom to Fit**.

More in [The map](#the-map).

### Devices

Every device in one table. Click a column to sort; the search field filters it. Long text is
cut short, with all of it on hover.

- **First**, what you look for first: name, **status** (its errors and warnings, coloured,
  each one on hover; sort by it to see the worst first), type and protocol, IP, switch and
  port, model.
- **Then**: sample rate, clock (leader or follower, and an AVB / Milan device's media clock
  locked or unlocked, as Hive shows it), channels and power.
- **Last**, the network details: speed, VLAN, secondary, MAC.

### Flows

The routing grid, as in Dante Controller and Milan Manager.

- **Dante** and **Milan / AVB** each have their own grid (they can't route to each other
  without a bridge).
- Transmitters across the top, receivers down the side. A receiver's channels are what it
  takes from the network: on a stagebox they feed its outputs, on an amplifier its inputs.
- Each device opens into its channels (or AVB streams). Click a device's name to close it to
  one row, or open it again.
- Devices are always in name order and channels in their own order. Making or breaking a
  connection never moves a row or column, and the grid stays where you scrolled.

What you see:

- **A tick** where a receive channel is subscribed to a transmit channel: green when the audio
  flows, amber or red when not.
- **A receive channel with a problem** shows it on its own row too: the row in amber or red,
  the problem named at its right ("● Unresolved"), and in full on hover. So does its device's
  row.
- **A dot** where two devices' own rows meet says something is routed between them. Click it
  for the details.

Changing routing:

- Click where a receive channel meets a transmit channel to connect them; click again to
  disconnect.
- This needs **Settings → Beta → Change routing on the network**, or working offline.
- It sends a Dante subscription (ARC, to the receiver) or an AVB / Milan stream connection
  (ACMP `CONNECT_RX` / `DISCONNECT_RX`, to the listener).
- Each change goes in the Log.
- On a saved map it edits the map (offline editing); **Save Map** keeps it.

### Connections

Who sends to whom, like Milan Manager's overview.

- Talkers down the left, listeners down the right, and a line for each connection in its
  status colour.
- Two dots on each device show whether it's on the primary and the secondary network.
- **Streams** draws one line per pair of devices; **Channels** opens every device into its
  channels, one line each.
- In **Channels**, drag a talker's channel onto a listener's channel to connect them, and
  right-click a line to disconnect it (with routing changes turned on, or offline).
- Hover a device to pick out its connections; click it, or a line, for the details.

### Clock

Who the audio keeps time by.

- **A card for each clock domain**:
  - Dante PTP: its leader, whether it's the preferred leader, how many follow it, and the
    sample rates in use.
  - Milan / AVB gPTP: its grandmaster (often an AVB switch), its followers, and how many media
    clocks are locked.
- **The clock problems**, in their colours.
- **Every clocked device**: its role (★ leader), domain, leader or grandmaster, sample rate (an
  odd one out in amber) and media clock (unlocked in red). Click a device for its details.

### Switches

One switch at a time, sized to fit the window. A column nothing fills is hidden; long names
shorten, with the full text on hover. Pick one of four sections with the segmented control
beside the switch's name:

- **Ports**: every port (as **Port 6**; the switch's own name, like Gi1/0/6, and its
  description are on hover), with:
  - what's plugged in, link and speed (half duplex flagged);
  - **access or trunk**, the **native (untagged) VLAN** and **tagged VLANs**;
  - LAG, PoE, cable, flow control, errors and drops.

  At the bottom is the **front panel**: every port where it is on the switch.
  - Green when linked at a gigabit or more, amber when slower, grey with no link.
  - A red frame for errors, a bar for a trunk or LAG, ⚡ for PoE.
  - Hover a port for its details; click it to find it in the table.
- **Statistics**: each port's unicast, multicast and broadcast packets in and out since the
  switch started, its discards and errors, and the share of broadcast in what it takes in
  (amber over 1%: a loop, or a chatty device?).
- **VLANs**: every VLAN with its untagged and tagged ports, IGMP snooping and querier.
- **Health**: CPU, uptime, PoE use, and every sensor the switch reports (ENTITY-SENSOR-MIB).
  - Temperatures (amber over 70 °C), fans (amber when stopped), voltages.
  - SFP optics' light sent and received (amber under −14 dBm received: a dirty or long fibre).
  - Each warning also goes in Errors.

A switch that restarted between scans (its uptime went down) goes in the Log.

### Log

The network's history, like Dante Controller's and Milan Manager's event logs. See
[Errors and the Log](#errors-and-the-log).

---

## The map

### What the colours and marks mean

| On the map | Means |
|---|---|
| Coloured bar at the left of a row | Blue: Dante. Orange: amplifier. Green: AVB / Milan. Grey: other device |
| Port on the right of a row (Switch Ports overlay) | Amber: slower than a gigabit (e.g. 100 Mb/s). Red: the port has input errors |
| ★ | Clock leader (on a switch: the gPTP grandmaster, an AVB switch) |
| ● red / amber | Something wrong with that device (see its status) |
| ○ green / amber | Powersoft amplifier on / in standby |
| **D** / **M** / **AVB** | A Dante device / a Milan device / an AVB device |
| **CTL** | On a control network (a VLAN named control, ctrl, mgmt, …) |
| **NEW** | A virtual device you added to an offline design |
| **Router** (pink) | A router. The one this computer uses as its default gateway says "Router (default gateway)" |
| **Switch** (steel blue) | A switch, managed or not |
| **Wi-Fi AP** (terracotta) | A wireless access point |
| **ISP** (sky blue) | The internet service provider beyond the gateway (see [The ISP node](#the-isp-node)) |

Routers, switches and access points are the network's own gear: each has its own colour on
its node and its tag, and Audio Devices Only keeps them.

A device with an **error** flashes its whole row; one with only **warnings** flashes just its
light (see [Errors](#errors)). Flashing lights can be turned off in Settings → Appearance.

### Getting around

- **Zoom to Fit**: the four-corners button at the top right of the map (beside − and +), the
  View menu, or Ctrl+0 (⌘0 on a Mac).
- **Zoom**: pinch on a trackpad, or Ctrl + scroll (⌘ + scroll on a Mac); it zooms around the
  pointer. Or press **−** / **+**.
- **Move around**: drag the map, scroll (two fingers on a trackpad; Shift + scroll for
  sideways), or use the arrow keys.
- **Find a device**: Ctrl+F (⌘F on a Mac). Type part of a name, IP, MAC, model, maker or port.
  It jumps to the first match and tints the others. Enter for the next, Shift+Enter for the
  one before, Esc to close.
- **Show on Map / in Devices / Its Switch Port** (a device's right-click menu): the page opens
  on it and picks it out. On the map a ring flashes round it; in Devices its row is selected;
  in Switches its port is selected in the table and on the front panel.
- What you selected stays selected through each new scan.

### Right-click menus

- **A device**: rename, flash, copy its name / IP / MAC, open its web page, show it on the
  map, in Devices or on its switch's ports, Groups, Network Tools.
- **A switch**: its ports and VLANs, copy its address, open its web page, Network Tools (and,
  offline, **Add Virtual Device Here…**).
- **The map**: zoom, find, rescan, export.
- **Status**: copy.

### Putting a device under a switch

For switches the app can't read (no SNMP), it can't know their ports. You can place devices
yourself:

- Drag a device onto an unmanaged switch, access point or router on the map, or right-click →
  **Move Under**.
- It's kept by MAC address. **Restore Original Location** undoes it.
- Devices whose port nobody knows are listed under the router.

### Map Overlays

**View → Map Overlays**. Each turns on and off by itself, and is remembered.

- **Switch Ports** (off by default): each device's port on its row ("Port 5"), amber when
  slower than a gigabit, red with input errors. Off, the port is still on hover and in
  Details.
- **Traffic (Up / Down)**: each device's "↓12 ↑3.4 Mb/s" beside its port, and each switch
  link's traffic, both ways, above it. It comes from the switches' byte counters, read
  every 5 s by SNMP while the app watches.
- **Link Load Colours**: a switch link turns amber past half full, red past 80%.
- **Ping Times** (off by default): each device's response time ("0.4 ms"), amber when slow or
  losing replies. "No reply" is red when a device stops answering, and grey for one that never
  has: many don't answer pings (Windows' firewall, a phone asleep, Wi-Fi that keeps its clients
  apart, as Meraki and other venue Wi-Fi often do). A device that stops answering shows in Errors
  and the Log whether Ping Times is on or not (see [The Log page](#the-log-page)). One small
  ping per device every 10 s, only while it's on.
  (Ping can't show traffic: see [Why speeds need switches](#why-speeds-need-switches).)
- **Cable Lengths** (Beta): each device's cable ("49 m"), or its fault in red, from the
  switches' cable tests; for Milan / AVB devices, roughly ("≈ 12 m") from the link delay
  the clock protocol measures (see [Cable lengths](#cable-lengths)).
- **Link Labels** (off by default): the ports and speed on each switch link ("Port 9 ↔
  Port 9 · 1 Gb/s"). Off, they're on hover.

A row always keeps its port, marks and tags and at least the start of its name. The numbers
fit in what's left, shortened if they must be (all of it on hover).

### Card width

**Settings → Map → Card width** sets how wide each switch's card is:

- **Standard** or **Wide** (long names shortened);
- **Fit everything**: every card as wide as its fullest row needs, growing and shrinking as
  overlays come and go.

---

## Network Tools

A menu of their own (between Scan and View), and **Network Tools** in a device's or switch's
right-click menu. Each works on what's selected, or asks for an address or name.

- **Ping…** (⇧⌘P; Ctrl+Shift+P): four pings with the computer's own `ping`. Says whether it
  answered and how quickly ("4 of 4 answered · 0.4 ms average, 1.1 ms slowest").
- **Traceroute…**: the routers on the way to it, hop by hop, with their times. Useful for the
  internet, or a device on another subnet.
- **Look Up Name…**: the name for an address, or the address for a name.
- **Trace Path To…** (⇧⌘T; Ctrl+Shift+T): the way from the selected device to one you pick,
  switch by switch and port by port, for example:
  `FOH-CONSOLE → SW-FOH (Port 1 → Port 9) → SW-STAGE (Port 9 → Port 5) → AMP-SUB`.
  - The switches and cables on the way light up on the map, and the hops are listed.
  - It follows the network shown (primary or secondary).
  - **Clear Path**, or selecting something else, puts it away.

Results collect in the Network Tools window (**Show Results**; **Copy** to take them
elsewhere), and each one goes in the Log. The tools only read the network, so they always
work.

---

## The ISP node

The internet service provider (ISP) beyond the default gateway, joined to the gateway router on
its WAN link: at the top of the map when the router is the top of the network (the usual case);
hanging from the router when that sits off a switch further down, so the switches keep their
shape. Its name shows the provider ("ISP · Comcast Cable", say; the demo shows "Demo ISP"); the
line under it, the WAN (public) address and latency ("WAN 203.0.113.45 · 9 ms"), or "WAN down:
no response".

- It's off at first: turn it on in **Settings → Map → ISP / WAN**, or with ⇧⌘I
  (Ctrl+Shift+I). It's remembered.
- Click it for the details.
- The WAN address and ISP come from **ipinfo.io**, asked once a scan (one HTTPS request;
  nothing about your network is sent). If that fails (a Python without its certificates
  installed can't check HTTPS), it asks **ip-api.com** over plain HTTP instead.
- The latency comes from a ping to **1.1.1.1** and **8.8.8.8** every 10 s.
- The WAN going down (no response three times running) and coming back go in the Log.
- It isn't offered in the original map style (the `original-map-style` branch), which has no
  router node to hang it on.

---

## Errors and the Log

### Errors

The sidebar's **Errors** list shows what's worth a look, each in its severity's colour. Click
one to go to it.

- A device with an **error** (something that stops audio now: a failed subscription, no clock
  leader, a device offline) flashes its whole row on the map, in the sidebar and in Devices.
- A device with only **warnings** (it won't stop audio: a slow link, input errors, drops)
  flashes just its light.
- **Errors window**: double-click an error, or **View → Errors Window** (⇧⌘E). It shows every
  error in full in a window of its own, and follows each scan.
- Right-click → **Show in Log** shows them in the Log.
- A device that **went offline** is an error here and in the Errors window until it's back,
  even though it's gone from the map. If it was unplugged on purpose, right-click →
  **Clear This Offline Device**, or **Clear All Offline Devices**.

### Keeping up to date

After the first scan, the map updates itself; there's no need to rescan:

- **Dante devices** announce changes (a subscription, a name, a sample rate) on Dante's
  notification multicast (224.0.0.231:8702). The device that changed is read again at once,
  over Dante control, and the map shows the change.
- **Milan / AVB devices** are asked, at each scan, to report their changes (ATDECC unsolicited
  notifications, as Milan Manager and Hive do). One that changes is read again at once; so is
  a listener whose stream is connected or disconnected by any controller.
- **Switches**: which device is on which port is read again every 60 s, so a device moved to
  another port moves on the map.
- **As a safety net**, every Dante and AVB device is also read again every 30 s, in case a
  notification was missed. Only what changed redraws the map.
- New devices joining, and any device or switch going offline, show within seconds (see
  [The Log page](#the-log-page)).

### The Log page

The Log keeps listening between scans and records what happens as it happens. There are no
rescans needed.

**Live events** (within seconds):

- A Dante device going offline when its heartbeats stop, and coming back.
- **Any device or switch going offline**: every device and switch on the map is pinged in the
  background. Audio devices, switches, routers and access points are pinged every second,
  everything else every 10 s. One that was answering and misses three pings in a row is
  offline (about 3 s for audio devices and switches); it's back as soon as it answers. A phone
  or tablet is "not responding (asleep or offline)", a warning, since they sleep. A device
  that has never answered ping (many don't: Windows' firewall, isolated Wi-Fi clients) isn't
  judged this way.
- **A new device joining**: it appears on the map within seconds, without a rescan, as in
  Dante Controller. A Dante device heard by its heartbeat is read for its name and channels;
  any other new address is named by reverse DNS.
- The clock leader changing, or none heard.
- An AVB / Milan entity departing, restarting, or no longer advertising itself.
- AVB stream connections made or broken by any controller (Hive, Milan Manager, this app).
- A device that goes offline shows so at once, on the map, in Devices and in Errors, until
  it's heard again.

**From scan to scan**:

- The first scan lists every device and switch it found, and every problem. After that, every
  change.
- Starting the app compares with the last scan it saw, even in an earlier session, so it says
  what changed while it was closed.
- Problems appearing and clearing (including what the devices report themselves).
- Devices and switches going offline and coming back; a switch restarting.
- The clock leader changing.
- Switch ports' input errors and output discards going up.
- Milan / AVB devices' own error counters going up (lost media lock, lost packets, late
  timestamps, link down, …), and a device restarting (its counters start again from 0).

**Also**: the scanner's own warnings (a switch not answering, AVB not searched, a cable test
failing) and what you did: rescans, routing changes, flashes, settings.

**Reading it**:

- Each severity has its colour, on the row and on the event itself: red errors, amber
  warnings, blue information, green when a problem clears.
- Show all events, errors and warnings, or errors only. The search field filters it.
- Click an entry to go to its device or switch.
- **Export CSV** saves what's shown.
- The last 1000 entries are kept between runs (change it in Settings → Errors & Log).

**Clear Log** (the Log's **Clear** button, or **Edit → Clear Log**):

- Empties the Log.
- Also clears the errors that are only counts so far (a switch port's input errors or
  discards: switch counters only ever go up) from the Errors list and Errors window. Each
  comes back if its count rises again.
- Problems that are still true (a device offline, an unresolved subscription, a VLAN
  mismatch, a slow port) stay up until they're put right.

---

## Settings

**Settings** (⌘, on a Mac; Ctrl+, on Windows) is laid out like a Mac's System Settings, with a
page for each:

| Page | What it sets |
|---|---|
| **General** | What the app does when it opens (scan, open the last map, or start a new offline design); starting with default settings each time; rescanning on its own (never, or every 30 s to 15 min) |
| **Scan** | The network card and the secondary network's card; how long to listen; AVB / Milan; probing every address on the subnet; asking Powersoft amplifiers whether they're on or in standby (only read) |
| **Switches** | **Find switches and other network gear on their own** (on by default), the **Read password** they're found with, and **Also read** for any switch that isn't found |
| **Device Logins** | Powersoft amplifiers' user and password; logins for particular devices (by name or IP) |
| **Appearance** | Dark theme, Vibrant colours, Colour-blind mode, text size, flashing lights on or off, how soon tooltips show |
| **Map** | Link labels, Audio Devices Only, the network shown, card width |
| **Errors & Log** | Keeping devices that went offline in Errors; notes (blue) in the Errors list; how many Log entries to keep |
| **Workspace** | Pick a workspace, save the current layout as one, delete your own |
| **Beta** | Each beta feature, turned on by itself (see [Beta features](#beta-features)) |

- **Restore Defaults** puts the page you're on back as it was.
- **Device Logins** can hold an amplifier's own user and password, or a switch's own read and
  write communities. They're kept on this computer and sent only to the device they're for.
  A switch's own login goes before the passwords on the Switches and Beta pages.

---

## Beta features

Beta features work, but are new: use them on a network you can put right if something goes
wrong. **Until you turn one on, the app only reads the network.**

Turn them on in **Settings → Beta → Turn on beta features**, then tick the ones you want. You
don't have to take them all:

- **Change routing on the network**. Unlocks:
  - Flows: click to subscribe or clear a Dante channel, or connect an AVB / Milan stream.
  - Connections: drag to connect, right-click to disconnect.
  - File → Load Routing onto the network.
  - Going back online: Apply Design Routing.
  - **Ask before each change** adds a confirmation to every change.
- **Cable tests**: measure cable lengths with the switches' own cable tester.
  - **Test**: "Ports with no link only" (safe during a show) or "Every port" (each device's
    link drops for about 2 s).
  - **Write password**: the switches' SNMP write community (Netgear's default is "private").
    Reading a switch never needs it.
  - See [Cable lengths](#cable-lengths) for details.
- **Dante ↔ Milan Bridge**: opens **View → Dante ↔ Milan Bridge** (see
  [below](#dante--milan-bridge-beta-groundwork)).

With a feature off, what it would do is refused, with a note in the status bar and the Log
(and the first time, a message with a button to the Beta settings). Cable tests and the bridge
aren't offered at all.

**Always available, no beta needed:**

- **Flash**: it only blinks a device's lights.
- **Working offline**: it changes your design, not the network.
- **Network Tools**: they only read.

### Dante ↔ Milan bridge (beta, groundwork)

**View → Dante ↔ Milan Bridge** sets up a bridge built into the app. Dante devices in AES67
mode connect through this computer to Milan / AVB devices, and back again. Its window shows:

- the bridge's settings (name, sample rate, channels each way, AES67 addresses);
- a readiness checklist from the scan (Dante devices and their clock, the sample rate, Milan
  devices and the gPTP grandmaster, raw Ethernet access);
- every bridged channel;
- what it will announce on each side: the AES67 streams' SDP, and the Milan entity.

This is the groundwork. The audio engine, the Milan entity's controller-facing side and the
clocking between the two sides are still to come, so **Start** stays off. The plan is in
[docs/bridge.md](docs/bridge.md).

---

## Flash a device

Select a device and press **Flash** (Ctrl+I; ⌘I on a Mac), or right-click it → Flash.

| Device | How |
|---|---|
| Dante | Dante's identify command (UDP 8700). The device decides how long it flashes |
| Powersoft Unica | The amplifier API's `BLINK`, then `BLINK_OFF` after 10 s |
| AVB / Milan | `SET_CONTROL` on the entity's IDENTIFY control: on, then off after 10 s |

A Powersoft amplifier with Dante gets both. Flashing only blinks lights, so it always works,
even with beta features off.

---

## Working offline

Like Dante Controller's and Milan Manager's offline mode: work on a system with no devices
connected, or change a live one without touching it.

- **Scan → Work Offline** (⇧⌘O; Ctrl+Shift+O on Windows) turns the map on screen into a
  design. Routing changes (Flows, Connections) go to the design, not the devices. Nothing is
  sent and the network isn't scanned.
- An opened saved map is always offline.
- **File → New Offline Design** (⇧⌘N) starts from nothing.
- **Edit → Add Virtual Device…** (⇧⌘D, or right-click a switch → **Add Virtual Device
  Here…**) adds a device that isn't on the network yet.
  - Pick common gear (a Yamaha CL5, Rio3224-D2, RedNet A16R, L-Acoustics LA12X, …), or set
    the maker, model, Dante or Milan / AVB, its channels or streams, and the switch port it
    plugs into.
  - It shows **NEW** on the map and is routed like any other device.
  - Right-click a device → **Remove from Design** takes one out.
- **File → Save Map** keeps the design; open it again another day.
- **Going back online** (Work Offline again, or Rescan) scans, then sets the design beside the
  network: devices missing, extra or a different model, and the routing that differs.
  - **Apply Design Routing** connects and clears channels and streams to match the
    design, skipping devices that aren't there. (This needs Change routing on the network.)
  - **Return to Design** returns to it.

Working offline is not a beta feature: it always works, because it changes only your design.

---

## Exports

**File → Export** saves tables for Excel, Numbers or Google Sheets, as an Excel workbook
(.xlsx) or CSV:

| Export | What's in it |
|---|---|
| **Routing Table** | Every receive channel and AVB / Milan stream input: the transmitter and channel it takes (or none), Dante or Milan / AVB, its status |
| **Devices** | Every device: type, protocols, maker, model, IP and MAC addresses, switch and port, VLAN, speed, sample rate, clock, channels, errors and warnings |
| **Switch Ports** | Every port: up, speed, access or trunk, its VLANs, PoE, input errors, output discards, the cable test, and what's on it |
| **VLANs** | Every VLAN on every switch: name, untagged and tagged ports, IGMP snooping and querier |
| **Clocks** | Every device's clock: Dante PTP or gPTP, leader or follower, domain, media clock lock |
| **Errors** | Every problem now: severity, where, what |
| **Everything (Excel Workbook)** | All of the above, a sheet each, in one workbook (⇧⌘X) |
| **Log…** | The Log, as it's shown, to Excel or CSV |
| **Picture of the Map…** | A PNG of the map (⌘E) |

Workbooks have a bold header row that stays in view, with filters. Rows are in natural order
(names and addresses with their numbers in order).

### Network Report (PDF)

**File → Export → Network Report (PDF)** puts the network on a few landscape A4 pages, to hand
over or keep with a show file:

- a summary (devices by kind, switches, flows, clock leader, sample rates, problems) with a
  picture of the map;
- every problem, worst first;
- the switches: model, firmware, address, uptime, CPU, hottest sensor, SFP optics;
- the devices;
- the routing;
- the VLANs.

---

## Keyboard shortcuts

**Help → Keyboard Shortcuts** lists them all. The main ones:

| Action | Mac | Windows |
|---|---|---|
| Pages: Network … Log | ⌘1 – ⌘7 | Ctrl+1 – Ctrl+7 |
| Rescan | ⌘R | F5 or Ctrl+R |
| Find a device / filter | ⌘F | Ctrl+F |
| Find next / previous | ⌘G / ⇧⌘G (or Enter / Shift+Enter in the field) | F3 / Shift+F3 (or Enter / Shift+Enter) |
| Flash the selected device | ⌘I | Ctrl+I |
| Rename the selected device | F2 | F2 |
| Zoom to Fit | ⌘0 | Ctrl+0 |
| Zoom in / out | ⌘+ / ⌘− | Ctrl++ / Ctrl+− |
| Audio Devices Only | ⇧⌘A | Ctrl+Shift+A |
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

On the map: pinch or ⌘/Ctrl + scroll to zoom; drag, scroll or the arrow keys to move.

---

## Getting the most out of it: setting up your switches

### Turn on SNMP and LLDP

**Turn on SNMP (read-only, v2c) and LLDP on your managed switches.** That's all the app needs
to find them.

- **There's no list to keep.** Each scan asks every address it finds, and the router, whether
  it's a switch. Then it reads the switches those see over LLDP.
- **Read password** (Settings → Switches) is the switches' **SNMP read community**. It's tried
  first, then "public".
- **Also read** (Settings → Switches) is only for a switch that isn't found by itself:
  `192.168.10.2` or `192.168.10.2@read-password`.
- A switch it finds gives the map its ports, VLANs, IGMP, PoE, which device is on which port,
  and the live up / down speeds.

**Without SNMP**, network gear is still found and named, though not its ports (that needs
SNMP). All of this comes with **Settings → Switches → Find switches and other network gear
on their own**, and none of it changes anything on a device:

- **LLDP / CDP**: the switch this computer is plugged into announces itself every 30 to 60 s.
  It goes on the map as a switch, by its name and model, with this computer under it, and
  Details (for This computer) says which switch and port it's on. Heard in the background
  (needs the same raw Ethernet access as AVB).
- **Netgear smart switches** (GS305E, GS308E, GS308EP, …) answer Netgear's own discovery
  broadcast with their model, name and firmware.
- **Ubiquiti / UniFi** switches, access points and gateways answer Ubiquiti's discovery with
  theirs.
- **Web page and SSH greeting**: after each scan, devices nothing else identified are asked
  for their web page's title (often the model: "NETGEAR GS308EP") and their SSH greeting.
- **Milan clock path**: each Milan device says which AVB switches its clock passes through
  (ATDECC `GET_AS_PATH`). The switch it's plugged into goes on the map, with it under it.
- Without switches, devices are listed under the router, with flows and clock, but no ports
  or speeds. The Log says which community was tried.
- **Write password** (Settings → Beta → Cable tests) is the switches' **SNMP write
  community**. It's only needed for cable tests.

### Particular switches

- **Cisco Meraki**: switches and security appliances answer SNMP only once it's turned on in
  the Dashboard (**Network-wide → General → SNMP**, v2c, with a community). Put that community
  in Settings → Switches → Read password.
- **Netgear M4250**: in the switch's web UI, add a read-only SNMP v1/v2 community (**SNMP →
  Community Configuration**) that allows the laptop's address, and keep LLDP on (the default).
  The VLANs, trunks and IGMP querier then show on the Switches page. Netgear doesn't publish
  an API for the M4250, so SNMP is how it's read; QoS / DSCP trust and EEE aren't shown.
- **Unmanaged switches** between managed ones: the devices behind one show on the managed port
  it's plugged into, each in its own row. You can also
  [put devices under it yourself](#putting-a-device-under-a-switch).

### Cable lengths

Two sources, shown with the Cable Lengths overlay (Beta):

**From Milan / AVB devices (no switch access needed).** Every AVB link measures its own delay
all the time, for the clock protocol (gPTP's peer-delay packets). The app asks each Milan
device for it (ATDECC GET_AVB_INFO) and turns it into a length at about 5.1 ns a metre,
shown as "≈ 12 m". It's only rough, within about ±8 m, as the timestamps are only so fine:
good for telling a 10 m run from an 80 m one, not 10 m from 15 m. It's for AVB links only
(each Milan device's cable to its switch port), it reads nothing but what the device
measures anyway, and it's likely how Milan Manager shows cable lengths. A switch's own cable
test of the same port is used over it.

**From the switches' cable tester.** With **Settings → Beta → Cable tests** on, the app uses the switches' own cable tester
(Netgear M4250, M4300 and other FASTPATH switches). A test writes to the switch.

- It gives each cable's length and any open or short, shown on the Switches page (Cable), in
  Details, and on the map with the Cable Lengths overlay.
- It needs the switches' **write password** (their SNMP write community; Netgear's default is
  "private").
- **By default it tests only ports with no link**, which is safe during a show. A cable
  plugged in at one end only is still measured.
- **Every port** briefly drops each device's link (about 2 s), so use it before the show.
- Links to other switches are never tested (that would cut off everything behind them).
- Results are kept for ten minutes, or until the port's link changes.
- Status warns of opens, shorts and cables over 90 m.

### Redundant networks (Dante and Milan primary / secondary)

- Give the laptop a network card on each network, and make sure both networks' switches are
  found.
- The secondary is the card on 172.31.x (Dante's default secondary range), or the one chosen
  in Settings → Scan (`--secondary` on the command line).
- The map has **Primary | Secondary | Both** at its top left. It's always there; without a
  secondary network, Secondary and Both are greyed out and say why.
- Devices gets a Secondary column, and Details shows each port's network.
- Status warns when:
  - the two networks are cabled together or meet on one switch (on the same VLAN);
  - a Milan device with redundancy is seen on one network only;
  - a device is on the secondary only.

  It also lists the devices on the primary only.

### AVB / Milan

These need raw Ethernet: on a Mac, the one-time
[Milan / AVB access setup](#milan--avb-access-one-time-mac-only); on Windows, Npcap.

### Device makers

- Makers come from the MAC address. The app carries the IEEE's whole list of makers' MAC
  prefixes (with Wireshark or nmap installed, it uses their newer list too).
- A device that gives no name of its own shows its maker and address: "Ubiquiti
  (192.168.1.23)".
- A MAC address holds only the maker, not a name. Names come from mDNS, DNS, NetBIOS and
  Dante itself.
- Some makers, RME and Allen & Heath among them, have no MAC prefix of their own. Their
  devices are known by the maker and model they report.

### Why speeds need switches

On a switched network, a device's traffic goes straight from switch port to switch port and
never passes this computer. So the app can't measure it directly: the up / down speeds on the
map come only from the switches' byte counters, over SNMP.

**Ping Times** shows something different: whether a device answers, and how quickly. It can't
show a device's traffic.

---

## What it reads and how

| What | Where it comes from |
|---|---|
| **Switches** and their ports | SNMP v2c: `sysName`, `ifName`, `ifHighSpeed`, `ifOperStatus`, `ifInErrors` |
| **Links between switches** | LLDP neighbours. Without LLDP, the port where each switch has learned the other's MAC |
| **Which port each device is on** | The switches' MAC tables (Q-BRIDGE / BRIDGE MIB), matched against each device's MAC |
| **Switch configuration**: VLANs, tagged / untagged ports, native VLAN (PVID), LAGs, port descriptions, duplex, PoE, model, firmware | SNMP v2c, standard MIBs: Q-BRIDGE (`dot1qVlanStaticTable`, `dot1qPvid`), IEEE 802.3 LAG, IF-MIB `ifAlias`, EtherLike duplex, POWER-ETHERNET, ENTITY |
| **Switch health**: sensors, CPU, uptime | ENTITY-SENSOR-MIB and the standard MIBs |
| **Netgear M4250 / M4300 extras**: IGMP snooping and querier per VLAN, flow control, model, firmware, cable tests | Netgear's FASTPATH MIB (`NETGEAR-SWITCHING-MIB`, 1.3.6.1.4.1.4526.10.1) |
| **Dante devices**: name, model, IP, channels, sample rate | mDNS (`_netaudio-arc`, `-cmc`, `-chan`) and Dante's heartbeat multicast, then Dante's control protocol on UDP 4440 |
| **AVB and Milan devices**: name, firmware, serial, streams, Milan version | IEEE 1722.1 over raw Ethernet: ADP discovery, AECP descriptors, Milan's `GET_MILAN_INFO` |
| **Powersoft amplifiers** and their on / standby state | Unica discovery on UDP 8004, and Powersoft's third-party HTTPS API on port 4843 |
| **Audio flows** | Dante receive subscriptions, and AVB listener stream bindings (ACMP `GET_RX_STATE`) |
| **Clock** | PTP v1 / v2 on 224.0.1.129 for Dante; for AVB, each device's gPTP grandmaster |
| **Milan error counters** | What each Milan / AVB device counts itself (AECP `GET_COUNTERS`) |
| **Every other device** | Every mDNS service on the network, a sweep of each subnet, the switches' MAC tables, reverse DNS |
| **What each other device is** | The default gateway; the services it advertises over mDNS; its host name; the maker in its MAC address; for network gear, LLDP / CDP, Netgear (NSDP, UDP 63322 / 63324) and Ubiquiti (UDP 10001) discovery, its web page's title (HTTP / HTTPS) and SSH greeting, and Milan devices' clock paths (`GET_AS_PATH`) |
| **Names of other devices** | mDNS, UPnP / SSDP, NetBIOS, host name, reverse DNS (see below) |
| **What each audio device is** | Its maker and model, matched against a list of common gear (see below) |
| **The ISP node** | ipinfo.io once a scan; pings to 1.1.1.1 and 8.8.8.8 every 10 s |

More detail:

- **Milan error counters**: on every stream in, media lock lost, interruptions, lost packets,
  late, early and uncertain timestamps, and unsupported formats; on each network link (both,
  on a redundant device), link down, CRC errors and gPTP grandmaster changes; on the media
  clock, lock lost. Details lists any above zero, and the Log records each rise between scans
  (and a restart, when they start again from 0).
- **What each other device is**: router, Wi-Fi access point, switch, printer, NAS, smart home,
  TV, phone or computer.
- **Names of other devices**: the best of the friendly name in its mDNS record (a
  Chromecast's "Living Room TV"), its UPnP / SSDP description (TVs, speakers, routers, Amazon
  and Sonos devices; also the maker and model), its service names, its NetBIOS name (Windows
  PCs, NAS), its host name and reverse DNS. Names that are only an ID are used last.
- **What each audio device is**: console, stagebox / I/O, amplifier, wireless receiver,
  microphone, DSP, intercom, loudspeaker, adapter or computer. It's worked out from the maker
  and model the device reports (Dante devices in mDNS; Milan / AVB devices in their own entity
  model, read over AVB). Otherwise its name is used ("STAGEBOX-2", "FOH-CONSOLE"). The list
  covers:
  - Yamaha (CL, QL, TF, RIVAGE, DM, Rio / Tio / RSio, PC-D amps, MRX / MTX, ADECIA, DZR);
  - L-Acoustics (LA4X, LA12X, LA7.16i, LA2Xi, P1, L-ISA);
  - d&b audiotechnik (D20 / D40 / D80, 5D / 10D / 30D / 40D, DS10, DS100);
  - Focusrite (RedNet A16R, D64R, MP8R, PCIeNX, Red interfaces);
  - Allen & Heath, DiGiCo, Midas / Behringer, Avid, PreSonus, Meyer Sound, Adamson, MOTU,
    RME, Shure, Sennheiser, QSC, Biamp, Powersoft, Lab.gruppen, Riedel, Clear-Com, …;
  - Audinate's AVIO adapters and Dante Virtual Soundcard get their product names.

**What it changes:** nothing, unless you ask. Apart from flashing, the app only reads: it
never changes a subscription, a stream, a device setting, an amplifier or a switch's
configuration — unless you turn on a [beta feature](#beta-features) (routing changes, cable
tests) and use it.

**Credits:** Dante's control protocol isn't published. The packet layouts come from the
public-domain [network-audio-controller](https://github.com/chris-ritsen/network-audio-controller)
project. AVB / Milan follow IEEE 1722.1 and the Avnu Milan specification. Powersoft's blink
command is from the notes in the MIT-licensed
[Bitfocus Companion Powersoft module](https://github.com/bitfocus/companion-module-powersoft-amplifiers).
The app is built with [Qt for Python](https://doc.qt.io/qtforpython-6/) (PySide6, LGPL).

---

## What it checks

Every problem shows in Errors, in the device's status, and in the Log.

**Audio and devices**

- Subscriptions that failed, with Dante's reason (unresolved, no more flows, bandwidth, clock
  domain, latency, …).
- Devices that don't answer Dante control, and Unica amplifiers with no matching Dante device.
- AVB streams bound to a talker that isn't on the network.
- A transmitter sending more than 4 unicast flows (a multicast flow would carry them as one).
- Devices offline (an error), and devices restarting.
- Milan / AVB devices' own error counters going up.

**Clock**

- No PTP clock leader heard (and, in the Log, the leader changing or going away).
- More than one Dante clock leader in the same PTP domain.
- AVB devices following different gPTP grandmasters (a gPTP island: a non-AVB switch or link).
- Devices at a different sample rate from the rest.
- Media clocks not locked (on the Clock page, in red).

**Links and ports**

- A device on a 100 Mb/s port, or a switch link slower than 1 Gb/s.
- Ports with input errors (usually a cable).
- Half-duplex ports.
- Frames dropped going out to a Dante device.
- Cable faults (opens, shorts) and cables over 90 m (with cable tests on).

**Switch configuration**

- A VLAN tagged on one end of a switch-to-switch link but not the other (it doesn't cross).
- A different native VLAN at each end of a link.
- A link in a LAG at one end only.
- Dante devices on more than one VLAN (they only see each other within one).
- A VLAN with IGMP snooping on and no querier anywhere (multicast flows stop after a few
  minutes).
- A PoE budget over 90 % used.
- Switch health: too hot (over 70 °C), a fan stopped, an SFP receiving too little light
  (under −14 dBm), a busy CPU; a switch restarting.

**Redundant networks**

- The primary and secondary networks cabled together, or meeting on one switch (same VLAN).
- A Milan device with redundancy seen on one network only.
- A device on the secondary only; the devices on the primary only are listed.

---

## Command line

```
python3 -m dante_mapper [options]
```

| Option | What it does |
|---|---|
| `--demo` | Open a made-up network |
| `--load map.json` | Open a saved map |
| `--json map.json` | Scan once, save the map, and stop (no window; needs no Qt) |
| `--interface en7` | Only scan this network card (name or IP). Default: every card |
| `--secondary en8` | The card on the secondary (redundant) network, if it isn't found by itself |
| `--switch IP` or `IP@community` | Also read this managed switch over SNMP v2c. Repeat for each switch |
| `--no-find-switches` | Read only the `--switch` ones, instead of asking every address found |
| `--read-community NAME` | The SNMP read community switches are found with (then public). Default: public |
| `--cable-test off\|unused\|all` | Cable tests: off (default), ports with no link, or every port (each link drops ~2 s) |
| `--write-community NAME` | The switches' SNMP write community, for `--cable-test`. Default: private |
| `--duration 4` | Seconds to listen for devices and clocks (default 4) |
| `--no-avb` | Don't look for AVB / Milan devices |
| `--no-sweep` | Don't probe every address on the subnet |
| `--no-unica-state` | Don't ask Powersoft amplifiers whether they're in standby |
| `--unica-user`, `--unica-password` | Powersoft login (`powersoft` / `powersoft` by default) |

Run as root / administrator to also find the clock leader (PTP uses ports 319 and 320) and
AVB / Milan devices (raw Ethernet).

---

## Building the apps

GitHub Actions builds them (`.github/workflows/build.yml`) on Windows, an Apple Silicon Mac and
an Intel Mac. On each, it:

- checks the code from the source (see [docs/developing.md](docs/developing.md));
- builds the app, which leaves the tests out, and checks it opens;
- does a real scan, and on macOS tries the root helper.

It runs only when started by hand: on the **Actions** page choose **Build apps → Run
workflow**, pick the branch, and type a version to publish a release (or leave it empty to
only build).

To build one yourself:

```
python3 -m pip install pyinstaller==6.22.3 pillow -r requirements.txt
pyinstaller --noconfirm packaging/network_mapper.spec
```

The app lands in `dist/`. More in [docs/developing.md](docs/developing.md).

---

## Troubleshooting

**Nothing found**

- mDNS and AVB stay inside one subnet and VLAN, so the laptop must be on the audio network
  itself.
- Every network card is scanned, so a second card on the secondary Dante network works too.
- If Windows Firewall asked, make sure the app is allowed on private networks.
- On a Mac, make sure you clicked **Allow** when macOS asked about the local network (System
  Settings → Privacy & Security → Local Network).

**No switches (devices listed under the router, no ports or speeds)**

- Turn on SNMP v2c and LLDP on the switches.
- Check **Settings → Switches → Read password** matches the switches' SNMP read community.
  The Log says which community was tried.
- Meraki: SNMP must be turned on in the Dashboard first (see
  [Particular switches](#particular-switches)).
- If one still isn't found, put its address in **Settings → Switches → Also read**.

**No AVB / Milan devices**

- Mac: run **Scan → Set Up Milan / AVB Access**.
- Windows: install [Npcap](https://npcap.com/#download).
- From source: on Windows run as administrator; on Linux run as root.
- Check **Settings → Scan → Find AVB and Milan devices** is on.

**"The app needs PySide6"** when running from source: run
`python3 -m pip install -r requirements.txt` with Python 3.10 or newer (Xcode's Python 3.9 is
too old). Without Qt, `--json map.json` still scans and saves the map.

**macOS won't open the app**: System Settings → Privacy & Security → **Open Anyway** (see
[On a Mac](#on-a-mac)). **Windows SmartScreen**: **More info → Run anyway**.

**Clicking in Flows does nothing / "refused"**: routing changes are a beta feature. Turn on
**Settings → Beta → Change routing on the network**.

**No cable lengths**: Milan / AVB devices give theirs with Beta on. For other devices, turn on
**Settings → Beta → Cable tests**, check the Write password, and
make sure the switch has a cable tester (Netgear M4250, M4300 and other FASTPATH switches).
Ports with a link are only tested with **Every port**.

**No speeds on the map**: speeds come only from managed switches (see
[Why speeds need switches](#why-speeds-need-switches)), and Traffic must be on in View → Map
Overlays.
