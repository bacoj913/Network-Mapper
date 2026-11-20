"""Naming profiles locked with a vendor key (profilelock.py)."""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from dante_mapper import colorcode, profilelock  # noqa: E402

PROFILE = json.dumps({"name": "Test", "shapes": [
    {"pattern": r"^(?P<zone>MAIN)\.(?P<side>[LR])(?P<cable>\d)\.(?P<boxes>\d-\d)$",
     "label": "{tape} {boxes}"}]})


class ProfileLockTest(unittest.TestCase):
    """A locked profile opens with its key only, and hides its contents."""

    def test_round_trip(self):
        """Locked, it reveals nothing of the convention; with the key it reads as before."""
        locked = profilelock.lock(PROFILE, "correct horse", iterations=1000)
        self.assertTrue(profilelock.is_locked(locked))
        self.assertFalse(profilelock.is_locked(PROFILE))
        self.assertNotIn("MAIN", locked)
        self.assertNotIn("tape", locked)
        text = profilelock.unlock(locked, "correct horse")
        self.assertEqual(text, PROFILE)
        profile = colorcode.load_profile(text)
        self.assertEqual(colorcode.amp_label("MAIN.L2.1-2", profile)["label"], "RED 1&2")

    def test_wrong_key_or_changed_file(self):
        """A wrong key, a changed file or something else entirely is refused."""
        locked = profilelock.lock(PROFILE, "correct horse", iterations=1000)
        with self.assertRaises(ValueError):
            profilelock.unlock(locked, "wrong")
        box = json.loads(locked)
        box["data"] = box["data"][:-4] + ("AAAA" if box["data"][-4:] != "AAAA" else "BBBB")
        with self.assertRaises(ValueError):
            profilelock.unlock(json.dumps(box), "correct horse")
        with self.assertRaises(ValueError):
            profilelock.unlock(PROFILE, "correct horse")
        with self.assertRaises(ValueError):
            profilelock.lock(PROFILE, "")

    def test_key_file(self):
        """A key file: its first line that is not empty, trimmed; an empty or huge file fails;
        the command line locks with it."""
        import os
        import tempfile
        folder = tempfile.mkdtemp()
        path = os.path.join(folder, "vendor-key.txt")
        with open(path, "w", encoding="utf-8") as f:
            f.write("\ufeff\n  correct horse  \nsecond line\n")
        self.assertEqual(profilelock.read_key_file(path), "correct horse")
        for content in ("\n \n", "x" * 5000):
            with open(path, "w", encoding="utf-8") as f:
                f.write(content)
            with self.assertRaises(ValueError):
                profilelock.read_key_file(path)
        with open(path, "w", encoding="utf-8") as f:
            f.write("correct horse\n")
        plain, locked = os.path.join(folder, "p.json"), os.path.join(folder, "p.nmprofile")
        with open(plain, "w", encoding="utf-8") as f:
            f.write(PROFILE)
        self.assertEqual(profilelock.main(["lock", plain, locked, "--key-file", path]), 0)
        with open(locked, encoding="utf-8") as f:
            self.assertEqual(profilelock.unlock(f.read(), "correct horse"), PROFILE)
        self.assertEqual(profilelock.main(["lock", plain, locked, "--key-file"]), 2)


@unittest.skipUnless(profilelock.native(), "the native core (rust/nm_core) is not installed")
class NativeTest(unittest.TestCase):
    """The native core and the Python version read each other's files."""

    def python(self, call, *args):
        native, profilelock._native = profilelock._native, None
        try:
            return call(*args)
        finally:
            profilelock._native = native

    def test_both_ways(self):
        by_python = self.python(profilelock.lock, PROFILE, "made-up key", 1000)
        self.assertEqual(profilelock.unlock(by_python, "made-up key"), PROFILE)
        by_native = profilelock.lock(PROFILE, "made-up key", 1000)
        self.assertEqual(self.python(profilelock.unlock, by_native, "made-up key"), PROFILE)
        self.assertEqual(json.loads(by_native).keys(), json.loads(by_python).keys())

    def test_same_refusals(self):
        locked = profilelock.lock(PROFILE, "made-up key", 1000)
        for text, key in ((locked, "other key"), ("{}", "k"), ("not json", "k"),
                          (locked.replace(json.loads(locked)["data"][:8], "AAAAAAAA"),
                           "made-up key")):
            with self.assertRaises(ValueError) as native:
                profilelock.unlock(text, key)
            with self.assertRaises(ValueError) as python:
                self.python(profilelock.unlock, text, key)
            self.assertEqual(str(native.exception), str(python.exception))
        with self.assertRaises(ValueError):
            profilelock.lock(PROFILE, "")


if __name__ == "__main__":
    unittest.main()
