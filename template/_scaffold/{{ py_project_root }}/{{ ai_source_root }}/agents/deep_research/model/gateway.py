"""The one place the deep research agent builds an Anthropic client and its budget.

The factory file for this agent (the sdk_lint hook allows client instantiation only in a file
named ``model/gateway.py``). The client is built with ``max_retries=0`` so no SDK retry goes
unmetered: a failed call is one call, and the budget goes unmetered on it. ``price_fn`` is
bound to ``observability.pricing.cost_usd``; the factory refuses to build without one, because
an unpriced call must never read as free.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any

import anthropic

from agents.deep_research.graph import build_graph
from core.research.budget import Budget
from core.research.model_adapter import GatewayModel
from core.research.nodes import Deps
from core.research.ports import SearchPort, Usage
from core.research.settings import ResearchSettings, load_settings
from observability.pricing import cost_usd

DEFAULT_MODEL = "claude-haiku-5-5"  # the only priced model in observability/pricing.py
DEFAULT_MAX_USD = 0.05
DEFAULT_MAX_STEPS = 8
DEFAULT_MAX_INPUT_TOKENS = 20_000
DEFAULT_MAX_OUTPUT_TOKENS = 1_000
TIMEOUT_SECONDS = 60.0


class GatewayConfigError(ValueError):
    """The factory refuses to build (contract 6: missing configuration changes nothing)."""


def get_client(api_key: str | None = None) -> anthropic.Anthropic:
    """The only place allowed to instantiate the Anthropic client directly."""
    return anthropic.Anthropic(
        api_key=api_key or os.environ.get("ANTHROPIC_API_KEY"),
        timeout=TIMEOUT_SECONDS,
        max_retries=0,  # retries-metered: the agent's own budget counts every call
    )


def make_complete(client: Any, model: str) -> Callable[[str, str, int], tuple[str, Usage]]:
    def complete(system: str, user: str, max_tokens: int) -> tuple[str, Usage]:
        response = client.messages.create(
            model=model,
            max_tokens=max_tokens,
            system=system,
            messages=[{"role": "user", "content": user}],
        )
        text = "".join(b.text for b in response.content if getattr(b, "type", "") == "text")
        usage = getattr(response, "usage", None)
        return text, (getattr(usage, "input_tokens", None), getattr(usage, "output_tokens", None))

    return complete


def build(
    search: SearchPort,
    *,
    price_fn: Callable[..., float | None] | None = cost_usd,
    client: Any | None = None,
    settings: ResearchSettings | None = None,
    model: str = DEFAULT_MODEL,
    max_usd: float = DEFAULT_MAX_USD,
    max_steps: int = DEFAULT_MAX_STEPS,
    search_usd_per_call: float = 0.0,
):
    """Return the compiled research graph over ``search`` (an offline corpus unless the operator
    has set up live search). Raises when there is no price function or the model has no price."""
    if price_fn is None:
        raise GatewayConfigError("a price function is required; refusing to run unmetered")
    cfg = settings or load_settings(os.environ)
    budget = Budget(
        model=model,
        max_usd=max_usd,
        max_steps=max_steps,
        max_input_tokens=DEFAULT_MAX_INPUT_TOKENS,
        max_output_tokens=DEFAULT_MAX_OUTPUT_TOKENS,
        price_fn=price_fn,
    )
    complete = make_complete(client or get_client(), model)
    deps = Deps(
        search=search,
        model=GatewayModel(complete, model, DEFAULT_MAX_OUTPUT_TOKENS),
        budget=budget,
        use_model_planning=cfg.use_model_planning,
        search_usd_per_call=search_usd_per_call,
    )
    return build_graph(deps)
