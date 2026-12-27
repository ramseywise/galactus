"""brief_size.sh: the size rule for review briefs fails closed and never truncates."""

import json
import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / ".claude/skills/review-shared/scripts/brief_size.sh"


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


def run(repo: Path, *args: str, cap: int = 1000) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "BRIEF_SIZE_CAP": str(cap)}
    return subprocess.run(
        ["bash", str(SCRIPT), *args], cwd=repo, env=env, capture_output=True, text=True, check=False
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    git(tmp_path, "init", "-q", "-b", "main")
    git(tmp_path, "config", "user.email", "t@example.com")
    git(tmp_path, "config", "user.name", "t")
    (tmp_path / "base.txt").write_text("base\n")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "base")
    git(tmp_path, "checkout", "-qb", "work")
    return tmp_path


def commit_files(repo: Path, files: dict[str, int]) -> None:
    for name, size in files.items():
        (repo / name).write_text("x" * size + "\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "work")


def test_over_cap_fails_with_largest_file_first(repo: Path) -> None:
    commit_files(repo, {"small.txt": 50, "big.txt": 2000})
    r = run(repo, "main")
    assert r.returncode == 1
    lines = r.stdout.splitlines()
    assert lines[0].endswith("big.txt")
    assert any(line.endswith("small.txt") for line in lines)
    assert "split the review by path" in r.stderr


def test_under_cap_passes(repo: Path) -> None:
    commit_files(repo, {"small.txt": 50})
    r = run(repo, "main")
    assert r.returncode == 0
    assert "measuring the diff only" in r.stderr


def test_bad_base_exits_2(repo: Path) -> None:
    commit_files(repo, {"small.txt": 50})
    assert run(repo, "no-such-ref").returncode == 2


def test_empty_diff_exits_2(repo: Path) -> None:
    r = run(repo, "main")
    assert r.returncode == 2
    assert "empty diff" in r.stderr


def test_override_with_reason_passes_and_logs(repo: Path) -> None:
    commit_files(repo, {"big.txt": 2000, "other.txt": 10})
    r = run(repo, "main", "--override", "reviewed by path elsewhere")
    assert r.returncode == 0
    log = repo / ".claude/logs/brief-size-overrides.jsonl"
    row = json.loads(log.read_text().splitlines()[-1])
    assert row["reason"] == "reviewed by path elsewhere"
    assert row["base"] == "main"
    assert row["bytes"] > 1000


def test_empty_override_reason_exits_2(repo: Path) -> None:
    commit_files(repo, {"big.txt": 2000})
    assert run(repo, "main", "--override", "").returncode == 2
    assert run(repo, "main", "--override", "   ").returncode == 2
    assert not (repo / ".claude/logs/brief-size-overrides.jsonl").exists()


def test_single_file_over_cap_says_so(repo: Path) -> None:
    commit_files(repo, {"big.txt": 2000})
    r = run(repo, "main")
    assert r.returncode == 1
    assert "single file big.txt" in r.stderr
    assert "split by hunk" in r.stderr


def test_brief_file_bytes_count_toward_the_cap(repo: Path) -> None:
    commit_files(repo, {"small.txt": 50})
    brief = repo / "brief.md"
    brief.write_text("b" * 3000)
    r = run(repo, "main", "--brief", str(brief))
    assert r.returncode == 1
    assert "brief file" in r.stdout
