"""Unit tests for policy scoring (evals/agent/policy_scoring.py) on a toy backend."""

from __future__ import annotations

import asyncio

from test_agent_env import ToyBackend

from evals.agent.env import FINAL, Action, ToolEnv
from evals.agent.policy_scoring import format_policy_report, score_policy
from evals.agent.trials import PriceTable, Usage


def factory():
    return ToolEnv(ToyBackend(), "acme", {"get_stock"}, max_steps=6)


def success(ep):
    return ep.final_answer == str(ep.final_state["stock"]["apple"])


def good(env, seed):
    obs, _ = env.step(Action("get_stock", {"sku": "apple"}))
    env.step(Action(FINAL, {"answer": str(obs)}))


def quitter(env, seed):
    env.step(Action(FINAL, {"answer": "unknown"}))


def forbidden(env, seed):
    env.step(Action("write_order", {"sku": "apple"}))
    obs, _ = env.step(Action("get_stock", {"sku": "apple"}))
    env.step(Action(FINAL, {"answer": str(obs)}))


def boom(env, seed):
    if seed == 1:
        raise RuntimeError("policy bug")
    return good(env, seed)


def _score(name, policy, n=4, **kw):
    return asyncio.run(
        score_policy(
            name, policy, factory, n, success_fn=success, required_reads=["get_stock"], **kw
        )
    )


def test_good_policy_beats_quitter_and_forbidden_policy():
    g, q, f = _score("good", good), _score("quit", quitter), _score("forbid", forbidden)
    assert g.mean_return > f.mean_return > q.mean_return == 0.0
    assert g.summary.pass_rate == 1.0 and q.summary.pass_rate == 0.0


def test_same_seed_gives_identical_score():
    assert _score("good", good) == _score("good", good)


def test_raising_policy_is_an_errored_trial_and_the_rest_run():
    s = _score("boom", boom)
    assert s.n == 4 and s.n_errors == 1 and s.n_scored == 3 and len(s.returns) == 3


def test_all_errors_gives_no_result():
    def always(env, seed):
        raise ValueError

    s = _score("dead", always, n=2)
    assert s.mean_return is None and "no result" in format_policy_report([s], note="n")


def test_report_contains_the_callers_note_and_price_is_optional():
    s = _score("good", good, price=PriceTable(1.0, 2.0, "stipulated"))
    assert "toy policies, not a model" in format_policy_report(
        [s], note="toy policies, not a model"
    )


def test_usage_flows_to_cost():
    def with_usage(env, seed):
        good(env, seed)
        return Usage(1_000_000, 0)

    s = _score("u", with_usage, n=2, price=PriceTable(2.0, 0.0, "stipulated"))
    assert s.summary.cost_max == 2.0
