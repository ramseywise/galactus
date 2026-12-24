"""``PYTHONPATH=src uv run python -m prototyper ...`` (the package is not installed)."""

import sys

from prototyper.cli import main

sys.exit(main())
