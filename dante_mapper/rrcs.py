"""Riedel RRCS (Riedel Router Control System): the documented XML-RPC interface of an Artist
intercom, served by the RRCS software or gateway (TCP 8193 by default). It describes the whole
Artist network, Bolero beltpacks in integrated mode included.

Every call takes a transaction key first ("C" and ten digits) and answers a list whose first
item repeats it:

    GetAlive             is the gateway working
    GetVersion           the RRCS version
    IsConnectedToArtist  whether the gateway reaches the Artist nodes
    GetState             the gateway's state (working, standby)
    GetAllPorts          every port: panels, beltpacks, 2-wire, 4-wire, codecs (label, net, node,
                         port, type, input / output, key count)
    GetAllConferences    every conference (partyline) and its members
    GetNetName           the Artist net's name
    GetAllDevices        the frames and devices configured (Artist frames, panels, gateways)
    GetAllIFBs           every IFB
    GetAllGroups         every group and its members
    GetTrunklineSetup    the trunk lines between Artist nets
    GetAllKeyConfigurations  a panel's keys (asked for each port with keys, up to KEY_PORTS)
    GetAllActiveXps      the active crosspoints: {"ErrorCode", "XP Count", "XP#1": [source
                         net, node, port, destination net, node, port], ...}

Changes, sent only when the user applies them (Config → Review Changes… → Send…, intercomedit.py):

    SetXp                a crosspoint on: source net, node, port, destination net, node, port
    KillXp               a crosspoint off (only those RRCS set), the same arguments

The records' field names are not documented in full: the likely ones are read, and
`python -m dante_mapper.rrcs ADDRESS` prints what a gateway answers (field names and counts
only, never values) to confirm them."""

import socket
import xmlrpc.client

from . import netif

PORT = 8193
KEY_PORTS = 64  # the most ports whose keys are read in one scan


class RrcsError(Exception):
    """The gateway did not answer, or answered with an error."""


class _Transport(xmlrpc.client.Transport):
    """HTTP for XML-RPC with a time limit (the standard transport waits forever)."""

    def __init__(self, timeout):
        super().__init__()
        self.timeout = timeout

    def make_connection(self, host):
        connection = super().make_connection(host)
        connection.timeout = self.timeout
        # (From this computer's card on the gateway's network, whatever the routing table
        # says.)
        connection.source_address = netif.source_address(str(host).partition(":")[0])
        return connection


class Client:
    """An RRCS gateway. `server`: for tests (an object with the RRCS methods)."""

    def __init__(self, host, port=PORT, timeout=3.0, server=None):
        self.host = host
        self.port = port
        self.key = 0
        self.server = server or xmlrpc.client.ServerProxy(
            "http://%s:%d" % (host, port), transport=_Transport(timeout), allow_none=True)

    def call(self, method, *params):
        """Call an RRCS method: its answer without the transaction key."""
        self.key = self.key % 9999999999 + 1
        try:
            answer = getattr(self.server, method)("C%010d" % self.key, *params)
        except (OSError, socket.timeout, xmlrpc.client.Error) as err:
            raise RrcsError("%s: %s" % (method, err)) from err
        if isinstance(answer, (list, tuple)):
            return list(answer[1:]) if answer and isinstance(answer[0], str) and \
                answer[0].startswith("C") else list(answer)
        return [answer]


def _value(answer, kinds):
    """The first item of an RRCS answer of one of these types (the error code comes as an int
    before or after it, depending on the method)."""
    for item in answer:
        if isinstance(item, bool):
            if bool in kinds:
                return item
        elif isinstance(item, kinds):
            return item
    return None


def _list_of_dicts(answer):
    """The list of records in an RRCS answer."""
    for item in answer:
        if isinstance(item, list):
            return [x for x in item if isinstance(x, dict)]
    return [x for x in answer if isinstance(x, dict)]


def parse_port(p):
    """A port record: {"label", "name", "address" ("net.node.port"), "type", "input",
    "output", "keys", "online"}."""
    address = ".".join(str(p[k]) for k in ("Net", "Node", "Port") if p.get(k) is not None)
    online = next((p[k] for k in ("Online", "IsOnline", "Available", "Connected")
                   if k in p), None)
    return {"label": p.get("Label") or p.get("Alias"), "name": p.get("LongName") or
            p.get("Name"), "address": address, "net": p.get("Net"), "node": p.get("Node"),
            "port": p.get("Port"), "type": p.get("PortType") or p.get("Type") or
            p.get("PortExType"), "input": bool(p.get("Input")), "output": bool(p.get("Output")),
            "keys": p.get("KeyCount"), "online": online}


def parse_conference(c):
    """A conference record: {"label", "name", "members"}."""
    members = c.get("Members") or c.get("Ports") or []
    names = [m.get("LongName") or m.get("Label") or str(m) if isinstance(m, dict) else str(m)
             for m in members] if isinstance(members, list) else []
    return {"label": c.get("Label") or c.get("ShortName"), "name": c.get("LongName") or
            c.get("Name"), "members": names}


def _name(record):
    return record.get("LongName") or record.get("Name") or record.get("Label") or \
        record.get("Alias") or ""


def _members(record):
    members = record.get("Members") or record.get("Ports") or record.get("Sources") or []
    return [_name(m) or str(m) if isinstance(m, dict) else str(m)
            for m in members] if isinstance(members, list) else []


def parse_device(d):
    """A device (frame) record: {"name", "label", "type", "address", "online", "firmware"}."""
    address = ".".join(str(d[k]) for k in ("Net", "Node") if d.get(k) is not None)
    online = next((d[k] for k in ("Online", "IsOnline", "Available", "Connected", "State")
                   if k in d), None)
    return {"name": _name(d), "label": d.get("Label") or d.get("ShortName"),
            "type": d.get("DeviceType") or d.get("Type") or d.get("FrameType"),
            "address": address or d.get("IPAddress") or d.get("IP") or "",
            "online": online, "firmware": d.get("Firmware") or d.get("FirmwareVersion") or
            d.get("Version")}


def parse_group(g):
    """An IFB or group record: {"name", "label", "members"}."""
    return {"name": _name(g), "label": g.get("Label") or g.get("ShortName"),
            "members": _members(g)}


def parse_trunkline(t):
    """A trunk line record: {"name", "from", "to", "state"}."""
    return {"name": _name(t), "from": t.get("SourceNet") or t.get("FromNet") or
            t.get("Net1") or "", "to": t.get("DestinationNet") or t.get("ToNet") or
            t.get("Net2") or "", "state": t.get("State") or t.get("Status") or ""}


def parse_key(k):
    """A key configuration: {"key", "label", "function", "target"}."""
    key = k.get("KeyNumber") or k.get("Key") or k.get("KeyIndex")
    page = k.get("Page") or k.get("KeyPage")
    target = k.get("Target") or k.get("Destination") or k.get("TargetLabel") or ""
    if isinstance(target, dict):
        target = _name(target)
    return {"key": "%s/%s" % (page, key) if page not in (None, "", 0) else key,
            "label": k.get("Label") or k.get("KeyLabel") or "",
            "function": k.get("Function") or k.get("KeyFunction") or k.get("Type") or "",
            "target": str(target)}


def parse_crosspoints(answer):
    """The active crosspoints in a GetAllActiveXps answer: [{"src": "net.node.port", "dst":
    "net.node.port"}]."""
    found = next((x for x in answer if isinstance(x, dict)), None)
    rows = []
    if found is not None:
        rows = [found[k] for k in sorted((k for k in found if str(k).startswith("XP#")),
                                         key=lambda k: int(str(k)[3:] or 0))]
    else:
        rows = next((x for x in answer if isinstance(x, list)), [])
    out = []
    for xp in rows:
        if isinstance(xp, (list, tuple)) and len(xp) >= 6:
            out.append({"src": "%s.%s.%s" % tuple(xp[:3]), "dst": "%s.%s.%s" % tuple(xp[3:6])})
    return out


def set_xp(host, src, dst, on=True, port=PORT, timeout=3.0, server=None):
    """Turn a crosspoint on (SetXp) or off (KillXp): `src` and `dst` "net.node.port". Raises
    RrcsError if the gateway refuses it."""
    client = Client(host, port, timeout, server)
    args = [int(x) for x in str(src).split(".")] + [int(x) for x in str(dst).split(".")]
    if len(args) != 6:
        raise RrcsError("not a port address: %s → %s" % (src, dst))
    method = "SetXp" if on else "KillXp"
    answer = client.call(method, *args)
    code = next((x for x in answer if isinstance(x, int) and not isinstance(x, bool)), 0)
    if code:
        raise RrcsError("%s: error %d" % (method, code))


def read(host, port=PORT, timeout=3.0, server=None):
    """Read an Artist network through its RRCS gateway: {"system": "rrcs", "version",
    "connected", "state", "ports", "conferences", "errors"}. Raises RrcsError if the gateway
    does not answer."""
    client = Client(host, port, timeout, server)
    client.call("GetAlive")  # (raises if nothing answers)
    out = {"system": "rrcs", "version": None, "connected": None, "state": None, "ports": [],
           "conferences": [], "net_name": None, "devices": [], "ifbs": [], "groups": [],
           "trunklines": [], "crosspoints": [], "port": port, "errors": []}
    for key, method, kinds in (("version", "GetVersion", (str,)),
                               ("connected", "IsConnectedToArtist", (bool,)),
                               ("state", "GetState", (str,))):  # (its error code is an int)
        try:
            out[key] = _value(client.call(method), kinds)
        except RrcsError as err:
            out["errors"].append(str(err))
    raw_ports = []
    try:
        raw_ports = _list_of_dicts(client.call("GetAllPorts"))
        out["ports"] = [parse_port(p) for p in raw_ports]
    except RrcsError as err:
        out["errors"].append(str(err))
    try:
        out["conferences"] = [parse_conference(c) for c in
                              _list_of_dicts(client.call("GetAllConferences"))]
    except RrcsError as err:
        out["errors"].append(str(err))
    try:
        out["net_name"] = _value(client.call("GetNetName"), (str,))
    except RrcsError as err:
        out["errors"].append(str(err))
    for key, method, parse in (("devices", "GetAllDevices", parse_device),
                               ("ifbs", "GetAllIFBs", parse_group),
                               ("groups", "GetAllGroups", parse_group),
                               ("trunklines", "GetTrunklineSetup", parse_trunkline)):
        try:
            out[key] = [parse(x) for x in _list_of_dicts(client.call(method))]
        except RrcsError as err:
            out[key] = []
            out["errors"].append(str(err))
    try:
        out["crosspoints"] = parse_crosspoints(client.call("GetAllActiveXps"))
    except RrcsError as err:
        out["errors"].append(str(err))
    # Each panel's keys (ports with keys), as many as KEY_PORTS: one call each.
    keyed = [p for p in raw_ports if p.get("KeyCount")][:KEY_PORTS]
    for p in keyed:
        try:
            keys = _list_of_dicts(client.call("GetAllKeyConfigurations", p.get("Net"),
                                              p.get("Node"), p.get("Port")))
        except RrcsError as err:
            out["errors"].append(str(err))
            break  # (not answered: the others would not be either)
        label = p.get("LongName") or p.get("Label") or ""
        for k in out["ports"]:
            if k["name"] == label or k["label"] == p.get("Label"):
                k["key_list"] = [parse_key(x) for x in keys]
                break
    return out


def structure(host, port=PORT, timeout=5.0, server=None, say=print):
    """What a gateway answers, to confirm the field names (python -m dante_mapper.rrcs
    ADDRESS): each method's record count and field names. Never prints a value."""
    client = Client(host, port, timeout, server)
    calls = [("GetVersion", ()), ("GetNetName", ()), ("GetAllPorts", ()),
             ("GetAllConferences", ()), ("GetAllDevices", ()), ("GetAllIFBs", ()),
             ("GetAllGroups", ()), ("GetTrunklineSetup", ())]
    keyed = None
    for method, params in calls:
        try:
            answer = client.call(method, *params)
        except RrcsError as err:
            say("%s: not answered (%s)" % (method, str(err).split(": ", 1)[-1][:80]))
            continue
        records = _list_of_dicts(answer)
        fields = sorted({k for r in records for k in r})
        say("%s: %d record%s; fields: %s" % (method, len(records), "" if len(records) == 1
                                             else "s", ", ".join(fields) or "(none)"))
        if method == "GetAllPorts":
            keyed = next((r for r in records if r.get("KeyCount")), None)
    if keyed:
        try:
            records = _list_of_dicts(client.call("GetAllKeyConfigurations", keyed.get("Net"),
                                                 keyed.get("Node"), keyed.get("Port")))
            say("GetAllKeyConfigurations (one panel): %d record%s; fields: %s" % (
                len(records), "" if len(records) == 1 else "s",
                ", ".join(sorted({k for r in records for k in r})) or "(none)"))
        except RrcsError as err:
            say("GetAllKeyConfigurations: not answered (%s)" % str(err).split(": ", 1)[-1][:80])


if __name__ == "__main__":
    import sys
    if len(sys.argv) < 2:
        print("Usage: python -m dante_mapper.rrcs ADDRESS[:PORT]")
        sys.exit(2)
    host, _, given = sys.argv[1].partition(":")
    structure(host, int(given) if given else PORT)
