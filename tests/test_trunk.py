"""Trunk Mode: checks, the plan for each system, the elevated script, status and the window."""

import os
import subprocess
import sys
import tempfile
import time
import unittest

from dante_mapper import netif, trunk

MAC_IFCONFIG = """lo0: flags=8049<UP,LOOPBACK,RUNNING,MULTICAST> mtu 16384
\tinet 127.0.0.1 netmask 0xff000000
en0: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500
\tether 02:00:00:00:00:10
\tinet 192.168.1.20 netmask 0xffffff00 broadcast 192.168.1.255
\tstatus: active
en7: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500
\tether 02:00:00:00:00:01
\tstatus: active
vlan0: flags=8843<UP,BROADCAST,RUNNING,SIMPLEX,MULTICAST> mtu 1500
\tether 02:00:00:00:00:01
\tinet 169.254.38.17 netmask 0xffff0000 broadcast 169.254.255.255
\tvlan: 101 parent interface: en7
\tstatus: active
"""

LINUX_IP = """2: eth1: <BROADCAST,MULTICAST,UP,LOWER_UP> mtu 1500 qdisc fq state UP mode DEFAULT \
group default qlen 1000\\    link/ether 02:00:00:00:00:01 brd ff:ff:ff:ff:ff:ff
5: eth1.20@eth1: <BROADCAST,MULTICAST,UP,LOWER_UP> mtu 1500 qdisc noqueue state UP \\    \
link/ether 02:00:00:00:00:01 brd ff:ff:ff:ff:ff:ff promiscuity 0 \\    vlan protocol 802.1Q \
id 20 <REORDER_HDR>
5: eth1.20    inet 203.0.113.41/24 brd 203.0.113.255 scope global eth1.20
"""


def row(**fields):
    fields.setdefault("interface", "en7")
    return trunk.new_address(**fields)


IFACES = [{"name": "en7", "network": "Primary"}]


class Addresses(unittest.TestCase):

    def test_slash_notation(self):
        self.assertEqual(trunk.split_slash("192.0.2.250/24"), ("192.0.2.250", "255.255.255.0"))
        self.assertEqual(trunk.split_slash("192.0.2.250", "255.255.0.0"),
                         ("192.0.2.250", "255.255.0.0"))
        self.assertEqual(trunk.mask_text("/22"), "255.255.252.0")
        self.assertEqual(trunk.mask_text("16"), "255.255.0.0")
        self.assertEqual(trunk.mask_text("255.255.255.128"), "255.255.255.128")
        with self.assertRaises(ValueError):
            trunk.split_slash("192.0.2.1/40")
        with self.assertRaises(ValueError):
            trunk.mask_text("255.0.255.0")

    def test_guess_type(self):
        self.assertEqual(trunk.guess_type("Dante Pri"), "Dante Primary")
        self.assertEqual(trunk.guess_type("Dante Sec"), "Dante Secondary")
        self.assertEqual(trunk.guess_type("Comms"), "Clear-Com")
        self.assertEqual(trunk.guess_type("LX", ""), "sACN")
        self.assertEqual(trunk.guess_type("Mgmt"), "Management")
        self.assertEqual(trunk.guess_type("Something else"), "")


class Checks(unittest.TestCase):

    def problems(self, rows, **kw):
        return trunk.check(rows, kw.pop("interfaces", IFACES), platform="darwin", **kw)

    def test_clean_list_has_no_problems(self):
        rows = [row(vlan=101, configure="dhcp"),
                row(vlan=101, configure="manual", ip="192.0.2.250", mask="255.255.255.0"),
                row(vlan=20, configure="manual", ip="203.0.113.250", mask="255.255.255.0",
                    router="203.0.113.1")]
        self.assertEqual(self.problems(rows), [])

    def test_errors(self):
        rows = [row(vlan=5000, configure="dhcp"),
                row(vlan=10, configure="manual", ip="192.0.2.0", mask="255.255.255.0"),
                row(vlan=11, configure="manual", ip="192.0.2.9", mask="255.255.255.0"),
                row(vlan=12, configure="manual", ip="192.0.2.9", mask="255.255.255.0"),
                row(vlan=13, configure="manual", ip="not an ip"),
                row(vlan=14, configure="dhcp", mtu=100),
                row(vlan=14, configure="dhcp_manual", ip="198.51.100.9")]
        found = self.problems(rows)
        errors = [(i, t) for s, i, t in found if s == "error"]
        text = " | ".join(t for _i, t in errors)
        self.assertIn("VLAN ID is 1 to 4094", text)
        self.assertIn("network address", text)
        self.assertIn("192.0.2.0/24 is also on VLAN 10", text)  # (one subnet, two VLANs)
        self.assertIn("also on row 3", text)  # (the same address twice)
        self.assertIn("not an IPv4 address", text)
        self.assertIn("MTU is 1280 to 9000", text)
        self.assertIn("only one DHCP address per VLAN", text)

    def test_two_linklocal_vlans(self):
        rows = [row(vlan=101, configure="manual", ip="169.254.10.1", mask="255.255.0.0"),
                row(vlan=102, configure="manual", ip="169.254.10.2", mask="255.255.0.0")]
        warnings = " | ".join(t for s, _i, t in self.problems(rows) if s == "warning")
        self.assertIn("Link-local (169.254) addresses on VLANs 101, 102", warnings)

    def test_warnings(self):
        rows = [row(vlan=101, configure="dhcp"), row(vlan=102, configure="dhcp"),
                row(vlan=20, configure="manual", ip="203.0.113.9", mask="255.255.255.0",
                    router="198.51.100.1")]
        card = netif.Interface("en0", "203.0.113.20", "255.255.255.0")
        found = self.problems(rows, known={"203.0.113.9": ("AMP-1", "02:00:00:00:00:07")},
                              cards=[card])
        warnings = " | ".join(t for s, _i, t in found if s == "warning")
        self.assertNotIn("169.254", warnings)  # (DHCP rows: only once they self-assign)
        self.assertIn("router 198.51.100.1 is outside", warnings)
        self.assertIn("in use by AMP-1 (02:00:00:00:00:07)", warnings)
        self.assertIn("also on en0", warnings)
        self.assertFalse([t for s, _i, t in found if s == "error"])

    def test_own_address_is_not_another_card(self):
        """Once applied, a row's address is on its VLAN interface: not an overlap."""
        rows = [row(vlan=20, configure="manual", ip="203.0.113.9", mask="255.255.255.0")]
        card = netif.Interface("vlan0", "203.0.113.9", "255.255.255.0")
        self.assertEqual(self.problems(rows, cards=[card]), [])

    def test_interface_problems(self):
        found = self.problems([row(vlan=10, interface="en9")],
                              interfaces=IFACES + [{"name": "en7"}])
        text = " | ".join(t for _s, _i, t in found)
        self.assertIn("en7 is in the interface list twice", text)
        self.assertIn("en9 is not in the interface list", text)

    def test_off_rows_are_not_checked(self):
        self.assertEqual(self.problems([row(vlan=99999, on=False), row(configure="off")]), [])


MODEL = {
    "switches": [{"id": "sw", "vlans": {"20": {"name": "Control"}, "30": {"name": "Wireless"}}}],
    "devices": [
        {"id": "self", "kind": "self", "ips": [], "macs": [],
         "attachments": [{"switch": "sw", "vlan": 1, "tagged": [20, 30]}]},
        {"id": "a", "kind": "amplifier", "name": "AMP-1", "ips": ["203.0.113.254"],
         "macs": ["02:00:00:00:00:07"], "subnet": "203.0.113.0/24",
         "attachments": [{"switch": "sw", "vlan": 20}]},
        {"id": "b", "kind": "amplifier", "name": "AMP-2", "ips": ["203.0.113.10"],
         "macs": [], "attachments": [{"switch": "sw", "vlan": 20}]},
    ]}


class FromScan(unittest.TestCase):

    def test_networks_and_choice(self):
        seen = trunk.networks_seen(MODEL, 20)
        self.assertEqual([(str(n), c) for n, c in seen], [("203.0.113.0/24", 2)])
        filled, why = trunk.choose(row(vlan=20, configure="auto"), MODEL)
        self.assertIsNone(why)
        self.assertEqual((filled["ip"], filled["mask"]), ("203.0.113.253", "255.255.255.0"))
        _row, why = trunk.choose(row(vlan=40, configure="auto"), MODEL)
        self.assertIn("No devices seen on VLAN 40", why)
        self.assertEqual(trunk.free_range(seen[0][0], {"203.0.113.254", "203.0.113.250"}),
                         "203.0.113.251 – 203.0.113.253")

    def test_trunk_vlans(self):
        self.assertEqual(trunk.trunk_vlans(MODEL), [(20, "Control"), (30, "Wireless")])


class Plans(unittest.TestCase):

    def test_mac(self):
        links = trunk.parse_mac_ifconfig(MAC_IFCONFIG)
        self.assertEqual(links["vlan0"]["vlan"], (101, "en7"))
        self.assertEqual(links["vlan0"]["ips"], [("169.254.38.17", "255.255.0.0")])
        rows = [row(vlan=101, configure="dhcp"),
                row(vlan=101, configure="manual", ip="192.0.2.250", mask="255.255.255.0"),
                row(vlan=20, configure="manual", ip="203.0.113.250", mask="255.255.255.0",
                    dns=["203.0.113.1"], search=["show.lan"], mtu=1496),
                row(vlan=30, configure="off")]
        up, down, placed, notes = trunk.plan(rows, IFACES, "darwin", links, "/state")
        cmds = [s.cmd for s in up]
        # VLAN 101 is set up in System Settings: kept, and only the manual address added.
        self.assertEqual(placed[0], "vlan0")
        self.assertIn("ifconfig vlan0 inet 192.0.2.250 netmask 255.255.255.0 alias", cmds)
        self.assertTrue(any("vlan0" in n and "kept" in n for n in notes))
        self.assertNotIn("ipconfig set vlan0 DHCP", cmds)
        # Its DHCP is its own, but with no answer in 15 s a self-assigned address is added.
        ll = trunk.linklocal_for(101, links["en7"].get("mac") if "en7" in links else None)
        self.assertTrue(any("ipconfig getifaddr vlan0" in c and "alias" in c for c in cmds))
        # VLAN 20: created, MTU, a manual address, DNS through scutil.
        self.assertIn("ifconfig vlan20 create && ifconfig vlan20 vlan 20 vlandev en7", cmds)
        self.assertIn("ifconfig vlan20 mtu 1496", cmds)
        self.assertIn("ipconfig set vlan20 MANUAL 203.0.113.250 255.255.255.0", cmds)
        dns = next(s for s in up if s.cmd == "scutil")
        self.assertIn("SupplementalMatchDomains * show.lan", dns.stdin)
        self.assertNotIn(3, placed)
        # Removal: the alias on vlan0 (never vlan0 itself) and vlan20 destroyed.
        undo = " | ".join(s.cmd for s in down)
        self.assertIn("ifconfig vlan0 -alias 192.0.2.250", undo)
        self.assertIn("ifconfig vlan0 -alias %s" % ll, undo)
        self.assertIn("ifconfig vlan20 destroy", undo)
        self.assertNotIn("vlan0 destroy", undo)
        self.assertFalse(any("route" in c for c in cmds))  # (never the default route)

    def test_mac_vlan_mtu(self):
        """Automatically: MTU 1496 on a VLAN whose card cannot carry a full frame plus the
        tag (no VLAN_MTU); macOS's own on one that can; a note for a System Settings VLAN."""
        links = trunk.parse_mac_ifconfig(MAC_IFCONFIG)
        self.assertEqual((links["en7"]["mtu"], links["en7"]["vlan_mtu"]), (1500, False))
        rows = [row(vlan=101, configure="dhcp"), row(vlan=20, configure="dhcp")]
        up, _down, _placed, notes = trunk.plan(rows, IFACES, "darwin", links, "/state")
        self.assertIn("ifconfig vlan20 mtu 1496", [s.cmd for s in up])
        self.assertTrue(any("vlan0: MTU 1500" in n and "1496" in n for n in notes))
        can = trunk.parse_mac_ifconfig(MAC_IFCONFIG.replace(
            "\tether 02:00:00:00:00:01\n\tstatus",
            "\toptions=6467<RXCSUM,TXCSUM,VLAN_MTU,TSO4>\n\tether 02:00:00:00:00:01\n"
            "\tstatus", 1))
        self.assertTrue(can["en7"]["vlan_mtu"])
        up, _down, _placed, notes = trunk.plan(rows, IFACES, "darwin", can, "/state")
        self.assertFalse(any(" mtu " in s.cmd for s in up))
        self.assertFalse(any("MTU" in n for n in notes))

    def test_mac_dhcp_and_second_address(self):
        rows = [row(vlan=101, configure="dhcp"),
                row(vlan=101, configure="manual", ip="192.0.2.250", mask="255.255.255.0")]
        up, _down, _placed, _notes = trunk.plan(rows, IFACES, "darwin", {}, "/state")
        cmds = [s.cmd for s in up]
        dhcp = next(c for c in cmds if c.startswith("ipconfig set vlan101 DHCP"))
        ll = trunk.linklocal_for(101, None)
        self.assertIn("inet %s netmask 255.255.0.0 alias" % ll, dhcp)  # (no DHCP answer)
        self.assertIn("ifconfig vlan101 inet 192.0.2.250 netmask 255.255.255.0 alias", cmds)

    def test_mac_dhcp_falls_back_to_self_assigned(self):
        """macOS: no DHCP answer in 15 s: a self-assigned address is added (macOS gives a VLAN
        card made with ifconfig none of its own); an answer: nothing more is added."""
        import shutil
        import subprocess
        import tempfile
        if sys.platform == "win32" or not shutil.which("sh"):
            self.skipTest("no sh")
        up, _d, _p, _n = trunk.plan([row(vlan=101, configure="dhcp")], IFACES, "darwin",
                                    {}, "/state")
        dhcp = next(s.cmd for s in up if s.cmd.startswith("ipconfig set"))
        for answer, expect in (("", "self-assigned"), ("192.0.2.77", "DHCP address")):
            with tempfile.TemporaryDirectory() as folder:
                log = os.path.join(folder, "calls")
                for name, body in (("ipconfig", 'echo "ipconfig $*" >> %s; [ "$1" = getifaddr ]'
                                    ' && [ -n "%s" ] && echo %s; true' % (log, answer, answer)),
                                   ("ifconfig", 'echo "ifconfig $*" >> %s' % log),
                                   ("sleep", "true")):
                    path = os.path.join(folder, name)
                    with open(path, "w") as f:
                        f.write("#!/bin/sh\n%s\n" % body)
                    os.chmod(path, 0o755)
                env = dict(os.environ, PATH=folder + os.pathsep + os.environ["PATH"])
                out = subprocess.run(["sh", "-c", dhcp], capture_output=True, text=True,
                                     env=env, timeout=30).stdout
                with open(log) as f:
                    calls = f.read()
            self.assertIn(expect, out)
            self.assertEqual("alias" in calls, not answer)

    def test_mac_linklocal_route(self):
        """The Dante Primary row's VLAN interface gets the 169.254 route (macOS had it on
        Wi-Fi); removing puts it back on the interface it was on."""
        import shutil
        if sys.platform == "win32" or not shutil.which("sh") or not shutil.which("awk"):
            self.skipTest("the sh scripts (route, ifconfig) run on macOS and Linux only")
        rows = [row(vlan=101, configure="dhcp", type="Dante Primary"),
                row(vlan=20, configure="dhcp", type="Management")]
        with tempfile.TemporaryDirectory() as folder:
            up, down, placed, _n = trunk.plan(rows, IFACES, "darwin", {}, folder)
            route_up = next(s for s in up if s.text.startswith("169.254 traffic"))
            self.assertEqual(route_up.text, "169.254 traffic out vlan101")
            self.assertTrue(down[0].text.startswith("169.254 route back"))
            log = os.path.join(folder, "calls")
            with open(os.path.join(folder, "route"), "w") as f:
                f.write('#!/bin/sh\necho "route $*" >> %s\n'
                        '[ "$2" = get ] && echo "  interface: en0"; true\n' % log)
            os.chmod(os.path.join(folder, "route"), 0o755)
            ifconfig = os.path.join(folder, "ifconfig")
            env = dict(os.environ, PATH=folder + os.pathsep + os.environ["PATH"])
            # A DHCP address on the VLAN: the route is left as it is.
            with open(ifconfig, "w") as f:
                f.write("#!/bin/sh\necho '\tinet 192.0.2.40 netmask 0xffffff00'\n")
            os.chmod(ifconfig, 0o755)
            out = subprocess.run(["sh", "-c", route_up.cmd], env=env, timeout=10,
                                 capture_output=True, text=True).stdout
            self.assertIn("169.254 route left as it is", out)
            self.assertFalse(os.path.exists(log))
            # A self-assigned address: the route moves there, and back afterward.
            with open(ifconfig, "w") as f:
                f.write("#!/bin/sh\necho '\tinet 169.254.9.9 netmask 0xffff0000'\n")
            for step in (route_up, down[0]):
                subprocess.run(["sh", "-c", step.cmd], env=env, timeout=10)
            with open(log) as f:
                calls = f.read().splitlines()
        self.assertEqual(calls, [
            "route -n get 169.254.1.1",
            "route -n delete -net 169.254.0.0/16",
            "route -n add -net 169.254.0.0/16 -interface vlan101",
            "route -n delete -net 169.254.0.0/16",
            "route -n add -net 169.254.0.0/16 -interface en0"])
        # No Dante Primary row on a self-assigned address: the route is left alone.
        up, _d, _p, _n = trunk.plan([row(vlan=20, configure="manual", ip="192.0.2.9",
                                         mask="255.255.255.0", type="Dante Primary")],
                                    IFACES, "darwin", {}, "/state")
        self.assertFalse([s for s in up if s.text.startswith("169.254")])

    def test_linux(self):
        links = trunk.parse_ip_addr(LINUX_IP)
        self.assertEqual(links["eth1.20"]["vlan"], (20, "eth1"))
        self.assertEqual(links["eth1.20"]["ips"], [("203.0.113.41", "255.255.255.0")])
        rows = [trunk.new_address(interface="eth1", vlan=101, configure="dhcp"),
                trunk.new_address(interface="eth1", vlan=102, configure="manual",
                                  ip="198.51.100.250", mask="255.255.255.0")]
        up, down, placed, _notes = trunk.plan(rows, [{"name": "eth1"}], "linux", links,
                                              "/run/x")
        cmds = " | ".join(s.cmd for s in up)
        self.assertIn("ip link add link eth1 name eth1.101 type vlan id 101", cmds)
        self.assertIn("dhclient -1 -4", cmds)
        self.assertIn("arping -D -q -c 2 -I eth1.102 198.51.100.250", cmds)
        self.assertIn("ip addr add 198.51.100.250/24 dev eth1.102", cmds)
        self.assertIn("ip link del eth1.102", " | ".join(s.cmd for s in down))
        self.assertEqual(placed, {0: "eth1.101", 1: "eth1.102"})
        # A long parent name keeps the interface name within Linux's 15 characters.
        name, existing = trunk.vlan_interface("linux", "enx020000000001", 101, {})
        self.assertLessEqual(len(name), 15)
        self.assertFalse(existing)

    def test_windows(self):
        rows = [trunk.new_address(interface="Ethernet 2", vlan=101, configure="dhcp"),
                trunk.new_address(interface="Ethernet 2", vlan=20, configure="manual",
                                  ip="203.0.113.250", mask="255.255.255.0",
                                  dns=["203.0.113.1"])]
        up, down, placed, _notes = trunk.plan(rows, [{"name": "Ethernet 2"}], "win32", {},
                                              r"C:\state")
        text = "\n".join(s.cmd for s in up)
        self.assertIn("Add-IntelNetVLAN", text)
        self.assertIn("New-VMSwitch", text)
        self.assertIn("Set-VMNetworkAdapterVlan -ManagementOS -VMNetworkAdapterName "
                      "'NM-VLAN20' -Access", text)
        self.assertIn("-IPAddress '203.0.113.250' -PrefixLength 24", text)
        self.assertIn("Hyper-V (Windows Pro, Enterprise or", text)
        self.assertEqual(placed, {0: "NM-VLAN101", 1: "NM-VLAN20"})
        self.assertIn("Remove-VMSwitch", "\n".join(s.cmd for s in down))
        script = trunk.powershell_script(up, down, r"C:\state", 123, r"C:\r.txt")
        self.assertIn("'-WaitPid', '123'", script)
        self.assertIn("@@NM done", script)

    def test_windows_leftovers(self):
        links = {"NM-VLAN20": {}, "vEthernet (NM-VLAN30)": {}, "Ethernet": {}}
        self.assertEqual(trunk.leftovers("win32", links), ["NM-VLAN20",
                                                           "vEthernet (NM-VLAN30)"])
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(trunk.leftovers("darwin", links, state_dir=d), [])

    def test_mac_leftovers(self):
        """macOS and Linux: what the cleanup script would still remove."""
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "down.sh"), "w") as f:
                f.write("( ifconfig 'vlan5' destroy ) >/dev/null 2>&1\n"
                        "( ifconfig vlan0 -alias 192.0.2.4 ) >/dev/null 2>&1\n"
                        "( ip addr del 198.51.100.7/24 dev eth0.20 ) >/dev/null 2>&1\n"
                        "( ip link del eth0.30 ) >/dev/null 2>&1\n")
            self.assertEqual(trunk.leftovers("darwin", state_dir=d), [
                "vlan5", "192.0.2.4 on vlan0", "198.51.100.7 on eth0.20", "eth0.30"])

    def test_state_dir_readable(self):
        """The app (not root) can see the cleanup script."""
        script = trunk.shell_script([], [], "/tmp/x", 1)
        self.assertIn("chmod 755", script)
        self.assertNotIn("umask 077", script)


@unittest.skipIf(sys.platform == "win32", "the sh script runs on macOS and Linux only")
class Script(unittest.TestCase):
    """The elevated sh script, run here without rights on harmless commands."""

    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.state = os.path.join(self.folder, "state")
        self.undone = os.path.join(self.folder, "undone")
        self.down = [trunk.Step("undo", "echo undone >> %s" % self.undone)]
        ended = subprocess.Popen(["true"])
        ended.wait()
        self.pid = ended.pid  # (a process that has ended: the cleanup task runs at once)

    def run_script(self, up):
        script = trunk.shell_script(up, self.down, self.state, self.pid)
        return subprocess.run(["/bin/sh", "-c", script], capture_output=True, text=True).stdout

    def test_failed_step_removes_what_was_added(self):
        up = [trunk.Step("one", "echo hello"), trunk.Step("two", "cat", stdin="line a\n"),
              trunk.Step("optional", "false", optional=True),
              trunk.Step("three", "echo Address in use; exit 3"),
              trunk.Step("never", "echo never")]
        results, overall = trunk.parse_results(self.run_script(up), up)
        self.assertEqual(overall, "failed")
        self.assertEqual([(s.text, ok, out) for s, ok, out in results], [
            ("one", True, "hello"), ("two", True, "line a"), ("optional", False, ""),
            ("three", False, "Address in use")])
        self.assertTrue(os.path.exists(self.undone))

    def test_cleanup_task_removes_after_the_app_ends(self):
        up = [trunk.Step("one", "echo hello")]
        results, overall = trunk.parse_results(self.run_script(up), up)
        self.assertEqual(overall, "done")
        down = os.path.join(self.state, "down.sh")
        for _n in range(100):  # (the cleanup runs in the background: up to 10 s under load)
            if os.path.exists(self.undone) and not os.path.exists(down):
                break
            time.sleep(0.1)
        self.assertTrue(os.path.exists(self.undone))
        self.assertFalse(os.path.exists(down))

    def test_cleanup_task_under_launchd(self):
        """macOS: the cleanup task is a launchd job (it outlives the app however it ends);
        it removes the addresses, then its own job."""
        bin_dir = os.path.join(self.folder, "bin")
        os.makedirs(bin_dir)
        calls = os.path.join(self.folder, "launchctl-calls")
        with open(os.path.join(bin_dir, "launchctl"), "w") as f:
            f.write('#!/bin/sh\necho "$*" >> %s\n'
                    'if [ "$1" = submit ]; then shift 4; nohup "$@" >/dev/null 2>&1 & fi\n'
                    % calls)
        os.chmod(os.path.join(bin_dir, "launchctl"), 0o755)
        script = trunk.shell_script([trunk.Step("one", "echo hello")], self.down, self.state,
                                    self.pid)
        env = dict(os.environ, PATH=bin_dir + os.pathsep + os.environ["PATH"])
        subprocess.run(["/bin/sh", "-c", script], capture_output=True, env=env, timeout=10)
        lines = []
        for _n in range(40):
            if os.path.exists(calls):
                with open(calls) as f:
                    lines = f.read().splitlines()
                if len(lines) > 1:
                    break
            time.sleep(0.1)
        self.assertTrue(os.path.exists(self.undone))
        self.assertTrue(lines[0].startswith("submit -l %s -- /bin/sh " % trunk.WATCH_LABEL))
        self.assertEqual(lines[1], "remove %s" % trunk.WATCH_LABEL)

    def test_apply_logs_each_step(self):
        logged = []
        rows = [row(vlan=20, configure="manual", ip="203.0.113.250", mask="255.255.255.0")]

        def fake(script):
            self.assertIn("ipconfig set vlan20 MANUAL", script)
            return "@@NM step 0\n@@NM rc 0 0\n@@NM step 1\n@@NM rc 1 0\n@@NM step 2\n" \
                   "ipconfig: failed\n@@NM rc 2 1\n@@NM failed\n"
        old = trunk.write_log
        trunk.write_log = lambda text, path=None: None
        try:
            ok, placed, entries = trunk.apply(rows, IFACES, "darwin", {}, 1,
                                              lambda s, t: logged.append((s, t)), fake)
        finally:
            trunk.write_log = old
        self.assertFalse(ok)
        self.assertEqual(placed, {})
        self.assertIn(("error", "Add 203.0.113.250/24 on vlan20 failed: ipconfig: failed"),
                      logged)
        self.assertEqual(logged[-1][0], "error")

    def test_card_not_connected_left_out(self):
        """A row's card is not on this computer (unplugged): its rows are left out, with a
        warning, and the rest applied (macOS failed the whole change on it)."""
        rows = [row(vlan=20, configure="dhcp", interface="en7")]
        old = trunk.write_log
        trunk.write_log = lambda text, path=None: None
        try:
            ok, placed, entries = trunk.apply(rows, IFACES, "darwin", {"en0": {"mac": None}},
                                              1, None, lambda s: self.fail("ran"))
        finally:
            trunk.write_log = old
        self.assertTrue(ok)
        self.assertIn(("warning", "en7 is not connected: its Trunk Mode rows are left out"),
                      entries)
        self.assertEqual(trunk.absent_cards(rows, {}, "darwin"), [])  # (none known)

    def test_canceled_prompt(self):
        def canceled(_script):
            raise trunk.ElevationError("The administrator password dialog was canceled")
        old = trunk.write_log
        trunk.write_log = lambda text, path=None: None
        try:
            ok, _p, entries = trunk.apply([row(vlan=20, configure="dhcp")], IFACES, "darwin",
                                          {}, 1, None, canceled)
        finally:
            trunk.write_log = old
        self.assertFalse(ok)
        self.assertIn("canceled", entries[-1][1])


class Cards(unittest.TestCase):

    def test_windows_vlan_card_is_wired(self):
        """A Trunk Mode card on Windows (a Hyper-V virtual adapter) counts as wired: it is in
        Every card except Wi-Fi, not marked (virtual)."""
        from unittest import mock
        from dante_mapper import netif
        self.assertEqual(netif.TRUNK_PREFIX, trunk.PREFIX)
        card = netif.Interface("NM-VLAN 101", "192.0.2.250", "255.255.255.0")
        card.description = "Hyper-V Virtual Ethernet Adapter #2"
        other = netif.Interface("vEthernet (Default Switch)", "198.51.100.1",
                                "255.255.255.0")
        other.description = "Hyper-V Virtual Ethernet Adapter"
        with mock.patch.object(netif, "_cards", return_value=[card, other]), \
                mock.patch.object(netif, "wifi_names", return_value=set()):
            found = {i.name: i.virtual for i in netif._interfaces()}
        self.assertEqual(found, {"NM-VLAN 101": False, "vEthernet (Default Switch)": True})


class Status(unittest.TestCase):

    def test_status(self):
        links = {"vlan20": {"up": True, "mac": "02:00:00:00:00:01",
                            "ips": [("203.0.113.250", "255.255.255.0")]},
                 "vlan101": {"up": True, "ips": [("169.254.3.4", "255.255.0.0")]},
                 "vlan102": {"up": True, "ips": [("169.254.3.5", "255.255.0.0")]},
                 "vlan40": {"up": False, "ips": []}}
        rows = [row(vlan=20, configure="manual", ip="203.0.113.250", mask="255.255.255.0"),
                row(vlan=101, configure="dhcp"), row(vlan=102, configure="dhcp"),
                row(vlan=40, configure="dhcp"), row(vlan=50, configure="off"),
                row(vlan=60, configure="manual", ip="198.51.100.9", mask="255.255.255.0")]
        placed = {0: "vlan20", 1: "vlan101", 2: "vlan102", 3: "vlan40", 5: "vlan60"}
        got = trunk.status(rows, placed, links)
        self.assertEqual(got, [("ok", "Connected"), ("warning", "Self-assigned (no DHCP)"),
                               ("warning", "Self-assigned on another VLAN too"),
                               ("error", "No link"), ("info", "Off"), ("error", "Not added")])
        conflict = trunk.status(rows[:1], placed, links, {"203.0.113.250": "02:00:00:00:00:99"})
        self.assertEqual(conflict, [("error", "Address in use (02:00:00:00:00:99)")])

    def test_export_import(self):
        rows = [row(vlan=20, configure="manual", ip="203.0.113.250")]
        interfaces, back = trunk.import_text(trunk.export_text(IFACES, rows))
        self.assertEqual(interfaces, IFACES)
        self.assertEqual(back, rows)
        with self.assertRaises(ValueError):
            trunk.import_text('{"format": "other"}')


class LinkLocalRoute(unittest.TestCase):
    """The scan notes when 169.254 traffic leaves through a card with no 169.254 address."""

    def test_parse(self):
        mac = "   route to: 169.254.1.1\ndestination: 169.254.0.0\n  interface: en0\n"
        self.assertEqual(netif.parse_route_get(mac), "en0")
        linux = "169.254.1.1 dev eth0.101 src 169.254.9.9 uid 1000\n    cache\n"
        self.assertEqual(netif.parse_route_get(linux), "eth0.101")
        self.assertIsNone(netif.parse_route_get(""))

    def test_issue(self):
        from dante_mapper import topology
        own = [{"name": "en0", "ip": "198.51.100.20", "wifi": True},
               {"name": "vlan0", "ip": "169.254.9.9", "wifi": False}]
        devices = [{"id": "d1", "ips": ["169.254.65.10"]}]
        issues = []
        topology.linklocal_route_issue({"linklocal_route": "en0", "own": own}, devices, issues)
        self.assertEqual(len(issues), 1)
        self.assertIn("169.254 traffic through en0 (Wi-Fi), not vlan0", issues[0]["text"])
        self.assertIn("Network Mapper is not affected", issues[0]["text"])
        self.assertEqual(issues[0]["severity"], "info")
        for raw, devs in (({"linklocal_route": "vlan0", "own": own}, devices),
                          ({"linklocal_route": "en0", "own": own[:1]}, devices),
                          ({"linklocal_route": "en0", "own": own},
                           [{"id": "d2", "ips": ["192.0.2.5"]}]),
                          ({"linklocal_route": None, "own": own}, devices)):
            issues = []
            topology.linklocal_route_issue(raw, devs, issues)
            self.assertEqual(issues, [], raw)


class Review(unittest.TestCase):
    """Problems found in the Dec 10 review of Trunk Mode."""

    def test_dhcp_status_ignores_a_manual_rows_address(self):
        """A DHCP row is not "Connected" by another row's manual address on its interface."""
        rows = [row(vlan=101, configure="dhcp"),
                row(vlan=101, configure="manual", ip="192.0.2.254", mask="255.255.255.0")]
        links = {"vlan0": {"up": True, "mac": "02:00:00:00:00:01",
                           "ips": [("169.254.9.9", "255.255.0.0"),
                                   ("192.0.2.254", "255.255.255.0")]}}
        got = trunk.status(rows, {0: "vlan0", 1: "vlan0"}, links)
        self.assertEqual(got, [("warning", "Self-assigned (no DHCP)"), ("ok", "Connected")])

    def prefs_changed(self, old, new, applied=None):
        """MainWindow._trunk_prefs_changed on a stand-in window; returns the calls made."""
        from dante_mapper.gui import trunkwindow as tw
        from dante_mapper.gui.window import MainWindow
        calls = []

        class Controller:
            def __init__(self):
                self.applied = applied is not None
                self.last = applied

            def is_applied(self, interfaces, rows):
                return tw.TrunkController.is_applied(self, interfaces, rows)

            def apply(self, *args):
                calls.append("apply")

            def clear(self):
                calls.append("clear")

        class Fake:
            trunk = Controller()

            def _trunk_wanted(self, p=None):
                return MainWindow._trunk_wanted(self, p)
        Fake.prefs = new
        MainWindow._trunk_prefs_changed(Fake(), old, new)
        return calls

    def test_settings_ok_after_the_window_applied(self):
        """Use trunk mode turned on, the list applied from Trunk Addresses, then Settings →
        OK: applied once (one password prompt), not twice; turned off again: removed."""
        import json
        rows = [row(vlan=101, configure="dhcp")]
        on = {"beta": True, "trunk": True, "trunk_interfaces": json.dumps(IFACES),
              "trunk_addresses": json.dumps(rows)}
        off = dict(on, trunk=False)
        applied = (IFACES, trunk.clean(rows))
        self.assertEqual(self.prefs_changed(off, on, applied), [])
        self.assertEqual(self.prefs_changed(off, on), ["apply"])
        self.assertEqual(self.prefs_changed(off, off, applied), ["clear"])
        self.assertEqual(self.prefs_changed(off, off), [])

    def test_quit_leaves_removal_to_the_cleanup_task(self):
        """Quit with the cleanup task waiting: no password prompt (it removes them)."""
        from unittest import mock
        from dante_mapper.gui import trunkwindow as tw
        controller = tw.TrunkController()
        controller.applied = True
        with mock.patch.object(tw.trunk, "cleanup_running", return_value=True), \
                mock.patch.object(tw.trunk, "clear") as clear:
            self.assertTrue(controller.clear_now())
            clear.assert_not_called()
        with mock.patch.object(tw.trunk, "cleanup_running", return_value=False), \
                mock.patch.object(tw.trunk, "clear", return_value=True) as clear:
            self.assertTrue(controller.clear_now())
            clear.assert_called_once()

    def test_cleanup_running(self):
        from unittest import mock
        with mock.patch.object(trunk, "_run", return_value="/bin/sh /s/watch.sh Thu Dec\n"):
            self.assertTrue(trunk.cleanup_running("darwin", "/s"))
            self.assertFalse(trunk.cleanup_running("darwin", "/other"))

    def test_start_time_in_one_language(self):
        script = trunk.shell_script([], [], "/tmp/x", 1)
        self.assertIn("nm_start=$(LC_ALL=C ps -o lstart=", script)
        self.assertIn("$(LC_ALL=C ps -o lstart= -p 1 ", script)


class CompanySubnets(unittest.TestCase):
    """The company profile's subnets: the row's subnet, this computer's range, the check."""

    def setUp(self):
        from dante_mapper import company
        self.subnets = company.subnets({"subnets": [
            {"name": "Control Devices", "subnet": "198.51.100.0/22", "gateway": "198.51.100.1",
             "vlans": [20], "computer": "198.51.101.1 - 198.51.101.20",
             "reserved": ["198.51.101.19 - 198.51.101.19"]},
            {"name": "Dante Primary", "subnet": "169.254.0.0/16", "vlans": [20],
             "types": ["Dante Primary"],
             "computer": ["169.254.0.1 - 169.254.0.2", "169.254.200.1 - 169.254.200.9"]},
            {"name": "Endpoints", "subnet": "192.0.2.0/24", "vlans": [40]},
            {"name": "Amp Control", "subnet": "203.0.113.0/24",
             "types": ["Amplifier Control"], "computer": "203.0.113.200 - 203.0.113.210"}]})

    def test_the_rows_subnet(self):
        def name(r):
            return (trunk.company_subnet(r, self.subnets) or {}).get("name")
        self.assertEqual(name(row(vlan=20, type="Management")), "Control Devices")
        self.assertEqual(name(row(vlan=20, type="Dante Primary")), "Dante Primary")
        self.assertEqual(name(row(vlan=30, type="Amplifier Control")), "Amp Control")
        self.assertIsNone(name(row(vlan=30, type="Management")))

    def test_automatically_from_the_profile(self):
        """The top free address of this computer's range: none on the map, none reserved,
        none taken by another row; before any device was seen on the VLAN."""
        model = {"devices": [{"id": "a", "name": "AMP-1", "ips": ["198.51.101.20"]}]}
        got, why = trunk.choose(row(vlan=20, configure="auto", type="Management"), model,
                                taken=["198.51.101.18"], subnets=self.subnets)
        self.assertIsNone(why)
        self.assertEqual((got["ip"], got["mask"]), ("198.51.101.17", "255.255.252.0"))
        # The first range full (on the map): the next range.
        model = {"devices": [{"id": n, "ips": [ip]} for n, ip in enumerate(
            ("169.254.0.1", "169.254.0.2"))]}
        got, why = trunk.choose(row(vlan=20, configure="auto", type="Dante Primary"), model,
                                subnets=self.subnets)
        self.assertEqual((got["ip"], got["mask"]), ("169.254.200.9", "255.255.0.0"))
        # No range for this computer in the subnet: set it by hand.
        _got, why = trunk.choose(row(vlan=40, configure="auto"), {}, subnets=self.subnets)
        self.assertIn("gives this computer no range in Endpoints", why)
        # Without the profile: from the map, as before.
        _got, why = trunk.choose(row(vlan=20, configure="auto"), {})
        self.assertIn("No devices seen", why)

    def test_check_against_the_profile(self):
        rows = [row(vlan=20, configure="manual", ip="192.0.2.9", mask="255.255.255.0",
                    type="Management"),
                row(vlan=20, configure="manual", ip="198.51.101.19", mask="255.255.252.0",
                    type="Management")]
        problems = trunk.check(rows, IFACES, platform="darwin", subnets=self.subnets)
        found = [t for s, _i, t in problems if s == "warning"]
        self.assertIn("VLAN 20: 192.0.2.9 is outside the company subnet Control Devices "
                      "(198.51.100.0/22)", found)
        self.assertIn("VLAN 20: 198.51.101.19 is in a range the company profile reserves",
                      found)


class Window(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_stop_signal_closes_the_window(self):
        """Stopped from outside (an editor ending the run): the window closes as on Quit."""
        import signal
        from dante_mapper.gui import window as main_window
        if not hasattr(signal, "SIGTERM") or os.name == "nt":
            self.skipTest("no signals")
        closed = []

        class FakeWindow:
            def close(self):
                closed.append(True)
        before = signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGINT)
        try:
            main_window._close_on_stop(self.app, FakeWindow())
            os.kill(os.getpid(), signal.SIGTERM)
            for _n in range(20):
                self.app.processEvents()
                if closed:
                    break
                time.sleep(0.05)
        finally:
            signal.signal(signal.SIGTERM, before[0])
            signal.signal(signal.SIGINT, before[1])
            self.app.stop_tick.stop()
        self.assertEqual(closed, [True])

    def test_quit_removes_the_addresses(self):
        """Quitting removes what Trunk Mode added, and waits for it; nothing to remove: no
        password prompt."""
        from unittest import mock
        from dante_mapper.gui import trunkwindow as tw
        controller = tw.TrunkController()
        with mock.patch.object(tw.trunk, "clear", return_value=True) as clear, \
                mock.patch.object(tw.trunk, "leftovers", return_value=[]):
            self.assertTrue(controller.clear_now())
            clear.assert_not_called()
            controller.applied = True
            self.assertTrue(controller.clear_now())
            clear.assert_called_once()
            self.assertFalse(controller.applied)

    def test_vlan_choice_names_and_types_the_row(self):
        from dante_mapper.gui import trunkwindow as tw
        vlans = tw.known_vlans('{"101": {"label": "Dante Pri", "color": "#ff0000"}}',
                               {"vlan_info": {"40": {"label": "LX", "color": "teal"}}})
        self.assertEqual(vlans[101]["label"], "Dante Pri")
        self.assertEqual(vlans[40]["label"], "LX")
        window = tw.AddressesWindow(None, IFACES, [], None, MODEL, vlans,
                                    [{"name": "en7", "label": "en7", "mac": None}])
        # The list starts as given; Add Found VLANs adds the VLANs on this computer's trunk
        # port (off, on DHCP), only those the list lacks.
        self.assertEqual(window.rows, [])
        window.add_found()
        self.assertEqual([(r["vlan"], r["on"], r["configure"]) for r in window.rows],
                         [(20, False, "dhcp"), (30, False, "dhcp")])
        self.assertEqual(window.table.item(0, tw.C_STATUS).text(), "Found on the trunk")
        window.set_all(True)
        self.assertTrue(all(r["on"] for r in window.rows))
        from PySide6.QtCore import Qt
        self.assertEqual(window.table.item(1, tw.C_ON).checkState(), Qt.Checked)
        window.set_all(False)
        self.assertFalse(any(r["on"] for r in window.rows))
        window.new_address()
        n = len(window.rows) - 1
        window.set_cell(n, tw.C_VLAN, 101)
        self.assertEqual((window.rows[n]["name"], window.rows[n]["type"]),
                         ("Dante Pri", "Dante Primary"))
        self.assertIsNotNone(window.table.item(n, tw.C_VLAN).icon())
        # A type chosen by hand is kept when the VLAN changes.
        window.set_cell(n, tw.C_TYPE, "AES67")
        window.set_cell(n, tw.C_VLAN, 40)
        self.assertEqual(window.rows[n]["type"], "AES67")
        # Slash notation in the IP Address cell.
        window.table.item(n, tw.C_IP).setText("192.0.2.250/24")
        self.assertEqual((window.rows[n]["ip"], window.rows[n]["mask"],
                          window.rows[n]["configure"]),
                         ("192.0.2.250", "255.255.255.0", "manual"))
        self.assertEqual(window.table.item(n, tw.C_MASK).text(), "255.255.255.0")
        got = []
        window.done.connect(lambda i, r: got.append(r))
        window.finish()
        self.assertEqual([r["vlan"] for r in got[0]], [20, 30, 40])  # (added rows are kept)
        self.assertFalse([k for r in got[0] for k in r if k.startswith("_")])
        window.deleteLater()

    def test_add_all_vlans(self):
        """Add All VLANs: every known VLAN the list lacks (settings, profile, switches),
        off and on DHCP; those not on the trunk port say so."""
        from dante_mapper.gui import trunkwindow as tw
        vlans = {101: {"label": "Dante Pri", "color": "#ff0000"}, 30: {"label": "Wireless"}}
        window = tw.AddressesWindow(None, IFACES, [row(vlan=20, configure="dhcp")], None,
                                    MODEL, vlans, [])
        window.add_all()
        self.assertEqual([(r["vlan"], r["on"], r["configure"]) for r in window.rows],
                         [(20, True, "dhcp"), (30, False, "dhcp"), (101, False, "dhcp")])
        self.assertEqual(window.table.item(1, tw.C_STATUS).text(), "Found on the trunk")
        self.assertEqual(window.table.item(2, tw.C_STATUS).text(), "Not on the trunk port")
        self.assertEqual(window.rows[2]["name"], "Dante Pri")
        window.deleteLater()

    def test_status_buttons_and_apply(self):
        """ⓘ and ⊗ sit at the Status cell's right end; Apply keeps the window open, OK
        closes it."""
        from unittest import mock
        from dante_mapper.gui import trunkwindow as tw
        rows = [row(vlan=v, configure="dhcp") for v in (101, 102)]
        window = tw.AddressesWindow(None, IFACES, rows, None, None, {}, [])
        window.show()
        self.app.processEvents()
        self.assertEqual(window.table.columnCount(), len(tw.COLUMNS))
        self.assertEqual(tw.COLUMNS[-1], "Status")
        width = window.table.visualRect(window.table.model().index(0, tw.C_STATUS)).width()
        button = tw.StatusDelegate.button_width(window.table.fontMetrics())
        with mock.patch.object(window, "details") as details:
            window._clicked(0, tw.C_STATUS, x=width - button - button // 2)
            details.assert_called_once_with(0)
        window._clicked(0, tw.C_STATUS, x=2)  # (the text: nothing)
        self.assertEqual(len(window.rows), 2)
        window._clicked(0, tw.C_STATUS, x=width - button // 2)
        self.assertEqual([r["vlan"] for r in window.rows], [102])
        got = []
        window.done.connect(lambda i, r: got.append(r))
        window.apply_button.click()
        self.assertEqual(len(got), 1)
        self.assertTrue(window.isVisible())
        from PySide6.QtWidgets import QPushButton
        ok = next(b for b in window.findChildren(QPushButton) if b.text() == "OK")
        ok.click()  # (the button itself: its clicked(False) must not keep the window open)
        self.assertFalse(window.isVisible())
        window.deleteLater()

    def test_details_message_does_not_widen_the_list(self):
        """A long status wraps across the top: the page list keeps its width."""
        from dante_mapper.gui import trunkwindow as tw
        r = row(vlan=101, configure="manual", ip="192.0.2.254", mask="255.255.255.0")
        context = {"status": ("warning", "192.0.2.0/24 is also on vlan0 (192.0.2.0/24). "
                              "Traffic can leave the wrong interface " * 3),
                   "networks": [], "free": "", "devices": 0, "interfaces": [("en7", "en7")],
                   "vlans": {}, "mac": None}
        sheet = tw.DetailsDialog(None, r, context)
        sheet.show()
        self.app.processEvents()
        self.assertTrue(sheet.status_label.wordWrap())
        side = sheet.list.parentWidget()  # (the sidebar: a fixed width)
        self.assertEqual(side.width(), side.maximumWidth())
        self.assertLess(side.geometry().right(), sheet.stack.geometry().left())
        sheet.close()
        sheet.deleteLater()

    def test_columns_fit_a_narrow_window(self):
        from dante_mapper.gui import trunkwindow as tw
        rows = [row(vlan=v, configure="dhcp", type="Dante Secondary") for v in (101, 102)]
        window = tw.AddressesWindow(None, IFACES, rows, None, None, {}, [])
        window.resize(300, 300)  # (narrower than it may be: it keeps its minimum)
        window.show()
        self.app.processEvents()
        window.table.fitter.refit(force=True)
        self.app.processEvents()
        header = window.table.horizontalHeader()
        total = sum(header.sectionSize(c) for c in range(header.count()))
        self.assertLessEqual(total, window.table.viewport().width() + 1)
        window.close()
        window.deleteLater()

    def test_settings_page_only_when_on(self):
        """Settings lists the Trunk Mode page only while Beta and Use trunk mode are on."""
        from dante_mapper.gui import settingsdialog as sd
        dialog = sd.SettingsDialog({"beta": True, "trunk": False})
        item = dialog.list.item(sd.PAGES.index("Trunk Mode"))
        self.assertTrue(item.isHidden())
        dialog.trunk.setChecked(True)
        self.assertFalse(item.isHidden())
        dialog.show_page("Trunk Mode")
        dialog.beta.setChecked(False)  # (hidden again: back on the Beta page)
        self.assertTrue(item.isHidden())
        self.assertEqual(dialog.list.currentRow(), sd.PAGES.index("Beta"))
        dialog.deleteLater()


if __name__ == "__main__":
    unittest.main()
