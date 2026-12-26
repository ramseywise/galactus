"""Unit tests for the generic best-of-n helper (evals/generation/search.py).

No model, no network: ``sample`` is a closure over a scripted list.
"""

from __future__ import annotations

import pytest

from evals.generation.search import best_of_n


def _sampler(values):
    calls = {"n": 0}

    async def sample():
        value = values[calls["n"] % len(values)]
        calls["n"] += 1
        return value

    return sample, calls


@pytest.mark.asyncio
async def test_best_of_three_hand_keyed_candidates():
    sample, _ = _sampler([("a", 3), ("b", 1), ("c", 2)])
    result = await best_of_n(sample, lambda c: c[1], 3)
    assert result.best == ("b", 1)
    assert result.keys == (3, 1, 2)
    assert result.best_index == 1
    assert result.n == 3


@pytest.mark.asyncio
async def test_tie_returns_the_earliest():
    sample, _ = _sampler([("first", 1), ("second", 1)])
    result = await best_of_n(sample, lambda c: c[1], 2)
    assert result.best == ("first", 1)
    assert result.best_index == 0


@pytest.mark.asyncio
async def test_n_one_makes_one_sample_call():
    sample, calls = _sampler([("only", 5)])
    result = await best_of_n(sample, lambda c: c[1], 1)
    assert calls["n"] == 1
    assert result.best == ("only", 5)


@pytest.mark.asyncio
async def test_n_zero_raises():
    sample, calls = _sampler([("x", 0)])
    with pytest.raises(ValueError):
        await best_of_n(sample, lambda c: c[1], 0)
    assert calls["n"] == 0


@pytest.mark.asyncio
async def test_sample_is_called_exactly_n_times():
    sample, calls = _sampler([("x", 1)])
    await best_of_n(sample, lambda c: c[1], 7)
    assert calls["n"] == 7
