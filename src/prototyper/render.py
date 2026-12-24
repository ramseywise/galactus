"""Render a copier scaffold into the run directory.

Copier is an external CLI (D2): resolved from ``PROTOTYPER_COPIER_CMD``, then ``copier`` on
PATH, then ``uvx``. It is always invoked with an argument list, never a shell. The child
starts in its own session so a timeout can kill the whole process group (A5).
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import signal
import subprocess
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from prototyper.answers import Rejection, load_choices, validate_answers
from prototyper.runfs import OutsideRunDir, RunDir

# Same range as the `copier` dev dependency in pyproject.toml, so the fallback cannot run
# an older Copier than the one the tests ran against (test_render.py pins the two together).
COPIER_SPEC = "copier>=9.19,<10"
UVX_COPIER = ["uvx", "--from", COPIER_SPEC, "copier"]
COPIER_FLAGS = ["copy", "--overwrite", "--defaults", "--trust"]
TIMEOUT_EXIT = 124
STDERR_TAIL = 2000


@dataclass
class RenderResult:
    exit_code: int
    stderr_tail: str
    scaffold_path: Path | None
    rejected: list[Rejection] = field(default_factory=list)
    argv: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and self.scaffold_path is not None


def copier_command(env: Mapping[str, str]) -> list[str]:
    override = env.get("PROTOTYPER_COPIER_CMD")
    if override:
        return shlex.split(override)
    found = shutil.which("copier")
    if found:
        return [found]
    return list(UVX_COPIER)


def _answer_arg(key: str, value: Any) -> str:
    if isinstance(value, bool):
        text = "true" if value else "false"
    elif isinstance(value, list):
        text = json.dumps(value)
    else:
        text = str(value)
    return f"{key}={text}"


def check_destination(run_dir: RunDir, destination: Path | str) -> Path:
    """The destination must be absolute, inside the run directory, and named scaffold.tmp."""
    dest = Path(destination)
    if not dest.is_absolute():
        raise OutsideRunDir(f"destination {destination!s} is not absolute")
    resolved = dest.resolve()
    if not resolved.is_relative_to(run_dir.root) or resolved != run_dir.path("scaffold.tmp"):
        raise OutsideRunDir(f"destination {destination!s} is not {run_dir.root / 'scaffold.tmp'}")
    return resolved


def _has_file(directory: Path) -> bool:
    return directory.is_dir() and any(p.is_file() for p in directory.rglob("*"))


def _kill_group(proc: subprocess.Popen) -> None:
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        proc.kill()


def render_scaffold(
    run_dir: RunDir,
    answers: dict[str, Any],
    *,
    repo_root: Path | str,
    env: Mapping[str, str],
    runner: Callable[..., subprocess.Popen] = subprocess.Popen,
    timeout: float = 600,
    source: Path | str | None = None,
    destination: Path | str | None = None,
    choices: dict[str, list[str]] | None = None,
) -> RenderResult:
    """Render into ``<run>/scaffold.tmp`` and promote it to ``scaffold`` only on success.

    ``runner`` is a ``Popen``-compatible factory (injectable for tests). Answers are filtered
    through ``validate_answers`` here as well as upstream: a rejected answer never reaches argv.
    """
    repo = Path(repo_root).resolve()
    dest = check_destination(run_dir, destination or run_dir.root / "scaffold.tmp")
    run_dir.recover_scaffold()  # a promotion killed part-way is settled before this render
    run_dir.remove_stale_tmp()
    if choices is None:
        choices = load_choices(repo)
    accepted, rejected = validate_answers(answers, choices)

    argv = [*copier_command(env), *COPIER_FLAGS]
    for key, value in accepted.items():
        argv += ["-d", _answer_arg(key, value)]
    argv += [str(Path(source).resolve() if source else repo), str(dest)]

    child_env = {**os.environ, **env}
    proc = runner(
        argv,
        cwd=repo,
        env=child_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        _out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_group(proc)
        _out, err = proc.communicate()
        run_dir.remove_stale_tmp()
        return RenderResult(TIMEOUT_EXIT, f"timeout after {timeout}s", None, rejected, argv)

    tail = (err or "")[-STDERR_TAIL:]
    if proc.returncode != 0:
        run_dir.remove_stale_tmp()
        return RenderResult(proc.returncode, tail, None, rejected, argv)
    if not _has_file(dest):  # an empty render is a failure, never a scaffold (A5)
        run_dir.remove_stale_tmp()
        return RenderResult(0, tail or "copier exited 0 and wrote no files", None, rejected, argv)
    try:
        promoted = run_dir.promote_scaffold()
    except OSError as exc:  # a re-render must fail as a result, never as an exception
        run_dir.remove_stale_tmp()
        return RenderResult(1, f"could not promote scaffold: {exc}", None, rejected, argv)
    return RenderResult(0, tail, promoted, rejected, argv)
