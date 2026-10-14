"""A made-up show network, to try the view without any hardware: python -m dante_mapper --demo

It goes through the same build() as a real scan, so it doubles as a test of the merge.
"""

import time

from .arc import SUBSCRIPTION_STATUS


def _rx(names_and_sources, status=0x0009):
    channels = []
    for number, (name, source) in enumerate(names_and_sources, 1):
        if source:
            tx_channel, _, tx_device = source.partition("@")
            this_status = status
            if tx_device.endswith("!"):
                tx_device, this_status = tx_device[:-1], 0x0001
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


def _device(name, ip, mac, mf, model, tx, rx, rx_channels=(), rate=48000):
    dante_id = mac.replace(":", "")
    dante_id = dante_id[:6] + "fffe" + dante_id[6:]
    return {
        "host": name + ".local",
        "name": name,
        "ips": [ip],
        "services": {
            "arc": {"port": 4440, "txt": {"mf": mf, "model": model, "arcp_vers": "2.7.41"}},
            "cmc": {"port": 8800, "txt": {"id": dante_id, "process": "0"}},
            "chan": {"port": 4455, "txt": {"rate": str(rate), "latency_ns": "1000000"}},
        },
        "tx_channels": ["%02d" % (i + 1) for i in range(min(tx, 8))],
        "arc": {"arc_name": name, "tx_count": tx, "rx_count": rx,
                "rx_channels": list(rx_channels), "errors": []},
    }


def raw():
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
            _rx([("Out %d" % i, "MON%d@FOH-CONSOLE" % i) for i in range(1, 5)])),
        "record-pc.local": _device(
            "RECORD-PC", "192.168.10.50", "00:1d:c1:50:00:50", "Audinate", "DVS", 64, 64,
            _rx([("%02d" % i, "%02d@STAGEBOX-1" % i) for i in range(1, 33)], status=0x000A)),
        "talkback.local": _device(
            "TALKBACK", "192.168.10.60", "00:1d:c1:60:00:60", "Audinate", "AVIO USB", 2, 2,
            rate=44100),
    }
    for name, device in amps:
        devices[name.lower() + ".local"] = device

    def ports(n, speed=1000, slow=()):
        return {i: {"name": "Gi1/0/%d" % i, "speed": 100 if i in slow else speed, "up": True,
                    "in_errors": 0} for i in range(1, n + 1)}

    foh = {
        "ip": "192.168.10.2", "name": "SW-FOH", "descr": "Managed gigabit switch",
        "mac": "00:11:22:00:00:02", "ports": ports(10, slow=(5,)), "fdb": {
            "00:1d:c1:10:00:10": 1, "00:1d:c1:50:00:50": 5, "00:1d:c1:60:00:60": 10,
            "00:1d:c1:20:00:20": 9, "00:1d:c1:31:00:01": 9, "00:1d:c1:31:00:02": 9,
            "00:1d:c1:31:00:03": 9, "00:1d:c1:31:00:04": 9, "00:11:22:00:00:03": 9,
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
        },
        "lldp": [{"local_if": 9, "chassis": "00:11:22:00:00:02", "port": "Gi1/0/9",
                  "sys_name": "SW-FOH", "addresses": ["192.168.10.2"]}],
    }
    stage["ports"][6]["in_errors"] = 1342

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
    clock = {
        "leaders": [{"version": 1, "domain": "_DFLT", "mac": "00:1d:c1:10:00:10",
                     "ip": "192.168.10.10", "grandmaster": "00:1d:c1:10:00:10",
                     "boundary": False, "preferred": True, "stratum": 2, "steps_removed": 0}],
        "followers": {mac: {"version": 1, "domain": "_DFLT", "ip": None} for mac in (
            "00:1d:c1:20:00:20", "00:1d:c1:31:00:01", "00:1d:c1:31:00:02", "00:1d:c1:31:00:03",
            "00:1d:c1:31:00:04", "00:1d:c1:50:00:50", "00:1d:c1:60:00:60")},
    }
    now = time.time()
    return {"interface": "192.168.10.99", "started": now, "finished": now, "devices": devices,
            "unica": unica, "switches": [foh, stage], "switch_errors": {}, "clock": clock,
            "arp": {}}
