"""Write pyproject.toml's Qt project section: the files Qt Creator shows and pyside6-project
reads (main.py first: the file Qt Creator runs), with the windows drawn in Qt Designer
(dante_mapper/gui/ui/*.ui).

    python packaging/qt_project.py

Run it after adding or removing a Python file; tests/test_packaging.py checks the list."""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FOLDERS = ("dante_mapper", "tests", "packaging")
LEFT_OUT = {"dante_mapper/build_info.py"}  # (made by the build, not in the repository)

HEADER = '''# The project file for Qt Creator (File > Open File or Project..., then this file)
# and for pyside6-project. Qt Creator runs main.py. The files list is written by
# packaging/qt_project.py (run it after adding or removing a file). The app's requirements
# stay in requirements.txt.

[project]
name = "network-mapper"
version = "%s"
description = "Maps Dante, AVB and intercom networks: devices, switches, flows and clocks"
requires-python = ">=3.10"

[tool.pyside6-project]
files = [
'''


def files(root=ROOT):
    """The project's Python files, main.py first, then by folder and name."""
    out = []
    for folder in FOLDERS:
        for path, dirs, names in os.walk(os.path.join(root, folder)):
            dirs[:] = sorted(d for d in dirs if d != "__pycache__" and not d.startswith("."))
            for name in sorted(names):
                if name.endswith((".py", ".ui")) and not name.startswith("ui_"):
                    rel = os.path.relpath(os.path.join(path, name), root).replace(os.sep, "/")
                    if rel not in LEFT_OUT:
                        out.append(rel)
    return ["main.py"] + sorted(out)


def version(root=ROOT):
    with open(os.path.join(root, "dante_mapper", "__init__.py"), encoding="utf-8") as f:
        for line in f:
            if line.startswith("__version__"):
                return line.split("=", 1)[1].strip().strip("\"'")
    return "0"


def text(root=ROOT):
    return HEADER % version(root) + "".join('    "%s",\n' % f for f in files(root)) + "]\n"


def main():
    with open(os.path.join(ROOT, "pyproject.toml"), "w", encoding="utf-8", newline="\n") as f:
        f.write(text())
    print("Wrote pyproject.toml (%d files)." % len(files()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
