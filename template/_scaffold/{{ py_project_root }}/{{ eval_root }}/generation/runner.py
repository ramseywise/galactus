"""The runner seam — drives generate -> validate against three injected callables.

`run_case` knows nothing about a domain's contract type, its producer, or its
validator: it takes them as callables and scores whatever they return. A
consumer wires its own `contract_for`/`produce`/`validate` and gets
`CaseResult` rows and the four metrics for free.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from typing import Any, Protocol

from .ports import LLM
from .results import CaseResult

log = logging.getLogger(__name__)

# A provider outage fails every case the same way; after this many failed cases in
# a row the rest of the batch would only spend money on more of the same. Any
# exception from the producer counts as a failed case, not only provider errors.
MAX_CONSECUTIVE_FAILURES = 3
SKIPPED_ERROR = "skipped: halted after {n} consecutive failed cases"


class GenerationCase(Protocol):
    """The three attributes the runner needs from a case, regardless of domain."""

    case_id: str
    difficulty: str
    prompt: str


@dataclass
class ProducerOutcome:
    """What a producer returns: the artifact plus the process facts about how
    it was produced.

    Contract pass rate is measured on the FIRST generation, before repair,
    and is not reconstructable afterwards: a run with `repair_attempts == 0`
    could equally be a clean first pass or a run given no repair budget. The
    producer must report these facts explicitly rather than the runner
    inferring them.
    """

    output: dict[str, str]
    first_pass_valid: bool
    repair_attempts: int
    used_fallback: bool
    grounding_texts: list[str]


async def run_case(
    case: GenerationCase,
    *,
    contract_for: Callable[[GenerationCase], Any],
    produce: Callable[[GenerationCase, Any, LLM | None], Awaitable[ProducerOutcome]],
    validate: Callable[[dict[str, str], Any], bool],
    is_grounded: Callable[[dict[str, str], list[str]], bool],
    provider: LLM | None = None,
) -> CaseResult:
    """Run one case end to end and score it.

    A dead producer must not end the run — a bug or a provider failure on one
    case scores that case as `error` and lets the rest of the batch continue.
    """
    contract = contract_for(case)

    # `provider.calls` is cumulative for the provider's lifetime, so a bare read
    # attributes every earlier case's calls to this one when a single provider is
    # shared across a run (the documented run_all(provider=...) path). Record the
    # delta across this case instead; with a fresh provider per case the baseline
    # is 0 and the delta is identical to the old reading.
    calls_before = getattr(provider, "calls", 0)

    try:
        outcome = await produce(case, contract, provider)
    except Exception as exc:  # one dead case must not end the run
        return CaseResult(
            case_id=case.case_id,
            difficulty=case.difficulty,
            first_pass_valid=False,
            repair_attempts=0,
            used_fallback=False,
            grounded=False,
            contract_valid=False,
            llm_calls=getattr(provider, "calls", 0) - calls_before,
            error=f"{type(exc).__name__}: {exc}",
        )

    return CaseResult(
        case_id=case.case_id,
        difficulty=case.difficulty,
        first_pass_valid=outcome.first_pass_valid,
        repair_attempts=outcome.repair_attempts,
        used_fallback=outcome.used_fallback,
        grounded=is_grounded(outcome.output, outcome.grounding_texts),
        contract_valid=validate(outcome.output, contract),
        llm_calls=getattr(provider, "calls", 0) - calls_before,
    )


async def run_all(
    cases: list[GenerationCase],
    *,
    contract_for: Callable[[GenerationCase], Any],
    produce: Callable[[GenerationCase, Any, LLM | None], Awaitable[ProducerOutcome]],
    validate: Callable[[dict[str, str], Any], bool],
    is_grounded: Callable[[dict[str, str], list[str]], bool],
    provider: LLM | None = None,
    max_concurrency: int = 1,
    max_consecutive_failures: int = MAX_CONSECUTIVE_FAILURES,
) -> list[CaseResult]:
    """Run every case; results come back in input order.

    ``max_concurrency=1`` (the default) is sequential: the live path may cost money,
    and a serial run keeps the spend legible and the rate limits comfortable.

    Above 1, cases run under an ``asyncio.Semaphore``: at most that many are in
    flight and the rest wait for a slot, which is the backpressure (callers block
    rather than a queue growing). Cases run in an ``asyncio.TaskGroup``, so a case
    that raises (a producer failure is already scored by ``run_case``; this is a
    contract_for, validate or is_grounded bug) cancels its siblings and the
    exception propagates, as it does sequentially, leaving no orphaned paid calls.

    ``llm_calls`` is recorded as None per case in the concurrent mode: a shared
    provider's cumulative count cannot be attributed to one case when cases overlap.
    Sequential mode is unchanged.

    ``max_concurrency < 1`` raises ``ValueError``: a bad limit must not silently
    become unbounded.

    After ``max_consecutive_failures`` results in a row with ``error`` set (a
    streak, not a total: any success resets it) the batch halts and every case
    not yet started comes back as a row with ``error="skipped: ..."``, so the
    result list always has ``len(cases)`` rows. Concurrent mode counts in
    completion order and cases already in flight finish, so the producer is
    called at most ``max_consecutive_failures + max_concurrency - 1`` times
    after the streak begins. ``< 1`` raises ``ValueError``.
    """
    if max_concurrency < 1:
        raise ValueError(f"max_concurrency must be >= 1, got {max_concurrency}")
    if max_consecutive_failures < 1:
        raise ValueError(f"max_consecutive_failures must be >= 1, got {max_consecutive_failures}")

    def _skipped(case: GenerationCase, llm_calls: int | None) -> CaseResult:
        return CaseResult(
            case_id=case.case_id,
            difficulty=case.difficulty,
            first_pass_valid=False,
            repair_attempts=0,
            used_fallback=False,
            grounded=False,
            contract_valid=False,
            llm_calls=llm_calls,
            error=SKIPPED_ERROR.format(n=max_consecutive_failures),
        )

    async def _one(case: GenerationCase) -> CaseResult:
        return await run_case(
            case,
            contract_for=contract_for,
            produce=produce,
            validate=validate,
            is_grounded=is_grounded,
            provider=provider,
        )

    if max_concurrency == 1:
        results_seq: list[CaseResult] = []
        streak = 0
        for i, case in enumerate(cases):
            result = await _one(case)
            results_seq.append(result)
            streak = streak + 1 if result.error else 0
            if streak >= max_consecutive_failures:
                remaining = cases[i + 1 :]
                results_seq += [_skipped(c, 0) for c in remaining]
                log.warning("eval.halted", extra={"after": i + 1, "skipped": len(remaining)})
                break
        return results_seq

    sem = asyncio.Semaphore(max_concurrency)
    results: list[CaseResult | None] = [None] * len(cases)

    failed = False
    halted = False
    streak = 0

    async def _slot(index: int, case: GenerationCase) -> None:
        nonlocal failed, halted, streak
        async with sem:
            # A slot freed by a failing case is handed to a waiter before the
            # TaskGroup's cancellation lands; do not start a paid call in it.
            if failed:
                return
            # A halted batch still writes a row for this case: results is
            # indexed, and a bare return would leave None, which the final
            # filter drops, so the skipped case would vanish from the report.
            if halted:
                results[index] = _skipped(case, None)
                return
            try:
                result = replace(await _one(case), llm_calls=None)
            except BaseException:
                failed = True
                raise
            results[index] = result
            streak = streak + 1 if result.error else 0
            if streak >= max_consecutive_failures and not halted:
                halted = True
                log.warning("eval.halted", extra={"after": index + 1})

    try:
        async with asyncio.TaskGroup() as group:
            for index, case in enumerate(cases):
                group.create_task(_slot(index, case))
    except ExceptionGroup as group_error:
        # Re-raise the original so callers see the same exception type as sequentially.
        first, *rest = group_error.exceptions
        for other in rest:
            first.add_note(f"also failed: {type(other).__name__}: {other}")
        raise first from None
    return [result for result in results if result is not None]
