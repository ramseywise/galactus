"""Caps, prices and the one config loader.

The calls cap and the seconds cap are held here but enforced by the graph (a later slice),
not by the gateway. Every figure the spend estimate rests on is typed `Any` on purpose: the
gateway checks each at `complete()` and refuses when it cannot read it (contract 6), so a
bad value must be constructible in order to be refused. The one check that fires at load is
the live cap: `live_cap_usd` has no default, and a config without the key is an error.

The prices below are placeholders for the spend estimate only. They must be set from the
provider's current price list before the first live call (Open C in the parent plan).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict


class BudgetUnreadable(Exception):  # noqa: N818 — name fixed by the plan
    """A cap or limit the spend check needs is missing, non-numeric, non-finite or invalid."""


class LiveCallsNotApproved(Exception):  # noqa: N818 — name fixed by the plan
    """The live cap is 0: no live call has been approved."""


class LiveBudgetExceeded(Exception):  # noqa: N818 — name fixed by the plan
    """The worst-case estimate for this call would take spend over the live cap."""


class PriceUnreadable(Exception):  # noqa: N818 — name fixed by the plan
    """A per-token price is missing or not a finite number greater than 0."""


class UsageUnreadable(Exception):  # noqa: N818 — name fixed by the plan
    """The SDK usage figures are missing or invalid; the call was charged at worst case."""


class ReplyUnusable(Exception):  # noqa: N818 — reads as the state, like the names above
    """The reply was cut off at the output limit or asked for more than one tool.

    The call was made and charged; the reply is refused, never passed on in part.
    """


class ScriptExhausted(Exception):  # noqa: N818 — name fixed by the plan
    """A fake gateway was asked for more replies than it was scripted with."""


class Config(BaseModel):
    """Run configuration. Figures are `Any` so the spend path can refuse a bad one."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    live_cap_usd: Any
    calls_cap: Any = None
    token_cap: Any = None
    seconds_cap: Any = None
    max_output_tokens: Any = None
    request_timeout_seconds: Any = None
    price_per_input_token: Any = None
    price_per_output_token: Any = None
    model: str = "claude-sonnet-5-5"


# The shipped config: live calls are off. `live_cap_usd` is set explicitly to 0.0.
SHIPPED_CONFIG: dict[str, Any] = {
    "live_cap_usd": 0.0,
    "calls_cap": 5,
    "token_cap": 20000,
    "seconds_cap": 10,
    "max_output_tokens": 1024,
    "request_timeout_seconds": 10,
    "price_per_input_token": 0.000003,
    "price_per_output_token": 0.000015,
    "model": "claude-sonnet-5-5",
}


def load_config(raw: Mapping[str, Any] | None = None) -> Config:
    """Build a `Config`; a missing `live_cap_usd` key raises `BudgetUnreadable` here.

    No default: a missing cap is an error, not 0.0, so no `RealGateway` is ever built from
    such a config.
    """
    data = dict(SHIPPED_CONFIG if raw is None else raw)
    if "live_cap_usd" not in data:
        raise BudgetUnreadable("live_cap_usd is missing from the config")
    return Config(**data)
