"""Crash reports: a crash or an error noticed, and offered as a report on the next start.

While the app runs, the crash folder (next to the app's log file) holds, for its process id:
running-<pid>.txt (the version and start time; removed when the app quits normally),
fault-<pid>.txt (Python's faulthandler: the trace of a hard crash, such as one inside Qt) and
errors-<pid>.txt (each error Python did not handle). On the next start, pending() finds the
runs that ended without quitting (a crash) and the runs that had errors.

A report is sent by opening a new GitHub issue in the browser, filled in, with the report
file (.zip) to attach. The repository is public: every address, MAC, device name, the
computer's user and its home folder are replaced with made-up values (Hider) first.
"""

import ipaddress
import os
import platform
import re
import sys
import time
import zipfile
from urllib.parse import quote, urlencode

ERRORS_KEPT = 20  # errors written for one run (the first ones: later ones repeat them)
ISSUE_TRACE = 3500  # characters of the trace in the issue's text (a longer URL is refused)

IPV4 = re.compile(r"(?<![\d.])(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})(?![\d.])")
MAC = re.compile(r"(?<![0-9A-Fa-f:-])([0-9A-Fa-f]{2})([:-])([0-9A-Fa-f]{2})\2([0-9A-Fa-f]{2})"
                 r"\2([0-9A-Fa-f]{2})\2([0-9A-Fa-f]{2})\2([0-9A-Fa-f]{2})(?![0-9A-Fa-f:-])")
KEEP_IPS = {"0.0.0.0", "127.0.0.1", "255.255.255.255", "255.255.255.0", "255.255.0.0",
            "255.0.0.0"}


def folder(log_file):
    """The crash folder, beside the app's log file."""
    return os.path.join(os.path.dirname(log_file), "Crash Reports")


def _pid_alive(pid):
    """Whether a process with this id runs now (Windows: without sending it anything)."""
    if pid == os.getpid():
        return True
    if sys.platform == "win32":
        try:
            import ctypes
            handle = ctypes.windll.kernel32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
            if not handle:
                return False
            running = ctypes.windll.kernel32.WaitForSingleObject(handle, 0) == 0x102
            ctypes.windll.kernel32.CloseHandle(handle)
            return running
        except (AttributeError, OSError):
            return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:  # (it exists; another user's)
        return True
    return True


class Watch:
    """This run: its marker, the faulthandler file and the error file. stop() when the app
    quits normally."""

    def __init__(self, where, version):
        self.where, self.pid = where, os.getpid()
        self.errors = 0
        self.fault = None
        try:
            os.makedirs(where, exist_ok=True)
            with open(self._path("running"), "w", encoding="utf-8") as f:
                f.write("%s\n%f\n" % (version, time.time()))
            import faulthandler
            self.fault = open(self._path("fault"), "w", encoding="utf-8")
            faulthandler.enable(self.fault, all_threads=True)
        except OSError:
            pass

    def _path(self, kind):
        return os.path.join(self.where, "%s-%d.txt" % (kind, self.pid))

    def error(self, text):
        """An error Python did not handle (its trace)."""
        if self.errors >= ERRORS_KEPT:
            return
        self.errors += 1
        try:
            with open(self._path("errors"), "a", encoding="utf-8") as f:
                f.write("%s\n%s\n\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), text.rstrip()))
        except OSError:
            pass

    def stop(self):
        """The app quits normally: no crash to report (its errors stay, for the next start)."""
        try:
            import faulthandler
            faulthandler.disable()
        except (ImportError, RuntimeError):
            pass
        if self.fault is not None:
            self.fault.close()
        for kind in ("running", "fault"):
            try:
                os.remove(self._path(kind))
            except OSError:
                pass


def pending(where):
    """The runs to report: [{"pid", "crashed" (it ended without quitting), "version",
    "started", "trace" (the hard crash's trace, then the errors)}], oldest first. Runs still
    going (another window of the app) are left out."""
    try:
        names = os.listdir(where)
    except OSError:
        return []
    pids = set()
    for name in names:
        found = re.match(r"(running|fault|errors)-(\d+)\.txt$", name)
        if found:
            pids.add(int(found.group(2)))
    out = []
    for pid in sorted(pids):
        if _pid_alive(pid):
            continue
        texts = {}
        for kind in ("running", "fault", "errors"):
            try:
                with open(os.path.join(where, "%s-%d.txt" % (kind, pid)), encoding="utf-8",
                          errors="replace") as f:
                    texts[kind] = f.read()
            except OSError:
                pass
        crashed = "running" in texts
        if not crashed and not texts.get("errors", "").strip():
            continue
        head = (texts.get("running") or "").split("\n")
        try:
            started = float(head[1])
        except (IndexError, ValueError):
            started = None
        trace = "\n\n".join(t.strip() for t in (texts.get("fault"), texts.get("errors"))
                            if t and t.strip())
        out.append({"pid": pid, "crashed": crashed, "version": head[0] or "", "started": started,
                    "trace": trace})
    return out


def clear(where, runs):
    """Forget the runs reported or ignored."""
    for run in runs:
        for kind in ("running", "fault", "errors"):
            try:
                os.remove(os.path.join(where, "%s-%d.txt" % (kind, run["pid"])))
            except OSError:
                pass


class Hider:
    """Made-up values for everything that names the network or the computer, the same one
    each time in a report: addresses 192.0.2.N (IPv4), MACs 02:00:00:00:NN:NN, device names
    "Device N", the user's name and home folder."""

    def __init__(self, names=()):
        self.ips, self.macs = {}, {}
        self.names = {}
        for name in sorted({n for n in names if n and len(n) >= 3}, key=len, reverse=True):
            self.names[name] = "Device %d" % (len(self.names) + 1)
        self.home = os.path.expanduser("~")
        try:
            import getpass
            self.user = getpass.getuser()
        except (ImportError, KeyError, OSError):
            self.user = ""
        self.host = platform.node().split(".")[0]

    def _ip(self, m):
        text = m.group(0)
        if any(int(part) > 255 for part in m.groups()) or text in KEEP_IPS:
            return text
        try:
            ipaddress.IPv4Address(text)
        except ValueError:
            return text
        if text not in self.ips:
            n = len(self.ips) + 1
            self.ips[text] = "192.0.2.%d" % n if n < 255 else "198.51.100.%d" % (n % 254 + 1)
        return self.ips[text]

    def _mac(self, m):
        key = m.group(0).lower().replace("-", ":")
        if key not in self.macs:
            n = len(self.macs) + 1
            self.macs[key] = "02:00:00:00:%02x:%02x" % (n // 256, n % 256)
        return self.macs[key]

    def hide(self, text):
        if self.home and len(self.home) > 1:
            text = text.replace(self.home, "~")
        for name, made_up in self.names.items():
            text = text.replace(name, made_up)
        if self.host and len(self.host) >= 3:
            text = text.replace(self.host, "Computer")
        if self.user and len(self.user) >= 3:
            text = re.sub(r"\b%s\b" % re.escape(self.user), "user", text)
        text = MAC.sub(self._mac, text)
        return IPV4.sub(self._ip, text)


def report_text(run, version_now, system_lines):
    """crash.txt: what happened, the versions and the system, then the trace."""
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(run["started"])) \
        if run.get("started") else "unknown"
    what = "The app closed unexpectedly." if run["crashed"] else "The app had errors."
    lines = ["Network Mapper Crash Report", what,
             "Version then: %s (now %s)" % (run.get("version") or "unknown", version_now),
             "Started: %s" % when, ""] + list(system_lines) + \
        ["", "Trace", "-----", run.get("trace") or "(none: the app stopped without one)"]
    return "\n".join(lines)


def merged(runs):
    """Several runs to report as one: crashed if any did, the newest version, each trace."""
    if len(runs) == 1:
        return runs[0]
    return {"pid": runs[-1]["pid"], "crashed": any(r["crashed"] for r in runs),
            "version": runs[-1].get("version"), "started": runs[-1].get("started"),
            "trace": "\n\n".join("Run %d (%s):\n%s" % (
                n, "closed unexpectedly" if r["crashed"] else "errors",
                r.get("trace") or "(no trace)") for n, r in enumerate(runs, 1))}


def default_name(when=None):
    """network-mapper-crash-2026-12-12-1646.zip"""
    return "network-mapper-crash-%s.zip" % time.strftime(
        "%Y-%m-%d-%H%M", time.localtime(when or time.time()))


def write_zip(path, report, hider, log_file=None, events_csv="", history_csv=""):
    """The report file: crash.txt, app.log, events.csv (and history.csv when given),
    everything through `hider`. Returns the names written."""
    parts = [("crash.txt", report)]
    if log_file and os.path.exists(log_file):
        with open(log_file, encoding="utf-8", errors="replace") as f:
            parts.append(("app.log", f.read()[-1_000_000:]))  # (the last 1 MB)
    if events_csv:
        parts.append(("events.csv", events_csv))
    if history_csv:
        parts.append(("history.csv", history_csv))
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in parts:
            z.writestr(name, hider.hide(text))
    return [name for name, _ in parts]


def issue_url(base, run, version, hider):
    """A new issue at `base` (the repository's page): its title and text filled in (the trace
    hidden and shortened), the report file to attach."""
    trace = hider.hide(run.get("trace") or "")
    last = [line for line in trace.splitlines() if line.strip()]
    title = "Crash: " + (last[-1].strip()[:80] if last else "the app closed unexpectedly") \
        if run["crashed"] else "Error: " + (last[-1].strip()[:80] if last else "")
    body = ("%s\n\nNetwork Mapper %s, %s\n\n```\n%s\n```\n\nThe report file (.zip) is "
            "attached. Addresses, MACs and names in it are replaced with made-up values." % (
                "The app closed unexpectedly." if run["crashed"] else "The app had errors.",
                run.get("version") or version, platform.platform(terse=True),
                trace[-ISSUE_TRACE:] or "(no trace)"))
    return "%s/issues/new?%s" % (base.rstrip("/"), urlencode({"title": title, "body": body},
                                                             quote_via=quote))
