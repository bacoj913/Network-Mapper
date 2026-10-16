"""The scanner behind the app window.

LocalEngine runs the scans in this process (Windows, Linux, or a Mac without the password).
HelperEngine talks to a scanner running as root (on a Mac given the administrator password),
over a private connection on this computer that only this app holds the key to.

Both have the same methods: scan(options), status(), identify(device_id), close().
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
    "demo": False, "load": None,
}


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
        load=o["load"] or None)


class LocalEngine:
    privileged = None  # unknown: depends how this process was started

    def __init__(self):
        from . import cli
        self.state = cli.State(args_from({}))
        self.state.say = self._say
        self.generation = 0
        self._seen = None

    def _say(self, line):
        from . import cli
        cli.out(line)
        self.state.log = (self.state.log + [line])[-200:]

    def scan(self, options):
        self.state.args = args_from(options)
        threading.Thread(target=self.state.scan, daemon=True).start()

    def status(self):
        # A new map is a new object: count it here, where it's read, so it's seen exactly once.
        model = self.state.model
        if model is not None and model is not self._seen:
            self._seen = model
            self.generation += 1
        return {"scanning": self.state.scanning, "model": model,
                "log": list(self.state.log), "generation": self.generation}

    def identify(self, device_id):
        return self.state.identify(device_id)

    def route(self, request):
        message = self.state.route(request)
        self._seen = None  # the same map, changed: the window takes it again
        return message

    def close(self):
        pass


class HelperEngine:
    privileged = True

    def __init__(self, port, token):
        self.base = "http://127.0.0.1:%d/api/" % port
        self.token = token
        self._model = None
        self._generated = None
        self.generation = 0

    def _call(self, path, body=None, timeout=5):
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(self.base + path, data=data, method="POST" if data
                                         else "GET", headers={"Content-Type": "application/json",
                                                              "X-Token": self.token})
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read() or b"{}")

    def alive(self):
        try:
            return self._call("topology", timeout=1).get("app") is not None
        except (OSError, ValueError):
            return False

    def scan(self, options):
        self._call("rescan", {"options": options})

    def status(self):
        reply = self._call("topology")
        model = reply.get("model")
        if model and model.get("generated") != self._generated:
            self._generated = model.get("generated")
            self.generation += 1
        return {"scanning": reply.get("scanning"), "model": model, "log": reply.get("log", []),
                "generation": self.generation}

    def identify(self, device_id):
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
        try:
            self._call("quit", {}, timeout=2)
        except (OSError, ValueError):
            pass


LOG = os.path.expanduser("~/Library/Logs/Network Mapper.log")
PROMPT = ("Network Mapper needs your password to find AVB and Milan devices. "
          "Cancel to map without them.")


def applescript_string(text):
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def free_port():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def scanner_command():
    """The command that runs this program: the app itself, or (run from the source code, e.g.
    in VS Code) Python with the package, from the folder it's in."""
    if getattr(sys, "frozen", False):
        return shlex.quote(sys.executable)
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return "cd %s && %s -m dante_mapper" % (shlex.quote(root), shlex.quote(sys.executable))


def start_mac_helper(timeout=30):
    """Ask for the administrator password (the standard macOS dialog) and start the scanner as
    root. Returns a HelperEngine, or None if the dialog was cancelled or the helper didn't
    start."""
    port = free_port()
    token = secrets.token_hex(16)
    try:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        with open(LOG, "a") as f:  # made by us, so the user can read it
            f.write("\n--- %s ---\n" % time.ctime())
    except OSError:
        pass
    # The key goes in the environment: another user's process can't read a root process's.
    command = "NM_TOKEN=%s %s --helper --port %d --idle-quit 20 >> %s 2>&1 &" % (
        token, scanner_command(), port, shlex.quote(LOG))
    script = "do shell script %s with prompt %s with administrator privileges" % (
        applescript_string(command), applescript_string(PROMPT))
    asked = subprocess.run(["/usr/bin/osascript", "-e", script], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
    if asked.returncode != 0:
        return None
    helper = HelperEngine(port, token)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if helper.alive():
            return helper
        time.sleep(0.3)
    return None
