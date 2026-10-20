"""Network Tools (in their own menu and in a device's context menu): traceroute, name and
address lookup, and the path between two devices through the switches.
"""

import re
import socket
import subprocess
import sys


def _run(command, timeout):
    """Run a command and return its output: None if the command does not exist, or the output so
    far if it timed out."""
    # On Windows, 0x08000000 (CREATE_NO_WINDOW) prevents a console window from appearing.
    try:
        return subprocess.run(command, capture_output=True, text=True, timeout=timeout,
                              **({"creationflags": 0x08000000} if sys.platform.startswith("win")
                                 else {})).stdout
    except FileNotFoundError:
        return None
    except subprocess.TimeoutExpired as err:
        out = err.stdout or b""
        return out.decode(errors="replace") if isinstance(out, bytes) else out


def parse_traceroute(out):
    """[(hop, address or None, ms or None)] from traceroute / tracert / tracepath output."""
    hops = []
    for line in (out or "").splitlines():
        m = re.match(r"\s*(\d+)[:?]?\s+(.*)", line)
        if not m:
            continue
        rest = m.group(2)
        ip = re.search(r"\b(\d+\.\d+\.\d+\.\d+)\b", rest)
        ms = re.search(r"([\d.]+)\s*ms", rest.replace("<1 ms", "0.5 ms"))
        hop = int(m.group(1))
        if hops and hops[-1][0] == hop:  # tracepath repeats a hop on a second line
            continue
        hops.append((hop, ip.group(1) if ip else None, float(ms.group(1)) if ms else None))
    return hops


def traceroute(ip, max_hops=20, timeout=40):
    """The routers on the path to `ip`: [(hop, address or None, ms or None)], or a string
    stating why they could not be found."""
    if sys.platform.startswith("win"):
        commands = [["tracert", "-d", "-h", str(max_hops), "-w", "1000", ip]]
    else:
        commands = [["traceroute", "-n", "-q", "1", "-w", "1", "-m", str(max_hops), ip],
                    ["tracepath", "-n", "-m", str(max_hops), ip]]
    for command in commands:
        out = _run(command, timeout)
        if out is not None:
            hops = parse_traceroute(out)
            return hops or "no reply from any router along the path"
    return "this computer has no traceroute command"


def lookup(text):
    """The name for an address, or the addresses for a name: (result text, ok)."""
    text = text.strip()
    try:
        if re.fullmatch(r"\d+\.\d+\.\d+\.\d+", text):
            name = socket.gethostbyaddr(text)[0]
            return "%s is %s" % (text, name), True
        addresses = sorted({info[4][0]
                            for info in socket.getaddrinfo(text, None, socket.AF_INET)})
        return "%s is %s" % (text, ", ".join(addresses)), True
    except (OSError, UnicodeError) as err:
        return "%s: not found (%s)" % (text, getattr(err, "strerror", None) or err), False


def path(model, from_id, to_id, network="primary"):
    """The path from one device to another through the switches: a list of hops, each
    {"kind": "device" | "switch", "id", "name", "in", "out"} ("in" / "out": the ingress and
    egress ports), or None if the map does not connect them (a device whose switch port is
    unknown, or switches that are not linked)."""
    devices = {d["id"]: d for d in model["devices"]}
    switches = {s["id"]: s for s in model["switches"]}

    def attachment(device_id):
        """Where a device plugs into a switch on this network (on the map), or None."""
        d = devices.get(device_id)
        for a in (d or {}).get("attachments") or []:
            if a.get("network", "primary") == network and a["switch"] in switches:
                return a
        return None

    a, b = attachment(from_id), attachment(to_id)
    if not a or not b:
        return None
    adj = {s: [] for s in switches}
    for link in model.get("links", []):
        x, y = link["a"], link["b"]
        if x["switch"] in adj and y["switch"] in adj and x["switch"] != y["switch"]:
            adj[x["switch"]].append((y["switch"], x, y))
            adj[y["switch"]].append((x["switch"], y, x))
    # A breadth-first search finds the path through the fewest switches. `came` records, for
    # each switch reached, the switch it was reached from and the two ends of the link between
    # them.
    came = {a["switch"]: None}
    queue = [a["switch"]]
    while queue:
        here = queue.pop(0)
        if here == b["switch"]:
            break
        for other, mine, theirs in adj[here]:
            if other not in came:
                came[other] = (here, mine, theirs)
                queue.append(other)
    if b["switch"] not in came:
        return None
    chain = []  # switches from b back to a, with the ports between them
    here = b["switch"]
    while came[here] is not None:
        prev, mine, theirs = came[here]
        chain.append((here, theirs, mine))
        here = prev
    chain.append((here, None, None))
    chain.reverse()
    hops = [{"kind": "device", "id": from_id, "name": devices[from_id]["name"], "in": None,
             "out": None}]
    for i, (sw, in_end, _) in enumerate(chain):
        out_end = chain[i + 1][2] if i + 1 < len(chain) else None
        hops.append({"kind": "switch", "id": sw, "name": switches[sw]["name"],
                     "in": a.get("port") if i == 0 else (in_end or {}).get("port"),
                     "out": b.get("port") if i == len(chain) - 1 else
                     (out_end or {}).get("port")})
    hops.append({"kind": "device", "id": to_id, "name": devices[to_id]["name"], "in": None,
                 "out": None})
    return hops


def path_text(hops):
    """"FOH-CONSOLE → SW-FOH (Port 1 → Port 9) → SW-STAGE (Port 9 → Port 5) → AMP-SUB"."""
    parts = []
    for hop in hops:
        if hop["kind"] == "switch":
            ports = " → ".join(p for p in (hop["in"], hop["out"]) if p)
            parts.append("%s (%s)" % (hop["name"], ports) if ports else hop["name"])
        else:
            parts.append(hop["name"])
    return " → ".join(parts)
