"""The session wiring: the one module allowed to name `Stores._for_scope`.

It receives a `CompanyScope` and never builds, copies or derives one (repo contract 3): the
scope is created one layer up, by the CLI, from the operator's own argument. A scope or store
that cannot be read refuses (repo contract 6).
"""

from __future__ import annotations

from pathlib import Path

from document_assistant.records import CompanyScope
from document_assistant.stores import ScopedStores, ScopeUnreadable, Stores, StoreUnreadable

__all__ = ["SessionRefused", "open_scoped_stores"]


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
