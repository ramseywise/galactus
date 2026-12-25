"""The session wiring: the one module allowed to name `Stores._for_scope`.

It receives a `CompanyScope` and never builds, copies or derives one (repo contract 3): the
scope is created one layer up, by the CLI, from the operator's own argument. A scope or store
that cannot be read refuses (repo contract 6).
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from document_assistant.ingest.pipeline import REPORT_NAME
from document_assistant.ingest.sheets import (
    ReportUnreadable,
    SheetsUnreadable,
    refused_workbooks,
    unread_sheets,
)
from document_assistant.records import CompanyScope
from document_assistant.stores import (
    ScopedStores,
    ScopeUnreadable,
    SheetsRefused,
    Stores,
    StoreUnreadable,
)
from document_assistant.tools import ScopedSheets, open_sheets

__all__ = ["SessionRefused", "open_scoped_stores", "sheet_provider"]


class SessionRefused(Exception):  # noqa: N818 — reads as the state, like the gateway errors
    """The session could not be opened: `reason` is `scope_unreadable` or `store_unreadable`."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def open_scoped_stores(db_path: Path, scope: CompanyScope) -> ScopedStores:
    """A read handle for `scope`'s company, or `SessionRefused` naming why not."""
    if not isinstance(scope, CompanyScope):
        raise SessionRefused("scope_unreadable")
    try:
        return Stores(db_path)._for_scope(scope)
    except ScopeUnreadable:
        raise SessionRefused("scope_unreadable") from None
    except StoreUnreadable:
        raise SessionRefused("store_unreadable") from None


def sheet_provider(
    db_path: Path, scope: CompanyScope, stores: ScopedStores, *, tmp_root: Path | None = None
) -> Callable[[], ScopedSheets]:
    """A provider that opens the company's workbooks on first call, so a session that never
    asks a computation question never builds them. The ingest report beside the database tells
    which workbooks were refused or unread; an absent report says nothing was refused. A report
    or workbook that cannot be read refuses with `scope_unreadable` (repo contract 6)."""

    def provide() -> ScopedSheets:
        report = Path(db_path).parent / REPORT_NAME
        refused: dict[str, str] | None = None
        unread: dict[str, str] | None = None
        try:
            if report.exists():
                text = report.read_text("utf-8")
                refused = refused_workbooks(text, scope.company)
                unread = unread_sheets(text, scope.company)
            return open_sheets(stores, refused=refused, unread=unread, tmp_root=tmp_root)
        except (OSError, ValueError, ReportUnreadable, SheetsUnreadable, SheetsRefused):
            raise SessionRefused("scope_unreadable") from None

    return provide
