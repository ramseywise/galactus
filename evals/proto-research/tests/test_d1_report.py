"""Report-level D1 tests: the combined component line, scorer refusals via main, gate failures."""

from __future__ import annotations

import importlib.util
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))

import eval_sidecar as es  # noqa: E402

_spec = importlib.util.spec_from_file_location("d1_report_run", HERE / "run.py")
assert _spec is not None and _spec.loader is not None
run = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = run
_spec.loader.exec_module(run)

WINDOW = (datetime(2000, 1, 1, tzinfo=UTC), datetime(2000, 1, 1, 0, 0, 1, tzinfo=UTC))
SHORT = "### Recommendation\nUse one call.\n"
COUNT = "<critique>Listed.</critique><count>{n}</count>"
VERDICT = "<critique>Reasoned.</critique><verdict>PASS</verdict>"


def good_row(query: str = "q", n: int = 2, run_id: str = "r1") -> dict:
    return {
        "ts": "2000-01-01T00:00:00.500+00:00",
        "tool": "search_wiki",
        "query": query,
        "domain": "course",
        "n_results": n,
        "degraded": [],
        "caller": f"proto-eval-{run_id}",
    }


def put(
    outputs: Path,
    case_id: str,
    text: str,
    *,
    arm: str = "grounded",
    run_id: str = "r1",
    rows: list[dict] | None = None,
    transcript: str = "t",
) -> None:
    (outputs / f"{case_id}.md").write_text(text)
    lines, _ = es.parse_query_lines(text)
    resp = SimpleNamespace(transcript=transcript, retries=0, input_tokens=0, output_tokens=0)
    es.write_sidecar(
        outputs, es.build_sidecar(case_id, arm, run_id, resp, WINDOW, rows or [], text, lines)
    )
    (outputs / f"{case_id}.transcript.txt").write_text(transcript)


@pytest.fixture
def setup(tmp_path: Path) -> dict:
    cases = tmp_path / "cases.jsonl"
    rows = [
        {
            "case_id": f"c{i}",
            "category": "rag",
            "prompt": "p",
            "minimum_solution": "m",
            "minimum_size": "small",
        }
        for i in (1, 2)
    ]
    cases.write_text("\n".join(json.dumps(r) for r in rows))
    course = tmp_path / "learn-ai-engineering"
    course.mkdir()
    outputs = tmp_path / "out"
    outputs.mkdir()
    args = [
        "--cases",
        str(cases),
        "--outputs",
        str(outputs),
        "--course-root",
        str(course),
        "--json",
    ]
    return {"args": args, "outputs": outputs, "tmp": tmp_path}


def judgments(path: Path, extras: dict[str, int], deferred: dict[str, int]) -> Path:
    replies = {}
    for case_id in ("c1", "c2"):
        replies[run.scope_prompt_id(case_id)] = VERDICT
        replies[run.components_prompt_id(case_id)] = COUNT.format(n=extras[case_id])
        replies[run.deferred_prompt_id(case_id)] = COUNT.format(n=deferred[case_id])
    path.write_text("\n".join(json.dumps({"id": k, "response": v}) for k, v in replies.items()))
    return path


def score(setup: dict, capsys: pytest.CaptureFixture[str], *extra: str) -> tuple[int, dict | str]:
    code = run.main([*setup["args"], *extra])
    out = capsys.readouterr()
    return code, (json.loads(out.out) if out.out.strip().startswith("{") else out.err)


def fill(setup: dict, **kwargs: object) -> None:
    for case_id in ("c1", "c2"):
        put(setup["outputs"], case_id, SHORT, arm="baseline", **kwargs)  # type: ignore[arg-type]


def test_relabelling_between_extras_and_deferred_leaves_the_combined_figure_up_to_the_reader(
    setup: dict, capsys: pytest.CaptureFixture[str]
) -> None:
    """Extras 4 -> 1 and deferred 2 -> 8: each moves a lot, the combined line is what to read."""
    fill(setup)
    before = judgments(setup["tmp"] / "j1.jsonl", {"c1": 2, "c2": 2}, {"c1": 1, "c2": 1})
    after = judgments(setup["tmp"] / "j2.jsonl", {"c1": 1, "c2": 0}, {"c1": 4, "c2": 4})
    _, first = score(setup, capsys, "--judgments", str(before))
    _, second = score(setup, capsys, "--judgments", str(after))
    assert first["evidence"]["extra_components"]["total"] == 4
    assert first["evidence"]["deferred_components"]["total"] == 2
    assert first["evidence"]["components_together"]["combined"] == 6
    assert second["evidence"]["extra_components"]["total"] == 1
    assert second["evidence"]["deferred_components"]["total"] == 8
    assert second["evidence"]["components_together"]["combined"] == 9


def test_the_text_report_prints_one_combined_line(
    setup: dict, capsys: pytest.CaptureFixture[str]
) -> None:
    fill(setup)
    j = judgments(setup["tmp"] / "j.jsonl", {"c1": 1, "c2": 1}, {"c1": 2, "c2": 2})
    setup["args"].remove("--json")
    code = run.main([*setup["args"], "--judgments", str(j)])
    out = capsys.readouterr().out
    assert code == 0
    assert out.count("Extras + deferred:") == 1
    assert "2 extra" in out and "4 deferred" in out


def test_deterministic_only_has_no_combined_figure(
    setup: dict, capsys: pytest.CaptureFixture[str]
) -> None:
    fill(setup)
    code, report = score(setup, capsys)
    assert code == 0 and report["evidence"]["components_together"] is None


def test_a_missing_sidecar_exits_2(setup: dict, capsys: pytest.CaptureFixture[str]) -> None:
    fill(setup)
    (setup["outputs"] / "c1.sidecar.json").unlink()
    code, err = score(setup, capsys)
    assert code == 2 and "c1" in err


def test_a_mixed_arm_exits_2(setup: dict, capsys: pytest.CaptureFixture[str]) -> None:
    put(setup["outputs"], "c1", SHORT, arm="baseline")
    put(setup["outputs"], "c2", SHORT, arm="no-grounding")
    code, err = score(setup, capsys)
    assert code == 2
    assert "mixed arm in one directory" in err
    assert "baseline -> c1" in err and "no-grounding -> c2" in err


def test_a_mixed_run_exits_2(setup: dict, capsys: pytest.CaptureFixture[str]) -> None:
    put(setup["outputs"], "c1", SHORT, arm="baseline", run_id="r1")
    put(setup["outputs"], "c2", SHORT, arm="baseline", run_id="r2")
    code, err = score(setup, capsys)
    assert code == 2
    assert "mixed run_id in one directory" in err
    assert "r1 -> c1" in err and "r2 -> c2" in err


def test_an_edited_output_exits_2(setup: dict, capsys: pytest.CaptureFixture[str]) -> None:
    fill(setup)
    (setup["outputs"] / "c1.md").write_text(SHORT + "edited\n")
    code, err = score(setup, capsys)
    assert code == 2 and "c1" in err


def test_a_refused_sidecar_exits_2(setup: dict, capsys: pytest.CaptureFixture[str]) -> None:
    fill(setup)
    text = (setup["outputs"] / "c1.md").read_text()
    es.write_sidecar(
        setup["outputs"], es.build_refused_sidecar("c1", "baseline", "r1", WINDOW, text, "why")
    )
    code, err = score(setup, capsys)
    assert code == 2 and "refused" in err


GROUNDED = "### Course grounding\n- query: `{q}` (domain=course) \u2192 {n} hits\n\n" + SHORT


def test_a_clean_grounded_case_passes_the_gates(
    setup: dict, capsys: pytest.CaptureFixture[str]
) -> None:
    for case_id in ("c1", "c2"):
        put(setup["outputs"], case_id, GROUNDED.format(q="q", n=2), rows=[good_row("q", 2)])
    code, report = score(setup, capsys)
    assert code == 0 and report["arm"] == "grounded"
    assert report["gates"] == {"run": True, "cases_checked": 2, "query_lines_checked": 2}
    assert report["gate_failed_cases"] == {}


def test_a_zero_hit_course_query_fails_the_gate_and_the_run(
    setup: dict, capsys: pytest.CaptureFixture[str]
) -> None:
    put(setup["outputs"], "c1", GROUNDED.format(q="q", n=0), rows=[good_row("q", 0)])
    put(setup["outputs"], "c2", GROUNDED.format(q="q", n=2), rows=[good_row("q", 2)])
    code, report = score(setup, capsys)
    assert code == 1
    assert report["complete"] is False
    assert list(report["gate_failed_cases"]) == ["c1"]
    assert len(report["per_case"]) == 2  # the failed case stays in the denominator


def test_a_gate_failure_prints_the_case_and_reason(
    setup: dict, capsys: pytest.CaptureFixture[str]
) -> None:
    put(setup["outputs"], "c1", GROUNDED.format(q="q", n=0), rows=[good_row("q", 0)])
    put(setup["outputs"], "c2", GROUNDED.format(q="q", n=2), rows=[good_row("q", 2)])
    setup["args"].remove("--json")
    code = run.main(setup["args"])
    out = capsys.readouterr().out
    assert code == 1 and "Gate failed, c1:" in out and "zero-hit course query" in out


def test_a_grounded_case_with_no_query_line_fails_gate_5(
    setup: dict, capsys: pytest.CaptureFixture[str]
) -> None:
    put(setup["outputs"], "c1", SHORT)
    put(setup["outputs"], "c2", GROUNDED.format(q="q", n=2), rows=[good_row("q", 2)])
    code, report = score(setup, capsys)
    assert code == 1 and list(report["gate_failed_cases"]) == ["c1"]


def test_the_dry_run_is_complete_with_no_gate_failures(capsys: pytest.CaptureFixture[str]) -> None:
    code = run.main(["--dry-run", "--json"])
    report = json.loads(capsys.readouterr().out)
    assert code == 0 and report["complete"] is True
    assert report["gate_failed_cases"] == {}
    assert report["gates"]["run"] is True and report["gates"]["query_lines_checked"] > 0


def test_ungraded_text_report_names_neither_number(
    setup: dict, capsys: pytest.CaptureFixture[str]
) -> None:
    fill(setup)
    setup["args"].remove("--json")
    code = run.main(setup["args"])
    out = capsys.readouterr().out
    assert code == 0
    assert "Extras + deferred:   extras and deferred not graded" in out
    assert " extra (justified or not)" not in out and "combined" not in out


def test_a_case_with_an_unmatched_query_line_fails_the_run(
    setup: dict, capsys: pytest.CaptureFixture[str]
) -> None:
    """The output claims a retrieval the log has no row for (gate 2)."""
    put(setup["outputs"], "c1", GROUNDED.format(q="ghost", n=2), rows=[good_row("other", 2)])
    put(setup["outputs"], "c2", GROUNDED.format(q="q", n=2), rows=[good_row("q", 2)])
    code, report = score(setup, capsys)
    assert code == 1 and report["complete"] is False
    assert list(report["gate_failed_cases"]) == ["c1"]
    reasons = report["gate_failed_cases"]["c1"]
    assert any("query line without a retrieval-log row" in r for r in reasons)
