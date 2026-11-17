"""The macOS installer's scripts: python packaging/mac_scripts.py DIR writes them to DIR, for
pkgbuild --scripts DIR. The postinstall script sets up Milan / AVB access as the app's
one-time setup does (engine.setup_mac_bpf), and as Wireshark's installer does: a start-up job
that lets the access_bpf group use the packet filter devices, and the logged-in user added to
that group. The files come from engine.py, so the two stay the same."""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from dante_mapper import engine  # noqa: E402

POSTINSTALL = """#!/bin/sh
# Network Mapper: Milan / AVB access (raw Ethernet), as the app's one-time setup does.
HERE="$(dirname "$0")"
mkdir -p "%(folder)s"
install -o root -g wheel -m 755 "$HERE/ChmodBPF" "%(script)s"
install -o root -g wheel -m 644 "$HERE/daemon.plist" "%(plist)s"
dseditgroup -o read %(group)s >/dev/null 2>&1 || dseditgroup -o create %(group)s
# The user at the screen (the installer runs as root).
USER_AT_SCREEN="$(stat -f%%Su /dev/console)"
if [ -n "$USER_AT_SCREEN" ] && [ "$USER_AT_SCREEN" != "root" ]; then
    dseditgroup -o edit -a "$USER_AT_SCREEN" -t user %(group)s
fi
launchctl bootstrap system "%(plist)s" 2>/dev/null || launchctl load -w "%(plist)s" || true
/bin/sh "%(script)s"
exit 0
""" % {"folder": os.path.dirname(engine.BPF_SCRIPT), "script": engine.BPF_SCRIPT,
       "plist": engine.BPF_PLIST, "group": engine.BPF_GROUP}


def write(folder):
    """Write postinstall, ChmodBPF and daemon.plist to `folder`."""
    os.makedirs(folder, exist_ok=True)
    for name, text, mode in (("postinstall", POSTINSTALL, 0o755),
                             ("ChmodBPF", engine.CHMOD_BPF, 0o755),
                             ("daemon.plist", engine.BPF_DAEMON, 0o644)):
        path = os.path.join(folder, name)
        with open(path, "w") as f:
            f.write(text)
        os.chmod(path, mode)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(__doc__)
        sys.exit(2)
    write(sys.argv[1])
