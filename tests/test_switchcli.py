"""Reading a switch over its command line (switchcli.py), against a simulated Netgear M4250
Telnet server."""

import os
import socket
import sys
import threading
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from dante_mapper import switchcli, topology  # noqa: E402

PROMPT = "(M4250-10G2F-PoE+) "

SYSINFO = """
System Description............................. M4250-10G2F-PoE+ 8x1G PoE+ 2x1G SFP
System Name.................................... SW-FOH
System Location................................ FOH rack
System Contact.................................
System Up Time................................. 2 days 3 hrs 4 mins 5 secs
"""

VERSION = """
Switch: 1

System Description............................. M4250-10G2F-PoE+ 8x1G PoE+ 2x1G SFP
Machine Type................................... M4250-10G2F-PoE+
Machine Model.................................. GSM4210PX
Serial Number.................................. 6LT1234567890
Burned In MAC Address.......................... 94:18:65:00:11:22
Software Version............................... 13.0.6.8
"""

STATUS = """
                                                Link    Physical    Physical    Media       Flow
Port       Name                                 State   Mode        Status      Type        Control     VLAN
---------  -----------------------------------  ------  ----------  ----------  ----------  ----------  ----------
0/1        AMP-1                                Up      Auto        1000 Full   Copper      Inactive    10
0/2                                             Up      Auto        100 Half    Copper      Inactive    10
0/3                                             Down    Auto                    Copper      Inactive    1
0/9        Uplink                               Up      Auto        1000 Full   1000BASE-SX Inactive    Trunk
lag 1                                           Down                                                    1
"""  # noqa: E501

MACS = """
VLAN ID MAC Address         Interface              IfIndex  Status
------- ------------------  ---------------------  -------  ------------
10      00:1D:C1:00:00:01   0/1                    1        Learned
10      00:1D:C1:00:00:02   0/2                    2        Learned
1       94:18:65:00:11:22   0/1                    1        Management
1       00:AA:BB:CC:DD:EE   0/9                    9        Learned
"""

LLDP = """
LLDP Remote Device Summary

Local
Interface RemID        Chassis ID                   Port ID                   System Name
------- -------        --------------------         ------------------        ------------------
0/1
0/9        2           00:AA:BB:CC:DD:EE            0/10                      SW-STAGE
"""

LLDP_DETAIL = """
LLDP Remote Device Detail

Local Interface: 0/9

Remote Identifier: 2
Chassis ID Subtype: MAC Address
Chassis ID: 00:AA:BB:CC:DD:EE
Port ID Subtype: Interface Name
Port ID: 0/10
System Name: SW-STAGE
System Description: M4250-26G4F-PoE+
Port Description: Uplink to FOH
Management Address:
    Type: IPv4
    Address: 10.21.81.44
Time To Live: 108 seconds
"""

_POE_ROW = "%-7s %-7s %-6s %-6s %-7s %-7s %-8s %-8s %-16s %-8s"
POE_PORTS = "\n".join([
    _POE_ROW % ("", "", "High", "Max", "", "Output", "Output", "", "", ""),
    _POE_ROW % ("Intf", "Admin", "Power", "Power", "Class", "Power", "Current", "Output",
                "Status", "Fault"),
    _POE_ROW % ("", "Mode", "", "(W)", "", "(W)", "(mA)", "Volt(V)", "", "Status"),
    _POE_ROW % tuple("-" * n for n in (7, 7, 6, 6, 7, 7, 8, 8, 16, 8)),
    _POE_ROW % ("0/1", "Enable", "Enable", "30.0", "Class4", "6.4", "120", "53.4",
                "Delivering Power", "No Error"),
    _POE_ROW % ("0/2", "Enable", "Enable", "30.0", "Unknown", "0.0", "0", "0.0",
                "Searching", "No Error"),
    _POE_ROW % ("0/3", "Disable", "Enable", "30.0", "Unknown", "0.0", "0", "0.0",
                "Disabled", "No Error"), ""])

POE = """
Firmware Version............................... 1.0.0.20
PSE Main Operational Status.................... ON
Total Power (Main AC).......................... 480
Power Source................................... Main AC
Threshold Power................................ 456
Total Power Consumed........................... 6
"""

CONFIG = """!Current Configuration:
!
!System Description "M4250-10G2F-PoE+ 8x1G PoE+ 2x1G SFP"
!System Software Version "13.0.6.8"
!
vlan database
vlan 10,20,99
vlan name 10 "Dante Primary"
vlan name 20 "Control"
vlan name 99 "Management"
set igmp 10
set igmp querier 10
exit

set igmp
interface 0/1
vlan pvid 10
vlan participation exclude 1
vlan participation include 10
exit

interface 0/2
vlan pvid 10
vlan participation exclude 1
vlan participation include 10
exit

interface 0/9
vlan participation include 10,20,99
vlan tagging 10,20,99
exit

exit
"""

COMMANDS = {
    "show sysinfo": SYSINFO, "show version": VERSION,
    "show interfaces status all": STATUS, "show mac-addr-table all": MACS,
    "show lldp remote-device all": LLDP,
    "show lldp remote-device detail 0/9": LLDP_DETAIL,
    "show running-config": CONFIG,
    "show poe port info all": POE_PORTS, "show poe": POE,
}


class FakeSwitch:
    """A Telnet server that behaves like an M4250's command line: option negotiation, User and
    Password prompts, `enable` with a password, and the output of a few `show` commands, the
    running configuration paged with --More--."""

    def __init__(self, user="admin", password="secret", enable_password="secret"):
        self.user, self.password, self.enable_password = user, password, enable_password
        self.server = socket.socket()
        self.server.bind(("127.0.0.1", 0))
        self.server.listen(5)
        self.port = self.server.getsockname()[1]
        self.commands = []
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.server.accept()
            except OSError:
                return
            threading.Thread(target=self._session, args=(conn,), daemon=True).start()

    def _session(self, conn):
        f = conn.makefile("rb")

        def send(text):
            conn.sendall(text.replace("\n", "\r\n").encode())

        def line():
            data = bytearray()
            while True:
                b = f.read(1)
                if not b:
                    raise EOFError
                if b[0] == 255:  # IAC: skip the negotiation reply
                    f.read(2)
                    continue
                if b == b"\n":
                    return data.decode().rstrip("\r")
                data += b
        try:
            conn.sendall(bytes([255, 251, 1, 255, 251, 3]))  # WILL ECHO, WILL SGA
            send("\nUser:")
            user = line()
            send("Password:")
            password = line()
            if (user, password) != (self.user, self.password):
                send("\nIncorrect login information.\n")
                conn.close()
                return
            send("\n" + PROMPT + ">")
            privileged = False
            while True:
                command = line().strip()
                self.commands.append(command)
                if command == "enable":
                    send(command + "\nPassword:")
                    if line() == self.enable_password:
                        privileged = True
                        send("\n" + PROMPT + "#")
                    else:
                        send("\nIncorrect password!\n" + PROMPT + ">")
                    continue
                if command == "logout":
                    conn.close()
                    return
                out = COMMANDS.get(command) if privileged else None
                if command == "terminal length 0":
                    out = ""
                if out is None:
                    out = "                 ^\n% Invalid input detected at '^' marker.\n"
                if command == "show running-config":  # paged
                    half = out.index("interface 0/2")
                    send(command + "\n" + out[:half] + "--More-- or (q)uit")
                    f.read(1)
                    send("\r                  \r" + out[half:] + PROMPT + "#")
                    continue
                send(command + "\n" + out + PROMPT + ("#" if privileged else ">"))
        except (EOFError, OSError):
            pass
        finally:
            conn.close()

    def close(self):
        self.server.close()


class ParseTest(unittest.TestCase):
    """The parsers, on their own."""

    def test_port_number(self):
        self.assertEqual([switchcli.port_number(n) for n in
                          ("0/7", "1/0/7", "2/0/7", "lag 1", "3/2", "vlan 10", "")],
                         [7, 7, 207, 1001, 1002, None, None])

    def test_table_with_two_header_lines(self):
        rows = switchcli.table(STATUS)
        self.assertEqual(rows[0]["Link State"], "Up")
        self.assertEqual(rows[0]["Physical Status"], "1000 Full")
        self.assertEqual(rows[1]["Name"], "")
        self.assertEqual(rows[4]["Port"], "lag 1")

    def test_speed_duplex(self):
        self.assertEqual(switchcli.speed_duplex("1000 Full"), (1000, "full"))
        self.assertEqual(switchcli.speed_duplex("10G Full"), (10000, "full"))
        self.assertEqual(switchcli.speed_duplex("100 Half"), (100, "half"))
        self.assertEqual(switchcli.speed_duplex(""), (None, None))
        self.assertEqual(switchcli.speed_duplex("Auto"), (None, None))

    def test_running_config(self):
        names, ports, igmp = switchcli.running_config(CONFIG)
        self.assertEqual(names, {1: "default", 10: "Dante Primary", 20: "Control",
                                 99: "Management"})
        self.assertEqual(ports["0/1"], {"pvid": 10, "include": [10], "exclude": [1],
                                        "tagged": []})
        self.assertEqual(ports["0/9"]["tagged"], [10, 20, 99])
        self.assertTrue(igmp["snooping"])
        self.assertEqual(igmp["vlans"], {10: {"snooping": True, "querier": True}})

    def test_qos_and_igmp_settings(self):
        """QoS trust (global) and an inbound service policy (per port) are read; IGMP settings
        with numbers that are not VLANs (maxresponse 10 2) add no VLANs."""
        config = ("vlan database\nvlan 10\nset igmp 10\nset igmp maxresponse 10 2\n"
                  "set igmp groupmembership-interval 10 126\nset igmp querier 10\n"
                  "set igmp querier 10 address 10.0.0.2\nexit\nconfigure\n"
                  "classofservice trust dot1p\ninterface 0/1\nservice-policy in AUDIO\n"
                  "vlan pvid 10\nvlan participation include 10\nexit\n")
        names, ports, igmp = switchcli.running_config(config)
        self.assertEqual(igmp["vlans"], {10: {"snooping": True, "querier": True}})
        self.assertEqual((ports["*"]["trust"], ports["0/1"]["policy_in"]), ("802.1p", "AUDIO"))
        switch = {"ports": {1: {"name": "0/1"}, 2: {"name": "0/2"}}}
        switchcli._apply_config(switch, config)
        self.assertEqual((switch["ports"][1]["qos_trust"], switch["ports"][1]["policy_in"],
                          switch["ports"][2]["qos_trust"], switch["ports"][2].get("policy_in")),
                         ("802.1p", "AUDIO", "802.1p", None))

    def test_interface_ranges(self):
        self.assertEqual(switchcli.interfaces("0/1-0/3"), ["0/1", "0/2", "0/3"])
        self.assertEqual(switchcli.interfaces("1/0/5-1/0/6"), ["1/0/5", "1/0/6"])
        self.assertEqual(switchcli.numbers("10,20,30-32"), [10, 20, 30, 31, 32])


class SessionTest(unittest.TestCase):
    """Logging in over Telnet and reading the switch."""

    def setUp(self):
        self.fake = FakeSwitch()
        self.addCleanup(self.fake.close)

    def session(self, user="admin", password="secret"):
        return switchcli.Session(switchcli.Telnet("127.0.0.1", self.fake.port), user, password,
                                 timeout=3)

    def test_read_switch(self):
        session = self.session()
        try:
            self.assertTrue(session.privileged)
            switch = switchcli.read(session, "192.168.10.2")
        finally:
            session.close()
        self.assertEqual((switch["name"], switch["mac"]), ("SW-FOH", "94:18:65:00:11:22"))
        self.assertEqual((switch["info"]["model"], switch["info"]["firmware"]),
                         ("GSM4210PX", "13.0.6.8"))
        ports = switch["ports"]
        self.assertEqual(sorted(ports), [1, 2, 3, 9, 1001])
        self.assertEqual((ports[1]["up"], ports[1]["speed"], ports[1]["alias"]),
                         (True, 1000, "AMP-1"))
        self.assertEqual((ports[2]["duplex"], ports[3]["up"], ports[3]["speed"]),
                         ("half", False, None))
        self.assertEqual(switch["fdb"], {"00:1d:c1:00:00:01": 1, "00:1d:c1:00:00:02": 2,
                                         "00:aa:bb:cc:dd:ee": 9})
        # The VLAN each MAC was learned on.
        self.assertEqual(switch["fdb_vlan"], {"00:1d:c1:00:00:01": 10, "00:1d:c1:00:00:02": 10,
                                              "00:aa:bb:cc:dd:ee": 1})
        self.assertEqual(switch["lldp"], [{
            "local_if": 9, "chassis": "00:aa:bb:cc:dd:ee", "port": "Uplink to FOH",
            "sys_name": "SW-STAGE", "addresses": ["10.21.81.44"]}])
        self.assertEqual((ports[1]["pvid"], ports[1]["untagged"], ports[1]["tagged"]),
                         (10, [10], []))
        self.assertEqual((ports[9]["untagged"], ports[9]["tagged"]), ([1], [10, 20, 99]))
        self.assertEqual(ports[3]["untagged"], [1])
        self.assertEqual(switch["vlans"]["10"]["untagged"], [1, 2])
        self.assertEqual(switch["vlans"]["10"]["name"], "Dante Primary")
        self.assertTrue(switch["vlans"]["10"]["igmp"]["querier"])
        self.assertEqual(ports[1]["poe"], {"enabled": True, "status": "delivering power",
                                           "power_w": 6.4})
        self.assertEqual(ports[2]["poe"]["status"], "searching")
        self.assertEqual((ports[3]["poe"]["enabled"], ports[3]["poe"]["status"]),
                         (False, "disabled"))
        self.assertNotIn("poe", ports[9])
        self.assertEqual(switch["poe"], {"power_w": 480, "used_w": 6})
        self.assertIn("vlan name 10", switch["running_config"])
        self.assertNotIn("--More--", switch["running_config"])
        # Only show commands (and enable, paging, logout) were sent.
        self.assertTrue(all(c.split()[0] in ("enable", "show", "terminal", "logout", "secret")
                            for c in self.fake.commands if c))
        # The map is built from it as from an SNMP read.
        model = topology.build({"devices": {}, "switches": [switch]})
        sw = model["switches"][0]
        self.assertEqual((sw["ports"]["9"]["mode"], sw["ports"]["1"]["name"]),
                         ("trunk", "Port 1"))
        self.assertTrue(any("Port 2: half duplex" in i["text"] for i in model["issues"]))

    def test_wrong_password(self):
        with self.assertRaises(switchcli.CliError):
            self.session(password="wrong")

    def test_enable_refused(self):
        self.fake.enable_password = "other"
        session = self.session()
        try:
            self.assertFalse(session.privileged)
            with self.assertRaises(switchcli.CliError):
                switchcli.read(session, "192.168.10.2")
        finally:
            session.close()

    def test_read_switch_tries_logins_in_order(self):
        # (No SSH on this port, so connect() falls back to Telnet, which the test allows.)
        old = switchcli.Ssh
        switchcli.Ssh = lambda *a, **k: (_ for _ in ()).throw(switchcli.CliError("no SSH"))
        old_telnet = switchcli.Telnet
        port = self.fake.port
        switchcli.Telnet = lambda host, timeout=5.0: old_telnet(host, port, timeout)
        try:
            switch, user = switchcli.read_switch(
                "127.0.0.1", [("admin", "wrong"), ("admin", "secret")], telnet=True)
            self.assertEqual((switch["name"], user), ("SW-FOH", "admin"))
            with self.assertRaises(switchcli.CliError):
                switchcli.read_switch("127.0.0.1", [("admin", "secret")], telnet=False)
        finally:
            switchcli.Ssh, switchcli.Telnet = old, old_telnet


class FallbackTest(unittest.TestCase):
    """When SNMP gets no answer: the logins tried, and the scan's use of the command line."""

    def test_login_order(self):
        from dante_mapper import logins
        own = [{"device": "10.0.0.2", "ip": "10.0.0.2", "kind": "switch", "user": "foh",
                "password": "1"}]
        logins._WORKED.clear()
        # The factory login, then the switch's own, then the defaults.
        self.assertEqual(logins.cli_candidates(own, "10.0.0.2", [
            {"user": "ops", "password": "2"}, {"user": "foh", "password": "1"}]),
            [("admin", ""), ("foh", "1"), ("ops", "2")])
        self.assertEqual(logins.cli_candidates([], "10.0.0.9"), [("admin", "")])
        # Standard logins (switches ticked) first; the login a switch accepted, before all.
        self.assertEqual(logins.cli_candidates(own, "10.0.0.2", [],
                                               [{"user": "std", "password": "s"}]),
                         [("std", "s"), ("admin", ""), ("foh", "1")])
        logins.worked("switch", "10.0.0.2", ("foh", "1"))
        self.assertEqual(logins.cli_candidates(own, "10.0.0.2", [],
                                               [{"user": "std", "password": "s"}])[0],
                         ("foh", "1"))
        logins._WORKED.clear()

    def test_standard_for(self):
        from dante_mapper import logins
        std = [{"user": "std", "password": "s"}]
        self.assertEqual(logins.standard_for("ccm", std), std)  # (none ticked saved: all)
        self.assertEqual(logins.standard_for("ccm", std, ["switch"]), [])
        self.assertEqual(logins.standard_for("switch", std, ["switch"]), std)

    def test_scan_fallback(self):
        raw = {"switches": [], "switch_errors": {}}
        old = topology.read_cli
        try:
            topology.read_cli = lambda host, *a: {"ip": host, "name": "SW", "read_by": "cli"}
            self.assertTrue(topology._cli_fallback(raw, "10.0.0.2", "timeout", [],
                                                   {"telnet": False, "logins": []},
                                                   lambda *_: None))
            self.assertEqual((len(raw["switches"]), raw["switch_errors"]), (1, {}))

            def fail(host, *a):
                raise switchcli.CliError("SSH to %s: Connection refused" % host)
            topology.read_cli = fail
            topology._cli_fallback(raw, "10.0.0.3", "timeout", [],
                                   {"telnet": False, "logins": []}, lambda *_: None)
            self.assertEqual(raw["switch_errors"]["10.0.0.3"],
                             "timeout. SSH: SSH to 10.0.0.3: Connection refused")
            # A device found by Netgear discovery: no entry unless a login was refused.
            topology._cli_fallback(raw, "10.0.0.4", "no answer over SNMP", [],
                                   {"telnet": False, "logins": []}, lambda *_: None, quiet=True)
            self.assertNotIn("10.0.0.4", raw["switch_errors"])
            # Off: SNMP's error only.
            topology._cli_fallback(raw, "10.0.0.5", "timeout", [], None, lambda *_: None)
            self.assertEqual(raw["switch_errors"]["10.0.0.5"], "timeout")
        finally:
            topology.read_cli = old

    def test_engine_options(self):
        from dante_mapper import engine
        args = engine.args_from({"switch_login": {"user": "ops", "password": "x"},
                                 "switch_cli_logins": [{"user": "admin", "password": "y"}]})
        self.assertEqual(args.switch_cli, {"telnet": False, "logins": [
            {"user": "ops", "password": "x"}, {"user": "admin", "password": "y"}],
            "standard": []})
        self.assertIsNone(engine.args_from({"switch_cli": False}).switch_cli)


if __name__ == "__main__":
    unittest.main()


class CheckDepsTest(unittest.TestCase):
    """--check-deps: every package the application needs loads; a missing one fails."""

    def test_reports_and_fails_on_missing(self):
        import tempfile
        from dante_mapper import cli
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "deps.txt")
            self.assertEqual(cli.check_deps(path), 0)
            with open(path) as f:
                self.assertIn("ok       paramiko", f.read())
            saved = cli.DEPENDENCIES
            cli.DEPENDENCIES = saved + (("no_such_package_xyz", "a test"),)
            try:
                self.assertEqual(cli.check_deps(path), 1)
                with open(path) as f:
                    self.assertIn("MISSING  no_such_package_xyz", f.read())
            finally:
                cli.DEPENDENCIES = saved
