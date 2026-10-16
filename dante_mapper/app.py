"""The entry point of the packaged app (Network Mapper.app / NetworkMapper.exe).

With command-line options it behaves exactly like `python -m dante_mapper`.

Double-clicked on macOS, it asks for the administrator password with the standard macOS dialog
and starts the scanner as root, because AVB / Milan discovery needs raw Ethernet (/dev/bpf),
which only root may open. If the dialog is cancelled, the scanner starts without root (no AVB /
Milan, and the page says so). Either way this process then opens the map in the browser and
exits, so opening the app again simply shows the map again. The scanner stops on Quit in the
page, or 10 minutes after the last page showing it was closed.

On Windows nothing is needed: Npcap gives raw Ethernet without administrator rights.
"""

import os
import shlex
import socket
import subprocess
import sys
import time
import webbrowser

from . import cli

LOG = os.path.expanduser("~/Library/Logs/Network Mapper.log")
IDLE_QUIT = 600
PROMPT = ("Network Mapper needs your password to find AVB and Milan devices. "
          "Cancel to map without them.")


def free_port(start=8470):
    for port in range(start, start + 20):
        if cli.is_running("http://localhost:%d/" % port, timeout=0.5):
            return port, True
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.bind(("127.0.0.1", port))
            return port, False
        except OSError:
            continue
        finally:
            sock.close()
    return start, False


def applescript_string(text):
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def run_as_admin_mac():
    port, running = free_port()
    url = "http://localhost:%d/" % port
    if not running:
        try:
            os.makedirs(os.path.dirname(LOG), exist_ok=True)
            with open(LOG, "a") as f:  # made by us, so the user can read it
                f.write("\n--- %s ---\n" % time.ctime())
        except OSError:
            pass
        options = ["--no-browser", "--port", str(port), "--idle-quit", str(IDLE_QUIT)]
        command = "%s %s >> %s 2>&1 &" % (
            shlex.quote(sys.executable), " ".join(options), shlex.quote(LOG))
        script = "do shell script %s with prompt %s with administrator privileges" % (
            applescript_string(command), applescript_string(PROMPT))
        asked = subprocess.run(["/usr/bin/osascript", "-e", script],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if asked.returncode != 0:
            # Cancelled: the same scanner, without root.
            try:
                log = open(LOG, "a")
            except OSError:
                log = subprocess.DEVNULL
            subprocess.Popen([sys.executable] + options, stdout=log, stderr=log,
                             stdin=subprocess.DEVNULL, start_new_session=True)
        deadline = time.monotonic() + 30
        while not cli.is_running(url, timeout=0.5) and time.monotonic() < deadline:
            time.sleep(0.3)
    webbrowser.open(url)
    return 0


def main():
    args = sys.argv[1:]
    # macOS adds -psn_... when an app is opened from the Finder on some versions.
    args = [a for a in args if not a.startswith("-psn_")]
    if (getattr(sys, "frozen", False) and sys.platform == "darwin" and not args
            and os.geteuid() != 0):
        return run_as_admin_mac()
    return cli.main(args)


if __name__ == "__main__":
    sys.exit(main())
