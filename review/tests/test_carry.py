"""`carry`: classify last round's findings by whether their quoted span survives."""

from __future__ import annotations

import io
import json

from review.cli import main
from review.models import PriorFinding
from review.validate import classify_prior


def pf(i, file, span):
    return PriorFinding(id=i, file=file, quoted_span=span, merge_impact="important")


def test_one_span_gone_one_still_open(tmp_path):
    (tmp_path / "a.py").write_text("x = 1\n")
    (tmp_path / "b.py").write_text("def keep():\n    return   2\n")
    got = classify_prior(
        [pf("CR-001", "a.py", "deleted line"), pf("TE-002", "b.py", "return 2")], str(tmp_path)
    )
    assert got == {"span_gone": ["CR-001"], "still_open": ["TE-002"]}


def test_missing_file_and_empty_span_are_span_gone(tmp_path):
    (tmp_path / "a.py").write_text("x\n")
    got = classify_prior([pf("A-1", "nope.py", "x"), pf("A-2", "a.py", "  ")], str(tmp_path))
    assert got["span_gone"] == ["A-1", "A-2"]


def run(monkeypatch, capsys, tmp_path, rnd, findings, slug="s"):
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(findings)))
    code = main(["--repo-root", str(tmp_path), "carry", "--slug", slug, "--round", str(rnd)])
    return code, json.loads(capsys.readouterr().out)


def rec(i, file, span):
    return {"id": i, "file": file, "quoted_span": span, "merge_impact": "blocker"}


def test_rounds_end_to_end(monkeypatch, capsys, tmp_path):
    (tmp_path / "a.py").write_text("old\n")
    (tmp_path / "b.py").write_text("kept\n")
    code, out = run(
        monkeypatch,
        capsys,
        tmp_path,
        1,
        [rec("CR-001", "a.py", "old"), rec("TE-002", "b.py", "kept")],
    )
    assert code == 0 and out["new"] == ["CR-001", "TE-002"] and out["prior"] == "none"
    (tmp_path / "a.py").write_text("fixed\n")
    code, out = run(
        monkeypatch,
        capsys,
        tmp_path,
        2,
        [rec("TE-002", "b.py", "kept"), rec("SF-003", "b.py", "kept")],
    )
    assert out == {
        "new": ["SF-003"],
        "still_open": ["TE-002"],
        "span_gone": ["CR-001"],
        "prior": "found",
    }
    assert (tmp_path / ".claude/notes/review-history/s/round-2.jsonl").exists()


def test_bad_input_exits_2(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr("sys.stdin", io.StringIO("not json"))
    assert main(["--repo-root", str(tmp_path), "carry", "--slug", "s", "--round", "1"]) == 2
    monkeypatch.setattr("sys.stdin", io.StringIO("[]"))
    assert main(["--repo-root", str(tmp_path), "carry", "--slug", "../x", "--round", "1"]) == 2
