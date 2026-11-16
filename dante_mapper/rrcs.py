"""Riedel RRCS (Riedel Router Control System): the documented XML-RPC interface of an Artist
intercom, served by the RRCS software or gateway (TCP 8193 by default). It describes the whole
Artist network, Bolero beltpacks in integrated mode included.

Read only. Every call takes a transaction key first ("C" and ten digits) and answers a list
whose first item repeats it:

    GetAlive             is the gateway working
    GetVersion           the RRCS version
    IsConnectedToArtist  whether the gateway reaches the Artist nodes
    GetState             the gateway's state (working, standby)
    GetAllPorts          every port: panels, beltpacks, 2-wire, 4-wire, codecs (label, net, node,
                         port, type, input / output, key count)
    GetAllConferences    every conference (partyline) and its members"""

import socket
import xmlrpc.client

from . import netif

PORT = 8193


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
            p.get("Name"), "address": address, "type": p.get("PortType") or p.get("Type") or
            p.get("PortExType"), "input": bool(p.get("Input")), "output": bool(p.get("Output")),
            "keys": p.get("KeyCount"), "online": online}


def parse_conference(c):
    """A conference record: {"label", "name", "members"}."""
    members = c.get("Members") or c.get("Ports") or []
    names = [m.get("LongName") or m.get("Label") or str(m) if isinstance(m, dict) else str(m)
             for m in members] if isinstance(members, list) else []
    return {"label": c.get("Label") or c.get("ShortName"), "name": c.get("LongName") or
            c.get("Name"), "members": names}


def read(host, port=PORT, timeout=3.0, server=None):
    """Read an Artist network through its RRCS gateway: {"system": "rrcs", "version",
    "connected", "state", "ports", "conferences", "errors"}. Raises RrcsError if the gateway
    does not answer."""
    client = Client(host, port, timeout, server)
    client.call("GetAlive")  # (raises if nothing answers)
    out = {"system": "rrcs", "version": None, "connected": None, "state": None, "ports": [],
           "conferences": [], "errors": []}
    for key, method, kinds in (("version", "GetVersion", (str,)),
                               ("connected", "IsConnectedToArtist", (bool,)),
                               ("state", "GetState", (str,))):  # (its error code is an int)
        try:
            out[key] = _value(client.call(method), kinds)
        except RrcsError as err:
            out["errors"].append(str(err))
    try:
        out["ports"] = [parse_port(p) for p in _list_of_dicts(client.call("GetAllPorts"))]
    except RrcsError as err:
        out["errors"].append(str(err))
    try:
        out["conferences"] = [parse_conference(c) for c in
                              _list_of_dicts(client.call("GetAllConferences"))]
    except RrcsError as err:
        out["errors"].append(str(err))
    return out
