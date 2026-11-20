"""Glensound devices (Divine, Spark, DARK8MAI, DARK1616M, Paradiso): read and change them over
Glensound's GS protocol.

UDP to the device's port 41161; every packet starts with a 16-byte header (magic "GS Ctrl",
XORed with the device's 8-byte password; size; opcode; flags; controller ID).

    GetInfo    -> Info: model (product ID), firmware, Dante ID, host and friendly name
    GetConfig  -> Config: whether the password is valid and this controller has access
    GetReport  -> Report: the Device report (sample rate, clock, links, PSU, PoE) and each
                  model's own reports (its settings)
    GetStatus  -> Status: clock locked, temperature, a Divine's volume, a DARK8MAI's gains
    SetControl    commands (4-byte messages) that change settings

GetInfo and GetConfig do not connect the device. GetReport and GetStatus connect it for 7 s in
shared mode: it then multicasts its reports and status to 239.254.50.123:6111 (to the
controller itself when that controller has exclusive access). The app always asks for shared
access, so the Glensound Controller app keeps working at the same time."""

import os
import select
import socket
import struct
import time

from . import pacing

PORT = 41161
GROUP, GROUP_PORT = "239.254.50.123", 6111
MAGIC = b"GS Ctrl\x00"
HEADER = struct.Struct("<8sHBBI")
INFO = struct.Struct("<HHIHBBHHQ32s32s32s")  # (LegacyInfo; Info adds dntVersion,
#                                               dfu2Version and 4 reserved bytes)
DEVICE_REPORT = struct.Struct("<IBBBBBBHI")
STATUS_WAIT = 1.5  # seconds to wait for the reports and status after asking for them

# Opcodes.
STATUS, GET_STATUS, SET_CONTROL, INFO_OP, GET_INFO, CONFIG, GET_CONFIG = 1, 2, 3, 4, 5, 6, 7
REPORT, GET_REPORT = 10, 11
# Header flags.
EXCLUSIVE, NO_METER, PASSWORD_VALID, ACCESS_GRANTED = 1, 2, 4, 8
# Report types: standard, then each model's own from 4.
REPORT_ALL, REPORT_DEVICE, REPORT_IN_NAMES, REPORT_OUT_NAMES = 0, 1, 2, 3

DIVINE, SPARK, DARK8MAI, DARK1616M, PARADISO = 49, 30, 28, 6, 3
MODELS = {DIVINE: "Divine", SPARK: "Spark", DARK8MAI: "DARK8MAI", DARK1616M: "DARK1616M",
          PARADISO: "Paradiso"}
# The reports each model sends (the reader waits for these).
REPORTS = {DIVINE: (1, 4), SPARK: (1, 4, 5), DARK1616M: (1, 4, 5), DARK8MAI: (1,),
           PARADISO: (1,)}
RATES = {1: 44100, 2: 48000, 3: 88200, 4: 96000, 5: 176400, 6: 192000, 7: 32000}
CLOCKS = ("Dante", "Word Clock", "Input", "Internal")
HOT = 85  # °C: a Divine goes to standby at about 90 °C
_CONTROLLER = struct.unpack("<I", os.urandom(4))[0]
_PASSWORDS = {}  # {ip: password}: the password a device accepted, for sending changes


class GlensoundError(Exception):
    pass


class NotGlensound(GlensoundError):
    """No answer to GetInfo: not a Glensound device (or not reachable)."""


# --- packets ------------------------------------------------------------------------------

def password_bytes(text):
    """A password as the device keeps it: 8 bytes, zero-padded ("" is the factory password)."""
    raw = text.encode("utf-8") if isinstance(text, str) else bytes(text or b"")
    return raw[:8].ljust(8, b"\x00")


def packet(opcode, payload=b"", password="", flags=NO_METER):
    magic = bytes(a ^ b for a, b in zip(MAGIC, password_bytes(password)))
    return HEADER.pack(magic, HEADER.size + len(payload), opcode, flags, _CONTROLLER) + payload


def unpack(data):
    """A packet from a device: (opcode, flags, payload, multipart) or None. multipart:
    (transaction, part, total payload bytes) for one part of a multi-packet report."""
    if len(data) < HEADER.size:
        return None
    magic, size, opcode, flags, _ = HEADER.unpack_from(data)
    if magic[:7] != MAGIC[:7]:
        return None
    end = min(len(data), size & 0x7FFF or len(data))
    body = data[HEADER.size:end]
    if size & 0x8000 and len(body) >= 4:
        transaction, part, words = struct.unpack_from("<BBH", body)
        return opcode, flags, body[4:], (transaction, part, words * 4)
    return opcode, flags, body, None


def _text(raw):
    return raw.split(b"\x00", 1)[0].decode("utf-8", "replace").strip()


def firmware_text(value):
    """MMMMmmmm ssssssss -> "1.2.3"."""
    return "%d.%d.%d" % (value >> 12, (value >> 8) & 15, value & 255)


def parse_info(payload):
    """An Info (or older LegacyInfo) payload as a dict."""
    if len(payload) < INFO.size:
        raise GlensoundError("Info too short (%d bytes)" % len(payload))
    (firmware, _, _, product, variant, protocol, _, _, dante_id, host, name,
     domain) = INFO.unpack_from(payload)
    return {"product_id": product, "model": MODELS.get(product, "Glensound %d" % product),
            "variant": variant, "protocol": protocol, "firmware": firmware_text(firmware),
            "dante_id": struct.pack("<Q", dante_id).hex(), "host": _text(host),
            "name": _text(name), "domain": _text(domain)}


def blocks(payload):
    """A Report payload's reports: {type: (generation, content)}."""
    out, at = {}, 0
    while at + 4 <= len(payload):
        kind, generation, words = struct.unpack_from("<BBH", payload, at)
        out[kind] = (generation, payload[at + 4:at + 4 + words * 4])
        at += 4 + words * 4
        if not words and kind == 0 and generation == 0:
            break
    return out


def parse_device(content):
    """The standard Device report."""
    if len(content) < DEVICE_REPORT.size:
        return {}
    rate, choice, clock, clock_choice, adc, dac, _, _, flags = DEVICE_REPORT.unpack_from(content)
    return {"sample_rate": rate, "rate_choice": RATES.get(choice, "Auto"),
            "clock": CLOCKS[clock] if clock < len(CLOCKS) else str(clock),
            "clock_choice": CLOCKS[clock_choice] if clock_choice < len(CLOCKS) else
            str(clock_choice), "adc": adc, "dac": dac,
            "links": [bool(flags & 1), bool(flags & 2)],
            "psu": [bool(flags & 4), bool(flags & 8)],
            "poe": [bool(flags & 16), bool(flags & 32)]}


def temperature(value):
    """A status temperature byte (signed) in °C: 0.5 * t + 44."""
    return 0.5 * (value - 256 if value > 127 else value) + 44


def parse_status(product, payload):
    """A Status payload: {"identify", "locked", ...} with each model's own fields."""
    if len(payload) < 8:
        return {}
    flags = struct.unpack_from("<I", payload)[0]
    out = {"identify": bool(flags & 1), "locked": bool(flags & 2)}
    rest = payload[8:]
    if product == DIVINE and len(rest) >= 16:
        out.update(meters=list(rest[4:12]), pot=rest[12], volume=rest[13],
                   temperature=temperature(rest[14]))
    elif product == SPARK and len(rest) >= 28:
        out.update(meters=list(rest[4:24]), leds=rest[24], temperature=temperature(rest[27]))
    elif product == DARK8MAI and len(rest) >= 18:
        out.update(meters=list(rest[0:8]), gains=list(rest[8:16]),
                   modes=[(struct.unpack_from("<H", rest, 16)[0] >> (2 * i)) & 3
                          for i in range(8)])
    elif product == DARK1616M and len(rest) >= 38:
        out.update(meters=list(rest[4:36]), aes3_locked=rest[36], digital=rest[37])
    return out


def level(value):
    """A meter byte ("Dante meter format": 0.5 dB steps down from 0 dBFS) in dBFS; 0xFF (not
    a level) is None."""
    return None if value == 0xFF else -0.5 * value


# --- settings -----------------------------------------------------------------------------

def _db(value):
    return "0 dB" if value == 0 else "%+g dB" % value


ON_OFF = ["Off", "On"]
MIXES = ["None", "Ch 1", "Ch 2", "Ch 3", "Ch 4", "Ch 1+2", "Ch 3+4", "Ch 1-4"]
CHANNELS = ["None", "Ch 1", "Ch 2", "Ch 3", "Ch 4"]
INPUT_MODES = ["", "Line", "Dynamic", "Phantom"]  # (as Glensound Controller names them)
ADC_FILTERS = ["Normal", "Slow", "Short Delay", "Slow, Short Delay"]
DAC_FILTERS = ADC_FILTERS + ["Super Slow"]
SPARK_CHANNELS = ["Cue 1", "Cue 2", "Cue 3", "Cue 4", "Headphones", "Sidetone", "Aux",
                  "Background"]
BUTTONS = ["PGM", "TB1", "TB2", "TB3"]
BUTTON_MODES = ["Intelligent", "Momentary", "Toggle", "Cough", "Always On", "Always Off"]


def trim_text(v):
    """A Divine channel trim (-64 to 63): 0.5 dB steps down, 0.25 dB steps up."""
    return _db(v * 0.5 if v <= 0 else v * 0.25)


def spark_level(v):
    return _db((v - 104) / 2)


def pan_text(v):
    return "Center" if v == 0 else "%s %d" % ("Left" if v < 0 else "Right", abs(v))


def percent(index):
    return "%d%%" % round(index * 100 / 127)


def gain_choices(mode):
    """A DARK input's gains for its mode: Line -9 to +9 dB, Dynamic and Phantom 10 to 61 dB
    (3 dB steps)."""
    if mode == "Line":
        return [_db(-9 + 3 * i) for i in range(7)]
    return ["%d dB" % (10 + 3 * i) for i in range(18)]


class Setting:
    """One value of a device that can be changed: `get(state)` its text (None: not read),
    `choices(settings)` the values it takes, `encode(text, settings)` the command bytes."""

    def __init__(self, section, label, get, choices, encode):
        self.section, self.label, self.get = section, label, get
        self._choices, self._encode = choices, encode

    def choices(self, settings=None):
        return self._choices(settings or {}) if callable(self._choices) else list(self._choices)

    def encode(self, text, settings=None):
        if text not in self.choices(settings):
            raise GlensoundError("%s: %s is not one of its values" % (self.label, text))
        return bytes(b & 0xFF for b in self._encode(text, settings or {}))


def _pick(names, field, index=None):
    """get() for an enum held in state[field] (or state[field][index])."""
    def get(state):
        value = state.get(field)
        if index is not None:
            value = value[index] if isinstance(value, (list, tuple)) and \
                len(value) > index else None
        return names[value] if isinstance(value, int) and 0 <= value < len(names) and \
            names[value] else None
    return get


def _bit(field, bit):
    def get(state):
        value = state.get(field)
        return None if value is None else ON_OFF[bool(value & (1 << bit))]
    return get


def _divine():
    out = [
        Setting("Speaker", "Volume", lambda s: None if s.get("volume") is None else
                percent(s["volume"]), ["%d%%" % p for p in range(101)],
                lambda t, _: (14, round(int(t[:-1]) * 127 / 100), 0, 0)),
        Setting("Speaker", "Mix", _pick(MIXES, "mix"), MIXES[1:],
                lambda t, _: (5, MIXES.index(t), 0, 0))]
    for name, cmd, field, names in (
            ("Lineup", 13, "lineup", ["-18 dBFS", "-20 dBFS", "-24 dBFS"]),
            ("Volume Boost", 17, "boost", ["0 dB", "+6 dB", "+12 dB", "+18 dB", "+24 dB"]),
            ("Volume Limit", 16, "limit", ["0 dB", "-3 dB", "-6 dB", "-9 dB", "-12 dB"]),
            ("Min Volume", 15, "min_volume",
             ["Mute", "-52 dB", "-46 dB", "-40 dB", "-34 dB", "-28 dB"]),
            ("Solo Dim", 11, "dim", ["-6 dB", "-12 dB", "-18 dB", "-24 dB", "-30 dB", "Mute"]),
            ("Min Solo", 12, "min_solo", ["-24 dB", "-30 dB", "-36 dB", "-42 dB", "-48 dB",
                                          "-54 dB", "-58 dB", "Mute"])):
        out.append(Setting("Speaker", name, _pick(names, field), names,
                           lambda t, _, cmd=cmd, names=names: (cmd, names.index(t), 0, 0)))
    out.append(Setting("Speaker", "Speaker Group",
                       _pick(["None"] + [str(n) for n in range(1, 11)], "group"),
                       ["None"] + [str(n) for n in range(1, 11)],
                       lambda t, _: (29, 0 if t == "None" else int(t), 0, 0)))
    for name, cmd, bit in (("LF Cut", 19, 0), ("Phase Invert", 32, 6)):
        out.append(Setting("Speaker", name, _bit("flags", bit), ON_OFF,
                           lambda t, _, cmd=cmd: (cmd, ON_OFF.index(t), 0, 0)))
    for n in range(4):
        ch = "Channel %d" % (n + 1)
        out += [
            Setting("Channels", ch + " Trim", lambda s, n=n: None if s.get("trims") is None
                    else trim_text(s["trims"][n]), [trim_text(v) for v in range(-64, 64)],
                    lambda t, _, n=n: (8, n, [trim_text(v) for v in range(-64, 64)].index(t)
                                       - 64, 0)),
            Setting("Channels", ch + " Delay", lambda s, n=n: None if s.get("delays") is None
                    else "%d ms" % s["delays"][n], ["%d ms" % v for v in range(41)],
                    lambda t, _, n=n: (7, n, int(t.split()[0]), 0)),
            Setting("Channels", ch + " Speech Filter", _bit("speech", n), ON_OFF,
                    lambda t, _, n=n: (9, n, ON_OFF.index(t), 0))]
    for p in range(3):
        out.append(Setting("Channels", "Priority %d" % (p + 1), _pick(CHANNELS, "priority", p),
                           CHANNELS, lambda t, _, p=p: (10, p, CHANNELS.index(t), 0)))
    for m in range(1, len(MIXES)):
        out += [
            Setting("Mixes", "Mix %s" % MIXES[m], _bit("mix_enables", m), ON_OFF,
                    lambda t, _, m=m: (6, m, ON_OFF.index(t), 0)),
            Setting("Mixes", "Mix %s EQ" % MIXES[m], _pick(
                ["Off", "Natural", "Normal", "Pop"], "eq", m - 1),
                ["Off", "Natural", "Normal", "Pop"],
                lambda t, _, m=m: (18, m, ["Off", "Natural", "Normal", "Pop"].index(t), 0))]
    for name, cmd, bit in (("Front Pot", 20, 1), ("Mix Buttons", 21, 2),
                           ("Rear Buttons", 22, 4), ("Dark Mode", 25, 3)):
        out.append(Setting("Panel", name, _bit("flags", bit), ON_OFF,
                           lambda t, _, cmd=cmd: (cmd, ON_OFF.index(t), 0, 0)))
    saves = ["Off", "10 s", "30 s", "60 s", "5 min", "15 min", "30 min", "60 min"]
    out += [
        Setting("Panel", "Meter Mode", _pick(["Off", "Bar", "Colors"], "meter_mode"),
                ["Off", "Bar", "Colors"],
                lambda t, _: (27, ["Off", "Bar", "Colors"].index(t), 0, 0)),
        Setting("Panel", "Brightness", lambda s: None if s.get("brightness") is None else
                "%d%%" % s["brightness"], ["%d%%" % p for p in range(101)],
                lambda t, _: (28, int(t[:-1]), 0, 0)),
        Setting("Panel", "Power Save", _pick(saves, "power_save"), saves,
                lambda t, _: (26, saves.index(t), 0, 0))]
    return out


def _spark():
    gains = ["%d dB" % (g - 8) for g in range(64)]
    levels = [spark_level(v) for v in range(128)]
    pans = [pan_text(v) for v in range(-7, 8)]
    out = [Setting("Microphone", "Mic Gain", _pick(gains, "mic_gain"), gains,
                   lambda t, _: (5, gains.index(t), 0, 0))]
    for name, cmd, bit in (("Phantom Power", 6, 1), ("Compressor", 7, 0),
                           ("Mic Gain Lock", 14, 2), ("Phantom Power Lock", 15, 3)):
        out.append(Setting("Microphone", name, _bit("mic_flags", bit), ON_OFF,
                           lambda t, _, cmd=cmd: (cmd, ON_OFF.index(t), 0, 0)))
    for c, ch in enumerate(SPARK_CHANNELS):
        out += [
            Setting("Channels", ch + " Level", _pick(levels, "levels", c), levels,
                    lambda t, _, c=c: (8, levels.index(t), c, 0)),
            Setting("Channels", ch + " Pan", lambda s, c=c: None if s.get("pans") is None
                    else pan_text(s["pans"][c]), pans,
                    lambda t, _, c=c: (9, pans.index(t) - 7, c, 0)),
            Setting("Channels", ch + " Pot Mode", _pick(["Unlimited", "Limited"], "pot_modes",
                                                        c), ["Unlimited", "Limited"],
                    lambda t, _, c=c: (13, c, ["Unlimited", "Limited"].index(t), 0))]
    for b, button in enumerate(BUTTONS):
        out.append(Setting("Buttons", button + " Mode", _pick(BUTTON_MODES, "button_modes", b),
                           BUTTON_MODES,
                           lambda t, _, b=b: (11, b, BUTTON_MODES.index(t), 0)))
    for b in (1, 2, 3):
        out.append(Setting("Buttons", "%s Mutes PGM" % BUTTONS[b], _bit("ui_flags", b), ON_OFF,
                           lambda t, _, b=b: (12, b, ON_OFF.index(t), 0)))
    return out


def _dark(inputs):
    out = []
    for i in range(inputs):
        name = "Input %d" % (i + 1)
        out += [
            Setting("Inputs", name + " Mode", _pick(INPUT_MODES, "modes", i), INPUT_MODES[1:],
                    lambda t, _, i=i: (6, i, INPUT_MODES.index(t), 0)),
            Setting("Inputs", name + " Gain", lambda s, i=i: _dark_gain(s, i),
                    lambda settings, name=name: gain_choices(settings.get(name + " Mode")),
                    lambda t, settings, name=name, i=i: (
                        5, i, gain_choices(settings.get(name + " Mode")).index(t), 0))]
    return out


def _dark_gain(state, i):
    modes, gains = state.get("modes"), state.get("gains")
    if not modes or not gains or i >= len(modes) or i >= len(gains):
        return None
    choices = gain_choices(INPUT_MODES[modes[i]] if modes[i] < 4 else "")
    return choices[gains[i]] if gains[i] < len(choices) else None


def _dark1616m():
    out = _dark(16)
    pairs = ["Auto", "Analog", "Digital"]
    for p in range(8):
        name = "Inputs %d-%d" % (2 * p + 1, 2 * p + 2)
        out += [Setting("Pairs", name + " Source", _pick(pairs, "choices", p), pairs,
                        lambda t, _, p=p: (7, p, pairs.index(t), 0)),
                Setting("Pairs", name + " Pairing", _pick(["Dual Mono", "Stereo"], "pairs", p),
                        ["Dual Mono", "Stereo"],
                        lambda t, _, p=p: (8, p, ["Dual Mono", "Stereo"].index(t), 0))]
    return out


def _filters(product):
    out = []
    if product in (SPARK, DARK8MAI, DARK1616M):
        out.append(Setting("Audio", "ADC Filter", _pick(ADC_FILTERS, "adc"), ADC_FILTERS,
                           lambda t, _: (3, ADC_FILTERS.index(t), 0, 0)))
    if product in (DIVINE, SPARK, DARK1616M):
        out.append(Setting("Audio", "DAC Filter", _pick(DAC_FILTERS, "dac"), DAC_FILTERS,
                           lambda t, _: (4, (0, 1, 2, 3, 4)[DAC_FILTERS.index(t)], 0, 0)))
    return out


def settings_for(product):
    """The Settings a model has, in the order the Config tab shows them."""
    own = {DIVINE: _divine, SPARK: _spark, DARK8MAI: lambda: _dark(8),
           DARK1616M: _dark1616m}.get(product, list)()
    return own + _filters(product)


def _setting(reading, label):
    return next((s for s in settings_for(reading.get("product_id")) if s.label == label), None)


def _state_divine(content, state):
    if len(content) < 36:
        return
    (flags, eq, priorities, dim, min_solo, *rest) = struct.unpack_from("<IIHBB4b4B12B", content)
    trims, delays, tail = rest[:4], rest[4:8], rest[8:]
    # (tail[0] is the rear panel password: not kept)
    state.update(flags=flags, eq=[(eq >> (4 * m)) & 15 for m in range(1, 8)],
                 priority=[(priorities >> (3 * p)) & 7 for p in range(3)], dim=dim,
                 min_solo=min_solo, trims=list(trims), delays=list(delays),
                 meter_mode=tail[1], boost=tail[2], limit=tail[3], min_volume=tail[4],
                 lineup=tail[5], power_save=tail[6], mix=tail[7], mix_enables=tail[8],
                 speech=tail[9], brightness=tail[10], group=tail[11])


def _state_spark(reports, state):
    ui, mic = reports.get(4), reports.get(5)
    if ui and len(ui) >= 21:
        buttons, pots = struct.unpack_from("<HH", ui)
        pairs = struct.unpack_from("<" + "Bb" * 8, ui, 4)
        state.update(button_modes=[(buttons >> (4 * b)) & 15 for b in range(4)],
                     pot_modes=[(pots >> (2 * c)) & 3 for c in range(8)],
                     levels=list(pairs[::2]), pans=list(pairs[1::2]), ui_flags=ui[20])
    if mic and len(mic) >= 2:
        state.update(mic_gain=mic[0], mic_flags=mic[1])


def _state_dark1616m(reports, state):
    io, mic = reports.get(4), reports.get(5)
    if io and len(io) >= 2:
        choices = struct.unpack_from("<H", io)[0]
        state["choices"] = [(choices >> (2 * p)) & 3 for p in range(8)]
    if mic and len(mic) >= 69:
        modes = struct.unpack_from("<I", mic, 64)[0]
        state["modes"] = [(modes >> (2 * i)) & 3 for i in range(16)]
        state["gains"] = [mic[4 * i + state["modes"][i]] for i in range(16)]
        state["pairs"] = [(mic[68] >> p) & 1 for p in range(8)]


def build(info, config_flags, reports, status):
    """A reading from what the device sent: Info, the Config flags, {report type: content}
    and the Status (parsed)."""
    product = info["product_id"]
    out = dict(info, system="glensound")
    if config_flags is not None:
        out.update(password_ok=bool(config_flags & PASSWORD_VALID),
                   access=bool(config_flags & ACCESS_GRANTED),
                   exclusive=bool(config_flags & EXCLUSIVE))
    state = dict(status or {})
    if REPORT_DEVICE in reports:
        device = parse_device(reports[REPORT_DEVICE])
        out.update({k: device[k] for k in ("sample_rate", "rate_choice", "clock",
                                           "clock_choice", "links", "psu", "poe")
                    if k in device})
        state.update(adc=device.get("adc"), dac=device.get("dac"))
    if status:
        out["locked"] = status.get("locked")
        out["identify"] = status.get("identify")
        if status.get("temperature") is not None:
            out["temperature"] = status["temperature"]
        if status.get("meters"):
            out["meters"] = [level(b) for b in status["meters"]]
        if product == DARK1616M and status.get("aes3_locked") is not None:
            out["aes3_locked"] = ["%d-%d" % (2 * p + 1, 2 * p + 2) for p in range(8)
                                  if status["aes3_locked"] >> p & 1]
            out["digital"] = ["%d-%d" % (2 * p + 1, 2 * p + 2) for p in range(8)
                              if status["digital"] >> p & 1]
    if product == DIVINE and 4 in reports:
        _state_divine(reports[4], state)
    elif product == SPARK:
        _state_spark(reports, state)
    elif product == DARK1616M:
        _state_dark1616m(reports, state)
    out["settings"] = [[s.section, s.label, s.get(state)] for s in settings_for(product)
                       if s.get(state) is not None]
    return out


# --- reading and sending ------------------------------------------------------------------

def _local_ip(ip):
    """This computer's address toward a device (the interface multicast is joined on)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((ip, PORT))
        return s.getsockname()[0]
    except OSError:
        return "0.0.0.0"
    finally:
        s.close()


def _listener(ip):
    """A socket on the Glensound multicast group, or None when it cannot be opened."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        s.bind(("", GROUP_PORT))
        s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                     socket.inet_aton(GROUP) + socket.inet_aton(_local_ip(ip)))
        return s
    except OSError:
        s.close()
        return None


def _ask(sock, ip, port, opcode, want, password="", payload=b"", timeout=2.0):
    """Send one request and wait for the answer with opcode `want`: (flags, payload)."""
    if opcode == GET_INFO:  # (the probe of every unrecognized Dante device: paced)
        pacing.pace()
    sock.sendto(packet(opcode, payload, password), (ip, port))
    deadline = time.monotonic() + timeout
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            raise GlensoundError("no answer on UDP port %d" % port)
        sock.settimeout(left)
        try:
            data, sender = sock.recvfrom(2048)
        except socket.timeout:
            continue
        found = unpack(data)
        if sender[0] == ip and found and found[0] == want:
            return found[1], found[2]


def password_for(ip, logins=None):
    """The password to use on a device: Settings → Device Logins (Glensound), else none."""
    for login in logins or []:
        if login.get("kind") == "glensound" and (login.get("ip") or login.get("device")) == ip:
            return login.get("password") or ""
    return _PASSWORDS.get(ip, "")


def read(ip, port=PORT, timeout=2.0, logins=None, multicast=True, wait=STATUS_WAIT):
    """Read a Glensound device: {"system": "glensound", "model", "firmware", "name", ...,
    "settings": [[section, label, text]]}. Raises GlensoundError."""
    password = password_for(ip, logins)
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    group = None
    try:
        sock.bind(("", 0))
        try:
            _, payload = _ask(sock, ip, port, GET_INFO, INFO_OP, timeout=timeout)
        except GlensoundError as err:
            raise NotGlensound(str(err))
        info = parse_info(payload)
        flags, _ = _ask(sock, ip, port, GET_CONFIG, CONFIG, password, timeout=timeout)
        reports, status = {}, None
        if flags & PASSWORD_VALID:
            _PASSWORDS[ip] = password
            group = _listener(ip) if multicast else None
            sock.sendto(packet(GET_REPORT, bytes(4), password), (ip, port))
            sock.sendto(packet(GET_STATUS, b"", password), (ip, port))
            reports, status = _collect([s for s in (sock, group) if s], ip, info["product_id"],
                                       wait)
        out = build(info, flags, reports, status)
        if flags & PASSWORD_VALID and status is None:
            out["status_note"] = (
                "No status heard: the device sends it to multicast group %s port %d, which "
                "this computer did not receive." % (GROUP, GROUP_PORT) if not
                flags & ACCESS_GRANTED or group or not multicast else
                "No status heard: UDP port %d is in use on this computer." % GROUP_PORT)
        out["port"] = port
        return out
    except OSError as err:
        raise GlensoundError(str(err))
    finally:
        sock.close()
        if group:
            group.close()


def _collect(socks, ip, product, wait):
    """Reports and the status from a device until all have come or `wait` runs out."""
    reports, status, parts = {}, None, {}
    want = set(REPORTS.get(product, (REPORT_DEVICE,)))
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline and (status is None or not want <= set(reports)):
        ready, _, _ = select.select(socks, [], [], max(0.0, deadline - time.monotonic()))
        for s in ready:
            try:
                data, sender = s.recvfrom(4096)
            except OSError:
                continue
            found = unpack(data)
            if sender[0] != ip or not found:
                continue
            opcode, _, body, multi = found
            if opcode == STATUS:
                status = parse_status(product, body)
            elif opcode == REPORT:
                if multi:
                    transaction, part, total = multi
                    got = parts.setdefault(transaction, {})
                    got[part] = body
                    joined = b"".join(got[k] for k in sorted(got))
                    if len(joined) < total:
                        continue
                    body = joined[:total]
                for kind, (_, content) in blocks(body).items():
                    reports[kind] = content
    return reports, status


def send(ip, reading, label, value, port=None, timeout=2.0):
    """Change one setting (a label from reading["settings"]) to `value`. Raises
    GlensoundError when the device refuses the password."""
    setting = _setting(reading, label)
    if setting is None:
        raise GlensoundError("%s: not a setting of this %s" % (label, reading.get("model")))
    current = {row[1]: row[2] for row in reading.get("settings") or []}
    command = setting.encode(value, current)
    password = _PASSWORDS.get(ip, "")
    port = port or reading.get("port") or PORT
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.bind(("", 0))
        flags, _ = _ask(sock, ip, port, GET_CONFIG, CONFIG, password, timeout=timeout)
        if not flags & PASSWORD_VALID:
            raise GlensoundError("password refused: set the device's password in Settings → "
                                 "Device Logins (Glensound)")
        if not flags & ACCESS_GRANTED and flags & EXCLUSIVE:
            raise GlensoundError("another Glensound controller has exclusive access")
        sock.sendto(packet(SET_CONTROL, command, password, flags=0), (ip, port))
    except OSError as err:
        raise GlensoundError(str(err))
    finally:
        sock.close()


# --- the map ------------------------------------------------------------------------------

def values(reading):
    """{label: (section, text)} of the settings read."""
    return {row[1]: (row[0], row[2]) for row in reading.get("settings") or []}


def choices(reading, label):
    setting = _setting(reading, label)
    current = {row[1]: row[2] for row in reading.get("settings") or []}
    return setting.choices(current) if setting else []


def problems(name, data):
    """[(severity, text)] about one reading."""
    out = []
    if data.get("password_ok") is False:
        out.append(("info", "%s: password refused: set it in Settings → Device Logins "
                            "(Glensound)" % name))
    elif data.get("exclusive") and data.get("access") is False:
        out.append(("info", "%s: another Glensound controller has exclusive access" % name))
    if data.get("locked") is False:
        out.append(("warning", "%s: clock not locked" % name))
    if isinstance(data.get("temperature"), (int, float)) and data["temperature"] >= HOT:
        out.append(("warning", "%s: temperature %g °C" % (name, data["temperature"])))
    return out


def changes(name, old, new):
    """[(severity, text)] for the Log between two readings."""
    out = []
    if old.get("locked") is True and new.get("locked") is False:
        out.append(("warning", "%s: clock lost lock" % name))
    elif old.get("locked") is False and new.get("locked") is True:
        out.append(("info", "%s: clock locked" % name))
    for key, what in (("links", ("Primary link", "Secondary link")),
                      ("psu", ("PSU 1", "PSU 2")), ("poe", ("PoE 1", "PoE 2"))):
        for i, (a, b) in enumerate(zip(old.get(key) or [], new.get(key) or [])):
            if a and not b:
                out.append(("warning", "%s: %s %s" % (
                    name, what[i], "down" if key == "links" else "off")))
            elif b and not a:
                out.append(("info", "%s: %s %s" % (
                    name, what[i], "up" if key == "links" else "on")))
    if old.get("sample_rate") and new.get("sample_rate") and \
            old["sample_rate"] != new["sample_rate"]:
        out.append(("info", "%s: sample rate %s → %s" % (
            name, rate_text(old["sample_rate"]), rate_text(new["sample_rate"]))))
    before = values(old)
    for label, (_, text) in values(new).items():
        if label in before and before[label][1] != text:
            out.append(("info", "%s: %s %s → %s" % (name, label, before[label][1], text)))
    return out


def change_text(label, before, after):
    """A change in words: "Volume 75% → 50%"."""
    return "%s %s → %s" % (label, before or "none", after)


def rate_text(hz):
    return "%g kHz" % (hz / 1000) if hz else ""


class Live:
    """A Glensound device kept connected while its page is open: its status (meters, 10 a
    second) and reports, heard on the multicast group and on this socket; GetConfig every
    KEEPALIVE seconds keeps it connected (shared access). `update(reading)` is called (on
    this thread) with each newer reading: `reading` with the new values in it."""

    KEEPALIVE = 4.0

    def __init__(self, ip, reading, update, port=None):
        self.ip, self.reading, self.update = ip, dict(reading), update
        self.port = port or reading.get("port") or PORT
        self.running = False
        self.thread = None

    def start(self):
        import threading
        self.running = True
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def stop(self):
        self.running = False

    def _run(self):
        password = _PASSWORDS.get(self.ip, "")
        product = self.reading.get("product_id")
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        group = None
        reports, status, parts = {}, None, {}
        flags = (PASSWORD_VALID if self.reading.get("password_ok") is not False else 0) | (
            ACCESS_GRANTED if self.reading.get("access") else 0)
        try:
            sock.bind(("", 0))
            group = _listener(self.ip)
            socks = [x for x in (sock, group) if x]
            sock.sendto(packet(GET_REPORT, bytes(4), password, flags=0), (self.ip, self.port))
            sock.sendto(packet(GET_STATUS, b"", password, flags=0), (self.ip, self.port))
            next_keepalive = time.monotonic() + self.KEEPALIVE
            while self.running:
                now = time.monotonic()
                if now >= next_keepalive:
                    sock.sendto(packet(GET_CONFIG, b"", password, flags=0),
                                (self.ip, self.port))
                    next_keepalive = now + self.KEEPALIVE
                ready, _, _ = select.select(socks, [], [], 0.5)
                changed = False
                for s in ready:
                    try:
                        data, sender = s.recvfrom(4096)
                    except OSError:
                        continue
                    found = unpack(data)
                    if sender[0] != self.ip or not found:
                        continue
                    opcode, got_flags, body, multi = found
                    if opcode == CONFIG:
                        flags = got_flags
                    elif opcode == STATUS:
                        status = parse_status(product, body)
                        changed = True
                    elif opcode == REPORT:
                        if multi:
                            transaction, part, total = multi
                            got = parts.setdefault(transaction, {})
                            got[part] = body
                            joined = b"".join(got[k] for k in sorted(got))
                            if len(joined) < total:
                                continue
                            body = joined[:total]
                            parts.pop(transaction, None)
                        for kind, (_, content) in blocks(body).items():
                            reports[kind] = content
                        changed = True
                if changed and self.running:
                    self.reading = merge(self.reading, build(self.reading, flags, reports,
                                                             status))
                    self.update(self.reading)
        except OSError:
            pass
        finally:
            sock.close()
            if group:
                group.close()


def merge(old, new):
    """A reading with `new`'s values over `old`'s: settings not in `new` (a report not heard
    yet) are kept."""
    out = dict(old)
    out.update({k: v for k, v in new.items() if k != "settings"})
    rows = {row[1]: list(row) for row in old.get("settings") or []}
    for row in new.get("settings") or []:
        rows[row[1]] = list(row)
    order = [s.label for s in settings_for(new.get("product_id"))]
    out["settings"] = sorted(rows.values(), key=lambda r: order.index(r[1])
                             if r[1] in order else len(order))
    return out


if __name__ == "__main__":  # python -m dante_mapper.glensound <ip> [password]
    import json
    import sys
    if len(sys.argv) < 2:
        sys.exit("usage: python -m dante_mapper.glensound <ip> [password]")
    found = [{"kind": "glensound", "device": sys.argv[1], "password": sys.argv[2]}] \
        if len(sys.argv) > 2 else None
    print(json.dumps(read(sys.argv[1], logins=found), indent=1, ensure_ascii=False))
