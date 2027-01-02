"""The write gate for MCP tools, on A4's stored approvals (agent-safety.md section 5).

`ToolApprovalGate.authorize` is the one place a write call is allowed to proceed. It never
executes a write in the model's tool loop: the call that proposes is refused as pending.
A write runs only from the `tool_approval` node, after an approver who is not the
requester decided the stored row, the row was consumed, and `mark_sent` committed. The
idempotency key is derived here from the stored row, never taken from the model. The row
also holds the tool definition's fingerprint: the approval is for that one definition.

Everything the gate decides is read from the STORED row (requester, thread, args), not
from state the model or a resume request could influence.
"""

from __future__ import annotations

import json
import logging
from datetime import timedelta
from typing import Any

from . import approvals
from .model.tool_boundary import (
    ToolApprovalPending,
    ToolRefused,
    ToolScope,
    WriteGrant,
    tool_scope,
    write_fingerprint,
)
from .settings import settings

log = logging.getLogger(__name__)

_UNCHECKED = "approval could not be checked"


def _same_call(record_args: str, tool_name: str, args: dict[str, Any]) -> bool:
    try:
        stored = json.loads(record_args)
        return stored.get("tool") == tool_name and stored.get("args") == json.loads(
            json.dumps(args)
        )
    except (ValueError, TypeError, AttributeError):
        return False


def _same_definition(record_args: str, fingerprint: str | None) -> bool:
    """A row or a tool with no fingerprint never matches (fail closed)."""
    try:
        stored = json.loads(record_args).get("fingerprint")
    except (ValueError, TypeError, AttributeError):
        return False
    return fingerprint is not None and stored == fingerprint


class ToolApprovalGate:
    """Implements `WriteGate.authorize` on `approvals.ApprovalStore`."""

    async def authorize(self, tool_name: str, args: dict[str, Any]) -> WriteGrant:
        scope = tool_scope.get()
        if scope is None or not scope.thread_id or not scope.requester_id:
            raise ToolRefused("no run scope: write refused")
        try:
            records = approvals.get_store()
        except Exception:
            log.warning("tool_gate.unreadable", exc_info=True)
            raise ToolRefused(_UNCHECKED) from None
        try:
            if scope.approved_id is None:
                return await self._propose(records, scope, tool_name, args)
            return await self._grant(records, scope, tool_name, args)
        except ToolRefused:
            raise
        except Exception:
            log.warning("tool_gate.error", exc_info=True)
            raise ToolRefused(_UNCHECKED) from None

    async def _propose(
        self,
        records: approvals.ApprovalStore,
        scope: ToolScope,
        tool_name: str,
        args: dict[str, Any],
    ) -> WriteGrant:
        """Inside the model loop: record the request and refuse. Never executes."""
        if not scope.turn_id:
            raise ToolRefused("no run scope: write refused")
        if scope.pending_id is not None:
            raise ToolRefused("one write approval per turn")
        deadline = approvals.utcnow() + timedelta(seconds=settings.approval_ttl_seconds)
        approval_id = await records.propose(
            scope.thread_id or "",
            scope.requester_id or "",
            {
                "tool": tool_name,
                "args": args,
                "tenant": scope.tenant_id,
                "fingerprint": write_fingerprint.get(),
            },
            scope.turn_id,
            deadline,
        )
        record = await records.get(approval_id)
        if record is None:
            raise ToolRefused(_UNCHECKED)
        if record.sent_at:
            raise ToolRefused("already attempted; outcome unknown; do not retry")
        if record.decision is None and not record.consumed:
            raise ToolApprovalPending(
                approval_id, tool=tool_name, args=args, deadline=record.deadline
            )
        raise ToolRefused("this write was already decided; it runs only from the approval step")

    async def _grant(
        self,
        records: approvals.ApprovalStore,
        scope: ToolScope,
        tool_name: str,
        args: dict[str, Any],
    ) -> WriteGrant:
        """From the tool_approval node: check the consumed, approved row, claim the send."""
        record = await records.get(scope.approved_id)
        if record is None:
            raise ToolRefused(_UNCHECKED)
        if record.sent_at:
            raise ToolRefused("already attempted; outcome unknown; do not retry")
        approver = record.approver_id
        if (
            not record.consumed
            or record.decision != "approve"
            or not approver
            or approver == record.requester_id
            or approver not in settings.approver_ids
        ):
            raise ToolRefused("write not approved")
        if not _same_call(record.args, tool_name, args):
            raise ToolRefused("the call does not match the approved one: write not run")
        if not _same_definition(record.args, write_fingerprint.get()):
            raise ToolRefused("the tool definition changed since approval: write not run")
        # Claim the one send BEFORE the effect; false means someone already did.
        if not await records.mark_sent(record.approval_id):
            raise ToolRefused("already attempted; outcome unknown; do not retry")
        scope.marked_sent = True
        return WriteGrant(f"{record.thread_id}:{record.args_hash}")
