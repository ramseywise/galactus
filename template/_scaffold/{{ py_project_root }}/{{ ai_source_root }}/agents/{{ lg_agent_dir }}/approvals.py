"""Stored approvals for the gated `send` step (agent-safety.md section 5).

A paused run is released only by a record written by an approver who is not the
requester, read back at resume time. The resume value carries no grant: a requester who
learns the thread id cannot approve by sending a body. The record holds the exact args
shown to the approver, a deadline, and two single-use bits (`consumed`, `sent_at`) and a `send_status`.

Rules enforced here, each with a test:
- `evaluate` is pure: a record plus a clock in, `approved | denied | expired` out. A
  record it cannot read is `denied`, never `approved`.
- First decision on a row wins and is final (`decide` only updates an undecided row).
- `consume` and `mark_sent` each change a row at most once, so a replay cannot send twice.
- A store that cannot be read raises; the nodes turn that into `approval_unavailable`
  (write refused), not into `denied`.

Known limits, accepted: no sweeper (a thread nobody resumes stays paused and its row is
inert: single use, past its deadline); a crash between `consume` and the send reports
`approval_denied` on replay although it was approved (fails closed, nothing is sent).
"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import aiosqlite

from .checkpointer import configure_connection
from .settings import settings

Verdict = Literal["approved", "denied", "expired"]

_DDL = (
    """CREATE TABLE IF NOT EXISTS approvals (
  approval_id TEXT PRIMARY KEY, thread_id TEXT NOT NULL, requester_id TEXT NOT NULL,
  args TEXT NOT NULL, args_hash TEXT NOT NULL, deadline TEXT NOT NULL,
  approver_id TEXT, decision TEXT, consumed INTEGER NOT NULL DEFAULT 0, sent_at TEXT, send_status TEXT,
  UNIQUE(thread_id, args_hash))""",
    """CREATE TABLE IF NOT EXISTS noop_sends (
  send_key TEXT PRIMARY KEY, body TEXT NOT NULL, at TEXT NOT NULL)""",
)

_COLUMNS = (
    "approval_id, thread_id, requester_id, args, args_hash, deadline, approver_id, "
    "decision, consumed, sent_at, send_status"
)


def utcnow() -> datetime:
    """The one clock: aware UTC. The route, the nodes and `propose` all use it."""
    return datetime.now(UTC)


@dataclass(frozen=True)
class ApprovalRecord:
    approval_id: str
    thread_id: str
    requester_id: str
    args: str
    args_hash: str
    deadline: str
    approver_id: str | None
    decision: str | None
    consumed: int
    sent_at: str | None
    # None until a send is claimed, then attempting | sent | failed. `sent_at` is the
    # at-most-once claim, not proof of a send: read `send_status == "sent"` for that.
    send_status: str | None = None


def _args_hash(args_json: str, nonce: str) -> str:
    return hashlib.sha256(f"{nonce}\n{args_json}".encode()).hexdigest()


def _is_id(value: object) -> bool:
    return isinstance(value, str) and value != ""


def _parse_deadline(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def evaluate(record: ApprovalRecord | None, *, now: datetime, requester_id: object) -> Verdict:
    """Turn a stored record and a clock into a verdict. Pure; fails closed.

    Order matters: anything unreadable is `denied`; a deadline in the past is `expired`
    before the decision is read, so a late "approve" does not release the send.
    """
    if record is None or record.consumed:
        return "denied"
    if not _is_id(record.approver_id) or not _is_id(requester_id):
        return "denied"
    if record.approver_id in (requester_id, record.requester_id):
        return "denied"
    deadline = _parse_deadline(record.deadline)
    if deadline is None or now.tzinfo is None:
        return "denied"
    if now > deadline:
        return "expired"
    if record.decision == "approve":
        return "approved"
    return "denied"


class ApprovalStore:
    """Async SQLite store for approval records, one connection for the process."""

    def __init__(self, path: str | None = None) -> None:
        self.path = path if path is not None else settings.approval_store_path
        self._conn: aiosqlite.Connection | None = None

    async def setup(self) -> None:
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(self.path)
        await configure_connection(self._conn)
        for ddl in _DDL:
            await self._conn.execute(ddl)
        # CREATE TABLE IF NOT EXISTS leaves an older file as it was: add what it lacks.
        async with self._conn.execute("PRAGMA table_info(approvals)") as cursor:
            columns = {row[1] for row in await cursor.fetchall()}
        if "send_status" not in columns:
            await self._conn.execute("ALTER TABLE approvals ADD COLUMN send_status TEXT")
        await self._conn.commit()

    async def close(self) -> None:
        if self._conn is not None:
            conn, self._conn = self._conn, None
            await conn.close()

    def _db(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("approval store is not open")
        return self._conn

    async def propose(
        self,
        thread_id: str,
        requester_id: str,
        args: dict[str, Any],
        nonce: str,
        deadline: datetime,
    ) -> str:
        """Insert a pending record, or return the existing row's id (idempotent).

        `nonce` is the turn's id: a replay inside the turn reuses the row, a new turn
        gets a new one even when the answer is identical.
        """
        if deadline.tzinfo is None:
            raise ValueError("deadline must be timezone-aware (UTC)")
        args_json = json.dumps(args, sort_keys=True)
        args_hash = _args_hash(args_json, nonce)
        db = self._db()
        await db.execute(
            "INSERT INTO approvals (approval_id, thread_id, requester_id, args, args_hash, "
            "deadline) VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(thread_id, args_hash) DO NOTHING",
            (
                uuid.uuid4().hex,
                thread_id,
                requester_id,
                args_json,
                args_hash,
                deadline.astimezone(UTC).isoformat(),
            ),
        )
        await db.commit()
        async with db.execute(
            "SELECT approval_id FROM approvals WHERE thread_id = ? AND args_hash = ?",
            (thread_id, args_hash),
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            raise RuntimeError("approval row missing after propose")
        return str(row[0])

    async def get(self, approval_id: object) -> ApprovalRecord | None:
        if not isinstance(approval_id, str):
            return None
        async with self._db().execute(
            f"SELECT {_COLUMNS} FROM approvals WHERE approval_id = ?", (approval_id,)
        ) as cursor:
            row = await cursor.fetchone()
        return ApprovalRecord(*row) if row is not None else None

    async def decide(
        self, approval_id: str, thread_id: str, approver_id: str, decision: str
    ) -> bool:
        """Record a decision. First one wins and is final; a mismatched thread changes
        nothing. Returns whether this call wrote the decision."""
        db = self._db()
        cursor = await db.execute(
            "UPDATE approvals SET approver_id = ?, decision = ? "
            "WHERE approval_id = ? AND thread_id = ? AND decision IS NULL",
            (approver_id, decision, approval_id, thread_id),
        )
        await db.commit()
        return cursor.rowcount > 0

    async def consume(self, approval_id: str) -> bool:
        """Single use: true only for the call that flips `consumed` from 0 to 1."""
        db = self._db()
        cursor = await db.execute(
            "UPDATE approvals SET consumed = 1 WHERE approval_id = ? AND consumed = 0",
            (approval_id,),
        )
        await db.commit()
        return cursor.rowcount > 0

    async def mark_sent(self, approval_id: str) -> bool:
        """Claim the one send for this row (at most once; never cleared, so no retry)."""
        db = self._db()
        cursor = await db.execute(
            "UPDATE approvals SET sent_at = ?, send_status = 'attempting' "
            "WHERE approval_id = ? AND sent_at IS NULL",
            (utcnow().isoformat(), approval_id),
        )
        await db.commit()
        return cursor.rowcount > 0

    async def set_send_status(self, approval_id: str, status: Literal["sent", "failed"]) -> None:
        """Record how the claimed send ended, so the audit row says what happened."""
        db = self._db()
        await db.execute(
            "UPDATE approvals SET send_status = ? WHERE approval_id = ? AND sent_at IS NOT NULL",
            (status, approval_id),
        )
        await db.commit()

    async def record_send(self, send_key: str, body: str) -> bool:
        db = self._db()
        cursor = await db.execute(
            "INSERT OR IGNORE INTO noop_sends (send_key, body, at) VALUES (?, ?, ?)",
            (send_key, body, utcnow().isoformat()),
        )
        await db.commit()
        return cursor.rowcount > 0

    async def count_sends(self) -> int:
        async with self._db().execute("SELECT COUNT(*) FROM noop_sends") as cursor:
            row = await cursor.fetchone()
        return int(row[0]) if row else 0


class NoopSendClient:
    """Stand-in for the external action: writes one keyed row and does nothing else.

    Rows land in the store file so a restart test can count sends durably. Replace it
    with a real client and keep the idempotency key; a real action must also bind the
    approval to the target's version (agent-safety.md section 5), which a stand-in with
    no mutable target does not need.
    """

    def __init__(self, ledger: ApprovalStore) -> None:
        self._ledger = ledger

    async def send(self, *, send_key: str, body: str) -> bool:
        return await self._ledger.record_send(send_key, body)


_active: ApprovalStore | None = None


def set_store(store: ApprovalStore | None) -> None:
    """Install the process-wide store (lifespan startup, tests)."""
    global _active
    _active = store


def get_store() -> ApprovalStore:
    if _active is None:
        raise RuntimeError("approval store is not configured")
    return _active
