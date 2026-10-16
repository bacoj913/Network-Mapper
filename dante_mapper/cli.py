"""Dante network topology mapper.

    python -m dante_mapper                       scan, then open the map in a browser
    python -m dante_mapper --switch 10.0.0.2     also read a managed switch over SNMP (public)
    python -m dante_mapper --switch 10.0.0.2@mycommunity --switch 10.0.0.3
    python -m dante_mapper --interface 192.168.10.99   use the network card with this address
    python -m dante_mapper --json map.json       scan once, write the model, and stop
    python -m dante_mapper --load map.json       show a saved scan
    python -m dante_mapper --demo                show a made-up network

Run as root / administrator to also find the clock leader (PTP uses ports 319 and 320) and
AVB / Milan devices (raw Ethernet).
"""

import argparse
import errno
import json
import os
import sys
import threading
import time
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import arc, avb, demo, netif, topology, unica

IDENTIFY_SECONDS = 10

WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
APP_ID = "dante-mapper"  # /api/topology says this, so a second launch can find the first


def out(line):
    """print(), but safe in a windowed app where there may be no console."""
    try:
        print(line, flush=True)
    except (AttributeError, OSError, ValueError):
        pass


class State:
    def __init__(self, args):
        self.args = args
        self.lock = threading.Lock()
        self.model = None
        self.scanning = False
        self.log = []
        self.server = None
        self.last_seen = time.monotonic()  # when the page last asked for anything

    def say(self, line):
        out(line)
        self.log = (self.log + [line])[-50:]

    def quit(self):
        self.say("Quitting")
        if self.server:
            threading.Thread(target=self.server.shutdown, daemon=True).start()

    def identify(self, device_id):
        """Flash a device's lights by every way it supports. Returns what was done."""
        model = self.model or {}
        device = next((d for d in model.get("devices", []) if d["id"] == device_id), None)
        if not device:
            raise ValueError("no such device")
        if not device.get("identify"):
            raise ValueError("%s can't be flashed from here" % device["name"])
        if self.args.demo:
            return "Demo network: %s would flash (%s)" % (device["name"],
                                                           ", ".join(device["identify"]))
        done, errors = [], []
        if "dante" in device["identify"]:
            try:
                arc.identify(device["ips"][0])
                done.append("Dante")
            except OSError as err:
                errors.append("Dante: %s" % err)
        if "unica" in device["identify"]:
            try:
                unica.blink(device["ips"][0], True, self.args.unica_user,
                            self.args.unica_password)
                done.append("Unica")
                threading.Timer(IDENTIFY_SECONDS, self._quietly, (
                    unica.blink, device["ips"][0], False, self.args.unica_user,
                    self.args.unica_password)).start()
            except Exception as err:  # HTTP, TLS and JSON errors
                errors.append("Unica: %s" % err)
        if "avb" in device["identify"]:
            info = device["avb"]
            interface = netif.find(info["interface"])
            if interface:
                entity = {"entity_id": info["entity_id"], "mac": info["mac"],
                          "identify_control_index": info.get("identify_control_index")}
                threading.Thread(target=self._quietly, args=(
                    avb.identify, interface, entity, IDENTIFY_SECONDS), daemon=True).start()
                done.append("AVB")
            else:
                errors.append("AVB: interface %s is gone" % info["interface"])
        if not done:
            raise ValueError("; ".join(errors))
        self.say("Identify %s (%s)" % (device["name"], ", ".join(done)))
        return "%s is flashing (%s)%s" % (device["name"], ", ".join(done),
                                         "; " + "; ".join(errors) if errors else "")

    def _quietly(self, call, *args):
        try:
            call(*args)
        except Exception as err:  # a background identify must not kill the server
            self.say("Identify: %s" % err)

    def scan(self):
        with self.lock:
            if self.scanning:
                return
            self.scanning = True
        try:
            if self.args.demo:
                raw = demo.raw()
            elif self.args.load:
                with open(self.args.load) as f:
                    loaded = json.load(f)
                self.model = loaded if "devices" in loaded and "issues" in loaded else \
                    topology.build(loaded)
                return
            else:
                raw = topology.scan(
                    interface_ip=self.args.interface, switches=self.args.switch,
                    duration=self.args.duration, unica_user=self.args.unica_user,
                    unica_password=self.args.unica_password,
                    read_unica_state=not self.args.no_unica_state,
                    find_avb=not self.args.no_avb, sweep=not self.args.no_sweep, log=self.say)
            self.model = topology.build(raw)
            self.say("Map ready: %d devices, %d switches, %d flows, %d issues" % (
                len(self.model["devices"]), len(self.model["switches"]),
                len(self.model["flows"]), len(self.model["issues"])))
        finally:
            self.scanning = False


class Server(ThreadingHTTPServer):
    # On Windows, SO_REUSEADDR lets a second program take a port that's in use.
    allow_reuse_address = sys.platform != "win32"
    daemon_threads = True


def make_handler(state):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def _send(self, code, body, kind):
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, value, code=200):
            self._send(code, json.dumps(value).encode(), "application/json")

        def do_GET(self):
            state.last_seen = time.monotonic()
            path = self.path.split("?", 1)[0]
            if path in ("/", "/index.html"):
                with open(os.path.join(WEB_DIR, "index.html"), "rb") as f:
                    self._send(200, f.read(), "text/html; charset=utf-8")
            elif path == "/api/topology":
                self._json({"app": APP_ID, "scanning": state.scanning, "model": state.model,
                            "log": state.log[-8:]})
            else:
                self._send(404, b"not found", "text/plain")

        def do_POST(self):
            state.last_seen = time.monotonic()
            # Only this page's own requests: a JSON body is something another web site can't
            # make a browser send here without asking first (CORS preflight).
            if not (self.headers.get("Content-Type") or "").startswith("application/json"):
                self._send(415, b"JSON only", "text/plain")
                return
            if self.path == "/api/rescan":
                threading.Thread(target=state.scan, daemon=True).start()
                self._json({"started": True}, 202)
            elif self.path == "/api/quit":
                self._json({"ok": True})
                state.quit()
            elif self.path == "/api/identify":
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                    request = json.loads(self.rfile.read(min(length, 4096)) or b"{}")
                    self._json({"ok": True, "message": state.identify(str(request.get("device")))})
                except (ValueError, avb.AvbError, OSError) as err:
                    self._json({"ok": False, "message": str(err)}, 400)
            else:
                self._send(404, b"not found", "text/plain")

    return Handler


def main(argv=None):
    parser = argparse.ArgumentParser(prog="dante_mapper", description=__doc__.split("\n")[0])
    parser.add_argument("--interface", help="IPv4 address or name of the network card to "
                        "scan (default: every network card)")
    parser.add_argument("--switch", action="append", default=[],
                        help="managed switch to read over SNMP v2c: IP or IP@community. "
                        "Repeat for each switch")
    parser.add_argument("--duration", type=float, default=4.0,
                        help="seconds to listen for devices and clocks (default 4)")
    parser.add_argument("--unica-user", default="powersoft")
    parser.add_argument("--unica-password", default="powersoft")
    parser.add_argument("--no-unica-state", action="store_true",
                        help="don't ask Unica amplifiers whether they're in standby")
    parser.add_argument("--no-avb", action="store_true",
                        help="don't search for AVB / Milan devices")
    parser.add_argument("--no-sweep", action="store_true",
                        help="don't probe every address on the subnet for other devices")
    parser.add_argument("--json", metavar="FILE", help="scan once, write the map as JSON, exit")
    parser.add_argument("--load", metavar="FILE", help="show a map saved with --json")
    parser.add_argument("--demo", action="store_true", help="show a made-up network")
    parser.add_argument("--port", type=int, default=8470, help="web view port (default 8470)")
    parser.add_argument("--host", default="127.0.0.1",
                        help="web view address (default 127.0.0.1, this computer only)")
    parser.add_argument("--no-browser", action="store_true", help="don't open a browser")
    # Used by the macOS app: stop once no page has asked for anything for this many seconds.
    parser.add_argument("--idle-quit", type=float, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    state = State(args)
    if args.json:
        state.scan()
        with open(args.json, "w") as f:
            json.dump(state.model, f, indent=1)
        out("Wrote %s" % args.json)
        return 0

    server = None
    for port in range(args.port, args.port + 20):
        url = "http://%s:%d/" % (
            "localhost" if args.host in ("127.0.0.1", "0.0.0.0") else args.host, port)
        if is_running(url, timeout=0.5):
            # Already open (the app was started twice): show that one.
            out("Already running at %s" % url)
            if not args.no_browser:
                webbrowser.open(url)
            return 0
        try:
            server = Server((args.host, port), make_handler(state))
            break
        except OSError as err:
            if err.errno not in (errno.EADDRINUSE, getattr(errno, "WSAEADDRINUSE", -1), 10048,
                                 errno.EACCES, 10013):
                raise
    if server is None:
        out("No free port from %d to %d" % (args.port, args.port + 19))
        return 1
    state.server = server
    if args.idle_quit:
        threading.Thread(target=_quit_when_idle, args=(state, args.idle_quit),
                         daemon=True).start()
    out("Dante map at %s  (Ctrl+C or Quit in the page to stop)" % url)
    threading.Thread(target=state.scan, daemon=True).start()
    if not args.no_browser:
        threading.Timer(0.5, webbrowser.open, (url,)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def is_running(url, timeout=1.0):
    """True if a mapper answers at this address."""
    try:
        with urllib.request.urlopen(url + "api/topology", timeout=timeout) as response:
            return json.loads(response.read()).get("app") == APP_ID
    except (OSError, ValueError):
        return False


def _quit_when_idle(state, seconds):
    """Stop once the map's tab has been closed for `seconds` (it polls every few seconds; a
    background tab at least once a minute)."""
    while True:
        time.sleep(5)
        if not state.scanning and time.monotonic() - state.last_seen > seconds:
            state.say("No page open for %d minutes" % (seconds // 60))
            state.quit()
            return

