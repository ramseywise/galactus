"""``PYTHONPATH=src uv run python -m prototyper.evalkit [--out PATH] [--compare PATH]``."""

import sys

from prototyper.evalkit.run import main

sys.exit(main())
