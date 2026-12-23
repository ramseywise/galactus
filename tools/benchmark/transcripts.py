"""Read Claude Code session transcripts for one build window.

`read_window` turns the transcripts of one working directory, inside an explicit UTC
window, into human turns, model calls and token totals. It never reads a fixed path:
the projects directory is an argument. Nothing here calls a model or the network.

Lower is better for the headline, so any value that cannot be computed is a named
reason from `reasons.py`, never 0.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from tools.benchmark import reasons

# Tools whose answer arrives as a `tool_result` user record but is typed by a person.
# A dialog tool missing from this set is not counted, which errs low (accepted limit).
HUMAN_ANSWER_TOOLS = frozenset({"AskUserQuestion"})

_TOKEN_KEYS = (
    ("input_tokens", "input_tokens"),
    ("output_tokens", "output_tokens"),
    ("cache_creation_input_tokens", "cache_creation_tokens"),
    ("cache_read_input_tokens", "cache_read_tokens"),
)

Value = int | str


@dataclass
class WindowResult:
    """Counts for one window. Each of the first six is an int or a reason constant."""

    human_turns: Value
    calls: Value
    input_tokens: Value
    output_tokens: Value
    cache_creation_tokens: Value
    cache_read_tokens: Value
    first_timestamp: str | None
    last_timestamp: str | None
    sessions: int
    cwd_count: int
    lines_skipped: int
    files_unreadable: int
    records_without_cwd: int
    tool_results_unresolved: int
    # The distinct `sessionId` strings of matched records, sorted. `sessions` is their count.
    session_ids: tuple[str, ...] = ()
    # Token totals per `message.model` (model id -> the four count names), summed over the same
    # deduplicated assistant records as the four totals; a record with no model string is
    # keyed `unknown`. When any of the four totals is a reason, this whole field is that same
    # reason string, never a partial map.
    tokens_by_model: dict[str, dict[str, int]] | str = field(default_factory=dict)


def parse_ts(value: Any) -> datetime | None:
    """A timezone-aware timestamp as UTC, or None when missing, not a string or naive."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(UTC)


def _require_utc(name: str, value: datetime) -> None:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be a timezone-aware datetime")


def _check_cwd(cwd: str) -> str:
    if not isinstance(cwd, str) or not cwd or cwd.startswith("~") or not cwd.startswith("/"):
        raise ValueError("cwd must be an absolute path (not empty, not relative, not ~)")
    base = cwd.rstrip("/")
    if not base:
        raise ValueError("cwd must not be the filesystem root: it would match every project")
    return base


def _cwd_matches(record_cwd: str, base: str) -> bool:
    candidate = record_cwd.rstrip("/")
    return candidate == base or candidate.startswith(base + "/")


def _is_subagent_file(path: Path) -> bool:
    return "subagents" in path.parts


def _tool_use_names(records: list[dict[str, Any]]) -> dict[str, str]:
    """Every tool_use id in the file mapped to its tool name, whatever its timestamp."""
    names: dict[str, str] = {}
    for rec in records:
        message = rec.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, list):
            continue
        for block in content:
            if isinstance(block, dict) and block.get("type") == "tool_use":
                block_id = block.get("id")
                if isinstance(block_id, str):
                    names[block_id] = str(block.get("name"))
    return names


def _zero_tokens() -> dict[str, int]:
    return {name: 0 for _, name in _TOKEN_KEYS}


def _valid_usage(usage: Any) -> dict[str, int] | None:
    """The four token counts when every one is a non-negative int (not a bool), else None."""
    if not isinstance(usage, dict):
        return None
    out: dict[str, int] = {}
    for source_key, name in _TOKEN_KEYS:
        raw = usage.get(source_key)
        if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
            return None
        out[name] = raw
    return out


@dataclass
class _AssistantTally:
    """Calls and token totals over the assistant records a window matched."""

    matched: int = 0
    calls: int = 0
    usage_bad: bool = False
    totals: dict[str, int] = field(default_factory=_zero_tokens)
    by_model: dict[str, dict[str, int]] = field(default_factory=dict)
    _seen_ids: set[str] = field(default_factory=set)

    def add(self, message: dict[str, Any]) -> None:
        """Count one record. A repeated message id is one call, and its first copy is the one
        priced; unusable usage on any copy marks the whole window."""
        self.matched += 1
        usage = _valid_usage(message.get("usage"))
        if usage is None:
            self.usage_bad = True
        message_id = message.get("id")
        if isinstance(message_id, str) and message_id:
            if message_id in self._seen_ids:
                return
            self._seen_ids.add(message_id)
        self.calls += 1
        if usage is None:
            return
        model = message.get("model")
        model_key = model if isinstance(model, str) and model else "unknown"
        bucket = self.by_model.setdefault(model_key, _zero_tokens())
        for name, count in usage.items():
            self.totals[name] += count
            bucket[name] += count


def read_window(
    projects_dir: str | Path,
    since: datetime,
    until: datetime,
    cwd: str,
) -> WindowResult:
    """Human turns, calls and token totals for records in [since, until] under `cwd`."""
    root = Path(projects_dir)
    if not root.is_dir():
        raise ValueError("projects_dir does not exist or is not a directory")
    _require_utc("since", since)
    _require_utc("until", until)
    since_utc = since.astimezone(UTC)
    until_utc = until.astimezone(UTC)
    if since_utc > until_utc:
        raise ValueError("since is later than until")
    base = _check_cwd(cwd)

    human_turns = 0
    matched_total = 0
    lines_skipped = 0
    files_unreadable = 0
    records_without_cwd = 0
    tool_results_unresolved = 0
    assistant = _AssistantTally()
    stamps: list[datetime] = []
    sessions: set[str] = set()
    cwds: set[str] = set()

    # rglob skips a directory it cannot list without raising, so its transcripts would vanish
    # from the window unseen. Each such directory is an unreadable source: contents unknown.
    def _unlistable(_error: OSError) -> None:
        nonlocal files_unreadable
        files_unreadable += 1

    for _dir, _dirs, _files in os.walk(root, onerror=_unlistable):
        pass

    for path in sorted(root.rglob("*.jsonl")):
        subagent = _is_subagent_file(path)
        records: list[dict[str, Any]] = []
        file_malformed = 0
        try:
            # A file last written before the window opened cannot hold a record
            # stamped inside it, so it is skipped unread. This keeps a run's cost
            # tied to recent history rather than all of it.
            if path.stat().st_mtime < since_utc.timestamp():
                continue
            raw_lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            # Contents unknown, so the file cannot be shown not to match the window.
            files_unreadable += 1
            continue
        for line in raw_lines:
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                file_malformed += 1
                continue
            if not isinstance(rec, dict):
                file_malformed += 1
                continue
            records.append(rec)

        tool_names = _tool_use_names(records)
        file_matched = 0

        for rec in records:
            role = rec.get("type")
            if role not in ("user", "assistant"):
                continue
            if role == "user" and (rec.get("isMeta") or rec.get("isCompactSummary")):
                continue
            stamp = parse_ts(rec.get("timestamp"))
            rec_cwd = rec.get("cwd")
            if stamp is None or (rec_cwd is not None and not isinstance(rec_cwd, str)):
                file_malformed += 1
                continue
            if not (since_utc <= stamp <= until_utc):
                continue
            if not rec_cwd:
                records_without_cwd += 1
                continue
            if not _cwd_matches(rec_cwd, base):
                continue
            if role == "user" and subagent:
                # A subagent's user record is the parent's dispatch prompt or a tool
                # result: never a human turn, and not a matched record of its own.
                continue

            file_matched += 1
            matched_total += 1
            stamps.append(stamp)
            cwds.add(rec_cwd.rstrip("/"))
            session_id = rec.get("sessionId")
            if isinstance(session_id, str):
                sessions.add(session_id)

            message = rec.get("message")
            message = message if isinstance(message, dict) else {}

            if role == "assistant":
                assistant.add(message)
                continue

            content = message.get("content")
            results = (
                [b for b in content if isinstance(b, dict) and b.get("type") == "tool_result"]
                if isinstance(content, list)
                else []
            )
            if not results:
                human_turns += 1
                continue
            ids = [b.get("tool_use_id") for b in results]
            if any(i not in tool_names for i in ids):
                tool_results_unresolved += 1
            if any(tool_names.get(i) in HUMAN_ANSWER_TOOLS for i in ids):
                human_turns += 1

        if file_matched:
            lines_skipped += file_malformed

    stamps.sort()
    first = stamps[0].isoformat() if stamps else None
    last = stamps[-1].isoformat() if stamps else None

    def everything(reason: str) -> WindowResult:
        return WindowResult(
            human_turns=reason,
            calls=reason,
            input_tokens=reason,
            output_tokens=reason,
            cache_creation_tokens=reason,
            cache_read_tokens=reason,
            first_timestamp=first,
            last_timestamp=last,
            sessions=len(sessions),
            cwd_count=len(cwds),
            lines_skipped=lines_skipped,
            files_unreadable=files_unreadable,
            records_without_cwd=records_without_cwd,
            tool_results_unresolved=tool_results_unresolved,
            session_ids=tuple(sorted(sessions)),
            tokens_by_model=reason,
        )

    if files_unreadable > 0:
        return everything(reasons.FILE_UNREADABLE)
    if lines_skipped > 0:
        return everything(reasons.LINES_SKIPPED)
    if records_without_cwd > 0:
        return everything(reasons.CWD_MISSING)
    if matched_total == 0:
        return everything(reasons.NO_MATCHING_RECORDS)

    result = everything(reasons.NO_MATCHING_RECORDS)
    if tool_results_unresolved > 0:
        result.human_turns = reasons.TOOL_USE_UNRESOLVED
    elif human_turns == 0:
        result.human_turns = reasons.NO_HUMAN_TURN_IN_WINDOW
    else:
        result.human_turns = human_turns

    if assistant.matched == 0:
        for attr in ("calls", *(name for _, name in _TOKEN_KEYS)):
            setattr(result, attr, reasons.NO_ASSISTANT_RECORD_IN_WINDOW)
        result.tokens_by_model = reasons.NO_ASSISTANT_RECORD_IN_WINDOW
        return result

    result.calls = assistant.calls
    if assistant.usage_bad:
        for _, name in _TOKEN_KEYS:
            setattr(result, name, reasons.USAGE_FIELDS_MISSING)
        result.tokens_by_model = reasons.USAGE_FIELDS_MISSING
    else:
        result.tokens_by_model = assistant.by_model
        for name, total in assistant.totals.items():
            setattr(result, name, total)
    return result
