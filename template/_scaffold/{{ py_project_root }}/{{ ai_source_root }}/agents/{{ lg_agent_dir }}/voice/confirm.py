"""A draft with a version and hash, and a confirm gate bound to both.

The caller's yes is a self-confirm: it means "that is what I heard". The gate writes only
when the version and hash the caller is confirming equal the version and hash last read
back to them, and both equal the draft as it stands now:

    asked_version == shown.version == draft.version
    asked_hash    == shown.hash    == draft.content_hash()

Any other case returns `stale` with a fresh read-back and writes nothing. An empty or
incomplete draft returns `incomplete`. The hash idea (sha256 over the exact args) is the
approval gate's `_args_hash`; the store, the nodes and the two-person rule are not used,
because that gate answers a different question ("may this action happen").

`noop_write` is the stand-in write and is inert. An external or destructive write still
needs a stored approval the requester cannot grant (the approval gate), and is out of this
slice: this confirm must not be the only gate on one.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

Outcome = Literal["written", "stale", "incomplete"]


@dataclass(frozen=True)
class Draft:
    version: int
    args: dict[str, Any] = field(default_factory=dict)

    def content_hash(self) -> str:
        body = json.dumps(self.args, sort_keys=True, separators=(",", ":"), default=str)
        return hashlib.sha256(body.encode("utf-8")).hexdigest()

    def to_dict(self) -> dict[str, Any]:
        return {"version": self.version, "args": self.args}

    @classmethod
    def from_dict(cls, data: object) -> Draft | None:
        """None on anything that is not the shape `to_dict` writes (never raises)."""
        if not isinstance(data, dict) or set(data) != {"version", "args"}:
            return None
        version, args = data["version"], data["args"]
        if isinstance(version, bool) or not isinstance(version, int) or not isinstance(args, dict):
            return None
        return cls(version, args)


@dataclass(frozen=True)
class Shown:
    """What the caller was last read back: the draft's version and hash, and the text."""

    version: int
    hash: str
    text: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"version": self.version, "hash": self.hash, "text": self.text}

    @classmethod
    def from_dict(cls, data: object) -> Shown | None:
        if not isinstance(data, dict) or set(data) != {"version", "hash", "text"}:
            return None
        version, digest, text = data["version"], data["hash"], data["text"]
        if isinstance(version, bool) or not isinstance(version, int):
            return None
        if not isinstance(digest, str) or not isinstance(text, str):
            return None
        return cls(version, digest, text)


@dataclass(frozen=True)
class Incomplete:
    reason: str


@dataclass(frozen=True)
class ConfirmResult:
    outcome: Outcome
    readback: Shown | None = None  # set on stale: the caller must hear this next
    reason: str = ""


def render_readback(draft: Draft) -> Shown:
    items = draft.args.get("items")
    if isinstance(items, list) and items:
        text = "I have: " + ", ".join(str(i) for i in items) + ". Is that right?"
    else:
        text = "I have: " + json.dumps(draft.args, sort_keys=True, default=str) + ". Is that right?"
    return Shown(draft.version, draft.content_hash(), text)


def validate_draft(draft: Draft) -> Incomplete | None:
    """Default completeness check: at least one non-empty value. Replace it per design."""
    if not any(draft.args.values()):
        return Incomplete("empty_draft")
    return None


def noop_write(draft: Draft) -> None:
    """Inert stand-in for the real write. See the module docstring before replacing it."""
    return None


def _same(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


class ConfirmGate:
    def __init__(
        self,
        write: Callable[[Draft], None] = noop_write,
        validate: Callable[[Draft], Incomplete | None] = validate_draft,
    ) -> None:
        self._write = write
        self._validate = validate

    def confirm(
        self,
        asked_version: int | None,
        asked_hash: str | None,
        shown: Shown | None,
        draft: Draft | None,
    ) -> ConfirmResult:
        if draft is None:
            return ConfirmResult("incomplete", reason="no_draft")
        problem = self._validate(draft)
        if problem is not None:
            return ConfirmResult("incomplete", reason=problem.reason)
        current = render_readback(draft)
        if shown is None or asked_version is None or asked_hash is None:
            return ConfirmResult("stale", current, "nothing_read_back")
        same_version = asked_version == shown.version == draft.version
        same_hash = _same(asked_hash, shown.hash) and _same(shown.hash, draft.content_hash())
        if not (same_version and same_hash):
            return ConfirmResult("stale", current, "draft_changed_since_read_back")
        self._write(draft)
        return ConfirmResult("written")
