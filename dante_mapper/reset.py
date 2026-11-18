"""Clear what the app remembers between runs, to test it from a fresh start:

    python -m dante_mapper.reset          everything except device logins, SNMP communities,
                                          the company profile and the network card chosen
    python -m dante_mapper.reset --all    everything

What it remembers is in its settings (on a Mac ~/Library/Preferences, on Windows the
registry): the Log, names from earlier scans, labels, groups, workspaces, window sizes, recent
files, offline devices, options. And its log file. Quit the app first: it saves its settings
when it closes."""

import json
import os
import sys

# Kept unless --all: what took setting up (the company profile, a locked .nmprofile's key).
KEEP_KEYS = ("naming_profile", "naming_profile_key", "use_naming_profile")
KEEP_OPTION_KEYS = ("interface",)  # (the network card chosen)


def reset(settings, everything=False, log_file=None, say=print):
    """Clear `settings` (a QSettings): every key, or every key but the logins and the company
    profile. Remove `log_file`. Returns the keys cleared."""
    from .gui.window import KEEP_OPTIONS
    keys = list(settings.allKeys())
    try:
        options = json.loads(settings.value("options") or "{}")
    except (TypeError, ValueError):
        options = {}
    kept_options = {} if everything or not isinstance(options, dict) else {
        k: v for k, v in options.items() if k in KEEP_OPTIONS + KEEP_OPTION_KEYS}
    cleared = []
    for key in keys:
        if not everything and key in KEEP_KEYS:
            continue
        settings.remove(key)
        cleared.append(key)
    if kept_options:
        settings.setValue("options", json.dumps(kept_options))
    settings.sync()
    if log_file and os.path.exists(log_file):
        try:
            os.remove(log_file)
            say("Removed the log file: %s" % log_file)
        except OSError as err:
            say("Could not remove the log file: %s" % err)
    say("Cleared %d saved settings%s." % (
        len(cleared), "" if everything else
        " (kept: device logins, SNMP communities, the company profile, the network card)"))
    return cleared


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if any(a not in ("--all",) for a in argv):
        print(__doc__)
        return 2
    from PySide6.QtCore import QCoreApplication, QSettings
    from .cli import log_path
    from .gui.window import APP_NAME
    app = QCoreApplication.instance() or QCoreApplication([])
    app.setApplicationName(APP_NAME)
    app.setOrganizationName("NetworkMapper")
    reset(QSettings(), "--all" in argv, log_path())
    return 0


if __name__ == "__main__":
    sys.exit(main())
