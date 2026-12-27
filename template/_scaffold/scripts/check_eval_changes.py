#!/usr/bin/env python3
"""Fail a PR that changes the eval's yardstick without saying why.

Why this exists (galactus#77 item 7, `agent-eval.md` section 5): a golden set or a
threshold file edited in the same PR as the code it grades turns a regression into a
pass. Nothing in the diff says the yardstick moved. This check makes the author say so.

Rule: a diff that touches a golden file (any path containing `golden`) or an eval
`targets.yaml` fails unless the PR body has a line starting `eval-change:` followed by a
reason. That holds with or without a scoring-code change in the same diff; a
golden-only edit is the commonest silent drift, and a golden edit beside a grader edit
is the dangerous one.

A check that cannot run fails (contract 6): an empty, missing or unreadable changed-file
list exits non-zero, and a missing `PR_BODY` means "no reason given", never "skip".

Not checked yet: that a golden change also bumps a dataset-version marker. The scaffold
has no such marker, so the rule is listed as a gap rather than faked.

Usage: `PR_BODY="$BODY" python3 scripts/check_eval_changes.py CHANGED_FILES_FILE`, where
the file is `git diff --name-only origin/<base>...HEAD`, one path per line.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

REASON_LINE = re.compile(r"^\s*eval-change:\s*\S", re.IGNORECASE | re.MULTILINE)
SCORING_DIRS = frozenset({"graders", "pipelines", "metrics"})


def _is_eval_dir(part: str) -> bool:
    return part.startswith("eval")


def is_golden(path: str) -> bool:
    return "golden" in path.lower()


def is_targets(path: str) -> bool:
    parts = Path(path).parts
    name = parts[-1] if parts else ""
    return name.startswith("targets.yaml") and any(_is_eval_dir(p) for p in parts[:-1])


def is_scoring(path: str) -> bool:
    parts = Path(path).parts
    return any(_is_eval_dir(p) for p in parts) and any(p in SCORING_DIRS for p in parts[:-1])


def check(changed: list[str], pr_body: str) -> list[str]:
    """Return the findings; empty means the diff may proceed."""
    yardstick = [p for p in changed if is_golden(p) or is_targets(p)]
    if not yardstick:
        return []
    if REASON_LINE.search(pr_body):
        return []
    scoring = [p for p in changed if is_scoring(p)]
    findings = [f"{p}: golden/threshold file changed with no `eval-change:` line" for p in yardstick]
    if scoring:
        findings.append(
            "scoring code changed in the same diff ("
            + ", ".join(scoring[:3])
            + "): the yardstick and the thing it measures moved together"
        )
    findings.append("add a PR-body line `eval-change: <why the yardstick moved>`")
    return findings


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("FAIL: usage: check_eval_changes.py CHANGED_FILES_FILE")
        return 1
    try:
        lines = Path(argv[1]).read_text().splitlines()
    except OSError as exc:
        print(f"FAIL: cannot read the changed-file list ({exc}); a check that cannot run fails")
        return 1
    changed = [line.strip() for line in lines if line.strip()]
    if not changed:
        print("FAIL: the changed-file list is empty; a check that cannot run fails")
        return 1
    findings = check(changed, os.environ.get("PR_BODY", ""))
    if findings:
        print("FAIL: the eval yardstick changed without a stated reason:")
        for msg in findings:
            print(f"  {msg}")
        return 1
    print("OK: no golden or threshold change, or the PR states why.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
