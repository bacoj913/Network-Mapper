"""A minimal SNMP client (GET and GETBULK walks; SNMPv2c with a community, or SNMPv3 with a user,
see usm.py), and the switch tables the mapper reads.

From a managed switch it reads:

    SNMPv2-MIB   sysName, sysDescr
    IF-MIB       ifName, ifDescr, ifHighSpeed, ifOperStatus, ifInErrors
    BRIDGE-MIB   dot1dBaseBridgeAddress, dot1dBasePortIfIndex, dot1dTpFdbPort
    Q-BRIDGE-MIB dot1qTpFdbPort (MAC table per VLAN)
    LLDP-MIB     lldpLocPortId/Desc, lldpRemChassisId, lldpRemPortId, lldpRemSysName
    IP-MIB       ipNetToMediaPhysAddress, ipNetToPhysicalPhysAddress (the ARP table)

The MAC tables show which port each Dante device is behind; LLDP shows which ports connect the
switches to each other. Together they form the physical tree.
"""

import socket

from . import netif, switchconfig

# BER tags: ASN.1 universal types, SNMP's application types (RFC 2578) and the varbind
# exceptions an SNMPv2 agent sends instead of a value (RFC 3416).
INTEGER = 0x02
OCTET_STRING = 0x04
NULL = 0x05
OID = 0x06
SEQUENCE = 0x30
IP_ADDRESS = 0x40
COUNTER32 = 0x41
GAUGE32 = 0x42
TIMETICKS = 0x43
COUNTER64 = 0x46
NO_SUCH_OBJECT = 0x80
NO_SUCH_INSTANCE = 0x81
END_OF_MIB_VIEW = 0x82

# PDU types (RFC 3416).
GET = 0xA0
GETNEXT = 0xA1
RESPONSE = 0xA2
GETBULK = 0xA5
SET = 0xA3

# OIDs. The ones ending in .0 are single values; the rest are table columns to walk.
SYS_DESCR = "1.3.6.1.2.1.1.1.0"
SYS_NAME = "1.3.6.1.2.1.1.5.0"
SYS_OBJECT_ID = "1.3.6.1.2.1.1.2.0"  # its maker's enterprise number: 1.3.6.1.4.1.<maker>...
SYS_UPTIME = "1.3.6.1.2.1.1.3.0"  # hundredths of a second
SYS_CONTACT = "1.3.6.1.2.1.1.4.0"
SYS_LOCATION = "1.3.6.1.2.1.1.6.0"
# Asked of every device in the same request as the switch search (no more packets): any
# device that answers SNMP describes itself (an RTS unit's control port, a router, a UPS).
SYSTEM = (("descr", SYS_DESCR), ("object_id", SYS_OBJECT_ID), ("uptime", SYS_UPTIME),
          ("contact", SYS_CONTACT), ("location", SYS_LOCATION))
IF_DESCR = "1.3.6.1.2.1.2.2.1.2"
IF_OPER_STATUS = "1.3.6.1.2.1.2.2.1.8"
IF_IN_ERRORS = "1.3.6.1.2.1.2.2.1.14"
IF_NAME = "1.3.6.1.2.1.31.1.1.1.1"
IF_HIGH_SPEED = "1.3.6.1.2.1.31.1.1.1.15"
# Traffic: bytes in and out of each port. The 64-bit counters (ifHC*) where the switch has
# them; otherwise the 32-bit ones (which wrap in about 34 s at 1 Gb/s).
IF_HC_IN_OCTETS = "1.3.6.1.2.1.31.1.1.1.6"
IF_HC_OUT_OCTETS = "1.3.6.1.2.1.31.1.1.1.10"
IF_IN_OCTETS = "1.3.6.1.2.1.2.2.1.10"
IF_OUT_OCTETS = "1.3.6.1.2.1.2.2.1.16"
BRIDGE_ADDRESS = "1.3.6.1.2.1.17.1.1.0"
BRIDGE_NUM_PORTS = "1.3.6.1.2.1.17.1.2.0"  # dot1dBaseNumPorts: nonzero on a switch
BASE_PORT_IFINDEX = "1.3.6.1.2.1.17.1.4.1.2"
DOT1D_FDB_PORT = "1.3.6.1.2.1.17.4.3.1.2"
DOT1Q_FDB_PORT = "1.3.6.1.2.1.17.7.1.2.2.1.2"
# The ARP table: each address's MAC, for the hosts the switch (or router) has talked to. A
# router knows every host on the subnets it routes: the addresses of devices that this computer
# cannot see (another VLAN, across the router).
IP_NET_TO_MEDIA_PHYS = "1.3.6.1.2.1.4.22.1.2"  # index: ifIndex.a.b.c.d
IP_NET_TO_PHYSICAL_PHYS = "1.3.6.1.2.1.4.35.1.4"  # index: ifIndex.type.length.address
LLDP_LOC_CHASSIS_ID = "1.0.8802.1.1.2.1.3.2.0"
LLDP_LOC_PORT_ID = "1.0.8802.1.1.2.1.3.7.1.3"
LLDP_LOC_PORT_DESC = "1.0.8802.1.1.2.1.3.7.1.4"
LLDP_REM_CHASSIS_ID = "1.0.8802.1.1.2.1.4.1.1.5"
LLDP_REM_PORT_ID = "1.0.8802.1.1.2.1.4.1.1.7"
LLDP_REM_PORT_DESC = "1.0.8802.1.1.2.1.4.1.1.8"
LLDP_REM_SYS_NAME = "1.0.8802.1.1.2.1.4.1.1.9"
LLDP_REM_MAN_ADDR = "1.0.8802.1.1.2.1.4.2.1.3"


class SnmpError(Exception):
    """No answer, an SNMP error status, or a packet that cannot be decoded."""


class _NoAnswer(SnmpError):
    """No answer at all (another card may reach it)."""


# --- BER ---------------------------------------------------------------------------------

def _length(n):
    """A BER length: one byte below 128, else 0x80 + byte count followed by the bytes."""
    if n < 0x80:
        return bytes([n])
    raw = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(raw)]) + raw


def tlv(tag, value):
    """A BER tag-length-value."""
    return bytes([tag]) + _length(len(value)) + value


def encode_int(value, tag=INTEGER):
    """A BER integer (two's complement, shortest form, with room for the sign bit)."""
    length = max(1, (value.bit_length() + 8) // 8)
    return tlv(tag, value.to_bytes(length, "big", signed=True))


def encode_oid(oid):
    """A dotted OID as a BER OBJECT IDENTIFIER. The first two numbers share one byte
    (40 * a + b); the rest are base-128 with the top bit set on all but the last byte."""
    parts = [int(p) for p in oid.strip(".").split(".")]
    out = bytes([parts[0] * 40 + parts[1]])
    for p in parts[2:]:
        chunk = [p & 0x7F]
        p >>= 7
        while p:
            chunk.append(0x80 | (p & 0x7F))
            p >>= 7
        out += bytes(reversed(chunk))
    return tlv(OID, out)


def decode_tlv(data, offset=0):
    """(tag, value bytes, offset after) for the TLV at `offset`."""
    if offset + 2 > len(data):
        raise SnmpError("truncated BER")
    tag = data[offset]
    length = data[offset + 1]
    offset += 2
    # Long form: the low 7 bits give the number of length bytes that follow (up to 4 accepted).
    if length & 0x80:
        n = length & 0x7F
        if n == 0 or n > 4 or offset + n > len(data):
            raise SnmpError("bad BER length")
        length = int.from_bytes(data[offset:offset + n], "big")
        offset += n
    end = offset + length
    if end > len(data):
        raise SnmpError("BER value runs past the packet")
    return tag, data[offset:end], end


def decode_oid(raw):
    """A BER OBJECT IDENTIFIER as a dotted string (the reverse of encode_oid)."""
    if not raw:
        return ""
    parts = [raw[0] // 40, raw[0] % 40]
    value = 0
    for b in raw[1:]:
        value = (value << 7) | (b & 0x7F)
        if not b & 0x80:
            parts.append(value)
            value = 0
    return ".".join(str(p) for p in parts)


def decode_value(tag, raw):
    """A varbind's value as Python: int, bytes, dotted OID, IP string, or None for NULL and
    the "no such object / end of MIB" exceptions."""
    if tag == INTEGER:
        return int.from_bytes(raw, "big", signed=True)
    if tag in (COUNTER32, GAUGE32, TIMETICKS, COUNTER64):
        return int.from_bytes(raw, "big")
    if tag == OCTET_STRING:
        return bytes(raw)
    if tag == OID:
        return decode_oid(raw)
    if tag == IP_ADDRESS:
        return socket.inet_ntoa(raw) if len(raw) == 4 else raw
    if tag in (NULL, NO_SUCH_OBJECT, NO_SUCH_INSTANCE, END_OF_MIB_VIEW):
        return None
    return bytes(raw)


def build_pdu(pdu_type, request_id, oids, non_repeaters=0, max_repetitions=0):
    """A PDU of the given type. `oids`: the OIDs to read, or (OID, encoded value) pairs to set."""
    varbinds = b"".join(
        tlv(SEQUENCE, encode_oid(o[0]) + o[1]) if isinstance(o, tuple) else
        tlv(SEQUENCE, encode_oid(o) + tlv(NULL, b"")) for o in oids)
    if pdu_type == GETBULK:
        fields = encode_int(non_repeaters) + encode_int(max_repetitions)
    else:
        # error-status and error-index, zero in a request.
        fields = encode_int(0) + encode_int(0)
    return tlv(pdu_type, encode_int(request_id) + fields + tlv(SEQUENCE, varbinds))


def parse_pdu(pdu):
    """(request_id, error_status, [(oid, tag, value)]) of a PDU's body."""
    _, rid, o = decode_tlv(pdu, 0)
    _, err, o = decode_tlv(pdu, o)
    _, _, o = decode_tlv(pdu, o)
    _, varbinds, _ = decode_tlv(pdu, o)
    out = []
    o = 0
    while o < len(varbinds):
        # Each varbind is a SEQUENCE of an OID and a value.
        _, vb, o = decode_tlv(varbinds, o)
        _, oid_raw, vo = decode_tlv(vb, 0)
        vtag, vraw, _ = decode_tlv(vb, vo)
        out.append((decode_oid(oid_raw), vtag, decode_value(vtag, vraw)))
    return (int.from_bytes(rid, "big", signed=True), int.from_bytes(err, "big", signed=True),
            out)


def credential_name(credential):
    """A community or SNMPv3 user as it may be shown: the community, or "SNMPv3 user NAME"
    (never a password)."""
    return str(credential)


def build_request(community, pdu_type, request_id, oids, non_repeaters=0, max_repetitions=0):
    """An SNMPv2c message: version 1 (meaning v2c), community, and a PDU of the given type.
    `oids`: the OIDs to read, or (OID, encoded value) pairs to set."""
    pdu = build_pdu(pdu_type, request_id, oids, non_repeaters, max_repetitions)
    return tlv(SEQUENCE, encode_int(1) + tlv(OCTET_STRING, community.encode()) + pdu)


def parse_response(packet):
    """(request_id, error_status, [(oid, tag, value)])."""
    tag, message, _ = decode_tlv(packet)
    if tag != SEQUENCE:
        raise SnmpError("not an SNMP message")
    _, _, offset = decode_tlv(message, 0)  # version
    _, _, offset = decode_tlv(message, offset)  # community
    pdu_tag, pdu, _ = decode_tlv(message, offset)
    if pdu_tag != RESPONSE:
        raise SnmpError("not a response PDU")
    return parse_pdu(pdu)


class SnmpClient:
    """Communicates with one SNMP agent over UDP. `community`: an SNMPv2c community, or a
    usm.User for SNMPv3."""

    def __init__(self, host, community="public", port=161, timeout=1.5, retries=1):
        self.host = host
        self.community = community
        self.port = port
        self.timeout = timeout
        self.retries = retries
        self._request_id = 0x1A00
        self._engine = None

    @property
    def v3(self):
        return not isinstance(self.community, str)

    def _send(self, pdu_type, oids, **kw):
        """Send one request (retrying on timeout) and return the response's varbinds as
        [(oid, tag, value)]. Raises SnmpError on an error status or no answer."""
        if self.v3:
            return self._send_v3(pdu_type, oids, **kw)
        for card in netif.udp_cards(self.host):  # (each card on its subnet, in turn)
            sock = netif.udp_socket(self.host, self.timeout, card)
            try:
                for _ in range(self.retries + 1):
                    self._request_id = (self._request_id + 1) & 0x7FFFFFFF
                    rid = self._request_id
                    try:
                        sock.sendto(build_request(self.community, pdu_type, rid, oids, **kw),
                                    (self.host, self.port))
                        while True:
                            data, _ = sock.recvfrom(65535)
                            got_id, error, varbinds = parse_response(data)
                            if got_id == rid:
                                netif.remember_card(self.host, card and card[1])
                                if error:
                                    raise SnmpError("%s: SNMP error %d" % (self.host, error))
                                return varbinds
                    except (socket.timeout, OSError):  # (a refusal, on Windows: a reset)
                        continue
            finally:
                sock.close()
        raise SnmpError("%s: no SNMP answer with community %r" % (self.host, self.community))

    def _exchange(self, sock, message_for):
        """Send `message_for(msg_id)` (retrying on timeout) and return the parsed answer with
        the same message ID: (engine (id, boots, time), PDU tag, PDU body)."""
        from . import usm
        for _ in range(self.retries + 1):
            self._request_id = (self._request_id + 1) & 0x7FFFFFFF
            msg_id = self._request_id
            sock.sendto(message_for(msg_id), (self.host, self.port))
            try:
                while True:
                    data, _ = sock.recvfrom(65535)
                    got, engine, tag, pdu = usm.parse(self._engine, data)
                    if got == msg_id:
                        return engine, tag, pdu
            except (socket.timeout, ConnectionResetError):  # (a refusal, on Windows)
                continue
        raise _NoAnswer("%s: no SNMP answer for %s" % (self.host, self.community))

    def _send_v3(self, pdu_type, oids, **kw):
        """An SNMPv3 request: the engine is discovered first (once per client), and a request
        outside the engine's time window is sent again with its time."""
        error = None
        for card in netif.udp_cards(self.host):  # (each card on its subnet, in turn)
            sock = netif.udp_socket(self.host, self.timeout, card)
            try:
                varbinds = self._v3_on(sock, pdu_type, oids, **kw)
            except _NoAnswer as err:
                error = err
                continue
            finally:
                sock.close()
            netif.remember_card(self.host, card and card[1])
            return varbinds
        raise SnmpError(str(error))

    def _v3_on(self, sock, pdu_type, oids, **kw):
        """One SNMPv3 request over `sock`."""
        from . import usm
        if self._engine is None or not self._engine.engine_id:
            self._engine = usm.Engine(self.community)
            engine, _, _ = self._exchange(sock, lambda mid: usm.build(
                self._engine, mid, build_pdu(GET, mid, []), discovery=True))
            if not engine[0]:
                raise SnmpError("%s: SNMPv3 engine discovery failed" % self.host)
            self._engine.learn(*engine)
        for attempt in range(2):
            engine, tag, pdu = self._exchange(sock, lambda mid: usm.build(
                self._engine, mid, build_pdu(pdu_type, mid, oids, **kw)))
            if tag == usm.REPORT:
                reason = usm.report_reason(pdu)
                if reason == "not in time window" and attempt == 0:
                    self._engine.learn(*engine)
                    continue
                raise SnmpError("%s: SNMPv3 %s (%s)" % (self.host, reason, self.community))
            if tag != RESPONSE:
                raise SnmpError("not a response PDU")
            _, error, varbinds = parse_pdu(pdu)
            if error:
                raise SnmpError("%s: SNMP error %d" % (self.host, error))
            return varbinds
        raise SnmpError("%s: SNMPv3 not in time window" % self.host)

    def get(self, oid):
        """The value of one OID, or None."""
        varbinds = self._send(GET, [oid])
        return varbinds[0][2] if varbinds else None

    def set(self, oid, value, tag=INTEGER):
        """Write an integer (or Gauge32 / Unsigned32 with tag=GAUGE32). Requires the write
        community."""
        self._send(SET, [(oid, encode_int(value, tag))])

    def walk(self, base, max_rows=5000):
        """{suffix oid: value} for everything under `base`, read with GETBULK 25 rows at a
        time until the responses leave the subtree."""
        base = base.strip(".")
        prefix = base + "."
        rows = {}
        current = base
        while len(rows) < max_rows:
            varbinds = self._send(GETBULK, [current], non_repeaters=0, max_repetitions=25)
            if not varbinds:
                break
            done = False
            for oid, tag, value in varbinds:
                if tag == END_OF_MIB_VIEW or not oid.startswith(prefix):
                    done = True
                    break
                rows[oid[len(prefix):]] = value
                current = oid
            if done:
                break
        return rows


def probe(host, communities=("public",), timeout=0.6, port=161, system=None):
    """Whether `host` is a switch (or router) that answers SNMP: (the community or SNMPv3 user
    it answered, its name, its number of bridge ports), else None. Sends one small GET per
    community tried (an SNMPv3 user takes two: the engine discovery first). With `system`
    (a dict), the same GET also asks for the device's description (SYSTEM), filled in there
    with its name ({"name", "descr", "object_id", "uptime", "contact", "location"})."""
    oids = [SYS_NAME, BRIDGE_NUM_PORTS] + ([oid for _, oid in SYSTEM] if system is not None
                                           else [])
    for community in communities:
        client = SnmpClient(host, community, port=port, timeout=timeout, retries=0)
        try:
            try:
                varbinds = client._send(GET, oids)
            except SnmpError as err:
                if "SNMP error" not in str(err) or len(oids) == 2:
                    raise
                varbinds = client._send(GET, oids[:2])  # (an SNMPv1-like agent: as before)
        except SnmpError as err:
            if "SNMP error" in str(err):  # it answered but has no bridge table (SNMPv1-like)
                return community, "", 0
            continue
        except OSError:
            continue
        values = {oid: (tag, value) for oid, tag, value in varbinds}
        if system is not None:
            system.update(_system(values))
        tag, ports = values.get(BRIDGE_NUM_PORTS, (None, None))
        ports = ports if tag == INTEGER and isinstance(ports, int) else 0
        return community, _text(values.get(SYS_NAME, (None, None))[1]), ports
    return None


def _system(values):
    """A device's own description from SYSTEM's answers: text values, the uptime in seconds,
    its object ID ("1.3.6.1.4.1.1234.1"); only those it gave."""
    out = {"name": _text(values.get(SYS_NAME, (None, None))[1])}
    for key, oid in SYSTEM:
        tag, value = values.get(oid, (None, None))
        if value is None:
            continue
        if key == "uptime":
            out[key] = int(value) // 100 if isinstance(value, int) else None
        elif key == "object_id":
            out[key] = value if isinstance(value, str) else None
        elif isinstance(value, bytes):  # (a description can hold line breaks)
            out[key] = " ".join(value.decode("utf-8", "replace").replace("\x00", "").split())
        else:
            out[key] = str(value)
    return {k: v for k, v in out.items() if v not in (None, "")}


def find_switches(hosts, communities=("public",), gateways=(), workers=64, timeout=0.6,
                  port=161, systems=None):
    """The switches among `hosts`, found by querying each over SNMP: [(IP, community or
    SNMPv3 user)]. `communities`: what to try, or a function giving that for a host. A device
    with bridge ports is a switch; a default gateway that answers at all is also read (a
    router's ports carry the WAN). No setup is needed: switches with SNMP enabled are found
    automatically. `systems` (a dict): filled with {host: its description (probe's
    `system`)} for every host that answered, switch or not."""
    import concurrent.futures
    hosts = list(dict.fromkeys(list(gateways) + list(hosts)))
    found = []
    described = {h: {} for h in hosts} if systems is not None else {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        answers = dict(zip(hosts, pool.map(
            lambda h: probe(h, communities(h) if callable(communities) else communities,
                            timeout, port, described.get(h) if systems is not None else None),
            hosts)))
    if systems is not None:
        systems.update({h: d for h, d in described.items() if answers.get(h) and d})
    for host in hosts:
        answer = answers.get(host)
        if answer and (answer[2] > 0 or host in gateways):
            found.append((host, answer[0]))
    return found


# --- Switch tables ---------------------------------------------------------------------

def _text(value):
    """An SNMP value as text: printable strings unchanged, other bytes as hex pairs."""
    if isinstance(value, bytes):
        try:
            text = value.decode("utf-8")
            if text.isprintable():
                return text.rstrip("\x00")
        except UnicodeDecodeError:
            pass
        return ":".join("%02x" % b for b in value)
    return "" if value is None else str(value)


def _mac(value):
    """A 6-byte OCTET STRING as "aa:bb:...", else None."""
    if isinstance(value, bytes) and len(value) == 6:
        return ":".join("%02x" % b for b in value)
    return None


def _mac_from_suffix(suffix):
    """The MAC in an FDB row's index: its last six numbers (after the VLAN, for Q-BRIDGE)."""
    parts = suffix.split(".")[-6:]
    if len(parts) != 6:
        return None
    return ":".join("%02x" % int(p) for p in parts)


def read_octets(client):
    """Each port's byte counters: ({ifIndex: (in, out)}, counter bits: 64 or 32)."""
    for in_oid, out_oid, bits in ((IF_HC_IN_OCTETS, IF_HC_OUT_OCTETS, 64),
                                  (IF_IN_OCTETS, IF_OUT_OCTETS, 32)):
        try:
            ins, outs = client.walk(in_oid), client.walk(out_oid)
        except SnmpError:
            continue
        ports = {int(i): (ins[i], outs[i]) for i in ins
                 if i.isdigit() and i in outs and isinstance(ins[i], int) and
                 isinstance(outs[i], int)}
        if ports:
            return ports, bits
    return {}, 64


def read_switch(client, log=None):
    """Read one switch.

    Returns a dict: name, descr, mac, ports {ifIndex: {...}}, fdb {mac: ifIndex}, lldp
    [{local_if, chassis, port, sys_name, addresses}], and arp {IP: MAC}.
    """

    def safe_walk(oid):
        """Walk a table, or return {} (and log the error) if the switch does not provide it."""
        try:
            return client.walk(oid)
        except SnmpError as err:
            if log:
                log(str(err))
            return {}

    name = _text(client.get(SYS_NAME))  # raises if the switch does not answer at all
    switch = {"ip": client.host, "name": name or client.host, "descr": "", "mac": None,
              "ports": {}, "fdb": {}, "lldp": []}
    try:
        switch["descr"] = _text(client.get(SYS_DESCR))
        switch["mac"] = _mac(client.get(BRIDGE_ADDRESS))
    except SnmpError:
        pass
    if not switch["mac"]:
        try:
            switch["mac"] = _mac(client.get(LLDP_LOC_CHASSIS_ID))
        except SnmpError:
            pass

    names = safe_walk(IF_NAME) or safe_walk(IF_DESCR)
    speeds = safe_walk(IF_HIGH_SPEED)
    status = safe_walk(IF_OPER_STATUS)
    errors = safe_walk(IF_IN_ERRORS)
    for index, value in names.items():
        if not index.isdigit():
            continue
        switch["ports"][int(index)] = {
            "name": _text(value),
            "speed": speeds.get(index),  # Mb/s
            "up": status.get(index) == 1,
            "in_errors": errors.get(index),
        }

    # The MAC table names bridge ports; translate them to ifIndex so they match the ports.
    bridge_to_if = {int(k): v for k, v in safe_walk(BASE_PORT_IFINDEX).items() if k.isdigit()}
    fdb = safe_walk(DOT1Q_FDB_PORT)
    by_vlan = bool(fdb)  # (Q-BRIDGE: indexed by the VLAN each MAC was learned on, then the MAC)
    fdb = fdb or safe_walk(DOT1D_FDB_PORT)
    for suffix, bridge_port in fdb.items():
        mac = _mac_from_suffix(suffix)
        if mac and bridge_port:
            switch["fdb"][mac] = bridge_to_if.get(bridge_port, bridge_port)
            parts = suffix.split(".")
            if by_vlan and len(parts) == 7 and parts[0].isdigit():
                switch.setdefault("fdb_vlan", {})[mac] = int(parts[0])

    # LLDP local port numbers are often the ifIndex; when they are not, match by port name.
    loc_ports = safe_walk(LLDP_LOC_PORT_ID)
    loc_desc = safe_walk(LLDP_LOC_PORT_DESC)
    by_name = {p["name"]: i for i, p in switch["ports"].items()}

    def local_if(port_num):
        """The ifIndex for an LLDP local port number."""
        for table in (loc_ports, loc_desc):
            label = _text(table.get(str(port_num)))
            if label in by_name:
                return by_name[label]
        return port_num

    chassis = safe_walk(LLDP_REM_CHASSIS_ID)
    rem_port = safe_walk(LLDP_REM_PORT_ID)
    rem_desc = safe_walk(LLDP_REM_PORT_DESC)
    rem_name = safe_walk(LLDP_REM_SYS_NAME)
    man_addr = safe_walk(LLDP_REM_MAN_ADDR)
    for suffix, value in chassis.items():
        parts = suffix.split(".")  # timeMark.localPortNum.index
        if len(parts) != 3:
            continue
        addresses = []
        for key in man_addr:
            # index: timeMark.localPortNum.index.addrSubtype.addrLen.addr...
            # addrSubtype 1 is IPv4: the address is the last four numbers.
            kp = key.split(".")
            if kp[:3] == parts and len(kp) >= 9 and kp[3] == "1":
                addresses.append(".".join(kp[-4:]))
        switch["lldp"].append({
            "local_if": local_if(int(parts[1])),
            "chassis": _mac(value) or _text(value),
            "port": _text(rem_port.get(suffix)) or _text(rem_desc.get(suffix)),
            "sys_name": _text(rem_name.get(suffix)),
            "addresses": addresses,
        })
    switch["arp"] = read_arp(safe_walk)
    switchconfig.read(client, switch, bridge_to_if, safe_walk)
    return switch


def read_arp(walk):
    """A switch's or router's ARP table, {IPv4 address: MAC}, from the standard table, or the
    newer one (IPv4 entries) where the device has only that. `walk(oid)`: a table, or {}."""
    out = {}
    for suffix, value in walk(IP_NET_TO_MEDIA_PHYS).items():
        parts = suffix.split(".")
        if len(parts) == 5:
            out[".".join(parts[1:])] = _mac(value)
    if not out:
        for suffix, value in walk(IP_NET_TO_PHYSICAL_PHYS).items():
            parts = suffix.split(".")
            if len(parts) == 7 and parts[1] == "1" and parts[2] == "4":
                out[".".join(parts[3:])] = _mac(value)
    # Not a host: no MAC, all zeros, broadcast or multicast.
    return {ip: mac for ip, mac in out.items()
            if mac and mac != "00:00:00:00:00:00" and not int(mac[:2], 16) & 1}


def walk_text(host, community="public", base="1.3.6.1", port=161, timeout=2.0, client=None,
              max_rows=5000):
    """Every OID a device answers under `base`, one line each: "OID = value" (text as text,
    other bytes as hex): python -m dante_mapper.snmp ADDRESS [COMMUNITY] --walk [BASE]."""
    client = client or SnmpClient(host, community, port=port, timeout=timeout)
    rows = client.walk(base, max_rows=max_rows)

    def key(suffix):
        return [int(p) for p in suffix.split(".") if p.isdigit()]
    out = []
    for suffix in sorted(rows, key=key):
        value = rows[suffix]
        text = " ".join(value.decode("utf-8", "replace").split()) if isinstance(value, bytes) \
            and value.decode("utf-8", "replace").isprintable() else \
            _text(value) if isinstance(value, bytes) else str(value)
        out.append("%s.%s = %s" % (base, suffix, text))
    return out


if __name__ == "__main__":
    import sys
    args = [a for a in sys.argv[1:] if a != "--walk"]
    if "--walk" not in sys.argv[1:] or not 1 <= len(args) <= 3:
        print("List every value a device answers over SNMP (SNMPv2c):\n"
              "  python -m dante_mapper.snmp ADDRESS [COMMUNITY] --walk [BASE]\n"
              "COMMUNITY: its read community (default public); BASE: where to start (default\n"
              "1.3.6.1, everything; 1.3.6.1.4.1 for the maker's own values).")
        sys.exit(2)
    try:
        lines = walk_text(args[0], args[1] if len(args) > 1 else "public",
                          args[2] if len(args) > 2 else "1.3.6.1")
    except (SnmpError, OSError) as err:
        print(err if str(err).startswith(args[0]) else "%s: %s" % (args[0], err))
        sys.exit(1)
    print("\n".join(lines) or "No answer under that OID.")
    print("%d values" % len(lines))
