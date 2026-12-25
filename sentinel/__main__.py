"""Allow running SENTINEL via `python3 -m sentinel`."""

import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
