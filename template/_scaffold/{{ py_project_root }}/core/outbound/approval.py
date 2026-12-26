"""The stored-approval seam for outbound reads (contract 2, `agent-safety.md` section 5).

`core/` cannot import `agents/`, so the store is reached through this protocol. The
adapter that implements it is built per session by runtime wiring and holds the
requester's id; `safe_get` never receives a requester id from a caller.
"""

from __future__ import annotations

from typing import Literal, Protocol

Verdict = Literal["approved", "denied", "expired"]


class ApprovalRequired(Exception):  # noqa: N818
    """The read was refused: no approved record, an expired one, or a check that could not run."""


class ReadApproval(Protocol):
    def verdict(self, source_id: str, host: str, path: str) -> Verdict:
        """`approved` only for a record bound to this requester, source, host and path prefix."""
        ...


def path_in_prefix(path: str, prefix: str) -> bool:
    """Segment-boundary prefix: `/v1/events` covers `/v1/events/9`, not `/v1/eventsx`."""
    prefix = prefix.rstrip("/")
    return path == prefix or path.startswith(prefix + "/") or prefix == ""
