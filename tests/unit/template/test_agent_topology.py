"""agent_topology is declared like the other derived choices, and its validator only lets
`supervisor` through for the LangGraph Python agent."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from jinja2 import Environment

COPIER = yaml.safe_load((Path(__file__).resolve().parents[3] / "copier.yaml").read_text())


def test_agent_topology_declared_like_the_other_derived_choices() -> None:
    question = COPIER["agent_topology"]
    assert question["when"] is False
    assert question["default"] == "single"
    assert set(question["choices"]) == {"single", "supervisor"}
    keys = list(COPIER)
    assert keys.index("primary_chat_agent") < keys.index("agent_topology")
    assert keys.index("agent_topology") < keys.index("frontend_backend_topology")


def _validate(topology: str, agent: str) -> str:
    template = Environment().from_string(COPIER["agent_topology"]["validator"])
    return template.render(agent_topology=topology, primary_chat_agent=agent).strip()


@pytest.mark.parametrize("agent", ["adk_agent", "both", "none"])
def test_validator_rejects_supervisor_unless_langgraph(agent: str) -> None:
    assert "lg_agent" in _validate("supervisor", agent)


def test_validator_accepts_supervisor_with_langgraph_and_single_everywhere() -> None:
    assert _validate("supervisor", "lg_agent") == ""
    for agent in ("lg_agent", "adk_agent", "both", "none"):
        assert _validate("single", agent) == ""
