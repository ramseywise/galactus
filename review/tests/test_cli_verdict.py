"""The `verdict` subcommand's payload boundary.

`test_verdict.py` covers the ladder as a pure function over typed inputs. This
covers what happens before those types exist: everything reaching
`compute_verdict` arrives as untyped JSON on stdin, and the orchestrator that
pipes it in reads stdout as JSON. So a malformed payload has to come back as a
structured rejection with a non-zero exit, never as a traceback.

The distinction the last test pins down is the one worth keeping: a bad payload
is `error: invalid_payload`, not `insufficient_context`. The latter is a verdict
about a review that ran and came back untrustworthy; a payload that never parsed
has no review behind it to describe.
"""

from __future__ import annotations

import io
import json
import shlex
import subprocess
import sys

import pytest

from review.cli import main
from review.models import MergeDecision

VALID_FINDING = {
    "id": "CR-001",
    "reporter": "correctness",
    "category": "correctness",
    "evidence_state": "verified",
    "location": {"files": [{"path": "a.py"}]},
    "claim": {"title": "t", "observation": "o"},
    "severity": {"merge_impact": "blocker"},
    "comment_type": "request_change",
    "quoted_span": "x = 1",
}

VALID_DISPATCH = {
    "reporter": "correctness",
    "status": "completed",
    "finding_count": 1,
}


def run_verdict(monkeypatch, capsys, stdin_text: str) -> tuple[int, dict]:
    """Drive `main(["verdict"])` over `stdin_text`, returning (exit_code, parsed stdout).

    In-process rather than via subprocess: the exit code and the stdout JSON are
    the whole contract, and both are observable here without paying for an
    interpreter start per case.
    """
    monkeypatch.setattr("sys.stdin", io.StringIO(stdin_text))
    code = main(["verdict"])
    out = capsys.readouterr().out
    return code, json.loads(out)


# --- The reported bug --------------------------------------------------------


def test_wrong_typed_validation_failures_is_structured_not_traceback(monkeypatch, capsys):
    """The reproduce case: `validation_failures` as a list, not an int.

    It reached `validation_failures >= 2` inside the ladder and raised
    `TypeError: '>=' not supported between instances of 'list' and 'int'`.
    """
    payload = {
        "findings": [],
        "dispatch": [],
        "injection_hits": [],
        "validation_failures": [],
    }
    code, out = run_verdict(monkeypatch, capsys, json.dumps(payload))
    assert code == 1
    assert out["error"] == "invalid_payload"
    assert out["reason"] == "schema"
    assert "validation_failures" in out["message"]


# --- The rest of the payload surface ----------------------------------------


def test_stdin_is_not_json(monkeypatch, capsys):
    code, out = run_verdict(monkeypatch, capsys, "not json at all")
    assert code == 1
    assert out["reason"] == "not_json"


def test_payload_is_not_an_object(monkeypatch, capsys):
    """A bare JSON list parses fine but has no `.get` — it crashed with
    AttributeError before the guard."""
    code, out = run_verdict(monkeypatch, capsys, "[]")
    assert code == 1
    assert out["reason"] == "schema"
    assert "JSON object" in out["message"]


@pytest.mark.parametrize("field", ["findings", "dispatch", "injection_hits"])
def test_list_fields_reject_non_lists(monkeypatch, capsys, field):
    payload = {field: {"not": "a list"}}
    code, out = run_verdict(monkeypatch, capsys, json.dumps(payload))
    assert code == 1
    assert out["reason"] == "schema"
    assert field in out["message"]


def test_validation_failures_rejects_bool(monkeypatch, capsys):
    """`bool` subclasses `int`, so `True` would otherwise pass as 1 — a payload
    that says `true` does not mean "one validation failure"."""
    payload = {"validation_failures": True}
    code, out = run_verdict(monkeypatch, capsys, json.dumps(payload))
    assert code == 1
    assert out["reason"] == "schema"


def test_validation_failures_rejects_negative(monkeypatch, capsys):
    payload = {"validation_failures": -1}
    code, out = run_verdict(monkeypatch, capsys, json.dumps(payload))
    assert code == 1
    assert out["reason"] == "schema"


def test_malformed_finding_is_rejected(monkeypatch, capsys):
    """A `safety` reporter carrying a `CR-` id trips the prefix validator. It
    raised a bare pydantic ValidationError through main() before the guard."""
    bad = {**VALID_FINDING, "reporter": "safety"}
    payload = {"findings": [bad], "dispatch": [VALID_DISPATCH]}
    code, out = run_verdict(monkeypatch, capsys, json.dumps(payload))
    assert code == 1
    assert out["reason"] == "schema"
    assert "findings" in out["message"]


def test_malformed_dispatch_entry_is_rejected(monkeypatch, capsys):
    """`status='skipped'` with no `skip_reason` trips the model validator."""
    payload = {
        "findings": [],
        "dispatch": [{"reporter": "safety", "status": "skipped"}],
    }
    code, out = run_verdict(monkeypatch, capsys, json.dumps(payload))
    assert code == 1
    assert out["reason"] == "schema"
    assert "dispatch" in out["message"]


# --- Valid payloads still compute --------------------------------------------


def test_valid_payload_computes_verdict(monkeypatch, capsys):
    payload = {
        "findings": [VALID_FINDING],
        "dispatch": [VALID_DISPATCH],
        "injection_hits": [],
        "validation_failures": 0,
    }
    code, out = run_verdict(monkeypatch, capsys, json.dumps(payload))
    assert code == 0
    assert out["merge_decision"] == MergeDecision.REQUEST_CHANGES.value


def test_empty_object_is_insufficient_context(monkeypatch, capsys):
    """Every field is optional and defaults to empty, and the guard must not
    turn absent fields into a payload rejection. But an empty dispatch table
    means no reporter is on record, so the verdict is `insufficient_context`:
    a clean diff still carries a row per dimension.

    Conflict — resolved (CLAUDE.md order, step 1): this test used to pin
    `{}` -> approve. Ramsey, 2026-12-23: "fix the verdict findings".
    """
    code, out = run_verdict(monkeypatch, capsys, "{}")
    assert code == 0
    assert out["merge_decision"] == MergeDecision.INSUFFICIENT_CONTEXT.value


def test_bad_payload_is_not_insufficient_context(monkeypatch, capsys):
    """The distinction that matters to the orchestrator.

    `insufficient_context` means the review ran and cannot be trusted — it is a
    real rung with a real meaning. A payload that never parsed must not borrow
    it, or the operator cannot tell a poisoned diff from a broken pipe.
    """
    payload = {"validation_failures": []}
    code, out = run_verdict(monkeypatch, capsys, json.dumps(payload))
    assert code == 1
    assert "merge_decision" not in out
    assert out["error"] == "invalid_payload"


def test_verdict_counts_unanchored_findings_apart(monkeypatch, capsys):
    """The decision comes from severity; `evidence` says how many findings rest
    on a quote nobody matched. One anchored, one not: both counted, the
    unanchored one named."""
    anchored = {
        **VALID_FINDING,
        "id": "CR-002",
        "location": {"files": [{"path": "a.py", "start_line": 3}]},
    }
    payload = {"findings": [VALID_FINDING, anchored], "dispatch": [VALID_DISPATCH]}
    code, out = run_verdict(monkeypatch, capsys, json.dumps(payload))
    assert code == 0
    assert out["merge_decision"] == MergeDecision.REQUEST_CHANGES.value
    assert out["evidence"] == {"anchored": 1, "unanchored": 1, "unanchored_ids": ["CR-001"]}


def test_empty_review_reports_zero_evidence(monkeypatch, capsys):
    code, out = run_verdict(monkeypatch, capsys, "{}")
    assert code == 0
    assert out["evidence"] == {"anchored": 0, "unanchored": 0, "unanchored_ids": []}


# --- `protects` on blockers (report mode) ------------------------------------


def test_blocker_without_protects_is_listed_and_verdict_unchanged(monkeypatch, capsys):
    """3a: a blocker with no `protects` still yields request_changes; its id is listed."""
    payload = {"findings": [VALID_FINDING], "dispatch": [VALID_DISPATCH]}
    code, out = run_verdict(monkeypatch, capsys, json.dumps(payload))
    assert code == 0
    assert out["merge_decision"] == MergeDecision.REQUEST_CHANGES.value
    assert out["would_downgrade"] == ["CR-001"]


def test_blocker_with_protects_is_not_listed(monkeypatch, capsys):
    finding = {**VALID_FINDING, "protects": "DoD item: tests fail without the change"}
    payload = {"findings": [finding], "dispatch": [VALID_DISPATCH]}
    code, out = run_verdict(monkeypatch, capsys, json.dumps(payload))
    assert code == 0
    assert out["merge_decision"] == MergeDecision.REQUEST_CHANGES.value
    assert out["would_downgrade"] == []


# --- Gates -------------------------------------------------------------------

CLEAN_PAYLOAD = {"dispatch": [{**VALID_DISPATCH, "finding_count": 0}]}


def _gated_repo(root, exit_code: int):
    """A git repo whose one declared gate exits `exit_code`, committed on `main`."""
    command = f'{shlex.quote(sys.executable)} -c "raise SystemExit({exit_code})"'
    (root / "pyproject.toml").write_text(
        f"[tool.review.gates.tests]\ncommand = '{command}'\nrequired = true\n"
    )
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    for args in (
        ["init", "-q", "-b", "main"],
        ["add", "pyproject.toml"],
        ["commit", "-q", "--no-verify", "-m", "declare"],
    ):
        subprocess.run(
            ["git", *identity, *args], cwd=root, check=True, capture_output=True, timeout=30
        )


@pytest.mark.parametrize("value", [[], [{"name": "tests", "state": "passed"}], None])
def test_cli_rejects_gates_in_payload(monkeypatch, capsys, value):
    code, out = run_verdict(monkeypatch, capsys, json.dumps({**CLEAN_PAYLOAD, "gates": value}))
    assert code == 2
    assert out["reason"] == "gates_in_payload"
    assert "merge_decision" not in out


def test_cli_without_run_gates_reports_not_supplied(monkeypatch, capsys):
    code, out = run_verdict(monkeypatch, capsys, json.dumps(CLEAN_PAYLOAD))
    assert code == 0
    assert out["merge_decision"] == MergeDecision.APPROVE.value
    assert out["gate"] == {
        "mode": "report",
        "supplied": False,
        "would_decide": "insufficient_context",
    }


@pytest.mark.parametrize(
    ("exit_code", "would_decide", "failed"),
    [(1, "request_changes", ["tests"]), (0, "approve", [])],
)
def test_cli_run_gates_reports_would_decide(
    monkeypatch, capsys, tmp_path, exit_code, would_decide, failed
):
    _gated_repo(tmp_path, exit_code)
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(CLEAN_PAYLOAD)))
    code = main(["--repo-root", str(tmp_path), "verdict", "--run-gates"])
    out = json.loads(capsys.readouterr().out)
    assert code == 0
    assert out["merge_decision"] == MergeDecision.APPROVE.value
    assert out["gate"]["supplied"] is True
    assert out["gate"]["would_decide"] == would_decide
    assert out["gate"]["failed"] == failed
    assert [r["name"] for r in out["gate"]["results"]] == ["tests"]


# --- The `gate` subcommand ---------------------------------------------------


@pytest.mark.parametrize(("exit_code", "state"), [(0, "passed"), (1, "failed")])
def test_cli_gate_prints_results_and_exits_zero(capsys, tmp_path, exit_code, state):
    """A failed gate is a printed result, not a failed command."""
    _gated_repo(tmp_path, exit_code)
    code = main(["--repo-root", str(tmp_path), "gate"])
    out = json.loads(capsys.readouterr().out)
    assert code == 0
    assert [(r["name"], r["state"], r["exit_code"]) for r in out] == [("tests", state, exit_code)]
    assert out[0]["required"] is True


def test_cli_gate_passes_base_to_the_declaration_check(capsys, tmp_path):
    _gated_repo(tmp_path, 0)
    assert main(["--repo-root", str(tmp_path), "gate", "--base", "main"]) == 0
    assert [r["name"] for r in json.loads(capsys.readouterr().out)] == ["tests"]

    assert main(["--repo-root", str(tmp_path), "gate", "--base", "no-such-branch"]) == 0
    rows = {r["name"]: r for r in json.loads(capsys.readouterr().out)}
    assert rows["tests"]["state"] == "passed"
    assert rows["gate-declaration"]["state"] == "unavailable"
    assert "no-such-branch" in rows["gate-declaration"]["reason"]
