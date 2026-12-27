"""The ADK prompt names the tool the ADK agent really receives (#104).

The agent has no tools of its own: it consumes the MCP server. The prompt once said
`search_knowledge_base` while the server exposes `search_articles`.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SERVER = ROOT / "template" / "mcp" / "{{ py_mcp_server_slug }}" / "src" / "server.py.jinja"
ADK = (
    ROOT
    / "template"
    / "_scaffold"
    / "{{ py_project_root }}"
    / "{{ ai_source_root }}"
    / "agents"
    / "{{ adk_agent_dir }}"
)
CALLBACKS = ADK / "callbacks.py"
PROMPT = ADK / "prompts" / "rag_agent.txt"


def _server_tool() -> str:
    m = re.search(r"@mcp\.tool\(.*?\)\n(?:async )?def (\w+)", SERVER.read_text(), re.S)
    assert m, "no @mcp.tool function found in the MCP server"
    return m.group(1)


def test_callback_strips_the_tool_the_server_exposes() -> None:
    m = re.search(r'^_KB_TOOL_NAME = "(\w+)"', CALLBACKS.read_text(), re.M)
    assert m, "callbacks.py has no _KB_TOOL_NAME"
    assert m.group(1) == _server_tool()


def test_prompt_names_only_the_tool_the_agent_receives() -> None:
    server_tool = _server_tool()
    names_in_prompt = set(re.findall(r"\bsearch_\w+", PROMPT.read_text()))
    assert names_in_prompt == {server_tool}, (
        f"prompt names {names_in_prompt}, the agent receives {server_tool}"
    )
