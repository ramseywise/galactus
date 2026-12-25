"""Repeated trials of one agent case: spread across trials, and cost per trial.

A case run once says little about an agent whose output varies. ``run_trials`` runs the case
``n_trials`` times with seeds ``base_seed + index``, ``summarize`` turns the outcomes into a pass
rate with a Wilson 95% interval, the distinct trajectories seen, and min / median / max cost, and
``format_trial_report`` writes them as markdown.

Rules this module keeps (each has a test):

- Cost is computed in code from token counts and a ``PriceTable`` the caller passes. There is no
  default price: a price the template invented would read as a provider price. Missing token
  counts give cost ``None``, counted in ``n_cost_unknown`` and never summed as zero.
- A trial that raised, or whose trace had holes, is an error. Errors are counted, not scored: they
  are out of the pass-rate denominator (``n_scored = n_trials - n_errors``), and with no scored
  trial the rate is ``None`` and the report says "no result".
- ``run_trials`` takes a required ceiling (``max_trials``) and refuses to go above it, so a live
  provider cannot be looped without a stated bound. A scripted run spends nothing.

Stdlib only; no import from the rest of the eval tree.
"""

from __future__ import annotations

import inspect
import math
import statistics
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass

from .trajectory import ToolCall

WILSON_Z = 1.96  # 95% two-sided


@dataclass(frozen=True)
class Usage:
    """Token counts for one trial; ``None`` where the provider did not report them."""

    tokens_in: int | None
    tokens_out: int | None


@dataclass(frozen=True)
class PriceTable:
    """USD per million tokens. No default instance: the caller states the price and its label."""

    input_per_mtok: float
    output_per_mtok: float
    label: str


def trial_cost(usage: Usage | None, price: PriceTable) -> float | None:
    """USD for one trial, computed here from counts. ``None`` when either count is unknown."""
    if usage is None or usage.tokens_in is None or usage.tokens_out is None:
        return None
    return (
        usage.tokens_in * price.input_per_mtok + usage.tokens_out * price.output_per_mtok
    ) / 1_000_000


@dataclass(frozen=True)
class TrialOutcome:
    """One trial. ``error`` set means the trial is not scored (it neither passed nor failed)."""

    passed: bool
    calls: tuple[ToolCall, ...]
    usage: Usage | None
    error: str | None = None


RunTrial = Callable[[int, int], "TrialOutcome | Awaitable[TrialOutcome]"]


async def run_trials(
    case_id: str,
    run_trial: RunTrial,
    *,
    n_trials: int,
    max_trials: int,
    base_seed: int = 0,
) -> list[TrialOutcome]:
    """Run ``run_trial(index, seed)`` ``n_trials`` times in sequence, ``seed = base_seed + index``.

    Sequential on purpose: a live trial spends. An exception in one trial becomes an errored
    outcome (type name only, never the message) and the rest still run.
    """
    if n_trials < 1:
        raise ValueError(f"{case_id}: n_trials must be at least 1, got {n_trials}")
    if n_trials > max_trials:
        raise ValueError(
            f"{case_id}: n_trials {n_trials} is above the ceiling max_trials={max_trials}"
        )
    out: list[TrialOutcome] = []
    for index in range(n_trials):
        try:
            result = run_trial(index, base_seed + index)
            if inspect.isawaitable(result):
                result = await result
            out.append(result)
        except Exception as exc:  # a dead trial must not end the case
            out.append(TrialOutcome(False, (), None, error=type(exc).__name__))
    return out


def wilson_interval(passed: int, n: int, z: float = WILSON_Z) -> tuple[float, float]:
    """Wilson score interval for ``passed`` of ``n``; needs ``n >= 1``."""
    if n < 1:
        raise ValueError("wilson_interval needs n >= 1")
    p = passed / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


@dataclass(frozen=True)
class TrialSummary:
    case_id: str
    n_trials: int
    n_errors: int
    n_scored: int
    n_passed: int
    pass_rate: float | None  # None when n_scored == 0: no result, not 0%
    wilson_low: float | None
    wilson_high: float | None
    pass_at_k: bool | None  # any scored trial passed; None when nothing was scored
    all_passed: bool | None
    distinct_trajectories: int
    cost_per_trial: tuple[float, ...]  # known costs of scored trials, in trial order
    n_cost_unknown: int
    cost_min: float | None
    cost_median: float | None
    cost_max: float | None
    cost_per_pass: float | None  # known cost of scored trials / passes; None with no pass


def summarize(case_id: str, outcomes: Sequence[TrialOutcome], price: PriceTable) -> TrialSummary:
    scored = [o for o in outcomes if o.error is None]
    n_errors = len(outcomes) - len(scored)
    n_passed = sum(1 for o in scored if o.passed)
    costs: list[float] = []
    unknown = 0
    for o in scored:
        c = trial_cost(o.usage, price)
        if c is None:
            unknown += 1
        else:
            costs.append(c)
    n_scored = len(scored)
    low = high = rate = None
    if n_scored:
        low, high = wilson_interval(n_passed, n_scored)
        rate = n_passed / n_scored
    return TrialSummary(
        case_id=case_id,
        n_trials=len(outcomes),
        n_errors=n_errors,
        n_scored=n_scored,
        n_passed=n_passed,
        pass_rate=rate,
        wilson_low=low,
        wilson_high=high,
        pass_at_k=(n_passed > 0) if n_scored else None,
        all_passed=(n_passed == n_scored) if n_scored else None,
        distinct_trajectories=len({tuple(c.name for c in o.calls) for o in scored}),
        cost_per_trial=tuple(costs),
        n_cost_unknown=unknown,
        cost_min=min(costs) if costs else None,
        cost_median=statistics.median(costs) if costs else None,
        cost_max=max(costs) if costs else None,
        cost_per_pass=(sum(costs) / n_passed) if costs and n_passed else None,
    )


def report_ok(summaries: Sequence[TrialSummary]) -> bool:
    """True when every case has trials scored and none errored (the CLI exits non-zero if not)."""
    return bool(summaries) and all(s.n_errors == 0 and s.n_scored > 0 for s in summaries)


def _f(x: float | None, places: int = 3) -> str:
    return "no result" if x is None else f"{x:.{places}f}"


def _cost(x: float | None) -> str:
    return "unknown" if x is None else f"{x:.6f}"


def format_trial_report(summaries: Sequence[TrialSummary], price: PriceTable, *, note: str) -> str:
    """Markdown with three sections: trajectory match, repeated-trial spread, cost per trial.

    ``note`` is the caller's statement of what the numbers are (for example "scripted model: the
    spread shows the loop works, not how a live model behaves"); this module makes no claim.
    """
    lines = [f"> {note}", ""]
    lines += [
        "## Trajectory match",
        "",
        "| case | scored | errors | passed | distinct trajectories |",
        "|---|---|---|---|---|",
    ]
    for s in summaries:
        lines.append(
            f"| {s.case_id} | {s.n_scored} of {s.n_trials} | {s.n_errors} | {s.n_passed} "
            f"| {s.distinct_trajectories} |"
        )
    lines += [
        "",
        "## Repeated-trial spread",
        "",
        "| case | pass rate | Wilson 95% low | Wilson 95% high | any pass | all pass |",
        "|---|---|---|---|---|---|",
    ]
    for s in summaries:
        lines.append(
            f"| {s.case_id} | {_f(s.pass_rate)} | {_f(s.wilson_low)} | {_f(s.wilson_high)} "
            f"| {_yn(s.pass_at_k)} | {_yn(s.all_passed)} |"
        )
    lines += [
        "",
        f"## Cost per trial (price: {price.label}; "
        f"{price.input_per_mtok} in / {price.output_per_mtok} out USD per Mtok)",
        "",
        "| case | min | median | max | per pass | trials with unknown cost |",
        "|---|---|---|---|---|---|",
    ]
    for s in summaries:
        lines.append(
            f"| {s.case_id} | {_cost(s.cost_min)} | {_cost(s.cost_median)} | {_cost(s.cost_max)} "
            f"| {_cost(s.cost_per_pass)} | {s.n_cost_unknown} |"
        )
    if any(s.n_errors for s in summaries):
        lines += ["", "Errored trials are counted, not scored; a rate over them would be false."]
    return "\n".join(lines) + "\n"


def _yn(x: bool | None) -> str:
    return "no result" if x is None else ("yes" if x else "no")
