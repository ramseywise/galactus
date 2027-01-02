"""Tests for tools/template/reuse_report.py. Fixture values are copied from the plan
(.claude/docs/plans/2026-12-17-scaffold-slice-a-reuse-report.md); each runs the tool as a
subprocess against a temp --root tree."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

TOOL = Path(__file__).resolve().parents[3] / "tools" / "template" / "reuse_report.py"
MAP = "tools/template/reuse_map.yaml"
REVIEW = "tools/template/reuse_map.review.yaml"
RESULTS = "tools/template/reuse_results.json"


def body(n: int) -> str:
    return "x = 1\n" * n


class Tree:
    """A temp --root. Entries are (run, name, lines_or_text, twin_key or None, capability)."""

    def __init__(self, root: Path):
        self.root = root
        self.entries: list[dict] = []
        self.expect: list[str] = []
        (root / "tools" / "template").mkdir(parents=True)
        (root / "template").mkdir()

    def run_dir(self, run: str) -> Path:
        d = self.root / "runs" / "ai" / run
        d.mkdir(parents=True, exist_ok=True)
        return d

    def design_only(self, run: str) -> None:
        self.run_dir(run)

    def write_src(self, run: str, name: str, content) -> str:
        p = self.run_dir(run) / "src" / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content if isinstance(content, str) else body(content))
        return p.relative_to(self.root).as_posix()

    def write_twin(self, key: str, content) -> str:
        p = self.root / "template" / f"{key}.py"
        p.parent.mkdir(parents=True, exist_ok=True)
        if not p.exists():
            p.write_text(content if isinstance(content, str) else body(content))
        return p.relative_to(self.root).as_posix()

    def add(self, run, name, lines, twin=None, twin_lines=None, cap="cap", write=True):
        """Add a run file (and its twin file when `twin` is a key)."""
        if run not in self.expect:
            self.expect.append(run)
        rp = self.write_src(run, name, lines) if write else f"runs/ai/{run}/src/{name}"
        e: dict = {"run": run, "run_path": rp, "capability": cap}
        if twin is None:
            e["twin"] = "none"
        else:
            e["template_path"] = self.write_twin(twin, twin_lines)
            e["note"] = "what the run does that the template does not"
        self.entries.append(e)
        return e

    def write_map(self, expect=None, not_python=None) -> None:
        import yaml

        data = {"expect_src": self.expect if expect is None else expect, "entries": self.entries}
        if not_python is not None:
            data["not_python"] = not_python
        (self.root / MAP).write_text(yaml.safe_dump(data))

    def sha(self) -> str:
        return hashlib.sha256((self.root / MAP).read_bytes()).hexdigest()

    def write_review(self, opened="all", **over) -> None:
        import yaml

        if opened == "all":
            opened = [e["run_path"] for e in self.entries if "template_path" in e]
        data = {
            "map_sha256": self.sha(),
            "reviewed_by": "tester",
            "date": "2026-12-17",
            "pairs_opened": opened,
        }
        data.update(over)
        data = {k: v for k, v in data.items() if v is not None}
        (self.root / REVIEW).write_text(yaml.safe_dump(data))

    def tool(self, *args: str, cwd=None):
        return subprocess.run(
            [sys.executable, str(TOOL), "--root", str(self.root), *args],
            capture_output=True,
            text=True,
            cwd=cwd,
        )


@pytest.fixture
def tree(tmp_path) -> Tree:
    return Tree(tmp_path / "root")


def f1(t: Tree) -> Tree:
    t.add("r1", "a.py", 100, "ta", 40)
    t.add("r1", "b.py", 50)
    t.add("r1", "c.py", 30, "tc", 30)
    t.write_map()
    return t


def single(t: Tree, run_lines, twin_lines, extra=()):
    """One pair (a) plus optional extra (name, lines) twin-none files."""
    t.add("r1", "a.py", run_lines, "ta", twin_lines)
    for name, n in extra:
        t.add("r1", name, n)
    t.write_map()
    return t


def gate(t: Tree, *args, opened="all"):
    t.write_review(opened=opened)
    return t.tool("--all", "--gate", *args)


def has_none_of(out: str) -> bool:
    return not any(w in out for w in ("gate:", "reused", "ratio"))


# ----------------------------------------------------------------------------- F1 to F7


def test_f1_plain_and_gate(tree):
    f1(tree)
    p = tree.tool("--all")
    assert p.returncode == 0
    for s in ("src lines: 180", "pairs (2)", "twin: none (1)", "mismatch (0)"):
        assert s in p.stdout
    assert has_none_of(p.stdout)
    g = gate(tree)
    assert g.returncode == 0
    assert "reused: 70 of 180" in g.stdout and "gate: PASS" in g.stdout


def test_f2_mismatch_stop(tree):
    single(tree, 371, 2)
    p = tree.tool("--all")
    assert p.returncode == 0 and "src lines: 371" in p.stdout and "mismatch (1)" in p.stdout
    g = gate(tree)
    assert g.returncode == 1 and "reused: 0 of 371" in g.stdout and "gate: STOP" in g.stdout


def test_f3_credit_is_min(tree):
    single(tree, 100, 40, extra=[("b.py", 60)])
    g = gate(tree)
    assert g.returncode == 0
    assert "reused: 40 of 160" in g.stdout and "gate: PASS" in g.stdout


@pytest.mark.parametrize(
    "run_lines,twin_lines,total,reused,code,word",
    [
        (120, 40, 120, 40, 0, "PASS"),  # F4a
        (40, 120, 40, 40, 0, "PASS"),  # F4b
        (121, 40, 121, 0, 1, "STOP"),  # F4c
        (40, 121, 40, 0, 1, "STOP"),  # F4d
        (10, 0, 10, 0, 1, "STOP"),  # F5a
    ],
)
def test_f4_f5a_edges(tree, run_lines, twin_lines, total, reused, code, word):
    single(tree, run_lines, twin_lines)
    g = gate(tree)
    assert g.returncode == code
    assert f"reused: {reused} of {total}" in g.stdout and f"gate: {word}" in g.stdout


@pytest.mark.parametrize("run_lines,twin_lines,mm", [(0, 5, 1), (0, 0, 0)])
def test_f5b_f5c_zero_total(tree, run_lines, twin_lines, mm):
    single(tree, run_lines, twin_lines)
    g = gate(tree)
    assert g.returncode == 1
    assert "ratio: not applicable: no source lines" in g.stdout and "gate: STOP" in g.stdout
    assert "reused:" not in g.stdout
    assert f"mismatch ({mm})" in tree.tool("--all").stdout


def test_f5d_only_init(tree):
    tree.add("r1", "__init__.py", 0)
    tree.write_map()
    p = tree.tool("--all")
    assert p.returncode == 0 and "src lines: 0" in p.stdout
    g = gate(tree)
    assert g.returncode == 1 and "ratio: not applicable: no source lines" in g.stdout


def test_f6_no_trailing_newline(tree):
    tree.add("r1", "a.py", "a\nb", "ta", "a\nb\nc\n")
    tree.write_map()
    g = gate(tree)
    assert g.returncode == 0
    assert "reused: 2 of 2" in g.stdout and "gate: PASS" in g.stdout
    assert "mismatch (0)" in tree.tool("--all").stdout


def test_f7a_many_to_one_cap(tree):
    for n in "abcde":
        tree.add("r1", f"{n}.py", 100, "t", 116)
    tree.write_map()
    g = gate(tree)
    assert g.returncode == 0
    assert "reused: 116 of 500" in g.stdout and "gate: PASS" in g.stdout
    assert "5 pairs, credited 116" in g.stdout
    assert "many-to-one twins (1)" in tree.tool("--all").stdout


def test_f7b_mismatch_in_many_to_one(tree):
    tree.add("r1", "a.py", 100, "t", 116)
    tree.add("r1", "b.py", 100, "t", 116)
    tree.add("r1", "c.py", 400, "t", 116)
    tree.write_map()
    p = tree.tool("--all")
    assert "pairs (3)" in p.stdout and "mismatch (1)" in p.stdout
    g = gate(tree)
    assert g.returncode == 0
    assert "reused: 116 of 600" in g.stdout and "gate: PASS" in g.stdout


def test_f7c_no_cross_run_cap(tree):
    tree.add("r1", "a.py", 100, "t", 116)
    tree.add("r2", "a.py", 100, "t", 116)
    tree.write_map()
    g = gate(tree)
    assert g.returncode == 0
    assert g.stdout.count("reused: 100 of 100") == 2 and g.stdout.count("gate: PASS") == 2


def test_f7d_cap_not_reached(tree):
    tree.add("r1", "a.py", 30, "t", 90)
    tree.add("r1", "b.py", 30, "t", 90)
    tree.write_map()
    p = tree.tool("--all")
    assert "mismatch (0)" in p.stdout
    g = gate(tree)
    assert g.returncode == 0 and "reused: 60 of 60" in g.stdout and "gate: PASS" in g.stdout


# ----------------------------------------------------------------------------- F8


def dup_tree(tree, twins=("ta", "tb")):
    e1 = tree.add("r1", "x.py", 10, twins[0], 10)
    e2 = dict(e1)
    e2["template_path"] = tree.write_twin(twins[1], 10)
    tree.entries.append(e2)
    tree.write_map()


@pytest.mark.parametrize("twins", [("ta", "tb"), ("ta", "ta")])  # F8a, F8b
def test_f8ab_duplicate_run_path(tree, twins):
    dup_tree(tree, twins)
    for args in (["--all"], ["--all", "--gate"]):
        tree.write_review(opened=[]) if "--gate" in args else None
        p = tree.tool(*args)
        assert p.returncode == 2 and "runs/ai/r1/src/x.py" in p.stderr


def both_modes(tree) -> list[subprocess.CompletedProcess]:
    """Plain and gate runs (F8 rows say `plain and gate`); the gate run has a valid review."""
    plain = tree.tool("--all")
    tree.write_review(opened=[])
    return [plain, tree.tool("--all", "--gate")]


def test_f8c_dot_alias(tree):
    e = tree.add("r1", "x.py", 10, "ta", 10)
    e2 = dict(e, run_path="runs/ai/r1/src/./x.py")
    tree.entries.append(e2)
    tree.write_map()
    for p in both_modes(tree):
        assert p.returncode == 2
        assert "src/x.py" in p.stderr and "src/./x.py" in p.stderr
        assert has_none_of(p.stdout)


def test_f8d_symlink(tree):
    e = tree.add("r1", "x.py", 10, "ta", 10)
    link = tree.root / "runs/ai/r1/src/y.py"
    link.symlink_to("x.py")
    tree.entries.append(dict(e, run_path="runs/ai/r1/src/y.py"))
    tree.write_map()
    for p in both_modes(tree):
        assert p.returncode == 2 and "src/x.py" in p.stderr and "src/y.py" in p.stderr
        assert has_none_of(p.stdout)


def test_f8e_hardlink(tree):
    e = tree.add("r1", "x.py", 10, "ta", 10)
    os.link(tree.root / "runs/ai/r1/src/x.py", tree.root / "runs/ai/r1/src/y.py")
    tree.entries.append(dict(e, run_path="runs/ai/r1/src/y.py"))
    tree.write_map()
    for p in both_modes(tree):
        assert p.returncode == 2 and "src/x.py" in p.stderr and "src/y.py" in p.stderr
        assert has_none_of(p.stdout)


def test_f8f_case_variant(tree):
    e = tree.add("r1", "x.py", 10, "ta", 10)
    tree.entries.append(dict(e, run_path="runs/ai/r1/src/X.py"))
    tree.write_map()
    for p in both_modes(tree):
        assert p.returncode == 2 and "src/X.py" in p.stderr
        assert has_none_of(p.stdout)


# ----------------------------------------------------------------------------- src walk (SI-001)


def test_si001_symlinked_directory_refused(tree):
    tree.add("r1", "a.py", 100, "ta", 100)
    tree.write_map()
    outside = tree.root / "elsewhere"
    outside.mkdir()
    (outside / "hidden.py").write_text(body(500))
    (tree.root / "runs/ai/r1/src/linked").symlink_to(outside, target_is_directory=True)
    for p in both_modes(tree):
        assert p.returncode == 2 and "symlinked directory" in p.stderr and "linked" in p.stderr
        assert has_none_of(p.stdout)


@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root reads any directory")
def test_si001_unreadable_directory_refused(tree):
    tree.add("r1", "a.py", 100, "ta", 100)
    tree.write_map()
    locked = tree.root / "runs/ai/r1/src/locked"
    locked.mkdir()
    (locked / "b.py").write_text(body(900))
    locked.chmod(0)
    try:
        for p in both_modes(tree):
            assert (
                p.returncode == 2 and "cannot read directory" in p.stderr and "locked" in p.stderr
            )
            assert has_none_of(p.stdout)
    finally:
        locked.chmod(0o755)


# ----------------------------------------------------------------------------- F9 to F12


def test_f9_unmapped(tree):
    tree.add("r1", "a.py", 100)
    (tree.root / "runs/ai/r1/src/pkg").mkdir()
    (tree.root / "runs/ai/r1/src/pkg/b.py").write_text("x\n")
    tree.write_map()
    p = tree.tool("--all")
    assert p.returncode == 2 and "r1: unmapped: src/pkg/b.py" in p.stdout
    tree.write_review(opened=[])
    g = tree.tool("--all", "--gate")
    assert g.returncode == 2 and "gate:" not in g.stdout and "reused" not in g.stdout


def test_f10a_missing_run_file(tree):
    tree.add("r1", "a.py", 10, "ta", 10, write=True)
    tree.add("r1", "gone.py", 10, "tb", 10, write=False)
    tree.write_map()
    p = tree.tool("--all")
    assert p.returncode == 2 and "gone.py" in p.stderr


def test_f10b_missing_twin(tree):
    e = tree.add("r1", "a.py", 10, "ta", 10)
    e["template_path"] = "template/nope.py"
    tree.write_map()
    p = tree.tool("--all")
    assert p.returncode == 2 and "template/nope.py" in p.stderr


def test_f10c_file_of_another_run(tree):
    tree.add("r2", "z.py", 10)
    e = tree.add("r1", "a.py", 10, "ta", 10)
    e["run_path"] = "runs/ai/r2/src/z.py"
    tree.write_map()
    p = tree.tool("--all")
    assert p.returncode == 2 and "runs/ai/r2/src/z.py" in p.stderr


def test_f10d_template_outside(tree, tmp_path):
    e = tree.add("r1", "a.py", 10, "ta", 10)
    (tree.root / "outside.py").write_text("x\n")
    e["template_path"] = "outside.py"
    tree.write_map()
    p = tree.tool("--all")
    assert p.returncode == 2 and "outside.py" in p.stderr
    (tree.root / "template" / "link.py").symlink_to(tree.root / "outside.py")
    e["template_path"] = "template/link.py"
    tree.write_map()
    p = tree.tool("--all")
    assert p.returncode == 2 and "template/link.py" in p.stderr


def test_f10e_md_under_src(tree):
    tree.add("r1", "a.py", 10)
    (tree.root / "runs/ai/r1/src/notes.md").write_text("hi\n")
    tree.entries.append({"run": "r1", "run_path": "runs/ai/r1/src/notes.md", "twin": "none"})
    tree.write_map()
    p = tree.tool("--all")
    assert p.returncode == 2 and "notes.md" in p.stderr


@pytest.mark.parametrize("case", ["missing", "zero", "unparseable"])
def test_f11_bad_map(tree, case):
    if case == "zero":
        (tree.root / MAP).write_text("")
    elif case == "unparseable":
        (tree.root / MAP).write_text("entries: [unclosed\n  - : :\n")
    p = tree.tool("--all")
    assert p.returncode == 2 and "reuse_map.yaml" in p.stderr


def test_f12a_expected_without_src(tree):
    tree.design_only("r1")
    tree.write_map(expect=["r1"])
    p = tree.tool("--all")
    assert p.returncode == 2 and "r1" in p.stderr


def test_f12b_src_not_expected(tree):
    tree.add("r1", "a.py", 10)
    tree.write_map(expect=[])
    p = tree.tool("--all")
    assert p.returncode == 2 and "r1" in p.stderr


def test_f12c_design_only(tree):
    tree.design_only("r1")
    tree.add("r2", "a.py", 10)
    tree.write_map(expect=["r2"])
    p = tree.tool("--all")
    assert p.returncode == 0 and "r1: not paired: no src/ directory (design only)" in p.stdout


def _ts_run(tree, run="ts1"):
    d = tree.root / "runs/ai" / run / "src"
    d.mkdir(parents=True)
    (d / "index.ts").write_text("export {}\n")
    return d


def test_f12d_declared_not_python_run_is_reported_and_not_counted(tree):
    _ts_run(tree)
    tree.add("r2", "a.py", 10)
    tree.write_map(expect=["r2"], not_python=["ts1"])
    p = tree.tool("--all")
    assert p.returncode == 0, p.stderr
    assert "ts1: not paired: src/ holds no .py file (declared not_python)" in p.stdout


def test_f12e_undeclared_src_without_python_still_refuses(tree):
    """Break-it for F12d: without the declaration the run is not skipped silently."""
    _ts_run(tree)
    tree.add("r2", "a.py", 10)
    tree.write_map(expect=["r2"])
    p = tree.tool("--all")
    assert p.returncode == 2 and "ts1" in p.stderr


def test_f12f_not_python_with_a_py_file_refuses(tree):
    d = _ts_run(tree)
    (d / "sneak.py").write_text("x = 1\n")
    tree.add("r2", "a.py", 10)
    tree.write_map(expect=["r2"], not_python=["ts1"])
    p = tree.tool("--all")
    assert p.returncode == 2 and "holds .py files" in p.stderr


def test_f12g_not_python_needs_a_src_and_cannot_also_be_expected(tree):
    tree.design_only("r1")
    tree.add("r2", "a.py", 10)
    tree.write_map(expect=["r2"], not_python=["r1"])
    p = tree.tool("--all")
    assert p.returncode == 2 and "no src/ directory" in p.stderr
    tree.write_map(expect=["r2"], not_python=["r2"])
    p = tree.tool("--all")
    assert p.returncode == 2 and "both expect_src and not_python" in p.stderr


# ----------------------------------------------------------------------------- F13


@pytest.mark.parametrize(
    "a,b,reused,code,word",
    [(100, 900, 100, 0, "PASS"), (99, 901, 99, 1, "STOP"), (101, 899, 101, 0, "PASS")],
)
def test_f13abc_ten_percent(tree, a, b, reused, code, word):
    single(tree, a, a, extra=[("b.py", b)])
    g = gate(tree)
    assert g.returncode == code
    assert f"reused: {reused} of 1000" in g.stdout and f"gate: {word}" in g.stdout


def test_f13d_all(tree):
    tree.add("r1", "a.py", 100, "t1", 100)
    tree.add("r1", "b.py", 900)
    tree.add("r2", "a.py", 99, "t2", 99)
    tree.add("r2", "b.py", 901)
    tree.write_map()
    g = gate(tree)
    assert g.returncode == 1
    first, second = g.stdout.split("== r2 ==")
    assert "gate: PASS" in first and "gate: STOP" in second


def test_f13e_plain_is_blind(tree):
    single(tree, 99, 99, extra=[("b.py", 901)])
    p = tree.tool("--all")
    assert p.returncode == 0 and has_none_of(p.stdout)


# ----------------------------------------------------------------------------- R


@pytest.mark.parametrize("case", ["none", "unparseable", "lacks_key", "stale", "unknown_path"])
def test_r1_to_r4_r6e_review_errors(tree, case):
    f1(tree)
    if case == "unparseable":
        (tree.root / REVIEW).write_text("a: [unclosed\n")
    elif case == "lacks_key":
        tree.write_review(reviewed_by=None)
    elif case == "stale":
        tree.write_review()
        (tree.root / MAP).write_bytes((tree.root / MAP).read_bytes() + b"\n# changed\n")
    elif case == "unknown_path":
        tree.write_review(opened=["src/nope.py"])
    p = tree.tool("--all", "--gate")
    assert p.returncode == 2
    assert has_none_of(p.stdout)
    if case == "unknown_path":
        assert "src/nope.py" in p.stderr


def test_r5_valid_review(tree):
    f1(tree)
    g = gate(tree)
    assert g.returncode == 0 and "reused: 70 of 180" in g.stdout and "gate: PASS" in g.stdout


def test_r6_partial_opened(tree):
    f1(tree)
    g = gate(tree, opened=["runs/ai/r1/src/a.py"])
    assert g.returncode == 0 and "reused: 40 of 180" in g.stdout and "gate: PASS" in g.stdout


def test_r6b_incomplete(tree):
    f1(tree)
    g = gate(tree, opened=[])
    assert g.returncode == 2
    assert "gate: INCOMPLETE: 2 pairs not opened" in g.stdout and "reused" not in g.stdout


def test_r6c_many_small_pairs(tree):
    for i in range(40):
        tree.add("r1", f"f{i:02}.py", 30, f"t{i:02}", 30)
    tree.add("r1", "big.py", 4800)
    tree.write_map()
    opened = [e["run_path"] for e in tree.entries if "template_path" in e][:5]
    g = gate(tree, opened=opened)
    assert g.returncode == 2 and "gate: INCOMPLETE: 35 pairs not opened" in g.stdout


def test_r6d_stop_not_incomplete(tree):
    single(tree, 99, 99, extra=[("b.py", 901)])
    g = gate(tree, opened=[])
    assert g.returncode == 1 and "gate: STOP" in g.stdout and "reused: 0 of 1000" in g.stdout
    assert "INCOMPLETE" not in g.stdout


def test_r6f_mixed_and_nothing_written(tree):
    tree.add("r1", "a.py", 100, "t1", 100)
    tree.add("r1", "b.py", 900)
    tree.add("r2", "a.py", 100, "ta", 40)
    tree.add("r2", "b.py", 50)
    tree.add("r2", "c.py", 30, "tc", 30)
    tree.add("r3", "a.py", 99, "t3", 99)
    tree.add("r3", "b.py", 901)
    tree.write_map()
    opened = [e["run_path"] for e in tree.entries if e["run"] != "r2" and "template_path" in e]
    g = gate(tree, "--write-results", opened=opened)
    assert g.returncode == 2
    out = g.stdout
    assert (
        "gate: INCOMPLETE: 2 pairs not opened" in out
        and "gate: PASS" in out
        and "gate: STOP" in out
    )
    assert not (tree.root / RESULTS).exists()


@pytest.mark.parametrize("mode", [[], ["--gate"]])
def test_r7_root_label(tree, mode):
    f1(tree)
    tree.write_review()
    p = tree.tool("--all", *mode)
    first = p.stdout.splitlines()[0]
    assert first.startswith("root: ") and first.endswith("(not this repo)")


# ----------------------------------------------------------------------------- W


def results(t: Tree) -> dict:
    return json.loads((t.root / RESULTS).read_text())


def test_w1_write_and_check(tree):
    f1(tree)
    w = tree.tool("--all", "--write-results")
    assert w.returncode == 0
    d = results(tree)
    assert d["map_sha256"] == tree.sha() and d["root_is_repo"] is False
    assert d["runs"]["r1"]["total"] == 180
    assert "reused" not in d["runs"]["r1"] and "gate" not in d["runs"]["r1"]
    assert tree.tool("--check-results").returncode == 0


def test_w2_run_file_grows(tree):
    f1(tree)
    tree.tool("--all", "--write-results")
    with open(tree.root / "runs/ai/r1/src/b.py", "a") as fh:
        fh.write("y = 2\n")
    p = tree.tool("--check-results")
    assert p.returncode == 2 and "runs.r1.total" in p.stderr


def test_w3_map_byte_changes(tree):
    f1(tree)
    tree.tool("--all", "--write-results")
    (tree.root / MAP).write_bytes((tree.root / MAP).read_bytes() + b"# x\n")
    p = tree.tool("--check-results")
    assert p.returncode == 2 and "map_sha256" in p.stderr


def test_w4_no_results(tree):
    f1(tree)
    assert tree.tool("--check-results").returncode == 2


def test_w5_gate_recorded_needs_review(tree):
    f1(tree)
    tree.write_review()
    assert tree.tool("--all", "--gate", "--write-results").returncode == 0
    d = results(tree)["runs"]["r1"]
    assert d["reused"] == 70 and d["gate"] == "PASS"
    assert tree.tool("--check-results").returncode == 0
    (tree.root / REVIEW).unlink()
    assert tree.tool("--check-results").returncode == 2


def test_w6_root_is_repo_flag(tree):
    f1(tree)
    tree.write_review()
    tree.tool("--all", "--gate", "--write-results")
    d = results(tree)
    d["root_is_repo"] = True
    (tree.root / RESULTS).write_text(json.dumps(d))
    p = tree.tool("--check-results")
    assert p.returncode == 2 and "root_is_repo" in p.stderr


def test_w7_incomplete_writes_nothing(tree):
    f1(tree)
    tree.tool("--all", "--write-results")
    before = (tree.root / RESULTS).read_bytes()
    tree.write_review(opened=[])
    p = tree.tool("--all", "--gate", "--write-results")
    assert p.returncode == 2 and (tree.root / RESULTS).read_bytes() == before


def test_capabilities_flag(tree):
    f1(tree)
    assert tree.tool("--capabilities").stdout.splitlines()[-1] == "cap"


# ----------------------------------------------------------------------------- A


SIGNED = "Signed off: Tester, 2026-12-17"


def adequacy_tree(t: Tree, n_caps: int, stop_run: bool = False) -> list[str]:
    caps = [f"c{i}" for i in range(1, n_caps + 1)]
    for c in caps:
        t.add("r1", f"{c}.py", 100, f"t_{c}", 100, cap=c)
    if stop_run:
        t.add("r2", "a.py", 99, "t_s", 99, cap="c1")
        t.add("r2", "b.py", 901, cap="c1")
    t.write_map()
    t.write_review()
    code = t.tool("--all", "--gate", "--write-results").returncode
    assert code == (1 if stop_run else 0)
    return caps


def write_doc(t: Tree, rows, signed=True, before="", heading=True, table=True) -> Path:
    lines = ["# Plan", "", before]
    if heading:
        lines += ["### Capability adequacy", ""]
    if table:
        lines += ["| Capability | Verdict | Reason |", "|---|---|---|"]
        lines += [f"| {c} | {v} | why |" for c, v in rows]
        lines += [""]
    if signed:
        lines += [SIGNED, ""]
    lines += [
        "### Next heading",
        "",
        "| other | table | x |",
        "|---|---|---|",
        "| zz | fine | y |",
        "",
    ]
    p = t.root.parent / "doc.md"
    p.write_text("\n".join(lines))
    return p


def verdicts(caps, thin: int):
    return [(c, "too thin" if i < thin else "adequate as is") for i, c in enumerate(caps)]


def adequacy(t: Tree, doc: Path):
    return t.tool("--check-adequacy", str(doc))


def test_a1_half_is_not_more_than_half(tree):
    caps = adequacy_tree(tree, 4)
    p = adequacy(tree, write_doc(tree, verdicts(caps, 2)))
    assert p.returncode == 0
    for v in ("adequate as is: 2", "adequate with named seams: 0", "too thin: 2", "subset: 0"):
        assert v in p.stdout


@pytest.mark.parametrize("n,thin", [(5, 3), (4, 3)])  # A2, A3
def test_a2_a3_stop(tree, n, thin):
    caps = adequacy_tree(tree, n)
    p = adequacy(tree, write_doc(tree, verdicts(caps, thin)))
    assert p.returncode == 1 and "adequacy: STOP" in p.stdout


def test_a4_table_absent(tree):
    adequacy_tree(tree, 2)
    p = adequacy(tree, write_doc(tree, [], table=False))
    assert p.returncode == 2 and "table" in p.stderr


def test_a5_zero_rows(tree):
    adequacy_tree(tree, 2)
    p = adequacy(tree, write_doc(tree, []))
    assert p.returncode == 2 and "zero rows" in p.stderr


def test_a6_missing_row(tree):
    caps = adequacy_tree(tree, 3)
    p = adequacy(tree, write_doc(tree, verdicts(caps, 0)[:2]))
    assert p.returncode == 2 and "c3" in p.stderr


def test_a7_duplicate_row(tree):
    caps = adequacy_tree(tree, 2)
    p = adequacy(tree, write_doc(tree, [*verdicts(caps, 0), (caps[0], "subset")]))
    assert p.returncode == 2 and "c1" in p.stderr and "duplicate" in p.stderr


def test_a8_unknown_capability(tree):
    caps = adequacy_tree(tree, 2)
    p = adequacy(tree, write_doc(tree, [*verdicts(caps, 0), ("zzz", "subset")]))
    assert p.returncode == 2 and "zzz" in p.stderr


def test_a9_bad_verdict(tree):
    caps = adequacy_tree(tree, 2)
    p = adequacy(tree, write_doc(tree, [(caps[0], "fine"), (caps[1], "subset")]))
    assert p.returncode == 2 and "c1" in p.stderr and "fine" in p.stderr


def test_a10_no_signoff(tree):
    caps = adequacy_tree(tree, 2)
    p = adequacy(tree, write_doc(tree, verdicts(caps, 0), signed=False))
    assert p.returncode == 2 and "Signed off" in p.stderr


def test_a11_two_beats_one(tree):
    caps = adequacy_tree(tree, 5)
    p = adequacy(tree, write_doc(tree, verdicts(caps, 3), signed=False))
    assert p.returncode == 2


def test_a12_earlier_table_ignored(tree):
    caps = adequacy_tree(tree, 4)
    before = "| a | b | c |\n|---|---|---|\n| junk | row | here |\n"
    p = adequacy(tree, write_doc(tree, verdicts(caps, 2), before=before))
    assert p.returncode == 0


def test_a13_plain_write_drops_gate(tree):
    caps = adequacy_tree(tree, 4)
    assert tree.tool("--all", "--write-results").returncode == 0
    p = adequacy(tree, write_doc(tree, verdicts(caps, 2)))
    assert p.returncode == 2 and "r1" in p.stderr


def test_a14_recorded_gate_stop(tree):
    caps = adequacy_tree(tree, 4, stop_run=True)
    p = adequacy(tree, write_doc(tree, verdicts(caps, 2)))
    assert p.returncode == 1 and "adequacy: gate STOP: r2" in p.stdout
    assert "adequacy: STOP\n" not in p.stdout


def test_a15_both_stops(tree):
    caps = adequacy_tree(tree, 5, stop_run=True)
    p = adequacy(tree, write_doc(tree, verdicts(caps, 3)))
    assert p.returncode == 1
    assert "adequacy: STOP\n" in p.stdout and "adequacy: gate STOP: r2" in p.stdout


# ----------------------------------------------------------------------------- --run refusals (CR-101)


@pytest.mark.parametrize("flag", ["--write-results", "--check-results"])
def test_cr101_run_refuses_results_flags(tree, flag):
    adequacy_tree(tree, 2)
    before = (tree.root / RESULTS).read_bytes()
    p = tree.tool("--run", "r1", flag)
    assert p.returncode == 2 and "--run" in p.stderr and flag in p.stderr
    assert (tree.root / RESULTS).read_bytes() == before


def test_cr101_run_r1_pass_r2_stop_adequacy_refused(tree):
    caps = adequacy_tree(tree, 4, stop_run=True)  # r1 PASS, r2 STOP
    doc = write_doc(tree, verdicts(caps, 2))
    p = tree.tool("--run", "r1", "--check-adequacy", str(doc))
    assert p.returncode == 2
    assert "--run" in p.stderr and "--check-adequacy" in p.stderr
    assert "adequacy" not in p.stdout
    assert adequacy(tree, doc).returncode == 1  # the full check still sees r2


def test_cr101_all_with_run_refused(tree):
    f1(tree)
    p = tree.tool("--all", "--run", "r1")
    assert p.returncode == 2 and "--all" in p.stderr and "--run" in p.stderr


def tool_module():
    import importlib.util

    spec = importlib.util.spec_from_file_location("reuse_report_under_test", TOOL)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_cr101_check_adequacy_refuses_empty_or_missing_runs(tree):
    caps = adequacy_tree(tree, 2)
    doc = write_doc(tree, verdicts(caps, 0))
    mod = tool_module()
    with pytest.raises(mod.InputError, match="no runs"):
        mod.check_adequacy(doc, caps, {"runs": {}}, ["r1"])
    with pytest.raises(mod.InputError, match="`r9`"):
        mod.check_adequacy(doc, caps, {"runs": {"r1": {"gate": "PASS"}}}, ["r1", "r9"])
