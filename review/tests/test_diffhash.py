"""The reviewed-diff hash moves when the tree moves, including edits to new files."""

from __future__ import annotations

import subprocess

import pytest

from review.cli import main
from review.diffhash import diff_hash


def git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.email", "t@example.com")
    git(tmp_path, "config", "user.name", "t")
    (tmp_path / "a.txt").write_text("one\n")
    git(tmp_path, "add", "a.txt")
    git(tmp_path, "commit", "-q", "-m", "init")
    return tmp_path


def test_unchanged_tree_is_stable(repo):
    assert diff_hash(repo) == diff_hash(repo)


def test_tracked_edit_changes_hash(repo):
    before = diff_hash(repo)
    (repo / "a.txt").write_text("two\n")
    assert diff_hash(repo) != before


def test_new_file_and_its_later_edit_change_hash(repo):
    base = diff_hash(repo)
    (repo / "new.py").write_text("x = 1\n")
    added = diff_hash(repo)
    assert added != base
    (repo / "new.py").write_text("x = 2\n")
    assert diff_hash(repo) != added


def test_ignored_file_does_not_change_hash(repo):
    (repo / ".gitignore").write_text("ignored.txt\n")
    base = diff_hash(repo)
    (repo / "ignored.txt").write_text("noise")
    assert diff_hash(repo) == base


def test_cli_prints_the_hash(repo, capsys):
    assert main(["--repo-root", str(repo), "diff-hash"]) == 0
    assert capsys.readouterr().out.strip() == diff_hash(repo)
