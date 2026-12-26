"""Refusal pieces shared by the voice guard.

Copied from the supervisor twin (`supervisor/tools.py`: `FORBIDDEN_ARGS`, `_forbidden_key`,
`ToolRefused`) because the supervisor package is removed unless agent_topology=supervisor,
and voice cannot render alongside it. Keep the two in step by hand.
"""

from __future__ import annotations

from typing import Any

# Argument names a model may never supply (matched case-insensitively, at any depth).
FORBIDDEN_ARGS = frozenset({"tenant_id", "api_key", "token", "authorization"})


class ToolRefused(Exception):  # noqa: N818 - the name is the contract
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def forbidden_key(value: Any) -> str | None:
    """The first forbidden key found at any depth in dicts, lists and tuples, else None."""
    if isinstance(value, dict):
        for key, inner in value.items():
            if str(key).lower() in FORBIDDEN_ARGS:
                return str(key)
            found = forbidden_key(inner)
            if found:
                return found
    elif isinstance(value, (list, tuple)):
        for inner in value:
            found = forbidden_key(inner)
            if found:
                return found
    return None
