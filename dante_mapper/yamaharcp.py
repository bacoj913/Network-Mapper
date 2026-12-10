"""Yamaha Remote Control Protocol (RCP) for preamps: the RMP-D8, Rio and Tio stage boxes.

RCP is text over TCP port 49280, one command per line:
    get IO:Current/InCh/HAGain 0 0         ->  OK get IO:Current/InCh/HAGain 0 0 30
    set IO:Current/InCh/48VOn 2 0 1        ->  OK set IO:Current/InCh/48VOn 2 0 1
A change made elsewhere (the front panel, a console) arrives as "NOTIFY set ...".
Meters: "mtrstart IO:Current/Dev/InputLevel 100" sends
"NOTIFY mtr IO:Current/Dev/InputLevel mtr 7e 6a ..." (hex, dB = value - 126) about every
100 ms for about 10 s; it is sent again to keep them coming.

A reading: {"system": "rcp", "ip", "model", "name", "inputs", "settings": [[section, label,
text]], "meters": [dBFS or None per input], "runmode", "error"}.
"""

import re
import socket
import threading
import time

PORT = 49280
METERS = "IO:Current/Dev/InputLevel"
METER_EVERY = 100  # ms between meter messages
METER_AGAIN = 8.0  # s: mtrstart sent again before the device stops sending
KEEPALIVE = 10.0  # s

ON_OFF = ["Off", "On"]
GAINS = ["%d dB" % g for g in range(-6, 67)]
# The HPF frequencies a Rio's knob steps through (Hz x 10).
HPF_STEPS = [200, 212, 224, 236, 250, 265, 280, 300, 315, 335, 355, 375, 400, 425, 450, 475,
             500, 530, 560, 600, 630, 670, 710, 750, 800, 850, 900, 950, 1000, 1060, 1120,
             1180, 1250, 1320, 1400, 1500, 1600, 1700, 1800, 1900, 2000, 2120, 2240, 2360,
             2500, 2650, 2800, 3000, 3150, 3350, 3550, 3750, 4000, 4250, 4500, 4750, 5000,
             5300, 5600, 6000]

# Each input's settings: (label after "Input n", RCP address, kind).
INPUT_SETTINGS = (
    ("Gain", "IO:Current/InCh/HAGain", "gain"),
    ("+48V", "IO:Current/InCh/48VOn", "switch"),
    ("HPF", "IO:Current/InCh/HPFOn", "switch"),
    ("HPF Freq", "IO:Current/InCh/HPFFreq", "hpf"),
)
DEVICE_SETTINGS = (
    ("Mute", "IO:Current/Dev/MuteOn", "switch"),
)


class RcpError(Exception):
    pass


# --- which devices ------------------------------------------------------------------------

_MODELS = re.compile(r"rmp-?d8|\b[rt]io\d{4}|\brsio\d|\bri8-?d", re.I)


def is_preamp(model, name=""):
    """Whether a Dante device's model (or name) is a Yamaha preamp that answers RCP."""
    return bool(_MODELS.search(str(model or "")) or _MODELS.search(str(name or "")))


def input_count(model):
    """Inputs by model: RMP-D8 8, Rio3224 32, Rio1608 16, Tio1608 16, Ri8-D 8; or None."""
    text = str(model or "").lower()
    if re.search(r"rmp-?d8|ri8-?d", text):
        return 8
    found = re.search(r"[rt]io(\d\d)\d\d", text)
    return int(found.group(1)) if found else None


# --- values -------------------------------------------------------------------------------

def _text(kind, raw):
    if kind == "switch":
        return "On" if int(raw) else "Off"
    if kind == "gain":
        return "%d dB" % int(raw)
    if kind == "hpf":
        return "%g Hz" % (int(raw) / 10)
    return str(raw)


def _raw(kind, text):
    """A value's text as RCP sends it; raises ValueError for a value it does not take."""
    text = str(text).strip()
    if kind == "switch":
        if text not in ON_OFF:
            raise ValueError(text)
        return ON_OFF.index(text)
    number = float(re.sub(r"[^0-9.+-]", "", text))
    if kind == "gain":
        if not -6 <= number <= 66:
            raise ValueError(text)
        return int(round(number))
    if kind == "hpf":
        return min(HPF_STEPS, key=lambda s: abs(s - number * 10))
    raise ValueError(text)


def _choices_for(kind):
    return {"switch": ON_OFF, "gain": GAINS,
            "hpf": ["%g Hz" % (s / 10) for s in HPF_STEPS]}.get(kind, [])


def _setting(label):
    """(address, x, kind) of a label: "Input 3 Gain" -> (HAGain, 2, "gain")."""
    found = re.match(r"Input (\d+) (.+)$", label)
    if found:
        for name, address, kind in INPUT_SETTINGS:
            if name == found.group(2):
                return address, int(found.group(1)) - 1, kind
        return None
    for name, address, kind in DEVICE_SETTINGS:
        if name == label:
            return address, 0, kind
    return None


def values(reading):
    """{label: (section, text)} of the settings read."""
    return {row[1]: (row[0], row[2]) for row in reading.get("settings") or []}


def choices(reading, label):
    setting = _setting(label)
    return _choices_for(setting[2]) if setting else []


def change_text(label, before, after):
    return "%s %s → %s" % (label, before or "none", after)


def problems(name, reading):
    """[(severity, text)] about one reading."""
    out = []
    if (reading or {}).get("error") not in (None, "", "none", "None"):
        out.append(("warning", "%s: %s" % (name, reading["error"])))
    if values(reading or {}).get("Mute", (None, None))[1] == "On":
        out.append(("info", "%s: muted" % name))
    return out


def changes(name, old, new):
    """[(severity, text)] for what changed between two readings."""
    before = {k: v[1] for k, v in values(old or {}).items()}
    out = []
    for label, (_, text) in values(new or {}).items():
        if label in before and before[label] != text:
            out.append(("info", "%s: %s" % (name, change_text(label, before[label], text))))
    return out


def meter_db(value):
    """A meter's hex value as dBFS (None: no signal)."""
    try:
        v = int(value, 16)
    except ValueError:
        return None
    return None if v <= 0 else float(v - 126)


# --- lines ----------------------------------------------------------------------------------

def split(line):
    """A reply line's words; quoted words kept whole, without their quotes."""
    return [w.strip('"') for w in re.findall(r'"[^"]*"|\S+', line)]


def apply(reading, words):
    """Put one reply or NOTIFY ("OK get ...", "NOTIFY set ...", "NOTIFY mtr ...") in a
    reading. Returns True when something in it changed."""
    if len(words) < 3 or words[0] not in ("OK", "OKM", "NOTIFY"):
        return False
    action = words[1]
    if action == "devinfo" and len(words) >= 4:
        key = {"productname": "model", "devicename": "name"}.get(words[2])
        if key and reading.get(key) != words[3]:
            reading[key] = words[3]
            return True
        return False
    if action == "devstatus" and len(words) >= 4:
        key = {"runmode": "runmode", "error": "error"}.get(words[2])
        if key and reading.get(key) != words[3]:
            reading[key] = words[3]
            return True
        return False
    if action == "mtr" and len(words) >= 5 and words[2] == METERS:
        levels = [meter_db(v) for v in words[4:]][:reading.get("inputs") or None]
        reading["meters"] = levels
        return True
    if action in ("get", "set") and len(words) >= 6:
        address, x, raw = words[2], words[3], words[5]
        for name, addr, kind in INPUT_SETTINGS:
            if addr == address:
                section, label = "Input %d" % (int(x) + 1), "Input %d %s" % (int(x) + 1, name)
                break
        else:
            for name, addr, kind in DEVICE_SETTINGS:
                if addr == address:
                    section, label = "Device", name
                    break
            else:
                return False
        try:
            text = _text(kind, raw)
        except ValueError:
            return False
        rows = reading.setdefault("settings", [])
        for row in rows:
            if row[1] == label:
                if row[2] == text:
                    return False
                row[2] = text
                return True
        rows.append([section, label, text])
        return True
    return False


class _Link:
    """One TCP connection: lines sent, lines read. Opened from each card on the device's
    subnet in turn (netif.connect: two VLANs can use one subnet, as a link-local and a
    static network on one card do with a second address)."""

    def __init__(self, ip, port=PORT, timeout=2.0, connect=None):
        if connect is None:
            from . import netif
            self.sock = netif.connect(ip, port, timeout)
        else:
            self.sock = connect((ip, port), timeout)
        self.sock.settimeout(timeout)
        self.buffer = b""

    def send(self, *lines):
        self.sock.sendall("".join(line + "\n" for line in lines).encode())

    def lines(self, until):
        """Lines read until `until` (monotonic time); none left: an empty list."""
        out = []
        while not out:
            if b"\n" in self.buffer:
                break
            left = until - time.monotonic()
            if left <= 0:
                return out
            self.sock.settimeout(left)
            try:
                data = self.sock.recv(65536)
            except socket.timeout:
                return out
            if not data:
                raise RcpError("the connection was closed")
            self.buffer += data
        *done, self.buffer = self.buffer.split(b"\n")
        return [d.decode("utf-8", "replace").strip() for d in done if d.strip()]

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


def _gets(inputs):
    out = ["devinfo productname", "devinfo devicename", "devstatus runmode", "devstatus error"]
    for x in range(inputs):
        out += ["get %s %d 0" % (address, x) for _, address, _ in INPUT_SETTINGS]
    out += ["get %s 0 0" % address for _, address, _ in DEVICE_SETTINGS]
    return out


def read(ip, model=None, port=PORT, timeout=2.0, connect=None):
    """One preamp's settings. Raises RcpError when it does not answer RCP."""
    try:
        link = _Link(ip, port, timeout, connect)
    except OSError as err:
        raise RcpError(str(err))
    try:
        inputs = input_count(model) or 8
        reading = {"system": "rcp", "ip": ip, "model": model, "name": None,
                   "inputs": inputs, "settings": [], "meters": [None] * inputs}
        asked = _gets(inputs)
        link.send(*asked)
        answers = 0
        until = time.monotonic() + timeout
        while answers < len(asked):
            got = link.lines(until)
            if not got:
                break
            for line in got:
                words = split(line)
                if words and words[0] in ("OK", "OKM", "ERROR") and len(words) > 1 and \
                        words[1] in ("get", "devinfo", "devstatus"):
                    answers += 1
                apply(reading, words)
        if not answers:
            raise RcpError("no answer over Yamaha RCP")
        if input_count(reading.get("model")):
            reading["inputs"] = input_count(reading["model"])
            reading["settings"] = [r for r in reading["settings"]
                                   if not r[0].startswith("Input ")
                                   or int(r[0].split()[1]) <= reading["inputs"]]
            reading["meters"] = [None] * reading["inputs"]
        return reading
    except OSError as err:
        raise RcpError(str(err))
    finally:
        link.close()


def send(ip, reading, label, value, port=PORT, timeout=2.0, connect=None):
    """Change one setting (a label from reading["settings"]) to `value`."""
    setting = _setting(label)
    if setting is None:
        raise RcpError("%s: not a setting of this %s" % (label, reading.get("model")))
    address, x, kind = setting
    try:
        raw = _raw(kind, value)
    except ValueError:
        raise RcpError("%s: %s is not a value it takes" % (label, value))
    try:
        link = _Link(ip, port, timeout, connect)
    except OSError as err:
        raise RcpError(str(err))
    try:
        link.send("set %s %d 0 %d" % (address, x, raw))
        until = time.monotonic() + timeout
        while True:
            got = link.lines(until)
            if not got:
                raise RcpError("no answer")
            for line in got:
                words = split(line)
                if len(words) > 2 and words[1] == "set" and words[2] == address:
                    if words[0] == "ERROR":
                        raise RcpError(" ".join(words[3:]) or "refused")
                    if words[0] == "OK":
                        return
    except OSError as err:
        raise RcpError(str(err))
    finally:
        link.close()


class Live:
    """A preamp kept connected while its page or tile is shown: its meters (about 10 a
    second) and each change made elsewhere. `update(reading)` is called (on this thread)
    with each newer reading."""

    def __init__(self, ip, reading, update, port=PORT, connect=None):
        self.ip, self.reading, self.update = ip, _copy(reading), update
        self.port, self.connect = port, connect
        self.running = False
        self.thread = None
        self.link = None

    def start(self):
        self.running = True
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def stop(self):
        self.running = False

    def _run(self):
        while self.running:
            try:
                self.link = _Link(self.ip, self.port, 3.0, self.connect)
            except OSError:
                self._wait(5.0)
                continue
            try:
                self._listen()
            except (OSError, RcpError):
                pass
            finally:
                self.link.close()
            self._wait(2.0)

    def _wait(self, seconds):
        until = time.monotonic() + seconds
        while self.running and time.monotonic() < until:
            time.sleep(0.2)

    def _listen(self):
        link = self.link
        link.send("scpmode keepalive %d" % int(KEEPALIVE * 1000),
                  *_gets(self.reading.get("inputs") or 8))
        meters_at = keep_at = 0.0
        while self.running:
            now = time.monotonic()
            if now >= meters_at:
                link.send("mtrstart %s %d" % (METERS, METER_EVERY))
                meters_at = now + METER_AGAIN
            if now >= keep_at:
                link.send("devstatus runmode")
                keep_at = now + KEEPALIVE / 2
            changed = False
            for line in link.lines(now + 0.5):
                changed = apply(self.reading, split(line)) or changed
            if changed and self.running:
                self.update(_copy(self.reading))


def _copy(reading):
    out = dict(reading)
    out["settings"] = [list(r) for r in reading.get("settings") or []]
    out["meters"] = list(reading.get("meters") or [])
    return out
