"""Path setup. Appended, not inserted, so another run's modules keep priority."""

from __future__ import annotations

import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.append(str(_SRC))
