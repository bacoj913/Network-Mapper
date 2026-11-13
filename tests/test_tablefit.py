"""Table columns fitted to the window (gui/tablefit)."""

import unittest

from dante_mapper.gui.tablefit import MIN_COLUMN, fit_widths


class FitWidthsTest(unittest.TestCase):

    def test_spare_width_goes_to_the_last_column(self):
        self.assertEqual(fit_widths([100, 80, 50], 400), [100, 80, 220])

    def test_widest_columns_are_narrowed_first(self):
        widths = fit_widths([400, 70, 300, 80], 600)
        self.assertLessEqual(sum(widths), 600)
        self.assertEqual(widths[1], 70)  # the short columns keep their widths
        self.assertEqual(widths[3], 80)
        self.assertEqual(widths[0], widths[2])

    def test_floors(self):
        widths = fit_widths([400, 300, 300], 500, floors=[200, MIN_COLUMN, MIN_COLUMN])
        self.assertGreaterEqual(widths[0], 200)
        self.assertLessEqual(sum(widths), 500)

    def test_floors_too_wide_shrink_in_proportion(self):
        widths = fit_widths([200, 200], 100, floors=[100, 100])
        self.assertEqual(widths, [50, 50])

    def test_empty(self):
        self.assertEqual(fit_widths([], 300), [])


if __name__ == "__main__":
    unittest.main()
