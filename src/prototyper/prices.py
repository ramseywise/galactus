"""Per-model token prices.

Copied from ``runs/ai/knowledge-graph/src/kg/profile/prices_table.py`` (not imported: the
two runs stay independent). Source: the claude-api skill's model table (cached 2026-10-06),
which mirrors SOURCE_URL. Prices drift; re-check SOURCE_URL before a live run and update
SOURCE_DATE with the change. A model missing from PRICES is refused rather than priced at
$0.
"""

from __future__ import annotations

from dataclasses import dataclass

SOURCE_URL = "https://platform.claude.com/docs/en/about-claude/pricing"
SOURCE_DATE = "2026-10-06"


@dataclass(frozen=True)
class ModelPrice:
    input_per_mtok: float
    output_per_mtok: float


PRICES: dict[str, ModelPrice] = {
    # Base rate for prompts up to 100K tokens.
    "claude-haiku-5-5": ModelPrice(input_per_mtok=0.10, output_per_mtok=0.50),
    "claude-sonnet-5-5": ModelPrice(input_per_mtok=2.00, output_per_mtok=10.00),
}


class UnpricedModel(KeyError):
    """The model is not in PRICES; refuse rather than assume zero."""


def price_for(model: str) -> ModelPrice:
    try:
        return PRICES[model]
    except KeyError:
        raise UnpricedModel(f"no price for model {model!r}; refusing to assume $0") from None
