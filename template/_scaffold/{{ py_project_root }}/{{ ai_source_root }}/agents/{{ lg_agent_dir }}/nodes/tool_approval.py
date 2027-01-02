"""Human approval of an MCP write, then the one execution (agent-safety.md section 5).

`generate_node` never runs a write: the gate records a pending approval and the loop gets
"approval pending, not executed". This node is the only place a write runs.

- `interrupt(...)` sits above everything else; the node re-runs from its top on resume, so
  nothing before it but a pure payload builder.
- After resume it reads the STORED row by approval id. Requester, thread, tool and args
  come from that row, never from state or the resume request (the resume carries no
  grant; its config holds the thread id plus the requester id read from the stored row).
- Order: a row with `sent_at` is `already sent` (no tool, no evaluate); a consumed row
  with no `sent_at` is `outcome unknown`; only an unconsumed row is evaluated, WITHOUT
  consuming; the tool is resolved BEFORE the row is consumed; a tool that cannot be resolved
  (UNAVAILABLE) is not run and the outcome asks the user to re-approve (a new request). A
  tool whose definition differs from the one in the row counts as unresolved;
  then consume once and run (the gate marks the send first).
- The node never raises past itself (a cancel excepted): any error is a `status=error`
  outcome line with no exception text.

The outcome line replaces `answer`: code writes what happened, the model's prose is gone.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from langgraph.types import interrupt

from .. import approvals
from ..model.mcp import get_mcp_tools
from ..model.tool_boundary import (
    ToolOutcomeUnknown,
    ToolRefused,
    ToolScope,
    ToolWriteFailed,
    strip_forbidden,
    tool_fingerprint,
    tool_scope,
)
from ..state import State

log = logging.getLogger(__name__)

ALREADY_SENT = "already sent, not run again (replay)"
UNKNOWN_REAPPROVE = "outcome unknown: approval consumed but the send was not recorded; re-approve"
UNAVAILABLE = "not executed: tool unavailable; ask again to get a new approval"
WRITE_FAILED = "attempted, tool reported failure; not retried, check the target before re-approving"
ERRORED = "not executed: error (status=error)"


def tool_approval_payload(state: State) -> dict[str, Any]:
    """What the approver is shown. Pure: built from state, no store, no clock."""
    pending = state.get("tool_pending")
    entry = next(
        (e for e in state.get("tool_refusals") or [] if e.get("approval_id") == pending), {}
    )
    return {
        "approval_id": pending,
        "tool": entry.get("tool"),
        "args": strip_forbidden(entry.get("args", {})),
        "deadline": entry.get("deadline"),
    }


def _kind(exc: BaseException) -> str:
    """Class name only: exception text may carry a path, a query or a secret."""
    return type(exc.__cause__ or exc).__name__


async def _status(records: approvals.ApprovalStore, approval_id: str, status: str) -> None:
    try:
        await records.set_send_status(approval_id, status)  # type: ignore[arg-type]
    except Exception as exc:
        log.warning("tool_approval.status_unrecorded error=%s", _kind(exc))


async def _settle(approval_id: str | None) -> tuple[str, str | None]:
    """Run the approved write once. Returns (outcome line, tool name if known)."""
    records = approvals.get_store()
    record = await records.get(approval_id)
    if record is None:
        return "not executed: approval could not be checked", None
    body = json.loads(record.args)
    name = body.get("tool")
    if record.sent_at:
        return ALREADY_SENT, name
    if record.consumed:
        return UNKNOWN_REAPPROVE, name
    verdict = approvals.evaluate(record, now=approvals.utcnow(), requester_id=record.requester_id)
    if verdict != "approved":
        if verdict != "expired" and record.decision is None:
            return "not executed: approval not decided", name
        return f"not executed: approval {'expired' if verdict == 'expired' else 'denied'}", name
    tool = next((t for t in await get_mcp_tools() if t.name == name), None)
    if tool is None:
        return UNAVAILABLE, name
    # Checked before `consume`: two missing values compare equal, and the gate would then
    # refuse a call whose approval was already used up.
    pinned, current = body.get("fingerprint"), tool_fingerprint(tool)
    if pinned is None or current is None:
        log.warning("tool_approval.fingerprint_missing tool=%s: not run", name)
        return UNAVAILABLE, name
    if pinned != current:
        log.warning("tool_approval.definition_changed tool=%s: not run", name)
        return UNAVAILABLE, name
    if not await records.consume(record.approval_id):
        return "not executed: approval denied", name
    scope = ToolScope(
        thread_id=record.thread_id,
        requester_id=record.requester_id,
        approved_id=record.approval_id,
        tenant_id=body.get("tenant"),
    )
    tool_scope.set(scope)
    try:
        result = await tool.ainvoke(body.get("args") or {})
    except ToolWriteFailed as exc:
        # The exception text may carry a path, a query or a secret: log the class only.
        log.warning("tool_approval.write_failed tool=%s error=%s", name, _kind(exc))
        await _status(records, record.approval_id, "failed")
        return WRITE_FAILED, name
    except ToolOutcomeUnknown:
        await _status(records, record.approval_id, "failed")
        return "outcome unknown, not retried", name
    except ToolRefused as exc:
        return f"not executed: {exc}", name
    if getattr(result, "isError", False):
        await _status(records, record.approval_id, "failed")
        return (
            "attempted, tool reported failure: the server returned an error; "
            "not retried, check the target before re-approving",
            name,
        )
    await _status(records, record.approval_id, "sent")
    return "executed", name


async def tool_approval_node(state: State) -> dict[str, Any]:
    interrupt(tool_approval_payload(state))  # nothing above this but a pure call
    approval_id = state.get("tool_pending")
    name: str | None = None
    try:
        outcome, name = await _settle(approval_id)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        # No exception text reaches the user or the log: it may carry a secret.
        log.warning("tool_approval.error error=%s", _kind(exc))
        outcome = ERRORED
    line = f"write {name}: {outcome}" if name else outcome
    entries = [e for e in state.get("tool_refusals") or [] if e.get("approval_id") != approval_id]
    entries.append({"tool": name, "reason": outcome, "approval_id": approval_id})
    return {"answer": line, "tool_pending": None, "tool_refusals": entries}
