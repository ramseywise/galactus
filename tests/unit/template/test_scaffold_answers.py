"""Tests for tools/template/scaffold_answers.py. S1 to S5 are from
.claude/docs/plans/2026-12-27-scaffold-slice-b-manifest-command.md, step 3."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools" / "template"))

from copier_defaults import resolve_all  # noqa: E402
from manifest import Capability, load_design, load_profile  # noqa: E402
from scaffold_answers import AnswersError, answers  # noqa: E402

FIXTURES = ROOT / "tools" / "template" / "tests" / "fixtures"
DESIGN = load_design(FIXTURES / "scaffold_design.yaml")
PROFILE = load_profile()


def profile_with(**by_capability: dict) -> dict[str, Capability]:
    """The real profile with extra copier answers on some capabilities."""
    changed = dict(PROFILE)
    for name, extra in by_capability.items():
        merged = {**changed[name].copier_answers, **extra}
        changed[name] = changed[name].model_copy(update={"copier_answers": merged})
    return changed


def test_s1_fixture_design_gives_the_stored_answers() -> None:
    expected = json.loads((FIXTURES / "scaffold_answers.json").read_text(encoding="utf-8"))
    assert answers(DESIGN, PROFILE) == expected


def test_s2_two_capabilities_with_different_values_raise() -> None:
    profile = profile_with(settings={"observability_provider": "langsmith"})
    with pytest.raises(AnswersError, match="conflicting answers for observability_provider"):
        answers(DESIGN, profile)


def test_capability_cannot_change_a_fixed_key() -> None:
    profile = profile_with(settings={"use_flat_layout": False})
    with pytest.raises(AnswersError, match="use_flat_layout"):
        answers(DESIGN, profile)


def test_capability_can_override_an_external_data_default() -> None:
    profile = profile_with(settings={"data_sensitivity": "restricted"})
    assert answers(DESIGN, profile)["data_sensitivity"] == "restricted"


def test_s3_unknown_key_raises() -> None:
    profile = profile_with(settings={"no_such_question": True})
    with pytest.raises(AnswersError, match="no_such_question"):
        answers(DESIGN, profile)


def test_s4_identical_on_two_calls_and_sorted() -> None:
    first, second = answers(DESIGN, PROFILE), answers(DESIGN, PROFILE)
    assert json.dumps(first) == json.dumps(second)
    assert list(first) == sorted(first)


def test_s5_every_external_data_question_is_answered() -> None:
    questions = yaml.safe_load((ROOT / "copier.yaml").read_text(encoding="utf-8"))
    reads_external = [
        name
        for name, spec in questions.items()
        if not name.startswith("_")
        and isinstance(spec, dict)
        and any("_external_data" in str(spec.get(field, "")) for field in ("default", "when"))
    ]
    assert reads_external, "derived no questions; the derivation is broken"
    assert sorted(set(reads_external) - set(answers(DESIGN, PROFILE))) == []


def test_copier_accepts_the_answers_unchanged() -> None:
    result = answers(DESIGN, PROFILE)
    resolved, _hidden = resolve_all(result)
    assert {key: resolved[key] for key in result} == result


@pytest.mark.parametrize("capability", sorted(PROFILE))
def test_each_capability_alone_gives_answers(capability: str) -> None:
    design = {"project_name": "X", "components": [{"class": "render", "capability": capability}]}
    result = answers(design, PROFILE)
    assert PROFILE[capability].copier_answers.items() <= result.items()


def test_missing_project_name_raises() -> None:
    with pytest.raises(AnswersError, match="project_name"):
        answers({"components": DESIGN["components"]}, PROFILE)
