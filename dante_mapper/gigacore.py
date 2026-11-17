"""Luminex GigaCore switches (second generation: 10i, 10t, 16i, 16t, 18t, 20t, 30i, O26-I,
S30-I), read over their REST API: http(s)://SWITCH/api/... (JSON), with HTTP basic auth as
"admin" when the switch has a password. Learned from Bitfocus Companion's GigaCore module.

Read only: GET requests only.

    /api/device         name, description, serial number, MAC address, model
    /api/ports/port     per port: number, legend, enabled, protected, link state, member of
                        (a group or a trunk)
    /api/groups/group   the groups (Luminex's VLANs): id, name, color
    /api/trunks/trunk   the trunks (links carrying several groups): id, name, color
    /api/poe/capable    whether the switch has PoE
    /api/poe/ports      per port: PoE enabled, sourcing power
    /api/config/name    the active profile

The result is a switch record like the ones read over SNMP or the command line (see
switchcli.read_switch), so the map, Config and the checks use it the same way.

First-generation GigaCores (10, 12, 14R, 16Xt, 16RFO, 26i) have another API and are not read
yet. `python -m dante_mapper.gigacore ADDRESS` prints which API paths a switch answers and their
field names (never values), to find its MAC address table and LLDP neighbors."""

import base64
import json
import ssl
import urllib.error
import urllib.request

from . import netif

PATHS = ("device", "ports/port", "groups/group", "trunks/trunk", "poe/capable", "poe/ports",
         "config/name")
# Paths that may hold the MAC address table and LLDP neighbors (to be confirmed on a switch).
PROBE = ("lldp", "lldp/neighbors", "lldp/remote", "mac", "mac/table", "mactable", "fdb",
         "macs", "ports/statistics", "ports/stats", "statistics", "igmp", "multicast",
         "ptp", "network", "interfaces", "vlans", "system")


class GigaCoreError(Exception):
    """The switch did not answer its API, or refused every login."""


def _tls():
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE  # (the switch's own certificate)
    return context


def _source_opener(ip, bind=True):
    """An opener for the switch: no proxy (the switch is on the local network, as the device
    web probe reaches it), its requests leaving from this computer's card on the switch's
    network (`bind`), else as the routing table says."""
    import http.client
    source = netif.source_address(ip) if bind else None

    class Http(urllib.request.HTTPHandler):
        def http_open(self, req):
            return self.do_open(lambda host, **kw: http.client.HTTPConnection(
                host, source_address=source, **kw), req)

    class Https(urllib.request.HTTPSHandler):
        def https_open(self, req):
            return self.do_open(lambda host, **kw: http.client.HTTPSConnection(
                host, source_address=source, context=_tls(), **kw), req)
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), Http, Https)


class Client:
    """One switch's API, with one login. `get(url, headers, timeout)`: for tests, returns
    (status, body bytes)."""

    def __init__(self, ip, user="admin", password="", timeout=4.0, get=None):
        self.ip = ip
        self.timeout = timeout
        self.scheme = None
        self.headers = {"Accept": "application/json"}
        if password:  # (no password: the switch has none, no header)
            token = base64.b64encode(("%s:%s" % (user or "admin", password)).encode()).decode()
            self.headers["Authorization"] = "Basic " + token
        self._get = get or self._urlopen
        self.opener = None

    def _urlopen(self, url, headers, timeout):
        if self.opener is None:
            self.opener = _source_opener(self.ip)
        request = urllib.request.Request(url, headers=headers)
        try:
            with self.opener.open(request, timeout=timeout) as answer:
                return answer.status, answer.read()
        except urllib.error.HTTPError as err:
            return err.code, b""
        except OSError as err:
            refused = isinstance(getattr(err, "reason", err), ConnectionRefusedError)
            if not refused or getattr(self.opener, "bound", True) is False:
                raise  # (a timeout is not retried: a scan would wait twice as long)
            # Refused from the chosen card: once more as the routing table says.
            self.opener = _source_opener(self.ip, bind=False)
            self.opener.bound = False
            return self._urlopen(url, headers, timeout)

    def connect(self):
        """Find the scheme the switch answers (HTTP, else HTTPS) and read /api/device.
        Raises GigaCoreError: "login refused" (401, 403), or no API."""
        errors = []
        for scheme in ("http", "https"):
            try:
                status, body = self._get("%s://%s/api/device" % (scheme, self.ip), self.headers,
                                         self.timeout)
            except OSError as err:
                errors.append("%s: %s" % (scheme.upper(), getattr(err, "reason", err)))
                continue
            if status in (401, 403):
                self.scheme = scheme
                raise GigaCoreError("%s: login refused" % self.ip)
            if status == 200:
                self.scheme = scheme
                try:
                    return json.loads(body.decode("utf-8", "replace"))
                except ValueError:
                    errors.append("%s: not a GigaCore API answer" % scheme.upper())
                    continue
            errors.append("%s: status %s" % (scheme.upper(), status))
        raise GigaCoreError("%s: no GigaCore API (%s)" % (self.ip, "; ".join(errors)
                                                          or "no answer"))

    def get(self, path):
        """A path's JSON answer, or None when the switch does not have it."""
        try:
            status, body = self._get("%s://%s/api/%s" % (self.scheme, self.ip, path),
                                     self.headers, self.timeout)
        except OSError:
            return None
        if status != 200:
            return None
        try:
            return json.loads(body.decode("utf-8", "replace"))
        except ValueError:
            return None


def login(ip, tries, timeout=4.0, get=None):
    """Connect with the first of `tries` ([(user, password)]) that the switch accepts:
    (client, device, (user, password)). Raises GigaCoreError."""
    refused = None
    for user, password in tries or [("admin", "")]:
        client = Client(ip, user, password, timeout, get)
        try:
            return client, client.connect(), (user, password)
        except GigaCoreError as err:
            if "login refused" not in str(err):
                raise
            refused = err
    raise refused or GigaCoreError("%s: no login to try" % ip)


def read(ip, tries=(("admin", ""),), timeout=4.0, get=None):
    """Read a GigaCore: a switch record (switchcli.read_switch's form) with "read_by":
    "gigacore", and the login it accepted as "login". Raises GigaCoreError."""
    client, device, accepted = login(ip, list(tries), timeout, get)
    data = {path: client.get(path) for path in PATHS[1:]}
    data["device"] = device
    switch = parse(ip, data)
    switch["login"] = accepted
    return switch


def _list(value):
    return [x for x in value if isinstance(x, dict)] if isinstance(value, list) else []


def parse(ip, data):
    """A switch record from the API's answers ({path: JSON})."""
    device = data.get("device") if isinstance(data.get("device"), dict) else {}
    groups = {g.get("group_id"): g for g in _list(data.get("groups/group"))}
    trunks = {t.get("trunk_id"): t for t in _list(data.get("trunks/trunk"))}
    poe = {p.get("port_number"): p for p in _list(data.get("poe/ports"))}
    model = str(device.get("model") or "GigaCore")
    switch = {"ip": ip, "name": device.get("name") or ip, "model": model,
              "descr": " ".join(x for x in ("Luminex", model, device.get("description") or "")
                                if x),
              "serial": device.get("serial"), "mac": _mac(device.get("mac_address")),
              "ports": {}, "fdb": {}, "lldp": [], "read_by": "gigacore",
              "profile": data.get("config/name") if isinstance(data.get("config/name"), str)
              else None, "poe_capable": data.get("poe/capable") is True}
    vlans = {}
    for g in groups.values():
        vid = str(g.get("vlan_id") or g.get("vid") or g.get("group_id"))
        vlans[vid] = {"name": g.get("name") or "Group %s" % g.get("group_id"),
                      "color": g.get("color"), "untagged": [], "tagged": [],
                      "group_id": g.get("group_id")}
    by_group = {v["group_id"]: vid for vid, v in vlans.items()}
    for p in _list(data.get("ports/port")):
        index = p.get("port_number")
        if index is None:
            continue
        member = p.get("member_of") if isinstance(p.get("member_of"), dict) else {}
        up = str(p.get("link_state") or "").lower() not in ("down", "")
        port = {"name": "Port %s" % index, "ifname": str(index),
                "alias": p.get("legend") or "", "up": up,
                "speed": link_speed(p.get("link_state")) if up else None, "duplex": None,
                "in_errors": None, "enabled": p.get("enabled"), "protected": p.get("protected"),
                "member_type": member.get("type"), "member_id": member.get("id")}
        if member.get("type") == "group" and member.get("id") in by_group:
            vid = by_group[member["id"]]
            port["group"] = vlans[vid]["name"]
            port["untagged"] = [int(vid)] if vid.isdigit() else []
            port["tagged"] = []
            vlans[vid]["untagged"].append(index)
        elif member.get("type") == "trunk":
            trunk = trunks.get(member.get("id")) or {}
            port["trunk"] = trunk.get("name") or "Trunk %s" % member.get("id")
            port["untagged"] = []
            port["tagged"] = sorted(int(v) for v in vlans if v.isdigit())
            for vid in vlans:
                vlans[vid]["tagged"].append(index)
        if index in poe:
            port["poe"] = {"enabled": poe[index].get("enabled"),
                           "sourcing": poe[index].get("indication") == "sourcing"}
        switch["ports"][index] = port
    switch["vlans"] = vlans
    return switch


def link_speed(state):
    """A link state ("up_1G", "up_100M", "up_10G") as its speed in Mb/s, or None."""
    import re
    found = re.search(r"(\d+(?:\.\d+)?)\s*([mg])", str(state or "").lower())
    if not found:
        return None
    value = float(found.group(1)) * (1000 if found.group(2) == "g" else 1)
    return int(value)


def _mac(text):
    text = str(text or "").strip().lower().replace("-", ":")
    return text or None


def structure(ip, tries=(("admin", ""),), timeout=4.0, get=None, say=print):
    """What a switch's API answers (python -m dante_mapper.gigacore ADDRESS): the login
    accepted (its user only), then for each path its status and field names. Never prints a
    value or a password."""
    try:
        client, device, accepted = login(ip, list(tries), timeout, get)
    except GigaCoreError as err:
        say(str(err))
        return
    say("%s://%s/api: logged in as %s (%s)" % (client.scheme, ip, accepted[0],
                                               "with a password" if accepted[1]
                                               else "no password"))
    say("device: fields %s" % ", ".join(sorted(device)) if isinstance(device, dict)
        else "device: %s" % type(device).__name__)
    for path in PATHS[1:] + PROBE:
        answer = client.get(path)
        if answer is None:
            say("%s: not answered" % path)
        elif isinstance(answer, list):
            fields = sorted({k for x in answer if isinstance(x, dict) for k in x})
            say("%s: %d records; fields %s" % (path, len(answer), ", ".join(fields) or "-"))
        elif isinstance(answer, dict):
            say("%s: fields %s" % (path, ", ".join(sorted(answer))))
        else:
            say("%s: a %s" % (path, type(answer).__name__))


if __name__ == "__main__":
    import getpass
    import sys
    if len(sys.argv) != 2:
        print("Usage: python -m dante_mapper.gigacore ADDRESS")
        sys.exit(2)
    password = getpass.getpass("GigaCore password (Enter if none): ")
    structure(sys.argv[1], [("admin", password)] + ([("admin", "")] if password else []))
