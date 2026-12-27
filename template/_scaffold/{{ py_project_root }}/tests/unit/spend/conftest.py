"""Fixtures for the spend tests. The root conftest already sets a cap and a private file."""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Callable

import pytest


@pytest.fixture
def rows() -> Callable[[], list[tuple[str, float]]]:
    """(state, usd) of every ledger row, oldest first, read straight from the file."""

    def _read() -> list[tuple[str, float]]:
        conn = sqlite3.connect(os.environ["SPEND_DB_PATH"])
        try:
            return [
                (state, usd)
                for state, usd in conn.execute(
                    "SELECT state, usd FROM reservations ORDER BY created_at, request_id"
                )
            ]
        finally:
            conn.close()

    return _read
