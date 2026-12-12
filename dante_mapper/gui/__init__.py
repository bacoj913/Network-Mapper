"""The app window (Qt / PySide6)."""

import os
import sys


PLUGIN_NOTES = ("This plugin does not support propagateSizeHints()",
                "This plugin does not support raise()")
# Qt Multimedia on macOS prints this once for each channel past the named speaker positions,
# on every audio device list: Dante Virtual Soundcard has up to 128 (a note, not a fault).
AUDIO_NOTE = "audio device has unrecognized channel"


def _quiet():
    """Leave out Qt's notes that are not about the app; every other Qt message is printed as
    before. Without a screen (QT_QPA_PLATFORM=offscreen: the tests, the self-test, builds),
    the offscreen plugin prints "This plugin does not support propagateSizeHints()" for every
    window shown, and "... raise()" for every window brought to the front. With Dante Virtual
    Soundcard, Qt Multimedia prints AUDIO_NOTE for each of its channels."""
    from PySide6.QtCore import qInstallMessageHandler
    offscreen = os.environ.get("QT_QPA_PLATFORM") == "offscreen"

    def messages(kind, context, text):
        if (offscreen and text in PLUGIN_NOTES) or text.startswith(AUDIO_NOTE):
            return
        sys.stderr.write(text + "\n")
    qInstallMessageHandler(messages)


_quiet()
