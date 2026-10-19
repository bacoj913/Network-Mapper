"""The entry point of the packaged app (Network Mapper.app / NetworkMapper.exe).

Opened normally it shows the app window; with options it does what `python -m dante_mapper`
does with them (see cli.py). On macOS the window asks for the administrator password itself,
for AVB / Milan discovery (see engine.start_mac_helper).
"""

import sys

from . import cli


def main():
    """Run the app with the command line it was given (see cli.main). Returns the exit code."""
    # macOS adds -psn_... when an app is opened from the Finder on some versions.
    return cli.main([a for a in sys.argv[1:] if not a.startswith("-psn_")])


if __name__ == "__main__":
    sys.exit(main())
