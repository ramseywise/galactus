"""Gate results come from exit statuses, and every way of not knowing is a result.

The gates here are tiny `python -c` commands in temporary git repositories; none
of these tests runs this repo's own suite.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

import pytest

from review.gate import DECLARATION_GATE, GateSpec, GateState, collect_gates, run_gates


def git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=root,
        check=True,
        capture_output=True,
        timeout=30,
    )


def py(code: str) -> str:
    return f"{shlex.quote(sys.executable)} -c {shlex.quote(code)}"


def table(name: str = "tests", command: str = 'python -c "pass"', required: str = "true") -> str:
    return f"[tool.review.gates.{name}]\ncommand = {json.dumps(command)}\nrequired = {required}\n"


def commit_pyproject(root: Path, text: str) -> None:
    (root / "pyproject.toml").write_text(text)
    git(root, "add", "pyproject.toml")
    git(root, "commit", "-q", "--no-verify", "-m", "declare")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    git(root, "commit", "-q", "--no-verify", "--allow-empty", "-m", "root")
    return root


def run_one(root: Path, command: str, timeout_s: int = 30):
    spec = GateSpec(name="tests", command=command, required=True, timeout_s=timeout_s)
    (result,) = run_gates([spec], root)
    return result


# --- Running -----------------------------------------------------------------


def test_passing_command_is_passed(repo):
    result = run_one(repo, py("pass"))
    assert (result.state, result.exit_code) == (GateState.PASSED, 0)


def test_failing_command_is_failed(repo):
    result = run_one(repo, py("raise SystemExit(3)"))
    assert (result.state, result.exit_code) == (GateState.FAILED, 3)


def test_missing_command_is_unavailable(repo):
    result = run_one(repo, "no-such-command-for-a-gate")
    assert (result.state, result.exit_code) == (GateState.UNAVAILABLE, None)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_timeout_is_not_run_and_the_process_is_gone(repo, tmp_path):
    """The grandchild is the point: killing only the direct child would leave it."""
    pid_file = tmp_path / "pids"
    sleeper = "import time; time.sleep(60)"
    parent = (
        "import os, subprocess, sys, time;"
        f"c = subprocess.Popen([sys.executable, '-c', {sleeper!r}]);"
        f"open({str(pid_file)!r}, 'w').write(f'{{os.getpid()}} {{c.pid}}');"
        "time.sleep(60)"
    )
    result = run_one(repo, py(parent), timeout_s=3)
    assert (result.state, result.reason) == (GateState.NOT_RUN, "timeout")
    pids = [int(p) for p in pid_file.read_text().split()]
    assert len(pids) == 2
    # The orphaned grandchild is reaped by init, which takes a moment.
    deadline = time.monotonic() + 5
    while any(_alive(p) for p in pids) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not any(_alive(p) for p in pids)


@pytest.mark.parametrize("exit_code", [0, 1])
def test_gate_that_changes_the_tree_is_unavailable(repo, exit_code):
    result = run_one(repo, py(f"open('new.txt', 'w').close(); raise SystemExit({exit_code})"))
    assert (result.state, result.reason) == (GateState.UNAVAILABLE, "changed the working tree")


def test_gate_outside_a_git_repo_is_unavailable_and_not_run(tmp_path):
    marker = tmp_path / "ran"
    result = run_one(tmp_path, py(f"open({str(marker)!r}, 'w').close()"))
    assert result.state == GateState.UNAVAILABLE
    assert not marker.exists()


def test_result_holds_no_command_output(repo, capfd):
    code = "import sys; print('SECRET-OUT'); sys.stderr.write('SECRET-ERR')"
    command = py(code.replace("SECRET-", "SECRET' + '-"))
    result = run_one(repo, command)
    assert result.state == GateState.PASSED
    seen = capfd.readouterr()
    assert "SECRET-" not in result.model_dump_json() + seen.out + seen.err


# --- Declaration -------------------------------------------------------------


def test_no_declaration_is_one_unavailable_tests_gate(repo):
    (result,) = collect_gates(repo)
    assert (result.name, result.state, result.required) == ("tests", GateState.UNAVAILABLE, True)
    assert result.reason == "no gates declared"


def assert_declaration_error(root: Path, text: str, needle: str) -> None:
    (root / "pyproject.toml").write_text(text)
    (result,) = collect_gates(root)
    assert (result.name, result.state, result.required) == (
        DECLARATION_GATE,
        GateState.UNAVAILABLE,
        True,
    )
    assert needle in result.reason


@pytest.mark.parametrize("value", ['"true"', "1", "0"])
def test_required_must_be_a_boolean(repo, value):
    assert_declaration_error(repo, table(required=value), "required")


@pytest.mark.parametrize("command_line", ["", 'command = ""', 'command = "  "', "command = 3"])
def test_missing_command_is_a_declaration_error(repo, command_line):
    text = f"[tool.review.gates.tests]\n{command_line}\nrequired = true\n"
    assert_declaration_error(repo, text, "command")


@pytest.mark.parametrize(
    "text",
    ["not = = toml", "[tool.review]\ngates = 3\n", "[tool.review.gates]\nlint = 'ruff'\n"],
)
def test_unreadable_or_non_table_declaration_is_an_error(repo, text):
    assert_declaration_error(repo, text, "not valid")


def test_declaration_changed_from_base_adds_unavailable_gate(repo):
    commit_pyproject(repo, table(command=py("raise SystemExit(1)")))
    git(repo, "checkout", "-q", "-b", "feature")
    commit_pyproject(repo, table(command=py("pass"), required="false"))
    gate, declaration = collect_gates(repo)
    assert gate.state == GateState.PASSED
    assert (declaration.name, declaration.state, declaration.required) == (
        DECLARATION_GATE,
        GateState.UNAVAILABLE,
        True,
    )
    assert declaration.reason.startswith("declaration differs from base ")


def test_removing_every_gate_is_seen(repo):
    commit_pyproject(repo, table(command=py("pass")))
    (repo / "pyproject.toml").write_text("")
    results = collect_gates(repo)
    assert [r.name for r in results] == ["tests", DECLARATION_GATE]


def test_unreadable_base_adds_unavailable_gate(repo):
    commit_pyproject(repo, table(command=py("pass")))
    gate, declaration = collect_gates(repo, base="no-such-ref")
    assert gate.state == GateState.PASSED
    assert declaration.name == DECLARATION_GATE
    assert "base cannot be read" in declaration.reason


def test_same_declaration_as_base_adds_nothing(repo):
    commit_pyproject(repo, table(command=py("pass")))
    git(repo, "checkout", "-q", "-b", "feature")
    (result,) = collect_gates(repo)
    assert (result.name, result.state) == ("tests", GateState.PASSED)
