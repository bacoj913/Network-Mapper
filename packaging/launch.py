"""What PyInstaller freezes: the packaged app's entry point (see dante_mapper/app.py)."""

import sys

from dante_mapper.app import main

sys.exit(main())
