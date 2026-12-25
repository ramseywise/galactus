#!/usr/bin/env python3
"""Checker and printer for `template/coverage.yaml`.

Plan: .claude/docs/plans/2026-12-25-template-coverage-file.md (Slice 0 of the template
course-coverage epic). The file says which librarian course notes the template, this repo or a
run really shows in code, and which priority gaps are open. This module keeps that true:

    uv run python tools/template/coverage_file.py          # print the table, exit 1 on a violation

Row shape (all paths repo-root-relative):

    - note: ai-engineering/03-harness-engineering/04-execution-boundaries
      status: partial              # implemented | used | partial | lacking
      evidence:                    # not allowed on `lacking`
        - {path: template/.../guards.py.jinja, symbol: guard_turn, where: template}
        # `pattern:` (a regex) replaces `symbol:` for an assignment or a re-export
      used_by: template/.../caller.py.jinja   # required for `used`; must mention the symbol
      used_pattern: "regex"                   # a `used` row whose symbol is under 6 characters
      run: runs/ai/order-voice                # optional, must exist (unchecked here if its run root is absent)
      note_text: "what the code does today"   # required for `partial`
      slice: A2                               # required for `lacking`
      absent: [{glob: "template/**/*.py.jinja", pattern: 'interrupt\\('}]   # required for `lacking`

Rules (each its own function, each with its own failing test):

    R1 schema   R2 path and prefix   R3 symbol   R4 caller   R5 lacking   R6 partial

`load` and `check` never raise: a malformed file or row comes back as an R1 message. Checks are
text matches, not `ast` or rendering, because most evidence files are `.jinja`. Known limit: a
symbol or a caller mentioned only in a comment, or inside a Jinja branch that never renders,
passes.

A `where: run` item, a `used_by` or a `run:` whose run root (first three path segments, e.g.
`runs/ai/order-voice`) is absent from the checkout is not checked; the row is reported as
`unchecked here` (see `unchecked_here`), once per such field. Runs that are git-ignored are not in a clone.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_FILE = REPO_ROOT / "template" / "coverage.yaml"

STATUSES = ("implemented", "used", "partial", "lacking")
WHERES = ("template", "repo", "run")
SLICES = frozenset(
    [f"A{i}" for i in range(1, 10)]
    + [f"M{i}" for i in range(1, 7)]
    + ["E1"]
    + [f"R{i}" for i in range(1, 5)]
    + [f"D{i}" for i in range(1, 4)]
    + ["X1", "N1", "N4", "N5"]
)
SKIP_DIRS = frozenset({"__pycache__", ".venv", "node_modules", ".git"})
MAX_BYTES = 1_000_000
MIN_USED_SYMBOL = 6
TEST_DIRS = frozenset({"tests", "test"})
SYMBOL = r"\b(?:async\s+def|def|class|function|const|interface|type)\s+{}\b"

Row = dict[str, Any]


# --- helpers -------------------------------------------------------------------------------


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="ignore")


def _evidence(row: Row) -> list[Any]:
    ev = row.get("evidence")
    return ev if isinstance(ev, list) else []


def _items(row: Row) -> list[Row]:
    """Evidence items that are mappings with a string path (R1 reports the others)."""
    return [e for e in _evidence(row) if isinstance(e, dict) and isinstance(e.get("path"), str)]


def _run_root(path: str) -> str:
    return "/".join(Path(path).parts[:3])


def _run_missing(path: str, root: Path) -> bool:
    """True when `path` sits in a `runs/<kind>/<name>` run that is not in this checkout."""
    parts = Path(path).parts
    return len(parts) >= 3 and parts[0] == "runs" and not (root / _run_root(path)).exists()


def _item_unchecked(item: Row, root: Path) -> bool:
    return item.get("where") == "run" and _run_missing(item["path"], root)


def _compile(pattern: Any) -> re.Pattern[str] | None:
    try:
        return re.compile(pattern)
    except (re.error, TypeError):
        return None


def _symbol_regex(item: Row) -> re.Pattern[str] | None:
    if isinstance(item.get("symbol"), str) and item["symbol"]:
        return _compile(SYMBOL.format(re.escape(item["symbol"])))
    if isinstance(item.get("pattern"), str):
        return _compile(item["pattern"])
    return None


def _glob_files(root: Path, pattern: str) -> list[Path]:
    out = []
    for p in root.glob(pattern):
        rel = p.relative_to(root)
        if any(part in SKIP_DIRS for part in rel.parts) or not p.is_file():
            continue
        try:
            if p.stat().st_size > MAX_BYTES:
                continue
        except OSError:
            continue
        out.append(p)
    return out


def _label(row: Row) -> str:
    return str(row.get("note", "<no note>"))


# --- load ----------------------------------------------------------------------------------


def load(path: Path) -> tuple[list[Row], list[str]]:
    """Read the YAML. Returns `(rows, messages)`; a malformed file or row is an R1 message."""
    path = Path(path)
    if not path.is_file():
        return [], [f"R1 file: {path} does not exist"]
    try:
        data = yaml.safe_load(_read(path))
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f" (line {mark.line + 1})" if mark is not None else ""
        return [], [f"R1 file: YAML syntax error{where}: {exc}".splitlines()[0]]
    if data is None:
        return [], ["R1 file: empty file"]
    if not isinstance(data, dict) or not isinstance(data.get("rows"), list):
        return [], ["R1 file: top level must be a mapping with a `rows` list"]
    rows: list[Row] = []
    messages: list[str] = []
    for i, row in enumerate(data["rows"]):
        if not isinstance(row, dict):
            messages.append(f"R1 row {i}: not a mapping")
        elif not isinstance(row.get("note"), str) or not row["note"]:
            messages.append(f"R1 row {i}: missing `note`")
        elif row.get("status") not in STATUSES:
            messages.append(
                f"R1 {row['note']}: `status` must be one of {', '.join(STATUSES)}, "
                f"got {row.get('status')!r}"
            )
        else:
            rows.append(row)
    return rows, messages


# --- rules ---------------------------------------------------------------------------------


def check_schema(row: Row, root: Path) -> list[str]:
    """R1: keys per status, `where`, slice set, regexes compile, `used` symbol length."""
    n, status, out = _label(row), row.get("status"), []
    ev = _evidence(row)
    if status == "lacking":
        if ev:
            out.append(f"R1 {n}: a `lacking` row must not carry evidence")
        if row.get("slice") not in SLICES:
            out.append(f"R1 {n}: `slice` {row.get('slice')!r} is not in the allowed set")
    else:
        if not ev:
            out.append(f"R1 {n}: `{status}` needs a non-empty `evidence` list")
        if row.get("slice") is not None:
            out.append(f"R1 {n}: `slice` belongs on `lacking` rows only")
    for i, item in enumerate(ev):
        if not isinstance(item, dict) or not isinstance(item.get("path"), str):
            out.append(f"R1 {n}: evidence[{i}] needs a `path` string")
            continue
        p = item["path"]
        if Path(p).is_absolute() or ".." in Path(p).parts:
            out.append(f"R1 {n}: evidence[{i}] path must be repo-root-relative: {p}")
        if item.get("where") not in WHERES:
            out.append(f"R1 {n}: evidence[{i}] `where` must be one of {', '.join(WHERES)}")
        if not item.get("symbol") and not item.get("pattern"):
            out.append(f"R1 {n}: evidence[{i}] needs `symbol` or `pattern`")
        if item.get("pattern") is not None and _compile(item["pattern"]) is None:
            out.append(f"R1 {n}: evidence[{i}] `pattern` is not a valid regex")
    if status == "used":
        if row.get("used_pattern") is not None and _compile(row["used_pattern"]) is None:
            out.append(f"R1 {n}: `used_pattern` is not a valid regex")
        items = _items(row)
        first = items[0] if items else {}
        sym = first.get("symbol") or ""
        if not row.get("used_pattern") and len(sym) < MIN_USED_SYMBOL:
            out.append(
                f"R1 {n}: a `used` row needs a symbol of at least {MIN_USED_SYMBOL} "
                "characters, or `used_pattern`"
            )
    return out


def check_paths(row: Row, root: Path) -> list[str]:
    """R2: each evidence path exists and obeys the `where` prefix rule; `run` exists."""
    n, out = _label(row), []
    for item in _items(row):
        p, where = item["path"], item.get("where")
        has_prefix = Path(p).parts[:1] == ("template",)
        if where == "template" and not has_prefix:
            out.append(f"R2 {n}: `where: template` path must start with template/: {p}")
        elif where in ("repo", "run") and has_prefix:
            out.append(f"R2 {n}: `where: {where}` path must not start with template/: {p}")
        if _item_unchecked(item, root):
            continue
        if not (root / p).is_file():
            out.append(f"R2 {n}: evidence path does not exist: {p}")
    run = row.get("run")
    if run is not None:
        if not isinstance(run, str):
            out.append(f"R2 {n}: `run` must be a path string")
        elif not _run_missing(run, root) and not (root / run).exists():
            out.append(f"R2 {n}: `run` path does not exist: {run}")
    return out


def check_symbol(row: Row, root: Path) -> list[str]:
    """R3: the evidence file defines the symbol (or matches `pattern`)."""
    n, out = _label(row), []
    for item in _items(row):
        f = root / item["path"]
        if _item_unchecked(item, root) or not f.is_file():
            continue  # a missing file is R2's message
        rx = _symbol_regex(item)
        if rx is None:
            continue  # R1 reports it
        if not rx.search(_read(f)):
            what = item.get("symbol") or item.get("pattern")
            out.append(f"R3 {n}: {what!r} not defined in {item['path']}")
    return out


def check_caller(row: Row, root: Path) -> list[str]:
    """R4: a `used` row names a `used_by` file that mentions the symbol."""
    if row.get("status") != "used":
        return []
    n = _label(row)
    by = row.get("used_by")
    if not isinstance(by, str) or not by:
        return [f"R4 {n}: a `used` row needs `used_by`"]
    items = _items(row)
    if not items:
        return []  # R1 reports it
    if by in {i["path"] for i in items}:
        return [f"R4 {n}: `used_by` is the evidence file itself: {by}"]
    if TEST_DIRS & set(Path(by).parts[:-1]):
        return [f"R4 {n}: `used_by` is under a tests directory: {by}"]
    if _run_missing(by, root):
        return []
    if not (root / by).is_file():
        return [f"R4 {n}: `used_by` file does not exist: {by}"]
    first = items[0]
    used_pattern = row.get("used_pattern")
    if used_pattern:
        rx = _compile(used_pattern)
        needle = used_pattern
    else:
        sym = first.get("symbol") or ""
        rx = _compile(rf"\b{re.escape(sym)}\b") if sym else None
        needle = sym
    if rx is None:
        return []  # R1 reports it
    if not rx.search(_read(root / by)):
        return [f"R4 {n}: `used_by` {by} does not mention {needle!r}"]
    return []


def check_lacking(row: Row, root: Path) -> list[str]:
    """R5: a `lacking` row has probes; each glob matches files and none contain the pattern."""
    if row.get("status") != "lacking":
        return []
    n, out = _label(row), []
    probes = row.get("absent")
    if not isinstance(probes, list) or not probes:
        return [f"R5 {n}: a `lacking` row needs a non-empty `absent` list"]
    for i, probe in enumerate(probes):
        if (
            not isinstance(probe, dict)
            or not isinstance(probe.get("glob"), str)
            or not isinstance(probe.get("pattern"), str)
        ):
            out.append(f"R5 {n}: absent[{i}] needs `glob` and `pattern` strings")
            continue
        glob, rx = probe["glob"], _compile(probe["pattern"])
        if rx is None:
            out.append(f"R5 {n}: absent[{i}] `pattern` is not a valid regex")
            continue
        if Path(glob).is_absolute() or ".." in Path(glob).parts:
            out.append(f"R5 {n}: absent[{i}] glob must be repo-root-relative: {glob}")
            continue
        files = _glob_files(root, glob)
        if not files:
            out.append(f"R5 {n}: absent[{i}] glob matches no file: {glob}")
            continue
        hits = [str(f.relative_to(root)) for f in files if rx.search(_read(f))]
        if hits:
            out.append(
                f"R5 {n}: marked lacking but {probe['pattern']!r} is present in {hits[0]}"
                + (f" (+{len(hits) - 1} more)" if len(hits) > 1 else "")
            )
    return out


def check_partial(row: Row, root: Path) -> list[str]:
    """R6: a `partial` row says what is missing."""
    if row.get("status") == "partial" and not (
        isinstance(row.get("note_text"), str) and row["note_text"].strip()
    ):
        return [f"R6 {_label(row)}: a `partial` row needs `note_text`"]
    return []


RULES = (check_schema, check_paths, check_symbol, check_caller, check_lacking, check_partial)


def check(rows: list[Row], root: Path) -> list[str]:
    """Violations of R1-R6, one message each, naming the row's `note`. Never raises."""
    root = Path(root)
    out: list[str] = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            out.append("R1 row: not a mapping")
            continue
        n = _label(row)
        if n in seen:
            out.append(f"R1 {n}: duplicate `note`")
        seen.add(n)
        for rule in RULES:
            try:
                out.extend(rule(row, root))
            except Exception as exc:  # noqa: BLE001 - a rule must never take the checker down
                out.append(f"R1 {n}: {rule.__name__} failed: {type(exc).__name__}: {exc}")
    return out


def _unchecked_fields(row: Row, root: Path) -> list[str]:
    """Which of a row's fields point into a run that is absent here: evidence, used_by, run."""
    out = []
    if any(_item_unchecked(i, root) for i in _items(row)):
        out.append("evidence")
    for field in ("used_by", "run"):
        value = row.get(field)
        if isinstance(value, str) and value and _run_missing(value, root):
            out.append(field)
    return out


def unchecked_here(rows: list[Row], root: Path) -> list[str]:
    """Messages for rows with an evidence item, `used_by` or `run` in a run absent from here.

    An evidence item gives the bare note; `used_by` and `run` each give `<note>: <field> ...`.
    None of these is a violation: the check could not run, and says so.
    """
    root = Path(root)
    out: list[str] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        for field in _unchecked_fields(row, root):
            if field == "evidence":
                out.append(_label(row))
            else:
                out.append(f"{_label(row)}: `{field}` {row[field]} is under an absent run root")
    return out


# --- printer -------------------------------------------------------------------------------

_LANG = {
    ".py": "python",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".yaml": "yaml",
    ".yml": "yaml",
}


def _lang(path: str) -> str:
    p = Path(path)
    if p.suffix == ".jinja":
        p = p.with_suffix("")
    return _LANG.get(p.suffix, p.suffix.lstrip(".") or "?")


def render_table(rows: list[Row], root: Path | None = None) -> str:
    """One block per module (first two note segments), then a count per status."""
    modules: dict[str, list[Row]] = {}
    for row in rows:
        parts = _label(row).split("/")
        modules.setdefault("/".join(parts[:2]), []).append(row)
    lines: list[str] = []
    for module in sorted(modules):
        lines.append(module)
        for row in modules[module]:
            title = _label(row).split("/")[-1]
            status = row["status"]
            if status == "lacking":
                detail = f"slice {row.get('slice', '?')}"
            else:
                items = _items(row)
                langs = ",".join(dict.fromkeys(_lang(i["path"]) for i in items))
                detail = f"{items[0]['path']} [{langs}]" if items else "(no evidence)"
            tail = "  (unchecked here)" if root is not None and _unchecked_fields(row, root) else ""
            lines.append(f"  {status:<11} {title}  {detail}{tail}")
        lines.append("")
    counts = {s: sum(1 for r in rows if r["status"] == s) for s in STATUSES}
    lines.append("  ".join(f"{s}: {c}" for s, c in counts.items()) + f"  total: {len(rows)}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--file", type=Path, default=DEFAULT_FILE)
    ap.add_argument("--root", type=Path, default=REPO_ROOT)
    args = ap.parse_args(argv)
    rows, messages = load(args.file)
    messages = messages + check(rows, args.root)
    print(render_table(rows, args.root))
    skipped = unchecked_here(rows, args.root)
    print(f"unchecked here: {len(skipped)}")
    for m in messages:
        print(m, file=sys.stderr)
    return 1 if messages else 0


if __name__ == "__main__":
    sys.exit(main())
