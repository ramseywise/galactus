"""Keep `tests/learning` from breaking a plain `uv run pytest` where the group is absent.

`tests/learning` is in `testpaths`, but `google-adk` and `langgraph` live in the `learning`
dependency group, which the default sync does not install; collecting these files there is an
ImportError, and a marker deselect (`-m 'not learning'`) happens only after collection.
So: when the default marker expression excludes `learning` and a framework is missing,
skip collecting. `make test-learning` installs the group and passes `-m learning`, so a
missing framework there still fails loudly.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_FRAMEWORKS = ("google.adk", "mcp", "langgraph")


def _missing() -> bool:
    for name in _FRAMEWORKS:
        try:
            if importlib.util.find_spec(name) is None:
                return True
        except ModuleNotFoundError:
            return True
    return False


def pytest_ignore_collect(collection_path: Path, config: pytest.Config) -> bool | None:
    markexpr = config.getoption("markexpr") or ""
    if "not learning" in markexpr and _missing():
        return True
    return None
