"""View modes as plugins (views/): the registry, and switching views in the window, each with
its own workspace."""

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from dante_mapper import demo, topology, views  # noqa: E402

try:
    import PySide6
    del PySide6
    HAVE_QT = True
except ImportError:
    HAVE_QT = False


class RegistryTest(unittest.TestCase):

    def test_builtin_views(self):
        self.assertEqual([v.key for v in views.views()][:2], ["audio", "pa"])
        self.assertTrue(views.get("pa").pa_layout)
        self.assertEqual(views.get("no-such-view").key, "audio")  # (an unknown key: Network View)

    def test_lighting_view(self):
        """Lighting View: lighting control (by maker, product, protocol or name) and the
        network equipment, not audio devices or smart home lights."""
        lighting = views.get("lighting")
        self.assertEqual(lighting.key, "lighting")
        for d in ({"manufacturer": "Electronic Theatre Controls", "kind": "other"},
                  {"model": "grandMA3 light", "kind": "other"},
                  {"manufacturer": "Luminex", "model": "GigaCore 16Xt", "kind": "other"},
                  {"name": "LIGHTING-DESK", "kind": "other"},
                  {"name": "LX NODE 1", "kind": "other"},
                  {"model": "Art-Net node", "kind": "other"},
                  {"name": "SW-FOH", "kind": "network"}):
            self.assertTrue(lighting.shows(d), d)
        for d in ({"manufacturer": "Signify", "model": "Hue Bridge", "kind": "other"},
                  {"name": "Philips lighting hub", "kind": "other"},
                  {"manufacturer": "Powersoft", "name": "AMP-1", "kind": "amplifier"},
                  {"manufacturer": "Clear-Com", "kind": "other"},
                  {"name": "ROBERT-PC", "kind": "other"},
                  {"name": "etcetera", "kind": "other"}):
            self.assertFalse(lighting.shows(d), d)
        demo_model = topology.build(demo.raw())
        shown = [d["name"] for d in demo_model["devices"] if lighting.shows(d)
                 and d["kind"] not in ("network", "self")]
        self.assertEqual(shown, ["LIGHTING-DESK", "LX-NODE-1"])

    def test_register_a_view(self):
        class Lighting(views.View):
            key = "test-lighting"
            title = "Test Lighting View"

            def shows(self, device):
                return device.get("role") == "Lighting console"
        try:
            views.register(Lighting)
            self.assertIn("test-lighting", [v.key for v in views.views()])
            self.assertTrue(views.get("test-lighting").shows({"role": "Lighting console"}))
            self.assertFalse(views.get("test-lighting").shows({"role": "Console"}))
            with self.assertRaises(ValueError):
                views.register(Lighting)  # (a key once only)
        finally:
            views._REGISTRY.pop("test-lighting", None)
        with self.assertRaises(ValueError):
            views.register(type("NoKey", (views.View,), {}))


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class WindowViewsTest(unittest.TestCase):

    def setUp(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QSettings
        from PySide6.QtWidgets import QApplication
        QApplication.instance() or QApplication([])
        QSettings.setDefaultFormat(QSettings.IniFormat)
        self.tmp = tempfile.TemporaryDirectory()
        QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def window(self):
        from dante_mapper.gui import window
        win = window.MainWindow({"demo": True})
        win.set_model(topology.build(demo.raw()))
        return win

    def test_each_view_keeps_its_workspace(self):
        win = self.window()
        self.assertEqual(win.view_mode, "audio")
        win.tabs.setCurrentIndex(window_page("Devices"))  # Network View left on Devices
        win.set_view("pa")
        self.assertTrue(win.act_pa.isChecked())
        self.assertEqual(win.view_box.currentData(), "pa")
        self.assertEqual(win.network_view, "both")  # (PA View's default workspace)
        win.tabs.setCurrentIndex(window_page("Clock"))  # PA View left on Clock
        win.set_view("audio")
        self.assertFalse(win.act_pa.isChecked())
        self.assertEqual(win.tabs.currentIndex(), window_page("Devices"))
        win.set_view("pa")
        self.assertEqual(win.tabs.currentIndex(), window_page("Clock"))
        win.close()

    def test_pa_shortcut_and_menu_switch_views(self):
        win = self.window()
        win.act_pa.trigger()  # (Ctrl+Shift+P)
        self.assertEqual(win.view_mode, "pa")
        win.view_actions["audio"].trigger()
        self.assertEqual((win.view_mode, win.act_pa.isChecked()), ("audio", False))
        win.close()

    def test_started_with_pa_view_on(self):
        """Settings from before views were plugins: PA View was on, so the app opens in it."""
        from dante_mapper.gui import window
        win = window.MainWindow({"demo": True})
        win.settings.setValue("pa_view", True)
        win.settings.remove("view_mode")
        win.settings.sync()
        win.close()
        again = window.MainWindow({"demo": True})
        self.assertEqual((again.view_mode, again.act_pa.isChecked()), ("pa", True))
        again.close()

    def test_workspace_brings_its_view(self):
        win = self.window()
        win.use_workspace("PA System")
        self.assertEqual(win.view_mode, "pa")
        win.use_workspace("Default")
        self.assertEqual(win.view_mode, "audio")
        win.close()


def window_page(name):
    from dante_mapper.gui import window
    return window.PAGES.index(name)


if __name__ == "__main__":
    unittest.main()
