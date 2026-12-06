"""Offline and online: the design and the network compared as a three-way merge.

A design carries a base: the network as it was when the design was taken from it (Save as
Offline Design, Work Offline). Each value is then compared three ways: the design (offline),
the network now (online) and the base.

    changed offline   offline differs from the base, online does not: Push by default
    changed online    online differs from the base, offline does not: Pull by default
    conflict          both differ from the base, and from each other: no default
    unchanged         offline and online agree: shown only on request

A design with no base (an older file, a new design) has every difference as a conflict.

Push: offline → online (sent to the network). Pull: online → offline (written into the design).
Routing, Dante device settings and Clear-Com intercom settings (roles, keys, port channels:
intercomedit.py) can be pushed; switch settings can only be pulled (their control is not in the
app yet).

Pages: Devices (each offline device and the online device it is, by name, else MAC, else the
user's choice), Routing, Device Settings, Switch Settings, Intercom Settings."""

import copy

from . import intercomedit, routes, topology

PAGES = ("Devices", "Routing", "Device Settings", "Switch Settings", "Intercom Settings")


# --- the values compared ------------------------------------------------------------------------
def _key(device):
    return routes.dante_name(device).lower()


def audio(model):
    """The devices compared: Dante, AVB, audio kinds and intercom, by network name in lower
    case."""
    return {_key(d): d for d in (model or {}).get("devices") or []
            if d.get("dante") or d.get("avb") or d.get("kind") in topology.AUDIO_KINDS or
            d.get("comms")}


def _rate(value):
    return "%g kHz" % (value / 1000.0) if isinstance(value, (int, float)) and value else ""


def _on(value):
    return "" if value is None else ("On" if value else "Off")


def device_settings(d):
    """{label: (text, value, push)}: a device's settings. `push`: (method, args) for
    dantesettings.DeviceSettings, or None when it cannot be sent."""
    out = {}
    name = routes.dante_name(d)
    out["Name"] = (name, name, ("rename", (name,)) if d.get("dante") else None)
    if d.get("sample_rate"):
        out["Sample Rate"] = (_rate(d["sample_rate"]), d["sample_rate"],
                              ("set_sample_rate", (d["sample_rate"],)) if d.get("dante")
                              else None)
    if d.get("encoding"):
        out["Encoding"] = ("%s bit" % d["encoding"], d["encoding"],
                           ("set_encoding", (d["encoding"],)) if d.get("dante") else None)
    if d.get("latency_ms"):
        out["Latency"] = ("%g ms" % d["latency_ms"], d["latency_ms"],
                          ("set_latency", (d["latency_ms"],)) if d.get("dante") else None)
    if d.get("aes67") is not None:
        out["AES67"] = (_on(d["aes67"]), d["aes67"],
                        ("set_aes67", (bool(d["aes67"]),)) if d.get("dante") else None)
    if d.get("preferred_leader") is not None:
        out["Preferred Leader"] = (_on(d["preferred_leader"]), d["preferred_leader"],
                                   ("set_preferred_leader", (bool(d["preferred_leader"]),))
                                   if d.get("dante") else None)
    for i, ch in enumerate(d.get("tx_channels") or []):
        out["Tx Channel %02d" % (i + 1)] = (ch, ch, ("rename_channel", ("tx", i + 1, ch))
                                            if d.get("dante") else None)
    for ch in d.get("rx_channels") or []:
        if isinstance(ch, dict) and ch.get("number"):
            out["Rx Channel %02d" % ch["number"]] = (
                ch.get("name") or "", ch.get("name") or "",
                ("rename_channel", ("rx", ch["number"], ch.get("name") or ""))
                if d.get("dante") else None)
    return out


def device_routing(model, d):
    """{receive channel: source text}: what each of a device's receive channels takes
    ("TX-DEVICE 07", or "" when nothing)."""
    out = {}
    for ch in d.get("rx_channels") or []:
        if isinstance(ch, dict) and ch.get("name"):
            out[ch["name"]] = ("%s %s" % (ch["tx_device"], ch["tx_channel"])
                               if ch.get("tx_device") and ch.get("tx_channel") else "")
    names = {x["id"]: routes.dante_name(x) for x in model.get("devices") or []}
    for flow in model.get("flows") or []:
        if flow.get("rx") != d["id"]:
            continue
        for ch in flow.get("channels") or []:
            out[ch["rx"]] = "%s %s" % (names.get(flow["tx"], "?"), ch["tx"])
    return out


def switch_settings(sw):
    """{label: (text, value)}: a switch's settings (pulled only)."""
    out = {}
    for index, port in sorted((sw.get("ports") or {}).items(), key=lambda kv: int(kv[0])
                              if str(kv[0]).isdigit() else 10 ** 6):
        name = port.get("name") or "Port %s" % index
        native = topology.native_vlan(port)
        if native is not None:
            out["%s VLAN" % name] = (str(native), native)
        if port.get("tagged"):
            text = ", ".join(str(v) for v in port["tagged"])
            out["%s Tagged" % name] = (text, list(port["tagged"]))
        poe = port.get("poe") or {}
        if poe.get("enabled") is not None:
            out["%s PoE" % name] = (_on(poe["enabled"]), poe["enabled"])
    for vid, vlan in sorted((sw.get("vlans") or {}).items(), key=lambda kv: int(kv[0])
                            if str(kv[0]).isdigit() else 10 ** 6):
        out["VLAN %s Name" % vid] = (vlan.get("name") or "", vlan.get("name") or "")
        igmp = vlan.get("igmp") or {}
        if igmp:
            out["VLAN %s IGMP Snooping" % vid] = (_on(igmp.get("snooping")),
                                                  igmp.get("snooping"))
            out["VLAN %s IGMP Querier" % vid] = (_on(igmp.get("querier")),
                                                 igmp.get("querier"))
    return out


def intercom_settings(d):
    """{label: (text, value)}: an intercom device's settings (those that can be changed as
    intercomedit names them)."""
    c = d.get("comms") or {}
    changeable = {label: (text, text) for label, (_, text, _) in
                  intercomedit.values(c).items()}
    if c.get("system") == "ccm":
        return changeable
    out = {}
    for bp in c.get("beltpacks") or []:
        if isinstance(bp, dict) and bp.get("label"):
            out["%s Role" % bp["label"]] = (bp.get("role") or "", bp.get("role") or "")
    for role in c.get("roles") or []:
        if not isinstance(role, dict):
            continue
        for i, key in enumerate(role.get("keys") or []):
            channel = key.get("channel") or key.get("label") if isinstance(key, dict) else key
            out["%s Key %d" % (role.get("label") or role.get("id"), i + 1)] = (
                str(channel or ""), channel)
    for ch in c.get("channels") or []:
        if isinstance(ch, dict) and ch.get("id") is not None:
            out["Channel %s Name" % ch["id"]] = (ch.get("label") or "", ch.get("label") or "")
    for port in c.get("ports") or []:
        keys = port.get("keys") if isinstance(port, dict) else None
        if port.get("label") and isinstance(keys, list):
            for i, key in enumerate(port["keys"]):
                text = key.get("label") if isinstance(key, dict) else str(key)
                out["%s Key %d" % (port["label"], i + 1)] = (text or "", text)
    out.update(changeable)  # (Riedel crosspoints, Green-GO listen and levels)
    return out


def snapshot(model):
    """The values a design is compared on, to keep as its base: {"devices": {key: {label:
    text}}, "routing": {key: {channel: source}}, "switches": {key: {label: text}},
    "intercom": {key: {label: text}}, "names": [device keys]}."""
    model = model or {}
    found = audio(model)
    return {
        "devices": {k: {lab: v[0] for lab, v in device_settings(d).items()}
                    for k, d in found.items()},
        "routing": {k: device_routing(model, d) for k, d in found.items()},
        "switches": {_switch_key(s): {lab: v[0] for lab, v in switch_settings(s).items()}
                     for s in model.get("switches") or []},
        "intercom": {k: {lab: v[0] for lab, v in intercom_settings(d).items()}
                     for k, d in found.items() if d.get("comms")},
        "names": sorted(found)}


def _switch_key(sw):
    return (sw.get("mac") or sw.get("ip") or sw.get("name") or "").lower()


# --- matching -----------------------------------------------------------------------------------
def match(design, live, chosen=None):
    """Each offline device and the online device it is: [{"offline": device or None,
    "online": device or None, "how": "name" | "mac" | "chosen" | None}]. `chosen`: {offline
    key: online key or None} set by the user."""
    chosen = chosen or {}
    want, have = audio(design), audio(live)
    by_mac = {}
    for k, d in have.items():
        for mac in d.get("macs") or []:
            by_mac.setdefault(mac.lower(), k)
    # The user's choices first: they win over a match by name or MAC.
    used = {v for v in chosen.values() if v in have}
    found = {k: (v if v in have else None, "chosen" if v in have else None)
             for k, v in chosen.items() if k in want}
    for k, d in sorted(want.items()):
        if k in found:
            continue
        if k in have and k not in used:
            other, how = k, "name"
        else:
            other = next((by_mac[m.lower()] for m in d.get("macs") or []
                          if m.lower() in by_mac and by_mac[m.lower()] not in want and
                          by_mac[m.lower()] not in used), None)
            how = "mac" if other else None
        if other:
            used.add(other)
        found[k] = (other, how)
    pairs = [{"offline": d, "online": have.get(found[k][0]) if found[k][0] else None,
              "how": found[k][1]} for k, d in sorted(want.items())]
    for k, d in sorted(have.items()):
        if k not in used and k not in want:
            pairs.append({"offline": None, "online": d, "how": None})
    return pairs


# --- the rows -----------------------------------------------------------------------------------
def changed(offline, online, base, has_base):
    """Which side changed a value: "offline", "online", "both", or None (no difference)."""
    if offline == online:
        return None
    if not has_base:
        return "both"
    if online == base:
        return "offline"
    if offline == base:
        return "online"
    return "both"


def default(change):
    return {"offline": "push", "online": "pull", "waiting": "keep"}.get(change)


def _row(page, group, label, off, on, base, has_base, **extra):
    change = changed(off, on, base, has_base)
    row = {"page": page, "group": group, "label": label, "offline": off, "online": on,
           "change": change, "choice": default(change)}
    row.update(extra)
    return row


def compare(design, live, chosen=None):
    """Every row of every page: {page: [row]}. A row: {"page", "group" (device or switch),
    "label", "offline", "online" (text, None: nothing on that side), "change", "choice"
    ("push", "pull" or None), "can_push", and what applying needs}. Devices rows: {"kind":
    "matched" | "offline only" | "online only", "pair"}."""
    base = (design or {}).get("base") or {}
    has_base = bool(base)
    chosen = dict((design or {}).get("matches") or {}, **(chosen or {}))
    pairs = match(design, live, chosen)
    pages = {p: [] for p in PAGES}
    names = {routes.dante_name(p["offline"]): routes.dante_name(p["online"])
             for p in pairs if p["offline"] and p["online"]}
    tx_names = {routes.dante_name(p["offline"]): _tx_numbers(p["offline"], p["online"])
                for p in pairs if p["offline"] and p["online"] and p["offline"].get("virtual")}
    missing = {_key(p["offline"]) for p in pairs if p["offline"] and not p["online"]}
    known = _names(design, live)
    for pair in pairs:
        off, on = pair["offline"], pair["online"]
        if off and on:
            kind = "matched"
        elif off:
            kind = "offline only"
        else:
            kind = "online only"
        row = {"page": "Devices", "kind": kind, "pair": pair, "how": pair["how"],
               "offline_model": _what(off), "online_model": _what(on),
               "choice": {"offline only": "keep", "online only": "add"}.get(kind),
               "change": None if kind == "matched" else "device"}
        pages["Devices"].append(row)
        if kind == "offline only":  # (its routes wait for it)
            for ch, src in sorted(device_routing(design, off).items()):
                if src:
                    pages["Routing"].append(_waiting_row(
                        routes.dante_name(off), ch, _translate(src, names, tx_names), None,
                        design, off, None, off, missing))
        if kind != "matched":
            continue
        group = routes.dante_name(on)
        okey = _key(off)
        # Settings.
        a, b = device_settings(off), device_settings(on)
        old = _virtual_base(a, b) if off.get("virtual") else \
            (base.get("devices") or {}).get(okey, {})
        for label in sorted(set(a) | set(b), key=_label_order):
            va, vb = a.get(label), b.get(label)
            pages["Device Settings"].append(_row(
                "Device Settings", group, label, va[0] if va else None,
                vb[0] if vb else None, old.get(label), has_base,
                value=va[1] if va else None, online_value=vb[1] if vb else None,
                push=va[2] if va else None, can_push=bool(va and va[2] and
                                                          on.get("ips")),
                ip=(on.get("ips") or [None])[0], offline_device=off, online_device=on))
        # Routing: offline names translated through the matches (a virtual device's channels
        # by number).
        rx_names = _rx_numbers(off, on) if off.get("virtual") else {}
        back = {v: k for k, v in rx_names.items()}
        ra = {rx_names.get(ch, ch): _translate(src, names, tx_names)
              for ch, src in device_routing(design, off).items()}
        rb = device_routing(live, on)
        if off.get("virtual"):  # (no history: a route set offline is pushed, the rest pulled)
            old = {ch: rb.get(ch) if ra.get(ch) else None for ch in ra}
        else:
            old = {ch: _translate(src, names, tx_names) for ch, src in
                   ((base.get("routing") or {}).get(okey) or {}).items()}
        for ch in sorted(set(ra) | set(rb)):
            waits = split_source(ra.get(ch), known)[0].lower() in missing
            if waits:
                row = _waiting_row(group, ch, ra[ch], rb.get(ch) or None, design, off, on, None,
                                   missing)
                row["offline_label"] = back.get(ch, ch)
                pages["Routing"].append(row)
                continue
            pages["Routing"].append(_row(
                "Routing", group, ch, ra.get(ch) or None, rb.get(ch) or None, old.get(ch) or None,
                has_base, can_push=True, offline_device=off, online_device=on,
                offline_label=back.get(ch, ch)))
        # Intercom.
        if off.get("comms") or on.get("comms"):
            ia, ib = intercom_settings(off), intercom_settings(on)
            old = (base.get("intercom") or {}).get(okey, {})
            for label in sorted(set(ia) | set(ib)):
                pages["Intercom Settings"].append(_row(
                    "Intercom Settings", group, label, (ia.get(label) or (None,))[0],
                    (ib.get(label) or (None,))[0], old.get(label), has_base,
                    can_push=bool(ia.get(label)) and intercomedit.writable(
                        on.get("comms"), label)[0],
                    offline_device=off, online_device=on, ip=(on.get("ips") or [None])[0]))
    # Switches, by MAC (else address, else name).
    sa = {_switch_key(s): s for s in (design or {}).get("switches") or []}
    sb = {_switch_key(s): s for s in (live or {}).get("switches") or []}
    for key in sorted(set(sa) & set(sb)):
        a, b = switch_settings(sa[key]), switch_settings(sb[key])
        old = (base.get("switches") or {}).get(key, {})
        for label in sorted(set(a) | set(b), key=_label_order):
            pages["Switch Settings"].append(_row(
                "Switch Settings", sb[key].get("name") or key, label,
                (a.get(label) or (None,))[0], (b.get(label) or (None,))[0], old.get(label),
                has_base, can_push=False, offline_switch=sa[key], online_switch=sb[key]))
    return pages


def _what(d):
    return " ".join(x for x in ((d or {}).get("manufacturer"), (d or {}).get("model")) if x)


def _translate(source, names, tx_names=None):
    """A routing source ("TX 07") with its device's offline name changed to its online one
    (and a virtual device's channel to the online device's channel of that number)."""
    if not source:
        return source
    device, channel = split_source(source, set(names) | set(tx_names or {}))
    if not device:
        return source
    channel = ((tx_names or {}).get(device) or {}).get(channel, channel)
    return "%s %s" % (names.get(device, device), channel)


def split_source(source, known=()):
    """A routing source ("TX Out R") as (device, channel): the longest of the `known` device
    names it starts with, else up to the first space (a Dante name has none; a channel name
    can)."""
    source = source or ""
    low = source.lower()
    found = max((n for n in known if n and low.startswith(n.lower() + " ")), key=len,
                default=None)
    if found:
        return source[:len(found)], source[len(found) + 1:]
    device, _, channel = source.partition(" ")
    return (device, channel) if channel else ("", source)


def _names(*models):
    """Every device's network name in `models`."""
    return {routes.dante_name(d) for m in models for d in (m or {}).get("devices") or []}


def _rx_numbers(off, on):
    """{offline receive channel: online receive channel} by number (a virtual device)."""
    by_number = {c.get("number"): c.get("name") for c in on.get("rx_channels") or []
                 if isinstance(c, dict)}
    return {c["name"]: by_number[c.get("number")] for c in off.get("rx_channels") or []
            if isinstance(c, dict) and by_number.get(c.get("number"))}


def _tx_numbers(off, on):
    """{offline transmit channel: online transmit channel} by number (a virtual device)."""
    theirs = list(on.get("tx_channels") or [])
    return {ch: theirs[i] for i, ch in enumerate(off.get("tx_channels") or [])
            if i < len(theirs)}


def _virtual_base(a, b):
    """The base for a virtual device matched online (it has no history): a channel name set
    offline is pushed, the rest pulled; the device name is a conflict (the user chooses)."""
    old = {}
    for label, value in a.items():
        default = "%02d" % int(label.rsplit(" ", 1)[1]) if " Channel " in label else None
        if label == "Name":
            old[label] = None
        elif default is not None and value[0] != default and label in b:
            old[label] = b[label][0]
        else:
            old[label] = value[0]
    return old


def _waiting_row(group, label, source, online, design, off, on, waits_rx, missing):
    """A route that waits for a device not on the network: kept in the design (Keep), or
    dropped (Pull). `route` says what it needs, for a later scan (resolve.ready)."""
    tx_name, tx_channel = split_source(source, _names(design))
    tx = next((d for d in design.get("devices") or []
               if routes.dante_name(d).lower() == tx_name.lower()), None)
    route = {"rx": group, "rx_channel": label, "tx": tx_name, "tx_channel": tx_channel}
    if waits_rx is not None and waits_rx.get("virtual"):
        number = next((c.get("number") for c in waits_rx.get("rx_channels") or []
                       if isinstance(c, dict) and c.get("name") == label), None)
        if number:
            route["rx_number"] = number
    if tx is not None and tx.get("virtual") and tx_channel in (tx.get("tx_channels") or []):
        route["tx_number"] = tx["tx_channels"].index(tx_channel) + 1
    waiting = [n for n in (group, tx_name) if n and n.lower() in missing]
    return {"page": "Routing", "group": group, "label": label, "offline": source,
            "online": online, "change": "waiting", "choice": "keep", "can_push": False,
            "waiting": ", ".join(dict.fromkeys(waiting)), "route": route,
            "offline_device": off, "online_device": on}


def _label_order(label):
    """Settings in a useful order: name, clock and audio settings, then channels by number."""
    first = ["Name", "Sample Rate", "Encoding", "Latency", "AES67", "Preferred Leader"]
    if label in first:
        return (0, first.index(label), "")
    parts = label.rsplit(" ", 1)
    number = int(parts[-1]) if parts[-1].isdigit() else 0
    return (1, number, label)


def counts(pages):
    """(conflicts, changes): rows still to choose (conflicts with no choice), and the rows
    that differ in all."""
    rows = [r for page, found in pages.items() if page != "Devices" for r in found
            if r["change"]]
    devices = [r for r in pages.get("Devices") or [] if r["change"]]
    conflicts = sum(1 for r in rows if r["change"] == "both" and not r["choice"])
    return conflicts, len(rows) + len(devices)


def merge_all(pages, how="merge"):
    """Merge All (each to its default), Push All or Pull All (where possible) on every page
    but Devices."""
    for page, rows in pages.items():
        if page == "Devices":
            continue
        for r in rows:
            if not r["change"]:
                continue
            if how == "merge":
                r["choice"] = default(r["change"])
            elif how == "push":
                r["choice"] = "push" if r.get("can_push") else r["choice"]
            else:
                r["choice"] = "pull"


def state(rows):
    """Which of Merge All / Push All / Pull All the rows are in: "merge", "push", "pull", or
    None (a mix)."""
    rows = [r for r in rows if r["change"]]
    if not rows:
        return "merge"
    if all(r["choice"] == default(r["change"]) and r["choice"] for r in rows):
        return "merge"
    if all(r["choice"] == "push" or (not r.get("can_push") and r["choice"] in (
            "pull", default(r["change"]))) for r in rows):
        return "push"
    if all(r["choice"] == "pull" for r in rows):
        return "pull"
    return None


# --- applying -----------------------------------------------------------------------------------
def plan(pages, live):
    """What the choices do: {"push_routes": [(rx id, rx channel, tx id, tx channel, on)],
    "push_settings": [(ip, device name, label, method, args)], "push_intercom": [(ip, device
    name, label, value, the device's reading)], "pull": [row], "devices": [devices row],
    "waiting": [route kept for a later scan (ready())]} (each pull and device row applied by
    pull())."""
    out = {"push_routes": [], "push_settings": [], "push_intercom": [], "pull": [],
           "devices": [], "waiting": []}
    by_name = {routes.dante_name(d).lower(): d for d in (live or {}).get("devices") or []}
    for page, rows in pages.items():
        for r in rows:
            if page == "Devices":
                if r["change"] and r["choice"] in ("remove", "add"):
                    out["devices"].append(r)
                continue
            if not r["change"] or not r["choice"]:
                continue
            if r["choice"] == "keep" and r["change"] == "waiting":
                out["waiting"].append(dict(r["route"]))
            elif r["choice"] == "pull":
                out["pull"].append(r)
            elif page == "Routing" and r.get("can_push"):
                rx = r["online_device"]
                source = r["offline"]
                if source:
                    name, channel = split_source(source, [routes.dante_name(d) for d in
                                                          by_name.values()])
                    tx = by_name.get(name.lower())
                    if tx is not None:
                        out["push_routes"].append((rx["id"], r["label"], tx["id"], channel,
                                                   True))
                else:
                    out["push_routes"].append((rx["id"], r["label"], None, None, False))
            elif page == "Intercom Settings" and r.get("can_push") and r.get("ip"):
                out["push_intercom"].append((r["ip"], r["group"], r["label"], r["offline"],
                                             r["online_device"].get("comms") or {}))
            elif page == "Device Settings" and r.get("can_push") and r.get("push"):
                method, args = r["push"]
                out["push_settings"].append((r["ip"], r["group"], r["label"], method, args))
    return out


def pull(design, live, todo):
    """Write the online values chosen (Pull) into the design, and the device choices (Remove,
    Add). Returns the lines for the Log."""
    lines = []
    for r in todo["devices"]:
        pair = r["pair"]
        if r["choice"] == "remove" and pair["offline"] is not None:
            design["devices"] = [d for d in design["devices"] if d["id"] != pair["offline"]["id"]]
            lines.append("%s: removed from the design" % pair["offline"]["name"])
        elif r["choice"] == "add" and pair["online"] is not None:
            d = copy.deepcopy(pair["online"])
            d["attachments"] = []
            design.setdefault("devices", []).append(d)
            lines.append("%s: added to the design" % d["name"])
    by_id = {d["id"]: d for d in design.get("devices") or []}
    for r in todo["pull"]:
        page = r["page"]
        if page == "Device Settings":
            d = by_id.get(r["offline_device"]["id"])
            if d is not None:
                _set_setting(d, r["label"], r.get("online_value"))
        elif page == "Routing":
            _pull_route(design, live, r)
        elif page == "Switch Settings":
            _pull_switch(r)
        elif page == "Intercom Settings":
            d = by_id.get(r["offline_device"]["id"])
            if d is not None and r["online_device"].get("comms"):
                d["comms"] = copy.deepcopy(r["online_device"]["comms"])
        lines.append("%s %s: %s → %s (pulled)" % (
            r["group"], r["label"], r["offline"] or "none", r["online"] or "none"))
    return lines


def _set_setting(d, label, value):
    fields = {"Name": "name", "Sample Rate": "sample_rate", "Encoding": "encoding",
              "Latency": "latency_ms", "AES67": "aes67", "Preferred Leader": "preferred_leader"}
    if label in fields:
        if label == "Name" and value:
            d["original_name"] = value
        d[fields[label]] = value
    elif label.startswith("Tx Channel "):
        number = int(label.rsplit(" ", 1)[1])
        channels = list(d.get("tx_channels") or [])
        while len(channels) < number:
            channels.append("%02d" % (len(channels) + 1))
        channels[number - 1] = value
        d["tx_channels"] = channels
    elif label.startswith("Rx Channel "):
        number = int(label.rsplit(" ", 1)[1])
        for ch in d.get("rx_channels") or []:
            if isinstance(ch, dict) and ch.get("number") == number:
                ch["name"] = value


def _pull_route(design, live, r):
    """The design's receive channel set to what the network has."""
    rx = r["offline_device"]
    label = r.get("offline_label") or r["label"]
    names = {routes.dante_name(d).lower(): d for d in design.get("devices") or []}
    online = {routes.dante_name(d): d for d in (live or {}).get("devices") or []}
    try:
        if r["online"]:
            name, channel = split_source(r["online"], _names(design, live))
            tx = names.get(name.lower())
            if tx is None and name in online:  # (named differently offline: the match)
                tx = next((d for d in design.get("devices") or []
                           if set(d.get("macs") or []) & set(online[name].get("macs") or [])),
                          None)
            if tx is None:
                return
            action = routes.plan(design, rx["id"], label, tx["id"], channel, True)
        else:
            action = routes.plan(design, rx["id"], label, None, None, False)
        routes.apply(design, action)
    except routes.RouteError:
        pass


def _pull_switch(r):
    """One switch setting in the design set to the network's."""
    a, b = r["offline_switch"], r["online_switch"]
    label = r["label"]
    if label.startswith("VLAN "):
        vid = label.split(" ")[1]
        if vid in (b.get("vlans") or {}):
            a.setdefault("vlans", {})[vid] = copy.deepcopy(b["vlans"][vid])
        return
    for index, port in (b.get("ports") or {}).items():
        name = port.get("name") or "Port %s" % index
        if label.startswith(name + " "):
            a.setdefault("ports", {})[index] = copy.deepcopy(port)
            return


# --- routes waiting for a device ------------------------------------------------------------
def route_key(route):
    """One waiting route's identity: (receiver, receive channel), in lower case."""
    return (route["rx"].lower(), route["rx_channel"].lower())


def ready(waiting, live):
    """The waiting routes whose devices are both on the network now: [(route, (rx id, rx
    channel, tx id, tx channel, True))]. A virtual device's channel is found by number."""
    by_name = {routes.dante_name(d).lower(): d for d in (live or {}).get("devices") or []}
    out = []
    for route in waiting or []:
        rx, tx = by_name.get(route["rx"].lower()), by_name.get(route["tx"].lower())
        if rx is None or tx is None:
            continue
        channels = [c for c in rx.get("rx_channels") or [] if isinstance(c, dict)]
        if route.get("rx_number"):
            rx_channel = next((c.get("name") for c in channels
                               if c.get("number") == route["rx_number"]), None)
        else:
            rx_channel = next((c.get("name") for c in channels
                               if (c.get("name") or "").lower() ==
                               route["rx_channel"].lower()), None)
        sent = list(tx.get("tx_channels") or [])
        if route.get("tx_number"):
            n = route["tx_number"]
            tx_channel = sent[n - 1] if 0 < n <= len(sent) else None
        else:
            tx_channel = next((c for c in sent if c.lower() == route["tx_channel"].lower()),
                              None)
        if rx_channel and tx_channel:
            out.append((route, (rx["id"], rx_channel, tx["id"], tx_channel, True)))
    return out


def waiting_design(live, found):
    """The network with the ready waiting routes made: compared with the network, the
    Offline and Online window shows only those routes. Routes already made are left out."""
    design = copy.deepcopy(live)
    design["base"] = snapshot(live)
    design["offline"] = True
    for _route, change in found:
        rx_id, rx_channel, tx_id, tx_channel, on = change
        try:
            routes.apply(design, routes.plan(design, rx_id, rx_channel, tx_id, tx_channel, on))
        except routes.RouteError:
            pass
    return design
