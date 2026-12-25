"""Run named steps for one date partition, or for a range of them.

Idempotency: the partition is an argument, every step replaces its own outputs atomically,
and a rerun therefore leaves the same bytes. A good run is also copied under
`history/<partition>/<run_id>/`, so a rerun never destroys the last good version. Nothing
is ever deleted from `history/`; the README says how to prune it.

`runs/<partition>/_run.json` is written `running` before the first step and rewritten to
`ok`, `ok_with_skips` or `failed` only at the end. Any other value (a killed process
leaves `running`) means the run is incomplete, whatever outputs are lying around.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import shutil
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from ml.pipeline.core import (
    PartitionLockedError,
    RunContext,
    Step,
    atomic_write,
    validate_partition,
    validate_steps,
)
from ml.pipeline.core import (
    code_version as compute_code_version,
)
from ml.pipeline.lineage import mark_stale, write_failed_lineage, write_lineage

logger = logging.getLogger(__name__)


@dataclass
class RunRecord:
    partition: str
    run_id: str
    started_at: str
    status: str = "running"  # running | ok | ok_with_skips | failed | locked
    steps: list[dict[str, Any]] = field(default_factory=list)
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "partition": self.partition,
            "run_id": self.run_id,
            "started_at": self.started_at,
            "status": self.status,
            "steps": self.steps,
            "error": self.error,
        }

    @property
    def failed(self) -> bool:
        return self.status in ("failed", "locked")

    @property
    def skipped_steps(self) -> int:
        return sum(1 for s in self.steps if s["status"] == "skipped")


def _now_iso() -> str:
    return datetime.fromtimestamp(time.time(), tz=UTC).isoformat(timespec="seconds")


def run_path(out_dir: Path | str, partition: str) -> Path:
    return Path(out_dir) / "runs" / partition / "_run.json"


def _write_run(out_dir: Path, record: RunRecord) -> None:
    atomic_write(
        run_path(out_dir, record.partition),
        json.dumps(record.to_dict(), indent=1, sort_keys=True) + "\n",
    )


def _snapshot(out_dir: Path, partition: str, run_id: str, steps: Sequence[Step]) -> None:
    dest = out_dir / "history" / partition / run_id
    for step in steps:
        for rel in step.resolved_outputs(partition):
            target = dest / Path(rel).name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(out_dir / rel, target)
        lineage = out_dir / "lineage" / partition / f"{step.name}.json"
        (dest / "lineage").mkdir(parents=True, exist_ok=True)
        shutil.copy2(lineage, dest / "lineage" / lineage.name)


def run_partition(
    steps: Sequence[Step],
    partition: str,
    *,
    out_dir: Path | str,
    code_version: dict[str, Any] | None = None,
) -> RunRecord:
    """Run `steps` in list order for one partition; stop at the first failing step."""
    validate_partition(partition)
    validate_steps(steps)
    out = Path(out_dir)
    ctx = RunContext(
        out_dir=out,
        run_id=uuid.uuid4().hex,
        started_at=_now_iso(),
        code_version=code_version if code_version is not None else compute_code_version(),
    )
    record = RunRecord(partition=partition, run_id=ctx.run_id, started_at=ctx.started_at)

    lock = out / "runs" / partition / ".lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        raise PartitionLockedError(
            f"partition {partition} is locked ({lock}); if no run is active, delete that file"
        ) from None
    try:
        os.close(fd)
        _write_run(out, record)
        failed_at: int | None = None
        for index, step in enumerate(steps):
            try:
                result = step.fn(partition, ctx)
                paths = [out / rel for rel in step.resolved_outputs(partition)]
                write_lineage(ctx, partition, step, result, paths)
            except Exception as exc:  # noqa: BLE001 - a step failure is recorded, never raised
                msg = f"{type(exc).__name__}: {exc}"
                record.steps.append({"step": step.name, "status": "failed", "reason": msg})
                record.error = f"{step.name}: {msg}"
                with contextlib.suppress(
                    Exception
                ):  # the run already failed; do not mask the cause
                    write_failed_lineage(ctx, partition, step, exc)
                failed_at = index
                break
            record.steps.append(
                {"step": step.name, "status": result.status, "reason": result.reason}
            )
        if failed_at is not None:
            for later in steps[failed_at + 1 :]:
                record.steps.append({"step": later.name, "status": "not_run", "reason": None})
                try:
                    mark_stale(ctx, partition, later)
                except OSError as exc:
                    # the run is already failed (exit 3); say the stale marker is missing too
                    logger.warning("could not mark %s stale: %s", later.name, exc)
                    record.error = (
                        f"{record.error}; could not mark {later.name} stale: "
                        f"{type(exc).__name__}: {exc}"
                    )
            record.status = "failed"
        else:
            record.status = "ok_with_skips" if record.skipped_steps else "ok"
            try:
                _snapshot(out, partition, ctx.run_id, steps)
            except Exception as exc:  # noqa: BLE001 - a step failure is recorded, never raised
                record.status = "failed"
                record.error = f"history: {type(exc).__name__}: {exc}"
        _write_run(out, record)
        if not record.failed:
            hist = out / "history" / partition / ctx.run_id
            atomic_write(
                hist / "_run.json", json.dumps(record.to_dict(), indent=1, sort_keys=True) + "\n"
            )
        return record
    finally:
        lock.unlink(missing_ok=True)


def date_range(start: str, end: str) -> list[str]:
    s = date.fromisoformat(validate_partition(start))
    e = date.fromisoformat(validate_partition(end))
    if s > e:
        raise ValueError(f"start {start} is after end {end}")
    return [str(s + timedelta(days=i)) for i in range((e - s).days + 1)]


def backfill(
    steps: Sequence[Step],
    start: str,
    end: str,
    *,
    out_dir: Path | str,
    dates: Sequence[str] | None = None,
    code_version: dict[str, Any] | None = None,
) -> list[RunRecord]:
    """Ascending inclusive range (or just `dates`, for a rerun of the failed ones). A failed
    or locked partition is recorded and the loop continues. Failed dates are written, one
    per line, to `runs/_backfill/<start>_<end>.failed`."""
    if dates is None:
        days = date_range(start, end)
    else:
        days = sorted({validate_partition(d) for d in dates})
        if not days:
            raise ValueError("dates is empty")
        start, end = days[0], days[-1]
    validate_steps(steps)
    version = code_version if code_version is not None else compute_code_version()
    records: list[RunRecord] = []
    for day in days:
        try:
            records.append(run_partition(steps, day, out_dir=out_dir, code_version=version))
        except PartitionLockedError as exc:
            records.append(
                RunRecord(
                    partition=day, run_id="", started_at=_now_iso(), status="locked", error=str(exc)
                )
            )
    failed = refused(records)
    atomic_write(
        Path(out_dir) / "runs" / "_backfill" / f"{start}_{end}.failed",
        "".join(f"{p}\n" for p in failed),
    )
    return records


def refused(records: Sequence[RunRecord]) -> list[str]:
    """Partitions that failed or were locked: the ones whose outputs may be stale."""
    return [r.partition for r in records if r.failed]
