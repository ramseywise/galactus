"""run_all's concurrency limit (Semaphore + TaskGroup) and the Batches API wrapper.

Fakes only: no network, no API key.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

import pytest

from evals.generation.batch import (
    BatchNotReadyError,
    BatchRequest,
    collect_batch,
    submit_batch,
)
from evals.generation.runner import ProducerOutcome, run_all


@dataclass
class _Case:
    case_id: str
    difficulty: str = "easy"
    prompt: str = "p"


def _cases(n: int) -> list[_Case]:
    return [_Case(case_id=f"c{i}") for i in range(n)]


def _outcome() -> ProducerOutcome:
    return ProducerOutcome(
        output={"a": "b"},
        first_pass_valid=True,
        repair_attempts=0,
        used_fallback=False,
        grounding_texts=[],
    )


class _Flight:
    """Counts in-flight produce() calls and remembers the peak and start order."""

    def __init__(self) -> None:
        self.current = 0
        self.peak = 0
        self.started: list[str] = []

    async def produce(self, case: _Case, _contract: Any, _provider: Any) -> ProducerOutcome:
        self.started.append(case.case_id)
        self.current += 1
        self.peak = max(self.peak, self.current)
        await asyncio.sleep(0.01)
        self.current -= 1
        return _outcome()


async def _run(cases: list[_Case], flight: _Flight, **kwargs: Any):
    return await run_all(
        cases,
        contract_for=lambda _c: None,
        produce=flight.produce,
        validate=lambda _o, _c: True,
        is_grounded=lambda _o, _t: True,
        **kwargs,
    )


@pytest.mark.asyncio
async def test_concurrency_limit_two_peaks_at_exactly_two() -> None:
    flight = _Flight()
    results = await _run(_cases(6), flight, max_concurrency=2)
    assert flight.peak == 2
    assert [r.case_id for r in results] == [f"c{i}" for i in range(6)], "input order kept"


@pytest.mark.asyncio
async def test_concurrency_default_is_sequential() -> None:
    flight = _Flight()
    results = await _run(_cases(4), flight)
    assert flight.peak == 1
    assert [r.case_id for r in results] == [f"c{i}" for i in range(4)]


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [0, -1])
async def test_concurrency_below_one_raises(bad: int) -> None:
    with pytest.raises(ValueError, match="max_concurrency"):
        await _run(_cases(2), _Flight(), max_concurrency=bad)


@pytest.mark.asyncio
async def test_concurrency_raising_producer_is_scored_not_fatal() -> None:
    flight = _Flight()

    async def produce(case: _Case, contract: Any, provider: Any) -> ProducerOutcome:
        if case.case_id == "c1":
            raise RuntimeError("producer died")
        return await flight.produce(case, contract, provider)

    results = await run_all(
        _cases(4),
        contract_for=lambda _c: None,
        produce=produce,
        validate=lambda _o, _c: True,
        is_grounded=lambda _o, _t: True,
        max_concurrency=2,
    )

    assert len(results) == 4
    assert results[1].error is not None
    assert "producer died" in results[1].error
    assert results[0].error is None


@pytest.mark.asyncio
async def test_concurrent_grader_error_cancels_siblings() -> None:
    flight = _Flight()

    def validate(_output: Any, _contract: Any) -> bool:
        raise ValueError("grader bug")

    with pytest.raises(ValueError, match="grader bug"):
        await run_all(
            _cases(6),
            contract_for=lambda _c: None,
            produce=flight.produce,
            validate=validate,
            is_grounded=lambda _o, _t: True,
            max_concurrency=2,
        )

    assert flight.started == ["c0", "c1"], "no case may start after the failure"


class _SharedProvider:
    def __init__(self) -> None:
        self.calls = 0


@pytest.mark.asyncio
async def test_concurrent_run_llm_calls_not_misattributed() -> None:
    async def produce(case: _Case, contract: Any, provider: _SharedProvider) -> ProducerOutcome:
        provider.calls += 1
        await asyncio.sleep(0.01)
        return _outcome()

    async def go(limit: int):
        return await run_all(
            _cases(3),
            contract_for=lambda _c: None,
            produce=produce,
            validate=lambda _o, _c: True,
            is_grounded=lambda _o, _t: True,
            provider=_SharedProvider(),
            max_concurrency=limit,
        )

    assert [r.llm_calls for r in await go(2)] == [None, None, None]
    assert [r.llm_calls for r in await go(1)] == [1, 1, 1]


# --- batch -----------------------------------------------------------------------


class _FakeBatches:
    def __init__(self, status: str = "ended", items: list[Any] | None = None) -> None:
        self.status = status
        self.items = items or []
        self.created: list[Any] = []
        self.retrieved: list[str] = []
        self.resulted: list[str] = []

    def create(self, *, requests: list[dict]) -> SimpleNamespace:
        self.created = requests
        return SimpleNamespace(id="batch_1")

    def retrieve(self, message_batch_id: str) -> SimpleNamespace:
        self.retrieved.append(message_batch_id)
        return SimpleNamespace(processing_status=self.status)

    def results(self, message_batch_id: str) -> list[Any]:
        self.resulted.append(message_batch_id)
        return self.items


def _client(batches: _FakeBatches) -> SimpleNamespace:
    return SimpleNamespace(messages=SimpleNamespace(batches=batches))


def _ok(custom_id: str, text: str) -> SimpleNamespace:
    message = SimpleNamespace(content=[SimpleNamespace(type="text", text=text)])
    return SimpleNamespace(
        custom_id=custom_id, result=SimpleNamespace(type="succeeded", message=message)
    )


def test_submit_batch_returns_id_and_sends_custom_ids() -> None:
    batches = _FakeBatches()
    batch_id = submit_batch(
        _client(batches), [BatchRequest("a", {"model": "m"}), BatchRequest("b", {"model": "m"})]
    )
    assert batch_id == "batch_1"
    assert [r["custom_id"] for r in batches.created] == ["a", "b"]
    assert batches.created[0]["params"] == {"model": "m"}


def test_submit_batch_rejects_duplicate_custom_ids() -> None:
    with pytest.raises(ValueError, match="unique"):
        submit_batch(_client(_FakeBatches()), [BatchRequest("a", {}), BatchRequest("a", {})])


def test_collect_batch_keys_out_of_order_results_by_custom_id() -> None:
    batches = _FakeBatches(items=[_ok("b", "second"), _ok("a", "first")])
    outcomes = collect_batch(_client(batches), "batch_1")
    assert outcomes["a"].text == "first"
    assert outcomes["b"].text == "second"


def test_collect_batch_not_ended_raises() -> None:
    with pytest.raises(BatchNotReadyError):
        collect_batch(_client(_FakeBatches(status="in_progress")), "batch_1")


def test_collect_batch_reports_an_errored_item_without_raising() -> None:
    errored = SimpleNamespace(custom_id="x", result=SimpleNamespace(type="errored"))
    outcomes = collect_batch(_client(_FakeBatches(items=[errored, _ok("y", "fine")])), "batch_1")
    assert outcomes["x"].type == "errored"
    assert outcomes["x"].text == ""
    assert outcomes["y"].type == "succeeded"


def test_collect_batch_passes_batch_id() -> None:
    batches = _FakeBatches(items=[_ok("a", "t")])
    collect_batch(_client(batches), "batch_42")
    assert batches.retrieved == ["batch_42"]
    assert batches.resulted == ["batch_42"]


@pytest.mark.asyncio
async def test_concurrent_secondary_failures_are_noted_not_lost() -> None:
    barrier = asyncio.Barrier(2)

    async def produce(_case: _Case, _contract: Any, _provider: Any) -> ProducerOutcome:
        await barrier.wait()  # both slots leave together, so both graders run
        return _outcome()

    def validate(_output: Any, _contract: Any) -> bool:
        raise ValueError("grader bug")

    with pytest.raises(ValueError, match="grader bug") as info:
        await run_all(
            _cases(2),
            contract_for=lambda _c: None,
            produce=produce,
            validate=validate,
            is_grounded=lambda _o, _t: True,
            max_concurrency=2,
        )
    notes = getattr(info.value, "__notes__", [])
    assert any("also failed: ValueError: grader bug" in note for note in notes)
