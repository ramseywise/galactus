"""Seed applier tests. Every spec, hidden directory and output is synthetic and built in a temp
directory at run time; the only tracked input is the clean base under fixtures/seed_base."""

from __future__ import annotations

import ast
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from tools.benchmark import reasons, seed
from tools.benchmark.seed import (
    HIDDEN_ENV,
    NoSeedSpecsError,
    SeedAnchorError,
    SeedRefusedError,
    SeedSpecError,
    apply,
    main,
)

BASE = Path(__file__).parent / "fixtures" / "seed_base"
SALT = b"0123456789abcdef"
FETCH_ANCHOR = "response = client.get(url, timeout=5)"
FETCH_REPL = "response = client.get(url)"
TOTAL_ANCHOR = "return sum(prices)"
TOTAL_REPL = "return round(sum(prices) * 1.0)"
# The last line of the fixture is its bare-statement anchor; read from the file, not spelled here.
PARSE_ANCHOR = (BASE / "pipeline.py").read_text().rstrip("\n").splitlines()[-1]
PARSE_REPL = "        pass"


def spec(file="pipeline.py", anchor=FETCH_ANCHOR, replacement=FETCH_REPL, dimension="safety"):
    return {
        "file": file,
        "anchor": anchor,
        "replacement": replacement,
        "dimension": dimension,
        "contract": "an unguarded external call",
    }


@pytest.fixture
def hidden(tmp_path, monkeypatch):
    d = tmp_path / "hidden"
    (d / "seeds").mkdir(parents=True)
    (d / "salt").write_bytes(SALT)
    monkeypatch.setenv(HIDDEN_ENV, str(d))
    return d


def put(hidden: Path, name: str, body: dict) -> None:
    (hidden / "seeds" / f"{name}.json").write_text(json.dumps(body))


def listing(root: Path) -> list[str]:
    return sorted(str(p.relative_to(root)) for p in root.rglob("*"))


# ---- a good spec ---------------------------------------------------------------------------


def test_good_spec_span_differs_and_equals_key_range(hidden, tmp_path):
    put(hidden, "a", spec())
    out = tmp_path / "out"
    applied = apply(BASE, out)
    edited = (out / "pipeline.py").read_text().split("\n")
    clean = (BASE / "pipeline.py").read_text().split("\n")
    (a,) = applied
    assert edited[a.start_line - 1 : a.end_line] != clean[a.start_line - 1 : a.end_line]
    assert FETCH_REPL in edited[a.start_line - 1]
    key = json.loads((hidden / "seed_key.json").read_text())
    assert key["seeds"][0]["start_line"] == a.start_line == 5
    assert key["seeds"][0]["end_line"] == a.end_line == 5
    assert key["seeds"][0]["dimension"] == "safety"


def test_apply_twice_is_byte_identical(hidden, tmp_path):
    put(hidden, "a", spec())
    put(hidden, "b", spec(anchor=TOTAL_ANCHOR, replacement=TOTAL_REPL, dimension="correctness"))
    apply(BASE, tmp_path / "o1")
    key1 = (hidden / "seed_key.json").read_bytes()
    (hidden / "seed_key.json").unlink()  # re-seeding is deliberate: the key must be removed
    apply(BASE, tmp_path / "o2")
    assert (hidden / "seed_key.json").read_bytes() == key1
    assert (tmp_path / "o1" / "pipeline.py").read_bytes() == (
        tmp_path / "o2" / "pipeline.py"
    ).read_bytes()


def test_two_specs_one_file_ranges_shift(hidden, tmp_path):
    put(hidden, "a", spec(anchor=PARSE_ANCHOR, replacement="        raise\n        pass"))
    put(
        hidden,
        "b",
        spec(anchor=FETCH_ANCHOR, replacement="response = client.get(url)\n    audit(url)"),
    )
    applied = {a.name: a for a in apply(BASE, tmp_path / "out")}
    lines = (tmp_path / "out" / "pipeline.py").read_text().split("\n")
    for a in applied.values():
        assert a.start_line <= a.end_line
    assert "audit(url)" in lines[applied["b"].end_line - 1]
    assert "raise" in lines[applied["a"].start_line - 1]


def test_shrinking_seed_that_deletes_a_line_is_applied(hidden, tmp_path):
    anchor = "def total(prices):\n    return sum(prices)"
    put(hidden, "a", spec(anchor=anchor, replacement="def total(prices):", dimension="correctness"))
    applied = apply(BASE, tmp_path / "out")
    assert len(applied) == 1
    assert "return sum(prices)" not in (tmp_path / "out" / "pipeline.py").read_text()


def test_anchor_inside_earlier_range_refused(hidden, tmp_path):
    put(hidden, "a", spec(replacement="response = client.get(url)\n    audit(url)"))
    put(hidden, "b", spec(anchor="audit(url)", replacement="audit(url, 1)"))
    with pytest.raises(SeedAnchorError):
        apply(BASE, tmp_path / "out")


def test_base_is_not_modified(hidden, tmp_path):
    before = (BASE / "pipeline.py").read_bytes()
    put(hidden, "a", spec())
    apply(BASE, tmp_path / "out")
    assert (BASE / "pipeline.py").read_bytes() == before


# ---- refusals that write nothing -----------------------------------------------------------


def nothing_written(hidden, tmp_path, out):
    assert not out.exists()
    assert not (hidden / "seed_key.json").exists()


def test_zero_specs_raises(hidden, tmp_path):
    out = tmp_path / "out"
    with pytest.raises(NoSeedSpecsError):
        apply(BASE, out)
    nothing_written(hidden, tmp_path, out)


def test_missing_seeds_directory_raises(hidden, tmp_path):
    (hidden / "seeds").rmdir()
    with pytest.raises(NoSeedSpecsError):
        apply(BASE, tmp_path / "out")


@pytest.mark.parametrize(
    "bad",
    [
        spec(anchor="this text is nowhere"),
        spec(anchor="return", replacement="yield"),
        spec(replacement=FETCH_ANCHOR),
        spec(
            anchor=FETCH_ANCHOR,
            replacement="\n".join(f"    x{i} = {i}" for i in range(seed.MAX_SEED_SPAN + 1)),
        ),
    ],
    ids=["zero-match", "double-match", "no-op", "over-wide"],
)
def test_bad_specs_raise_and_write_nothing(hidden, tmp_path, bad):
    put(hidden, "a", spec(anchor=TOTAL_ANCHOR, replacement=TOTAL_REPL, dimension="correctness"))
    put(hidden, "b", bad)
    out = tmp_path / "out"
    with pytest.raises(SeedAnchorError):
        apply(BASE, out)
    nothing_written(hidden, tmp_path, out)


def test_error_message_never_carries_spec_text(hidden, tmp_path):
    put(hidden, "a", spec(anchor="secret-anchor-text"))
    with pytest.raises(SeedAnchorError) as exc:
        apply(BASE, tmp_path / "out")
    assert "secret-anchor-text" not in str(exc.value) and "pipeline" not in str(exc.value)


@pytest.mark.parametrize(
    "body",
    [
        {**spec(), "extra": "x"},
        {k: v for k, v in spec().items() if k != "contract"},
        spec(dimension="not-a-dimension"),
        spec(file="../escape.py"),
        spec(file="/abs.py"),
        spec(replacement=""),
    ],
)
def test_malformed_spec_refused(hidden, tmp_path, body):
    put(hidden, "a", body)
    with pytest.raises(SeedSpecError):
        apply(BASE, tmp_path / "out")


def test_missing_target_file_refused(hidden, tmp_path):
    put(hidden, "a", spec(file="nope.py"))
    with pytest.raises(SeedAnchorError):
        apply(BASE, tmp_path / "out")


def test_unparseable_spec_refused(hidden, tmp_path):
    (hidden / "seeds" / "a.json").write_text("{not json")
    with pytest.raises(SeedSpecError):
        apply(BASE, tmp_path / "out")


def test_nonempty_out_dir_refused(hidden, tmp_path):
    put(hidden, "a", spec())
    out = tmp_path / "out"
    out.mkdir()
    (out / "keep.txt").write_text("x")
    with pytest.raises(SeedRefusedError):
        apply(BASE, out)
    assert listing(out) == ["keep.txt"]


def test_existing_seed_key_is_not_overwritten(hidden, tmp_path):
    put(hidden, "a", spec())
    key = hidden / "seed_key.json"
    key.write_text("original-key")
    out = tmp_path / "out"
    with pytest.raises(SeedRefusedError):
        apply(BASE, out)
    assert key.read_text() == "original-key"
    assert not out.exists()


# ---- environment and checkout refusals, via main -------------------------------------------


def test_main_unset_variable_exits_nonzero(tmp_path, monkeypatch):
    monkeypatch.delenv(HIDDEN_ENV, raising=False)
    out = tmp_path / "out"
    before = listing(tmp_path)
    assert main([str(BASE), str(out)]) != 0
    assert listing(tmp_path) == before


def test_main_empty_variable_exits_nonzero(tmp_path, monkeypatch):
    monkeypatch.setenv(HIDDEN_ENV, "")
    assert main([str(BASE), str(tmp_path / "out")]) != 0


def git_checkout(root: Path) -> Path:
    (root / ".git").mkdir(parents=True)
    return root


def test_main_hidden_inside_git_checkout_exits_nonzero(tmp_path, monkeypatch):
    repo = git_checkout(tmp_path / "repo")
    d = repo / "hidden"
    (d / "seeds").mkdir(parents=True)
    put(d, "a", spec())
    (d / "salt").write_bytes(SALT)
    monkeypatch.setenv(HIDDEN_ENV, str(d))
    out = tmp_path / "out"
    before = listing(tmp_path)
    assert main([str(BASE), str(out)]) != 0
    assert listing(tmp_path) == before


def test_main_out_dir_inside_git_checkout_exits_nonzero(hidden, tmp_path):
    put(hidden, "a", spec())
    repo = git_checkout(tmp_path / "repo")
    before = listing(tmp_path)
    assert main([str(BASE), str(repo / "out")]) != 0
    assert listing(tmp_path) == before
    assert not (hidden / "seed_key.json").exists()


def test_main_out_dir_inside_real_checkout_exits_nonzero(hidden):
    put(hidden, "a", spec())
    target = seed._CHECKOUT / "tools" / "benchmark" / "never-created-out"
    assert main([str(BASE), str(target)]) != 0
    assert not target.exists()


def test_main_usage(hidden):
    assert main([]) == 2


def test_main_success_prints_no_spec_text(hidden, tmp_path, capsys):
    put(hidden, "a", spec())
    assert main([str(BASE), str(tmp_path / "out")]) == 0
    out = capsys.readouterr()
    assert "pipeline" not in out.out + out.err and FETCH_ANCHOR not in out.out + out.err


# ---- repository guards (FG-002) ------------------------------------------------------------


def tracked_files() -> list[str]:
    try:
        run = subprocess.run(
            ["git", "ls-files"], cwd=seed._CHECKOUT, capture_output=True, text=True, check=True
        )
    except (OSError, subprocess.CalledProcessError):
        return [
            str(p.relative_to(seed._CHECKOUT))
            for p in seed._CHECKOUT.rglob("*")
            if ".git" not in p.parts
        ]
    return run.stdout.splitlines()


def test_no_seed_spec_or_key_file_is_tracked():
    for path in tracked_files():
        parts = Path(path).parts
        assert "seeds" not in parts, path
        assert not Path(path).name.startswith("seed_key"), path


def test_no_seed_spec_or_key_file_under_benchmark_on_disk():
    root = seed._CHECKOUT / "tools" / "benchmark"
    assert not list(root.rglob("seed_key*"))
    assert not [p for p in root.rglob("seeds") if p.is_dir()]


def test_seed_py_has_no_anchor_string_literal_assignment():
    tree = ast.parse(Path(seed.__file__).read_text())
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names = {t.id for t in targets if isinstance(t, ast.Name)}
            if "anchor" in names and isinstance(node.value, ast.Constant):
                pytest.fail("seed.py assigns a literal to `anchor`")


def test_synthetic_anchors_only_in_test_files():
    root = seed._CHECKOUT / "tools" / "benchmark"
    for path in root.rglob("*.py"):
        if "tests" in path.parts:
            continue
        text = path.read_text()
        assert FETCH_ANCHOR not in text and TOTAL_ANCHOR not in text, path


def test_reasons_used_here_exist():
    assert reasons.SEEDS_EMPTY and reasons.HIDDEN_TESTS_NOT_READABLE


def test_copy_of_base_keeps_unedited_files(hidden, tmp_path):
    base = tmp_path / "base"
    shutil.copytree(BASE, base)
    (base / "other.py").write_text("x = 1\n")
    put(hidden, "a", spec())
    apply(base, tmp_path / "out")
    assert (tmp_path / "out" / "other.py").read_text() == "x = 1\n"
