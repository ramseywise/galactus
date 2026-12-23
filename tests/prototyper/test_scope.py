"""Component-count grader (D7 as corrected by A7)."""

import pytest

from prototyper.evalkit.scope import (
    BANDS,
    NoHarnessTable,
    NotRunInDryRun,
    count_components,
    declared_count,
    scope_fit,
    scope_judge,
)
from prototyper.sections import repo_root

DOC = """# Spec

## Harness

| Part | Answer |
|---|---|
| a | b |

| Constraint | Layer | If ignored |
|---|---|---|
| one | code | x |
| two | test | x |
| three | hook | x |
| four | code | x |
| five | code | x |

## Later

| Constraint | Layer |
|---|---|
| ignored | code |
"""


def test_five_data_rows_count_five():
    assert count_components(DOC) == 5


def test_part_answer_table_alone_raises():
    doc = "## Harness\n\n| Part | Answer |\n|---|---|\n| a | b |\n"
    with pytest.raises(NoHarnessTable):
        count_components(doc)


def test_no_harness_heading_raises():
    with pytest.raises(NoHarnessTable):
        count_components("## Other\n\n| Constraint | Layer |\n|---|---|\n| a | b |\n")


def test_table_after_the_harness_section_is_ignored():
    doc = "## Harness\n\ntext\n\n## Later\n\n| Constraint | Layer |\n|---|---|\n| a | b |\n"
    with pytest.raises(NoHarnessTable):
        count_components(doc)


def test_fenced_table_is_not_counted():
    doc = "## Harness\n\n```\n| Constraint | Layer |\n|---|---|\n| a | b |\n```\n"
    with pytest.raises(NoHarnessTable):
        count_components(doc)


def test_scope_fit():
    assert scope_fit(6, "small") == "over"
    assert scope_fit(5, "small") == "in_band"
    assert scope_fit(2, "small") == "in_band"
    assert scope_fit(0, "small") == "under"
    assert BANDS == {"very_small": 3, "small": 5, "moderate": 8}


def test_declared_count():
    assert declared_count(["a", "b"]) == 2


def test_scope_judge_is_not_run():
    with pytest.raises(NotRunInDryRun, match="dry run"):
        scope_judge("anything")


@pytest.mark.parametrize(
    "name,expected",
    [("2026-11-07-knowledge-graph-run", 9), ("2026-11-08-ledger-assistant", 12)],
)
def test_baseline_spec_counts_are_pinned(name, expected):
    text = (repo_root() / ".claude" / "docs" / "specs" / f"{name}.md").read_text()
    assert count_components(text) == expected
