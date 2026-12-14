"""Offline mode: design a system, or change one, with no network (Dante Controller's and Milan
Manager's offline mode).

A design is an ordinary map (as topology.build produces it, saved as JSON in a .nmdesign file;
a saved map is a .nmmap file; older ones are .json): its routing is
edited in the same way as the live network's (routes.apply), and devices not yet on the network
are added as virtual devices. Back online, compare() sets the design against the scanned
network: which devices are missing, extra or a different model, and which changes would make
the network's routing match the design's.
"""

import hashlib
import re
import time

from . import catalog, routes, topology

PROTOCOLS = ("Dante", "Milan", "AVB")
MAP_EXTENSION = ".nmmap"  # a saved map (File → Save Map)
DESIGN_EXTENSION = ".nmdesign"  # an offline design (File → Save as Offline Design)


def file_kind(data):
    """What a file's JSON is: "design" (an offline design), "map" (a saved map), "scan" (a
    scan's raw results, built into a map when opened), "routing" (a routing file: only the
    connections), or None (something else: a company profile, a station dump)."""
    if not isinstance(data, dict):
        return None
    if data.get("app") == "network-mapper-routing":
        return "routing"
    if isinstance(data.get("devices"), list) and "issues" in data:
        return "design" if data.get("offline") else "map"
    if isinstance(data.get("devices"), dict) and "interfaces" in data:
        return "scan"
    return None


def empty_design():
    """An empty design."""
    model = topology.build({"devices": {}, "switches": [], "interfaces": []})
    model["generated"] = time.time()
    model["offline"] = True
    return model


def as_design(model, now=None):
    """The live network as an offline design: everything on the map (devices, their routing,
    the switches' settings, the intercom readings), marked as a design taken from the network
    at its scan time, to open and edit with no network."""
    import copy
    design = copy.deepcopy(model)
    design.pop("partial", None)
    design["offline"] = True
    design["design_from"] = model.get("generated")
    from . import resolve
    design["base"] = resolve.snapshot(model)  # (the network then: the three-way merge's base)
    design["generated"] = now if now is not None else time.time()
    return design


def _virtual_mac(name):
    """A locally administered MAC (02:…) derived from the name, so that labels and groups (which
    are stored by MAC) also work for a virtual device."""
    digest = hashlib.sha1(name.lower().encode()).hexdigest()
    return "02:" + ":".join(digest[i:i + 2] for i in range(0, 10, 2))


def _slug(text):
    """A name made safe for an id: lower case, with each run of other characters replaced by "-"."""
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "device"


def add_device(model, name, protocol="Dante", maker=None, model_name=None, tx=0, rx=0,
               switch=None, port=None):
    """Add a virtual device to a design, and return it. `tx` and `rx` count Dante channels or
    AVB streams; `switch` (an id on the map) and `port` (a number) give its switch port."""
    name = (name or "").strip()
    if not name:
        raise ValueError("A device needs a name.")
    if any(routes.dante_name(d).lower() == name.lower() for d in model["devices"]):
        raise ValueError("A device named %s already exists." % name)
    if protocol not in PROTOCOLS:
        raise ValueError("The protocol must be one of %s." % ", ".join(PROTOCOLS))
    tx, rx = max(0, int(tx)), max(0, int(rx))
    mac = _virtual_mac(name)
    used = {d["id"] for d in model["devices"]}
    device_id = "virtual-" + _slug(name)
    while device_id in used:
        device_id += "-2"
    device = {
        "id": device_id, "name": name, "host": None, "ips": [], "macs": [mac],
        "manufacturer": maker or None, "model": model_name or None, "sample_rate": None,
        "latency_ms": None, "tx_count": tx, "rx_count": rx, "tx_channels": [],
        "rx_channels": [], "attachments": [], "clock": None, "unica": None, "avb": None,
        "errors": [], "protocols": [protocol], "services": [], "dante": protocol == "Dante",
        "kind": "dante" if protocol == "Dante" else "avb", "networks": ["primary"],
        "identify": [], "virtual": True,
    }
    if protocol == "Dante":
        device["tx_channels"] = ["%02d" % i for i in range(1, tx + 1)]
        device["rx_channels"] = [
            {"number": i, "name": "%02d" % i, "tx_channel": None, "tx_device": None,
             "self": False, "status": 0, "severity": "none", "status_text": "Not subscribed",
             "transport": None} for i in range(1, rx + 1)]
    else:
        device["avb"] = {
            "entity_id": mac.replace(":", "")[:6] + "fffe" + mac.replace(":", "")[6:],
            "entity_model_id": None, "interface": None, "mac": mac, "talker_streams": tx,
            "listener_streams": rx, "interfaces": [],
            "milan": {"certification": None, "redundancy": False} if protocol == "Milan"
            else None}
    if switch:
        sw = next((s for s in model["switches"] if s["id"] == switch), None)
        if sw is None:
            raise ValueError("That switch is not on the map.")
        port = int(port) if port else None
        info = (sw.get("ports") or {}).get(str(port)) or {}
        device["attachments"] = [{
            "switch": sw["id"], "if": port, "port": info.get("name") or (
                "Port %d" % port if port else ""), "speed": None, "up": True, "in_errors": 0,
            "mac": mac, "network": sw.get("network") or "primary", "vlan": None, "tagged": [],
            "mode": "access"}]
        device["networks"] = [sw.get("network") or "primary"]
    kind, product = catalog.identify(device)
    if kind:
        device["role"] = kind
    if product:
        device["model"] = product
    model["devices"].append(device)
    return device


def remove_device(model, device_id):
    """Remove a device from a design, with its flows and other devices' subscriptions to it."""
    device = next((d for d in model["devices"] if d["id"] == device_id), None)
    if device is None:
        return False
    model["devices"].remove(device)
    model["flows"] = [f for f in model["flows"] if device_id not in (f["rx"], f["tx"])]
    name = routes.dante_name(device)
    for d in model["devices"]:
        for channel in d.get("rx_channels") or []:
            if channel.get("tx_device") == name:
                channel.update(tx_channel=None, tx_device=None, self=False, status=0,
                               severity="none", status_text="Not subscribed", transport=None)
    model["issues"] = [i for i in model["issues"] if i.get("device") != device_id]
    return True


def _audio(model):
    """The design's (or map's) audio devices, by their network name in lower case."""
    return {routes.dante_name(d).lower(): d for d in model["devices"]
            if d.get("dante") or d.get("avb") or d.get("kind") in topology.AUDIO_KINDS}


def _what(device):
    """"Yamaha CL5": a device's maker and model, whichever are known."""
    return " ".join(x for x in (device.get("manufacturer"), device.get("model")) if x)


def compare(design, live):
    """The design compared with the scanned network: {"missing": names in the design but not on
    the network, "extra": audio devices on the network but not in the design, "different":
    ["NAME: design's model, network's model"], "routing": the changes that make the network's
    routing match the design's (as routes.changes_to_load), "unroutable": routes the network
    cannot accept (because a device is missing)}."""
    want, have = _audio(design), _audio(live)
    different = []
    for key in sorted(set(want) & set(have)):
        a, b = want[key], have[key]
        if a.get("model") and b.get("model") and a["model"].lower() != b["model"].lower():
            different.append("%s: %s in the design, %s on the network" % (
                b["name"], _what(a), _what(b)))
        elif bool(a.get("dante")) != bool(b.get("dante")):
            different.append("%s: %s in the design, %s on the network" % (
                b["name"], "/".join(a.get("protocols") or []) or "?",
                "/".join(b.get("protocols") or []) or "?"))
    todo, unroutable = routes.changes_to_load(live, routes.snapshot(design))
    return {"missing": sorted(want[k]["name"] for k in set(want) - set(have)),
            "extra": sorted(have[k]["name"] for k in set(have) - set(want)),
            "different": different, "routing": todo, "unroutable": unroutable}


def summary(result):
    """compare()'s result as lines of text."""
    lines = []
    if result["missing"]:
        lines.append("Not on the network: " + ", ".join(result["missing"]))
    if result["extra"]:
        lines.append("On the network, not in the design: " + ", ".join(result["extra"]))
    lines += result["different"]
    connect = sum(1 for change in result["routing"] if change[4])
    clear = len(result["routing"]) - connect
    if result["routing"]:
        lines.append("Routing: %d to connect, %d to clear" % (connect, clear))
    if result["unroutable"]:
        lines.append("Routes the network cannot accept yet (a device is missing): %d"
                     % len(result["unroutable"]))
    return lines or ["The network matches the design."]
