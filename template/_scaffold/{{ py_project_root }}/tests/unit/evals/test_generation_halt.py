"""run_all halts a sequential batch after N consecutive failed cases.

Fakes only: no network, no API key. The galactus repo carries a twin of this test
under tests/unit/template; this one ships so a rendered project's CI runs it too.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

import pytest

from evals.generation.runner import ProducerOutcome, run_all


@dataclass
class _Case:
    case_id: str
    difficulty: str = "easy"
    prompt: str = "p"


class _Producer:
    """Fails for the 1-based call numbers in `fail_on`."""

    def __init__(self, fail_on: set[int]) -> None:
        self.fail_on, self.calls = fail_on, 0

    async def __call__(self, _case: Any, _contract: Any, _provider: Any) -> ProducerOutcome:
        self.calls += 1
        await asyncio.sleep(0)
        if self.calls in self.fail_on:
            raise ConnectionError("provider down")
        return ProducerOutcome(
            output={"a": "b"},
            first_pass_valid=True,
            repair_attempts=0,
            used_fallback=False,
            grounding_texts=[],
        )


def _run(n: int, producer: _Producer, **kw: Any):
    cases = [_Case(f"c{i}") for i in range(n)]
    results = asyncio.run(
        run_all(
            cases,
            contract_for=lambda c: None,
            produce=producer,
            validate=lambda o, c: True,
            is_grounded=lambda o, t: True,
            **kw,
        )
    )
    return cases, results


def test_sequential_halts_after_three_consecutive_failures() -> None:
    producer = _Producer({1, 2, 3})
    cases, results = _run(5, producer)
    assert producer.calls == 3  # the spend actually saved
    assert [r.case_id for r in results] == [c.case_id for c in cases]
    assert [(r.error or "").startswith("skipped:") for r in results] == [False] * 3 + [True] * 2
    assert all(r.error for r in results)


def test_halt_needs_a_streak_not_a_total() -> None:
    producer = _Producer({1, 2, 4, 5})
    _, results = _run(5, producer)
    assert producer.calls == 5
    assert not any((r.error or "").startswith("skipped:") for r in results)


def test_non_positive_limit_is_rejected() -> None:
    with pytest.raises(ValueError):
        _run(2, _Producer(set()), max_consecutive_failures=0)
