"""DirectOut audio processors (PRODIGY.MC, PRODIGY.MP, PRODIGY.MX, MAVEN.A) over their
control protocol: JSON over TCP port 5003, one message per line, no login.

    -> {"type": "get", "seq": 1}                       the whole state
    <- {"type": "get_resp", "payload": {...}}
    -> {"type": "cmd", "payload": "enable_auto_update", "seq": 2}
    <- {"type": "update", "payload": {...}}            a change, as a part of the state
    -> {"type": "set", "obj": ["settings", "output_gain", 3], "payload": -6.0, "seq": 3}
    <- {"type": "ack"} or {"type": "error", ...}
    -> {"type": "cmd", "payload": "recall_snapshot_4"}  also "flash" (Identify)

In an update, a list is sent as [index, value] pairs: only the items that changed.

A reading: {"system": "directout", "ip", "model", "name", "serial", "firmware",
"state": the device's whole state, as it sent it}.
"""

import copy
import json
import re
import socket
import threading
import time

PORT = 5003
MODELS = ("PRODIGY.MC", "PRODIGY.MP", "PRODIGY.MX", "MAVEN.A")
_NAMES = re.compile(r"prodigy|maven|directout|direct out", re.I)
EARS_ACTIVE = {0: "Main", 1: "Backup", 2: "Recovery"}
GAIN_RANGE = (-144.0, 18.0)  # dB: output gain
TRIM_RANGE = (-24.0, 24.0)  # dB: input and output trim


class DirectOutError(Exception):
    """The device did not answer, or refused a change."""


def is_directout(*texts):
    """Whether a device's model, name or host name says it is a DirectOut processor."""
    return any(_NAMES.search(t or "") for t in texts)


def get(state, path, default=None):
    """The value at `path` ("/settings/output_gain/3") in a state, else `default`."""
    node = state
    for part in path_parts(path):
        if isinstance(node, dict) and part in node:
            node = node[part]
        elif isinstance(node, dict) and str(part) in node:
            node = node[str(part)]
        elif isinstance(node, list) and isinstance(part, int) and 0 <= part < len(node):
            node = node[part]
        else:
            return default
    return node


def path_parts(path):
    """"/settings/output_gain/3" -> ["settings", "output_gain", 3] (as the device takes it)."""
    return [int(p) if p.isdigit() else p for p in str(path).strip("/").split("/") if p]


def patch_for(path, value):
    """An update's payload that sets one value: "/settings/output_gain/3", -6.0 ->
    {"settings": {"output_gain": [[3, -6.0]]}} (for merge)."""
    out = value
    for part in reversed(path_parts(path)):
        out = [[part, out]] if isinstance(part, int) else {part: out}
    return out


def merge(state, patch):
    """Apply an update's payload to a state (in place): objects merged key by key; a list
    of [index, value] pairs sets those items; anything else replaces the value."""
    if isinstance(patch, dict):
        if not isinstance(state, dict):
            return copy.deepcopy(patch)
        for key, value in patch.items():
            state[key] = merge(state.get(key), value)
        return state
    if isinstance(patch, list) and patch and all(
            isinstance(p, list) and len(p) == 2 and isinstance(p[0], int) for p in patch):
        out = state if isinstance(state, list) else []
        for index, value in patch:
            while len(out) <= index:
                out.append(None)
            out[index] = merge(out[index], value)
        return out
    return copy.deepcopy(patch)


# Readings -----------------------------------------------------------------------------------

def _info(state):
    info = state.get("device_info") or {}
    if isinstance(info.get("version_fpga"), (str, int, float)):
        firmware = str(info["version_fpga"])
    else:
        firmware = ".".join(str(x) for x in (info.get("image_build") or [])[:2] if x is not None)
    return {"model": info.get("model"), "name": info.get("name"),
            "serial": info.get("serial_number"), "firmware": firmware or None}


def reading_from(ip, state):
    """A reading from the device's whole state."""
    return dict({"system": "directout", "ip": ip, "state": state}, **_info(state))


def _list(state, path):
    value = get(state, path)
    return value if isinstance(value, list) else []


def _mute_path(reading):
    return "/settings/output_mute" if reading.get("model") == "MAVEN.A" else "/settings/mute"


def _routing_path(reading):
    return "/settings/routing" if reading.get("model") in ("MAVEN.A", "PRODIGY.MC") else \
        "/settings/easy_routing"


def channels(reading, kind):
    """The inputs or outputs ("input", "output"): [{"index" (from 1), "label", "mute",
    "polarity", "trim", "gain" (outputs), "paths": {setting: path}}]."""
    state = reading.get("state") or {}
    mute = "/settings/input_mute" if kind == "input" else _mute_path(reading)
    labels = _list(state, "/settings/%s_labels" % kind)
    columns = {"mute": mute, "polarity": "/settings/%s_polarity" % kind,
               "trim": "/settings/%s_trim" % kind}
    if kind == "output":
        columns["gain"] = "/settings/output_gain"
    lists = {k: _list(state, p) for k, p in columns.items()}
    count = max([len(labels)] + [len(v) for v in lists.values()])
    out = []
    for n in range(count):
        row = {"index": n + 1, "label": labels[n] if n < len(labels) else "",
               "paths": {k: "%s/%d" % (p, n) for k, p in columns.items()}}
        for k, values in lists.items():
            row[k] = values[n] if n < len(values) else None
        out.append(row)
    return out


def routing(reading):
    """Each destination's source: [{"index" (from 1), "label", "source", "path"}]."""
    state = reading.get("state") or {}
    path = _routing_path(reading)
    labels = _list(state, "/settings/output_labels")
    out = []
    for n, source in enumerate(_list(state, path)):
        out.append({"index": n + 1, "label": labels[n] if n < len(labels) else "",
                    "source": source, "path": "%s/%d" % (path, n)})
    return out


_ACRONYMS = {"madi", "aes", "adat", "src", "dsp", "rav", "smpte"}


def source_text(source):
    """A routing source as shown: "madi_1" -> "MADI 1", "analog_3" -> "Analog 3", None ->
    "None"."""
    if source in (None, ""):
        return "None"
    words = str(source).replace("_", " ").split()
    return " ".join(w.upper() if w.lower() in _ACRONYMS else w.capitalize() if w.isalpha()
                    else w for w in words)


def sources(reading):
    """The routing sources to choose from: each source the device's routing uses now, in its
    order, then None (no source)."""
    out = []
    for r in routing(reading):
        if r["source"] not in (None, "") and r["source"] not in out:
            out.append(r["source"])
    return out + [None]


def value_text(setting, value):
    """A channel setting's value as shown: "-6.0 dB"; mute as "On" / "Off" (muted);
    polarity "Normal" / "Inverted"."""
    if setting == "source":
        return source_text(value)
    if value is None:
        return ""
    if setting in ("trim", "gain"):
        return "%.1f dB" % float(value)
    if setting == "mute":  # (as a console's ON key: "Off" while muted)
        return "Off" if value else "On"
    if setting == "polarity":
        return "Inverted" if value else "Normal"
    return str(value)


def change_text(label, before, after):
    """"Output 2 Gain: -6.0 dB -> -3.0 dB" for the changes row."""
    return "%s: %s → %s" % (label, before, after) if before not in (None, "") else \
        "%s: %s" % (label, after)


def snapshots(reading):
    """The stored snapshots: [{"id", "name", "position"}], valid ones only."""
    out = []
    for n, s in enumerate(_list(reading.get("state") or {}, "/snapshots")):
        if isinstance(s, dict) and s.get("valid"):
            out.append({"id": n, "name": s.get("name") or "", "position": s.get("position")})
    return out


def status(reading):
    """[(name, text, mark)]: sample rate, the last snapshot recalled, warnings, each EARS
    input manager's active input, the GPIs. mark: None, "warn" or "bad"."""
    state = reading.get("state") or {}
    rows = []
    rate = get(state, "/status/ref_frequency")
    if isinstance(rate, (int, float)):
        rows.append(("Sample Rate", "%g kHz" % round(rate / 1000.0, 2) if rate > 1000
                     else "%g kHz" % round(rate, 2), None))
    last = get(state, "/last_snapshot_recalled_name")
    if last:
        rows.append(("Last Snapshot", str(last), None))
    if get(state, "/status/warnings/active"):
        rows.append(("Warning", str(get(state, "/status/warnings/message") or "Active"),
                     "warn"))
    for n, ears in enumerate(_list(state, "/status/ears_status")):
        if isinstance(ears, dict) and ears.get("active") in EARS_ACTIVE:
            active = EARS_ACTIVE[ears["active"]]
            rows.append(("EARS %d" % (n + 1), active, None if active == "Main" else "warn"))
    for n, on in enumerate(_list(state, "/status/gpi")):
        rows.append(("GPI %d" % (n + 1), "On" if on else "Off", None))
    return rows


def problems(name, reading):
    """[(severity, text)] for the device's problems: a warning it reports, an EARS input
    manager not on its main input."""
    out = []
    for label, text, mark in status(reading):
        if mark == "warn" and label == "Warning":
            out.append(("warning", "%s: %s" % (name, text)))
        elif mark == "warn" and label.startswith("EARS"):
            out.append(("warning", "%s: %s on its %s input" % (name, label, text.lower())))
    return out


# The connection -----------------------------------------------------------------------------

class _Link:
    """One TCP connection to the device: JSON messages, one per line."""

    def __init__(self, ip, port=PORT, timeout=3.0, connect=None):
        if connect is None:
            from . import netif
            self.sock = netif.connect(ip, port, timeout)
        else:
            self.sock = connect((ip, port), timeout)
        self.sock.settimeout(timeout)
        self.buffer = b""
        self.seq = 0

    def send(self, message):
        self.seq += 1
        message = dict(message, seq=self.seq)
        self.sock.sendall((json.dumps(message) + "\n").encode())
        return self.seq

    def messages(self, until):
        """The messages read until `until` (monotonic time); none: an empty list."""
        while b"\n" not in self.buffer:
            left = until - time.monotonic()
            if left <= 0:
                return []
            self.sock.settimeout(left)
            try:
                data = self.sock.recv(262144)
            except socket.timeout:
                return []
            if not data:
                raise DirectOutError("the connection was closed")
            self.buffer += data
        *lines, self.buffer = self.buffer.split(b"\n")
        out = []
        for line in lines:
            line = line.strip()
            if line.startswith(b"{"):
                try:
                    out.append(json.loads(line.decode("utf-8", "replace")))
                except ValueError:
                    continue
        return out

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


def _open(ip, port, timeout, connect):
    try:
        return _Link(ip, port, timeout, connect)
    except OSError as err:
        raise DirectOutError(str(err))


def _state(link, timeout):
    """Ask for the whole state; wait for it."""
    link.send({"type": "get"})
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        for m in link.messages(until):
            if m.get("type") == "get_resp" and not isinstance(m.get("obj"), (str, list)):
                return m.get("payload") or {}
            if m.get("type") == "error":
                raise DirectOutError(str(m.get("payload") or m.get("message") or "error"))
    raise DirectOutError("no answer on port %d" % PORT)


def read(ip, port=PORT, timeout=3.0, connect=None):
    """The device's whole state, as a reading. Raises DirectOutError."""
    link = _open(ip, port, timeout, connect)
    try:
        return reading_from(ip, _state(link, timeout))
    except OSError as err:
        raise DirectOutError(str(err))
    finally:
        link.close()


def _wait_ack(link, seq, timeout):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        for m in link.messages(until):
            if m.get("type") == "error":
                raise DirectOutError(str(m.get("payload") or m.get("message") or "refused"))
            if m.get("type") == "ack" and m.get("seq") in (None, seq):
                return
    # (no ack: the change may still have been made; the next read shows it)


def send(ip, path, value, port=PORT, timeout=3.0, connect=None):
    """Set one value (`path` as "/settings/output_gain/3"). Raises DirectOutError."""
    if value is not None and not isinstance(value, (str, int, float, bool)):
        raise DirectOutError("%s: not a value it takes" % path)  # (None: no routing source)
    link = _open(ip, port, timeout, connect)
    try:
        seq = link.send({"type": "set", "obj": path_parts(path), "payload": value})
        _wait_ack(link, seq, timeout)
    except OSError as err:
        raise DirectOutError(str(err))
    finally:
        link.close()


def command(ip, payload, port=PORT, timeout=3.0, connect=None):
    """A command: "recall_snapshot_4", "flash" (Identify). Raises DirectOutError."""
    link = _open(ip, port, timeout, connect)
    try:
        seq = link.send({"type": "cmd", "payload": payload})
        _wait_ack(link, seq, timeout)
    except OSError as err:
        raise DirectOutError(str(err))
    finally:
        link.close()


class Live:
    """A device kept connected while its page is shown: the whole state, then each change
    it sends (a change made on the device or in globcon too), passed to `callback(reading)`
    at most every half second."""

    def __init__(self, ip, reading, callback, port=PORT, connect=None):
        self.ip, self.port, self.connect = ip, port, connect
        self.reading = copy.deepcopy(reading)
        self.callback = callback
        self.stopped = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self.thread.start()

    def stop(self):
        self.stopped.set()

    def _run(self):
        while not self.stopped.is_set():
            try:
                link = _Link(self.ip, self.port, 3.0, self.connect)
            except OSError:
                self.stopped.wait(5.0)
                continue
            try:
                self.reading = reading_from(self.ip, _state(link, 3.0))
                self.callback(copy.deepcopy(self.reading))
                link.send({"type": "cmd", "payload": "enable_auto_update"})
                sent = time.monotonic()
                dirty = False
                while not self.stopped.is_set():
                    for m in link.messages(time.monotonic() + 0.5):
                        if m.get("type") == "update":
                            merge(self.reading["state"], m.get("payload") or {})
                            dirty = True
                    if dirty and time.monotonic() - sent >= 0.5:
                        self.reading.update(_info(self.reading["state"]))
                        self.callback(copy.deepcopy(self.reading))
                        sent, dirty = time.monotonic(), False
            except (OSError, DirectOutError):
                self.stopped.wait(2.0)
            finally:
                link.close()
