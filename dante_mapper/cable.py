"""Cable length and faults, from a switch's built-in cable tester (time-domain reflectometry).

Netgear's managed switches (M4250, M4300 and other FASTPATH models) have one, in
NETGEAR-SWITCHING-MIB's agentCableTesterGroup: set the port, start the test, and about two
seconds later read whether the cable is normal, open or shorted, its length (as a range), and
how far along a fault is. Starting it needs the SNMP write community.

The test takes the port's link down while it runs, so by default only ports with no link are
tested (a cable plugged in at one end only is still measured). Ports that lead to another
switch are never tested: that would cut off everything behind them. Results are kept for ten
minutes, or until the port's link changes, so that a rescan does not test every port again.
"""

import time

from . import snmp

NG_CABLE = "1.3.6.1.4.1.4526.10.1.4"  # agentCableTesterGroup
STATUS = NG_CABLE + ".1.0"  # active(1) success(2) failure(3) uninitialized(4); set 1 to start
IF_INDEX = NG_CABLE + ".2.0"
CABLE_STATUS = NG_CABLE + ".3.0"  # normal(1) open(2) short(3) unknown(4)
LENGTH_MIN = NG_CABLE + ".4.0"  # meters
LENGTH_MAX = NG_CABLE + ".5.0"
FAULT_AT = NG_CABLE + ".6.0"  # meters from the end of the cable to the fault

TEST_ACTIVE = 1  # STATUS: a test is running (writing it starts one)
TEST_SUCCESS = 2  # STATUS: the test finished and its results are ready

CABLE_STATES = {1: "normal", 2: "open", 3: "short", 4: "unknown"}
KEEP = 600  # seconds for which a result remains valid
_results = {}  # (switch IP, ifIndex) -> (time, link up?, result)


def supported(client):
    """Whether the switch has Netgear's cable tester."""
    try:
        return client.get(STATUS) is not None
    except snmp.SnmpError:
        return False


def test_port(read, write, if_index, timeout=6.0):
    """Test one port: {"status": normal/open/short/unknown, "min_m", "max_m", "fault_m"}, or
    {"status": "failed"} when the switch could not run the test."""
    write.set(IF_INDEX, if_index, snmp.GAUGE32)
    write.set(STATUS, TEST_ACTIVE)
    # Poll until the test stops running (it takes about two seconds).
    deadline = time.monotonic() + timeout
    state = TEST_ACTIVE
    while time.monotonic() < deadline:
        time.sleep(0.4)
        state = read.get(STATUS)
        if state != TEST_ACTIVE:
            break
    if state != TEST_SUCCESS:
        return {"status": "failed"}
    return {"status": CABLE_STATES.get(read.get(CABLE_STATUS), "unknown"),
            "min_m": read.get(LENGTH_MIN) or None, "max_m": read.get(LENGTH_MAX) or None,
            "fault_m": read.get(FAULT_AT) or None}


def ports_to_test(switch, scope):
    """The ports worth testing: with no link (scope "unused"), or every port but those leading
    to another switch (scope "all")."""
    # A port leads to another switch if LLDP names a system there, or if more than three
    # MACs are learned behind it (an unmanaged switch sends no LLDP).
    behind = {}
    for port in switch["fdb"].values():
        behind[port] = behind.get(port, 0) + 1
    to_switch = {n["local_if"] for n in switch["lldp"] if n.get("sys_name")} | \
        {p for p, count in behind.items() if count > 3}
    chosen = []
    for index, port in sorted(switch["ports"].items()):
        if index in to_switch or port.get("lag") or port.get("admin_up") is False:
            continue
        if scope == "all" or not port.get("up"):
            chosen.append(index)
    return chosen


def measure(read, switch, write_community, scope="unused", log=None, now=None):
    """Test the switch's ports (see ports_to_test) and put each result in its port's "cable".
    Quietly does nothing on a switch without a cable tester."""
    if not supported(read):
        return
    # An SNMPv3 user writes with its own login; SNMPv2c uses the write community.
    write = read if getattr(read, "v3", False) else snmp.SnmpClient(
        read.host, write_community, port=read.port, timeout=read.timeout, retries=read.retries)
    now = now or time.time()
    tested = 0
    for index in ports_to_test(switch, scope):
        port = switch["ports"][index]
        key = (switch["ip"], index)
        seen = _results.get(key)
        # Reuse a recent result unless the link has come up or gone down since.
        if seen and now - seen[0] < KEEP and seen[1] == bool(port.get("up")):
            port["cable"] = seen[2]
            continue
        try:
            result = test_port(read, write, index)
        except snmp.SnmpError as err:
            if log:
                log("  %s: cable test refused (%s). Check the write community or SNMPv3 "
                    "user (Settings)." % (switch["name"], err))
            return
        tested += 1
        _results[key] = (now, bool(port.get("up")), result)
        port["cable"] = result
    if tested and log:
        log("  %s: cable tested on %d port%s" % (switch["name"], tested,
                                                 "" if tested == 1 else "s"))
