"""render_diff: the save/check logic with the copier render replaced by a stub, then the
three functions that touch copier and git (`render_profile`, `render_all`, `tree_meta`).

Only the last test needs copier, and it skips without it; the full seven-profile renders
run under `make render-baseline` and `make render-diff`.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
import render_diff
from validate_paths import RENDER_MATRIX, REPO_ROOT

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


# --- the functions that run copier and git ---------------------------------------------


def _fake_copier(monkeypatch, *, returncode: int = 0, stderr: str = "", files=None) -> list:
    """Replace `subprocess.run` in render_diff; the fake writes `files` into the destination."""
    calls: list[SimpleNamespace] = []

    def run(cmd, **kwargs):
        calls.append(SimpleNamespace(cmd=cmd, kwargs=kwargs))
        _tree(Path(cmd[-1]), files or {})
        return SimpleNamespace(returncode=returncode, stdout="", stderr=stderr)

    monkeypatch.setattr(render_diff.subprocess, "run", run)
    return calls


def test_render_profile_renders_head_with_the_profile_flags_and_lists_the_result(
    monkeypatch, tmp_path: Path
) -> None:
    files = {"a.txt": "one\n", "pkg/b.py": "two\n"}
    calls = _fake_copier(monkeypatch, files=files)

    listing = render_diff.render_profile(["-d", "has_frontend=false"])

    assert listing == render_diff.listing_for_tree(_tree(tmp_path / "same", files))
    (call,) = calls
    assert call.cmd[:2] == ["copier", "copy"]
    assert call.cmd[call.cmd.index("--vcs-ref") + 1] == "HEAD"
    assert {"--defaults", "--trust", "--overwrite"} <= set(call.cmd)
    assert call.cmd[-4:-1] == ["-d", "has_frontend=false", "."]
    assert call.kwargs["cwd"] == REPO_ROOT
    assert not Path(call.cmd[-1]).exists()  # the temp render is gone once listed


def test_render_profile_raises_with_the_end_of_copier_stderr_on_a_failed_render(
    monkeypatch,
) -> None:
    _fake_copier(monkeypatch, returncode=3, stderr="x" * 2000 + "the real reason")
    with pytest.raises(RuntimeError) as exc:
        render_diff.render_profile([])
    message = str(exc.value)
    assert "copier exited 3" in message and message.endswith("the real reason")
    assert len(message) < 700  # the tail, not the whole stream


def test_render_all_renders_every_matrix_profile_under_its_label(monkeypatch) -> None:
    seen: list[list[str]] = []

    def profile(flags: list[str]) -> str:
        seen.append(flags)
        return f"listing {len(seen)}\n"

    monkeypatch.setattr(render_diff.shutil, "which", lambda _name: "/somewhere/copier")
    monkeypatch.setattr(render_diff, "render_profile", profile)

    listings = render_diff.render_all()

    assert list(listings) == [combo["label"] for combo in RENDER_MATRIX]
    assert seen == [combo["flags"] for combo in RENDER_MATRIX]
    assert len(set(listings.values())) == len(RENDER_MATRIX)  # each label got its own render


def test_render_all_names_the_profile_that_failed(monkeypatch) -> None:
    failing = RENDER_MATRIX[1]

    def profile(flags: list[str]) -> str:
        if flags == failing["flags"]:
            raise RuntimeError("copier exited 1: boom")
        return "ok\n"

    monkeypatch.setattr(render_diff.shutil, "which", lambda _name: "/somewhere/copier")
    monkeypatch.setattr(render_diff, "render_profile", profile)
    with pytest.raises(RuntimeError) as exc:
        render_diff.render_all()
    assert str(exc.value) == f"[{failing['label']}] copier exited 1: boom"


def test_render_all_refuses_without_copier_on_path(monkeypatch) -> None:
    monkeypatch.setattr(render_diff.shutil, "which", lambda _name: None)
    monkeypatch.setattr(render_diff, "render_profile", lambda _flags: pytest.fail("rendered"))
    with pytest.raises(RuntimeError, match="copier is not on PATH"):
        render_diff.render_all()


@pytest.mark.parametrize(("porcelain", "dirty"), [("", "no"), (" M Makefile\n", "yes")])
def test_tree_meta_records_head_and_whether_the_tree_is_dirty(
    monkeypatch, porcelain: str, dirty: str
) -> None:
    def run(cmd, **kwargs):
        assert cmd[0] == "git" and kwargs["cwd"] == REPO_ROOT and kwargs["check"] is True
        out = porcelain if cmd[1] == "status" else "abc123\n"
        return SimpleNamespace(stdout=out)

    monkeypatch.setattr(render_diff.subprocess, "run", run)
    assert render_diff.tree_meta() == f"head: abc123\ndirty: {dirty}\n"


def test_tree_meta_agrees_with_git_on_this_checkout() -> None:
    def git(*args: str) -> str:
        done = subprocess.run(
            ["git", *args], cwd=REPO_ROOT, capture_output=True, text=True, check=True
        )
        return done.stdout.strip()

    dirty = "yes" if git("status", "--porcelain") else "no"
    assert render_diff.tree_meta() == f"head: {git('rev-parse', 'HEAD')}\ndirty: {dirty}\n"


@pytest.mark.skipif(shutil.which("copier") is None, reason="copier is not on PATH")
def test_render_profile_really_renders_one_profile_and_is_repeatable() -> None:
    """The one test here that runs copier: the first matrix profile, twice. `make
    render-diff` compares a render with a saved one, which only means something if two
    renders of the same commit list the same."""
    flags = RENDER_MATRIX[0]["flags"]
    first = render_diff.render_profile(flags)
    paths = [line.split("\t")[0] for line in first.splitlines()]
    assert render_diff.ANSWERS_FILE in paths and len(paths) > 10
    assert render_diff.render_profile(flags) == first
