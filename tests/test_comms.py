"""Intercom systems: the readers (Clear-Com CCM, AES70, Riedel RRCS, Green-GO OSC), against
stand-in devices, and what the map and the Config tab make of their readings."""

import argparse
import copy
import os
import socket
import struct
import sys
import threading
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from dante_mapper import (aes70, ccm, cli, comms, demo, greengo, layout, rrcs,  # noqa: E402
                          smartpanel, topology)

# --- Clear-Com CCM ------------------------------------------------------------------------

CCM = {
    "/api/1/devices/1/liveStatus": {"label": "BASE", "version": "4.2", "state": "ok",
                                    "uptime": 100},
    "/api/1/roles": [{"id": 1, "label": "Director", "type": "FSII-BP", "settings": {
        "keysets": [{"keysetIndex": 0, "connections": [{"res": "/api/1/connections/3"}],
                     "activationState": "talkListen", "isLatching": True}],
        "sidetoneLevel": -12, "callAlert": True, "headset": {"micGain": "medium"}}},
        {"id": 2, "label": "Camera 1", "type": "FSII-BP"},
        {"id": 3, "label": "FOH", "type": "HRM-4X"}],
    "/api/1/devices/1/endpoints": [
        {"id": 11, "label": "BP-01", "type": "FSII-BP", "versionSW": "4.2", "liveStatus": {
            "status": "online", "role": 1, "antennaIndex": 1, "antennaSlot": 2,
            "batteryLevel": 12, "longevity": {"hours": 1, "minutes": 5}, "RSSI": -60,
            "linkQuality": 80, "keyState": [{"keysetIndex": 0, "currentState": "talk+listen"}]}},
        {"id": 12, "label": "BP-02", "type": "FSII-BP", "role": {"id": 2, "label": "Camera 1"},
         "liveStatus": {"status": "offline", "role": 65535}},
        {"id": 21, "label": "TCVR-1", "type": "FSII-Antenna", "antennaIndex": 1,
         "liveStatus": {"status": "online"}},
        {"id": 31, "label": "HRM-FOH", "type": "HRM-4X", "versionSW": "4.4",
         "liveStatus": {"status": "online", "role": 3}}],
    "/api/1/connections": [{"id": 3, "label": "Production", "type": "partyline"}],
    "/api/1/connections/liveStatus": [{"id": 3, "label": "Production", "participants": [
        {"id": 11, "label": "BP-01", "type": "FSII-BP", "joinState": "Talk-Listen"},
        {"id": 90, "label": "2W A", "type": "2W", "joinState": "Talk-Listen",
         "events": {"call": True}}]}],
    "/api/1/devices/1/interfaces/0/ports": [
        {"port_id": 1, "port_label": "2W A", "audioInterfaceType_shortName": "2W",
         "port_connections": {"3": {"connectionState": 1}}, "liveStatus": {"online": True}}],
    "/api/1/devices/1/gpio": [{"id": 1, "label": "GPO 1", "type": 1,
                               "liveStatus": {"status": True}}],
}


def ccm_get(answers):
    def get(ip, path, timeout):
        if path not in answers:
            raise ccm.CcmError("%s: HTTP Error 404" % path)
        return answers[path]
    return get


# An Arcadia: every path needs the token of a login; roles as rolesets and keysets.
ARCADIA = {
    "/api/2/devices": [{"device_label": "REMOTE", "isHost": False},
                       {"device_label": "ARCADIA-1", "versionSW": "4.2.83", "isHost": True,
                        "deviceType_name": "NEP-ARCADIA",
                        "device_liveStatus": {"state": "Connected"}, "uptime": 50}],
    "/api/2/rolesets": [{"id": 7, "gid": "g-foh", "label": "FOH", "sessions": {
        "a": {"data": {"type": "HRM-4X", "settings": {"defaultRole": 70}}},
        "b": {"data": {"type": "FSII-BP", "settings": {"defaultRole": 71}}}}},
        {"id": 8, "gid": "g-stage", "label": "Stage", "keysets": [{"id": 80}]}],
    "/api/2/keysets": [
        {"id": 70, "type": "HRM-4X", "settings": {"speakerLevel": -10, "keysets": [
            {"keysetIndex": 1, "entities": [{"res": "/api/1/connections/3"}]}]}},
        {"id": 71, "type": "FSII-BP", "settings": {"keysets": [
            {"keysetIndex": 1, "entities": [{"res": "/api/1/connections/3"}]}]}},
        {"id": 80, "type": "HBP-2X", "settings": {"sidetone": True, "keysets": []}}],
    "/api/1/devices/endpoints": [
        {"id": 31, "label": "HRM-FOH", "type": "HRM-4X",
         "liveStatus": {"status": "online", "association": {"dpId": 7}}},
        {"id": 32, "label": "HBP-01", "type": "HBP-2X",
         "liveStatus": {"status": "online", "rolesetAssociation": "g-stage", "rssi": -50}},
        {"id": 33, "label": "ANT-1", "type": "FSII-TCVR", "isGateway": True,
         "liveStatus": {"status": "online"}}],
    "/api/1/connections": [{"id": 3, "label": "Production", "type": "partyline"}],
    "/api/1/connections/liveStatus": [],
    "/api/1/devices/interfaces/ports": [
        {"port_id": 1, "port_label": "2W A", "audioInterfaceType_shortName": "2W",
         "res": "/api/1/devices/1/interfaces/1/ports/1",
         "port_connections": {"3": {"connectionState": 1}}, "liveStatus": {"online": True}}],
    "/api/1/devices/1/interfaces/1/ports/1/nulling": {"nulling": "done"},
}


def arcadia(password="secret"):
    """(get, log_in, logins seen) for a stand-in Arcadia whose login is admin / `password`."""
    seen = []

    def log_in(ip, user, given, timeout):
        seen.append((user, given))
        if (user, given) != ("admin", password):
            raise ccm.CcmError("login refused", 401)
        return "TOKEN"

    def get(ip, path, timeout, token=None):
        if token != "TOKEN":
            raise ccm.CcmError("%s: Unauthorized" % path, 401)
        if path not in ARCADIA:
            raise ccm.CcmError("%s: HTTP Error 404" % path, 404)
        return ARCADIA[path]
    return get, log_in, seen


class CcmTest(unittest.TestCase):
    def tearDown(self):
        ccm._TOKENS.clear()

    def test_dump(self):
        """--dump saves what the station answers, with passwords and tokens removed; the
        password and the token are never printed or saved."""
        import json
        import tempfile
        answers = {"/api/2/rolesets": [{"id": 1, "label": "FSBP 1", "settings": {
            "pin": "1234", "adminPin": "9876", "pinout": "panel", "userPassword": "hunter2",
            "authToken": "abc"}}]}

        def get(ip, path, timeout, token=None):
            self.assertEqual(token, "TOKEN-123")
            if path not in answers:
                raise ccm.CcmError("Not Found", 404)
            return answers[path]
        said = []
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "out.json")
            ccm.dump("10.0.0.9", "admin", "s3cret", path, say=said.append, get=get,
                     log_in=lambda *a: "TOKEN-123")
            with open(path) as f:
                text = f.read()
        saved = json.loads(text)
        role = saved["/api/2/rolesets"][0]["settings"]
        self.assertEqual(role["userPassword"], "(removed)")
        self.assertEqual(role["authToken"], "(removed)")
        self.assertEqual(saved["/api/1/roles"], {"error": "404"})
        self.assertEqual((role["pin"], role["adminPin"], role["pinout"]),
                         ("(removed)", "(removed)", "panel"))
        for secret in ("hunter2", "s3cret", "TOKEN-123", "abc", "1234", "9876"):
            self.assertNotIn(secret, text + "".join(said))

    def test_login(self):
        """A station that asks for a login: logged in to, then read where Arcadia keeps it."""
        get, log_in, seen = arcadia()
        out = ccm.read("10.0.0.9", get=get, log_in=log_in, credentials=("admin", "secret"))
        self.assertEqual(out["ports"][0]["nulling"], "Nulled")  # (a 2-wire port's nulling)
        self.assertEqual(seen, [("admin", "secret")])
        self.assertEqual((out["label"], out["firmware"], out["state"]),
                         ("ARCADIA-1", "4.2.83", "Connected"))
        foh, stage = out["roles"]
        self.assertEqual((foh["label"], foh["type"], stage["type"]),
                         ("FOH", "HRM-4X, FSII-BP", "HBP-2X"))
        self.assertEqual(comms.key_text(foh["keys"][0]),
                         "Key 1: Production (Device Type: HRM-4X)")
        self.assertEqual(foh["settings"], [["HRM-4X: Speaker Level", "-10"]])
        self.assertEqual(stage["settings"], [["Sidetone", "On"]])
        station, = out["stations"]
        pack, = out["beltpacks"]
        self.assertEqual((station["role"], pack["role"], pack["rssi"]), ("FOH", "Stage", -50))
        self.assertEqual(out["transceivers"][0]["label"], "ANT-1")
        self.assertEqual(out["ports"][0]["channels"], ["Production"])
        self.assertEqual(out["errors"], [])
        # The next reading uses the same token: no new login.
        ccm.read("10.0.0.9", get=get, log_in=log_in, credentials=("admin", "secret"))
        self.assertEqual(len(seen), 1)

    def test_lq_login(self):
        """LQ: no login form (/auth/local/login: Not Found); POST /api/1/auth/login with JSON
        {"username", "password"}, answered 204 with the token in its Authorization header.
        Its roles are /api/1/roles (no role sets)."""
        import http.server
        import json as json_

        class Station(http.server.BaseHTTPRequestHandler):
            def answer(self, status, body=b"", headers=()):
                self.send_response(status)
                for name, value in headers:
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                if self.path != "/api/1/auth/login":
                    return self.answer(404)
                given = json_.loads(body)
                if given.get("password") != "secret":
                    return self.answer(401)
                self.answer(204, headers=[("Authorization", "Bearer eyJ.lq.x")])

            def do_GET(self):
                if self.headers.get("Authorization") != "Bearer eyJ.lq.x":
                    return self.answer(401)
                data = {"/api/2/devices": [{"device_label": "LQ-R", "isHost": True,
                                            "deviceType_name": "LQ-R"}],
                        "/api/1/roles": [{"id": 1, "label": "Director", "type": "LQ"}],
                        "/api/1/devices/endpoints": [], "/api/1/connections": [],
                        "/api/1/connections/liveStatus": [],
                        "/api/1/devices/interfaces/ports": []}.get(self.path)
                if data is None:
                    return self.answer(404)
                self.answer(200, json_.dumps(data).encode(),
                            [("Content-Type", "application/json")])

            def log_message(self, *args):
                pass
        server = http.server.HTTPServer(("127.0.0.1", 0), Station)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        address = "127.0.0.1:%d" % server.server_port
        try:
            self.assertEqual(ccm.login(address, "admin", "secret"), "eyJ.lq.x")
            out = ccm.read(address, credentials=("admin", "secret"))
            with self.assertRaises(ccm.CcmError) as caught:
                ccm._TOKENS.clear()
                ccm.login(address, "admin", "wrong")
        finally:
            server.shutdown()
            server.server_close()
            ccm._TOKENS.clear()
        self.assertIn("login refused", str(caught.exception))
        self.assertEqual((out["label"], out["model"]), ("LQ-R", "LQ Series"))
        self.assertEqual([r["label"] for r in out["roles"]], ["Director"])
        self.assertEqual(out["errors"], [])

    def test_login_lands_on_an_app_page(self):
        """The station fills in the token only on its app pages ("/" is a plain file with a
        placeholder): the login asks to come back to one, and the token is read there."""
        import http.server
        import urllib.parse
        asked = []

        class Station(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                form = urllib.parse.parse_qs(
                    self.rfile.read(int(self.headers["Content-Length"])).decode())
                self.send_response(302)
                self.send_header("Location", form["origin"][0] + "?authcode=0A1B")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_GET(self):
                asked.append(self.path)
                token = "eyJ.a.b" if self.path.startswith("/view/") else "<%= jwt %>"
                body = ('<meta name="data-ccmjwt" content="%s">' % token).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass
        server = http.server.HTTPServer(("127.0.0.1", 0), Station)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            token = ccm.login("127.0.0.1:%d" % server.server_port, "admin", "x")
        finally:
            server.shutdown()
            server.server_close()
        self.assertEqual(token, "eyJ.a.b")
        self.assertTrue(asked[0].startswith(ccm.LOGIN_ORIGIN + "?authcode="))

    def test_sent_from_the_station_card(self):
        """A CCM request leaves from this computer's card on the station's network (here the
        loopback card, 127.0.0.1), whatever the routing table says."""
        import http.server
        from dante_mapper import netif
        seen = []

        class Station(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append(self.client_address[0])
                body = b'{"label": "STATION-1"}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass
        server = http.server.HTTPServer(("127.0.0.1", 0), Station)
        thread = threading.Thread(target=server.handle_request, daemon=True)
        thread.start()
        saved = netif.source_address
        netif.source_address = lambda target: ("127.0.0.1", 0)
        try:
            answer = ccm._get("127.0.0.1:%d" % server.server_port, "/api/1/x", 2)
        finally:
            netif.source_address = saved
            server.server_close()
        self.assertEqual((answer["label"], seen), ("STATION-1", ["127.0.0.1"]))

    def test_https_when_http_refused(self):
        """A station that refuses HTTP (port 80) is asked over HTTPS, and remembered."""
        import email.message
        import io
        import urllib.error
        import urllib.request
        asked = []

        class Reply(io.BytesIO):
            headers = email.message.Message()

            def geturl(self):
                return asked[-1]

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def urlopen(req, timeout=None, context=None):
            asked.append(req.full_url)
            if req.full_url.startswith("http:"):
                raise urllib.error.URLError(ConnectionRefusedError(61, "Connection refused"))
            return Reply(b'{"label": "EDGE", "version": "1.0"}')
        saved = urllib.request.urlopen
        urllib.request.urlopen = urlopen
        try:
            self.assertEqual(ccm._get("10.0.0.7", "/api/1/x", 1)["label"], "EDGE")
            ccm._get("10.0.0.7", "/api/1/y", 1)
        finally:
            urllib.request.urlopen = saved
            ccm._SCHEMES.clear()
        self.assertEqual(asked, ["http://10.0.0.7/api/1/x", "https://10.0.0.7/api/1/x",
                                 "https://10.0.0.7/api/1/y"])

    def test_form_login(self):
        """Arcadia 4.x: the login is a web form; the page it answers with holds the token in
        <meta name="data-ccmjwt">. The form shown again: the login is refused."""
        import email.message
        saved = ccm._exchange
        sent = []

        def page(text, url="http://10.0.0.9/view/configure/channels?authcode=0A1B2C"):
            def exchange(ip, path, timeout, token=None, body=None, form=False):
                sent.append((path, form, sorted(body or {})))
                headers = email.message.Message()
                headers["X-Final-URL"] = url
                return text, headers
            ccm._exchange = exchange
        try:
            page('<html><head><meta name="data-ccmjwt" content="eyJ.a.b">'
                 '<title>Clear-Com CCM</title>')
            self.assertEqual(ccm.login("10.0.0.9", "admin", "x"), "eyJ.a.b")
            self.assertEqual(sent, [("/auth/local/login", True,
                                     ["logemail", "logpassword", "origin"])])
            # Refused: the login form again, whose page holds a token that opens nothing.
            # Refused: no login code; the page (a web app) holds a token that opens nothing.
            page('<meta name="data-ccmjwt" content="eyJ.guest.x"><app-root></app-root>',
                 url="http://10.0.0.9/login")
            with self.assertRaises(ccm.CcmError) as caught:
                ccm.login("10.0.0.9", "admin", "wrong")
            self.assertIn("login refused", str(caught.exception))
            self.assertIn("answered from /login, with no login code", str(caught.exception))
        finally:
            ccm._exchange = saved

    def test_login_answers(self):
        """The token in the JSON answer or in a cookie; a web page instead: said so."""
        import email.message
        saved = ccm._exchange

        def answer(text, cookie=None):
            headers = email.message.Message()
            if cookie:
                headers["Set-Cookie"] = cookie

            def exchange(*args, **kwargs):
                if kwargs.get("form"):
                    raise ccm.CcmError("/auth/local/login: Not Found", 404)
                return text, headers
            ccm._exchange = exchange
        try:
            answer('{"jwt": "a.b.c"}')
            self.assertEqual(ccm.login("10.0.0.9", "admin", "x"), "a.b.c")
            answer("", "jwt=eyJhbGciOi.eyJ1c2VyIjo.c2lnbmF0dXJl; Path=/; HttpOnly")
            self.assertEqual(ccm.login("10.0.0.9", "admin", "x"),
                             "eyJhbGciOi.eyJ1c2VyIjo.c2lnbmF0dXJl")
            answer("<!DOCTYPE html><html><head><title>CCM</title>")
            with self.assertRaises(ccm.CcmError) as caught:
                ccm.login("10.0.0.9", "admin", "x")
            self.assertIn("login refused", str(caught.exception))
        finally:
            ccm._exchange = saved

    def test_token_refused(self):
        """A token the station then refuses (twice: after a new login too): the login is
        said to be refused, not "Unauthorized"."""
        get, log_in, seen = arcadia()

        def refusing(ip, path, timeout, token=None):
            raise ccm.CcmError("%s: Unauthorized" % path, 401)
        with self.assertRaises(ccm.CcmError) as caught:
            ccm.read("10.0.0.9", get=refusing, log_in=log_in, credentials=("admin", "secret"))
        self.assertIn("login refused", str(caught.exception))
        self.assertNotIn("10.0.0.9", ccm._TOKENS)  # (not kept: the next reading logs in)

    def test_login_refused(self):
        get, log_in, seen = arcadia()
        with self.assertRaises(ccm.CcmError):
            ccm.read("10.0.0.9", get=get, log_in=log_in)  # (the factory login: refused)
        self.assertEqual(seen, [ccm.DEFAULT_LOGIN])

    def test_login_from_device_logins(self):
        """comms.read_one takes the station's login from Settings → Device Logins."""
        get, log_in, seen = arcadia()
        saved = ccm._get, ccm.login
        ccm._get, ccm.login = get, log_in
        try:
            out = comms.read_one("10.0.0.9", "ccm", {}, logins=[
                {"device": "ARCADIA-1", "ip": "10.0.0.9", "kind": "ccm", "user": "admin",
                 "password": "secret"}])
        finally:
            ccm._get, ccm.login = saved
        self.assertEqual((out.get("error"), out["label"]), (None, "ARCADIA-1"))

    def test_default_ccm_login(self):
        """A CCM login for every station: tried after the factory login on a station without
        its own login; a station's own login before it; none set: the factory login only. A
        company profile's fills in when Settings has none."""
        from dante_mapper import company, logins
        logins._WORKED.clear()
        used = []
        saved = ccm.read

        def read(ip, timeout=3.0, credentials=None, **kw):
            used.append(credentials)
            if credentials == ccm.DEFAULT_LOGIN and ip != "10.0.0.3":
                raise ccm.CcmError("login refused: the station did not accept the login", 401)
            return {"system": "ccm"}
        ccm.read = read
        try:
            comms.read_one("10.0.0.1", "ccm", {}, ccm_login=("ops", "pw"))
            comms.read_one("10.0.0.2", "ccm", {}, ccm_login=("ops", "pw"), logins=[
                {"device": "S", "ip": "10.0.0.2", "kind": "ccm", "user": "own",
                 "password": "x"}])
            comms.read_one("10.0.0.3", "ccm", {})
        finally:
            ccm.read = saved
            logins._WORKED.clear()
        self.assertEqual(used, [ccm.DEFAULT_LOGIN, ("ops", "pw"),
                                ccm.DEFAULT_LOGIN, ("own", "x"), ccm.DEFAULT_LOGIN])
        profile = company.load('{"company_profile": 1, "ccm": {"user": "co", '
                               '"password": "cp"}}')
        self.assertEqual(company.apply_options({}, profile)["ccm_user"], "co")
        self.assertEqual(company.apply_options({"ccm_user": "mine"}, profile)["ccm_user"],
                         "mine")

    def test_company_profile_login(self):
        """A company profile can hold a CCM station's login."""
        from dante_mapper import company
        login = {"device": "ARCADIA-1", "kind": "ccm", "user": "admin", "password": "x"}
        self.assertEqual(company.check({"logins": [login]}), [])
        self.assertTrue(company.check({"logins": [dict(login, kind="other")]}))

    def test_read(self):
        out = ccm.read("10.0.0.1", get=ccm_get(CCM))
        self.assertEqual((out["label"], out["firmware"]), ("BASE", "4.2"))
        bp1, bp2 = out["beltpacks"]
        self.assertEqual((bp1["role"], bp1["online"], bp1["battery"], bp1["time_left"],
                          bp1["talking"], bp1["antenna"]),
                         ("Director", True, 12, "1 h 05 min", [0], 1))
        # Offline: its live role is "none"; its configured role is shown.
        self.assertEqual((bp2["online"], bp2["role"]), (False, "Camera 1"))
        self.assertEqual(out["transceivers"][0]["beltpacks"], 1)
        channel = out["channels"][0]
        self.assertEqual((channel["label"], channel["members"], channel["talking"],
                          channel["calling"]), ("Production", ["BP-01", "2W A"], ["BP-01"], True))
        self.assertEqual(out["ports"], [{"label": "2W A", "desc": None, "type": "2W",
                                         "online": True, "channels": ["Production"],
                                         "settings": [], "res": None, "channel_ids": [3]}])
        self.assertEqual(out["roles"][0]["keys"], [{
            "key": 0, "channels": [3], "reply": False, "channel_names": ["Production"],
            "options": [["Activation State", "talkListen"], ["Is Latching", "On"]]}])
        self.assertEqual(out["roles"][0]["settings"], [
            ["Sidetone Level", "-12"], ["Call Alert", "On"], ["Headset Mic Gain", "medium"]])
        self.assertEqual(out["roles"][1]["settings"], [])
        station, = out["stations"]
        self.assertEqual((station["label"], station["kind"], station["role"], station["online"]),
                         ("HRM-FOH", "station", "FOH", True))
        self.assertEqual(comms.role_holders(out, "Director"), ["BP-01"])
        self.assertEqual(comms.role_holders(out, "FOH"), ["HRM-FOH"])
        self.assertEqual(comms.key_text(out["roles"][0]["keys"][0]),
                         "Key 0: Production (Activation State: talkListen, Is Latching: On)")
        self.assertEqual(comms.key_text({"key": 5, "channels": [], "reply": True}),
                         "Key 5: No channel (reply key)")
        self.assertEqual(out["gpio"], [{"label": "GPO 1", "kind": "GPO", "on": True}])
        self.assertEqual(out["errors"], [])  # (missing interfaces are not errors)

    def test_not_a_station(self):
        with self.assertRaises(ccm.CcmError):
            ccm.read("10.0.0.1", get=ccm_get({}))
        self.assertIsNone(ccm.probe("10.0.0.1", get=ccm_get({})))
        self.assertEqual(ccm.probe("10.0.0.1", get=ccm_get(CCM))["label"], "BASE")

    def test_part_missing(self):
        answers = dict(CCM)
        del answers["/api/1/roles"]
        out = ccm.read("10.0.0.1", get=ccm_get(answers))
        self.assertEqual(len(out["beltpacks"]), 2)
        self.assertTrue(any("/api/1/roles" in e for e in out["errors"]))


# --- AES70 --------------------------------------------------------------------------------

def ocp_string(text):
    data = text.encode()
    return struct.pack(">H", len(text)) + data


def ocp_response(handle, status, params):
    pdu = struct.pack(">IIBB", 10 + len(params), handle, status, 1 if params else 0) + params
    return bytes([0x3B]) + struct.pack(">HIBH", 1, 9 + len(pdu), 3, 1) + pdu


class CcmWriteTest(unittest.TestCase):
    """Changes sent to a stand-in station: each request's method, path and body."""

    def setUp(self):
        import http.server
        import json
        sent = self.sent = []

        class Station(http.server.BaseHTTPRequestHandler):
            def _take(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                sent.append((self.command, self.path, json.loads(body or b"null"),
                             self.headers.get("Authorization")))
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")
            do_POST = do_PUT = _take

            def log_message(self, *args):
                pass
        self.server = http.server.HTTPServer(("127.0.0.1", 0), Station)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.ip = "127.0.0.1:%d" % self.server.server_address[1]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def test_change_role(self):
        ccm.change_role(self.ip, {"id": 7}, {"id": 3})  # (FreeSpeak II base)
        ccm.change_role(self.ip, {"id": 8, "res": "/api/1/devices/1/endpoints/8", "gid": "e8"},
                        {"id": 4, "gid": "r4"}, token="T")  # (Arcadia)
        self.assertEqual(self.sent[0][:3], ("POST", "/api/1/devices/1/endpoints/7/changerole",
                                            {"id": 3}))
        self.assertEqual(self.sent[1], ("POST", "/api/1/devices/1/endpoints/8/changeassociation",
                                        {"gid": "e8", "association": {"gid": "r4"}},
                                        "Bearer T"))

    def test_set_key(self):
        role = ccm.parse_rolesets(
            [{"id": 1, "gid": "r1", "label": "Director", "keysets": [{"id": 20}]}],
            [{"id": 20, "type": "FSII-BP", "settings": {"keysets": [
                {"keysetIndex": 0, "connections": [{"res": "/api/1/connections/3"}]},
                {"keysetIndex": 1, "entities": []}]}}])[0]
        ccm.set_key(self.ip, role, role["keys"][1], [5], {5: "c5"}, token="T")
        method, path, body, _ = self.sent[0]
        self.assertEqual((method, path), ("PUT", "/api/2/keysets"))
        slots = body["20"]["settings"]["keysets"]
        self.assertEqual(body["20"]["type"], "FSII-BP")
        self.assertEqual(slots[1]["entities"], [{"res": "/api/1/connections/5", "type": 0,
                                                 "gid": "c5"}])
        self.assertEqual(slots[0]["connections"], [{"res": "/api/1/connections/3"}])
        with self.assertRaises(ccm.CcmError):  # (a FreeSpeak II base's roles)
            ccm.set_key(self.ip, ccm.parse_role({"id": 1}), {"key": 0}, [5])

    def test_join_port(self):
        port = ccm.parse_port({"port_label": "2W A", "res": "/api/1/devices/1/interfaces/0/ports/1",
                               "port_connections": {"3": {"joinMode": "Talk-Listen"}}})
        self.assertEqual(port["channel_ids"], [3])
        ccm.join_port(self.ip, port, 5)
        ccm.join_port(self.ip, port, 3, join=False)
        self.assertEqual([x[:3] for x in self.sent], [
            ("POST", "/api/1/devices/1/interfaces/0/ports/1/join",
             {"target": "/api/1/connections/5"}),
            ("POST", "/api/1/devices/1/interfaces/0/ports/1/leave",
             {"target": "/api/1/connections/3"})])


class Aes70Test(unittest.TestCase):
    def test_command(self):
        msg = aes70.command(7, 1, 3, 6)
        self.assertEqual(msg[0], 0x3B)
        version, size, kind, count = struct.unpack(">HIBH", msg[1:10])
        self.assertEqual((version, size, kind, count), (1, len(msg) - 1, 1, 1))
        self.assertEqual(struct.unpack(">IIIHHB", msg[10:]), (17, 7, 1, 3, 6, 0))

    def test_strings(self):
        self.assertEqual(aes70.read_string(ocp_string("Grüße") + b"x"), ("Grüße", 9))
        data = ocp_string("RTS") + ocp_string("ODIN") + ocp_string("2.4")
        self.assertEqual(aes70.parse_model_description(data), ("RTS", "ODIN", "2.4"))

    def test_read_from_device(self):
        """A stand-in OCP.1 device on this computer answers the Device Manager's calls."""
        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        port = server.getsockname()[1]
        answers = {(1, 6): ocp_string("RTS") + ocp_string("ODIN") + ocp_string("2.4.1"),
                   (1, 3): ocp_string("SN42"), (1, 4): ocp_string("OMNEO-ODIN"),
                   (1, 13): struct.pack(">H", 1), (1, 15): bytes([1]),
                   (3, 1): struct.pack(">H", 2) + struct.pack(">IIIH", 1, 2, 345, 0) +
                   struct.pack(">IIIH", 2, 4, 1, 1), (5, 1): bytes([1])}
        calls = len(aes70.CALLS)

        def device():
            conn, _ = server.accept()
            data = b""
            while len(data) < calls * 27:
                data += conn.recv(4096)
            out = b""
            for n in range(calls):
                handle, target, _, index = struct.unpack_from(">IIHH", data, n * 27 + 14)
                status = 0 if (target, index) in answers else 4  # (not implemented)
                out += ocp_response(handle, status, answers.get((target, index), b""))
            conn.sendall(out[:30])  # (in two parts: a message can arrive cut)
            conn.sendall(out[30:])
            conn.close()
        thread = threading.Thread(target=device)
        thread.start()
        try:
            info = aes70.read("127.0.0.1", port, timeout=2)
        finally:
            thread.join()
            server.close()
        self.assertEqual({k: info.get(k) for k in ("manufacturer", "model", "version", "serial",
                                                   "name", "state")},
                         {"manufacturer": "RTS", "model": "ODIN", "version": "2.4.1",
                          "serial": "SN42", "name": "OMNEO-ODIN", "state": "Operational"})
        self.assertEqual((info["reset_cause"], info["power"]), ("Internal error", "Working"))
        self.assertEqual(info["firmware"], [{"component": "Boot Loader", "version": "1.2.345"},
                                            {"component": "Component 1", "version": "2.4.1"}])
        self.assertNotIn("role", info)  # refused: left out

    def test_no_device(self):
        with self.assertRaises(aes70.Aes70Error):
            aes70.read("127.0.0.1", 1, timeout=0.5)


# --- Riedel RRCS --------------------------------------------------------------------------

class FakeRrcs:
    """The RRCS methods, answering as the gateway does: the transaction key first."""
    def __init__(self, connected=True):
        self.connected = connected
        self.keys = []

    def __getattr__(self, method):
        def call(key, *params):
            self.keys.append(key)
            return {"GetAlive": [key, 0], "GetVersion": [key, 0, "8.6.1"],
                    "IsConnectedToArtist": [key, 0, self.connected],
                    "GetState": [key, 0, "Working"],
                    "GetAllPorts": [key, [{"ObjectID": 1, "LongName": "Director Panel",
                                           "Label": "DIR", "Net": 1, "Node": 2, "Port": 1,
                                           "Input": True, "Output": True, "KeyCount": 12,
                                           "PortExType": 7}], 0],
                    "GetAllConferences": [key, [{"LongName": "Production", "Label": "PROD"}]],
                    "GetNetName": [key, 0, "NET-1"],
                    "GetAllDevices": [key, [{"LongName": "Frame 1", "Net": 1, "Node": 2,
                                             "DeviceType": "Artist-1024", "Online": True}]],
                    "GetAllIFBs": [key, [{"ObjectID": 5, "LongName": "IFB 1",
                                          "Members": [{"LongName": "Presenter"}]}]],
                    "GetAllGroups": [key, [{"LongName": "Camera Group",
                                            "Members": ["CAM 1", "CAM 2"]}]],
                    "GetTrunklineSetup": [key, [{"LongName": "Trunk A", "SourceNet": "NET-1",
                                                 "DestinationNet": "NET-2", "State": "Up"}]],
                    "GetAllActiveXps": [key, {"ErrorCode": 0, "XP Count": 1,
                                              "XP#1": [1, 2, 1, 1, 2, 9]}],
                    "GetAllKeyConfigurations": [key, [{"KeyNumber": 1, "Page": 0,
                                                       "Label": "PROD", "Function": "Talk",
                                                       "Target": "Production"}]],
                    }[method]
        return call


class RrcsTest(unittest.TestCase):
    def test_read(self):
        server = FakeRrcs()
        out = rrcs.read("10.0.0.5", server=server)
        self.assertEqual((out["version"], out["connected"], out["state"]),
                         ("8.6.1", True, "Working"))
        self.assertEqual(out["ports"][0]["address"], "1.2.1")
        self.assertEqual((out["ports"][0]["name"], out["ports"][0]["keys"]),
                         ("Director Panel", 12))
        self.assertEqual(out["conferences"][0]["name"], "Production")
        self.assertEqual(out["net_name"], "NET-1")
        self.assertEqual((out["devices"][0]["name"], out["devices"][0]["address"]),
                         ("Frame 1", "1.2"))
        self.assertEqual(out["ifbs"][0]["members"], ["Presenter"])
        self.assertEqual(out["groups"][0]["members"], ["CAM 1", "CAM 2"])
        self.assertEqual(out["trunklines"][0]["to"], "NET-2")
        self.assertEqual(out["ports"][0]["key_list"][0],
                         {"key": 1, "label": "PROD", "function": "Talk", "target": "Production"})
        self.assertEqual(out["errors"], [])
        self.assertTrue(all(k.startswith("C") and len(k) == 11 for k in server.keys))
        self.assertEqual(len(set(server.keys)), len(server.keys))  # a new key for each call

    def test_structure(self):
        """python -m dante_mapper.rrcs ADDRESS: field names and counts, never a value."""
        lines = []
        rrcs.structure("10.0.0.5", server=FakeRrcs(), say=lines.append)
        text = "\n".join(lines)
        self.assertIn("GetAllPorts: 1 record; fields:", text)
        self.assertIn("KeyCount", text)
        self.assertIn("GetAllKeyConfigurations (one panel): 1 record", text)
        for value in ("Director Panel", "Production", "NET-1", "Presenter"):
            self.assertNotIn(value, text)

    def test_servers_setting(self):
        self.assertEqual(comms.rrcs_servers("10.0.0.5, 10.0.0.6:9000;  "),
                         [("10.0.0.5", 8193), ("10.0.0.6", 9000)])
        self.assertEqual(comms.rrcs_servers(""), [])

    def test_no_gateway(self):
        with self.assertRaises(rrcs.RrcsError):
            rrcs.read("127.0.0.1", 1, timeout=0.5)


# --- Green-GO -----------------------------------------------------------------------------

PANEL_ANSWERS = {
    "/DeviceInfo/FetchDeviceInfo": {"deviceName": "PANEL-1", "firmwareVersion": "2.4.1",
                                    "deviceInfo": {"panelType": "RSP-2318", "serialNumber": "S1",
                                                   "headsetAConnectorType": "XLR4M"}},
    "/MediaPortAssignment/FetchMediaPortAssignment": {"mediaPortAssignment": {
        "media1ExternalPort": "Port 1", "media1Speed": "1 Gb/s"}},
    "/Intercom/FetchArtistName": {"artistName": "ARTIST-1"},
    "/Intercom/FetchArtistConnectionStatus": {"connectionStatus": "Disconnected"},
    "/StatusInfo/FetchHealthStatus": {"healthStatus": "Warning"},
    "/StatusInfo/FetchAlarmList": {"alarmList": [{"description": "Fan failure"}]},
    "/Ptp/FetchPtpStatus": {"ptpStatus": "Locked", "timeTransmitter": "00-0E-DD-FF-FE-00-00-01"},
    "/Ptp/FetchPtpSettings": {"domain": 0, "hybridMode": True, "timeReceiverOnly": False},
    "/Nmos/FetchStatus": {"enabled": False},
}


def panel_server(answers=PANEL_ANSWERS):
    """A stand-in SmartPanel on 127.0.0.1: answers its WebSocket's requests. Returns the port
    and the topics it received."""
    import base64
    import hashlib
    import json
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    seen = []

    def frame(text):
        data = text.encode()
        n = len(data)
        head = bytes([0x81, n]) if n < 126 else bytes([0x81, 126]) + struct.pack(">H", n)
        return head + data

    def serve():
        conn, _ = server.accept()
        buf = b""
        while b"\r\n\r\n" not in buf:
            buf += conn.recv(4096)
        head, buf = buf.split(b"\r\n\r\n", 1)
        key = [line.split(b": ", 1)[1] for line in head.split(b"\r\n")
               if line.lower().startswith(b"sec-websocket-key")][0]
        accept = base64.b64encode(hashlib.sha1(
            key + b"258EAFA5-E914-47DA-95CA-C5AB0DC11B9E").digest())
        conn.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                     b"Connection: Upgrade\r\nSec-WebSocket-Accept: " + accept + b"\r\n\r\n")
        conn.settimeout(2)
        try:
            while True:
                while len(buf) < 2:
                    buf += conn.recv(4096)
                n = buf[1] & 0x7F
                start = 2
                if n == 126:
                    n, start = struct.unpack(">H", buf[2:4])[0], 4
                while len(buf) < start + 4 + n:
                    buf += conn.recv(4096)
                mask, data = buf[start:start + 4], buf[start + 4:start + 4 + n]
                buf = buf[start + 4 + n:]
                message = json.loads(bytes(b ^ mask[i % 4] for i, b in enumerate(data)))
                seen.append(message["topic"])
                topic, body = message["topic"], message.get("body") or {}
                if topic == "/NetworkStatus/FetchNetworkStatus":
                    reply = {"interfaceId": body["interfaceId"], "macAddress":
                             "00:0e:dd:00:00:01", "ipv4Status": {"ipAddress": "10.0.0.9"}} \
                        if body["interfaceId"] == "Media1" else {"interfaceId": body[
                            "interfaceId"]}
                elif topic == "/NetworkStatus/FetchNetworkLinkStatus":
                    reply = {"interfaceId": body["interfaceId"], "linkStatus":
                             "Up" if body["interfaceId"] == "Media1" else "Down"}
                else:
                    reply = answers.get(topic, {})
                conn.sendall(frame(json.dumps({"topic": topic + "Response", "body": reply})))
        except (OSError, ValueError):
            pass
        finally:
            conn.close()
            server.close()
    threading.Thread(target=serve, daemon=True).start()
    return server.getsockname()[1], seen


class SmartPanelTest(unittest.TestCase):
    def test_read(self):
        """A panel read over its WebSocket: every request answered and parsed."""
        port, seen = panel_server()
        out = smartpanel.read("127.0.0.1", port, timeout=3)
        self.assertEqual(len(seen), len(smartpanel.requests()))
        self.assertTrue(all("Fetch" in t for t in seen))  # (read only)
        self.assertEqual((out["name"], out["panel_type"], out["firmware"]),
                         ("PANEL-1", "RSP-2318", "2.4.1"))
        self.assertEqual(out["alarms"], ["Fan failure"])
        media = next(i for i in out["interfaces"] if i["name"] == "Media 1")
        self.assertEqual((media["ip"], media["link"], media["port"]),
                         ("10.0.0.9", "Up", "Port 1"))
        self.assertEqual(out["ptp"]["state"], "Locked")
        texts = [t for _, t in comms.problems("PANEL-1", out)]
        self.assertTrue(any("not connected to Artist" in t for t in texts))
        self.assertTrue(any("health Warning" in t for t in texts))
        self.assertTrue(any("alarm: Fan failure" in t for t in texts))
        self.assertFalse(any("Media 2" in t for t in texts))  # (unused: not reported)

    def test_not_a_panel(self):
        """A Riedel device without a WebSocket: not read as a panel, and no error."""
        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        port = server.getsockname()[1]

        def answer():
            conn, _ = server.accept()
            conn.recv(4096)
            conn.sendall(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n")
            conn.close()
            server.close()
        threading.Thread(target=answer, daemon=True).start()
        with self.assertRaises(smartpanel.SmartPanelError):
            smartpanel.read("127.0.0.1", port, timeout=2)

    def test_riedel_devices_read_as_panels(self):
        """A Riedel device that is not an RRCS gateway is read as a SmartPanel; one that is
        not a panel is left out of the results."""
        model = {"devices": [{"id": "a", "name": "Riedel device", "ips": ["10.0.0.9"],
                              "manufacturer": "Riedel"},
                             {"id": "b", "name": "Riedel device", "ips": ["10.0.0.10"],
                              "manufacturer": "Riedel"}]}
        asked = []

        def read(ip, system):
            asked.append((ip, system))
            return {"system": "smartpanel"} if ip == "10.0.0.9" else None
        out = comms.read_all(model, {}, read=read)
        self.assertEqual(sorted(asked), [("10.0.0.10", "smartpanel"),
                                         ("10.0.0.9", "smartpanel")])
        self.assertEqual(list(out), ["10.0.0.9"])
        self.assertTrue(smartpanel.connected("Connected"))
        self.assertFalse(smartpanel.connected("Disconnected"))
        self.assertTrue(smartpanel.healthy("OK"))


class GreenGoTest(unittest.TestCase):
    def test_osc(self):
        msg = greengo.message("/ggo/state/channel/talk", 1, 2)
        self.assertEqual(len(msg) % 4, 0)
        self.assertEqual(greengo.parse(msg), ("/ggo/state/channel/talk", [1, 2]))
        self.assertEqual(greengo.parse(greengo.message("/a", 0.5, "x")), ("/a", [0.5, "x"]))
        self.assertIsNone(greengo.parse(b"junk"))

    def test_read_from_device(self):
        """A stand-in device answers "update" with its state, as the OSC script does."""
        device = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        device.bind(("127.0.0.1", 0))
        ours = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        ours.bind(("127.0.0.1", 0))

        def answer():
            data, sender = device.recvfrom(1024)
            self.assertEqual(greengo.parse(data)[0], "/ggo/cmd/update")
            for m in (greengo.message("/ggo/state/heartbeat", 1),
                      greengo.message("/ggo/state/channel/talk", 1, 1),
                      greengo.message("/ggo/state/channel/level", 0.75, 1),
                      greengo.message("/ggo/state/channel/input/call", 0, 2),
                      greengo.message("/ggo/state/level/main", 0.9),
                      greengo.message("/ggo/state/updated", 1)):
                device.sendto(m, sender)
        thread = threading.Thread(target=answer)
        thread.start()
        try:
            state = greengo.read("127.0.0.1", device.getsockname()[1], timeout=2, sock=ours)
        finally:
            thread.join()
            device.close()
            ours.close()
        self.assertEqual(state["channels"], {1: {"talk": 1, "level": 0.75},
                                             2: {"input_call": 0}})
        self.assertEqual(state["level_main"], 0.9)

    def test_no_answer(self):
        ours = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        ours.bind(("127.0.0.1", 0))
        try:
            with self.assertRaises(greengo.GreenGoError):
                greengo.read("127.0.0.1", ours.getsockname()[1] + 1 or 9, timeout=0.5,
                             sock=ours)
        finally:
            ours.close()


# --- the map ------------------------------------------------------------------------------

class ClassifyTest(unittest.TestCase):
    def test_systems(self):
        cases = [
            ({"manufacturer": "Clear-Com", "model": "FreeSpeak II Base"}, "ccm"),
            ({"manufacturer": "Clear-Com", "model": "Eclipse HX-Median (E-IPA-HX)"}, "eipa"),
            ({"name": "BOLERO-ANT-1", "manufacturer": "Riedel"}, "bolero"),
            ({"manufacturer": "Riedel", "model": "Artist-1024"}, "rrcs"),
            ({"manufacturer": "Bosch", "model": "RTS OMNEO ODIN"}, "aes70"),
            ({"name": "GGO-MCX"}, "greengo"),
            ({"manufacturer": "Pliant Technologies"}, "pliant"),
            ({"name": "AMP-1", "manufacturer": "Powersoft"}, None),
            ({"name": "DSP", "services": ["_oca"]}, "aes70"),
        ]
        for device, want in cases:
            self.assertEqual(comms.classify(device), want, device)
        # Bolero announces its web page over Bonjour with its name.
        self.assertEqual(comms.classify({"name": "10.0.0.9"}, {"names": ["Bolero Antenna 3"]}),
                         "bolero")

    def test_show_demo(self):
        model = topology.build(demo.raw())
        self.assertEqual([(c["name"], c["system"]) for c in model["comms"]],
                         [("FS-II-BASE", "ccm"), ("OMNEO-ODIN", "aes70")])
        texts = [i["text"] for i in model["issues"]]
        self.assertIn("FS-II-BASE: BP-03 (Camera 1) battery 14%", texts)
        self.assertIn("FS-II-BASE: BP-04 (Camera 2) weak radio link (24%)", texts)

    def test_comms_demo(self):
        model = topology.build(demo.raw_for("comms"))
        systems = sorted({c["system"] for c in model["comms"]})
        self.assertEqual(systems, ["aes70", "bolero", "ccm", "eipa", "greengo", "pliant",
                                   "rrcs"])
        by_name = {d["name"]: d for d in model["devices"]}
        self.assertEqual(len(by_name["BOLERO-ANT-1"]["comms"]["streams"]), 1)
        self.assertIn("CrewWare", by_name["CREWCOM-CU"]["comms"]["note"])
        self.assertTrue(all(topology.comms_device(by_name[c["name"]]) for c in model["comms"]
                            if c["system"] != "aes70"))
        # The ODIN is the PTPv2 leader: no Bolero clock warning.
        self.assertFalse([i for i in model["issues"] if "PTPv2" in i["text"]])

    def test_bolero_without_ptp2(self):
        raw = demo.raw_for("comms")
        raw["clock"]["leaders"] = [x for x in raw["clock"]["leaders"] if x["version"] != 2]
        model = topology.build(raw)
        self.assertTrue([i for i in model["issues"] if "no PTPv2 clock leader" in i["text"]])

    def test_rrcs_gateway_not_set(self):
        raw = demo.raw_for("comms")
        del raw["comms"]["192.168.10.93"]
        model = topology.build(raw)
        artist = next(d for d in model["devices"] if d["name"] == "ARTIST-1024")
        self.assertIn("RRCS Gateways", artist["comms"]["note"])

    def test_join_devices(self):
        """Two network ports of one unit shown as one device: joined by MAC (Same Device As…),
        or (the option) a Clear-Com Dante port that does not answer CCM with the one station
        read; the Dante device is kept, with the station's addresses, ports and reading."""
        raw = demo.raw_for("comms")
        model = topology.build(raw)
        base = next(d for d in model["devices"] if d["name"] == "FS-II-BASE")
        arcadia = next(d for d in model["devices"] if d["name"] == "ARCADIA")
        joined = topology.join_devices(model, [(arcadia["macs"][0], base["macs"][0])])
        names = [d["name"] for d in joined["devices"]]
        self.assertIn("FS-II-BASE", names)
        self.assertNotIn("ARCADIA", names)
        one = next(d for d in joined["devices"] if d["name"] == "FS-II-BASE")
        self.assertEqual(set(one["ips"]), set(base["ips"] + arcadia["ips"]))
        self.assertEqual(one["joined"]["name"], "ARCADIA")
        self.assertEqual(len(one["attachments"]),
                         len(base["attachments"]) + len(arcadia["attachments"]))
        self.assertTrue(all(i.get("device") != arcadia["id"] for i in joined["issues"]))
        self.assertEqual(len(model["devices"]), len(topology.join_devices(model)["devices"]))
        # The option: a Dante port that does not answer CCM, and the one station read.
        raw["comms"]["192.168.10.42"] = {"system": "ccm",
                                         "error": "liveStatus: Connection refused"}
        model = topology.build(raw)
        auto = topology.join_devices(model, auto=True)
        one = next(d for d in auto["devices"] if d.get("joined"))
        self.assertEqual(one["joined"]["name"], "ARCADIA")
        self.assertEqual(one["comms"]["label"], "ARCADIA")  # (the station's reading)
        self.assertEqual(len(topology.join_devices(model, auto=False)["devices"]),
                         len(model["devices"]))

    def test_login_order(self):
        """A station's logins: the standard logins (stations ticked), the factory login, then
        the user's; the next only when one is refused; the one accepted is remembered."""
        from unittest import mock
        from dante_mapper import logins
        logins._WORKED.clear()
        tried = []

        def read(ip, timeout=3.0, credentials=None):
            tried.append(credentials)
            if credentials != ("mine", "m"):
                raise ccm.CcmError("login refused: the station did not accept the login", 401)
            return {"system": "ccm"}
        with mock.patch.object(ccm, "read", read):
            out = comms.read_one("10.0.0.9", "ccm", {}, ccm_login=("mine", "m"),
                                 standard=[{"user": "std", "password": "s"}])
            self.assertEqual(out, {"system": "ccm"})
            self.assertEqual(tried, [("std", "s"), ("admin", "admin"), ("mine", "m")])
            tried.clear()
            comms.read_one("10.0.0.9", "ccm", {}, ccm_login=("mine", "m"))
            self.assertEqual(tried, [("mine", "m")])  # (the login accepted last, first)
        logins._WORKED.clear()

    def test_powersoft_login_order(self):
        from unittest import mock
        from dante_mapper import logins, unica
        logins._WORKED.clear()
        tried = []

        def read_standby(ip, user, password, timeout=3.0):
            tried.append((user, password))
            if user != "std":
                raise PermissionError("%s: login refused" % ip)
            return True
        with mock.patch.object(unica, "read_standby", read_standby):
            self.assertTrue(topology._read_standby("10.0.0.7", [], "powersoft", "powersoft",
                                                   [{"user": "std", "password": "s"}]))
            self.assertEqual(tried, [("std", "s")])
            tried.clear()
            with self.assertRaises(PermissionError):  # (no standard login: factory only)
                topology._read_standby("10.0.0.8", [], "powersoft", "powersoft")
            self.assertEqual(tried, [("powersoft", "powersoft")])
        logins._WORKED.clear()

    def test_web_page(self):
        """An Arcadia's web page opens where its login holds (its root page loops back to the
        login); other stations at their root; HTTPS when the station refused HTTP."""
        self.assertEqual(ccm.web_page("10.0.0.9", "Arcadia Central Station"),
                         "http://10.0.0.9/view/configure/channels")
        self.assertEqual(ccm.web_page("10.0.0.9", "CC-ARC-0000A1B2.local"),
                         "http://10.0.0.9/view/configure/channels")
        self.assertEqual(ccm.web_page("10.0.0.8", "FreeSpeak II Base Station"),
                         "http://10.0.0.8/")
        ccm._SCHEMES["10.0.0.7"] = "https"
        try:
            self.assertEqual(ccm.web_page("10.0.0.7", "FreeSpeak Edge Base"),
                             "https://10.0.0.7/view/configure/channels")
        finally:
            ccm._SCHEMES.pop("10.0.0.7")

    def test_nulling_text(self):
        """A 2-wire port's nulling, in the words shown in the Ports section."""
        for answer, text in (({"nulling": True}, "Nulled"), ({"nulling": False}, "Not nulled"),
                             ({"nulling": "in_progress"}, "Nulling"), ({}, ""),
                             ({"nulling": "failed"}, "Failed"), ({"nulling": "odd"}, "Odd")):
            self.assertEqual(ccm.nulling_text(answer), text)

    def test_join_more_ports(self):
        """Three ports of one unit (Same Device for several devices) shown as one device; and
        (the option) a Clear-Com device known only by a MAC next to the station's (an
        Arcadia's AES67 port) joined to it, but not one whose MAC is far off."""
        raw = demo.raw_for("comms")
        model = topology.build(raw)
        arcadia = next(d for d in model["devices"] if d["name"] == "ARCADIA")
        base = next(d for d in model["devices"] if d["name"] == "FS-II-BASE")
        mac = arcadia["macs"][0]
        port = {"id": "aes67", "name": "Clear-Com device", "kind": "other",
                "macs": ["00:0e:98:00:00:05"], "ips": [], "attachments": []}
        far = dict(port, id="far", macs=["00:0e:98:00:00:40"])
        model["devices"] += [port, far]
        arcadia["macs"] = ["00:0e:98:00:00:01"]
        arcadia["comms"] = {"system": "ccm", "label": "ARCADIA"}
        joined = topology.join_devices(model, auto=True)
        ids = [d["id"] for d in joined["devices"]]
        self.assertNotIn("aes67", ids)
        self.assertIn("far", ids)
        one = next(d for d in joined["devices"] if d["id"] == arcadia["id"])
        self.assertIn("00:0e:98:00:00:05", one["macs"])
        # Same Device for three devices: one device, its joined names listed.
        arcadia["macs"] = [mac]
        joined = topology.join_devices(model, [(mac, base["macs"][0]),
                                               (mac, "00:0e:98:00:00:40")])
        ids = [d["id"] for d in joined["devices"]]
        self.assertEqual(sum(i in ids for i in (arcadia["id"], base["id"], "far")), 1)
        kept = next(d for d in joined["devices"] if d["id"] in (arcadia["id"], base["id"]))
        self.assertEqual(len(kept["joined"]["name"].split(", ")), 2)
        self.assertEqual(len(kept["ports"]), 3)
        # On the map, its ports under it when opened.
        lay = layout.build(dict(joined, ports_open=[kept["id"]]))
        self.assertEqual(sum(1 for i in lay.rows if i.startswith(kept["id"] + "#port")), 3)
        lay = layout.build(joined)
        self.assertFalse(any("#port" in i for i in lay.rows))

    def test_joined_name(self):
        """A station joined with its Dante port: named as the station (its management
        address), the Dante name kept as its Original Name."""
        raw = demo.raw_for("comms")
        raw["comms"]["192.168.10.42"] = {"system": "ccm",
                                         "error": "liveStatus: Connection refused"}
        model = topology.build(raw)
        one = next(d for d in topology.join_devices(model, auto=True)["devices"]
                   if d.get("joined"))
        self.assertEqual(one["name"], "ARCADIA")
        self.assertEqual(one["original_name"], "FS-II-BASE")
        self.assertEqual(one["ports"][0]["what"], "Management")

    def test_station_type_and_model(self):
        """A Clear-Com station known only by its web page and host name (CC-ARC-…) is an
        Intercom device, an Arcadia; read, its model is what it reports."""
        raw = demo.raw_for("comms")
        host = "CC-ARC-0000A1B2.local"
        raw["arp"]["192.168.10.98"] = "00:0e:98:00:00:01"
        raw["mdns_hosts"][host] = {"host": host, "ips": ["192.168.10.98"],
                                   "services": ["_http", "_cc-hn-ivr"], "names": ["STATION-1"],
                                   "txt": {"manufacturer": "Clear-Com"}}
        raw["comms"]["192.168.10.98"] = {"system": "ccm", "error": "login refused"}
        station = next(d for d in topology.build(raw)["devices"] if d.get("host") == host)
        self.assertEqual((station["role"], station["model"]),
                         ("Intercom", "Arcadia Central Station"))
        arcadia = next(d for d in topology.build(raw)["devices"] if d["name"] == "ARCADIA")
        self.assertEqual(arcadia["role"], "Intercom")

    def test_dante_interface_refuses_ccm(self):
        """A Clear-Com Dante interface (an Arcadia's Dante port) refuses CCM: a note, not a
        problem."""
        raw = demo.raw_for("comms")
        raw["comms"]["192.168.10.42"] = {
            "system": "ccm", "error": "/api/1/devices/1/liveStatus: [Errno 61] Connection "
                                      "refused"}
        model = topology.build(raw)
        base = next(d for d in model["devices"] if d["name"] == "FS-II-BASE")
        self.assertEqual(base["comms"].get("note"), comms.DANTE_INTERFACE)
        self.assertNotIn("error", base["comms"])
        self.assertFalse([i for i in model["issues"] if "FS-II-BASE (Clear-Com" in i["text"]])

    def test_problems(self):
        self.assertEqual(comms.problems("GW", {"system": "rrcs", "connected": False}),
                         [("error", "GW: the RRCS gateway is not connected to Artist")])
        self.assertEqual(comms.problems("X", {"system": "greengo", "error": "no answer"}),
                         [("info", "X (Green-GO): not read: no answer")])
        # A timeout in plain words, without the request's path.
        self.assertEqual(comms.problems("ARC", {"system": "ccm", "error":
                                                "/api/1/devices/1/liveStatus: timed out"}),
                         [("info", "ARC (Clear-Com CCM): not read: no answer in time; it is "
                                   "read again on the next scan")])
        self.assertEqual(comms.error_text("/api/2/devices: [Errno 64] Host is down"),
                         "not reachable from this computer (no card on its network, or it "
                         "is off)")

    def test_changes(self):
        old = demo.freespeak_reading()
        new = demo.freespeak_reading()
        new["beltpacks"][0]["online"] = False
        new["beltpacks"][1]["battery"] = 10
        new["beltpacks"][5]["online"] = True
        new["transceivers"][1]["online"] = False
        self.assertEqual(comms.changes("BASE", old, new), [
            ("warning", "BASE: beltpack offline: BP-01 (Director)"),
            ("warning", "BASE: low battery: BP-02 (Producer) 10%"),
            ("info", "BASE: beltpack back online: BP-06 (Lighting)"),
            ("warning", "BASE: transceiver offline: TCVR-2")])
        self.assertEqual(comms.changes("BASE", old, old), [])


# --- reading after and between scans --------------------------------------------------------

def state_for(raw):
    args = argparse.Namespace(demo=False, load=None, no_comms=False, rrcs="10.0.0.5",
                              greengo_port=8000, interface=None)
    state = cli.State(args)
    state.say = lambda line: None
    state.raw = raw
    state.model = topology.build(raw)
    return state


class StateTest(unittest.TestCase):
    def test_read_after_scan(self):
        raw = demo.raw_for("comms")
        raw.pop("comms")
        raw.pop("sap")
        state = state_for(raw)
        asked = []

        def read(ip, system):
            asked.append((ip, system))
            return {"system": system, "error": "test"} if system != "ccm" else \
                demo.freespeak_reading()
        found = state.read_comms(read=read, sap=lambda: {})
        self.assertIn(("192.168.10.42", "ccm"), asked)
        self.assertIn(("10.0.0.5", "rrcs"), asked)  # the gateway in Settings
        # A Riedel device on the map is read over RRCS only when it is a gateway in Settings.
        self.assertNotIn(("192.168.10.93", "rrcs"), asked)
        self.assertEqual(found["192.168.10.42"]["label"], "FS-II-BASE")
        base = next(d for d in state.model["devices"] if d["name"] == "FS-II-BASE")
        self.assertEqual(len(base["comms"]["beltpacks"]), 7)

    def test_reread_logs_changes(self):
        raw = demo.raw_for("comms")
        state = state_for(raw)
        new = demo.freespeak_reading()
        new["beltpacks"][0]["online"] = False
        changed = state.reread_comms(read=lambda ip, system: new if ip == "192.168.10.42"
                                     else dict(raw["comms"][ip]))
        self.assertEqual(changed, ["FS-II-BASE"])
        texts = [e["text"] for e in state.monitor.tracker.events]
        self.assertIn("FS-II-BASE: beltpack offline: BP-01 (Director)", texts)
        base = next(d for d in state.model["devices"] if d["name"] == "FS-II-BASE")
        self.assertFalse(base["comms"]["beltpacks"][0]["online"])

    def test_scan_with_comms_off(self):
        """Intercom systems off (Settings → Beta): a scan shows none, even a demo's."""
        from dante_mapper import engine
        for on in (False, True):
            state = cli.State(engine.args_from({"demo": "comms", "comms": on}))
            state.say = lambda line: None
            state._watch = lambda: None
            state.scan()
            self.assertEqual(bool(state.model["comms"]), on)
            self.assertEqual(any("FS-II-BASE:" in i["text"] for i in state.model["issues"]), on)

    def test_rescan_keeps_comms_readings(self):
        """A rescan keeps the last intercom readings until they are read again: the station
        keeps the name read from it, not its Dante name, between scans."""
        from unittest import mock
        from dante_mapper import engine
        state = cli.State(engine.args_from({"comms": True}))
        state.say = lambda line: None
        state._watch = lambda: None
        state.raw = demo.raw_for("comms")  # (the last scan, read)
        fresh = demo.raw_for("comms")
        fresh.pop("comms")
        fresh.pop("sap")
        with mock.patch.object(topology, "scan", return_value=fresh), \
                mock.patch.object(cli.threading, "Thread"):
            state.scan()
        self.assertTrue(state.model["comms"])
        base = next(d for d in state.model["devices"] if d["name"] == "FS-II-BASE")
        self.assertEqual(len(base["comms"]["beltpacks"]), 7)

    def test_name_keeps_its_capitals(self):
        """A scan that hears a name only in lower case (from an mDNS cache) keeps the capitals
        the last map had; a different name is not touched."""
        previous = {"devices": [{"name": "Riedel-NSA-002A-14-4A-13"}, {"name": "AMP-1"}]}
        model = {"devices": [{"name": "riedel-nsa-002a-14-4a-13",
                              "host": "riedel-nsa-002a-14-4a-13.local"},
                             {"name": "amp-2"}]}
        cli.keep_name_case(model, previous)
        self.assertEqual([(d["name"], d.get("host")) for d in model["devices"]],
                         [("Riedel-NSA-002A-14-4A-13", "Riedel-NSA-002A-14-4A-13.local"),
                          ("amp-2", None)])

    def test_map_so_far(self):
        """While a scan runs, the map so far (the devices found, no switches yet) is shown,
        marked partial so that the Log does not compare it."""
        from dante_mapper import engine
        state = cli.State(engine.args_from({}))
        state.say = lambda line: None
        state._partial(dict(demo.raw(), switches=[]))
        self.assertTrue(state.model["partial"])
        self.assertEqual(state.model["switches"], [])
        self.assertTrue(state.model["devices"])

    def test_map_so_far_on_rescan(self):
        """On a rescan, the map so far is the last scan's with this scan's findings on top:
        nothing found yet does not empty the map, and what changed is shown at once."""
        from dante_mapper import engine
        state = cli.State(engine.args_from({}))
        state.say = lambda line: None
        last = demo.raw()
        state.raw = last
        names = {d["name"] for d in topology.build(copy.deepcopy(last))["devices"]}
        state._partial({"devices": {}, "switches": []})  # (nothing found yet)
        self.assertEqual({d["name"] for d in state.model["devices"]}, names)
        self.assertEqual(len(state.model["switches"]), len(last["switches"]))
        new = copy.deepcopy(last["devices"]["foh-console.local"])
        new.update(name="NEW-STAGEBOX", host="new-stagebox.local", ips=["192.168.1.250"])
        new["arc"].update(name="NEW-STAGEBOX", arc_name="NEW-STAGEBOX")
        new["services"]["cmc"]["txt"]["id"] = "001dc1fffe109999"  # (its own MAC)
        state._partial({"devices": {"new-stagebox.local": new}})  # (found by this scan)
        found = {d["name"] for d in state.model["devices"]}
        self.assertIn("NEW-STAGEBOX", found)
        self.assertTrue(names <= found)
        merged = cli.overlay({"switches": [{"ip": "a", "n": 1}, {"ip": "b"}], "arp": {"x": 1}},
                             {"switches": [{"ip": "a", "n": 2}], "arp": {"y": 2}})
        self.assertEqual(merged["switches"], [{"ip": "a", "n": 2}, {"ip": "b"}])
        self.assertEqual(merged["arp"], {"x": 1, "y": 2})

    def test_off(self):
        state = state_for(demo.raw_for("comms"))
        state.args.no_comms = True
        self.assertEqual(state.read_comms(read=lambda *a: self.fail("read")), {})
        self.assertEqual(state.reread_comms(read=lambda *a: self.fail("read")), [])


# --- the Config tab -------------------------------------------------------------------------

class ConfigSectionsTest(unittest.TestCase):
    def test_dante_tabs_before_snmp(self):
        """On a Dante device the Dante tabs take SNMP's place; SNMP goes last."""
        from dante_mapper.gui import switches
        other = [{"name": n, "tip": ""} for n in ("Controls", "SNMP", "Health")]
        pages = switches.dante_pages(["Controls", "SNMP", "Health"])
        order = switches.section_order(other, pages)
        self.assertEqual([e[2] for e in order], ["Controls", "Dante", "Dante Channels",
                                                 "Dante Network", "Health", "SNMP"])
        self.assertEqual(order[-1][:2], ("other", 1))  # (SNMP: still its own section)
        self.assertEqual([e[2] for e in switches.section_order(other, [])],
                         ["Controls", "SNMP", "Health"])

    def test_sections(self):
        from dante_mapper.gui import switches
        model = topology.build(demo.raw_for("comms"))
        sections = {d["name"]: switches.config_section_names(d, model)
                    for d, _ in switches.config_devices(model)}
        self.assertEqual(sections["FS-II-BASE"], ["Beltpacks", "Transceivers", "Channels",
                                                  "Roles", "Ports", "Dante",
                                                  "Dante Channels", "Dante Network"])
        self.assertEqual(sections["ARCADIA"], ["Beltpacks", "Stations", "Transceivers",
                                               "Channels", "Roles", "Ports"])
        self.assertEqual(sections["ARTIST-1024"], ["Gateway", "Ports", "Crosspoints",
                                                   "Conferences"])
        self.assertEqual(sections["BOLERO-ANT-1"], ["Antenna", "Streams"])
        self.assertEqual(sections["GGO-MCX-FOH"], ["Channels", "Levels"])
        self.assertEqual(sections["OMNEO-ODIN"], ["AES70", "Dante", "Dante Channels",
                                                  "Dante Network"])
        self.assertEqual(sections["CREWCOM-CU"], ["Device"])
        self.assertEqual(sections["AMP-FILL"], ["Device", "Channels", "Network"])
        for names in sections.values():
            self.assertEqual(len(names), len(set(names)))  # (no two buttons alike)
        groups = [g for _, g in switches.config_devices(model)]
        self.assertEqual(groups, sorted(groups, key=lambda g: g != "Intercom"))  # intercom first
        base = next(d for d in model["devices"] if d["name"] == "FS-II-BASE")
        packs = switches.device_sections(base, model)[0]["rows"]
        battery = {row[0][0]: row[4] for row in packs}
        self.assertEqual(battery["BP-03"], ("14%", "warn"))
        self.assertEqual(battery["BP-01"], ("86%", None))

    def test_smartpanel_sections(self):
        """A SmartPanel's sections: Panel, Network, Clock, Alarms."""
        from dante_mapper.gui import switches
        port, _ = panel_server()
        info = smartpanel.read("127.0.0.1", port, timeout=3)
        d = {"id": "p", "name": "PANEL-1", "kind": "other", "ips": ["10.0.0.9"],
             "comms": info}
        sections = switches.device_sections(d, {"devices": [d]})
        self.assertEqual([x["name"] for x in sections], ["Panel", "Network", "Clock", "Alarms"])
        panel = {r[0][0]: r[1][0] for r in sections[0]["rows"]}
        self.assertEqual((panel["Panel Type"], panel["Artist Connection"]),
                         ("RSP-2318", "Disconnected"))

    def test_roles(self):
        """Who has each role, each role's keys and settings, and each station's role."""
        from dante_mapper.gui import switches
        model = topology.build(demo.raw_for("comms"))

        def section(name, title):
            d = next(d for d in model["devices"] if d["name"] == name)
            return next(x for x in switches.device_sections(d, model) if x["name"] == title)

        def texts(sec):
            return [[text for text, _ in row] for row in sec["rows"]]

        roles = {r[0]: r for r in texts(section("FS-II-BASE", "Roles"))}
        self.assertEqual(roles["Director"][2], "BP-01")
        self.assertEqual(roles["Director"][3], "Key 1: Production; Key 2: Camera; Key 3: Audio, "
                         "Lighting; Key 5: No channel (reply key)")
        self.assertTrue(section("FS-II-BASE", "Roles")["view"])  # (drawn as ccmview's)
        stations = {r[0]: r for r in texts(section("ARCADIA", "Stations"))}
        self.assertEqual(stations["HRM-FOH"][1:3], ["FOH Engineer", "Online"])
        arcadia = {r[0]: r for r in texts(section("ARCADIA", "Roles"))}
        self.assertEqual(arcadia["Stage Left"][2], "HBP-01")
        self.assertEqual(arcadia["Spare"][2], "")

    def test_role_view(self):
        """A beltpack role's keys are A to D and Reply, unassigned ones included; an LQ
        client's keys, numbered from 0 by the station, are numbered from 1; options in
        words."""
        from dante_mapper.gui import ccmview
        info = demo.freespeak_reading()
        director = next(r for r in info["roles"] if r["label"] == "Director")
        view = ccmview.role_view(director, info)
        self.assertEqual([(k["label"], k["name"]) for k in view["keys"]],
                         [("A", "Production"), ("B", "Camera"), ("C", "Audio, Lighting"),
                          ("D", "Unassigned"), ("Reply", "Reply")])
        self.assertEqual(view["keys"][0]["options"], [("Activation", "Talk and Listen"),
                                                      ("Latching", "On")])
        self.assertTrue(view["in_use"])
        self.assertIn(("Headset Type", "Dual Ear"), view["settings"])
        lq_role = {"label": "VC Default", "type": "LQ-AIC", "settings": [], "keys": [
            {"key": i, "channels": [i + 1], "channel_names": ["Ch %d" % (i + 1)],
             "reply": False, "options": [["Is Auto Listen", "On"], ["Min Volume", "100"],
                                         ["Max Volume", "15000"], ["Priority", "-1"]]}
            for i in range(8)]}
        view = ccmview.role_view(lq_role, {"roles": [lq_role]})
        self.assertEqual([k["label"] for k in view["keys"]],
                         ["1", "2", "3", "4", "5", "6", "7", "8"])
        self.assertEqual(view["keys"][0]["options"], [("Auto Listen", "On"),
                                                      ("Priority", "Not set"),
                                                      ("Listen Level", "1% to 100%")])
        self.assertFalse(view["in_use"])
        self.assertIn("not in use", view["subtitle"])

    def test_channel_and_port_views(self):
        """Each channel with the roles that have a key on it and the ports on it; ports by
        type, an offline one marked."""
        from dante_mapper.gui import ccmview
        info = demo.freespeak_reading()
        channels = {c["title"]: c for c in ccmview.channel_views(info)}
        production = channels["Production"]
        self.assertIn("Director", [r for r, _ in production["roles"]])
        self.assertIn("Key A", dict(production["roles"])["Director"])
        self.assertEqual(production["ports"], ["2W A"])
        info["ports"][1]["online"] = False
        groups = dict(ccmview.port_views(info))
        port = next(p for p in groups["2W"] if p["title"] == info["ports"][1]["label"])
        self.assertEqual((port["note"], port["mark"]), ("Offline", "bad"))

    def test_headset_keys_and_port_settings(self):
        """An LQ client role's headset keys as its Roles page names them; a port's settings in
        words; Arcadia key options in words."""
        role = ccm.parse_role({"id": 1, "label": "Client", "type": "LQ-AIC", "settings": {
            "keysets": [{"keysetIndex": 0, "connections": [{"res": "/api/1/connections/1"}],
                         "isAutoListen": True, "priority": -1, "keys": [
                             {"keyIndex": 0, "type": "Talk", "isLatchable": True},
                             {"keyIndex": 1, "type": "Call", "isLatchable": False},
                             {"keyIndex": 2, "type": "None", "isLatchable": False},
                             {"keyIndex": 3, "type": "Listen", "isLatchable": True}]}]}})
        options = role["keys"][0]["options"]
        self.assertEqual(options[-4:], [["Primary Left Key", "Call"],
                                        ["Primary Right Key", "Talk (latching)"],
                                        ["Secondary Left Key", "Listen (latching)"],
                                        ["Secondary Right Key", "Not set"]])
        two_wire = ccm.parse_port({"label": "2W Port A", "port_desc": "A", "port_settings": {
            "termination": False, "inputGain": 0, "outputGain": -3, "silenceSupp": False,
            "vox": {"state": "fixed", "threshold": -40, "delay": 500},
            "networkQuality": {"bitrate": 64, "packetSize": 10}},
            "audioInterfaceType_shortName": "2W", "liveStatus": {"online": True}})
        self.assertEqual((two_wire["label"], two_wire["desc"]), ("2W Port A", "A"))
        self.assertEqual(dict(two_wire["settings"]), {
            "Input Gain": "0 dB", "Output Gain": "-3 dB", "Termination": "Off",
            "VOX": "Fixed, -40 dB, 500 ms", "Silence Suppression": "Off",
            "Network Quality": "64 kb/s, 10 ms packets"})
        four = ccm.parse_port({"label": "4W Port E", "port_settings": {
            "pinout": "matrix", "vox": {"state": "disabled"}}, "port_config_type": "4W"})
        self.assertEqual(dict(four["settings"]), {"VOX": "Off", "Pinout": "Matrix"})
        from dante_mapper.gui import ccmview
        words = ccmview.key_options({"options": [
            ["Activation State", "talkforcelisten"], ["Talk Btn Mode", "latching"],
            ["Interlock Group", "0"], ["Minimum Volume", "0"], ["Maximum Volume", "29"]]})
        self.assertEqual(words, [("Activation", "Talk, force listen"),
                                 ("Talk Button", "Latching"), ("Interlock Group", "None"),
                                 ("Volume Range", "0 to 29")])

    def test_health(self):
        """A station's temperatures and fans: in Config's Health, and a warning near the
        limit, an error over it or for a failed fan."""
        live = {"temperatureSensors": [
            {"sensorName": "CPU", "temperatureCentigrade": 86, "overTempThreshold": 90,
             "overTempDetected": False},
            {"sensorName": "Board", "temperatureCentigrade": 40, "overTempThreshold": 90}],
            "fanStatus": [{"Name": "1", "RPM": 3000, "SpeedPercentageOfMax": 45,
                           "FaultDetected": False},
                          {"Name": "2", "RPM": 0, "FaultDetected": True}]}
        health = ccm.device_health(live)
        self.assertEqual([h["sensor"] for h in health], ["CPU", "Board", "Fan 1", "Fan 2"])
        problems = comms.problems("ST", {"system": "ccm", "health": health})
        self.assertEqual(problems, [
            ("warning", "ST: CPU at 86 °C, near its limit (90 °C)"),
            ("error", "ST: Fan 2 failed")])
        from dante_mapper.gui import switches
        d = {"id": "s", "name": "ST", "kind": "intercom", "ips": ["10.0.0.9"],
             "comms": {"system": "ccm", "model": "Arcadia Central Station",
                       "health": health}}
        section = next(x for x in switches.device_sections(d, {"devices": [d]})
                       if x["name"] == "Health")
        rows = {r[0][0]: r for r in section["rows"]}
        self.assertEqual(rows["CPU"][3], ("Near limit", "warn"))
        self.assertEqual(rows["Fan 1"][1][0], "3000 RPM (45%)")
        self.assertEqual(rows["Fan 2"][3], ("Fault", "bad"))

    def test_station_changes(self):
        old = demo.arcadia_reading()
        new = demo.arcadia_reading()
        new["stations"][0]["online"] = False
        new["stations"][1]["role"] = "FOH Engineer"
        self.assertEqual(comms.changes("ARCADIA", old, new), [
            ("warning", "ARCADIA: station offline: HRM-FOH"),
            ("info", "ARCADIA: HRM-VIDEO now has role FOH Engineer")])


if __name__ == "__main__":
    unittest.main()


class ModelIdTest(unittest.TestCase):
    """#90: an internal model ID is not shown as the model; an AES70 reading gives it. #57: an
    AES70 device with no announced port is tried on the usual one."""

    def test_model_id(self):
        raw = demo.raw_for("comms")
        name, d = next((n, d) for n, d in raw["devices"].items() if d.get("services"))
        service = next(iter(d["services"]))
        d["services"][service].setdefault("txt", {})["model"] = "_00aa00bb11"
        found = [x for x in topology.build(raw)["devices"] if x.get("model_id") == "_00aa00bb11"]
        self.assertEqual(len(found), 1)
        self.assertIsNone(found[0]["model"])

    def test_aes70_model_and_port(self):
        from unittest import mock
        reading = {"system": "aes70", "model": "V-ODIN", "manufacturer": "RTS"}
        comms._OCA_PORTS.clear()
        with mock.patch.object(aes70, "read", return_value=reading) as read:
            out = comms.read_one("192.0.2.70", "aes70", {"mdns_hosts": {}})
        self.assertEqual(out["model"], "V-ODIN")
        self.assertEqual(read.call_args[0][1], comms.OCA_DEFAULT_PORT)
        self.assertEqual(comms._OCA_PORTS["192.0.2.70"], comms.OCA_DEFAULT_PORT)
        with mock.patch.object(aes70, "read", side_effect=aes70.Aes70Error("no answer")):
            comms._OCA_PORTS.clear()
            out = comms.read_one("192.0.2.71", "aes70", {"mdns_hosts": {}})
        self.assertIn("port 65000", out["error"])
        d = {"id": "d", "name": "V-ODIN-1", "kind": "intercom", "ips": ["192.0.2.70"],
             "manufacturer": "Bosch", "model": None}
        model = {"devices": [d]}
        comms.attach(model, {"comms": {"192.0.2.70": reading}}, lambda *a, **k: None)
        self.assertEqual(d["model"], "V-ODIN")


class Aes70ProblemsTest(unittest.TestCase):
    def test_problems(self):
        out = comms.problems("V-ODIN-1", {"system": "aes70", "state": "Error",
                                          "reset_cause": "Internal error", "power": "Standby"})
        self.assertEqual(out, [("warning", "V-ODIN-1: state Error"),
                               ("warning", "V-ODIN-1: restarted after an internal error"),
                               ("info", "V-ODIN-1: power standby")])
        self.assertEqual(comms.problems("ODIN", {"system": "aes70", "state": "Operational",
                                                 "reset_cause": "Power on"}), [])


class Aes70TreeTest(unittest.TestCase):
    def test_members(self):
        """GetMembersRecursive's answer: object, class ID (and version), container."""
        def member(number, class_id, container):
            parts = [int(x) for x in class_id.split(".")]
            return struct.pack(">IH", number, len(parts)) + struct.pack(
                ">%dH" % len(parts), *parts) + struct.pack(">HI", 2, container)
        data = struct.pack(">H", 2) + member(4096, "1.1.2.6", 100) + member(4097, "1.1.3", 100)
        self.assertEqual(aes70.parse_members(data),
                         [(4096, "1.1.2.6", 100), (4097, "1.1.3", 100)])
        self.assertEqual(aes70.CLASSES["1.1.2.6"], "Temperature Sensor")

    def test_tree(self):
        """The root block's members, then each one's role, from a stand-in device."""
        member = struct.pack(">IH4HHI", 4096, 4, 1, 1, 2, 6, 2, 100)

        class Device:
            def __init__(self):
                self.out = b""

            def sendall(self, data):
                pos = 0
                while pos < len(data):
                    size = struct.unpack_from(">I", data, pos + 3)[0]
                    handle, target, level, index = struct.unpack_from(">IIHH", data, pos + 14)
                    body = struct.pack(">H", 1) + member if (target, index) == (100, 6) \
                        else ocp_string("PSU Temperature")
                    self.out += ocp_response(handle, 0, body)
                    pos += 1 + size

            def recv(self, n):
                data, self.out = self.out, b""
                return data

            def settimeout(self, seconds):
                pass

            def close(self):
                pass
        objects = aes70.tree("192.0.2.70", 65000, connect=lambda *a: Device())
        self.assertEqual(objects, [(4096, "1.1.2.6", "Temperature Sensor", 100,
                                    "PSU Temperature")])


class ControlPortTest(unittest.TestCase):
    """An RTS unit's control port, known only by its address: named over LLDP, and joined to
    the Dante device of that name (its other port)."""

    def test_named_and_joined(self):
        raw = demo.raw_for("comms")
        sw = next(s for s in raw["switches"] if s["fdb"].get("00:0c:29:00:00:03"))
        sw["lldp"].append({"chassis": "00:0c:29:00:00:03", "sys_name": "FOH-CONSOLE",
                           "local_if": sw["fdb"]["00:0c:29:00:00:03"], "addresses": []})
        model = topology.build(raw)
        port = next(d for d in model["devices"] if "00:0c:29:00:00:03" in d["macs"])
        self.assertEqual((port["name"], port["lldp_name"]), ("FOH-CONSOLE", "FOH-CONSOLE"))
        joined = topology.join_devices(model, auto=True)
        unit = next(d for d in joined["devices"] if "00:0c:29:00:00:03" in d["macs"])
        self.assertTrue(unit.get("dante"))
        self.assertIn("Control", [p["what"] for p in unit.get("ports") or []])
