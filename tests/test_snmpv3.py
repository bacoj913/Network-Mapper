"""SNMPv3 (usm.py): the RFC 3414 key vectors, and reads from a fake SNMPv3 agent at each security
level, with wrong passwords, unknown users and a restarted engine."""

import hashlib
import hmac
import os
import socket
import struct
import sys
import threading
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from dante_mapper import logins, snmp, usm  # noqa: E402

ENGINE_ID = bytes.fromhex("80001f8880e9bd0c1d12667a5100")
HASH = {"MD5": ("md5", 12), "SHA": ("sha1", 12), "SHA-256": ("sha256", 24)}


def key_for(password, auth):
    """The localized key, computed here from the RFC's own definition."""
    return usm.localize(usm.password_to_key(password, auth), ENGINE_ID, auth)


class FakeV3Agent:
    """An SNMPv3-only agent on localhost: one user, a table of OIDs, its own engine."""

    def __init__(self, table, user="nm", auth="SHA", auth_password="authpass123",
                 priv="AES-128", priv_password="privpass123"):
        self.table = sorted(table.items(), key=lambda kv: [int(p) for p in kv[0].split(".")])
        self.user, self.auth, self.priv = user, auth, priv
        self.auth_key = key_for(auth_password, auth) if auth else None
        self.priv_key = key_for(priv_password, auth) if priv else None
        self.boots, self.time = 3, 5000
        self.reports = []
        self.sets = []
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._run, daemon=True).start()

    def close(self):
        self.sock.close()

    # --- encoding --------------------------------------------------------------------

    def _varbind(self, oid, value):
        if value is None:
            v = snmp.tlv(snmp.END_OF_MIB_VIEW, b"")
        elif isinstance(value, bytes):
            v = snmp.tlv(snmp.OCTET_STRING, value)
        else:
            v = snmp.encode_int(value)
        return snmp.tlv(snmp.SEQUENCE, snmp.encode_oid(oid) + v)

    def _reply(self, addr, msg_id, request_id, pdu_type, varbinds, secure):
        """Send a response or report, authenticated and encrypted when `secure`."""
        t = snmp.tlv
        pdu = t(pdu_type, snmp.encode_int(request_id) + snmp.encode_int(0) + snmp.encode_int(0)
                + t(snmp.SEQUENCE, b"".join(varbinds)))
        scoped = t(snmp.SEQUENCE, t(snmp.OCTET_STRING, ENGINE_ID) + t(snmp.OCTET_STRING, b"")
                   + pdu)
        flags = 0
        salt = b""
        if secure and self.priv:
            flags |= 2
            if self.priv == "AES-128":
                from cryptography.hazmat.primitives.ciphers import Cipher, algorithms
                salt = os.urandom(8)
                iv = struct.pack(">II", self.boots, self.time) + salt
                enc = Cipher(algorithms.AES(self.priv_key[:16]), usm.cfb(iv)).encryptor()
                scoped = t(snmp.OCTET_STRING, enc.update(scoped) + enc.finalize())
            else:
                salt = struct.pack(">II", self.boots, 77)
                iv = bytes(a ^ b for a, b in zip(self.priv_key[8:16], salt))
                scoped = t(snmp.OCTET_STRING, usm._des(self.priv_key[:8], iv,
                                                       scoped + b"\0" * (-len(scoped) % 8), True))
        auth_len = HASH[self.auth][1] if secure and self.auth else 0
        if auth_len:
            flags |= 1
        placeholder = b"\0" * auth_len
        params = t(snmp.SEQUENCE, t(snmp.OCTET_STRING, ENGINE_ID) + snmp.encode_int(self.boots)
                   + snmp.encode_int(self.time) + t(snmp.OCTET_STRING,
                                                    self.user.encode() if secure else b"")
                   + t(snmp.OCTET_STRING, placeholder) + t(snmp.OCTET_STRING, salt))
        header = t(snmp.SEQUENCE, snmp.encode_int(msg_id) + snmp.encode_int(65507) +
                   t(snmp.OCTET_STRING, bytes([flags])) + snmp.encode_int(3))
        message = t(snmp.SEQUENCE, snmp.encode_int(3) + header +
                    t(snmp.OCTET_STRING, params) + scoped)
        if auth_len:
            at = message.find(t(snmp.OCTET_STRING, placeholder)) + 2
            mac = hmac.new(self.auth_key, message, HASH[self.auth][0]).digest()[:auth_len]
            message = message[:at] + mac + message[at + auth_len:]
        self.sock.sendto(message, addr)

    def _report(self, addr, msg_id, request_id, counter, secure=False):
        self.reports.append(counter)
        self._reply(addr, msg_id, request_id, usm.REPORT,
                    [self._varbind("1.3.6.1.6.3.15.1.1.%d.0" % counter, 1)], secure)

    # --- the agent -------------------------------------------------------------------

    def _run(self):
        while True:
            try:
                data, addr = self.sock.recvfrom(65535)
            except OSError:
                return
            try:
                self._answer(data, addr)
            except Exception:  # a broken request is ignored, like a real agent
                pass

    def _answer(self, data, addr):
        d = snmp.decode_tlv
        _, message, _ = d(data)
        _, version, o = d(message, 0)
        if version != b"\x03":
            return  # SNMPv3 only
        _, header, o = d(message, o)
        _, msg_id, h = d(header, 0)
        _, _, h = d(header, h)
        _, flags, _ = d(header, h)
        msg_id, flags = int.from_bytes(msg_id, "big"), flags[0]
        _, security, o = d(message, o)
        _, params, _ = d(security, 0)
        _, engine_id, p = d(params, 0)
        _, boots, p = d(params, p)
        _, engine_time, p = d(params, p)
        _, user, p = d(params, p)
        _, auth, p = d(params, p)
        _, salt, p = d(params, p)
        data_tag, scoped, _ = d(message, o)
        if not engine_id or not user:  # discovery
            _, pdu, _ = self._pdu(scoped)
            self._report(addr, msg_id, self._request_id(pdu), 4)
            return
        if user.decode() != self.user:
            self._report(addr, msg_id, 0, 3)
            return
        if bool(flags & 1) != bool(self.auth) or bool(flags & 2) != bool(self.priv):
            self._report(addr, msg_id, 0, 1)
            return
        if self.auth:
            at = data.find(auth)
            blank = data[:at] + b"\0" * len(auth) + data[at + len(auth):]
            if hmac.new(self.auth_key, blank, HASH[self.auth][0]).digest()[:len(auth)] != auth:
                self._report(addr, msg_id, 0, 5)
                return
            if (int.from_bytes(boots, "big") != self.boots or
                    abs(int.from_bytes(engine_time, "big") - self.time) > 150):
                self._report(addr, msg_id, 0, 2, secure=True)
                return
        if self.priv:
            if self.priv == "AES-128":
                from cryptography.hazmat.primitives.ciphers import Cipher, algorithms
                iv = struct.pack(">II", int.from_bytes(boots, "big"),
                                 int.from_bytes(engine_time, "big")) + salt
                dec = Cipher(algorithms.AES(self.priv_key[:16]), usm.cfb(iv)).decryptor()
                scoped = dec.update(scoped) + dec.finalize()
            else:
                iv = bytes(a ^ b for a, b in zip(self.priv_key[8:16], salt))
                scoped = usm._des(self.priv_key[:8], iv, scoped, False)
            _, scoped, _ = d(scoped)
        pdu_type, pdu, _ = self._pdu(scoped)
        request_id = self._request_id(pdu)
        _, _, q = d(pdu, 0)
        _, _, q = d(pdu, q)
        _, reps, q = d(pdu, q)
        _, vbs, _ = d(pdu, q)
        oids = []
        q = 0
        while q < len(vbs):
            _, vb, q = d(vbs, q)
            _, oid_raw, vo = d(vb, 0)
            oids.append((snmp.decode_oid(oid_raw), vb, vo))
        out = []
        if pdu_type == snmp.SET:
            for oid, vb, vo in oids:
                tag, raw, _ = d(vb, vo)
                self.sets.append((oid, snmp.decode_value(tag, raw)))
                out.append(snmp.tlv(snmp.SEQUENCE, snmp.encode_oid(oid) + vb[vo:]))
        elif pdu_type == snmp.GET:
            table = dict(self.table)
            for oid, _, _ in oids:
                out.append(self._varbind(oid, table[oid]) if oid in table else snmp.tlv(
                    snmp.SEQUENCE, snmp.encode_oid(oid) + snmp.tlv(snmp.NO_SUCH_OBJECT, b"")))
        else:
            oid = oids[0][0]
            key = [int(x) for x in oid.split(".")]
            after = [kv for kv in self.table if [int(x) for x in kv[0].split(".")] > key]
            count = int.from_bytes(reps, "big")
            out = [self._varbind(k, v) for k, v in after[:count]]
            if len(after) < count:
                out.append(self._varbind(oid, None))
        self._reply(addr, msg_id, request_id, snmp.RESPONSE, out, True)

    def _pdu(self, scoped):
        _, _, s = snmp.decode_tlv(scoped, 0)
        _, _, s = snmp.decode_tlv(scoped, s)
        return snmp.decode_tlv(scoped, s)

    def _request_id(self, pdu):
        _, rid, _ = snmp.decode_tlv(pdu, 0)
        return int.from_bytes(rid, "big")


TABLE = {snmp.SYS_NAME: b"SW-FOH-PRI", snmp.SYS_DESCR: b"M4250-26G4F-PoE+",
         snmp.BRIDGE_NUM_PORTS: 26,
         snmp.IF_NAME + ".1": b"0/1", snmp.IF_NAME + ".2": b"0/2", snmp.IF_NAME + ".3": b"0/3"}


class KeyTest(unittest.TestCase):
    """RFC 3414 A.3: "maplesyrup" localized to engine ID 00...02."""

    def test_vectors(self):
        engine = bytes.fromhex("000000000000000000000002")
        self.assertEqual(usm.password_to_key("maplesyrup", "MD5").hex(),
                         "9faf3283884e92834ebc9847d8edd963")
        self.assertEqual(usm.localize(usm.password_to_key("maplesyrup", "MD5"), engine,
                                      "MD5").hex(), "526f5eed9fcce26f8964c2930787d82b")
        self.assertEqual(usm.password_to_key("maplesyrup", "SHA").hex(),
                         "9fb5cc0381497b3793528939ff788d5d79145211")
        self.assertEqual(usm.localize(usm.password_to_key("maplesyrup", "SHA"), engine,
                                      "SHA").hex(), "6695febc9288e36282235fc7151f128497b38f3f")

    def test_user_hides_passwords(self):
        user = usm.User("nm", "SHA", "secret-auth", "AES-128", "secret-priv")
        for text in (str(user), repr(user), "%s" % [user]):
            self.assertNotIn("secret", text)
        self.assertEqual(user.level, "authPriv")
        self.assertEqual(usm.User("nm", None, "", "AES-128").level, "noAuthNoPriv")
        self.assertIsNone(usm.User.from_dict({"user": "  "}))


class ReadTest(unittest.TestCase):
    """Reads from the fake agent at each security level."""

    def read(self, agent_kw, user):
        agent = FakeV3Agent(TABLE, **agent_kw)
        self.addCleanup(agent.close)
        client = snmp.SnmpClient("127.0.0.1", user, port=agent.port, timeout=1.0)
        return agent, client

    def test_levels(self):
        for auth, priv in (("SHA", "AES-128"), ("MD5", "DES"), ("SHA-256", "AES-128"),
                           ("SHA", None), (None, None)):
            with self.subTest(auth=auth, priv=priv):
                agent, client = self.read(
                    {"auth": auth, "priv": priv},
                    usm.User("nm", auth, "authpass123", priv, "privpass123"))
                self.assertEqual(client.get(snmp.SYS_NAME), b"SW-FOH-PRI")
                self.assertEqual(client.walk(snmp.IF_NAME), {"1": b"0/1", "2": b"0/2",
                                                             "3": b"0/3"})
                self.assertEqual(agent.reports, [4])  # one engine discovery

    def test_wrong_password(self):
        _, client = self.read({}, usm.User("nm", "SHA", "wrong-pass", "AES-128", "privpass123"))
        with self.assertRaises(snmp.SnmpError) as caught:
            client.get(snmp.SYS_NAME)
        self.assertIn("wrong authentication password", str(caught.exception))
        self.assertNotIn("wrong-pass", str(caught.exception))

    def test_unknown_user(self):
        _, client = self.read({}, usm.User("other", "SHA", "authpass123", "AES-128"))
        with self.assertRaises(snmp.SnmpError) as caught:
            client.get(snmp.SYS_NAME)
        self.assertIn("unknown user", str(caught.exception))

    def test_engine_restarted(self):
        """The switch's time moves on (or it restarts): the request is sent again with it."""
        agent, client = self.read({}, usm.User("nm", "SHA", "authpass123", "AES-128",
                                               "privpass123"))
        self.assertEqual(client.get(snmp.SYS_NAME), b"SW-FOH-PRI")
        agent.boots, agent.time = 4, 20
        self.assertEqual(client.get(snmp.SYS_NAME), b"SW-FOH-PRI")
        self.assertEqual(agent.reports, [4, 2])

    def test_set_for_cable_test(self):
        """An SNMPv3 SET (as a cable test sends) goes out with the same user."""
        agent, client = self.read({}, usm.User("nm", "SHA", "authpass123", "AES-128",
                                               "privpass123"))
        client.set("1.3.6.1.4.1.4526.10.1.1.1.0", 1)
        self.assertEqual(agent.sets, [("1.3.6.1.4.1.4526.10.1.1.1.0", 1)])

    def test_probe(self):
        """Probing tries a community first; the SNMPv3 user is what answers."""
        agent = FakeV3Agent(TABLE)
        self.addCleanup(agent.close)
        user = usm.User("nm", "SHA", "authpass123", "AES-128", "privpass123")
        answer = snmp.probe("127.0.0.1", ["public", user], timeout=0.3, port=agent.port)
        self.assertEqual(answer, (user, "SW-FOH-PRI", 26))

    def test_v3_flag(self):
        """A client with an SNMPv3 user is a v3 client (a cable test then writes with it)."""
        self.assertTrue(snmp.SnmpClient("127.0.0.1", usm.User("nm")).v3)
        self.assertFalse(snmp.SnmpClient("127.0.0.1", "public").v3)


class NoCryptographyTest(unittest.TestCase):

    def test_missing_package_is_an_snmp_error(self):
        """Without the cryptography package, SNMPv3 privacy fails as an SNMP error (a scan
        reports it and goes on), not an ImportError that stops the scan."""
        from unittest import mock
        import builtins
        real = builtins.__import__

        def no_crypto(name, *args, **kw):
            if name.startswith("cryptography"):
                raise ImportError(name)
            return real(name, *args, **kw)
        with mock.patch.object(builtins, "__import__", no_crypto):
            with self.assertRaises(snmp.SnmpError) as caught:
                usm._aes(bytes(16), bytes(16), b"x", True)
        self.assertIn("pip install -r requirements.txt", str(caught.exception))


class LoginsTest(unittest.TestCase):
    """Which credentials are tried, and what a map keeps of them."""

    DEFAULT = {"user": "nm", "auth": "SHA", "auth_password": "a1", "priv": "AES-128",
               "priv_password": "p1"}

    def test_candidates(self):
        device_logins = [
            {"kind": "snmpv3", "ip": "10.0.0.2", "user": "rack", "password": "a2",
             "priv_password": "p2"},
            {"kind": "snmp", "ip": "10.0.0.3", "user": "foh-ro"}]
        two = logins.snmp_candidates(device_logins, "10.0.0.2", "show", self.DEFAULT)
        self.assertEqual([str(c) for c in two],
                         ["SNMPv3 user rack", "SNMPv3 user nm", "show", "public", "foh-ro"])
        self.assertEqual(two[0].auth_password, "a2")
        three = logins.snmp_candidates(device_logins, "10.0.0.3", "public", {})
        self.assertEqual(three, ["foh-ro", "public"])

    def test_stored(self):
        user = logins.v3_user([], "10.0.0.9", self.DEFAULT)
        self.assertEqual(logins.stored(user), {"snmp_user": "nm"})
        self.assertEqual(logins.stored("public"), {"community": "public"})
        switch = {"ip": "10.0.0.9", "snmp_user": "nm"}
        self.assertEqual(logins.switch_credential(switch, [], "public", self.DEFAULT), user)
        self.assertEqual(logins.switch_credential({"community": "x"}, [], "public", {}), "x")

    def test_hash_names(self):
        self.assertTrue(set(HASH) <= set(usm.AUTH))
        self.assertEqual(len(hashlib.new(usm.AUTH["SHA-512"][0]).digest()), 64)


if __name__ == "__main__":
    unittest.main()
