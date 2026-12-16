"""Module entrypoint for `python -m qeval`."""

import sys

from qeval.cli import main

if __name__ == "__main__":
    sys.exit(main())
