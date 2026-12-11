"""A switch's configuration, read over SNMP: the settings that matter on an audio network.

Standard MIBs, for any managed switch:

    SNMPv2-MIB       sysUpTime, sysContact, sysLocation
    ENTITY-MIB       firmware version
    IF-MIB           port descriptions (ifAlias), admin state, MTU, outbound frames dropped
    EtherLike-MIB    duplex
    Q-BRIDGE-MIB     VLANs: names, member ports tagged and untagged, each port's native VLAN
    POWER-ETHERNET   PoE: each port's state, and the switch's power budget and consumption
    IEEE8023-LAG     which ports are aggregated together
    IF-MIB           (Statistics) each port's unicast, multicast and broadcast packets in and
                     out, discards and errors
    HOST-RESOURCES   (Health) CPU load
    ENTITY-MIB       (Health) each SFP module's type and wavelength, hence its color
    ENTITY-SENSOR    (Health) temperatures, fans, SFP optics' transmit and receive power,
                     voltages, as the switch names them

Netgear's FASTPATH MIBs (M4250, M4300 and other Netgear managed switches): (Health) the
CPU use and, where ENTITY-SENSOR gives none, temperatures, fans and power supplies
(NETGEAR-BOXSERVICES-PRIVATE-MIB, 1.3.6.1.4.1.4526.10.43.1); and from enterprise
1.3.6.1.4.1.4526.10.1 (fastPathSwitching in NETGEAR-SWITCHING-MIB):

    model and firmware (agentInventory), per-port flow control and auto-negotiation
    (agentPortConfigTable), ports the switch has shut down and why (agentPortDDisable*: BPDU
    guard, storm control...), loops detected (agentKeepalivePortTable), Energy Efficient
    Ethernet per port (agentGreenEeeMode, in NETGEAR-GREENETHERNET-PRIVATE-MIB), the QoS trust
    mode per port (agentCosMapIntfTrustMode, in NETGEAR-QOS-COS-MIB), and IGMP snooping and the
    snooping querier, globally and per VLAN (agentSwitchSnooping*,
    agentSwitchSnoopingQuerier*): including which switch is the querier on each VLAN and the
    address of the querier that the switch receives.

Everything is read-only. If a switch does not support a table, that part is omitted.
"""

import re
import socket

# Standard MIB OIDs (those ending in .0 are single values; the others are table columns).
SYS_UPTIME = "1.3.6.1.2.1.1.3.0"
SYS_CONTACT = "1.3.6.1.2.1.1.4.0"
SYS_LOCATION = "1.3.6.1.2.1.1.6.0"
SYS_OBJECT_ID = "1.3.6.1.2.1.1.2.0"
ENT_SOFTWARE_REV = "1.3.6.1.2.1.47.1.1.1.1.10"
ENT_MODEL_NAME = "1.3.6.1.2.1.47.1.1.1.1.13"
IF_MTU = "1.3.6.1.2.1.2.2.1.4"
IF_ADMIN_STATUS = "1.3.6.1.2.1.2.2.1.7"
IF_OUT_DISCARDS = "1.3.6.1.2.1.2.2.1.19"
IF_ALIAS = "1.3.6.1.2.1.31.1.1.1.18"
DOT3_DUPLEX = "1.3.6.1.2.1.10.7.2.1.19"  # unknown(1) halfDuplex(2) fullDuplex(3)
VLAN_STATIC_NAME = "1.3.6.1.2.1.17.7.1.4.3.1.1"
VLAN_STATIC_EGRESS = "1.3.6.1.2.1.17.7.1.4.3.1.2"
VLAN_STATIC_UNTAGGED = "1.3.6.1.2.1.17.7.1.4.3.1.4"
PORT_PVID = "1.3.6.1.2.1.17.7.1.4.5.1.1"
PSE_PORT_ADMIN = "1.3.6.1.2.1.105.1.1.1.3"  # true(1) false(2)
PSE_PORT_STATUS = "1.3.6.1.2.1.105.1.1.1.6"
PSE_MAIN_POWER = "1.3.6.1.2.1.105.1.3.1.1.2"  # watts
PSE_MAIN_CONSUMPTION = "1.3.6.1.2.1.105.1.3.1.1.4"  # watts
LAG_ATTACHED_AGG = "1.2.840.10006.300.43.1.2.1.1.13"
# Statistics: packets by kind (64-bit counters), discards and errors.
STAT_TABLES = (
    ("in_ucast", "1.3.6.1.2.1.31.1.1.1.7"), ("in_mcast", "1.3.6.1.2.1.31.1.1.1.8"),
    ("in_bcast", "1.3.6.1.2.1.31.1.1.1.9"), ("out_ucast", "1.3.6.1.2.1.31.1.1.1.11"),
    ("out_mcast", "1.3.6.1.2.1.31.1.1.1.12"), ("out_bcast", "1.3.6.1.2.1.31.1.1.1.13"),
    ("in_discards", "1.3.6.1.2.1.2.2.1.13"), ("out_errors", "1.3.6.1.2.1.2.2.1.20"),
    # The kinds of errors (EtherLike-MIB dot3StatsTable, indexed by ifIndex).
    ("alignment_errors", "1.3.6.1.2.1.10.7.2.1.2"), ("fcs_errors", "1.3.6.1.2.1.10.7.2.1.3"),
    ("late_collisions", "1.3.6.1.2.1.10.7.2.1.8"),
    ("excessive_collisions", "1.3.6.1.2.1.10.7.2.1.9"),
    ("mac_tx_errors", "1.3.6.1.2.1.10.7.2.1.10"), ("frame_too_long", "1.3.6.1.2.1.10.7.2.1.13"),
    ("mac_rx_errors", "1.3.6.1.2.1.10.7.2.1.16"), ("symbol_errors", "1.3.6.1.2.1.10.7.2.1.18"),
)
HR_PROCESSOR_LOAD = "1.3.6.1.2.1.25.3.3.1.2"  # % per processor
ENT_PHYSICAL_NAME = "1.3.6.1.2.1.47.1.1.1.1.7"
ENT_PHYSICAL_DESCR = "1.3.6.1.2.1.47.1.1.1.1.2"
SENSOR_TYPE = "1.3.6.1.2.1.99.1.1.1.1"  # celsius(8) rpm(10) voltsDC(4) watts(6) …
SENSOR_SCALE = "1.3.6.1.2.1.99.1.1.1.2"  # milli(8) units(9) kilo(10) …
SENSOR_PRECISION = "1.3.6.1.2.1.99.1.1.1.3"
SENSOR_VALUE = "1.3.6.1.2.1.99.1.1.1.4"
SENSOR_STATUS = "1.3.6.1.2.1.99.1.1.1.5"  # ok(1) unavailable(2) nonoperational(3)
SENSOR_UNITS = "1.3.6.1.2.1.99.1.1.1.6"  # as the switch writes them: "dBm", "C", …
SENSOR_KINDS = {8: ("temperature", "°C"), 10: ("fan", "rpm"), 3: ("voltage", "V AC"),
                4: ("voltage", "V"), 5: ("current", "A"), 6: ("power", "W")}

# Netgear's enterprise subtree (sysObjectID starts with it on a Netgear switch).
NETGEAR = "1.3.6.1.4.1.4526"
NG = "1.3.6.1.4.1.4526.10.1"  # fastPathSwitching
NG_MODEL = NG + ".1.1.3.0"  # agentInventoryMachineModel
NG_SOFTWARE = NG + ".1.1.13.0"  # agentInventorySoftwareVersion
NG_PORT_AUTONEG = NG + ".2.13.1.13"  # by bridge port: enable(1) disable(2)
NG_PORT_FLOW_CONTROL = NG + ".2.13.1.14"  # symmetric(1) asymmetric(2) disable(3)
NG_DDISABLE_REASON = NG + ".2.13.1.46"  # by bridge port: why the switch shut the port
NG_DDISABLE_COMPONENTS = NG + ".2.13.1.42"  # by bridge port: what shut it ("" if none)
NG_LOOP = NG + ".2.31.1.2"  # by ifIndex: loop detected yes(1) no(2)
NG_LOOP_COUNT = NG + ".2.31.1.3"  # by ifIndex
SHUT_DOWN_REASON = {1: "UDLD", 3: "BPDU guard", 4: "BPDU storm", 5: "DHCP snooping",
                    6: "ARP inspection", 7: "broadcast storm control",
                    8: "multicast storm control", 9: "unicast storm control",
                    13: "port MAC locking", 14: "DoS protection", 15: "link flap",
                    16: "spanning tree"}
NG_CPU = NG + ".1.4.9.0"  # agentSwitchCpuProcessTotalUtilization: "5 Secs ( 6.32%) 60 Secs …"
# NETGEAR-BOXSERVICES-PRIVATE-MIB: temperatures, fans and power supplies, by unit.index.
NG_BOX = "1.3.6.1.4.1.4526.10.43.1"
NG_TEMP_STATE = NG_BOX + ".8.1.4"  # low(0) normal(1) warning(2) critical(3) shutdown(4) …
NG_TEMP_VALUE = NG_BOX + ".8.1.5"  # °C
NG_FAN_STATE = NG_BOX + ".6.1.3"  # notpresent(1) operational(2) failed(3) … (ITEM_STATE)
NG_FAN_SPEED = NG_BOX + ".6.1.4"  # RPM, as text
NG_PSU_STATE = NG_BOX + ".7.1.3"  # as the fans' (ITEM_STATE)
# (state shown, severity: None for fine)
TEMP_STATE = {0: ("Low", "warning"), 1: ("OK", None), 2: ("Warning", "warning"),
              3: ("Critical", "error"), 4: ("Shutdown", "error"),
              6: ("Not working", "warning")}  # (5: not present, left out)
ITEM_STATE = {2: ("OK", None), 3: ("Failed", "error"), 4: ("Starting", None),
              5: ("No power", "warning"), 6: ("Not powering", "warning"),
              7: ("Incompatible", "warning")}  # (1: not present, left out)
NG_EEE = "1.3.6.1.4.1.4526.10.55.1.1.1.9"  # by ifIndex: disable(0) enable(1) n/a(2)
NG_TRUST = "1.3.6.1.4.1.4526.10.3.3.1.3.1.2"  # by ifIndex (0: global)
TRUST = {1: "untrusted", 2: "802.1p", 3: "IP precedence", 4: "DSCP", 5: "MPLS EXP"}
# DIFFSERV-MIB diffServDataPathStart, by ifIndex.direction (1: inbound): a service policy
# attached to the port (zeroDotZero: none). A policy can classify by DSCP whatever QoS trust is.
DS_DATAPATH_START = "1.3.6.1.2.1.97.1.1.1.1.2"
IGMP = 1  # the snooping tables' protocol index: 1 = IPv4 (IGMP), 2 = IPv6 (MLD)
NG_SNOOPING = NG + ".2.8.6.1.1.2.%d" % IGMP  # enable(1) disable(2)
NG_PROXY_QUERIER = NG + ".2.8.6.1.1.5.%d" % IGMP  # enable(1) disable(2)
NG_QUERIER = NG + ".2.8.20.1.1.1.%d" % IGMP  # enable(1) disable(2)
NG_QUERIER_VERSION = NG + ".2.8.20.1.1.2.%d" % IGMP
NG_QUERIER_ADDRESS = NG + ".2.8.20.1.1.3.%d" % IGMP
NG_VLAN_SNOOPING = NG + ".2.8.8.1.1.1"  # by vlan.protocol: disable(0) enable(1)
NG_VLAN_FAST_LEAVE = NG + ".2.8.8.1.1.4"  # disable(0) enable(1)
NG_VLAN_REPORT_SUPP = NG + ".2.8.8.1.1.6"  # disable(0) enable(1)
NG_QV_ADMIN = NG + ".2.8.20.2.1.1"  # by vlan.protocol: disable(0) enable(1)
NG_QV_STATE = NG + ".2.8.20.2.1.2"  # disabled(0) querier(1) non-querier(2)
NG_QV_ADDRESS = NG + ".2.8.20.2.1.4"
NG_QV_VERSION = NG + ".2.8.20.2.1.5"
NG_QV_LAST_ADDRESS = NG + ".2.8.20.2.1.7"
NG_QV_LAST_VERSION = NG + ".2.8.20.2.1.8"

# pethPsePortDetectionStatus values (6 is otherFault).
PSE_STATUS = {1: "disabled", 2: "searching", 3: "delivering power", 4: "fault", 5: "test",
              6: "fault"}
QUERIER_STATE = {0: "off", 1: "querier", 2: "non-querier"}
FLOW_CONTROL = {1: "on", 2: "on (asymmetric)", 3: "off"}


def port_list(value, bridge_to_if):
    """The ifIndexes in a Q-BRIDGE PortList: a bitmap of bridge ports, in which port 1 is the
    first byte's top bit."""
    if not isinstance(value, (bytes, bytearray)):
        return []
    found = []
    for i, byte in enumerate(value):
        for bit in range(8):
            if byte & (0x80 >> bit):
                bridge_port = i * 8 + bit + 1
                found.append(bridge_to_if.get(bridge_port, bridge_port))
    return sorted(found)


def address(value):
    """An InetAddress (4 bytes for IPv4) as text, or None for none / 0.0.0.0."""
    if isinstance(value, (bytes, bytearray)) and len(value) == 4:
        text = socket.inet_ntoa(bytes(value))
        return None if text == "0.0.0.0" else text
    if isinstance(value, str) and value and value != "0.0.0.0":
        return value
    return None


def _text(value):
    """An SNMP value as trimmed text ("" for None)."""
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace").strip("\x00 ").strip()
    return "" if value is None else str(value)


# The color of an SFP module's latch, from the wavelength it transmits on: single-mode 1310 nm
# blue and 1550 nm yellow (a bidirectional pair is one of each: 1310 nm out on one end, 1490 or
# 1550 nm on the other); multimode 850 nm black; CWDM modules their own color per wavelength.
CWDM_COLORS = {1470: "gray", 1490: "violet", 1510: "blue", 1530: "green", 1550: "yellow",
               1570: "orange", 1590: "red", 1610: "brown"}
OPTIC_WORDS = re.compile(r"SFP|XFP|QSFP|GBIC|TRANSCEIVER|\bBX|\d{3,4} ?NM|\b(?:1000|10G)BASE-"
                         r"|\b(?:SX|LX|LH|ZX|SR|LR|ER)\b")


def optic(text):
    """What an SFP module's description says about it ("1000BASE-BX10-U SFP 1310nm"):
    {"wavelength": nm it transmits on, "fiber": "single-mode" / "multimode", "color",
    "bidi": True for a one-fiber bidirectional module}, or None if `text` names no optic or no
    wavelength can be told from it."""
    up = (text or "").upper()
    if not OPTIC_WORDS.search(up):
        return None
    bidi = bool(re.search(r"\bBX|BIDI|\bTX ?\d{4}", up))
    tx = re.search(r"\bTX ?[:=]? ?(\d{4})", up)
    nm = re.search(r"(\d{3,4}) ?NM", up)
    if tx:
        wavelength = int(tx.group(1))
    elif re.search(r"\bBX\d*-?U\b", up):
        wavelength = 1310  # upstream end: sends 1310 nm
    elif re.search(r"\bBX\d*-?D\b", up):
        wavelength = int(nm.group(1)) if nm and nm.group(1) != "1310" else 1550
    elif nm:
        wavelength = int(nm.group(1))
    elif re.search(r"\b(?:SX|SR)\b", up):
        wavelength = 850
    elif re.search(r"\b(?:LX|LH|LR)\b", up):
        wavelength = 1310
    elif re.search(r"\b(?:ZX|ER)\b", up):
        wavelength = 1550
    else:
        return None
    if wavelength < 1000:
        fiber, color = "multimode", "black"
    elif "CWDM" in up and wavelength in CWDM_COLORS:
        fiber, color = "single-mode", CWDM_COLORS[wavelength]
    else:
        fiber, color = "single-mode", "blue" if wavelength < 1400 else "yellow"
    return {"wavelength": wavelength, "fiber": fiber, "color": color, "bidi": bidi}


def sensor(kind_code, scale, precision, value, units="", name=""):
    """One ENTITY-SENSOR reading as {"kind", "value", "unit"}: the value scaled and in the
    unit in which it is read. An optic's light level (named Rx / Tx power, or in dBm) is
    "optic_rx" / "optic_tx" in dBm (converted from milliwatts if necessary)."""
    import math
    if not isinstance(value, int):
        return None
    # EntitySensorDataScale steps by 10^3 with units(9) as 10^0, so the multiplier is
    # 10^(3 * scale - 27); precision is how many decimal places the integer value holds.
    number = value * 10.0 ** ((scale or 9) * 3 - 27) / 10.0 ** (precision or 0)
    kind, unit = SENSOR_KINDS.get(kind_code, ("other", units or ""))
    label = (name + " " + units).lower()
    if "dbm" in label or ("power" in label and ("rx" in label or "tx" in label)):
        kind = "optic_tx" if "tx" in label else "optic_rx"
        if "dbm" not in units.lower():  # watts (in milli or micro): to dBm
            number = 10 * math.log10(number * 1000) if number > 0 else -40.0
        unit = "dBm"
    return {"kind": kind, "value": round(number, 2), "unit": unit}


def netgear_cpu(text):
    """The CPU use in % from agentSwitchCpuProcessTotalUtilization ("5 Secs ( 6.3209%)
    60 Secs ( 5.6466%) 300 Secs ( 5.5590%)"): the 60 s average, else the first; None if
    none."""
    text = _text(text) or ""
    found = re.search(r"60 Secs \(\s*([\d.]+)%", text) or re.search(r"([\d.]+)%", text)
    return round(float(found.group(1))) if found else None


def _netgear_health(health, get, safe_walk):
    """A Netgear switch's CPU, temperatures, fans and power supplies from its own MIBs, where
    the standard ones (HOST-RESOURCES, ENTITY-SENSOR) give none."""
    if health.get("cpu") is None:
        cpu = netgear_cpu(get(NG_CPU))
        if cpu is not None:
            health["cpu"] = cpu
    if health.get("sensors"):
        return

    def rows(table):
        """{(unit, index): value} from a walked table indexed unit.index."""
        out = {}
        for suffix, value in safe_walk(table).items():
            parts = suffix.split(".")
            if len(parts) == 2 and all(p.isdigit() for p in parts):
                out[(int(parts[0]), int(parts[1]))] = value
        return out

    sensors = []
    temps, states = rows(NG_TEMP_VALUE), rows(NG_TEMP_STATE)
    fans, fan_states = rows(NG_FAN_SPEED), rows(NG_FAN_STATE)
    psus = rows(NG_PSU_STATE)
    units = {k[0] for k in list(temps) + list(fan_states) + list(psus)}

    def name(kind, key, keys):
        """"Temperature 1", by order within its unit; "Unit 2 Temperature 1" in a stack."""
        number = sorted(k for k in keys if k[0] == key[0]).index(key) + 1
        return ("Unit %d " % key[0] if len(units) > 1 else "") + "%s %d" % (kind, number)

    shown = [k for k in sorted(temps) if states.get(k) != 5 and isinstance(temps[k], int)]
    for key in shown:
        state, severity = TEMP_STATE.get(states.get(key), ("OK", None))
        sensors.append({"kind": "temperature", "value": float(temps[key]), "unit": "°C",
                        "name": name("Temperature", key, shown), "ok": severity is None,
                        "state": state, "severity": severity})
    shown = [k for k in sorted(fan_states) if fan_states[k] in ITEM_STATE]
    for key in shown:
        state, severity = ITEM_STATE[fan_states[key]]
        speed = re.search(r"\d+", _text(fans.get(key)) or "")
        reading = {"kind": "fan", "value": int(speed.group(0)) if speed else None,
                   "unit": "rpm", "name": name("Fan", key, shown), "ok": severity is None,
                   "state": state, "severity": severity}
        if reading["value"] is None:
            reading["text"] = ""
        sensors.append(reading)
    shown = [k for k in sorted(psus) if psus[k] in ITEM_STATE]
    for key in shown:
        state, severity = ITEM_STATE[psus[key]]
        sensors.append({"kind": "power_supply", "value": None, "unit": "", "text": "",
                        "name": name("Power Supply", key, shown), "ok": severity is None,
                        "state": state, "severity": severity})
    if sensors:
        health["sensors"] = sensors


def _uptime(ticks):
    """sysUpTime (hundredths of a second) as "3d 4h 5m", or "4h 5m" under a day."""
    if not isinstance(ticks, int):
        return None
    seconds = ticks // 100
    days, seconds = divmod(seconds, 86400)
    hours, seconds = divmod(seconds, 3600)
    return "%dd %dh %dm" % (days, hours, seconds // 60) if days else \
        "%dh %dm" % (hours, seconds // 60)


def read(client, switch, bridge_to_if, safe_walk):
    """Add the configuration to a switch read by snmp.read_switch: an "info", "igmp", "poe"
    and "vlans" entry, and per-port settings in switch["ports"]."""

    def get(oid):
        """One value, or None if the switch does not provide it."""
        try:
            return client.get(oid)
        except Exception:  # SnmpError or a timeout: a part this switch does not support
            return None

    def by_index(table):
        """A walked table keyed by integer index (rows with compound indexes are omitted)."""
        return {int(k): v for k, v in table.items() if k.isdigit()}

    ticks = get(SYS_UPTIME)
    info = {"uptime": _uptime(ticks), "uptime_s": ticks // 100 if isinstance(ticks, int)
            else None, "location": _text(get(SYS_LOCATION)),
            "contact": _text(get(SYS_CONTACT)), "vendor": None, "model": "", "firmware": ""}
    object_id = get(SYS_OBJECT_ID)
    model = get(NG_MODEL)
    # A Netgear FASTPATH switch: identified by its sysObjectID, or by an answer to the model OID.
    netgear = (isinstance(object_id, str) and object_id.startswith(NETGEAR)) or bool(model)
    if netgear:
        info["vendor"] = "Netgear"
        info["model"] = _text(model)
        info["firmware"] = _text(get(NG_SOFTWARE))
    if not info["firmware"]:
        revs = [_text(v) for v in safe_walk(ENT_SOFTWARE_REV).values() if _text(v)]
        info["firmware"] = revs[0] if revs else ""
    if not info["model"]:
        models = [_text(v) for v in safe_walk(ENT_MODEL_NAME).values() if _text(v)]
        info["model"] = models[0] if models else ""
    switch["info"] = info

    # Port tables indexed by ifIndex: (field, table, how to convert the raw value).
    ports = switch["ports"]
    for field, table, convert in (
            ("alias", IF_ALIAS, _text), ("mtu", IF_MTU, None),
            ("admin_up", IF_ADMIN_STATUS, lambda v: v == 1),
            ("out_discards", IF_OUT_DISCARDS, None),
            ("duplex", DOT3_DUPLEX, lambda v: {2: "half", 3: "full"}.get(v)),
            ("lag", LAG_ATTACHED_AGG, lambda v: v or None),
            ("eee", NG_EEE if netgear else None, {0: False, 1: True}.get),
            ("qos_trust", NG_TRUST if netgear else None, TRUST.get),
            ("loop", NG_LOOP if netgear else None, lambda v: v == 1),
            ("loop_count", NG_LOOP_COUNT if netgear else None, None)):
        if not table:
            continue
        for index, value in by_index(safe_walk(table)).items():
            if index in ports:
                ports[index][field] = convert(value) if convert else value
    for key, start in safe_walk(DS_DATAPATH_START).items():
        index, _, direction = str(key).partition(".")
        if direction == "1" and index.isdigit() and int(index) in ports and \
                start and str(start).strip(".") not in ("0.0", "0"):
            ports[int(index)]["policy_in"] = True
    for index, port in ports.items():
        if port.get("lag") == index or port.get("lag") not in ports:
            port.pop("lag", None)  # not in a LAG (some switches report the port itself)
    # Port tables indexed by bridge port.
    for field, table, convert in (
            ("pvid", PORT_PVID, None),
            ("flow_control", NG_PORT_FLOW_CONTROL if netgear else None, FLOW_CONTROL.get),
            ("autoneg", NG_PORT_AUTONEG if netgear else None, lambda v: v == 1),
            ("_shut_by", NG_DDISABLE_COMPONENTS if netgear else None, _text),
            ("_shut_reason", NG_DDISABLE_REASON if netgear else None, None)):
        if not table:
            continue
        for bridge_port, value in by_index(safe_walk(table)).items():
            index = bridge_to_if.get(bridge_port, bridge_port)
            if index in ports:
                ports[index][field] = convert(value) if convert else value

    # A port the switch has shut down (D-Disable): by its components, with the reason.
    for port in ports.values():
        by, reason = port.pop("_shut_by", ""), port.pop("_shut_reason", None)
        if by:
            port["shut_down"] = SHUT_DOWN_REASON.get(reason) or by

    # VLANs.
    vlans = {}
    names = by_index(safe_walk(VLAN_STATIC_NAME))
    egress = by_index(safe_walk(VLAN_STATIC_EGRESS))
    untagged = by_index(safe_walk(VLAN_STATIC_UNTAGGED))
    for vid in sorted(set(names) | set(egress)):
        members = port_list(egress.get(vid), bridge_to_if)
        plain = port_list(untagged.get(vid), bridge_to_if)
        vlans[vid] = {"name": _text(names.get(vid)), "untagged": plain,
                      "tagged": [p for p in members if p not in plain]}
    if vlans:
        for index, port in ports.items():
            port["untagged"] = [v for v, data in sorted(vlans.items())
                                if index in data["untagged"]]
            port["tagged"] = [v for v, data in sorted(vlans.items()) if index in data["tagged"]]

    # IGMP snooping and the querier (Netgear).
    if netgear:
        snooping = get(NG_SNOOPING)
        querier = get(NG_QUERIER)
        if snooping is not None or querier is not None:
            switch["igmp"] = {
                "snooping": snooping == 1, "proxy_querier": get(NG_PROXY_QUERIER) == 1,
                "querier": querier == 1, "querier_version": get(NG_QUERIER_VERSION),
                "querier_address": address(get(NG_QUERIER_ADDRESS)),
            }

            def per_vlan(table):
                """{vlan: value} from a table indexed vlan.protocol, IPv4 rows only."""
                out = {}
                for suffix, value in safe_walk(table).items():
                    parts = suffix.split(".")
                    if len(parts) == 2 and parts[1] == str(IGMP) and parts[0].isdigit():
                        out[int(parts[0])] = value
                return out

            tables = {key: per_vlan(oid) for key, oid in (
                ("snooping", NG_VLAN_SNOOPING), ("fast_leave", NG_VLAN_FAST_LEAVE),
                ("report_suppression", NG_VLAN_REPORT_SUPP), ("querier", NG_QV_ADMIN),
                ("querier_state", NG_QV_STATE), ("querier_address", NG_QV_ADDRESS),
                ("querier_version", NG_QV_VERSION), ("last_querier", NG_QV_LAST_ADDRESS),
                ("last_querier_version", NG_QV_LAST_VERSION))}
            for vid in set().union(*[set(t) for t in tables.values()]):
                v = vlans.setdefault(vid, {"name": "", "untagged": [], "tagged": []})
                v["igmp"] = {
                    "snooping": tables["snooping"].get(vid) == 1,
                    "fast_leave": tables["fast_leave"].get(vid) == 1,
                    "report_suppression": tables["report_suppression"].get(vid) == 1,
                    "querier": tables["querier"].get(vid) == 1,
                    "querier_state": QUERIER_STATE.get(tables["querier_state"].get(vid)),
                    "querier_address": address(tables["querier_address"].get(vid)),
                    "querier_version": tables["querier_version"].get(vid),
                    "last_querier": address(tables["last_querier"].get(vid)),
                    "last_querier_version": tables["last_querier_version"].get(vid),
                }
    switch["vlans"] = {str(k): v for k, v in sorted(vlans.items())}

    # Statistics: each port's packets by kind, discards and errors.
    for field, table in STAT_TABLES:
        for index, value in by_index(safe_walk(table)).items():
            if index in ports and isinstance(value, int):
                ports[index].setdefault("stats", {})[field] = value

    # Health: CPU, and the switch's sensors as it names them.
    health = {}
    loads = [v for v in safe_walk(HR_PROCESSOR_LOAD).values() if isinstance(v, int)]
    if loads:
        health["cpu"] = round(sum(loads) / len(loads))
    kinds = by_index(safe_walk(SENSOR_TYPE))
    if kinds:
        scales, precisions = by_index(safe_walk(SENSOR_SCALE)), by_index(
            safe_walk(SENSOR_PRECISION))
        values, states = by_index(safe_walk(SENSOR_VALUE)), by_index(safe_walk(SENSOR_STATUS))
        units = by_index(safe_walk(SENSOR_UNITS))
        names = by_index(safe_walk(ENT_PHYSICAL_NAME))
        sensors = []
        for index, code in sorted(kinds.items()):
            name = _text(names.get(index)) or "Sensor %d" % index
            reading = sensor(code, scales.get(index), precisions.get(index), values.get(index),
                             _text(units.get(index)), name)
            if reading:
                reading.update(name=name, ok=states.get(index, 1) == 1)
                sensors.append(reading)
        if sensors:
            health["sensors"] = sensors
    if netgear:
        _netgear_health(health, get, safe_walk)
    # SFP modules, as the switch describes them: type and wavelength, hence their color.
    descrs = by_index(safe_walk(ENT_PHYSICAL_DESCR))
    models = by_index(safe_walk(ENT_MODEL_NAME))
    names = by_index(safe_walk(ENT_PHYSICAL_NAME)) if descrs else {}
    optics = []
    for index in sorted(descrs):
        text = " ".join(t for t in (_text(descrs.get(index)), _text(models.get(index))) if t)
        found = optic(text)
        if found:
            found.update(name=_text(names.get(index)) or "SFP %d" % index, text=text)
            optics.append(found)
    if optics:
        health["optics"] = optics
    if health:
        switch["health"] = health

    # PoE: per-port state, then the switch's power budget and consumption, summed over its PSE
    # groups.
    admin = safe_walk(PSE_PORT_ADMIN)
    status = safe_walk(PSE_PORT_STATUS)
    for suffix, value in status.items():
        parts = suffix.split(".")  # group.port
        if len(parts) == 2 and parts[1].isdigit() and int(parts[1]) in ports:
            ports[int(parts[1])]["poe"] = {"enabled": admin.get(suffix) == 1,
                                           "status": PSE_STATUS.get(value, str(value))}
    power = {k: v for k, v in safe_walk(PSE_MAIN_POWER).items()}
    used = {k: v for k, v in safe_walk(PSE_MAIN_CONSUMPTION).items()}
    if power:
        switch["poe"] = {"power_w": sum(v for v in power.values() if isinstance(v, int)),
                         "used_w": sum(v for v in used.values() if isinstance(v, int))}
    return switch
