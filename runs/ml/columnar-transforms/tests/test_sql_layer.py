from __future__ import annotations

import checks
import duckdb
import pytest
from sqlmodels import SQL_DIR, run_models


def _con() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.execute("CREATE TABLE raw_users (user_id BIGINT, name VARCHAR)")
    con.execute("INSERT INTO raw_users VALUES (1, 'a'), (2, 'b'), (3, 'c')")
    con.execute(
        "CREATE TABLE raw_events (event_id BIGINT, user_id BIGINT, day DATE, amt DOUBLE, kind VARCHAR)"
    )
    con.execute(
        "INSERT INTO raw_events VALUES "
        "(1, 1, DATE '2024-01-01', 10.0, 'view'),"
        "(2, 2, DATE '2024-01-01', 5.5, 'buy'),"
        "(3, 2, DATE '2024-01-02', 7.0, 'click'),"
        "(4, 3, DATE '2024-01-02', 1.0, 'buy')"
    )
    return con


KINDS = ["view", "click", "buy", "refund"]


def _run_all_checks(con: duckdb.DuckDBPyConnection) -> dict[str, list]:
    return {
        "not_null": checks.not_null(con, "stg_events", "amt"),
        "unique": checks.unique(con, "stg_events", "event_id"),
        "relationships": checks.relationships(con, "stg_events", "user_id", "raw_users", "user_id"),
        "accepted_values": checks.accepted_values(con, "stg_events", "kind", KINDS),
    }


def test_models_run_in_filename_order_and_build_views() -> None:
    con = _con()
    # The numeric prefix is what puts staging first: a view cannot be created over a missing one.
    assert run_models(con, SQL_DIR) == ["01_staging_events.sql", "02_model_daily_spend.sql"]
    rows = con.execute(
        "SELECT day, kind, n_events, total_amt FROM model_daily_spend ORDER BY 1, 2"
    ).fetchall()
    assert len(rows) == 4
    assert sum(r[3] for r in rows) == pytest.approx(23.5)


def test_run_models_order_is_sorted() -> None:
    assert run_models(_con(), SQL_DIR) == sorted(p.name for p in SQL_DIR.glob("*.sql"))


def test_all_four_checks_pass_on_clean_data() -> None:
    con = _con()
    run_models(con, SQL_DIR)
    assert _run_all_checks(con) == {
        k: [] for k in ("not_null", "unique", "relationships", "accepted_values")
    }


def test_not_null_catches_seeded_nulls_that_reach_the_view() -> None:
    con = _con()
    con.execute(
        "INSERT INTO raw_events VALUES (5, 1, DATE '2024-01-03', NULL, 'buy'), (6, 1, DATE '2024-01-03', NULL, 'view')"
    )
    run_models(con, SQL_DIR)
    assert con.execute("SELECT count(*) FROM stg_events").fetchone()[0] == 6  # staging hid nothing
    assert len(checks.not_null(con, "stg_events", "amt")) == 2


def test_unique_catches_seeded_duplicates() -> None:
    con = _con()
    con.execute(
        "INSERT INTO raw_events VALUES (2, 2, DATE '2024-01-05', 1.0, 'buy'), (2, 2, DATE '2024-01-06', 1.0, 'buy'), "
        "(4, 3, DATE '2024-01-05', 1.0, 'buy')"
    )
    run_models(con, SQL_DIR)
    dups = checks.unique(con, "stg_events", "event_id")
    assert sorted(dups) == [(2, 3), (4, 2)]  # one row per duplicated key, with its count


def test_unique_supports_a_composite_key() -> None:
    con = _con()
    run_models(con, SQL_DIR)
    assert checks.unique(con, "model_daily_spend", ["day", "kind"]) == []
    assert len(checks.unique(con, "stg_events", ["user_id", "kind"])) == 0
    con.execute("INSERT INTO raw_events VALUES (9, 2, DATE '2024-01-09', 1.0, 'buy')")
    assert checks.unique(con, "stg_events", ["user_id", "kind"]) == [(2, "buy", 2)]


def test_relationships_catches_orphans_and_ignores_null_children() -> None:
    con = _con()
    con.execute(
        "INSERT INTO raw_events VALUES (7, 99, DATE '2024-01-03', 1.0, 'buy'), "
        "(8, 98, DATE '2024-01-03', 1.0, 'buy'), (9, NULL, DATE '2024-01-03', 1.0, 'buy')"
    )
    run_models(con, SQL_DIR)
    orphans = checks.relationships(con, "stg_events", "user_id", "raw_users", "user_id")
    assert sorted(r[0] for r in orphans) == [7, 8]  # NULL user_id is not an orphan


def test_accepted_values_flags_outsiders_and_null_unless_allowed() -> None:
    con = _con()
    con.execute(
        "INSERT INTO raw_events VALUES (10, 1, DATE '2024-01-03', 1.0, 'gift'), "
        "(11, 1, DATE '2024-01-03', 1.0, NULL), (12, 1, DATE '2024-01-03', 1.0, '  VIEW ')"
    )
    run_models(con, SQL_DIR)
    strict = checks.accepted_values(con, "stg_events", "kind", KINDS)
    assert sorted(r[0] for r in strict) == [
        10,
        11,
    ]  # '  VIEW ' is normalised by staging, so it passes
    lax = checks.accepted_values(con, "stg_events", "kind", KINDS, allow_null=True)
    assert [r[0] for r in lax] == [10]


def test_check_identifiers_are_validated() -> None:
    with pytest.raises(ValueError):
        checks.not_null(_con(), "raw_events; DROP TABLE raw_events", "amt")
