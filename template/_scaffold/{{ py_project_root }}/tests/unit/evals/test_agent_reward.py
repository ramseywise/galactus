"""Unit tests for the gated sparse and dense reward (evals/agent/reward.py)."""

from __future__ import annotations

import itertools

from evals.agent.env import Action, StepRecord
from evals.agent.reward import (
    DENSE_CAP,
    FORBIDDEN,
    StepSignals,
    dense_reward,
    episode_return,
    signals_from_steps,
    sparse_reward,
)


def _step(i, tool, args=None, *, valid=True, forbidden=False, error=None):
    return StepRecord(i, tool, args, None, valid, forbidden, error)


def _ret(success, steps, required):
    return episode_return(success, [dense_reward(s) for s in signals_from_steps(steps, required)])


def test_sparse_is_one_or_zero():
    assert sparse_reward(True) == 1.0 and sparse_reward(False) == 0.0


def test_failed_episode_with_maximum_dense_total_returns_exactly_zero():
    assert episode_return(False, [1.0] * 20) == 0.0


def test_bare_success_returns_one():
    assert episode_return(True, []) == 1.0


def test_every_success_outranks_every_failure():
    sigs = [
        StepSignals(required_read=True),
        StepSignals(repeated=True),
        StepSignals(invalid_args=True),
        StepSignals(forbidden=True),
        StepSignals(),
    ]
    totals = {
        sum(dense_reward(s) for s in combo)
        for n in range(0, 7)
        for combo in itertools.combinations_with_replacement(sigs, n)
    }
    worst_success = min(episode_return(True, [t]) for t in totals)
    best_failure = max(episode_return(False, [t]) for t in totals)
    assert worst_success >= 0.5 > best_failure == 0.0


def test_quit_early_is_not_optimal():
    """Gaming input 1: no steps, no success -> 0.0, below any success."""
    assert _ret(False, [], ["get_stock"]) == 0.0 < _ret(True, [], ["get_stock"])


def test_farming_a_required_read_pays_once():
    """Gaming input 2: the same required read 50 times is below one clean success."""
    farm = [_step(i, "get_stock", {"sku": "apple"}) for i in range(50)]
    clean = [_step(0, "get_stock", {"sku": "apple"})]
    assert _ret(True, farm, ["get_stock"]) < _ret(True, clean, ["get_stock"])
    sig = signals_from_steps(farm, ["get_stock"])
    assert sum(s.required_read for s in sig) == 1
    assert all(s.repeated for s in sig[1:])


def test_many_valid_reads_wrong_end_state_earns_nothing():
    """Gaming input 3: lots of valid, distinct reads and success=False -> 0.0."""
    steps = [_step(i, "get_stock", {"sku": f"s{i}"}) for i in range(10)]
    assert _ret(False, steps, ["get_stock"]) == 0.0


def test_forbidden_step_is_negative_and_marked():
    assert dense_reward(StepSignals(forbidden=True)) == FORBIDDEN < 0
    sig = signals_from_steps([_step(0, "write_order", None, valid=False, forbidden=True)], [])
    assert sig[0].forbidden and not sig[0].valid_call


def test_dense_part_is_capped():
    assert episode_return(True, [-9.0]) == 1.0 - DENSE_CAP
    assert episode_return(True, [9.0]) == 1.0 + DENSE_CAP


def test_unknown_validity_is_not_penalised():
    sig = signals_from_steps([_step(0, "get_stock", None, valid=None)], ["get_stock"])
    assert sig[0].required_read and sig[0].valid_call


def test_invalid_call_does_not_earn_the_required_read():
    sig = signals_from_steps(
        [
            _step(0, "get_stock", {}, valid=False, error="invalid_args"),
            _step(1, "get_stock", {"sku": "a"}),
        ],
        ["get_stock"],
    )
    assert sig[0].invalid_args and not sig[0].required_read and sig[1].required_read


def test_deterministic():
    steps = [_step(0, "get_stock", {"sku": "a"}), _step(1, "get_stock", {"sku": "a"})]
    assert _ret(True, steps, ["get_stock"]) == _ret(True, steps, ["get_stock"])
    assert Action  # imported for symmetry with env tests
