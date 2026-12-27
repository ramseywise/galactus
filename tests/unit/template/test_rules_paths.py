"""Path-scoped rules (item 2 of #95): every rule is scoped or deliberately unconditional,
short, and points only at files that exist where the rule is rendered.

Static cases read the source trees; the slow case renders the template once and checks the
pointers in the rendered project. The `refs/python.md` line in the template CLAUDE.md was
dropped once `paths:` loading was recorded on the installed Claude Code version (plan
2026-12-26-scaffold-template-audit.md, Step 4); a case asserts it stays gone.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
RULE_DIRS = [ROOT / ".claude" / "rules", ROOT / "template" / ".claude" / "rules"]
# Deliberately unconditional: loaded at launch, no `paths:`.
UNCONDITIONAL = {"context-health.md", "shell.md"}
MAX_LINES = 15
# A backticked project-relative pointer. `~/.claude/...` is machine-wide, not in the project.
POINTER = re.compile(r"`(\.claude/[^`\s]+)`")
RULES = sorted(p for d in RULE_DIRS for p in d.glob("*.md"))


def _frontmatter(text: str) -> str:
    m = re.match(r"---\n(.*?)\n---\n", text, re.S)
    return m.group(1) if m else ""


def test_rule_dirs_have_rules() -> None:
    assert len(RULES) >= 4, (
        "wrong glob: found fewer rules than the four known path-scoped plus unconditional"
    )


@pytest.mark.parametrize(
    "rule", RULES, ids=lambda p: f"{p.parent.parent.parent.name or 'root'}/{p.name}"
)
def test_rule_is_scoped_or_allowlisted_and_short(rule: Path) -> None:
    text = rule.read_text()
    if rule.name not in UNCONDITIONAL:
        assert re.search(r"^paths:", _frontmatter(text), re.M), f"{rule} has no `paths:` key"
    n = len(text.splitlines())
    if rule.name not in UNCONDITIONAL:
        assert n <= MAX_LINES, f"{rule} is {n} lines, cap {MAX_LINES}"


@pytest.mark.parametrize(
    "rule",
    [r for r in RULES if r.name not in UNCONDITIONAL],
    ids=lambda p: str(p.relative_to(ROOT)),
)
def test_source_pointers_resolve(rule: Path) -> None:
    """Resolved against the project the rule lives in: the repo root, or template/ for the template."""
    base = ROOT / "template" if "template" in rule.parts[len(ROOT.parts) :] else ROOT
    for target in POINTER.findall(rule.read_text()):
        assert (base / target).exists(), f"{rule} points at {target}, missing under {base}"


def test_teeth_missing_paths_key_and_dangling_pointer_are_caught(tmp_path: Path) -> None:
    unscoped = "# Rule\n\n- body\n"
    assert not re.search(r"^paths:", _frontmatter(unscoped), re.M)
    assert POINTER.findall("see `.claude/specs/nope.md`") == [".claude/specs/nope.md"]
    assert not (tmp_path / ".claude/specs/nope.md").exists()


def test_template_claude_md_drops_python_ref_after_load_check() -> None:
    """The manual `paths:` check passed (2026-12-27, Claude Code 2.1.352), so the rule replaces the ref."""
    text = (ROOT / "template" / "CLAUDE.md.jinja").read_text()
    assert "refs/python.md" not in text
    assert ".claude/rules/" in text


@pytest.fixture(scope="module")
def rendered(tmp_path_factory: pytest.TempPathFactory) -> Path:
    dst = tmp_path_factory.mktemp("rules-rendered")
    argv = [
        sys.executable, "-m", "copier", "copy", "--vcs-ref", "HEAD", "--trust", "--defaults",
        "--overwrite", "-d", "project_name=TestProject", "-d", "scaffold_full_project=true",
        "-d", "global_skills_source=none", "-d", "enable_macos_notifications=false",
        str(ROOT), str(dst),
    ]  # fmt: skip
    r = subprocess.run(argv, capture_output=True, text=True, cwd=ROOT)
    assert r.returncode == 0, (r.stderr or r.stdout)[-800:]
    return dst


@pytest.mark.slow
def test_rendered_pointers_resolve(rendered: Path) -> None:
    sources = [*(rendered / ".claude" / "rules").glob("*.md"), rendered / "CLAUDE.md"]
    assert len(sources) >= 5
    for src in sources:
        for target in POINTER.findall(src.read_text()):
            # Directories (`.claude/docs/plans/`) are created on first use, not rendered.
            if not target.endswith(".md"):
                continue
            assert (rendered / target).exists(), f"{src.relative_to(rendered)} points at {target}"
    assert (rendered / ".claude" / "rules" / "python.md").is_file()
