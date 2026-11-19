"""Green-GO intercom devices (MCX, BPX, Q4WR, SI, ...): their state over OSC (UDP), through the
OSC remote script Green-GO publishes (osc-remote.gg5t), loaded on the device.

The script listens on its control port (8000 unless changed) and sends its state to one
address, set in the script (remoteIP), on the same port: this computer's address must be the
one set there. Asked "/ggo/cmd/update", it sends

    /ggo/state/channel/talk | call | cue | listen | level | input | input/call  <value> <channel>
    /ggo/state/level/main | pgm | direct  <value>
    /ggo/state/audio/gain | source  <value>
    /ggo/state/mode/isolate  <value>
    /ggo/state/updated  1        (the end of the state)

and "/ggo/state/heartbeat 1" now and then. The script handles channels 1 to 6. Wireless
beltpacks (WBPX) and antennas (WAA) do not run scripts: they cannot be read this way.
Levels are in dB (-40 to +12), as the script takes them.

Changes, sent only when the user applies them (Config → Review Changes… → Send…,
intercomedit.py), each an int32 value then, for a channel, its number:

    /ggo/cmd/channel/listen  1 | 0  <channel>
    /ggo/cmd/channel/level   <dB>   <channel>
    /ggo/cmd/level/main | pgm  <dB>"""

import socket
import struct
import time

from . import netif

PORT = 8000


class GreenGoError(Exception):
    """No answer: the script is not loaded, or it sends to another address or port."""


def _pad(data):
    """OSC: every part padded with zeros to a multiple of 4 bytes."""
    return data + b"\0" * (4 - len(data) % 4)


def message(address, *args):
    """An OSC message with int32, float32 or string arguments."""
    tags = "," + "".join("i" if isinstance(a, int) else "f" if isinstance(a, float) else "s"
                         for a in args)
    out = _pad(address.encode()) + _pad(tags.encode())
    for a in args:
        out += struct.pack(">i", a) if isinstance(a, int) else \
            struct.pack(">f", a) if isinstance(a, float) else _pad(str(a).encode())
    return out


def _string(data, pos):
    end = data.index(b"\0", pos)
    return data[pos:end].decode("utf-8", "replace"), (end // 4 + 1) * 4


def parse(packet):
    """An OSC message: (address, [arguments]); a bundle: its first message. None if it is not
    OSC."""
    try:
        if packet.startswith(b"#bundle\0"):
            size = struct.unpack_from(">i", packet, 16)[0]
            return parse(packet[20:20 + size])
        address, pos = _string(packet, 0)
        if not address.startswith("/"):
            return None
        tags, pos = _string(packet, pos)
        args = []
        for tag in tags.lstrip(","):
            if tag == "i":
                args.append(struct.unpack_from(">i", packet, pos)[0])
                pos += 4
            elif tag == "f":
                args.append(round(struct.unpack_from(">f", packet, pos)[0], 3))
                pos += 4
            elif tag == "s":
                text, pos = _string(packet, pos)
                args.append(text)
            elif tag in "TF":
                args.append(tag == "T")
        return address, args
    except (ValueError, struct.error):
        return None


CHANNEL_KEYS = ("talk", "call", "cue", "listen", "level", "input", "input/call")


def take(state, address, args):
    """Add one /ggo/state message to `state` ({"channels": {n: {...}}, ...}). True at the end
    of the state (/ggo/state/updated)."""
    if address == "/ggo/state/updated":
        return True
    if not address.startswith("/ggo/state/") or not args:
        return False
    path = address[len("/ggo/state/"):]
    if path.startswith("channel/") and len(args) >= 2:
        key = path[len("channel/"):].replace("/", "_")
        state.setdefault("channels", {}).setdefault(int(args[1]), {})[key] = args[0]
    elif path != "heartbeat":
        state[path.replace("/", "_")] = args[0]
    return False


LEVELS = range(12, -41, -1)  # dB, as the script and Green-GO's Companion module take them


def send(ip, address, *args, port=PORT, sock=None):
    """Send one command to the script (OSC over UDP: nothing answers)."""
    own = sock is None
    if own:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.sendto(message(address, *[int(a) for a in args]), (ip, port))
    except OSError as err:
        raise GreenGoError("%s: %s" % (address, err)) from err
    finally:
        if own:
            sock.close()


def read(ip, port=PORT, timeout=2.0, sock=None):
    """Ask a Green-GO device for its state: {"system": "greengo", "channels": {n: {"talk",
    "call", "cue", "listen", "level", "input", "input_call"}}, "level_main", "level_pgm",
    "level_direct", "audio_gain", "audio_source", "mode_isolate"}. The answer arrives on this
    computer's `port`. Raises GreenGoError if nothing answers. `sock`: for tests."""
    own = sock is None
    if own:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            # (On this computer's card on the device's network, whatever the routing table
            # says: the script's remoteIP is this computer's address there.)
            sock.bind((netif.source_for(ip) or "", port))
        except OSError as err:
            sock.close()
            raise GreenGoError("port %d is in use on this computer (%s)" % (port, err)) from err
    state = {"system": "greengo", "port": port}
    heard = False
    try:
        sock.settimeout(0.3)
        sock.sendto(message("/ggo/cmd/update", 1), (ip, port))
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                packet, (source, _) = sock.recvfrom(4096)
            except socket.timeout:
                continue
            except ConnectionResetError:  # (Windows: nothing listens on that port)
                continue
            if source != ip:
                continue
            found = parse(packet)
            if found is None:
                continue
            heard = True
            if take(state, *found):
                break
    finally:
        if own:
            sock.close()
    if not heard:
        raise GreenGoError("no answer on port %d: load the OSC remote script on the device, "
                           "with this computer's address as its remoteIP" % port)
    return state
