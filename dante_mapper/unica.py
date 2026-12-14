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

from . import units
import base64
import functools
import http.client
import json
import math
import collections
import re
import socket
import ssl
import threading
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


RECEIVE_BUFFER = 1 << 20  # bytes: discovery replies from every amplifier at once


def is_powersoft(maker):
    """Whether a Dante device's maker is Powersoft: "Powersoft", or "Powersft" as some amplifier
    models announce it."""
    return str(maker or "").lower().startswith(("powersoft", "powersft"))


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


KNOWN = {}  # ({IP: {"model", "firmware", "serial"}} from the last discovery reply: for an
# amplifier that stops answering discovery while its HTTPS API still works)


def discover(duration=2.0, interface_ip=None, broadcast=None, card=None, targets=()):
    """{ip: {"model", "firmware", "serial", "ip", "addresses"}} for every Unica that answers:
    one entry per amplifier (by serial), under the first address it answered from; an
    amplifier that answers from more than one address lists them all in "addresses".
    `broadcast` is the subnet's broadcast address, which receives the request in addition to
    255.255.255.255. `card`: the network card to broadcast from (its name). The request is sent
    from port 50004, as the Armonia button sends it (another port when that one is taken).
    `targets`: addresses to ask directly, in place of the broadcast (an amplifier whose reply
    to the broadcast was lost)."""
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
    try:  # (every amplifier answers at once: room for all their replies, not the default)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, RECEIVE_BUFFER)
    except OSError:
        pass
    try:
        start = time.monotonic()
        deadline = start + duration
        sends = 0
        # Asked three times, spread over the time (UDP packets may be lost, and replies that
        # all arrive at once can be dropped), collecting replies until the deadline.
        while time.monotonic() < deadline:
            if sends < 3 and time.monotonic() >= start + sends * duration / 3.0:
                for target in set(targets) or {"255.255.255.255",
                                               broadcast or "255.255.255.255"}:
                    try:
                        sock.sendto(discovery_request(), (target, DISCOVERY_PORT))
                    except OSError:
                        pass
                sends += 1
            next_send = start + sends * duration / 3.0 if sends < 3 else deadline
            sock.settimeout(max(0.02, min(0.5, next_send - time.monotonic(),
                                          deadline - time.monotonic())))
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
            KNOWN[ip] = {k: info[k] for k in ("model", "firmware", "serial")}
            if reply[2]:
                by_serial[reply[2]] = info
    except OSError:
        pass
    finally:
        sock.close()
    return found


@functools.lru_cache(maxsize=None)  # (one for every connection: making one loads the
def _context():  # system's certificates, unused here, 20 ms each time)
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
FANS_SHORT = {1: "Short", 2: "Stuck", 3: "Broken"}  # (Status: a cell's text)
MAINS_SHORT = {1: "Near Over", 2: "Under", 3: "Over", 4: "Fuse", 5: "Fault", 6: "None"}


def retry_state(info):
    """Whether an amplifier whose standby was not read at the scan is asked again: its API
    did not answer that once (busy, a timeout); not one locked by Dante Domain Manager (HTTP
    409) or not found by discovery."""
    error = info.get("state_error") or ""
    return bool(error) and "409" not in error and not info.get("dmd") and \
        not error.startswith("Not answering")


def fan_text(code):
    """A fan fault as the amplifier reports it: "Fault code 3: fan broken" ("" for none; a
    code not in the API's list: "fan fault")."""
    return "Fault code %d: %s" % (code, FANS.get(code, "fan fault")) if code else ""


MAINS = {1: ("warning", "mains near overvoltage"), 2: ("error", "mains undervoltage"),
         3: ("error", "mains overvoltage"), 4: ("error", "mains fuse blown"),
         5: ("error", "mains fault"), 6: ("error", "no mains")}


def mains_state(code):
    """A mains code as (severity, "Fault code 2: mains undervoltage"); None for 0 (OK). A code
    not in the API's list: an error, "mains fault"."""
    if not code:
        return None
    severity, text = MAINS.get(code, ("error", "mains fault"))
    return severity, "Fault code %d: %s" % (code, text)


# The status fields read (ext_state, and each of its output_channels): any other one not 0
# is reported with its name and value, so that no code the amplifier sends is lost.
# (all the fields UNICA API 1.0.0.8 lists: any other is reserved by Powersoft)
EXT_KNOWN = {"moderate_over_temperature", "high_over_temperature", "fan", "mains",
             "power_supply", "standby", "generic_hw_fault", "input_channels", "output_channels"}
OUTPUT_KNOWN = {"protection", "protection_thermal_limiting", "protection_unrecoverable",
                "generic_load_alarm", "pilot_tone_voltage", "load_monitor", "load_detect"}
INPUT_KNOWN = {"pilot_tone_detect"}
# An output's alarms that are false when out of range (true: in range, disabled or not
# available), each with its text (ext_state output_channels). Not reported: the slow
# output_process readings (pilot tone and impedance detected: false whenever no pilot tone is
# used) and the inputs' pilot_tone_detect (false on every input of an amplifier in normal use).
OUTPUT_RANGE = (("pilot_tone_voltage", "pilot tone voltage out of range"),
                ("load_monitor", "load monitor out of range"),
                ("load_detect", "load detect out of range"))


def _unread(ext):
    """[(label, value)]: the status fields not read above whose value is not 0 / false."""
    def flagged(value):
        return isinstance(value, (bool, int, float)) and value
    out = [(key, ext[key]) for key in sorted(ext) if key not in EXT_KNOWN and flagged(ext[key])]
    for label, known, rows in (("Out", OUTPUT_KNOWN, ext.get("output_channels")),
                               ("In", INPUT_KNOWN, ext.get("input_channels"))):
        for n, o in enumerate(rows or [], 1):
            if isinstance(o, dict):
                out += [("%s %d %s" % (label, n, key), o[key]) for key in sorted(o)
                        if key not in known and flagged(o[key])]
    return out


def _out_of_range(o):
    """[text]: an output's alarms out of range (OUTPUT_RANGE)."""
    return [text for key, text in OUTPUT_RANGE if o.get(key) is False]


def model_outputs(model):
    """The number of output channels of a Powersoft model: by the identifier discovery reports
    (its first digit: "8L-4K" a Unica 4K8, 8; "4XL-12K" a Unica 12K4, 4), or by its name: X4 4,
    X8 8, Quattrocanali 4, Ottocanali 8, Duecanali 2, Mezzo and T series by their last digit
    (Mezzo 604 4, T302 2); None when not known. (Not from the amplifier's keys: they are 8
    wide, Channel-{0:7}, on every model.)"""
    name = str(model or "").strip().lower()
    found = re.match(r"^([248])x?l-", name)
    if found:
        return int(found.group(1))
    found = re.search(r"\bx(4|8)l?\b", name)  # (X4L, X8L too)
    if found:
        return int(found.group(1))
    for word, count in (("quattrocanali", 4), ("ottocanali", 8), ("duecanali", 2)):
        if word in name:
            return count
    found = re.search(r"\b(?:mezzo\s*|t)\d{2}([24])\b", name)
    return int(found.group(1)) if found else None


# Each model's maximum unclipped output voltage (V peak, from Powersoft's data sheets): the
# top of its output meter's color scale. Unica: by channels and size ("8L-4K", "Unica 4K8").
UNICA_8CH_VOLTS = 160.0  # (2K8, 4K8, 8K8)
UNICA_4CH_VOLTS = {5: 140.0, 9: 170.0, 12: 195.0, 16: 220.0}
QUATTRO_VOLTS = {"1204": 70.0, "2404": 100.0, "4804": 139.0, "8804": 175.0}
OTTO_VOLTS = {4: 65.0, 8: 90.0, 12: 116.6}


def rated_volts(model):
    """A Powersoft model's maximum unclipped output voltage (V peak); None when not known."""
    name = str(model or "").strip().lower()
    found = re.match(r"^([248])x?l-(\d+)k", name) or \
        re.search(r"\bunica\s*(\d+)k([248])\b", name)
    if found:
        a, b = int(found.group(1)), int(found.group(2))
        channels, size = (a, b) if name[0].isdigit() else (b, a)
        return UNICA_8CH_VOLTS if channels == 8 else UNICA_4CH_VOLTS.get(size)
    if re.search(r"\bx4l\b", name):
        return 300.0
    if re.search(r"\bx8\b", name):
        return 175.0
    found = re.search(r"quattrocanali\s*(\d{4})", name)
    if found:
        return QUATTRO_VOLTS.get(found.group(1))
    found = re.search(r"ottocanali\s*(\d+)k4", name)
    if found:
        return OTTO_VOLTS.get(int(found.group(1)))
    return None


# Line level detection (a line output card on an X series or Unica amplifier): the outputs
# clip at line level, a few volts, not at the model's speaker voltage. Seen from the meters:
# the voltage times the headroom (how far under clip, as a ratio) is the clip voltage. Under
# LINE_MAX_V: metered as dB under clip, as Armonia does, not on the volts scale.
LINE_MAX_V = 30.0  # V peak: speaker outputs clip at 100 V and more
CLIP_SAMPLES = 40  # the estimates kept for each amplifier
CLIP_ESTIMATES = {}  # amplifier (its address) -> deque of clip voltages seen
LINE_ROOM = 60.0  # dB: an estimate only from an output within this of clip
LINE_SAVED = {}  # amplifier -> its line outputs' clip voltage, kept between runs
LINE_HOLD_DB = 1.5  # dB: the clip found is kept until an estimate is further from it
LINE_HOOK = []  # [function(LINE_SAVED)]: called when LINE_SAVED changes (the app saves it)


def line_clip(key, states=()):
    """An amplifier's clip voltage when its outputs are line outputs (else None), from the
    output states of its meters (parse_meters "output"), added to those seen before. Only
    outputs with signal count (at least 0.05 V, within LINE_ROOM of clip). Before any
    estimate: the one saved from an earlier run (LINE_SAVED)."""
    seen = CLIP_ESTIMATES.get(key)
    for s in states or ():
        v, room = s.get("volts"), s.get("headroom")
        if isinstance(v, (int, float)) and v >= 0.05 and room is not None and \
                room < LINE_ROOM:
            if seen is None:
                seen = CLIP_ESTIMATES[key] = collections.deque(maxlen=CLIP_SAMPLES)
            seen.append(v * 10 ** (room / 20.0))
    if not seen:
        return LINE_SAVED.get(key)
    clip = sorted(seen)[len(seen) // 2]
    clip = clip if clip < LINE_MAX_V else None
    saved = LINE_SAVED.get(key)
    if clip is None and saved is not None and len(seen) >= CLIP_SAMPLES // 2:
        del LINE_SAVED[key]  # (speaker outputs now: the amp or its card changed)
    elif clip is not None and (saved is None or abs(20 * math.log10(clip / saved)) >
                               LINE_HOLD_DB):
        LINE_SAVED[key] = clip = round(clip, 2)
    else:
        return saved if clip is not None else None  # (held: the scale does not move)
    for hook in LINE_HOOK:
        hook(LINE_SAVED)
    return clip


def parse_slows(slows):
    """A slow meter's health: {"psu_temp", "temps": [°C of each amplifier module's side A and
    B, module by module: 4 modules on every model, not one per output], "moderate",
    "high", "fan", "mains", "psu" (its code: 1 the thermal limiter), "psu_limiter", "hw_fault",
    "unread": [(field, value)] (status fields the API does not list, not 0), "outputs":
    [{"protection", "thermal", "unrecoverable", "load_alarm", "range": [its checks out of
    range]}], "inputs": [{"pilot_tone": its pilot_tone_detect, not a fault}]} (every output
    and input sent: 8 whatever the model; problems counts the model's)."""
    ext = slows.get("ext_state") or {}
    temps = []
    for module in slows.get("ampli") or []:
        for key in ("temp_ch_a_peak", "temp_ch_b_peak"):
            if isinstance(module.get(key), (int, float)):
                temps.append(round(float(module[key]), 1))
    psu = (slows.get("ali") or {}).get("temp_trasf_pfc_peak")
    arm = slows.get("arm_info_slow") or {}
    return {"psu_temp": round(float(psu), 1) if isinstance(psu, (int, float)) else None,
            "temps": temps, "moderate": bool(ext.get("moderate_over_temperature")),
            "high": bool(ext.get("high_over_temperature")), "fan": int(ext.get("fan") or 0),
            "mains": int(ext.get("mains") or 0),
            "psu": int(ext.get("power_supply") or 0),
            "psu_limiter": int(ext.get("power_supply") or 0) == 1,
            "unread": _unread(ext),
            "hw_fault": bool(ext.get("generic_hw_fault")),
            "standby": bool(ext.get("standby")) if "standby" in ext else None,
            "outputs": [{"protection": bool(o.get("protection")),
                         "thermal": bool(o.get("protection_thermal_limiting")),
                         "unrecoverable": bool(o.get("protection_unrecoverable")),
                         "load_alarm": bool(o.get("generic_load_alarm")),
                         "range": _out_of_range(o)}
                        for n, o in enumerate(ext.get("output_channels") or [])
                        if isinstance(o, dict)],
            "inputs": [{"pilot_tone": o.get("pilot_tone_detect") is not False}
                       for o in ext.get("input_channels") or [] if isinstance(o, dict)],
            # (each input's pilot tone on each source slot, whatever its priority: firmware
            # 1.12.0.531 and later; None: not sent)
            "slot_pilot": [[o.get("pilot_tone_detected_actual_%d" % k)
                            if isinstance(o.get("pilot_tone_detected_actual_%d" % k), bool)
                            else None for k in range(4)]
                           for o in slows.get("source_selection") or [] if isinstance(o, dict)],
            "power": _power(slows.get("ali") or {}),
            "system": {key: _num(arm.get(field)) for key, field in SYSTEM_FIELDS
                       if _num(arm.get(field)) is not None},
            "loads": [_load(o) for o in slows.get("output_process") or []
                      if isinstance(o, dict)]}


# The amplifier's processor: (key in health["system"], its arm_info_slow field).
SYSTEM_FIELDS = (("cpu", "cpu_usage"), ("memory", "memory_usage"),
                 ("memory_free_mb", "memory_free_mb"), ("disk", "disk_usage"),
                 ("disk_free_mb", "disk_free_mb"))


def _num(value):
    return round(float(value), 3) if isinstance(value, (int, float)) and \
        not isinstance(value, bool) else None


def _power(ali):
    """Mains from the slow meter's "ali": {"phases", "volts", "volts_peak", "amps",
    "amps_peak", "watts_peak"} (the current's field is I_mains_… in the API's table and
    i_mains_… in its example: either)."""
    get = (lambda *names: next((_num(ali[n]) for n in names if _num(ali.get(n)) is not None),
                               None))
    out = {"phases": get("mains_n_phases"), "volts": get("v_mains_rms"),
           "volts_peak": get("v_mains_peak"), "amps": get("I_mains_rms", "i_mains_rms"),
           "amps_peak": get("I_mains_peak", "i_mains_peak"),
           "watts_peak": get("active_power_peak")}
    return {k: v for k, v in out.items() if v is not None}


def _load(o):
    """An output's load from the slow meter's output_process: {"ohms" (nominal impedance,
    None when the amp cannot read it), "in_range" (False: out of the nominal impedance
    limits), "pilot_volts", "pilot_ohms" (None when not valid), "pilot" (the pilot tone
    detected)}."""
    return {"ohms": _num(o.get("detection_nominal_impedence_rms"))
            if o.get("nominal_impedance_validity") else None,
            "in_range": o.get("detected_nominal_impedence") is not False,
            "pilot_volts": _num(o.get("pilot_tone_detection_rms"))
            if o.get("pilot_tone_validity") else None,
            "pilot_ohms": _num(o.get("pilot_tone_detection_impedence_rms"))
            if o.get("pilot_tone_impedance_validity") else None,
            "pilot": bool(o.get("pilot_tone_detected"))}


# dBu at 0 dBFS on a Dante input, the top of an input meter (Settings → Meter Reference):
# EBU R68 +18 dBu (0 dBu at -18 dBFS, as most consoles), SMPTE RP155 +24 dBu (+4 dBu at -20).
REFERENCES = {"ebu": 18.0, "smpte": 24.0}
INPUT_FULL_DBU = REFERENCES["ebu"]


def set_reference(name):
    """The meters' reference: "ebu" or "smpte" (anything else: EBU)."""
    global INPUT_FULL_DBU
    INPUT_FULL_DBU = REFERENCES.get(name, REFERENCES["ebu"])


# The peak voltage of a 0 dBu sine: 0 dBu is 0.7746 V RMS, and the amp reports peak voltages
# (a peak compared with 0.7746 V reads 3 dB high).
DBU_PEAK_V = 0.7746 * 2 ** 0.5


def _db(ratio):
    """A linear ratio in dB (None for nothing to show)."""
    import math
    return 20 * math.log10(ratio) if isinstance(ratio, (int, float)) and ratio > 0 else None


# Each output's gain reduction by limiter over time, while the app runs: {(ip, limiter key,
# output index from 0): deque of (time, dB)}. A point for each change, else one a second.
GR_HISTORY = {}
GR_KEEP = 20000  # points kept for each (about 30 min while a limiter moves at 10 a second)
_GR_LOCK = threading.Lock()


def note_reductions(ip, meters, now=None):
    """Add a reading's gain reductions (parse_meters) to GR_HISTORY."""
    now = time.time() if now is None else now
    with _GR_LOCK:
        for n, state in enumerate(meters.get("output") or []):
            for key, db in (state.get("limiters") or {}).items():
                points = GR_HISTORY.get((ip, key, n))
                if points is None:
                    points = GR_HISTORY[(ip, key, n)] = collections.deque(maxlen=GR_KEEP)
                if not points or points[-1][1] != db or now - points[-1][0] >= 1.0:
                    points.append((now, db))


def reduction_history(ip, key, n, since=0.0):
    """[(time, dB)] of one output's limiter from `since` (GR_HISTORY), oldest first; with
    the point before `since`, so a line starts at the left edge."""
    with _GR_LOCK:
        points = list(GR_HISTORY.get((ip, key, n)) or ())
    first = next((k for k, (t, _) in enumerate(points) if t >= since), len(points))
    return points[max(0, first - 1):]


# Each meter's level over time, while the app runs: {(ip, "in" or "out", index from 0):
# LevelRing}. A point each LEVEL_STEP seconds: that time's highest peak and RMS (inputs in
# dBFS, outputs in dBu from the voltage).
LEVEL_HISTORY = {}
LEVEL_STEP = 0.5
LEVEL_KEEP = 3600  # points (30 min)


class LevelRing:
    """A meter's points, oldest dropped first, in compact arrays (every amplifier's channels
    are kept while Monitoring is open)."""

    def __init__(self, size=LEVEL_KEEP):
        import array
        self.size, self.count, self.next = size, 0, 0
        self.times = array.array("d", bytes(8 * size))
        self.peaks = array.array("d", bytes(8 * size))
        self.rmss = array.array("d", bytes(8 * size))
        self.bucket = None  # [start, peak, rms]: the point being gathered

    def add(self, now, peak, rms):
        if self.bucket is not None and now - self.bucket[0] < LEVEL_STEP:
            self.bucket[1] = _most(self.bucket[1], peak)
            self.bucket[2] = _most(self.bucket[2], rms)
            return
        if self.bucket is not None:
            self._keep(*self.bucket)
        self.bucket = [now, peak, rms]

    def _keep(self, t, peak, rms):
        nan = float("nan")
        self.times[self.next] = t
        self.peaks[self.next] = nan if peak is None else peak
        self.rmss[self.next] = nan if rms is None else rms
        self.next = (self.next + 1) % self.size
        self.count = min(self.size, self.count + 1)

    def points(self, since=0.0):
        """[(time, peak, rms)] from `since`, oldest first (None: not read); with the point
        being gathered."""
        def value(x):
            return None if x != x else x
        out = []
        for k in range(self.count):
            i = (self.next - self.count + k) % self.size
            if self.times[i] >= since:
                out.append((self.times[i], value(self.peaks[i]), value(self.rmss[i])))
        if self.bucket is not None:
            out.append(tuple(self.bucket))
        return out


def _most(a, b):
    return b if a is None else a if b is None else max(a, b)


def _dbu(volts, ref):
    return _db(volts / ref) if isinstance(volts, (int, float)) and volts > 0 else None


def note_levels(ip, meters, now=None):
    """Add a reading's levels (parse_meters) to LEVEL_HISTORY."""
    now = time.time() if now is None else now
    rms = meters.get("input_rms") or []
    points = [("in", n, peak, rms[n] if n < len(rms) else None)
              for n, peak in enumerate(meters.get("inputs") or [])]
    points += [("out", n, _dbu(s.get("volts"), DBU_PEAK_V), _dbu(s.get("volts_rms"), 0.7746))
               for n, s in enumerate(meters.get("output") or [])]
    with _GR_LOCK:
        for kind, n, peak, level in points:
            ring = LEVEL_HISTORY.get((ip, kind, n))
            if ring is None:
                ring = LEVEL_HISTORY[(ip, kind, n)] = LevelRing()
            ring.add(now, peak, level)


def level_history(ip, kind, n, since=0.0):
    """[(time, peak, rms)] of one meter from `since` (LEVEL_HISTORY), oldest first."""
    with _GR_LOCK:
        ring = LEVEL_HISTORY.get((ip, kind, n))
        return ring.points(since) if ring is not None else []


SAVE_STEP = 2.0  # s: a saved map's gain reduction and levels, a point each (the most then)


def save_histories(devices=None, step=SAVE_STEP):
    """The gain reduction and level histories as JSON-ready data for a saved map (`devices`:
    their addresses only), a point each `step` seconds: the most reduction, the highest peak
    and RMS then."""
    def keep(ip):
        return devices is None or ip in devices
    out = {"reduction": [], "levels": []}
    with _GR_LOCK:
        for (ip, key, n), points in GR_HISTORY.items():
            if not keep(ip):
                continue
            kept, bucket = [], None
            for t, db in points:
                if bucket is not None and t - bucket[0] < step:
                    bucket[1] = db if bucket[1] is None else bucket[1] if db is None else \
                        min(bucket[1], db)
                    continue
                if bucket is not None:
                    kept.append(bucket)
                bucket = [t, db]
            if bucket is not None:
                kept.append(bucket)
            out["reduction"].append([[ip, key, n], kept])
        for (ip, kind, n), ring in LEVEL_HISTORY.items():
            if not keep(ip):
                continue
            kept, bucket = [], None
            for t, peak, rms in ring.points():
                if bucket is not None and t - bucket[0] < step:
                    bucket[1], bucket[2] = _most(bucket[1], peak), _most(bucket[2], rms)
                    continue
                if bucket is not None:
                    kept.append(bucket)
                bucket = [t, peak, rms]
            if bucket is not None:
                kept.append(bucket)
            out["levels"].append([[ip, kind, n], kept])
    return out


def load_histories(data):
    """Add a saved map's gain reduction and level histories (save_histories) back, before the
    points already kept."""
    if not isinstance(data, dict):
        return
    with _GR_LOCK:
        for key, points in data.get("reduction") or []:
            if not (isinstance(key, list) and len(key) == 3 and isinstance(points, list)):
                continue
            key = tuple(key)
            kept = [(p[0], p[1]) for p in points if isinstance(p, list) and len(p) == 2]
            mine = list(GR_HISTORY.get(key) or ())
            GR_HISTORY[key] = collections.deque(sorted(kept + mine, key=lambda p: p[0]),
                                                maxlen=GR_KEEP)
        for key, points in data.get("levels") or []:
            if not (isinstance(key, list) and len(key) == 3 and isinstance(points, list)):
                continue
            key = tuple(key)
            old = LEVEL_HISTORY.get(key)
            mine = old.points() if old is not None else []
            ring = LEVEL_HISTORY[key] = LevelRing()
            kept = [tuple(p) for p in points if isinstance(p, list) and len(p) == 3]
            for t, peak, rms in sorted(kept + mine, key=lambda p: p[0])[-LEVEL_KEEP:]:
                ring._keep(t, peak, rms)


def active_limiter(limiters):
    """The name of the limiter reducing the most gain (not the totals), None for none."""
    db, key = min(((db, key) for key, db in (limiters or {}).items()
                   if key not in ("total", "soa_total") and db is not None),
                  default=(0.0, None))
    return LIMITER_NAMES[key] if db < -0.1 else None


def hold_peaks(held, meters):
    """Two meter readings (parse_meters) as one: each level, voltage and current at its
    highest, each clip or limit flag on if either had it, each gain reduction at its most;
    the rest as in the newer (`meters`). `held` None: `meters`."""
    if not held:
        return meters

    def most(a, b, pick=max):
        return [x if y is None else y if x is None else pick(x, y)
                for x, y in zip(a, b)] + list(b[len(a):])
    out = dict(meters)
    for key in ("inputs", "input_rms", "outputs", "input_volts"):
        out[key] = most(held.get(key) or [], meters.get(key) or [])
    out["input_clip"] = [bool(x) or bool(y) for x, y in zip(
        held.get("input_clip") or [], meters.get("input_clip") or [])] + \
        list((meters.get("input_clip") or [])[len(held.get("input_clip") or []):])
    out["slot_volts"] = [most(a, b) for a, b in zip(held.get("slot_volts") or [],
                                                    meters.get("slot_volts") or [])] + \
        list((meters.get("slot_volts") or [])[len(held.get("slot_volts") or []):])
    states = []
    for n, new in enumerate(meters.get("output") or []):
        old = (held.get("output") or [])[n:n + 1]
        if not old:
            states.append(new)
            continue
        old = old[0]
        state = dict(new)
        for key in ("volts", "amps", "volts_rms", "amps_rms"):
            state[key] = most([old.get(key)], [new.get(key)])[0]
        limiters = dict(new.get("limiters") or {})
        for key, db in (old.get("limiters") or {}).items():
            limiters[key] = most([db], [limiters.get(key)], min)[0]
        state["limiters"] = limiters
        state["active"] = active_limiter(limiters)
        for key in ("reduction", "limiter", "clamp"):
            state[key] = most([old.get(key)], [new.get(key)], min)[0]
        for key in ("clip", "limit", "signal"):
            state[key] = bool(old.get(key)) or bool(new.get(key))
        states.append(state)
    out["output"] = states
    return out


# An output's limiters (UNICA API, output_process): (key, its field, its name). Each one's gain
# reduction is a linear gain (1.0: none); a model sends only some of them.
LIMITERS = (("clip", "user_gain_reduction_clip_limiter", "Clip"),
            ("voltage_peak", "user_gain_reduction_voltage_peak_limiter", "Voltage Peak"),
            ("voltage_rms", "user_gain_reduction_voltage_rms_limiter", "Voltage RMS"),
            ("current_rms", "user_gain_reduction_current_rms_limiter", "Current RMS"),
            ("current_clamp", "user_gain_reduction_current_clamp_limiter", "Current Clamp"),
            ("power", "user_gain_reduction_power_limiter", "Power"),
            ("thermal", "user_gain_reduction_thermal_limiter", "Thermal"),
            ("soa_clamp", "soa_gain_reduction_current_clamp_limiter", "SOA Clamp"),
            ("soa_total", "soa_gain_reduction_total", "SOA Total"),
            ("total", "user_gain_reduction_total", "Total"))
LIMITER_NAMES = {key: name for key, _, name in LIMITERS}


def _reduction(gain):
    """A gain reduction as a linear gain (1.0: none), in dB (0 or less)."""
    db = _db(gain) if isinstance(gain, (int, float)) and not isinstance(gain, bool) else None
    return round(min(0.0, db), 1) if db is not None else 0.0


OHMS_MIN_A = 0.05  # A RMS: under it, volts / amps is noise (no signal into the load)


def _ohms(ch):
    """An output's load impedance now (Ω): the amp's mean real impedance ("nominal_impedence",
    deprecated in the API), else RMS volts / RMS amps; None without enough current."""
    z = _num(ch.get("nominal_impedence"))
    if z:
        return round(z, 2)
    v, a = _num(ch.get("meter_v_post_rms")), _num(ch.get("meter_i_post_rms"))
    return round(v / a, 2) if v is not None and a and a >= OHMS_MIN_A else None


def parse_meters(meters):
    """A fast meter's levels (UNICA API, readings "meters"): {"inputs": [dB under full scale,
    the selected source of each input], "outputs": [dB under clip, from its headroom],
    "input_clip": [bool], "output": [{"clip", "limit", "reduction" (dB: the larger),
    "limiter" (dB: the limiters' gain reduction), "clamp" (dB: the current clamp's), "signal",
    "volts", "amps" (peak), "volts_rms", "amps_rms", "ohms" (load, Ω), "limiters": {LIMITERS
    key: dB}, "active": the name of the limiter reducing the most}], "input_volts": [peak V],
    "selected": [the source in use of each input, 0-3: its slot (Src-n) in the input's source
    list (None: not read)], "present": [a source of the input has signal (None: not read)],
    "slot_volts": [[peak V of each slot, 0-3]], "dsp_load": %, "dsp_peak": %}."""
    inputs, clips, volts, selected, present, slots = [], [], [], [], [], []
    heard_now = []
    rms = []
    for ch in meters.get("source_selection") or []:
        if not isinstance(ch, dict):
            continue
        slot = ch.get("selected_backup") if ch.get("selected_backup") in (0, 1, 2, 3) else 0
        selected.append(ch.get("selected_backup") if ch.get("selected_backup") in (0, 1, 2, 3)
                        else None)
        peak = ch.get("meter_peak_%d" % slot)
        volts.append(float(peak) if isinstance(peak, (int, float)) else None)
        dbu = _db((peak or 0) / DBU_PEAK_V)
        inputs.append(None if dbu is None else dbu - INPUT_FULL_DBU)
        # (the amp's own RMS of the source: 0 dBu = 0.7746 V RMS; a full-scale sine reads
        # 0 dBFS, as its peak does)
        level = ch.get("meter_rms_%d" % slot)
        level = _db(level / 0.7746) if isinstance(level, (int, float)) and \
            not isinstance(level, bool) else None
        rms.append(None if level is None else level - INPUT_FULL_DBU)
        clips.append(bool(ch.get("signal_clipping_active")))
        on = ch.get("signal_presence_active")
        present.append(bool(on) if isinstance(on, (bool, int, float)) else None)
        slots.append([float(v) if isinstance(v, (int, float)) and not isinstance(v, bool)
                      else None for v in (ch.get("meter_peak_%d" % k) for k in range(4))])
        # (the amp's own signal presence of each slot: over -60 dBu; None: not sent)
        heard_now.append([None if not isinstance(ch.get("signal_presence_%d" % k),
                                                 (int, float, bool))
                          else bool(ch["signal_presence_%d" % k]) for k in range(4)])
    outputs, states = [], []
    for ch in meters.get("output_process") or []:
        if not isinstance(ch, dict):
            continue
        room = _db(ch.get("meter_headroom"))  # (how far under clip: 1.0 is at clip)
        outputs.append(None if room is None else -room)
        total = ch.get("user_gain_reduction_total")
        clamp = ch.get("soa_gain_reduction_current_clamp_limiter")
        limiters = {key: _reduction(ch[field]) for key, field, _ in LIMITERS
                    if isinstance(ch.get(field), (int, float))}
        reduction = min(list(limiters.values()) + [0.0])  # (dB: the largest of them)
        v, a = ch.get("meter_v_post_peak"), ch.get("meter_i_post_peak")
        vr, ar = ch.get("meter_v_post_rms"), ch.get("meter_i_post_rms")
        states.append({"volts": float(v) if isinstance(v, (int, float)) else None,
                       "amps": float(a) if isinstance(a, (int, float)) else None,
                       "volts_rms": float(vr) if isinstance(vr, (int, float)) else None,
                       "amps_rms": float(ar) if isinstance(ar, (int, float)) else None,
                       "limiters": limiters, "active": active_limiter(limiters),
                       "clip": bool(ch.get("signal_clipping")),
                       "limit": reduction is not None and reduction < -0.1,
                       "reduction": round(reduction or 0.0, 1),
                       "limiter": _reduction(total), "clamp": _reduction(clamp),
                       "headroom": room, "ohms": _ohms(ch),
                       "signal": bool(ch.get("signal_presence"))})
    load = (meters.get("dsp_tskmgr") or {}).get("dsp_load_avg")
    peak = _num((meters.get("dsp_tskmgr") or {}).get("dsp_load_peak"))
    return {"inputs": inputs, "input_rms": rms, "outputs": outputs, "input_clip": clips,
            "output": states,
            "input_volts": volts, "selected": selected, "present": present,
            "slot_volts": slots, "slot_signal": heard_now,
            "dsp_load": round(float(load)) if isinstance(load, (int, float)) else None,
            "dsp_peak": None if peak is None else round(peak)}


# The settings on the Controls page (UNICA API, Amplifier settings): {n} is the output.
# Gain: the channel gain (System Processing); Speaker: the speaker gain (Speaker Processing);
# the rest from the output's way (Way Processing).
OUT = "/Device/Audio/Presets/Live/OutputProcess/Channels/Channel-{n}/"
CHANNEL = "/Device/Audio/Presets/Live/InputProcess/Channels/Channel-{n}/"
SPEAKER = "/Device/Audio/Presets/Live/PreOutputProcess/Channels/Channel-{n}/"
CONTROL_KEYS = {"Name": OUT + "Name", "Gain": CHANNEL + "Gain/Value",
                "Speaker Gain": SPEAKER + "Gain/Value", "Mute": OUT + "Mute/Value",
                "Polarity": OUT + "OutPolarity/Value", "Delay": OUT + "OutDelay/Value"}
WAY_CONTROLS = {k: CONTROL_KEYS[k] for k in ("Mute", "Polarity", "Delay")}
CHANNEL_CONTROLS = {"Mute": CHANNEL + "Mute/Value", "Polarity": CHANNEL + "InPolarity/Value",
                    "Delay": CHANNEL + "InDelay/Value"}
DELAY_MS = {"way": 100.0, "channel": 2000.0}  # (OutDelay: up to 0.1 s; InDelay: up to 2 s)


def set_channel_controls(on):
    """Mute, polarity and delay read and changed on the channel (System Processing, as the
    channel gain), or on the way (Way Processing): Settings → Beta."""
    global MAX_DELAY_MS
    CONTROL_KEYS.update(CHANNEL_CONTROLS if on else WAY_CONTROLS)
    MAX_DELAY_MS = DELAY_MS["channel" if on else "way"]


# Each input's source selection: its four sources (SOURCES) and their priority order.
SRC = "/Device/Audio/Presets/Live/SourceSelection/RoutingChannel-{n}/Src-{k}/Value"
PRIORITY = "/Device/Audio/Presets/Live/SourceSelection/BackupStrategy/BackupStrategy-{n}/" \
    "Priority-{k}/Value"
BACKUP_ON = "/Device/Audio/Presets/Live/SourceSelection/BackupStrategy/BackupStrategy-{n}/" \
    "Enable/Value"
# Manual source selection and the priority it starts on (what the values mean is not in the
# API: shown as read, in the Status window, to find out).
MANUAL = "/Device/Audio/Presets/Live/SourceSelection/BackupStrategy/BackupStrategy-{n}/" \
    "Manual/Value"
SECONDARY_MANUAL = "/Device/Audio/Presets/Live/SourceSelection/BackupStrategy/" \
    "BackupStrategy-{n}/SecondaryManual/Value"
DEFAULT_PRIORITY = "/Device/Audio/Presets/Live/SourceSelection/BackupStrategy/" \
    "BackupStrategy-{n}/DefaultPriority/Value"
# What makes an input go to its next priority: signal under -60 dBu, or under a custom
# threshold for each slot (linear: 0.7746 is 0 dBu), or the input's pilot tone out of its
# limits (linear) at its frequency.
STRATEGY = "/Device/Audio/Presets/Live/SourceSelection/BackupStrategy/BackupStrategy-{n}/"
THRESHOLD_ON = STRATEGY + "CustomThresholdSignalDetect/Enable/Value"
THRESHOLD = STRATEGY + "CustomThresholdSignalDetect/Src-{k}/Value"
PILOT_KEYS = (("pilot_on", STRATEGY + "PilotTone/Enable/Value"),
              ("pilot_low", STRATEGY + "PilotTone/Low/Value"),
              ("pilot_high", STRATEGY + "PilotTone/High/Value"),
              ("pilot_freq", STRATEGY + "PilotTone/Freq/Value"))
SWITCH_KEYS = (("manual", MANUAL), ("secondary_manual", SECONDARY_MANUAL),
               ("default_priority", DEFAULT_PRIORITY), ("threshold_on", THRESHOLD_ON)) + \
    PILOT_KEYS
SOURCES = {-1: None}  # (Source Routing's values: 0 Analog 1, 1 AES3 1, 2 Dante 1, 3 Dante 9..)
for _i in range(8):
    SOURCES.update({4 * _i: "Analog %d" % (_i + 1), 4 * _i + 1: "AES3 %d" % (_i + 1),
                    4 * _i + 2: "Dante %d" % (_i + 1), 4 * _i + 3: "Dante %d" % (_i + 9)})
SOURCE_VALUES = {name: v for v, name in SOURCES.items() if name}


def source_choices(count, current=()):
    """The sources an input can take on an amplifier of `count` channels: "None", then
    Dante, Analog and AES3 1..count (and any source in `current`)."""
    names = ["Dante %d" % (i + 1) for i in range(count)] + \
        ["Analog %d" % (i + 1) for i in range(count)] + \
        ["AES3 %d" % (i + 1) for i in range(count)]
    names += [n for n in current if n and n not in names and n in SOURCE_VALUES]
    return ["None"] + names


# The input matrix: each output's mix of the inputs (Channel-{n}: output n; Gain-{k} and
# Mute-{k}: input k's crosspoint), and each input's mute in it.
MATRIX = "/Device/Audio/Presets/Live/InputMatrix/"
MATRIX_GAIN = MATRIX + "Channels/Channel-{n}/Gain-{k}/Value"
MATRIX_MUTE = MATRIX + "Channels/Channel-{n}/Mute-{k}/Value"
MATRIX_IN_MUTE = MATRIX + "InMute-{k}/Value"
MATRIX_OFF = 0.0011  # (a crosspoint gain at or under this is off: its minimum is 0.00099)
GPI_STANDBY = "/Device/Audio/Presets/Live/Generals/Gpi/Standby/Value"
# GPIO: the GPI that controls each speaker's VCA and mute (-1: none; the API has 6 of each),
# and each GPO's function (GPO_FUNCTIONS) and the channel it watches (pilot tone,
# impedance). A pin is a GPI or a GPO, not both.
GPI_VCA = "/Device/Audio/Presets/Live/Generals/Gpi/Vca-{n}/Value"
GPI_MUTE = "/Device/Audio/Presets/Live/Generals/Gpi/Mute-{n}/Value"
GPO_GENERAL = "/Device/Audio/Presets/Live/Generals/Gpo/Gpo-{n}/General/Value"
GPO_TYPE = "/Device/Audio/Presets/Live/Generals/Gpo/Gpo-{n}/Type/Value"
GPI_SPEAKERS, GPI_PINS, GPO_PINS = 6, 8, 7
GPO_FUNCTIONS = {-1: "Not Configured", 0: "Alarm + Standby", 1: "Standby", 2: "5 V",
                 3: "GND", 4: "Input Pilot Tone", 5: "Nominal Impedance"}
GPO_CHANNEL = (4, 5)  # (the functions that watch a channel: GPO_TYPE)
TYPES = {10: "stringValue", 20: "floatValue", 30: "intValue", 40: "boolValue",
         60: "uintValue"}  # (a read reply's data type: its value's field)
MAX_DELAY_MS = 100.0  # (OutDelay: 0 to 0.1 s)


def _data_value(data):
    """A read reply's value: the field its type names (else the first value field)."""
    data = data or {}
    field = TYPES.get(data.get("type"))
    if field and field in data:
        return data[field]
    for field in TYPES.values():
        if field in data:
            return data[field]
    return None


def read_values(ip, keys, user="powersoft", password="powersoft", timeout=3.0):
    """{key: value} for each key the amplifier read (a key it could not read is left out),
    in one READ request."""
    reply = _post(ip, {"type": "ACTION", "action": {"type": "READ", "values": [
        {"id": key, "single": True} for key in keys]}}, user, password, timeout)
    try:
        values = reply["payload"]["action"]["values"]
    except (KeyError, TypeError):
        raise ValueError("%s: unexpected reply" % ip) from None
    return {v.get("id"): _data_value(v.get("data")) for v in values or []
            if isinstance(v, dict) and v.get("result") in (None, RESULT_SUCCESS)}


def control_keys(outputs):
    """The keys read for the Controls page: each output's (0-based in the key), the standby
    and the GPI standby."""
    return [key.format(n=n) for n in range(outputs) for key in CONTROL_KEYS.values()] + \
        [key.format(n=n, k=k) for n in range(outputs) for k in range(4)
         for key in (SRC, PRIORITY)] + \
        [BACKUP_ON.format(n=n) for n in range(outputs)] + \
        [key.format(n=n) for n in range(outputs) for _, key in SWITCH_KEYS] + \
        [THRESHOLD.format(n=n, k=k) for n in range(outputs) for k in range(4)] + \
        [key.format(n=n, k=k) for n in range(outputs) for k in range(outputs)
         for key in (MATRIX_GAIN, MATRIX_MUTE)] + \
        [MATRIX_IN_MUTE.format(k=k) for k in range(outputs)] + [STANDBY_ID, GPI_STANDBY] + \
        [key.format(n=n) for n in range(GPI_SPEAKERS) for key in (GPI_VCA, GPI_MUTE)] + \
        [key.format(n=n) for n in range(GPO_PINS) for key in (GPO_GENERAL, GPO_TYPE)]


def _int(value):
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def parse_gpio(values):
    """The GPIO settings: {"standby": GPI (0-based) or -1, "vca": [GPI or -1 for each
    speaker], "mute": [the same], "gpo": [{"function" (GPO_FUNCTIONS), "channel" (0-based or
    -1)}]}; None when none was read."""
    vca = [_int(values.get(GPI_VCA.format(n=n))) for n in range(GPI_SPEAKERS)]
    mute = [_int(values.get(GPI_MUTE.format(n=n))) for n in range(GPI_SPEAKERS)]
    gpo = [{"function": _int(values.get(GPO_GENERAL.format(n=n))),
            "channel": _int(values.get(GPO_TYPE.format(n=n)))} for n in range(GPO_PINS)]
    standby = _int(values.get(GPI_STANDBY))
    if standby is None and all(v is None for v in vca + mute) and \
            all(g["function"] is None for g in gpo):
        return None
    return {"standby": standby, "vca": vca, "mute": mute, "gpo": gpo}


def gpio_conflicts(gpio):
    """[pin from 1]: pins set as a GPI and as a GPO at once."""
    if not gpio:
        return []
    inputs = {v for v in [gpio.get("standby")] + list(gpio.get("vca") or []) +
              list(gpio.get("mute") or []) if isinstance(v, int) and v >= 0}
    outputs = {n for n, g in enumerate(gpio.get("gpo") or [])
               if isinstance(g.get("function"), int) and g["function"] >= 0}
    return sorted(n + 1 for n in inputs & outputs)


def gpio_change(controls, label, text):
    """Keep a GPIO change that was sent in the controls last read (`controls`: parse_controls),
    so the page and the next change start from it. Returns whether `label` is a GPIO one."""
    import re
    gpio = (controls or {}).get("gpio")
    if not gpio:
        return False
    match = re.match(r"(?:GPI Standby|Speaker ([1-6]) (VCA|Mute)|GPO ([1-7]) (Function|"
                     r"Channel))$", label)
    if not match:
        return False
    number = re.search(r"(\d+)$", text)
    pin = int(number.group(1)) - 1 if number and text != "None" else -1
    if label == "GPI Standby":
        gpio["standby"] = pin
    elif match.group(1):
        gpio[match.group(2).lower()][int(match.group(1)) - 1] = pin
    elif match.group(4) == "Function":
        codes = {v: k for k, v in GPO_FUNCTIONS.items()}
        gpio["gpo"][int(match.group(3)) - 1]["function"] = codes.get(text, -1)
    else:
        gpio["gpo"][int(match.group(3)) - 1]["channel"] = pin
    return True


def gpio_values(gpio):
    """{label: text} of the GPIO page: "GPI Standby" -> "GPI 2" or "None", "Speaker 1 VCA",
    "Speaker 1 Mute", "GPO 1 Function" -> "Standby", "GPO 1 Channel" -> "Ch 2" or "None"."""
    out = {}
    if not gpio:
        return out

    def pin(v):
        return None if v is None else "GPI %d" % (v + 1) if v >= 0 else "None"
    for label, v in [("GPI Standby", gpio.get("standby"))] + \
            [("Speaker %d VCA" % (n + 1), v) for n, v in enumerate(gpio.get("vca") or [])] + \
            [("Speaker %d Mute" % (n + 1), v) for n, v in enumerate(gpio.get("mute") or [])]:
        if pin(v) is not None:
            out[label] = pin(v)
    for n, g in enumerate(gpio.get("gpo") or []):
        if g.get("function") is not None:
            out["GPO %d Function" % (n + 1)] = GPO_FUNCTIONS.get(g["function"],
                                                                 "Code %d" % g["function"])
            channel = g.get("channel")
            out["GPO %d Channel" % (n + 1)] = "Ch %d" % (channel + 1) \
                if isinstance(channel, int) and channel >= 0 else "None"
    return out


def _level_dbu(value):
    """A linear level (0.7746 is 0 dBu) in dBu, or None."""
    if not isinstance(value, (int, float)) or isinstance(value, bool) or value <= 0:
        return None
    return round(20 * math.log10(value / 0.7746), 1)


def parse_controls(values, outputs):
    """The Controls page's values from read_values: {"outputs": [{"index" (from 1), "name",
    "gain" (the channel gain, dB), "speaker_gain" (dB), "mute", "invert", "delay" (ms),
    "sources" (the inputs the matrix sends to it, from 1; None: the matrix not read)}],
    "inputs": [{"index", "sources" (the names of its four sources, None: none), "priority"
    (the sources' places, first priority first), "backup" (the backup strategy on),
    "manual", "secondary_manual", "default_priority" (as read: SWITCH_KEYS)}],
    "standby", "standby_gpi", "gpio": parse_gpio}."""
    out = []
    for n in range(outputs):
        def get(name, n=n):
            return values.get(CONTROL_KEYS[name].format(n=n))
        gain, delay, speaker = get("Gain"), get("Delay"), get("Speaker Gain")
        out.append({"index": n + 1, "name": get("Name") or "",
                    "gain": None if _db(gain) is None else round(_db(gain), 1),
                    "speaker_gain": None if _db(speaker) is None else round(_db(speaker), 1),
                    "mute": None if get("Mute") is None else bool(get("Mute")),
                    "invert": None if get("Polarity") is None else bool(get("Polarity")),
                    "delay": None if not isinstance(delay, (int, float)) else
                    round(delay * 1000.0),
                    "sources": _matrix_sources(values, n, outputs)})
    inputs = []
    for n in range(outputs):  # (an input for each output: the matrix's inputs)
        sources = [values.get(SRC.format(n=n, k=k)) for k in range(4)]
        order = [values.get(PRIORITY.format(n=n, k=k)) for k in range(4)]
        if all(v is None for v in sources + order):
            continue
        inputs.append({"index": n + 1,
                       "sources": [SOURCES.get(v) if isinstance(v, int) else None
                                   for v in sources],
                       "priority": [v if v in (0, 1, 2, 3) else None for v in order],
                       "backup": values.get(BACKUP_ON.format(n=n)),
                       "thresholds": [_level_dbu(values.get(THRESHOLD.format(n=n, k=k)))
                                      for k in range(4)],
                       **{name: values.get(key.format(n=n)) for name, key in SWITCH_KEYS}})
    standby, gpi = values.get(STANDBY_ID), values.get(GPI_STANDBY)
    return {"outputs": out, "inputs": inputs, "matrix": parse_matrix(values, outputs),
            "gpio": parse_gpio(values),
            "standby": None if standby is None else bool(standby),
            "standby_gpi": gpi if isinstance(gpi, int) and not isinstance(gpi, bool)
            else None}


def parse_matrix(values, outputs):
    """The input matrix: {"gains": [[dB, or None: off] for each input] for each output],
    "mutes": [[bool]] the same way, "input_mutes": [bool]}, or None when it was not read."""
    gains = [[values.get(MATRIX_GAIN.format(n=n, k=k)) for k in range(outputs)]
             for n in range(outputs)]
    if all(g is None for row in gains for g in row):
        return None
    return {"gains": [[round(_db(g), 1) if isinstance(g, (int, float)) and g > MATRIX_OFF
                       else None for g in row] for row in gains],
            "mutes": [[bool(values.get(MATRIX_MUTE.format(n=n, k=k)))
                       for k in range(outputs)] for n in range(outputs)],
            "input_mutes": [bool(values.get(MATRIX_IN_MUTE.format(k=k)))
                            for k in range(outputs)]}


def _matrix_sources(values, n, inputs):
    """The inputs (from 1) the matrix sends to output n (from 0): a crosspoint not muted, its
    gain over the minimum, the input not muted. None when the matrix was not read."""
    gains = [values.get(MATRIX_GAIN.format(n=n, k=k)) for k in range(inputs)]
    if all(g is None for g in gains):
        return None
    return [k + 1 for k, g in enumerate(gains)
            if isinstance(g, (int, float)) and g > MATRIX_OFF
            and not values.get(MATRIX_MUTE.format(n=n, k=k))
            and not values.get(MATRIX_IN_MUTE.format(k=k))]


def routed_inputs(reading):
    """The inputs (from 1) the matrix sends to an output, or None when it was not read."""
    lists = [o.get("sources") for o in reading.get("outputs") or []]
    if not lists or any(s is None for s in lists):
        return None
    return {k for s in lists for k in s}


SIGNAL_V = DBU_PEAK_V * 10 ** (-60 / 20.0)  # (a slot over -60 dBu has signal)


def hear(heard, meters):
    """Add to `heard` ({input from 1: {slot}}) each slot that has signal in `meters`
    (parse_meters): the amp's own signal presence (signal_presence_k: over -60 dBu), else its
    peak level over SIGNAL_V. Returns `heard`."""
    flags = (meters or {}).get("slot_signal") or []
    for n, levels in enumerate((meters or {}).get("slot_volts") or []):
        for slot, volts in enumerate(levels or []):
            flag = flags[n][slot] if n < len(flags) and slot < len(flags[n] or []) else None
            if flag or (flag is None and volts is not None and volts > SIGNAL_V):
                heard.setdefault(n + 1, set()).add(slot)
    return heard


def input_sources(reading, heard=None, routed_only=True):
    """Each input's source in use: [{"index", "source" (its name), "rank" (1: the first
    priority), "backup"}], from the source lists (read_controls "inputs") and the meters'
    "selected" and "present". "selected" is the slot in use (Src-n; meter_peak_n is its
    level), and its priority is the place of that slot in the priority order (Priority-k).
    An input with no signal on any source (it reports slot 0) is left out, and one on a slot
    with no source. `routed_only`: only the inputs the matrix sends to an output
    (routed_inputs), when read.
    "backup": the input went down from a higher priority: one with a source, which has had
    signal (`heard`, from hear(): since the amplifier was first read; None: has signal now).
    Never while the routing is not read, nor for an input the matrix does not use."""
    meters = reading.get("meters") or {}
    if heard is None:
        heard = hear({}, meters)
    selected, present = meters.get("selected") or [], meters.get("present") or []
    routed = routed_inputs(reading)
    out = []
    for i in reading.get("inputs") or []:
        used = routed is not None and i["index"] in routed
        if routed_only and routed is not None and not used:
            continue
        n = i["index"] - 1
        slot = selected[n] if n < len(selected) else None
        if slot is None or (n < len(present) and present[n] is False):
            continue
        sources, order = i.get("sources") or [], i.get("priority") or []
        if sources and not (slot < len(sources) and sources[slot]):
            continue  # (on a slot with no source)
        place = order.index(slot) if slot in order else None
        higher = {k for k in order[:place or 0]
                  if k is not None and k < len(sources) and sources[k]}
        out.append({"index": i["index"],
                    "source": sources[slot] if slot < len(sources) else None,
                    "rank": None if place is None else place + 1,
                    "backup": used and bool(higher & heard.get(i["index"], set()))
                    and i.get("backup") is not False})
    return out


def fewer_outputs(read, outputs):
    """`read(count)` for the amplifier's outputs: with `outputs`, then, while the amplifier
    answers HTTP 400 (keys it does not have: fewer outputs than asked for), with 4, then 2.
    Returns (result, the count that worked)."""
    counts = [outputs] + [n for n in (4, 2) if n < outputs]
    for i, count in enumerate(counts):
        try:
            return read(count), count
        except urllib.error.HTTPError as err:
            err.close()
            if err.code != 400 or i == len(counts) - 1:
                raise
    raise AssertionError("not reached")


def read_controls(ip, outputs, user="powersoft", password="powersoft", timeout=3.0):
    """parse_controls for the amplifier's first `outputs` outputs."""
    return parse_controls(read_values(ip, control_keys(outputs), user, password, timeout),
                          outputs)


def values(reading):
    """{label: text} of the Controls page's values: "Output 2 Gain" -> "-3 dB", "Output 2
    Mute" -> "On", "Output 2 Polarity" -> "Off", "Output 2 Delay" -> "4 ms", "Standby"."""
    out = {}
    for o in reading.get("outputs") or []:
        label = "Output %d " % o["index"]
        if o.get("gain") is not None:
            out[label + "Gain"] = "%g dB" % (round(o["gain"] * 2) / 2)
        if o.get("speaker_gain") is not None:
            out[label + "Speaker Gain"] = "%g dB" % (round(o["speaker_gain"] * 2) / 2)
        for key, field in (("Mute", "mute"), ("Polarity", "invert")):
            if o.get(field) is not None:
                out[label + key] = "On" if o[field] else "Off"
        if o.get("delay") is not None:
            out[label + "Delay"] = "%d ms" % o["delay"]
    for i in reading.get("inputs") or []:  # (each input's sources: "In 1 Source 3")
        for slot, name in enumerate(i.get("sources") or []):
            out["In %d Source %d" % (i["index"], slot + 1)] = name or "None"
    if reading.get("standby") is not None:
        out["Standby"] = "On" if reading["standby"] else "Off"
    return out


def change_text(label, before, value):
    """"Output 2 Gain: -6 dB → -3 dB" for the changes row and the Log."""
    return "%s: %s → %s" % (label, before, value) if before else "%s: %s" % (label, value)


def write_payload(label, value):
    """The WRITE values for one change from the Controls page (label and text as values()
    gives them). Raises ValueError for a label or value it cannot send."""
    import re
    text = str(value).strip()
    if label == "Standby":
        return [{"id": STANDBY_ID, "data": {"type": "BOOL", "boolValue": text == "On"}}]
    match = re.match(r"(GPI Standby|Speaker ([1-6]) (VCA|Mute))$", label)
    if match:  # (the GPI that controls it: "GPI 3", or "None")
        pin = re.match(r"GPI ([1-8])$", text)
        if text != "None" and not pin:
            raise ValueError("%s: GPI 1 to %d, or None" % (label, GPI_PINS))
        key = GPI_STANDBY if not match.group(2) else \
            (GPI_VCA if match.group(3) == "VCA" else GPI_MUTE).format(n=int(match.group(2)) - 1)
        return [{"id": key, "data": {"type": "INT",
                                     "intValue": int(pin.group(1)) - 1 if pin else -1}}]
    match = re.match(r"GPO ([1-7]) (Function|Channel)$", label)
    if match:
        n = int(match.group(1)) - 1
        if match.group(2) == "Function":
            code = {v: k for k, v in GPO_FUNCTIONS.items()}.get(text)
            if code is None:
                raise ValueError("%s: not a GPO function: %s" % (label, text))
            return [{"id": GPO_GENERAL.format(n=n), "data": {"type": "INT", "intValue": code}}]
        channel = re.match(r"Ch ([1-8])$", text)
        if text != "None" and not channel:
            raise ValueError("%s: Ch 1 to 8, or None" % label)
        return [{"id": GPO_TYPE.format(n=n), "data": {
            "type": "INT", "intValue": int(channel.group(1)) - 1 if channel else -1}}]
    match = re.match(r"In (\d+) Source ([1-4])$", label)
    if match:  # (one of an input's four sources, by its slot: Src-0..3)
        n, k = int(match.group(1)) - 1, int(match.group(2)) - 1
        value = -1 if text == "None" else SOURCE_VALUES.get(text)
        if not 0 <= n < 8 or value is None:
            raise ValueError("%s: not a source: %s" % (label, text))
        return [{"id": SRC.format(n=n, k=k), "data": {"type": "INT", "intValue": value}}]
    match = re.match(r"Matrix Out (\d+) In (\d+) (Gain|Mute)$", label)
    if match:  # (a crosspoint of the input matrix)
        n, k, name = int(match.group(1)) - 1, int(match.group(2)) - 1, match.group(3)
        if not (0 <= n < 8 and 0 <= k < 8):
            raise ValueError("%s cannot be changed from here" % label)
        if name == "Mute":
            return [{"id": MATRIX_MUTE.format(n=n, k=k),
                     "data": {"type": "BOOL", "boolValue": text == "On"}}]
        if text == "Off":
            gain = 0.000988553094656939  # (the crosspoint's minimum: off)
        else:
            number = re.match(r"^[-+]?\d+(\.\d+)?", text)
            if not number or not -60.0 <= float(number.group(0)) <= 0.0:
                raise ValueError("%s: from -60 to 0 dB, or Off" % label)
            gain = 10 ** (float(number.group(0)) / 20.0)
        return [{"id": MATRIX_GAIN.format(n=n, k=k),
                 "data": {"type": "FLOAT", "floatValue": gain}}]
    match = re.match(r"Output (\d+) (Gain|Speaker Gain|Mute|Polarity|Delay)$", label)
    if not match or not 1 <= int(match.group(1)) <= 8:
        raise ValueError("%s cannot be changed from here" % label)
    n, name = int(match.group(1)) - 1, match.group(2)
    key = CONTROL_KEYS[name].format(n=n)
    if name in ("Mute", "Polarity"):
        return [{"id": key, "data": {"type": "BOOL", "boolValue": text == "On"}}]
    number = re.match(r"^[-+]?\d+(\.\d+)?", text)
    if not number:
        raise ValueError("%s: not a number: %s" % (label, text))
    x = float(number.group(0))
    if name in ("Gain", "Speaker Gain"):
        if not -60.0 <= x <= 15.0:
            raise ValueError("%s: from -60 to +15 dB" % label)
        return [{"id": key, "data": {"type": "FLOAT", "floatValue": 10 ** (x / 20.0)}}]
    if not 0.0 <= x <= MAX_DELAY_MS:
        raise ValueError("%s: from 0 to %g ms" % (label, MAX_DELAY_MS))
    return [{"id": key, "data": {"type": "FLOAT", "floatValue": x / 1000.0}}]


def send(ip, label, value, user="powersoft", password="powersoft", timeout=3.0):
    """Send one change from the Controls page ("Identify": the front panel blinks)."""
    if label == "Identify":
        blink(ip, True, user, password, timeout)
        return
    _action(ip, {"type": "WRITE", "values": write_payload(label, value)}, user, password,
            timeout)


def _status_socket(ip, user, password, timeout, connect=None):
    login = base64.b64encode(("%s:%s" % (user, password)).encode()).decode()
    headers = (("Authorization", "Basic " + login),)
    path = "/socket.io/?EIO=4&transport=websocket"
    if connect is not None:
        return connect(ip, PORT, timeout, path, headers)
    from . import smartpanel
    return smartpanel._Socket(ip, PORT, timeout, path, headers,
                              lambda sock: _context().wrap_socket(sock))


def read_error(err):
    """Why a read failed, in a few words: "No answer (timed out)", "Login refused", …"""
    if isinstance(err, PermissionError):
        return str(err).split(": ", 1)[-1]
    if isinstance(err, (socket.timeout, TimeoutError)):
        return "No answer (timed out)"
    if isinstance(err, ssl.SSLError):
        return "TLS refused: %s" % (err.reason or err)
    if isinstance(err, ConnectionRefusedError):
        return "Connection refused (port %d)" % PORT
    if isinstance(err, OSError) and err.strerror:
        return "No answer (%s)" % err.strerror
    return str(err) or type(err).__name__


RATE_S = 2.0  # s: the meter updates counted for Live's "meter_rate"


class Live:
    """An amplifier kept read while its Controls page is shown: its meters and health from its
    status updates (socket.io), its settings every `full` seconds (HTTPS READ);
    `callback(reading)` at most every `every` seconds (0: at each update), with {"meters":
    parse_meters, "health": parse_slows, "outputs", "standby", "standby_gpi"} (what is known
    so far); with `measure`, also "meter_rate": the meter updates the amplifier sends a
    second (once it has been read for RATE_S)."""

    def __init__(self, ip, login, outputs, callback, every=0.1, full=2.0, connect=None,
                 measure=False):
        self.ip, self.login, self.outputs, self.callback = ip, login, outputs, callback
        self.every, self.full, self.connect = every, full, connect
        # (its "error" sent from the start: a tile kept from an earlier reader shows that
        # reader's error until this one says it is read)
        self.reading = {"error": None}
        self.stop_event = threading.Event()
        self.threads = [threading.Thread(target=self._meters, daemon=True),
                        threading.Thread(target=self._settings, daemon=True)]
        self.lock = threading.Lock()
        self.last = 0.0
        self.errors = {}  # ({"settings" / "meters": why the last try failed})
        self.measure = measure
        self.recording = None  # (Record Meters: [its file, updates written, when it started])
        self.counted = (time.monotonic(), 0)  # (since when, meter updates since then)

    def start(self):
        for thread in self.threads:
            thread.start()

    def stop(self):
        self.stop_event.set()
        self.finish_record()

    def _update(self, force=False, **parts):
        with self.lock:
            self.reading = dict(self.reading, **parts)
            reading = self.reading
        now = time.monotonic()
        # (0.8: an amplifier that sends every `every` seconds, a little early at times, is not
        # cut to half its rate)
        if force or "outputs" in parts or now - self.last >= 0.8 * self.every:
            self.last = now
            if not self.stop_event.is_set():
                self.callback(reading)

    def record(self, path):
        """Write each meter update as it comes to the file `path` (one JSON line each:
        {"t", "meters": as sent}) until finish_record. From the connection already open: no
        other request to the amplifier."""
        handle = open(path, "w")
        with self.lock:
            self.recording = [handle, 0, time.monotonic()]

    def finish_record(self):
        """Stop recording; the updates written (None: none was recording)."""
        with self.lock:
            recording, self.recording = self.recording, None
        if recording is None:
            return None
        recording[0].close()
        return recording[1]

    def _record(self, meters):
        with self.lock:
            if self.recording is not None:
                handle, count, start = self.recording
                handle.write(json.dumps({"t": round(time.monotonic() - start, 3),
                                         "meters": meters}) + "\n")
                self.recording[1] = count + 1

    def _count(self):
        """One more meter update: the updates a second over the last RATE_S, when that time
        is up (else None)."""
        since, count = self.counted
        count += 1
        now = time.monotonic()
        if now - since >= RATE_S:
            self.counted = (now, 0)
            return round(count / (now - since), 1)
        self.counted = (since, count)
        return None

    def _failed(self, part, err):
        """Note why `part` ("settings", "meters") failed (None: it worked); the reading's
        "error" (shown on the tile) changes with it."""
        before = self.reading.get("error")
        if err is None:
            self.errors.pop(part, None)
        else:
            self.errors[part] = read_error(err)
        error = self.errors.get("settings") or self.errors.get("meters")
        if error != before:
            self._update(force=True, error=error)

    def _settings(self):
        while not self.stop_event.is_set():
            try:
                parts, self.outputs = fewer_outputs(
                    lambda count: read_controls(self.ip, count, *self.login), self.outputs)
            except Exception as err:  # (no answer this time: the next try)
                self._failed("settings", err)
            else:
                self._update(**parts)
                self._failed("settings", None)
            self.stop_event.wait(self.full)

    def _meters(self):
        while not self.stop_event.is_set():
            try:
                ws = _status_socket(self.ip, *self.login, timeout=3.0, connect=self.connect)
            except Exception as err:
                self._failed("meters", err)
                self.stop_event.wait(2.0)
                continue
            self._failed("meters", None)
            held = None  # (the meters since the last reading: their peaks)
            try:
                while not self.stop_event.is_set():
                    ws.settimeout(3.0)
                    message = ws.receive()
                    if message.startswith("0"):
                        ws.send("40")
                    elif message == "2":
                        ws.send("3")
                    elif message.startswith("42"):
                        # (every update read: one before the next reading is due is kept in
                        # `held`, its peaks with the others', so a transient between readings
                        # still shows)
                        early = time.monotonic() - self.last < 0.8 * self.every and \
                            '"slows"' not in message
                        try:
                            kind, body = json.loads(message[2:])
                        except ValueError:
                            continue
                        readings = ((body or {}).get("payload") or {}).get("readings") or {}
                        if kind != "status-update":
                            continue
                        parts = {}
                        if isinstance(readings.get("meters"), dict):
                            if self.recording is not None:
                                self._record(readings["meters"])
                            rate = self._count() if self.measure else None
                            if rate is not None:
                                parts["meter_rate"] = rate
                            parsed = parse_meters(readings["meters"])
                            note_reductions(self.ip, parsed)
                            note_levels(self.ip, parsed)
                            held = hold_peaks(held, parsed)
                            if early:
                                if parts:  # (the rate: with the next reading)
                                    with self.lock:
                                        self.reading = dict(self.reading, **parts)
                                continue
                            parts["meters"], held = held, None
                        if isinstance(readings.get("slows"), dict):
                            parts["health"] = parse_slows(readings["slows"])
                        if parts:
                            self._update(**parts)
            except Exception:  # (the connection dropped: open it again)
                self.stop_event.wait(1.0)
            finally:
                ws.close()


def _first_update(ip, part, user, password, timeout, connect=None, need=None):
    """The `part` ("slows" or "meters") of the amplifier's first status update (socket.io)
    that has it (and its `need` key, when given). Raises OSError (or
    smartpanel.SmartPanelError) if it does not come in `timeout`."""
    ws = _status_socket(ip, user, password, timeout, connect)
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
                found = (((body or {}).get("payload") or {}).get("readings") or {}).get(part)
                if kind == "status-update" and isinstance(found, dict) and \
                        (need is None or found.get(need)):
                    return found
    finally:
        ws.close()
    raise TimeoutError("%s: no status update in %g s" % (ip, timeout))


def read_health(ip, user="powersoft", password="powersoft", timeout=5.0, connect=None):
    """The amplifier's health from its first slow status update (parse_slows). Raises
    OSError (or smartpanel.SmartPanelError) if it does not answer in `timeout`.
    `connect(host, port, timeout, path, headers)`: for tests."""
    return parse_slows(_first_update(ip, "slows", user, password, timeout, connect))


def source_keys(outputs):
    """The keys read for input_sources: the source lists, priorities, backup settings and
    the input matrix."""
    keys = []
    for n in range(outputs):
        keys += [SRC.format(n=n, k=k) for k in range(4)]
        keys += [PRIORITY.format(n=n, k=k) for k in range(4)] + [BACKUP_ON.format(n=n)]
        keys += [MATRIX_GAIN.format(n=n, k=k) for k in range(outputs)]
        keys += [MATRIX_MUTE.format(n=n, k=k) for k in range(outputs)]
        keys.append(MATRIX_IN_MUTE.format(k=n))
    return keys


def read_sources(ip, outputs, user="powersoft", password="powersoft", timeout=5.0,
                 connect=None, heard=None):
    """Each routed input's source in use now (input_sources): its source lists (HTTPS READ)
    and one meter status update (socket.io). `heard`: the slots heard before (hear), added
    to."""
    reading, outputs = fewer_outputs(lambda count: parse_controls(
        read_values(ip, source_keys(count), user, password, timeout), count), outputs)
    meters = _first_update(ip, "meters", user, password, timeout, connect,
                           need="source_selection")
    meters = parse_meters(meters)
    if heard is not None:
        hear(heard, meters)
    return input_sources(dict(reading, meters=meters), heard)


def source_problems(name, sources):
    """[(severity, text)]: each input on a backup source (a lower priority than its first)."""
    return [("warning", "%s: In %d on priority %d%s" % (
        name, s["index"], s["rank"], ": " + s["source"] if s.get("source") else ""))
        for s in sources or [] if s.get("backup") and s.get("rank")]


def problems(name, health, channels=None, logged=False):
    """[(severity, text)] about an amplifier's health; `channels`: its outputs and inputs
    (the amplifier sends 8 of each whatever the model; None: health's "channels", else all).
    `logged`: with the outputs' range alarms (load detect, load monitor, pilot tone voltage),
    which do not stop the amplifier: written to the Log only, not shown as active issues."""
    out = []
    if not health:
        return out
    hot = max([t for t in health.get("temps") or []] + [health.get("psu_temp") or 0])
    if health.get("high"):
        out.append(("error", "%s: over temperature, in protection (%s)" % (name, units.temp(hot))))
    elif health.get("moderate"):
        out.append(("warning", "%s: near its maximum temperature (%s)" % (name, units.temp(hot))))
    if health.get("psu_limiter"):
        out.append(("warning", "%s: power supply thermal limiter on" % name))
    elif health.get("psu"):  # (a power supply code other than the thermal limiter)
        out.append(("error", "%s: power supply fault code %d" % (name, health["psu"])))
    if health.get("fan"):
        out.append(("error", "%s: fan %s" % (name, fan_text(health["fan"]).lower())))
    mains = mains_state(health.get("mains"))
    if mains:
        out.append((mains[0], "%s: mains %s" % (name, mains[1][0].lower() + mains[1][1:])))
    if health.get("hw_fault"):
        out.append(("error", "%s: hardware fault, outputs muted (power cycle to recover)"
                    % name))
    channels = channels or health.get("channels")
    for n, o in enumerate((health.get("outputs") or [])[:channels], 1):
        if o.get("unrecoverable"):
            out.append(("error", "%s: Out %d critical fault (power cycle to recover)"
                        % (name, n)))
        elif o.get("protection"):
            out.append(("error", "%s: Out %d in protection, off" % (name, n)))
        elif o.get("thermal"):
            out.append(("warning", "%s: Out %d thermal limiter on" % (name, n)))
        if o.get("load_alarm"):
            out.append(("warning", "%s: Out %d load alarm" % (name, n)))
        both = {"load monitor out of range", "load detect out of range"}
        if both <= set(o.get("range") or []):  # (both: a blown driver or an open line)
            out.append(("error", "%s: Out %d load monitor and load detect out of range "
                                 "(blown driver?)" % (name, n)))
        for text in (o.get("range") or []) if logged else []:
            out.append(("warning", "%s: Out %d %s" % (name, n, text)))
    for field, value in health.get("unread") or []:  # (fields not in the API's list)
        out.append(("warning", "%s: status %s = %s" % (name, field, value)))
    return out


def changes(name, old, new, check=None):
    """[(severity, text)] for the Log: each health problem (or each `check(name, reading)`
    problem: source_problems) that started or cleared."""
    check = check or problems
    before = [text for _, text in check(name, old)]  # (in order: the Log reads the same)
    now = check(name, new)
    # (a problem by its text without its temperature: a temperature that changes
    # while the flag stays on is not a new problem)
    was = {_problem_key(text) for text in before}
    out = [(severity, text) for severity, text in now if _problem_key(text) not in was]
    still = {_problem_key(text) for _, text in now}
    out += [("info", text.replace(name + ": ", name + ": cleared: ", 1)) for text in before
            if _problem_key(text) not in still]
    return out


def last_temp(health):
    """"; last read at 60.0 °C": the hottest temperature last read (its modules and power
    supply), for the Log entry when the amplifier stops answering; "" if none was read."""
    temps = [t for t in (health or {}).get("temps") or [] if isinstance(t, (int, float))]
    psu = (health or {}).get("psu_temp")
    temps += [psu] if isinstance(psu, (int, float)) else []
    return "; last read at %s" % units.temp(max(temps)) if temps else ""


def _problem_key(text):
    """A problem's text without the temperature in brackets at its end ("(72.5 °C)")."""
    return re.sub(r" \(-?[\d.]+ ?°[CF]\)$", "", text)


class _Connection(http.client.HTTPSConnection):
    """An HTTPS connection sent out of each card on the amplifier's network in turn
    (netif.connect) until one connects: with several 169.254 cards (a VLAN interface, a
    trunk port, Wi-Fi), the routing table sends link-local traffic out of one of them
    only, often not the amplifier's."""

    def connect(self):
        sock = netif.connect(self.host, self.port, self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


def _post(ip, payload, user, password, timeout):
    """POST a request to the amplifier's HTTPS API (/am, logged in with `user` and `password`).
    Returns the JSON reply. Sent out of the amplifier's card (_Connection)."""
    body = json.dumps({"clientId": "dante-mapper", "payload": payload}).encode()
    login = base64.b64encode(("%s:%s" % (user, password)).encode()).decode()
    # Unica amplifiers use a self-signed certificate, and their firmware may offer only older
    # TLS versions and ciphers, which Python's defaults refuse (the Armonia button's TLS accepts
    # them). Only for the amplifiers on this network, whose certificates are not verified in
    # any case.
    connection = _Connection(ip, PORT, timeout=timeout, context=_context())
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


# Speakers (Amplifier settings → Speakers): each speaker's names and type, and each output's
# load checks (Way Processing: nominal impedance, load monitor, pilot tone).
LAYOUT = "/Device/Audio/Presets/Live/SpeakerLayout/"
SPEAKER_FIELDS = (("name", "SpeakerName-{n}/Name"), ("brand", "Speaker-{n}/BrandName"),
                  ("family", "Speaker-{n}/FamilyName"), ("model", "Speaker-{n}/ModelName"),
                  ("application", "Speaker-{n}/Application"), ("type", "Speaker-{n}/Type"),
                  ("description", "Speaker-{n}/Description"), ("note", "Speaker-{n}/Note"),
                  ("preset_type", "Speaker-{n}/PresetType"))
# (the API's defaults: a speaker with no preset loaded)
SPEAKER_DEFAULTS = {"Speaker Brand", "Speaker Family", "Speaker Model", "Speaker Application",
                    "Preset notes", "-1", ""}
SPEAKER_TYPES = ("Line Array", "Single Sub", "Double Sub", "Point Source", "Wedge",
                 "Medium Sub", "Cardio Stack", "Column", "Ceiling", "Mover")
LOAD_CHECKS = (("nominal", "NominalImpedance/"), ("load_monitor", "LoadMonitor/"),
               ("pilot", "PilotTone/"))


def speaker_keys(outputs):
    """The keys read for the speakers and the outputs' load checks."""
    keys = [LAYOUT + "Connections"]
    for n in range(outputs):
        keys += [LAYOUT + field.format(n=n) for _, field in SPEAKER_FIELDS]
        for _, block in LOAD_CHECKS:
            keys += [OUT.format(n=n) + block + part + "/Value"
                     for part in ("Enable", "Low", "High", "Freq")]
    return keys


def parse_speakers(values, outputs):
    """{"connections": the layout's Connections (as the amp gives it), "speakers": [{"index"
    (0-based), "name", "brand", "family", "model", "application", "type" (SPEAKER_TYPES text),
    "description", "note"}: the speakers with a preset or a name], "checks": [{"nominal",
    "load_monitor", "pilot": {"on", "low", "high", "freq"}} of each output]}."""
    def text(key):
        value = values.get(key)
        value = "" if value is None else str(value).strip()
        return "" if value in SPEAKER_DEFAULTS else value
    speakers = []
    for n in range(outputs):
        one = {"index": n}
        for name, field in SPEAKER_FIELDS:
            key = LAYOUT + field.format(n=n)
            if name == "type":
                kind = values.get(key)
                one[name] = SPEAKER_TYPES[int(kind)] if isinstance(kind, (int, float)) and \
                    not isinstance(kind, bool) and 0 <= int(kind) < len(SPEAKER_TYPES) else ""
            elif name != "preset_type":
                one[name] = text(key)
        if any(one[k] for k in ("name", "brand", "family", "model")):
            speakers.append(one)
    checks = []
    for n in range(outputs):
        check = {}
        for name, block in LOAD_CHECKS:
            base = OUT.format(n=n) + block
            on = values.get(base + "Enable/Value")
            check[name] = {"on": bool(on) if on is not None else None,
                           "low": _num(values.get(base + "Low/Value")),
                           "high": _num(values.get(base + "High/Value")),
                           "freq": _num(values.get(base + "Freq/Value"))}
        checks.append(check)
    return {"connections": values.get(LAYOUT + "Connections"), "speakers": speakers,
            "checks": checks}


def speaker_text(speaker):
    """"Main L · Example LA-12 (Line Array)": a speaker's name, then its brand, family and
    model, then its type."""
    model = " ".join(x for x in (speaker.get("brand"), speaker.get("family"),
                                 speaker.get("model")) if x)
    text = " · ".join(x for x in (speaker.get("name"), model) if x)
    return "%s (%s)" % (text, speaker["type"]) if speaker.get("type") and text else \
        text or speaker.get("type") or ""


def _ohms_text(value):
    return "%g Ω" % round(value, 1)


def load_text(info, n):
    """An output's load (n 0-based): "3.9 Ω (limits 2–8 Ω)", from the slow meter and its
    nominal impedance check; "" when not read."""
    loads = (info.get("health") or {}).get("loads") or []
    checks = (info.get("speakers") or {}).get("checks") or []
    ohms = loads[n].get("ohms") if n < len(loads) else None
    check = (checks[n].get("nominal") or {}) if n < len(checks) else {}
    limits = "limits %g–%g Ω" % (check["low"], check["high"]) if check.get("on") and \
        check.get("low") is not None and check.get("high") is not None else ""
    if ohms is None:
        return "(%s)" % limits if limits else ""
    return _ohms_text(ohms) + (" (%s)" % limits if limits else "")


def status_rows(info, outputs=None, loads=True):
    """[(label, text)] for the Status window and the Details panel: the speakers, the loads
    (each output's nominal impedance; not with `loads` False: Status shows them in each
    output's row), the load checks that are on, mains and the amp's processor. Only what was
    read."""
    health = info.get("health") or {}
    layout = info.get("speakers") or {}
    rows = []
    for one in layout.get("speakers") or []:
        rows.append(("Speaker %d" % (one["index"] + 1), speaker_text(one)))
    if not loads:
        health = dict(health, loads=[])
    loads = (health.get("loads") or [])[:outputs] if outputs else health.get("loads") or []
    if any(x.get("ohms") is not None or not x.get("in_range", True) for x in loads):
        rows.append(("Load", " · ".join(
            "Out %d %s" % (n, _ohms_text(x["ohms"]) if x.get("ohms") is not None else "—") +
            ("" if x.get("in_range", True) else " out of range")
            for n, x in enumerate(loads, 1))))
    names = {"nominal": "Nominal Impedance", "load_monitor": "Load Monitor",
             "pilot": "Pilot Tone"}
    checks = (layout.get("checks") or [])[:outputs] if outputs else layout.get("checks") or []
    for key, label in names.items():
        if key == "nominal" and not loads:
            continue
        on = [(n, c[key]) for n, c in enumerate(checks, 1) if (c.get(key) or {}).get("on")]
        if on:
            rows.append((label, " · ".join(
                "Out %d %s" % (n, " ".join(x for x in (
                    "%g–%g %s" % (c["low"], c["high"], "Ω" if key != "pilot" else "V")
                    if c.get("low") is not None and c.get("high") is not None else "",
                    "at %g Hz" % c["freq"] if c.get("freq") is not None else "") if x))
                for n, c in on)))
    power = health.get("power") or {}
    if power.get("volts") is not None:
        rows.append(("Mains", " · ".join(x for x in (
            "%g V" % round(power["volts"], 1),
            "%g A" % round(power["amps"], 2) if power.get("amps") is not None else "",
            "%g W peak" % round(power["watts_peak"]) if power.get("watts_peak") is not None
            else "") if x)))
    system = health.get("system") or {}
    if system:
        rows.append(("Processor", " · ".join(x for x in (
            "CPU %d %%" % system["cpu"] if system.get("cpu") is not None else "",
            "memory %d %%" % system["memory"] if system.get("memory") is not None else "",
            "disk %d %%" % system["disk"] if system.get("disk") is not None else "",
            "%d MB free" % system["disk_free_mb"] if system.get("disk_free_mb") is not None
            else "") if x)))
    return rows


def read_speakers(ip, outputs, user="powersoft", password="powersoft", timeout=5.0):
    """The amp's speakers and load checks (parse_speakers)."""
    return parse_speakers(read_values(ip, speaker_keys(outputs), user, password, timeout),
                          outputs)


def read_live_impedance(ip, channel, user="powersoft", password="powersoft", timeout=5.0):
    """An output's live impedance curve (channel 0-based): {"channel", "points": [(Hz, Ω,
    phase °, variance)]}. Raises ValueError on an unexpected reply."""
    reply = _post(ip, {"type": "SPECIALACTION", "specialAction": {
        "type": "GET_LIVE_IMPEDANCE", "getLiveImpedance": {"channel": int(channel)}}},
        user, password, timeout)
    return parse_live_impedance(reply, channel)


def parse_live_impedance(reply, channel=None):
    """The reply to GET_LIVE_IMPEDANCE as {"channel", "points": [(Hz, Ω, phase, variance)]}
    (the points with a frequency and a magnitude)."""
    try:
        data = reply["payload"]["specialAction"]["getLiveImpedanceResponse"]
    except (KeyError, TypeError):
        raise ValueError("unexpected live impedance reply") from None
    columns = [data.get(k) or [] for k in ("frequency", "magnitude", "phase", "variance")]
    points = []
    for n, hz in enumerate(columns[0]):
        row = [_num(c[n]) if n < len(c) else None for c in columns]
        if row[0] and row[1] is not None:
            points.append(tuple(row))
    return {"channel": data.get("channel", channel), "points": points}


def reset_live_impedance(ip, channel, user="powersoft", password="powersoft", timeout=5.0):
    """Start an output's live impedance reading again (RESET_LIVE_IMPEDANCE). Raises
    ValueError when the amp reports a failure."""
    reply = _post(ip, {"type": "SPECIALACTION", "specialAction": {
        "type": "RESET_LIVE_IMPEDANCE", "resetLiveImpedance": {"channel": int(channel)}}},
        user, password, timeout)
    result = ((reply.get("payload") or {}).get("specialAction") or {}).get(
        "resetLiveImpedanceResponse", {}).get("result")
    if result not in (None, RESULT_SUCCESS):
        raise ValueError("%s: live impedance reset refused (result %r)" % (ip, result))


def blink(ip, on=True, user="powersoft", password="powersoft", timeout=3.0):
    """Start (or stop) the amplifier's identify blink: DEVICE_MANAGEMENT BLINK / BLINK_OFF."""
    _post(ip, {"type": "SPECIALACTION", "specialAction": {
        "type": "DEVICE_MANAGEMENT",
        "deviceManagement": {"type": "BLINK" if on else "BLINK_OFF"}}}, user, password, timeout)


def dump_sources(ip, user="powersoft", password="powersoft", channels=8, timeout=5.0):
    """What the amplifier holds for its inputs' sources, as it gives it: each routing
    channel's Src-0..3 and priority order, the backup setting, and the meters'
    source_selection (the source in use). For checking SOURCES and input_sources."""
    keys = []
    for n in range(channels):
        keys += [SRC.format(n=n, k=k) for k in range(4)]
        keys += [PRIORITY.format(n=n, k=k) for k in range(4)] + [BACKUP_ON.format(n=n)]
    out = {"settings": read_values(ip, keys, user, password, timeout)}
    out["source_selection"] = _first_update(ip, "meters", user, password, timeout,
                                            need="source_selection")["source_selection"]
    return out


def dump_meters(ip, out, seconds=10.0, user="powersoft", password="powersoft",
                connect=None):
    """Write every meter update the amplifier sends for `seconds` to the file `out`, one
    JSON line each: {"t" (s from the start), "meters": the update's meters as sent}. For
    checking what its level fields hold between updates. Returns the updates written."""
    ws = _status_socket(ip, user, password, 5.0, connect)
    start = time.monotonic()
    count = 0
    try:
        with open(out, "w") as f:
            while time.monotonic() - start < seconds:
                ws.settimeout(3.0)
                message = ws.receive()
                if message.startswith("0"):
                    ws.send("40")
                elif message == "2":
                    ws.send("3")
                elif message.startswith("42"):
                    try:
                        kind, body = json.loads(message[2:])
                    except ValueError:
                        continue
                    readings = ((body or {}).get("payload") or {}).get("readings") or {}
                    if kind == "status-update" and isinstance(readings.get("meters"), dict):
                        f.write(json.dumps({"t": round(time.monotonic() - start, 3),
                                            "meters": readings["meters"]}) + "\n")
                        count += 1
    finally:
        ws.close()
    return count


if __name__ == "__main__":
    import sys
    if len(sys.argv) >= 4 and sys.argv[1] == "meters":
        import getpass
        user = sys.argv[4] if len(sys.argv) > 4 else "powersoft"
        password = getpass.getpass("Password for %s (Enter: the default): " % user) or \
            "powersoft"
        n = dump_meters(sys.argv[2], sys.argv[3], 10.0, user, password)
        print("%d updates written to %s" % (n, sys.argv[3]))
    elif len(sys.argv) >= 3 and sys.argv[1] == "sources":
        print(json.dumps(dump_sources(sys.argv[2], *sys.argv[3:5]), indent=1, sort_keys=True))
    else:
        sys.exit("usage: python -m dante_mapper.unica sources IP [USER PASSWORD]\n"
                 "       python -m dante_mapper.unica meters IP FILE [USER]")
