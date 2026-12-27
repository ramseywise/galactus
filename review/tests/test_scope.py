"""One case per rule name, plus the narrowing pinned: three paths that must NOT force Full."""

from __future__ import annotations

import io
import json

import pytest

from review.cli import main
from review.scope import review_scope


def test_no_paths_is_full_before_any_other_rule():
    assert review_scope([], "bug/x", ["fix"], False) == ("full", "no-paths")


def test_sensitive_path_on_bug_branch_is_full():
    assert review_scope([".claude/hooks/x.sh"], "bug/x", ["fix"], False) == (
        "full",
        "sensitive-path",
    )


@pytest.mark.parametrize(
    "path",
    [
        ".claude/settings.json",
        "template/_scaffold/ml/causal/guards.py",
        "template/guardrails/guards.ts.jinja",
    ],
)
def test_other_sensitive_paths_force_full(path):
    assert review_scope([path], "spike/x", ["chore"], False) == ("full", "sensitive-path")


def test_leading_dot_slash_is_normalised():
    assert review_scope(["./.claude/hooks/x.sh"], "bug/x", [], False)[1] == "sensitive-path"


def test_docs_only_on_bug_branch_is_lightweight_by_prefix():
    assert review_scope(["README.md"], "bug/x", ["fix"], False) == ("lightweight", "branch-prefix")


def test_plan_doc_is_full():
    assert review_scope(["a.py"], "gal-1-x", ["chore"], True) == ("full", "plan-doc")


def test_feat_commit_without_plan_doc_is_full():
    assert review_scope(["a.py"], "gal-1-x", ["feat", "fix"], False) == ("full", "feat-commit")


def test_default_is_lightweight():
    assert review_scope(["a.py"], "gal-1-x", ["chore", "docs"], False) == (
        "lightweight",
        "default",
    )


@pytest.mark.parametrize("path", ["pyproject.toml", "uv.lock", ".github/workflows/ci.yml"])
def test_dropped_paths_do_not_force_full(path):
    assert review_scope([path], "bug/x", ["fix"], False) == ("lightweight", "branch-prefix")


def test_template_hooks_dir_is_not_sensitive_by_decision():
    assert review_scope(["template/.claude/hooks/branch_guard.sh.jinja"], "bug/x", [], False) == (
        "lightweight",
        "branch-prefix",
    )


def _run(monkeypatch, capsys, stdin_text, *argv):
    monkeypatch.setattr("sys.stdin", io.StringIO(stdin_text))
    code = main(["scope", *argv])
    return code, json.loads(capsys.readouterr().out)


def test_cli_empty_stdin_is_full_no_paths(monkeypatch, capsys):
    code, out = _run(monkeypatch, capsys, "", "--branch", "bug/x")
    assert code == 0
    assert out == {"scope": "full", "rule": "no-paths"}


def test_cli_reads_paths_branch_and_commit_types(monkeypatch, capsys):
    code, out = _run(
        monkeypatch,
        capsys,
        ".claude/hooks/x.sh\n",
        "--branch",
        "bug/x",
        "--commit-types",
        "fix",
    )
    assert code == 0
    assert out == {"scope": "full", "rule": "sensitive-path"}


def test_cli_plan_doc_flag(monkeypatch, capsys):
    _code, out = _run(monkeypatch, capsys, "a.py\n", "--branch", "gal-1-x", "--plan-doc", "p.md")
    assert out == {"scope": "full", "rule": "plan-doc"}
