"""Network Tools → Record Astral Messages: what a Sound Devices Astral receiver really sends.

Sound Devices publishes no control protocol for Astral, so wireless.py's reader is a guess
(see its notes). This opens the receiver's web app, finds the WebSocket addresses in its page
and scripts, connects to each, sends the subscribe message the reader sends, and keeps every
message for a while. The saved file shows the real format, to replace the guesses.
"""

import json
import re
import select
import struct
import time
import urllib.parse
import urllib.request

PAGE_TIMEOUT = 4.0
MAX_SCRIPTS = 12
MAX_BYTES = 2_000_000  # per page or script
MAX_MESSAGES = 5000
WS_LITERAL = re.compile(r"""wss?://[^\s"'`<>]+""", re.I)
WS_PATH = re.compile(r"""new\s+WebSocket\s*\(\s*[^)]*?["'`]([^"'`]*)["'`]""", re.I)
SCRIPT_SRC = re.compile(r"""<script[^>]+src\s*=\s*["']([^"']+)["']""", re.I)


def _get(url, timeout=PAGE_TIMEOUT):
    """The text at an http URL ('' when it does not answer)."""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as answer:
            return answer.read(MAX_BYTES).decode("utf-8", "replace")
    except (OSError, ValueError):
        return ""


def websocket_urls(ip, port=80, get=_get):
    """[(host, port, path)] of the WebSockets named in the web app at ip:port and its
    scripts, then the guesses (the page's own address at '/', '/ws', '/websocket', port
    8080)."""
    base = "http://%s%s/" % (ip, "" if port == 80 else ":%d" % port)
    page = get(base)
    texts = [page]
    for src in SCRIPT_SRC.findall(page)[:MAX_SCRIPTS]:
        url = urllib.parse.urljoin(base, src)
        if urllib.parse.urlsplit(url).hostname == ip:  # (only the receiver's own scripts)
            texts.append(get(url))
    found = []
    for text in texts:
        for url in WS_LITERAL.findall(text):
            parts = urllib.parse.urlsplit(url.rstrip("\\,;)"))
            host = parts.hostname
            if host in (None, "localhost", "127.0.0.1") or "$" in (host or ""):
                host = ip
            if host != ip:
                continue
            try:
                p = parts.port or (443 if parts.scheme == "wss" else 80)
            except ValueError:
                continue
            if parts.scheme == "ws":
                found.append((ip, p, parts.path or "/"))
        for path in WS_PATH.findall(text):
            if path.startswith("/"):
                found.append((ip, port, path))
    if re.search(r"socket\.io", " ".join(texts), re.I):
        found.append((ip, port, "/socket.io/?EIO=4&transport=websocket"))
    found += [(ip, port, "/"), (ip, port, "/ws"), (ip, port, "/websocket"), (ip, 8080, "/")]
    return list(dict.fromkeys(found))


def record(ip, seconds=30.0, port=80, get=_get, connect=None, progress=None):
    """Every message the Astral at `ip` sends within `seconds`, from each WebSocket that
    accepts a connection: {"ip", "started", "page", "sockets": [{"port", "path", "error"
    or "messages": [{"t", "text"}]}]}. `get`, `connect(host, port, path, timeout)`: for
    tests; `progress(text)`: each step."""
    from . import smartpanel, wireless
    connect = connect or (lambda host, p, path, t: smartpanel._Socket(host, p, t, path=path))
    say = progress or (lambda text: None)
    out = {"ip": ip, "started": time.strftime("%Y-%m-%dT%H:%M:%S"), "sockets": []}
    urls = websocket_urls(ip, port, get)
    say("%d WebSocket addresses to try" % len(urls))
    open_ones = []
    for host, p, path in urls:
        entry = {"port": p, "path": path}
        out["sockets"].append(entry)
        try:
            ws = connect(host, p, path, PAGE_TIMEOUT)
        except (OSError, smartpanel.SmartPanelError) as err:
            entry["error"] = str(err)
            continue
        say("Connected: port %d %s" % (p, path))
        entry["messages"] = []
        try:
            ws.send(json.dumps(wireless.ASTRAL_SUBSCRIBE))
        except (OSError, smartpanel.SmartPanelError):
            pass
        open_ones.append((ws, entry))
    started = time.monotonic()
    deadline = started + seconds
    while open_ones and time.monotonic() < deadline:
        waiting = [ws for ws, _ in open_ones if not getattr(ws, "buffer", b"")]
        ready = set(_ready(waiting, 0.2)) | {ws for ws, _ in open_ones if ws not in waiting}
        for ws, entry in list(open_ones):
            if ws not in ready:
                continue
            ws.settimeout(PAGE_TIMEOUT)
            try:
                text = _next(ws)
            except (OSError, smartpanel.SmartPanelError) as err:
                entry["closed"] = str(err) or "timed out"
                open_ones.remove((ws, entry))
                ws.close()
                continue
            if text is None:
                continue
            if len(entry["messages"]) < MAX_MESSAGES:
                entry["messages"].append({"t": round(time.monotonic() - started, 3),
                                          "text": text})
    for ws, _ in open_ones:
        ws.close()
    return out


def _ready(sockets, timeout):
    """The sockets with data waiting (within `timeout`)."""
    if not sockets:
        return []
    by_sock = {}
    for ws in sockets:
        try:
            by_sock[ws.sock.fileno()] = ws
        except (AttributeError, OSError, ValueError):
            return sockets  # (a stand-in: asked directly)
    try:
        readable = select.select(list(by_sock), [], [], timeout)[0]
    except (OSError, ValueError):
        return []
    return [by_sock[f] for f in readable]


def _next(ws):
    """The next message on a WebSocket: its text, binary as "binary:" and hex, None for a
    control frame. Raises SmartPanelError when it closes."""
    if not hasattr(ws, "_read"):  # (a stand-in)
        return ws.receive()
    from . import smartpanel
    parts, binary = [], False
    while True:
        b1, b2 = ws._read(2)
        opcode, final = b1 & 0x0F, b1 & 0x80
        n = b2 & 0x7F
        if n == 126:
            n = struct.unpack(">H", ws._read(2))[0]
        elif n == 127:
            n = struct.unpack(">Q", ws._read(8))[0]
        mask = ws._read(4) if b2 & 0x80 else None
        data = ws._read(n)
        if mask:
            data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        if opcode == 0x8:
            raise smartpanel.SmartPanelError("closed by the receiver")
        if opcode == 0x9 and len(data) < 126:  # (ping: answered, as a browser does)
            ws.sock.sendall(bytes([0x8A, 0x80 | len(data)]) + b"\0\0\0\0" + data)
            if not parts:
                return None
            continue
        if opcode in (0x1, 0x2):
            binary = opcode == 0x2
        if opcode in (0x0, 0x1, 0x2):
            parts.append(data)
            if final:
                data = b"".join(parts)
                return "binary:" + data.hex() if binary else data.decode(errors="replace")
        elif not parts:
            return None


def summary(result):
    """One line per WebSocket tried: what it did."""
    lines = []
    for s in result.get("sockets") or []:
        where = "port %d %s" % (s["port"], s["path"])
        if "messages" in s:
            lines.append("%s: %d messages" % (where, len(s["messages"])))
        else:
            lines.append("%s: %s" % (where, s.get("error") or "no connection"))
    return lines
