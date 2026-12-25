"""Checks the declared `tools:` list of each agent. Scope is in the private gap notes."""

from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
AGENTS_DIR = REPO_ROOT / ".claude" / "agents"

READ_ONLY = {"review", "design-reader", "design-claims", "fog-advisor", "wander"}
WRITERS = {"proto-worker", "research-scout"}
WRITE_TOOLS = {"Write", "Edit", "MultiEdit"}


def _declared_tools() -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for path in sorted(AGENTS_DIR.glob("*.md")):
        lines = path.read_text(encoding="utf-8").splitlines()
        assert lines and lines[0].strip() == "---", f"{path.name}: no frontmatter"
        end = next((i for i, ln in enumerate(lines[1:], 1) if ln.strip() == "---"), None)
        assert end is not None, f"{path.name}: frontmatter not closed"
        tools = None
        for ln in lines[1:end]:
            if ln.startswith("tools:"):
                tools = {t.strip() for t in ln.split(":", 1)[1].split(",") if t.strip()}
        assert tools is not None, f"{path.name}: no tools key"
        out[path.stem] = tools
    return out


def test_read_only_agents_declare_no_write_tool():
    declared = _declared_tools()
    for name in sorted(READ_ONLY):
        assert name in declared, f"{name} has no agent file"
        assert not (declared[name] & WRITE_TOOLS), f"{name} declares {declared[name] & WRITE_TOOLS}"


def test_only_the_expected_agents_declare_a_write_tool():
    declared = _declared_tools()
    assert {n for n, t in declared.items() if t & WRITE_TOOLS} == WRITERS


def test_every_agent_file_is_classified():
    declared = _declared_tools()
    assert set(declared) - (READ_ONLY | WRITERS) == set()
