"""Company profiles (company.py): reading them, what they fill in, and the Manager's round
trip through a locked file."""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from dante_mapper import colorcode, company, engine, logins, profilelock  # noqa: E402

EXAMPLE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "docs",
                       "example-company-profile.json")


def example():
    with open(EXAMPLE, encoding="utf-8") as f:
        return f.read()


class LoadTest(unittest.TestCase):

    def test_example(self):
        """The documented example loads, and its naming reads an amplifier name."""
        profile = company.load(example())
        self.assertEqual(profile["name"], "Example Audio Co.")
        read = colorcode.amp_label("SIDE.L.2.3-4", profile["naming"])
        self.assertEqual((read["label"], read["tape"]), ("RED/WHT 3&4", ["red", "white"]))
        self.assertEqual(company.summary(profile), "amp names, SNMPv3, SNMP communities, 1 switch, "
                         "2 device logins, Powersoft login, PA View")

    def test_plain_naming_profile(self):
        """A plain naming profile is a company profile with naming only."""
        naming = json.loads(example())["naming"]
        profile = company.load(json.dumps(naming))
        self.assertEqual(profile["name"], "Example convention")
        self.assertIsNotNone(profile["naming"])
        self.assertEqual(company.summary(profile), "amp names")

    def test_problems(self):
        data = json.loads(example())
        data["switches"]["snmp_v3"]["auth"] = "SHA-1"
        data["logins"].append({"device": "AMP", "kind": "telnet"})
        problems = company.check(data)
        self.assertEqual(len(problems), 2)
        with self.assertRaises(ValueError):
            company.load(json.dumps(data))
        with self.assertRaises(ValueError):
            company.load('{"something": "else"}')

    def test_locked_round_trip(self):
        """Locked with a vendor key, as the Manager's Save Locked… writes it."""
        text = json.dumps(company.clean(company.parse(example())))
        locked = profilelock.lock(text, "EXAMPLE-KEY-1234", iterations=1000)
        self.assertNotIn("example-auth-pass", locked)
        self.assertEqual(company.load(profilelock.unlock(locked, "EXAMPLE-KEY-1234"))["name"],
                         "Example Audio Co.")

    def test_vlan_labels(self):
        data = json.loads(example())
        data["vlans"] = {"4000": "Management", "10": "Dante Primary"}
        profile = company.load(json.dumps(data))
        self.assertEqual(profile["vlans"]["4000"], "Management")
        self.assertIn("VLAN labels", company.summary(profile))
        data["vlans"] = {"5000": "Too high"}
        self.assertTrue(company.check(data))

    def test_clean(self):
        """Empty values are left out of a saved profile."""
        data = company.template()
        data["name"] = "X"
        self.assertEqual(company.clean(data), {"company_profile": 1, "name": "X"})


SUBNETS = [
    {"name": "Control Devices", "subnet": "198.51.100.0/22", "gateway": "198.51.100.1",
     "vlans": [20], "computer": "198.51.101.1 - 198.51.101.20",
     "reserved": ["198.51.100.2 – 198.51.100.254"]},
    {"name": "Dante Primary", "subnet": "169.254.0.0/16", "vlans": [20],
     "types": ["Dante Primary"], "computer": "169.254.0.1 - 169.254.0.254"},
    {"name": "Amp Control", "subnet": "203.0.113.0/24", "types": ["Amplifier Control"],
     "computer": "203.0.113.200 - 203.0.113.210"}]


class SubnetsTest(unittest.TestCase):
    """The profile's subnets: each VLAN's subnet and this computer's range in it."""

    def test_read(self):
        got = company.subnets({"subnets": SUBNETS + [{"subnet": "not a subnet"}]})
        self.assertEqual([e["name"] for e in got],
                         ["Control Devices", "Dante Primary", "Amp Control"])
        self.assertEqual(str(got[0]["subnet"]), "198.51.100.0/22")
        self.assertEqual([str(a) for a in got[0]["computer"][0]], ["198.51.101.1",
                                                                   "198.51.101.20"])
        self.assertEqual([str(a) for a in got[0]["reserved"][0]], ["198.51.100.2",
                                                                   "198.51.100.254"])
        loaded = company.load(json.dumps({"company_profile": 1, "subnets": SUBNETS}))
        self.assertEqual(loaded["subnets"][1]["types"], ["Dante Primary"])

    def test_check(self):
        self.assertEqual(company.check({"subnets": SUBNETS}), [])
        problems = company.check({"subnets": [
            {"name": "A", "subnet": "198.51.100.0/24", "computer": "198.51.101.1"},
            {"name": "B", "subnet": "nope"},
            {"name": "C", "subnet": "192.0.2.0/24", "reserved": ["192.0.2.9 - 192.0.2.1"],
             "vlans": [5000]}]})
        self.assertEqual(len(problems), 4, problems)
        self.assertIn("outside 198.51.100.0/24", problems[0])


class ContentsTest(unittest.TestCase):
    """Settings → General → Company Profile → Show Contents…: every part as a tab, passwords
    hidden."""

    def test_tabs(self):
        from dante_mapper.gui import profileview
        data = company.parse(example())
        data["standards"] = {"subnets": [{"category": "Audio", "subnet": "10.0.0.0/16"}],
                             "qos": [["Dante Audio", "EF", 46, 5, 2, 5]],
                             "device_logins": {"logins": [{"user": "u", "password": "p"}]}}
        tabs = profileview.tabs_for(data)
        titles = [t for t, _, _ in tabs]
        self.assertEqual(titles[-3:], ["Standard Logins", "Subnets", "QoS"])
        standard = next(v for t, _, v in tabs if t == "Standard Logins")
        self.assertEqual(standard, [{"User": "u", "Password": profileview.HIDDEN}])
        self.assertIn("Switches", titles)
        self.assertEqual(profileview._text("password", "secret"), profileview.HIDDEN)
        self.assertNotIn("p", profileview._text("", {"password": "p"}).split())


class ManagerTest(unittest.TestCase):
    """The Company Profile Manager keeps what it has no fields for, and the switch logins."""

    def test_round_trip(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        self.app = QApplication.instance() or QApplication([])
        from dante_mapper.gui import profilemanager
        data = company.parse(example())
        data["standards"] = {"subnets": [{"category": "Audio", "subnet": "10.0.0.0/16"}]}
        data["vlans"] = {"10": {"label": "Dante", "color": "#ff0000", "usage": "Audio"},
                         "20": "Control"}
        data["switches"]["cli_logins"] = [{"user": "netops", "password": "a"},
                                          {"user": "admin", "password": "b"}]
        window = profilemanager.ManagerWindow()
        window.load(data)
        out = company.clean(window.data())
        self.assertEqual(out["standards"], data["standards"])
        self.assertEqual(out["vlans"], data["vlans"])
        self.assertEqual(out["switches"]["cli_logins"], data["switches"]["cli_logins"])
        self.assertEqual(company.check(out), [])
        options = company.apply_options(dict(engine.DEFAULTS), company.load(json.dumps(out)))
        self.assertEqual([x["user"] for x in options["switch_cli_logins"]], ["netops", "admin"])
        # Standard logins and the kinds ticked for them: kept with the network standards.
        # (none chosen in the profile: switches only)
        self.assertEqual([k for k, b in window.standard_use.items() if b.isChecked()],
                         ["switch"])
        window._add_standard_login({"user": "std", "password": "s"})
        window.standard_use["ccm"].setChecked(True)
        out = company.clean(window.data())
        device = out["standards"]["device_logins"]
        self.assertEqual(device["logins"], [{"user": "std", "password": "s"}])
        self.assertEqual(device["use"], ["switch", "ccm"])
        self.assertEqual(out["standards"]["subnets"], data["standards"]["subnets"])
        window.load(out)
        self.assertFalse(window.standard_use["powersoft"].isChecked())
        self.assertTrue(window.standard_use["ccm"].isChecked())
        window.close()


class ApplyTest(unittest.TestCase):
    """What a company profile fills in: only what the user has not set."""

    def test_standard_device_logins_for_switches(self):
        """The standard device logins are kept apart from the switch logins: tried first, on
        the kinds of device ticked for them (logins.standard_for)."""
        profile = {"company_profile": 1,
                   "switches": {"cli_logins": [{"user": "netops", "password": "a"}]},
                   "standards": {"device_logins": {"logins": [
                       {"user": "admin", "password": "b", "note": "standard"},
                       {"user": "netops", "password": "a"}, "not a login"]}}}
        options = company.apply_options(dict(engine.DEFAULTS),
                                        company.load(json.dumps(profile)))
        self.assertEqual(options["switch_cli_logins"], [{"user": "netops", "password": "a"}])
        self.assertEqual(options["standard_logins"], [{"user": "admin", "password": "b"},
                                                      {"user": "netops", "password": "a"}])
        self.assertEqual(options["standard_for"], ["switch"])  # (none chosen: switches only)
        cli = engine.switch_cli(options)
        self.assertEqual([x["user"] for x in cli["standard"]], ["admin", "netops"])
        profile["standards"]["device_logins"]["use"] = ["ccm"]
        options = company.apply_options(dict(engine.DEFAULTS),
                                        company.load(json.dumps(profile)))
        self.assertEqual(engine.switch_cli(options)["standard"], [])  # (switches not ticked)

    def setUp(self):
        self.profile = company.load(example())

    def test_fills_defaults(self):
        options = company.apply_options(dict(engine.DEFAULTS), self.profile)
        self.assertEqual((options["read_community"], options["write_community"]),
                         ("example-ro", "example-rw"))
        self.assertEqual(options["snmp_v3"]["user"], "netmapper")
        self.assertEqual(options["switches"], ["192.168.10.2"])
        self.assertEqual([x["device"] for x in options["logins"]],
                         ["SW-FOH-PRI", "192.168.10.40"])

    def test_user_first(self):
        own = dict(engine.DEFAULTS, read_community="mine", snmp_v3={"user": "me"},
                   unica_user="tech", unica_password="pw",
                   logins=[{"device": "SW-FOH-PRI", "kind": "snmpv3", "user": "me"}])
        options = company.apply_options(own, self.profile)
        self.assertEqual(options["read_community"], "mine")
        self.assertEqual(options["snmp_v3"], {"user": "me"})
        self.assertEqual(options["unica_user"], "tech")
        self.assertEqual(options["logins"][0]["user"], "me")  # found first by logins.find
        resolved = logins.resolve(options["logins"], {"switches": [
            {"name": "SW-FOH-PRI", "ip": "10.0.0.2"}], "devices": []})
        self.assertEqual(logins.find(resolved, "snmpv3", "10.0.0.2")["user"], "me")

    def test_no_profile(self):
        self.assertEqual(company.apply_options({"a": 1}, None), {"a": 1})

    def test_color_code_layer(self):
        """PA View: the defaults, then the company's, then this computer's settings."""
        rules = colorcode.merged({"stage_left": "green"}, {"stage_left": "violet",
                                                           "spare": "white"})
        self.assertEqual((rules["stage_left"], rules["spare"]), ("green", "white"))


if __name__ == "__main__":
    unittest.main()
