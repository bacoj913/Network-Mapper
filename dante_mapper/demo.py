"""A simulated show network, for trying the application without hardware:

    python -m dante_mapper --demo              the show network (console, stage boxes,
                                               monitor world, a few deliberate problems)
    python -m dante_mapper --demo pa           a full PA system: L-Acoustics amplifiers in
                                               amp racks on either side of the stage
    python -m dante_mapper --demo FILE.json    a PA system described in a file (see
                                               pa_system), such as one using your company's
                                               names, kept with your naming profile

Each passes through the same build() as a real scan, so it also serves as a test of the merge.
"""

import functools
import time

from .arc import SUBSCRIPTION_STATUS
from .switchconfig import optic

SELF_MAC = "a4:83:e7:00:00:99"
SELF_MAC_2 = "a4:83:e7:00:01:99"  # this computer's second interface, on the secondary network


def _rx(names_and_sources, status=0x0009):
    """A Dante device's receive channels, as Dante control reads them: [(name, source)], where the
    source is "channel@device" (or None: not subscribed). A device name ending in "!" makes that
    subscription fail; the others receive `status` (0x0009 unicast, 0x000A multicast)."""
    channels = []
    for number, (name, source) in enumerate(names_and_sources, 1):
        if source:
            tx_channel, _, tx_device = source.partition("@")
            this_status = status
            if tx_device.endswith("!"):
                tx_device, this_status = tx_device[:-1], 0x0012  # receiver out of flows
            severity, label = SUBSCRIPTION_STATUS.get(this_status, ("warning", "?"))
            channels.append({"number": number, "name": name, "tx_channel": tx_channel,
                             "tx_device": tx_device, "self": False, "status": this_status,
                             "severity": severity, "status_text": label,
                             "transport": {0x0009: "unicast", 0x000A: "multicast"}.get(
                                 this_status)})
        else:
            channels.append({"number": number, "name": name, "tx_channel": None,
                             "tx_device": None, "self": False, "status": 0, "severity": "none",
                             "status_text": "Not subscribed", "transport": None})
    return channels


# The demo show runs at 96 kHz (TALKBACK, at 44.1 kHz, is the exception).
def _device(name, ip, mac, mf, model, tx, rx, rx_channels=(), rate=96000):
    """A Dante device as the scanner finds it: its mDNS services (arc, cmc, chan) and what Dante
    control reports. Its Dante id is its MAC with "fffe" in the middle, as on real devices."""
    dante_id = mac.replace(":", "")
    dante_id = dante_id[:6] + "fffe" + dante_id[6:]
    services = {
        "arc": {"port": 4440, "txt": {"mf": mf, "model": model, "arcp_vers": "2.7.41"}},
        "cmc": {"port": 8800, "txt": {"id": dante_id, "process": "0"}},
    }
    if tx:  # (a device with no transmit channels announces no channel, so no sample rate:
        # the scan reads that over Dante control, as the "arc" record below has it)
        services["chan"] = {"port": 4455, "txt": {"rate": str(rate), "latency_ns": "1000000"}}
    return {
        "host": name + ".local",
        "name": name,
        "ips": [ip],
        "services": services,
        "tx_channels": ["%02d" % (i + 1) for i in range(min(tx, 8))],
        "arc": {"arc_name": name, "tx_count": tx, "rx_count": rx,
                "rx_channels": list(rx_channels), "errors": [],
                "sample_rate": rate, "latency_ms": 1.0},
    }


VLAN_NAMES = {1: "default", 10: "DANTE", 20: "CONTROL", 99: "OFFICE"}

# SW-MON's ports: monitor world and delays, Dante (Audinate's MAC prefix, as on most Dante
# cards) and Milan / AVB (each manufacturer's own prefix).
SHOWCASE_PORTS = {
    1: "00:1d:c1:11:00:11",  # MON-DESK (Allen & Heath dLive)
    2: "00:1d:c1:21:00:21",  # RIO-SR (Yamaha Rio1608-D2)
    3: "00:1d:c1:22:00:22",  # REDNET-A16R (Focusrite)
    4: "00:1d:c1:35:00:35",  # DS10-DELAYS (d&b DS10)
    5: "00:1d:c1:40:00:40",  # ULXD-RX (Shure)
    6: "00:1d:c1:41:00:41",  # EW-DX-RX (Sennheiser)
    7: "00:1b:92:00:00:73",  # LA12X-SIDEFILL (L-Acoustics, Milan)
    8: "00:1b:92:00:00:74",  # LA7.16-FRONTFILL (L-Acoustics, Milan)
    9: "00:1b:92:00:00:75",  # P1-PROCESSOR (L-Acoustics, Milan)
    11: "3c:c0:c6:00:00:76",  # D80-DELAY (d&b audiotechnik, Milan)
    12: "00:1c:ab:00:00:77",  # GALAXY-816 (Meyer Sound, Milan)
    13: "00:01:f2:00:00:78",  # MOTU-8A (MOTU, AVB)
    14: "00:1d:c1:42:00:42",  # FS-II-BASE (Clear-Com FreeSpeak II, Comms View)
    15: "00:1d:c1:43:00:43",  # OMNEO-ODIN (RTS / Bosch, Comms View)
    16: "00:1d:c1:23:00:23",  # RMP-SL (Yamaha RMP-D8, read over RCP)
    17: "00:1d:c1:24:00:24",  # PRODIGY-MP (DirectOut, read on TCP 5003)
}


def preamp_reading(ip, model, name):
    """A Yamaha preamp as read over RCP (yamaharcp.read): gains, +48V and HPF per input, and
    meters as a show would have them."""
    from . import yamaharcp
    inputs = yamaharcp.input_count(model)
    settings = []
    for n in range(1, inputs + 1):
        settings += [["Input %d" % n, "Input %d Gain" % n, "%d dB" % (18 + (n * 7) % 30)],
                     ["Input %d" % n, "Input %d +48V" % n, "On" if n % 3 else "Off"],
                     ["Input %d" % n, "Input %d HPF" % n, "On" if n % 4 != 1 else "Off"],
                     ["Input %d" % n, "Input %d HPF Freq" % n, "%g Hz" % (80 + (n % 3) * 20)]]
    settings.append(["Device", "Mute", "Off"])
    return {"system": "rcp", "ip": ip, "model": model, "name": name, "inputs": inputs,
            "settings": settings, "runmode": "normal", "error": "none",
            "meters": [None if n % 5 == 4 else -40.0 + (n * 11) % 36 for n in range(inputs)]}


def directout_reading(ip, name):
    """A DirectOut PRODIGY.MP as read on TCP 5003 (directout.read): 16 inputs (MADI and
    analog), 16 outputs (Dante), its routing, snapshots and status."""
    from . import directout
    inputs = ["MADI %d" % n for n in range(1, 9)] + ["AN IN %d" % n for n in range(1, 9)]
    outputs = ["Dante %d" % n for n in range(1, 17)]
    sources = ["madi_%d" % n for n in range(1, 9)] + ["analog_%d" % n for n in range(1, 9)]
    state = {
        "device_info": {"model": "PRODIGY.MP", "name": name, "serial_number": "DO-0001",
                        "image_build": [3, 2]},
        "settings": {
            "input_labels": inputs, "input_mute": [0] * 15 + [1],
            "input_polarity": [0, 0, 1] + [0] * 13,
            "input_trim": [0.0, 0.0, -3.0, 2.5] + [0.0] * 12,
            "output_labels": outputs, "mute": [0] * 14 + [1, 1],
            "output_polarity": [0] * 16, "output_trim": [0.0] * 16,
            "output_gain": [0.0] * 8 + [-6.0] * 6 + [-144.0, -144.0],
            "easy_routing": sources[:14] + [None, None]},
        "status": {"ref_frequency": 48000, "warnings": {"active": False, "message": ""},
                   "ears_status": [{"active": 0}, {"active": 1}], "gpi": [False, False]},
        "snapshots": [{"name": "Show", "valid": True, "position": 0},
                      {"name": "Rehearsal", "valid": True, "position": 1},
                      {"name": "Line Check", "valid": True, "position": 2},
                      {"name": "", "valid": False}],
        "last_snapshot_recalled_name": "Show"}
    return directout.reading_from(ip, state)


def _bound(listener, talker, talker_uid):
    """An AVB listener stream bound to a talker's stream."""
    return {"listener_unique_id": listener, "talker": talker, "talker_unique_id": talker_uid,
            "connected": True, "status": 0}


def _config(switch, model, access, trunk, querier, poe, native=1, names=None,
            igmp_vlans=(10, 20)):
    """Add the configuration that switchconfig.read finds on a Netgear M4250: VLANs on access
    and trunk ports (trunks carry VLAN `native` untagged), IGMP snooping and querier on
    `igmp_vlans`, PoE. `names`: {VLAN: name}, else VLAN_NAMES."""
    ports = switch["ports"]
    names = names or VLAN_NAMES
    vlans = {vid: {"name": names[vid], "untagged": [], "tagged": []}
             for vid in sorted({1, native} | set(access) |
                               {v for vs in trunk.values() for v in vs})}
    for vid, members in access.items():
        for p in members:
            vlans[vid]["untagged"].append(p)
            ports[p]["pvid"] = vid
    for p, tagged in trunk.items():
        vlans[native]["untagged"].append(p)
        ports[p]["pvid"] = native
        for vid in tagged:
            vlans[vid]["tagged"].append(p)
    address = switch["ip"]
    for vid, vlan in vlans.items():
        vlan["untagged"].sort()
        if vid in igmp_vlans:
            mine = vid in querier
            vlan["igmp"] = {
                "snooping": True, "fast_leave": False, "report_suppression": False,
                "querier": mine, "querier_state": "querier" if mine else "non-querier",
                "querier_address": address if mine else None, "querier_version": 2,
                "last_querier": None, "last_querier_version": None}
    for index, port in ports.items():
        port.update({"alias": "", "mtu": 9216, "admin_up": True, "out_discards": 0,
                     "duplex": "full", "flow_control": "off", "autoneg": True,
                     "eee": False, "qos_trust": "DSCP",
                     "untagged": [v for v in vlans if index in vlans[v]["untagged"]],
                     "tagged": [v for v in vlans if index in vlans[v]["tagged"]]})
        port.setdefault("pvid", 1)
        if index <= 8:
            port["poe"] = {"enabled": True, "status": "delivering power" if index % 3 else
                           "searching"}
    switch["vlans"] = {str(k): v for k, v in vlans.items()}
    switch["igmp"] = {"snooping": True, "proxy_querier": True, "querier": bool(querier),
                      "querier_version": 2, "querier_address": address}
    switch["poe"] = {"power_w": poe[0], "used_w": poe[1]}
    location = {"SW-FOH": "FOH rack", "SW-STAGE": "Stage left rack",
                "SW-MON": "Monitor world"}.get(switch["name"], "")
    switch["info"] = {"uptime": "12d 4h 31m", "uptime_s": 12 * 86400 + 4 * 3600 + 31 * 60,
                      "location": location, "contact": "", "vendor": "Netgear", "model": model,
                      "firmware": "13.0.5.16"}
    # Statistics: audio is mostly multicast (the uplinks carry all of it), with little broadcast.
    for index, port in ports.items():
        if not port.get("up"):
            continue
        weight = 9 if port.get("pvid") == 1 else 1  # trunks
        port["stats"] = {"in_ucast": 410000 * index * weight, "out_ucast": 395000 * index * weight,
                         "in_mcast": 2100000 * weight, "out_mcast": 8800000 * weight,
                         "in_bcast": 1200 + 37 * index, "out_bcast": 5100 + 52 * index,
                         "in_discards": 0, "out_errors": 0}
    # Health: CPU, temperatures, fans; SW-STAGE's fiber to the stage boxes has a weak light level.
    switch["health"] = {"cpu": {"SW-FOH": 7, "SW-STAGE": 12}.get(switch["name"], 5),
                        "sensors": [
        {"kind": "temperature", "name": "System", "value": 41.0, "unit": "°C", "ok": True},
        {"kind": "temperature", "name": "PoE controller", "value": 48.5, "unit": "°C",
         "ok": True},
        {"kind": "fan", "name": "Fan 1", "value": 5400.0, "unit": "rpm", "ok": True},
        {"kind": "optic_tx", "name": "SFP 1 Tx Power", "value": -5.1, "unit": "dBm", "ok": True},
        {"kind": "optic_rx", "name": "SFP 1 Rx Power",
         "value": -15.8 if switch["name"] == "SW-STAGE" else -6.2, "unit": "dBm", "ok": True},
    ]}
    # The one-fiber link between FOH and the stage: a bidirectional pair, blue at FOH (sends
    # 1310 nm) and yellow at the stage (sends 1550 nm).
    if switch["name"] in ("SW-FOH", "SW-STAGE"):
        text = "1000BASE-BX10-U SFP 1310nm" if switch["name"] == "SW-FOH" else \
            "1000BASE-BX10-D SFP 1550nm"
        found = optic(text)
        found.update(name="SFP 1", text=text)
        switch["health"]["optics"] = [found]


def _counters(listeners, redundant, **errors):
    """GET_COUNTERS as a Milan device answers them: every stream input locked, plus `errors`
    (for example, stream 1's lost packets and late timestamps)."""
    def stream(uid):
        """One stream input's counters: locked, with an hour's frames, plus that stream's
        `errors`."""
        values = {"media_locked": 1, "media_unlocked": 0, "stream_interrupted": 0,
                  "seq_num_mismatch": 0, "media_reset": 0, "timestamp_uncertain": 0,
                  "unsupported_format": 0, "late_timestamp": 0, "early_timestamp": 0,
                  "frames_rx": 8000 * 3600 + uid}
        values.update(errors.get("stream%d" % uid, {}))
        return values
    link = {"link_up": 1, "link_down": 0, "rx_crc_error": 0, "gptp_gm_changed": 1}
    return {"streams_in": {uid: stream(uid) for uid in range(listeners)},
            "interfaces": {i: dict(link) for i in range(2 if redundant else 1)},
            "clock": {"locked": 1, "unlocked": 0}}


def _entity(gm, gm_mac, group, entity_id, mac, name, talkers, listeners, milan, rx=(),
            vendor=None, model=None, redundant=False, **errors):
    """A Milan / AVB entity as ADP and AEM describe it, following the gPTP grandmaster `gm`
    (a switch, `gm_mac`). `rx`: its bound listener streams; `errors`: counters to increase (see
    _counters())."""
    return {
        "entity_id": entity_id, "entity_model_id": mac.replace(":", "")[:6] + "0000000001",
        "mac": mac, "vendor_name": vendor, "model_name": model,
        "capabilities": 0xC588, "talker_streams": talkers, "listener_streams": listeners,
        "controller": False, "gptp_grandmaster": gm,
        "gptp_grandmaster_mac": gm_mac, "gptp_domain": 0,
        "identify_control_index": 0, "entity_name": name, "firmware_version": "3.1.4",
        "group_name": group, "serial_number": "SN" + entity_id[-4:],
        "milan": {"protocol_version": 1, "features": 1, "redundancy": redundant,
                  "certification": "1.2.0.0"} if milan else None,
        "rx_streams": list(rx), "errors": [], "interface": "en0",
        "counters": _counters(listeners, redundant, **errors),
        # gPTP's measured delay on each link (about 5 ns per meter: 8 to 44 m of cable).
        "link_delay_ns": {i: 41 + 26 * (int(entity_id[-2:], 16) % 7) + 10 * i
                          for i in range(2 if redundant else 1)},
    }


def raw():
    """The demo show as a raw scan (as topology.scan returns it, for topology.build): a FOH
    console, stage boxes, amplifiers, monitor world and Milan devices on three managed switches,
    plus a secondary network, with a few deliberate problems for the map to find."""
    # Four Powersoft amplifiers fed from the FOH console; AMP-FILL's one subscription fails ("!":
    # the receiver is out of flows).
    amps = []
    for name, ip, mac, left, right in [
        ("AMP-MAIN-L", "192.168.10.31", "00:1d:c1:31:00:01", "L@FOH-CONSOLE", "L@FOH-CONSOLE"),
        ("AMP-MAIN-R", "192.168.10.32", "00:1d:c1:31:00:02", "R@FOH-CONSOLE", "R@FOH-CONSOLE"),
        ("AMP-SUB", "192.168.10.33", "00:1d:c1:31:00:03", "SUB@FOH-CONSOLE", "SUB@FOH-CONSOLE"),
        ("AMP-FILL", "192.168.10.34", "00:1d:c1:31:00:04", "FILL@FOH-CONSOLE!", None),
    ]:
        amps.append((name, _device(name, ip, mac, "Powersoft", "X8", 8, 8, _rx([
            ("In 1", left), ("In 2", right), ("In 3", None), ("In 4", None)]))))
    devices = {
        "foh-console.local": _device(
            "FOH-CONSOLE", "192.168.10.10", "00:1d:c1:10:00:10", "Yamaha", "CL5", 64, 64,
            _rx([("Ch %d" % i, "%02d@STAGEBOX-1" % i) for i in range(1, 17)])),
        "stagebox-1.local": _device(
            "STAGEBOX-1", "192.168.10.20", "00:1d:c1:20:00:20", "Yamaha", "Rio3224-D2", 32, 16,
            _rx([("%02d" % i, "MON%d@FOH-CONSOLE" % i) for i in range(1, 5)])),
        "record-pc.local": _device(
            "RECORD-PC", "192.168.10.50", "00:1d:c1:50:00:50", "Audinate", "DVS", 64, 64,
            _rx([("%02d" % i, "%02d@STAGEBOX-1" % i) for i in range(1, 33)], status=0x000A)),
        "talkback.local": _device(
            "TALKBACK", "192.168.10.60", "00:1d:c1:60:00:60", "Audinate", "AVIO USB", 2, 2,
            rate=44100),
    }
    for name, device in amps:
        devices[name.lower() + ".local"] = device
    # Monitor world and delays, on SW-MON: common Dante devices (Yamaha, Focusrite, d&b, Shure,
    # Sennheiser, Allen & Heath), each recognized by its manufacturer and model.
    for name, ip, mac, mf, model, tx, rx, rx_channels in [
        ("MON-DESK", "192.168.10.11", "00:1d:c1:11:00:11", "Allen & Heath", "dLive S5000", 64,
         64, _rx([("Ch %d" % i, "%02d@STAGEBOX-1" % i) for i in range(1, 9)])),
        ("RIO-SR", "192.168.10.21", "00:1d:c1:21:00:21", "Yamaha", "Rio1608-D2", 16, 8,
         _rx([("%02d" % i, "MON%d@FOH-CONSOLE" % i) for i in range(1, 5)])),
        ("REDNET-A16R", "192.168.10.22", "00:1d:c1:22:00:22", "Focusrite", "RedNet A16R MkII",
         16, 16, _rx([("%02d" % i, "%02d@STAGEBOX-1" % i) for i in range(1, 5)])),
        ("DS10-DELAYS", "192.168.10.35", "00:1d:c1:35:00:35", "d&b audiotechnik", "DS10", 0, 4,
         _rx([("In 1", "L@FOH-CONSOLE"), ("In 2", "R@FOH-CONSOLE")])),
        ("RMP-SL", "192.168.10.23", "00:1d:c1:23:00:23", "Yamaha", "RMP-D8", 8, 0, ()),
        ("PRODIGY-MP", "192.168.10.24", "00:1d:c1:24:00:24", "DirectOut", "PRODIGY.MP", 64,
         64, _rx([("Dante %d" % i, "%02d@STAGEBOX-1" % i) for i in range(1, 5)])),
        ("ULXD-RX", "192.168.10.40", "00:1d:c1:40:00:40", "Shure", "ULXD4Q", 4, 0, ()),
        ("EW-DX-RX", "192.168.10.41", "00:1d:c1:41:00:41", "Sennheiser", "EW-DX EM 4 DANTE",
         4, 0, ()),
        # Intercom (Comms View): a FreeSpeak II base and an OMNEO matrix, linked by Dante.
        ("FS-II-BASE", "192.168.10.42", "00:1d:c1:42:00:42", "Clear-Com", "FreeSpeak II Base",
         4, 4, _rx([("In 1", "Out 1@OMNEO-ODIN"), ("In 2", "Out 2@OMNEO-ODIN")])),
        ("OMNEO-ODIN", "192.168.10.43", "00:1d:c1:43:00:43", "Bosch", "RTS OMNEO ODIN",
         8, 8, _rx([("Out 1", "Out 1@FS-II-BASE"), ("Out 2", "Out 2@FS-II-BASE")])),
    ]:
        devices[name.lower() + ".local"] = _device(name, ip, mac, mf, model, tx, rx,
                                                   rx_channels)

    def ports(n, speed=1000, slow=()):
        """`n` gigabit ports, error-free (the `slow` ones at 100 Mb/s); the empty ones are set
        down at the end (_empty_ports_down)."""
        return {i: {"name": "Gi1/0/%d" % i, "speed": 100 if i in slow else speed, "up": True,
                    "in_errors": 0} for i in range(1, n + 1)}

    foh = {
        "ip": "192.168.10.2", "name": "SW-FOH", "descr": "Managed gigabit switch",
        "mac": "00:11:22:00:00:02", "ports": ports(10, slow=(5,)), "fdb": {
            "00:1d:c1:10:00:10": 1, "00:1d:c1:50:00:50": 5, "00:1d:c1:60:00:60": 10,
            "00:1d:c1:20:00:20": 9, "00:1d:c1:31:00:01": 9, "00:1d:c1:31:00:02": 9,
            "00:1d:c1:31:00:03": 9, "00:1d:c1:31:00:04": 9, "00:11:22:00:00:03": 9,
            "00:1b:92:00:00:71": 9, "00:1b:92:00:00:72": 9,
            SELF_MAC: 2, "00:50:c2:70:00:70": 3, "00:24:6a:71:00:71": 4,
            # The venue's office network behind port 8.
            **{"00:0c:29:00:00:%02x" % n: 8 for n in range(1, 8)},
        },
        "lldp": [{"local_if": 9, "chassis": "00:11:22:00:00:03", "port": "Gi1/0/9",
                  "sys_name": "SW-STAGE", "addresses": ["192.168.10.3"]}],
    }
    stage = {
        "ip": "192.168.10.3", "name": "SW-STAGE", "descr": "Managed gigabit switch",
        "mac": "00:11:22:00:00:03", "ports": ports(10), "fdb": {
            "00:1d:c1:20:00:20": 1, "00:1d:c1:31:00:01": 3, "00:1d:c1:31:00:02": 4,
            "00:1d:c1:31:00:03": 5, "00:1d:c1:31:00:04": 6, "00:1d:c1:10:00:10": 9,
            "00:1d:c1:50:00:50": 9, "00:11:22:00:00:02": 9,
            "00:1b:92:00:00:71": 7, "00:1b:92:00:00:72": 8, SELF_MAC: 9,
        },
        "lldp": [{"local_if": 9, "chassis": "00:11:22:00:00:02", "port": "Gi1/0/9",
                  "sys_name": "SW-FOH", "addresses": ["192.168.10.2"]}],
    }
    mon = {
        "ip": "192.168.10.4", "name": "SW-MON", "descr": "Managed gigabit switch",
        "mac": "00:11:22:00:00:04", "ports": ports(18), "fdb": {
            **{mac: port for port, mac in SHOWCASE_PORTS.items()},
            "00:11:22:00:00:03": 10, "00:11:22:00:00:02": 10, SELF_MAC: 10,
            "00:1d:c1:10:00:10": 10, "00:1d:c1:20:00:20": 10,
        },
        "lldp": [{"local_if": 10, "chassis": "00:11:22:00:00:03", "port": "Gi1/0/10",
                  "sys_name": "SW-STAGE", "addresses": ["192.168.10.3"]}],
    }
    stage["lldp"].append({"local_if": 10, "chassis": "00:11:22:00:00:04", "port": "Gi1/0/10",
                          "sys_name": "SW-MON", "addresses": ["192.168.10.4"]})
    for mac in list(SHOWCASE_PORTS.values()) + ["00:11:22:00:00:04"]:
        stage["fdb"][mac] = 10
        foh["fdb"][mac] = 9
    stage["ports"][6]["in_errors"] = 1342  # a faulty cable to AMP-FILL (see the cable test below)
    # Their configuration: Netgear M4250s with Dante on VLAN 10, control on 20, office on 99.
    _config(foh, "M4250-10G2F-PoE+", access={10: (1, 2, 3, 4, 5, 6, 7), 20: (10,), 99: (8,)},
            trunk={9: (10, 20, 99)}, querier=(10,), poe=(125, 38))
    _config(stage, "M4250-10G2XF-PoE+", access={10: (1, 2, 3, 4, 5, 6, 7, 8)},
            trunk={9: (10, 20), 10: (10, 20)}, querier=(), poe=(240, 61))
    _config(mon, "M4250-16G2F-PoE+",
            access={10: (1, 2, 3, 4, 5, 6, 7, 8, 9, 11, 12, 13, 14, 15, 16, 17)},
            trunk={10: (10, 20)}, querier=(), poe=(125, 22))
    mon["ports"][10]["alias"] = stage["ports"][10]["alias"] = "Uplink STAGE-MON"
    foh["ports"][10]["alias"] = "Talkback (moved to control VLAN)"
    foh["ports"][9]["alias"] = stage["ports"][9]["alias"] = "Uplink FOH-STAGE"
    foh["ports"][5]["out_discards"] = 214  # RECORD-PC on a 100 Mb/s port drops packets
    # Cable tests (Settings → Beta → Measure cable lengths): lengths, and a short on the cable
    # with input errors.
    for switch, lengths in ((foh, {1: (2, 3), 2: (1, 2), 5: (34, 37), 10: (6, 8)}),
                            (stage, {1: (3, 4), 3: (47, 51), 4: (48, 52), 5: (12, 14)})):
        for index, (low, high) in lengths.items():
            switch["ports"][index]["cable"] = {"status": "normal", "min_m": low, "max_m": high,
                                               "fault_m": None}
    stage["ports"][6]["cable"] = {"status": "short", "min_m": None, "max_m": None,
                                  "fault_m": 23}

    # What the Powersoft amplifiers report over Unica's HTTP API: AMP-SUB in standby, AMP-FILL
    # refusing the request.
    unica = {
        "192.168.10.31": {"model": "X8", "firmware": "1.6.2", "serial": "X8A00131",
                          "standby": False},
        "192.168.10.32": {"model": "X8", "firmware": "1.6.2", "serial": "X8A00132",
                          "standby": False},
        "192.168.10.33": {"model": "X8", "firmware": "1.6.2", "serial": "X8A00133",
                          "standby": True},
        "192.168.10.34": {"model": "X8", "firmware": "1.6.2", "serial": "X8A00134",
                          "state_error": "HTTP Error 409: Conflict"},
    }
    # Their health (unsolicited events): AMP-MAIN-R running hot, its Out 3 thermal limiting.
    for ip, temp in (("192.168.10.31", 41.5), ("192.168.10.32", 74.0)):
        hot = temp > 70
        unica[ip]["health"] = {
            "psu_temp": temp - 6, "temps": [temp - 1, temp, temp + 2, temp - 3, temp, temp,
                                            temp - 2, temp - 1],
            "moderate": hot, "high": False, "fan": 0, "mains": 0, "psu_limiter": False,
            "hw_fault": False,
            "outputs": [{"protection": False, "thermal": hot and n == 2, "unrecoverable": False,
                         "load_alarm": False} for n in range(8)],
            "power": {"phases": 1.0, "volts": 229.8, "amps": 4.6 if hot else 2.1,
                      "watts_peak": 1890.0 if hot else 720.0},
            "system": {"cpu": 38.0, "memory": 24.0, "disk": 6.0, "disk_free_mb": 3946.7},
            "loads": [{"ohms": 3.9 if n < 4 else 7.8, "in_range": True, "pilot_volts": None,
                       "pilot_ohms": None, "pilot": False} for n in range(8)]}
        # Its speakers: four line array boxes (two ways each) on Out 1-4, two subs on 5-8.
        unica[ip]["speakers"] = {
            "connections": "0 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15",
            "speakers": [{"index": n, "name": name, "brand": "Example", "family": family,
                          "model": model, "application": "", "type": kind, "description": "",
                          "note": ""} for n, name, family, model, kind in (
                (0, "Main Hang", "EX", "EX-12", "Line Array"),
                (1, "Sub", "EX", "EX-218", "Double Sub"))],
            "checks": [{"nominal": {"on": True, "low": 2.0 if n < 4 else 4.0,
                                    "high": 8.0 if n < 4 else 16.0, "freq": None},
                        "load_monitor": {"on": False, "low": None, "high": None, "freq": None},
                        "pilot": {"on": False, "low": None, "high": None, "freq": None}}
                       for n in range(8)]}
    # The source each input is on: AMP-MAIN-R's In 1 lost Dante, on its Analog backup.
    unica["192.168.10.31"]["sources"] = [
        {"index": n, "source": "Dante %d" % n, "rank": 1, "backup": False} for n in (1, 2)]
    unica["192.168.10.32"]["sources"] = [
        {"index": 1, "source": "Analog 1", "rank": 4, "backup": True},
        {"index": 2, "source": "Dante 2", "rank": 1, "backup": False}]
    # One Dante clock: the FOH console leads, and every other device follows.
    clock = {
        "leaders": [{"version": 1, "domain": "_DFLT", "mac": "00:1d:c1:10:00:10",
                     "ip": "192.168.10.10", "grandmaster": "00:1d:c1:10:00:10",
                     "boundary": False, "preferred": True, "stratum": 2, "steps_removed": 0}],
        "followers": {mac: {"version": 1, "domain": "_DFLT", "ip": None} for mac in (
            "00:1d:c1:20:00:20", "00:1d:c1:31:00:01", "00:1d:c1:31:00:02", "00:1d:c1:31:00:03",
            "00:1d:c1:31:00:04", "00:1d:c1:50:00:50", "00:1d:c1:60:00:60",
            *[m for m in SHOWCASE_PORTS.values() if m.startswith("00:1d:c1")])},
    }
    # SW-STAGE is an AVB switch and the gPTP grandmaster.
    entity = functools.partial(_entity, "001122fffe000003", "00:11:22:00:00:03", "STAGE")

    avb = {"entities": [
        entity("001b92fffe000071", "00:1b:92:00:00:71", "MILAN-AMP-1", 1, 2, True, [
            {"listener_unique_id": 0, "talker": "001b92fffe000072", "talker_unique_id": 0,
             "connected": True, "status": 0},
            {"listener_unique_id": 1, "talker": "001b92fffe000072", "talker_unique_id": 1,
             "connected": True, "status": 0}],
            vendor="L-Acoustics", model="LA4X", redundant=True,
            # A few lost packets and late timestamps on its second stream input, for the Log.
            stream1={"seq_num_mismatch": 14, "late_timestamp": 3}),
        entity("001b92fffe000072", "00:1b:92:00:00:72", "AVB-STAGEBOX", 2, 1, False,
               vendor="PreSonus", model="NSB 16.8"),
        # Monitor world and delays on SW-MON: common Milan / AVB devices.
        entity("001b92fffe000073", "00:1b:92:00:00:73", "LA12X-SIDEFILL", 0, 1, True, [
            _bound(0, "001b92fffe000072", 0)], vendor="L-Acoustics", model="LA12X"),
        entity("001b92fffe000074", "00:1b:92:00:00:74", "LA7.16-FRONTFILL", 0, 1, True, [
            _bound(0, "001b92fffe000075", 0)], vendor="L-Acoustics", model="LA7.16i"),
        entity("001b92fffe000075", "00:1b:92:00:00:75", "P1-PROCESSOR", 2, 1, True, [
            _bound(0, "001b92fffe000072", 1)], vendor="L-Acoustics", model="P1"),
        entity("3cc0c6fffe000076", "3c:c0:c6:00:00:76", "D80-DELAY", 0, 1, True, [
            _bound(0, "001b92fffe000075", 1)], vendor="d&b audiotechnik", model="D80"),
        entity("001cabfffe000077", "00:1c:ab:00:00:77", "GALAXY-816", 2, 1, True, [
            _bound(0, "001b92fffe000072", 0)], vendor="Meyer Sound", model="GALAXY 816"),
        entity("0001f2fffe000078", "00:01:f2:00:00:78", "MOTU-8A", 1, 1, False,
               vendor="MOTU", model="8A"),
    ], "errors": []}
    arp = {"192.168.10.70": "00:50:c2:70:00:70", "192.168.10.71": "00:24:6a:71:00:71"}
    # The Milan / AVB devices' own addresses, for their control software (an LA12X answers at
    # one for LA Network Manager): AVDECC itself carries none, the ARP cache has them.
    arp.update({"192.168.10.%d" % (80 + n): e["mac"] for n, e in enumerate(avb["entities"])})
    arp.update({"192.168.1.%d" % (20 + n): "00:0c:29:00:00:%02x" % n for n in range(1, 8)})
    now = time.time()
    raw = {"interface": "192.168.10.99", "started": now, "finished": now, "devices": devices,
           "unica": unica, "switches": [foh, stage, mon], "switch_errors": {}, "clock": clock,
           "arp": arp, "avb": avb,
           "interfaces": [{"name": "en0", "ip": "192.168.10.99", "netmask": "255.255.255.0",
                           "mac": SELF_MAC}],
           # Lighting (Lighting View): the desk and a DMX node, named by their makers.
           "mdns_hosts": {"lighting-desk.local": {
               "host": "lighting-desk.local", "ips": ["192.168.10.70"],
               "services": ["_http", "_osc"], "names": ["LIGHTING-DESK"],
               "txt": {"manufacturer": "MA Lighting", "model": "grandMA3 light"}},
               "lx-node-1.local": {
               "host": "lx-node-1.local", "ips": ["192.168.10.71"],
               "services": ["_http"], "names": ["LX-NODE-1"],
               "txt": {"manufacturer": "Luminex", "model": "LumiNode 12"}}},
           "names": {"192.168.1.21": "office-printer.venue.lan",
                     "192.168.1.22": "u6-lite-foh.venue.lan",
                     "192.168.1.27": "venue-gateway.venue.lan"},
           "gateways": ["192.168.1.27"], "dhcp_servers": ["192.168.1.27"], "heartbeat": []}
    raw["comms"] = {"192.168.10.42": freespeak_reading(), "192.168.10.43": odin_reading()}
    raw["rcp"] = {"192.168.10.23": preamp_reading("192.168.10.23", "RMP-D8", "RMP-SL"),
                  "192.168.10.20": preamp_reading("192.168.10.20", "Rio3224-D2", "STAGEBOX-1"),
                  "192.168.10.21": preamp_reading("192.168.10.21", "Rio1608-D2", "RIO-SR")}
    raw["directout"] = {"192.168.10.24": directout_reading("192.168.10.24", "PRODIGY-MP")}
    _add_secondary(raw)
    _empty_ports_down(raw["switches"])
    return raw


def freespeak_reading():
    """The FreeSpeak II base as read over CCM (ccm.read): six beltpacks on two transceivers,
    one with a low battery and one switched off."""
    roles = ["Director", "Producer", "Camera 1", "Camera 2", "Audio", "Lighting", "Stage Manager"]
    channels = [{"id": n + 1, "label": label, "type": "partyline", "members": members,
                 "talking": talking, "calling": calling}
                for n, (label, members, talking, calling) in enumerate([
                    ("Production", ["BP-01", "BP-02", "BP-05", "BP-07", "2W A"], ["BP-01"], False),
                    ("Camera", ["BP-01", "BP-03", "BP-04"], [], True),
                    ("Audio", ["BP-05", "BP-02", "4W 1"], [], False),
                    ("Lighting", ["BP-06", "BP-07"], [], False)])]
    packs = []
    for n, (role, antenna, battery, link, online) in enumerate([
            ("Director", 1, 86, 92, True), ("Producer", 1, 64, 88, True),
            ("Camera 1", 2, 14, 71, True), ("Camera 2", 2, 52, 24, True),
            ("Audio", 1, 77, 95, True), ("Lighting", None, None, None, False),
            ("Stage Manager", 2, 41, 83, True)], 1):
        packs.append({"kind": "beltpack", "id": n, "label": "BP-%02d" % n,
                      "type": "FSII-BP", "online": online, "firmware": "4.2.1",
                      "role": role, "antenna": antenna, "slot": n % 5 if online else None,
                      "battery": battery, "battery_type": "Li-ion" if online else None,
                      "time_left": ("%d h %02d min" % (battery // 9, battery % 60)
                                    if online else None),
                      "rssi": -48 - n * 3 if online else None, "link": link,
                      "frame_errors": 0 if online else None,
                      "talking": [1] if n == 1 else [], "calling": n == 3})
    return {"system": "ccm", "label": "FS-II-BASE", "firmware": "4.2.1.0", "state": "ok",
            "uptime": 812345, "beltpacks": packs,
            "transceivers": [{"kind": "transceiver", "id": 100 + n, "label": "TCVR-%d" % n,
                              "type": "FSII-TCVR-24", "online": True, "firmware": "4.2.1",
                              "index": n, "beltpacks": sum(1 for b in packs if b["online"] and
                                                           b["antenna"] == n)}
                             for n in (1, 2)],
            "roles": [fsii_role(n, r, channels) for n, r in enumerate(roles, 1)],
            "channels": channels,
            "ports": [{"label": "2W A", "type": "2W", "online": True, "channels": ["Production"]},
                      {"label": "2W B", "type": "2W", "online": True, "channels": []},
                      {"label": "4W 1", "type": "4W", "online": True, "channels": ["Audio"]},
                      {"label": "4W 2", "type": "4W", "online": False, "channels": []},
                      {"label": "SA", "type": "SA", "online": True, "channels": []},
                      {"label": "PGM", "type": "PGM", "online": True, "channels": []}],
            "gpio": [{"label": "GPI 1", "kind": "GPI", "on": False},
                     {"label": "GPO 1", "kind": "GPO", "on": True}],
            "errors": []}


# Each role's keys: (key, channels, talk mode); the reply key is key 5.
ROLE_KEYS = {"Director": [(1, ["Production"], "Talk and Listen"), (2, ["Camera"], "Talk"),
                          (3, ["Audio", "Lighting"], "Talk and Listen")],
             "Producer": [(1, ["Production"], "Talk and Listen"), (2, ["Audio"], "Listen")],
             "Camera 1": [(1, ["Camera"], "Talk and Listen"), (2, ["Production"], "Listen")],
             "Camera 2": [(1, ["Camera"], "Talk and Listen"), (2, ["Production"], "Listen")],
             "Audio": [(1, ["Audio"], "Talk and Listen"), (2, ["Production"], "Talk and Listen")],
             "Lighting": [(1, ["Lighting"], "Talk and Listen")],
             "Stage Manager": [(1, ["Production"], "Talk and Listen"),
                               (2, ["Lighting"], "Talk and Listen"), (3, ["Camera"], "Listen")]}


def fsii_role(n, label, channels, kind="FSII-BP"):
    """A role as ccm.parse_role gives it: its keys (from ROLE_KEYS) and its settings."""
    ids = {c["label"]: c["id"] for c in channels}
    keys = [{"key": key, "channels": [ids[c] for c in names if c in ids],
             "channel_names": names, "reply": False,
             "options": [["Activation", mode], ["Latching", "On" if mode != "Listen" else "Off"]]}
            for key, names, mode in ROLE_KEYS.get(label, [])]
    keys.append({"key": 5, "channels": [], "channel_names": [], "reply": True, "options": []})
    return {"id": n, "label": label, "type": kind, "keys": keys, "settings": [
        ["Headset Type", "Dual Ear" if label in ("Director", "Audio") else "Single Ear"],
        ["Mic Gain", "Medium" if label != "Stage Manager" else "High"],
        ["Sidetone", "On"], ["Sidetone Level", "-12 dB"],
        ["Volume", "-6 dB"], ["Call Alert", "On"],
        ["Battery Alarm", "On"], ["Menu Level", "Basic" if label.startswith("Camera")
                                  else "Advanced"],
        ["Volume Limit", "On" if label.startswith("Camera") else "Off"]]}


def arcadia_reading():
    """A Clear-Com Arcadia as read over CCM (ccm.read): HelixNet remote and speaker stations
    and beltpacks on its network, with their roles."""
    channels = [{"id": 1, "label": "Production", "type": "partyline",
                 "members": ["HRM-FOH", "HKB-MON", "HBP-01"], "talking": [], "calling": False},
                {"id": 2, "label": "Video", "type": "partyline",
                 "members": ["HRM-VIDEO", "HBP-02"], "talking": ["HRM-VIDEO"], "calling": False}]
    stations = [{"kind": "station", "id": 10 + n, "label": label, "type": kind,
                 "online": online, "firmware": "4.4.0", "role": role,
                 "res": "/api/1/devices/1/endpoints/%d" % (10 + n), "gid": "e%d" % (10 + n)}
                for n, (label, kind, role, online) in enumerate([
                    ("HRM-FOH", "HRM-4X", "FOH Engineer", True),
                    ("HRM-VIDEO", "HRM-4X", "Video Director", True),
                    ("HKB-MON", "HKB-2X", "Monitor Engineer", True),
                    ("HKB-DOCK", "HKB-2X", "Loading Dock", False)])]
    packs = [{"kind": "beltpack", "id": 20 + n, "label": label, "type": "HBP-2X",
              "res": "/api/1/devices/1/endpoints/%d" % (20 + n), "gid": "e%d" % (20 + n),
              "online": True, "firmware": "4.4.0", "role": role, "antenna": None,
              "slot": None, "battery": None, "battery_type": None, "time_left": None,
              "rssi": None, "link": None, "frame_errors": None, "talking": [],
              "calling": False}
             for n, (label, role) in enumerate([("HBP-01", "Stage Left"),
                                                ("HBP-02", "Camera Op")])]
    keys = {"FOH Engineer": ["Production", "Video"], "Video Director": ["Video", "Production"],
            "Monitor Engineer": ["Production"], "Loading Dock": ["Production"],
            "Stage Left": ["Production"], "Camera Op": ["Video"], "Spare": ["Production"]}
    roles = []
    for n, (label, kind) in enumerate([
            ("FOH Engineer", "HRM-4X"), ("Video Director", "HRM-4X"),
            ("Monitor Engineer", "HKB-2X"), ("Loading Dock", "HKB-2X"),
            ("Stage Left", "HBP-2X"), ("Camera Op", "HBP-2X"), ("Spare", "HBP-2X")], 1):
        roles.append({"id": n, "gid": "r%d" % n, "label": label, "type": kind,
                      "keysets": [{"id": 100 + n, "type": kind, "slots": [
                          {"keysetIndex": k, "entities": [{
                              "res": "/api/1/connections/%d" % (1 if c == "Production" else 2),
                              "type": 0}]} for k, c in enumerate(keys[label], 1)]}],
                      "keys": [
                          {"key": k, "channels": [1 if c == "Production" else 2],
                           "channel_names": [c], "reply": False, "keyset": 100 + n,
                           "options": [["Activation", "Talk and Listen"], ["Latching", "On"]]}
                          for k, c in enumerate(keys[label], 1)],
                      "settings": [
                          ["Speaker Level", "-10 dB"] if kind != "HBP-2X" else
                          ["Volume", "-6 dB"],
                          ["Mic Type", "Gooseneck" if kind == "HRM-4X" else "Headset"],
                          ["Call Alert", "On"],
                          ["Sidetone", "Off" if kind == "HKB-2X" else "On"]]})
    return {"system": "ccm", "label": "ARCADIA", "firmware": "4.4.0.12", "state": "ok",
            "uptime": 402211, "beltpacks": packs, "transceivers": [], "stations": stations,
            "roles": roles, "channels": channels,
            "ports": [{"label": "2W A", "type": "2W", "online": True, "channels": ["Production"],
                       "res": "/api/1/devices/1/interfaces/0/ports/1", "channel_ids": [1]},
                      {"label": "4W 1", "type": "4W", "online": True, "channels": ["Video"],
                       "res": "/api/1/devices/1/interfaces/1/ports/1", "channel_ids": [2]}],
            "gpio": [], "errors": []}


def odin_reading():
    """The RTS ODIN as read over AES70 (aes70.read)."""
    return {"system": "aes70", "manufacturer": "RTS", "model": "ODIN", "version": "2.4.1",
            "serial": "ODN0043", "name": "OMNEO-ODIN", "role": "Main station",
            "state": "Operational", "revision": "B", "guid": "00-1C-44 / 0000012A"}


def comms():
    """The show network with every intercom system Network Mapper reads, on a switch of its own
    (SW-COMMS, behind SW-MON's port 16): two Bolero antennas (standalone, AES67), a Riedel Artist
    frame read through its RRCS gateway, a Green-GO MCX with its OSC script, a Pliant CrewCom
    control unit and an Eclipse frame with FreeSpeak II (E-IPA): identified only; and a
    Clear-Com Arcadia with HelixNet stations and beltpacks, read over CCM."""
    raw_ = raw()
    sw = {"ip": "192.168.10.5", "name": "SW-COMMS", "descr": "Managed gigabit switch",
          "mac": "00:11:22:00:00:05", "fdb": {}, "lldp": [
              {"local_if": 10, "chassis": "00:11:22:00:00:04", "port": "Gi1/0/16",
               "sys_name": "SW-MON", "addresses": ["192.168.10.4"]}],
          "ports": {i: {"name": "Gi1/0/%d" % i, "speed": 1000, "up": True, "in_errors": 0}
                    for i in range(1, 11)}}
    mon, stage, foh = (next(x for x in raw_["switches"] if x["name"] == n)
                       for n in ("SW-MON", "SW-STAGE", "SW-FOH"))
    mon["lldp"].append({"local_if": 16, "chassis": sw["mac"], "port": "Gi1/0/10",
                        "sys_name": "SW-COMMS", "addresses": [sw["ip"]]})
    mon["ports"][16].update(up=True, speed=1000)
    for mac in ("00:11:22:00:00:04", "00:11:22:00:00:03", "00:11:22:00:00:02", SELF_MAC,
                "00:1d:c1:10:00:10"):
        sw["fdb"][mac] = 10
    gear = [  # (ip, mac, port, mDNS host, name, manufacturer, model)
        ("192.168.10.91", "00:0e:e8:91:00:91", 1, "bolero-ant-1.local", "BOLERO-ANT-1",
         "Riedel", "Bolero Antenna"),
        ("192.168.10.92", "00:0e:e8:92:00:92", 2, "bolero-ant-2.local", "BOLERO-ANT-2",
         "Riedel", "Bolero Antenna"),
        ("192.168.10.93", "00:0e:e8:93:00:93", 3, "artist-1024.local", "ARTIST-1024",
         "Riedel", "Artist-1024"),
        ("192.168.10.94", "00:24:6a:94:00:94", 4, "ggo-mcx-foh.local", "GGO-MCX-FOH",
         "Green-GO", "MCX"),
        ("192.168.10.95", "00:24:6a:95:00:95", 5, "crewcom-cu.local", "CREWCOM-CU",
         "Pliant Technologies", "CrewCom CU"),
        ("192.168.10.96", "00:24:6a:96:00:96", 6, "eclipse-hx.local", "ECLIPSE-HX",
         "Clear-Com", "Eclipse HX-Median (E-IPA-HX)"),
        ("192.168.10.97", "00:24:6a:97:00:97", 7, "arcadia.local", "ARCADIA",
         "Clear-Com", "Arcadia Central Station"),
    ]
    for ip, mac, port, host, name, maker, model in gear:
        raw_["arp"][ip] = mac
        sw["fdb"][mac] = port
        mon["fdb"][mac] = 16
        stage["fdb"][mac] = 10
        foh["fdb"][mac] = 9
        raw_["mdns_hosts"][host] = {"host": host, "ips": [ip], "services": ["_http"],
                                    "names": [name], "txt": {"manufacturer": maker,
                                                             "model": model}}
    _config(sw, "M4250-10G2F-PoE+", access={10: (1, 2, 3, 4, 5, 6, 7)}, trunk={10: (10, 20)},
            querier=(), poe=(125, 40))
    raw_["switches"].append(sw)
    raw_["comms"].update({
        "192.168.10.91": {"system": "bolero", "web": "http://192.168.10.91/"},
        "192.168.10.92": {"system": "bolero", "web": "http://192.168.10.92/"},
        "192.168.10.93": artist_reading(),
        "192.168.10.97": arcadia_reading(),
        "192.168.10.94": {"system": "greengo", "channels": {
            1: {"talk": 1, "call": 0, "cue": 0, "listen": 1, "level": 0, "input": 1,
                "input_call": 0},
            2: {"talk": 0, "call": 1, "cue": 0, "listen": 1, "level": -6, "input": 0,
                "input_call": 0},
            3: {"talk": 0, "call": 0, "cue": 0, "listen": 0, "level": -12, "input": 0,
                "input_call": 0}},
            "level_main": -3, "level_pgm": -20, "audio_source": 1, "mode_isolate": 0},
    })
    raw_["sap"] = {ip: [{"name": "BOLERO-ANT-%d TX" % n, "multicast": "239.69.91.%d" % n,
                         "port": 5004, "rate": 48000, "channels": 8,
                         "ptp_clock": "IEEE1588-2008:00-1D-C1-FF-FE-43-00-43", "domain": 0}]
                   for n, ip in ((1, "192.168.10.91"), (2, "192.168.10.92"))}
    # Bolero's AES67 needs a PTPv2 leader: the ODIN.
    raw_["clock"]["leaders"].append({
        "version": 2, "domain": 0, "mac": "00:1d:c1:43:00:43", "ip": "192.168.10.43",
        "grandmaster": "00:1d:c1:43:00:43", "boundary": False, "preferred": False,
        "stratum": 2, "steps_removed": 0})
    _empty_ports_down([sw])
    return raw_


def artist_reading():
    """A Riedel Artist frame read through its RRCS gateway (rrcs.read): panels, Bolero
    beltpacks (integrated mode), 2-wire and 4-wire ports, and its conferences."""
    def port(label, name, node, n, kind, keys=0, online=True):
        return {"label": label, "name": name, "address": "1.%d.%d" % (node, n), "net": 1,
                "node": node, "port": n, "type": kind, "input": True, "output": True,
                "keys": keys, "online": online}
    return {"system": "rrcs", "version": "8.6.1", "connected": True, "state": "Working",
            "ports": [port("DIR", "Director Panel", 2, 1, "SmartPanel", 12),
                      port("PROD", "Producer Panel", 2, 2, "SmartPanel", 12),
                      port("BP01", "Bolero BP-01", 2, 9, "Bolero Beltpack", 6),
                      port("BP02", "Bolero BP-02", 2, 10, "Bolero Beltpack", 6, online=False),
                      port("2W-A", "Partyline A", 2, 17, "2-Wire"),
                      port("4W-1", "Camera CCU", 2, 18, "4-Wire")],
            "conferences": [{"label": "PROD", "name": "Production",
                             "members": ["Director Panel", "Producer Panel", "Bolero BP-01"]},
                            {"label": "CAM", "name": "Camera", "members": ["Camera CCU"]}],
            "crosspoints": [{"src": "1.2.1", "dst": "1.2.17"}, {"src": "1.2.2", "dst": "1.2.9"},
                            {"src": "1.2.18", "dst": "1.2.1"}],
            "errors": []}


def _empty_ports_down(switches):
    """Ports with nothing behind them (no device in the MAC table, no switch over LLDP) have no
    link, as a real switch reports them: down, no traffic, PoE searching for a device to
    power."""
    for switch in switches:
        used = {int(p) for p in switch["fdb"].values()}
        used |= {int(n["local_if"]) for n in switch.get("lldp") or []}
        for index, port in switch["ports"].items():
            if int(index) in used:
                continue
            port["up"] = False
            port.pop("stats", None)
            poe = port.get("poe")
            if poe and poe.get("enabled"):
                poe["status"] = "searching"


def _add_secondary(raw):
    """The secondary (redundant) network: its own two switches, SW-FOH-B and SW-STAGE-B on
    172.31.x (Dante's default secondary range), with the redundant devices' second ports.
    AMP-FILL's secondary port is not connected; MILAN-AMP-1 is a Milan device with redundancy."""
    secondary = {  # device: (secondary IP, secondary MAC, switch, port)
        "FOH-CONSOLE": ("172.31.10.10", "00:1d:c1:10:00:11", "SW-FOH-B", 1),
        "STAGEBOX-1": ("172.31.10.20", "00:1d:c1:20:00:21", "SW-STAGE-B", 1),
        "AMP-MAIN-L": ("172.31.10.31", "00:1d:c1:31:01:01", "SW-STAGE-B", 3),
        "AMP-MAIN-R": ("172.31.10.32", "00:1d:c1:31:01:02", "SW-STAGE-B", 4),
        "AMP-SUB": ("172.31.10.33", "00:1d:c1:31:01:03", "SW-STAGE-B", 5),
    }

    def ports(n):
        """`n` gigabit ports, error-free; the empty ones go down at the end."""
        return {i: {"name": "Gi1/0/%d" % i, "speed": 1000, "up": True, "in_errors": 0}
                for i in range(1, n + 1)}

    foh_b = {"ip": "172.31.10.2", "name": "SW-FOH-B", "descr": "Managed gigabit switch",
             "mac": "00:11:22:00:01:02", "ports": ports(10), "fdb": {}, "lldp": [
                 {"local_if": 9, "chassis": "00:11:22:00:01:03", "port": "Gi1/0/9",
                  "sys_name": "SW-STAGE-B", "addresses": ["172.31.10.3"]}]}
    stage_b = {"ip": "172.31.10.3", "name": "SW-STAGE-B", "descr": "Managed gigabit switch",
               "mac": "00:11:22:00:01:03", "ports": ports(10), "fdb": {}, "lldp": [
                   {"local_if": 9, "chassis": "00:11:22:00:01:02", "port": "Gi1/0/9",
                    "sys_name": "SW-FOH-B", "addresses": ["172.31.10.2"]}]}
    by_name = {"SW-FOH-B": foh_b, "SW-STAGE-B": stage_b}
    for d in raw["devices"].values():
        if d["name"] in secondary:
            ip, mac, switch, port = secondary[d["name"]]
            d["ips"].append(ip)
            raw["arp"][ip] = mac
            by_name[switch]["fdb"][mac] = port
    # The Milan amplifier's second AVB interface: the same entity, with its own MAC, on the other
    # interface.
    milan = next(e for e in raw["avb"]["entities"] if e["entity_name"] == "MILAN-AMP-1")
    raw["avb"]["entities"].append(dict(milan, mac="00:1b:92:00:01:71", interface="en1"))
    stage_b["fdb"]["00:1b:92:00:01:71"] = 7
    foh_b["fdb"][SELF_MAC_2] = 2
    for switch in (foh_b, stage_b):
        switch["fdb"].update({m: 9 for m in ("00:11:22:00:01:02", "00:11:22:00:01:03")
                              if m != switch["mac"]})
        _config(switch, "M4250-10G2F-PoE+", access={1: (1, 2, 3, 4, 5, 6, 7, 8, 10)},
                trunk={9: ()}, querier=(), poe=(125, 30))
    raw["switches"] += [foh_b, stage_b]
    raw["interfaces"].append({"name": "en1", "ip": "172.31.10.99", "netmask": "255.255.0.0",
                              "mac": SELF_MAC_2})


def large(switches=20, devices=270, shape="tree", seed=1):
    """A raw scan (for topology.build) of `switches` switches and `devices` devices.

    shape: "tree"   a core, 3 distribution switches, the rest edge switches under those
           "star"   every switch under one core
           "nolinks" no LLDP and no MAC-table hints: every switch stands alone
    """
    names = ["SW-CORE"] + ["SW-DIST-%d" % i for i in range(1, 4)] + \
        ["SW-EDGE-%02d" % i for i in range(1, switches - 3)]
    names = names[:switches]
    # MAC addresses numbered by position, and each switch's parent in the requested shape.
    macs = {n: "00:11:22:00:%02x:%02x" % (i // 256, i % 256) for i, n in enumerate(names)}
    parent = {}
    for i, n in enumerate(names[1:], 1):
        if shape == "star":
            parent[n] = "SW-CORE"
        elif shape == "tree":
            parent[n] = "SW-CORE" if n.startswith("SW-DIST") else "SW-DIST-%d" % (i % 3 + 1)
    sw = {n: {"ip": "10.255.0.%d" % (i + 2), "name": n, "descr": "Managed switch",
              "mac": macs[n], "ports": {p: {"name": "1/1/%d" % p, "speed": 1000, "up": True,
                                            "in_errors": 0} for p in range(1, 49)},
              "fdb": {}, "lldp": []} for i, n in enumerate(names)}
    # Each switch's uplink is its port 48; its parent's downlinks count down from 48.
    uplink_port = {}
    next_port = {n: 48 for n in names}
    for child, par in parent.items():
        down = next_port[par]
        next_port[par] -= 1
        uplink_port[child] = 48
        sw[par]["lldp"].append({"local_if": down, "chassis": macs[child], "port": "1/1/48",
                                "sys_name": child, "addresses": []})
        sw[child]["lldp"].append({"local_if": 48, "chassis": macs[par],
                                  "port": "1/1/%d" % down, "sys_name": par, "addresses": []})
    found = {}
    edge = [n for n in names if not n.startswith("SW-DIST")] or names
    kinds = [("AMP", "Powersoft", "X8"), ("STAGEBOX", "Yamaha", "Rio3224-D2"),
             ("PLAYBACK-PC", "Audinate", "DVS"), ("WIRELESS-RX", "Shure", "ULXD4Q")]
    # Devices distributed across the edge switches in turn; every 37th has a very long name, to
    # test how the map handles it.
    used = {n: 0 for n in names}
    for i in range(devices):
        n = edge[i % len(edge)]
        used[n] += 1
        port = used[n]
        prefix, mf, model = kinds[i % len(kinds)]
        name = "%s-%s-%03d" % (n.replace("SW-", ""), prefix, i)
        if i % 37 == 0:
            name += "-WITH-A-REALLY-LONG-DEVICE-NAME"
        mac = "00:1d:c1:%02x:%02x:%02x" % (i // 65536, (i // 256) % 256, i % 256)
        rx = _rx([("In %d" % c, "%02d@EDGE-01-STAGEBOX-001" % c) for c in range(1, 3)]) \
            if prefix == "AMP" else []
        ip = "10.%d.%d.%d" % (1 + i // 65536, (i // 256) % 256, i % 256 + 1)
        found[name.lower()] = _device(name, ip, mac, mf, model, 8, 8, rx)
        sw[n]["fdb"][mac] = port
    for n, switch in sw.items():  # Dante on VLAN 10, VLANs 10 and 20 on every uplink
        trunks = {x["local_if"]: (10, 20) for x in switch["lldp"]}
        _config(switch, "M4250-40G8XF-PoE+",
                access={10: [p for p in switch["ports"] if p not in trunks]}, trunk=trunks,
                querier=(10, 20) if n == names[0] else (), poe=(960, 4 * used[n]))
    # The demo's scan, with everything replaced but its settings.
    base = raw()
    base.update({"devices": found, "switches": list(sw.values()), "unica": {},
                 "avb": {"entities": [], "errors": []}, "mdns_hosts": {}, "arp": {},
                 "interfaces": [], "names": {}, "clock": {"leaders": [], "followers": {}}})
    _empty_ports_down(base["switches"])
    return base


# A full PA system on L-Acoustics amplifiers (Milan), on primary and secondary networks: the
# FOH drive rack, the amp racks on stage left and stage right (joined by the cross-stage), and
# a delay rack. Seen from FOH. The amplifiers' names follow no company's convention: their
# cable colors are set by hand.
PA_SYSTEM = {
    "name": "PA system (L-Acoustics)",
    "switches": [
        {"name": "FOH-DRIVE-PRI", "devices": [
            {"name": "FOH-CONSOLE", "mf": "DiGiCo", "model": "SD12", "protocol": "dante"},
            {"name": "P1-FOH-1", "mf": "L-Acoustics", "model": "P1", "protocol": "milan"},
            {"name": "P1-FOH-2", "mf": "L-Acoustics", "model": "P1", "protocol": "milan"}]},
        {"name": "SL-AMP-PRI", "parent": "FOH-DRIVE-PRI", "devices": [
            {"name": "LA12X SL %d" % n, "mf": "L-Acoustics", "model": "LA12X",
             "protocol": "milan", "source": "P1-FOH-1"} for n in range(1, 7)] + [
            {"name": "LA7.16i SL FF", "mf": "L-Acoustics", "model": "LA7.16i",
             "protocol": "milan", "source": "P1-FOH-1"}]},
        {"name": "SR-AMP-PRI", "parent": "SL-AMP-PRI", "devices": [
            {"name": "LA12X SR %d" % n, "mf": "L-Acoustics", "model": "LA12X",
             "protocol": "milan", "source": "P1-FOH-2"} for n in range(1, 7)] + [
            {"name": "LA7.16i SR FF", "mf": "L-Acoustics", "model": "LA7.16i",
             "protocol": "milan", "source": "P1-FOH-2"}]},
        {"name": "DELAY-RACK-PRI", "parent": "SL-AMP-PRI", "devices": [
            {"name": "LA4X DELAY %d" % n, "mf": "L-Acoustics", "model": "LA4X",
             "protocol": "milan", "source": "P1-FOH-1"} for n in range(1, 3)]},
    ],
    # Each switch has a twin on the secondary network (-PRI becomes -SEC); every device is on
    # both, except these.
    "secondary": True,
    "not_on_secondary": ["LA12X SR 3"],
}


# The PA demo's amplifiers, as if their cable colors had been set by hand (Set Cable Tape…):
# Milan amplifiers' names follow no naming profile. LA4X DELAY 2 is left unset.
PA_TAPES = {
    **{"LA12X %s %d" % (side, n): tape for side in ("SL", "SR") for n, tape in (
        (1, {"tape": ["brown"], "label": "BRN 1&2"}),
        (2, {"tape": ["brown"], "label": "BRN 3&4"}),
        (3, {"tape": ["red"], "label": "RED 1&2"}),
        (4, {"tape": ["red"], "label": "RED 3&4"}),
        (5, {"tape": ["brown", "red"], "label": "SUB 1&2"}),
        (6, {"tape": ["orange", "yellow"], "label": "SUB 3&4"}))},
    "LA7.16i SL FF": {"tape": ["brown"], "label": "BRN"},
    "LA7.16i SR FF": {"tape": ["brown"], "label": "BRN"},
    "LA4X DELAY 1": {"tape": ["brown"], "label": "BRN 1&2"},
}


def raw_for(which):
    """The demo `which` names: True or "show" (the show network), "pa" (PA_SYSTEM), "laptop"
    (one computer on two cards, see laptop), "comms" (every intercom system, see comms), or the
    path of a JSON file describing a PA system
    (see pa_system)."""
    if which in (True, "show", "", None):
        return raw()
    if which == "pa":
        return pa_system(PA_SYSTEM)
    if which == "laptop":
        return laptop()
    if which == "comms":
        return comms()
    import json
    with open(which) as f:
        return pa_system(json.load(f))


LAPTOP_VLANS = {1: "default", 30: "DANTE", 100: "MANAGEMENT"}


def laptop():
    """A raw scan (for topology.build) of a small system seen from a laptop on two cards, as on
    a real job:

    - en5 on the Dante VLAN (30), with its address from a travel router (GL.iNet), which is
      that network's router and DHCP server but not the laptop's only gateway;
    - en6 on the management VLAN (100), on a management port that is a trunk (VLAN 100
      untagged, VLAN 30 tagged);
    - Dante Virtual Soundcard on the laptop, on en5 (its Dante ID has en5's MAC), its name
      answering only at en6's address, its heartbeats coming back over the laptop's loopback;
    - a Netgear M4250 read at its management address, heard over LLDP on en6 and over CDP
      alone on en5 (its hostname and its OOB port's factory address, 192.168.0.239): one
      switch on the map;
    - a Powersoft amplifier in standby, the clock leader, with no transmit channels (its
      sample rate read over Dante control);
    - a Yamaha Rio named by its Unit ID ("Y001-…");
    - a button known only from the switch's MAC table (no address), and a phone with a
      private (random) MAC on the router's Wi-Fi."""
    en5 = {"name": "en5", "ip": "10.30.0.50", "netmask": "255.255.0.0",
           "mac": "a4:83:e7:00:05:50"}
    en6 = {"name": "en6", "ip": "10.100.0.50", "netmask": "255.255.255.0",
           "mac": "a4:83:e7:00:06:50"}
    switch_mac, oob_mac = "28:94:01:00:01:2e", "28:94:01:00:01:2f"
    router_mac, phone_mac, button_mac = "94:83:c4:00:30:01", "7e:ec:6e:00:01:79", \
        "d8:80:39:00:00:42"
    amp_mac, rio_mac = "00:1d:c1:31:01:01", "00:1d:c1:21:01:01"
    devices = {
        "amp-1.local": _device("AMP-1", "10.30.0.31", amp_mac, "Powersoft", "X4L", 0, 4,
                               _rx([("In 1", "01@LAPTOP"), ("In 2", "02@LAPTOP"),
                                    ("In 3", "01@Y001-Yamaha-Rio1608-D2-0a1b2c"),
                                    ("In 4", None)])),
        "y001-yamaha-rio1608-d2-0a1b2c.local": _device(
            "Y001-Yamaha-Rio1608-D2-0a1b2c", "10.30.0.21", rio_mac, "Yamaha", "Rio1608-D2",
            16, 8),
    }
    # Dante Virtual Soundcard: its Dante ID is en5's MAC; its name answers at en6's address.
    dvs = _device("LAPTOP", en6["ip"], en5["mac"], "Audinate", "Dante Virtual Soundcard",
                  32, 32)
    dvs["host"] = "Laptop.local"
    devices["laptop.local"] = dvs

    def ports(n):
        return {i: {"name": "Port %d" % i, "speed": 1000, "up": True, "in_errors": 0}
                for i in range(1, n + 1)}
    switch = {
        "ip": "10.100.0.2", "name": "SW-SHOW", "descr": "M4250-10G2F-PoE+",
        "mac": switch_mac, "ports": ports(10), "lldp": [],
        "fdb": {amp_mac: 1, button_mac: 2, router_mac: 3, phone_mac: 3, en5["mac"]: 4,
                en6["mac"]: 5, rio_mac: 6},
    }
    _config(switch, "M4250-10G2F-PoE+", access={30: (1, 2, 3, 4, 6, 7, 8)},
            trunk={5: (30,), 9: (30,), 10: (30,)}, querier=(30,), poe=(125, 31),
            native=100, names=LAPTOP_VLANS, igmp_vlans=(30,))
    switch["ports"][5]["alias"] = "Management"
    clock = {
        "leaders": [{"version": 1, "domain": "_DFLT", "mac": amp_mac, "ip": "10.30.0.31",
                     "grandmaster": amp_mac, "boundary": False, "preferred": True,
                     "stratum": 2, "steps_removed": 0}],
        "followers": {mac: {"version": 1, "domain": "_DFLT", "ip": None}
                      for mac in (rio_mac, en5["mac"])},
    }
    now = time.time()
    raw = {"interface": "%s, %s" % (en5["ip"], en6["ip"]), "started": now, "finished": now,
           "devices": devices, "interfaces": [en5, en6], "own": [en5, en6],
           "unica": {"10.30.0.31": {"model": "X4L", "firmware": "1.6.2", "serial": "X4L00031",
                                    "standby": True}},
           "switches": [switch], "clock": clock, "avb": {"entities": [], "errors": []},
           "arp": {"10.30.0.1": router_mac, "10.30.0.179": phone_mac, "10.30.0.31": amp_mac,
                   "10.30.0.21": rio_mac, "10.100.0.2": switch_mac,
                   "192.168.0.239": oob_mac},
           "arp_cards": {"10.30.0.1": "en5", "10.30.0.179": "en5", "10.30.0.31": "en5",
                         "10.30.0.21": "en5", "10.100.0.2": "en6", "192.168.0.239": "en5"},
           "mdns_hosts": {"stage-iphone.local": {
               "host": "Stage-iPhone.local", "ips": ["10.30.0.179"],
               "services": ["_companion-link", "_asquic"], "names": ["Stage-iPhone"]}},
           "names": {"10.30.0.1": "GL-MT3000.lan"},
           # The laptop's default route goes out en6; en5's router and DHCP server is the
           # travel router.
           "gateways": ["10.30.0.1"], "dhcp_servers": ["10.30.0.1"],
           "heartbeat": [en6["ip"]],  # (its own heartbeats, back over its loopback)
           "neighbors": {
               "en6": {"protocol": "LLDP", "name": "SW-SHOW", "port": "0/5",
                       "address": "10.100.0.2", "addresses": ["10.100.0.2"],
                       "chassis_mac": switch_mac},
               "en5": {"protocol": "CDP", "name": "SW-SHOW-HOST", "port": "0/4",
                       "address": "192.168.0.239", "addresses": ["192.168.0.239"]}},
           "switch_errors": {"192.168.0.239": "no answer at 192.168.0.239"},
           "gear": {}, "upnp": {}, "netbios": {}}
    _empty_ports_down(raw["switches"])
    return raw


def pa_system(spec):
    """A raw scan (for topology.build) of the PA system `spec` describes:

        {"name": ...,
         "switches": [{"name": "SL-AMP-PRI", "parent": "FOH-DRIVE-PRI" (none for the first),
                       "devices": [{"name", "mf", "model", "protocol": "dante" or "milan",
                                    "source": the device it receives from (same protocol),
                                    optional}]}],
         "secondary": true (each switch has a twin, -PRI becoming -SEC, with every device on
                      both networks),
         "not_on_secondary": [device names whose secondary link is not connected]}

    The first switch is at FOH, with this computer on it; the switches form a tree, each
    joined to its parent over LLDP. The first Dante device leads the Dante clock."""
    now = time.time()
    raw = raw_for(True)  # the show network's settings, with everything else replaced
    raw.update({"devices": {}, "switches": [], "unica": {}, "mdns_hosts": {}, "names": {},
                "gateways": [], "arp": {}, "avb": {"entities": [], "errors": []},
                "clock": {"leaders": [], "followers": {}}, "started": now, "finished": now,
                "interface": "192.168.10.99",
                "interfaces": [{"name": "en0", "ip": "192.168.10.99",
                                "netmask": "255.255.255.0", "mac": SELF_MAC}]})
    switches = spec["switches"]
    networks = [("", "192.168.10", "00:11:22:00:00:", SELF_MAC)]
    if spec.get("secondary"):
        networks.append(("SEC", "172.31.10", "00:11:22:00:01:", SELF_MAC_2))
        raw["interfaces"].append({"name": "en1", "ip": "172.31.10.99",
                                  "netmask": "255.255.0.0", "mac": SELF_MAC_2})
    missing = set(spec.get("not_on_secondary") or ())
    number = 0  # each device's number, for its addresses
    placed = []  # (device, its number)
    for sw in switches:
        for d in sw.get("devices") or ():
            number += 1
            placed.append((sw["name"], d, number))
    numbers = {d["name"]: n for _, d, n in placed}
    # A device someone receives from sends a stream (Milan) or eight channels (Dante).
    sources = {d.get("source") for _, d, _ in placed}
    for net, (suffix, subnet, mac_prefix, self_mac) in enumerate(networks):
        def name_of(name):
            """The switch's name on this network."""
            return name.replace("-PRI", "-" + suffix) if suffix else name
        found = {}
        for i, sw in enumerate(switches):
            found[sw["name"]] = {
                "ip": "%s.%d" % (subnet, 2 + i), "name": name_of(sw["name"]),
                "descr": "Managed gigabit switch", "mac": mac_prefix + "%02x" % (2 + i),
                "ports": {p: {"name": "Gi1/0/%d" % p, "speed": 1000, "up": True,
                              "in_errors": 0} for p in range(1, 25)},
                "fdb": {}, "lldp": []}
        # Devices on ports 1 upward; switch links counting down from port 24 (the uplink).
        where = {}  # MAC → switch name (the spec's)
        used = {n: 0 for n in found}
        for sw_name, d, n in placed:
            if net and d["name"] in missing:
                continue
            vendor = "00:1b:92" if d.get("protocol") == "milan" else "00:1d:c1"
            mac = "%s:%02x:%02x:%02x" % (vendor, 0x50 + net, n // 256, n % 256)
            used[sw_name] += 1
            found[sw_name]["fdb"][mac] = used[sw_name]
            where[mac] = sw_name
            ip = "%s.%d" % (subnet, 20 + n)
            raw["arp"][ip] = mac
            if d.get("protocol") == "milan":
                entity_id = "001b92fffe%06x" % n
                if net == 0:
                    rx = [_bound(0, "001b92fffe%06x" % numbers[d["source"]], 0)] \
                        if d.get("source") in numbers else []
                    raw["avb"]["entities"].append(_entity(
                        "001122fffe000002", "00:11:22:00:00:02", "PA", entity_id, mac,
                        d["name"], 1 if d["name"] in sources else 0, 1, True, rx,
                        vendor=d.get("mf"), model=d.get("model"),
                        redundant=bool(spec.get("secondary"))))
                else:
                    first = next(e for e in raw["avb"]["entities"]
                                 if e["entity_id"] == entity_id)
                    raw["avb"]["entities"].append(dict(first, mac=mac, interface="en1"))
            elif net == 0:
                rx = _rx([("In %d" % c, "%02d@%s" % (c, d["source"])) for c in range(1, 5)]) \
                    if d.get("source") else ()
                device = _device(d["name"], ip, mac, d.get("mf") or "Audinate",
                                 d.get("model") or "Dante device", 8, 8, rx)
                raw["devices"][d["name"].lower().replace(" ", "-") + ".local"] = device
                if not raw["clock"]["leaders"]:
                    raw["clock"]["leaders"].append({
                        "version": 1, "domain": "_DFLT", "mac": mac, "ip": ip,
                        "grandmaster": mac, "boundary": False, "preferred": True,
                        "stratum": 2, "steps_removed": 0})
                else:
                    raw["clock"]["followers"][mac] = {"version": 1, "domain": "_DFLT",
                                                      "ip": None}
            else:
                device = next(v for v in raw["devices"].values() if v["name"] == d["name"])
                device["ips"].append(ip)
        first = switches[0]["name"]
        used[first] += 1
        found[first]["fdb"][self_mac] = used[first]
        where[self_mac] = first
        # The tree: each switch's uplink (port 24) to its parent, on the parent's next port
        # down from 23.
        down = {n: 23 for n in found}
        uplink = {}  # switch → (its port, parent, parent's port)
        for sw in switches[1:]:
            parent = sw["parent"]
            uplink[sw["name"]] = (24, parent, down[parent])
            down[parent] -= 1
        for child, (port, parent, parent_port) in uplink.items():
            c, p = found[child], found[parent]
            p["lldp"].append({"local_if": parent_port, "chassis": c["mac"],
                              "port": "Gi1/0/%d" % port, "sys_name": c["name"],
                              "addresses": [c["ip"]]})
            c["lldp"].append({"local_if": port, "chassis": p["mac"],
                              "port": "Gi1/0/%d" % parent_port, "sys_name": p["name"],
                              "addresses": [p["ip"]]})
        for sw in found.values():
            where[sw["mac"]] = next(n for n, v in found.items() if v is sw)
        # Each switch learns every other MAC on the port towards it (along the tree).
        neighbors = {n: {} for n in found}  # switch → {neighbor: its port to it}
        for child, (port, parent, parent_port) in uplink.items():
            neighbors[child][parent] = port
            neighbors[parent][child] = parent_port

        def towards(start, goal):
            """The port on `start` that leads to switch `goal`."""
            seen, queue = {start}, [(start, None)]
            while queue:
                here, first_port = queue.pop(0)
                if here == goal:
                    return first_port
                for nxt, port in neighbors[here].items():
                    if nxt not in seen:
                        seen.add(nxt)
                        queue.append((nxt, first_port or port))
            return None
        for name, sw in found.items():
            for mac, home in where.items():
                if home != name and mac not in sw["fdb"]:
                    port = towards(name, home)
                    if port:
                        sw["fdb"][mac] = port
            trunks = {x["local_if"]: (10,) for x in sw["lldp"]}
            _config(sw, "M4250-26G4XF-PoE+",
                    access={10: [p for p in sw["ports"] if p not in trunks]}, trunk=trunks,
                    querier=(10,) if name == first else (), poe=(480, 6 * used[name]))
            sw["info"]["location"] = name.replace("-PRI", "").replace("-", " ").title()
            raw["switches"].append(sw)
    _empty_ports_down(raw["switches"])
    return raw
