# Developing Network Mapper

This page is intended for developers working on the code. For information about using the
application, see the [README](../README.md). The Dante ↔ Milan bridge has its own plan in
[bridge.md](bridge.md).

Network Mapper is a Python 3.10+ application with a PySide6 (Qt for Python) window. Everything
apart from the window is plain Python with no third-party packages, so a scan can run without
Qt (`--json`).

## Running from source

```
python3 -m pip install -r requirements.txt     # PySide6-Essentials (pinned), cryptography
python3 -m dante_mapper --demo                 # the app on a made-up network, no hardware
python3 -m dante_mapper                        # the app, scanning
python3 -m dante_mapper --json map.json        # one scan, saved as JSON, no window
```

All command-line options are listed in the [Command line](../README.md#command-line) section
of the README. For VS Code users, ready-made run configurations and tasks are provided in
`.vscode/` (see [In VS Code](../README.md#in-vs-code) in the README).

To receive the PTP clock leader (ports 319 and 320) and AVB / Milan devices (raw Ethernet), the
scanner requires additional privileges: root on Linux, administrator plus Npcap on Windows, or
the one-time Milan / AVB access setup on a Mac (see
[Root, and the Mac helper](#root-and-the-mac-helper)).

## Project layout

### `dante_mapper/`: the scanner and all components other than the window

| Module | Purpose |
|---|---|
| `__main__.py` | `python -m dante_mapper`: passes control to `cli.py` |
| `app.py` | The packaged application's entry point (Network Mapper.app / NetworkMapper.exe) |
| `cli.py` | The command line, the scanner's state (`State`), and the root helper's HTTP API |
| `engine.py` | The scanner behind the window: `LocalEngine` (in this process) or `HelperEngine` (a root helper); the one-time BPF setup on the Mac; `ping` |
| `topology.py` | Runs every discovery (`scan`) and merges the results into one model (`build`); the checks that produce issues |
| `mdns.py` | A small mDNS / DNS-SD browser, sufficient to find Dante devices (and every other service) |
| `arc.py` | Dante's control protocol (ARC, UDP 4440): names, channel counts, subscriptions; identify |
| `dantestatus.py` | Dante devices' own status reports on 224.0.0.231:8702 (clock, interfaces, sample rate, encoding, AES67, Dante Domain Manager lock), and the requests that ask for them |
| `dantesettings.py` | A Dante device's settings: name, channel names, sample rate, encoding, latency, AES67, preferred leader, IP addresses, redundancy, reboot (ARC on UDP 4440, settings on UDP 8700) |
| `avb.py` | AVB / Milan (IEEE 1722.1 / ATDECC) over raw Ethernet: ADP, AECP descriptors, Milan info, stream bindings, counters, identify |
| `ptp.py` | Listens to PTP for the Dante clock leader and followers |
| `hosts.py` | All other devices: subnet sweep, Dante heartbeats, MAC manufacturers (OUI list), reverse DNS |
| `names.py` | Names for non-audio devices: mDNS, SSDP / UPnP, NetBIOS, DNS |
| `roles.py` | The type of a non-audio device: router, access point, switch, printer, … |
| `catalog.py` | The type of an audio device (console, stagebox, amplifier, …), determined from its manufacturer and model |
| `netif.py` | This computer's network cards (Linux, macOS, Windows) |
| `snmp.py` | A minimal SNMP client (v2c, and v3 through `usm.py`), and the switch tables the mapper reads (IF-MIB, BRIDGE, Q-BRIDGE, LLDP) |
| `usm.py` | SNMPv3 security (RFC 3414, 3826, 7860): engine discovery, localized keys, HMAC authentication, DES and AES-128 privacy |
| `switchconfig.py` | A switch's configuration and health over SNMP: VLANs, trunks, LAGs, PoE, sensors, statistics, Netgear IGMP |
| `cable.py` | Cable lengths and faults from a switch's cable tester (Netgear FASTPATH) |
| `unica.py` | Powersoft Unica discovery, standby state and blink |
| `comms.py` | Intercom systems: which devices they are, reading them after a scan and between scans, their issues and Log entries |
| `ccm.py` | Clear-Com stations configured with CCM (FreeSpeak II base, HelixNet, LQ, Arcadia): beltpacks, transceivers, roles, channels, ports (HTTP, JSON) |
| `rrcs.py` | Riedel Artist through its RRCS gateway (XML-RPC, TCP 8193): ports and conferences |
| `aes70.py` | AES70 (OCA) over OCP.1: an OMNEO or other AES70 device's description |
| `greengo.py` | Green-GO over OSC, through its OSC remote script: channels and levels |
| `logins.py` | Device logins (**Settings → Device Logins**): Powersoft users and passwords, switches' SNMP communities and SNMPv3 users |
| `company.py` | Company profiles: naming, switch logins, device logins and PA View settings, filled in under the user's own (see [company-profiles.md](company-profiles.md)) |
| `profilelock.py` | Locking a profile with a vendor key (AES-256-GCM, PBKDF2-SHA256) |
| `profilemanager.py` | `python -m dante_mapper.profilemanager`: the Company Profile Manager on its own (the window is `gui/profilemanager.py`) |
| `routes.py` | Routing changes: plan, send and apply a Dante subscription or an AVB / Milan connection |
| `monitor.py` | Monitoring between scans: Dante heartbeats, PTP, AVB ADP and ACMP, switch traffic, reported as events |
| `eventlog.py` | The Log: the changes from one scan to the next, as entries |
| `pinger.py` | The Ping Times overlay: one small ping per device every few seconds |
| `wan.py` | The Internet node: public address and provider (ipinfo.io), pings to 1.1.1.1 and 8.8.8.8 |
| `nettools.py` | Network Tools: traceroute, name lookup, the path between two devices through the switches |
| `offline.py` | Offline mode: virtual devices, and comparison of a design with the network |
| `exports.py` | **File → Export**: the network as tables (xlsx or CSV) |
| `report.py` | **File → Export → Network Report (PDF)**, written as HTML and printed to PDF by Qt |
| `layout.py` | The placement of every element on the map: pure geometry, no drawing, with a checker for drawing problems |
| `demo.py` | The made-up networks: the demo, and large networks for tests |
| `data/` | `oui.txt.gz`, the IEEE's list of manufacturers' MAC prefixes |

### `dante_mapper/gui/`: the window (Qt)

| Module | Purpose |
|---|---|
| `window.py` | The main window's core: starting up, engine polling, showing a map (`set_model`; the pages other than the map are rebuilt when shown), selection, `run()`. Its other parts are mixin classes, one file each: |
| `win_build.py` | Its widgets, actions (`_actions`), menus and toolbar |
| `win_avb.py`, `win_cards.py` | Milan / AVB access on a Mac; the network card chooser and connection status |
| `win_tools.py` | Network Tools and flashing a device |
| `win_offline.py` | Working offline, saving and loading the routing, opening and saving maps |
| `win_eventlog.py`, `win_labels.py` | The event log; device labels and quick-select groups |
| `win_menus.py`, `win_find.py`, `win_details.py` | Right-click menus; Find; the Details panel's content |
| `win_internet.py`, `win_settings.py`, `win_workspaces.py` | The ISP node; Settings and changing devices; workspaces |
| `winbase.py` | The shared constants and helpers (also provided by `window.py`) |
| `tags.py` | The map's tags (D, M, AVB, CTL, a VLAN), for rows and router cards |
| `tablefit.py` | Table columns fitted to the window, with tooltips for cut-off text |
| `mapview.py` | The Network page: draws the layout from `layout.py` and handles mouse input |
| `routing.py` | The Flows page: the routing grid |
| `connections.py` | The Connections page: talkers, listeners and the lines between them |
| `clockpage.py` | The Clock page |
| `switches.py` | The Config page: a switch's Ports, Statistics, VLANs, Health, Running Config and front panel; an intercom or Dante device's sections (`device_sections`) |
| `logpage.py` | The Log page |
| `sidebar.py` | The sidebar: Errors, Groups, Devices, Switches |
| `errorswindow.py` | The Errors window |
| `toolswindow.py` | The Network Tools results window |
| `settingsdialog.py` | Settings, one page each (`PAGES`), and the defaults (`PREFS`) |
| `devicesettings.py` | Device Settings…: a Dante device's Device, Channels and Network tabs (dantesettings.py), each change allowed by the main window |
| `profilemanager.py` | The Company Profile Manager window: General, PA View (the color code, as in Settings, and Amp Names with a name test), Switches, Device Logins and Beta pages; Save, Save Locked |
| `offlinedialogs.py` | Offline mode's dialogs: adding a virtual device, comparing with the network |
| `bridgewindow.py` | The Dante ↔ Milan bridge window (Beta) |
| `widgets.py` | Small shared components: the bar above a page, the segmented control, empty states |
| `icons.py` | The toolbar icons, drawn in code |
| `theme.py` | Colors: dark and light themes, vibrant and color-blind sets |
| `selftest.py` | The GUI self-test (`--selftest`) |

### `dante_mapper/bridge/`: the Dante ↔ Milan bridge (beta, groundwork)

| Module | Purpose |
|---|---|
| `config.py` | The bridge's configuration: name, sample rate, channels in each direction, AES67 addresses |
| `aes67.py` | The Dante side's packets: SDP, SAP announcements, RTP with L24 audio |
| `milan.py` | The Milan side's packets: the entity model, ADP advertisement, AAF audio, VLAN-tagged frames |
| `readiness.py` | The prerequisites for running the bridge, checked against the scan |

See [bridge.md](bridge.md) for the plan.

### Other files

| Path | Contents |
|---|---|
| `tests/` | The unit tests, fake devices (`fake_avb.py`) and large made-up networks (`big_network.py`) |
| `packaging/` | `network_mapper.spec` (the PyInstaller recipe), `build.py` (the local build), `launch.py`, `icon.png` |
| `.github/workflows/build.yml` | Builds, tests and (optionally) releases the applications |
| `.vscode/` | Run configurations and tasks |
| `setup.cfg` | Code style settings |
| `docs/` | This page, the bridge plan, the screenshot |

## Scan sequence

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

1. **The window requests a scan.** `window.py` passes its options (see `engine.DEFAULTS`: the
   interface, switches, duration, logins, …) to the engine's `scan(options)`.
2. **`cli.State.scan()`** converts the options into arguments (`engine.args_from`) and calls
   `topology.scan()`, or loads the demo (`demo.raw()`) or a saved map.
3. **`topology.scan()`** runs every discovery concurrently in a thread pool: mDNS, PTP, Dante
   heartbeats, Unica, AVB, the subnet sweep, SSDP. It then reads the switches (those named,
   plus any found by querying every address and following LLDP), Dante devices over ARC, AVB
   entities, amplifiers and names. It returns the **raw** results: plain dicts, with nothing
   merged.
4. **`topology.build(raw)`** merges the raw results into one **model**: it matches devices by
   MAC and IP address, places them on switch ports, determines the links, flows and clock,
   classifies devices (`catalog`, `roles`), and runs every check into `issues`. `demo.py`
   passes through the same `build()`, so the demo also tests the merge.
5. **The window polls.** Every 0.7 s, `window.poll()` calls `engine.status()`. When the model is
   new (its `generation` has changed), the window logs the differences (`eventlog`) and calls
   `set_model()`, which redraws every page. It also retrieves the monitor's live events, the
   switch traffic, ping times and the internet state.

### The engine / helper split

`engine.py` has two engines with the same methods (`scan(options)`, `status()`,
`identify(device_id)`, `route(request)`, `close()`):

- **`LocalEngine`** runs `cli.State` in the application's own process. It is used on Windows,
  on Linux, on a Mac where the BPF setup is complete, for the demo, and for saved maps.
- **`HelperEngine`** communicates with a scanner running as root, over HTTP on 127.0.0.1.

#### Root, and the Mac helper

On macOS, raw Ethernet access goes through `/dev/bpf*`, which only root may open. The one-time
setup (`engine.setup_mac_bpf`) performs the same steps as Wireshark's ChmodBPF: it adds the user
to the `access_bpf` group and installs a start-up job
(`/Library/LaunchDaemons/com.networkmapper.chmodbpf.plist`, which runs
`/Library/Application Support/Network Mapper/ChmodBPF`). From the next login,
`engine.bpf_ready()` is true and `LocalEngine` performs all scanning.

For the session in which the setup takes place, `engine.start_mac_helper()` starts the scanner
as root: `--helper --port N --idle-quit 20`, with a random key in `NM_TOKEN`. Its output is
written to `~/Library/Logs/Network Mapper.log`. `_start_engine()` in `window.py` selects the
engine to use.

#### The helper's HTTP API (`cli.make_handler`)

Every request must carry the key in an `X-Token` header (otherwise the response is 403). POST
bodies must be JSON (`Content-Type: application/json`), so that a web page cannot cause a
browser to send one.

| Request | Purpose |
|---|---|
| `GET /api/topology?since=N` | The state: `scanning`, `model`, `log`, the monitor's `events` after sequence `N`, and `rates` (switch traffic) |
| `POST /api/rescan` | Starts a scan; `{"options": {...}}` sets the scan options first |
| `POST /api/route` | Changes one route: `{"rx", "rx_channel", "tx", "tx_channel", "on"}` |
| `POST /api/identify` | Flashes a device: `{"device": id}` |
| `POST /api/quit` | Stops the helper |

The helper also stops automatically when the application has made no request for
`--idle-quit` seconds. The build workflow tests this API on macOS (see
`.github/workflows/build.yml`).

### Live events: the monitor

After each scan, `cli.State._watch()` starts `monitor.Monitor`, which continues to listen:

- **Dante heartbeats** (224.0.0.233:8708): a device whose heartbeats stop is reported offline
  within seconds; when they resume, it is reported back online; a device not seen before is
  reported as new.
- **PTP** (224.0.1.129): a new clock leader, or no clock leader.
- **AVB / Milan ADP**: entities becoming available, restarting (their counter restarts) or
  departing.
- **AVB / Milan ACMP**: stream connections and disconnections made by any controller.
- **Switch traffic**: each switch's byte counters every few seconds, for the Traffic overlay.

`monitor.Tracker` contains the logic without any sockets, so it can be tested independently.
Events are Log entries (`eventlog.entry`) with a `seq`, so that the window processes each one
only once, and a `state` (`"offline"` / `"online"`) for events that change a device's state.

### Live discovery: `cli.State.discover`

As in Dante Controller, devices that join between scans appear on the map without a rescan.
Every 5 s (`DISCOVER_SECONDS`), `State.discover()`:

- reads over ARC any Dante device that has been detected by its heartbeat (and trusted, after
  several heartbeats) and is not on the map;
- adds any new address in this computer's ARP table, named by reverse DNS;
- adds them to the last scan's **raw** results and runs `topology.build()` again, then
  re-applies any routing changes made since the scan (`State.routed`).

Each address is tried once per scan (`State.tried`). The Log records "Joined the network: …".

## The model

`topology.build()` returns plain JSON, which is also what **File → Save Map** writes and
`--json` prints:

| Key | Contents |
|---|---|
| `generated` | When the scan finished (seconds since 1970) |
| `interface` | The network card addresses scanned |
| `devices` | Every device (see below) |
| `switches` | Managed switches read over SNMP, with their `ports`, VLANs, health, and `gptp_grandmaster` |
| `links` | Switch-to-switch links (from LLDP, or from where each switch sees the other) |
| `flows` | Audio subscriptions, grouped transmitter → receiver, each with its `channels` and `severity`; `transport` is Dante or `avb` |
| `clock` | `leaders` (PTP), `error`, and `gptp` (AVB grandmasters) |
| `issues` | Every problem: `severity` (`error`, `warning`, `info`), `text`, and the relevant `device` / `switch`; most severe first |

A device has the following fields (see `topology._blank`): `id`, `name`, `kind` (`dante`,
`amplifier`, `avb`, `other`, `network`, …), `role`, `host`, `ips`, `macs`, `manufacturer`,
`model`, `sample_rate`, `latency_ms`, `tx_count` / `rx_count`, `tx_channels` / `rx_channels`,
`attachments` (its switch ports, with VLANs and network), `clock`, `unica`, `avb`, `errors`,
`protocols`, `services`, `dante`, and `identify` (the methods by which it can be flashed).

A saved map is also a model. `offline.py` edits it as a design, and `routes.apply()` changes its
routing in the same way as it changes the live map's routing.

## Tests

```
python3 -m unittest discover -s tests
NM_QUICK=1 python3 -m unittest discover -s tests   # quick check (about 25 s): no window tests
```

- No hardware is required: the tests use fake Dante, AVB and SNMP devices on localhost.
- The tests lay out made-up networks of up to 600 devices on 40 switches, and verify that
  nothing overlaps and that no line crosses a node or a label.
- `tests/test_speed.py` times building, laying out and drawing a 2,000-device network, so that
  a slowdown fails a test.
- The application window is tested off screen where PySide6 is installed (set
  `QT_QPA_PLATFORM=offscreen` on a machine without a display).
- The AVB tests send raw frames on the loopback interface, so they run only on Linux as root
  (`tests/fake_avb.py` is a fake Milan entity); they are skipped on other platforms.
- `tests/test_style.py` runs the style checks (see below) when they are installed.

| File | Coverage |
|---|---|
| `test_mapper.py` | Merging scans into the model, the checks, exports, routing, offline mode, … |
| `test_discovery.py` | AVB / Milan, discovery of every device, identify |
| `test_layout.py` | The map layout, and the application window |
| `test_monitor.py` | Monitoring between scans: received traffic converted into Log events |
| `test_nettools.py` | Network Tools and the Internet node's monitoring |
| `test_bridge.py` | The bridge's settings, packets and checklist |
| `test_style.py` | pycodestyle and pyflakes |

### The GUI self-test

```
QT_QPA_PLATFORM=offscreen python -m dante_mapper --demo --selftest /tmp/shots/st.png
```

The self-test opens the real window, operates it, and saves images next to the specified PNG
(`st.png`, `st-switch.png`, `st-large.png`, `st-light.png`, …), together with a report,
`st-report.txt`. It exits with status 1 if any check fails. Among other things, it checks:

- that the demo network is drawn with no layout problems, and that text actually renders;
- find, zooming around a point, panning, and search filtering of Devices;
- rename and undo; workspaces; the sidebar and groups; the menus;
- the routing grid, clicking a crosspoint, Connections, Save / Load Routing;
- the Log, live events, Errors and the Errors window, and Clear Log clearing count-only errors;
- Settings, Beta, offline mode, the bridge window, exports and the Network Report;
- Map Overlays, card width, Network Tools, the Internet node, Audio Devices Only;
- the Config page's sections, its front panel and Show Switch Port;
- that a 270-device, 20-switch network (and a 48-port switch) is laid out and drawn correctly;
- the light theme.

The build workflow runs the self-test on every platform and uploads the images.

## Code style

- Lines are limited to **100 columns**.
- `pycodestyle` and `pyflakes` must report no issues. The settings are in `setup.cfg`;
  `tests/test_style.py` runs both (`pip install pycodestyle pyflakes`).
- Write docstrings and comments in plain English: describe what the code does and why, as the
  module docstrings do.
- Keep all code outside `gui/` free of Qt, so that `--json` scans work without it.

## Branches

- **`main`**: the application, with the compact map style (each switch is a node with its
  devices listed beneath it).
- **`original-map-style`**: the classic faceplate style (each switch is a front panel with
  device cards beneath it, in `classic.py` and `gui/classicview.py`). It is kept in sync by
  **merging `main` into it**, so make changes on `main` first. Features that require router
  nodes, such as the Internet node, are not available on this branch.

## Building the apps

- `packaging/network_mapper.spec` is the PyInstaller recipe. It builds
  `dist/Network Mapper.app` on macOS (for the architecture of the Mac it is built on: Apple
  Silicon or Intel) and `dist/NetworkMapper.exe` (a single file) on Windows. It bundles
  `data/oui.txt.gz`.
- `packaging/build.py` builds on your own computer, with the same steps as the workflow:
  `.venv`, requirements, tests, PyInstaller, a start check (`--demo --quit-after 6`), and the
  `.dmg` or `.exe` in `dist/`. VS Code runs it as the default build task.

  ```
  python3 packaging/build.py [--skip-tests] [--no-check]
  ```

- `.github/workflows/build.yml` runs only when started manually (**Actions → Build apps → Run
  workflow**). On Windows, an Apple Silicon Mac and an Intel Mac, it installs the requirements,
  runs the tests and the GUI self-test from the source code, builds the application, verifies
  that the built application opens (`--demo --quit-after 8`), performs a real scan (as root on
  macOS), tests the root helper's API on macOS, and uploads the applications and screenshots.
  The built applications exclude `tests/` and `gui/selftest.py` (`excludes` in
  `packaging/network_mapper.spec`); `--selftest` works only from the source code. Enter a
  version (for example, `v1.0.1`) to publish a release; leave it empty to build only.
- The version is defined by `__version__` in `dante_mapper/__init__.py`.
