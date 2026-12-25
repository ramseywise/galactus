"""Unit tests for the trial loop, spread and cost (evals/agent/trials.py). No model, no network."""

from __future__ import annotations

import asyncio

import pytest

from evals.agent.trajectory import ToolCall
from evals.agent.trials import (
    PriceTable,
    TrialOutcome,
    Usage,
    format_trial_report,
    report_ok,
    run_trials,
    summarize,
    trial_cost,
    wilson_interval,
)

PRICE = PriceTable(1.0, 5.0, "test price, not a provider price")
DEFAULT_USAGE = Usage(10, 20)


def _ok(*names: str, usage: Usage | None = DEFAULT_USAGE) -> TrialOutcome:
    return TrialOutcome(True, tuple(ToolCall(n) for n in names), usage)


def _bad(*names: str, usage: Usage | None = DEFAULT_USAGE) -> TrialOutcome:
    return TrialOutcome(False, tuple(ToolCall(n) for n in names), usage)


def _err() -> TrialOutcome:
    return TrialOutcome(False, (), None, error="incomplete_trace")


def _run(coro):
    return asyncio.run(coro)


@pytest.mark.parametrize(
    ("passed", "low", "high"),
    [(0, 0.000, 0.278), (5, 0.237, 0.763), (10, 0.722, 1.000)],
)
def test_wilson_interval_matches_hand_computed_values(passed, low, high):
    lo, hi = wilson_interval(passed, 10)
    assert round(lo, 3) == low and round(hi, 3) == high


def test_a_scripted_trial_failing_on_odd_seeds_gives_a_pass_rate_of_one_half():
    def trial(index, seed):
        return _ok("a") if seed % 2 == 0 else _bad("a")

    out = _run(run_trials("c", trial, n_trials=10, max_trials=10))
    s = summarize("c", out, PRICE)
    assert s.pass_rate == 0.5 and s.n_passed == 5 and s.n_scored == 10


def test_the_same_base_seed_gives_an_identical_summary_and_another_a_different_sequence():
    def trial(index, seed):
        return _ok("a") if (seed * 7919) % 3 else _bad("b")

    a = _run(run_trials("c", trial, n_trials=12, max_trials=12, base_seed=3))
    b = _run(run_trials("c", trial, n_trials=12, max_trials=12, base_seed=3))
    c = _run(run_trials("c", trial, n_trials=12, max_trials=12, base_seed=4))
    assert summarize("c", a, PRICE) == summarize("c", b, PRICE)
    assert [o.passed for o in a] != [o.passed for o in c]


def test_the_seed_is_base_plus_index():
    seen = []

    def trial(index, seed):
        seen.append((index, seed))
        return _ok("a")

    _run(run_trials("c", trial, n_trials=3, max_trials=3, base_seed=10))
    assert seen == [(0, 10), (1, 11), (2, 12)]


def test_an_async_trial_is_awaited():
    async def trial(index, seed):
        return _ok("a")

    out = _run(run_trials("c", trial, n_trials=2, max_trials=2))
    assert [o.passed for o in out] == [True, True]


def test_a_raising_trial_is_counted_as_an_error_and_the_others_still_run():
    def trial(index, seed):
        if index == 1:
            raise RuntimeError("secret detail")
        return _ok("a")

    out = _run(run_trials("c", trial, n_trials=3, max_trials=3))
    s = summarize("c", out, PRICE)
    assert s.n_errors == 1 and s.n_scored == 2 and out[1].error == "RuntimeError"
    assert "secret" not in (out[1].error or "")


def test_errors_are_not_in_the_denominator():
    s = summarize("c", [_ok("a"), _bad("a"), _err(), _err()], PRICE)
    assert (s.n_trials, s.n_errors, s.n_scored) == (4, 2, 2)
    assert s.pass_rate == 0.5


def test_all_trials_erroring_gives_no_rate_and_a_failing_report_check():
    s = summarize("c", [_err(), _err()], PRICE)
    assert s.pass_rate is None and s.wilson_low is None and s.n_scored == 0
    assert s.pass_at_k is None and not report_ok([s])
    assert "no result" in format_trial_report([s], PRICE, note="n")


def test_report_ok_needs_scored_trials_and_no_errors():
    clean = summarize("c", [_ok("a")], PRICE)
    assert report_ok([clean])
    assert not report_ok([clean, summarize("d", [_ok("a"), _err()], PRICE)])
    assert not report_ok([])


def test_n_trials_below_one_raises():
    with pytest.raises(ValueError, match="at least 1"):
        _run(run_trials("c", lambda i, s: _ok("a"), n_trials=0, max_trials=5))


def test_run_trials_refuses_above_the_ceiling():
    calls = []

    def trial(index, seed):
        calls.append(index)
        return _ok("a")

    with pytest.raises(ValueError, match="ceiling"):
        _run(run_trials("c", trial, n_trials=6, max_trials=5))
    assert calls == []


def test_trial_cost_is_computed_from_tokens_and_none_when_unknown():
    assert trial_cost(Usage(1_000_000, 1_000_000), PRICE) == pytest.approx(6.0)
    assert trial_cost(Usage(10, 20), PRICE) == pytest.approx((10 * 1.0 + 20 * 5.0) / 1e6)
    assert trial_cost(Usage(None, 5), PRICE) is None
    assert trial_cost(None, PRICE) is None


def test_unknown_cost_is_counted_and_the_median_ignores_it():
    out = [_ok("a", usage=Usage(10, 0)), _ok("a", usage=Usage(30, 0)), _ok("a", usage=None)]
    s = summarize("c", out, PRICE)
    assert s.n_cost_unknown == 1 and len(s.cost_per_trial) == 2
    assert s.cost_median == pytest.approx(20 / 1e6)
    assert (s.cost_min, s.cost_max) == (pytest.approx(10 / 1e6), pytest.approx(30 / 1e6))


def test_cost_per_pass_is_none_with_no_pass_and_known_cost_over_passes_otherwise():
    assert summarize("c", [_bad("a"), _bad("a")], PRICE).cost_per_pass is None
    s = summarize("c", [_ok("a", usage=Usage(10, 0)), _bad("a", usage=Usage(30, 0))], PRICE)
    assert s.cost_per_pass == pytest.approx(40 / 1e6)  # 40 tokens of spend for one pass


def test_distinct_trajectories_counts_name_sequences():
    s = summarize("c", [_ok("a", "b"), _ok("a", "b"), _bad("a")], PRICE)
    assert s.distinct_trajectories == 2


def test_the_report_names_the_price_label_the_note_and_three_sections():
    s = summarize("c", [_ok("a"), _bad("a")], PRICE)
    text = format_trial_report([s], PRICE, note="scripted model: spread is not a live result")
    assert PRICE.label in text and "scripted model: spread is not a live result" in text
    for heading in ("## Trajectory match", "## Repeated-trial spread", "## Cost per trial"):
        assert heading in text
