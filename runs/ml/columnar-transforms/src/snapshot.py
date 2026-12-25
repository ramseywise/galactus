"""SCD2 snapshot: keep the history of a source table that is overwritten in place.

Each source key has at most one current snapshot row (`is_current`). When a tracked column
changes, the current row is closed (`valid_to`, `is_current = false`) and a new current row is
inserted, in one transaction. Not handled: a key that disappears from the source is left
current (no delete tracking).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from datetime import datetime

import duckdb

_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _ident(name: str) -> str:
    if not _IDENT.fullmatch(name):
        raise ValueError(f"not a plain SQL identifier: {name!r}")
    return name


def snapshot_table(
    con: duckdb.DuckDBPyConnection,
    source: str,
    snap: str,
    key: str,
    tracked: Sequence[str],
    now: datetime,
    *,
    _between: Callable[[], None] | None = None,
) -> None:
    """Fold the current state of `source` into the SCD2 table `snap` as of `now`.

    Raises ValueError, before writing anything, if `source` has duplicate `key` values.
    `_between` is a test hook called after the close-out UPDATE and before the INSERT; if it
    raises, the transaction rolls back and `snap` is unchanged.
    """
    source, snap, key = _ident(source), _ident(snap), _ident(key)
    tracked = [_ident(c) for c in tracked]
    dup = con.execute(f"SELECT {key} FROM {source} GROUP BY {key} HAVING count(*) > 1").fetchall()
    if dup:
        raise ValueError(f"duplicate {key} in {source}: {[d[0] for d in dup]}")
    cols = [r[0] for r in con.execute(f"DESCRIBE {source}").fetchall()]
    col_list = ", ".join(cols)
    con.execute(
        f"CREATE TABLE IF NOT EXISTS {snap} AS SELECT {col_list}, "
        "NULL::TIMESTAMP AS valid_from, NULL::TIMESTAMP AS valid_to, NULL::BOOLEAN AS is_current "
        f"FROM {source} WHERE false"
    )
    changed = " OR ".join(f"s.{c} IS DISTINCT FROM c.{c}" for c in tracked)
    con.execute("BEGIN TRANSACTION")
    try:
        con.execute(
            f"UPDATE {snap} SET valid_to = ?, is_current = false "
            f"WHERE is_current AND {key} IN ("
            f"SELECT s.{key} FROM {source} s JOIN {snap} c ON c.{key} = s.{key} AND c.is_current WHERE {changed})",
            [now],
        )
        if _between is not None:
            _between()
        # Anything now without a current row is new or just closed: insert its present state.
        con.execute(
            f"INSERT INTO {snap} SELECT {', '.join('s.' + c for c in cols)}, ?, NULL, true "
            f"FROM {source} s WHERE NOT EXISTS (SELECT 1 FROM {snap} c WHERE c.{key} = s.{key} AND c.is_current)",
            [now],
        )
        con.execute("COMMIT")
    except BaseException:
        con.execute("ROLLBACK")
        raise
