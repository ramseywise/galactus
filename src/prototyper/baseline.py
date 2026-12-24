"""Thin adapter over the existing prototyping graders in ``evals/proto-research/run.py``.

The module is loaded by file path, read-only, because a plain ``import run`` collides with
``runs/ai/marketing-comms/evals/run.py`` (``pyproject.toml`` puts both on the import path).
No grader is reimplemented here: the wrappers only reshape what ``run.py`` returns.
"""

from __future__ import annotations

import importlib.util
import sys
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType

from prototyper.sections import repo_root as _repo_root

MODULE_NAME = "prototyping_eval_run"
# Nothing lives here: a course citation is counted as unresolved and reported, never dropped.
NO_COURSE_ROOT = Path("/nonexistent/prototyper-course-root")


@dataclass(frozen=True)
class CitationReport:
    total: int  # local citations (the only kind that can be checked offline)
    resolved: int
    unresolved: list[str]
    rate: float | None  # None when there is nothing to resolve
    unchecked: list[str] = field(default_factory=list)  # url / named: reported, not graded


@dataclass(frozen=True)
class UnsourcedReport:
    unsourced: list[str]
    total: int
    rate: float | None

    @property
    def count(self) -> int:
        return len(self.unsourced)


def load_grader() -> ModuleType:
    """Load ``evals/proto-research/run.py`` under ``prototyping_eval_run``; never touches ``run``."""
    path = _repo_root() / "evals" / "proto-research" / "run.py"
    existing = sys.modules.get(MODULE_NAME)
    if existing is not None and Path(getattr(existing, "__file__", "")).resolve() == path:
        return existing
    spec = importlib.util.spec_from_file_location(MODULE_NAME, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load the prototyping grader from {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[MODULE_NAME] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(MODULE_NAME, None)
        raise
    return module


def extract_citations(text: str) -> list:
    return load_grader().extract_citations(text)


def resolve_citations(text: str, repo_root: Path | str) -> CitationReport:
    grader = load_grader()
    root = Path(repo_root).resolve()
    resolved = 0
    unresolved: list[str] = []
    unchecked: list[str] = []
    for citation in grader.extract_citations(text):
        if citation.kind != "local":
            unchecked.append(citation.ref)
            continue
        if grader.resolve_local(citation.ref, (root,), NO_COURSE_ROOT) is not None:
            resolved += 1
        else:
            unresolved.append(citation.ref)
    total = resolved + len(unresolved)
    return CitationReport(
        total=total,
        resolved=resolved,
        unresolved=unresolved,
        rate=(resolved / total) if total else None,
        unchecked=unchecked,
    )


def unsourced_rate(text: str, request: str = "") -> UnsourcedReport:
    unsourced, total = load_grader().unsourced_numbers(text, request)
    return UnsourcedReport(
        unsourced=list(unsourced),
        total=total,
        rate=(len(unsourced) / total) if total else None,
    )
