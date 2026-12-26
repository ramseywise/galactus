"""Human approval before the stand-in `send` (agent-safety.md section 5).

Three nodes after `generate`:

- `request_approval_node` writes the pending record (idempotent upsert). It holds no model
  call and no external effect, because a node re-runs from its top.
- `await_approval_node` holds nothing but `interrupt(...)` above its decision logic. After
  resume it reads the STORED record and ignores the resume value: authority is the record
  an approver other than the requester wrote, never a value in the request body.
- `send_node` takes its arguments from the stored record, marks the row sent first, and
  only then calls the client, so a replay cannot send twice.

Denied, expired and unreadable are stated terminal states, not exceptions (contract 5).
A store that cannot be read refuses the write (contract 6): `approval_unavailable`.
"""

from __future__ import annotations

import json
import logging
from datetime import timedelta
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.types import interrupt

from .. import approvals
from ..settings import settings
from ..state import State

log = logging.getLogger(__name__)

_NOT_SENT = {
    "approval_denied": "not sent: approval denied",
    "approval_expired": "not sent: approval expired",
    "approval_unavailable": "not sent: approval could not be checked",
    "draft_rejected": "not sent: the draft did not pass verification",
}


def _stop(terminal: str) -> dict[str, Any]:
    return {"terminal": terminal, "answer": _NOT_SENT[terminal]}


def approval_payload(state: State) -> dict[str, Any]:
    """What the approver is shown. Pure: no store, no clock."""
    return {
        "approval_id": state.get("approval_id"),
        "args": {"body": state.get("answer", "")},
        "deadline": state.get("approval_deadline"),
    }


def route_after_generate(state: State) -> str:
    if state.get("blocked", False):
        return "end"
    # A pending MCP write is approved and run first (nodes/tool_approval.py); the answer
    # gate follows, so a turn with an approved write pauses a second time.
    return "tool_approval" if state.get("tool_pending") else "request_approval"


def route_after_request(state: State) -> str:
    return "end" if state.get("terminal") else "await_approval"


def route_after_approval(state: State) -> str:
    return "end" if state.get("terminal") else "send"


async def request_approval_node(state: State, config: RunnableConfig) -> dict[str, Any]:
    configurable = config.get("configurable", {})
    requester = configurable.get("requester_id")
    thread_id = configurable.get("thread_id")
    nonce = state.get("turn_id")
    if not (isinstance(requester, str) and requester and isinstance(thread_id, str) and nonce):
        # No session identity, or no turn id: the requester cannot be told from the
        # approver, so nothing is proposed.
        return _stop("approval_unavailable")
    try:
        ledger = approvals.get_store()
        deadline = approvals.utcnow() + timedelta(seconds=settings.approval_ttl_seconds)
        approval_id = await ledger.propose(
            thread_id, requester, {"body": state.get("answer", "")}, nonce, deadline
        )
        record = await ledger.get(approval_id)
    except Exception:
        log.warning("approval.request_failed", exc_info=True)
        return _stop("approval_unavailable")
    if record is None or record.decision is not None or record.consumed:
        # A row that is already decided or used is never re-offered; a new turn has a
        # new nonce and so a new row.
        return _stop("approval_unavailable")
    return {
        "approval_id": approval_id,
        "approval_deadline": record.deadline,
        "requester_id": requester,
    }


async def finish_approval(state: State) -> dict[str, Any]:
    """After resume: read the stored record, evaluate, consume once."""
    try:
        ledger = approvals.get_store()
        record = await ledger.get(state.get("approval_id"))
        verdict = approvals.evaluate(
            record, now=approvals.utcnow(), requester_id=state.get("requester_id")
        )
        if (
            verdict == "approved"
            and record is not None
            and not await ledger.consume(record.approval_id)
        ):
            verdict = "denied"
    except Exception:
        log.warning("approval.read_failed", exc_info=True)
        return _stop("approval_unavailable")
    if verdict == "approved":
        return {}
    return _stop("approval_expired" if verdict == "expired" else "approval_denied")


async def await_approval_node(state: State) -> dict[str, Any]:
    interrupt(approval_payload(state))  # nothing above this but a pure call
    return await finish_approval(state)  # the resume value is not read: the record is


async def send_node(state: State) -> dict[str, Any]:
    try:
        ledger = approvals.get_store()
        record = await ledger.get(state.get("approval_id"))
        if record is None or not record.consumed:
            return _stop("approval_unavailable")
        if not await ledger.mark_sent(record.approval_id):
            return _stop("approval_unavailable")
        body = json.loads(record.args)["body"]
    except Exception:
        log.warning("approval.send_failed", exc_info=True)
        return _stop("approval_unavailable")
    try:
        await approvals.NoopSendClient(ledger).send(
            send_key=f"{record.thread_id}:{record.args_hash}", body=body
        )
    except Exception:
        # At most once: the claim stays, so a replay cannot retry. The row says "failed".
        log.warning("approval.send_failed", exc_info=True)
        await _set_status(ledger, record.approval_id, "failed")
        return _stop("approval_unavailable")
    await _set_status(ledger, record.approval_id, "sent")
    return {"terminal": "sent"}


async def _set_status(ledger: approvals.ApprovalStore, approval_id: str, status: str) -> None:
    try:
        await ledger.set_send_status(approval_id, status)  # type: ignore[arg-type]
    except Exception:
        log.warning("approval.status_unrecorded", exc_info=True)
