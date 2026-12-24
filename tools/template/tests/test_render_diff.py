"""render_diff: the save/check logic, with the copier render replaced by a stub.

No test here needs copier; the real renders run under `make render-baseline` and
`make render-diff`.
"""

from __future__ import annotations

from pathlib import Path

import render_diff

META = "head: abc\ndirty: no\n"


def _tree(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


def _listings(tmp_path: Path, name: str, files: dict[str, str]) -> dict[str, str]:
    return {"python-only defaults": render_diff.listing_for_tree(_tree(tmp_path / name, files))}


def _save(baseline: Path, listings: dict[str, str], *, force: bool = False) -> int:
    return render_diff.save(baseline, force=force, render=lambda: listings, meta=lambda: META)


def test_listing_ignores_the_commit_line_of_the_answers_file(tmp_path: Path) -> None:
    a = _tree(tmp_path / "a", {".copier-answers.yml": "_commit: v1-3-gabc\n_src_path: .\n"})
    b = _tree(tmp_path / "b", {".copier-answers.yml": "_commit: v1-9-gdef\n_src_path: .\n"})
    c = _tree(tmp_path / "c", {".copier-answers.yml": "_commit: v1-3-gabc\n_src_path: other\n"})
    assert render_diff.listing_for_tree(a) == render_diff.listing_for_tree(b)
    assert render_diff.listing_for_tree(a) != render_diff.listing_for_tree(c)


def test_check_passes_on_an_identical_render(tmp_path: Path, capsys) -> None:
    listings = _listings(tmp_path, "r", {"src/app.py": "x = 1\n"})
    baseline = tmp_path / "baseline"
    assert _save(baseline, listings) == 0
    assert render_diff.check(baseline, render=lambda: listings) == 0
    assert "1/1 profiles identical" in capsys.readouterr().out


def test_check_detects_changed_file(tmp_path: Path, capsys) -> None:
    baseline = tmp_path / "baseline"
    before = _listings(tmp_path, "before", {"src/app.py": "x = 1\n", "README.md": "hi\n"})
    after = _listings(tmp_path, "after", {"src/app.py": "x = 2\n", "README.md": "hi\n"})
    assert _save(baseline, before) == 0
    assert render_diff.check(baseline, render=lambda: after) == 1
    out = capsys.readouterr().out
    assert "changed: src/app.py" in out
    assert "README.md" not in out
    assert "python-only-defaults.listing" in out


def test_check_reports_added_and_removed_files(tmp_path: Path, capsys) -> None:
    baseline = tmp_path / "baseline"
    before = _listings(tmp_path, "before", {"old.txt": "a\n"})
    after = _listings(tmp_path, "after", {"new.txt": "a\n"})
    assert _save(baseline, before) == 0
    assert render_diff.check(baseline, render=lambda: after) == 1
    out = capsys.readouterr().out
    assert "removed: old.txt" in out
    assert "added:   new.txt" in out


def test_check_fails_without_baseline(tmp_path: Path, capsys) -> None:
    def render() -> dict[str, str]:
        raise AssertionError("check must not render when there is no baseline")

    empty = tmp_path / "empty"
    empty.mkdir()
    for directory in (tmp_path / "missing", empty):
        assert render_diff.check(directory, render=render) != 0
        assert "no baseline" in capsys.readouterr().err


def test_save_refuses_to_overwrite(tmp_path: Path, capsys) -> None:
    baseline = tmp_path / "baseline"
    first = _listings(tmp_path, "first", {"a.txt": "1\n"})
    second = _listings(tmp_path, "second", {"a.txt": "2\n"})
    assert _save(baseline, first) == 0
    saved = (baseline / "python-only-defaults.listing").read_text()

    assert _save(baseline, second) != 0
    assert "not overwriting" in capsys.readouterr().err
    assert (baseline / "python-only-defaults.listing").read_text() == saved

    assert _save(baseline, second, force=True) == 0
    assert (baseline / "python-only-defaults.listing").read_text() != saved


def test_save_refuses_to_overwrite_listings_whose_meta_is_missing(tmp_path: Path, capsys) -> None:
    baseline = tmp_path / "baseline"
    first = _listings(tmp_path, "first", {"a.txt": "1\n"})
    second = _listings(tmp_path, "second", {"a.txt": "2\n"})
    assert _save(baseline, first) == 0
    saved = (baseline / "python-only-defaults.listing").read_text()
    (baseline / render_diff.META_FILE).unlink()

    assert _save(baseline, second) != 0
    assert "not overwriting" in capsys.readouterr().err
    assert (baseline / "python-only-defaults.listing").read_text() == saved
    # Without META it is still not a baseline that --check will compare against.
    assert not render_diff.has_baseline(baseline)


def test_check_fails_when_a_profile_has_no_saved_listing(tmp_path: Path, capsys) -> None:
    baseline = tmp_path / "baseline"
    one = _listings(tmp_path, "one", {"a.txt": "1\n"})
    assert _save(baseline, one) == 0
    two = {**one, "typescript-only": one["python-only defaults"]}
    assert render_diff.check(baseline, render=lambda: two) == 1
    assert "no saved listing" in capsys.readouterr().out
