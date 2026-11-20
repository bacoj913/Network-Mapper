"""Company profiles (and plain naming profiles) locked with a vendor key: the profile
encrypted, so that the file alone reveals nothing of a company's convention or logins and
opens only with the key.

    python -m dante_mapper.profilelock lock company.json company.nmprofile

asks for the key twice and writes the locked file (the Company Profile Manager's Save
Locked… does the same). In the application, File → Import Company Profile… asks for the key
once; the profile and its key are then kept in that computer's settings.

The file is JSON: {"network_mapper_profile": 2, "kdf", "iterations", "salt", "nonce",
"data"} (the binary fields in base64). The key is stretched with PBKDF2-HMAC-SHA256 into a
256-bit key, and the profile is encrypted with AES-256-GCM, which also authenticates it: a
wrong key or a changed file is refused rather than misread.

The work is done by the native core (rust/nm_core, imported as `nm_core`) when it is
installed, else by the `cryptography` package (requirements.txt). Both read and write the same
files.
"""

import base64
import json
import os
import sys

FORMAT = 2
ITERATIONS = 600_000
# Bound into the encryption, so that a file cannot pass for another kind of data.
CONTEXT = b"network-mapper naming profile 2"

try:
    import nm_core as _native  # (the native core: rust/nm_core)
except ImportError:
    _native = None


def native():
    """Whether locking and unlocking run in the native core."""
    return _native is not None


def _aes(key, salt, iterations):
    """The AES-256-GCM cipher for a vendor key. Raises ValueError if the cryptography package
    is missing."""
    try:
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
    except ImportError:
        raise ValueError("Locked profiles need the cryptography package: "
                         "pip install -r requirements.txt") from None
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=iterations)
    return AESGCM(kdf.derive(key.encode("utf-8")))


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
    if _native is not None:
        return _native.profile_lock(profile_text, key, iterations)
    salt, nonce = os.urandom(16), os.urandom(12)
    data = _aes(key, salt, iterations).encrypt(nonce, profile_text.encode("utf-8"), CONTEXT)
    return json.dumps({"network_mapper_profile": FORMAT, "kdf": "pbkdf2-sha256",
                       "iterations": iterations,
                       "salt": base64.b64encode(salt).decode(),
                       "nonce": base64.b64encode(nonce).decode(),
                       "data": base64.b64encode(data).decode()}, indent=1)


def unlock(text, key):
    """A locked profile's JSON text, opened with `key`. Raises ValueError for a wrong key or a
    damaged or changed file."""
    if _native is not None:
        return _native.profile_unlock(text, key or "")
    try:
        box = json.loads(text)
        if box.get("network_mapper_profile") != FORMAT:
            raise ValueError
        salt, nonce, data = (base64.b64decode(box[k]) for k in ("salt", "nonce", "data"))
        iterations = int(box["iterations"])
    except (ValueError, KeyError, TypeError, AttributeError):
        raise ValueError("Not a locked profile") from None
    from cryptography.exceptions import InvalidTag
    try:
        plain = _aes(key or "", salt, iterations).decrypt(nonce, data, CONTEXT)
    except InvalidTag:
        raise ValueError("Wrong vendor key, or the file has been changed") from None
    return plain.decode("utf-8")


MAX_KEY_FILE = 4096  # bytes: a key file is one line; anything larger is the wrong file


def read_key_file(path):
    """The vendor key in a key file: its first line that is not empty, trimmed. Raises
    ValueError if the file is too large or holds no key, OSError if it cannot be read."""
    with open(path, "rb") as f:
        data = f.read(MAX_KEY_FILE + 1)
    if len(data) > MAX_KEY_FILE:
        raise ValueError("This file is too large to be a vendor key file.")
    text = data.decode("utf-8-sig", "replace")
    key = next((line.strip() for line in text.splitlines() if line.strip()), "")
    if not key:
        raise ValueError("This file holds no vendor key.")
    return key


def main(argv=None):
    """python -m dante_mapper.profilelock lock IN.json OUT.nmprofile [--key-file KEY.txt]: lock
    a profile with a key typed twice (not shown), or read from a key file."""
    import getpass
    args = list(sys.argv[1:] if argv is None else argv)
    key_file = None
    if "--key-file" in args:
        at = args.index("--key-file")
        key_file = args[at + 1] if at + 1 < len(args) else ""
        del args[at:at + 2]
    if len(args) != 3 or args[0] != "lock" or key_file == "":
        print("usage: python -m dante_mapper.profilelock lock IN.json OUT.nmprofile "
              "[--key-file KEY.txt]")
        return 2
    with open(args[1], encoding="utf-8") as f:
        text = f.read()
    from . import company
    try:
        company.load(text)  # refuse a file that is not a profile
    except ValueError as err:
        print(err)
        return 1
    if key_file:
        try:
            key = read_key_file(key_file)
        except (OSError, ValueError) as err:
            print(err)
            return 1
    else:
        key = getpass.getpass("Vendor key: ")
        if key != getpass.getpass("Vendor key again: "):
            print("The keys differ.")
            return 1
    with open(args[2], "w", encoding="utf-8") as f:
        f.write(lock(text, key))
    _say("Wrote %s. Import it with File \u2192 Import Company Profile\u2026, with this key."
         % args[2])
    return 0


def _say(text):
    """Print, replacing what the console cannot show (Windows consoles use cp1252)."""
    encoding = getattr(sys.stdout, "encoding", None) or "ascii"
    print(text.encode(encoding, "replace").decode(encoding, "replace"))


if __name__ == "__main__":
    sys.exit(main())
