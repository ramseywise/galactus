"""Score a policy over seeded episodes: return per episode, pass rate with interval, cost.

``score_policy`` runs ``policy`` through ``run_trials`` (so a policy that raises is an errored
trial and the rest still run, and a ``max_trials`` ceiling applies), builds the ``Episode`` each
trial produced, computes ``episode_return`` from the caller's code check (``success_fn``), and
returns a ``PolicyScore``. Errored trials are counted, not scored; with no scored trial the mean
is ``None`` and the report says "no result". The template claims nothing about what a policy is:
``format_policy_report`` prints the caller's note.

Stdlib only; no import from the rest of the eval tree.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass

from .env import Episode, ToolEnv
from .reward import dense_reward, episode_return, signals_from_steps
from .trajectory import ToolCall
from .trials import PriceTable, TrialOutcome, TrialSummary, Usage, run_trials, summarize

# A policy rolls the env until it is done (or gives up). It may return the usage it spent.
Policy = Callable[[ToolEnv, int], "Usage | None"]

_NO_PRICE = PriceTable(0.0, 0.0, "no price given")


@dataclass(frozen=True)
class PolicyScore:
    name: str
    n: int  # trials run
    n_scored: int
    n_errors: int
    returns: tuple[float, ...]  # one per scored trial, in trial order
    mean_return: float | None  # None when nothing was scored: no result, not 0.0
    min_return: float | None
    max_return: float | None
    summary: TrialSummary


async def score_policy(
    name: str,
    policy: Policy,
    env_factory: Callable[[], ToolEnv],
    episodes: int,
    *,
    success_fn: Callable[[Episode], bool],
    required_reads: Collection[str] = (),
    price: PriceTable | None = None,
    max_trials: int | None = None,
    base_seed: int = 0,
) -> PolicyScore:
    returns: dict[int, float] = {}

    def run_trial(index: int, seed: int) -> TrialOutcome:
        env = env_factory()
        env.reset(seed)
        usage = policy(env, seed)
        ep = env.episode()
        success = bool(success_fn(ep))
        per_step = [dense_reward(s) for s in signals_from_steps(ep.steps, required_reads)]
        returns[index] = episode_return(success, per_step)
        calls = tuple(ToolCall(s.tool, s.args) for s in ep.steps)
        return TrialOutcome(success, calls, usage)

    outcomes = await run_trials(
        name,
        run_trial,
        n_trials=episodes,
        max_trials=episodes if max_trials is None else max_trials,
        base_seed=base_seed,
    )
    summary = summarize(name, outcomes, price or _NO_PRICE)
    scored = tuple(returns[i] for i, o in enumerate(outcomes) if o.error is None and i in returns)
    return PolicyScore(
        name=name,
        n=len(outcomes),
        n_scored=len(scored),
        n_errors=summary.n_errors,
        returns=scored,
        mean_return=(sum(scored) / len(scored)) if scored else None,
        min_return=min(scored) if scored else None,
        max_return=max(scored) if scored else None,
        summary=summary,
    )


def _f(x: float | None) -> str:
    return "no result" if x is None else f"{x:.3f}"


def format_policy_report(scores: Sequence[PolicyScore], *, note: str) -> str:
    """Markdown table, one row per policy. ``note`` says what the policies were."""
    lines = [
        f"> {note}",
        "",
        "Failures return 0.0; a success returns 1.0 plus a capped dense part (weights stipulated).",
        "",
        "| policy | scored | errors | passed | mean return | min | max | pass rate | Wilson 95% |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for p in scores:
        s = p.summary
        interval = (
            "no result" if s.wilson_low is None else f"{_f(s.wilson_low)} to {_f(s.wilson_high)}"
        )
        lines.append(
            f"| {p.name} | {p.n_scored} of {p.n} | {p.n_errors} | {s.n_passed} "
            f"| {_f(p.mean_return)} | {_f(p.min_return)} | {_f(p.max_return)} "
            f"| {_f(s.pass_rate)} | {interval} |"
        )
    return "\n".join(lines) + "\n"
