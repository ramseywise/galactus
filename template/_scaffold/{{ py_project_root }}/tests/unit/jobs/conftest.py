"""Make `import jobs` work in a render and from the repo root.

In a rendered project the AI source root is on pytest's pythonpath, so the import
resolves. From the repo root it does not, so the package directory is loaded from
the template path with its submodule search path set, which lets the relative
imports inside it work. Only this file differs between the two settings; in a
render the template path does not exist and a broken import raises.
"""

from __future__ import annotations

import importlib.util
import random
import sys
from pathlib import Path

import pytest


def _ensure_jobs() -> None:
    try:
        import jobs  # noqa: F401

        return
    except ImportError:
        pass
    # In the template tree the source root is an unrendered directory name; find it by
    # its jobs package and not by name, so this file holds no template variable.
    pkg_dir = next(Path(__file__).resolve().parents[3].glob("*/jobs/__init__.py")).parent
    spec = importlib.util.spec_from_file_location(
        "jobs", pkg_dir / "__init__.py", submodule_search_locations=[str(pkg_dir)]
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["jobs"] = module
    spec.loader.exec_module(module)


_ensure_jobs()


class FakeClock:
    def __init__(self, t: float = 1000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t

    def advance(self, s: float) -> None:
        self.t += s


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def rng() -> random.Random:
    return random.Random(7)
