"""The scanner behind the app window.

LocalEngine runs the scans in this process (Windows, Linux, or a Mac without the password).
HelperEngine talks to a scanner running as root (on a Mac given the administrator password),
over a private connection on this computer that only this app holds the key to.

Both have the same methods: scan(options), status(), identify(device_id), route(request),
close().
Options are a dict: interface, switches (list), duration, unica_user, unica_password,
unica_state, avb, sweep; or demo / load (a saved map's path).
"""

import argparse
import json
import os
import secrets
import shlex
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

DEFAULTS = {
    "interface": "", "secondary": "", "switches": [], "cable_test": "off",
    "write_community": "private", "duration": 4.0, "unica_user": "powersoft",
    "unica_password": "powersoft", "unica_state": True, "avb": True, "sweep": True,
    "demo": False, "load": None, "logins": [], "find_switches": True,
    "read_community": "public",
    # Beta's cable lengths from Milan devices' link delay: off, the request is never sent.
    "link_delay": False,
}


def ping(ip, count=4, timeout=6):
    """Ping an address with the system's ping: (answered, "4 of 4 answered · 0.4 ms average"
    or why not). No admin rights needed."""
    import re
    import subprocess
    if sys.platform.startswith("win"):
        command = ["ping", "-n", str(count), "-w", "1000", ip]
    else:
        command = ["ping", "-c", str(count), "-i", "0.2", "-W", "1" if sys.platform.startswith(
            "linux") else "1000", ip]
    # On Windows, 0x08000000 (CREATE_NO_WINDOW) stops a console window flashing up.
    try:
        out = subprocess.run(command, capture_output=True, text=True, timeout=timeout,
                             **({"creationflags": 0x08000000} if sys.platform.startswith("win")
                                else {})).stdout
    except FileNotFoundError:
        return False, "this computer has no ping command"
    except subprocess.TimeoutExpired:
        return False, "no answer"
    times = [float(t) for t in re.findall(r"time[=<]\s*([\d.]+)\s*ms", out)]
    if not times:
        return False, "no answer (0 of %d)" % count
    return True, "%d of %d answered · %.1f ms average, %.1f ms slowest" % (
        len(times), count, sum(times) / len(times), max(times))


def args_from(options):
    """The argparse-style namespace cli.State expects."""
    o = dict(DEFAULTS)
    o.update(options or {})
    return argparse.Namespace(
        interface=o["interface"] or None, secondary=o.get("secondary") or None,
        cable_test=o.get("cable_test") or "off", write_community=o.get("write_community"),
        switch=list(o["switches"]),
        duration=float(o["duration"]), unica_user=o["unica_user"],
        unica_password=o["unica_password"], no_unica_state=not o["unica_state"],
        no_avb=not o["avb"], no_sweep=not o["sweep"], demo=bool(o["demo"]),
        load=o["load"] or None, logins=list(o.get("logins") or []),
        no_find_switches=not o.get("find_switches", True),
        read_community=o.get("read_community") or "public",
        link_delay=bool(o.get("link_delay")))


class LocalEngine:
    """Runs the scanner in this process: the app window calls it directly, no helper needed."""
    privileged = None  # unknown: depends how this process was started

    def __init__(self):
        """Start with default settings and no map; the log goes to this engine's own longer list."""
        from . import cli
        self.state = cli.State(args_from({}))
        self.state.say = self._say
        self.generation = 0
        self._seen = None
        self._event_seq = 0  # the monitor's events already passed on

    def _say(self, line):
        """Print a line and keep it in the log the window shows (the last 200 lines)."""
        from . import cli
        cli.out(line)
        self.state.log = (self.state.log + [line])[-200:]

    def scan(self, options):
        """Start a scan with these settings in the background; status() shows when it's done."""
        self.state.args = args_from(options)
        threading.Thread(target=self.state.scan, daemon=True).start()

    def status(self):
        """What the window shows now: whether scanning, the map, the log, new events and traffic.
        `generation` goes up by one each time there's a new (or changed) map."""
        # A new map is a new object: count it here, where it's read, so it's seen exactly once.
        model = self.state.model
        if model is not None and model is not self._seen:
            self._seen = model
            self.generation += 1
        events = self.state.monitor.events(self._event_seq)
        if events:
            self._event_seq = events[-1]["seq"]
        return {"scanning": self.state.scanning, "model": model,
                "log": list(self.state.log), "generation": self.generation, "events": events,
                "rates": self.state.rates()}

    def identify(self, device_id):
        """Flash a device's lights. Returns what was done; raises ValueError if it can't be."""
        return self.state.identify(device_id)

    def route(self, request):
        """Connect or clear one channel or stream (see cli.State.route). Returns what was done."""
        message = self.state.route(request)
        self._seen = None  # the same map, changed: the window takes it again
        return message

    def close(self):
        """Nothing to stop: the scanner lives and dies with this process."""
        pass


class HelperEngine:
    """Talks to the scanner helper running as root, over its private web API on 127.0.0.1 (see
    cli.make_handler). Same methods as LocalEngine."""
    privileged = True

    def __init__(self, port, token):
        """Point at the helper on this port, with the key it was started with."""
        self.base = "http://127.0.0.1:%d/api/" % port
        self.token = token
        self._model = None
        self._generated = None
        self.generation = 0

    def _call(self, path, body=None, timeout=5):
        """Call the helper's API: a POST with a JSON body if `body` is given, else a GET. Returns
        the JSON reply."""
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(
            self.base + path, data=data, method="POST" if data else "GET",
            headers={"Content-Type": "application/json", "X-Token": self.token})
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read() or b"{}")

    def alive(self):
        """True if the helper is up and answering."""
        try:
            return self._call("topology", timeout=1).get("app") is not None
        except (OSError, ValueError):
            return False

    def scan(self, options):
        """Ask the helper to start a scan with these settings."""
        self._call("rescan", {"options": options})

    def status(self):
        """What the window shows now, as LocalEngine.status(), read from the helper."""
        reply = self._call("topology?since=%d" % getattr(self, "_event_seq", 0))
        events = reply.get("events") or []
        if events:
            self._event_seq = events[-1]["seq"]
        model = reply.get("model")
        if model and model.get("generated") != self._generated:
            self._generated = model.get("generated")
            self.generation += 1
        return {"scanning": reply.get("scanning"), "model": model, "log": reply.get("log", []),
                "generation": self.generation, "events": events,
                "rates": reply.get("rates") or {}}

    def identify(self, device_id):
        """Ask the helper to flash a device's lights. Returns what was done; raises ValueError with
        the helper's reason if it can't be."""
        try:
            reply = self._call("identify", {"device": device_id})
        except urllib.error.HTTPError as err:
            try:
                reply = json.loads(err.read())
            except ValueError:
                raise ValueError("identify failed (%s)" % err.code) from None
            raise ValueError(reply.get("message", "identify failed")) from None
        return reply["message"]

    def route(self, request):
        """Ask the helper to connect or clear a channel. Returns what was done; raises ValueError
        with the helper's reason if it can't be."""
        try:
            reply = self._call("route", request, timeout=8)
        except urllib.error.HTTPError as err:
            try:
                reply = json.loads(err.read())
            except ValueError:
                raise ValueError("routing failed (%s)" % err.code) from None
            raise ValueError(reply.get("message", "routing failed")) from None
        return reply["message"]

    def close(self):
        """Tell the helper to quit (fine if it's already gone)."""
        try:
            self._call("quit", {}, timeout=2)
        except (OSError, ValueError):
            pass


# --- Milan / AVB on a Mac without a password each time ---------------------------------------
#
# Milan and AVB devices talk raw Ethernet (AVDECC), not IP. On a Mac raw Ethernet goes through
# the packet filter devices, /dev/bpf*, which only root may open. Wireshark, Hive and Milan
# Manager get round that once, when they're installed: a small job at every start-up lets the
# group access_bpf use those devices, and you're put in that group. The same here: set it up
# once (one password), and from your next login the app scans everything as you.

BPF_GROUP = "access_bpf"  # the group Wireshark's ChmodBPF uses too
BPF_LABEL = "com.networkmapper.chmodbpf"
BPF_PLIST = "/Library/LaunchDaemons/%s.plist" % BPF_LABEL
BPF_SCRIPT = "/Library/Application Support/Network Mapper/ChmodBPF"
# The start-up script itself (a shell script run as root by launchd).
CHMOD_BPF = """#!/bin/sh
# Network Mapper: let the access_bpf group use the packet filter devices (raw Ethernet for
# Milan / AVB), as Wireshark's ChmodBPF does. Run at start-up by %(label)s.
MAX=256
SYSCTL_MAX=$(sysctl -n debug.bpf_maxdevices 2>/dev/null || echo 256)
[ "$SYSCTL_MAX" -lt "$MAX" ] && MAX=$SYSCTL_MAX
i=0
while [ "$i" -lt "$MAX" ]; do
    # Opening a device makes the next one: make them all now, so all get the group.
    read -r -n 0 < /dev/bpf$i > /dev/null 2>&1
    i=$((i + 1))
done
chgrp %(group)s /dev/bpf*
chmod g+rw /dev/bpf*
""" % {"label": BPF_LABEL, "group": BPF_GROUP}
# The launchd job that runs that script at every start-up. (The DOCTYPE is filled in separately
# only to keep the lines here short.)
PLIST_DOCTYPE = ('<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
                 '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">')
BPF_DAEMON = """<?xml version="1.0" encoding="UTF-8"?>
%s
<plist version="1.0">
<dict>
    <key>Label</key><string>%s</string>
    <key>ProgramArguments</key>
    <array><string>/bin/sh</string><string>%s</string></array>
    <key>RunAtLoad</key><true/>
</dict>
</plist>
""" % (PLIST_DOCTYPE, BPF_LABEL, BPF_SCRIPT)


def bpf_ready():
    """True if this user can already open the Mac's packet filter devices (set up by this app,
    by Wireshark, or running as root): Milan / AVB without a password."""
    import glob
    devices = sorted(glob.glob("/dev/bpf*"))
    return bool(devices) and all(os.access(d, os.R_OK | os.W_OK) for d in devices[:4])


def bpf_installed():
    """True if this app's start-up job is installed."""
    return os.path.exists(BPF_PLIST)


def setup_mac_bpf(timeout=30):
    """One password, once: install the start-up job, put this user in access_bpf, and (as
    group membership only counts from the next login) start the scanner as root for this
    session. Returns a HelperEngine, or None if the dialog was cancelled."""
    import getpass
    import tempfile
    folder = tempfile.mkdtemp()  # only this user can write in it
    script, plist = os.path.join(folder, "ChmodBPF"), os.path.join(folder, "daemon.plist")
    with open(script, "w") as f:
        f.write(CHMOD_BPF)
    with open(plist, "w") as f:
        f.write(BPF_DAEMON)
    q = shlex.quote
    install = " && ".join((
        "mkdir -p %s" % q(os.path.dirname(BPF_SCRIPT)),
        "install -o root -g wheel -m 755 %s %s" % (q(script), q(BPF_SCRIPT)),
        "install -o root -g wheel -m 644 %s %s" % (q(plist), q(BPF_PLIST)),
        "(dseditgroup -o read %s >/dev/null 2>&1 || dseditgroup -o create %s)" % (
            BPF_GROUP, BPF_GROUP),
        "dseditgroup -o edit -a %s -t user %s" % (q(getpass.getuser()), BPF_GROUP),
        "(launchctl bootstrap system %s 2>/dev/null || launchctl load -w %s)" % (
            q(BPF_PLIST), q(BPF_PLIST)),
        "/bin/sh %s" % q(BPF_SCRIPT),
    ))
    try:
        return start_mac_helper(timeout, before=install,
                                prompt="Network Mapper needs your password once to let you "
                                       "find Milan and AVB devices (like Wireshark). You "
                                       "won't be asked again.")
    finally:
        for path in (script, plist):
            try:
                os.remove(path)
            except OSError:
                pass
        try:
            os.rmdir(folder)
        except OSError:
            pass


def remove_mac_bpf():
    """Undo setup_mac_bpf: stop and remove the start-up job (the group stays: Wireshark may use
    it). Returns True if it was done."""
    q = shlex.quote
    command = "; ".join((
        "launchctl bootout system/%s 2>/dev/null || launchctl unload %s 2>/dev/null" % (
            BPF_LABEL, q(BPF_PLIST)),
        "rm -f %s %s" % (q(BPF_PLIST), q(BPF_SCRIPT)),
        "rmdir %s 2>/dev/null; true" % q(os.path.dirname(BPF_SCRIPT)),
    ))
    script = "do shell script %s with prompt %s with administrator privileges" % (
        applescript_string(command), applescript_string(
            "Network Mapper needs your password to remove its Milan / AVB access."))
    return subprocess.run(["/usr/bin/osascript", "-e", script], stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL).returncode == 0


LOG = os.path.expanduser("~/Library/Logs/Network Mapper.log")
PROMPT = ("Network Mapper needs your password to find AVB and Milan devices. "
          "Cancel to map without them.")


def applescript_string(text):
    """Quote text for AppleScript: in double quotes, with backslashes and quotes escaped."""
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def free_port():
    """A free TCP port on 127.0.0.1 for the helper to listen on."""
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def scanner_command(env=""):
    """The command that runs this program: the app itself, or (run from the source code, e.g.
    in VS Code) Python with the package, from the folder it's in. `env` ("NAME=value ") goes
    right in front of the program, so the program gets it (not a cd before it)."""
    if getattr(sys, "frozen", False):
        return env + shlex.quote(sys.executable)
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return "cd %s && %s%s -m dante_mapper" % (shlex.quote(root), env,
                                              shlex.quote(sys.executable))


def start_mac_helper(timeout=30, before=None, prompt=PROMPT):
    """Ask for the administrator password (the standard macOS dialog) and start the scanner as
    root. Returns a HelperEngine, or None if the dialog was cancelled or the helper didn't
    start."""
    port = free_port()
    token = secrets.token_hex(16)  # the key: only this app and the helper know it
    try:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        with open(LOG, "a") as f:  # made by us, so the user can read it
            f.write("\n--- %s ---\n" % time.ctime())
    except OSError:
        pass
    # The key goes in the environment: another user's process can't read a root process's.
    command = "(%s --helper --port %d --idle-quit 20 >> %s 2>&1 &)" % (
        scanner_command("NM_TOKEN=%s " % token), port, shlex.quote(LOG))
    # More to do as administrator first, under the same password (and if it fails, the
    # dialog's call fails).
    if before:
        command = "%s && %s" % (before, command)
    script = "do shell script %s with prompt %s with administrator privileges" % (
        applescript_string(command), applescript_string(prompt))
    asked = subprocess.run(["/usr/bin/osascript", "-e", script], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
    if asked.returncode != 0:
        return None
    # The helper starts in the background: wait for it to answer.
    helper = HelperEngine(port, token)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if helper.alive():
            return helper
        time.sleep(0.3)
    return None
