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

    def test_glass_keeps_table_headers_in_place(self):
        """The glass never changes a table's viewport margins: its headers sit in them (Flows:
        the transmitter and receiver names went out of sight)."""
        from PySide6.QtCore import QEvent
        from PySide6.QtWidgets import QTableWidget
        table = QTableWidget(3, 2)
        table.setHorizontalHeaderLabels(["A", "B"])
        table.resize(300, 200)
        table.show()
        APP.processEvents()
        margins = table.viewportMargins()
        self.assertGreater(margins.top(), 0)
        console._Screens().eventFilter(table, QEvent(QEvent.Show))
        table._glass._place()
        self.assertEqual(table.viewportMargins(), margins)
        table.close()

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


class PlasmaTest(unittest.TestCase):
    """Settings → Appearance → Style → Plasma."""

    def tearDown(self):
        theme.set_mode(True, style="flat")

    def test_screens_always_dark_chassis_from_the_dark_setting(self):
        theme.set_mode(False, style="plasma")
        self.assertTrue(theme.is_dark())  # (the screens)
        self.assertEqual(theme.base_colors(False), theme.PLASMA_LIGHT)  # (slate)
        self.assertTrue(console.on() and console.plasma() and console.slate())
        self.assertEqual(console.key_ink(), console.SLATE_INK)  # (cream keys, dark labels)
        theme.set_mode(True, style="plasma")
        self.assertEqual(theme.base_colors(True), theme.PLASMA_DARK)
        self.assertFalse(console.slate())
        self.assertIsNone(console.key_ink())
        self.assertEqual(theme.PLASMA_DARK["base"], theme.PLASMA_LIGHT["base"])  # (black)

    def test_crt_overlay(self):
        """CRT: the Console style (every Console check true) with curved glass over it."""
        theme.set_mode(True, False, True, "crt")
        self.assertEqual(theme.MODE["style"], "console")
        self.assertEqual(theme.style_name(), "crt")
        self.assertTrue(console.on() and console.tube())
        tube = console._glass(200, 120, True)
        theme.set_mode(True, False, True, "console")
        self.assertFalse(console.tube())
        self.assertEqual(theme.style_name(), "console")
        flat = console._glass(200, 120, True)
        self.assertNotEqual(tube, flat)  # (the curved reflection: CRT only)
        theme.set_mode(True, False, True, theme.style_name())
        self.assertFalse(console.tube())

    def test_plasma_glass_not_the_crt(self):
        theme.set_mode(True, style="console")
        crt = console._glass(60, 40, True)
        theme.set_mode(True, style="plasma")
        plasma = console._glass(60, 40, True)
        self.assertIsNot(crt, plasma)
        self.assertNotEqual(crt, plasma)

    def test_trail_of_what_went_dark(self):
        """What was lit and is dark now leaves a trail; an unchanged frame leaves none new."""
        from PySide6.QtGui import QPixmap
        theme.set_mode(True, style="plasma")
        glow = console.Glow()
        lit = QPixmap(40, 20)
        lit.fill(QColor("#ff8000"))
        dark = QPixmap(40, 20)
        dark.fill(QColor("#000000"))
        self.assertIsNone(glow._trail(lit))  # (no frame before it)
        trail = glow._trail(dark)
        self.assertIsNotNone(trail)
        self.assertGreater(QColor(trail.pixel(5, 5)).red(), 200)  # (the orange that went)
        glow.trail_at -= console.TRAIL_TIME  # (its fade over)
        self.assertIsNone(glow._trail(dark))

    def test_style_offered(self):
        from dante_mapper.gui import settingsdialog
        self.assertIn("plasma", dict(settingsdialog.UI_STYLES))
        self.assertIn("plasma", theme.STYLES)


class ClassicTest(unittest.TestCase):
    """Settings → Appearance → Style → Classic."""

    def tearDown(self):
        theme.set_mode(True, style="flat")

    def test_light_only_square_corners_no_glass(self):
        theme.set_mode(True, style="classic")
        self.assertFalse(theme.is_dark())  # (light only)
        self.assertEqual(theme.base_colors(False), theme.CLASSIC)
        self.assertTrue(console.on() and console.classic())
        sheet = theme.stylesheet({k: v for k, v in theme.CLASSIC.items()} | {
            "up_arrow": "", "down_arrow": "", **{k: "#000000" for k in theme.STATUS}})
        self.assertNotRegex(sheet, r"radius: *[1-9]")  # (square corners)
        self.assertIn(console.CLASSIC_PICK, sheet)  # (navy selection)
        image = QImage(60, 40, QImage.Format_ARGB32_Premultiplied)
        image.fill(0)
        with QPainter(image) as p:
            console.crt(p, QRectF(0, 0, 60, 40))
        self.assertEqual(image.pixel(0, 0), 0)  # (no CRT glass)

    def test_bevel(self):
        """A module's edge: white top and left, dark bottom and right."""
        theme.set_mode(False, style="classic")
        image = QImage(20, 20, QImage.Format_ARGB32_Premultiplied)
        image.fill(QColor("#c0c0c0"))
        with QPainter(image) as p:
            console.edges(p, QRectF(0, 0, 20, 20), 6)
        self.assertEqual(QColor(image.pixel(5, 0)).name(), "#ffffff")
        self.assertEqual(QColor(image.pixel(5, 19)).name(), "#404040")
