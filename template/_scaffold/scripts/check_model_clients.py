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
import os
import sys
from pathlib import Path

# Client classes by the module that exports them.
CLIENT_CLASSES: dict[str, frozenset[str]] = {
    "anthropic": frozenset({"Anthropic", "AsyncAnthropic", "AnthropicBedrock", "AnthropicVertex"}),
    "openai": frozenset({"OpenAI", "AsyncOpenAI", "AzureOpenAI", "AsyncAzureOpenAI"}),
    "langchain_anthropic": frozenset({"ChatAnthropic"}),
    "langchain_openai": frozenset({"ChatOpenAI", "AzureChatOpenAI"}),
}
# `max_retries=0` is a disabled budget unless the line says the caller meters retries itself
# (the deep-research gateway counts every call against its own budget).
RETRIES_METERED_MARK = "# retries-metered"
BUDGET_KEYWORDS = ("timeout", "max_retries")
# A factory file is `model/gateway.py` at any depth (integrations/ and each agent own one),
# or the copied-in kit `llm/llm_kit.py`, whose `_client()` takes the budget as parameters.
FACTORY_SUFFIXES = (("model", "gateway.py"), ("llm", "llm_kit.py"))
SKIP_PARTS = frozenset(
    {".venv", "venv", "node_modules", ".git", ".claude", ".agents", "tests", "__pycache__"}
)


def python_files(root: Path) -> list[Path]:
    """Every scannable `.py` file; SKIP_PARTS directories are pruned, never descended into."""
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_PARTS]
        found.extend(Path(dirpath) / f for f in filenames if f.endswith(".py"))
    return sorted(found)


def is_factory(path: Path) -> bool:
    return path.parts[-2:] in FACTORY_SUFFIXES


def client_names(tree: ast.AST) -> tuple[dict[str, str], dict[str, str]]:
    """Return (module aliases, class aliases) bound by this file's imports."""
    modules: dict[str, str] = {}  # local name -> module (`a` -> `anthropic`)
    classes: dict[str, str] = {}  # local name -> class (`A` -> `Anthropic`)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                package = alias.name.split(".")[0]
                # `import a.b` binds `a`; `import a as x` binds `x`; `import a.b as x` binds a submodule.
                if package in CLIENT_CLASSES and (alias.asname is None or alias.name == package):
                    modules[alias.asname or package] = package
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            # Top-level package, so `langchain_anthropic.chat_models` counts as `langchain_anthropic`.
            package = node.module.split(".")[0]
            if package not in CLIENT_CLASSES:
                continue
            for alias in node.names:
                if alias.name == "*":  # a star import binds every client class of the package
                    classes.update({c: c for c in CLIENT_CLASSES[package]})
                elif alias.name in CLIENT_CLASSES[package]:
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
    source = path.read_text()
    lines = source.splitlines()
    try:
        tree = ast.parse(source, filename=str(path))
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
        if any(kw.arg is None for kw in node.keywords):
            found.append(
                f"{rel}:{node.lineno}: {name}(**...) cannot be inspected; pass timeout and "
                "max_retries as explicit keywords"
            )
            continue
        given = {kw.arg: kw.value for kw in node.keywords}
        missing = [k for k in BUDGET_KEYWORDS if k not in given]
        if missing:
            found.append(f"{rel}:{node.lineno}: {name}(...) lacks {', '.join(missing)}")
        timeout, retries = given.get("timeout"), given.get("max_retries")
        if isinstance(timeout, ast.Constant) and timeout.value is None:
            found.append(f"{rel}:{node.lineno}: {name}(...) has timeout=None (no timeout)")
        if (
            isinstance(retries, ast.Constant)
            and retries.value == 0
            and type(retries.value) is int
            and RETRIES_METERED_MARK not in lines[retries.lineno - 1]
        ):
            found.append(f"{rel}:{node.lineno}: {name}(...) has max_retries=0 (no retry budget)")
    return found


def main(argv: list[str]) -> int:
    root = Path(argv[1]).resolve() if len(argv) > 1 else Path(__file__).resolve().parent.parent
    if not root.is_dir():
        print(f"FAIL: {root} is not a directory")
        return 1
    files = python_files(root)
    if not files:
        print(f"FAIL: no Python files scanned under {root}; a check that cannot run fails")
        return 1
    findings = [msg for path in files for msg in check_file(path, root)]
    if findings:
        print("FAIL: model clients built outside the factory or without a timeout/retry budget:")
        for msg in findings:
            print(f"  {msg}")
        return 1
    print("OK: every model client comes from a factory with a timeout and retry budget.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
