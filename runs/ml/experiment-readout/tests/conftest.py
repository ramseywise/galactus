"""Path setup. Appended, not inserted. The run script is loaded by file path under a unique
module name so its bare imports do not collide with another run's `run`."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.append(str(_SRC))


@pytest.fixture(scope="session")
def readout_run():
    spec = importlib.util.spec_from_file_location("experiment_readout_run", _SRC / "run.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
