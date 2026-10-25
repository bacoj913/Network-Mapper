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


if __name__ == "__main__":
    unittest.main()
