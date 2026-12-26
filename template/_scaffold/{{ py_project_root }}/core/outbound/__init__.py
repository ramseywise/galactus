"""Outbound reads behind the address guard. See README.md for what is and is not guarded."""

from __future__ import annotations

from .approval import ApprovalRequired, ReadApproval
from .fetch import Fetched, FetchError, SourceHTTPError, safe_get
from .policy import BlockedAddress, BlockedPath, FetchPolicy, check_addresses, check_url

__all__ = [
    "ApprovalRequired",
    "BlockedAddress",
    "BlockedPath",
    "FetchError",
    "FetchPolicy",
    "Fetched",
    "ReadApproval",
    "SourceHTTPError",
    "check_addresses",
    "check_url",
    "safe_get",
]
