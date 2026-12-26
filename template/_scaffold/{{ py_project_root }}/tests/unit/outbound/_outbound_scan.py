"""Static scans over a source tree: import forms and tool reachability.

Static only. Dynamic access (`importlib`, `getattr`, `__import__`, string-built names,
registries built at runtime, callables passed as data, third-party code that dials
internally) is outside what this finds, and nothing here claims otherwise.

A scan takes a root and refuses to pass on nothing: an empty set, a set without
`core/outbound/fetch.py`, or a file that does not parse fails it. Only plain `*.py`
files are read; in the template tree `*.py.jinja` files are not Python yet, in a render
every file is.
"""

from __future__ import annotations

import ast
from pathlib import Path

SKIP = {".venv", "venv", "node_modules", "__pycache__", ".git", "site-packages"}
EXEMPT_TESTS = ("tests", "unit", "outbound")
PRIVATE_SEAMS = {"_network_backend_factory", "_ssl_context_factory"}


def py_files(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*.py") if not SKIP & set(p.relative_to(root).parts))


def scan_set(root: Path) -> list[Path]:
    files = py_files(root)
    assert files, f"scan set under {root} is empty"
    assert any(p.relative_to(root).as_posix().endswith("core/outbound/fetch.py") for p in files), (
        "scan set does not contain core/outbound/fetch.py"
    )
    return files


def parse(path: Path) -> ast.Module:
    return ast.parse(path.read_text(), filename=str(path))  # SyntaxError fails the scan


def _pkg(root: Path, path: Path) -> list[str]:
    return list(path.relative_to(root).parent.parts)


def _resolve(level: int, module: str | None, pkg: list[str]) -> str:
    base = pkg[: len(pkg) - (level - 1)] if level else []
    return ".".join([*base, *([module] if module else [])])


def import_violations(root: Path, files: list[Path]) -> list[str]:
    """Any route to `core.outbound.transport` or `_PinnedTransport` outside `fetch.py`."""
    found: list[str] = []
    for path in files:
        rel = path.relative_to(root).as_posix()
        if rel.endswith("core/outbound/fetch.py") or rel.endswith("core/outbound/transport.py"):
            continue
        if path.relative_to(root).parts[-4:-1] == EXEMPT_TESTS:
            continue
        pkg = _pkg(root, path)
        for node in ast.walk(parse(path)):
            hit = False
            if isinstance(node, ast.Import):
                hit = any(a.name.endswith("outbound.transport") for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                base = _resolve(node.level, node.module, pkg)
                hit = base.endswith("outbound.transport") or any(
                    f"{base}.{a.name}".endswith("outbound.transport")
                    or a.name == "_PinnedTransport"
                    for a in node.names
                )
            elif isinstance(node, ast.Attribute):
                hit = node.attr == "_PinnedTransport"
            elif isinstance(node, ast.Name):
                hit = node.id == "_PinnedTransport"
            if hit:
                found.append(f"{rel}:{getattr(node, 'lineno', 0)}")
    return found


def seam_violations(root: Path, files: list[Path]) -> list[str]:
    """Any non-test assignment to a private seam, or a `transport=` passed to `safe_get`."""
    found: list[str] = []
    for path in files:
        rel = path.relative_to(root).as_posix()
        if rel.endswith("core/outbound/fetch.py"):
            continue
        parts = path.relative_to(root).parts
        if parts[-4:-1] == EXEMPT_TESTS:
            continue
        for node in ast.walk(parse(path)):
            targets = []
            if isinstance(node, ast.Assign):
                targets = node.targets
            elif isinstance(node, (ast.AugAssign, ast.AnnAssign)):
                targets = [node.target]
            for t in targets:
                name = t.id if isinstance(t, ast.Name) else getattr(t, "attr", None)
                if name in PRIVATE_SEAMS:
                    found.append(f"{rel}:{node.lineno}")
            if isinstance(node, ast.Call):
                fn = node.func
                fname = fn.id if isinstance(fn, ast.Name) else getattr(fn, "attr", "")
                if fname == "safe_get" and any(k.arg == "transport" for k in node.keywords):
                    found.append(f"{rel}:{node.lineno}")
    return found


# ---- tool reachability ----------------------------------------------------------------

CODE_EXEC = {"exec", "eval", "compile", "__import__"}
FORBIDDEN_SCHEMA_NAMES = {"run_source", "source_id", "approval", "safe_get"}


class _Mod:
    def __init__(self, root: Path, path: Path) -> None:
        rel = path.relative_to(root).with_suffix("")
        self.name = ".".join(rel.parts)
        self.pkg = list(rel.parts[:-1])
        self.tree = parse(path)
        self.imports: dict[str, str] = {}
        self.funcs: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}
        self.imports_httpx = False
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Import):
                for a in node.names:
                    self.imports[a.asname or a.name.split(".")[0]] = (
                        a.name if a.asname else a.name.split(".")[0]
                    )
                    self.imports_httpx |= a.name.split(".")[0] == "httpx"
            elif isinstance(node, ast.ImportFrom):
                base = _resolve(node.level, node.module, self.pkg)
                self.imports_httpx |= base.split(".")[0] == "httpx"
                for a in node.names:
                    self.imports[a.asname or a.name] = f"{base}.{a.name}"
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self.funcs.setdefault(node.name, node)


class Graph:
    def __init__(self, root: Path) -> None:
        self.mods = {m.name: m for m in (_Mod(root, p) for p in scan_set_lenient(root))}

    def find_mod(self, dotted: str) -> _Mod | None:
        for name, mod in self.mods.items():
            if name == dotted or name.endswith("." + dotted):
                return mod
        return None

    def resolve(
        self, call: ast.Call, mod: _Mod
    ) -> tuple[_Mod, ast.FunctionDef | ast.AsyncFunctionDef] | None:
        fn = call.func
        if isinstance(fn, ast.Name):
            if fn.id in mod.funcs:
                return mod, mod.funcs[fn.id]
            target = mod.imports.get(fn.id)
            if target and "." in target:
                m, _, n = target.rpartition(".")
                other = self.find_mod(m)
                if other and n in other.funcs:
                    return other, other.funcs[n]
        elif isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Name):
            if fn.value.id in ("self", "cls") and fn.attr in mod.funcs:
                return mod, mod.funcs[fn.attr]
            target = mod.imports.get(fn.value.id)
            other = self.find_mod(target) if target else None
            if other and fn.attr in other.funcs:
                return other, other.funcs[fn.attr]
        return None


def scan_set_lenient(root: Path) -> list[Path]:
    files = py_files(root)
    assert files, f"no files under {root}"
    return files


def _refs(node: ast.AST) -> set[str]:
    return {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}


def _dotted_root(fn: ast.expr, mod: _Mod) -> str:
    while isinstance(fn, ast.Attribute):
        fn = fn.value
    return mod.imports.get(fn.id, fn.id) if isinstance(fn, ast.Name) else ""


def reach(
    graph: Graph, mod: _Mod, func, tainted: frozenset[str], trail: str, seen: set, allow: set[str]
) -> list[str]:
    key = (mod.name, func.name, tainted)
    if key in seen:
        return []
    seen.add(key)
    live = set(tainted)
    for _ in range(5):
        for n in ast.walk(func):
            if isinstance(n, (ast.Assign, ast.AnnAssign, ast.AugAssign, ast.NamedExpr)):
                value = getattr(n, "value", None)
                if value is not None and _refs(value) & live:
                    tgts = n.targets if isinstance(n, ast.Assign) else [n.target]
                    for t in tgts:
                        live |= _refs(t)
    out: list[str] = []
    here = f"{trail} -> {mod.name}.{func.name}"
    for call in (n for n in ast.walk(func) if isinstance(n, ast.Call)):
        argvals = [*call.args, *(k.value for k in call.keywords)]
        hot = any(_refs(a) & live for a in argvals)
        fn = call.func
        name = fn.id if isinstance(fn, ast.Name) else getattr(fn, "attr", "")
        root_name = _dotted_root(fn, mod)
        if (
            (name in CODE_EXEC and isinstance(fn, ast.Name))
            or root_name in ("subprocess", "os.system", "os.popen")
            or (root_name == "os" and name in ("system", "popen"))
        ):
            out.append(f"{here}: code execution ({name})")
        if hot and (root_name == "httpx" or name == "safe_get" or root_name.endswith("safe_get")):
            out.append(f"{here}: tainted argument reaches an HTTP call ({name})")
        callee = graph.resolve(call, mod)
        if callee is None:
            continue
        cmod, cfunc = callee
        if (
            cmod.name.endswith("integrations.web_research")
            and cfunc.name == "research"
            and cmod.name not in allow
        ):
            out.append(f"{here}: reaches integrations.web_research.research")
        if hot and cmod.imports_httpx and cmod is not mod:
            out.append(f"{here}: tainted argument passed into HTTP client module {cmod.name}")
        params = [a.arg for a in cfunc.args.args if a.arg not in ("self", "cls")]
        mapped = {params[i] for i, a in enumerate(call.args) if i < len(params) and _refs(a) & live}
        mapped |= {k.arg for k in call.keywords if k.arg and _refs(k.value) & live}
        out += reach(graph, cmod, cfunc, frozenset(mapped), here, seen, allow)
    return out


def tool_entries(graph: Graph) -> list[tuple[_Mod, ast.FunctionDef | ast.AsyncFunctionDef]]:
    entries = []
    for mod in graph.mods.values():
        if "tests" in mod.pkg[:1]:
            continue
        for fn in mod.funcs.values():
            decos = [ast.unparse(d) for d in fn.decorator_list]
            if fn.name == "run_tool" or any(
                "tool" in d.split("(")[0].split(".")[-1].lower() for d in decos
            ):
                entries.append((mod, fn))
    return entries


def tool_findings(root: Path, allow: dict[str, str] | None = None) -> tuple[int, list[str]]:
    """Returns (number of tool entry points, findings). Findings empty means no static path."""
    graph = Graph(root)
    entries = tool_entries(graph)
    found: list[str] = []
    for mod, fn in entries:
        params = frozenset(
            a.arg for a in [*fn.args.args, *fn.args.kwonlyargs] if a.arg not in ("self", "cls")
        )
        found += reach(graph, mod, fn, params, "tool", set(), set(allow or {}))
        if set(params) & FORBIDDEN_SCHEMA_NAMES:
            found.append(
                f"{mod.name}.{fn.name}: schema exposes {set(params) & FORBIDDEN_SCHEMA_NAMES}"
            )
    for mod in graph.mods.values():
        for node in ast.walk(mod.tree):
            if (
                isinstance(node, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == "WORKER_TOOLS" for t in node.targets)
                and isinstance(node.value, ast.Dict)
            ):
                for v in node.value.values:
                    for elt in getattr(v, "elts", []):
                        if isinstance(elt, ast.Constant) and elt.value in FORBIDDEN_SCHEMA_NAMES:
                            found.append(f"{mod.name}: tool named {elt.value}")
    return len(entries), found


REGISTRY_MARKERS = ("WORKER_TOOLS", "@tool", "function_tool")


def has_registry_marker(root: Path) -> bool:
    # Test files name the markers as strings (this scan included); only product code counts.
    code = [p for p in py_files(root) if "tests" not in p.relative_to(root).parts]
    return any(m in p.read_text() for p in code for m in REGISTRY_MARKERS)
