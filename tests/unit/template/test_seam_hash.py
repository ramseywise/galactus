"""Tests for tools/template/seams.py and the frozen hash scaffold_run records.

Plan: .claude/docs/plans/2027-01-02-scaffold-lock-write-guard.md, step 1.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
TOOLS = ROOT / "tools" / "template"
sys.path.insert(0, str(TOOLS))

import scaffold_run  # noqa: E402
from seams import frozen_sha256  # noqa: E402

DESIGN = TOOLS / "tests" / "fixtures" / "scaffold_design.yaml"
SETTINGS = "src/agents/assistant/settings.py"
SEAMS = ["Settings", {"key": "lg_model"}]

SOURCE = b"""import os

LIMIT = 3


@register
class Settings:
    lg_model: str = "a"
    region: str = "eu"


def build():
    return Settings()
"""


def digest(source: bytes, seams=SEAMS) -> str:
    return frozen_sha256(source, seams)[0]


def swap(old: bytes, new: bytes, source: bytes = SOURCE) -> bytes:
    assert source.count(old) == 1
    return source.replace(old, new)


@pytest.mark.parametrize(
    "changed",
    [
        swap(b'region: str = "eu"', b'region: str = "us"\n    extra: int = 1'),
        swap(b'lg_model: str = "a"', b'lg_model: str = "b"'),
        swap(b"@register", b"@register(strict=True)"),
    ],
)
def test_a_change_inside_a_seam_keeps_the_hash(changed: bytes) -> None:
    assert digest(changed) == digest(SOURCE)


@pytest.mark.parametrize(
    "changed",
    [
        swap(b"import os", b"import os\nimport socket"),
        swap(b"return Settings()", b"return None"),
        swap(b"LIMIT = 3", b"LIMIT = 4"),
    ],
)
def test_a_change_outside_the_seams_changes_the_hash(changed: bytes) -> None:
    assert digest(changed) != digest(SOURCE)


def test_a_deleted_or_renamed_seam_changes_the_hash() -> None:
    assert digest(swap(b"class Settings:", b"class Other:")) != digest(SOURCE)
    gone = SOURCE[: SOURCE.index(b"@register")] + SOURCE[SOURCE.index(b"def build") :]
    assert digest(gone) != digest(SOURCE)


def test_a_duplicated_seam_cuts_nothing() -> None:
    twice = SOURCE + b"\n\nclass Settings:\n    pass\n"
    changed, counts = frozen_sha256(twice, ["Settings"])
    assert counts == [2]
    assert changed != digest(SOURCE, ["Settings"])
    # Neither copy is cut, so an edit inside either one shows.
    assert digest(twice.replace(b'"eu"', b'"us"'), ["Settings"]) != changed


@pytest.mark.parametrize(
    ("source", "seam"),
    [
        (b'MODEL = "a"\nOTHER = 1\n', "MODEL"),
        (b'class Config:\n    model = "a"\n    other = 1\n', {"key": "model"}),
    ],
)
def test_text_after_the_seam_on_its_last_line_is_frozen(source: bytes, seam) -> None:
    appended = source.replace(b'"a"', b'"a"; run()')
    assert digest(appended, [seam]) != digest(source, [seam])
    assert digest(source.replace(b'"a"', b'"b"'), [seam]) == digest(source, [seam])


def test_nested_and_repeated_spans_merge() -> None:
    assert frozen_sha256(SOURCE, SEAMS)[1] == [1, 1]
    assert digest(SOURCE) == digest(SOURCE, ["Settings"])
    assert frozen_sha256(b"X = 1\n", ["X", {"key": "X"}])[1] == [1, 1]


def test_columns_are_counted_in_bytes_after_a_byte_order_mark() -> None:
    source = '\ufeffMODEL = "é"\nOTHER = "ü"\n'.encode()
    assert digest(source.replace("é".encode(), b"e"), ["MODEL"]) == digest(source, ["MODEL"])
    assert digest(source.replace("ü".encode(), b"u"), ["MODEL"]) != digest(source, ["MODEL"])


def test_source_that_does_not_parse_raises() -> None:
    with pytest.raises(SyntaxError):
        frozen_sha256(b"class (:\n", ["Settings"])


# --- what the scaffold records ------------------------------------------------------------


@pytest.fixture(scope="module")
def rendered(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    """One real render of the fixture design: the template repository and the render."""
    tmp = tmp_path_factory.mktemp("seams")
    root, cache = tmp / "repo", tmp / "render"
    subprocess.run(["git", "clone", "--quiet", "--shared", str(ROOT), str(root)], check=True)
    real = scaffold_run.render_template

    def keep(source: Path, answer_set: dict, out: Path) -> None:
        real(source, answer_set, out)
        shutil.copytree(out, cache, symlinks=True)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(scaffold_run, "render_template", keep)
        assert scaffold(root, DESIGN, tmp / "first") == 0
    return root, cache


def scaffold(root: Path, design: Path, dest: Path) -> int:
    return scaffold_run.main(["--design", str(design), "--dest", str(dest), "--root", str(root)])


def use_cache(monkeypatch: pytest.MonkeyPatch, cache: Path, append: str = "") -> None:
    def render(root: Path, answer_set: dict, out: Path) -> None:
        shutil.copytree(cache, out, symlinks=True)
        if append:
            (settings,) = out.rglob("assistant/settings.py")
            settings.write_text(settings.read_text() + append)

    monkeypatch.setattr(scaffold_run, "render_template", render)


def test_only_the_adapt_file_records_a_frozen_hash(
    rendered: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    root, cache = rendered
    use_cache(monkeypatch, cache)
    dest = tmp_path / "run"
    assert scaffold(root, DESIGN, dest) == 0
    lock = json.loads((dest / scaffold_run.LOCK_NAME).read_text())
    recorded = {f["path"]: f["frozen_sha256"] for f in lock["files"] if f["frozen_sha256"]}
    assert recorded == {SETTINGS: digest((dest / SETTINGS).read_bytes())}
    capsys.readouterr()
    assert scaffold(root, DESIGN, dest) == 0
    assert "unchanged" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("seam", "append", "count"),
    [("Nowhere", "", 0), ({"key": "lg_model"}, '\nlg_model = "again"\n', 2)],
)
def test_a_seam_not_located_exactly_once_refuses_the_scaffold(
    rendered: tuple[Path, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys,
    seam,
    append: str,
    count: int,
) -> None:
    root, cache = rendered
    use_cache(monkeypatch, cache, append)
    # The manifest check rejects some absent seams first, by text; reach the lock build.
    monkeypatch.setattr(scaffold_run, "check_design", lambda *_: [])
    design = yaml.safe_load(DESIGN.read_text())
    design["components"][1]["seams"] = [seam]
    path = tmp_path / "design.yaml"
    path.write_text(yaml.safe_dump(design))
    assert scaffold(root, path, tmp_path / "run") == 2
    assert f"seam {seam!r} is located {count} times" in capsys.readouterr().err
    assert not (tmp_path / "run").exists()
