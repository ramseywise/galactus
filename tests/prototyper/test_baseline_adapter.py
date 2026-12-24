import subprocess
import sys
from pathlib import Path

from prototyper import baseline
from prototyper.sections import repo_root

ROOT = repo_root()


def test_adapter_loads_without_altering_sys_modules_run():
    before = sys.modules.get("run")
    module = baseline.load_grader()
    assert module.__name__ == "prototyping_eval_run"
    assert sys.modules.get("run") is before
    assert baseline.load_grader() is module  # idempotent


def test_resolve_citations_one_resolved_one_unresolved():
    text = (
        "The router is described in `.claude/specs/agent-architecture.md` and the "
        "other note is `docs/never-written-this-file.md`."
    )
    report = baseline.resolve_citations(text, ROOT)
    assert report.total == 2
    assert report.resolved == 1
    assert report.unresolved == ["docs/never-written-this-file.md"]
    assert report.rate == 0.5


def test_course_citation_is_unresolved_and_reported():
    text = "See `course/pillar/notes/01-a.md` for the rationale."
    report = baseline.resolve_citations(text, ROOT)
    assert report.resolved == 0
    assert report.unresolved == ["course/pillar/notes/01-a.md"]


def test_no_citations_gives_rate_none():
    report = baseline.resolve_citations("Nothing cited here.", ROOT)
    assert (report.total, report.rate) == (0, None)


def test_unsourced_rate_matches_the_grader_directly():
    text = "It has 5 steps and 12 retries."
    direct = baseline.load_grader().unsourced_numbers(text, "")
    report = baseline.unsourced_rate(text)
    assert (report.unsourced, report.total) == (direct[0], direct[1])
    assert report.count == len(direct[0])
    assert report.rate == (len(direct[0]) / direct[1] if direct[1] else None)


def test_evals_proto_research_is_unchanged():
    out = subprocess.run(
        ["git", "diff", "--stat", "--", "evals/proto-research"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    assert out.stdout == ""
    assert Path(baseline.load_grader().__file__).is_relative_to(ROOT / "evals" / "proto-research")
