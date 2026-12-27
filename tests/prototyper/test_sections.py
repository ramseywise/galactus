from pathlib import Path

import pytest

from prototyper import sections
from prototyper.sections import (
    PointerUnresolved,
    ReadNotAllowed,
    SectionAmbiguous,
    SectionNotFound,
    durable_question,
    load_file,
    load_section,
    repo_root,
)

DOC = """---
name: x
description: front
---
Intro line
Use $ARGUMENTS here
## Alpha one
alpha body
### Child a
child a body
### Child b
child b body
## Beta
beta body
"""


@pytest.fixture
def root(tmp_path):
    d = tmp_path / ".claude" / "skills" / "s"
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(DOC)
    (tmp_path / ".claude" / "specs").mkdir()
    (tmp_path / "secret.md").write_text("## Alpha\nno\n")
    return tmp_path


F = ".claude/skills/s/SKILL.md"


def test_frontmatter_and_arguments_stripped(root):
    whole = load_file(F, root=root).text
    assert "name: x" not in whole and "$ARGUMENTS" not in whole
    assert "Intro line" in whole


def test_section_includes_children(root):
    s = load_section(F, "Alpha", root=root)
    assert "alpha body" in s.text and "child a body" in s.text and "child b body" in s.text
    assert "beta body" not in s.text


def test_exclude_drops_named_child(root):
    s = load_section(F, "Alpha", exclude=("Child a",), root=root)
    assert "child a body" not in s.text and "child b body" in s.text and "alpha body" in s.text


def test_child_section_ends_at_next_sibling_or_parent(root):
    s = load_section(F, "Child a", root=root)
    assert "child a body" in s.text and "child b body" not in s.text


def test_zero_matches_raises(root):
    with pytest.raises(SectionNotFound):
        load_section(F, "Gamma", root=root)


def test_two_matches_raise_ambiguous(root):
    (root / F).write_text("## Same one\nx\n## Same two\ny\n")
    with pytest.raises(SectionAmbiguous):
        load_section(F, "Same", root=root)


def test_path_outside_allowed_roots_raises(root):
    with pytest.raises(ReadNotAllowed):
        load_section("secret.md", "Alpha", root=root)
    with pytest.raises(ReadNotAllowed):
        load_file("../outside.md", root=root)
    with pytest.raises(ReadNotAllowed):
        load_file(".claude/docs/x.md", root=root)


def test_sha_changes_with_one_byte(root):
    a = load_section(F, "Beta", root=root)
    (root / F).write_text(DOC.replace("beta body", "beta bodz"))
    b = load_section(F, "Beta", root=root)
    assert a.sha256 != b.sha256
    assert a.est_tokens == -(-len(a.text.encode()) // 4)


def test_heading_inside_fence_does_not_end_section(root):
    (root / F).write_text(
        "## One\nbefore\n```markdown\n## Inside\n### Deeper\ntext\n```\nafter\n## Two\nz\n"
    )
    s = load_section(F, "One", root=root)
    assert "## Inside" in s.text and "after" in s.text and "z" not in s.text
    with pytest.raises(SectionNotFound):
        load_section(F, "Inside", root=root)


def test_tilde_fence_and_longer_closing_fence(root):
    (root / F).write_text(
        "## One\n~~~\n## Not\n~~~\nreal\n## Two\n````\n## No\n```\n## Still\n````\n"
    )
    assert "real" in load_section(F, "One", root=root).text
    two = load_section(F, "Two", root=root).text
    assert "## Still" in two


def test_real_proto_design_stage_1_slice():
    s = load_section(".claude/skills/proto-design/SKILL.md", "Stage 1")
    assert s.text.strip() and "### 5. Graph" in s.text and "### 4b." in s.text
    t = load_section(".claude/skills/proto-design/SKILL.md", "Stage 1", exclude=("4b.",))
    assert "### 4b." not in t.text and "### 5. Graph" in t.text
    assert len(t.text) < len(s.text)


def test_real_output_format_template_survives_fences():
    s = load_section(".claude/skills/proto-design/SKILL.md", "Output format")
    assert "## Grounding" in s.text and "## Findings" in s.text


def test_durable_question_for_every_agent_spec():
    files = sorted((repo_root() / ".claude/specs").glob("agent-*.md"))
    assert len(files) == 11
    for f in files:
        q = durable_question(f".claude/specs/{f.name}")
        assert q.text.startswith("**Durable question:**") and len(q.text) > 30, f.name


def test_module_has_no_write_surface():
    src = Path(sections.__file__).read_text()
    assert "write_text" not in src and 'open(target, "w' not in src
    assert 'mode="w' not in src


def _split_skill(root, pointer_target="references/moved.md", write_ref=True):
    (root / F).write_text(
        "## Stage\nintro\n### Sub a\n"
        f"When running Sub a: read {pointer_target} first.\n### Sub b\nsub b body\n## Next\nn\n"
    )
    if write_ref:
        ref = root / ".claude" / "skills" / "s" / "references"
        ref.mkdir()
        (ref / "moved.md").write_text("### Sub a\nmoved text\n#### Deep\nmoved deep\n")


def test_pointer_is_resolved_into_the_section(root):
    _split_skill(root)
    s = load_section(F, "Stage", root=root)
    assert "moved text" in s.text and "moved deep" in s.text and "sub b body" in s.text
    assert s.text.count("### Sub a") == 1  # repeated heading not duplicated
    assert "intro" in s.text and "\nn\n" not in s.text


def test_pointer_text_follows_exclude(root):
    _split_skill(root)
    s = load_section(F, "Stage", exclude=("Sub a",), root=root)
    assert "moved text" not in s.text and "sub b body" in s.text


def test_missing_pointer_target_fails_loudly(root):
    """Break-it: a pointer to a missing file must raise, not return the bare pointer."""
    _split_skill(root, write_ref=False)
    with pytest.raises(PointerUnresolved):
        load_section(F, "Stage", root=root)


def test_pointer_cannot_escape_the_readable_roots(root):
    _split_skill(root, pointer_target="references/../../../../secret.md", write_ref=False)
    with pytest.raises((ReadNotAllowed, PointerUnresolved)):
        load_section(F, "Stage", root=root)
