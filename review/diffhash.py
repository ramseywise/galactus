"""A hash of the working-tree diff a review looked at.

`diff_hash(repo)` is sha256 over `git diff HEAD` plus, for every untracked non-ignored
file in sorted order, its path and the sha256 of its contents. Names alone would miss an
edit to a new file made after the review. The review records it as `Reviewed-diff:` in the
plan doc's `## Review` body; the Stop hook recomputes it and warns (never blocks) when it
differs.

Plan docs live under `.claude/docs/`, which is git-ignored, so they are in neither part.
"""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path


def _git(repo: Path, *args: str) -> bytes:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True).stdout


def diff_hash(repo: str | Path = ".") -> str:
    repo = Path(repo)
    h = hashlib.sha256()
    h.update(_git(repo, "diff", "HEAD"))
    untracked = _git(repo, "ls-files", "-o", "--exclude-standard", "-z").split(b"\0")
    for raw in sorted(p for p in untracked if p):
        path = raw.decode("utf-8", "surrogateescape")
        try:
            content = hashlib.sha256((repo / path).read_bytes()).hexdigest()
        except OSError:
            content = "unreadable"
        h.update(b"\0untracked\0" + raw + b"\0" + content.encode())
    return h.hexdigest()
