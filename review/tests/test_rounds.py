"""One test per rule line of the round policy, plus the CLI's history handling."""

from __future__ import annotations

import io
import json

import pytest

from review.cli import main
from review.rounds import round_decision


def entry(n, blockers=(), kind="fix", verdict="request_changes"):
    return {
        "round": n,
        "verdict": verdict,
        "kind": kind,
        "blockers": [{"reporter": r, "file": f} for r, f in blockers],
    }


A = ("correctness", "a.py")
B = ("testing", "b.py")
C = ("safety", "c.py")
D = ("safety", "d.py")


def test_pass_when_no_blockers():
    assert round_decision([entry(1, [A]), entry(2, [], verdict="approve")])["action"] == "pass"


def test_recurrence_escalates():
    out = round_decision([entry(1, [A]), entry(2, [A])])
    assert (out["action"], out["reason"]) == ("escalate", "recurrence")
    assert out["themes"] == [{"reporter": "correctness", "file": "a.py"}]


def test_cap_escalates_on_third_counted_round_with_new_blockers():
    out = round_decision([entry(1, [A]), entry(2, [B]), entry(3, [C])])
    assert (out["action"], out["reason"]) == ("escalate", "cap")


def test_iterate_when_new_blockers_under_cap():
    out = round_decision([entry(1, [A]), entry(2, [B])])
    assert (out["action"], out["reason"]) == ("iterate", "blockers-remain")


def test_insufficient_context_is_not_counted():
    history = [
        entry(1, [A]),
        entry(1, [], kind="insufficient_context", verdict="insufficient_context"),
        entry(1, [], kind="insufficient_context", verdict="insufficient_context"),
        entry(2, [B]),
        entry(2, [], kind="insufficient_context", verdict="insufficient_context"),
    ]
    out = round_decision(history)
    assert out["fix_rounds"] == 2
    assert out["action"] == "iterate"


@pytest.mark.parametrize(
    "bad",
    [
        [],
        "x",
        [{"round": 1}],
        [{**entry(1), "kind": "other"}],
        [{**entry(1), "round": True}],
        [{**entry(1), "blockers": [{"reporter": "x"}]}],
    ],
)
def test_bad_input_raises(bad):
    with pytest.raises(ValueError):
        round_decision(bad)


# --- CLI ---------------------------------------------------------------------


def run_cli(monkeypatch, capsys, tmp_path, stdin_text, slug="s1"):
    monkeypatch.setattr("sys.stdin", io.StringIO(stdin_text))
    code = main(["--repo-root", str(tmp_path), "round-policy", "--slug", slug])
    out = capsys.readouterr().out
    return code, (json.loads(out) if out.strip() else {})


def test_cli_missing_file_reports_none_and_appends(monkeypatch, capsys, tmp_path):
    code, out = run_cli(monkeypatch, capsys, tmp_path, json.dumps(entry(1, [A])))
    assert code == 0
    assert out["history"] == "none"
    assert out["action"] == "iterate"
    saved = json.loads((tmp_path / ".claude/notes/review-history/s1.json").read_text())
    assert len(saved) == 1


def test_cli_second_round_sees_first_and_reports_found(monkeypatch, capsys, tmp_path):
    run_cli(monkeypatch, capsys, tmp_path, json.dumps(entry(1, [A])))
    code, out = run_cli(monkeypatch, capsys, tmp_path, json.dumps(entry(2, [A])))
    assert code == 0
    assert out["history"] == "found"
    assert (out["action"], out["reason"]) == ("escalate", "recurrence")


def test_cli_bad_entry_exits_2(monkeypatch, capsys, tmp_path):
    code, _ = run_cli(monkeypatch, capsys, tmp_path, json.dumps({"round": "x"}))
    assert code == 2


def test_cli_corrupt_history_exits_2(monkeypatch, capsys, tmp_path):
    d = tmp_path / ".claude/notes/review-history"
    d.mkdir(parents=True)
    (d / "s1.json").write_text("{not json")
    code, _ = run_cli(monkeypatch, capsys, tmp_path, json.dumps(entry(1, [A])))
    assert code == 2


def test_cli_rejects_path_traversal_slug(monkeypatch, capsys, tmp_path):
    code, _ = run_cli(monkeypatch, capsys, tmp_path, json.dumps(entry(1)), slug="../x")
    assert code == 2


def test_cli_no_entry_and_no_file_exits_2(monkeypatch, capsys, tmp_path):
    code, _ = run_cli(monkeypatch, capsys, tmp_path, "")
    assert code == 2
