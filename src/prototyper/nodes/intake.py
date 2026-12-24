"""``intake_prd``: validate the PRD file, create the run directory, open the trace."""

from __future__ import annotations

import hashlib
import math
from pathlib import Path
from typing import Any

from prototyper.nodes import NodeContext
from prototyper.runfs import RunDir, default_run_dir, make_slug
from prototyper.state import GraphState
from prototyper.trace import Tracer

MAX_PRD_TOKENS = 20_000  # estimated as bytes / 4
PRD_SNAPSHOT = "prd.snapshot.md"  # run-relative


class IntakeError(ValueError):
    """The PRD cannot be read as a PRD: missing, empty, or over the size cap."""


def intake_prd(state: GraphState, ctx: NodeContext) -> dict[str, Any]:
    raw_path = state.get("prd_path")
    if not raw_path:
        raise IntakeError("state has no prd_path")
    path = Path(raw_path).expanduser().resolve()
    if not path.is_file():
        raise IntakeError(f"PRD not found: {raw_path}")
    # The size is checked before the file is loaded; the cap rejects without reading it.
    size = path.stat().st_size
    est = math.ceil(size / 4)
    if est > MAX_PRD_TOKENS:
        raise IntakeError(f"PRD is ~{est} tokens, over the {MAX_PRD_TOKENS} cap: {raw_path}")
    data = path.read_bytes()
    if not data.strip():
        raise IntakeError(f"PRD is empty: {raw_path}")
    est = math.ceil(len(data) / 4)  # the file may have grown between stat and read
    if est > MAX_PRD_TOKENS:
        raise IntakeError(f"PRD is ~{est} tokens, over the {MAX_PRD_TOKENS} cap: {raw_path}")
    try:
        data.decode("utf-8")
    except UnicodeDecodeError as err:
        raise IntakeError(
            f"PRD is not valid UTF-8 ({err.reason} at byte {err.start}): {raw_path}"
        ) from err

    sha = hashlib.sha256(data).hexdigest()
    slug = state.get("slug") or make_slug(path)
    run_dir = state.get("run_dir")
    if not run_dir:
        run_id = state.get("run_id")
        if not run_id:
            raise IntakeError("state has neither run_dir nor run_id")
        run_dir = str(default_run_dir(ctx.repo_root, slug, run_id))
    root = RunDir(run_dir).root
    root.mkdir(parents=True, exist_ok=True)
    if ctx.tracer is not None:
        ctx.tracer.close()
    ctx.run = RunDir(root)
    ctx.run.write_bytes(PRD_SNAPSHOT, data)  # the only copy later nodes trust
    ctx.tracer = Tracer(root)
    ctx.tracer.start("intake_prd", prd_sha256=sha, bytes=len(data), est_tokens=est)

    out: dict[str, Any] = {
        "prd_path": str(path),
        "prd_sha256": sha,
        "prd_snapshot": PRD_SNAPSHOT,
        "run_dir": str(root),
        "slug": slug,
        "course_grounding": "not_run",
    }
    ctx.tracer.done("intake_prd", slug=slug, run_dir=str(root), course_grounding="not_run")
    return out
