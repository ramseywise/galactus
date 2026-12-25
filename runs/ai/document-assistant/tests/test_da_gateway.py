"""Gateway tests. The SDK client is only ever a stub here; no network, no key, no live call."""

from __future__ import annotations

import math
from types import SimpleNamespace
from typing import Any

import pytest
from document_assistant.config import SHIPPED_CONFIG, Config, load_config
from document_assistant.gateway import (
    BudgetUnreadable,
    FakeGateway,
    LiveBudgetExceeded,
    LiveCallsNotApproved,
    PriceUnreadable,
    RealGateway,
    ReplyUnusable,
    ScriptExhausted,
    UsageUnreadable,
)
from document_assistant.records import GatewayResponse

MESSAGES = [{"role": "user", "content": "hi"}]

# Fake figures: worst case per call = 100 * 0.01 + 10 * 0.02 = 1.2.
TOKEN_CAP = 100
MAX_OUT = 10
PRICE_IN = 0.01
PRICE_OUT = 0.02
WORST = TOKEN_CAP * PRICE_IN + MAX_OUT * PRICE_OUT


def make_config(**over: Any) -> Config:
    base = {
        **SHIPPED_CONFIG,
        "live_cap_usd": 100.0,
        "token_cap": TOKEN_CAP,
        "max_output_tokens": MAX_OUT,
        "request_timeout_seconds": 7,
        "price_per_input_token": PRICE_IN,
        "price_per_output_token": PRICE_OUT,
    }
    return load_config(base).model_copy(update=over)


def reply(input_tokens: Any = 10, output_tokens: Any = 5, *, usage: bool = True) -> SimpleNamespace:
    content = [SimpleNamespace(type="text", text="hello")]
    if not usage:
        return SimpleNamespace(content=content)
    return SimpleNamespace(
        content=content,
        usage=SimpleNamespace(input_tokens=input_tokens, output_tokens=output_tokens),
    )


class StubClient:
    """Stands in for the SDK client. Each scripted item is a reply or an exception."""

    def __init__(self, script: list[Any]) -> None:
        self._script = list(script)
        self.requests: list[dict[str, Any]] = []
        self.messages = self

    def create(self, **kwargs: Any) -> Any:
        self.requests.append(kwargs)
        item = self._script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class StubFactory:
    def __init__(self, script: list[Any]) -> None:
        self.client = StubClient(script)
        self.calls: list[dict[str, Any]] = []

    def __call__(self, **kwargs: Any) -> StubClient:
        self.calls.append(kwargs)
        return self.client


def failing_factory(**_: Any) -> Any:
    raise AssertionError("the client factory must not be called")


# --- shipped config ---------------------------------------------------------------------


def test_shipped_config_refuses_live_calls_and_builds_no_client() -> None:
    gateway = RealGateway(load_config(), client_factory=failing_factory)
    with pytest.raises(LiveCallsNotApproved):
        gateway.complete(MESSAGES)


def test_shipped_cap_is_zero() -> None:
    assert load_config().live_cap_usd == 0.0


def test_load_config_without_live_cap_raises_budget_unreadable_at_load() -> None:
    raw = {k: v for k, v in SHIPPED_CONFIG.items() if k != "live_cap_usd"}
    with pytest.raises(BudgetUnreadable):
        load_config(raw)
    assert not issubclass(BudgetUnreadable, LiveCallsNotApproved)
    assert not issubclass(LiveCallsNotApproved, BudgetUnreadable)


# --- client construction ----------------------------------------------------------------


def test_factory_gets_no_retries_and_the_configured_timeout() -> None:
    factory = StubFactory([reply()])
    RealGateway(make_config(), client_factory=factory).complete(MESSAGES)
    assert factory.calls == [{"max_retries": 0, "timeout": 7.0}]


def test_stub_receives_max_tokens_equal_to_max_output_tokens() -> None:
    factory = StubFactory([reply()])
    RealGateway(make_config(), client_factory=factory).complete(MESSAGES)
    assert factory.client.requests[0]["max_tokens"] == MAX_OUT


def test_good_reply_is_parsed_and_tokens_are_input_plus_output() -> None:
    factory = StubFactory([reply(10, 5)])
    result = RealGateway(make_config(), client_factory=factory).complete(MESSAGES)
    assert result.text == "hello"
    assert result.tokens == 15
    assert result.tool_call is None


def test_a_refusing_gateway_can_be_constructed_without_calling_the_factory() -> None:
    RealGateway(make_config(live_cap_usd=0.0), client_factory=failing_factory)


# --- spend ------------------------------------------------------------------------------


def test_spend_after_a_good_call_is_tokens_times_prices() -> None:
    factory = StubFactory([reply(10, 5)])
    gateway = RealGateway(make_config(), client_factory=factory)
    gateway.complete(MESSAGES)
    assert gateway.spent == pytest.approx(10 * PRICE_IN + 5 * PRICE_OUT)


def test_sdk_exception_is_reraised_and_charged_at_worst_case() -> None:
    boom = RuntimeError("provider down")
    factory = StubFactory([boom, reply()])
    # Room for one worst-case call but not two.
    gateway = RealGateway(make_config(live_cap_usd=1.5 * WORST), client_factory=factory)
    with pytest.raises(RuntimeError, match="provider down"):
        gateway.complete(MESSAGES)
    assert gateway.spent == pytest.approx(WORST)
    with pytest.raises(LiveBudgetExceeded):
        gateway.complete(MESSAGES)
    assert len(factory.client.requests) == 1


def test_tiny_cap_lets_a_first_call_through_and_refuses_the_one_that_would_cross() -> None:
    factory = StubFactory([reply(10, 5), reply()])
    gateway = RealGateway(make_config(live_cap_usd=WORST), client_factory=factory)
    gateway.complete(MESSAGES)
    with pytest.raises(LiveBudgetExceeded):
        gateway.complete(MESSAGES)
    assert len(factory.client.requests) == 1


@pytest.mark.parametrize("bad", [True, -1, "5"], ids=["bool", "negative", "string"])
@pytest.mark.parametrize("side", ["input", "output"])
def test_bad_usage_figure_raises_usage_unreadable(side: str, bad: Any) -> None:
    factory = StubFactory([reply(bad if side == "input" else 5, bad if side == "output" else 5)])
    gateway = RealGateway(make_config(), client_factory=factory)
    with pytest.raises(UsageUnreadable):
        gateway.complete(MESSAGES)
    assert gateway.spent == pytest.approx(WORST)


def test_missing_usage_raises_and_is_counted_at_worst_case() -> None:
    factory = StubFactory([reply(usage=False), reply()])
    gateway = RealGateway(make_config(live_cap_usd=1.5 * WORST), client_factory=factory)
    with pytest.raises(UsageUnreadable):
        gateway.complete(MESSAGES)
    # Refused with the cap under two worst-case calls: the first was counted, not zeroed.
    with pytest.raises(LiveBudgetExceeded):
        gateway.complete(MESSAGES)


# --- numbers read before any call -------------------------------------------------------

BAD_NUMBERS = {
    "missing": None,
    "zero": 0,
    "negative": -1,
    "true": True,
    "nan": math.nan,
}


@pytest.mark.parametrize("case", list(BAD_NUMBERS))
@pytest.mark.parametrize("field", ["token_cap", "max_output_tokens", "request_timeout_seconds"])
def test_unreadable_cap_figure_raises_budget_unreadable_and_builds_no_client(
    field: str, case: str
) -> None:
    gateway = RealGateway(make_config(**{field: BAD_NUMBERS[case]}), client_factory=failing_factory)
    with pytest.raises(BudgetUnreadable):
        gateway.complete(MESSAGES)


@pytest.mark.parametrize("field", ["token_cap", "max_output_tokens"])
def test_a_fractional_token_figure_raises_budget_unreadable(field: str) -> None:
    gateway = RealGateway(make_config(**{field: 1.5}), client_factory=failing_factory)
    with pytest.raises(BudgetUnreadable):
        gateway.complete(MESSAGES)


@pytest.mark.parametrize(
    "cap",
    ["abc", math.nan, math.inf, -math.inf, -1.0, None],
    ids=["non-numeric", "nan", "inf", "-inf", "negative", "missing"],
)
def test_unreadable_live_cap_raises_budget_unreadable(cap: Any) -> None:
    gateway = RealGateway(make_config(live_cap_usd=cap), client_factory=failing_factory)
    with pytest.raises(BudgetUnreadable):
        gateway.complete(MESSAGES)


@pytest.mark.parametrize("cap", [True, False])
def test_a_bool_cap_raises_budget_unreadable_and_the_stub_is_untouched(cap: bool) -> None:
    factory = StubFactory([reply()])
    gateway = RealGateway(make_config(live_cap_usd=cap), client_factory=factory)
    with pytest.raises(BudgetUnreadable):
        gateway.complete(MESSAGES)
    assert factory.calls == []
    assert factory.client.requests == []


@pytest.mark.parametrize("case", list(BAD_NUMBERS))
@pytest.mark.parametrize("field", ["price_per_input_token", "price_per_output_token"])
def test_unreadable_price_raises_price_unreadable_and_the_stub_is_untouched(
    field: str, case: str
) -> None:
    factory = StubFactory([reply()])
    gateway = RealGateway(make_config(**{field: BAD_NUMBERS[case]}), client_factory=factory)
    with pytest.raises(PriceUnreadable):
        gateway.complete(MESSAGES)
    assert factory.calls == []
    assert factory.client.requests == []


# --- fake gateway -----------------------------------------------------------------------


def test_fake_gateway_replays_in_order_and_records_calls() -> None:
    fake = FakeGateway([GatewayResponse(text="a", tokens=3), GatewayResponse(text="b")])
    assert fake.complete(MESSAGES, system="s").text == "a"
    assert fake.complete(MESSAGES).text == "b"
    assert len(fake.calls) == 2
    assert fake.calls[0]["system"] == "s"


def test_fake_gateway_with_an_exhausted_script_raises_script_exhausted() -> None:
    fake = FakeGateway([GatewayResponse(text="only")])
    fake.complete(MESSAGES)
    with pytest.raises(ScriptExhausted):
        fake.complete(MESSAGES)
    assert len(fake.calls) == 2


def test_a_cap_below_one_worst_case_refuses_the_first_call_and_builds_no_client() -> None:
    gateway = RealGateway(make_config(live_cap_usd=WORST / 2), client_factory=failing_factory)
    with pytest.raises(LiveBudgetExceeded):
        gateway.complete(MESSAGES)
    assert gateway.spent == 0.0


def test_system_tools_and_model_reach_the_sdk_call() -> None:
    factory = StubFactory([reply()])
    config = make_config()
    tools = [{"name": "lookup", "input_schema": {"type": "object"}}]
    RealGateway(config, client_factory=factory).complete(MESSAGES, system="be brief", tools=tools)
    sent = factory.client.requests[0]
    assert sent["system"] == "be brief"
    assert sent["tools"] == tools
    assert sent["model"] == config.model
    assert sent["messages"] == MESSAGES


def test_no_system_and_no_tools_are_left_out_of_the_sdk_call() -> None:
    factory = StubFactory([reply()])
    RealGateway(make_config(), client_factory=factory).complete(MESSAGES)
    assert "system" not in factory.client.requests[0]
    assert "tools" not in factory.client.requests[0]


def tool_block(name: str = "lookup") -> SimpleNamespace:
    return SimpleNamespace(type="tool_use", name=name, input={"q": "x"})


def test_a_tool_use_block_is_parsed_into_the_tool_call() -> None:
    good = reply()
    good.content.append(tool_block())
    factory = StubFactory([good])
    out = RealGateway(make_config(), client_factory=factory).complete(MESSAGES)
    assert out.tool_call is not None
    assert out.tool_call.name == "lookup"
    assert out.tool_call.arguments == {"q": "x"}
    assert out.text == "hello"


def test_a_reply_cut_off_at_the_output_limit_is_refused_and_still_charged() -> None:
    cut = reply()
    cut.stop_reason = "max_tokens"
    gateway = RealGateway(make_config(), client_factory=StubFactory([cut]))
    with pytest.raises(ReplyUnusable):
        gateway.complete(MESSAGES)
    assert gateway.spent == pytest.approx(10 * PRICE_IN + 5 * PRICE_OUT)


def test_a_reply_asking_for_two_tools_is_refused_and_still_charged() -> None:
    two = reply()
    two.content.extend([tool_block("a"), tool_block("b")])
    gateway = RealGateway(make_config(), client_factory=StubFactory([two]))
    with pytest.raises(ReplyUnusable):
        gateway.complete(MESSAGES)
    assert gateway.spent == pytest.approx(10 * PRICE_IN + 5 * PRICE_OUT)
