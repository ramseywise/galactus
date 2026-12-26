"""Pins how the scaffold's ADK `mcp_tools.py` constructs `McpToolset`.

Findings (google-adk 2.17.1 with `[mcp]` extra, observed 2026-12-26):
- `McpToolset(connection_params=StdioConnectionParams(...))` constructs without
  spawning the stdio server: construction is lazy, the session opens on first tool listing.
- The stdio params are kept as passed (command, args, timeout).
- `McpToolset` is a `BaseToolset`, the return type the scaffold's `get_mcp_toolset` declares.
- The `[mcp]` extra is needed: google-adk 2.x no longer pulls `mcp` by default.

No server, no network. Run with `make test-learning`.
"""

from __future__ import annotations

import pytest
from google.adk.tools.base_toolset import BaseToolset
from google.adk.tools.mcp_tool.mcp_session_manager import StdioConnectionParams
from google.adk.tools.mcp_tool.mcp_toolset import McpToolset
from mcp import StdioServerParameters

pytestmark = pytest.mark.learning


def _toolset() -> McpToolset:
    return McpToolset(
        connection_params=StdioConnectionParams(
            server_params=StdioServerParameters(
                command="uv",
                args=["run", "--project", "mcp/example", "example"],
            ),
            timeout=30.0,
        )
    )


def test_stdio_toolset_constructs_without_spawning_a_server():
    toolset = _toolset()
    assert isinstance(toolset, BaseToolset)


def test_stdio_params_are_kept_as_passed():
    params = _toolset()._connection_params
    assert isinstance(params, StdioConnectionParams)
    assert params.timeout == 30.0
    assert params.server_params.command == "uv"
    assert params.server_params.args == ["run", "--project", "mcp/example", "example"]
