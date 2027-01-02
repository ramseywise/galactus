"""The shipped price table, one hand-computed dollar figure per model."""

from __future__ import annotations

import pytest

from prototyper.prices import PRICES, cost_micro_usd

# 1M input, 100K output, 1M cache write (1-hour rate), 10M cache read.
USAGE = {
    "input_tokens": 1_000_000,
    "output_tokens": 100_000,
    "cache_creation_tokens": 1_000_000,
    "cache_read_tokens": 10_000_000,
}

EXPECTED_MICRO_USD = {
    "claude-haiku-5-5": 450_000,  # 0.10 + 0.05 + 0.20 + 0.10
    "claude-sonnet-5-5": 8_000_000,  # 2 + 1 + 4 + 1
    "claude-opus-5-5": 16_000_000,  # 4 + 2 + 8 + 2
    "claude-fable-5-2": 30_000_000,  # 8 + 4 + 16 + 2
}


@pytest.mark.parametrize("model", sorted(EXPECTED_MICRO_USD))
def test_cost_of_a_fixed_usage(model: str) -> None:
    assert cost_micro_usd(model, USAGE) == EXPECTED_MICRO_USD[model]


def test_every_cache_priced_model_has_an_expected_figure() -> None:
    # Models with no cache rate (kit-only names) are refused for cache tokens; they have
    # no hand-computed figure for the cache-inclusive USAGE above.
    # OpenAI and Google rows have a cache-read rate and no cache-write charge; their figures
    # are in test_routing.py, on a usage without cache writes.
    with_cache = {m for m, p in PRICES.items() if p.cache_write_per_mtok is not None}
    assert with_cache == set(EXPECTED_MICRO_USD)
