"""Find Powersoft Unica amplifiers, read and set their standby, and make them blink.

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
import warnings

from . import netif

PORT = 4843
DISCOVERY_PORT = 8004
REPLY_PORT = 50004  # the port the Armonia button sends from (replies come back to it)
RESULT_SUCCESS = 10  # an action's "result" when the amplifier accepted it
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


def _socket(interface_ip, card, port):
    """The discovery socket: from `card` (macOS sends a broadcast out of one card only, often
    Wi-Fi, unless the socket is tied to a card), on `port`."""
    if card:
        from .gear import broadcast_socket
        return broadcast_socket(port, card, interface_ip)
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.bind((interface_ip or "", port))
    return sock


def discover(duration=2.0, interface_ip=None, broadcast=None, card=None):
    """{ip: {"model", "firmware", "serial", "ip", "addresses"}} for every Unica that answers:
    one entry per amplifier (by serial), under the first address it answered from; an
    amplifier that answers from more than one address lists them all in "addresses".
    `broadcast` is the subnet's broadcast address, which receives the request in addition to
    255.255.255.255. `card`: the network card to broadcast from (its name). The request is sent
    from port 50004, as the Armonia button sends it (another port when that one is taken)."""
    found = {}
    by_serial = {}
    sock = None
    for port in (REPLY_PORT, 0):
        try:
            sock = _socket(interface_ip, card, port)
            break
        except OSError:
            continue
    if sock is None:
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
            if not reply:
                continue
            known = by_serial.get(reply[2]) if reply[2] else None
            if known is not None:
                if ip not in known["addresses"]:
                    known["addresses"].append(ip)
                continue
            info = {"model": reply[0], "firmware": reply[1], "serial": reply[2], "ip": ip,
                    "addresses": [ip]}
            found[ip] = info
            if reply[2]:
                by_serial[reply[2]] = info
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
    # Unica amplifiers use a self-signed certificate, and their firmware may offer only older
    # TLS versions and ciphers, which Python's defaults refuse (the Armonia button's TLS accepts
    # them). Only for the amplifiers on this network, whose certificates are not verified in
    # any case.
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            context.minimum_version = ssl.TLSVersion.TLSv1
        context.set_ciphers("DEFAULT:@SECLEVEL=0")
    except (ValueError, ssl.SSLError):
        pass  # (a TLS library without them: its defaults)
    source = netif.source_for(ip)
    connection = http.client.HTTPSConnection(
        ip, PORT, timeout=timeout, context=context,
        source_address=(source, 0) if source else None)
    try:
        connection.request("POST", "/am", body=body, headers={
            "Authorization": "Basic " + login, "Content-Type": "application/json"})
        response = connection.getresponse()
        data = response.read()
        if response.status == 401:
            raise PermissionError("%s: login refused (Settings → Device Logins → Powersoft)"
                                  % ip)
        if response.status == 409:
            raise PermissionError("%s: controlled by an ArmoniaPlus system (Dante Domain "
                                  "Manager): change it from ArmoniaPlus" % ip)
        if response.status >= 400:
            raise urllib.error.HTTPError("https://%s:%d/am" % (ip, PORT), response.status,
                                         response.reason, response.headers, None)
        return json.loads(data)
    finally:
        connection.close()


def _action(ip, action, user, password, timeout):
    """An ACTION request's first value; raises ValueError when the amplifier refuses it (its
    "result" is not 10)."""
    reply = _post(ip, {"type": "ACTION", "action": action}, user, password, timeout)
    try:
        value = reply["payload"]["action"]["values"][0]
    except (KeyError, IndexError, TypeError):
        raise ValueError("%s: unexpected reply %r" % (ip, reply)) from None
    if value.get("result") not in (None, RESULT_SUCCESS):
        raise ValueError("%s: the amplifier refused the request (result %r)"
                         % (ip, value.get("result")))
    return value


def read_standby(ip, user="powersoft", password="powersoft", timeout=3.0):
    """True if in standby, False if on. Raises on any failure (409 = DMD-controlled)."""
    value = _action(ip, {"type": "READ", "values": [{"id": STANDBY_ID, "single": True}]},
                    user, password, timeout)
    data = value.get("data") or {}
    standby = data.get("boolValue")
    # Once ArmoniaPlus has written it, an amplifier can report the value as a number.
    if standby is None and data.get("intValue") in (0, 1) and \
            not isinstance(data.get("intValue"), bool):
        standby = data["intValue"] == 1
    if not isinstance(standby, bool):
        raise ValueError("unexpected standby value %r" % data)
    return standby


def set_standby(ip, standby, user="powersoft", password="powersoft", timeout=3.0):
    """Put the amplifier in standby (True) or turn it on (False). Raises on any failure (401:
    login refused; 409: controlled by an ArmoniaPlus system)."""
    _action(ip, {"type": "WRITE", "values": [
        {"id": STANDBY_ID, "data": {"type": "BOOL", "boolValue": bool(standby)}}]},
        user, password, timeout)


def blink(ip, on=True, user="powersoft", password="powersoft", timeout=3.0):
    """Start (or stop) the amplifier's identify blink: DEVICE_MANAGEMENT BLINK / BLINK_OFF."""
    _post(ip, {"type": "SPECIALACTION", "specialAction": {
        "type": "DEVICE_MANAGEMENT",
        "deviceManagement": {"type": "BLINK" if on else "BLINK_OFF"}}}, user, password, timeout)
