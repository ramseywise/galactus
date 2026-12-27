"""Item 9 of #77: a batch halts after N consecutive provider failures.

The scaffold's ``evals`` package cannot be imported from the galactus root (the
directory is ``{{ eval_root }}`` and the root already has an unrelated
``evals/``), so the generation package is loaded by path under a private name.
Fake producer only: no network, no API key.
"""

from __future__ import annotations

import asyncio
import importlib.util
import sys
import types
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

GEN_DIR = (
    Path(__file__).resolve().parents[3]
    / "template/_scaffold/{{ py_project_root }}/{{ eval_root }}/generation"
)
PKG = "_scaffold_generation"


@pytest.fixture
def runner(monkeypatch):
    pkg = types.ModuleType(PKG)
    pkg.__path__ = [str(GEN_DIR)]
    monkeypatch.setitem(sys.modules, PKG, pkg)
    for name in ("ports", "results", "runner"):
        monkeypatch.delitem(sys.modules, f"{PKG}.{name}", raising=False)
    mods = {}
    for name in ("ports", "results", "runner"):
        spec = importlib.util.spec_from_file_location(f"{PKG}.{name}", GEN_DIR / f"{name}.py")
        mod = importlib.util.module_from_spec(spec)
        monkeypatch.setitem(sys.modules, f"{PKG}.{name}", mod)
        spec.loader.exec_module(mod)
        mods[name] = mod
    return mods["runner"]


@dataclass
class _Case:
    case_id: str
    difficulty: str = "easy"
    prompt: str = "p"


class _Producer:
    """Fails for the 1-based call numbers in `fail_on` (or always)."""

    def __init__(self, runner, fail_on: set[int] | None = None, always: bool = False) -> None:
        self.runner, self.fail_on, self.always, self.calls = runner, fail_on or set(), always, 0

    async def __call__(self, _case: Any, _contract: Any, _provider: Any):
        self.calls += 1
        await asyncio.sleep(0)
        if self.always or self.calls in self.fail_on:
            raise ConnectionError("provider down")
        return self.runner.ProducerOutcome(
            output={"a": "b"},
            first_pass_valid=True,
            repair_attempts=0,
            used_fallback=False,
            grounding_texts=[],
        )


def _run(runner, n: int, producer: _Producer, **kw):
    cases = [_Case(f"c{i}") for i in range(n)]
    results = asyncio.run(
        runner.run_all(
            cases,
            contract_for=lambda c: None,
            produce=producer,
            validate=lambda o, c: True,
            is_grounded=lambda o, t: True,
            **kw,
        )
    )
    return cases, results


def test_sequential_halts_after_three_failures(runner):
    producer = _Producer(runner, fail_on={1, 2, 3})
    _, results = _run(runner, 5, producer)
    assert producer.calls == 3  # the spend actually saved
    assert len(results) == 5
    assert [r.case_id for r in results] == [f"c{i}" for i in range(5)]
    assert all(r.error for r in results)
    assert [r.error.startswith("skipped:") for r in results] == [False] * 3 + [True] * 2
    assert "ConnectionError" in results[0].error


def test_halt_needs_a_streak_not_a_total(runner):
    producer = _Producer(runner, fail_on={1, 2, 4, 5})
    _, results = _run(runner, 5, producer)
    assert producer.calls == 5
    assert [bool(r.error) for r in results] == [True, True, False, True, True]
    assert not any((r.error or "").startswith("skipped:") for r in results)


@pytest.mark.parametrize("bad", [0, -1])
def test_bad_limit_raises(runner, bad):
    with pytest.raises(ValueError):
        _run(runner, 2, _Producer(runner), max_consecutive_failures=bad)


def test_custom_limit_is_honoured(runner):
    producer = _Producer(runner, always=True)
    _, results = _run(runner, 5, producer, max_consecutive_failures=1)
    assert producer.calls == 1
    assert len(results) == 5


def test_concurrent_halts_and_keeps_every_row(runner):
    producer = _Producer(runner, always=True)
    cases, results = _run(runner, 20, producer, max_concurrency=4)
    assert len(results) == 20
    assert [r.case_id for r in results] == [c.case_id for c in cases]
    assert producer.calls <= 3 + 3  # streak + cases already in flight
    skipped = [r for r in results if (r.error or "").startswith("skipped:")]
    assert len(skipped) == 20 - producer.calls
    assert all(r.error for r in results)


def test_concurrent_success_is_untouched(runner):
    producer = _Producer(runner)
    _, results = _run(runner, 10, producer, max_concurrency=4)
    assert producer.calls == 10
    assert not any(r.error for r in results)
