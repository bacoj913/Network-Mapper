# Dante Network Map

A topology map of a Dante network, in the style of Milan Manager's network view. It shows the
switches, which port each device is plugged into and at what speed, the clock leader, the audio
flows between devices, and Powersoft Unica amplifiers with their on/standby state.

It runs on a laptop on the Dante network and shows the map in your browser. Python 3.8 or newer;
nothing to install.

```
cd dante-network-map
python3 -m dante_mapper --demo                  # try it with a made-up network
sudo python3 -m dante_mapper --switch 192.168.10.2 --switch 192.168.10.3
```

The map opens at <http://localhost:8470/>.

![The map of the demo network, with the console selected](docs/screenshot.png)

---

## What it shows

| On the map | Comes from |
|---|---|
| **Switches**, with their ports | SNMP: `sysName`, `ifName`, `ifHighSpeed`, `ifOperStatus`, `ifInErrors` |
| **Switch-to-switch links** (thick blue) | LLDP neighbours. Without LLDP, the port where each switch has learned the other's MAC |
| **Devices under their port**, line coloured by speed | The switch's MAC table (Q-BRIDGE / BRIDGE MIB), matched against each device's MAC |
| **Dante devices**: name, model, IP, channel counts, sample rate | mDNS (`_netaudio-arc`, `-cmc`, `-chan`), then Dante's control protocol on UDP 4440 |
| **Audio flows** (arrows; unicast blue, multicast purple, failed red dashed) | Each device's receive channel subscriptions, grouped transmitter → receiver |
| **★ Clock leader**, ◷ followers | PTP v1 Sync and Delay_Req on 224.0.1.129 (and PTP v2 Announce, for AES67 and DDM) |
| **Powersoft amplifiers** (orange edge), with a dot for on / standby | Unica discovery on UDP 8004 and Powersoft's third-party HTTPS API on 4843 |

Click a device to highlight its flows and see every subscription. Click a switch for its ports.
**Devices** shows everything as a table.

### Health

The side panel lists what's worth a look:

- Subscriptions that failed, with Dante's reason (unresolved, no more flows, bandwidth, clock
  domain, latency, …)
- A device on a 100 Mb/s port, or a switch link slower than 1 Gb/s
- Ports with input errors (usually a cable)
- More than one clock leader in the same PTP domain
- Devices at a different sample rate from the rest
- A transmitter sending more than 4 unicast flows (a multicast flow would carry them as one)
- Devices that don't answer Dante control, and Unica amplifiers with no matching Dante device

---

## Options

| Option | |
|---|---|
| `--switch IP` | A managed switch to read over SNMP v2c, community `public`. Repeat for each switch |
| `--switch IP@community` | The same, with another community |
| `--interface IP` | The address of the network card on the Dante network, if the laptop has several |
| `--duration 4` | Seconds to listen for devices and clocks |
| `--json map.json` | Scan once, save the map, and stop |
| `--load map.json` | Show a saved map |
| `--demo` | Show a made-up network |
| `--unica-user`, `--unica-password` | Unica login, `powersoft` / `powersoft` by default |
| `--no-unica-state` | Don't ask the amplifiers whether they're in standby |
| `--port 8470` | Web page port |
| `--host 0.0.0.0` | Let other computers open the map (it has no password) |

**Rescan** in the page scans again. **Save** downloads the map as JSON; **Open…** shows one.

---

## Getting the most out of it

- **Run it as root / administrator.** The clock leader is found by listening to PTP on ports 319
  and 320, which need it. Without, everything else still works and the panel says so.
- **Turn on SNMP and LLDP on the switches**, read-only, v2c. Without switches the devices are
  shown on one "Network" cloud, with flows and clock, but no ports.
- **Redundant networks:** pass the secondary network's switches too. A device seen on two switches
  gets a dotted second line to its secondary port.
- **Unmanaged switches** between managed ones: the devices behind one show on the managed port
  it's plugged into, all on the same port.
- **Nothing found?** Check `--interface`. mDNS stays inside one subnet and VLAN, so the laptop must
  be on the Dante network itself.

---

## How it works

| File | |
|---|---|
| `dante_mapper/mdns.py` | Finds Dante devices with mDNS / DNS-SD |
| `dante_mapper/arc.py` | Reads names, channel counts and subscriptions over Dante's control protocol |
| `dante_mapper/ptp.py` | Listens to PTP for the clock leader and followers |
| `dante_mapper/snmp.py` | A small SNMP v2c client, and the switch tables it reads |
| `dante_mapper/unica.py` | Powersoft Unica discovery and standby state |
| `dante_mapper/topology.py` | Runs the scans and merges them into one map |
| `dante_mapper/web/index.html` | The map page |
| `dante_mapper/demo.py` | The made-up network for `--demo` |

Dante's control protocol isn't published. The packet layouts come from the public-domain
[network-audio-controller](https://github.com/chris-ritsen/network-audio-controller) project.
The mapper only **reads**: it never changes a subscription, a device setting or an amplifier.

Tests (no hardware needed; they use fake devices and a fake SNMP agent on localhost):

```
cd dante-network-map
python3 -m unittest discover tests
```
