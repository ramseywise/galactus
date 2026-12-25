"""The model gateway: a protocol, a scripted fake and the real, spend-guarded one.

`RealGateway` is the only module that reads the provider key, and only inside the default
client factory, so a key never enters state, a prompt, a trace or an error message.

Contract 6 (`app-boundaries.md` 3.1, 5.2, 5.6): a spend path refuses when it cannot read the
number it depends on. Nothing here makes a live call: the shipped cap is 0.0 and every test
passes a stub factory.

Known limits, stated not fixed (every one needs closing before the first live call):
- Input size is not bounded before a call, so the input side of the worst case is the whole
  token cap, not a measured count.
- The spend total is one number per gateway object: in memory, per process, not locked.
- The calls cap and the seconds cap are enforced by the graph, not here.
"""

from __future__ import annotations

import math
import os
from collections.abc import Callable, Sequence
from typing import Any, Protocol

from document_assistant.config import (
    BudgetUnreadable,
    Config,
    LiveBudgetExceeded,
    LiveCallsNotApproved,
    PriceUnreadable,
    ReplyUnusable,
    ScriptExhausted,
    UsageUnreadable,
)
from document_assistant.records import GatewayResponse, ToolCall

__all__ = [
    "BudgetUnreadable",
    "FakeGateway",
    "Gateway",
    "LiveBudgetExceeded",
    "LiveCallsNotApproved",
    "PriceUnreadable",
    "RealGateway",
    "ReplyUnusable",
    "ScriptExhausted",
    "UsageUnreadable",
]

ClientFactory = Callable[..., Any]


class Gateway(Protocol):
    """What the graph calls. One method; the reply carries text, any tool call, tokens."""

    def complete(
        self,
        messages: Sequence[dict[str, Any]],
        *,
        system: str | None = None,
        tools: Sequence[dict[str, Any]] | None = None,
    ) -> GatewayResponse: ...


class FakeGateway:
    """Scripted replies, every call recorded. An empty script raises, never a default reply."""

    def __init__(self, script: Sequence[GatewayResponse]) -> None:
        self._script = list(script)
        self.calls: list[dict[str, Any]] = []

    def complete(
        self,
        messages: Sequence[dict[str, Any]],
        *,
        system: str | None = None,
        tools: Sequence[dict[str, Any]] | None = None,
    ) -> GatewayResponse:
        self.calls.append({"messages": list(messages), "system": system, "tools": tools})
        if not self._script:
            raise ScriptExhausted("the fake gateway has no scripted reply left")
        return self._script.pop(0)


def _is_number(value: Any) -> bool:
    # A bool is not a number here: `True == 1.0`, so it is rejected before any numeric test.
    return not isinstance(value, bool) and isinstance(value, int | float)


def _positive_finite(value: Any, *, whole: bool = False) -> bool:
    if not _is_number(value) or not math.isfinite(value) or value <= 0:
        return False
    return not whole or float(value).is_integer()


def _usage_figure(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _default_client_factory(*, max_retries: int, timeout: float) -> Any:
    """Build the SDK client. Imported here so nothing loads or connects at import time."""
    import anthropic

    return anthropic.Anthropic(
        api_key=os.environ.get("ANTHROPIC_API_KEY"),
        max_retries=max_retries,
        timeout=timeout,
    )


class RealGateway:
    """Anthropic SDK behind a per-process spend cap. Refuses unless it can read every number."""

    def __init__(self, config: Config, client_factory: ClientFactory | None = None) -> None:
        self._config = config
        self._factory = client_factory or _default_client_factory
        self._client: Any = None
        self._spent = 0.0

    @property
    def spent(self) -> float:
        """Estimated spend so far, in the cap's unit."""
        return self._spent

    def _checked_numbers(self) -> tuple[float, float, float, int, int, float]:
        cfg = self._config
        cap = cfg.live_cap_usd
        if not _is_number(cap) or not math.isfinite(cap) or cap < 0:
            raise BudgetUnreadable("live_cap_usd is not a finite number of 0 or more")
        if cap == 0:
            raise LiveCallsNotApproved("live_cap_usd is 0: no live call is approved")
        for name, whole in (
            ("token_cap", True),
            ("max_output_tokens", True),
            ("request_timeout_seconds", False),
        ):
            if not _positive_finite(getattr(cfg, name), whole=whole):
                raise BudgetUnreadable(f"{name} is not a finite number greater than 0")
        for name in ("price_per_input_token", "price_per_output_token"):
            if not _positive_finite(getattr(cfg, name)):
                raise PriceUnreadable(f"{name} is not a finite number greater than 0")
        return (
            float(cap),
            float(cfg.price_per_input_token),
            float(cfg.price_per_output_token),
            int(cfg.token_cap),
            int(cfg.max_output_tokens),
            float(cfg.request_timeout_seconds),
        )

    def complete(
        self,
        messages: Sequence[dict[str, Any]],
        *,
        system: str | None = None,
        tools: Sequence[dict[str, Any]] | None = None,
    ) -> GatewayResponse:
        cap, price_in, price_out, token_cap, max_out, timeout = self._checked_numbers()
        worst = token_cap * price_in + max_out * price_out
        if self._spent + worst > cap:
            raise LiveBudgetExceeded("worst-case estimate for this call would cross the live cap")

        if self._client is None:
            # max_retries=0: one complete() is one billed request, not up to three.
            self._client = self._factory(max_retries=0, timeout=timeout)

        kwargs: dict[str, Any] = {
            "model": self._config.model,
            "max_tokens": max_out,
            "messages": list(messages),
        }
        if system is not None:
            kwargs["system"] = system
        if tools:
            kwargs["tools"] = list(tools)

        try:
            reply = self._client.messages.create(**kwargs)
        except Exception:
            # The request may have reached the server: charge worst case, then re-raise.
            self._spent += worst
            raise

        usage = getattr(reply, "usage", None)
        used_in = getattr(usage, "input_tokens", None)
        used_out = getattr(usage, "output_tokens", None)
        if not (_usage_figure(used_in) and _usage_figure(used_out)):
            self._spent += worst
            raise UsageUnreadable("usage figures missing or invalid; charged at worst case")
        self._spent += used_in * price_in + used_out * price_out
        # Charged first: a refused reply was still billed.
        if getattr(reply, "stop_reason", None) == "max_tokens":
            raise ReplyUnusable("reply was cut off at max_output_tokens; charged, not returned")
        return self._to_response(reply, used_in + used_out)

    @staticmethod
    def _to_response(reply: Any, tokens: int) -> GatewayResponse:
        text_parts: list[str] = []
        tool_call: ToolCall | None = None
        for block in getattr(reply, "content", None) or []:
            kind = getattr(block, "type", None)
            if kind == "text":
                text_parts.append(getattr(block, "text", ""))
            elif kind == "tool_use":
                if tool_call is not None:
                    # One tool call per reply is all `GatewayResponse` can carry.
                    raise ReplyUnusable("reply asked for more than one tool; none was run")
                tool_call = ToolCall(
                    name=getattr(block, "name", ""),
                    arguments=dict(getattr(block, "input", None) or {}),
                )
        return GatewayResponse(text="".join(text_parts), tool_call=tool_call, tokens=tokens)
