import shutil

import pytest

from prototyper import router
from prototyper.router import (
    CAPS,
    DURABLE_QUESTION_SPECS,
    NEVER_LOADED,
    ROUTER_ROWS,
    ContextCapExceeded,
    TrackUnknown,
    assemble,
)
from prototyper.sections import SectionNotFound, repo_root


def _row_id(r):
    return f"{r.node}-{r.track}-{'ml' if r.ml_component else 'noml'}-{r.dimension or ''}"


def _assemble(r, **kw):
    return assemble(r.node, r.track, r.ml_component, dimension=r.dimension, **kw)


@pytest.mark.parametrize("row", ROUTER_ROWS, ids=_row_id)
def test_every_row_assembles_under_its_cap(row):
    ctx = _assemble(row)
    cap = CAPS[row.node]
    print(f"ROUTER_ROW {_row_id(row)}: est_tokens={ctx.est_tokens} cap={cap}")
    assert 0 < ctx.est_tokens <= cap
    assert all(s.text.strip() for s in ctx.sections)


def test_draft_design_unknown_raises():
    with pytest.raises(TrackUnknown):
        assemble("draft_design", "unknown")


def test_unknown_node_raises():
    with pytest.raises(KeyError):
        assemble("nope", "agent")
    with pytest.raises(ValueError):
        assemble("review_design", "agent")


def test_renamed_heading_raises_section_not_found(tmp_path):
    for sub in ("specs", "skills"):
        shutil.copytree(
            repo_root() / ".claude" / sub,
            tmp_path / ".claude" / sub,
            ignore=shutil.ignore_patterns("archived"),
        )
    assemble("resolve_track", "agent", root=tmp_path)  # the copy is faithful
    f = tmp_path / ".claude/skills/proto-research/SKILL.md"
    f.write_text(f.read_text().replace("## Track routing", "## Track selection"))
    with pytest.raises(SectionNotFound):
        assemble("resolve_track", "agent", root=tmp_path)


def test_cap_of_one_raises_naming_the_node(monkeypatch):
    monkeypatch.setitem(CAPS, "draft_design", 1)
    with pytest.raises(ContextCapExceeded) as exc:
        assemble("draft_design", "agent")
    assert exc.value.node == "draft_design" and exc.value.cap == 1
    assert "draft_design" in str(exc.value)


def _durable_lines(ctx):
    return [
        line
        for s in ctx.sections
        for line in s.text.splitlines()
        if line.startswith("**Durable question:**")
    ]


def test_design_row_has_eight_durable_questions_and_none_from_voice():
    # The plan says nine; 11 agent-*.md minus architecture, uncertainty and voice is eight.
    ctx = assemble("draft_design", "agent")
    assert len(_durable_lines(ctx)) == 8
    files = {s.file for s in ctx.sections}
    assert not any(f.endswith(n) for f in files for n in NEVER_LOADED)
    voice = (repo_root() / ".claude/specs/agent-voice.md").read_text().splitlines()[2]
    assert voice not in _durable_lines(ctx)


def test_durable_question_table_matches_the_spec_directory():
    on_disk = {p.name for p in (repo_root() / ".claude/specs").glob("agent-*.md")}
    held_out = {"agent-architecture.md", "agent-uncertainty.md", *NEVER_LOADED}
    assert set(DURABLE_QUESTION_SPECS) == on_disk - held_out


def test_assembly_is_deterministic():
    assert assemble("draft_design", "agent").sha256 == assemble("draft_design", "agent").sha256
    assert assemble("draft_design", "agent").sha256 != assemble("draft_design", "ml", True).sha256


def test_ml_design_row_loads_agent_architecture_and_ml_select():
    ml = assemble("draft_design", "ml", True)
    agent = assemble("draft_design", "agent")
    assert any(s.file == router.AGENT_ARCHITECTURE for s in ml.sections)
    assert any(s.file == router.AGENT_ARCHITECTURE for s in agent.sections)
    assert any(s.file == router.ML_SELECT for s in ml.sections)
    assert not any(s.file == router.ML_SELECT for s in agent.sections)
    # headroom: the extra section keeps the ML row under its cap (assemble raises otherwise)
    assert ml.est_tokens < router.CAPS["draft_design"]


def test_hybrid_design_keeps_architecture_and_adds_ml():
    hybrid = assemble("draft_design", "agent", True)
    files = {s.file for s in hybrid.sections}
    assert router.AGENT_ARCHITECTURE in files and router.ML_SELECT in files


def test_draft_design_agent_row_carries_the_output_template_headings():
    ctx = assemble("draft_design", "agent")
    out = next(s for s in ctx.sections if s.heading == "Output format")
    assert "## Grounding" in out.text and "## Findings" in out.text


def test_draft_requirements_unknown_loads_only_stage_zero():
    ctx = assemble("draft_requirements", "unknown")
    assert [s.heading for s in ctx.sections] == ["Stage 0 —"]
    full = assemble("draft_requirements", "agent")
    assert "Stage 0b" in full.sections[1].text and "Stage 0c" in full.sections[1].text


def test_draft_requirements_ml_adds_contract_sections():
    agent = assemble("draft_requirements", "agent")
    ml = assemble("draft_requirements", "ml")
    assert len(ml.sections) == len(agent.sections) + 2
    assert assemble("draft_requirements", "agent", True).sha256 == ml.sha256


def test_ml_select_slice_carries_the_parked_template():
    s = next(s for s in assemble("draft_requirements", "ml").sections if s.file == router.ML_SELECT)
    assert "## Parked" in s.text


def test_review_row_is_window_of_dimension_plus_schema_only():
    ctx = assemble("review_design", "agent", dimension="intent")
    assert [s.file.rsplit("/", 1)[-1] for s in ctx.sections] == [
        "review-intent.md",
        "finding-schema.md",
    ]
    assert assemble("review_design", "ml", True, dimension="review-leakage").est_tokens > 0


def test_no_row_loads_agent_voice():
    for row in ROUTER_ROWS:
        for s in _assemble(row).sections:
            assert not s.file.endswith("agent-voice.md")
