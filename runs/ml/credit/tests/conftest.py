"""Path setup. Appended, not inserted: fraud's tests import their own bare `run`.

The run script itself is loaded by file path for the same reason. Fixtures are synthetic;
no real row enters a test file.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.append(str(_SRC))


@pytest.fixture
def raw():
    import credit_synthetic

    return credit_synthetic.raw_frame(7)


@pytest.fixture
def credit_run(monkeypatch):
    """`src/run.py` under a unique module name, with `sys.path` restored afterwards."""
    monkeypatch.setattr(sys, "path", list(sys.path))
    spec = importlib.util.spec_from_file_location("credit_run_script", _SRC / "run.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
