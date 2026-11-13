"""The code's style: pycodestyle (lines up to 100 characters) and pyflakes (no unused imports
or undefined names). Skipped where they are not installed (pip install pycodestyle pyflakes)."""

import os
import subprocess
import sys
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
SOURCES = [os.path.join(ROOT, "dante_mapper"), os.path.join(ROOT, "tests")]


def _available(module):
    """True if `module` can be imported here."""
    try:
        __import__(module)
        return True
    except ImportError:
        return False


class StyleTest(unittest.TestCase):
    """The whole code base passes the style checkers."""
    def check(self, module, *args):
        """Run a checker over the sources: it must find nothing (skipped if it is not installed)."""
        if not _available(module):
            self.skipTest("%s is not installed" % module)
        result = subprocess.run([sys.executable, "-m", module, *args, *SOURCES],
                                capture_output=True, text=True, cwd=ROOT)
        self.assertEqual(result.stdout + result.stderr, "", "%s found problems" % module)

    def test_pycodestyle(self):
        """pycodestyle finds nothing, with setup.cfg's settings (lines up to 100 characters)."""
        self.check("pycodestyle", "--config=" + os.path.join(ROOT, "setup.cfg"))

    def test_pyflakes(self):
        """pyflakes finds nothing: no unused imports or undefined names."""
        self.check("pyflakes")


if __name__ == "__main__":
    unittest.main()
