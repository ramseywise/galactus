"""Check runs against their .scaffold.lock: what the template owns must be unchanged.

    uv run python tools/template/scaffold_verify.py <run dir>...
    uv run python tools/template/scaffold_verify.py --all <root>

A `render` file and a support file must be byte-identical to what was scaffolded. A Python
`adapt` file may differ only inside its recorded seams. An `adapt` file in another language
is printed as `seams not checked`. Nothing is written.

Exit 0 when every checked file holds, 1 when files changed, are missing or are symlinks (all
are named), 2 when something cannot be checked.

Plan: .claude/docs/plans/2027-01-02-scaffold-lock-write-guard.md, step 2.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from scaffold_run import LOCK_NAME, LockedFile, RefusalError, first_symlink, read_lock
from seams import frozen_sha256


class CannotCheckError(Exception):
    """Something could not be checked. Exit 2."""


def _say(message: str) -> None:
    print(f"scaffold_verify: {message}", file=sys.stderr)


def check_file(run: Path, entry: LockedFile) -> str | None:
    """What is wrong with one locked file, or None when it holds."""
    seamed = entry.kind == "adapt" and not entry.support
    python = entry.path.endswith(".py")
    if seamed and python and entry.frozen_sha256 is None:
        raise CannotCheckError(
            f"{run / entry.path}: the lock records no frozen_sha256, so its seams cannot be "
            "checked; scaffold into a new destination"
        )
    if first_symlink(run, entry.path) is not None:
        return "symlinked"
    target = run / entry.path
    if not target.is_file():
        return "missing"
    data = target.read_bytes()
    if seamed and not python:
        print(f"seams not checked: {target}")
        return None
    if hashlib.sha256(data).hexdigest() == entry.sha256:
        return None
    if not seamed:
        return "changed"
    try:
        frozen, _ = frozen_sha256(data, entry.seams)
    except (SyntaxError, ValueError) as exc:
        raise CannotCheckError(f"{target}: cannot be parsed: {exc}") from exc
    return None if frozen == entry.frozen_sha256 else "changed outside its seams"


def check_run(run: Path) -> int:
    """Print every problem of one run and return its exit code."""
    try:
        lock = read_lock(run)
    except (RefusalError, OSError) as exc:
        _say(str(exc))
        return 2
    if lock is None:
        _say(f"{run}: no {LOCK_NAME}; nothing can be checked")
        return 2
    if lock.state != "complete":
        _say(f"{run}: the lock is {lock.state}; finish the scaffold first")
        return 2
    code = 0
    for entry in lock.files:
        try:
            problem = check_file(run, entry)
        except (CannotCheckError, OSError) as exc:
            _say(str(exc))
            code = 2
            continue
        if problem:
            _say(f"{run / entry.path}: {problem}")
            code = code or 1
    if code == 0:
        print(f"scaffold_verify: {run}: ok ({len(lock.files)} files)")
    return code


def _walk_failed(error: OSError) -> None:
    raise error


def find_runs(root: Path) -> list[Path]:
    """Every directory under `root` that holds a lock."""
    if not root.is_dir():
        raise CannotCheckError(f"{root} is not a directory")
    return sorted(
        Path(directory)
        for directory, dirs, names in os.walk(root, onerror=_walk_failed)
        if LOCK_NAME in dirs or LOCK_NAME in names
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check runs against their .scaffold.lock.")
    parser.add_argument("runs", nargs="*", type=Path, metavar="run-dir")
    parser.add_argument("--all", type=Path, metavar="root", help="every run under this directory")
    args = parser.parse_args(argv)
    if bool(args.runs) == (args.all is not None):
        parser.error("give run directories or --all <root>, not both")
    runs = args.runs
    if args.all is not None:
        try:
            runs = find_runs(args.all)
        except (CannotCheckError, OSError) as exc:
            _say(str(exc))
            return 2
        if not runs:
            _say(f"nothing checked: no {LOCK_NAME} under {args.all}")
            return 2
    code = max(check_run(run) for run in runs)
    if args.all is not None:
        print(f"scaffold_verify: checked {len(runs)} run(s) under {args.all}")
    return code


if __name__ == "__main__":
    sys.exit(main())
