"""dbt-style data tests as SQL. Each returns the offending rows; an empty list passes.

What a "row" is differs by check and is part of the contract: `not_null`, `relationships` and
`accepted_values` return the offending source rows; `unique` returns one row per duplicated
key, as (key columns..., count).
"""

from __future__ import annotations

import re
from collections.abc import Sequence

import duckdb

_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _ident(name: str) -> str:
    if not _IDENT.fullmatch(name):
        raise ValueError(f"not a plain SQL identifier: {name!r}")
    return name


def _cols(cols: str | Sequence[str]) -> list[str]:
    return [_ident(c) for c in ([cols] if isinstance(cols, str) else cols)]


def not_null(con: duckdb.DuckDBPyConnection, rel: str, col: str) -> list[tuple]:
    return con.execute(f"SELECT * FROM {_ident(rel)} WHERE {_ident(col)} IS NULL").fetchall()


def unique(con: duckdb.DuckDBPyConnection, rel: str, cols: str | Sequence[str]) -> list[tuple]:
    """Duplicated keys. A NULL key is not flagged here (use `not_null` for that), as in dbt."""
    keys = ", ".join(_cols(cols))
    return con.execute(
        f"SELECT {keys}, count(*) FROM {_ident(rel)} GROUP BY {keys} HAVING count(*) > 1"
    ).fetchall()


def relationships(
    con: duckdb.DuckDBPyConnection, rel: str, col: str, parent: str, parent_col: str
) -> list[tuple]:
    """Child rows whose non-NULL `col` has no match in `parent.parent_col` (orphans)."""
    c, p = _ident(col), _ident(parent_col)
    return con.execute(
        f"SELECT child.* FROM {_ident(rel)} child "
        f"LEFT JOIN {_ident(parent)} par ON child.{c} = par.{p} "
        f"WHERE child.{c} IS NOT NULL AND par.{p} IS NULL"
    ).fetchall()


def accepted_values(
    con: duckdb.DuckDBPyConnection,
    rel: str,
    col: str,
    values: Sequence[object],
    *,
    allow_null: bool = False,
) -> list[tuple]:
    """Rows whose `col` is outside `values`.

    Stricter than dbt: a NULL is flagged unless `allow_null=True`, because dbt's
    `accepted_values` lets NULL through and a NULL category is rarely intended.
    """
    c = _ident(col)
    marks = ", ".join("?" for _ in values)
    null_clause = "" if allow_null else f"{c} IS NULL OR "
    return con.execute(
        f"SELECT * FROM {_ident(rel)} WHERE {null_clause}({c} IS NOT NULL AND {c} NOT IN ({marks}))",
        list(values),
    ).fetchall()
