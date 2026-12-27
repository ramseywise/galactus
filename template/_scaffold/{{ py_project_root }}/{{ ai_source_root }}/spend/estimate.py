"""An upper bound on what one model call can cost, computed before the call.

The estimate is a bound, not a guess, so that ``actual <= estimate`` and a reservation
never under-holds:

- Input tokens are bounded by bytes. A token is at least one byte, so the UTF-8 length of
  the system prompt, the messages and the tool schemas is at least the token count. A
  character count divided by four undercounts CJK text and leaves the tool schemas out.
  (``messages.count_tokens`` is a network call, so it is not used.)
- A framing margin of 64 tokens per message, per tool definition and for the system
  prompt covers the wrapper tokens the API adds around each.
- Input is priced at the highest input-side rate that can apply: base input or the
  cache-write rate, whichever is higher. A request that writes the cache (the lg_agent
  path sets ``cache_control``) is billed at the cache-write rate, not the base rate.
  Above a model's tier threshold the higher tier's rates apply.
- Output is ``max_tokens`` at the output rate.

Prices come from ``observability.pricing``. Where that module is not rendered, or the
model has no price there, the fixed ceiling ``SPEND_ESTIMATE_USD`` is used; with neither,
the call is refused. An unpriced call is never free.
"""

from __future__ import annotations

import json
import math
import os
from typing import Any

from .ledger import SpendUnavailable

FRAMING_TOKENS = 64


def _bytes(value: Any) -> int:
    if isinstance(value, str):
        return len(value.encode("utf-8"))
    return len(json.dumps(value, ensure_ascii=False, default=str).encode("utf-8"))


def input_token_bound(system: Any, messages: list[dict], tools: list[dict] | None) -> int:
    """At least as many tokens as the request can contain."""
    tool_list = tools or []
    framing = FRAMING_TOKENS * (len(messages) + len(tool_list) + 1)
    return _bytes(system) + _bytes(messages) + _bytes(tool_list) + framing


def fixed_ceiling() -> float | None:
    raw = os.environ.get("SPEND_ESTIMATE_USD", "").strip()
    try:
        value = float(raw)
    except ValueError:
        return None
    return value if math.isfinite(value) and value > 0 else None


def estimate_usd(
    model: str,
    system: Any,
    messages: list[dict],
    tools: list[dict] | None,
    max_tokens: int,
) -> float:
    """Dollars the call can cost at most, or ``SpendUnavailable`` when it cannot be priced."""
    try:
        from observability.pricing import price_for
    except ImportError:  # observability/ is not rendered in this project
        price_for = None
    price = price_for(model) if price_for is not None else None
    if price is None:
        ceiling = fixed_ceiling()
        if ceiling is None:
            raise SpendUnavailable(f"no price for {model!r} and SPEND_ESTIMATE_USD is not set")
        return ceiling
    tokens = input_token_bound(system, messages, tools)
    if (
        price.tier_threshold is not None
        and price.above is not None
        and tokens > price.tier_threshold
    ):
        price = price.above
    in_rate = max(price.input, price.cache_write_5m, price.cache_read)
    return (tokens * in_rate + max(0, max_tokens) * price.output) / 1_000_000


def cost_or_none(
    model: str,
    input_tokens: int | None,
    output_tokens: int | None,
    cache_read: int | None,
    cache_creation: int | None,
) -> float | None:
    """The priced cost of a finished call, or None when it cannot be priced."""
    try:
        from observability.pricing import cost_usd
    except ImportError:
        return None
    return cost_usd(model, input_tokens, output_tokens, cache_read, cache_creation)
