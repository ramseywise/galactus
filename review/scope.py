"""Review scope as a pure function: which Stage 0 rule decided, and what it chose.

The skill used to state three prose rules whose order made the third unreachable (rule 2
matched every branch). This is the one place the order lives; the skill calls
`review.cli scope` and prints the `rule` that decided.

Order, first match wins:

1. `no-paths`: nothing to inspect, so `full`. A check that cannot see the paths does not
   pick the lighter review (CLAUDE.md contract 6).
2. `sensitive-path`: any path under `.claude/hooks/`, `.claude/settings.json`, or a
   `guards*` file under `template/` forces `full`, on any branch. `.github/workflows/`,
   `pyproject.toml` and `uv.lock` are deliberately not listed (decision 2026-12-26).
   `template/.claude/hooks/` is not covered either; only the root hooks are.
3. `branch-prefix`: `bug/` or `spike/` is `lightweight`.
4. `plan-doc`: a matching plan doc is `full`.
5. `feat-commit`: any `feat` commit is `full`.
6. `default`: `lightweight`.
"""

from __future__ import annotations

from fnmatch import fnmatch

SENSITIVE_PREFIXES = (".claude/hooks/", ".claude/settings.json")
_GUARDS_ROOT = "template/"
_GUARDS_GLOB = "guards*"


def _is_sensitive(path: str) -> bool:
    p = path.removeprefix("./")
    if any(p.startswith(prefix) for prefix in SENSITIVE_PREFIXES):
        return True
    return p.startswith(_GUARDS_ROOT) and fnmatch(p.rsplit("/", 1)[-1], _GUARDS_GLOB)


def review_scope(
    paths: list[str],
    branch: str,
    commit_types: list[str],
    has_plan_doc: bool,
) -> tuple[str, str]:
    """Return `(scope, rule)`; `scope` is `"full"` or `"lightweight"`."""
    if not paths:
        return "full", "no-paths"
    if any(_is_sensitive(p) for p in paths):
        return "full", "sensitive-path"
    if branch.startswith(("bug/", "spike/")):
        return "lightweight", "branch-prefix"
    if has_plan_doc:
        return "full", "plan-doc"
    if "feat" in commit_types:
        return "full", "feat-commit"
    return "lightweight", "default"
