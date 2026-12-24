"""Per-run trace: JSON lines in ``trace.jsonl`` through a per-instance structlog logger.

No global structlog configuration is touched, so two tracers on two directories never
write to each other's file.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
from pathlib import Path
from typing import Any

import structlog

from prototyper.runfs import RunDir, RunWriteError, torn_tail_lead

TRACE_FILE = "trace.jsonl"
_PER_WRITE_FIELDS = frozenset({"ts"})


def decision_id(gate: str, gate_revision: int, decision: dict[str, Any]) -> str:
    """sha256(gate, gate revision counter, canonical decision JSON) (A11)."""
    canonical = json.dumps(decision, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(f"{gate}\n{gate_revision}\n{canonical}".encode()).hexdigest()


class Tracer:
    def __init__(self, run_dir: Path | str):
        self.path = RunDir(run_dir).path(TRACE_FILE)  # guarded: never through a symlink out
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            # A process killed mid-write leaves half a line. Start a new one, so the first
            # event of this process is not fused onto the fragment and lost with it.
            with open(self.path, "a+b") as raw:
                lead = torn_tail_lead(raw)
                if lead:
                    raw.write(lead)
            self._fh = open(self.path, "a", encoding="utf-8", buffering=1)  # noqa: SIM115
        except OSError as err:
            raise RunWriteError(f"cannot write {self.path}: {err.strerror or err}") from err
        self._log = structlog.wrap_logger(
            structlog.WriteLogger(self._fh),
            processors=[
                structlog.processors.TimeStamper(fmt="iso", utc=True, key="ts"),
                structlog.processors.JSONRenderer(default=str, ensure_ascii=False),
            ],
        )

    def event(self, name: str, **fields: Any) -> None:
        try:
            self._log.msg(name, **fields)
        except RunWriteError:
            raise
        except OSError as err:
            raise RunWriteError(f"cannot write {self.path}: {err.strerror or err}") from err

    def start(self, node: str, **fields: Any) -> None:
        self.event(f"graph.{node}.start", **fields)

    def done(self, node: str, **fields: Any) -> None:
        self.event(f"graph.{node}.done", **fields)

    def decision(self, gate: str, gate_revision: int, decision: dict[str, Any]) -> str:
        did = decision_id(gate, gate_revision, decision)
        self.event(
            f"graph.{gate}.decision",
            decision_id=did,
            gate_revision=gate_revision,
            decision=decision,
        )
        return did

    def close(self) -> None:
        with contextlib.suppress(OSError):  # a flush that fails here was already reported
            self._fh.close()

    def __enter__(self) -> Tracer:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def read_events(trace_path: Path | str) -> list[dict[str, Any]]:
    """Every whole event. A line that is not a JSON object is a write torn by a kill or a
    full disk: it is skipped, so one lost event never makes the rest unreadable."""
    p = Path(trace_path)
    if not p.exists():
        return []
    events = []
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            events.append(event)
    return events


def human_inputs(trace_path: Path | str) -> int:
    """Distinct gate decisions: duplicate events carrying the same decision_id count once."""
    ids = set()
    for ev in read_events(trace_path):
        name = ev.get("event", "")
        if name.startswith("graph.") and name.endswith(".decision"):
            ids.add(
                ev.get("decision_id")
                or hashlib.sha256(
                    json.dumps(
                        {k: v for k, v in ev.items() if k not in _PER_WRITE_FIELDS},
                        sort_keys=True,
                    ).encode()
                ).hexdigest()
            )
    return len(ids)
