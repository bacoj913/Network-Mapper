#!/bin/sh
# Make .venv with Python 3.10 or newer and install requirements.txt in it (macOS, Linux).
# macOS's own python3 is 3.9, too old for Qt 6.12: the newest python3.1x found is used
# (Homebrew, python.org), and a .venv made with an older Python is made again.
set -e
cd "$(dirname "$0")/.."
new_enough() { "$1" -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; }
PY=""
for p in python3.14 python3.13 python3.12 python3.11 python3.10 \
         /opt/homebrew/bin/python3 /usr/local/bin/python3 \
         /Library/Frameworks/Python.framework/Versions/Current/bin/python3 python3; do
    if command -v "$p" >/dev/null 2>&1 && new_enough "$p"; then PY="$p"; break; fi
done
if [ -z "$PY" ]; then
    echo "Python 3.10 or newer is needed. Install it from https://www.python.org/downloads/"
    echo "(or: brew install python@3.13), then run this task again."
    exit 1
fi
if [ -x .venv/bin/python ] && ! new_enough .venv/bin/python; then
    echo "Removing .venv: it was made with $(.venv/bin/python --version 2>&1)."
    rm -rf .venv
fi
# A .venv made in another folder (the project moved or renamed, or .venv copied): its Python
# or its tools (pip, pyside6-designer) point to the old folder. Made again here.
if [ -d .venv ]; then
    if ! .venv/bin/python -c '' 2>/dev/null; then
        echo "Removing .venv: its Python no longer runs (the folder was moved or renamed)."
        rm -rf .venv
    else
        # (every tool in .venv/bin: pip may have been updated here since, rewriting only its
        # own; pyside6-designer and the others still point to the old folder)
        for tool in .venv/bin/*; do
            if [ -f "$tool" ] && grep -qF "/.venv/bin/python" "$tool" 2>/dev/null && \
                    ! grep -qF "$(pwd)/.venv/bin/python" "$tool"; then
                echo "Removing .venv: $(basename "$tool") points to another folder."
                rm -rf .venv
                break
            fi
        done
    fi
fi
[ -x .venv/bin/python ] || "$PY" -m venv .venv
echo "Using $(.venv/bin/python --version)"
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install --only-binary=cryptography,bcrypt,pynacl -r requirements.txt
