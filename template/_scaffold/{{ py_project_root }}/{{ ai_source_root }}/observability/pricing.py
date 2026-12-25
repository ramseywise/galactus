"""Dated per-model price table and the pure dollar helper.

Stdlib only, so the eval report can import it lazily and fall back to "no price"
where ``observability/`` is not rendered.

Prices are USD per million tokens. ``PRICES_AS_OF`` is the date the figures were
read from ``PRICE_SOURCE``, not an effective date; re-check before relying on
them. Cache writes are priced as 5-minute writes: ``usage.cache_creation_input_tokens``
is not split by TTL, so a 1-hour write is under-priced here.

A model not in the table has no price: ``cost_usd`` returns None, never 0.0.
Only IDs found in a repo source are entered; add a row when you adopt a model.
"""

from __future__ import annotations

from dataclasses import dataclass

PRICES_AS_OF = "2026-12-25"
PRICE_SOURCE = "https://platform.claude.com/docs/en/about-claude/pricing.md"


@dataclass(frozen=True)
class ModelPrice:
    input: float
    output: float
    cache_read: float
    cache_write_5m: float
    # When the prompt (input + cache read + cache creation) exceeds the threshold,
    # the ``above`` rates apply.
    tier_threshold: int | None = None
    above: ModelPrice | None = None


PRICES: dict[str, ModelPrice] = {
    "claude-haiku-5-5": ModelPrice(
        input=0.10,
        output=0.50,
        cache_read=0.01,
        cache_write_5m=0.125,
        tier_threshold=100_000,
        above=ModelPrice(input=0.50, output=2.50, cache_read=0.05, cache_write_5m=0.625),
    ),
}


def price_for(model: str) -> ModelPrice | None:
    """Exact-key lookup. No prefix or family guessing: a wrong guess is a wrong bill."""
    return PRICES.get(model)


def cost_usd(
    model: str,
    input_tokens: int | None,
    output_tokens: int | None,
    cache_read_tokens: int | None = 0,
    cache_creation_tokens: int | None = 0,
) -> float | None:
    """Dollars for one call, or None when the model has no price or a count is missing."""
    p = price_for(model)
    if p is None or None in (input_tokens, output_tokens, cache_read_tokens, cache_creation_tokens):
        return None
    assert input_tokens is not None and output_tokens is not None
    assert cache_read_tokens is not None and cache_creation_tokens is not None
    prompt = input_tokens + cache_read_tokens + cache_creation_tokens
    if p.tier_threshold is not None and p.above is not None and prompt > p.tier_threshold:
        p = p.above
    return (
        input_tokens * p.input
        + output_tokens * p.output
        + cache_read_tokens * p.cache_read
        + cache_creation_tokens * p.cache_write_5m
    ) / 1_000_000
