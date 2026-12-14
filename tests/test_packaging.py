"""The installers' parts that are built from the source: the Mac installer's Milan / AVB setup,
the Linux package's file type, and the app opening a company profile given to it."""

import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "packaging"))

from dante_mapper import company, engine  # noqa: E402

try:
    import PySide6
    HAVE_QT = bool(PySide6)
except ImportError:
    HAVE_QT = False


class MacScriptsTest(unittest.TestCase):
    def test_postinstall(self):
        """The .pkg's postinstall installs the same start-up job as the app's setup."""
        import mac_scripts
        with tempfile.TemporaryDirectory() as folder:
            mac_scripts.write(folder)
            self.assertEqual(sorted(os.listdir(folder)),
                             ["ChmodBPF", "daemon.plist", "postinstall"])
            with open(os.path.join(folder, "ChmodBPF")) as f:
                self.assertEqual(f.read(), engine.CHMOD_BPF)
            with open(os.path.join(folder, "postinstall")) as f:
                text = f.read()
            for part in (engine.BPF_PLIST, engine.BPF_SCRIPT, engine.BPF_GROUP,
                         "/dev/console"):
                self.assertIn(part, text)
            self.assertTrue(os.access(os.path.join(folder, "postinstall"), os.X_OK))
            subprocess.run(["sh", "-n", os.path.join(folder, "postinstall")], check=True)


class LinuxPackageTest(unittest.TestCase):
    def test_appstream(self):
        """The AppImage has its AppStream description (appimagetool asks for it), for the
        .desktop file of the same name, with this version."""
        import xml.dom.minidom
        from unittest import mock
        import linux_package
        from dante_mapper import __version__
        with tempfile.TemporaryDirectory() as folder:
            binary = os.path.join(folder, "NetworkMapper")
            with open(binary, "w") as f:
                f.write("")
            with mock.patch.object(linux_package, "BINARY", binary):
                tree = linux_package.appdir(folder)
            app_id = linux_package.APP_ID
            path = os.path.join(tree, "usr/share/metainfo/%s.appdata.xml" % app_id)
            doc = xml.dom.minidom.parse(path)
            # (the .desktop file at the top for appimagetool, and where AppStream looks)
            for desktop in ("%s.desktop", "usr/share/applications/%s.desktop"):
                self.assertTrue(os.path.exists(os.path.join(tree, desktop % app_id)))

        def text(tag):
            return doc.getElementsByTagName(tag)[0].firstChild.data
        self.assertRegex(text("id"), r"^[a-z]+\.[a-z0-9]+\.[A-Za-z0-9]+\.[A-Za-z]+$")  # (rDNS)
        self.assertEqual(text("launchable"), app_id + ".desktop")
        self.assertTrue(os.path.basename(path).startswith(text("id")))
        self.assertEqual(doc.getElementsByTagName("release")[0].getAttribute("version"),
                         __version__)
        self.assertRegex(doc.getElementsByTagName("release")[0].getAttribute("date"),
                         r"^\d{4}-\d\d-\d\d$")  # (appimagetool requires it)

    def test_profile_file_type(self):
        import linux_package
        self.assertIn("MimeType=application/x-nmprofile;application/x-nmmap;"
                      "application/x-nmdesign;", linux_package.DESKTOP)
        self.assertIn("%F", linux_package.DESKTOP)
        for pattern in ("*.nmprofile", "*.nmmap", "*.nmdesign"):
            self.assertIn('pattern="%s"' % pattern, linux_package.MIME)


class WindowsInstallerTest(unittest.TestCase):
    def test_parts(self):
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "packaging",
                            "windows_installer.iss")
        with open(path, encoding="utf-8") as f:
            text = f.read()
        from dante_mapper.gui import window
        self.assertIn("AppMutex=%s" % window.APP_MUTEX, text)  # (the app holds this mutex)
        for part in ("LicenseFile=..\\LICENSE", "advfirewall firewall add rule",
                     "advfirewall firewall delete rule", ".nmprofile", ".nmmap", ".nmdesign",
                     "not WizardSilent",
                     "https://npcap.com/#download"):
            self.assertIn(part, text)


class ProfileFilesTest(unittest.TestCase):
    def test_only_profiles(self):
        """Only existing profiles, maps, designs and .json files are opened: not a folder (the
        debugger's, left on the command line), nor a file of another kind or one that does
        not exist."""
        from dante_mapper import cli
        with tempfile.TemporaryDirectory() as tmp:
            profile = os.path.join(tmp, "venue.nmprofile")
            design = os.path.join(tmp, "venue.nmdesign")
            other = os.path.join(tmp, "notes.txt")
            for path in (profile, design, other):
                with open(path, "w") as f:
                    f.write("{}")
            folder = os.path.join(tmp, "debugpy")
            os.mkdir(folder)
            self.assertEqual(cli.opened_files([folder, other, profile, design,
                                               tmp + "/x.nmprofile"]), [profile, design])


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class OpenProfileTest(unittest.TestCase):
    def test_import_file(self):
        """A .nmprofile given to the app (double-clicked) is imported."""
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QSettings
        from PySide6.QtWidgets import QApplication
        from dante_mapper.gui import window
        QApplication.instance() or QApplication([])
        QSettings.setDefaultFormat(QSettings.IniFormat)
        with tempfile.TemporaryDirectory() as tmp:
            QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, tmp)
            path = os.path.join(tmp, "venue.nmprofile")
            with open(path, "w", encoding="utf-8") as f:
                json.dump(company.template(), f)
            win = window.MainWindow({"demo": True})
            win.import_profile_file(path)
            self.assertTrue(win.company_data)
            # macOS's "open this file" event: a folder (a debugger's, from the command line)
            # is not imported; a profile is.
            from unittest import mock
            from PySide6.QtCore import QEvent
            from PySide6.QtGui import QFileOpenEvent
            import types
            app = types.SimpleNamespace(window=win, waiting=())  # (the application's part)
            with mock.patch.object(win, "import_profile_file") as imported:
                window._Application.event(app, QFileOpenEvent(tmp))
                QApplication.processEvents()
                imported.assert_not_called()
                window._Application.event(app, QFileOpenEvent(path))
                QApplication.processEvents()
                imported.assert_called_once_with(path)
            self.assertEqual(QFileOpenEvent(path).type(), QEvent.FileOpen)
            win.close()


class FileKindTest(unittest.TestCase):
    def test_kinds(self):
        """A map, a design and a scan are opened; a station dump or a profile is not a map."""
        from dante_mapper import demo, offline, topology
        model = topology.build(demo.raw_for("comms"))
        self.assertEqual(offline.file_kind(model), "map")
        self.assertEqual(offline.file_kind(offline.as_design(model)), "design")
        self.assertEqual(offline.file_kind(demo.raw_for("comms")), "scan")
        self.assertIsNone(offline.file_kind({"/api/1/roles": []}))
        self.assertIsNone(offline.file_kind(company.template()))


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class OpenFileTest(unittest.TestCase):
    def test_open(self):
        """A design (.nmdesign) or an older .json map opens; a station dump is refused with
        what it is, the map shown before kept; a .json profile is imported."""
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from unittest import mock
        from PySide6.QtWidgets import QApplication, QMessageBox
        from dante_mapper import demo, offline, topology
        from dante_mapper.gui import window
        QApplication.instance() or QApplication([])
        model = topology.build(demo.raw_for("comms"))
        win = window.MainWindow({"demo": True})

        class Engine:  # (the scanner: paused while offline)
            paused = None

            def pause(self, on):
                self.paused = on

            def close(self):
                pass
        win.engine = Engine()
        with tempfile.TemporaryDirectory() as tmp:
            files = {"venue.nmdesign": offline.as_design(model), "old.json": model,
                     "dump.json": {"/api/1/roles": []}, "venue.json": company.template()}
            for name, data in files.items():
                with open(os.path.join(tmp, name), "w") as f:
                    json.dump(data, f)
            win.open_path(os.path.join(tmp, "venue.nmdesign"))
            self.assertEqual(len(win.model["devices"]), len(model["devices"]))
            win._show_connection()
            self.assertEqual(win.windowTitle(), "Network Mapper — Offline: venue.nmdesign")
            self.assertTrue(win.monitoring_page.offline)  # (no amplifier read live)
            self.assertTrue(win.monitoring_page.note.isHidden())  # (no offline note)
            self.assertTrue(win.engine.paused)  # (nothing sent to the network offline)
            win.open_path(os.path.join(tmp, "old.json"))
            self.assertEqual(win.saved_path, os.path.join(tmp, "old.json"))
            self.assertTrue(win.model.get("offline"))  # (a map opens as a design)
            self.assertIn("base", win.model)
            # A routing file opened: applied to the map shown (asked first).
            from dante_mapper import routes
            with open(os.path.join(tmp, "r.json"), "w") as f:
                json.dump(routes.snapshot(win.model), f)
            with mock.patch.object(win, "load_routing") as loaded:
                win.open_path(os.path.join(tmp, "r.json"))
            loaded.assert_called_once_with(os.path.join(tmp, "r.json"))
            with mock.patch.object(QMessageBox, "warning") as warned:
                win.show_file(os.path.join(tmp, "dump.json"))
            self.assertIn("station dump", warned.call_args[0][2])
            self.assertEqual(win.saved_path, os.path.join(tmp, "old.json"))
            with mock.patch.object(win, "import_profile_file") as imported:
                win.open_path(os.path.join(tmp, "venue.json"))
            imported.assert_called_once()
        win.close()


class QtProjectTest(unittest.TestCase):
    """pyproject.toml (Qt Creator, pyside6-project) lists every Python file, main.py first."""

    def test_files_listed(self):
        try:
            import tomllib
        except ImportError:
            self.skipTest("tomllib needs Python 3.11")
        import qt_project
        root = qt_project.ROOT
        with open(os.path.join(root, "pyproject.toml"), "rb") as f:
            data = tomllib.load(f)
        self.assertEqual(data["tool"]["pyside6-project"]["files"], qt_project.files(),
                         "run python packaging/qt_project.py")
        self.assertEqual(data["project"]["version"], qt_project.version())
        self.assertTrue(os.path.exists(os.path.join(root, "main.py")))


if __name__ == "__main__":
    unittest.main()


class NoConsoleTest(unittest.TestCase):
    """The built app has no console (sys.stderr is None): Qt's messages go to the log."""

    def test_qt_message_without_console(self):
        from unittest import mock
        from dante_mapper import gui
        with mock.patch.object(gui.sys, "stderr", None), \
                mock.patch("dante_mapper.cli.to_log") as to_log:
            gui.show("a note")
        to_log.assert_called_once_with("Qt: a note")

    def test_stderr_to_log(self):
        from unittest import mock
        from dante_mapper import cli
        stream = cli.LogStream()
        with mock.patch.object(cli, "to_log") as to_log:
            stream.write("first line\nsecond")
            stream.write(" part\n")
            stream.flush()
        self.assertEqual([c.args[0] for c in to_log.call_args_list],
                         ["first line", "second part"])
