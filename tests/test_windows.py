"""The built Windows app: no console windows from the commands it runs, and a log file when
there is no console to print to."""

import os
import re
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from dante_mapper import cli, netif  # noqa: E402

PACKAGE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "dante_mapper")


class HiddenTest(unittest.TestCase):

    def test_every_command_hidden(self):
        """Every subprocess.run in the app passes netif.hidden() (macOS-only osascript and the
        self-test aside): on Windows each would otherwise open a console window."""
        missing = []
        for folder, _, files in os.walk(PACKAGE):
            for name in files:
                if not name.endswith(".py") or name == "selftest.py":
                    continue
                path = os.path.join(folder, name)
                with open(path, encoding="utf-8") as f:
                    text = f.read()
                for m in re.finditer(r"subprocess\.(run|Popen|call|check_output)\(", text):
                    call = text[m.start():text.find(")\n", m.start()) + 1]
                    if "hidden()" not in call and "osascript" not in call:
                        missing.append("%s: %s" % (name, call.splitlines()[0]))
        self.assertEqual(missing, [])

    def test_not_windows(self):
        self.assertEqual(netif.hidden() if sys.platform != "win32" else {}, {})


class LogFileTest(unittest.TestCase):

    def test_out_without_console(self):
        """With no console (the built app), out() writes to the log file."""
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "sub", "nm.log")
            with mock.patch.object(cli, "log_path", return_value=path), \
                    mock.patch.object(sys, "stdout", None):
                cli.out("Scanning on Ethernet (10.0.0.5)")
            with open(path, encoding="utf-8") as f:
                self.assertIn("Scanning on Ethernet (10.0.0.5)", f.read())

    def test_windows_path(self):
        with mock.patch.object(sys, "platform", "win32"), \
                mock.patch.dict(os.environ, {"LOCALAPPDATA": "C:\\Users\\a\\AppData\\Local"}):
            self.assertTrue(cli.log_path().endswith(os.path.join("Network Mapper",
                                                                 "Network Mapper.log")))


if __name__ == "__main__":
    unittest.main()
