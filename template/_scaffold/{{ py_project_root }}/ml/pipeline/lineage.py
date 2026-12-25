"""One lineage record per step, linking its outputs to the inputs and code that made them.

`lineage/<partition>/<step>.json` has a `deterministic` block (step, inputs, output
sha256, model and code version, skip reason) that a rerun on the same inputs reproduces
byte for byte, and a `run` block (`run_id`, `started_at`) that differs every run. Only the
deterministic block belongs to the idempotency claim.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from ml.pipeline.core import RunContext, Step, StepResult, atomic_write


def sha256_file(path: Path | str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def lineage_path(out_dir: Path | str, partition: str, step_name: str) -> Path:
    return Path(out_dir) / "lineage" / partition / f"{step_name}.json"


def _dump(record: dict) -> str:
    return json.dumps(record, indent=1, sort_keys=True) + "\n"


def write_lineage(
    ctx: RunContext, partition: str, step: Step, result: StepResult, output_paths: list[Path]
) -> Path:
    """Write the record for a finished step. A declared output that is missing raises, so a
    step that claims an output it did not write fails instead of getting a clean record."""
    declared = set(step.resolved_inputs(partition))
    unknown = set(result.input_fingerprints) - declared
    if unknown:
        raise ValueError(f"step {step.name!r} recorded undeclared inputs: {sorted(unknown)}")
    outputs: dict[str, str] = {}
    for rel, path in zip(step.resolved_outputs(partition), output_paths, strict=True):
        if not Path(path).is_file():
            raise FileNotFoundError(f"step {step.name!r} declared output {rel!r} but wrote none")
        outputs[rel] = sha256_file(path)
    record = {
        "status": result.status,
        "deterministic": {
            "step": step.name,
            "partition": partition,
            "status": result.status,
            "reason": result.reason,
            "inputs": dict(result.input_fingerprints),
            "outputs": outputs,
            "model_version": result.model_version,
            "code_version": ctx.code_version,
        },
        "run": {"run_id": ctx.run_id, "started_at": ctx.started_at},
    }
    target = lineage_path(ctx.out_dir, partition, step.name)
    atomic_write(target, _dump(record))
    return target


def write_failed_lineage(ctx: RunContext, partition: str, step: Step, exc: BaseException) -> Path:
    """The step failed: its old record would otherwise still describe a good output."""
    record = {
        "status": "failed",
        "error": f"{type(exc).__name__}: {exc}",
        "run": {"run_id": ctx.run_id, "started_at": ctx.started_at},
        "deterministic": {"step": step.name, "partition": partition, "status": "failed"},
    }
    target = lineage_path(ctx.out_dir, partition, step.name)
    atomic_write(target, _dump(record))
    return target


def mark_stale(ctx: RunContext, partition: str, step: Step) -> Path:
    """A later step did not run because an earlier one failed: whatever its record says is
    from an older run and is marked so."""
    target = lineage_path(ctx.out_dir, partition, step.name)
    if target.is_file():
        record = json.loads(target.read_text(encoding="utf-8"))
    else:
        record = {
            "status": "not_run",
            "deterministic": {"step": step.name, "partition": partition, "status": "not_run"},
        }
    record["stale_since_run_id"] = ctx.run_id
    atomic_write(target, _dump(record))
    return target
