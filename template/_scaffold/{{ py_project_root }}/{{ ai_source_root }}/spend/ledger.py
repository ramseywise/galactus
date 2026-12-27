"""Spend ledger: reserve before a paid call, settle after it, release when it never left.

The rule (ai-reliability-contract.md section 4, conformance (a)-(d)):

- ``reserve`` writes one row for a call id, under the cap, before the provider is called.
  The cap is ``SPEND_CAP_USD``. Unset, empty, not a number or below zero, the call is
  refused: a missing cap is never "unlimited" (contract 6). Open plus settled spend plus
  the estimate may not pass the cap.
- ``settle`` records what the call cost. ``release`` frees a reservation whose call never
  left. Each acts once; the second is a no-op that returns False.
- A call that dies leaves an ``open`` row. A live call refreshes it (``touch``, every
  ``SPEND_HEARTBEAT_S``); ``sweep`` expires only rows that stopped refreshing for
  ``SPEND_RESERVATION_TTL_S``. A dead process therefore gives its cap back, and a slow
  live call never loses its reservation however long it runs.
- A call id reserves once. A second ``reserve`` for the same id raises
  ``DuplicateRequest`` whatever state the first row is in, so a retried request makes
  one paid call.

Storage is one sqlite file (``SPEND_DB_PATH``, default ``data/stores/spend.sqlite``),
one ``BEGIN IMMEDIATE`` transaction per call. Stdlib only: this module imports no model
client.

Limits, stated so nobody finds them later:

- sqlite is one writer per host. Two instances behind a load balancer each keep their
  own file, so the cap is per instance. Move to Postgres before trusting a global cap.
- The file must sit on a persistent volume. The cap window is the file's lifetime, so a
  path on ephemeral disk resets the cap on every redeploy. A daily window is a follow-up.
- A busy writer waits 5 seconds and then refuses (``spend_unavailable``): contention
  errs toward refusing.
"""

from __future__ import annotations

import logging
import math
import os
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

DEFAULT_DB_PATH = "data/stores/spend.sqlite"
DEFAULT_TTL_S = 900.0
_BUSY_TIMEOUT_S = 5

_SCHEMA = """
CREATE TABLE IF NOT EXISTS reservations (
    request_id   TEXT PRIMARY KEY,
    usd          REAL NOT NULL,
    state        TEXT NOT NULL,
    created_at   REAL NOT NULL,
    heartbeat_at REAL NOT NULL,
    scope        TEXT NOT NULL DEFAULT 'global'
)
"""


class SpendRefused(Exception):  # noqa: N818 - a refusal, named for the contract
    """A paid call must not be made. ``code`` is the stable string a route answers with."""

    code = "spend_refused"
    status_code = 503


class SpendCapReached(SpendRefused):
    """The estimate would pass the cap (or the cap is zero)."""

    code = "spend_cap_reached"


class SpendUnavailable(SpendRefused):
    """The cap or the store cannot be read, so nothing can be checked."""

    code = "spend_unavailable"


class DuplicateRequest(SpendRefused):
    """This call id already holds a reservation: one reservation, one paid call."""

    code = "duplicate_request"
    status_code = 409


@dataclass(frozen=True)
class Reservation:
    request_id: str
    usd: float
    created_at: float


def _now() -> float:
    """The ledger clock. Tests replace this to move time without sleeping."""
    return time.time()


def db_path() -> str:
    return os.environ.get("SPEND_DB_PATH", "").strip() or DEFAULT_DB_PATH


def ttl_s() -> float:
    raw = os.environ.get("SPEND_RESERVATION_TTL_S", "").strip()
    try:
        value = float(raw) if raw else DEFAULT_TTL_S
    except ValueError:
        return DEFAULT_TTL_S
    return value if math.isfinite(value) and value > 0 else DEFAULT_TTL_S


def read_cap() -> float:
    """The cap in USD, or a refusal. Never a default and never "no limit"."""
    raw = os.environ.get("SPEND_CAP_USD", "").strip()
    if not raw:
        raise SpendUnavailable("SPEND_CAP_USD is not set")
    try:
        cap = float(raw)
    except ValueError:
        raise SpendUnavailable("SPEND_CAP_USD is not a number") from None
    if not math.isfinite(cap) or cap < 0:
        raise SpendUnavailable("SPEND_CAP_USD must be a finite number of at least 0")
    if cap == 0:
        raise SpendCapReached("SPEND_CAP_USD is 0: every paid call is refused")
    return cap


def _connect() -> sqlite3.Connection:
    try:
        path = Path(db_path())
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path, timeout=_BUSY_TIMEOUT_S, isolation_level=None)
        conn.execute(_SCHEMA)
    except (sqlite3.Error, OSError) as exc:
        raise SpendUnavailable(f"spend store cannot be opened: {type(exc).__name__}") from exc
    return conn


def _write(conn: sqlite3.Connection, sql: str, args: tuple = ()) -> int:
    return conn.execute(sql, args).rowcount


def _sweep(conn: sqlite3.Connection, now: float) -> int:
    return _write(
        conn,
        "UPDATE reservations SET state = 'expired' WHERE state = 'open' AND heartbeat_at < ?",
        (now - ttl_s(),),
    )


def reserve(request_id: str, estimate_usd: float | None) -> Reservation:
    """Hold ``estimate_usd`` under the cap for ``request_id``, or raise ``SpendRefused``."""
    cap = read_cap()
    if estimate_usd is None or not math.isfinite(estimate_usd) or estimate_usd < 0:
        raise SpendUnavailable("the call has no usable price estimate")
    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            now = _now()
            _sweep(conn, now)
            if conn.execute(
                "SELECT 1 FROM reservations WHERE request_id = ?", (request_id,)
            ).fetchone():
                raise DuplicateRequest(request_id)
            (held,) = conn.execute(
                "SELECT COALESCE(SUM(usd), 0.0) FROM reservations "
                "WHERE state IN ('open', 'settled')"
            ).fetchone()
            if held + estimate_usd > cap:
                raise SpendCapReached(f"held {held:.6f} + estimate {estimate_usd:.6f} > cap")
            _write(
                conn,
                "INSERT INTO reservations (request_id, usd, state, created_at, heartbeat_at) "
                "VALUES (?, ?, 'open', ?, ?)",
                (request_id, estimate_usd, now, now),
            )
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
    except sqlite3.Error as exc:
        raise SpendUnavailable(f"spend store failed: {type(exc).__name__}") from exc
    finally:
        conn.close()
    return Reservation(request_id, estimate_usd, now)


def _update(sql: str, args: tuple) -> bool:
    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            changed = _write(conn, sql, args)
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
    except sqlite3.Error as exc:
        raise SpendUnavailable(f"spend store failed: {type(exc).__name__}") from exc
    finally:
        conn.close()
    return changed > 0


def touch(request_id: str) -> bool:
    """Refresh an open row's heartbeat. False when the row is no longer open."""
    return _update(
        "UPDATE reservations SET heartbeat_at = ? WHERE request_id = ? AND state = 'open'",
        (_now(), request_id),
    )


def settle(request_id: str, actual_usd: float) -> bool:
    """Record the call's cost. Acts on an open or an expired row, once."""
    if not math.isfinite(actual_usd) or actual_usd < 0:
        raise SpendUnavailable("the settled cost is not a usable number")
    return _update(
        "UPDATE reservations SET usd = ?, state = 'settled' "
        "WHERE request_id = ? AND state IN ('open', 'expired')",
        (actual_usd, request_id),
    )


def release(request_id: str) -> bool:
    """Free a reservation whose call never left. Acts only on an open row, once."""
    return _update(
        "UPDATE reservations SET state = 'released' WHERE request_id = ? AND state = 'open'",
        (request_id,),
    )


def sweep() -> int:
    """Expire open rows that stopped heartbeating for a full TTL. Returns how many."""
    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            expired = _sweep(conn, _now())
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
    except sqlite3.Error as exc:
        raise SpendUnavailable(f"spend store failed: {type(exc).__name__}") from exc
    finally:
        conn.close()
    return expired


def total_usd() -> float:
    """Open plus settled spend: what counts against the cap right now."""
    conn = _connect()
    try:
        (held,) = conn.execute(
            "SELECT COALESCE(SUM(usd), 0.0) FROM reservations WHERE state IN ('open', 'settled')"
        ).fetchone()
    except sqlite3.Error as exc:
        raise SpendUnavailable(f"spend store failed: {type(exc).__name__}") from exc
    finally:
        conn.close()
    return float(held)


def state_of(request_id: str) -> str | None:
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT state FROM reservations WHERE request_id = ?", (request_id,)
        ).fetchone()
    except sqlite3.Error as exc:
        raise SpendUnavailable(f"spend store failed: {type(exc).__name__}") from exc
    finally:
        conn.close()
    return row[0] if row else None
