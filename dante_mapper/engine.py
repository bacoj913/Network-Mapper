"""The scanner behind the application window.

LocalEngine runs the scans in this process (Windows, Linux, or a Mac without the password).
HelperEngine communicates with a scanner running as root (on a Mac, after the administrator
password is entered), over a private connection on this computer whose key only this
application holds.

Both have the same methods: scan(options), status(), identify(device_id), route(request) and
close(). The options are a dict: interface, switches (list), duration, unica_user, unica_password,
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
import urllib.parse
import urllib.request

DEFAULTS = {
    "interface": "", "secondary": "", "switches": [], "cable_test": "off",
    "write_community": "private", "duration": 4.0, "unica_user": "powersoft",
    "unica_password": "powersoft", "ccm_user": "", "ccm_password": "", "unica_state": True,
    "avb": True, "sweep": True,
    "demo": False, "load": None, "logins": [], "find_switches": True,
    "read_community": "public",
    # The default SNMPv3 user: {"user", "auth", "auth_password", "priv", "priv_password"}.
    "snmp_v3": {},
    # Rescan: leave out devices known only from the ARP cache that do not answer a ping.
    "prune_missing": True,
    # Read every Dante and AVB device again every 30 s, in case a change notification was
    # missed. Off: a device is read again only when it reports a change.
    "reread_audio": False,
    # Beta: cable lengths from Milan devices' link delay; when off, the request is never sent.
    "link_delay": False,
    # A switch that does not answer SNMP: read it over SSH (and Telnet, when allowed) with the
    # switch login ({"user", "password"}), the company profile's switch logins, then the
    # factory login.
    "switch_cli": True, "switch_telnet": False, "switch_login": {}, "switch_cli_logins": [],
    # Intercom systems (comms.py, Settings → Beta): read them after each scan and between
    # scans; the RRCS gateways of Riedel Artist ("10.0.0.5, 10.0.0.6:8193"); Green-GO's OSC
    # script port.
    "comms": False, "rrcs_servers": "", "greengo_port": 8000,
    # DirectOut processors (directout.py): control addresses to read besides the ones found
    # by name ("192.0.2.30, 192.0.2.31").
    "directout_hosts": "",
}


def ping(ip, count=4, timeout=6):
    """Ping an address with the system's ping command: (answered, "4 of 4 answered · 0.4 ms
    average" or the reason for failure). Requires no administrator rights."""
    import re
    import subprocess
    if sys.platform.startswith("win"):
        command = ["ping", "-n", str(count), "-w", "1000", ip]
    else:
        command = ["ping", "-c", str(count), "-i", "0.2", "-W", "1" if sys.platform.startswith(
            "linux") else "1000", ip]
    try:
        from . import netif  # (its hidden(): no console window on Windows)
        out = subprocess.run(command, capture_output=True, text=True, timeout=timeout,
                             **netif.hidden()).stdout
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
    """The argparse-style namespace that cli.State expects."""
    o = dict(DEFAULTS)
    o.update(options or {})
    return argparse.Namespace(
        interface=o["interface"] or None, secondary=o.get("secondary") or None,
        cable_test=o.get("cable_test") or "off", write_community=o.get("write_community"),
        switch=list(o["switches"]),
        duration=float(o["duration"]), unica_user=o["unica_user"],
        unica_password=o["unica_password"], no_unica_state=not o["unica_state"],
        ccm_user=o.get("ccm_user") or "", ccm_password=o.get("ccm_password") or "",
        standard_logins=list(o.get("standard_logins") or []),
        standard_for=o.get("standard_for"),
        no_avb=not o["avb"], no_sweep=not o["sweep"], demo=o["demo"] or False,
        load=o["load"] or None, logins=list(o.get("logins") or []),
        no_find_switches=not o.get("find_switches", True),
        read_community=o.get("read_community") or "public",
        snmp_v3=dict(o.get("snmp_v3") or {}),
        prune_missing=bool(o.get("prune_missing")),
        reread_audio=bool(o.get("reread_audio")),
        link_delay=bool(o.get("link_delay")),
        switch_cli=switch_cli(o),
        no_comms=not o.get("comms", False), rrcs=o.get("rrcs_servers") or "",
        greengo_port=int(o.get("greengo_port") or 8000),
        directout=o.get("directout_hosts") or "")


def switch_cli(options):
    """The command-line reading settings for the scanner, or None when it is off:
    {"telnet": bool, "logins": [{"user", "password"}]}."""
    if not options.get("switch_cli", True):
        return None
    from . import logins
    mine = [options.get("switch_login") or {}] + list(options.get("switch_cli_logins") or [])
    return {"telnet": bool(options.get("switch_telnet")),
            "logins": [d for d in mine if isinstance(d, dict) and d.get("user")],
            # (the standard logins, when switches are ticked for them: tried first)
            "standard": logins.standard_for("switch", options.get("standard_logins"),
                                            options.get("standard_for"))}


class LocalEngine:
    """Runs the scanner in this process: the window calls it directly, without a helper."""
    privileged = None  # unknown: depends on how this process was started

    def __init__(self):
        """Start with default settings and no map; log lines go to this engine's own list."""
        from . import cli
        self.state = cli.State(args_from({}))
        self.state.say = self._say
        self.generation = 0
        self._seen = None
        self._event_seq = 0  # the last monitor event already passed on

    def _say(self, line):
        """Print a line and keep it in the log that the window shows (the last 200 lines)."""
        from . import cli
        cli.out(line)
        self.state.log = (self.state.log + [line])[-200:]

    def scan(self, options):
        """Start a scan with these settings in the background; status() shows when it is done."""
        self.state.args = args_from(options)
        threading.Thread(target=self.state.scan, daemon=True).start()

    def status(self):
        """The current state for the window: scanning or not, the map, the log, new events and
        traffic. `generation` increases by one for each new (or changed) map."""
        # A new map is a new object: count it here, where it is read, so it is counted once.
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
        """Flash a device's lights. Returns a description of the action; raises ValueError if it
        cannot be done."""
        return self.state.identify(device_id)

    def route(self, request):
        """Connect or clear one channel or stream (see cli.State.route). Returns a description."""
        message = self.state.route(request)
        self._seen = None  # the same map object, changed: the window reloads it
        return message

    def reread(self, device_id):
        """Read one device again now (after a change to it). Returns what changed."""
        return self.state.reread(device_id)

    def temp_history(self, device_id):
        """A device's temperatures over time (temphistory.History.get)."""
        return self.state.temps.get(device_id)

    def pause(self, paused):
        """Offline: nothing is sent to the network between scans (no device read, pinged or
        searched for, no switch read); listening goes on. False: back to normal."""
        self.state.monitor.paused = bool(paused)

    def close(self):
        """Nothing to stop: the scanner ends with this process."""
        pass


class HelperEngine:
    """Communicates with the scanner helper running as root, over its private web API on
    127.0.0.1 (see cli.make_handler). Has the same methods as LocalEngine."""
    privileged = True

    def __init__(self, port, token):
        """Connect to the helper on this port, with the key it was started with."""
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
        """True if the helper is running and answering."""
        try:
            return self._call("topology", timeout=1).get("app") is not None
        except (OSError, ValueError):
            return False

    def scan(self, options):
        """Request a scan with these settings from the helper."""
        self._call("rescan", {"options": options})

    def status(self):
        """The current state for the window, as LocalEngine.status(), read from the helper."""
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
        """Ask the helper to flash a device's lights. Returns a description of the action; raises
        ValueError with the helper's reason if it cannot be done."""
        try:
            reply = self._call("identify", {"device": device_id})
        except urllib.error.HTTPError as err:
            try:
                with err:
                    reply = json.loads(err.read())
            except ValueError:
                raise ValueError("identify failed (%s)" % err.code) from None
            raise ValueError(reply.get("message", "identify failed")) from None
        return reply["message"]

    def route(self, request):
        """Ask the helper to connect or clear a channel. Returns a description of the change;
        raises ValueError with the helper's reason if it cannot be made."""
        try:
            reply = self._call("route", request, timeout=8)
        except urllib.error.HTTPError as err:
            try:
                with err:
                    reply = json.loads(err.read())
            except ValueError:
                raise ValueError("routing failed (%s)" % err.code) from None
            raise ValueError(reply.get("message", "routing failed")) from None
        return reply["message"]

    def reread(self, device_id):
        """Ask the helper to read one device again now. Returns what changed."""
        return self._call("reread", {"device": device_id}, timeout=10).get("changed") or []

    def temp_history(self, device_id):
        """A device's temperatures over time, from the helper (temphistory.History.get)."""
        return self._call("temps?id=" + urllib.parse.quote(str(device_id)), timeout=5)

    def pause(self, paused):
        """As LocalEngine.pause, in the helper."""
        self._call("pause", {"paused": bool(paused)}, timeout=2)

    def close(self):
        """Tell the helper to quit (harmless if it has already stopped)."""
        try:
            self._call("quit", {}, timeout=2)
        except (OSError, ValueError):
            pass


# --- Milan / AVB on a Mac without a password each time ---------------------------------------
#
# Milan and AVB devices communicate over raw Ethernet (AVDECC), not IP. On a Mac, raw Ethernet
# goes through the packet filter devices, /dev/bpf*, which only root may open. Wireshark, Hive
# and Milan Manager solve this once, at installation: a small job at every start-up lets the
# group access_bpf use those devices, and the user is added to that group. This application
# does the same: after a one-time setup (one password), from the next login the application
# scans everything as the user.

BPF_GROUP = "access_bpf"  # the group that Wireshark's ChmodBPF also uses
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
    # Opening a device creates the next one: create them all now, so that all get the group.
    read -r -n 0 < /dev/bpf$i > /dev/null 2>&1
    i=$((i + 1))
done
chgrp %(group)s /dev/bpf*
chmod g+rw /dev/bpf*
""" % {"label": BPF_LABEL, "group": BPF_GROUP}
# The launchd job that runs that script at every start-up. (The DOCTYPE is inserted separately
# only to keep these lines short.)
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
    """True if this user can already open the Mac's packet filter devices (set up by this
    application or by Wireshark, or when running as root): Milan / AVB without a password."""
    import glob
    devices = sorted(glob.glob("/dev/bpf*"))
    return bool(devices) and all(os.access(d, os.R_OK | os.W_OK) for d in devices[:4])


def bpf_installed():
    """True if this application's start-up job is installed."""
    return os.path.exists(BPF_PLIST)


def setup_mac_bpf(timeout=30):
    """One password, once: install the start-up job, add this user to access_bpf, and (because
    group membership takes effect only from the next login) start the scanner as root for this
    session. Returns a HelperEngine, or None if the dialog was canceled."""
    import getpass
    import tempfile
    folder = tempfile.mkdtemp()  # writable only by this user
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
                                prompt="Network Mapper requires your password once to "
                                       "enable Milan / AVB discovery (as Wireshark does). "
                                       "You will not be asked again.")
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
    """Undo setup_mac_bpf: stop and remove the start-up job (the group remains, because Wireshark
    may use it). Returns True on success."""
    q = shlex.quote
    command = "; ".join((
        "launchctl bootout system/%s 2>/dev/null || launchctl unload %s 2>/dev/null" % (
            BPF_LABEL, q(BPF_PLIST)),
        "rm -f %s %s" % (q(BPF_PLIST), q(BPF_SCRIPT)),
        "rmdir %s 2>/dev/null; true" % q(os.path.dirname(BPF_SCRIPT)),
    ))
    script = "do shell script %s with prompt %s with administrator privileges" % (
        applescript_string(command), applescript_string(
            "Network Mapper requires your password to remove its Milan / AVB access."))
    return subprocess.run(["/usr/bin/osascript", "-e", script], stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL).returncode == 0


LOG = os.path.expanduser("~/Library/Logs/Network Mapper.log")
PROMPT = ("Network Mapper requires your password to find Milan / AVB devices. "
          "Click Cancel to map the network without them.")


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
    """The command that runs this program: the application itself, or (when run from the source
    code, for example in VS Code) Python with the package, from its folder. `env` ("NAME=value ")
    goes directly in front of the program, so that the program receives it (rather than a cd
    before it)."""
    if getattr(sys, "frozen", False):
        return env + shlex.quote(sys.executable)
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return "cd %s && %s%s -m dante_mapper" % (shlex.quote(root), env,
                                              shlex.quote(sys.executable))


def start_mac_helper(timeout=30, before=None, prompt=PROMPT):
    """Ask for the administrator password (the standard macOS dialog) and start the scanner as
    root. Returns a HelperEngine, or None if the dialog was canceled or the helper did not
    start."""
    port = free_port()
    token = secrets.token_hex(16)  # the key, known only to this application and the helper
    try:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        with open(LOG, "a") as f:  # created by this process, so that the user can read it
            f.write("\n--- %s ---\n" % time.ctime())
    except OSError:
        pass
    # The key is passed in the environment, which another user's process cannot read.
    command = "(%s --helper --port %d --idle-quit 20 >> %s 2>&1 &)" % (
        scanner_command("NM_TOKEN=%s " % token), port, shlex.quote(LOG))
    # Further commands to run as administrator first, under the same password (if they fail,
    # the dialog's call fails).
    if before:
        command = "%s && %s" % (before, command)
    script = "do shell script %s with prompt %s with administrator privileges" % (
        applescript_string(command), applescript_string(prompt))
    asked = subprocess.run(["/usr/bin/osascript", "-e", script], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
    if asked.returncode != 0:
        return None
    # The helper starts in the background: wait until it answers.
    helper = HelperEngine(port, token)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if helper.alive():
            return helper
        time.sleep(0.3)
    return None
