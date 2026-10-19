# Network Mapper

A desktop app that maps an audio network: the switches, which port each device is on and at what
speed, the links between switches, the clock leader, the audio flows, and every other device on
the network. It finds **Dante**, **AVB** and **Milan** devices, and Powersoft Unica amplifiers
with their on/standby state, and it can **flash a device's front panel** so you can find it in
the rack. It's built for big systems: hundreds of devices on dozens of switches.

![Network Mapper](docs/screenshot.png)

## Download

From the [Releases](../../releases) page (or the latest run under **Actions → Build apps**):

| Computer | File |
|---|---|
| Mac with Apple Silicon (M1 and later), macOS 14 or newer | `NetworkMapper-macOS-AppleSilicon.dmg` |
| Mac with an Intel processor, macOS 14 or newer | `NetworkMapper-macOS-Intel.dmg` |
| Windows 10 / 11 (Windows 11 on ARM runs it too, through its x64 emulation) | `NetworkMapper-Windows.exe` |

Not sure which Mac? Apple menu → About This Mac: "Chip: Apple M…" is Apple Silicon.

### Mac

1. Open the `.dmg` and drag **Network Mapper** to **Applications**.
2. Open it. The first time, macOS says it can't check the app for malicious software, because
   the app isn't signed with a paid Apple developer certificate. Click **Done**, then go to
   **System Settings → Privacy & Security**, scroll down, and click **Open Anyway** next to
   "Network Mapper". You only do this once.
3. The first time, it offers to set up **Milan / AVB access**. Those devices use raw Ethernet,
   which macOS keeps for administrators, so (like Wireshark) the app asks for your password
   **once** to let you use it, and never again. If Wireshark is installed, that's already done
   and it doesn't ask at all. **Not Now** maps everything else; **Scan → Set Up Milan / AVB
   Access** does it later, and **Scan → Remove Milan / AVB Access** undoes it.
4. If macOS asks to let Network Mapper find devices on your local network, click **Allow**.

### Windows

1. For AVB and Milan devices, install [Npcap](https://npcap.com/#download) first (free; the
   default options are right). Without it, everything else works.
2. Run `NetworkMapper-Windows.exe`. Windows SmartScreen says it "protected your PC", because the
   app isn't signed: click **More info → Run anyway**.
3. If Windows Firewall asks, allow it on **private networks**. It needs to hear the devices'
   announcements.

## Using it

At the top left, icon buttons (hover for their names): **Settings**, **Rescan**,
**Audio Only**, **Flash**. In the middle, the seven pages (Network, Devices, Flows, Connections, Clock,
Switches, Log; Ctrl/⌘ 1-7). At the right, the search field (Ctrl/⌘+F): on the map it finds a device, in
Devices, Flows, Connections and Log it filters what's shown. Link Labels and zoom are under View. Tables sort
numbers as numbers (IP addresses, ports).

The pages:

| Tab | |
|---|---|
| **Network** | Each switch is a node with its devices listed under it: name, port, status. Switches hang under the switch they connect to, as a tree with the top switch at the top in the middle: each link leaves the side of a switch and goes into the top of the switch under it, labelled with the ports and speed. The map is laid out in the shape of the window and scaled to fill it, and keeps fitting as you resize the window or rescan; once you zoom or move it, it stays where you put it until you press **Zoom to Fit** |
| **Devices** | Every device in one table: what you look for first at the left: name, **status** (its errors and warnings, coloured, each one on hover; sort by it to see the worst first), type and protocol, IP, switch and port, model; then sample rate, clock (leader or follower, and an AVB / Milan device's media clock locked or unlocked, as Hive shows it), channels and power; the network details (speed, VLAN, secondary, MAC) last. Long text is cut short, all of it on hover. The search field filters it; click a column to sort |
| **Flows** | The routing grid, as in Dante Controller and Milan Manager, with **Dante** and **Milan / AVB** each in their own grid (they can't route to each other without a bridge): transmitters across the top and receivers down the side. A receiver's channels are what it takes from the network: on a stagebox they feed its outputs, on an amplifier its inputs. Each device opens into its channels (or AVB streams). Devices are in name order and channels in their own order, always: making or breaking a connection never moves a row or column, and the grid stays where you'd scrolled. A tick where a receive channel is subscribed to a transmit channel, green when the audio flows, amber or red when not; a receive channel with a problem shows it on its own row too (the row in amber or red, the problem named at its right, "● Unresolved", and in full on hover), and so does its device's row; a dot where two devices' own rows meet says something is routed between them. Click where a receive channel meets a transmit channel to connect them, and again to disconnect (with Settings → Beta → Change routing on the network on, or while working offline): a Dante subscription (ARC, to the receiver) or an AVB / Milan stream connection (ACMP `CONNECT_RX` / `DISCONNECT_RX`, to the listener). Each change goes in the Log. On a saved map it edits the map (offline editing; Save Map keeps it). Click a device's name to close it to one row, or open it again; click where two devices meet for the details |
| **Connections** | Who sends to whom, like Milan Manager's overview: talkers down the left, listeners down the right, a line for each connection in its status colour, and two dots on each device for the primary and secondary network. **Streams** draws one line per pair of devices; **Channels** opens every device into its channels, one line each. In Channels, drag a talker's channel onto a listener's channel to connect them, and right-click a line to disconnect it. Hover a device to pick out its connections; click it, or a line, for the details |
| **Clock** | Who the audio keeps time by: a card for each clock domain (Dante PTP: its leader, whether it's the preferred leader, how many follow it, the sample rates in use; Milan / AVB gPTP: its grandmaster, often an AVB switch, its followers and how many media clocks are locked), the clock problems in their colours, and every clocked device with its role (★ leader), domain, leader or grandmaster, sample rate (an odd one out in amber) and media clock (unlocked in red). Click a device for its details |
| **Log** | Like Dante Controller's and Milan Manager's event logs, it keeps listening between scans and logs what happens as it happens: a Dante device going offline within seconds of its heartbeats stopping, and coming back; a new device, which joins the map within seconds without a rescan, as in Dante Controller (a Dante device heard by its heartbeat is read for its name and channels; any other new address is named by reverse DNS); the clock leader changing, or none heard; an AVB / Milan entity departing, restarting or no longer advertising itself; AVB stream connections made or broken by any controller (Hive, Milan Manager). A device that goes offline shows so at once, on the map, in Devices and in Errors, until it's heard again. A history of the network: the first scan lists every device and switch it found and every problem; after that, every change. Starting the app compares with the last scan it saw, even in an earlier session, so it says what changed while it was closed. Then: problems appearing and clearing (including what the devices report themselves), devices and switches going offline and coming back, the clock leader changing, switch ports' input errors and output discards going up, and Milan / AVB devices' own error counters going up (lost media lock, lost packets, late timestamps, link down, …). Also the scanner's own warnings (a switch not answering, AVB not searched, a cable test failing) and what you did: rescans, routing changes, flashes, settings. Each severity has its colour, on the row and on the event itself: red errors, amber warnings, blue information, green when a problem clears. Show all events, errors and warnings, or errors only; the search field filters it; click an entry to go to its device or switch. Export CSV saves what's shown; **Clear** (or Edit → Clear Log) empties it, and clears the errors that are only counts so far (a switch port's input errors, its discards: switch counters only ever go up) from the sidebar's Errors list and the Errors window; each comes back if its count rises again. Problems that are still true (a device offline, an unresolved subscription, a VLAN mismatch, a slow port) stay up until they're put right. A device going offline is an error. The last 1000 entries are kept between runs |
| **Switches** | One switch at a time, sized to fit the window (a column nothing fills is hidden; long names shorten, with the full text on hover): every port (as **Port 6**; the switch's own name, like Gi1/0/6, and its description are on hover) with what's plugged in, link and speed (half duplex flagged), **access or trunk**, **native (untagged) VLAN and tagged VLANs**, LAG, PoE, cable, flow control, errors and drops; below, every VLAN with its untagged and tagged ports, IGMP snooping and querier; and at the bottom the **front panel**: every port where it is on the switch, green when linked at a gigabit or more, amber when slower, grey with no link, a red frame for errors, a bar for a trunk or LAG, ⚡ for PoE. Hover a port for its details; click it to find it in the table. Four parts, one at a time (the segmented control beside the switch's name): **Ports** is all of the above; **Statistics** is each port's unicast, multicast and broadcast packets in / out since the switch started, the share of broadcast in what it takes in (amber over 1%: a loop or a chatty device?), its discards and its errors. **Health** is the CPU, uptime and PoE use, and every sensor the switch reports (ENTITY-SENSOR-MIB): temperatures (amber over 70 °C), fans (amber when stopped), SFP optics' light sent and received (amber under −14 dBm received: a dirty or long fibre), voltages; each warning also goes in Errors. A switch that restarted between scans (its uptime went down) goes in the Log |

On the left, the **sidebar**, for getting around (like Finder's or Mail's). Each section folds
away with a click on its heading, and the whole sidebar hides with the toolbar's sidebar button
or View → Sidebar (⌃⌘S on a Mac, Ctrl+Alt+S on Windows):

- **Errors**: what's worth a look, each in its severity's colour; click one to go to it.
  A device with an **error** (something that stops audio now: a failed subscription, no clock
  leader, a device offline) flashes its whole row, on the map, here and in Devices; one with
  only **warnings** (it won't stop audio: a slow link, input errors, drops) flashes just its
  light.
  Double-click one (or View → **Errors Window**, ⇧⌘E) for every error in full in a window of
  its own, which follows each scan; right-click → **Show in Log** for them in the Log.
  A device that **went offline** is an error here and in the Errors window, though it's gone
  from the map, until it's back; if it was meant to go, right-click → **Dismiss**.
- **Groups**: your quick-select groups. Pick one and every page (the map, Devices, Flows) shows
  only its devices; **All Devices** shows everything again. Make a group with a right-click here
  (**New Group…**) or on a device (**Groups → New Group with This Device…**), and add or take
  devices out from a device's **Groups** menu. Groups are kept by MAC, like labels.
- **Devices**: every device, by type; click one to find it on the map.
- **Switches and Routers**: a switch opens its ports and VLANs; a router or access point is
  selected on the map.

On the right, **Details** shows whatever you select: a device (with every subscription), a switch
(model, firmware, VLANs, trunks, every port in use with its VLANs, and a link to its Switches
tab) or a flow. Selecting a device also tints the devices it sends to and receives from; a click
on an empty part of any page puts Details away again. If you close the Details pane yourself
(View → Details, or the Map Only workspace), what you select shows in a small Details window instead.

**Save Routing** and **Load Routing** (File menu) keep every connection in a file, like
Milan Manager's network state: load it on another day, or after someone has changed things,
and the app connects what differs and clears the channels the file's receivers shouldn't have
(receivers the file doesn't name are left alone). It says first how many changes that is and
which devices aren't on this network. On a saved map it edits the map: plan a show's routing
offline, Save Map, and load it onto the real network later.

On the map:

| | |
|---|---|
| Coloured bar at the left of a row | Blue: Dante. Orange: amplifier. Green: AVB / Milan. Grey: other device |
| Port on the right of a row | Amber: a 100 Mb/s port. Red: the port has input errors |
| ★ | Clock leader (on a switch: the gPTP grandmaster, an AVB switch) |
| ● red / amber | Something wrong with that device (see Status) |
| ○ green / amber | Powersoft amplifier on / in standby |
| **D** / **M** / **AVB** | A Dante device / a Milan device / an AVB device |
| **CTL** | On a control network (a VLAN named control, ctrl, mgmt, …) |
| **Router** (pink) / **Switch** (steel blue) / **Wi-Fi AP** (terracotta) | The network's own gear: the router (this computer's default gateway), switches (managed or not) and access points, each in its own colour on its node and its tag. Kept by Audio Only |
| **Internet** (sky blue) | This network's way out, under the router on its WAN link: the provider, public address and response time ("Venue Fibre · 203.0.113.45 · 9 ms"), or "No answer: the internet is down". Click it for the details. **View → Internet** (⇧⌘I, and the globe in the toolbar) shows or hides it, remembered like Audio Only. Its address and provider come from ipinfo.io once a scan; the response time from a ping to 1.1.1.1 and 8.8.8.8 every 10 s; the internet going down (no answer three times running) and coming back go in the Log |

Getting around the map:

| | |
|---|---|
| **Show on Map / in Devices / Its Switch Port** | From a device's right-click menu: the page opens on it and picks it out (on the map a ring flashes round it; in Devices its row is selected; in Switches its port is selected in the table and on the front panel). What you'd selected stays selected through each new scan |
| **Zoom to Fit** | The whole network: the four-corners button at the top right of the map (beside − and +), View menu, or Ctrl+0 (⌘0 on a Mac) |
| **Zoom** | Pinch on a trackpad, or Ctrl + scroll (⌘ + scroll on a Mac): it zooms around the pointer. Or **−** / **+** |
| **Move around** | Drag the map, scroll (two fingers on a trackpad; Shift + scroll for sideways), or the arrow keys |
| **Right-click** | A device: rename, flash, copy its name / IP / MAC, open its web page, show it on the map, in Devices or on its switch's ports. A switch: its ports and VLANs, copy its address, open its web page. The map: zoom, find, rescan, export. Status: copy |
| **Put a device under a switch** | Drag it onto an unmanaged switch, access point or router on the map, or right-click → **Move Under**. For switches the app can't read (no SNMP), so it can't know their ports. Kept by MAC; **Back to Where It Was Found** undoes it. Devices whose port nobody knows are listed in the router |
| **Map Overlays** | View → Map Overlays, each on its own: **Switch Ports** (off until you turn it on: each device's port on its row, "Port 5", amber when slower than a gigabit, red with input errors; the port is always on hover and in Details), **Traffic** (each device's "↓12 ↑3.4 Mb/s" beside its port, and each switch link's, both ways, in its label: from the switches' byte counters, read every 5 s by SNMP while the app watches), **Link Load Colours** (a switch link turns amber past half full, red past 80%), **Ping Times** (off until you turn it on: each device's response time, "0.4 ms", amber when slow or losing replies, "no reply" in red; one small ping per device every 10 s. Ping can't show a device's traffic: on a switched network that never passes this computer, so speeds come only from the switches), **Cable Lengths** (Beta: each device's cable, "49 m", or its fault in red, from the switches' cable tests) and **Link Labels**. A row keeps its port, marks and tags and at least the start of its name; the numbers fit in what's left, shortened if they must be (all of it on hover). Settings → Map → **Card width**: Standard or Wide (long names shortened), or **Fit everything** (every card as wide as the fullest row needs, growing and shrinking as overlays come and go) |
| **Workspaces** | The **Workspace** menu (or Settings → Workspace): **Default** (both side panels), **Map Only** (no side panels), **Troubleshooting** (both, on Devices), and your own: **Save Workspace…** keeps which panels show and their sizes, the page, Primary / Secondary / Both and the filters. Details opens by itself when you select something |
| **Rename a device** | Right-click it on the map or in Devices, **Rename…** in Details, or F2: your own label, kept by the device's MAC address so it survives rescans and new IPs. Its own name stays in Details and Find; an empty label goes back to it |
| **Find a device** | Ctrl+F (⌘F on a Mac): type part of a name, IP, MAC, model, maker or port; it jumps to the first match and tints the others. Enter for the next, Shift+Enter for the one before, Esc to close |

At the bottom left: the **network card** being scanned (pick another there to scan it, or
**…** for all the scan settings), then whether it's connected (green), scanning (amber) or not
connected (red).

**Settings** (⌘, on a Mac; Ctrl+, on Windows) is laid out like a Mac's System Settings, a page
for each:

| Page | What it sets |
|---|---|
| **General** | What the app does when it opens (scan, open the last map, or start a new offline design); rescanning on its own every 30 s to 15 min |
| **Scan** | The network card and the secondary network's card, how long to listen, AVB / Milan, probing the whole subnet; asking amplifiers whether they're on or in standby (Powersoft; only read) |
| **Switches** | **Find managed switches on their own** (on by default: nothing to type in), the **read password** they're found with (the switches' SNMP read community; public too), and any switch to read that isn't found |
| **Device Logins** | The logins the app uses: Powersoft amplifiers' user and password, and logins for particular devices (by name or IP: an amplifier's own user and password, a switch's own read and write communities). Kept on this computer, sent only to the device they're for |
| **Appearance** | Dark theme, Vibrant Colours, Colour-blind mode, text size, flashing lights on or off, how soon tooltips show |
| **Map** | Link labels, Audio Only, the network shown, card width |
| **Errors & Log** | Keeping devices that went offline in Errors; notes in the Errors list; how many Log entries to keep |
| **Workspace** | Pick a workspace, save the current layout as one, delete your own |
| **Beta** | Every Beta feature, each turned on by itself under **Turn on beta features**: **Change routing on the network** (and Ask before each change), **Cable tests** (what to test, and the switches' **write password**: the SNMP write community that lets the app start a switch's cable tester) and the **Dante ↔ Milan Bridge** |

**Restore Defaults** puts the page you're on back as it was. The app remembers everything.

**Changing devices is off until you turn it on** (Settings → Beta → Turn on beta features,
then the feature you want: you don't have to take them all). Until then the app only reads the
network: routing on the Flows and Connections pages, Load Routing and sending an offline
design's routing are refused with a note in the status bar and the Log (and, the first time, a
message with a button to the Beta settings); cable tests and the bridge aren't offered. **Flash** always works: it only blinks a device's
lights. Working offline always works too: it changes your design, not the network. **Ask
before each change** adds a confirmation to every change. **Rescan** scans again (F5; ⌘R on a Mac). **Flash** flashes
the selected device (Ctrl+I; ⌘I on a Mac). **File** saves a map, opens a saved one, or exports it.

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
| **Everything** | All of the above, a sheet each, in one Excel workbook (⇧⌘X) |
| **Network Report (PDF)** | The network on a few landscape A4 pages, to hand over or keep with a show file: a summary (devices by kind, switches, flows, clock leader, sample rates, problems) with a picture of the map, then every problem, the switches (model, firmware, address, uptime, CPU, hottest sensor, SFP optics), the devices, the routing and the VLANs |

Workbooks have a bold header row that stays in view, with filters. **Log…** exports the Log
(what it shows, to Excel or CSV) and **Picture of the Map…** a PNG (⌘E).
**Audio Only** (toolbar, View menu, Ctrl/⌘+Shift+A) shows the audio devices and the network's
own gear (routers, access points, switches), hiding computers, printers, phones and the rest,
on the map, in Devices and in Find; **Dark Theme** switches
between dark and light (also in Settings → Appearance, with **Vibrant Colours**: routers, switches and access points with header bars in their full colour, or off for a quieter tint, also in the View menu). Every colour is checked to read clearly on its background in both.

**Colour-blind mode** (Settings → Appearance) swaps the colours for a set anyone can tell
apart, whatever their colour blindness (Okabe and Ito's: no red against green). Errors turn
vermillion and warnings yellow, and their marks change shape too: errors are squares and
warnings triangles, everywhere a status light shows.

### Offline mode

Like Dante Controller's and Milan Manager's: work on the system with no devices connected,
or change a live one without touching it.

- **Scan → Work Offline** (⇧⌘O; Ctrl+Shift+O on Windows) turns the map on screen into a
  design. Routing changes (Flows, Connections) go to the design, not the devices; nothing is
  sent and the network isn't scanned. An opened saved map is always offline.
- **File → New Offline Design** (⇧⌘N) starts from nothing.
- **Edit → Add Virtual Device…** (⇧⌘D, or right-click a switch → **Add Virtual Device
  Here…**) adds a device that isn't on the network yet: pick common gear (a Yamaha CL5,
  Rio3224-D2, RedNet A16R, L-Acoustics LA12X, …) or set the maker, model, Dante or Milan /
  AVB, its channels or streams, and the switch port it plugs into. It shows **NEW** on the map
  and is routed like any other device. Right-click a device → **Remove from Design** takes one
  out.
- **File → Save Map** keeps the design; open it again another day.
- **Going back online** (Work Offline again, or Rescan) scans, then sets the design beside
  the network: devices missing, extra or a different model, and the routing that differs.
  **Send the Design's Routing** connects and clears channels and streams to match the design
  (skipping devices that aren't there); **Back to the Design** returns to it.

### Flash a device's front panel

| Device | How |
|---|---|
| Dante | Dante's identify command (UDP 8700). The device decides how long it flashes |
| Powersoft Unica | The amplifier API's `BLINK`, then `BLINK_OFF` after 10 s |
| AVB / Milan | `SET_CONTROL` on the entity's IDENTIFY control: on, then off after 10 s |

A Powersoft amplifier with Dante gets both. Flashing only blinks lights, so it always works,
even with changing devices off.

### Network Tools

A menu of their own (between Scan and View), and **Network Tools** in a device's or a switch's
right-click menu. Each works on what's selected, or asks for an address or name:

- **Ping** (⇧⌘P): four pings with the computer's own `ping`: whether it answered and how
  quickly ("4 of 4 answered · 0.4 ms average, 1.1 ms slowest").
- **Traceroute**: the routers on the way to it, hop by hop, with their times (to reach the
  internet, say, or a device on another subnet).
- **Look Up Name**: the name for an address, or the address for a name.
- **Trace Path To…** (⇧⌘T): from the selected device to one you pick, switch by switch and
  port by port ("FOH-CONSOLE → SW-FOH (Port 1 → Port 9) → SW-STAGE (Port 9 → Port 5) →
  AMP-SUB"): the switches and the cables between them light up on the map, and the hops are
  listed. It follows the network shown (primary or secondary). **Clear Path**, or selecting
  something else, puts it away.

The results collect in the Network Tools window (**Show Results**; Copy to take them
elsewhere), and each goes in the Log. They only read the network, so they always work.

### Dante ↔ Milan bridge (beta, groundwork)

With **Settings → Beta** on, **View → Dante ↔ Milan Bridge** sets up a bridge built into the
app. Dante devices in AES67 mode connect through this computer to Milan / AVB devices, and
back again. Its window shows:

- the bridge's settings (name, sample rate, channels each way, AES67 addresses);
- a readiness checklist from the scan (Dante devices and their clock, the sample rate, Milan
  devices and the gPTP grandmaster, raw Ethernet access);
- every bridged channel;
- what it will announce on each side: the AES67 streams' SDP, and the Milan entity.

This is the groundwork. The audio engine, the Milan entity's controller-facing side and the
clocking between the two sides are still to come, so **Start** stays off. The plan is in
[docs/bridge.md](docs/bridge.md).

### Status

- Subscriptions that failed, with Dante's reason (unresolved, no more flows, bandwidth, clock
  domain, latency, …)
- A device on a 100 Mb/s port, or a switch link slower than 1 Gb/s
- Ports with input errors (usually a cable)
- More than one Dante clock leader in the same PTP domain
- AVB devices following different gPTP grandmasters (a gPTP island: a non-AVB switch or link)
- AVB streams bound to a talker that isn't on the network
- Devices at a different sample rate from the rest
- A transmitter sending more than 4 unicast flows (a multicast flow would carry them as one)
- Devices that don't answer Dante control, and Unica amplifiers with no matching Dante device
- **Switch configuration:**
  - a VLAN tagged on one end of a switch-to-switch link but not the other (it doesn't cross)
  - a different native VLAN at each end of a link; a link in a LAG at one end only
  - Dante devices on more than one VLAN (they only see each other within one)
  - a VLAN with IGMP snooping on and no querier anywhere (multicast flows stop after a few
    minutes)
  - half-duplex ports, frames dropped going out to a Dante device, a PoE budget over 90 % used

---

## What it reads

| On the map | Comes from |
|---|---|
| **Switches** and their ports | SNMP v2c: `sysName`, `ifName`, `ifHighSpeed`, `ifOperStatus`, `ifInErrors` |
| **Links between switches** | LLDP neighbours. Without LLDP, the port where each switch has learned the other's MAC |
| **Switch configuration**: VLANs, tagged / untagged ports, native VLAN (PVID), LAGs, port descriptions, duplex, PoE, model and firmware | SNMP v2c, standard MIBs: Q-BRIDGE (`dot1qVlanStaticTable`, `dot1qPvid`), IEEE 802.3 LAG, IF-MIB `ifAlias`, EtherLike duplex, POWER-ETHERNET, ENTITY |
| **Netgear M4250 / M4300 extras**: IGMP snooping and querier per VLAN (which switch is querier, the querier it hears), flow control, model and firmware | Netgear's FASTPATH MIB (`NETGEAR-SWITCHING-MIB`, 1.3.6.1.4.1.4526.10.1) |
| **Which port each device is on** | The switches' MAC tables (Q-BRIDGE / BRIDGE MIB), matched against each device's MAC |
| **Dante devices**: name, model, IP, channels, sample rate | mDNS (`_netaudio-arc`, `-cmc`, `-chan`) and Dante's heartbeat multicast, then Dante's control protocol on UDP 4440 |
| **AVB and Milan devices**: name, firmware, serial, streams, Milan version | IEEE 1722.1 over raw Ethernet: ADP discovery, AECP descriptors, Milan's `GET_MILAN_INFO` |
| **Powersoft amplifiers** and their on / standby state | Unica discovery on UDP 8004 and Powersoft's third-party HTTPS API on 4843 |
| **What each other device is**: router, Wi-Fi access point, switch, printer, NAS, smart home, TV, phone, computer | The default gateway; the services it advertises over mDNS; its host name; the maker in its MAC address |
| **What each audio device is**: console, stagebox / I/O, amplifier, wireless receiver, microphone, DSP, intercom, loudspeaker, adapter, computer | Its maker and model as it reports them (Dante devices in mDNS; Milan / AVB devices in their own entity model, read over AVB), matched against a list of common Dante and Milan gear. Yamaha (CL, QL, TF, RIVAGE, DM, Rio / Tio / RSio, PC-D amps, MRX / MTX, ADECIA, DZR), L-Acoustics (LA4X, LA12X, LA7.16i, LA2Xi, P1, L-ISA), d&b audiotechnik (D20 / D40 / D80, 5D / 10D / 30D / 40D, DS10, DS100), Focusrite (RedNet A16R, D64R, MP8R, PCIeNX, Red interfaces) and Allen & Heath, DiGiCo, Midas / Behringer, Avid, PreSonus, Meyer Sound, Adamson, MOTU, RME, Shure, Sennheiser, QSC, Biamp, Powersoft, Lab.gruppen, Riedel, Clear-Com, …; Audinate's AVIO adapters and Dante Virtual Soundcard get their product names. Otherwise its name ("STAGEBOX-2", "FOH-CONSOLE") |
| **Names of other devices** | The best of: the friendly name in its mDNS record (a Chromecast's "Living Room TV"), its UPnP / SSDP description (TVs, speakers, routers, Amazon and Sonos devices; also maker and model), its service names, its NetBIOS name (Windows PCs, NAS), its host name and reverse DNS. Names that are only an ID are used last |
| **Every other device**: computers, desks, printers, … | Every mDNS service on the network, a sweep of each subnet, the switches' MAC tables, reverse DNS |
| **Audio flows** | Dante receive subscriptions, and AVB listener stream bindings (ACMP `GET_RX_STATE`) |
| **Milan error counters** | What each Milan / AVB device counts itself (AECP `GET_COUNTERS`): on every stream in, media lock lost, interruptions, lost packets, late, early and uncertain timestamps, unsupported formats; on each network link (both, on a redundant device), link down, CRC errors, gPTP grandmaster changes; on the media clock, lock lost. Details lists any above zero, and the Log records each rise between scans (and a restart, when they start again from 0) |
| **Clock** | PTP v1/v2 on 224.0.1.129 for Dante; for AVB, each device's gPTP grandmaster |

Apart from flashing, the app only **reads**: it never changes a subscription, a stream, a device
setting, an amplifier or a switch's configuration.

## Getting the most out of it

- **Turn on SNMP (read-only, v2c) and LLDP on the switches.** Each scan asks every address it
  finds, and the router, whether it's a switch (with Settings → Switches → Read password, then
  public), then the switches those see over LLDP: there's no list to keep. A switch it finds
  gives the map its ports, VLANs and the live up / down speeds. Without switches the devices are
  listed under the router, with flows and clock, but no ports or speeds; the Log says which
  community was tried. Cisco Meraki: switches and security appliances answer SNMP only once it's
  turned on in the Dashboard (Network-wide → General → SNMP, v2c, with a community); put that
  community in Settings → Switches → Read password.
- **AVB / Milan** need raw Ethernet: on a Mac, the one-time Milan / AVB access setup (above); on
  Windows, Npcap.
- **Netgear M4250:** in the switch's web UI, add a read-only SNMP v1/v2 community (SNMP →
  Community Configuration) that allows the laptop's address, and keep LLDP on (the default). The VLANs, trunks and IGMP querier then show up in the Switches tab. Netgear doesn't
  publish an API for the M4250, so SNMP is how it's read; QoS / DSCP trust and EEE aren't shown.
- **Cable lengths:** Settings → Beta → **Cable tests** (a test writes to the switch) uses the switches' own cable
  tester (Netgear M4250, M4300 and other FASTPATH switches) for each cable's length and any open
  or short, shown in Switches (Cable) and Details. It needs the switches' **write password**
  (Settings → Beta: their SNMP write community; Netgear's default is "private"). By default it tests only ports with no link, which is safe
  during a show (a cable plugged in at one end is still measured); **Every port** briefly drops
  each device's link (about 2 s), so use it before the show. Links to other switches are never
  tested. Results are kept for ten minutes, or until the port's link changes. Status warns of
  opens, shorts and cables over 90 m.
- **Redundant networks (Dante and Milan primary / secondary):** give the laptop a network card
  on each network, and add both networks' switches. The secondary is the card on 172.31.x
  (Dante's default secondary range), or the one chosen in Settings → Scan (`--secondary`). The
  map has **Primary | Secondary | Both** at its top left (always there: without a secondary
  network, Secondary and Both are greyed out and say why); Devices gets a Secondary column
  and Details shows each port's network. Status warns when the two networks are cabled
  together or meet on one switch (on the same VLAN), when a Milan device with redundancy is
  seen on one network only, when a device is on the secondary only, and lists the devices on
  the primary only.
- **Unmanaged switches** between managed ones: the devices behind one show on the managed port
  it's plugged into, each in its own row.
- **Device makers** come from the MAC address: the app carries the IEEE's whole list of makers'
  MAC prefixes (with Wireshark or nmap installed, their newer list too). A device that gives no
  name of its own shows its maker and address, "Ubiquiti (192.168.1.23)". (A MAC address holds
  only the maker, not a name: names come from mDNS, DNS, NetBIOS and Dante itself.) Some
  makers, RME and Allen & Heath among them, have no MAC prefix of their own; their devices are
  known by the maker and model they report.
- **Nothing found?** mDNS and AVB stay inside one subnet and VLAN, so the laptop must be on the
  audio network itself. Every network card is scanned, so a second card on the secondary Dante
  network works too.

---

## From the source code

Python 3.10 or newer, and Qt for Python:

```
cd Network-Mapper
python3 -m pip install -r requirements.txt
python3 -m dante_mapper --demo              # the app, on a made-up 96 kHz show network
python3 -m dante_mapper                     # the app, scanning (on a Mac it asks for your
                                            # password, for AVB / Milan and the clock)
python3 -m dante_mapper --json map.json     # scan once and save the map, no window
```

| Option | |
|---|---|
| `--switch IP` or `IP@community` | A managed switch to read over SNMP v2c. Repeat for each switch |
| `--interface en7` | Only scan this network card (name or IP). Default: every card |
| `--duration 4` | Seconds to listen for devices and clocks |
| `--no-avb`, `--no-sweep`, `--no-unica-state` | Skip AVB / Milan, the subnet sweep, or the amplifiers' power state |
| `--unica-user`, `--unica-password` | Powersoft login, `powersoft` / `powersoft` by default |
| `--json map.json` | Scan once, save the map, and stop (no window; needs no Qt) |
| `--load map.json` | Open a saved map |
| `--demo` | Open a made-up network |

### Run it in VS Code

1. Install [VS Code](https://code.visualstudio.com) and [Python 3.10 or newer](https://www.python.org/downloads/)
   (the `python3` that comes with Xcode is 3.9: too old). On a Mac, also run
   `xcode-select --install` once, for git.
2. Get the code: **File → Open Folder…** on a copy (`git clone https://github.com/bacoj913/Network-Mapper.git`),
   or **Clone Git Repository…** on VS Code's start page. Install the Python extension when it
   offers.
3. **Terminal → Run Task… → Set up: Python environment** (once): makes `.venv` and installs Qt.
   When VS Code asks, use `.venv` as the interpreter (or **Python: Select Interpreter**).
4. **Run and Debug** (the play button in the sidebar), pick a configuration, press ▶ (or F5):

   | | |
   |---|---|
   | **Network Mapper** | The app, scanning every network card |
   | **Network Mapper: demo network** | The made-up show network, no hardware needed |
   | **Network Mapper: choose a network card** | Asks for the card (`en0`, `Ethernet 2`, or its IP) |
   | **Scan once to scan.json** | A scan without the window, written to `scan.json` |
   | **Tests** | The tests, in the terminal (they're also in the **Testing** panel) |

   On a Mac the app offers the one-time Milan / AVB access setup, just as the built app does. On Windows, run VS Code as administrator for those (and install
   [Npcap](https://npcap.com) for AVB).
5. **Terminal → Run Task… → Build the app** makes the Mac app or Windows `.exe` in `dist/`
   (**Open the built app** runs it). It's the same build as **Run workflow** on GitHub, without
   using Actions minutes.

### How it works

| File | |
|---|---|
| `dante_mapper/gui/` | The app window (Qt): `window.py`, the map drawing in `mapview.py`, the Switches tab in `switches.py`, `theme.py` |
| `dante_mapper/layout.py` | Where everything goes on the map, and a checker for drawing problems |
| `dante_mapper/engine.py` | Runs the scanner, in the app or as the macOS root helper |
| `dante_mapper/topology.py` | Runs the scans and merges them into one map |
| `dante_mapper/mdns.py` | Finds Dante devices, and every other service, with mDNS / DNS-SD |
| `dante_mapper/arc.py` | Names, channel counts and subscriptions over Dante's control protocol; identify |
| `dante_mapper/avb.py` | AVB / Milan: discovery, descriptors, Milan info, stream bindings, identify |
| `dante_mapper/hosts.py` | Every other device: subnet sweep, Dante heartbeats, MAC makers, reverse DNS |
| `dante_mapper/netif.py` | This computer's network cards |
| `dante_mapper/ptp.py` | Listens to PTP for the clock leader and followers |
| `dante_mapper/snmp.py` | A small SNMP v2c client, and the switch tables it reads |
| `dante_mapper/switchconfig.py` | A switch's configuration over SNMP: VLANs, trunks, LAGs, PoE, Netgear IGMP |
| `dante_mapper/unica.py` | Powersoft Unica discovery, standby state, and blink |
| `dante_mapper/bridge/` | The Dante ↔ Milan bridge (beta): settings, AES67 and Milan packets, readiness |
| `dante_mapper/monitor.py` | Watching between scans: Dante heartbeats, PTP, AVB ADP and ACMP, as events |
| `dante_mapper/offline.py` | Offline mode: virtual devices, and comparing a design with the network |
| `dante_mapper/demo.py` | The made-up networks: the demo, and big ones for testing |

On macOS, raw Ethernet (AVB / Milan) goes through the packet filter devices, `/dev/bpf*`, which only
root may open. The one-time setup does what Wireshark's ChmodBPF does: it puts you in the
`access_bpf` group and installs a start-up job (`/Library/LaunchDaemons/com.networkmapper.chmodbpf.plist`,
running `/Library/Application Support/Network Mapper/ChmodBPF`) that lets that group use those
devices. From your next login the app scans everything as you. For the session you set it up in,
it also starts its scanner as a separate root process, which only answers the app (on 127.0.0.1,
with a random key it's given at start) and stops when the app quits.

Dante's control protocol isn't published. The packet layouts come from the public-domain
[network-audio-controller](https://github.com/chris-ritsen/network-audio-controller) project.
AVB / Milan follow IEEE 1722.1 and the Avnu Milan specification. Powersoft's blink command is from
the notes in the MIT-licensed
[Bitfocus Companion Powersoft module](https://github.com/bitfocus/companion-module-powersoft-amplifiers).
The app is built with [Qt for Python](https://doc.qt.io/qtforpython-6/) (PySide6, LGPL).

### Tests

No hardware needed: they use fake Dante, AVB and SNMP devices on localhost, and lay out made-up
networks of up to 600 devices on 40 switches, checking that nothing overlaps and no line crosses
a node or a label. The app window is tested off screen. The AVB tests send raw frames on the
loopback interface, so they run only on Linux as root.

```
QT_QPA_PLATFORM=offscreen python3 -m unittest discover tests
```

### Building the apps

GitHub Actions builds them (`.github/workflows/build.yml`) on Windows, an Apple Silicon Mac and an
Intel Mac, runs the tests there, runs each app's self-test (its window on the demo and on a
270-device network, with pictures uploaded as `screenshots-…`), a real scan, and on macOS the
root helper. It runs only when started by hand: on the **Actions** page choose **Build apps →
Run workflow**, pick the branch, and type a version to publish a release (or leave it empty to
only build). To build one yourself:

```
python3 -m pip install pyinstaller==6.22.3 pillow -r requirements.txt
pyinstaller --noconfirm packaging/network_mapper.spec
```
