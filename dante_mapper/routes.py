"""Changing the routing: subscribe a Dante receive channel, or connect a Milan / AVB stream.

A change is asked for the way the routing grid shows it (receiver and its channel, transmitter
and its channel) and planned against the map: which protocol, which address, which channel
numbers. Then it is sent, and applied to the map so it shows at once (the next scan reads back
what the devices really did). On a saved map, applying it is all there is: offline editing.

    Dante       ARC 0x3010 (subscribe) or 0x3014 (unsubscribe) to the receiver, UDP 4440
    AVB/Milan   ACMP CONNECT_RX or DISCONNECT_RX to the listener (raw Ethernet)

A Dante receive channel takes one transmit channel: subscribing it again replaces what it had.
An AVB stream input takes one stream output the same way.
"""

import re

from . import arc

STREAM_IN = re.compile(r"^Stream in (\d+)$")
STREAM_OUT = re.compile(r"^Stream out (\d+)$")


class RouteError(ValueError):
    pass


def _device(model, device_id):
    device = next((d for d in model["devices"] if d["id"] == device_id), None)
    if not device:
        raise RouteError("that device isn't on the map any more")
    return device


def dante_name(device):
    """The name a Dante device answers to on the network (not your own label for it)."""
    return device.get("original_name") or device["name"]


def plan(model, rx_id, rx_channel, tx_id, tx_channel, on=True):
    """What to send to route transmitter `tx_id`'s `tx_channel` to receiver `rx_id`'s
    `rx_channel` (on), or to clear that receive channel (off). A dict, or RouteError if it
    can't be done."""
    rx = _device(model, rx_id)
    stream_in = STREAM_IN.match(rx_channel or "")
    if stream_in:
        info = rx.get("avb") or {}
        if not info.get("entity_id"):
            raise RouteError("%s isn't an AVB listener" % rx["name"])
        talker, talker_uid = None, 0
        if on or tx_id:
            tx = _device(model, tx_id)
            stream_out = STREAM_OUT.match(tx_channel or "")
            if not stream_out or not (tx.get("avb") or {}).get("entity_id"):
                raise RouteError("an AVB stream in takes an AVB stream out")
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
    if not rx.get("ips"):
        raise RouteError("%s has no IP address" % rx["name"])
    action = {"kind": "dante", "on": on, "rx_id": rx_id, "rx_channel": rx_channel,
              "tx_id": tx_id if on else None, "tx_channel": None,
              "ip": rx["ips"][0], "rx_number": channel["number"],
              "text": _text(model, rx_id, rx_channel, tx_id, tx_channel, on)}
    if on:
        tx = _device(model, tx_id)
        if not tx.get("dante") or STREAM_OUT.match(tx_channel or ""):
            raise RouteError("a Dante channel takes a Dante transmit channel")
        action["tx_channel"] = tx_channel
        action["tx_device"] = "." if tx_id == rx_id else dante_name(tx)
    return action


def _text(model, rx_id, rx_channel, tx_id, tx_channel, on):
    names = {d["id"]: d["name"] for d in model["devices"]}
    if on:
        return "%s %s ← %s %s" % (names.get(rx_id, rx_id), rx_channel,
                                  names.get(tx_id, tx_id), tx_channel)
    return "%s %s: cleared" % (names.get(rx_id, rx_id), rx_channel)


def send(action, find_interface, timeout=1.0):
    """Send a planned change to the device. `find_interface(name)` gives the netif.Interface
    an AVB listener was found on."""
    if action["kind"] == "dante":
        client = arc.ArcClient(action["ip"], timeout=timeout)
        if action["on"]:
            client.subscribe([(action["rx_number"], action["tx_channel"], action["tx_device"])])
        else:
            client.unsubscribe([action["rx_number"]])
        return
    from . import avb  # raw sockets: only when there's AVB to change
    interface = find_interface(action.get("interface") or "")
    if not interface:
        raise RouteError("the network card %s is gone" % action.get("interface"))
    talker = action["talker"]
    if not action["on"] and not talker:
        talker = "00" * 8  # disconnect whatever the listener is bound to
    avb.connect(interface, talker, action["talker_uid"], action["listener"],
                action["listener_uid"], action["on"])


def apply(model, action):
    """Show a change on the map, as the device will report it: the receive channel's
    subscription and the flows between the two devices. Used for a live change (until the
    next scan reads it back) and for editing a saved map offline."""
    rx_id, rx_channel = action["rx_id"], action["rx_channel"]
    rx = _device(model, rx_id)
    for flow in model["flows"]:  # what the channel took before
        if flow["rx"] == rx_id:
            flow["channels"] = [c for c in flow["channels"] if c["rx"] != rx_channel]
    model["flows"] = [f for f in model["flows"] if f["channels"]]
    if action["kind"] == "dante":
        channel = next(c for c in rx["rx_channels"] if c["name"] == rx_channel)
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
    """True if that receive channel takes that transmit channel now."""
    for flow in model["flows"]:
        if flow["rx"] == rx_id and flow["tx"] == tx_id:
            if any(c["rx"] == rx_channel and c["tx"] == tx_channel for c in flow["channels"]):
                return True
    return False
