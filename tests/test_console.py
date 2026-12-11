"""Settings → Appearance → Style → Console: its colors, its style sheet and its look on the
pages (a module raised, a problem's outline in its color)."""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QRectF  # noqa: E402
from PySide6.QtGui import QColor, QImage, QPainter  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402
from dante_mapper.gui import console, theme  # noqa: E402

APP = QApplication.instance() or QApplication([])


class ConsoleTest(unittest.TestCase):
    def tearDown(self):
        theme.set_mode(True, False, True, "flat")

    def names(self, dark):
        return {k: v.name() for k, v in theme.colors(dark).items()}

    def test_colors(self):
        """Console: its own chassis and screen colors in both themes; Flat as before."""
        theme.set_mode(True, False, True, "flat")
        self.assertFalse(console.on())
        self.assertEqual(self.names(True)["window"], theme.DARK["window"])
        theme.set_mode(True, False, True, "console")
        self.assertTrue(console.on())
        self.assertEqual(self.names(True)["base"], theme.CONSOLE_DARK["base"])
        self.assertEqual(self.names(True)["accent"], "#e8642a")  # (keys lit orange)
        theme.set_mode(False, False, True, "console")
        light = self.names(False)
        self.assertEqual(light["window"], theme.CONSOLE_LIGHT["window"])
        # The status colors: deeper on the light blue screens, and readable there.
        for key in ("ok", "warning", "error", "info"):
            self.assertGreaterEqual(theme.contrast(light[key], light["base"]), 4.5, key)

    def test_unknown_style(self):
        theme.set_mode(True, False, True, "neon")
        self.assertEqual(theme.MODE["style"], "flat")

    def test_sheet(self):
        """The Console sheet: square corners (2 px), classic scroll bars with their arrows and
        checkered track as files, embossed alternate rows; Flat keeps its rounded corners."""
        for dark in (True, False):
            theme.set_mode(dark, False, True, "console")
            sheet = theme.stylesheet(self.names(dark))
            self.assertNotIn("border-radius: 6px", sheet)
            self.assertIn("QScrollBar:vertical { width: 17px", sheet)
            self.assertIn("::item:alternate", sheet)
            for name in ("a_up", "a_down", "a_left", "a_right", "checker"):
                path = console._assets(dark)[name]
                self.assertTrue(os.path.exists(path), path)
                self.assertIn(path, sheet)
        theme.set_mode(True, False, True, "flat")
        self.assertIn("border-radius: 6px", theme.stylesheet(self.names(True)))

    def test_module_mark(self):
        """A raised module with a problem: its outline in the problem's color."""
        theme.set_mode(True, False, True, "console")
        image = QImage(60, 60, QImage.Format_ARGB32)
        image.fill(QColor("#2a2e34"))
        with QPainter(image) as p:
            console.module(p, QRectF(10, 10, 40, 40), 6, QColor("#24282e"),
                           QColor("#e24b4b"))
        edge = image.pixelColor(30, 10)
        self.assertGreater(edge.red(), edge.green() + 60)


if __name__ == "__main__":
    unittest.main()


class CrtGlassTest(unittest.TestCase):
    def test_glass_only_in_console(self):
        """The CRT glass: drawn once for each size; nothing drawn outside the Console style."""
        image = QImage(120, 80, QImage.Format_ARGB32_Premultiplied)
        before = theme.MODE.get("style")
        try:
            theme.MODE["style"] = "flat"
            image.fill(0)
            with QPainter(image) as p:
                console.crt(p, QRectF(0, 0, 120, 80))
            self.assertEqual(image.pixel(0, 0), 0)
            theme.MODE["style"] = "console"
            with QPainter(image) as p:
                console.crt(p, QRectF(0, 0, 120, 80))
            self.assertNotEqual(image.pixel(0, 0), 0)  # (a rounded corner: the bezel)
            self.assertIs(console._glass(120, 80, theme.is_dark()),
                          console._glass(120, 80, theme.is_dark()))
        finally:
            theme.MODE["style"] = before

    def test_no_glass_on_table_headers(self):
        """A table's screen gets the glass; its column headers do not."""
        from PySide6.QtCore import QEvent
        from PySide6.QtWidgets import QTableWidget
        table = QTableWidget(3, 2)
        screens = console._Screens()
        show = QEvent(QEvent.Show)
        for widget in (table, table.horizontalHeader(), table.verticalHeader()):
            screens.eventFilter(widget, show)
        self.assertIsNotNone(getattr(table, "_glass", None))
        self.assertIsNone(getattr(table.horizontalHeader(), "_glass", None))
        self.assertIsNone(getattr(table.verticalHeader(), "_glass", None))

    def test_details_glass_over_its_text_only(self):
        """Details: the glass covers its text, not its title and keys."""
        from PySide6.QtCore import QEvent
        from PySide6.QtWidgets import QTextBrowser, QWidget

        class DetailsPanel(QWidget):
            def __init__(self):
                super().__init__()
                self.body = QTextBrowser(self)
        panel = DetailsPanel()
        console._Screens().eventFilter(panel, QEvent(QEvent.Show))
        self.assertIs(panel._glass.parent(), panel.body)
        self.assertIs(panel._glass.over, panel.body.viewport())
