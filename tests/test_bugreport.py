"""Help → Report a Bug…: the report file and the links (bugreport)."""

import os
import tempfile
import unittest
import zipfile
from urllib.parse import parse_qs, urlparse

from dante_mapper import bugreport


class RedactTest(unittest.TestCase):

    def test_secrets_removed(self):
        settings = {"pref_read_community": "s3cr3t", "unica_password": "pw123",
                    "pref_logins": '[{"device": "AMP-1", "user": "admin", "password": "x9z"}]',
                    "nested": {"snmp_user": "bob", "auth_key": "k3y"},
                    "pref_dark": True, "text_size": 13}
        out = bugreport.redact(settings)
        self.assertEqual(out["pref_read_community"], bugreport.HIDDEN)
        self.assertEqual(out["unica_password"], bugreport.HIDDEN)
        self.assertEqual(out["pref_logins"], bugreport.HIDDEN)
        self.assertEqual(out["nested"], {"snmp_user": bugreport.HIDDEN,
                                         "auth_key": bugreport.HIDDEN})
        self.assertIs(out["pref_dark"], True)
        self.assertEqual(out["text_size"], 13)

    def test_json_text_followed(self):
        out = bugreport.redact({"workspaces": '{"Mine": {"password": "abc"}}'})
        self.assertNotIn("abc", out["workspaces"])

    def test_secret_values(self):
        values = bugreport.secret_values(
            {"pref_logins": '[{"user": "admin", "password": "x9z"}]', "a_key": "ab"})
        self.assertEqual(values, {"admin", "x9z"})


class ReportFileTest(unittest.TestCase):

    def test_zip(self):
        folder = tempfile.mkdtemp()
        log = os.path.join(folder, "app.log")
        with open(log, "w") as f:
            f.write("snmp community s3cr3t answered\n")
        text = bugreport.report_text("It froze", "1.0", cards=[{"name": "en0", "ip": "10.0.0.2"}],
                                     errors=["No PTP clock leader"], scan_log=["line"],
                                     settings={"pref_read_community": "s3cr3t"})
        path = os.path.join(folder, "bug.zip")
        names = bugreport.write_zip(path, text, log, "a,b\n", {"devices": []}, {"s3cr3t"})
        self.assertEqual(names, ["report.txt", "app.log", "events.csv", "map.json"])
        with zipfile.ZipFile(path) as z:
            everything = b"".join(z.read(n) for n in z.namelist())
            report = z.read("report.txt").decode()
        self.assertNotIn(b"s3cr3t", everything)
        for part in ("It froze", "en0", "No PTP clock leader", "Network Mapper 1.0"):
            self.assertIn(part, report)

    def test_no_map_unless_asked(self):
        path = os.path.join(tempfile.mkdtemp(), "bug.zip")
        self.assertEqual(bugreport.write_zip(path, "report"), ["report.txt"])


class LinksTest(unittest.TestCase):

    def test_subject(self):
        self.assertEqual(bugreport.subject(""), "Network Mapper bug report")
        self.assertEqual(bugreport.subject("Map flickers\nmore"),
                         "Network Mapper bug: Map flickers")

    def test_mailto(self):
        url = bugreport.mailto_url("a@b.com", "Subject here", "Line 1\nLine 2")
        parts = urlparse(url)
        self.assertEqual(parts.scheme, "mailto")
        self.assertEqual(parts.path, "a@b.com")
        self.assertEqual(parse_qs(parts.query)["body"], ["Line 1\nLine 2"])

    def test_issue(self):
        url = bugreport.issue_url("https://github.com/o/r", "Crash on scan", "2.0")
        self.assertTrue(url.startswith("https://github.com/o/r/issues/new?"))
        query = parse_qs(urlparse(url).query)
        self.assertEqual(query["title"], ["Network Mapper bug: Crash on scan"])
        self.assertIn("Network Mapper 2.0", query["body"][0])


if __name__ == "__main__":
    unittest.main()
