"""SNMPv3 with the User-based Security Model (RFC 3414): the messages, keys, authentication and
privacy that SnmpClient uses when a switch is read with an SNMPv3 user instead of a community.

    Authentication  MD5, SHA (HMAC-96, RFC 3414), SHA-224, SHA-256, SHA-384, SHA-512 (RFC 7860)
    Privacy         DES (CBC, RFC 3414), AES-128 (CFB, RFC 3826)

Passwords are turned into keys localized to each switch's engine ID; neither the passwords nor
the keys are written to maps, exports or the log (a User shows only its name).
"""

import hashlib
import hmac
import os
import struct
import time

from . import snmp

# Authentication: (hash, length of the truncated HMAC sent in the message).
AUTH = {
    "MD5": ("md5", 12), "SHA": ("sha1", 12), "SHA-224": ("sha224", 16),
    "SHA-256": ("sha256", 24), "SHA-384": ("sha384", 32), "SHA-512": ("sha512", 48)}
PRIV = ("DES", "AES-128")

# msgFlags.
FLAG_AUTH, FLAG_PRIV, FLAG_REPORTABLE = 1, 2, 4
SECURITY_MODEL_USM = 3
REPORT = 0xA8

# The usmStats counters a switch sends back in a Report PDU.
USM_STATS = "1.3.6.1.6.3.15.1.1."
REPORT_TEXT = {
    "1.0": "unsupported security level", "2.0": "not in time window",
    "3.0": "unknown user", "4.0": "unknown engine ID", "5.0": "wrong authentication password",
    "6.0": "decryption error (wrong privacy password?)"}


class User:
    """An SNMPv3 user: name, authentication protocol and password, privacy protocol and
    password. Protocol None means none (noAuthNoPriv, authNoPriv)."""

    def __init__(self, name, auth=None, auth_password="", priv=None, priv_password=""):
        self.name = name
        self.auth = auth if auth in AUTH else None
        self.auth_password = auth_password or ""
        self.priv = priv if priv in PRIV and self.auth else None
        self.priv_password = priv_password or self.auth_password

    @classmethod
    def from_dict(cls, d):
        """A User from settings ({"user", "auth", "auth_password", "priv", "priv_password"}),
        or None when no user is set."""
        if not d or not (d.get("user") or "").strip():
            return None
        return cls(d["user"].strip(), d.get("auth"), d.get("auth_password"), d.get("priv"),
                   d.get("priv_password"))

    @property
    def level(self):
        """noAuthNoPriv, authNoPriv or authPriv."""
        return "authPriv" if self.priv else "authNoPriv" if self.auth else "noAuthNoPriv"

    def __repr__(self):
        return "SNMPv3 user %s" % self.name

    __str__ = __repr__

    def __eq__(self, other):
        return isinstance(other, User) and vars(self) == vars(other)

    def __hash__(self):
        return hash(self.name)


def password_to_key(password, auth):
    """Ku: the password repeated to 1 MB and hashed (RFC 3414 A.2)."""
    if not password:
        raise snmp.SnmpError("SNMPv3: no password")
    digest = hashlib.new(AUTH[auth][0])
    data = password.encode()
    block = (data * (64 // len(data) + 2))
    offset = 0
    for _ in range(1048576 // 64):
        digest.update(block[offset:offset + 64])
        offset = (offset + 64) % len(data)
    return digest.digest()


def localize(key, engine_id, auth):
    """Kul: the key localized to one engine ID."""
    return hashlib.new(AUTH[auth][0], key + engine_id + key).digest()


def _des(key, iv, data, encrypt):
    """DES-CBC (the 3DES cipher with three equal keys)."""
    Cipher, modes = _ciphers()[0], _ciphers()[2]
    try:
        from cryptography.hazmat.decrepit.ciphers.algorithms import TripleDES
    except ImportError:  # cryptography before 43
        from cryptography.hazmat.primitives.ciphers.algorithms import TripleDES
    cipher = Cipher(TripleDES(key * 3), modes.CBC(iv))
    op = cipher.encryptor() if encrypt else cipher.decryptor()
    return op.update(data) + op.finalize()


def _ciphers():
    """cryptography's Cipher, algorithms and modes. Raises SnmpError (not ImportError) when the
    package is missing, so a scan reports it instead of stopping."""
    try:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    except ImportError:
        raise snmp.SnmpError("SNMPv3 privacy needs the cryptography package: "
                             "pip install -r requirements.txt") from None
    return Cipher, algorithms, modes


def cfb(iv):
    """The CFB mode (moved to cryptography's "decrepit" module in version 47)."""
    try:
        from cryptography.hazmat.decrepit.ciphers.modes import CFB
    except ImportError:
        from cryptography.hazmat.primitives.ciphers.modes import CFB
    return CFB(iv)


def _aes(key, iv, data, encrypt):
    """AES-128-CFB."""
    Cipher, algorithms = _ciphers()[:2]
    cipher = Cipher(algorithms.AES(key), cfb(iv))
    op = cipher.encryptor() if encrypt else cipher.decryptor()
    return op.update(data) + op.finalize()


class Engine:
    """What one switch's SNMP engine told us (its ID, boots and time) and the keys localized to
    it, for one user."""

    def __init__(self, user):
        self.user = user
        self.engine_id = b""
        self.boots = 0
        self.time = 0
        self.at = time.monotonic()
        self.auth_key = self.priv_key = None
        self._salt = int.from_bytes(os.urandom(8), "big")

    def learn(self, engine_id, boots, engine_time):
        """Take the engine's ID, boots and time (from a Report); keys follow the ID."""
        if engine_id != self.engine_id and self.user.auth:
            ku = password_to_key(self.user.auth_password, self.user.auth)
            self.auth_key = localize(ku, engine_id, self.user.auth)
            if self.user.priv:
                ku = password_to_key(self.user.priv_password, self.user.auth)
                self.priv_key = localize(ku, engine_id, self.user.auth)
        self.engine_id, self.boots, self.time = engine_id, boots, engine_time
        self.at = time.monotonic()

    def now(self):
        """The engine's time now, counted on from when it was learned."""
        return self.time + int(time.monotonic() - self.at)

    def next_salt(self):
        self._salt = (self._salt + 1) & 0xFFFFFFFFFFFFFFFF
        return self._salt

    def encrypt(self, data, engine_time):
        """(encrypted data, privParameters)."""
        if self.user.priv == "AES-128":
            salt = struct.pack(">Q", self.next_salt())
            iv = struct.pack(">II", self.boots, engine_time) + salt
            return _aes(self.priv_key[:16], iv, data, True), salt
        salt = struct.pack(">II", self.boots, self.next_salt() & 0xFFFFFFFF)
        iv = bytes(a ^ b for a, b in zip(self.priv_key[8:16], salt))
        data += b"\x00" * (-len(data) % 8)
        return _des(self.priv_key[:8], iv, data, True), salt

    def decrypt(self, data, salt, boots, engine_time):
        if self.user.priv == "AES-128":
            iv = struct.pack(">II", boots, engine_time) + salt
            return _aes(self.priv_key[:16], iv, data, False)
        if len(data) % 8 or len(salt) != 8:
            raise snmp.SnmpError("SNMPv3: bad DES data")
        iv = bytes(a ^ b for a, b in zip(self.priv_key[8:16], salt))
        return _des(self.priv_key[:8], iv, data, False)


def _start(data, offset=0):
    """Where the value of the BER element at `offset` begins."""
    first = data[offset + 1]
    return offset + 2 + (first & 0x7F if first & 0x80 else 0)


def _security(engine_id, boots, engine_time, user, auth, priv):
    """msgSecurityParameters (UsmSecurityParameters, as an OCTET STRING), and where the
    authentication parameters' value is in it."""
    t = snmp.tlv
    before = (t(snmp.OCTET_STRING, engine_id) + snmp.encode_int(boots)
              + snmp.encode_int(engine_time) + t(snmp.OCTET_STRING, user.encode()))
    auth_field = t(snmp.OCTET_STRING, auth)
    params = t(snmp.SEQUENCE, before + auth_field + t(snmp.OCTET_STRING, priv))
    octets = t(snmp.OCTET_STRING, params)
    at = _start(octets) + _start(params) + len(before) + _start(auth_field)
    return octets, at


def build(engine, msg_id, pdu, discovery=False):
    """One SNMPv3 message carrying `pdu` (an encoded PDU). `discovery`: an unauthenticated
    request with an empty user, which the switch answers with a Report naming its engine."""
    t = snmp.tlv
    user = engine.user
    if discovery:
        flags, name, auth_len = FLAG_REPORTABLE, "", 0
    else:
        flags = (FLAG_REPORTABLE | (FLAG_AUTH if user.auth else 0)
                 | (FLAG_PRIV if user.priv else 0))
        name, auth_len = user.name, AUTH[user.auth][1] if user.auth else 0
    engine_time = 0 if discovery else engine.now()
    boots = 0 if discovery else engine.boots
    scoped = t(snmp.SEQUENCE, t(snmp.OCTET_STRING, engine.engine_id) +
               t(snmp.OCTET_STRING, b"") + pdu)
    priv = b""
    if flags & FLAG_PRIV:
        encrypted, priv = engine.encrypt(scoped, engine_time)
        scoped = t(snmp.OCTET_STRING, encrypted)
    header = t(snmp.SEQUENCE, snmp.encode_int(msg_id) + snmp.encode_int(65507) +
               t(snmp.OCTET_STRING, bytes([flags])) + snmp.encode_int(SECURITY_MODEL_USM))
    security, at = _security(b"" if discovery else engine.engine_id, boots, engine_time, name,
                             b"\x00" * auth_len, priv)
    body = snmp.encode_int(3) + header + security + scoped
    message = t(snmp.SEQUENCE, body)
    if auth_len:
        at += len(message) - len(body) + len(snmp.encode_int(3) + header)
        mac = hmac.new(engine.auth_key, message, AUTH[user.auth][0]).digest()[:auth_len]
        message = message[:at] + mac + message[at + auth_len:]
    return message


def _int(raw):
    return int.from_bytes(raw, "big", signed=False) if raw else 0


def parse(engine, packet):
    """A switch's SNMPv3 answer: (msg_id, engine (id, boots, time), PDU tag, PDU body). Checks
    its authentication and decrypts it with the engine's keys."""
    tag, message, _ = snmp.decode_tlv(packet)
    if tag != snmp.SEQUENCE:
        raise snmp.SnmpError("not an SNMP message")
    _, version, o = snmp.decode_tlv(message, 0)
    if _int(version) != 3:
        raise snmp.SnmpError("not an SNMPv3 message")
    _, header, o = snmp.decode_tlv(message, o)
    security_at = o
    _, msg_id, h = snmp.decode_tlv(header, 0)
    _, _, h = snmp.decode_tlv(header, h)
    _, flags, h = snmp.decode_tlv(header, h)
    flags = flags[0] if flags else 0
    _, security, o = snmp.decode_tlv(message, o)
    _, params, _ = snmp.decode_tlv(security, 0)
    _, engine_id, p = snmp.decode_tlv(params, 0)
    _, boots, p = snmp.decode_tlv(params, p)
    _, engine_time, p = snmp.decode_tlv(params, p)
    _, _, p = snmp.decode_tlv(params, p)  # user name
    auth_at = _start(packet) + _start(message, security_at) + _start(security) + _start(params, p)
    _, auth, p = snmp.decode_tlv(params, p)
    _, priv, p = snmp.decode_tlv(params, p)
    if flags & FLAG_AUTH:
        if not engine.auth_key or not auth:
            raise snmp.SnmpError("SNMPv3: unexpected authenticated message")
        at = auth_at
        blank = packet[:at] + b"\x00" * len(auth) + packet[at + len(auth):]
        mac = hmac.new(engine.auth_key, blank, AUTH[engine.user.auth][0]).digest()[:len(auth)]
        if not hmac.compare_digest(mac, auth):
            raise snmp.SnmpError("SNMPv3: answer failed authentication")
    data_tag, data, _ = snmp.decode_tlv(message, o)
    if flags & FLAG_PRIV:
        if not engine.priv_key:
            raise snmp.SnmpError("SNMPv3: unexpected encrypted message")
        data = engine.decrypt(data, priv, _int(boots), _int(engine_time))
        data_tag, data, _ = snmp.decode_tlv(data)
    if data_tag != snmp.SEQUENCE:
        raise snmp.SnmpError("SNMPv3: bad scoped PDU")
    _, _, s = snmp.decode_tlv(data, 0)  # context engine ID
    _, _, s = snmp.decode_tlv(data, s)  # context name
    pdu_tag, pdu, _ = snmp.decode_tlv(data, s)
    return _int(msg_id), (engine_id, _int(boots), _int(engine_time)), pdu_tag, pdu


def report_reason(pdu):
    """What a Report PDU says went wrong (from its usmStats OID), as text."""
    oid = ""
    try:
        _, _, o = snmp.decode_tlv(pdu, 0)
        _, _, o = snmp.decode_tlv(pdu, o)
        _, _, o = snmp.decode_tlv(pdu, o)
        _, varbinds, _ = snmp.decode_tlv(pdu, o)
        _, vb, _ = snmp.decode_tlv(varbinds, 0)
        _, oid_raw, _ = snmp.decode_tlv(vb, 0)
        oid = snmp.decode_oid(oid_raw)
    except (snmp.SnmpError, IndexError, ValueError):
        pass
    if oid.startswith(USM_STATS):
        return REPORT_TEXT.get(oid[len(USM_STATS):], "report %s" % oid)
    return "report %s" % (oid or "with no reason")
