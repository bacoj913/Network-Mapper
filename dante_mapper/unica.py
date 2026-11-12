"""Find Powersoft Unica amplifiers, read whether they are in standby, and make them blink.

The same protocol as the Armonia PoE power button (Powersoft-Armonia-System-powerup-switch):
a UDP broadcast to port 8004 that every Unica answers with "@?D" model FS firmware FS serial
... "!", and the third-party HTTPS API on port 4843 for the standby state. Blinking is the
API's DEVICE_MANAGEMENT special action (BLINK / BLINK_OFF), as listed in the Bitfocus Companion
module's notes on the Unica protocol.
"""

import base64
import http.client
import json
import socket
import ssl
import time
import urllib.error

from . import netif

PORT = 4843
DISCOVERY_PORT = 8004
STANDBY_ID = "/Device/Audio/Presets/Live/Generals/Standby/Value"

_FS = b"\x1c"  # the ASCII "file separator" between the discovery message's fields
# The public key that Powersoft's own tools include in the discovery broadcast: Unica
# amplifiers answer only a request that carries it.
_DISCOVERY_KEY = (
    b"-----BEGIN PUBLIC KEY-----\n"
    b"MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQC+FWqPd1LGfQn6dGbWRh//pUZm\n"
    b"LNAr1phxnToHHW75hXrMWSgA+vrGwR8SELrdgaqL2Gjyboen5BP7dFndF04hnIO3\n"
    b"DMdUSum4adSoZikzJe0w+o9Cm4p153K9WkJTJ7fPdcmb8wWMLUvI4/6Yjdazz1sy\n"
    b"1S9mRjS4SksSTTz0tQIDAQAB\n"
    b"-----END PUBLIC KEY-----"
)


def discovery_request(client_name="dante-mapper"):
    """The discovery broadcast: "@?", empty fields, Powersoft's public key and the client name,
    then "!"."""
    return b"@?" + _FS + _FS + _DISCOVERY_KEY + _FS + client_name.encode() + b"!"


def parse_discovery_reply(packet):
    """(model, firmware, serial) from a discovery reply, or None."""
    if not (packet.startswith(b"@?D") and packet.endswith(b"!")):
        return None
    fields = packet[3:-1].split(_FS)
    if len(fields) < 3:
        return None
    return tuple(field.decode("utf-8", "replace") for field in fields[:3])


def discover(duration=2.0, interface_ip=None, broadcast=None, card=None):
    """{ip: {"model", "firmware", "serial"}} for every Unica that answers. `broadcast` is the
    subnet's broadcast address, which receives the request in addition to 255.255.255.255.
    `card`: the network card to broadcast from (its name). Without it, macOS sends a broadcast
    out of one card only (often Wi-Fi), so amplifiers on the others never hear it."""
    found = {}
    try:
        if card:
            from .gear import broadcast_socket
            sock = broadcast_socket(0, card, interface_ip)
        else:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.bind((interface_ip or "", 0))
    except OSError:
        return found
    try:
        deadline = time.monotonic() + duration
        sends = 0
        # Broadcast up to three times (UDP packets may be lost), collecting replies until the
        # deadline.
        while time.monotonic() < deadline:
            if sends < 3:
                for target in {"255.255.255.255", broadcast or "255.255.255.255"}:
                    try:
                        sock.sendto(discovery_request(), (target, DISCOVERY_PORT))
                    except OSError:
                        pass
                sends += 1
            sock.settimeout(max(0.05, min(0.5, deadline - time.monotonic())))
            try:
                data, (ip, _) = sock.recvfrom(2048)
            except socket.timeout:
                continue
            reply = parse_discovery_reply(data)
            if reply:
                found[ip] = {"model": reply[0], "firmware": reply[1], "serial": reply[2]}
    except OSError:
        pass
    finally:
        sock.close()
    return found


def _post(ip, payload, user, password, timeout):
    """POST a request to the amplifier's HTTPS API (/am, logged in with `user` and `password`).
    Returns the JSON reply. Sent from this computer's address on the amplifier's card
    (netif.source_for): macOS otherwise routes link-local traffic out of one card only."""
    body = json.dumps({"clientId": "dante-mapper", "payload": payload}).encode()
    login = base64.b64encode(("%s:%s" % (user, password)).encode()).decode()
    # Unica amplifiers use a self-signed certificate.
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    source = netif.source_for(ip)
    connection = http.client.HTTPSConnection(
        ip, PORT, timeout=timeout, context=context,
        source_address=(source, 0) if source else None)
    try:
        connection.request("POST", "/am", body=body, headers={
            "Authorization": "Basic " + login, "Content-Type": "application/json"})
        response = connection.getresponse()
        data = response.read()
        if response.status >= 400:
            raise urllib.error.HTTPError("https://%s:%d/am" % (ip, PORT), response.status,
                                         response.reason, response.headers, None)
        return json.loads(data)
    finally:
        connection.close()


def read_standby(ip, user="powersoft", password="powersoft", timeout=3.0):
    """True if in standby, False if on. Raises on any failure (409 = DMD-controlled)."""
    reply = _post(ip, {"type": "ACTION", "action": {
        "type": "READ", "values": [{"id": STANDBY_ID, "single": True}]}}, user, password, timeout)
    data = reply["payload"]["action"]["values"][0].get("data") or {}
    standby = data.get("boolValue")
    if standby is None and data.get("intValue") in (0, 1):
        standby = data["intValue"] == 1
    if not isinstance(standby, bool):
        raise ValueError("unexpected standby value %r" % data)
    return standby


def blink(ip, on=True, user="powersoft", password="powersoft", timeout=3.0):
    """Start (or stop) the amplifier's identify blink: DEVICE_MANAGEMENT BLINK / BLINK_OFF."""
    _post(ip, {"type": "SPECIALACTION", "specialAction": {
        "type": "DEVICE_MANAGEMENT",
        "deviceManagement": {"type": "BLINK" if on else "BLINK_OFF"}}}, user, password, timeout)
