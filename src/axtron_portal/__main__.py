"""Allow running `python -m axtron_portal`."""

import sys

from axtron_portal.cli import main

if __name__ == "__main__":
    sys.exit(main())
