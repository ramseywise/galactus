"""Every paid call site in the source tree is wrapped by the spend cap, or listed with a reason.

A heuristic, not a proof: it walks each module with ``ast`` and looks for the calls that
reach a model provider (``.messages.create``, ``.messages.stream``, ``generate_content``,
``completion``). A site is covered when the function that holds it also uses ``paid_call``
or ``apaid_call``. A call made through a wrapper of your own, or an SDK method not named
here, is not seen: add its name to ``PAID_METHODS`` when you add such a provider.

A site that is neither covered nor listed in ``UNCOVERED_CALL_SITES`` fails the test, so a
new ``client.messages.create`` cannot ship without someone deciding about the cap. A listed
site that is now covered, or no longer exists, fails too: the list only means something
while it is true.
"""

from __future__ import annotations

import ast
from pathlib import Path

import spend

SOURCE_ROOT = Path(spend.__file__).resolve().parent.parent
PAID_METHODS = {"generate_content", "completion"}
BRACKETS = {"paid_call", "apaid_call"}

# path under the source root -> why the site is not capped in this project.
UNCOVERED_CALL_SITES: dict[str, str] = {
    "agents/deep_research/model/gateway.py": (
        "deep_research is metered per run by core/research/budget.py; wiring it to the "
        "cross-request cap is a follow-up (#78)"
    ),
    "integrations/meeting_intelligence.py": (
        "not a chat route: an integration called by a job, not by a request that reaches the "
        "guarded routes (#78 follow-up)"
    ),
}


def _is_paid_call(node: ast.Call) -> bool:
    func = node.func
    if not isinstance(func, ast.Attribute):
        return False
    if func.attr in PAID_METHODS:
        return True
    return (
        func.attr in {"create", "stream"}
        and isinstance(func.value, ast.Attribute)
        and func.value.attr == "messages"
    )


def _uses_bracket(scope: ast.AST) -> bool:
    for node in ast.walk(scope):
        name = None
        if isinstance(node, ast.Call):
            target = node.func
            name = target.id if isinstance(target, ast.Name) else getattr(target, "attr", None)
        if name in BRACKETS:
            return True
    return False


def scan(source: str) -> tuple[list[str], list[str]]:
    """(covered, uncovered) function names holding a paid call in ``source``."""
    tree = ast.parse(source)
    covered: list[str] = []
    uncovered: list[str] = []
    for fn in ast.walk(tree):
        if not isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        own = [n for n in ast.walk(fn) if isinstance(n, ast.Call) and _is_paid_call(n)]
        if own:
            (covered if _uses_bracket(fn) else uncovered).append(fn.name)
    return covered, uncovered


def _sites() -> dict[str, tuple[list[str], list[str]]]:
    found: dict[str, tuple[list[str], list[str]]] = {}
    for path in sorted(SOURCE_ROOT.rglob("*.py")):
        rel = path.relative_to(SOURCE_ROOT).as_posix()
        if rel.startswith("spend/"):
            continue
        covered, uncovered = scan(path.read_text(encoding="utf-8"))
        if covered or uncovered:
            found[rel] = (covered, uncovered)
    return found


def test_every_paid_call_site_is_capped_or_listed() -> None:
    sites = _sites()
    unlisted = {
        rel: uncovered
        for rel, (_covered, uncovered) in sites.items()
        if uncovered and rel not in UNCOVERED_CALL_SITES
    }
    assert not unlisted, f"paid call without the spend cap, and not listed: {unlisted}"


def test_the_uncovered_list_is_not_stale() -> None:
    sites = _sites()
    for rel, reason in UNCOVERED_CALL_SITES.items():
        assert reason.strip(), f"{rel}: every entry needs a reason"
        if not (SOURCE_ROOT / rel).exists():
            continue  # a feature this render does not carry
        assert rel in sites, f"{rel} is listed but holds no paid call any more"
        assert sites[rel][1], f"{rel} is listed but every call in it is now capped: remove it"


def _imports_adk() -> bool:
    """True when the render carries an agent whose model runs through google-adk."""
    for path in SOURCE_ROOT.rglob("*.py"):
        if path.relative_to(SOURCE_ROOT).as_posix().startswith("spend/"):
            continue
        text = path.read_text(encoding="utf-8")
        if "from google.adk" in text or "import google.adk" in text:
            return True
    return False


def test_a_scan_finds_sites_so_an_empty_walk_cannot_pass() -> None:
    covered = [fns for _rel, (fns, _u) in _sites().items() if fns]
    if not covered:
        # An ADK-only app makes its model calls inside the ADK Runner, not through an SDK
        # call this scan can see. That is a stated gap (spend/README.md), not an empty walk.
        assert _imports_adk(), "no capped call site found: the scan is not looking at the source"


def test_the_adk_gap_is_stated_where_the_cap_is_documented() -> None:
    if not _imports_adk():
        return
    readme = (Path(spend.__file__).resolve().parent / "README.md").read_text(encoding="utf-8")
    assert "ADK" in readme, "an ADK agent is not capped; spend/README.md must say so"


def test_break_it_an_unwrapped_create_is_seen() -> None:
    unwrapped = "def go(client):\n    return client.messages.create(model='m')\n"
    wrapped = (
        "def go(client):\n"
        "    with paid_call('m', '', [], None, 1) as call:\n"
        "        return client.messages.create(model='m')\n"
    )
    assert scan(unwrapped) == ([], ["go"])
    assert scan(wrapped) == (["go"], [])


def test_break_it_other_provider_methods_are_seen() -> None:
    assert scan("def go(c):\n    return c.models.generate_content(x)\n") == ([], ["go"])
    assert scan("def go(c):\n    return c.completion(x)\n") == ([], ["go"])
