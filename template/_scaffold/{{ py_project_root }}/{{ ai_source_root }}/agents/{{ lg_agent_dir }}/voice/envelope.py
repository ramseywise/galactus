"""The turn envelope: the only four things the model may say, parsed strictly.

`parse_turn` never raises. Anything that is not exactly one of the four shapes (not JSON,
an unknown type, an extra key, a wrong field type) comes back as `BadTurn(reason)`, and the
graph re-prompts. Two bad turns in a row end the session in an abstain: abstaining is a
legitimate terminal state, not an error branch.

The confirm turn may carry a `version` and `hash`. They are never trusted: the graph derives
the pair it acts on from the caller's own words and the read-back last shown, and refuses a
confirm whose fields disagree.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

TURN_TYPES = ("say", "tool_call", "confirm", "end")
MAX_BAD_TURNS = 2
MAX_RAW_CHARS = 8000

_KEYS: dict[str, frozenset[str]] = {
    "say": frozenset({"type", "text"}),
    "tool_call": frozenset({"type", "name", "args"}),
    "confirm": frozenset({"type", "version", "hash"}),
    "end": frozenset({"type", "abstain", "reason"}),
}


@dataclass(frozen=True)
class Say:
    text: str


@dataclass(frozen=True)
class ToolCall:
    name: str
    args: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Confirm:
    version: int | None = None
    hash: str | None = None


@dataclass(frozen=True)
class End:
    abstain: bool = False
    reason: str = ""


@dataclass(frozen=True)
class BadTurn:
    reason: str


Turn = Say | ToolCall | Confirm | End


def parse_turn(raw: object) -> Turn | BadTurn:
    if isinstance(raw, bytes):
        try:
            raw = raw.decode("utf-8")
        except UnicodeDecodeError:
            return BadTurn("not_text")
    if not isinstance(raw, str):
        return BadTurn("not_text")
    if len(raw) > MAX_RAW_CHARS:
        return BadTurn("too_long")
    try:
        data = json.loads(raw)
    except ValueError:
        return BadTurn("not_json")
    if not isinstance(data, dict):
        return BadTurn("not_an_object")
    kind = data.get("type")
    if kind not in TURN_TYPES:
        return BadTurn("unknown_type")
    if not set(data) <= _KEYS[kind]:
        return BadTurn("extra_keys")
    if kind == "say":
        text = data.get("text")
        if not isinstance(text, str) or not text.strip():
            return BadTurn("bad_field:text")
        return Say(text)
    if kind == "tool_call":
        name, args = data.get("name"), data.get("args", {})
        if not isinstance(name, str) or not name.strip():
            return BadTurn("bad_field:name")
        if not isinstance(args, dict):
            return BadTurn("bad_field:args")
        return ToolCall(name, args)
    if kind == "confirm":
        version, digest = data.get("version"), data.get("hash")
        if version is not None and (isinstance(version, bool) or not isinstance(version, int)):
            return BadTurn("bad_field:version")
        if digest is not None and not isinstance(digest, str):
            return BadTurn("bad_field:hash")
        return Confirm(version, digest)
    abstain, reason = data.get("abstain", False), data.get("reason", "")
    if not isinstance(abstain, bool):
        return BadTurn("bad_field:abstain")
    if not isinstance(reason, str):
        return BadTurn("bad_field:reason")
    return End(abstain, reason[:120])


def escalate(consecutive_bad: int) -> End | None:
    """The terminal turn once bad turns reach the cap, else None."""
    if consecutive_bad >= MAX_BAD_TURNS:
        return End(abstain=True, reason="bad_turns")
    return None
