"""Help → Report a Bug…: a .zip of what is needed to look into a problem, and ways to send it.

The file holds report.txt (the description, the app's version, the system, the network cards,
the Errors, the last scan's log and the settings with every password, community, user and key
removed), the app's log file, the event log as events.csv and, only if the user chooses, the
map (map.json). Sending it: an email with the file attached (Mail on macOS, the default mail
program on Windows through Simple MAPI, xdg-email on Linux), else an email without it and the
file shown in its folder; and a GitHub issue with the description filled in.
"""

import json
import os
import platform
import re
import subprocess
import sys
import time
import zipfile
from urllib.parse import quote, urlencode

SECRET = re.compile(r"password|passphrase|community|secret|key|token|user|login|profile|"
                    r"credential", re.I)
HIDDEN = "(removed)"
ISSUE_BODY_LIMIT = 6000  # characters: a longer GitHub issue URL is refused


def redact(value, name=""):
    """Settings with the value of every password, community, user, key and company profile
    replaced by HIDDEN (lists and dicts followed)."""
    if isinstance(value, dict):
        return {k: redact(v, str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(v, name) for v in value]
    if name and SECRET.search(name) and value not in (None, "", [], {}, False, True):
        return HIDDEN
    if isinstance(value, str) and value.startswith(("{", "[")):
        try:  # (a setting stored as JSON text)
            return json.dumps(redact(json.loads(value), name))
        except ValueError:
            return value
    return value


def secret_values(value, name=""):
    """Every value redact() removes (texts of three characters or more), to remove them from
    the logs and the map as well."""
    found = set()
    if isinstance(value, dict):
        for k, v in value.items():
            found |= secret_values(v, str(k))
    elif isinstance(value, (list, tuple)):
        for v in value:
            found |= secret_values(v, name)
    elif isinstance(value, str) and value.startswith(("{", "[")):
        try:
            found |= secret_values(json.loads(value), name)
        except ValueError:
            pass
    elif name and SECRET.search(name) and isinstance(value, str) and len(value) >= 3:
        found.add(value)
    return found


def scrub(text, secrets):
    """`text` with each of these values replaced by HIDDEN."""
    for value in sorted(secrets, key=len, reverse=True):
        text = text.replace(value, HIDDEN)
    return text


def system_lines(version):
    """The app's version and the system it runs on."""
    try:
        from PySide6 import __version__ as pyside
        from PySide6.QtCore import qVersion
        qt = "PySide6 %s, Qt %s" % (pyside, qVersion())
    except ImportError:
        qt = "PySide6 not available"
    return ["Network Mapper %s" % version,
            "System: %s (%s)" % (platform.platform(), platform.machine()),
            "Python %s" % platform.python_version(),
            qt]


def report_text(description, version, cards=(), errors=(), scan_log=(), settings=None,
                when=None):
    """report.txt: the description, then each part under its heading."""
    parts = [("Description", (description or "").strip() or "(none)"),
             ("Version and System", "\n".join(system_lines(version))),
             ("Network Cards", "\n".join(
                 "%s  %s/%s  %s" % (c.get("name", ""), c.get("ip", ""), c.get("netmask", ""),
                                    c.get("mac", "")) for c in cards) or "(none)"),
             ("Errors", "\n".join(errors) or "(none)"),
             ("Scan Log", "\n".join(scan_log) or "(none)"),
             ("Settings (passwords, communities, users and keys removed)",
              json.dumps(redact(settings or {}), indent=1, sort_keys=True, default=str))]
    stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(when or time.time()))
    out = ["Network Mapper Bug Report", stamp, ""]
    for title, text in parts:
        out += [title, "-" * len(title), text, ""]
    return "\n".join(out)


def write_zip(path, report, log_file=None, events_csv="", model=None, secrets=()):
    """Save the report file: report.txt, app.log (when the log file exists), events.csv and,
    when `model` is given, map.json, each with the `secrets` (secret_values) removed. Returns
    the names written."""
    parts = [("report.txt", report)]
    if log_file and os.path.exists(log_file):
        with open(log_file, encoding="utf-8", errors="replace") as f:
            parts.append(("app.log", f.read()))
    if events_csv:
        parts.append(("events.csv", events_csv))
    if model is not None:
        parts.append(("map.json", json.dumps(model, indent=1, default=str)))
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in parts:
            z.writestr(name, scrub(text, secrets))
    return [name for name, _ in parts]


def default_name(when=None):
    """network-mapper-bug-2026-11-13-1405.zip"""
    return "network-mapper-bug-%s.zip" % time.strftime("%Y-%m-%d-%H%M",
                                                       time.localtime(when or time.time()))


def subject(description):
    """The email's subject and the issue's title: the description's first line, shortened."""
    first = ((description or "").strip().splitlines() or [""])[0].strip()
    if len(first) > 70:
        first = first[:67].rstrip() + "…"
    return "Network Mapper bug: " + first if first else "Network Mapper bug report"


def email_body(description, version, path=None):
    """The email's text; with `path` when the file could not be attached."""
    lines = [(description or "").strip() or "(no description)", "",
             "Network Mapper %s, %s" % (version, platform.platform())]
    if path:
        lines += ["", "Please attach the report file: %s" % path]
    return "\n".join(lines)


def mailto_url(to, subject_text, body):
    """A mailto: link (no attachment: mailto cannot carry one)."""
    query = urlencode({"subject": subject_text, "body": body}, quote_via=quote)
    return "mailto:%s?%s" % (quote(to or "", safe="@,"), query)


def issue_url(base, description, version):
    """A new GitHub issue at `base` (the repository's page), its title and text filled in."""
    body = "%s\n\n---\nNetwork Mapper %s\n%s\n\nThe report file (.zip) is attached." % (
        (description or "").strip()[:ISSUE_BODY_LIMIT] or "(no description)", version,
        platform.platform())
    return "%s/issues/new?%s" % (base.rstrip("/"), urlencode(
        {"title": subject(description), "body": body}, quote_via=quote))


def _applescript_text(text):
    return '"%s"' % text.replace("\\", "\\\\").replace('"', '\\"')


def _mail_macos(path, to, subject_text, body):
    """A new message in Mail with the file attached."""
    lines = ['tell application "Mail"',
             "set m to make new outgoing message with properties {subject:%s, content:%s, "
             "visible:true}" % (_applescript_text(subject_text), _applescript_text(body + "\n")),
             "tell m"]
    for address in [a.strip() for a in (to or "").split(",") if a.strip()]:
        lines.append("make new to recipient at end of to recipients with properties "
                     "{address:%s}" % _applescript_text(address))
    lines += ["make new attachment with properties {file name:POSIX file %s} at after the "
              "last paragraph" % _applescript_text(path),
              "end tell", "activate", "end tell"]
    result = subprocess.run(["osascript", "-e", "\n".join(lines)], capture_output=True,
                            timeout=120)
    return result.returncode == 0


def _mail_windows(path, to, subject_text, body):
    """A new message in the default mail program with the file attached (Simple MAPI)."""
    import ctypes
    from ctypes import POINTER, Structure, byref, c_char_p, c_ulong, c_void_p

    class Recip(Structure):
        _fields_ = [("ulReserved", c_ulong), ("ulRecipClass", c_ulong),
                    ("lpszName", c_char_p), ("lpszAddress", c_char_p),
                    ("ulEIDSize", c_ulong), ("lpEntryID", c_void_p)]

    class File(Structure):
        _fields_ = [("ulReserved", c_ulong), ("flFlags", c_ulong), ("nPosition", c_ulong),
                    ("lpszPathName", c_char_p), ("lpszFileName", c_char_p),
                    ("lpFileType", c_void_p)]

    class Message(Structure):
        _fields_ = [("ulReserved", c_ulong), ("lpszSubject", c_char_p),
                    ("lpszNoteText", c_char_p), ("lpszMessageType", c_char_p),
                    ("lpszDateReceived", c_char_p), ("lpszConversationID", c_char_p),
                    ("flFlags", c_ulong), ("lpOriginator", POINTER(Recip)),
                    ("nRecipCount", c_ulong), ("lpRecips", POINTER(Recip)),
                    ("nFileCount", c_ulong), ("lpFiles", POINTER(File))]

    def text(value):
        return value.encode("mbcs", "replace")

    addresses = [a.strip() for a in (to or "").split(",") if a.strip()]
    recips = (Recip * max(1, len(addresses)))()
    for i, address in enumerate(addresses):
        recips[i] = Recip(0, 1, text(address), text("SMTP:" + address), 0, None)  # 1: To
    files = (File * 1)(File(0, 0, 0xFFFFFFFF, text(path), text(os.path.basename(path)), None))
    message = Message(0, text(subject_text), text(body), None, None, None, 0, None,
                      len(addresses), recips if addresses else None, 1, files)
    send = ctypes.windll.mapi32.MAPISendMail
    result = send(0, 0, byref(message), 0x1 | 0x8, 0)  # MAPI_LOGON_UI | MAPI_DIALOG
    return result in (0, 1)  # success, or the user closed the message (MAPI_USER_ABORT)


def _mail_linux(path, to, subject_text, body):
    """xdg-email with the file attached (Thunderbird and Evolution take attachments)."""
    command = ["xdg-email", "--subject", subject_text, "--body", body, "--attach", path]
    command += [a.strip() for a in (to or "").split(",") if a.strip()]
    from .netif import hidden
    return subprocess.run(command, capture_output=True, timeout=60,
                          **hidden()).returncode == 0


def email_with_file(path, to, subject_text, body):
    """Open a new email with the file attached, in the system's mail program. Returns True if
    the mail program took it; False if the file could not be attached this way (the caller
    then opens a mailto: link and shows the file). May wait for the mail program: call it
    from a thread."""
    try:
        if sys.platform == "darwin":
            return _mail_macos(path, to, subject_text, body)
        if sys.platform == "win32":
            return _mail_windows(path, to, subject_text, body)
        return _mail_linux(path, to, subject_text, body)
    except (OSError, AttributeError, ValueError, subprocess.SubprocessError):
        return False
