#!/usr/bin/env python3
"""Fail when a model client is built outside the one factory, or without a budget.

Why this exists (galactus#80, contract 6 of `ai-reliability-contract.md`): eval model
clients must use the same timeout and retry budget as production. A grader that calls
`anthropic.Anthropic()` bare gets the SDK defaults (10 minutes, 2 retries), so a hung
judge call stalls an eval run while spending. The four `model/gateway.py` files are the
only places allowed to construct a client, and each must pass `timeout` and
`max_retries`; everything else asks a factory for one.

A bespoke `ast` walk rather than grep: grep misses `ChatAnthropic`, aliased imports
(`import anthropic as a`, `from anthropic import Anthropic as A`) and multi-line calls.

Usage: `python scripts/check_model_clients.py [ROOT]` (default: the project root).
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

# Client classes by the module that exports them.
CLIENT_CLASSES: dict[str, frozenset[str]] = {
    "anthropic": frozenset({"Anthropic", "AsyncAnthropic", "AnthropicBedrock", "AnthropicVertex"}),
    "openai": frozenset({"OpenAI", "AsyncOpenAI", "AzureOpenAI", "AsyncAzureOpenAI"}),
    "langchain_anthropic": frozenset({"ChatAnthropic"}),
    "langchain_openai": frozenset({"ChatOpenAI", "AzureChatOpenAI"}),
}
BUDGET_KEYWORDS = ("timeout", "max_retries")
# A factory file is `model/gateway.py` at any depth (integrations/ and each agent own one),
# or the copied-in kit `llm/llm_kit.py`, whose `_client()` takes the budget as parameters.
FACTORY_SUFFIXES = (("model", "gateway.py"), ("llm", "llm_kit.py"))
SKIP_PARTS = frozenset(
    {".venv", "venv", "node_modules", ".git", ".claude", ".agents", "tests", "__pycache__"}
)


def python_files(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*.py") if not SKIP_PARTS & set(p.relative_to(root).parts))


def is_factory(path: Path) -> bool:
    return path.parts[-2:] in FACTORY_SUFFIXES


def client_names(tree: ast.AST) -> tuple[dict[str, str], dict[str, str]]:
    """Return (module aliases, class aliases) bound by this file's imports."""
    modules: dict[str, str] = {}  # local name -> module (`a` -> `anthropic`)
    classes: dict[str, str] = {}  # local name -> class (`A` -> `Anthropic`)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name in CLIENT_CLASSES:
                    modules[alias.asname or alias.name] = alias.name
        elif isinstance(node, ast.ImportFrom) and node.module in CLIENT_CLASSES:
            for alias in node.names:
                if alias.name in CLIENT_CLASSES[node.module]:
                    classes[alias.asname or alias.name] = alias.name
    return modules, classes


def constructor(node: ast.Call, modules: dict[str, str], classes: dict[str, str]) -> str | None:
    func = node.func
    if isinstance(func, ast.Name) and func.id in classes:
        return classes[func.id]
    if (
        isinstance(func, ast.Attribute)
        and isinstance(func.value, ast.Name)
        and func.value.id in modules
        and func.attr in CLIENT_CLASSES[modules[func.value.id]]
    ):
        return f"{modules[func.value.id]}.{func.attr}"
    return None


def check_file(path: Path, root: Path) -> list[str]:
    try:
        tree = ast.parse(path.read_text(), filename=str(path))
    except SyntaxError as exc:
        return [
            f"{path.relative_to(root)}: cannot parse ({exc.msg}); a check that cannot run fails"
        ]
    modules, classes = client_names(tree)
    if not modules and not classes:
        return []
    rel = path.relative_to(root)
    found: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = constructor(node, modules, classes)
        if name is None:
            continue
        if not is_factory(path):
            found.append(
                f"{rel}:{node.lineno}: {name}(...) outside a model/gateway.py factory; "
                "get the client from the factory instead"
            )
            continue
        given = {kw.arg for kw in node.keywords}
        missing = [k for k in BUDGET_KEYWORDS if k not in given]
        if missing:
            found.append(f"{rel}:{node.lineno}: {name}(...) lacks {', '.join(missing)}")
    return found


def main(argv: list[str]) -> int:
    root = Path(argv[1]).resolve() if len(argv) > 1 else Path(__file__).resolve().parent.parent
    if not root.is_dir():
        print(f"FAIL: {root} is not a directory")
        return 1
    findings = [msg for path in python_files(root) for msg in check_file(path, root)]
    if findings:
        print("FAIL: model clients built outside the factory or without a timeout/retry budget:")
        for msg in findings:
            print(f"  {msg}")
        return 1
    print("OK: every model client comes from a factory with a timeout and retry budget.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
