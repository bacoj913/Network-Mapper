"""Updates: which release is newer, this computer's file, a checked download, and the update
window."""

import hashlib
import io
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from dante_mapper import updates  # noqa: E402

try:
    import PySide6
    HAVE_QT = bool(PySide6)
except ImportError:
    HAVE_QT = False


def files(suffix=""):
    names = ["NetworkMapper-Windows%s-Setup.exe", "NetworkMapper-Windows%s.exe",
             "NetworkMapper-macOS-AppleSilicon%s.pkg", "NetworkMapper-macOS-AppleSilicon%s.dmg",
             "NetworkMapper-macOS-Intel%s.pkg", "NetworkMapper-macOS-Intel%s.dmg",
             "NetworkMapper-Linux-x86_64%s.deb", "NetworkMapper-Linux-x86_64%s.AppImage"]
    return [{"name": n % suffix, "browser_download_url": "https://example.invalid/" + n % suffix,
             "size": 10} for n in names]


RELEASES = [
    {"tag_name": "beta-pr-12", "prerelease": True, "published_at": "2026-11-20T10:00:00Z",
     "target_commitish": "bbb", "assets": files("-Beta-PR12"), "body": "Beta notes"},
    {"tag_name": "1.2.0", "prerelease": False, "published_at": "2026-11-10T10:00:00Z",
     "assets": files(), "body": "## New\n- Wireless packs"},
    {"tag_name": "1.0.0", "prerelease": False, "published_at": "2026-10-01T10:00:00Z",
     "assets": files()},
    {"tag_name": "draft", "draft": True},
]


class NewerTest(unittest.TestCase):
    def test_versions(self):
        self.assertGreater(updates.version_key("1.10.0"), updates.version_key("1.9.2"))
        self.assertEqual(updates.version_key("v1.2"), (1, 2, 0, 0))
        self.assertEqual(updates.version_key("V0.1.5"), (0, 1, 5, 0))
        self.assertIsNone(updates.version_key("beta-pr-12"))

    def test_newer(self):
        found = updates.releases(get=lambda url: RELEASES)
        self.assertNotIn("draft", [r["tag_name"] for r in found])
        built = {"commit": "aaa", "date": "2026-11-15T00:00:00Z"}
        self.assertEqual(updates.newer(found, "1.0.0", built=built)["tag_name"], "1.2.0")
        self.assertIsNone(updates.newer(found, "1.2.0", built=built))
        # Betas: one published after this build, from another commit.
        self.assertEqual(updates.newer(found, "1.2.0", beta=True, built=built)["tag_name"],
                         "beta-pr-12")
        self.assertIsNone(updates.newer(found, "1.2.0", beta=True,
                                        built={"commit": "bbb", "date": built["date"]}))
        self.assertIsNone(updates.newer(found, "1.2.0", beta=True, built={}))  # (from source)

    def test_release_tag(self):
        """This version's notes are found under its tag with or without a "v"."""
        tags = {"v0.1.2": {"tag_name": "v0.1.2", "body": "Notes"}}

        def get(url):
            name = url.rsplit("/", 1)[1]
            if name not in tags:
                raise updates.UpdateError("404")
            return tags[name]
        self.assertEqual(updates.release("0.1.2", get)["tag_name"], "v0.1.2")
        self.assertEqual(updates.release("v0.1.2", get)["tag_name"], "v0.1.2")
        self.assertIsNone(updates.release("1.0.0", get))
        found = updates.releases(get=lambda url: [{"tag_name": "v0.1.1"}])
        self.assertEqual(updates.newer(found, "0.1.0", built={})["tag_name"], "v0.1.1")

    def test_assets(self):
        rel = RELEASES[1]
        self.assertEqual(updates.asset(rel, "windows-installer")["name"],
                         "NetworkMapper-Windows-Setup.exe")
        self.assertEqual(updates.asset(rel, "windows-file")["name"], "NetworkMapper-Windows.exe")
        self.assertEqual(updates.asset(rel, "mac", "arm64")["name"],
                         "NetworkMapper-macOS-AppleSilicon.pkg")
        self.assertEqual(updates.asset(rel, "mac", "x86_64")["name"],
                         "NetworkMapper-macOS-Intel.pkg")
        self.assertEqual(updates.asset(rel, "appimage")["name"],
                         "NetworkMapper-Linux-x86_64.AppImage")
        self.assertEqual(updates.asset(RELEASES[0], "deb")["name"],
                         "NetworkMapper-Linux-x86_64-Beta-PR12.deb")
        self.assertEqual(updates.kind(), "source")  # (these tests run from the source)

    def test_install_commands(self):
        argv, quit_app = updates.install_command("/tmp/x-Setup.exe", "windows-installer")
        self.assertIn("/LAUNCH=1", argv)
        self.assertTrue(quit_app)
        self.assertEqual(updates.install_command("/tmp/x.pkg", "mac"),
                         (["open", "/tmp/x.pkg"], True))


class FakeAnswer(io.BytesIO):
    headers = {}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


class DownloadTest(unittest.TestCase):
    def test_checksum(self):
        data = b"installer" * 1000
        good = {"name": "x.exe", "url": "https://example.invalid/x.exe", "size": len(data),
                "digest": "sha256:" + hashlib.sha256(data).hexdigest()}
        with tempfile.TemporaryDirectory() as folder:
            seen = []
            path = updates.download(good, folder, progress=lambda d, t: seen.append(d),
                                    opener=lambda req, timeout: FakeAnswer(data))
            with open(path, "rb") as f:
                self.assertEqual(f.read(), data)
            self.assertEqual(seen[-1], len(data))
            bad = dict(good, digest="sha256:" + "0" * 64)
            with self.assertRaises(updates.UpdateError):
                updates.download(bad, folder, opener=lambda req, timeout: FakeAnswer(data))
            self.assertFalse(os.path.exists(os.path.join(folder, "x.exe")))

    def test_replace_file(self):
        with tempfile.TemporaryDirectory() as folder:
            current, new = os.path.join(folder, "app"), os.path.join(folder, "app.new")
            for path, text in ((current, "old"), (new, "new")):
                with open(path, "w") as f:
                    f.write(text)
            updates.replace_file(new, current)
            with open(current) as f:
                self.assertEqual(f.read(), "new")
            with open(current + ".old") as f:
                self.assertEqual(f.read(), "old")


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class WindowTest(unittest.TestCase):
    def test_update_window(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from dante_mapper.gui import updatewindow
        QApplication.instance() or QApplication([])
        window = updatewindow.UpdateWindow(RELEASES[1], how="windows-installer")
        self.assertTrue(window.install.isEnabled())
        self.assertEqual(window.file["name"], "NetworkMapper-Windows-Setup.exe")
        skipped = []
        window.skipped.connect(skipped.append)
        window.skip.click()
        self.assertEqual(skipped, ["1.2.0"])
        source = updatewindow.UpdateWindow(RELEASES[1], how="source")
        self.assertFalse(source.install.isEnabled())

    def test_tour(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QSettings
        from PySide6.QtWidgets import QApplication
        from dante_mapper import demo, topology
        from dante_mapper.gui import window as W
        QApplication.instance() or QApplication([])
        QSettings.setDefaultFormat(QSettings.IniFormat)
        with tempfile.TemporaryDirectory() as tmp:
            QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, tmp)
            win = W.MainWindow({"demo": True})
            win.resize(2000, 900)  # (Windows' wider fonts: every tool bar item fits, none in
            # the » menu, whose items the tour skips)
            win.show()
            win.set_model(topology.build(demo.raw()))
            win.take_tour()
            tour = win._tour
            self.assertGreaterEqual(len(tour.steps), 5)
            names, pages = [], []
            for _ in range(len(tour.steps)):
                names.append(tour.title.text())
                pages.append(win.tabs.currentWidget())
                self.assertTrue(tour.rect().contains(tour.card.geometry()))  # (inside)
                tour.next.click()
            for name in ("Pages", "Map View", "Monitoring", "Config", "Work Offline"):
                self.assertIn("<b>%s</b>" % name, names)
            # (the Monitoring step shows that page; the map again at the end)
            self.assertIs(pages[names.index("<b>Monitoring</b>")], win.monitoring_page)
            self.assertIs(pages[names.index("<b>Config</b>")], win.switches_page)
            self.assertIs(win.tabs.currentWidget(), win.view)
            self.assertIsNone(win._tour)  # (ended after Done)
            win.close()

    def test_welcome_until_tour_done(self):
        """Skipped: offered again at the next start; taken to Done, or "Don't show again":
        not offered again."""
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from unittest import mock
        from PySide6.QtCore import QSettings
        from PySide6.QtWidgets import QApplication, QDialog
        from dante_mapper.gui import tour, window as W
        QApplication.instance() or QApplication([])
        QSettings.setDefaultFormat(QSettings.IniFormat)
        with tempfile.TemporaryDirectory() as tmp:
            QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, tmp)
            win = W.MainWindow({"demo": True})
            win.check_for_updates = lambda manual=False: None
            shown, answer = [], {"result": QDialog.Rejected, "never": False}

            def exec_(dialog):
                shown.append(dialog)
                dialog.never.setChecked(answer["never"])
                return answer["result"]
            with mock.patch.object(tour.Welcome, "exec", exec_):
                win.first_start()
                win.first_start()
                self.assertEqual(len(shown), 2)  # (Not Now: offered again)
                answer["result"] = QDialog.Accepted
                win.first_start()
                win._tour.end()  # (Skip Tour)
                win.first_start()
                self.assertEqual(len(shown), 4)
                win._tour.show_step(len(win._tour.steps) - 1)
                win._tour.next.click()  # (Done)
                win.first_start()
                self.assertEqual(len(shown), 4)
                win.settings.setValue("tour_done", False)
                answer.update(result=QDialog.Rejected, never=True)
                win.first_start()
                win.first_start()
                self.assertEqual(len(shown), 5)  # (Don't show again)
            win.close()


if __name__ == "__main__":
    unittest.main()
