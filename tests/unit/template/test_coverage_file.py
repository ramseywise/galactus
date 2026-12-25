"""Rule tests for tools/template/coverage_file.py, on synthetic rows under tmp_path.

Plan: .claude/docs/plans/2026-12-25-template-coverage-file.md (Steps 2 and 3). The real-file
tests at the end run the checker on `template/coverage.yaml`.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from coverage_file import DEFAULT_FILE, REPO_ROOT, check, load, render_table, unchecked_here

NOTE = "ai-engineering/03-harness-engineering/04-execution-boundaries"


def write(root: Path, rel: str, text: str = "") -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return p


def item(path="template/a.py.jinja", symbol="do_thing", where="template", **extra):
    return {"path": path, "symbol": symbol, "where": where, **extra}


def row(status="implemented", note=NOTE, **kw):
    base = {"note": note, "status": status}
    if status != "lacking":
        base["evidence"] = [item()]
    base.update(kw)
    return base


def has(messages: list[str], *needles: str) -> bool:
    return any(all(n in m for n in needles) for m in messages)


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    write(tmp_path, "template/a.py.jinja", "def do_thing():\n    pass\n")
    return tmp_path


def test_empty_list_has_no_violations(tmp_path):
    assert check([], tmp_path) == []


def test_good_implemented_row_passes(tree):
    assert check([row()], tree) == []


# --- load (never raises) -----------------------------------------------------------------


def test_load_missing_file(tmp_path):
    rows, msgs = load(tmp_path / "nope.yaml")
    assert rows == [] and has(msgs, "R1", "does not exist")


def test_load_empty_file(tmp_path):
    p = write(tmp_path, "c.yaml", "")
    rows, msgs = load(p)
    assert rows == [] and has(msgs, "R1", "empty")


def test_load_top_level_not_a_mapping(tmp_path):
    rows, msgs = load(write(tmp_path, "c.yaml", "- a\n- b\n"))
    assert rows == [] and has(msgs, "R1", "`rows` list")


def test_load_yaml_syntax_error_reports_line(tmp_path):
    rows, msgs = load(write(tmp_path, "c.yaml", "rows: [\n  - {a: 1\n"))
    assert rows == [] and has(msgs, "R1", "line")


def test_load_row_missing_status_is_a_message_and_skipped(tmp_path):
    rows, msgs = load(write(tmp_path, "c.yaml", "rows:\n  - {note: x/y/z}\n"))
    assert rows == [] and has(msgs, "R1", "x/y/z", "status")


def test_load_row_missing_note_and_non_mapping(tmp_path):
    rows, msgs = load(write(tmp_path, "c.yaml", "rows:\n  - {status: used}\n  - 3\n"))
    assert rows == [] and has(msgs, "missing `note`") and has(msgs, "not a mapping")


def test_load_good_file(tmp_path):
    rows, msgs = load(write(tmp_path, "c.yaml", "version: 1\nrows: []\n"))
    assert rows == [] and msgs == []


def test_check_never_raises_on_garbage_rows(tmp_path):
    garbage = [
        {"note": "n", "status": "used", "evidence": 5},
        7,
        {"note": "m", "status": "partial", "evidence": [None, 3]},
    ]
    assert check(garbage, tmp_path)  # returns messages, does not raise


# --- R1 schema ---------------------------------------------------------------------------


def test_r1_unknown_slice(tmp_path):
    r = row("lacking", slice="Z9", absent=[{"glob": "*.py", "pattern": "x"}])
    assert has(check([r], tmp_path), "R1", "slice")


def test_r1_lacking_with_evidence(tree):
    r = row(
        "lacking",
        slice="A1",
        evidence=[item()],
        absent=[{"glob": "template/*.jinja", "pattern": "zzz"}],
    )
    assert has(check([r], tree), "R1", "must not carry evidence")


def test_r1_duplicate_note(tree):
    assert has(check([row(), row()], tree), "R1", "duplicate")


def test_r1_bad_where(tree):
    r = row(evidence=[item(where="elsewhere")])
    assert has(check([r], tree), "R1", "`where`")


def test_r1_invalid_pattern_regex_does_not_raise(tree):
    r = row(evidence=[{"path": "template/a.py.jinja", "pattern": "(", "where": "template"}])
    assert has(check([r], tree), "R1", "not a valid regex")


def test_r1_used_short_symbol_without_used_pattern(tree):
    write(tree, "template/a.py.jinja", "def run():\n    pass\n")
    write(tree, "template/b.py.jinja", "run()\n")
    r = row("used", evidence=[item(symbol="run")], used_by="template/b.py.jinja")
    assert has(check([r], tree), "R1", "at least 6")


def test_r1_used_short_symbol_ok_with_used_pattern(tree):
    write(tree, "template/a.py.jinja", "def run():\n    pass\n")
    write(tree, "template/b.py.jinja", "x = run()\n")
    r = row(
        "used",
        evidence=[item(symbol="run")],
        used_by="template/b.py.jinja",
        used_pattern=r"\brun\(",
    )
    assert check([r], tree) == []


# --- R2 path and prefix ------------------------------------------------------------------


def test_r2_missing_evidence_file(tree):
    r = row(evidence=[item(path="template/gone.py.jinja")])
    assert has(check([r], tree), "R2", "does not exist")


def test_r2_template_where_needs_template_prefix(tree):
    write(tree, "src/a.py", "def do_thing(): pass\n")
    r = row(evidence=[item(path="src/a.py", where="template")])
    assert has(check([r], tree), "R2", "must start with template/")


def test_r2_repo_where_forbids_template_prefix(tree):
    r = row(evidence=[item(where="repo")])
    assert has(check([r], tree), "R2", "must not start with template/")


def test_r2_run_path_missing_when_run_root_exists(tree):
    (tree / "runs/ai/demo").mkdir(parents=True)
    r = row(evidence=[item(path="runs/ai/demo/src/x.py", where="run")])
    assert has(check([r], tree), "R2", "does not exist")


def test_r2_run_root_absent_is_unchecked_not_a_violation(tree):
    r = row(evidence=[item(path="runs/ai/demo/src/x.py", where="run")])
    assert check([r], tree) == []
    assert unchecked_here([r], tree) == [NOTE]


def test_r2_run_root_present_is_not_unchecked(tree):
    write(tree, "runs/ai/demo/x.py", "def do_thing(): pass\n")
    r = row(evidence=[item(path="runs/ai/demo/x.py", where="run")])
    assert check([r], tree) == [] and unchecked_here([r], tree) == []


def test_r2_run_field_must_exist_when_run_root_present(tree):
    (tree / "runs/ml/demo").mkdir(parents=True)
    r = row(run="runs/ml/demo/src")
    assert has(check([r], tree), "R2", "`run` path")
    (tree / "runs/ml/demo/src").mkdir()
    assert check([r], tree) == []


def test_r2_run_field_with_absent_run_root_is_not_a_violation(tree):
    assert check([row(run="runs/ml/demo")], tree) == []


# --- R3 symbol ---------------------------------------------------------------------------


def test_r3_symbol_absent(tree):
    r = row(evidence=[item(symbol="other_name")])
    assert has(check([r], tree), "R3", "other_name")


def test_r3_symbol_is_word_bounded(tree):
    write(tree, "template/a.py.jinja", "def do_thing_twice():\n    pass\n")
    assert has(check([row()], tree), "R3")


@pytest.mark.parametrize(
    "src",
    [
        "async def do_thing(): pass",
        "class do_thing: pass",
        "export function do_thing() {}",
        "export const do_thing = 1",
        "export default function do_thing() {}",
    ],
)
def test_r3_definition_forms_match(tree, src):
    write(tree, "template/a.py.jinja", src + "\n")
    assert check([row()], tree) == []


def test_r3_pattern_replaces_symbol(tree):
    write(tree, "template/a.py.jinja", "do_thing = make()\n")
    r = row(
        evidence=[{"path": "template/a.py.jinja", "pattern": r"^do_thing\s*=", "where": "template"}]
    )
    assert check([r], tree) == []


# --- R4 caller ---------------------------------------------------------------------------


def used(**kw):
    return row("used", evidence=[item(symbol="do_thing_now")], **kw)


@pytest.fixture
def utree(tree):
    write(tree, "template/a.py.jinja", "def do_thing_now():\n    pass\n")
    return tree


def test_r4_used_without_used_by(utree):
    assert has(check([used()], utree), "R4", "needs `used_by`")


def test_r4_used_by_is_the_evidence_file(utree):
    assert has(check([used(used_by="template/a.py.jinja")], utree), "R4", "evidence file itself")


def test_r4_used_by_under_tests(utree):
    write(utree, "template/tests/test_a.py", "do_thing_now()\n")
    assert has(check([used(used_by="template/tests/test_a.py")], utree), "R4", "tests directory")


def test_r4_used_by_missing_file(utree):
    assert has(check([used(used_by="template/nope.py")], utree), "R4", "does not exist")


def test_r4_used_by_lacks_symbol(utree):
    write(utree, "template/b.py.jinja", "unrelated()\n")
    assert has(check([used(used_by="template/b.py.jinja")], utree), "R4", "does not mention")


def test_r4_used_by_substring_does_not_count(utree):
    write(utree, "template/b.py.jinja", "do_thing_now_extra()\n")
    assert has(check([used(used_by="template/b.py.jinja")], utree), "R4")


def test_r4_good_caller_passes(utree):
    write(utree, "template/b.py.jinja", "x = do_thing_now()\n")
    assert check([used(used_by="template/b.py.jinja")], utree) == []


# --- R5 lacking --------------------------------------------------------------------------


def lacking(glob="template/**/*.py.jinja", pattern="interrupt\\(", **kw):
    return row("lacking", slice="A2", absent=[{"glob": glob, "pattern": pattern}], **kw)


def test_r5_probe_finds_code(tree):
    write(tree, "template/agents/g.py.jinja", "x = interrupt(1)\n")
    assert has(check([lacking()], tree), "R5", "marked lacking", "g.py.jinja")


def test_r5_glob_matches_nothing(tree):
    assert has(check([lacking(glob="template/nothing/*.py")], tree), "R5", "matches no file")


def test_r5_absent_pattern_passes_when_glob_matches_and_code_absent(tree):
    assert check([lacking()], tree) == []


def test_r5_needs_absent_list(tree):
    r = row("lacking", slice="A2")
    assert has(check([r], tree), "R5", "needs a non-empty")


def test_r5_binary_file_under_glob_does_not_crash(tree):
    (tree / "template/blob.py.jinja").write_bytes(b"\xff\xfe\x00\x80binary\xff")
    assert check([lacking()], tree) == []


def test_r5_skipped_dirs_do_not_match(tree):
    write(tree, "template/__pycache__/x.py.jinja", "interrupt(1)\n")
    assert check([lacking()], tree) == []


def test_r5_invalid_probe_regex_does_not_raise(tree):
    assert has(check([lacking(pattern="(")], tree), "R5", "not a valid regex")


# --- R6 partial --------------------------------------------------------------------------


def test_r6_partial_needs_note_text(tree):
    assert has(check([row("partial")], tree), "R6", "note_text")


def test_r6_partial_with_note_text_passes(tree):
    assert check([row("partial", note_text="never called")], tree) == []


# --- printer -----------------------------------------------------------------------------


def test_render_table_groups_by_module_and_counts(tree):
    rows = [
        row("partial", note_text="x"),
        row("lacking", note="ai-engineering/03-harness-engineering/07-other", slice="A2"),
    ]
    out = render_table(rows, tree)
    assert out.count("ai-engineering/03-harness-engineering\n") == 1
    assert "04-execution-boundaries" in out and "slice A2" in out and "[python]" in out
    assert "partial: 1" in out and "lacking: 1" in out and "total: 2" in out


# --- the real file -----------------------------------------------------------------------


def test_real_coverage_file_passes():
    assert DEFAULT_FILE.is_file(), f"{DEFAULT_FILE} is missing"
    rows, messages = load(DEFAULT_FILE)
    assert messages == []
    assert check(rows, REPO_ROOT) == []
    print(f"unchecked here: {len(unchecked_here(rows, REPO_ROOT))}")


# The thirteen AI and ML rows the plan corrected after the librarian read (Research, Findings 1). A seed edit
# that restores the old, more generous level fails here.
CORRECTED_ROWS = {
    "ai-engineering/02-context-engineering/03-budgeting-the-window": "partial",
    "ai-engineering/03-harness-engineering/04-execution-boundaries": "partial",
    "ai-engineering/03-harness-engineering/05-verification-loops": "partial",
    "generative-ai/03-agentic-foundations/04-multi-agent-design-patterns": "partial",
    "generative-ai/06-observability/01-tracing-with-langfuse": "partial",
    "generative-ai/08-eval/15-calibration-against-human-labels": "partial",
    "ai-engineering/01-prompt-engineering/04-controlling-output": "partial",
    "generative-ai/02-rag-retrieval/03-keyword-semantic-and-hybrid-search": "partial",
    # the five ML rows (Research, Findings 2)
    "data-analytics/01-python-for-data-analysis/08-time-series": "implemented",
    "data-analytics/02-probability-and-statistics/06-regression-and-glms": "partial",
    "data-analytics/06-applied-analyses/01-forecasting": "partial",
    "data-science/01-classical-ml/03-feature-engineering-and-pipelines": "partial",
    "data-science/01-classical-ml/11-choosing-a-metric": "partial",
}


@pytest.mark.parametrize(("note", "status"), sorted(CORRECTED_ROWS.items()))
def test_corrected_row_status(note, status):
    rows, _ = load(DEFAULT_FILE)
    found = {r["note"]: r for r in rows}
    assert note in found, f"row missing: {note}"
    assert found[note]["status"] == status
    assert str(found[note].get("note_text", "")).strip(), "a corrected row says why"


def test_every_status_present():
    """All four statuses appear in the real file, so none of the four code paths is untested by data."""
    rows, _ = load(DEFAULT_FILE)
    assert {r["status"] for r in rows} == {"implemented", "used", "partial", "lacking"}


# --- unchecked callers and run fields -------------------------------------------------------


def _used_row(by):
    return used(used_by=by)


def test_used_by_under_absent_run_root_is_unchecked_not_a_violation(utree):
    tree = utree
    r = _used_row("runs/ml/credit/src/run.py")
    assert check([r], tree) == []
    msgs = unchecked_here([r], tree)
    assert len(msgs) == 1 and has(msgs, NOTE, "used_by")
    assert "(unchecked here)" in render_table([r], tree)


def test_run_field_under_absent_run_root_is_unchecked_not_a_violation(tree):
    r = row(run="runs/ml/credit")
    assert check([r], tree) == []
    msgs = unchecked_here([r], tree)
    assert len(msgs) == 1 and has(msgs, NOTE, "run")


def test_used_by_with_present_run_root_still_runs_r4(utree):
    tree = utree
    write(tree, "runs/ml/credit/src/run.py", "nothing relevant\n")
    r = _used_row("runs/ml/credit/src/run.py")
    assert has(check([r], tree), "R4", "does not mention")
    assert unchecked_here([r], tree) == []
