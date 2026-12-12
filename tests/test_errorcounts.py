"""errorcounts: a counter's error shown as times seen after Clear Log."""

import unittest

from dante_mapper import errorcounts as ec


def issue(value):
    return {"severity": "warning", "text": "SW-STAGE Gi1/0/6: input errors (cable fault?)",
            "counter": {"key": "sw1:6:in_errors", "value": value}}


class ErrorCountsTest(unittest.TestCase):
    def test_before_any_clear_no_count(self):
        state = ec.new_state()
        self.assertEqual(ec.follow([issue(1342)], state), [issue(1342)])

    def test_returns_once_while_it_stays(self):
        state = ec.new_state()
        ec.cleared([issue(1342)], state)
        self.assertEqual(ec.follow([issue(1342)], state), [])
        shown = ec.follow([issue(1350)], state)
        self.assertTrue(shown[0]["text"].endswith("returned 1 time"))
        shown = ec.follow([issue(1400)], state)  # (still listed: not counted again)
        self.assertTrue(shown[0]["text"].endswith("returned 1 time"))

    def test_counts_again_after_each_clear(self):
        state = ec.new_state()
        ec.cleared([issue(10)], state)
        ec.follow([issue(12)], state)
        ec.cleared([issue(12)], state)
        self.assertEqual(ec.follow([issue(12)], state), [])
        shown = ec.follow([issue(20)], state)
        self.assertTrue(shown[0]["text"].endswith("returned 2 times"))

    def test_switch_restart(self):
        state = ec.new_state()
        ec.cleared([issue(500)], state)
        self.assertEqual(ec.follow([issue(3)], state), [])
        self.assertEqual(ec.follow([issue(3)], state), [])
        self.assertEqual(len(ec.follow([issue(4)], state)), 1)

    def test_other_issues_pass(self):
        other = {"severity": "error", "text": "VLAN mismatch"}
        self.assertEqual(ec.follow([other], ec.new_state()), [other])


if __name__ == "__main__":
    unittest.main()
