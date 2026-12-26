"""Prices come from the template's pricing file: this run keeps no price table of its own."""

from __future__ import annotations

from deep_research.paths import pricing_module

_pricing = pricing_module()

MODEL = "claude-haiku-5-5"
price_fn = _pricing.cost_usd
