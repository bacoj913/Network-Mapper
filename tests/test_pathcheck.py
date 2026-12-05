"""Path checks after a scan: a VLAN interface's MTU, full-size packets, each card's route."""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from dante_mapper import demo, pathcheck, topology  # noqa: E402

IFCONFIG = """\
en17: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500
\tether 00:00:00:00:00:17
\tinet 169.254.16.5 netmask 0xffff0000 broadcast 169.254.255.255
vlan1: flags=8843<UP,BROADCAST,RUNNING,SIMPLEX,MULTICAST> mtu 1500
\tether 00:00:00:00:00:17
\tinet 192.168.40.50 netmask 0xfffffc00 broadcast 192.168.43.255
\tvlan: 1331 parent interface: en17
vlan2: flags=8843<UP,BROADCAST,RUNNING,SIMPLEX,MULTICAST> mtu 1496
\tvlan: 1341 parent interface: en17
"""

ROUTE_MAC = """   route to: 192.168.40.1
destination: default
       mask: default
    gateway: 10.0.0.1
  interface: en0
      flags: <UP,GATEWAY,DONE,STATIC,PRCLONING>
"""

ROUTE_LINUX = "192.168.40.1 dev eth1 src 192.168.40.50 uid 1000\n    cache\n"


class PathCheckTest(unittest.TestCase):
    def test_vlan_mtu(self):
        """A VLAN interface at its parent's MTU leaves no room for the tag; one 4 less does.
        A parent with VLAN_MTU carries the tag on top: no problem."""
        links = pathcheck.parse_ifconfig_links(IFCONFIG)
        self.assertEqual(links["vlan1"], {"mtu": 1500, "vlan": 1331, "parent": "en17",
                                          "vlan_mtu": False})
        self.assertEqual(pathcheck.mtu_problems(links), [
            {"card": "vlan1", "mtu": 1500, "vlan": 1331, "parent": "en17",
             "parent_mtu": 1500}])
        capable = pathcheck.parse_ifconfig_links(IFCONFIG.replace(
            "\tether 00:00:00:00:00:17\n\tinet 169",
            "\toptions=6467<RXCSUM,TXCSUM,VLAN_MTU,TSO4>\n\tether 00:00:00:00:00:17\n"
            "\tinet 169", 1))
        self.assertTrue(capable["en17"]["vlan_mtu"])
        self.assertEqual(pathcheck.mtu_problems(capable), [])
        # A VLAN interface the scan does not use (no address) is left out.
        self.assertEqual(pathcheck.mtu_problems(links, in_use={"en17"}), [])
        self.assertEqual(pathcheck.parse_linux_vlans(
            "VLAN Dev name | VLAN ID\nName-Type: VLAN_NAME_TYPE_RAW_PLUS_VID_NO_PAD\n"
            "eth0.1331      | 1331  | eth0\n"), {"eth0.1331": (1331, "eth0")})

    def test_routes(self):
        """The card the routing table uses for a card's own network; another card is a
        problem, a link-local network or Wi-Fi is not checked."""
        self.assertEqual(pathcheck.parse_route_get(ROUTE_MAC), "en0")
        self.assertEqual(pathcheck.parse_route_get(ROUTE_LINUX), "eth1")
        cards = [{"name": "vlan1", "ip": "192.168.40.50", "netmask": "255.255.252.0"},
                 {"name": "en17", "ip": "169.254.16.5", "netmask": "255.255.0.0"},
                 {"name": "en0", "ip": "10.0.0.20", "netmask": "255.255.255.0",
                  "wifi": True}]
        asked = []

        def route(ip):
            asked.append(ip)
            return "en0"
        self.assertEqual(pathcheck.route_problems(cards, route),
                         [{"card": "vlan1", "subnet": "192.168.40.0/22", "used": "en0"}])
        self.assertEqual(asked, ["192.168.40.1"])
        # Two cards on one subnet (two ports): the card used is on it too, so it is noted as
        # shared, not as a missing route.
        two = [{"name": "vlan5", "ip": "10.0.3.130", "netmask": "255.252.0.0"},
               {"name": "en17", "ip": "10.0.3.131", "netmask": "255.252.0.0"}]
        self.assertEqual(pathcheck.route_problems(two, lambda ip: "vlan5"),
                         [{"card": "en17", "subnet": "10.0.0.0/14", "used": "vlan5",
                           "shared": True}])

    def test_full_size(self):
        """A device that answers small pings but not full-size ones is reported, with
        whether a packet 4 bytes smaller gets through; one that does not answer ping at all
        is not."""
        model = topology.build(demo.raw())
        card = {"name": "en0", "ip": "192.168.1.100", "netmask": "255.255.255.0"}
        found = pathcheck.targets(model, [card])["en0"]
        self.assertTrue(0 < len(found) <= pathcheck.PER_CARD)
        first, second = found[0], found[1]

        def ping(ip, size, source):
            if ip == second[1]:
                return False  # (no answer to ping at all)
            return ip != first[1] or size <= pathcheck.TAGGED
        result = pathcheck.full_size(model, [card], ping)
        self.assertEqual(result, [{"device": first[0], "ip": first[1], "card": "en0",
                                   "tagged": True}])

    def test_on_the_map(self):
        """The results are issues on the map."""
        raw = demo.raw()
        name = topology.build(demo.raw())["devices"][0]["name"]
        raw["path_check"] = {
            "mtu": [{"card": "vlan1", "mtu": 1500, "vlan": 1331, "parent": "en17",
                     "parent_mtu": 1500}],
            "routes": [{"card": "vlan1", "subnet": "192.168.40.0/22", "used": "en0"}],
            "full_size": [{"device": name, "ip": "x", "card": "en0", "tagged": True}]}
        texts = [i["text"] for i in topology.build(raw)["issues"]]
        self.assertIn("vlan1: MTU 1500 on en17 (MTU 1500). Full-size packets are dropped. "
                      "Set vlan1's MTU to 1496", texts)
        self.assertTrue(any(t.startswith("Other programs reach 192.168.40.0/22 through en0, "
                                         "not vlan1") for t in texts))
        self.assertTrue(any(t.startswith("Full-size packets do not reach %s from en0" % name)
                            and "VLAN tag" in t for t in texts))

    def test_after_scan(self):
        """After a scan the checks run, and the map is published again with their results."""
        import argparse
        from dante_mapper import cli
        state = cli.State(argparse.Namespace(demo=False, load=None, interface=None))
        state.say = lambda line: None
        state.raw = demo.raw()
        state.model = topology.build(state.raw)
        found = {"mtu": [{"card": "vlan1", "mtu": 1500, "vlan": 1331, "parent": "en17",
                          "parent_mtu": 1500}], "routes": [], "full_size": []}
        self.assertEqual(state.check_paths(check=lambda model, cards: found), found)
        self.assertEqual(state.raw["path_check"], found)
        self.assertTrue(any("vlan1: MTU 1500" in i["text"] for i in state.model["issues"]))


class ManagementNetworkTest(unittest.TestCase):
    def test_card_not_on_the_switch_network(self):
        """A wired card off the switches' subnet (reached through a VLAN card only): the
        warning names the card, the switches' subnet and the VLAN card; with the wired card on
        it, nothing."""
        raw = demo.raw()
        raw["interfaces"] = [
            {"name": "en16", "ip": "172.16.5.20", "netmask": "255.255.0.0"},
            {"name": "vlan5", "ip": "192.168.10.98", "netmask": "255.255.255.0"}]
        model = topology.build(raw)
        m = model["management"]
        self.assertEqual((m["cards"], m["network"], m["via"]),
                         ([("en16", "172.16.5.20")], "192.168.10.0/24", "vlan5"))
        self.assertTrue(any(i["text"].startswith("en16 (172.16.5.20) is not on the switch "
                                                 "management network")
                            for i in model["issues"]))
        raw["interfaces"][0]["ip"] = "192.168.10.97"
        raw["interfaces"][0]["netmask"] = "255.255.255.0"
        self.assertIsNone(topology.build(raw)["management"])


if __name__ == "__main__":
    unittest.main()
