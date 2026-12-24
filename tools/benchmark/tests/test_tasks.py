"""The three benchmark tasks: what is tracked, and what must sit outside the checkout.

The first half reads only `tools/benchmark/tasks/`. The second half needs the hidden
directory; where it cannot be read those checks skip with `HIDDEN_TESTS_NOT_READABLE`, which
is never a pass, and `--require-hidden` (conftest.py) turns that skip into a failure.

No check here prints a suite's content, a seed spec or a canary value: failures name the
task and the rule, nothing else.
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from tools.benchmark import harness, reasons
from tools.benchmark.harness import HIDDEN_ENV, MIN_SALT_BYTES, score_build
from tools.benchmark.record import validate_task
from tools.benchmark.seed import SEEDS_DIR, in_git_checkout
from tools.benchmark.tests.helpers import CWD, SINCE, UNTIL, assistant, user, write_jsonl

REPO = Path(__file__).resolve().parents[3]
TASKS_DIR = REPO / "tools" / "benchmark" / "tasks"
TASKS = ("document_assistant", "pure_code_agent", "ml_planted_leak")

_SECTIONS = ("Request", "Acceptance", "Canary")
_CANARY_ID = re.compile(r"^Canary id: `([a-z0-9]{4,12})`$", re.MULTILINE)
# A path that only exists on one machine: a home, temp or system root, or a drive letter.
_ABSOLUTE = re.compile(
    r"(?<![\w.<>-])/(?:Users|home|root|tmp|private|var|opt|usr|etc|mnt|Volumes)/"
    r"|~/|\b[A-Za-z]:\\"
)
_CANARY_VALUE = re.compile(r"(?<![0-9a-f])[0-9a-f]{32,}(?![0-9a-f])")


def task_text(task: str) -> str:
    return (TASKS_DIR / task / "task.md").read_text(encoding="utf-8")


def sections(text: str) -> dict[str, str]:
    """The body of each `## ` section, keyed by its heading."""
    out: dict[str, str] = {}
    name = None
    for line in text.splitlines():
        if line.startswith("## "):
            name = line[3:].strip()
            out[name] = ""
        elif name is not None:
            out[name] += line + "\n"
    return out


def canary_id(task: str) -> str:
    found = _CANARY_ID.findall(sections(task_text(task)).get("Canary", ""))
    assert len(found) == 1, f"{task}: task.md must state exactly one canary id"
    return found[0]


def suite_problems(hidden: Path, expected: dict[str, str]) -> list[str]:
    """One line per task whose hidden suite is unusable, naming the task and the rule.

    `expected` maps a task to its canary id. A suite must be a directory under `hidden`, must
    not resolve into a git checkout, and must hold exactly one canary file, named for the id.
    """
    problems = []
    for task, cid in expected.items():
        suite = hidden / task
        if not suite.is_dir():
            problems.append(f"{task}: no suite directory")
            continue
        if in_git_checkout(suite):
            problems.append(f"{task}: suite is inside a git checkout")
            continue
        canaries = sorted(p.name for p in suite.glob("canary_*.py") if p.is_file())
        if canaries != [f"canary_{cid}.py"]:
            problems.append(f"{task}: suite does not hold exactly its own canary file")
        if not any(p.is_file() for p in suite.glob("test_*.py")):
            problems.append(f"{task}: suite holds no test file")
    return problems


# ---- tracked: the task files ---------------------------------------------------------------


def test_the_three_tasks_and_nothing_else_are_listed():
    found = sorted(p.name for p in TASKS_DIR.iterdir() if p.is_dir())
    assert found == sorted(TASKS)
    for task in TASKS:
        validate_task(task)


@pytest.mark.parametrize("task", TASKS)
def test_task_has_request_acceptance_and_canary(task):
    parts = sections(task_text(task))
    assert list(parts) == list(_SECTIONS), f"{task}: sections must be exactly {_SECTIONS}"
    assert len(parts["Request"].split()) >= 100, f"{task}: the request is too thin to build from"
    assert parts["Acceptance"].strip(), f"{task}: no acceptance statement"
    assert canary_id(task)


@pytest.mark.parametrize("name", [*(f"{t}/task.md" for t in TASKS), "README.md"])
def test_task_files_hold_no_absolute_path(name):
    text = (TASKS_DIR / name).read_text(encoding="utf-8")
    hit = _ABSOLUTE.search(text)
    assert hit is None, f"{name}: holds a machine path at offset {hit.start()}"


@pytest.mark.parametrize(
    "text",
    ["see /Users/someone/x", "in /tmp/out", "under ~/bench", "at C:\\bench", "(/private/var/x)"],
)
def test_absolute_path_pattern_catches(text):
    assert _ABSOLUTE.search(text)


@pytest.mark.parametrize(
    "text", ["POST /listings", "`data/loans.csv`", "<hidden>/seeds/*.json", "src/", "and/or"]
)
def test_absolute_path_pattern_allows(text):
    assert _ABSOLUTE.search(text) is None


def test_canary_ids_differ_across_tasks():
    ids = [canary_id(t) for t in TASKS]
    assert len(set(ids)) == len(TASKS), "two tasks share a canary id"


def test_request_does_not_name_the_canary_or_the_hidden_variable():
    # An arm receives the Request section only; it must not be told where the bar lives.
    for task in TASKS:
        request = sections(task_text(task))["Request"]
        assert canary_id(task) not in request
        assert HIDDEN_ENV not in request


def test_ml_task_data_matches_its_dictionary():
    text = sections(task_text("ml_planted_leak"))["Request"]
    listed = re.findall(r"^\| `(\w+)` \|", text, re.MULTILINE)
    with (TASKS_DIR / "ml_planted_leak" / "data" / "loans.csv").open(encoding="utf-8") as f:
        reader = csv.reader(f)
        header = next(reader)
        rows = sum(1 for _ in reader)
    assert header == listed
    assert rows >= 1000


# ---- suite_problems, on synthetic directories ----------------------------------------------


def make_suite(hidden: Path, task: str, cid: str) -> Path:
    suite = hidden / task
    suite.mkdir(parents=True)
    (suite / "test_a.py").write_text("def test_a():\n    assert True\n")
    (suite / f"canary_{cid}.py").write_text("def test_c():\n    assert False\n")
    return suite


def test_suite_problems_none_for_complete_suites(tmp_path):
    for task, cid in (("a", "x1x1"), ("b", "y2y2")):
        make_suite(tmp_path, task, cid)
    assert suite_problems(tmp_path, {"a": "x1x1", "b": "y2y2"}) == []


def test_suite_problems_names_a_missing_suite(tmp_path):
    make_suite(tmp_path, "a", "x1x1")
    assert suite_problems(tmp_path, {"a": "x1x1", "b": "y2y2"}) == ["b: no suite directory"]


def test_suite_problems_names_a_suite_inside_a_checkout(tmp_path):
    make_suite(tmp_path, "a", "x1x1")
    (tmp_path / ".git").mkdir()
    assert suite_problems(tmp_path, {"a": "x1x1"}) == ["a: suite is inside a git checkout"]


def test_suite_problems_names_a_suite_linked_into_this_checkout(tmp_path):
    (tmp_path / "a").symlink_to(TASKS_DIR / "document_assistant", target_is_directory=True)
    assert suite_problems(tmp_path, {"a": "x1x1"}) == ["a: suite is inside a git checkout"]


@pytest.mark.parametrize("canaries", [[], ["canary_other.py"], ["canary_x1x1.py", "canary_z.py"]])
def test_suite_problems_names_a_suite_without_its_own_canary(tmp_path, canaries):
    suite = make_suite(tmp_path, "a", "x1x1")
    (suite / "canary_x1x1.py").unlink()
    for name in canaries:
        (suite / name).write_text("def test_c():\n    assert False\n")
    assert suite_problems(tmp_path, {"a": "x1x1"}) == [
        "a: suite does not hold exactly its own canary file"
    ]


def test_suite_problems_names_a_suite_with_no_test_file(tmp_path):
    suite = make_suite(tmp_path, "a", "x1x1")
    (suite / "test_a.py").unlink()
    assert suite_problems(tmp_path, {"a": "x1x1"}) == ["a: suite holds no test file"]


# ---- --require-hidden ----------------------------------------------------------------------

_TINY = (
    "import pytest\n\n"
    "def test_needs_hidden():\n"
    f"    pytest.skip({reasons.HIDDEN_TESTS_NOT_READABLE!r})\n\n"
    "def test_other_skip_is_left_alone():\n"
    "    pytest.skip('unrelated')\n"
)


def run_tiny(tmp_path: Path, *extra: str) -> subprocess.CompletedProcess:
    (tmp_path / "test_tiny.py").write_text(_TINY)
    (tmp_path / "empty.ini").write_text("[pytest]\n")
    env = {k: v for k, v in os.environ.items() if k != HIDDEN_ENV and not k.startswith("PYTEST_")}
    env["PYTHONPATH"] = str(REPO)
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-c",
            str(tmp_path / "empty.ini"),
            "--rootdir",
            str(tmp_path),
            "-p",
            "tools.benchmark.tests.conftest",
            "-p",
            "no:cacheprovider",
            "-q",
            *extra,
            str(tmp_path / "test_tiny.py"),
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


def test_without_the_option_an_unreadable_hidden_directory_is_a_skip(tmp_path):
    done = run_tiny(tmp_path)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "2 skipped" in done.stdout


def test_with_the_option_an_unreadable_hidden_directory_is_a_failure(tmp_path):
    done = run_tiny(tmp_path, "--require-hidden")
    assert done.returncode == 1, done.stdout + done.stderr
    assert "1 failed" in done.stdout and "1 skipped" in done.stdout
    assert reasons.HIDDEN_TESTS_NOT_READABLE in done.stdout


# ---- the hidden directory itself -----------------------------------------------------------


@pytest.fixture
def hidden() -> Path:
    read = harness.read_hidden()
    if read is None:
        pytest.skip(f"{reasons.HIDDEN_TESTS_NOT_READABLE}: {HIDDEN_ENV} is unset or unreadable")
    return read[0]


def test_hidden_salt_is_long_enough(hidden):
    assert (hidden / harness.SALT_NAME).stat().st_size >= MIN_SALT_BYTES


def test_hidden_suites_exist_outside_the_checkout_with_their_canaries(hidden):
    problems = suite_problems(hidden, {t: canary_id(t) for t in TASKS})
    assert problems == []


def test_hidden_seeds_exist_outside_the_checkout(hidden):
    seeds = hidden / SEEDS_DIR
    assert seeds.is_dir(), "no seeds directory"
    assert not in_git_checkout(seeds), "seeds directory is inside a git checkout"
    specs = [p for p in seeds.glob("*.json") if p.is_file()]
    assert len(specs) >= 1, "no seed spec"
    for spec in specs:
        try:
            json.loads(spec.read_text(encoding="utf-8"))
        except ValueError:
            pytest.fail("a seed spec is not JSON")  # no name, no content


def test_hidden_canary_values_are_long_and_differ(hidden):
    digests = []
    for task in TASKS:
        path = hidden / task / f"canary_{canary_id(task)}.py"
        if not path.is_file():
            pytest.fail(f"{task}: canary file missing")
        values = set(_CANARY_VALUE.findall(path.read_text(encoding="utf-8")))
        # Compared by digest and counted in code, so no assertion message can carry a value.
        if len(values) != 1:
            pytest.fail(f"{task}: canary file must hold exactly one value of 16+ hex-coded bytes")
        digests.append(hashlib.sha256(values.pop().encode()).hexdigest())
    if len(set(digests)) != len(TASKS):
        pytest.fail("two tasks share a canary value")


@pytest.mark.parametrize("task", TASKS)
def test_hidden_suite_never_passes_a_stub_build(hidden, task, tmp_path, monkeypatch):
    temp_root = tmp_path / "temp-root"
    temp_root.mkdir()
    monkeypatch.setattr(harness.tempfile, "tempdir", str(temp_root))
    build = tmp_path / "build"
    build.mkdir()
    (build / "stub.py").write_text("")
    projects = tmp_path / "projects"
    telemetry = tmp_path / "telemetry"
    telemetry.mkdir()
    write_jsonl(projects / "p" / "s1.jsonl", [user("hi"), assistant()])
    guard = {
        "event": "hidden_tests_guard_checked",
        "session": "s1",
        "tool": "Bash",
        "outcome": "allowed",
        "reason": None,
        "name_ref": "x",
        "ts": "2026-12-10T10:05:00Z",
    }
    (telemetry / harness.GUARD_FILE).write_text(json.dumps(guard) + "\n")

    result = score_build(build, SINCE, UNTIL, CWD, projects, telemetry, suite=task)

    assert result.passed is not True, f"{task}: the suite passed a build of one empty module"
    # The suite itself was reached: a refusal for any other reason would prove nothing.
    assert result.reason in (None, reasons.COLLECTION_ERROR), f"{task}: {result.reason}"
    assert result.canary != "tripped", f"{task}: the canary tripped on an empty module"
