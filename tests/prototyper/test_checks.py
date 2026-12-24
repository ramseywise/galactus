from prototyper.checks import (
    GROUNDING_LINE,
    ML_DESIGN_HEADINGS,
    REQUIREMENT_HEADINGS,
    REQUIREMENT_HEADINGS_ML,
    OutputFormatChanged,
    agent_design_headings,
    check_design,
    check_requirements,
    h2_headings,
)
from prototyper.gapmap import map_component
from prototyper.schemas import Component
from prototyper.sections import repo_root

ROOT = repo_root()
COMPONENTS = [
    Component(kind="agent_loop", name="Agent", description="the loop"),
    Component(kind="tool_search", name="Search", description="web search"),
]
FILLER = "The system answers questions for the support team and cites its sources. " * 3


def agent_design(*, drop=None, extra="", ml=False):
    parts = ["# Spec: demo", "", "Status: DRAFT", ""]
    for h in agent_design_headings():
        if h == drop:
            continue
        body = FILLER
        if h == "Grounding":
            body += "\n\nLibrarian: unavailable — not wired in v1\n\nSee .claude/specs/agent-architecture.md."
        parts += [f"## {h}", "", body, ""]
    if ml:
        parts += [
            "## ML design",
            "",
            "PRE-DATA / UNCONFIRMED",
            "",
            "Baseline metric: majority class.",
            "",
        ]
        parts += ["## Leakage risks", "", FILLER, ""]
    parts.append(extra)
    return "\n".join(parts)


def ml_design(*, stamp=True, baseline_line=True, leakage=True):
    parts = ["# Spec: ml demo", ""]
    for h in ML_DESIGN_HEADINGS:
        body = FILLER + (f"\n\n{GROUNDING_LINE}" if h == "Grounding" else "")
        parts += [f"## {h}", "", body, ""]
    if stamp:
        parts.append("PRE-DATA / UNCONFIRMED\n")
    if baseline_line:
        parts.append("Baseline metric: majority class on the holdout.\n")
    if leakage:
        parts.append("## Leakage risks\n\n" + FILLER + "\n")
    return "\n".join(parts)


def run(md, *, track="agent", ml=False, comps=COMPONENTS):
    return check_design(
        md, comps, track=track, ml_component=ml, repo_root=ROOT, map_component=map_component
    )


def test_complete_agent_design_passes():
    r = run(agent_design())
    assert r.passed, r.failures
    assert "unsourced_rate" in r.metrics and "citation_rate" in r.metrics


def test_missing_graph_heading_fails_naming_it():
    r = run(agent_design(drop="Graph"))
    assert not r.passed
    assert any("## Graph" in f for f in r.failures)


def test_empty_and_399_chars_fail_too_short():
    assert "too_short" in run("").failures
    assert "too_short" in run("x" * 399).failures
    assert "too_short" in check_requirements("", track="agent", ml_component=False).failures


def test_deferred_without_trigger_fails():
    r = run(agent_design(extra="DEFERRED — the thing.\n"))
    assert any(f.startswith("deferred_without_trigger") for f in r.failures)


def test_deferred_with_trigger_passes():
    r = run(agent_design(extra="DEFERRED — memory across sessions: when volume exceeds one run.\n"))
    assert r.passed, r.failures


def test_two_deferred_in_one_paragraph_each_checked():
    extra = "DEFERRED — a: when needed later.\nDEFERRED — b.\n"
    r = run(agent_design(extra=extra))
    assert sum(f.startswith("deferred_without_trigger") for f in r.failures) == 1


def test_unresolvable_citation_fails_and_is_listed():
    r = run(agent_design(extra="Also see docs/never-written-this-file.md here.\n"))
    assert "citation_unresolved: docs/never-written-this-file.md" in r.failures
    assert "docs/never-written-this-file.md" in r.metrics["citations_unresolved"]


def test_complete_ml_design_passes():
    r = run(ml_design(), track="ml", comps=[Component(kind="ml_model", name="m", description="d")])
    assert r.passed, r.failures


def test_ml_design_each_missing_piece_fails_separately():
    comps = [Component(kind="ml_model", name="m", description="d")]
    assert (
        "missing_stamp: PRE-DATA / UNCONFIRMED"
        in run(ml_design(stamp=False), track="ml", comps=comps).failures
    )
    r = run(ml_design(baseline_line=False), track="ml", comps=comps)
    assert "missing_baseline_metric" in r.failures
    r = run(ml_design(leakage=False), track="ml", comps=comps)
    assert "missing_leakage_heading" in r.failures
    assert not any("stamp" in f for f in r.failures)


def test_agent_design_with_ml_component_needs_ml_design_heading():
    r = run(agent_design(ml=False), ml=True)
    assert any("## ML design" in f for f in r.failures)
    assert run(agent_design(ml=True), ml=True).passed


def test_empty_components_fail():
    assert "no_components" in run(agent_design(), comps=[]).failures


def test_unmapped_component_fails_with_stub():
    r = check_design(
        agent_design(),
        COMPONENTS,
        track="agent",
        ml_component=False,
        repo_root=ROOT,
        map_component=lambda c: None,
    )
    assert any(f.startswith("component_unmapped") for f in r.failures)


def test_agent_required_headings_equal_live_output_format():
    text = (ROOT / ".claude/skills/proto-design/SKILL.md").read_text()
    block = text.split("## Output format", 1)[1].split("```markdown", 1)[1].split("\n```", 1)[0]
    expected = [ln[3:].strip() for ln in block.splitlines() if ln.startswith("## ")]
    assert agent_design_headings() == expected
    assert len(expected) >= 13


def test_changed_output_format_fails_loudly(tmp_path):
    import pytest

    skill = tmp_path / ".claude/skills/proto-design"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("## Output format\n\n```markdown\n## A\n## B\n```\n")
    with pytest.raises(OutputFormatChanged):
        agent_design_headings(tmp_path)


def test_requirements_headings():
    md = "\n\n".join(f"{h}\n\n{FILLER}" for h in REQUIREMENT_HEADINGS)
    assert check_requirements(md, track="agent", ml_component=False).passed
    r = check_requirements(md, track="ml", ml_component=False)
    assert list(r.failures) == [f"missing_heading: {h}" for h in REQUIREMENT_HEADINGS_ML]
    assert not check_requirements(
        md.replace("## Deferred", "Deferred"), track="agent", ml_component=False
    ).passed


def test_h2_ignores_fenced_lines():
    assert h2_headings("## A\n```\n## B\n```\n## C\n") == ["A", "C"]


def test_fence_is_not_closed_by_a_line_with_an_info_string():
    md = "## A\n```\n```python\n## B\n```\n## C\n"
    assert h2_headings(md) == ["A", "C"]
    assert h2_headings("## A\n````\n```\n## B\n````\n## C\n") == ["A", "C"]


def test_deferred_bold_marker_before_the_dash_is_accepted():
    r = run(
        agent_design(extra="**DEFERRED** — memory across sessions: when volume exceeds one run.\n")
    )
    assert not any(f.startswith("deferred_without_trigger") for f in r.failures)
    r = run(agent_design(extra="DEFERRED — memory across sessions: when volume exceeds one run.\n"))
    assert not any(f.startswith("deferred_without_trigger") for f in r.failures)
    r = run(agent_design(extra="**DEFERRED** — the thing.\n"))
    assert any(f.startswith("deferred_without_trigger") for f in r.failures)


def test_unchecked_citations_are_reported_and_never_fail():
    md = agent_design(extra="See https://example.com/spec for background.\n")
    r = run(md)
    assert r.metrics["citations_unchecked"] == ["https://example.com/spec"]
    assert not any(f.startswith("citation") for f in r.failures)
    assert run(agent_design()).metrics["citations_unchecked"] == []


def test_grounding_line_present_passes_and_missing_fails():
    assert run(agent_design()).passed
    md = agent_design().replace(GROUNDING_LINE, "Consulted the Librarian course notes.")
    r = run(md)
    assert "grounding_line_missing" in r.failures


def test_grounding_line_must_sit_in_the_grounding_section():
    md = agent_design().replace(GROUNDING_LINE, "Nothing was consulted.")
    md += f"\n## Elsewhere\n\n{GROUNDING_LINE}\n"
    assert "grounding_line_missing" in run(md).failures


def test_extra_grounding_text_is_allowed_beside_the_line():
    md = agent_design().replace(GROUNDING_LINE, f"{GROUNDING_LINE}\n\nSources: the PRD only.")
    assert run(md).passed


def test_missing_grounding_heading_is_reported_once_as_a_heading():
    r = run(agent_design(drop="Grounding"))
    assert "grounding_line_missing" not in r.failures
    assert any("## Grounding" in f for f in r.failures)
