"""Build the app on this computer: the same steps as the GitHub build (.github/workflows/build.yml).

    python3 packaging/build.py            (macOS, Linux)
    py -3 packaging\\build.py              (Windows)

In VS Code: Terminal → Run Build Task (⇧⌘B / Ctrl+Shift+B).

1. Makes .venv if it is missing, and installs requirements.txt, PyInstaller and Pillow in it,
   and the native core (rust/nm_core) when Rust (cargo) is installed.
2. Runs the unit tests (--skip-tests to leave them out).
3. Builds with packaging/network_mapper.spec.
4. Opens the built app on the demo network for a few seconds, to check that it starts.
5. Packages it: dist/NetworkMapper-macOS-<arch>.dmg on macOS, dist/NetworkMapper-Windows.exe on
   Windows.

Uses only the standard library, so it runs with any Python 3.10 or newer.
"""

import argparse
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


def venv_python():
    return os.path.join(VENV, "Scripts", "python.exe") if WINDOWS else \
        os.path.join(VENV, "bin", "python")


def native_core(python):
    """Build and install the native core (rust/nm_core). Without Rust it is left out, and the
    app uses the Python versions of its parts."""
    step("Native core (rust/nm_core)")
    if not shutil.which("cargo"):
        print("Rust (cargo) is not installed: the native core is left out "
              "(https://rustup.rs to add it).")
        return
    run(python, "-m", "pip", "install", "maturin>=1.5,<2")
    run(python, "-m", "pip", "install", "--force-reinstall", "--no-deps",
        os.path.join("rust", "nm_core"))


def main():
    parser = argparse.ArgumentParser(description="Build Network Mapper on this computer.")
    parser.add_argument("--skip-tests", action="store_true", help="do not run the unit tests")
    parser.add_argument("--no-check", action="store_true",
                        help="do not open the built app to check that it starts")
    args = parser.parse_args()
    if sys.version_info < (3, 10):
        sys.exit("Python 3.10 or newer is needed (this is %s)." % platform.python_version())
    started = time.time()

    step("Python environment (.venv)")
    python = venv_python()
    if not os.path.exists(python):
        run(sys.executable, "-m", "venv", VENV)
    run(python, "-m", "pip", "install", "--upgrade", "pip")
    # The encryption packages only ready-made (as the GitHub build): see build.yml.
    run(python, "-m", "pip", "install", "--only-binary=cryptography,bcrypt,pynacl",
        PYINSTALLER, "pillow", "-r", "requirements.txt")
    native_core(python)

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
