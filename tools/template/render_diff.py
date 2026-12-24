#!/usr/bin/env python3
"""Render every profile in RENDER_MATRIX and compare the output with a saved baseline.

What this answers: did a change to the template tooling disturb what the template
renders? It covers the rendered output and nothing else; it says nothing about whether
the validator's own tables are right.

Two subcommands, deliberately separate so a check never compares a tree with a baseline
it has just written:

    uv run python tools/template/render_diff.py --save .render-baseline
    uv run python tools/template/render_diff.py --check .render-baseline

A baseline is one listing per profile (sorted ``path<TAB>sha256`` lines) plus a META
file recording the HEAD commit and whether the tree was dirty when it was saved.
"""

from __future__ import annotations

import argparse
import hashlib
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path

from validate_paths import RENDER_MATRIX, REPO_ROOT

ANSWERS_FILE = ".copier-answers.yml"
META_FILE = "META"
LISTING_SUFFIX = ".listing"
# Copier writes the template commit into the answers file; it changes with every commit
# and with the dirty state, so it is removed before hashing.
_COMMIT_LINE = re.compile(rb"^_commit:.*\n?", re.MULTILINE)
# A rendered project may run `git init` in a task; object files carry timestamps.
_SKIP_DIRS = {".git"}


def slug(label: str) -> str:
    """File-system name for a profile label."""
    return re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-")


def listing_for_tree(root: Path) -> str:
    """Sorted ``path<TAB>sha256`` lines for every file under ``root``."""
    lines: list[str] = []
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if _SKIP_DIRS.intersection(rel.parts):
            continue
        if path.is_symlink():
            data = b"symlink:" + str(path.readlink()).encode()
        elif path.is_file():
            data = path.read_bytes()
            if path.name == ANSWERS_FILE:
                data = _COMMIT_LINE.sub(b"", data)
        else:
            continue
        lines.append(f"{rel.as_posix()}\t{hashlib.sha256(data).hexdigest()}")
    return "\n".join(lines) + "\n"


def render_profile(flags: list[str]) -> str:
    """Render one profile from the working tree into a temp dir; return its listing."""
    with tempfile.TemporaryDirectory(prefix="render_diff_") as dst:
        cmd = [
            "copier",
            "copy",
            "--vcs-ref",
            "HEAD",
            "--overwrite",
            "--defaults",
            "--trust",
            *flags,
            ".",
            dst,
        ]
        result = subprocess.run(cmd, cwd=REPO_ROOT, capture_output=True, text=True)
        if result.returncode != 0:
            tail = (result.stderr or result.stdout)[-600:]
            raise RuntimeError(f"copier exited {result.returncode}: {tail}")
        return listing_for_tree(Path(dst))


def render_all() -> dict[str, str]:
    """Listing per profile label, for every entry in RENDER_MATRIX."""
    if shutil.which("copier") is None:
        raise RuntimeError(
            "copier is not on PATH. Run this through uv "
            "(`uv run python tools/template/render_diff.py ...`) after `uv sync`."
        )
    listings: dict[str, str] = {}
    for combo in RENDER_MATRIX:
        label = combo["label"]
        print(f"rendering: {label}", file=sys.stderr)
        try:
            listings[label] = render_profile(combo["flags"])
        except RuntimeError as exc:
            raise RuntimeError(f"[{label}] {exc}") from exc
    return listings


def tree_meta() -> str:
    """HEAD commit and dirty flag of the template repo, as META file text."""

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=REPO_ROOT, capture_output=True, text=True, check=True
        ).stdout.strip()

    dirty = "yes" if git("status", "--porcelain") else "no"
    return f"head: {git('rev-parse', 'HEAD')}\ndirty: {dirty}\n"


def has_baseline(directory: Path) -> bool:
    return (directory / META_FILE).is_file() and any(directory.glob(f"*{LISTING_SUFFIX}"))


def save(
    directory: Path,
    *,
    force: bool = False,
    render: Callable[[], dict[str, str]] = render_all,
    meta: Callable[[], str] = tree_meta,
) -> int:
    """Write a baseline. Refuses to replace an existing one unless ``force``."""
    # Stricter than has_baseline(): listings whose META is gone are not a baseline to check
    # against, but they are still saved work, and this function deletes them below.
    holds_saved_files = (directory / META_FILE).exists() or any(
        directory.glob(f"*{LISTING_SUFFIX}")
    )
    if holds_saved_files and not force:
        print(
            f"render-diff: {directory} already holds a baseline; not overwriting. "
            "Pass --force to replace it.",
            file=sys.stderr,
        )
        return 2
    listings = render()
    directory.mkdir(parents=True, exist_ok=True)
    for old in directory.glob(f"*{LISTING_SUFFIX}"):
        old.unlink()
    for label, text in listings.items():
        (directory / f"{slug(label)}{LISTING_SUFFIX}").write_text(text)
    (directory / META_FILE).write_text(meta())
    print(f"saved baseline for {len(listings)} profiles to {directory}")
    return 0


def _parse(text: str) -> dict[str, str]:
    entries: dict[str, str] = {}
    for line in text.splitlines():
        path, _, digest = line.rpartition("\t")
        entries[path or line] = digest
    return entries


def diff_listings(saved: str, current: str) -> list[str]:
    """Human-readable lines naming each path that differs; empty when identical."""
    if saved == current:
        return []
    old, new = _parse(saved), _parse(current)
    out = [f"  removed: {p}" for p in sorted(old.keys() - new.keys())]
    out += [f"  added:   {p}" for p in sorted(new.keys() - old.keys())]
    out += [f"  changed: {p}" for p in sorted(old.keys() & new.keys()) if old[p] != new[p]]
    return out or ["  listing text differs (ordering or whitespace)"]


def check(directory: Path, *, render: Callable[[], dict[str, str]] = render_all) -> int:
    """Render again and compare with the baseline. Non-zero on any difference."""
    if not has_baseline(directory):
        print(
            f"render-diff: no baseline in {directory}. Run `make render-baseline` on a "
            "tree you trust first; a check with nothing to compare against cannot pass.",
            file=sys.stderr,
        )
        return 2
    listings = render()
    expected = {f"{slug(label)}{LISTING_SUFFIX}": label for label in listings}
    failures = 0
    for name, label in expected.items():
        path = directory / name
        if not path.is_file():
            print(f"DIFF [{label}] {path}: no saved listing for this profile")
            failures += 1
            continue
        lines = diff_listings(path.read_text(), listings[label])
        if lines:
            print(f"DIFF [{label}] {path}:")
            print("\n".join(lines))
            failures += 1
    for stray in sorted(directory.glob(f"*{LISTING_SUFFIX}")):
        if stray.name not in expected:
            print(f"DIFF {stray}: saved listing matches no profile in RENDER_MATRIX")
            failures += 1
    total = len(expected)
    if failures:
        print(
            f"{total - min(failures, total)}/{total} profiles identical; {failures} difference(s)"
        )
        return 1
    print(f"{total}/{total} profiles identical")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--save", metavar="DIR", type=Path, help="render and store a baseline")
    mode.add_argument("--check", metavar="DIR", type=Path, help="render and compare with DIR")
    parser.add_argument("--force", action="store_true", help="with --save: replace a baseline")
    args = parser.parse_args(argv)
    try:
        if args.save is not None:
            return save(args.save, force=args.force)
        return check(args.check)
    except RuntimeError as exc:
        print(f"render-diff: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
