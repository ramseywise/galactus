#!/usr/bin/env python3
"""Reuse report: how many Python lines of each run have a template twin (lines only).

Plan: .claude/docs/plans/2026-12-17-scaffold-slice-a-reuse-report.md. No model spend, no
transcripts. The pairing map (`tools/template/reuse_map.yaml`) is a human-reviewed judgment
input: this tool never infers a twin.

Without `--gate` the report is blind: it prints counts, pairs and the pairs to open, and no
reused total, no percentage and no gate verdict. `--gate` needs a review file naming the sha256
of the map and the pairs the reviewer opened; only opened pairs earn credit.

Exit codes: 0 report produced; 1 a gated run is STOP (or an adequacy STOP); 2 input error
(beats 1), an INCOMPLETE gate, or a failed check.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
MAP_REL = "tools/template/reuse_map.yaml"
REVIEW_REL = "tools/template/reuse_map.review.yaml"
RESULTS_REL = "tools/template/reuse_results.json"
VERDICTS = ("adequate as is", "adequate with named seams", "too thin", "subset")
ADEQUACY_HEADING = "### Capability adequacy"
# The 10% rule: a run passes when reused lines are at least 1/REUSE_DIVISOR of its total.
REUSE_DIVISOR = 10


class InputError(Exception):
    """An input error: exit 2 in every mode."""


# --------------------------------------------------------------------------- model


@dataclass
class Entry:
    run: str
    run_path: str
    template_path: str | None  # None means `twin: none`
    capability: str | None
    note: str
    run_file: Path | None = None
    twin_file: Path | None = None
    run_lines: int = 0
    twin_lines: int = 0
    mismatch: bool = False
    twin_id: tuple[int, int] | None = None

    @property
    def is_pair(self) -> bool:
        return self.template_path is not None


DESIGN_ONLY = "no src/ directory (design only)"
NOT_PYTHON = "src/ holds no .py file (declared not_python)"


@dataclass
class RunReport:
    name: str
    has_src: bool
    files: int = 0
    total: int = 0
    entries: list[Entry] = field(default_factory=list)
    unmapped: list[str] = field(default_factory=list)
    skip: str = DESIGN_ONLY  # why a run without counted source is not paired


@dataclass
class Gate:
    state: str  # PASS | STOP | INCOMPLETE
    reused: int = 0
    not_opened: int = 0
    twin_credits: list[tuple[str, int, int]] = field(default_factory=list)  # twin, pairs, credit
    not_applicable: bool = False


def count_lines(path: Path) -> int:
    try:
        return len(path.read_bytes().decode("utf-8").splitlines())
    except UnicodeDecodeError as exc:
        raise InputError(f"cannot read {path} as utf-8: {exc}") from exc


def is_mismatch(a: int, b: int) -> bool:
    hi, lo = max(a, b), min(a, b)
    return hi > 3 * lo


# --------------------------------------------------------------------------- map


def load_map(root: Path) -> tuple[dict[str, Any], str]:
    path = root / MAP_REL
    if not path.is_file():
        raise InputError(f"map file missing: {path}")
    raw = path.read_bytes()
    if not raw:
        raise InputError(f"map file is zero bytes: {path}")
    try:
        data = yaml.safe_load(raw)
    except yaml.YAMLError as exc:
        raise InputError(f"map file unparseable: {path}: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
        raise InputError(f"map file {path}: expected a mapping with an `entries:` list")
    expect = data.get("expect_src", [])
    if not isinstance(expect, list):
        raise InputError(f"map file {path}: `expect_src:` must be a list")
    return data, hashlib.sha256(raw).hexdigest()


def parse_entries(data: dict[str, Any], map_path: str) -> list[Entry]:
    out: list[Entry] = []
    for i, raw in enumerate(data["entries"]):
        where = f"{map_path} entry {i + 1}"
        if not isinstance(raw, dict):
            raise InputError(f"{where}: not a mapping")
        for key in ("run", "run_path"):
            if not isinstance(raw.get(key), str) or not raw[key]:
                raise InputError(f"{where}: missing `{key}`")
        none = str(raw.get("twin", "")).lower() == "none"
        tpl = raw.get("template_path")
        if none and tpl is not None:
            raise InputError(f"{where} ({raw['run_path']}): `twin: none` with a template_path")
        if not none and (not isinstance(tpl, str) or not tpl):
            raise InputError(f"{where} ({raw['run_path']}): needs `template_path` or `twin: none`")
        cap = raw.get("capability")
        if not none and (not isinstance(cap, str) or not cap):
            raise InputError(f"{where} ({raw['run_path']}): a pair needs a `capability`")
        out.append(
            Entry(
                run=raw["run"],
                run_path=raw["run_path"],
                template_path=None if none else tpl,
                capability=cap if isinstance(cap, str) and cap else None,
                note=" ".join(str(raw.get("note", "")).split()),
            )
        )
    return out


def inside(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
    except ValueError:
        return False
    return True


def resolve_entries(root: Path, entries: list[Entry], runs: set[str]) -> None:
    """Path rules. Every breach is an input error; resolution follows symlinks."""
    root_r = root.resolve()
    tpl_root = (root_r / "template").resolve()
    seen: dict[tuple[str, int, int], Entry] = {}
    for e in entries:
        if e.run not in runs:
            continue
        src_root = (root_r / "runs" / "ai" / e.run / "src").resolve()
        ident = f"{e.run}: entry `{e.run_path}`"
        rf = (root_r / e.run_path).resolve()
        if not rf.exists():
            raise InputError(f"{ident}: run_path does not exist")
        if not rf.is_file() or rf.suffix != ".py":
            raise InputError(f"{ident}: run_path is not a .py file")
        if not inside(rf, src_root):
            raise InputError(f"{ident}: run_path is not inside runs/ai/{e.run}/src/")
        st = rf.stat()
        key = (e.run, st.st_dev, st.st_ino)
        if key in seen:
            raise InputError(
                f"{e.run}: duplicate run file: entries `{seen[key].run_path}` and "
                f"`{e.run_path}` are the same file"
            )
        seen[key] = e
        e.run_file = rf
        if e.template_path is not None:
            tf = (root_r / e.template_path).resolve()
            if not tf.exists():
                raise InputError(f"{ident}: template_path `{e.template_path}` does not exist")
            if not tf.is_file() or not inside(tf, tpl_root):
                raise InputError(
                    f"{ident}: template_path `{e.template_path}` is not a file inside template/"
                )
            ts = tf.stat()
            e.twin_file = tf
            e.twin_id = (ts.st_dev, ts.st_ino)
        e.run_lines = count_lines(rf)
        if e.twin_file is not None:
            e.twin_lines = count_lines(e.twin_file)
            e.mismatch = is_mismatch(e.run_lines, e.twin_lines)


def discover_runs(root: Path) -> list[str]:
    base = root / "runs" / "ai"
    if not base.is_dir():
        return []
    return sorted(p.name for p in base.iterdir() if p.is_dir())


def file_id(path: Path) -> tuple[int, int]:
    st = path.stat()
    return (st.st_dev, st.st_ino)


def walk_src(src: Path) -> list[Path]:
    """Every .py under `src/`. A directory that cannot be read, or a symlinked one, is an input
    error: skipping it would shrink the total and could pass the gate falsely."""
    found: list[Path] = []

    def unreadable(exc: OSError) -> None:
        raise InputError(f"cannot read directory {exc.filename}: {exc.strerror}") from exc

    for d, dirs, files in os.walk(src, onerror=unreadable):
        dirs[:] = [x for x in dirs if x != "__pycache__"]
        for x in dirs:
            if (Path(d) / x).is_symlink():
                raise InputError(f"symlinked directory inside src/: {Path(d) / x}")
        for f in files:
            if f.endswith(".py"):
                found.append(Path(d) / f)
    return sorted(found)


def build_reports(
    root: Path, data: dict[str, Any], selected: list[str]
) -> tuple[list[RunReport], list[Entry]]:
    root_r = root.resolve()
    all_entries = parse_entries(data, MAP_REL)
    known = set(discover_runs(root))
    for e in all_entries:
        if e.run not in known:
            raise InputError(
                f"entry `{e.run_path}` names run `{e.run}` which is not under runs/ai/"
            )
    expect = set(data.get("expect_src", []))
    not_python = set(data.get("not_python", []))
    for name in sorted(expect & not_python):
        raise InputError(f"{name}: listed in both expect_src and not_python")
    reports: list[RunReport] = []
    resolve_entries(root, all_entries, set(selected))
    for name in selected:
        src = root_r / "runs" / "ai" / name / "src"
        has_src = src.is_dir()
        if name in not_python:
            # Declared, never inferred: a src/ that holds no Python is outside what this tool
            # counts. One .py file there and the declaration is wrong, so it refuses.
            if not has_src:
                raise InputError(f"{name}: listed in not_python but has no src/ directory")
            if walk_src(src):
                raise InputError(f"{name}: listed in not_python but src/ holds .py files")
            reports.append(RunReport(name=name, has_src=False, skip=NOT_PYTHON))
            continue
        if name in expect and not has_src:
            raise InputError(f"{name}: listed in expect_src but has no src/ directory")
        if has_src and name not in expect:
            raise InputError(f"{name}: has a src/ directory but is not listed in expect_src")
        rep = RunReport(name=name, has_src=has_src)
        if has_src:
            files = walk_src(src)
            rep.files = len(files)
            rep.total = sum(count_lines(f) for f in files)
            rep.entries = [e for e in all_entries if e.run == name]
            mapped = {file_id(e.run_file) for e in rep.entries if e.run_file}
            run_dir = root_r / "runs" / "ai" / name
            rep.unmapped = [
                f.relative_to(run_dir).as_posix() for f in files if file_id(f) not in mapped
            ]
        reports.append(rep)
    return reports, all_entries


# --------------------------------------------------------------------------- arithmetic


def compute_credit(
    rep: RunReport, opened: set[str] | None
) -> tuple[int, list[tuple[str, int, int]]]:
    """Reused lines of a run, and (twin, pair count, credited) for many-to-one twins.

    `opened` None means every pair counts; otherwise only pairs whose run_path is in it.
    """
    sums: dict[tuple[int, int], int] = {}
    count: dict[tuple[int, int], int] = {}
    twin_lines: dict[tuple[int, int], int] = {}
    twin_name: dict[tuple[int, int], str] = {}
    for e in rep.entries:
        if not e.is_pair or e.twin_id is None:
            continue
        count[e.twin_id] = count.get(e.twin_id, 0) + 1
        twin_lines[e.twin_id] = e.twin_lines
        twin_name[e.twin_id] = e.template_path or ""
        credit = 0
        if not e.mismatch and (opened is None or e.run_path in opened):
            credit = min(e.run_lines, e.twin_lines)
        sums[e.twin_id] = sums.get(e.twin_id, 0) + credit
    reused = 0
    multi: list[tuple[str, int, int]] = []
    for tid, s in sums.items():
        credited = min(s, twin_lines[tid])
        reused += credited
        if count[tid] >= 2:
            multi.append((twin_name[tid], count[tid], credited))
    return reused, sorted(multi)


def passes(reused: int, total: int) -> bool:
    return reused * REUSE_DIVISOR >= total


def evaluate_gate(rep: RunReport, opened: set[str]) -> Gate:
    if rep.total == 0:
        return Gate("STOP", not_applicable=True)
    reused, multi = compute_credit(rep, opened)
    if passes(reused, rep.total):
        return Gate("PASS", reused=reused, twin_credits=multi)
    all_reused, _ = compute_credit(rep, None)
    if passes(all_reused, rep.total):
        n = sum(1 for e in rep.entries if e.is_pair and not e.mismatch and e.run_path not in opened)
        return Gate("INCOMPLETE", not_opened=n)
    return Gate("STOP", reused=reused, twin_credits=multi)


def load_review(root: Path, map_sha: str, pair_paths: set[str]) -> set[str]:
    path = root / REVIEW_REL
    if not path.is_file():
        raise InputError(f"review file missing: {path}")
    try:
        data = yaml.safe_load(path.read_bytes())
    except yaml.YAMLError as exc:
        raise InputError(f"review file unparseable: {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise InputError(f"review file {path}: expected a mapping")
    for key in ("map_sha256", "reviewed_by", "date"):
        if data.get(key) in (None, "") or not str(data.get(key)).strip():
            raise InputError(f"review file {path}: missing or empty `{key}`")
    opened = data.get("pairs_opened")
    if not isinstance(opened, list):
        raise InputError(f"review file {path}: `pairs_opened` must be a list (may be empty)")
    if str(data["map_sha256"]).strip() != map_sha:
        raise InputError(
            f"review file {path}: map_sha256 does not match the current map (stale review)"
        )
    for p in opened:
        if p not in pair_paths:
            raise InputError(f"review file {path}: `{p}` is not a pair in the map")
    return set(opened)


# --------------------------------------------------------------------------- results


def results_dict(
    root: Path, map_sha: str, reports: list[RunReport], gates: dict[str, Gate] | None
) -> dict[str, Any]:
    runs: dict[str, Any] = {}
    for rep in reports:
        if not rep.has_src:
            continue
        pairs = {
            e.run_path: {
                "template_path": e.template_path,
                "run_lines": e.run_lines,
                "twin_lines": e.twin_lines,
                "mismatch": e.mismatch,
            }
            for e in rep.entries
            if e.is_pair
        }
        item: dict[str, Any] = {
            "files": rep.files,
            "total": rep.total,
            "pairs": pairs,
            "twin_none": sum(1 for e in rep.entries if not e.is_pair),
            "mismatch": sum(1 for e in rep.entries if e.is_pair and e.mismatch),
        }
        if gates is not None and rep.name in gates:
            g = gates[rep.name]
            item["reused"] = g.reused
            item["gate"] = g.state
        runs[rep.name] = item
    return {
        "map_sha256": map_sha,
        "root_is_repo": root.resolve() == REPO_ROOT,
        "runs": runs,
    }


def flatten(d: Any, prefix: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {}
    if isinstance(d, dict):
        for k, v in d.items():
            out.update(flatten(v, f"{prefix}.{k}" if prefix else str(k)))
    else:
        out[prefix] = d
    return out


# --------------------------------------------------------------------------- output


def pct(reused: int, total: int) -> str:
    tenths = reused * 1000 // total
    return f"{tenths // 10}.{tenths % 10}%"


def print_plain(rep: RunReport, out: list[str]) -> None:
    out.append(f"== {rep.name} ==")
    if not rep.has_src:
        out.append(f"{rep.name}: not paired: {rep.skip}")
        return
    out.append(f"files: {rep.files}")
    out.append(f"src lines: {rep.total}")
    pairs = [e for e in rep.entries if e.is_pair]
    nones = [e for e in rep.entries if not e.is_pair]
    out.append(f"pairs ({len(pairs)}):")
    for e in sorted(pairs, key=lambda x: x.run_path):
        flag = "  MISMATCH" if e.mismatch else ""
        out.append(f"  {e.run_path} {e.run_lines} | {e.template_path} {e.twin_lines}{flag}")
    caps: dict[str, list[int]] = {}
    for e in rep.entries:
        c = e.capability or "(unclassified)"
        row = caps.setdefault(c, [0, 0])
        row[0] += e.run_lines
        row[1] += e.twin_lines
    out.append("per capability (uncredited sums of both files):")
    for c in sorted(caps):
        out.append(f"  {c}: run {caps[c][0]}, template {caps[c][1]}")
    out.append(f"twin: none ({len(nones)}):")
    for e in sorted(nones, key=lambda x: x.run_path):
        out.append(f"  {e.run_path} {e.run_lines}")
    mm = [e for e in pairs if e.mismatch]
    out.append(f"mismatch ({len(mm)}):")
    for e in sorted(mm, key=lambda x: x.run_path):
        out.append(f"  {e.run_path} {e.run_lines} vs {e.template_path} {e.twin_lines}")
    twins: dict[str, int] = {}
    for e in pairs:
        twins[e.template_path or ""] = twins.get(e.template_path or "", 0) + 1
    many = {t: n for t, n in twins.items() if n >= 2}
    out.append(f"many-to-one twins ({len(many)}):")
    for t in sorted(many):
        out.append(f"  {t}: {many[t]} pairs")
    openable = sorted(
        (e for e in pairs if not e.mismatch),
        key=lambda x: (-min(x.run_lines, x.twin_lines), x.run_path),
    )
    out.append("open these pairs:")
    for e in openable:
        out.append(
            f"  {e.run_path} | {e.template_path} | min {min(e.run_lines, e.twin_lines)} | {e.note}"
        )


def print_gate(rep: RunReport, g: Gate, out: list[str]) -> None:
    out.append(f"== {rep.name} ==")
    if g.not_applicable:
        out.append("ratio: not applicable: no source lines")
        out.append("gate: STOP")
        return
    if g.state == "INCOMPLETE":
        out.append(f"gate: INCOMPLETE: {g.not_opened} pairs not opened")
        return
    out.append(f"reused: {g.reused} of {rep.total}")
    out.append(f"ratio: {pct(g.reused, rep.total)}")
    for twin, n, credit in g.twin_credits:
        out.append(f"many-to-one twin {twin}: {n} pairs, credited {credit}")
    out.append(f"gate: {g.state}")


# --------------------------------------------------------------------------- adequacy


def read_adequacy_table(doc: Path) -> tuple[list[tuple[str, str, str]], str | None]:
    if not doc.is_file():
        raise InputError(f"adequacy doc missing: {doc}")
    lines = doc.read_text(encoding="utf-8").splitlines()
    try:
        start = next(
            i
            for i, ln in enumerate(lines)
            if ln.strip() == ADEQUACY_HEADING and ln.startswith("###")
        )
    except StopIteration:
        raise InputError(f"adequacy: heading `{ADEQUACY_HEADING}` absent in {doc}") from None
    end = len(lines)
    for i in range(start + 1, len(lines)):
        if lines[i].startswith("#"):
            end = i
            break
    body = lines[start + 1 : end]
    tbl_start = next((i for i, ln in enumerate(body) if ln.lstrip().startswith("|")), None)
    if tbl_start is None:
        raise InputError("adequacy: no pipe table under the heading")
    tbl_end = tbl_start
    while tbl_end < len(body) and body[tbl_end].lstrip().startswith("|"):
        tbl_end += 1
    table = body[tbl_start:tbl_end]
    rows: list[tuple[str, str, str]] = []
    for ln in table[2:]:  # header, separator
        cells = [c.strip() for c in ln.strip().strip("|").split("|")]
        if len(cells) < 3:
            raise InputError(f"adequacy: malformed row: {ln}")
        rows.append((cells[0], cells[1], "|".join(cells[2:]).strip()))
    signed = None
    for ln in body[tbl_end:]:
        if ln.strip():
            signed = ln.strip()
            break
    return rows, signed


def check_adequacy(doc: Path, caps: list[str], results: dict[str, Any], src_runs: list[str]) -> int:
    if not caps:
        raise InputError("adequacy: --capabilities is empty")
    rows, signed = read_adequacy_table(doc)
    if not rows:
        raise InputError("adequacy: table has a header and zero rows")
    seen: set[str] = set()
    for cap, verdict, _ in rows:
        if cap in seen:
            raise InputError(f"adequacy: duplicate row for capability `{cap}`")
        seen.add(cap)
        if cap not in caps:
            raise InputError(
                f"adequacy: row names capability `{cap}` which is not in --capabilities"
            )
        if verdict not in VERDICTS:
            raise InputError(
                f"adequacy: row `{cap}` has verdict `{verdict}`, not one of {', '.join(VERDICTS)}"
            )
    for cap in caps:
        if cap not in seen:
            raise InputError(f"adequacy: capability `{cap}` has no row")
    if signed is None or not re.fullmatch(r"Signed off: \S.*, \d{4}-\d{2}-\d{2}", signed):
        raise InputError(
            "adequacy: missing or malformed `Signed off: <name>, <YYYY-MM-DD>` line under the table"
        )
    runs = results.get("runs", {})
    if not runs:
        raise InputError("adequacy: results file records no runs")
    for name in src_runs:
        if name not in runs:
            raise InputError(
                f"adequacy: results file has no entry for run `{name}` (it has a src/)"
            )
    for name, item in runs.items():
        if "gate" not in item:
            raise InputError(f"adequacy: results file has no gate for run `{name}`")
    counts = {v: sum(1 for _, vv, _ in rows if vv == v) for v in VERDICTS}
    for v in VERDICTS:
        print(f"{v}: {counts[v]}")
    code = 0
    if counts["too thin"] * 2 > len(rows):
        print("adequacy: STOP")
        code = 1
    for name in sorted(runs):
        if runs[name]["gate"] == "STOP":
            print(f"adequacy: gate STOP: {name}")
            code = 1
    return code


# --------------------------------------------------------------------------- main


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--root", default=None, help="tree to read (default: this repo)")
    ap.add_argument("--all", action="store_true", help="every run under runs/ai/ (the default)")
    ap.add_argument("--run", action="append", default=None, help="one run by name")
    ap.add_argument("--gate", action="store_true")
    ap.add_argument("--write-results", action="store_true")
    ap.add_argument("--check-results", action="store_true")
    ap.add_argument("--capabilities", action="store_true")
    ap.add_argument("--check-adequacy", metavar="DOC", default=None)
    args = ap.parse_args(argv)

    root = Path(args.root).resolve() if args.root else REPO_ROOT
    first: list[str] = []
    if root != REPO_ROOT:
        first.append(f"root: {root} (not this repo)")
    for ln in first:
        print(ln)
    try:
        return run(args, root)
    except InputError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


def run(args: argparse.Namespace, root: Path) -> int:
    if args.all and args.run:
        raise InputError("`--all` cannot be combined with `--run`")
    if args.run:
        bad = [
            flag
            for flag, on in (
                ("--write-results", args.write_results),
                ("--check-results", args.check_results),
                ("--check-adequacy", args.check_adequacy is not None),
            )
            if on
        ]
        if bad:
            raise InputError(
                f"`--run` cannot be combined with {', '.join(bad)}: they read the whole tree"
            )
    data, map_sha = load_map(root)
    if args.capabilities:
        entries = parse_entries(data, MAP_REL)
        for c in sorted({e.capability for e in entries if e.capability}):
            print(c)
        return 0

    known = discover_runs(root)
    selected = args.run if args.run else known
    for r in selected:
        if r not in known:
            raise InputError(f"run `{r}` is not under runs/ai/")
    reports, all_entries = build_reports(root, data, selected)

    unmapped = False
    for rep in reports:
        for f in rep.unmapped:
            print(f"{rep.name}: unmapped: {f}")
            unmapped = True
    if unmapped:
        raise InputError("unmapped files: map them, or mark `twin: none`")

    gates: dict[str, Gate] | None = None

    def gated() -> dict[str, Gate]:
        pair_paths = {e.run_path for e in all_entries if e.is_pair}
        opened = load_review(root, map_sha, pair_paths)
        return {r.name: evaluate_gate(r, opened) for r in reports if r.has_src}

    if args.check_results or args.check_adequacy is not None:
        rpath = root / RESULTS_REL
        if not rpath.is_file():
            raise InputError(f"results file missing: {rpath}")
        try:
            stored = json.loads(rpath.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise InputError(f"results file unparseable: {rpath}: {exc}") from exc
        if not isinstance(stored, dict):
            raise InputError(f"results file {rpath}: expected an object")
        has_gate = any("gate" in v for v in stored.get("runs", {}).values() if isinstance(v, dict))
        if has_gate:
            gates = gated()
            if any(g.state == "INCOMPLETE" for g in gates.values()):
                raise InputError(
                    "results file records a gate but the review leaves the gate INCOMPLETE"
                )
        fresh = results_dict(root, map_sha, reports, gates)
        a, b = flatten(stored), flatten(fresh)
        diff = sorted(k for k in set(a) | set(b) if a.get(k, "<absent>") != b.get(k, "<absent>"))
        if diff:
            raise InputError("results differ from the tree: " + ", ".join(diff))
        if args.check_results:
            print("results: ok")
            return 0
        entries = parse_entries(data, MAP_REL)
        caps = sorted({e.capability for e in entries if e.capability})
        src_runs = [r.name for r in reports if r.has_src]
        return check_adequacy(Path(args.check_adequacy), caps, stored, src_runs)

    out: list[str] = []
    exit_code = 0
    if args.gate:
        gates = gated()
        for rep in reports:
            if not rep.has_src:
                out.append(f"== {rep.name} ==")
                out.append(f"{rep.name}: not paired: {rep.skip}")
                continue
            print_gate(rep, gates[rep.name], out)
        if any(g.state == "INCOMPLETE" for g in gates.values()):
            exit_code = 2
        elif any(g.state == "STOP" for g in gates.values()):
            exit_code = 1
    else:
        for rep in reports:
            print_plain(rep, out)
    print("\n".join(out))

    if args.write_results and exit_code != 2:
        res = results_dict(root, map_sha, reports, gates)
        (root / RESULTS_REL).write_text(
            json.dumps(res, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
