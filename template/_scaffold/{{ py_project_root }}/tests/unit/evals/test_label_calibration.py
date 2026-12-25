"""Judge-vs-human label calibration (evals/pipelines/label_calibration.py)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from evals.models import EvalInteraction, GraderResult
from evals.pipelines.label_calibration import label_calibrate, load_labels, main

SAMPLE = Path(__file__).resolve().parents[3] / "data" / "evals" / "human_labels_sample.jsonl"


def _row(iid: str, judge: dict[str, bool] | None = None, heuristic: dict[str, bool] | None = None):
    """Build a graded row through the same model_dump shape pipelines/grade.py writes."""
    grades = [
        GraderResult(interaction_id=iid, metric=m, grader="judge", is_correct=v, score=float(v))
        for m, v in (judge or {}).items()
    ] + [
        GraderResult(interaction_id=iid, metric=m, grader="heuristic", is_correct=v, score=float(v))
        for m, v in (heuristic or {}).items()
    ]
    return {
        "interaction": EvalInteraction(id=iid, query="q", response="r").model_dump(),
        "grades": [g.model_dump() for g in grades],
    }


def _label(iid: str, metric: str, value: bool, synthetic: bool = False) -> dict:
    return {"id": iid, "metric": metric, "is_correct": value, "synthetic": synthetic}


def test_perfect_agreement() -> None:
    labels = [_label("a", "intent", True), _label("b", "intent", False)]
    rows = [_row("a", {"intent": True}), _row("b", {"intent": False})]
    r = label_calibrate(labels, rows)["intent"]
    assert r.n == 2 and r.stats is not None and r.stats.observed == 1.0


def test_partial_agreement() -> None:
    labels = [_label(i, "intent", True) for i in "abcd"]
    rows = [_row(i, {"intent": v}) for i, v in zip("abcd", [True, True, True, False], strict=True)]
    r = label_calibrate(labels, rows)["intent"]
    assert r.n == 4 and r.stats is not None and r.stats.observed == 0.75


def test_join_works_on_rows_written_by_grade() -> None:
    labels = [_label("x1", "language", True)]
    rows = [json.loads(json.dumps(_row("x1", {"language": True})))]
    assert label_calibrate(labels, rows)["language"].n == 1


def test_heuristic_grade_is_not_a_judge_grade() -> None:
    r = label_calibrate([_label("a", "intent", True)], [_row("a", heuristic={"intent": True})])
    assert r["intent"].n == 0 and r["intent"].judge_errors == 1 and r["intent"].stats is None


def test_unmatched_label_counted() -> None:
    r = label_calibrate([_label("zz", "intent", True)], [_row("a", {"intent": True})])["intent"]
    assert r.unmatched_labels == 1 and r.n == 0


def test_judge_error_excluded_not_disagreement() -> None:
    labels = [_label("a", "intent", True), _label("b", "intent", True)]
    rows = [_row("a", {"intent": True}), _row("b")]
    r = label_calibrate(labels, rows)["intent"]
    assert r.n == 1 and r.judge_errors == 1 and r.stats.observed == 1.0  # type: ignore[union-attr]


def test_duplicate_label_raises(tmp_path: Path) -> None:
    p = tmp_path / "l.jsonl"
    line = json.dumps(_label("a", "intent", True))
    p.write_text(line + "\n" + line + "\n")
    with pytest.raises(ValueError, match="duplicate"):
        load_labels(p)


def test_non_bool_label_raises(tmp_path: Path) -> None:
    p = tmp_path / "l.jsonl"
    p.write_text(json.dumps({"id": "a", "metric": "intent", "is_correct": "yes"}) + "\n")
    with pytest.raises(ValueError, match="boolean"):
        load_labels(p)


def test_label_key_refused_with_field_name(tmp_path: Path) -> None:
    p = tmp_path / "l.jsonl"
    p.write_text(json.dumps({"id": "a", "metric": "intent", "label": True}) + "\n")
    with pytest.raises(ValueError, match="is_correct"):
        load_labels(p)


def test_synthetic_flag_propagates() -> None:
    labels = [_label("a", "intent", True, synthetic=True)]
    r = label_calibrate(labels, [_row("a", {"intent": True})])["intent"]
    assert r.synthetic is True


def test_shipped_fixture_is_synthetic_and_unique() -> None:
    labels = load_labels(SAMPLE)
    assert labels and all(x["synthetic"] is True for x in labels)
    keys = [(x["id"], x["metric"]) for x in labels]
    assert len(keys) == len(set(keys))


def _write(tmp_path: Path, labels: list[dict], rows: list[dict]) -> list[str]:
    lp, gp = tmp_path / "labels.jsonl", tmp_path / "graded.jsonl"
    lp.write_text("".join(json.dumps(x) + "\n" for x in labels))
    gp.write_text("".join(json.dumps(x) + "\n" for x in rows))
    return ["--labels", str(lp), "--input", str(gp)]


def test_cli_ok_prints_synthetic_banner(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    args = _write(tmp_path, [_label("a", "intent", True, True)], [_row("a", {"intent": True})])
    assert main(args) == 0
    out = capsys.readouterr().out
    assert "SYNTHETIC LABELS, not a measurement" in out and "n=1" in out


def test_cli_no_judge_rows_exits_nonzero(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    args = _write(tmp_path, [_label("a", "intent", True)], [_row("a")])
    assert main(args) == 1
    cap = capsys.readouterr()
    assert "judge_errors=1" in cap.err and "kappa" not in cap.out


def test_cli_mismatched_ids_exits_nonzero(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    args = _write(tmp_path, [_label("q", "intent", True)], [_row("a", {"intent": True})])
    assert main(args) == 1
    assert "unmatched_labels=1" in capsys.readouterr().err


def test_cli_missing_label_file_exits_nonzero(tmp_path: Path) -> None:
    assert main(["--labels", str(tmp_path / "nope.jsonl"), "--input", str(tmp_path / "g")]) == 1
