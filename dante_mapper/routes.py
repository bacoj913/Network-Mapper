"""Changing the routing: subscribe a Dante receive channel, or connect a Milan / AVB stream.

A change is requested as the routing grid shows it (receiver and its channel, transmitter and
its channel) and planned against the map: which protocol, which address, which channel
numbers. It is then sent, and applied to the map so that it appears immediately (the next scan
reads back what the devices actually did). On a saved map, only the map is changed: offline
editing.

    Dante       ARC 0x3010 (subscribe) or 0x3014 (unsubscribe) to the receiver, UDP 4440
    Milan/AVB   ACMP CONNECT_RX or DISCONNECT_RX to the listener (raw Ethernet)

A Dante receive channel takes one transmit channel: a new subscription replaces the previous
one. An AVB stream input likewise takes one stream output.
"""

import re

from . import arc

STREAM_IN = re.compile(r"^Stream in (\d+)$")
STREAM_OUT = re.compile(r"^Stream out (\d+)$")


class RouteError(ValueError):
    """A change that cannot be made (the message, shown to the user, gives the reason)."""
    pass


def _device(model, device_id):
    """The device on the map with this id; raises RouteError if it is no longer there."""
    device = next((d for d in model["devices"] if d["id"] == device_id), None)
    if not device:
        raise RouteError("that device is no longer on the map")
    return device


def dante_name(device):
    """The name a Dante device uses on the network (not the user's label for it)."""
    return device.get("original_name") or device["name"]


def plan(model, rx_id, rx_channel, tx_id, tx_channel, on=True):
    """The action that routes transmitter `tx_id`'s `tx_channel` to receiver `rx_id`'s
    `rx_channel` (on), or clears that receive channel (off), as a dict. Raises RouteError if
    the change cannot be made."""
    rx = _device(model, rx_id)
    stream_in = STREAM_IN.match(rx_channel or "")
    if stream_in:
        info = rx.get("avb") or {}
        if not info.get("entity_id"):
            raise RouteError("%s is not an AVB listener" % rx["name"])
        talker, talker_uid = None, 0
        if on or tx_id:
            tx = _device(model, tx_id)
            stream_out = STREAM_OUT.match(tx_channel or "")
            if not stream_out or not (tx.get("avb") or {}).get("entity_id"):
                raise RouteError("an AVB stream input requires an AVB stream output")
            talker, talker_uid = tx["avb"]["entity_id"], int(stream_out.group(1))
        return {"kind": "avb", "on": on, "rx_id": rx_id, "rx_channel": rx_channel,
                "tx_id": tx_id if on else None, "tx_channel": tx_channel if on else None,
                "listener": info["entity_id"],
                "listener_uid": int(stream_in.group(1)), "talker": talker,
                "talker_uid": talker_uid, "interface": info.get("interface"),
                "text": _text(model, rx_id, rx_channel, tx_id, tx_channel, on)}
    if not rx.get("dante"):
        raise RouteError("%s has no Dante receive channels" % rx["name"])
    channel = next((c for c in rx.get("rx_channels") or [] if c["name"] == rx_channel), None)
    if not channel:
        raise RouteError("%s has no receive channel %s" % (rx["name"], rx_channel))
    action = {"kind": "dante", "on": on, "rx_id": rx_id, "rx_channel": rx_channel,
              "tx_id": tx_id if on else None, "tx_channel": None,
              "ip": (rx.get("ips") or [None])[0], "rx_number": channel["number"],
              "rx_name": rx["name"],
              "text": _text(model, rx_id, rx_channel, tx_id, tx_channel, on)}
    if on:
        tx = _device(model, tx_id)
        if not tx.get("dante") or STREAM_OUT.match(tx_channel or ""):
            raise RouteError("a Dante receive channel requires a Dante transmit channel")
        action["tx_channel"] = tx_channel
        # Dante names a device's own transmit channels "." (a loopback on the same device).
        action["tx_device"] = "." if tx_id == rx_id else dante_name(tx)
    return action


def _text(model, rx_id, rx_channel, tx_id, tx_channel, on):
    """"RX-NAME 01 ← TX-NAME 02" (or "RX-NAME 01: cleared"): a change as text, for the Log."""
    names = {d["id"]: d["name"] for d in model["devices"]}
    if on:
        return "%s %s ← %s %s" % (names.get(rx_id, rx_id), rx_channel,
                                  names.get(tx_id, tx_id), tx_channel)
    return "%s %s: cleared" % (names.get(rx_id, rx_id), rx_channel)


def send(action, find_interface, timeout=1.0):
    """Send a planned change to the device. `find_interface(name)` returns the netif.Interface
    on which the AVB listener was found."""
    if action["kind"] == "dante":
        if not action.get("ip"):  # (a virtual device in an offline design has none)
            raise RouteError("%s has no IP address" % action.get("rx_name", "the receiver"))
        client = arc.ArcClient(action["ip"], timeout=timeout)
        if action["on"]:
            client.subscribe([(action["rx_number"], action["tx_channel"], action["tx_device"])])
        else:
            client.unsubscribe([action["rx_number"]])
        return
    from . import avb  # raw sockets: imported only for an AVB change
    interface = find_interface(action.get("interface") or "")
    if not interface:
        raise RouteError("the network interface %s is no longer available"
                         % action.get("interface"))
    talker = action["talker"]
    if not action["on"] and not talker:
        talker = "00" * 8  # disconnect whatever the listener is bound to
    avb.connect(interface, talker, action["talker_uid"], action["listener"],
                action["listener_uid"], action["on"])


def apply(model, action):
    """Apply a change to the map, as the device will report it: the receive channel's
    subscription and the flows between the two devices. Used for a live change (until the
    next scan reads it back) and for editing a saved map offline."""
    rx_id, rx_channel = action["rx_id"], action["rx_channel"]
    rx = _device(model, rx_id)
    for flow in model["flows"]:  # the channel's previous source
        if flow["rx"] == rx_id:
            flow["channels"] = [c for c in flow["channels"] if c["rx"] != rx_channel]
    model["flows"] = [f for f in model["flows"] if f["channels"]]
    if action["kind"] == "dante":
        channel = next(c for c in rx["rx_channels"] if c["name"] == rx_channel)
        # Dante's own status codes: a channel subscribed to one of the device's own transmit
        # channels (".") is 0x0004, one from another device is unicast, a cleared one 0x0000.
        if action["on"]:
            status = 0x0004 if action["tx_device"] == "." else arc.STATUS_UNICAST
            channel.update(tx_channel=action["tx_channel"], tx_device=action["tx_device"],
                           self=action["tx_device"] == ".")
        else:
            status = 0x0000
            channel.update(tx_channel=None, tx_device=None, self=False)
        severity, label = arc.SUBSCRIPTION_STATUS[status]
        channel.update(status=status, severity=severity, status_text=label,
                       transport="unicast" if status == arc.STATUS_UNICAST else None)
        number = channel["number"]
    else:
        severity, label = "ok", "Connected"
        number = action["listener_uid"]
    # Nothing to draw for a cleared channel, or for one fed from its own device.
    if not action["on"] or action.get("tx_device") == ".":
        return
    tx = _device(model, action["tx_id"])
    flow = next((f for f in model["flows"] if f["rx"] == rx_id and f["tx"] == tx["id"]), None)
    if flow is None:
        flow = {"tx": tx["id"], "tx_name": tx["name"], "rx": rx_id, "rx_name": rx["name"],
                "channels": [], "transport": "avb" if action["kind"] == "avb" else "unicast",
                "severity": "ok"}
        model["flows"].append(flow)
    flow["channels"].append({"rx": rx_channel, "rx_number": number, "tx": action["tx_channel"],
                             "status": label, "severity": severity})


def connected(model, rx_id, rx_channel, tx_id, tx_channel):
    """True if that receive channel is currently subscribed to that transmit channel."""
    for flow in model["flows"]:
        if flow["rx"] == rx_id and flow["tx"] == tx_id:
            if any(c["rx"] == rx_channel and c["tx"] == tx_channel for c in flow["channels"]):
                return True
    return False


# --- saving and loading the routing (a network state, as Milan Manager calls it) ----------

STATE_VERSION = 1


def snapshot(model, when=None):
    """Every connection on the map, by device and channel name (and an AVB device's entity
    ID), to save as JSON and load again later or on another network."""
    import time
    names = {d["id"]: d for d in model["devices"]}
    found = []
    for flow in model["flows"]:
        rx, tx = names.get(flow["rx"]), names.get(flow["tx"])
        if not rx or not tx:
            continue
        for ch in flow["channels"]:
            found.append({"rx": dante_name(rx), "rx_entity": (rx.get("avb") or {}).get(
                "entity_id"), "rx_channel": ch["rx"], "tx": dante_name(tx),
                "tx_entity": (tx.get("avb") or {}).get("entity_id"), "tx_channel": ch["tx"]})
    receivers = sorted({r["rx"] for r in found} | {
        dante_name(d) for d in model["devices"] if d.get("rx_channels") or
        (d.get("avb") or {}).get("listener_streams")})
    return {"app": "network-mapper-routing", "version": STATE_VERSION,
            "saved": when if when is not None else time.time(),
            "receivers": receivers, "routes": sorted(
                found, key=lambda r: (r["rx"].lower(), r["rx_channel"]))}


def _find(model, name, entity):
    """The device a saved route names: by its AVB entity ID first (which does not change when the
    device is renamed), else by its network name. None if it is not on the map."""
    for d in model["devices"]:
        if entity and (d.get("avb") or {}).get("entity_id") == entity:
            return d
    for d in model["devices"]:
        if name and dante_name(d).lower() == name.lower():
            return d
    return None


def changes_to_load(model, state):
    """The changes that make the network's routing match a saved one: ([(rx id, rx channel,
    tx id, tx channel, on)], [routes whose devices cannot be found]). Receivers the file covers
    end up with exactly its routes: their other channels are cleared. Receivers it does not
    name are left unchanged."""
    if state.get("app") != "network-mapper-routing":
        raise RouteError("the file is not a routing file saved by Network Mapper")
    todo, missing, wanted = [], [], set()
    for r in state.get("routes") or []:
        rx = _find(model, r.get("rx"), r.get("rx_entity"))
        tx = _find(model, r.get("tx"), r.get("tx_entity"))
        if not rx or not tx:
            missing.append("%s %s ← %s %s" % (r.get("rx"), r.get("rx_channel"), r.get("tx"),
                                              r.get("tx_channel")))
            continue
        wanted.add((rx["id"], r["rx_channel"]))
        if not connected(model, rx["id"], r["rx_channel"], tx["id"], r["tx_channel"]):
            todo.append((rx["id"], r["rx_channel"], tx["id"], r["tx_channel"], True))
    covered = {d["id"] for d in (_find(model, name, None) for name in
                                 state.get("receivers") or []) if d}
    for flow in model["flows"]:
        if flow["rx"] not in covered:
            continue
        for ch in flow["channels"]:
            if (flow["rx"], ch["rx"]) not in wanted:
                todo.append((flow["rx"], ch["rx"], None, None, False))
    return todo, missing
