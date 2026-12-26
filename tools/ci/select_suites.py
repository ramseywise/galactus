"""Pick which pytest suites the CI `test` job can skip for a pull request.

Reads the PR's changed paths (one per line) and decides two things:

- which `runs/<track>/<name>/` test folders in `testpaths` are untouched and can be
  passed to pytest as `--ignore`;
- whether the slow capability-render step is needed at all.

Fails toward running more, never less. An unreadable or empty change list, or a
change to anything every run depends on (the scaffold's `core`/`ml`/`experiments`
packages on pytest's pythonpath, `runs/_shared`, the lockfile, pytest config or this
workflow), skips nothing. Only `runs/` suites are ever skipped: the template,
`review/`, hooks and docs suites read files across the repo and always run.

Usage (CI):  python tools/ci/select_suites.py changed.txt ignores.txt
Prints `render=true|false` for $GITHUB_OUTPUT and writes the paths to ignore, one
per line, to the second argument.
"""

from __future__ import annotations

import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

# A change under any of these can break any run's tests.
SHARED_PREFIXES = (
    "template/_scaffold/{{ py_project_root }}/",  # core, ml, experiments are imported by runs
    "runs/_shared/",
    "tools/ci/",
    ".github/workflows/ci.yml",
)
SHARED_FILES = ("pyproject.toml", "uv.lock", "conftest.py")

# The capability renders read the template, the canon it symlinks into, and their own tests.
RENDER_PREFIXES = (
    "template/",
    ".claude/",
    "tools/template/",
    "tools/ci/",
    ".github/workflows/ci.yml",
)


def run_suites(testpaths: list[str]) -> dict[str, str]:
    """Map each run-owned testpath to the run folder whose changes trigger it."""
    suites: dict[str, str] = {}
    for tp in testpaths:
        parts = tp.split("/")
        if parts[0] != "runs" or len(parts) < 3 or parts[1] == "_shared":
            continue
        suites[tp] = "/".join(parts[:3]) + "/"
    return suites


def select(changed: list[str], testpaths: list[str]) -> tuple[list[str], bool]:
    """Return (testpaths to ignore, whether the render step must run)."""
    changed = [c.strip() for c in changed if c.strip()]
    if not changed:
        return [], True
    if any(c in SHARED_FILES or c.startswith(SHARED_PREFIXES) for c in changed):
        ignores: list[str] = []
    else:
        ignores = [
            tp
            for tp, run in run_suites(testpaths).items()
            if not any(c.startswith(run) for c in changed)
        ]
    render = any(c in SHARED_FILES or c.startswith(RENDER_PREFIXES) for c in changed)
    return ignores, render


def testpaths_from_pyproject(path: Path = ROOT / "pyproject.toml") -> list[str]:
    data = tomllib.loads(path.read_text())
    return list(data["tool"]["pytest"]["ini_options"]["testpaths"])


def main(argv: list[str]) -> int:
    changed_file, ignores_file = Path(argv[1]), Path(argv[2])
    try:
        changed = changed_file.read_text().splitlines()
    except OSError:
        changed = []  # no change list: run everything
    ignores, render = select(changed, testpaths_from_pyproject())
    ignores_file.write_text("".join(f"{p}\n" for p in ignores))
    print(f"render={'true' if render else 'false'}")
    for p in ignores:
        print(f"skip: {p}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
