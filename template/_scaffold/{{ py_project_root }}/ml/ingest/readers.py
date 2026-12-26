"""File and database readers that run the data contract on what they read.

Thin wrappers: read, then `check_contract(...).raise_if_failed()`. Nothing here
coerces, imputes or repairs (see `contract.py`); a reader that fixed its input could
not report whether the input was valid.

Rules every reader follows:

- **The check runs before any empty-result return.** A header-only CSV or a query whose
  column was renamed has zero rows and a wrong schema; returning early would hide it.
  A zero-row result is refused unless the caller passes `allow_empty=True` (the
  incremental path does, because "no new rows" is normal there). Even then the schema is
  checked, with the row-count gate relaxed to zero.
- **Size caps.** Files are `stat`-ed and refused over `max_bytes` before parsing; the
  database reader requires `max_rows` and refuses past it (`IngestTooLargeError`).
- **Credentials come from settings.** `read_sql_checked` calls
  `connect(settings.require_dsn())` itself; a blank DSN raises before `connect` is
  called (contracts 3 and 6). The DSN is never an argument and never in an error.
- **SQL text is the caller's.** It is passed through unchanged. Write it in code; never
  build it from request input. Values go in `params`, in the driver's own paramstyle
  (`?` for sqlite3, `%s` for psycopg).

There is no HTTP/API reader: external ingest needs a stored approval (contract 2).
Parquet needs `pyarrow`, declared under `include_ml`; it is imported lazily so a
stripped install still reads CSV.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pandas as pd

from ml.config import IngestSettings
from ml.ingest.contract import check_contract
from ml.schemas import DataContract

_FETCH_SIZE = 1000


class IngestRefused(RuntimeError):  # noqa: N818 - public name; renaming would break callers
    """A read was refused: missing configuration, empty result, or an unavailable
    optional dependency. Nothing was read past the refusal."""


class IngestTooLargeError(IngestRefused):
    """The source exceeded the byte or row cap."""


def check_frame(
    frame: pd.DataFrame, contract: DataContract, *, allow_empty: bool = False
) -> pd.DataFrame:
    """Run the contract on `frame`, before any empty-result decision, and return it.

    With `allow_empty` a zero-row frame passes the row gate but still has its schema
    checked; without it a zero-row frame is refused.
    """
    effective = contract if not allow_empty else contract.model_copy(update={"min_rows": 0})
    check_contract(frame, effective).raise_if_failed()
    if frame.empty and not allow_empty:
        raise IngestRefused("source returned zero rows; pass allow_empty=True if that is expected")
    return frame


def _check_size(path: Path, max_bytes: int) -> None:
    if max_bytes <= 0:
        raise IngestRefused("max_bytes must be positive")
    size = path.stat().st_size
    if size > max_bytes:
        raise IngestTooLargeError(f"{path.name} is {size} bytes, over the {max_bytes} byte cap")


def read_csv_checked(
    path: Path,
    contract: DataContract,
    *,
    max_bytes: int,
    allow_empty: bool = False,
) -> pd.DataFrame:
    """Read a CSV and check it against `contract`. Size is checked before parsing."""
    path = Path(path)
    _check_size(path, max_bytes)
    frame = pd.read_csv(path)
    return check_frame(frame, contract, allow_empty=allow_empty)


def read_parquet_checked(
    path: Path,
    contract: DataContract,
    *,
    max_bytes: int,
    allow_empty: bool = False,
) -> pd.DataFrame:
    """Read a Parquet file and check it. Needs `pyarrow` (imported lazily)."""
    try:
        import pyarrow  # noqa: F401
    except ImportError as exc:
        raise IngestRefused(
            "Parquet needs pyarrow (declared under include_ml); install it with: uv sync"
        ) from exc
    path = Path(path)
    _check_size(path, max_bytes)
    frame = pd.read_parquet(path)
    return check_frame(frame, contract, allow_empty=allow_empty)


def read_sql_checked(
    connect: Callable[[str], Any],
    query: str,
    contract: DataContract,
    settings: IngestSettings,
    *,
    max_rows: int,
    params: Sequence[Any] = (),
    allow_empty: bool = False,
) -> pd.DataFrame:
    """Run `query` on a DB-API connection and check the result against `contract`.

    `connect` takes the DSN and returns a connection; this function gets the DSN from
    `settings.require_dsn()`, so a blank DSN raises before `connect` is called. Rows
    are fetched `1000` at a time and the read stops with `IngestTooLargeError` past
    `max_rows`. The connection is closed in a `finally`.
    """
    if max_rows <= 0:
        raise IngestRefused("max_rows must be positive")
    dsn = settings.require_dsn()
    conn = connect(dsn)
    try:
        cursor = conn.cursor()
        try:
            cursor.execute(query, tuple(params))
            columns = [d[0] for d in cursor.description or ()]
            rows: list[Any] = []
            while True:
                batch = cursor.fetchmany(_FETCH_SIZE)
                if not batch:
                    break
                rows.extend(batch)
                if len(rows) > max_rows:
                    raise IngestTooLargeError(f"query returned more than {max_rows} rows")
        finally:
            close = getattr(cursor, "close", None)
            if close is not None:
                close()
    finally:
        conn.close()
    frame = pd.DataFrame.from_records(rows, columns=columns)
    return check_frame(frame, contract, allow_empty=allow_empty)
