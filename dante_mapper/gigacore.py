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

First-generation GigaCores (10, 12, 14R, 16Xt, 16RFO, 26i) answer text pages instead, always
with HTTP basic auth as "admin" (an empty password too), read by read_gen1 (GET, and only pages
that change nothing; the GET config/group_port page changes a port's group and is never used):

    config/switchlegend  name, description, serial number, MAC address (comma-separated)
    config/portlegend    the port legends ("/"-separated)
    config/ports         per port ("|"-separated, fields "/"-separated): number, enabled, link
    config/groups        the groups and the ISL trunk (group 0), "/"-separated: number, type
                         (ISL, Management, Normal), name, untagged ports, tagged ports,
                         color, MultiLinkX, VLAN ID, IGMP snooping, IGMP querier, -, tagged
                         management VLAN (the switch's own lib/switch_data.js reads it so)
    config/group_igmp    per group (JSON): snooping, querier, querier IP mode and address
    stat/ipmc_querier_ips  the querier addresses of the default, primary, secondary modes
    config/group_avb     the groups with AVB on
    api/groups           per group (JSON): PTP clock mode (transparent, boundary, disabled)
    stat/ports           per port: packets, octets, input and output errors, drops
    config/poe_config    whether the switch has PoE, and each port's PoE mode
    stat/poe_status      each port's PoE state ("PoE turned ON")
    config/profile_name  the active profile

`python -m dante_mapper.gigacore ADDRESS` prints which paths a switch answers and their field
names or record counts (never values), to find its MAC address table and LLDP neighbors."""

import base64
import functools
import json
import re
import urllib.parse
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


GEN1_PATHS = ("config/switchlegend", "config/portlegend", "config/ports", "config/groups",
              "config/group_igmp", "stat/ipmc_querier_ips", "config/group_avb", "api/groups",
              "stat/ports",
              "config/poe_config", "stat/poe_status", "config/profile_name")
# Gen1 pages that may hold the MAC address table and LLDP neighbors (to be confirmed).
GEN1_PROBE = ("stat/lldp_neighbor", "stat/lldp_neighbors", "stat/dyna_mac", "stat/mac_table",
              "stat/mac", "stat/ports", "stat/port", "stat/lldp", "config/lldp",
              "config/portprotect")
GEN1_MODELS = {10: "GigaCore 10", 12: "GigaCore 12", 14: "GigaCore 14R",
               16: "GigaCore 16Xt/16RFO", 26: "GigaCore 26i"}


class GigaCoreError(Exception):
    """The switch did not answer its API, or refused every login."""


@functools.lru_cache(maxsize=None)  # (made once: making one takes 20 ms)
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

    def __init__(self, ip, user="admin", password="", timeout=4.0, get=None, always=False):
        self.ip = ip
        self.timeout = timeout
        self.scheme = None
        self.headers = {"Accept": "application/json"}
        if password or always:  # (Gen2 with no password: no header; Gen1 always one)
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
            err.close()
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

    def text(self, path):
        """A Gen1 page's text, or None."""
        try:
            status, body = self._get("http://%s/%s" % (self.ip, path), self.headers,
                                     self.timeout)
        except OSError:
            return None
        return body.decode("utf-8", "replace") if status == 200 else None


def login_gen1(ip, tries, timeout=4.0, get=None):
    """A first-generation GigaCore: (client, switch legend text, (user, password)) with the
    first password it accepts (as "admin"). Raises GigaCoreError."""
    refused = False
    for user, password in tries or [("admin", "")]:
        client = Client(ip, "admin", password, timeout, get, always=True)
        try:
            status, body = client._get("http://%s/config/switchlegend" % ip, client.headers,
                                       timeout)
        except OSError as err:
            raise GigaCoreError("%s: no GigaCore page (HTTP: %s)" % (
                ip, getattr(err, "reason", err)))
        if status in (401, 403):
            refused = True
            continue
        text = body.decode("utf-8", "replace")
        if status == 200 and "," in text:
            client.scheme = "http"
            return client, text, ("admin", password)
        raise GigaCoreError("%s: no first-generation GigaCore pages (status %s)" % (ip, status))
    raise GigaCoreError("%s: login refused" % ip if refused else "%s: no login to try" % ip)


def read_gen1(ip, tries=(("admin", ""),), timeout=4.0, get=None):
    """Read a first-generation GigaCore: a switch record, as read() returns."""
    client, legend, accepted = login_gen1(ip, list(tries), timeout, get)
    data = {path: client.text(path) for path in GEN1_PATHS[1:]}
    data["config/switchlegend"] = legend
    switch = parse_gen1(ip, data)
    switch["login"] = accepted
    return switch


def _unquote(text):
    return urllib.parse.unquote(str(text or "")).strip()


def _speed_duplex(fields):
    """(speed in Mb/s, "full" / "half") from a Gen1 port's fields ("1Gfdx", "100hdx"), else
    (None, None)."""
    for field in fields:
        found = re.fullmatch(r"(\d+)(G|M)?(fdx|hdx)", field.strip(), re.I)
        if found:
            speed = int(found.group(1)) * (1000 if (found.group(2) or "").upper() == "G" else 1)
            return speed, "full" if found.group(3).lower() == "fdx" else "half"
    return None, None


def parse_gen1(ip, data):
    """A switch record from a first-generation GigaCore's pages ({path: text})."""
    legend = (data.get("config/switchlegend") or "").split(",", 7)
    legend += [""] * (7 - len(legend))
    port_rows = [r.split("/") for r in (data.get("config/ports") or "").split("|")]
    port_rows = [r for r in port_rows if r and r[0].strip().isdigit()]
    model = GEN1_MODELS.get(len(port_rows), "GigaCore")
    name = _unquote(legend[0]) or ip
    descr = _unquote(legend[1])
    switch = {"ip": ip, "name": name, "model": model,
              "descr": " ".join(x for x in ("Luminex", model, descr) if x),
              "serial": legend[3].strip() or None, "mac": _mac(legend[6]),
              "ports": {}, "fdb": {}, "lldp": [], "read_by": "gigacore-gen1",
              "profile": _unquote((data.get("config/profile_name") or "").strip()[1:-1])
              or None}
    legends = [_unquote(x) for x in (data.get("config/portlegend") or "").split("/")]
    for row in port_rows:
        index = int(row[0])
        up = len(row) > 9 and row[9].strip() == "Up"
        speed, duplex = _speed_duplex(row) if up else (None, None)
        switch["ports"][index] = {
            "name": "Port %d" % index, "ifname": str(index),
            "alias": legends[index - 1] if 0 < index <= len(legends) else "",
            "up": up, "speed": speed, "duplex": duplex, "in_errors": None,
            "enabled": len(row) > 2 and row[2].strip() != "0"}
    vlans, isl, by_group = {}, [], {}

    def ports_in(text):
        return [int(x) for x in text.split(",") if x.strip().isdigit()]

    for row in (data.get("config/groups") or "").split("|"):
        fields = row.split("/")
        if len(fields) < 4 or not fields[0].strip().isdigit():
            continue
        fields += [""] * (12 - len(fields))
        gid = int(fields[0])
        group_name = _unquote(fields[2])
        if gid == 0:  # the ISL trunk: every group, tagged
            isl = [(m, group_name or "ISL") for m in ports_in(fields[3])]
            switch["isl"] = {"multilinkx": fields[6].strip() == "1",
                             "tagged_management": fields[11].strip() == "1"}
            continue
        vid = int(fields[7]) if fields[7].strip().isdigit() and int(fields[7]) > 0 else gid
        if str(vid) in vlans:  # (two groups on one VLAN: kept apart by their number)
            vid = gid
        vlan = vlans[str(vid)] = {
            "name": group_name or "Group %d" % gid, "color": fields[5].strip() or None,
            "untagged": [], "tagged": [], "group_id": gid,
            "group_type": fields[1].strip() or None}
        by_group[gid] = vlan
        if fields[8].strip() in ("0", "1"):
            vlan["igmp"] = _igmp(fields[8].strip() == "1", fields[9].strip() == "1")
        for m in ports_in(fields[3]):
            port = switch["ports"].get(m)
            if port is not None:
                port.update(group=vlan["name"], untagged=[vid], tagged=[],
                            member_type="group", member_id=gid)
                vlan["untagged"].append(m)
        for m in ports_in(fields[4]):  # (a group's tagged ports)
            port = switch["ports"].get(m)
            if port is not None:
                port.setdefault("tagged", []).append(vid)
                vlan["tagged"].append(m)
    for m, trunk in isl:
        port = switch["ports"].get(m)
        if port is not None:
            port.update(trunk=trunk, untagged=[], tagged=sorted(int(v) for v in vlans),
                        member_type="trunk", member_id=1)
            for vlan in vlans.values():
                vlan["tagged"].append(m)
    _gen1_group_extras(by_group, data)
    switch["vlans"] = vlans
    igmp = [v["igmp"] for v in vlans.values() if v.get("igmp")]
    if igmp:
        switch["igmp"] = {"snooping": any(i["snooping"] for i in igmp), "proxy_querier": False,
                          "querier": any(i["querier"] for i in igmp), "querier_version": None,
                          "querier_address": None}
    _gen1_poe(switch, data.get("config/poe_config") or "", data.get("stat/poe_status") or "")
    for row in (data.get("stat/ports") or "").split("|"):  # number/rx/tx/rx oct/tx oct/in err
        fields = row.split("/")
        if len(fields) > 5 and fields[0].strip().isdigit() and fields[5].strip().isdigit():
            port = switch["ports"].get(int(fields[0]))
            if port is not None:
                port["in_errors"] = int(fields[5])
    return switch


def _igmp(snooping, querier, address=None):
    """A VLAN's IGMP settings, as the other switch readers give them."""
    return {"snooping": snooping, "fast_leave": False, "report_suppression": False,
            "querier": querier, "querier_state": None, "querier_address": address,
            "querier_version": None, "last_querier": None, "last_querier_version": None}


def _json(text):
    try:
        return json.loads(text) if text else None
    except ValueError:
        return None


def _gen1_group_extras(by_group, data):
    """IGMP (config/group_igmp, authoritative), the querier addresses, AVB and PTP clock mode
    onto the groups ({group number: VLAN record})."""
    addresses = _json(data.get("stat/ipmc_querier_ips")) or {}
    for g in _json(data.get("config/group_igmp")) or []:
        vlan = by_group.get(g.get("group")) if isinstance(g, dict) else None
        if vlan is None:
            continue
        mode = g.get("querier_ip_mode") or "default"
        address = g.get("querier_ip") if mode == "custom" else addresses.get(mode)
        querier = bool(g.get("querier"))
        vlan["igmp"] = _igmp(bool(g.get("snooping")), querier,
                             address if querier and address not in ("", "0.0.0.0") else None)
    avb = data.get("config/group_avb")
    if avb is not None:
        on = {int(x) for x in re.findall(r"\d+", avb)}
        for gid, vlan in by_group.items():
            vlan["avb"] = gid in on
    for g in _json(data.get("api/groups")) or []:
        vlan = by_group.get(g.get("group_id")) if isinstance(g, dict) else None
        if vlan is not None and g.get("ptp_clock_mode"):
            vlan["ptp_mode"] = g["ptp_clock_mode"]


def _gen1_poe(switch, config, status):
    parts = config.split("|", 4)
    switch["poe_capable"] = parts[0].strip() == "1"
    if not switch["poe_capable"] or len(parts) < 4:
        return
    enabled = {}
    for entry in parts[3].split(","):
        fields = entry.split("/")
        if len(fields) > 3 and fields[0].strip().isdigit():
            enabled[int(fields[0])] = fields[3].strip() != "0"
    sourcing = set()
    for entry in status[1:].split("|"):
        fields = entry.split("/")
        if len(fields) > 5 and fields[0].strip().isdigit() and \
                fields[5].strip() == "PoE turned ON":
            sourcing.add(int(fields[0]))
    for index, on in enabled.items():
        if index in switch["ports"]:
            switch["ports"][index]["poe"] = {
                "enabled": on, "sourcing": index in sourcing,
                "status": "delivering power" if index in sourcing else
                "searching" if on else "disabled"}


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
    "gigacore" (or "gigacore-gen1"), and the login it accepted as "login". A switch without
    the second-generation API is read as a first-generation one. Raises GigaCoreError."""
    try:
        client, device, accepted = login(ip, list(tries), timeout, get)
    except GigaCoreError as gen2:
        try:
            return read_gen1(ip, tries, timeout, get)
        except GigaCoreError as gen1:
            if "login refused" in str(gen1):
                raise
            if "login refused" in str(gen2):
                raise gen2
            raise GigaCoreError("%s; %s" % (gen2, str(gen1).split(": ", 1)[-1]))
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
            sourcing = poe[index].get("indication") == "sourcing"
            port["poe"] = {"enabled": poe[index].get("enabled"), "sourcing": sourcing,
                           "status": "delivering power" if sourcing else
                           "searching" if poe[index].get("enabled") else "disabled"}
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
        try:
            client, _, accepted = login_gen1(ip, list(tries), timeout, get)
        except GigaCoreError as gen1:
            say(str(err))
            say(str(gen1))
            return
        say("http://%s: first-generation GigaCore, logged in as admin (%s)" % (
            ip, "with a password" if accepted[1] else "no password"))
        for path in GEN1_PATHS + GEN1_PROBE:
            text = client.text(path)
            if text is None:
                say("%s: not answered" % path)
            else:
                rows = [r for r in text.split("|") if r.strip()]
                say("%s: %d characters, %d records of %s fields" % (
                    path, len(text), len(rows),
                    "/".join(sorted({str(len(r.split("/"))) for r in rows})) or "0"))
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
