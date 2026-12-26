"""The root function_complexity_warning.sh and its template .jinja twin must not drift.

They differ on exactly one line (the rendered source-path regex). Generated projects ship
the twin, so an edit to one that skips the other would leave them out of step.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
ROOT_HOOK = ROOT / ".claude/hooks/function_complexity_warning.sh"
TWIN = ROOT / "template/.claude/hooks/function_complexity_warning.sh.jinja"
RENDERED_PATH_LINE = 10  # 1-based; the `grep -qE '...src...'` path filter


def _lines(p: Path) -> list[str]:
    return p.read_text().splitlines()


def test_twin_differs_only_at_rendered_path_line() -> None:
    a, b = _lines(ROOT_HOOK), _lines(TWIN)
    assert len(a) == len(b), "line counts differ: one twin was edited alone"
    diff = [i + 1 for i, (x, y) in enumerate(zip(a, b, strict=True)) if x != y]
    assert diff == [RENDERED_PATH_LINE], (
        f"twins differ at lines {diff}, want only {RENDERED_PATH_LINE}"
    )


def test_rendered_path_line_is_the_path_filter() -> None:
    assert "grep -qE" in _lines(ROOT_HOOK)[RENDERED_PATH_LINE - 1]
    assert "py_project_root" in _lines(TWIN)[RENDERED_PATH_LINE - 1]
