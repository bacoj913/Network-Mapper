# Working on Network Mapper

This page is for people working on the code. For using the app, see the
[README](../README.md). The Dante ↔ Milan bridge has its own plan in [bridge.md](bridge.md).

Network Mapper is a Python 3.10+ app with a PySide6 (Qt for Python) window. Everything apart
from the window is plain Python with no third-party packages, so a scan can run without Qt
(`--json`).

## Running from source

```
python3 -m pip install -r requirements.txt     # PySide6-Essentials, pinned
python3 -m dante_mapper --demo                 # the app on a made-up network, no hardware
python3 -m dante_mapper                        # the app, scanning
python3 -m dante_mapper --json map.json        # one scan, saved as JSON, no window
```

All the command-line options are in the README's
[Command line](../README.md#command-line) section. VS Code users have ready-made run
configurations and tasks in `.vscode/` (see the README's
[In VS Code](../README.md#in-vs-code)).

To hear the PTP clock leader (ports 319 and 320) and AVB / Milan devices (raw Ethernet), the
scanner needs extra rights: root on Linux, administrator plus Npcap on Windows, or the one-time
Milan / AVB access setup on a Mac (see [Root, and the Mac helper](#root-and-the-mac-helper)).

## Project layout

### `dante_mapper/`: the scanner and everything that isn't the window

| Module | What it does |
|---|---|
| `__main__.py` | `python -m dante_mapper`: hands over to `cli.py` |
| `app.py` | The packaged app's entry point (Network Mapper.app / NetworkMapper.exe) |
| `cli.py` | The command line, the scanner's state (`State`), and the root helper's HTTP API |
| `engine.py` | The scanner behind the window: `LocalEngine` (in this process) or `HelperEngine` (a root helper); the Mac's one-time BPF setup; `ping` |
| `topology.py` | Runs every discovery (`scan`) and merges the results into one model (`build`); the checks that become issues |
| `mdns.py` | A small mDNS / DNS-SD browser, enough to find Dante devices (and every other service) |
| `arc.py` | Dante's control protocol (ARC, UDP 4440): names, channel counts, subscriptions; identify |
| `avb.py` | AVB / Milan (IEEE 1722.1 / ATDECC) over raw Ethernet: ADP, AECP descriptors, Milan info, stream bindings, counters, identify |
| `ptp.py` | Listens to PTP for the Dante clock leader and followers |
| `hosts.py` | Every other device: subnet sweep, Dante heartbeats, MAC makers (OUI list), reverse DNS |
| `names.py` | Names for non-audio devices: mDNS, SSDP / UPnP, NetBIOS, DNS |
| `roles.py` | What a non-audio device is: router, access point, switch, printer, … |
| `catalogue.py` | What an audio device is (console, stagebox, amplifier, …), from its maker and model |
| `netif.py` | This computer's network cards (Linux, macOS, Windows) |
| `snmp.py` | A minimal SNMP v2c client, and the switch tables the mapper reads (IF-MIB, BRIDGE, Q-BRIDGE, LLDP) |
| `switchconfig.py` | A switch's configuration and health over SNMP: VLANs, trunks, LAGs, PoE, sensors, statistics, Netgear IGMP |
| `cable.py` | Cable lengths and faults from a switch's cable tester (Netgear FASTPATH) |
| `unica.py` | Powersoft Unica discovery, standby state and blink |
| `logins.py` | Device logins (Settings → Device Logins): Powersoft users and passwords, switches' SNMP communities |
| `routes.py` | Changing routing: plan, send and apply a Dante subscription or an AVB / Milan connection |
| `monitor.py` | Watching between scans: Dante heartbeats, PTP, AVB ADP and ACMP, switch traffic, as events |
| `eventlog.py` | The Log: what changed from one scan to the next, as entries |
| `pinger.py` | The Ping Times overlay: one small ping per device every few seconds |
| `wan.py` | The Internet node: public address and provider (ipinfo.io), pings to 1.1.1.1 and 8.8.8.8 |
| `nettools.py` | Network Tools: traceroute, name lookup, the path between two devices through the switches |
| `offline.py` | Offline mode: virtual devices, and comparing a design with the network |
| `exports.py` | File → Export: the network as tables (xlsx or CSV) |
| `report.py` | File → Export → Network Report (PDF), written as HTML and printed to PDF by Qt |
| `layout.py` | Where everything goes on the map: pure geometry, no drawing, with a checker for drawing problems |
| `demo.py` | The made-up networks: the demo, and big ones for tests |
| `data/` | `oui.txt.gz`, the IEEE's list of makers' MAC prefixes |

### `dante_mapper/gui/`: the window (Qt)

| Module | What it does |
|---|---|
| `window.py` | The main window: menus and actions (`_actions`), toolbar, pages, polling the engine, `run()` |
| `mapview.py` | The Network page: draws the layout from `layout.py` and handles the mouse |
| `routing.py` | The Flows page: the routing grid |
| `connections.py` | The Connections page: talkers, listeners and the lines between them |
| `clockpage.py` | The Clock page |
| `switches.py` | The Switches page: Ports, Statistics, VLANs, Health, and the front panel |
| `logpage.py` | The Log page |
| `sidebar.py` | The sidebar: Errors, Groups, Devices, Switches |
| `errorswindow.py` | The Errors window |
| `toolswindow.py` | Network Tools' results window |
| `settingsdialog.py` | Settings, a page each (`PAGES`), and the defaults (`PREFS`) |
| `offlinedialogs.py` | Offline mode's dialogs: adding a virtual device, comparing with the network |
| `bridgewindow.py` | The Dante ↔ Milan bridge's window (Beta) |
| `widgets.py` | Small shared pieces: the bar over a page, the segmented control, empty states |
| `icons.py` | The toolbar's icons, drawn in code |
| `theme.py` | Colours: dark and light themes, vibrant and colour-blind sets |
| `selftest.py` | The GUI self-test (`--selftest`) |

### `dante_mapper/bridge/`: the Dante ↔ Milan bridge (beta, groundwork)

| Module | What it does |
|---|---|
| `config.py` | What the bridge is set to do: name, sample rate, channels each way, AES67 addresses |
| `aes67.py` | The Dante side's packets: SDP, SAP announcements, RTP with L24 audio |
| `milan.py` | The Milan side's: the entity model, ADP advertisement, AAF audio, VLAN-tagged frames |
| `readiness.py` | What the bridge needs before it can run, checked against the scan |

See [bridge.md](bridge.md) for the plan.

### Everything else

| Path | What it is |
|---|---|
| `tests/` | The unit tests, fake devices (`fake_avb.py`) and big made-up networks (`big_network.py`) |
| `packaging/` | `network_mapper.spec` (the PyInstaller recipe), `launch.py`, `icon.png` |
| `.github/workflows/build.yml` | Builds, tests and (optionally) releases the apps |
| `.vscode/` | Run configurations and tasks |
| `setup.cfg` | Code style settings |
| `docs/` | This page, the bridge plan, the screenshot |

## How a scan flows

```
 window.py ──options──▶ engine (LocalEngine or HelperEngine)
                            │
                            ▼
                     cli.State.scan()
                            │
              topology.scan(...)  ──▶ raw results (plain dicts)
                            │
              topology.build(raw) ──▶ the model (plain JSON)
                            │
                            ▼
      window.poll() every 0.7 s: engine.status() → set_model(), events, traffic
```

1. **The window asks for a scan.** `window.py` passes its options (see `engine.DEFAULTS`: the
   interface, switches, duration, logins, …) to the engine's `scan(options)`.
2. **`cli.State.scan()`** turns the options into arguments (`engine.args_from`) and calls
   `topology.scan()`, or loads the demo (`demo.raw()`) or a saved map.
3. **`topology.scan()`** runs every discovery at once in a thread pool: mDNS, PTP, Dante
   heartbeats, Unica, AVB, the subnet sweep, SSDP. Then it reads the switches (the ones named,
   plus any found by asking every address and following LLDP), Dante devices over ARC, AVB
   entities, amplifiers and names. It returns the **raw** results: plain dicts, nothing merged.
4. **`topology.build(raw)`** merges the raw results into one **model**: it matches devices by
   MAC and IP, places them on switch ports, works out the links, flows and clock, classifies
   devices (`catalogue`, `roles`), and runs every check into `issues`. `demo.py` goes through
   the same `build()`, so the demo also tests the merge.
5. **The window polls.** Every 0.7 s `window.poll()` calls `engine.status()`. When the model is
   new (its `generation` changed), the window logs the differences (`eventlog`) and calls
   `set_model()`, which redraws every page. It also takes the monitor's live events, the
   switch traffic, ping times and the internet state.

### The engine / helper split

`engine.py` has two engines with the same methods (`scan(options)`, `status()`,
`identify(device_id)`, `route(request)`, `close()`):

- **`LocalEngine`** runs `cli.State` in the app's own process. Used on Windows, Linux, a Mac
  where the BPF setup is done, the demo and saved maps.
- **`HelperEngine`** talks to a scanner running as root, over HTTP on 127.0.0.1.

#### Root, and the Mac helper

On macOS, raw Ethernet goes through `/dev/bpf*`, which only root may open. The one-time setup
(`engine.setup_mac_bpf`) does what Wireshark's ChmodBPF does: it adds the user to the
`access_bpf` group and installs a start-up job
(`/Library/LaunchDaemons/com.networkmapper.chmodbpf.plist`, running
`/Library/Application Support/Network Mapper/ChmodBPF`). From the next login,
`engine.bpf_ready()` is true and `LocalEngine` scans everything.

For the session the setup happens in, `engine.start_mac_helper()` starts the scanner as root:
`--helper --port N --idle-quit 20`, with a random key in `NM_TOKEN`. Its output goes to
`~/Library/Logs/Network Mapper.log`. `_start_engine()` in `window.py` picks which engine to
use.

#### The helper's HTTP API (`cli.make_handler`)

Every request must carry the key in an `X-Token` header (otherwise 403). POST bodies must be
JSON (`Content-Type: application/json`), so a web page can't make a browser send one.

| Request | What it does |
|---|---|
| `GET /api/topology?since=N` | The state: `scanning`, `model`, `log`, the monitor's `events` after sequence `N`, and `rates` (switch traffic) |
| `POST /api/rescan` | Start a scan; `{"options": {...}}` sets the scan options first |
| `POST /api/route` | Change one route: `{"rx", "rx_channel", "tx", "tx_channel", "on"}` |
| `POST /api/identify` | Flash a device: `{"device": id}` |
| `POST /api/quit` | Stop the helper |

The helper also stops by itself once the app hasn't asked for anything for `--idle-quit`
seconds. The build workflow tries this API on macOS (see `.github/workflows/build.yml`).

### Live events: the monitor

After each scan, `cli.State._watch()` starts `monitor.Monitor`, which keeps listening:

- **Dante heartbeats** (224.0.0.233:8708): a device whose heartbeats stop is offline within
  seconds; when they start again it's back; one not seen before is new.
- **PTP** (224.0.1.129): a new clock leader, or none.
- **AVB / Milan ADP**: entities available, restarting (their counter starts again) or
  departing.
- **AVB / Milan ACMP**: stream connections and disconnections made by any controller.
- **Switch traffic**: each switch's byte counters every few seconds, for the Traffic overlay.

`monitor.Tracker` holds the logic with no sockets, so it's tested on its own. Events are Log
entries (`eventlog.entry`) with a `seq`, so the window takes each one once, and a `state`
(`"offline"` / `"online"`) for those that change a device's state.

### Live discovery: `cli.State.discover`

Like Dante Controller, devices that join between scans appear on the map without a rescan.
Every 5 s (`DISCOVER_SECONDS`), `State.discover()`:

- reads any Dante device heard by its heartbeat (and trusted, after a few heartbeats) that
  isn't on the map, over ARC;
- adds any new address in this computer's ARP table, named by reverse DNS;
- adds them to the last scan's **raw** results and runs `topology.build()` again, then
  re-applies any routing changes made since the scan (`State.routed`).

Each address is tried once per scan (`State.tried`). The Log says "Joined the network: …".

## The model

`topology.build()` returns plain JSON, which is also what **File → Save Map** writes and
`--json` prints:

| Key | What it holds |
|---|---|
| `generated` | When the scan finished (seconds since 1970) |
| `interface` | The network card addresses scanned |
| `devices` | Every device (see below) |
| `switches` | Managed switches read over SNMP, with their `ports`, VLANs, health, and `gptp_grandmaster` |
| `links` | Switch-to-switch links (from LLDP, or from where each switch sees the other) |
| `flows` | Audio subscriptions, grouped transmitter → receiver, each with its `channels` and `severity`; `transport` is Dante or `avb` |
| `clock` | `leaders` (PTP), `error`, and `gptp` (AVB grandmasters) |
| `issues` | Every problem: `severity` (`error`, `warning`, `info`), `text`, and the `device` / `switch` it's about; worst first |

A device has (see `topology._blank`): `id`, `name`, `kind` (`dante`, `amplifier`, `avb`,
`other`, `network`, …), `role`, `host`, `ips`, `macs`, `manufacturer`, `model`,
`sample_rate`, `latency_ms`, `tx_count` / `rx_count`, `tx_channels` / `rx_channels`,
`attachments` (its switch ports, with VLANs and network), `clock`, `unica`, `avb`, `errors`,
`protocols`, `services`, `dante`, and `identify` (the ways it can be flashed).

A saved map is a model too. `offline.py` edits it as a design, and `routes.apply()` changes its
routing the same way it changes the live map's.

## Tests

```
python3 -m unittest discover -s tests
```

- No hardware needed: the tests use fake Dante, AVB and SNMP devices on localhost.
- They lay out made-up networks of up to 600 devices on 40 switches, checking that nothing
  overlaps and no line crosses a node or a label.
- The app window is tested off screen where PySide6 is installed (set
  `QT_QPA_PLATFORM=offscreen` on a machine without a screen).
- The AVB tests send raw frames on the loopback interface, so they run only on Linux as root
  (`tests/fake_avb.py` is a fake Milan entity); they skip elsewhere.
- `tests/test_style.py` runs the style checks (below) when they're installed.

| File | What it tests |
|---|---|
| `test_mapper.py` | Merging scans into the model, the checks, exports, routing, offline mode, … |
| `test_discovery.py` | AVB / Milan, finding every device, identify |
| `test_layout.py` | The map's layout, and the app window |
| `test_monitor.py` | Watching between scans: what's heard, turned into Log events |
| `test_nettools.py` | Network Tools and the Internet node's watch |
| `test_bridge.py` | The bridge's settings, packets and checklist |
| `test_style.py` | pycodestyle and pyflakes |

### The GUI self-test

```
QT_QPA_PLATFORM=offscreen python -m dante_mapper --demo --selftest /tmp/shots/st.png
```

It opens the real window, drives it, and saves pictures next to the PNG you name
(`st.png`, `st-switch.png`, `st-large.png`, `st-light.png`, …) plus a report,
`st-report.txt`. It exits 1 if anything is wrong. It checks, among other things:

- the demo network is drawn with no layout problems, and text really renders;
- find, zoom around a point, panning, and the search filtering Devices;
- rename and undo; workspaces; the sidebar and groups; the menus;
- the routing grid, clicking a crosspoint, Connections, Save / Load Routing;
- the Log, live events, Errors and the Errors window, Clear Log clearing count-only errors;
- Settings, Beta, offline mode, the bridge window, exports and the Network Report;
- Map Overlays, card width, Network Tools, the Internet node, Audio Devices Only;
- the Switches page's sections, its front panel and Show Switch Port;
- a 270-device, 20-switch network (and a 48-port switch) laid out and drawn correctly;
- the light theme.

The build workflow runs it on every platform and uploads the pictures.

## Code style

- Lines up to **100 columns**.
- `pycodestyle` and `pyflakes` must be clean. The settings are in `setup.cfg`;
  `tests/test_style.py` runs both (`pip install pycodestyle pyflakes`).
- Docstrings and comments in plain English: say what something does and why, the way the
  module docstrings do.
- Keep everything outside `gui/` free of Qt, so `--json` scans work without it.

## Branches

- **`main`**: the app, with the compact map style (each switch a node with its devices listed
  under it).
- **`original-map-style`**: the classic faceplate style (each switch a front panel with device
  cards under it, in `classic.py` and `gui/classicview.py`). It's kept in sync by **merging
  `main` into it**, so make changes on `main` first. Things that need router nodes, like the
  Internet node, aren't offered there.

## Building the apps

- `packaging/network_mapper.spec` is the PyInstaller recipe. It builds
  `dist/Network Mapper.app` on macOS (for the Mac it's built on: Apple Silicon or Intel) and
  `dist/NetworkMapper.exe` (one file) on Windows. It bundles `data/oui.txt.gz`.
- To build by hand:

  ```
  python3 -m pip install pyinstaller==6.22.3 pillow -r requirements.txt
  pyinstaller --noconfirm packaging/network_mapper.spec
  ```

- `.github/workflows/build.yml` runs only when started by hand (**Actions → Build apps → Run
  workflow**). On Windows, an Apple Silicon Mac and an Intel Mac it installs the requirements,
  runs the tests and the GUI self-test from the source code, builds, checks the built app
  opens (`--demo --quit-after 8`), does a real scan (as root on macOS), tries the root
  helper's API on macOS, and uploads the apps and screenshots. The built apps leave out
  `tests/` and `gui/selftest.py` (`excludes` in `packaging/network_mapper.spec`); `--selftest`
  works only from the source code. Type a version (e.g.
  `v1.0.1`) to publish a release; leave it empty to only build.
- The version is `__version__` in `dante_mapper/__init__.py`.
