"""Updates: newer releases on GitHub, which file is this computer's, and fetching it.

The app asks GitHub's release list (no login; read only) at start-up and once a day, when
Settings → General → Check for updates is on. A release is newer when its version (its tag,
"1.2.0") is higher than this app's. With Include beta releases on, a beta (a pre-release) is
newer when it was published after this app was built, from another commit.

Each release has two files per platform (see .github/workflows/build.yml):
    Windows  NetworkMapper-Windows-Setup.exe (installer), NetworkMapper-Windows.exe (one file)
    macOS    NetworkMapper-macOS-AppleSilicon / -Intel: .pkg (installer), .dmg
    Linux    NetworkMapper-Linux-x86_64: .deb, .AppImage
and a beta's names end in -Beta-PR<number>."""

import hashlib
import json
import os
import platform
import re
import sys
import urllib.request

from . import __version__

REPOSITORY = "bacoj913/Network-Mapper"
RELEASES = "https://api.github.com/repos/%s/releases?per_page=30" % REPOSITORY
TAG = "https://api.github.com/repos/%s/releases/tags/%%s" % REPOSITORY
CHECK_EVERY = 24 * 3600  # seconds between automatic checks
USER_AGENT = "NetworkMapper-UpdateCheck"


class UpdateError(Exception):
    """GitHub did not answer, or the file did not download."""


def build_info():
    """This app's build: {"commit", "date"} (written by the release build), else {}."""
    try:
        from . import build_info as info
        return {"commit": getattr(info, "COMMIT", ""), "date": getattr(info, "DATE", "")}
    except ImportError:  # (from the source code)
        return {}


def version_key(text):
    """A version as a tuple for comparing ("v1.10.0" > "1.9.2", "V0.1.5" too); None if it is
    not one."""
    found = re.match(r"^[vV]?(\d+(?:\.\d+)*)", str(text or "").strip())
    if not found:
        return None
    parts = [int(x) for x in found.group(1).split(".")]
    return tuple(parts + [0] * (4 - len(parts)))


def _get(url, timeout=8.0):
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT,
                                                   "Accept": "application/vnd.github+json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as answer:
            return json.loads(answer.read().decode("utf-8"))
    except (OSError, ValueError) as err:
        raise UpdateError("GitHub did not answer: %s" % err) from err


def releases(get=None):
    """The published releases, newest first (drafts left out)."""
    found = (get or _get)(RELEASES)
    return [r for r in found if isinstance(r, dict) and not r.get("draft")] \
        if isinstance(found, list) else []


def release(tag, get=None):
    """One release by its tag (for this version's What's New), or None. A version is looked
    for as it is and with a "v" ("0.1.2", "v0.1.2": the releases are tagged v0.1.2)."""
    tag = str(tag)
    for name in ([tag, "v" + tag, "V" + tag] if not tag[:1] in ("v", "V") else
                 [tag, tag[1:]]):
        try:
            found = (get or _get)(TAG % name)
        except UpdateError:
            continue
        if isinstance(found, dict) and found.get("tag_name"):
            return found
    return None


def newer(found, current=__version__, beta=False, built=None):
    """The release to offer from `found` (newest first), or None: a release of a higher
    version; with `beta`, also a pre-release published after this build (`built`: build_info())
    from another commit."""
    built = built if built is not None else build_info()
    mine = version_key(current) or (0,)
    best = None
    for r in found:
        if r.get("prerelease"):
            if not beta or not built.get("date") or \
                    str(r.get("published_at") or "") <= built["date"] or \
                    (built.get("commit") and r.get("target_commitish") == built["commit"]):
                continue
        else:
            key = version_key(r.get("tag_name"))
            if key is None or key <= mine:
                continue
        if best is None or str(r.get("published_at") or "") > str(best.get("published_at")
                                                                  or ""):
            best = r
    return best


def kind():
    """How this app was installed: "windows-installer", "windows-file", "mac", "deb",
    "appimage", or "source" (not updated by the app)."""
    if not getattr(sys, "frozen", False):
        return "source"
    if sys.platform == "win32":
        program_files = os.environ.get("ProgramFiles", r"C:\Program Files").lower()
        return "windows-installer" if sys.executable.lower().startswith(program_files) \
            else "windows-file"
    if sys.platform == "darwin":
        return "mac"
    if os.environ.get("APPIMAGE"):
        return "appimage"
    return "deb"


def asset_name(how=None, machine=None):
    """The start and end of this computer's file in a release: (prefix, extension)."""
    how = how or kind()
    machine = (machine or platform.machine()).lower()
    if how in ("windows-installer", "windows-file"):
        return ("NetworkMapper-Windows", "-Setup.exe" if how == "windows-installer" else ".exe")
    if how == "mac":
        chip = "AppleSilicon" if machine in ("arm64", "aarch64") else "Intel"
        return ("NetworkMapper-macOS-" + chip, ".pkg")
    if how == "appimage":
        return ("NetworkMapper-Linux-x86_64", ".AppImage")
    return ("NetworkMapper-Linux-x86_64", ".deb")


def asset(rel, how=None, machine=None):
    """This computer's file in a release: {"name", "url", "size", "digest"}, or None."""
    prefix, ext = asset_name(how, machine)
    for a in rel.get("assets") or []:
        name = a.get("name") or ""
        if not name.startswith(prefix) or not name.endswith(ext):
            continue
        rest = name[len(prefix):-len(ext)]
        if rest and not rest.startswith("-Beta-PR"):
            continue  # (NetworkMapper-Windows.exe is not NetworkMapper-Windows-Setup.exe)
        if ext == ".exe" and name.endswith("-Setup.exe"):
            continue
        return {"name": name, "url": a.get("browser_download_url"),
                "size": a.get("size") or 0, "digest": a.get("digest") or ""}
    return None


def download(file, folder, progress=None, opener=None, cancelled=None):
    """Download a release file into `folder`, checking its SHA-256 when GitHub gives one.
    `progress(done, total)` as it comes; `cancelled()` stops it. Returns the file's path."""
    path = os.path.join(folder, file["name"])
    request = urllib.request.Request(file["url"], headers={"User-Agent": USER_AGENT})
    digest = hashlib.sha256()
    done = 0
    try:
        with (opener or urllib.request.urlopen)(request, timeout=30) as answer, \
                open(path, "wb") as out:
            total = file.get("size") or int(answer.headers.get("Content-Length") or 0)
            while True:
                if cancelled and cancelled():
                    raise UpdateError("cancelled")
                chunk = answer.read(1 << 16)
                if not chunk:
                    break
                out.write(chunk)
                digest.update(chunk)
                done += len(chunk)
                if progress:
                    progress(done, total)
    except OSError as err:
        raise UpdateError("the download failed: %s" % err) from err
    expected = str(file.get("digest") or "")
    if expected.startswith("sha256:") and expected[7:].lower() != digest.hexdigest():
        os.remove(path)
        raise UpdateError("the download does not match its checksum: not installed")
    return path


def install_command(path, how=None):
    """The command that installs a downloaded file, and whether the app should quit for it:
    (argv, quit). The Windows installer reopens the app (/LAUNCH=1, windows_installer.iss)."""
    how = how or kind()
    if how == "windows-installer":
        return [path, "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/LAUNCH=1"], True
    if how == "mac":
        return ["open", path], True  # (Installer asks for the password and installs)
    if how == "deb":
        return ["xdg-open", path], False  # (the software installer)
    return None, False  # (a single file: replaced by replace_file)


def replace_file(new, current):
    """The one-file app (Windows .exe, AppImage) replaced by the downloaded one: the old file
    is kept as .old until the next start. Returns the path to start."""
    if sys.platform != "win32":
        os.chmod(new, 0o755)
    old = current + ".old"
    try:
        if os.path.exists(old):
            os.remove(old)
    except OSError:
        pass
    os.replace(current, old)  # (allowed while it runs, on Windows too)
    os.replace(new, current)
    return current
