"""Idempotency claims: one paid call per key, the loser replays the winner's answer.

Opt-in (``include_idempotency``). A request that carries an ``Idempotency-Key`` header
claims the key in the database before the paid call:

- ``claim`` deletes stale claims, then inserts the key; ``INSERT .. ON CONFLICT DO
  NOTHING`` decides the winner. The winner runs and stores its response (``complete``).
- A loser finds no response yet, polls for it up to ``IDEMPOTENCY_WAIT_S``, then answers
  409 ``idempotency_in_progress``. Once the winner is ``done`` the loser replays the
  stored response and makes no paid call.
- A claim goes stale after ``IDEMPOTENCY_STALE_S`` (default 900, the spend reservation's
  TTL: it must outlast one request's wall-clock, or a slow paid call could be claimed
  twice). The winner refreshes its claim while it runs (``touch``), so a live slow call
  is never taken over; only a dead holder's claim goes stale.
- ``release`` is by the holder only, and only while the claim is still running.
- The store unreadable: ``ClaimRefused`` (503 ``idempotency_unavailable``) and the paid
  call never runs. A claim that cannot be checked never runs unclaimed (contract 6).

The table lives in the same sqlite file as the spend ledger (``SPEND_DB_PATH``). It is
one writer per host, like the ledger; the same single-instance caveat applies. Done rows
are kept for ``IDEMPOTENCY_DONE_TTL_S`` (default 24 h) so a late retry still replays.
Stdlib plus an optional FastAPI helper; this module imports no model client.
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import math
import os
import sqlite3
import threading
import time
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, TypeVar

from spend.ledger import db_path

log = logging.getLogger(__name__)

HEADER = "Idempotency-Key"
DEFAULT_STALE_S = 900.0
DEFAULT_WAIT_S = 30.0
DEFAULT_DONE_TTL_S = 86400.0
_BUSY_TIMEOUT_S = 5
_POLL_S = 0.2

T = TypeVar("T")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS idempotency_claims (
    key           TEXT PRIMARY KEY,
    claimed_by    TEXT NOT NULL,
    claimed_at    REAL NOT NULL,
    state         TEXT NOT NULL DEFAULT 'claimed',
    response_json TEXT
)
"""


class ClaimRefused(Exception):  # noqa: N818 - a refusal, named for the contract
    """The claim cannot be checked: the paid call must not run. Routes answer 503."""

    code = "idempotency_unavailable"
    status_code = 503


class ClaimInProgress(ClaimRefused):
    """Another request holds the key and has not finished within the wait. Routes answer 409."""

    code = "idempotency_in_progress"
    status_code = 409


def _now() -> float:
    """The claims clock. Tests replace this to move time without sleeping."""
    return time.time()


def _seconds(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    try:
        value = float(raw) if raw else default
    except ValueError:
        return default
    return value if math.isfinite(value) and value > 0 else default


def stale_s() -> float:
    return _seconds("IDEMPOTENCY_STALE_S", DEFAULT_STALE_S)


def wait_s() -> float:
    return _seconds("IDEMPOTENCY_WAIT_S", DEFAULT_WAIT_S)


def _connect() -> sqlite3.Connection:
    try:
        path = Path(db_path())
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path, timeout=_BUSY_TIMEOUT_S, isolation_level=None)
        conn.execute(_SCHEMA)
    except (sqlite3.Error, OSError) as exc:
        raise ClaimRefused(f"claim store cannot be opened: {type(exc).__name__}") from exc
    return conn


def _tx(work: Callable[[sqlite3.Connection], T]) -> T:
    """Run ``work`` in one ``BEGIN IMMEDIATE`` transaction; any sqlite error refuses."""
    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            out = work(conn)
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        return out
    except sqlite3.Error as exc:
        raise ClaimRefused(f"claim store failed: {type(exc).__name__}") from exc
    finally:
        conn.close()


def claim(key: str, holder: str) -> bool:
    """True when ``holder`` won the key. A stale or expired claim is taken over first."""

    def work(conn: sqlite3.Connection) -> bool:
        now = _now()
        conn.execute(
            "DELETE FROM idempotency_claims WHERE state = 'claimed' AND claimed_at < ?",
            (now - stale_s(),),
        )
        conn.execute(
            "DELETE FROM idempotency_claims WHERE state = 'done' AND claimed_at < ?",
            (now - _seconds("IDEMPOTENCY_DONE_TTL_S", DEFAULT_DONE_TTL_S),),
        )
        cur = conn.execute(
            "INSERT INTO idempotency_claims (key, claimed_by, claimed_at, state) "
            "VALUES (?, ?, ?, 'claimed') ON CONFLICT(key) DO NOTHING",
            (key, holder, now),
        )
        return cur.rowcount == 1

    return _tx(work)


def touch(key: str, holder: str) -> bool:
    """Refresh a running claim so a live slow call is never taken over."""
    return _tx(
        lambda c: c.execute(
            "UPDATE idempotency_claims SET claimed_at = ? "
            "WHERE key = ? AND claimed_by = ? AND state = 'claimed'",
            (_now(), key, holder),
        ).rowcount
        > 0
    )


def complete(key: str, holder: str, response_json: str) -> bool:
    """The winner stores its response; losers replay it. Holder only, once."""
    return _tx(
        lambda c: c.execute(
            "UPDATE idempotency_claims SET state = 'done', response_json = ?, claimed_at = ? "
            "WHERE key = ? AND claimed_by = ? AND state = 'claimed'",
            (response_json, _now(), key, holder),
        ).rowcount
        > 0
    )


def release(key: str, holder: str) -> bool:
    """Drop a running claim. Only its holder can; a done claim stays for replay."""
    return _tx(
        lambda c: c.execute(
            "DELETE FROM idempotency_claims "
            "WHERE key = ? AND claimed_by = ? AND state = 'claimed'",
            (key, holder),
        ).rowcount
        > 0
    )


def stored_response(key: str) -> str | None:
    def work(conn: sqlite3.Connection) -> str | None:
        row = conn.execute(
            "SELECT response_json FROM idempotency_claims WHERE key = ? AND state = 'done'",
            (key,),
        ).fetchone()
        return row[0] if row else None

    return _tx(work)


def _heartbeat_s() -> float:
    return _seconds("SPEND_HEARTBEAT_S", 60.0)


async def arun_idempotent(
    key: str, work: Callable[[], Awaitable[Any]], *, holder: str | None = None
) -> Any:
    """Run ``work`` once per ``key``. A repeat replays the stored JSON response.

    ``work`` must return something ``json.dumps`` accepts. A failure in ``work``
    releases the claim (a retry may run again) and re-raises. Raises ``ClaimRefused`` when
    the store cannot be read, ``ClaimInProgress`` when the winner has not finished within
    ``IDEMPOTENCY_WAIT_S``.
    """
    me = holder or uuid.uuid4().hex
    deadline = _now() + wait_s()
    while True:
        if await asyncio.to_thread(claim, key, me):
            return await _run_as_winner(key, me, work)
        stored = await asyncio.to_thread(stored_response, key)
        if stored is not None:
            return json.loads(stored)
        if _now() >= deadline:
            raise ClaimInProgress(key)
        await asyncio.sleep(_POLL_S)


async def _run_as_winner(key: str, me: str, work: Callable[[], Awaitable[Any]]) -> Any:
    async def beat() -> None:
        while True:
            await asyncio.sleep(_heartbeat_s())
            try:
                await asyncio.to_thread(touch, key, me)
            except ClaimRefused:
                log.warning("idempotency.touch_failed", extra={"key": key})

    beater = asyncio.create_task(beat())
    try:
        result = await work()
        payload = json.dumps(result)
    except BaseException:
        beater.cancel()
        try:
            await asyncio.to_thread(release, key, me)
        except ClaimRefused:
            log.warning("idempotency.release_failed", extra={"key": key})
        raise
    beater.cancel()
    try:
        await asyncio.to_thread(complete, key, me, payload)
    except ClaimRefused:
        # The paid call already ran. Keep the claim (it goes stale on its own), return the
        # answer: a retry then waits or runs after the stale window, never silently twice.
        log.warning("idempotency.complete_failed", extra={"key": key})
    return result


def run_idempotent(key: str, work: Callable[[], Any], *, holder: str | None = None) -> Any:
    """Sync twin of ``arun_idempotent`` for a threadpool handler."""
    me = holder or uuid.uuid4().hex
    deadline = _now() + wait_s()
    while True:
        if claim(key, me):
            stop = threading.Event()

            def beat() -> None:
                while not stop.wait(_heartbeat_s()):
                    try:
                        touch(key, me)
                    except ClaimRefused:
                        log.warning("idempotency.touch_failed", extra={"key": key})

            threading.Thread(target=beat, daemon=True).start()
            try:
                result = work()
                payload = json.dumps(result)
            except BaseException:
                stop.set()
                try:
                    release(key, me)
                except ClaimRefused:
                    log.warning("idempotency.release_failed", extra={"key": key})
                raise
            stop.set()
            try:
                complete(key, me, payload)
            except ClaimRefused:
                log.warning("idempotency.complete_failed", extra={"key": key})
            return result
        stored = stored_response(key)
        if stored is not None:
            return json.loads(stored)
        if _now() >= deadline:
            raise ClaimInProgress(key)
        time.sleep(_POLL_S)


def idempotent(handler: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
    """Decorate an async FastAPI handler that declares a ``fastapi.Request`` parameter.

    With an ``Idempotency-Key`` header the handler runs once per key and a repeat replays
    its JSON response; without one the handler runs as before (opt-in per request). The
    handler's return value must be JSON-serialisable (return ``model.model_dump()``).
    """

    @functools.wraps(handler)
    async def wrapper(*args: Any, **kwargs: Any) -> Any:
        from fastapi import Request  # imported here: the core of this module is stdlib only

        request = next((v for v in (*args, *kwargs.values()) if isinstance(v, Request)), None)
        key = request.headers.get(HEADER, "").strip() if request is not None else ""
        if not key:
            return await handler(*args, **kwargs)
        return await arun_idempotent(key, lambda: handler(*args, **kwargs))

    return wrapper
