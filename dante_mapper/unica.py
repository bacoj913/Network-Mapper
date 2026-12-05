"""Find Powersoft Unica amplifiers, read and set their standby, and make them blink.

The same protocol as the Armonia PoE power button (Powersoft-Armonia-System-powerup-switch):
a UDP broadcast to port 8004 that every Unica answers with "@?D" model FS firmware FS serial
... "!", and the third-party HTTPS API on port 4843 for the standby state. Blinking is the
API's DEVICE_MANAGEMENT special action (BLINK / BLINK_OFF), as listed in the Bitfocus Companion
module's notes on the Unica protocol.

Health (temperatures, fans, mains, protection) comes from the amplifier's unsolicited events:
a socket.io WebSocket at wss://AMP:4843/socket.io (logged in as the API is), where it sends
42["status-update", {"payload": {"readings": {"slows": {...}}}}] every few seconds (UNICA API
1.0.0.8, Unsolicited events):

    ali.temp_trasf_pfc_peak            the power supply's temperature (°C)
    ampli[n].temp_ch_a_peak | _b_peak  each output channel's temperature (°C, two a module)
    ext_state.moderate_over_temperature | high_over_temperature  near / over its limit
    ext_state.fan | mains | power_supply | generic_hw_fault
    ext_state.output_channels[n].protection | protection_thermal_limiting |
        protection_unrecoverable | generic_load_alarm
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


def _context():
    """TLS for the amplifiers: their certificates are self-signed, and their firmware may offer
    only older TLS versions and ciphers, which Python's defaults refuse."""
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
    return context


FANS = {1: "fan control short-circuited", 2: "fan stuck", 3: "fan broken"}
MAINS = {1: ("warning", "mains near overvoltage"), 2: ("error", "mains undervoltage"),
         3: ("error", "mains overvoltage"), 4: ("error", "mains fuse blown"),
         5: ("error", "mains fault"), 6: ("error", "no mains")}


def parse_slows(slows):
    """A slow meter's health: {"psu_temp", "temps": [°C for each output channel], "moderate",
    "high", "fan", "mains", "psu_limiter", "hw_fault", "outputs": [{"protection", "thermal",
    "unrecoverable", "load_alarm"}]}."""
    ext = slows.get("ext_state") or {}
    temps = []
    for module in slows.get("ampli") or []:
        for key in ("temp_ch_a_peak", "temp_ch_b_peak"):
            if isinstance(module.get(key), (int, float)):
                temps.append(round(float(module[key]), 1))
    psu = (slows.get("ali") or {}).get("temp_trasf_pfc_peak")
    return {"psu_temp": round(float(psu), 1) if isinstance(psu, (int, float)) else None,
            "temps": temps, "moderate": bool(ext.get("moderate_over_temperature")),
            "high": bool(ext.get("high_over_temperature")), "fan": int(ext.get("fan") or 0),
            "mains": int(ext.get("mains") or 0),
            "psu_limiter": int(ext.get("power_supply") or 0) == 1,
            "hw_fault": bool(ext.get("generic_hw_fault")),
            "outputs": [{"protection": bool(o.get("protection")),
                         "thermal": bool(o.get("protection_thermal_limiting")),
                         "unrecoverable": bool(o.get("protection_unrecoverable")),
                         "load_alarm": bool(o.get("generic_load_alarm"))}
                        for o in ext.get("output_channels") or [] if isinstance(o, dict)]}


INPUT_FULL_DBU = 24.0  # dBu at the top of an input meter (0 dBFS on a Dante input)


def _db(ratio):
    """A linear ratio in dB (None for nothing to show)."""
    import math
    return 20 * math.log10(ratio) if isinstance(ratio, (int, float)) and ratio > 0 else None


def parse_meters(meters):
    """A fast meter's levels (UNICA API, readings "meters"): {"inputs": [dB under full scale,
    the selected source of each input], "outputs": [dB under clip, from its headroom],
    "input_clip": [bool], "output": [{"clip", "limit", "reduction" (dB), "signal"}],
    "volts", "amps", "clip_volts"}], "input_volts": [peak V], "dsp_load": %}."""
    inputs, clips, volts = [], [], []
    for ch in meters.get("source_selection") or []:
        if not isinstance(ch, dict):
            continue
        slot = ch.get("selected_backup") if ch.get("selected_backup") in (0, 1, 2, 3) else 0
        peak = ch.get("meter_peak_%d" % slot)
        volts.append(float(peak) if isinstance(peak, (int, float)) else None)
        dbu = _db((peak or 0) / 0.7746)
        inputs.append(None if dbu is None else dbu - INPUT_FULL_DBU)
        clips.append(bool(ch.get("signal_clipping_active")))
    outputs, states = [], []
    for ch in meters.get("output_process") or []:
        if not isinstance(ch, dict):
            continue
        room = _db(ch.get("meter_headroom"))  # (how far under clip: 1.0 is at clip)
        outputs.append(None if room is None else -room)
        total = ch.get("user_gain_reduction_total")
        clamp = ch.get("soa_gain_reduction_current_clamp_limiter")
        reduction = _db(min(x for x in (total, clamp, 1.0) if isinstance(x, (int, float))))
        v, a = ch.get("meter_v_post_peak"), ch.get("meter_i_post_peak")
        states.append({"volts": float(v) if isinstance(v, (int, float)) else None,
                       "amps": float(a) if isinstance(a, (int, float)) else None,
                       # (the voltage at clip: its peak voltage times its headroom)
                       "clip_volts": float(v) * float(ch["meter_headroom"]) if isinstance(
                           v, (int, float)) and v > 0 and isinstance(
                           ch.get("meter_headroom"), (int, float)) else None,
                       "clip": bool(ch.get("signal_clipping")),
                       "limit": reduction is not None and reduction < -0.1,
                       "reduction": round(reduction or 0.0, 1),
                       "signal": bool(ch.get("signal_presence"))})
    load = (meters.get("dsp_tskmgr") or {}).get("dsp_load_avg")
    return {"inputs": inputs, "outputs": outputs, "input_clip": clips, "output": states,
            "input_volts": volts,
            "dsp_load": round(float(load)) if isinstance(load, (int, float)) else None}


# The settings on the Controls page (UNICA API, Amplifier settings): {n} is the output.
OUT = "/Device/Audio/Presets/Live/OutputProcess/Channels/Channel-{n}/"
CONTROL_KEYS = {"Name": OUT + "Name", "Gain": OUT + "Gain/Value", "Mute": OUT + "Mute/Value",
                "Polarity": OUT + "OutPolarity/Value", "Delay": OUT + "OutDelay/Value"}
GPI_STANDBY = "/Device/Audio/Presets/Live/Generals/Gpi/Standby/Value"


def read_health(ip, user="powersoft", password="powersoft", timeout=5.0, connect=None):
    """The amplifier's health from its first slow status update (parse_slows). Raises
    OSError (or smartpanel.SmartPanelError) if it does not answer in `timeout`.
    `connect(host, port, timeout, path, headers)`: for tests."""
    from . import smartpanel
    login = base64.b64encode(("%s:%s" % (user, password)).encode()).decode()
    headers = (("Authorization", "Basic " + login),)
    path = "/socket.io/?EIO=4&transport=websocket"
    if connect is None:
        ws = smartpanel._Socket(ip, PORT, timeout, path, headers,
                                lambda sock: _context().wrap_socket(sock))
    else:
        ws = connect(ip, PORT, timeout, path, headers)
    deadline = time.monotonic() + timeout
    try:
        while time.monotonic() < deadline:
            ws.settimeout(max(0.1, deadline - time.monotonic()))
            message = ws.receive()
            if message.startswith("0"):  # (socket.io open: join its namespace)
                ws.send("40")
            elif message == "2":  # (a ping: answered)
                ws.send("3")
            elif message.startswith("42"):
                try:
                    kind, body = json.loads(message[2:])
                except ValueError:
                    continue
                slows = (((body or {}).get("payload") or {}).get("readings") or {}).get("slows")
                if kind == "status-update" and isinstance(slows, dict):
                    return parse_slows(slows)
    finally:
        ws.close()
    raise TimeoutError("%s: no status update in %g s" % (ip, timeout))


def problems(name, health):
    """[(severity, text)] about an amplifier's health."""
    out = []
    if not health:
        return out
    hot = max([t for t in health.get("temps") or []] + [health.get("psu_temp") or 0])
    if health.get("high"):
        out.append(("error", "%s: over temperature, in protection (%g °C)" % (name, hot)))
    elif health.get("moderate"):
        out.append(("warning", "%s: near its maximum temperature (%g °C)" % (name, hot)))
    if health.get("psu_limiter"):
        out.append(("warning", "%s: power supply thermal limiter on" % name))
    if health.get("fan"):
        out.append(("error", "%s: %s" % (name, FANS.get(health["fan"], "fan fault"))))
    if health.get("mains") in MAINS:
        severity, text = MAINS[health["mains"]]
        out.append((severity, "%s: %s" % (name, text)))
    if health.get("hw_fault"):
        out.append(("error", "%s: hardware fault, outputs muted (power cycle to recover)"
                    % name))
    for n, o in enumerate(health.get("outputs") or [], 1):
        if o.get("unrecoverable"):
            out.append(("error", "%s: Out %d critical fault (power cycle to recover)"
                        % (name, n)))
        elif o.get("protection"):
            out.append(("error", "%s: Out %d in protection, off" % (name, n)))
        elif o.get("thermal"):
            out.append(("warning", "%s: Out %d thermal limiter on" % (name, n)))
        if o.get("load_alarm"):
            out.append(("warning", "%s: Out %d load alarm" % (name, n)))
    return out


def changes(name, old, new):
    """[(severity, text)] for the Log: each health problem that started or cleared."""
    before = [text for _, text in problems(name, old)]  # (in order: the Log reads the same)
    now = problems(name, new)
    out = [(severity, text) for severity, text in now if text not in before]
    still = {text for _, text in now}
    out += [("info", text.replace(name + ": ", name + ": cleared: ", 1)) for text in before
            if text not in still]
    return out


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
    context = _context()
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
