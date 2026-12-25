"""Layer scan: no module under `src/` imports `evals`, and layers import downward only.

The order is a static list, lowest first. A module may import any module earlier in the list
and none later. A module whose name is not in the list fails the scan until it is added.

The scan walks the whole tree of each file (`ast.walk`), so an import inside a function or a
class body is seen. It resolves these forms to a module name before ranking:

1. `import document_assistant.stores` and `import evals`
2. `from document_assistant.stores import X`
3. `from document_assistant import stores` (the imported name is the module)
4. `from . import stores` (`module` is None, `level` 1: the names are the modules)
5. `from .stores import X` and `from ..x import y` (resolved from `level` and the package)
6. `importlib.import_module("document_assistant.stores")` with a literal string
7. `__import__("document_assistant.stores")` with a literal string
8. any of the above inside a function body

NOT caught: a dynamic import whose argument is not a literal string.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

PACKAGE = "document_assistant"
ORDER = ["config", "records", "tracing", "gateway", "stores", "ingest", "tools", "query", "cli"]
FORBIDDEN_ROOT = "evals"

HERE = Path(__file__).parent
REAL_SRC = HERE.parent / "src"
FIXTURES = HERE / "fixtures_layers"


def _targets(node: ast.AST, package_parts: list[str]) -> list[list[str]]:
    """Resolve one AST node to the dotted module paths it imports (empty if not an import)."""
    if isinstance(node, ast.Import):
        return [alias.name.split(".") for alias in node.names]
    if isinstance(node, ast.ImportFrom):
        if node.level:
            keep = len(package_parts) - (node.level - 1)
            base = package_parts[: max(keep, 0)]
        else:
            base = []
        target = base + (node.module.split(".") if node.module else [])
        if not node.module or target == [PACKAGE]:
            # `from document_assistant import stores`, `from . import stores`: names are modules.
            return [[*target, alias.name] for alias in node.names]
        return [target]
    if isinstance(node, ast.Call) and node.args:
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
        first = node.args[0]
        if (
            name in {"import_module", "__import__"}
            and isinstance(first, ast.Constant)
            and isinstance(first.value, str)
        ):
            return [first.value.split(".")]
    return []


def _violation(importer: str, target: list[str]) -> str | None:
    if not target:
        return None
    head = target[1:] if target[0] == PACKAGE else target
    if not head:
        return None
    if head[0] == FORBIDDEN_ROOT:
        return f"{importer} imports {'.'.join(target)}: evals is outside the agent's tree"
    if target[0] == PACKAGE and head[0] in ORDER and ORDER.index(head[0]) > ORDER.index(importer):
        return f"{importer} imports {'.'.join(target)}: {head[0]} is a higher layer"
    return None


def scan(src_root: Path) -> list[str]:
    """Return one message per violation under `src_root/document_assistant`; [] is a pass."""
    package_dir = src_root / PACKAGE
    problems: list[str] = []
    for path in sorted(package_dir.rglob("*.py")):
        rel = path.relative_to(package_dir)
        if rel.parts == ("__init__.py",):
            continue
        module = rel.parts[0].removesuffix(".py")
        if module not in ORDER:
            problems.append(f"{module}: not in the layer order list; add it before it lands")
            continue
        package_parts = [PACKAGE, *rel.parts[:-1]]
        for node in ast.walk(ast.parse(path.read_text())):
            for target in _targets(node, package_parts):
                message = _violation(module, target)
                if message:
                    problems.append(message)
    return problems


UPWARD = sorted(p.name for p in FIXTURES.glob("up_*"))
EVALS = sorted(p.name for p in FIXTURES.glob("evals_*"))


def test_fixture_counts_match_the_plan() -> None:
    assert len(UPWARD) == 8
    assert len(EVALS) == 8
    assert len(list(FIXTURES.iterdir())) == 18


@pytest.mark.parametrize("fixture", UPWARD + EVALS)
def test_scan_rejects_negative_fixture(fixture: str) -> None:
    problems = scan(FIXTURES / fixture)
    assert problems, f"{fixture} should have been rejected"


def test_scan_passes_gateway_importing_tracing() -> None:
    assert list((FIXTURES / "ok_gateway_imports_tracing" / PACKAGE).glob("*.py"))
    assert scan(FIXTURES / "ok_gateway_imports_tracing") == []


def test_scan_fails_a_module_missing_from_the_order_list() -> None:
    problems = scan(FIXTURES / "bad_unknown_module")
    assert problems
    assert "not in the layer order list" in problems[0]


def test_scan_passes_on_the_real_src() -> None:
    # An empty or missing directory would also scan clean, so prove files were there to read.
    found = {p.name for p in (REAL_SRC / PACKAGE).glob("*.py")}
    assert {"config.py", "records.py", "tracing.py", "gateway.py"} <= found
    assert scan(REAL_SRC) == []
