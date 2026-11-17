"""Read a managed switch over its command line (SSH, or Telnet), for a switch that does not
answer SNMP: a Netgear M4250 or M4300 with no SNMP community set, for example (a factory M4250
has SNMP on but no community).

It logs in, enters privileged mode (`enable`), and reads:

    show sysinfo / show version           name, description, location, model, firmware, MAC
    show interfaces status all            each port: link, speed, duplex
    show mac-addr-table all               which MAC address is on which port
    show lldp remote-device all (+detail) the neighbors on each port and their addresses
    show poe port info all, show poe      PoE on each port (on, searching, fault, watts), and
                                          the switch's PoE budget and use
    show running-config                   VLANs: names, tagged and untagged ports, each port's
                                          native VLAN; IGMP snooping and the querier per VLAN;
                                          QoS trust and inbound service policy per port

and returns the same switch record as snmp.read_switch, so the map, the Switches page and the
checks work the same. Only `show` commands are sent: nothing on the switch is changed.

SSH uses the paramiko package when it is installed. Telnet is built in; it sends the password
unencrypted, so it is used only when allowed in Settings. A factory M4250 has Telnet on and
SSH off.
"""

import re
import socket
import time

PROMPT = re.compile(r"(?m)^[^\r\n]{0,80}?[>#]\s?$")
MORE = re.compile(r"--More--|\(q\)uit|Press any key|<SPACE>", re.I)
LOGIN = re.compile(r"(User(name)?|login)\s*:\s*$", re.I)
PASSWORD = re.compile(r"Password\s*:\s*$", re.I)
REFUSED = re.compile(r"incorrect|denied|invalid (user|password|login)|failed|authentication",
                     re.I)
DOTTED = re.compile(r"^\s*([^.:\r\n][^\r\n]*?)\s*\.{2,}\s*(.*?)\s*$")
MAC = re.compile(r"\b([0-9A-Fa-f]{2}(?:[:-][0-9A-Fa-f]{2}){5})\b")
IPV4 = re.compile(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b")


class CliError(Exception):
    """The switch could not be reached or logged in to, or did not answer as expected."""


# --- Transports ------------------------------------------------------------------------

IAC, DONT, DO, WONT, WILL, SB, SE = 255, 254, 253, 252, 251, 250, 240
ECHO, SGA = 1, 3


class Telnet:
    """A minimal Telnet client: it refuses every option but echo and suppress-go-ahead."""

    def __init__(self, host, port=23, timeout=5.0):
        try:
            self.sock = socket.create_connection((host, port), timeout)
        except OSError as err:
            raise CliError("Telnet to %s: %s" % (host, err)) from None
        self.sock.settimeout(0.3)
        self.pending = b""

    def _filter(self, data):
        """The text in received bytes, answering option negotiation."""
        data = self.pending + data
        self.pending = b""
        out = bytearray()
        i = 0
        while i < len(data):
            byte = data[i]
            if byte != IAC:
                out.append(byte)
                i += 1
                continue
            if i + 1 >= len(data):
                self.pending = data[i:]
                break
            cmd = data[i + 1]
            if cmd == IAC:
                out.append(IAC)
                i += 2
            elif cmd in (DO, DONT, WILL, WONT):
                if i + 2 >= len(data):
                    self.pending = data[i:]
                    break
                option = data[i + 2]
                if cmd == DO:
                    self.sock.sendall(bytes([IAC, WILL if option == SGA else WONT, option]))
                elif cmd == WILL:
                    self.sock.sendall(bytes([IAC, DO if option in (ECHO, SGA) else DONT,
                                             option]))
                i += 3
            elif cmd == SB:
                end = data.find(bytes([IAC, SE]), i)
                if end < 0:
                    self.pending = data[i:]
                    break
                i = end + 2
            else:
                i += 2
        return out.decode("utf-8", "replace")

    def read(self):
        """What has arrived ("" if nothing yet). Raises CliError when the switch hangs up."""
        try:
            data = self.sock.recv(65536)
        except socket.timeout:
            return ""
        except OSError as err:
            raise CliError("Telnet: %s" % err) from None
        if not data:
            raise CliError("The switch closed the connection")
        return self._filter(data)

    def write(self, text):
        self.sock.sendall(text.replace("\n", "\r\n").encode("utf-8"))

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


class Ssh:
    """An SSH shell (paramiko), with password login."""

    def __init__(self, host, user, password, port=22, timeout=5.0):
        try:
            import paramiko
        except ImportError:
            raise CliError("SSH needs the paramiko package (pip install paramiko)") from None
        self.client = paramiko.SSHClient()
        # Show switches are new each time and have no known host keys to check against.
        self.client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        try:
            self.client.connect(host, port=port, username=user, password=password,
                                timeout=timeout, auth_timeout=timeout, banner_timeout=timeout,
                                look_for_keys=False, allow_agent=False)
            self.channel = self.client.invoke_shell(width=250, height=1000)
        except paramiko.AuthenticationException:
            self.client.close()
            raise CliError("SSH login to %s refused for user %s" % (host, user)) from None
        except (paramiko.SSHException, OSError) as err:
            self.client.close()
            raise CliError("SSH to %s: %s" % (host, err)) from None
        self.channel.settimeout(0.3)

    def read(self):
        try:
            data = self.channel.recv(65536)
        except socket.timeout:
            return ""
        except OSError as err:
            raise CliError("SSH: %s" % err) from None
        if not data:
            raise CliError("The switch closed the connection")
        return data.decode("utf-8", "replace")

    def write(self, text):
        self.channel.send(text.replace("\n", "\r"))

    def close(self):
        self.client.close()


# --- Session ---------------------------------------------------------------------------

class Session:
    """A logged-in command line: run(command) returns the command's output."""

    def __init__(self, transport, user, password, timeout=10.0):
        self.io = transport
        self.timeout = timeout
        self.privileged = False
        self.prompt = PROMPT
        try:
            self._login(user, password)
        except CliError:
            self.close()
            raise

    def _expect(self, patterns, timeout=None, answer_more=True):
        """Read until the end of the text matches one of `patterns` (regexes). Returns (index,
        text). Raises CliError on a timeout."""
        end = time.time() + (timeout or self.timeout)
        text = ""
        while time.time() < end:
            chunk = self.io.read()
            if chunk:
                text += chunk
                tail = text[-300:].replace("\r", "")
                if answer_more and MORE.search(tail.rsplit("\n", 1)[-1]):
                    text = text[:text.rfind("\n") + 1]  # the --More-- line, gone
                    self.io.write(" ")
                    continue
                for n, pattern in enumerate(patterns):
                    if pattern.search(tail):
                        return n, text
        raise CliError("The switch did not answer in time")

    def _login(self, user, password):
        """Answer the user and password prompts (Telnet; SSH asks some switches again), then
        enter privileged mode."""
        sent_password = False
        for _ in range(4):
            try:
                n, text = self._expect([LOGIN, PASSWORD, PROMPT])
            except CliError:
                if sent_password:  # hung up after the password: refused
                    raise CliError("Login refused for user %s" % user) from None
                raise
            if n == 2:
                break
            if sent_password and (n == 0 or REFUSED.search(text)):
                raise CliError("Login refused for user %s" % user)
            sent_password = sent_password or n == 1
            self.io.write((user if n == 0 else password) + "\n")
        else:
            raise CliError("Login refused for user %s" % user)
        # From here on, only this switch's own prompt ends a command's output.
        last = text.replace("\r", "").rstrip().rsplit("\n", 1)[-1].rstrip()
        self.prompt = re.compile(r"(?m)^%s ?[>#]\s?$" % re.escape(last[:-1].rstrip()))
        if text.rstrip().endswith("#"):
            self.privileged = True
        else:
            for secret in dict.fromkeys((password, "")):
                self.io.write("enable\n")
                n, text = self._expect([PASSWORD, self.prompt])
                if n == 0:
                    self.io.write(secret + "\n")
                    n, text = self._expect([self.prompt, PASSWORD])
                    if n == 1:  # asked again: wrong
                        self.io.write("\n")
                        self._expect([self.prompt])
                        continue
                if text.rstrip().endswith("#"):
                    self.privileged = True
                    break
        if self.privileged:
            try:
                self.run("terminal length 0")
            except CliError:
                pass  # paging is answered in _expect instead

    def run(self, command, timeout=None):
        """A command's output: the lines between its echo and the next prompt."""
        self.io.write(command + "\n")
        _, text = self._expect([self.prompt], timeout)
        # (A carriage return within a line rewrites it: keep what comes after it.)
        lines = [line.rstrip("\r").split("\r")[-1] for line in text.split("\n")]
        if lines and command.strip() and command.strip() in lines[0]:
            lines = lines[1:]
        if lines and self.prompt.match(lines[-1]):
            lines = lines[:-1]
        out = "\n".join(lines)
        if re.search(r"^\s*(% ?Invalid|Error:|% ?Incomplete|% ?Unknown)", out, re.M):
            raise CliError("%s: %s" % (command, out.strip().splitlines()[0]))
        return out

    def close(self):
        try:
            self.io.write("logout\n")
        except (CliError, OSError):
            pass
        self.io.close()


def connect(host, user, password, telnet=False, timeout=5.0):
    """A Session on a switch: over SSH, or over Telnet when `telnet` (and SSH fails)."""
    errors = []
    try:
        return Session(Ssh(host, user, password, timeout=timeout), user, password)
    except CliError as err:
        errors.append(str(err))
    if telnet:
        try:
            return Session(Telnet(host, timeout=timeout), user, password)
        except CliError as err:
            errors.append(str(err))
    raise CliError("; ".join(errors))


# --- Parsing ---------------------------------------------------------------------------

def port_number(name):
    """A port's number as used for its record: 7 for "0/7" or "1/0/7", 207 for "2/0/7" (unit
    2 of a stack), 1001 for "lag 1" (or "3/1" on older firmware); None for anything else."""
    text = (name or "").strip().lower()
    m = re.fullmatch(r"lag\s*(\d+)", text)
    if m:
        return 1000 + int(m.group(1))
    parts = text.split("/")
    if len(parts) < 2 or not all(p.isdigit() for p in parts):
        return None
    parts = [int(p) for p in parts]
    if len(parts) == 2:
        slot, port = parts
        return port if slot == 0 else 1000 + port if slot == 3 else slot * 100 + port
    unit, port = parts[0], parts[-1]
    return port if unit <= 1 else unit * 100 + port


def dotted(text):
    """{key: value} from "System Name.............. SW-FOH" lines."""
    out = {}
    for line in text.splitlines():
        m = DOTTED.match(line)
        if m:
            out[m.group(1).strip()] = m.group(2).strip()
    return out


def table(text, head_lines=2):
    """The rows of a column table, as {header: value}: columns are found from the dashed line
    under the headers (headers may take `head_lines` lines)."""
    lines = text.replace("\t", "    ").splitlines()
    for n, line in enumerate(lines):
        if re.fullmatch(r"\s*-{2,}(\s+-{2,})*\s*", line) and n > 0:
            spans = [m.span() for m in re.finditer(r"-+", line)]
            break
    else:
        return []
    heads = [""] * len(spans)
    for head in lines[max(0, n - head_lines):n]:
        for c, (a, b) in enumerate(spans):
            end = spans[c + 1][0] if c + 1 < len(spans) else len(head)
            heads[c] = (heads[c] + " " + head[a:end].strip()).strip()
    rows = []
    for line in lines[n + 1:]:
        if not line.strip():
            continue
        row = {}
        for c, (a, b) in enumerate(spans):
            end = spans[c + 1][0] if c + 1 < len(spans) else len(line)
            row[heads[c]] = line[a:end].strip()
        rows.append(row)
    return rows


def column(row, *names):
    """The first of a row's columns whose header contains one of `names` (case ignored)."""
    for name in names:
        for key, value in row.items():
            if name.lower() in key.lower():
                return value
    return ""


def numbers(text):
    """The VLAN numbers in "10,20,30-32" as a list."""
    out = []
    for part in re.split(r"[,\s]+", text.strip()):
        if re.fullmatch(r"\d+-\d+", part):
            a, b = (int(x) for x in part.split("-"))
            out += list(range(a, min(b, 4094) + 1))
        elif part.isdigit():
            out.append(int(part))
    return out


def interfaces(spec):
    """The port names in "0/1", "0/1-0/8" or "1/0/1-1/0/4" (a running-config interface line)."""
    spec = spec.strip()
    m = re.fullmatch(r"((?:\d+/)+)(\d+)-(?:(?:\d+/)+)?(\d+)", spec)
    if m:
        return ["%s%d" % (m.group(1), p) for p in range(int(m.group(2)), int(m.group(3)) + 1)]
    return [spec]


def speed_duplex(text):
    """(speed in Mb/s, "full" / "half" / None) from "1000 Full", "100M Half", "10G Full"."""
    m = re.search(r"(\d+(?:\.\d+)?)\s*([GM])?", text or "")
    if not m or "auto" in (text or "").lower() and not re.search(r"\d", text):
        return None, None
    speed = float(m.group(1)) * (1000 if (m.group(2) or "").upper() == "G" else 1)
    duplex = "full" if "full" in text.lower() else "half" if "half" in text.lower() else None
    return int(speed), duplex


TRUST = {"dot1p": "802.1p", "ip-dscp": "DSCP", "ip-precedence": "IP precedence",
         "untrusted": "untrusted"}  # classofservice trust …


def _igmp_line(words, igmp):
    """A "set igmp …" line for VLANs: "set igmp <vids>" turns snooping on, "set igmp querier
    <vids>" the querier. Other settings (maxresponse 666 2, querier 666 address …) are not
    VLAN lists."""
    if len(words) == 3 and words[2][0].isdigit():
        key, vids = "snooping", words[2]
    elif len(words) == 4 and words[2] == "querier" and words[3][0].isdigit():
        key, vids = "querier", words[3]
    else:
        return
    for vid in numbers(vids):
        igmp["vlans"].setdefault(vid, {})[key] = True


def running_config(text):
    """From a FASTPATH running configuration: ({vid: name}, {port: {"pvid", "include",
    "exclude", "tagged", "trust", "policy_in"}}, {"snooping": bool, "querier": bool, "vlans":
    {vid: {"snooping", "querier"}}}). Ports not listed keep the defaults (VLAN 1 untagged,
    native VLAN 1); port "*" holds what applies to every port."""
    names, ports = {1: "default"}, {}
    igmp = {"snooping": False, "querier": False, "vlans": {}}
    current = []  # the interfaces of the block being read; None in the VLAN database
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("!"):
            continue
        words = line.split()
        if line == "vlan database":
            current = None
            continue
        if line == "exit":
            current = []
            continue
        if words[0] == "interface" and len(words) > 1:
            current = [] if words[1] in ("vlan", "loopback", "tunnel") else \
                interfaces(" ".join(words[1:]))
            continue
        if current is None:  # VLAN database
            if words[:1] == ["vlan"] and len(words) == 2:
                for vid in numbers(words[1]):
                    names.setdefault(vid, "")
            elif words[:2] == ["vlan", "name"] and len(words) > 3 and words[2].isdigit():
                names[int(words[2])] = line.split(None, 3)[3].strip('"')
            elif words[:2] == ["set", "igmp"]:
                _igmp_line(words, igmp)
            continue
        if current:
            for name in current:
                port = ports.setdefault(name, {"include": [], "exclude": [], "tagged": []})
                if words[:2] == ["vlan", "pvid"] and len(words) > 2 and words[2].isdigit():
                    port["pvid"] = int(words[2])
                elif words[:2] == ["vlan", "participation"] and len(words) > 3:
                    if words[2] in ("include", "exclude"):
                        port[words[2]] += numbers(words[3])
                elif words[:2] == ["vlan", "tagging"] and len(words) > 2:
                    port["tagged"] += numbers(words[2])
                elif words[:2] == ["classofservice", "trust"] and len(words) > 2:
                    port["trust"] = TRUST.get(words[2], words[2])
                elif words[:2] == ["service-policy", "in"] and len(words) > 2:
                    port["policy_in"] = words[2]
            continue
        every = ports.setdefault("*", {"include": [], "exclude": [], "tagged": []})
        if words[:2] == ["set", "igmp"]:  # global configuration
            if len(words) == 2:
                igmp["snooping"] = True
            elif words[2] == "querier" and len(words) == 3:
                igmp["querier"] = True
            else:
                _igmp_line(words, igmp)
        elif words[:2] == ["classofservice", "trust"] and len(words) > 2:
            every["trust"] = TRUST.get(words[2], words[2])
        elif words[:2] == ["service-policy", "in"] and len(words) > 2:
            every["policy_in"] = words[2]
        elif words[:3] == ["vlan", "participation", "all"] and len(words) > 4:
            for vid in numbers(words[4]):
                every[words[3]].append(vid)
    if ports.get("*") == {"include": [], "exclude": [], "tagged": []}:
        del ports["*"]
    return names, ports, igmp


def lldp_detail(text):
    """{"sys_name", "port", "descr", "addresses"} from `show lldp remote-device detail`."""
    info = {}
    addresses = []
    for line in text.splitlines():
        key, _, value = line.partition(":")
        key, value = key.strip().lower(), value.strip()
        if key == "system name":
            info["sys_name"] = value
        elif key == "port description" and value:
            info["descr"] = value
        elif key == "port id":
            info["port"] = value
        elif key == "chassis id":
            info["chassis"] = value
        if "address" in key or "ipv4" in line.lower():
            addresses += IPV4.findall(line)
    info["addresses"] = list(dict.fromkeys(addresses))
    return info


# --- Reading a switch -------------------------------------------------------------------

def read(session, host, log=None):
    """The switch record (as snmp.read_switch returns it) read over a logged-in Session."""
    def show(command):
        try:
            return session.run(command, timeout=20)
        except CliError as err:
            if log:
                log("  %s: %s" % (host, err))
            return ""

    if not session.privileged:
        raise CliError("%s: logged in, but privileged mode (enable) was refused, so the "
                       "switch's tables cannot be read" % host)
    info = dotted(show("show sysinfo"))
    version = dotted(show("show version"))
    name = info.get("System Name") or host
    switch = {"ip": host, "name": name, "descr": info.get("System Description", ""),
              "mac": None, "ports": {}, "fdb": {}, "lldp": [], "read_by": "cli"}
    mac = MAC.search(version.get("Burned In MAC Address", "") or
                     info.get("Burned In MAC Address", ""))
    if mac:
        switch["mac"] = mac.group(1).lower().replace("-", ":")

    # Ports, keyed like snmp.read_switch: by a number (the port number for "0/7").
    for row in table(show("show interfaces status all")):
        port_name = column(row, "Port", "Interface")
        index = port_number(port_name)
        if index is None:
            continue
        state = column(row, "Link State", "Link").lower()
        speed, duplex = speed_duplex(column(row, "Physical Status", "Status"))
        flow = column(row, "Flow Control").lower()
        switch["ports"][index] = {
            "name": port_name, "ifname": port_name, "up": state.startswith("up"),
            "speed": speed if state.startswith("up") else None, "duplex": duplex,
            "alias": column(row, "Name", "Description"), "in_errors": None,
            "flow_control": "on" if flow in ("enable", "enabled", "on", "active") else "off"
            if flow else None,
        }
    by_name = {p["name"]: i for i, p in switch["ports"].items()}

    def index_of(port_name):
        """A port name from another table as the port's number."""
        port_name = port_name.strip()
        if port_name in by_name:
            return by_name[port_name]
        return port_number(port_name)

    for row in table(show("show mac-addr-table all")):
        found = MAC.search(column(row, "MAC"))
        status = column(row, "Status").lower()
        index = index_of(column(row, "Interface"))
        if found and index is not None and status not in ("self", "management"):
            mac = found.group(1).lower().replace("-", ":")
            switch["fdb"][mac] = index
            vlan = column(row, "VLAN").strip()
            if vlan.isdigit():  # (the VLAN it was learned on)
                switch.setdefault("fdb_vlan", {})[mac] = int(vlan)

    lldp_ports = []
    for row in table(show("show lldp remote-device all")):
        chassis = column(row, "Chassis")
        index = index_of(column(row, "Interface", "Local"))
        if not chassis or index is None:
            continue
        found = MAC.search(chassis)
        entry = {"local_if": index, "chassis": found.group(1).lower().replace("-", ":")
                 if found else chassis, "port": column(row, "Port ID"),
                 "sys_name": column(row, "System Name"), "addresses": []}
        switch["lldp"].append(entry)
        lldp_ports.append((index, entry))
    for index, entry in lldp_ports[:48]:
        detail = lldp_detail(show("show lldp remote-device detail %s" %
                                  switch["ports"].get(index, {}).get("name", index)))
        entry["addresses"] = detail.get("addresses", [])
        entry["sys_name"] = entry["sys_name"] or detail.get("sys_name", "")
        entry["port"] = detail.get("descr") or entry["port"]

    poe(switch, show("show poe port info all"), show("show poe"), index_of)

    config = show("show running-config")
    switch["running_config"] = config
    _apply_config(switch, config)
    switch["info"] = {"uptime": info.get("System Up Time", ""), "uptime_s": None,
                      "location": info.get("System Location", ""),
                      "contact": info.get("System Contact", ""),
                      "vendor": "Netgear" if "netgear" in (switch["descr"] + str(version)).lower()
                      else None,
                      "model": version.get("Machine Model", "") or
                      version.get("Machine Type", ""),
                      "firmware": version.get("Software Version", "")}
    return switch


POE_STATUS = (("deliver", "delivering power"), ("search", "searching"), ("disable", "disabled"),
              ("fault", "fault"), ("test", "test"))


def _watts(text):
    found = re.search(r"\d+(?:\.\d+)?", text or "")
    return float(found.group(0)) if found else None


def poe(switch, ports_text, budget_text, index_of=port_number):
    """PoE as snmp.read_switch has it, from `show poe port info all` (each port's
    {"enabled", "status", "power_w"}) and `show poe` (the switch's {"power_w", "used_w"}). A
    switch without PoE answers neither."""
    for row in table(ports_text, 3):
        index = index_of(column(row, "Intf", "Interface", "Port"))
        if index is None or index not in switch["ports"]:
            continue
        status = next((v for k, v in row.items() if k.lower() == "status"),
                      column(row, "Status")).lower()  # (not Fault Status)
        admin = column(row, "Admin").lower()
        entry = {"enabled": admin.startswith("enable") if admin else None,
                 "status": next((name for word, name in POE_STATUS if word in status),
                                status or None)}
        used = _watts(column(row, "Output Power"))
        if used is not None:
            entry["power_w"] = used
        switch["ports"][index]["poe"] = entry
    info = dotted(budget_text)
    total = next((v for k, v in info.items() if "total power" in k.lower() and
                  "consum" not in k.lower()), None)
    used = next((v for k, v in info.items() if "consum" in k.lower()), None)
    if _watts(total):
        switch["poe"] = {"power_w": int(_watts(total)), "used_w": int(_watts(used) or 0)}


def _apply_config(switch, config):
    """VLANs, native VLANs and IGMP from the running configuration."""
    names, config_ports, igmp = running_config(config)
    every = config_ports.pop("*", {"include": [], "exclude": [], "tagged": []})
    vlans = {vid: {"name": name, "untagged": [], "tagged": []} for vid, name in names.items()}
    for index, port in switch["ports"].items():
        if not re.fullmatch(r"(\d+/)+\d+", port["name"]):
            continue  # LAGs and VLAN interfaces: their members carry the VLANs
        conf = config_ports.get(port["name"], {"include": [], "exclude": [], "tagged": []})
        member = {1} | set(every["include"]) | set(conf["include"])
        member -= set(every["exclude"]) | set(conf["exclude"])
        tagged = set(every["tagged"]) | set(conf["tagged"])
        port["pvid"] = conf.get("pvid", 1)
        for key in ("trust", "policy_in"):  # QoS: the port's own setting, else the global one
            if conf.get(key) or every.get(key):
                port["qos_trust" if key == "trust" else key] = conf.get(key) or every.get(key)
        port["untagged"] = sorted(v for v in member if v not in tagged and v in vlans)
        port["tagged"] = sorted(v for v in member if v in tagged and v in vlans)
        for vid in port["untagged"]:
            vlans[vid]["untagged"].append(index)
        for vid in port["tagged"]:
            vlans[vid]["tagged"].append(index)
    for vid, vlan in vlans.items():
        per = igmp["vlans"].get(vid, {})
        snooping = per.get("snooping", igmp["snooping"] and vid == 1)
        if igmp["snooping"] or per:
            vlan["igmp"] = {"snooping": bool(snooping), "fast_leave": False,
                            "report_suppression": False,
                            "querier": bool(per.get("querier") or igmp["querier"] and vid == 1),
                            "querier_state": None, "querier_address": None,
                            "querier_version": None, "last_querier": None,
                            "last_querier_version": None}
    switch["vlans"] = {str(k): v for k, v in sorted(vlans.items())}
    switch["igmp"] = {"snooping": igmp["snooping"], "proxy_querier": False,
                      "querier": igmp["querier"], "querier_version": None,
                      "querier_address": None}


def read_switch(host, logins_to_try, telnet=False, log=None, timeout=5.0):
    """Log in to a switch with the first of `logins_to_try` ([(user, password)]) that works,
    and read it. Returns (switch, user). Raises CliError with every attempt's error."""
    errors = []
    for user, password in logins_to_try:
        try:
            session = connect(host, user, password, telnet, timeout)
        except CliError as err:
            errors.append(str(err))
            if "refused for user" in str(err):
                continue  # the next login may work
            break  # unreachable, or no SSH or Telnet: other logins will not help
        try:
            return read(session, host, log), user
        finally:
            session.close()
    raise CliError("; ".join(dict.fromkeys(errors)) or "no switch login to try")
