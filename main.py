"""Run Network Mapper from the source code: python main.py [options], the same as
python -m dante_mapper. Qt Creator runs this file (pyproject.toml)."""

import sys

from dante_mapper.cli import main

if __name__ == "__main__":
    sys.exit(main())
