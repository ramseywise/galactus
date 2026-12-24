"""copier_api: the contract the template tools rely on, and the rule that nothing else
imports Copier.

These run Copier's real question phase on small templates written here, so they fail on
a Copier upgrade that changes the behaviour, whatever copier.yaml looks like that day.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import copier_api
import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]

TEMPLATE = """\
project_name:
  type: str
  default: My Project
flavour:
  type: str
  default: plain
  choices: [plain, salted]
slug:
  type: str
  default: "{{ project_name | lower | replace(' ', '-') }}"
  when: false
extra:
  type: str
  default: "{{ flavour }}-extra"
  when: "{{ flavour == 'salted' }}"
"""


@pytest.fixture
def dirs(tmp_path: Path) -> tuple[Path, Path]:
    src, dst = tmp_path / "src", tmp_path / "dst"
    src.mkdir()
    dst.mkdir()
    (src / "copier.yaml").write_text(TEMPLATE)
    (src / "{{ slug }}.txt.jinja").write_text("would be rendered\n")
    return src, dst


# --- what the tools rely on ----------------------------------------------------------------


def test_defaults_resolve_in_declared_order_and_nothing_is_rendered(dirs) -> None:
    src, dst = dirs
    phase = copier_api.ask(src, dst, {})
    assert list(phase.values) == ["project_name", "flavour", "slug", "extra"]
    assert phase.values["slug"] == "my-project"  # a Jinja default, resolved by Copier
    assert list(dst.iterdir()) == []


def test_an_answer_changes_the_values_derived_from_it(dirs) -> None:
    phase = copier_api.ask(*dirs, {"project_name": "Other Thing", "flavour": "salted"})
    assert phase.values["slug"] == "other-thing"
    assert phase.values["extra"] == "salted-extra"


def test_hidden_is_copiers_view_of_when(dirs) -> None:
    assert copier_api.ask(*dirs, {}).hidden == {"slug", "extra"}
    assert copier_api.ask(*dirs, {"flavour": "salted"}).hidden == {"slug"}


def test_copiers_own_keys_are_not_reported_as_questions(dirs) -> None:
    phase = copier_api.ask(*dirs, {})
    assert not [name for name in phase.values if name.startswith("_")]
    assert phase.hidden <= phase.values.keys()


def test_an_invalid_choice_is_rejected_by_question_name(dirs) -> None:
    with pytest.raises(copier_api.CopierRejectedError, match="flavour"):
        copier_api.ask(*dirs, {"flavour": "sweet"})


def test_an_answer_for_an_undeclared_name_is_ignored_not_rejected(dirs) -> None:
    # preview_defaults checks for unknown keys itself because of this.
    assert "no_such" not in copier_api.ask(*dirs, {"no_such": 1}).values


def test_a_template_copier_cannot_read_is_rejected(dirs) -> None:
    src, dst = dirs
    (src / "copier.yaml").write_text("project_name: [unclosed\n")
    with pytest.raises(copier_api.CopierRejectedError):
        copier_api.ask(src, dst, {})


# --- an upgrade says so in one line --------------------------------------------------------


def test_the_installed_copier_is_inside_the_supported_range() -> None:
    copier_api.check_version(copier_api.installed_version())


def test_the_supported_range_is_the_one_pyproject_pins() -> None:
    pyproject = (REPO_ROOT / "pyproject.toml").read_text()
    assert f'"copier{copier_api.supported_range()}"' in pyproject


@pytest.mark.parametrize("version", ["9.18.0", "10.0.0", "8.3.1", "11.2"])
def test_a_version_outside_the_range_is_refused_before_anything_runs(
    dirs, monkeypatch, version: str
) -> None:
    monkeypatch.setattr(copier_api, "installed_version", lambda: version)
    with pytest.raises(copier_api.CopierUnsupportedError) as exc:
        copier_api.ask(*dirs, {})
    assert version in str(exc.value) and copier_api.supported_range() in str(exc.value)


@pytest.mark.parametrize("version", ["9.19.0", "9.19.2", "9.40.1"])
def test_a_version_inside_the_range_is_accepted(version: str) -> None:
    copier_api.check_version(version)


def test_an_unreadable_version_is_refused() -> None:
    with pytest.raises(copier_api.CopierUnsupportedError):
        copier_api.check_version("nightly")


def test_a_worker_without_the_private_ask_is_unsupported_not_a_traceback(dirs, monkeypatch) -> None:
    monkeypatch.delattr(copier_api.worker_class(), "_ask")
    with pytest.raises(copier_api.CopierUnsupportedError, match=r"has no Worker\._ask"):
        copier_api.ask(*dirs, {})


def test_a_private_member_that_moved_is_unsupported_not_a_rejected_answer(
    dirs, monkeypatch
) -> None:
    def moved(self) -> None:
        raise AttributeError("'Worker' object has no attribute 'answers'")

    monkeypatch.setattr(copier_api.worker_class(), "_ask", moved)
    with pytest.raises(copier_api.CopierUnsupportedError, match="needs updating"):
        copier_api.ask(*dirs, {})


def test_a_missing_copier_is_unavailable(dirs, monkeypatch) -> None:
    monkeypatch.setitem(sys.modules, "copier", None)
    monkeypatch.setitem(sys.modules, "copier._main", None)
    with pytest.raises(copier_api.CopierUnavailableError):
        copier_api.ask(*dirs, {})


# --- nothing else imports copier -----------------------------------------------------------


def _imports_copier(path: Path) -> bool:
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = [node.module or ""]
        else:
            continue
        if any(name == "copier" or name.startswith("copier.") for name in names):
            return True
    return False


def test_copier_is_imported_in_exactly_one_file() -> None:
    """Tests included: a test that reaches into Copier breaks on the same upgrade."""
    scanned = [
        path
        for top in ("tools", "src", "review", "tests")
        for path in sorted((REPO_ROOT / top).rglob("*.py"))
        if "__pycache__" not in path.parts
    ]
    assert len(scanned) > 50, "the scan found too few files to mean anything"
    importers = [str(p.relative_to(REPO_ROOT)) for p in scanned if _imports_copier(p)]
    assert importers == ["tools/template/copier_api.py"]
