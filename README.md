# Dante Network Map

A topology map of an audio network, in the style of Milan Manager's network view. It shows the
switches, which port each device is plugged into and at what speed, the clock leader, the audio
flows between devices, and every other device on the network. It finds **Dante**, **AVB** and
**Milan** devices, and Powersoft Unica amplifiers with their on/standby state. It can **flash a
device's front panel** so you can find it in the rack.

It runs on a laptop on the network and shows the map in your browser.

## Download

From the [Releases](../../releases) page (or the latest run under **Actions → Build apps**):

| Computer | File |
|---|---|
| Mac with Apple Silicon (M1 and later) | `NetworkMapper-macOS-AppleSilicon.dmg` |
| Mac with an Intel processor | `NetworkMapper-macOS-Intel.dmg` |
| Windows 10 / 11 (Windows 11 on ARM runs it too, through its x64 emulation) | `NetworkMapper-Windows.exe` |

Not sure which Mac? Apple menu → About This Mac: "Chip: Apple M…" is Apple Silicon.

### Mac

1. Open the `.dmg` and drag **Network Mapper** to **Applications**.
2. Open it. The first time, macOS says it can't check the app for malicious software, because
   the app isn't signed with a paid Apple developer certificate. Click **Done**, then go to
   **System Settings → Privacy & Security**, scroll down, and click **Open Anyway** next to
   "Network Mapper". You only do this once.
3. It asks for your Mac password. That's what lets it find AVB and Milan devices (they use raw
   Ethernet, which needs administrator rights). **Cancel** maps everything else without them.
4. The map opens in your browser. The app has no Dock icon: it *is* the page. **Quit** in the
   page stops it; so does closing the page, after 10 minutes. Opening the app again while it
   runs just shows the map again.

If macOS asks to let Network Mapper find devices on your local network, click **Allow**.
What it's doing is logged to `~/Library/Logs/Network Mapper.log`.

### Windows

1. For AVB and Milan devices, install [Npcap](https://npcap.com/#download) first (free; the
   default options are right). Without it, everything else works.
2. Run `NetworkMapper-Windows.exe`. Windows SmartScreen says it "protected your PC", because the
   app isn't signed: click **More info → Run anyway**.
3. If Windows Firewall asks, allow it on **private networks**. It needs to hear the devices'
   announcements.
4. A console window shows what it's doing, and the map opens in your browser. Close the window,
   or **Quit** in the page, to stop it.

### From the source code

Python 3.8 or newer; nothing to install.

```
cd Network-Mapper
python3 -m dante_mapper --demo                  # try it with a made-up network
sudo python3 -m dante_mapper --switch 192.168.10.2 --switch 192.168.10.3
```

The map opens at <http://localhost:8470/>. `sudo` (administrator on Windows) is what lets it find
AVB / Milan devices and the Dante clock leader; without it, everything else works. Every network
card is scanned, Wi-Fi included; to use only the wired one, add `--interface en7` (the name
`ifconfig` or `ipconfig` shows for your Ethernet adapter). The app takes the same options:
`"/Applications/Network Mapper.app/Contents/MacOS/Network Mapper" --switch 192.168.10.2`, or
`NetworkMapper-Windows.exe --switch 192.168.10.2`.

![The map of the demo network, with the console selected](docs/screenshot.png)

---

## What it shows

| On the map | Comes from |
|---|---|
| **Switches**, with their ports | SNMP: `sysName`, `ifName`, `ifHighSpeed`, `ifOperStatus`, `ifInErrors` |
| **Switch-to-switch links** (thick blue) | LLDP neighbours. Without LLDP, the port where each switch has learned the other's MAC |
| **Devices under their port**, line coloured by speed | The switch's MAC table (Q-BRIDGE / BRIDGE MIB), matched against each device's MAC |
| **Dante devices** (blue edge): name, model, IP, channels, sample rate | mDNS (`_netaudio-arc`, `-cmc`, `-chan`) and Dante's heartbeat multicast, then Dante's control protocol on UDP 4440 |
| **AVB and Milan devices** (green edge): name, firmware, serial, streams, Milan version | IEEE 1722.1 over raw Ethernet: ADP discovery, AECP descriptors, Milan's `GET_MILAN_INFO` |
| **Powersoft amplifiers** (orange edge), with a dot for on / standby | Unica discovery on UDP 8004 and Powersoft's third-party HTTPS API on 4843 |
| **Every other device** (grey edge): computers, desks, printers, … | Every mDNS service on the network, a sweep of each subnet, the switches' MAC tables, reverse DNS |
| **This computer** (green edge) | Where the laptop running the map is plugged in |
| **Audio flows** (arrows; unicast blue, multicast purple, AVB green, failed red dashed) | Dante receive subscriptions, and AVB listener stream bindings (ACMP `GET_RX_STATE`) |
| **★ Clock leader**, ◷ followers | PTP v1/v2 on 224.0.1.129 for Dante; for AVB, each device's gPTP grandmaster. ★ on a switch: an AVB switch is the grandmaster |

Click a device to highlight its flows and see its details. Click a switch for its ports.
**Devices** shows everything as a table. Untick **Other devices** to see only audio gear.

When more than 4 unknown devices sit behind one switch port (an office network, an unmanaged
switch), they're shown as one stacked card. Click it for the list.

### Flash a device's front panel

Select a device and press **⚡ Flash front panel**, or **Flash** in the Devices table.

| Device | How |
|---|---|
| Dante | Dante's identify command (UDP 8700). The device decides how long it flashes |
| Powersoft Unica | The amplifier API's `BLINK`, then `BLINK_OFF` after 10 s |
| AVB / Milan | `SET_CONTROL` on the entity's IDENTIFY control: on, then off after 10 s |

A Powersoft amplifier with Dante gets both. Flashing is the only thing the mapper changes on a
device.

### Health

The side panel lists what's worth a look:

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

---

## Options

| Option | |
|---|---|
| `--switch IP` | A managed switch to read over SNMP v2c, community `public`. Repeat for each switch |
| `--switch IP@community` | The same, with another community |
| `--interface IP` | Only scan the network card with this address (or name, e.g. `en0`). Default: every card |
| `--duration 4` | Seconds to listen for devices and clocks |
| `--no-avb` | Don't search for AVB / Milan devices |
| `--no-sweep` | Don't probe every address on the subnet (other devices then come only from mDNS, the switches and the ARP cache) |
| `--json map.json` | Scan once, save the map, and stop |
| `--load map.json` | Show a saved map |
| `--demo` | Show a made-up network |
| `--unica-user`, `--unica-password` | Unica login, `powersoft` / `powersoft` by default |
| `--no-unica-state` | Don't ask the amplifiers whether they're in standby |
| `--port 8470` | Web page port |
| `--host 0.0.0.0` | Let other computers open the map (it has no password, and anyone who can open it can flash devices) |

**Rescan** in the page scans again. **Save** downloads the map as JSON; **Open…** shows one.

---

## Getting the most out of it

- **Run it as root / administrator** (`sudo` on macOS and Linux). AVB and Milan devices aren't on
  IP, so finding them means raw Ethernet frames; the Dante clock leader means listening on PTP's
  ports 319 and 320. Both need it. Without, everything else still works and the panel says what's
  missing.
- **Windows:** AVB / Milan needs [Npcap](https://npcap.com/) installed. macOS has what it needs.
- **Turn on SNMP and LLDP on the switches**, read-only, v2c. Without switches the devices are
  shown on one "Network" cloud, with flows and clock, but no ports.
- **Redundant networks:** pass the secondary network's switches too. A device seen on two switches
  gets a dotted second line to its secondary port.
- **Unmanaged switches** between managed ones: the devices behind one show on the managed port
  it's plugged into, all on the same port.
- **Device makers:** shown from the MAC address. With Wireshark or nmap installed the mapper uses
  their full list; otherwise it knows only a few audio makers.
- **Nothing found?** mDNS and AVB stay inside one subnet and VLAN, so the laptop must be on the
  audio network itself. Every network card is scanned, so a second card on the secondary Dante
  network works too.

---

## How it works

| File | |
|---|---|
| `dante_mapper/mdns.py` | Finds Dante devices, and every other service, with mDNS / DNS-SD |
| `dante_mapper/arc.py` | Reads names, channel counts and subscriptions over Dante's control protocol; identify |
| `dante_mapper/avb.py` | AVB / Milan: discovery, descriptors, Milan info, stream bindings, identify |
| `dante_mapper/hosts.py` | Every other device: subnet sweep, Dante heartbeats, MAC makers, reverse DNS |
| `dante_mapper/netif.py` | This computer's network cards |
| `dante_mapper/ptp.py` | Listens to PTP for the clock leader and followers |
| `dante_mapper/snmp.py` | A small SNMP v2c client, and the switch tables it reads |
| `dante_mapper/unica.py` | Powersoft Unica discovery, standby state, and blink |
| `dante_mapper/topology.py` | Runs the scans and merges them into one map |
| `dante_mapper/web/index.html` | The map page |
| `dante_mapper/demo.py` | The made-up network for `--demo` |

Dante's control protocol isn't published. The packet layouts come from the public-domain
[network-audio-controller](https://github.com/chris-ritsen/network-audio-controller) project.
AVB / Milan follow IEEE 1722.1 and the Avnu Milan specification. Powersoft's blink command is from
the notes in the MIT-licensed
[Bitfocus Companion Powersoft module](https://github.com/bitfocus/companion-module-powersoft-amplifiers).
Apart from flashing, the mapper only **reads**: it never changes a subscription, a stream, a
device setting or an amplifier.

Tests (no hardware needed; they use fake Dante, AVB and SNMP devices on localhost). The AVB tests
send raw frames on the loopback interface, so they run only on Linux as root:

```
cd Network-Mapper
python3 -m unittest discover tests
```

### Building the apps

GitHub Actions builds them (`.github/workflows/build.yml`) on Windows, an Apple Silicon Mac and an
Intel Mac, runs the tests there, tries each app (the demo map, Quit, and a real scan), and uploads
the results. To publish them as a release, push a tag like `v1.0.1`, or on the **Actions** page
choose **Build apps → Run workflow** and type the version. To build one yourself on the
machine you're on:

```
python3 -m pip install pyinstaller pillow
pyinstaller --noconfirm packaging/network_mapper.spec
```
