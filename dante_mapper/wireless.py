"""Wireless microphone receivers (#68): read their channels, change them, list their problems.

Shure ULX-D, QLX-D, SLX-D and Axient Digital receivers answer their command strings on TCP
port 2202 ("< GET 0 ALL >", replies "< REP 1 CHAN_NAME {LEAD VOX} >"). Sennheiser EW-DX
receivers answer Sennheiser Sound Control (JSON) on UDP port 45 when Legacy Mode is on in
WSM.

Sound Devices Astral receivers (experimental, not used): Sound Devices publishes no control
protocol. An Astral's web app stopped answering while this reader ran, so neither a scan nor
the Wireless Monitor calls astral_read; an Astral is listed with ASTRAL_NOTE.
The reader follows spectralAV/lynx-network (a Bitfocus Companion broker, Apache 2.0): a
WebSocket carrying JSON, a "subscribe" message, and each channel's values under several
possible names. Neither the port nor the messages are confirmed on a receiver, so a reading
can stay empty; Network Tools → Record Astral Messages (astral.py) saves what a receiver
really sends, to replace these guesses. Changes are not sent to an Astral.

A reading: {"system": "shure" or "sennheiser", "model", "firmware", "band", "channels":
[{"index", "name", "frequency" (MHz), "gain" (dB), "mute", "tx" (transmitter model or None),
"battery" (bars 0-5 or None), "battery_percent", "runtime" (minutes or None), "antenna"
("A", "B" or ""), "rf" (dBm), "audio" (dBFS), "encrypted"}]}."""

import json
import re
import socket
import threading
import time

SHURE_PORT = 2202
SENNHEISER_PORT = 45
TIMEOUT = 1.5
SHURE_OUI = ("00:0e:dd",)
SENNHEISER_OUI = ("00:1b:66",)
RECEIVERS = re.compile(r"^(ULXD4|QLXD4|SLXD4|AD4|ADX|AXT4|EW-DX EM|EM 6000|EW-D EM)", re.I)
GAIN_OFFSET = 18  # (Shure: AUDIO_GAIN 000-060 is -18 to +42 dB)
LEGACY_NOTE = ("No answer over Sennheiser Sound Control: turn on Legacy Mode for this "
               "receiver in Sennheiser Wireless Systems Manager (WSM)")


class WirelessError(Exception):
    pass


def is_receiver(device):
    """A wireless receiver this module reads: a Shure or Sennheiser receiver model."""
    model = str(device.get("model") or "")
    maker = str(device.get("manufacturer") or "").lower()
    return bool(RECEIVERS.match(model)) and ("shure" in maker or "sennheiser" in maker or
                                             not maker)


def system_of(device):
    maker = str(device.get("manufacturer") or "").lower()
    model = str(device.get("model") or "").upper()
    if "sound devices" in maker and model.startswith(("ASTRAL", "A20", "ARX")):
        return "astral"
    return "sennheiser" if "sennheiser" in maker or model.startswith(("EW", "EM")) else "shure"


# --- Shure ----------------------------------------------------------------------------------

def _shure_value(text):
    text = text.strip()
    if text.startswith("{") and text.endswith("}"):
        return text[1:-1].strip()
    return text


def shure_parse(text):
    """{channel (0: the receiver): {key: value}} from replies ("< REP 1 AUDIO_GAIN 030 >")
    and meter samples ("< SAMPLE 1 ALL AX 092 032 >")."""
    out = {}
    for m in re.finditer(r"<\s*(REP|SAMPLE)\s+(.*?)\s*>", text):
        kind, body = m.group(1), m.group(2)
        parts = body.split(" ", 2)
        if parts and parts[0].isdigit():
            channel, rest = int(parts[0]), body[len(parts[0]):].strip()
        else:
            channel, rest = 0, body
        key, _, value = rest.partition(" ")
        if kind == "SAMPLE" and key == "ALL":  # antenna, RF level, audio level
            fields = value.split()
            if len(fields) >= 3:
                out.setdefault(channel, {}).update(
                    {"RF_ANTENNA": fields[0], "RX_RF_LVL": fields[1], "AUDIO_LVL": fields[2]})
            continue
        out.setdefault(channel, {})[key] = _shure_value(value)
    return out


def _int(text, unknown=()):
    try:
        value = int(str(text).strip())
    except (TypeError, ValueError):
        return None
    return None if value in unknown else value


def shure_reading(parsed):
    """A reading from shure_parse's output."""
    unit = parsed.get(0, {})
    channels = []
    for n in sorted(k for k in parsed if k):
        c = parsed[n]
        freq = _int(c.get("FREQUENCY"))
        gain = _int(c.get("AUDIO_GAIN"))
        tx = str(c.get("TX_TYPE") or c.get("TX_MODEL") or "").strip()
        antenna = str(c.get("RF_ANTENNA") or "").upper()
        rf, audio = _int(c.get("RX_RF_LVL")), _int(c.get("AUDIO_LVL"))
        mute = str(c.get("AUDIO_MUTE") or "").upper()
        channels.append({
            "index": n, "name": c.get("CHAN_NAME") or "",
            "frequency": freq / 1000.0 if freq else None,
            "gain": None if gain is None else gain - GAIN_OFFSET,
            "mute": None if not mute else mute == "ON",
            "tx": None if tx.upper() in ("", "UNKNOWN", "UNKN", "NONE") else tx,
            "battery": _int(c.get("BATT_BARS"), (255,)),
            "battery_percent": _int(c.get("BATT_CHARGE"), (255,)),
            "runtime": _int(c.get("BATT_RUN_TIME"), (65535, 65534, 65533)),
            "antenna": "A" if antenna.startswith("A") else "B" if antenna.endswith("B") else "",
            "rf": None if rf is None else rf - 128,
            "audio": None if audio is None else audio - 50,
            "encrypted": None if not c.get("ENCRYPTION") else
            str(c["ENCRYPTION"]).upper() == "ON"})
    return {"system": "shure", "model": unit.get("MODEL") or "",
            "firmware": unit.get("FW_VER") or "", "band": unit.get("RF_BAND") or "",
            "device_id": unit.get("DEVICE_ID") or "", "channels": channels}


def shure_query(ip, command, timeout=TIMEOUT, port=SHURE_PORT, wait=0.6):
    """Send command strings and collect what comes back until it goes quiet."""
    from . import netif
    try:
        sock = netif.connect(ip, port, timeout)
    except OSError as err:
        raise WirelessError(str(err))
    try:
        sock.sendall(command.encode())
        sock.settimeout(wait)
        data = b""
        end = time.monotonic() + timeout + 2
        while time.monotonic() < end:
            try:
                chunk = sock.recv(65536)
            except socket.timeout:
                break
            if not chunk:
                break
            data += chunk
        return data.decode("utf-8", "replace")
    finally:
        sock.close()


def shure_read(ip, timeout=TIMEOUT, port=SHURE_PORT):
    text = shure_query(ip, "< GET 0 ALL >", timeout, port)
    if "REP" not in text:
        raise WirelessError("no answer to Shure commands on port %d" % port)
    return shure_reading(shure_parse(text))


def shure_command(label, value):
    """A change as a Shure command: ("Channel 2 Mute", "On") -> "< SET 2 AUDIO_MUTE ON >"."""
    if label == "Identify":
        return "< SET 0 FLASH ON >"
    m = re.match(r"Channel (\d+) (Mute|Gain|Name|Frequency)$", label)
    if not m:
        raise ValueError("not a receiver setting: %s" % label)
    n, what = m.group(1), m.group(2)
    if what == "Mute":
        return "< SET %s AUDIO_MUTE %s >" % (n, "ON" if str(value).lower() in
                                             ("on", "true", "1") else "OFF")
    if what == "Gain":
        db = int(round(float(re.search(r"-?\d+(\.\d+)?", str(value)).group())))
        if not -18 <= db <= 42:
            raise ValueError("gain out of range (-18 to +42 dB)")
        return "< SET %s AUDIO_GAIN %03d >" % (n, db + GAIN_OFFSET)
    if what == "Name":
        name = str(value).strip()[:31]
        if not name or re.search(r"[{}<>]", name):
            raise ValueError("a name of 1 to 31 characters, without { } < >")
        return "< SET %s CHAN_NAME {%s} >" % (n, name)
    mhz = parse_mhz(value)
    return "< SET %s FREQUENCY %06d >" % (n, round(mhz * 1000))


def parse_mhz(value):
    m = re.search(r"\d+(\.\d+)?", str(value))
    if not m:
        raise ValueError("not a frequency: %s" % value)
    mhz = float(m.group())
    if not 400 <= mhz <= 2000:
        raise ValueError("frequency out of range (400 to 2000 MHz)")
    return mhz


# --- Sennheiser EW-DX (Sound Control, JSON over UDP) ------------------------------------------

def ssc_query(ip, message, timeout=TIMEOUT, port=SENNHEISER_PORT):
    """Send one Sound Control message ({"rx1": {"name": None}}) and return the reply."""
    from . import netif
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    source = netif.source_for(ip)
    if source:
        try:
            sock.bind((source, 0))
        except OSError:
            pass
    sock.settimeout(timeout)
    try:
        sock.sendto(json.dumps(message).encode(), (ip, port))
        data, _ = sock.recvfrom(65536)
    except OSError as err:
        raise WirelessError("%s. %s" % (err, LEGACY_NOTE))
    finally:
        sock.close()
    try:
        return json.loads(data.decode("utf-8", "replace"))
    except ValueError:
        raise WirelessError("not a Sound Control answer")


EWDX_QUERY = {
    "device": {"identity": {"product": None, "version": None, "serial": None}},
    "rx1": {"name": None, "frequency": None, "gain": None, "mute": None},
    "rx2": {"name": None, "frequency": None, "gain": None, "mute": None},
    "mates": {"tx1": {"type": None, "battery": {"gauge": None, "lifetime": None}},
              "tx2": {"type": None, "battery": {"gauge": None, "lifetime": None}}},
    "m": {"rx1": {"rsqi": None, "divi": None, "af": None},
          "rx2": {"rsqi": None, "divi": None, "af": None}},
}


def ewdx_reading(answer):
    """A reading from an EW-DX receiver's answers (merged)."""
    identity = (answer.get("device") or {}).get("identity") or {}
    channels = []
    for n in (1, 2, 3, 4):
        rx = answer.get("rx%d" % n)
        if not isinstance(rx, dict):
            continue
        mate = ((answer.get("mates") or {}).get("tx%d" % n)) or {}
        meter = ((answer.get("m") or {}).get("rx%d" % n)) or {}
        battery = mate.get("battery") or {}
        gauge = battery.get("gauge")
        freq = rx.get("frequency")
        divi = meter.get("divi")
        channels.append({
            "index": n, "name": rx.get("name") or "",
            "frequency": freq / 1000.0 if isinstance(freq, (int, float)) and freq else None,
            "gain": rx.get("gain"), "mute": rx.get("mute"),
            "tx": mate.get("type") or None,
            "battery": None if not isinstance(gauge, (int, float)) or gauge < 0 else
            min(5, int((gauge + 19) // 20)),
            "battery_percent": gauge if isinstance(gauge, (int, float)) and gauge >= 0
            else None,
            "runtime": battery.get("lifetime") if isinstance(battery.get("lifetime"), int)
            and battery.get("lifetime") >= 0 else None,
            "antenna": {1: "A", 2: "B"}.get(divi, ""),
            "rf": None, "rsqi": meter.get("rsqi"), "audio": meter.get("af"),
            "encrypted": None})
    return {"system": "sennheiser", "model": identity.get("product") or "EW-DX EM",
            "firmware": identity.get("version") or "", "band": "",
            "device_id": identity.get("serial") or "", "channels": channels}


def _merge(a, b):
    for k, v in b.items():
        if isinstance(v, dict) and isinstance(a.get(k), dict):
            _merge(a[k], v)
        else:
            a[k] = v
    return a


def ewdx_read(ip, timeout=TIMEOUT, port=SENNHEISER_PORT):
    answer = {}
    for key, part in EWDX_QUERY.items():  # (one message per part: the answers stay small)
        try:
            _merge(answer, ssc_query(ip, {key: part}, timeout, port))
        except WirelessError:
            if key == "device":
                raise
    return ewdx_reading(answer)


def ewdx_message(label, value):
    """A change as a Sound Control message."""
    if label == "Identify":
        return {"device": {"identification": {"visual": True}}}
    m = re.match(r"Channel (\d+) (Mute|Gain|Name|Frequency)$", label)
    if not m:
        raise ValueError("not a receiver setting: %s" % label)
    rx = "rx%s" % m.group(1)
    what = m.group(2)
    if what == "Mute":
        return {rx: {"mute": str(value).lower() in ("on", "true", "1")}}
    if what == "Gain":
        return {rx: {"gain": int(round(float(re.search(r"-?\d+(\.\d+)?",
                                                       str(value)).group())))}}
    if what == "Name":
        name = str(value).strip()[:8]  # (EW-DX names: 8 characters)
        if not name:
            raise ValueError("a name of 1 to 8 characters")
        return {rx: {"name": name}}
    return {rx: {"frequency": round(parse_mhz(value) * 1000)}}


# --- Sound Devices Astral (experimental) ----------------------------------------------------

# The ports tried: the one its mDNS service announces first (astral_read's `ports`), then the
# web app's, then lynx-network's default.
ASTRAL_PORTS = (80, 8080)
ASTRAL_SUBSCRIBE = {"command": "subscribe", "device": "A20-Nexus/ARX32",
                    "streams": ["telemetry", "battery", "nexlink", "audio_peaks"]}
ASTRAL_LISTEN = 1.5  # seconds of messages collected for one reading
ASTRAL_NOTE = ("Channels not read: Sound Devices publishes no control protocol for Astral, "
               "and the experimental reader stopped an Astral's web app, so the app does not "
               "contact it.")
ASTRAL_FOUND = {}  # ip -> the port that answered (tried first next time)


def _first(item, *keys):
    for key in keys:
        if item.get(key) is not None:
            return item[key]
    return None


def _number(value):
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if n == n else None  # (not NaN)


def astral_channel(item):
    """One channel's values from an Astral message (names as lynx-network reads them), as a
    reading's channel; None if it names no channel."""
    if not isinstance(item, dict):
        return None
    index = _number(_first(item, "rxId", "channel", "id", "rx_channel"))
    if index is None or index < 1:
        return None
    battery = _number(_first(item, "battery", "batteryPercent", "batt", "battery_level"))
    audio = _number(_first(item, "audioDbfs", "audio_level"))
    clip = item.get("clip") in (True, 1) or item.get("clipping") is True or \
        item.get("overload") is True
    if clip and (audio is None or audio < 0):
        audio = 0.0  # (clipping: problems() reports it)
    name = _first(item, "name", "txName")
    gain = _number(_first(item, "txGainDb", "gain"))
    return {"index": int(index), "name": name if isinstance(name, str) else "",
            "frequency": _number(_first(item, "frequency", "freq")),
            "gain": int(round(gain)) if gain is not None else None, "mute": None,
            "tx": "Astral TX" if battery is not None else None,
            "battery": None if battery is None else max(0, min(5, int(battery // 20))),
            "battery_percent": None if battery is None else max(0, min(100, int(battery))),
            "runtime": None, "antenna": "",
            "rf": _number(_first(item, "rfRssi", "rssi")), "audio": audio, "encrypted": None}


def astral_channels(payload):
    """Every channel in an Astral message (a list, {"channels": […]}, {"telemetry": …}, or one
    channel), as lynx-network finds them."""
    if isinstance(payload, list):
        return [c for item in payload for c in astral_channels(item)]
    if not isinstance(payload, dict):
        return []
    if isinstance(payload.get("channels"), list):
        return [c for c in (astral_channel(x) for x in payload["channels"]) if c]
    if isinstance(payload.get("telemetry"), (dict, list)):
        return astral_channels(payload["telemetry"])
    one = astral_channel(payload)
    return [one] if one else []


def astral_read(ip, ports=(), timeout=TIMEOUT, listen=ASTRAL_LISTEN, connect=None):
    """A reading of an Astral receiver (experimental): its WebSocket asked as lynx-network
    does, the channels in what it sends within `listen` seconds. Raises WirelessError when no
    port answers or nothing it sends names a channel. `connect(ip, port, timeout)`: for
    tests."""
    from . import smartpanel
    connect = connect or (lambda host, port, t: smartpanel._Socket(host, port, t, path="/"))
    tried = []
    for port in dict.fromkeys([ASTRAL_FOUND.get(ip)] + list(ports) + list(ASTRAL_PORTS)):
        if not port:
            continue
        try:
            ws = connect(ip, port, timeout)
        except (OSError, smartpanel.SmartPanelError) as err:
            tried.append("%d: %s" % (port, err))
            continue
        channels = {}
        try:
            try:
                ws.send(json.dumps(ASTRAL_SUBSCRIBE))
            except OSError:
                pass
            deadline = time.monotonic() + listen
            while time.monotonic() < deadline:
                ws.settimeout(max(0.05, deadline - time.monotonic()))
                try:
                    text = ws.receive()
                except (OSError, smartpanel.SmartPanelError):
                    break
                try:
                    found = astral_channels(json.loads(text))
                except ValueError:
                    continue
                for c in found:  # (a message can carry some values only)
                    old = channels.setdefault(c["index"], c)
                    old.update({k: v for k, v in c.items() if v not in (None, "")})
        finally:
            ws.close()
        if channels:
            ASTRAL_FOUND[ip] = port
            return {"system": "astral", "model": "Astral", "firmware": None, "band": None,
                    "experimental": True,
                    "channels": [channels[n] for n in sorted(channels)]}
        tried.append("%d: no channel values in what it sent" % port)
    raise WirelessError("Astral not read (%s). %s" % ("; ".join(tried) or "no port",
                                                      ASTRAL_NOTE))


# --- either -----------------------------------------------------------------------------------

def read(ip, system, timeout=TIMEOUT):
    if system == "astral":  # (never automatic: astral_read stopped an Astral's web app)
        raise WirelessError(ASTRAL_NOTE)
    return ewdx_read(ip, timeout) if system == "sennheiser" else shure_read(ip, timeout)


def send(ip, system, label, value, timeout=TIMEOUT):
    """Send one change. Raises WirelessError or ValueError."""
    if system == "astral":
        raise WirelessError("Changes are not sent to an Astral: its control protocol is not "
                            "published")
    if system == "sennheiser":
        ssc_query(ip, ewdx_message(label, value), timeout)
    else:
        shure_query(ip, shure_command(label, value), timeout)


def values(reading):
    """{label: value as the Controls page shows it}: what Undo Last Send puts back."""
    out = {}
    for c in (reading or {}).get("channels") or []:
        n = "Channel %d " % c["index"]
        if c.get("mute") is not None:
            out[n + "Mute"] = "On" if c["mute"] else "Off"
        if c.get("gain") is not None:
            out[n + "Gain"] = "%+d dB" % c["gain"]
        out[n + "Name"] = c.get("name") or ""
        if c.get("frequency"):
            out[n + "Frequency"] = "%.3f MHz" % c["frequency"]
    return out


DEFAULT_NAME = re.compile(r"^(ch(annel)?\s*\d+|rx\s*\d+|\d+)?$", re.I)


def problems(name, reading):
    """[(severity, text)]: low batteries, a named channel with no transmitter, clipping."""
    out = []
    for c in (reading or {}).get("channels") or []:
        where = "%s %s" % (name, c.get("name") or "channel %d" % c["index"])
        if c.get("tx"):
            runtime, bars = c.get("runtime"), c.get("battery")
            if runtime == 0:
                out.append(("error", "%s: battery empty" % where))
            elif (runtime is not None and runtime < 30) or (bars is not None and bars <= 1):
                out.append(("warning", "%s: battery low (%s)" % (
                    where, "%d min left" % runtime if runtime is not None else
                    "%d bar%s" % (bars, "" if bars == 1 else "s"))))
            if c.get("audio") is not None and c["audio"] >= 0:
                out.append(("warning", "%s: audio clipping" % where))
        elif not DEFAULT_NAME.match(str(c.get("name") or "").strip()):
            out.append(("warning", "%s: no transmitter" % where))
    return out


class Live:
    """A receiver kept read while its Controls page is shown: callback(reading) each
    `every` seconds."""

    def __init__(self, ip, system, callback, every=0.5):
        self.ip, self.system, self.callback, self.every = ip, system, callback, every
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self.thread.start()

    def stop(self):
        self.stop_event.set()

    def _run(self):
        while not self.stop_event.is_set():
            try:
                reading = read(self.ip, self.system)
                HISTORY.add(self.ip, reading)
                if not self.stop_event.is_set():
                    self.callback(reading)
            except WirelessError:
                pass
            self.stop_event.wait(self.every)


# --- history (the Timeline) -------------------------------------------------------------------

class History:
    """Each receiver channel's readings over time while the app runs (#68 Timeline): RF,
    audio, battery and the antenna receiving. Kept for `keep` seconds."""

    def __init__(self, keep=4 * 3600):
        self.keep = keep
        self.lock = threading.Lock()
        self.samples = {}  # (ip, channel) -> [(time, rf, audio, battery %, antenna, tx)]
        self.names = {}  # (ip, channel) -> its name

    def add(self, ip, reading, when=None):
        when = time.time() if when is None else when
        with self.lock:
            for c in (reading or {}).get("channels") or []:
                key = (ip, c["index"])
                self.names[key] = c.get("name") or "Channel %d" % c["index"]
                rf = c.get("rf")
                if rf is None and c.get("rsqi") is not None:  # (EW-DX: quality as dBm)
                    rf = -100 + 70 * c["rsqi"] / 100.0
                battery = c.get("battery_percent")
                if battery is None and c.get("battery") is not None:
                    battery = c["battery"] * 20
                rows = self.samples.setdefault(key, [])
                rows.append((when, rf if c.get("tx") else None,
                             c.get("audio") if c.get("tx") else None,
                             battery if c.get("tx") else None, c.get("antenna") or "",
                             bool(c.get("tx"))))
                while rows and rows[0][0] < when - self.keep:
                    rows.pop(0)

    def channels(self):
        with self.lock:
            return sorted(self.samples, key=lambda k: (k[0], k[1]))

    def get(self, key, since=None):
        with self.lock:
            rows = list(self.samples.get(key) or [])
        return [r for r in rows if since is None or r[0] >= since]


HISTORY = History()  # (the app's: Live readings and the re-reads between scans add to it)


# --- frequency coordination (read only) -------------------------------------------------------

TOO_CLOSE = 0.300  # MHz: two carriers closer than this interfere (a usual minimum spacing)
# Intermodulation: how near a product may fall to a carrier (MHz), by kind (usual margins).
IMD_2TX_3RD = 0.100  # 2·f1 − f2
IMD_2TX_5TH = 0.050  # 3·f1 − 2·f2
IMD_3TX_3RD = 0.025  # f1 + f2 − f3


def tv_channel(mhz):
    """The US UHF TV channel a frequency is in (14 = 470-476 MHz), else None."""
    if mhz is None or not 470 <= mhz < 698:
        return None
    return 14 + int((mhz - 470) // 6)


def coordination(receivers):
    """Every receiver channel with a frequency, for the Frequencies list: [{"system", "band",
    "model", "receiver", "channel", "name", "frequency", "tv", "result"}] sorted by
    frequency; "result": "Compatible", "Same frequency as …" or "Too close to … (n kHz)".
    `receivers`: [(receiver name, reading)]."""
    rows = []
    for receiver, r in receivers:
        for c in (r or {}).get("channels") or []:
            if not c.get("frequency"):
                continue
            rows.append({"system": "Shure" if r.get("system") == "shure" else "Sennheiser",
                         "band": r.get("band") or "", "model": r.get("model") or "",
                         "receiver": receiver, "channel": c["index"],
                         "name": c.get("name") or "", "frequency": c["frequency"],
                         "tv": tv_channel(c["frequency"]), "result": "Compatible"})
    rows.sort(key=lambda x: x["frequency"])
    for a in rows:
        for b in rows:
            if a is b:
                continue
            gap = abs(a["frequency"] - b["frequency"])
            other = "%s %s" % (b["receiver"], b["name"] or b["channel"])
            if gap < 0.0005:
                a["result"] = "Same frequency as %s" % other
                break
            if gap < TOO_CLOSE and a["result"] == "Compatible":
                a["result"] = "Too close to %s (%d kHz)" % (other, round(gap * 1000))
    for a in rows:
        if a["result"] == "Compatible":
            hit = intermod(a, [b for b in rows if b is not a])
            if hit:
                a["result"] = hit
    return rows


def _label(row):
    return "%s %s" % (row["receiver"], row["name"] or row["channel"])


def intermod(target, others):
    """The worst intermodulation product of the other carriers that lands on `target`'s
    frequency, as text ("Intermod 3rd order: 2×A − B, 40 kHz off"), else None. Two
    transmitters: 3rd order (2·f1 − f2) and 5th order (3·f1 − 2·f2); three: 3rd order
    (f1 + f2 − f3)."""
    f = target["frequency"]
    best = None  # (how far inside its margin, as a share of it; text)

    def check(product, margin, text):
        nonlocal best
        off = abs(product - f)
        if off < margin and (best is None or off / margin < best[0]):
            best = (off / margin, "%s, %d kHz off" % (text, round(off * 1000)))
    for a in others:
        for b in others:
            if a is b:
                continue
            fa, fb = a["frequency"], b["frequency"]
            check(2 * fa - fb, IMD_2TX_3RD, "Intermod 3rd order: 2×%s − %s" % (
                _label(a), _label(b)))
            check(3 * fa - 2 * fb, IMD_2TX_5TH, "Intermod 5th order: 3×%s − 2×%s" % (
                _label(a), _label(b)))
    for i, a in enumerate(others):
        for j in range(i + 1, len(others)):
            b = others[j]
            for c in others:
                if c is a or c is b:
                    continue
                check(a["frequency"] + b["frequency"] - c["frequency"], IMD_3TX_3RD,
                      "Intermod 3rd order: %s + %s − %s" % (_label(a), _label(b), _label(c)))
    return best[1] if best else None
