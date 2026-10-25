"""Naming profiles locked with a vendor key: the profile encrypted, so that the file alone
reveals nothing of a company's convention and opens only with the key.

    python -m dante_mapper.profilelock lock company.json company.nmprofile

asks for the key twice and writes the locked file. In the application, File → Import Naming
Profile… asks for the key once; the profile and its key are then kept in that computer's
settings.

The file is JSON: {"network_mapper_profile": 1, "salt", "iterations", "data", "mac"} (the
binary fields in base64). The key is stretched with PBKDF2-HMAC-SHA256 into an encryption key
and an authentication key; the profile is encrypted with an HMAC-SHA256 keystream and
authenticated with HMAC-SHA256 (encrypt-then-MAC), so a wrong key or a changed file is
refused rather than misread. Only the standard library is used.
"""

import base64
import hashlib
import hmac
import json
import os
import sys

FORMAT = 1
ITERATIONS = 300_000


def _keys(key, salt, iterations):
    """The encryption and authentication keys, from the vendor key."""
    stretched = hashlib.pbkdf2_hmac("sha256", key.encode("utf-8"), salt, iterations, 64)
    return stretched[:32], stretched[32:]


def _stream(enc_key, nonce, data):
    """`data` XORed with the keystream HMAC-SHA256(enc_key, nonce + counter)."""
    out = bytearray()
    for start in range(0, len(data), 32):
        block = hmac.new(enc_key, nonce + (start // 32).to_bytes(8, "big"),
                         hashlib.sha256).digest()
        out += bytes(a ^ b for a, b in zip(data[start:start + 32], block))
    return bytes(out)


def is_locked(text):
    """Whether a profile file's contents are a locked profile."""
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return False
    return isinstance(data, dict) and "network_mapper_profile" in data


def lock(profile_text, key, iterations=ITERATIONS):
    """The locked file's contents for a profile (its JSON text), with `key`."""
    if not key:
        raise ValueError("A vendor key is needed")
    salt = os.urandom(16)
    enc_key, mac_key = _keys(key, salt, iterations)
    data = _stream(enc_key, salt, profile_text.encode("utf-8"))
    mac = hmac.new(mac_key, salt + data, hashlib.sha256).digest()
    return json.dumps({"network_mapper_profile": FORMAT, "iterations": iterations,
                       "salt": base64.b64encode(salt).decode(),
                       "data": base64.b64encode(data).decode(),
                       "mac": base64.b64encode(mac).decode()}, indent=1)


def unlock(text, key):
    """A locked profile's JSON text, opened with `key`. Raises ValueError for a wrong key or a
    damaged or changed file."""
    try:
        box = json.loads(text)
        if box.get("network_mapper_profile") != FORMAT:
            raise ValueError
        salt, data, mac = (base64.b64decode(box[k]) for k in ("salt", "data", "mac"))
        iterations = int(box["iterations"])
    except (ValueError, KeyError, TypeError):
        raise ValueError("Not a locked naming profile") from None
    enc_key, mac_key = _keys(key or "", salt, iterations)
    if not hmac.compare_digest(mac, hmac.new(mac_key, salt + data, hashlib.sha256).digest()):
        raise ValueError("Wrong vendor key, or the file has been changed")
    return _stream(enc_key, salt, data).decode("utf-8")


def main(argv=None):
    """python -m dante_mapper.profilelock lock IN.json OUT.nmprofile: lock a profile with a
    key typed twice (not shown)."""
    import getpass
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 3 or args[0] != "lock":
        print("usage: python -m dante_mapper.profilelock lock IN.json OUT.nmprofile")
        return 2
    with open(args[1], encoding="utf-8") as f:
        text = f.read()
    from . import colorcode
    colorcode.load_profile(text)  # refuse a file that is not a profile
    key = getpass.getpass("Vendor key: ")
    if key != getpass.getpass("Vendor key again: "):
        print("The keys differ.")
        return 1
    with open(args[2], "w", encoding="utf-8") as f:
        f.write(lock(text, key))
    print("Wrote %s. Import it with File → Import Naming Profile…, with this key." % args[2])
    return 0


if __name__ == "__main__":
    sys.exit(main())
