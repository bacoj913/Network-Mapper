"""Riedel SmartPanel (RSP-1216, RSP-2318, RSP-1232 and others): each panel read directly over
its WebSocket (ws://PANEL/websocket, port 80). Messages both ways are JSON {"topic", "body"};
each request topic is answered by the same topic with "Response" added.

Read only: only the Fetch requests below are sent.

    /DeviceInfo/FetchDeviceInfo                 name, firmware, panel type, serial number,
                                                headset connectors
    /NetworkStatus/FetchNetworkStatus           per interface (Media1, Media2, Config1,
    /NetworkStatus/FetchNetworkLinkStatus         Expansion1): IP address, MAC, link
    /MediaPortAssignment/FetchMediaPortAssignment  the panel's ports for Media 1 and 2, speed
    /Intercom/FetchArtistName                   the Artist system it belongs to
    /Intercom/FetchArtistConnectionStatus       connected to Artist or not
    /StatusInfo/FetchHealthStatus               the panel's health
    /StatusInfo/FetchAlarmList                  its active alarms
    /Ptp/FetchPtpStatus, /Ptp/FetchPtpSettings  PTP state, leader, domain
    /Nmos/FetchStatus                           NMOS on or off

Only the Python standard library is used: a minimal WebSocket client (RFC 6455, text frames).
"""

import base64
import json
import os
import socket
import struct
import time

from . import netif

PORT = 80
PATH = "/websocket"
INTERFACES = ("Media1", "Media2", "Config1", "Expansion1")
INTERFACE_NAMES = {"Media1": "Media 1", "Media2": "Media 2", "Config1": "Config",
                   "Expansion1": "Expansion"}
HEALTHY = ("ok", "good", "healthy", "normal", "nominal", "noerror", "none")
CONNECTED = ("connected", "online", "ok")


class SmartPanelError(Exception):
    """The panel did not answer over its WebSocket."""


def requests():
    """[(topic, body)]: every request sent to a panel."""
    out = [("/DeviceInfo/FetchDeviceInfo", {}),
           ("/MediaPortAssignment/FetchMediaPortAssignment", {}),
           ("/Intercom/FetchArtistName", {}),
           ("/Intercom/FetchArtistConnectionStatus", {}),
           ("/StatusInfo/FetchHealthStatus", {}),
           ("/StatusInfo/FetchAlarmList", {}),
           ("/Ptp/FetchPtpStatus", {}),
           ("/Ptp/FetchPtpSettings", {}),
           ("/Nmos/FetchStatus", {})]
    for interface in INTERFACES:
        out.append(("/NetworkStatus/FetchNetworkStatus", {"interfaceId": interface}))
        out.append(("/NetworkStatus/FetchNetworkLinkStatus", {"interfaceId": interface}))
    return out


# --- a minimal WebSocket client ----------------------------------------------------------

def _frame(text):
    """A masked text frame (a client's frames are masked)."""
    data = text.encode()
    head = bytes([0x81])
    n = len(data)
    if n < 126:
        head += bytes([0x80 | n])
    elif n < 65536:
        head += bytes([0x80 | 126]) + struct.pack(">H", n)
    else:
        head += bytes([0x80 | 127]) + struct.pack(">Q", n)
    mask = os.urandom(4)
    return head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data))


class _Socket:
    """A WebSocket on a TCP connection: send text, receive text messages. `path`, `headers`
    (extra request headers) and `wrap(sock)` (TLS, for wss://) let other readers use it (a
    Powersoft amplifier's socket.io: unica.py)."""

    def __init__(self, host, port=PORT, timeout=3.0, path=PATH, headers=(), wrap=None):
        source = netif.source_address(host)
        try:
            self.sock = socket.create_connection((host, port), timeout, source_address=source)
        except TypeError:  # (a stand-in without source_address)
            self.sock = socket.create_connection((host, port), timeout)
        if wrap is not None:
            self.sock = wrap(self.sock)
        self.buffer = b""
        key = base64.b64encode(os.urandom(16)).decode()
        extra = "".join("%s: %s\r\n" % (k, v) for k, v in headers)
        self.sock.sendall(("GET %s HTTP/1.1\r\nHost: %s:%d\r\nUpgrade: websocket\r\n"
                           "Connection: Upgrade\r\nSec-WebSocket-Key: %s\r\n"
                           "Sec-WebSocket-Version: 13\r\n%s\r\n" % (path, host, port, key, extra))
                          .encode())
        head = self._until(b"\r\n\r\n")
        status = head.split(b"\r\n", 1)[0]
        if b" 101" not in status:
            self.sock.close()
            raise SmartPanelError("no WebSocket at %s (%s)" % (
                path.split("?")[0], status.decode(errors="replace").strip() or "no answer"))

    def _read(self, n):
        while len(self.buffer) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise SmartPanelError("the panel closed the connection")
            self.buffer += chunk
        data, self.buffer = self.buffer[:n], self.buffer[n:]
        return data

    def _until(self, marker):
        while marker not in self.buffer:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise SmartPanelError("the panel closed the connection")
            self.buffer += chunk
        end = self.buffer.index(marker) + len(marker)
        data, self.buffer = self.buffer[:end], self.buffer[end:]
        return data

    def send(self, text):
        self.sock.sendall(_frame(text))

    def receive(self):
        """The next text message (fragments joined; pings and binary frames skipped)."""
        parts = []
        while True:
            b1, b2 = self._read(2)
            opcode, final = b1 & 0x0F, b1 & 0x80
            n = b2 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._read(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._read(8))[0]
            mask = self._read(4) if b2 & 0x80 else None
            data = self._read(n)
            if mask:
                data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
            if opcode == 0x8:
                raise SmartPanelError("the panel closed the connection")
            if opcode in (0x1, 0x0):
                parts.append(data)
                if final:
                    return b"".join(parts).decode(errors="replace")

    def settimeout(self, seconds):
        self.sock.settimeout(seconds)

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


# --- reading a panel ---------------------------------------------------------------------

def exchange(host, port=PORT, timeout=3.0, connect=None):
    """Send every request and collect the answers until all have come, or `timeout` has
    passed: {response topic: [body, …]}. `connect(host, port, timeout)`: for tests."""
    ws = (connect or _Socket)(host, port, timeout)
    answers = {}
    try:
        wanted = requests()
        for topic, body in wanted:
            ws.send(json.dumps({"topic": topic, "body": body}))
        expected = len(wanted)
        got = 0
        deadline = time.monotonic() + timeout
        while got < expected and time.monotonic() < deadline:
            ws.settimeout(max(0.1, deadline - time.monotonic()))
            try:
                message = json.loads(ws.receive())
            except (socket.timeout, TimeoutError):
                break
            except ValueError:
                continue
            topic = message.get("topic") if isinstance(message, dict) else None
            if not topic or not topic.endswith("Response"):
                continue  # (a change notice, a ping answer)
            answers.setdefault(topic, []).append(message.get("body") or {})
            got += 1
    finally:
        ws.close()
    return answers


def _first(answers, topic):
    found = answers.get(topic + "Response") or [{}]
    return found[0] if isinstance(found[0], dict) else {}


def parse(answers):
    """The panel's state from its answers: {"system": "smartpanel", "name", "firmware",
    "panel_type", "serial", "headsets", "artist", "artist_connection", "health", "alarms",
    "interfaces": [{"name", "ip", "mac", "link", "port", "speed"}], "ptp": {…}, "nmos"}."""
    info = _first(answers, "/DeviceInfo/FetchDeviceInfo")
    details = info.get("deviceInfo") or {}
    assignment = _first(answers, "/MediaPortAssignment/FetchMediaPortAssignment").get(
        "mediaPortAssignment") or {}
    status = {b.get("interfaceId"): b for b in
              answers.get("/NetworkStatus/FetchNetworkStatusResponse") or [] if
              isinstance(b, dict)}
    links = {b.get("interfaceId"): b.get("linkStatus") for b in
             answers.get("/NetworkStatus/FetchNetworkLinkStatusResponse") or [] if
             isinstance(b, dict)}
    interfaces = []
    for interface in INTERFACES:
        s = status.get(interface) or {}
        if not s and interface not in links:
            continue
        key = interface[0].lower() + interface[1:]  # (media1ExternalPort, media1Speed)
        interfaces.append({"name": INTERFACE_NAMES[interface],
                           "ip": (s.get("ipv4Status") or {}).get("ipAddress"),
                           "mac": s.get("macAddress"), "link": links.get(interface),
                           "port": assignment.get(key + "ExternalPort"),
                           "speed": assignment.get(key + "Speed")})
    ptp = _first(answers, "/Ptp/FetchPtpStatus")
    ptp_settings = _first(answers, "/Ptp/FetchPtpSettings")
    nmos = _first(answers, "/Nmos/FetchStatus")
    headsets = [x for x in (details.get("headsetAConnectorType"),
                            details.get("headsetBConnectorType")) if x]
    alarms = _first(answers, "/StatusInfo/FetchAlarmList").get("alarmList")
    return {"system": "smartpanel", "name": info.get("deviceName"),
            "firmware": info.get("firmwareVersion"),
            "panel_type": details.get("panelType"), "serial": details.get("serialNumber"),
            "headsets": headsets,
            "artist": _first(answers, "/Intercom/FetchArtistName").get("artistName"),
            "artist_connection": _first(answers, "/Intercom/FetchArtistConnectionStatus").get(
                "connectionStatus"),
            "health": _first(answers, "/StatusInfo/FetchHealthStatus").get("healthStatus"),
            "alarms": [alarm_text(a) for a in alarms] if isinstance(alarms, list) else [],
            "interfaces": interfaces,
            "ptp": {"state": ptp.get("ptpStatus"), "leader": ptp.get("timeTransmitter"),
                    "domain": ptp_settings.get("domain"),
                    "hybrid": ptp_settings.get("hybridMode"),
                    "follower_only": ptp_settings.get("timeReceiverOnly")},
            "nmos": nmos.get("enabled", nmos.get("isEnabled")),
            "errors": [] if answers else ["the panel answered none of the requests"]}


def alarm_text(alarm):
    """An alarm as one line of text (its fields are not documented: the likely ones)."""
    if not isinstance(alarm, dict):
        return str(alarm)
    for key in ("description", "message", "text", "name", "alarmText", "id", "alarmId"):
        if alarm.get(key):
            severity = alarm.get("severity") or alarm.get("level")
            return "%s%s" % (alarm[key], " (%s)" % severity if severity else "")
    return json.dumps(alarm, sort_keys=True)


def healthy(state):
    """True if a health state reads as healthy, None if unknown."""
    if state in (None, ""):
        return None
    return str(state).replace(" ", "").replace("_", "").lower() in HEALTHY


def connected(state):
    """True if an Artist connection state reads as connected, None if unknown."""
    if state in (None, ""):
        return None
    text = str(state).replace(" ", "").replace("_", "").lower()
    return text in CONNECTED or (text.startswith("connected") and "dis" not in text)


def read(host, port=PORT, timeout=3.0, connect=None):
    """Read one SmartPanel. Raises SmartPanelError (or OSError) if it has no WebSocket."""
    return parse(exchange(host, port, timeout, connect))
