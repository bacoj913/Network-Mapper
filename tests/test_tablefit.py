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


try:
    import PySide6
    del PySide6  # (only to see whether Qt is installed)
    HAVE_QT = True
except ImportError:
    HAVE_QT = False


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class UserSizedTest(unittest.TestCase):
    """Only a drag on the header makes the widths the user's: a column resized while the mouse
    is down elsewhere (a click on a page's button that refills the table) does not."""

    def test_only_a_header_drag(self):
        import os
        from unittest import mock
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QEvent, QPointF, Qt
        from PySide6.QtGui import QMouseEvent
        from PySide6.QtWidgets import QApplication, QTableWidget
        from dante_mapper.gui import tablefit
        app = QApplication.instance() or QApplication([])
        table = QTableWidget(3, 4)
        table.setHorizontalHeaderLabels(["Port", "Link", "VLAN", "Errors"])
        fitter = tablefit.fit(table)
        header = table.horizontalHeader()
        with mock.patch.object(tablefit.QGuiApplication, "mouseButtons",
                               return_value=Qt.LeftButton):
            header.resizeSection(0, 20)  # (the mouse down on a button elsewhere)
            self.assertFalse(fitter.user_sized)
            for kind in (QEvent.MouseButtonPress, QEvent.MouseButtonRelease):
                event = QMouseEvent(kind, QPointF(5, 5), QPointF(5, 5), Qt.LeftButton,
                                    Qt.LeftButton if kind == QEvent.MouseButtonPress
                                    else Qt.NoButton, Qt.NoModifier)
                fitter.eventFilter(header.viewport(), event)
                if kind == QEvent.MouseButtonPress:
                    header.resizeSection(0, 90)  # (a drag on the header's edge)
                    self.assertTrue(fitter.user_sized)
            self.assertFalse(fitter.dragging)
        table.deleteLater()
        app.processEvents()
