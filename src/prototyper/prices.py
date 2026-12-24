"""Per-model token prices.

Copied from ``runs/ai/knowledge-graph/src/kg/profile/prices_table.py`` (not imported: the
two runs stay independent). Source: SOURCE_URL, read on SOURCE_DATE and confirmed by Ramsey.
Prices drift; re-check SOURCE_URL before a live run and update SOURCE_DATE with the change. A
model missing from PRICES is refused rather than priced at $0.

The page lists two cache-write rates, 5-minute and 1-hour; this table holds one, and it is the
1-hour rate, so a cache write is never under-counted.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_CEILING, Decimal

SOURCE_URL = "https://platform.claude.com/docs/en/about-claude/pricing"
SOURCE_DATE = "2026-12-17"


@dataclass(frozen=True)
class ModelPrice:
    input_per_mtok: float
    output_per_mtok: float
    # Cache rates are None until a person supplies them; cache tokens at a None rate are refused.
    cache_read_per_mtok: float | None = None
    cache_write_per_mtok: float | None = None


PRICES: dict[str, ModelPrice] = {
    # Base rate for prompts up to 100K tokens; longer prompts cost 5x and are not modeled.
    "claude-haiku-5-5": ModelPrice(
        input_per_mtok=0.10,
        output_per_mtok=0.50,
        cache_read_per_mtok=0.01,
        cache_write_per_mtok=0.20,
    ),
    "claude-sonnet-5-5": ModelPrice(
        input_per_mtok=2.00,
        output_per_mtok=10.00,
        cache_read_per_mtok=0.10,
        cache_write_per_mtok=4.00,
    ),
    "claude-opus-5-5": ModelPrice(
        input_per_mtok=4.00,
        output_per_mtok=20.00,
        cache_read_per_mtok=0.20,
        cache_write_per_mtok=8.00,
    ),
    "claude-fable-5-2": ModelPrice(
        input_per_mtok=8.00,
        output_per_mtok=40.00,
        cache_read_per_mtok=0.20,
        cache_write_per_mtok=16.00,
    ),
}


class UnpricedModel(KeyError):
    """The model is not in PRICES; refuse rather than assume zero."""

    def __init__(self, message: str = "", model: str = "") -> None:
        super().__init__(message)
        self.model = model


class CacheRateMissing(UnpricedModel):
    """The model is priced but a cache token count is above 0 and its cache rate is None."""


def price_for(model: str) -> ModelPrice:
    try:
        return PRICES[model]
    except KeyError:
        raise UnpricedModel(
            f"no price for model {model!r}; refusing to assume $0", model=model
        ) from None


_TOKEN_KEYS = ("input_tokens", "output_tokens", "cache_creation_tokens", "cache_read_tokens")
_MICRO = Decimal(1)  # USD per Mtok is exactly micro-USD per token


def cost_micro_usd(model: str, tokens: dict[str, int]) -> int:
    """Integer micro-USD for one model's four token counts, rounded up.

    A price of P USD per million tokens is exactly P micro-USD per token, so no float is
    stored: rates go through ``Decimal(str(rate))``. This sits beside ``meter.cost_of``
    (float dollars, a per-call ceiling check) and does not replace it: a ledger needs an
    exact integer that never under-counts, a meter needs a running float.

    Raises ValueError for a missing key, a bool or a negative count; UnpricedModel for an
    unlisted model with any non-zero count (an unlisted model with four zero counts
    contributes 0); CacheRateMissing when a cache count is above 0 and its rate is None.
    """
    for key in _TOKEN_KEYS:
        if key not in tokens:
            raise ValueError(f"missing token count {key!r}")
        value = tokens[key]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"token count {key!r} must be a non-negative integer")
    if all(tokens[key] == 0 for key in _TOKEN_KEYS) and model not in PRICES:
        return 0
    price = price_for(model)
    total = Decimal(0)
    total += Decimal(str(price.input_per_mtok)) * tokens["input_tokens"]
    total += Decimal(str(price.output_per_mtok)) * tokens["output_tokens"]
    for key, rate in (
        ("cache_creation_tokens", price.cache_write_per_mtok),
        ("cache_read_tokens", price.cache_read_per_mtok),
    ):
        if tokens[key] > 0:
            if rate is None:
                raise CacheRateMissing(
                    f"no cache rate for model {model!r} ({key}); refusing to assume $0",
                    model=model,
                )
            total += Decimal(str(rate)) * tokens[key]
    return int((total * _MICRO).to_integral_value(rounding=ROUND_CEILING))


def cost_of_window(tokens_by_model: dict[str, dict[str, int]]) -> int:
    """Sum of ``cost_micro_usd`` over a window's per-model token map.

    An empty map is "nothing measured", never a cost of 0: ValueError. UnpricedModel and
    CacheRateMissing pass through carrying the model id as ``exc.model``.
    """
    if not tokens_by_model:
        raise ValueError("no models in the token map; nothing was measured")
    return sum(cost_micro_usd(model, tokens) for model, tokens in tokens_by_model.items())
