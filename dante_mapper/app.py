"""The entry point of the packaged application (Network Mapper.app / NetworkMapper.exe).

Opened without options, it shows the application window; with options, it behaves as
`python -m dante_mapper` does (see cli.py). On macOS the window itself requests the
administrator password that Milan / AVB discovery requires (see engine.start_mac_helper).
"""

import sys

from . import cli


def main():
    """Run the application with its command line (see cli.main) and return the exit code."""
    if sys.stderr is None:  # (no console: errors to the log file; sys.stdout stays None,
        sys.stderr = cli.LogStream()  # which tells the app it has no console)
    # Some macOS versions add -psn_... when an application is opened from the Finder.
    return cli.main([a for a in sys.argv[1:] if not a.startswith("-psn_")])


if __name__ == "__main__":
    sys.exit(main())
