"""Worker tool grants, enforced in code.

Two workers, each with its own tool: `lookup` may only search; `compose` may only
count characters. A worker asking for a tool outside its grant is refused here, not
by a sentence in a prompt. A refusal raises `ToolRefused`; it is never an empty
result, so "refused" and "found nothing" stay different terminal reasons.

Tenant scope comes from `config["configurable"]`, never from tool arguments. When it
cannot be read, `search_knowledge` refuses (`tenant_unreadable`): a check that cannot
run never widens access. A retriever that raises is caught here and surfaces as
`ToolFailed`, so the graph ends in an abstain (`tool_error`) instead of an exception.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

log = logging.getLogger(__name__)

WORKER_TOOLS: dict[str, set[str]] = {
    "lookup": {"search_knowledge"},
    "compose": {"count_chars"},
}

# Argument names a model may never supply (matched case-insensitively, at any depth).
FORBIDDEN_ARGS = frozenset({"tenant_id", "api_key", "token", "authorization"})

# (query, tenant_id) -> passages. Injected; the template does not wire a store here.
Retriever = Callable[[str, str | None], Awaitable[list[str]]]


class ToolRefused(Exception):  # noqa: N818 - the name is the contract
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class ToolFailed(Exception):  # noqa: N818 - the name is the contract
    """The tool itself failed (for example the retriever raised). Not a refusal."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


async def no_retriever(query: str, tenant_id: str | None) -> list[str]:
    """Shipped default: no passages. Every turn abstains with no_evidence until a
    real retriever is passed to build_graph(retriever=...)."""
    return []


def _forbidden_key(value: Any) -> str | None:
    if isinstance(value, dict):
        for key, inner in value.items():
            if str(key).lower() in FORBIDDEN_ARGS:
                return str(key)
            found = _forbidden_key(inner)
            if found:
                return found
    elif isinstance(value, (list, tuple)):
        for inner in value:
            found = _forbidden_key(inner)
            if found:
                return found
    return None


async def run_tool(
    worker: str,
    name: str,
    args: dict[str, Any] | None,
    config: dict[str, Any] | None,
    retriever: Retriever = no_retriever,
) -> Any:
    if args is None:
        args = {}
    if not isinstance(args, dict):
        raise ToolRefused("bad_arguments:not_a_mapping")
    if name not in WORKER_TOOLS.get(worker, set()):
        raise ToolRefused(f"tool_outside_grant:{worker}:{name}")
    bad = _forbidden_key(args)
    if bad:
        raise ToolRefused(f"forbidden_argument:{bad.lower()}")
    if name == "count_chars":
        text = args.get("text")
        if not isinstance(text, str):
            raise ToolRefused("bad_arguments:count_chars")
        return len(text)
    # A grant without a branch above must fail loudly, not fall into the retriever.
    if name != "search_knowledge":
        raise ToolRefused(f"tool_no_implementation:{name}")
    query = args.get("query")
    if not isinstance(query, str):
        raise ToolRefused("bad_arguments:search_knowledge")
    tenant_id = ((config or {}).get("configurable") or {}).get("tenant_id")
    if not isinstance(tenant_id, str) or not tenant_id.strip():
        raise ToolRefused("tenant_unreadable")
    try:
        passages = await retriever(query, tenant_id)
        result = list(passages)
        if not all(isinstance(p, str) for p in result):
            raise TypeError("retriever returned a non-string passage")
    except Exception as exc:
        # Class name only: a store error can carry a connection string or a query body.
        log.warning("supervisor.tool_error tool=%s error_class=%s", name, type(exc).__name__)
        raise ToolFailed("retriever_failed") from None
    return result
