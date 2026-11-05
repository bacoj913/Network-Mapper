"""Build the app on this computer: the same steps as the GitHub build (.github/workflows/build.yml).

    python3 packaging/build.py            (macOS, Linux)
    py -3 packaging\\build.py              (Windows)

In VS Code: Terminal → Run Build Task (⇧⌘B / Ctrl+Shift+B).

1. Makes .venv if it is missing, and installs requirements.txt, PyInstaller and Pillow in it.
2. Runs the unit tests (--skip-tests to leave them out).
3. Builds with packaging/network_mapper.spec.
4. Opens the built app on the demo network for a few seconds, to check that it starts.
5. Packages it: dist/NetworkMapper-macOS-<arch>.dmg on macOS, dist/NetworkMapper-Windows.exe on
   Windows.

Uses only the standard library. Started with an older Python (macOS's built-in python3 is
3.9), it finds Python 3.10 or newer on this computer (python3.13 … python3.10, Homebrew,
python.org) and runs itself with that.
"""

import argparse
import glob
import os
import platform
import shutil
import subprocess
import sys
import time

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
VENV = os.path.join(ROOT, ".venv")
WINDOWS = sys.platform.startswith("win")
MAC = sys.platform == "darwin"
PYINSTALLER = "pyinstaller==6.22.3"


def step(text):
    print("\n== %s" % text, flush=True)


def run(*command, **kw):
    """Run a command in the project folder; stop the build if it fails."""
    print("$ " + " ".join(str(c) for c in command), flush=True)
    result = subprocess.run([str(c) for c in command], cwd=ROOT, **kw)
    if result.returncode:
        sys.exit("Build stopped: the step above failed (exit code %d)." % result.returncode)


MINIMUM = (3, 10)


def version_of(python):
    """A Python's (major, minor), or None if it does not run."""
    try:
        out = subprocess.run([python, "-c", "import sys; print(*sys.version_info[:2])"],
                             capture_output=True, text=True, timeout=20).stdout.split()
        return int(out[0]), int(out[1])
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return None


def newer_python():
    """The newest Python 3.10 or later on this computer, or None."""
    names = ["python3.%d" % n for n in range(14, 9, -1)]
    found = [shutil.which(n) for n in names]
    if WINDOWS:
        found.append(shutil.which("py"))
    found += sorted(glob.glob("/opt/homebrew/bin/python3.1*") +
                    glob.glob("/usr/local/bin/python3.1*") +
                    glob.glob("/Library/Frameworks/Python.framework/Versions/3.1*/bin/python3"),
                    reverse=True)
    best = None
    for python in dict.fromkeys(p for p in found if p):
        version = version_of(python)
        if version and version >= MINIMUM and (best is None or version > best[0]):
            best = (version, python)
    return best[1] if best else None


def venv_python():
    return os.path.join(VENV, "Scripts", "python.exe") if WINDOWS else \
        os.path.join(VENV, "bin", "python")


def main():
    parser = argparse.ArgumentParser(description="Build Network Mapper on this computer.")
    parser.add_argument("--skip-tests", action="store_true", help="do not run the unit tests")
    parser.add_argument("--no-check", action="store_true",
                        help="do not open the built app to check that it starts")
    args = parser.parse_args()
    if sys.version_info < MINIMUM:
        python = newer_python()
        if not python:
            sys.exit("Build stopped: Python 3.10 or newer is needed, and this computer has only "
                     "%s. Install it from https://www.python.org/downloads/ (or `brew install "
                     "python@3.12`), then run the build again." % platform.python_version())
        print("Python %s is too old; using %s." % (platform.python_version(), python), flush=True)
        sys.exit(subprocess.run([python, os.path.abspath(__file__)] + sys.argv[1:]).returncode)
    started = time.time()

    step("Python environment (.venv)")
    python = venv_python()
    if os.path.exists(python) and (version_of(python) or (0, 0)) < MINIMUM:
        print("Removing .venv: it was made with an older Python.", flush=True)
        shutil.rmtree(VENV)
    if not os.path.exists(python):
        run(sys.executable, "-m", "venv", VENV)
    run(python, "-m", "pip", "install", "--upgrade", "pip")
    run(python, "-m", "pip", "install", PYINSTALLER, "pillow", "-r", "requirements.txt")

    if not args.skip_tests:
        step("Unit tests")
        run(python, "-m", "unittest", "discover", "-s", "tests",
            env=dict(os.environ, QT_QPA_PLATFORM="offscreen"))

    step("Build")
    run(python, "-m", "PyInstaller", "--noconfirm", os.path.join("packaging",
                                                                 "network_mapper.spec"))
    if MAC:
        app = os.path.join(ROOT, "dist", "Network Mapper.app")
        binary = os.path.join(app, "Contents", "MacOS", "Network Mapper")
    elif WINDOWS:
        app = binary = os.path.join(ROOT, "dist", "NetworkMapper.exe")
    else:
        app = binary = os.path.join(ROOT, "dist", "NetworkMapper")

    if not args.no_check:
        step("Check: open the built app on the demo network")
        run(binary, "--demo", "--quit-after", "6")

    step("Package")
    if MAC:
        arch = "AppleSilicon" if platform.machine() == "arm64" else "Intel"
        out = os.path.join(ROOT, "dist", "NetworkMapper-macOS-%s.dmg" % arch)
        staging = os.path.join(ROOT, "build", "dmg")
        shutil.rmtree(staging, ignore_errors=True)
        os.makedirs(staging)
        run("cp", "-R", app, staging)
        os.symlink("/Applications", os.path.join(staging, "Applications"))
        for attempt in range(4):  # hdiutil sometimes reports "Resource busy"
            if subprocess.run(["hdiutil", "create", "-volname", "Network Mapper", "-srcfolder",
                               staging, "-ov", "-format", "UDZO", out], cwd=ROOT).returncode == 0:
                break
            if attempt == 3:
                sys.exit("Build stopped: hdiutil could not make the .dmg.")
            time.sleep(5 * (attempt + 1))
    elif WINDOWS:
        out = os.path.join(ROOT, "dist", "NetworkMapper-Windows.exe")
        shutil.copyfile(app, out)
    else:
        out = app

    step("Done in %d s" % (time.time() - started))
    print("App:     %s" % app)
    print("Package: %s" % out)


if __name__ == "__main__":
    main()
