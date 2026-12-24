import socket

import pytest
from pydantic import BaseModel

from prototyper.meter import Meter, estimate_run_cost
from prototyper.ports import (
    AnthropicPort,
    GuardedPort,
    LiveCallBlocked,
    LivePortRefused,
    ModelResult,
    SpendCeilingExceeded,
    Usage,
    ZeroUsageFromPaidPort,
    live_enabled,
)
from prototyper.prices import UnpricedModel, price_for
from prototyper.scripted import ScriptedModelPort


class _Schema(BaseModel):
    x: int = 0


class _PaidFake:
    name = "paid-fake"
    is_paid = True

    def __init__(self):
        self.called = 0

    def complete(self, *, node, system, user, schema):
        self.called += 1
        return ModelResult(parsed={}, usage=Usage("claude-sonnet-5-5", 1000, 1000))


def _call(port):
    return port.complete(node="n", system="s", user="u", schema=_Schema)


def test_paid_port_blocked_when_not_live():
    fake = _PaidFake()
    with pytest.raises(LiveCallBlocked):
        _call(GuardedPort(fake, live=False, meter=Meter(1.0)))
    assert fake.called == 0


def test_live_port_without_a_key_refuses_without_network(monkeypatch):
    def no_socket(*a, **k):
        raise AssertionError("network attempted")

    monkeypatch.setattr(socket, "socket", no_socket)
    meter = Meter(1.0)
    with pytest.raises(LivePortRefused, match="ANTHROPIC_API_KEY is not set"):
        _call(GuardedPort(AnthropicPort({}), live=True, meter=meter))
    assert meter.spent == 0.0


def test_live_enabled_requires_env_and_no_dry_run():
    assert live_enabled({"PROTOTYPER_LIVE": "1"}, dry_run=False)
    assert not live_enabled({"PROTOTYPER_LIVE": "1"}, dry_run=True)
    assert not live_enabled({}, dry_run=False)
    assert not live_enabled({"PROTOTYPER_LIVE": "0"}, dry_run=False)


def test_guard_charges_meter_for_paid_live_call():
    meter = Meter(1.0)
    _call(GuardedPort(_PaidFake(), live=True, meter=meter))
    assert meter.spent == pytest.approx(1000 * 2.0 / 1e6 + 1000 * 10.0 / 1e6)


def test_meter_raises_with_spent_and_stops_further_charges():
    meter = Meter(0.005)
    big = Usage("claude-sonnet-5-5", 1000, 1000)  # 0.012
    with pytest.raises(SpendCeilingExceeded) as exc:
        meter.charge(big)
    assert exc.value.spent == pytest.approx(0.012)
    with pytest.raises(SpendCeilingExceeded):
        meter.charge(Usage("claude-sonnet-5-5", 0, 0))


def test_meter_seeded_near_ceiling_raises_on_next_nonzero_charge():
    meter = Meter(1.0, spent=1.0 - 1e-9)
    assert meter.spent == pytest.approx(1.0 - 1e-9)
    with pytest.raises(SpendCeilingExceeded):
        meter.charge(Usage("claude-sonnet-5-5", 10, 10))


def test_meter_zero_ceiling_allows_zero_cost_scripted_calls():
    meter = Meter(0.0)
    meter.charge(Usage("scripted"))
    assert meter.spent == 0.0


def test_meter_seeded_value_is_reported():
    assert Meter(5.0, spent=1.25).spent == 1.25


def test_unpriced_model_raises():
    with pytest.raises(UnpricedModel):
        price_for("claude-unknown-9")
    with pytest.raises(UnpricedModel):
        Meter(1.0).charge(Usage("claude-unknown-9", 1, 1))
    with pytest.raises(UnpricedModel):
        estimate_run_cost("claude-unknown-9")


def test_estimate_run_cost_nominal_and_worst():
    assert estimate_run_cost("claude-sonnet-5-5", nominal=True) == pytest.approx(
        70_000 * 2.00 / 1e6 + 15_000 * 10.00 / 1e6
    )
    assert estimate_run_cost("claude-sonnet-5-5", nominal=True) == pytest.approx(0.29)
    assert estimate_run_cost("claude-sonnet-5-5", nominal=False) == pytest.approx(
        190_000 * 2.00 / 1e6 + 40_000 * 10.00 / 1e6
    )


def test_scripted_unscripted_node_raises_naming_node():
    port = ScriptedModelPort({"a": [{"x": 1}]})
    with pytest.raises(KeyError, match="zzz"):
        _call_node(port, "zzz")


def _call_node(port, node):
    return port.complete(node=node, system="s", user="u", schema=_Schema)


def test_scripted_list_consumed_in_order_then_exhausted():
    port = ScriptedModelPort({"a": [{"x": 1}, {"x": 2}]})
    assert _call_node(port, "a").parsed == {"x": 1}
    assert _call_node(port, "a").parsed == {"x": 2}
    with pytest.raises(RuntimeError, match="exhausted"):
        _call_node(port, "a")
    assert [c[0] for c in port.calls] == ["a", "a", "a"]  # the exhausted call is recorded too


def test_scripted_callable_and_call_hash_and_not_paid():
    port = ScriptedModelPort({"a": lambda s, u: {"echo": s + u}})
    r = _call_node(port, "a")
    assert r.parsed == {"echo": "su"}
    assert r.usage.input_tokens == 0
    assert port.is_paid is False and port.name == "scripted"
    assert len(port.calls[0][1]) == 64


class _ZeroUsagePaid(_PaidFake):
    def complete(self, *, node, system, user, schema):
        self.called += 1
        return ModelResult(parsed={}, usage=Usage("claude-sonnet-5-5"))


def test_paid_port_with_zero_usage_raises():
    meter = Meter(1.0)
    with pytest.raises(ZeroUsageFromPaidPort):
        _call(GuardedPort(_ZeroUsagePaid(), live=True, meter=meter))
    assert meter.spent == 0.0


def test_zero_usage_error_is_not_retried_by_structured_call(tmp_path):
    from prototyper.calls import structured_call
    from prototyper.trace import Tracer

    fake = _ZeroUsagePaid()
    sleeps = []
    with Tracer(tmp_path) as tr, pytest.raises(ZeroUsageFromPaidPort):
        structured_call(
            GuardedPort(fake, live=True, meter=Meter(1.0)),
            node="n",
            system="s",
            user="u",
            schema=_Schema,
            tracer=tr,
            sleep=sleeps.append,
        )
    assert fake.called == 1 and sleeps == []


def test_scripted_port_stays_free_through_guard():
    meter = Meter(0.0)
    port = ScriptedModelPort({"n": [{"x": 1}]})
    _call(GuardedPort(port, live=False, meter=meter))
    assert meter.spent == 0.0
