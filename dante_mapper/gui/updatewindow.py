"""The update window (a newer release found: What's New, Download and Install), the What's
New window after an update, and the checks behind them (updates.py), run off the window's
thread."""

import os
import subprocess
import sys
import tempfile
import threading

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import QDialog

from .. import __version__, netif, updates
from .uiload import load_ui


def notes_text(rel):
    """A release's notes as Markdown, with a line when it has none."""
    body = str(rel.get("body") or "").strip()
    return body or "No notes for this release."


def title(rel):
    """"Network Mapper 1.2.0", or the beta's own title."""
    return rel.get("name") or "Network Mapper %s" % rel.get("tag_name", "")


class Checker(QObject):
    """Checks GitHub for a newer release on a thread: found(release) or nothing (failed(text)
    when asked by the user)."""

    found = Signal(dict)
    none = Signal()
    failed = Signal(str)

    def check(self, beta, get=None):
        def work():
            try:
                rel = updates.newer(updates.releases(get), beta=beta)
            except updates.UpdateError as err:
                self.failed.emit(str(err))
                return
            if rel:
                self.found.emit(rel)
            else:
                self.none.emit()
        threading.Thread(target=work, daemon=True).start()


class NotesFetcher(QObject):
    """Reads one release's notes on a thread: done(release or {})."""

    done = Signal(dict)

    def fetch(self, tag, get=None):
        threading.Thread(target=lambda: self.done.emit(updates.release(tag, get) or {}),
                         daemon=True).start()


class NotesWindow(QDialog):
    """What's New: a release's notes."""

    def __init__(self, rel, parent=None, heading=None):
        super().__init__(parent)
        load_ui(self, "noteswindow")  # (ui/noteswindow.ui: edit it in Qt Designer)
        self.title_label.setText("<b>%s</b>" % heading or title(rel))
        self.notes.setOpenExternalLinks(True)
        self.notes.setMarkdown(notes_text(rel))
        self.buttons.accepted.connect(self.accept)


class UpdateWindow(QDialog):
    """A newer release: its What's New, and Download and Install, Later, Skip This Version.
    `skipped(tag)` when the user skips it."""

    skipped = Signal(str)
    progressed = Signal(int, int)
    downloaded = Signal(str)
    download_failed = Signal(str)

    def __init__(self, rel, parent=None, how=None):
        super().__init__(parent)
        self.rel = rel
        self.how = how or updates.kind()
        self.file = updates.asset(rel, self.how)
        self.stop = False
        load_ui(self, "updatewindow")  # (ui/updatewindow.ui: edit it in Qt Designer)
        beta = " (beta)" if rel.get("prerelease") else ""
        self.head.setText("<b>%s%s is available.</b> This is version %s." % (
            title(rel), beta, __version__))
        self.notes.setOpenExternalLinks(True)
        self.notes.setMarkdown(notes_text(rel))
        self.status.setText("")
        self.bar.hide()
        self.install.setText("Download and Install")
        self.skip.clicked.connect(self._skip)
        self.later.clicked.connect(self._later)
        self.install.clicked.connect(self._download)
        if self.how == "source":
            self.install.setEnabled(False)
            self.status.setText("Running from the source code: update it with git pull.")
        elif self.file is None:
            self.install.setText("Open Download Page")
            self.status.setText("This release has no file for this computer.")
        self.progressed.connect(self._progress)
        self.downloaded.connect(self._install)
        self.download_failed.connect(self._failed)

    def _skip(self):
        self.skipped.emit(str(self.rel.get("tag_name") or ""))
        self.reject()

    def _later(self):
        self.stop = True
        self.reject()

    def _download(self):
        if self.file is None:
            from PySide6.QtCore import QUrl
            from PySide6.QtGui import QDesktopServices
            QDesktopServices.openUrl(QUrl(self.rel.get("html_url") or
                                          "https://github.com/%s/releases" % updates.REPOSITORY))
            self.accept()
            return
        self.install.setEnabled(False)
        self.skip.setEnabled(False)
        self.bar.show()
        self.bar.setRange(0, 0)
        self.status.setText("Downloading %s…" % self.file["name"])
        # A one-file app is replaced in place: downloaded next to it.
        single = self.how in ("windows-file", "appimage")
        folder = os.path.dirname(self._current()) if single else tempfile.mkdtemp()

        def work():
            try:
                path = updates.download(self.file, folder, progress=self.progressed.emit,
                                        cancelled=lambda: self.stop)
            except (updates.UpdateError, OSError) as err:
                self.download_failed.emit(str(err))
                return
            self.downloaded.emit(path)
        threading.Thread(target=work, daemon=True).start()

    def _progress(self, done, total):
        if total:
            self.bar.setRange(0, total)
            self.bar.setValue(done)

    def _failed(self, text):
        if text == "cancelled":
            return
        self.bar.hide()
        self.install.setEnabled(True)
        self.skip.setEnabled(True)
        self.status.setText("Not installed: %s" % text)

    @staticmethod
    def _current():
        return os.environ.get("APPIMAGE") or sys.executable

    def _install(self, path):
        """Install the downloaded file, and quit when the installer needs the app closed."""
        self.bar.hide()
        if self.how in ("windows-file", "appimage"):
            try:
                start = updates.replace_file(path, self._current())
            except OSError as err:
                self._failed(str(err))
                return
            subprocess.Popen([start], close_fds=True, **netif.hidden(gui=True))
            self.status.setText("Installed. Network Mapper starts again.")
            QTimer.singleShot(300, self._quit)
            return
        argv, quit_app = updates.install_command(path, self.how)
        try:
            subprocess.Popen(argv, close_fds=True, **netif.hidden(gui=True))
        except OSError as err:
            self._failed(str(err))
            return
        if quit_app:
            self.status.setText("Installing: Network Mapper closes now and starts again "
                                "when the installer is done.")
            QTimer.singleShot(300, self._quit)
        else:
            self.status.setText("The installer is open: finish there, then restart Network "
                                "Mapper.")
            self.later.setText("Close")

    def _quit(self):
        from PySide6.QtWidgets import QApplication
        self.accept()
        QApplication.quit()
