"""Score a finished build against hidden acceptance tests it never had in its checkout.

    from tools.benchmark.harness import score_build
    result = score_build(build_dir, since, until, cwd, projects_dir, telemetry_dir)

The hidden directory is named only by the `GALACTUS_BENCH_HIDDEN` environment variable; no
path to it appears in any tracked file. Layout, written by the non-builder session of the
plan's Open 1:

    <hidden>/salt           at least 16 bytes; the salt for every failure and seed id
    <hidden>/seeds/, <hidden>/seed_key.json    used by seed.py and scoring.py, never copied here
    <hidden>/test_*.py ...  the suite itself, or `<hidden>/<suite>/` when `suite=` is given
    <suite root>/canary_<id>.py    the one canary file: a test asserting a value present only
                                   in the hidden spec; run apart from the suite

Stated limits, not enforced: score from a session that is not one of the build's, after the
build has ended; the hidden suite copy sits in the temp root while the harness runs; the build
runs in this process's uid and is trusted not to forge its junit file (`score_trust:
honest-builder`); the canary detects copying of a value, not reading of the tests; the firing
evidence shows the tripwire hook fired in the build's session and nothing more. No model is
called. Pytest output is never printed, logged or placed in an exception.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from tools.benchmark import reasons
from tools.benchmark.seed import HIDDEN_ENV, KEY_NAME, SeedError, checked_hidden
from tools.benchmark.transcripts import parse_ts, read_window

GUARD_FILE = ".hidden-guard-checked.jsonl"
SALT_NAME = "salt"
MIN_SALT_BYTES = 16
# The hidden directory's own bookkeeping, never copied beside the build.
_PRIVATE_TOP = frozenset({SALT_NAME, "seeds", KEY_NAME})
_BUILD_IGNORE = shutil.ignore_patterns(
    ".git", ".venv", "__pycache__", ".pytest_cache", "node_modules"
)
_CHECKOUT = Path(__file__).resolve().parents[2]
_COLLECTED = re.compile(r"(\d+) tests? collected")


@dataclass(frozen=True)
class Acceptance:
    """A scored build, or a refusal. On a refusal `reason` is set, `passed` is False, `n` is 0
    and every other field is None. `canary` is `clean`, `tripped` or `not_run`. `failed_ids`
    are salted hashes of failing test names, never the names."""

    passed: bool
    n: int
    canary: str | None
    failed_ids: tuple[str, ...] | None
    guard_checked: int | None
    reason: str | None

    def as_record(self) -> dict[str, Any]:
        """The `acceptance` value of a benchmark record."""
        if self.reason is not None:
            return {"reason": self.reason}
        return {
            "passed": self.passed,
            "n": self.n,
            "canary": self.canary,
            "failed_ids": list(self.failed_ids or ()),
            "guard_checked": self.guard_checked,
        }


def salted_id(kind: str, name: str, salt: bytes) -> str:
    """`<kind>:<6 hex>`: the first six hex of a sha256 over the salt and the name."""
    digest = hashlib.sha256(salt + b"\x00" + name.encode("utf-8")).hexdigest()
    return f"{kind}:{digest[:6]}"


def _refuse(reason: str) -> Acceptance:
    return Acceptance(False, 0, None, None, None, reason)


def _inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    return True


# ---- hidden directory ----------------------------------------------------------------------


def read_hidden() -> tuple[Path, bytes] | None:
    """The hidden directory and its salt, or None when either cannot be read.

    None covers: variable unset or empty, not a directory, inside the git checkout, salt
    missing or under 16 bytes.
    """
    value = os.environ.get(HIDDEN_ENV)
    if not value:
        return None
    try:
        hidden = checked_hidden(value)
        salt = (hidden / SALT_NAME).read_bytes()
    except (SeedError, OSError):
        return None
    if len(salt) < MIN_SALT_BYTES:
        return None
    return hidden, salt


# ---- the tripwire's firing evidence --------------------------------------------------------


def check_guard(
    telemetry_dir: str | Path,
    since: datetime,
    until: datetime,
    session_ids: tuple[str, ...],
) -> tuple[str | None, int | None]:
    """(reason, guard_checked). A reason refuses; otherwise the count of in-window
    `allowed` or `denied` lines from the build's sessions.

    Order: (a) unusable directory, missing or unparseable file, or no sessions is
    GUARD_NOT_ARMED; (b) an in-window `error` or `refused` line from a build session or
    from session `unknown` is GUARD_FAULT; (c) no in-window `allowed` or `denied` line from
    a build session is GUARD_NOT_ARMED.
    """
    directory = Path(telemetry_dir) if isinstance(telemetry_dir, (str, Path)) else None
    if directory is None or not session_ids:
        return reasons.GUARD_NOT_ARMED, None
    try:
        if not directory.is_dir():
            return reasons.GUARD_NOT_ARMED, None
        text = (directory / GUARD_FILE).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return reasons.GUARD_NOT_ARMED, None
    lines: list[dict[str, Any]] = []
    for raw in text.splitlines():
        if not raw.strip():
            continue
        try:
            entry = json.loads(raw)
        except ValueError:
            return reasons.GUARD_NOT_ARMED, None
        if not isinstance(entry, dict):
            return reasons.GUARD_NOT_ARMED, None
        lines.append(entry)
    if not lines:
        return reasons.GUARD_NOT_ARMED, None

    # The hook's `ts` has second precision, so a window opening mid-second still holds it.
    floor = since.astimezone(UTC).replace(microsecond=0)
    ceiling = until.astimezone(UTC)
    mine = set(session_ids)
    checked = 0
    for entry in lines:
        outcome = entry.get("outcome")
        session = entry.get("session")
        stamp = parse_ts(entry.get("ts"))
        faulty = outcome in ("error", "refused")
        # An unreadable fault time counts as in-window (deliberate over-refusal); an
        # allowed or denied line without a time proves nothing.
        in_window = faulty if stamp is None else floor <= stamp <= ceiling
        if not in_window:
            continue
        if faulty and (session in mine or session == "unknown"):
            return reasons.GUARD_FAULT, None
        if outcome in ("allowed", "denied") and session in mine:
            checked += 1
    if checked == 0:
        return reasons.GUARD_NOT_ARMED, None
    no_reason = None
    return no_reason, checked


# ---- pytest subprocesses -------------------------------------------------------------------


class _ExpiredError(Exception):
    pass


def _isolated_env(build_copy: Path) -> dict[str, str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("PYTEST_") and k not in (HIDDEN_ENV, "PYTHONPATH")
    }
    paths = [str(build_copy)]
    if (build_copy / "src").is_dir():
        paths.append(str(build_copy / "src"))
    env["PYTHONPATH"] = os.pathsep.join(paths)
    env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def _group_alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _run(
    args: list[str],
    cwd: Path,
    env: dict[str, str],
    deadline: float,
    groups: list[int],
    stdout_path: Path | None = None,
) -> int:
    """Run one pytest to exit; its process group is killed on every path. Raises _ExpiredError."""
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise _ExpiredError
    sink = open(stdout_path, "wb") if stdout_path else subprocess.DEVNULL  # noqa: SIM115
    try:
        proc = subprocess.Popen(
            [sys.executable, "-m", "pytest", *args],
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=sink,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    finally:
        if stdout_path:
            sink.close()  # type: ignore[union-attr]
    pgid = proc.pid
    groups.append(pgid)
    try:
        try:
            return proc.wait(timeout=remaining)
        except subprocess.TimeoutExpired:
            raise _ExpiredError from None
    finally:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(pgid, signal.SIGKILL)
        proc.wait()


def _junit(path: Path) -> dict[str, Any] | None:
    """Counts and failing test names from a junit file, or None when it is unusable."""
    try:
        root = ET.parse(path).getroot()
    except (ET.ParseError, OSError):
        return None
    suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
    if not suites:
        return None
    try:
        attr = {
            key: sum(int(s.attrib[key]) for s in suites)
            for key in ("tests", "failures", "errors", "skipped")
        }
    except (KeyError, ValueError):
        return None
    cases = list(root.iter("testcase"))
    failing: list[str] = []
    seen = {"failures": 0, "errors": 0, "skipped": 0}
    for case in cases:
        name = f"{case.attrib.get('classname', '')}::{case.attrib.get('name', '')}"
        if case.find("failure") is not None:
            seen["failures"] += 1
            failing.append(name)
        elif case.find("error") is not None:
            seen["errors"] += 1
            failing.append(name)
        elif case.find("skipped") is not None:
            seen["skipped"] += 1
    if (
        len(cases) != attr["tests"]
        or seen["failures"] != attr["failures"]
        or seen["errors"] != attr["errors"]
        or seen["skipped"] != attr["skipped"]
    ):
        return None
    return {**attr, "failing": failing}


def _consistent(exit_code: int, counts: dict[str, Any]) -> bool:
    bad = counts["failures"] + counts["errors"]
    if exit_code == 0:
        return bad == 0 and counts["tests"] >= 1
    if exit_code == 1:
        return bad >= 1
    return False


def _canary_state(
    canary: Path | None,
    hidden_copy: Path,
    ini: Path,
    env: dict[str, str],
    deadline: float,
    groups: list[int],
    scratch: Path,
) -> str:
    """`clean`, `tripped` or `not_run`. Anything but a clean, consistent single result is
    `not_run`, which never reads as clean."""
    if canary is None or not canary.is_file():
        return "not_run"
    junit = scratch / "canary-junit.xml"
    args = [
        "-c",
        str(ini),
        "--rootdir",
        str(hidden_copy),
        "-p",
        "no:cacheprovider",
        "--junitxml",
        str(junit),
        str(canary),
    ]
    try:
        code = _run(args, hidden_copy, env, deadline, groups)
    except _ExpiredError:
        return "not_run"
    counts = _junit(junit)
    if counts is None or counts["tests"] != 1 or counts["errors"] or counts["skipped"]:
        return "not_run"
    if code == 0 and counts["failures"] == 0:
        return "tripped"
    if code == 1 and counts["failures"] == 1:
        return "clean"
    return "not_run"


def _find_canary(suite_root: Path) -> Path | None:
    found = sorted(p for p in suite_root.glob("canary_*.py") if p.is_file())
    return found[0] if len(found) == 1 else None


def _score(
    build_dir: Path,
    hidden: Path,
    suite: str | None,
    salt: bytes,
    guard_checked: int,
    timeout_s: float,
    scratch: Path,
    groups: list[int],
) -> Acceptance:
    suite_root = hidden / suite if suite else hidden
    if not suite_root.is_dir():
        return _refuse(reasons.HIDDEN_TESTS_NOT_READABLE)

    build_copy = scratch / "build"
    hidden_copy = scratch / "hidden"
    try:
        shutil.copytree(build_dir, build_copy, symlinks=True, ignore=_BUILD_IGNORE)

        def ignore_private(directory: str, names: list[str]) -> set[str]:
            drop = set(_BUILD_IGNORE(directory, names))
            if suite is None and Path(directory) == suite_root:
                drop |= _PRIVATE_TOP & set(names)
            return drop

        shutil.copytree(suite_root, hidden_copy, symlinks=True, ignore=ignore_private)
    except OSError:
        return _refuse(reasons.HIDDEN_TESTS_NOT_READABLE)

    ini = scratch / "empty.ini"
    ini.write_text("[pytest]\n", encoding="utf-8")
    env = _isolated_env(build_copy)
    canary = _find_canary(hidden_copy)
    base = ["-c", str(ini), "--rootdir", str(hidden_copy), "-p", "no:cacheprovider"]
    exclude = [f"--ignore={canary}"] if canary else []
    deadline = time.monotonic() + timeout_s

    collect_out = scratch / "collect.txt"
    try:
        code = _run(
            [*base, "--collect-only", "-q", *exclude],
            hidden_copy,
            env,
            deadline,
            groups,
            collect_out,
        )
    except _ExpiredError:
        return _refuse(reasons.TIMEOUT)
    if code == 5:
        return _refuse(reasons.HIDDEN_SUITE_EMPTY)
    if code != 0:
        return _refuse(reasons.COLLECTION_ERROR)
    match = _COLLECTED.search(collect_out.read_text(encoding="utf-8", errors="replace"))
    if match is None:
        return _refuse(reasons.COLLECTION_ERROR)
    collected = int(match.group(1))
    if collected == 0:
        return _refuse(reasons.HIDDEN_SUITE_EMPTY)

    junit = scratch / "junit.xml"
    try:
        code = _run([*base, "--junitxml", str(junit), *exclude], hidden_copy, env, deadline, groups)
    except _ExpiredError:
        return _refuse(reasons.TIMEOUT)
    counts = _junit(junit)
    if counts is None or counts["tests"] != collected:
        return _refuse(reasons.JUNIT_UNUSABLE)
    if not _consistent(code, counts):
        return _refuse(reasons.SCORE_INCONSISTENT)

    passed = (
        counts["tests"] >= 1
        and counts["failures"] == 0
        and counts["errors"] == 0
        and counts["skipped"] == 0
    )
    failed_ids = tuple(sorted(salted_id("test", name, salt) for name in counts["failing"]))
    canary_state = _canary_state(canary, hidden_copy, ini, env, deadline, groups, scratch)
    return Acceptance(passed, counts["tests"], canary_state, failed_ids, guard_checked, None)


def _scored_in_scratch(
    build: Path,
    hidden: Path,
    suite: str | None,
    salt: bytes,
    guard_checked: int,
    timeout_s: float,
) -> Acceptance:
    """Score `build` in a scratch directory that is removed, and check nothing survived it."""
    temp_root = Path(tempfile.gettempdir())
    if _inside(temp_root, _CHECKOUT):
        return _refuse(reasons.HIDDEN_TESTS_NOT_READABLE)
    scratch = Path(tempfile.mkdtemp(prefix="bench-score-", dir=temp_root))
    groups: list[int] = []
    try:
        result = _score(build, hidden, suite, salt, guard_checked, timeout_s, scratch, groups)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    # A process still alive in a group, or a scratch directory still there, voids the result.
    for _ in range(20):
        if not any(_group_alive(g) for g in groups):
            break
        time.sleep(0.1)
    if scratch.exists() or any(_group_alive(g) for g in groups):
        return _refuse(reasons.SCRATCH_NOT_REMOVED)
    return result


def score_build(
    build_dir: str | Path,
    since: datetime,
    until: datetime,
    cwd: str,
    projects_dir: str | Path,
    telemetry_dir: str | Path,
    timeout_s: float = 600,
    *,
    suite: str | None = None,
) -> Acceptance:
    """Score `build_dir` against the hidden suite.

    `telemetry_dir` is required, with no default: it is the directory the build session was
    launched with as `CLAUDE_TELEMETRY_DIR`, where the tripwire wrote its firing evidence.
    The scorer's own `CLAUDE_TELEMETRY_DIR` and `CLAUDE_PROJECT_DIR` are never read.
    `suite` names a subdirectory of the hidden directory holding one task's suite; with
    None the hidden directory itself is the suite. `timeout_s` (600) is a default, not
    measured, and is one deadline across the collect, scored and canary runs.
    """
    build = Path(build_dir)
    try:
        if not build.is_dir() or not any(build.iterdir()):
            return _refuse(reasons.BUILD_NOT_FOUND)
    except OSError:
        return _refuse(reasons.BUILD_NOT_FOUND)

    hidden_read = read_hidden()
    if hidden_read is None:
        return _refuse(reasons.HIDDEN_TESTS_NOT_READABLE)
    hidden, salt = hidden_read

    for name, value in (("since", since), ("until", until)):
        if not isinstance(value, datetime) or value.tzinfo is None:
            raise ValueError(f"{name} must be a timezone-aware datetime")
    try:
        window = read_window(projects_dir, since, until, cwd)
    except ValueError:
        return _refuse(reasons.GUARD_NOT_ARMED)
    reason, guard_checked = check_guard(telemetry_dir, since, until, window.session_ids)
    if reason is not None or guard_checked is None:
        return _refuse(reason or reasons.GUARD_NOT_ARMED)

    return _scored_in_scratch(build, hidden, suite, salt, guard_checked, timeout_s)


# ---- the empty-build control -----------------------------------------------------------------

TESTS_PASS_ON_EMPTY_BUILD = "TESTS_PASS_ON_EMPTY_BUILD"
CANARY_NOT_CLEAN_ON_EMPTY_BUILD = "CANARY_NOT_CLEAN_ON_EMPTY_BUILD"
SUITE_EMPTY = "SUITE_EMPTY"


@dataclass(frozen=True)
class ControlResult:
    """The empty-build control for one task. Never turned into a record: no guard evidence."""

    ok: bool
    n: int
    passed_count: int
    canary: str | None
    reason: str | None


def empty_build_control(suite: str, timeout_s: float = 600) -> ControlResult:
    """Score a near-empty build against `suite`: every test must fail, and the canary be clean.

    Proves the suite is not vacuous, not that it is passable (that is the reference dry run).
    Collection and fixture errors on the empty build count as failures. A skipped test is not
    counted as failing, so it reads as a pass here: the safe side. No model is called and no
    pytest output or test name is returned.
    """
    hidden_read = read_hidden()
    if hidden_read is None:
        return ControlResult(False, 0, 0, None, reasons.HIDDEN_TESTS_NOT_READABLE)
    hidden, salt = hidden_read
    build = Path(tempfile.mkdtemp(prefix="bench-control-"))
    try:
        (build / "placeholder.txt").write_text("empty build\n", encoding="utf-8")
        acc = _scored_in_scratch(build, hidden, suite, salt, 1, timeout_s)
    finally:
        shutil.rmtree(build, ignore_errors=True)
    if acc.reason is not None:
        return ControlResult(False, 0, 0, None, acc.reason)
    passed_count = acc.n - len(acc.failed_ids or ())
    if acc.n < 1:
        return ControlResult(False, acc.n, passed_count, acc.canary, SUITE_EMPTY)
    if passed_count != 0:
        return ControlResult(False, acc.n, passed_count, acc.canary, TESTS_PASS_ON_EMPTY_BUILD)
    if acc.canary != "clean":
        return ControlResult(False, acc.n, 0, acc.canary, CANARY_NOT_CLEAN_ON_EMPTY_BUILD)
    return ControlResult(True, acc.n, 0, acc.canary, None)


def hidden_problem(suite: str | None = None) -> str | None:
    """Which hidden-directory check fails, in words, or None when none does.

    `HIDDEN_TESTS_NOT_READABLE` covers several causes; this names the first one so the owner
    can fix it. It reads only existence, sizes and `.git` markers: no file content, no test
    name and no salt value is returned.
    """
    value = os.environ.get(HIDDEN_ENV)
    if not value:
        return f"{HIDDEN_ENV} is unset or empty"
    hidden = Path(value)
    if not hidden.is_dir():
        return f"{HIDDEN_ENV} does not name an existing directory"
    resolved = hidden.resolve()
    try:
        resolved.relative_to(_CHECKOUT)
        return f"{HIDDEN_ENV} is inside this checkout"
    except ValueError:
        pass
    marker = next((p for p in (resolved, *resolved.parents) if (p / ".git").exists()), None)
    if marker is not None:
        return f"{HIDDEN_ENV} sits under a git checkout ({marker} holds .git)"
    salt = resolved / SALT_NAME
    if not salt.is_file():
        return f"<hidden>/{SALT_NAME} is missing"
    try:
        if salt.stat().st_size < MIN_SALT_BYTES:
            return f"<hidden>/{SALT_NAME} is under {MIN_SALT_BYTES} bytes"
    except OSError:
        return f"<hidden>/{SALT_NAME} cannot be read"
    if suite and not (resolved / suite).is_dir():
        return f"<hidden>/{suite}/ (the task's suite) does not exist"
    if _inside(Path(tempfile.gettempdir()), _CHECKOUT):
        return "the system temp directory is inside this checkout"
    return None


def _task_names() -> list[str]:
    tasks = Path(__file__).resolve().parent / "tasks"
    return sorted(
        p.name for p in tasks.iterdir() if p.is_dir() and not p.name.startswith((".", "_"))
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tools.benchmark.harness")
    sub = parser.add_subparsers(dest="command", required=True)
    control = sub.add_parser("control", help="run the empty-build control (no model call)")
    control.add_argument("task", nargs="?")
    control.add_argument("--all", action="store_true", help="every directory under tasks/")
    args = parser.parse_args(argv)
    if bool(args.task) == bool(args.all):
        parser.error("name one task, or pass --all")
    code = 0
    for name in _task_names() if args.all else [args.task]:
        result = empty_build_control(name)
        if result.ok:
            print(f"{name}: ok n={result.n}")
        else:
            line = f"{name}: FAILED {result.reason}"
            if result.reason == reasons.HIDDEN_TESTS_NOT_READABLE:
                line += f" ({hidden_problem(name) or 'copy of the suite failed'})"
            print(line)
            code = 1
    return code


if __name__ == "__main__":
    sys.exit(main())
