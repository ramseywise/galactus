from __future__ import annotations

from types import SimpleNamespace

from context_budget.context_budget import cache_stats


def test_all_three_fields_present() -> None:
    usage = SimpleNamespace(
        cache_read_input_tokens=800, cache_creation_input_tokens=100, input_tokens=100
    )
    stats = cache_stats(usage)
    assert (stats.cache_read, stats.cache_creation, stats.uncached_input) == (800, 100, 100)
    assert stats.hit_rate == 0.8


def test_missing_cache_fields_read_as_zero() -> None:
    stats = cache_stats(SimpleNamespace(input_tokens=10))
    assert (stats.cache_read, stats.cache_creation, stats.uncached_input) == (0, 0, 10)
    assert stats.hit_rate == 0.0


def test_none_cache_fields_read_as_zero() -> None:
    usage = SimpleNamespace(
        cache_read_input_tokens=None, cache_creation_input_tokens=None, input_tokens=5
    )
    stats = cache_stats(usage)
    assert stats.cache_read == 0
    assert stats.cache_creation == 0
    assert stats.hit_rate == 0.0


def test_zero_denominator_returns_zero_rate() -> None:
    stats = cache_stats(SimpleNamespace(input_tokens=0))
    assert stats.hit_rate == 0.0
