"""The app window (Qt / PySide6)."""

import os
import sys


PLUGIN_NOTES = ("This plugin does not support propagateSizeHints()",
                "This plugin does not support raise()")


def _quiet_offscreen():
    """Without a screen (QT_QPA_PLATFORM=offscreen: the tests, the self-test, builds), Qt's
    offscreen plugin prints "This plugin does not support propagateSizeHints()" for every
    window shown, and "... raise()" for every window brought to the front: notes about the
    plugin, not about the app. Those lines are left out; every other Qt message is printed
    as before."""
    if os.environ.get("QT_QPA_PLATFORM") != "offscreen":
        return
    from PySide6.QtCore import qInstallMessageHandler

    def messages(kind, context, text):
        if text not in PLUGIN_NOTES:
            sys.stderr.write(text + "\n")
    qInstallMessageHandler(messages)


_quiet_offscreen()
