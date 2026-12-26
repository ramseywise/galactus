"""The budget meter fails closed: unknown price, unreadable usage or a passed ceiling stop the run."""

from __future__ import annotations

import math

import pytest

from core.research.budget import Budget, BudgetConfigError, BudgetStop


def price(model, i, o):
    # dollars per token: 1e-6 in, 5e-6 out; only model "m" is priced
    return None if model != "m" else (i * 1.0 + o * 5.0) / 1e6


def make(**kw):
    args = {
        "model": "m",
        "max_usd": 0.05,
        "max_steps": 3,
        "max_input_tokens": 20000,
        "max_output_tokens": 1000,
        "price_fn": price,
    }
    args.update(kw)
    return Budget(**args)


def stop_reason(fn, *a, **k):
    with pytest.raises(BudgetStop) as e:
        fn(*a, **k)
    return e.value.reason


def test_unpriced_model_refuses_to_construct():
    with pytest.raises(BudgetConfigError):
        make(model="other")


def test_nan_and_nonpositive_caps_refuse_to_construct():
    for field in ("max_usd", "max_steps", "max_input_tokens", "max_output_tokens"):
        for bad in (math.nan, 0, -1, math.inf):
            with pytest.raises(BudgetConfigError):
                make(**{field: bad})


def test_step_cap_stops_after_n_steps():
    b = make(max_steps=2)
    b.charge_step("search")
    b.charge_step("read")
    assert stop_reason(b.charge_step, "read") == "step_cap"


def test_usd_ceiling_stops_before_next_call():
    b = make(max_usd=0.05)
    b.before_model_call(100, 100)
    b.charge_model_call((10000, 1000))  # 0.015
    b.charge_model_call((10000, 1000))  # 0.030
    assert stop_reason(b.before_model_call, 20000, 1000) == "usd_ceiling"


def test_estimate_over_remaining_ceiling_refuses_the_call():
    b = make(max_usd=0.05)
    b.charge_model_call((20000, 1000))  # 0.025
    b.charge_model_call((5000, 0))  # 0.030 spent, 0.020 left
    b.before_model_call(20000, 1000, is_cite=True)  # est 10000 in + 1000 out = 0.015, fits
    assert stop_reason(b.before_model_call, 40000, 1000, True) == "usd_ceiling"  # est 0.025 > 0.020


def test_oversize_prompt_refuses_on_input_cap():
    b = make()
    assert stop_reason(b.before_model_call, 40001, 100) == "input_cap"
    b.before_model_call(40000, 100, is_cite=True)


@pytest.mark.parametrize("usage", [(None, 10), (10, None), (None, None)])
def test_missing_token_count_sets_unmetered_and_stops(usage):
    b = make()
    assert stop_reason(b.charge_model_call, usage) == "unreadable_usage"
    assert b.unmetered


def test_unmetered_is_sticky_and_refuses_every_later_call():
    b = make()
    b.note_model_error()
    for is_cite in (False, True):
        assert stop_reason(b.before_model_call, 10, 10, is_cite) == "unmetered"


def test_nan_cost_stops_the_run():
    b = make(price_fn=lambda m, i, o: 0.0 if (i, o) in ((0, 0), (20000, 1000)) else math.nan)
    assert stop_reason(b.charge_model_call, (5, 5)) == "unreadable_usage"
    assert b.unmetered and b.spent_usd == 0.0


def test_negative_cost_stops_the_run():
    b = make(price_fn=lambda m, i, o: 0.0 if (i, o) in ((0, 0), (20000, 1000)) else -1.0)
    assert stop_reason(b.charge_model_call, (5, 5)) == "unreadable_usage"
    assert b.unmetered


def test_failing_price_fn_stops_the_run():
    state = {"n": 0}

    def flaky(m, i, o):
        state["n"] += 1
        if state["n"] > 2:  # construction reads the zero price and the reserve
            raise RuntimeError("table unavailable")
        return 0.0

    b = make(price_fn=flaky)
    assert stop_reason(b.charge_model_call, (5, 5)) == "unreadable_usage"
    assert b.unmetered
    assert stop_reason(b.before_model_call, 10, 10) == "unmetered"


def test_model_error_sets_unmetered():
    b = make()
    assert not b.unmetered
    b.note_model_error()
    assert b.unmetered


def test_non_ascii_text_estimate_uses_utf8_bytes():
    b = make(max_input_tokens=100)
    text = "é" * 100  # 100 characters, 200 bytes -> 100 tokens estimated
    b.before_model_call(len(text.encode("utf-8")), 10, is_cite=True)
    assert (
        stop_reason(b.before_model_call, len((text + "é").encode("utf-8")), 10, True) == "input_cap"
    )


def test_cjk_prompt_estimate_is_at_least_the_char_count():
    text = "研究" * 50  # 100 characters, 300 bytes
    est_tokens = -(-len(text.encode("utf-8")) // 2)
    assert est_tokens >= len(text)
    b = make(max_input_tokens=est_tokens - 1)
    assert stop_reason(b.before_model_call, len(text.encode("utf-8")), 10, True) == "input_cap"


def test_non_cite_call_is_refused_when_it_would_eat_the_cite_reserve():
    b = make(max_usd=0.05)  # reserve = 0.025
    b.before_model_call(2000, 100, is_cite=False)  # 0.001 + 0.0005 + 0.025 fits
    b.charge_model_call((10000, 2000))  # 0.020 spent
    assert stop_reason(b.before_model_call, 20000, 1000, False) == "usd_ceiling"
    b.before_model_call(20000, 1000, is_cite=True)  # the cite call itself is allowed


def test_budget_refuses_to_construct_when_ceiling_below_cite_reserve():
    with pytest.raises(BudgetConfigError):
        make(max_usd=0.02)  # reserve is 0.025


def test_search_cost_counts_toward_the_ceiling():
    b = make(max_usd=0.05)  # reserve 0.025, so 0.025 is spendable
    b.charge_search(0.01)
    b.charge_search(0.01)
    assert b.spent_usd == pytest.approx(0.02)
    assert stop_reason(b.charge_search, 0.01) == "usd_ceiling"
    assert b.spent_usd == pytest.approx(0.02)  # a refused search is not charged


def test_search_cannot_consume_cite_reserve():
    b = make(max_usd=0.05)
    b.charge_search(0.024)
    assert stop_reason(b.charge_search, 0.002) == "usd_ceiling"
    b.before_model_call(20000, 1000, is_cite=True)  # one cite call stays affordable
    assert b.max_usd - b.spent_usd >= b.cite_reserve_usd


def test_nan_search_price_stops_the_run():
    for bad in (math.nan, math.inf, -0.01):
        b = make()
        assert stop_reason(b.charge_search, bad) == "unreadable_usage"
        assert b.unmetered and b.spent_usd == 0.0
