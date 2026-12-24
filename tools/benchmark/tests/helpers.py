"""Builders for synthetic transcript records. Nothing here is real transcript content."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SINCE = datetime(2026, 12, 10, 10, 0, tzinfo=UTC)
UNTIL = datetime(2026, 12, 10, 11, 0, tzinfo=UTC)
CWD = "/work/app"
USAGE = {
    "input_tokens": 10,
    "output_tokens": 20,
    "cache_creation_input_tokens": 30,
    "cache_read_input_tokens": 40,
}


def stamp(minute: int, hour: int = 10) -> str:
    return f"2026-12-10T{hour:02d}:{minute:02d}:00Z"


def user(
    text: str, minute: int = 5, cwd: str | None = CWD, session: str = "s1", **extra: Any
) -> dict:
    rec: dict[str, Any] = {
        "type": "user",
        "timestamp": stamp(minute),
        "sessionId": session,
        "message": {"role": "user", "content": text},
    }
    if cwd is not None:
        rec["cwd"] = cwd
    rec.update(extra)
    return rec


def tool_result(
    tool_use_id: str, minute: int = 6, cwd: str | None = CWD, session: str = "s1"
) -> dict:
    rec: dict[str, Any] = {
        "type": "user",
        "timestamp": stamp(minute),
        "sessionId": session,
        "message": {
            "role": "user",
            "content": [{"type": "tool_result", "tool_use_id": tool_use_id, "content": "ok"}],
        },
    }
    if cwd is not None:
        rec["cwd"] = cwd
    return rec


def assistant(
    message_id: str | None = "m1",
    minute: int = 5,
    cwd: str | None = CWD,
    session: str = "s1",
    usage: Any = "default",
    tool_use: tuple[str, str] | None = None,
    hour: int = 10,
    timestamp: str | None = None,
    model: str | None = None,
) -> dict:
    message: dict[str, Any] = {"role": "assistant", "content": []}
    if model is not None:
        message["model"] = model
    if message_id is not None:
        message["id"] = message_id
    if usage == "default":
        message["usage"] = dict(USAGE)
    elif usage is not None:
        message["usage"] = usage
    if tool_use is not None:
        message["content"].append(
            {"type": "tool_use", "id": tool_use[0], "name": tool_use[1], "input": {}}
        )
    rec: dict[str, Any] = {
        "type": "assistant",
        "timestamp": timestamp or stamp(minute, hour),
        "sessionId": session,
        "message": message,
    }
    if cwd is not None:
        rec["cwd"] = cwd
    return rec


def write_jsonl(path: Path, records: list[dict], raw_lines: list[str] | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(r) for r in records] + list(raw_lines or [])
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path
