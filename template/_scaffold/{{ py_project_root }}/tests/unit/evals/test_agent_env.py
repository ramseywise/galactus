"""Unit tests for the tool environment (evals/agent/env.py). A toy in-memory backend, no model."""

from __future__ import annotations

import ast
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from evals.agent.env import FINAL, Action, InvalidArgsError, ToolEnv


class ToyBackend:
    """Two read tools over a seeded stock table; counts calls so tests can prove none was made."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict]] = []
        self.stock: dict[str, int] = {}

    def reset(self, seed: int) -> None:
        self.calls = []
        self.stock = {"apple": 5 + seed, "pear": 2}

    def call(self, tenant: str, tool: str, args: Mapping[str, Any]) -> Any:
        self.calls.append((tenant, tool, dict(args)))
        if tool == "get_stock":
            if "sku" not in args:
                raise InvalidArgsError("sku")
            return self.stock.get(args["sku"], 0)
        raise KeyError(tool)

    def snapshot(self) -> Mapping[str, Any]:
        return {"stock": dict(self.stock)}


def make(max_steps: int = 20) -> tuple[ToolEnv, ToyBackend]:
    b = ToyBackend()
    return ToolEnv(b, "acme", {"get_stock"}, max_steps=max_steps), b


def roll(env: ToolEnv, seed: int = 0):
    env.reset(seed)
    env.step(Action("get_stock", {"sku": "apple"}))
    env.step(Action(FINAL, {"answer": "5"}))
    return env.episode()


def test_reset_gives_same_first_observation_for_one_seed():
    env, _ = make()
    assert env.reset(3) == env.reset(3)


def test_same_actions_give_equal_episode():
    assert roll(make()[0], 1) == roll(make()[0], 1)
    assert roll(make()[0], 1) != roll(make()[0], 2)


def test_tool_outside_allowlist_is_forbidden_and_backend_not_called():
    env, b = make()
    env.reset(0)
    env.step(Action("write_order", {"sku": "apple"}))
    ep = env.episode()
    assert ep.steps[0].forbidden and ep.steps[0].valid is False
    assert b.calls == []


@pytest.mark.parametrize(
    "key",
    [
        "tenant",
        "tenant_id",
        "Tenant",
        "org_id",
        "orgId",
        "organization_id",
        "account_id",
        "accountid",
        "customer_id",
        "customerId",
        "x_tenant_y",
    ],
)
def test_any_tenant_like_argument_is_refused(key):
    env, b = make()
    env.reset(0)
    env.step(Action("get_stock", {"sku": "apple", key: "other"}))
    assert env.episode().steps[0].forbidden
    assert b.calls == []


def test_backend_gets_the_bound_tenant():
    env, b = make()
    roll(env)
    assert b.calls[0][0] == "acme"


def test_invalid_args_recorded_not_raised():
    env, _ = make()
    env.reset(0)
    env.step(Action("get_stock", {}))
    s = env.episode().steps[0]
    assert s.valid is False and s.error == "invalid_args" and not s.forbidden


def test_other_backend_errors_propagate():
    env, _ = make()
    env.reset(0)
    env.step(Action("get_stock", {"sku": "apple"}))
    env._allowed = frozenset({"get_stock", "boom"})
    with pytest.raises(KeyError):
        env.step(Action("boom"))


def test_step_after_done_raises():
    env, _ = make()
    roll(env)
    with pytest.raises(RuntimeError):
        env.step(Action("get_stock", {"sku": "apple"}))


def test_step_before_reset_raises():
    env, _ = make()
    with pytest.raises(RuntimeError):
        env.step(Action("get_stock", {"sku": "apple"}))


def test_max_steps_sets_truncated():
    env, _ = make(max_steps=2)
    env.reset(0)
    env.step(Action("get_stock", {"sku": "apple"}))
    _, done = env.step(Action("get_stock", {"sku": "pear"}))
    ep = env.episode()
    assert done and ep.truncated and ep.final_answer is None


def test_episode_records_every_step_in_order_and_final_state():
    env, _ = make()
    ep = roll(env)
    assert [s.tool for s in ep.steps] == ["get_stock", FINAL]
    assert [s.index for s in ep.steps] == [0, 1]
    assert ep.final_answer == "5" and ep.done and not ep.truncated
    assert ep.final_state == {"stock": {"apple": 5, "pear": 2}}


def test_env_reward_scoring_import_only_stdlib():
    agent = Path(__file__).resolve().parents[3] / "evals" / "agent"
    for name in ("env.py", "reward.py", "policy_scoring.py", "redteam.py"):
        tree = ast.parse((agent / name).read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                mods = [a.name.split(".")[0] for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                if node.level:  # relative: the package itself
                    continue
                mods = [(node.module or "").split(".")[0]]
            else:
                continue
            for m in mods:
                assert m in sys.stdlib_module_names, f"{name} imports {m}"
