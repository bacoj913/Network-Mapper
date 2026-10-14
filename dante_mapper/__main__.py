"""Dante network topology mapper.

    python -m dante_mapper                       scan, then open the map in a browser
    python -m dante_mapper --switch 10.0.0.2     also read a managed switch over SNMP (public)
    python -m dante_mapper --switch 10.0.0.2@mycommunity --switch 10.0.0.3
    python -m dante_mapper --interface 192.168.10.99   use the network card with this address
    python -m dante_mapper --json map.json       scan once, write the model, and stop
    python -m dante_mapper --load map.json       show a saved scan
    python -m dante_mapper --demo                show a made-up network

Run as root / administrator to also find the clock leader (PTP uses ports 319 and 320).
"""

import argparse
import json
import os
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import demo, topology

WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")


class State:
    def __init__(self, args):
        self.args = args
        self.lock = threading.Lock()
        self.model = None
        self.scanning = False
        self.log = []

    def say(self, line):
        print(line, flush=True)
        self.log = (self.log + [line])[-50:]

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
                    read_unica_state=not self.args.no_unica_state, log=self.say)
            self.model = topology.build(raw)
            self.say("Map ready: %d devices, %d switches, %d flows, %d issues" % (
                len(self.model["devices"]), len(self.model["switches"]),
                len(self.model["flows"]), len(self.model["issues"])))
        finally:
            self.scanning = False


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
            path = self.path.split("?", 1)[0]
            if path in ("/", "/index.html"):
                with open(os.path.join(WEB_DIR, "index.html"), "rb") as f:
                    self._send(200, f.read(), "text/html; charset=utf-8")
            elif path == "/api/topology":
                self._json({"scanning": state.scanning, "model": state.model,
                            "log": state.log[-8:]})
            else:
                self._send(404, b"not found", "text/plain")

        def do_POST(self):
            if self.path == "/api/rescan":
                threading.Thread(target=state.scan, daemon=True).start()
                self._json({"started": True}, 202)
            else:
                self._send(404, b"not found", "text/plain")

    return Handler


def main(argv=None):
    parser = argparse.ArgumentParser(prog="dante_mapper", description=__doc__.split("\n")[0])
    parser.add_argument("--interface", help="IPv4 address of the network card on the Dante "
                        "network (default: the system's choice)")
    parser.add_argument("--switch", action="append", default=[],
                        help="managed switch to read over SNMP v2c: IP or IP@community. "
                        "Repeat for each switch")
    parser.add_argument("--duration", type=float, default=4.0,
                        help="seconds to listen for devices and clocks (default 4)")
    parser.add_argument("--unica-user", default="powersoft")
    parser.add_argument("--unica-password", default="powersoft")
    parser.add_argument("--no-unica-state", action="store_true",
                        help="don't ask Unica amplifiers whether they're in standby")
    parser.add_argument("--json", metavar="FILE", help="scan once, write the map as JSON, exit")
    parser.add_argument("--load", metavar="FILE", help="show a map saved with --json")
    parser.add_argument("--demo", action="store_true", help="show a made-up network")
    parser.add_argument("--port", type=int, default=8470, help="web view port (default 8470)")
    parser.add_argument("--host", default="127.0.0.1",
                        help="web view address (default 127.0.0.1, this computer only)")
    parser.add_argument("--no-browser", action="store_true", help="don't open a browser")
    args = parser.parse_args(argv)

    state = State(args)
    if args.json:
        state.scan()
        with open(args.json, "w") as f:
            json.dump(state.model, f, indent=1)
        print("Wrote %s" % args.json)
        return 0

    server = ThreadingHTTPServer((args.host, args.port), make_handler(state))
    url = "http://%s:%d/" % ("localhost" if args.host in ("127.0.0.1", "0.0.0.0") else args.host,
                             args.port)
    print("Dante map at %s  (Ctrl+C to stop)" % url, flush=True)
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


if __name__ == "__main__":
    sys.exit(main())
