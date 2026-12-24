"""Inventory a source tree for the code plate of an architecture page.

Counting lines, listing exported names, working out which file imports which and
which test touches which file are jobs for code. The page author writes what each
file is *for*; everything else in the code plate comes from this script, so the
plate cannot drift from the tree by a typo.

    uv run python .claude/skills/proto-design/assets/code_inventory.py \
        <src-dir> [<src-dir> ...] --tests <tests-dir> [--alias @=web] \
        [--format md|json] [--rollup]

Python files are parsed with ``ast``. TypeScript and JavaScript files are read with
regular expressions, which miss re-exports through barrels (``export * from``) and
anything computed; the output says which reader was used so the gap is visible.

Standard library only, so it runs against any repo from this one.
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path

PY = {".py"}
TS = {".ts", ".tsx", ".js", ".jsx", ".mjs"}
SKIP_DIRS = {"node_modules", "__pycache__", ".next", "dist", "build", ".venv", ".git", "coverage"}
TEST_MARK = re.compile(r"(^|/)(tests?|__tests__)/|(^|/)test_[^/]+\.py$|\.(test|spec)\.[jt]sx?$|_test\.py$")

IS_TEST = re.compile(r"^test_.*\.py$|_test\.py$|\.(test|spec)\.[jt]sx?$")

TS_EXPORT = re.compile(
    r"^export\s+(?:default\s+)?(?:declare\s+)?(?:async\s+)?"
    r"(?:function\*?|const|let|var|class|type|interface|enum)\s+([A-Za-z_$][\w$]*)",
    re.M,
)
TS_EXPORT_LIST = re.compile(r"^export\s*(?:type\s*)?\{([^}]*)\}", re.M)
TS_EXPORT_DEFAULT = re.compile(r"^export\s+default\b", re.M)
TS_IMPORT = re.compile(r"""(?:from|import)\s*\(?\s*['"]([^'"]+)['"]""")
# `import type … from` and `export type … from` are erased by the compiler: they are a
# dependency for a reader, but they cannot make an import cycle at run time.
TS_TYPE_ONLY = re.compile(r"""^[ \t]*(?:import|export)\s+type\b[^;'"]*?from\s*['"]([^'"]+)['"]""", re.M)
TS_COMMENT = re.compile(r"/\*.*?\*/|(?<![:'\"`])//[^\n]*", re.S)


@dataclass
class FileInfo:
    path: str
    lines: int
    reader: str
    doc: str = ""
    exports: list[str] = field(default_factory=list)
    imports: list[str] = field(default_factory=list)  # internal, as paths
    external: list[str] = field(default_factory=list)
    entry: bool = False
    layer: int | None = None
    imported_by: int = 0
    tests: list[str] = field(default_factory=list)


def walk(root: Path) -> list[Path]:
    out = []
    for p in sorted(root.rglob("*")):
        if any(part in SKIP_DIRS for part in p.parts):
            continue
        if p.is_file() and p.suffix in PY | TS and not p.name.endswith(".d.ts"):
            out.append(p)
    return out


def first_line(text: str | None) -> str:
    if not text:
        return ""
    for line in text.strip().splitlines():
        line = line.strip(" */#")
        if line:
            return line[:160]
    return ""


def read_python(path: Path, text: str) -> tuple[str, list[str], list[tuple[str, int]], bool]:
    """Return doc, exported names, raw imports as (dotted, level), has-main."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return "", [], [], False
    doc = first_line(ast.get_docstring(tree))
    names: list[str] = []
    declared: list[str] | None = None
    raw: list[tuple[str, int]] = []
    entry = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            raw += [(a.name, 0) for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            # one entry per imported name; the resolver falls back to the package
            # itself only when the name is not a submodule
            raw += [(f"{base}.{a.name}" if base else a.name, node.level) for a in node.names]
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if not node.name.startswith("_"):
                names.append(node.name + ("()" if not isinstance(node, ast.ClassDef) else ""))
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name):
                    if t.id == "__all__" and isinstance(node.value, (ast.List, ast.Tuple)):
                        declared = [e.value for e in node.value.elts if isinstance(e, ast.Constant)]
                    elif t.id.isupper() and not t.id.startswith("_"):
                        names.append(t.id)
        elif isinstance(node, ast.If):
            src = ast.unparse(node.test)
            if "__name__" in src and "__main__" in src:
                entry = True
    if declared is not None:
        names = declared
    return doc, names, raw, entry


def read_ts(text: str) -> tuple[str, list[str], list[str], bool, set[str]]:
    """Return doc, exported names, imported specifiers, has-main, type-only specifiers."""
    doc = ""
    m = re.match(r"\s*(?:/\*\*?(.*?)\*/|//(.*))", text, re.S)
    if m:
        doc = first_line(m.group(1) or m.group(2))
    names = TS_EXPORT.findall(text)
    for group in TS_EXPORT_LIST.findall(text):
        for part in group.split(","):
            part = part.strip()
            if part:
                names.append(part.split(" as ")[-1].strip())
    if TS_EXPORT_DEFAULT.search(text) and "default" not in names:
        names.append("default")
    seen: dict[str, None] = {}
    for n in names:
        seen.setdefault(n)
    # comments are dropped first: "import from './x'" in a comment is not an import
    code = TS_COMMENT.sub("", text)
    value = set(TS_IMPORT.findall(TS_TYPE_ONLY.sub("", code)))
    type_only = set(TS_TYPE_ONLY.findall(code)) - value
    return doc, list(seen), sorted(value | type_only), False, type_only


def resolve_ts(spec: str, here: Path, aliases: dict[str, Path], known: set[Path]) -> Path | None:
    if spec.startswith("."):
        base = (here.parent / spec).resolve()
    else:
        for prefix, target in aliases.items():
            if spec == prefix or spec.startswith(prefix + "/"):
                base = (target / spec[len(prefix):].lstrip("/")).resolve()
                break
        else:
            return None
    for cand in [base, *[base.with_name(base.name + e) for e in TS], *[base / f"index{e}" for e in TS]]:
        if cand in known:
            return cand
    return None


def python_module_index(files: list[Path], roots: list[Path]) -> dict[str, Path]:
    """Map every dotted name a file can be imported by to its path."""
    index: dict[str, Path] = {}
    for f in files:
        if f.suffix not in PY:
            continue
        for root in roots:
            for base in (root, root.parent):
                try:
                    rel = f.relative_to(base).with_suffix("")
                except ValueError:
                    continue
                parts = list(rel.parts)
                if parts[-1] == "__init__":
                    parts = parts[:-1]
                if parts:
                    index.setdefault(".".join(parts), f)
    return index


def resolve_py(dotted: str, level: int, here: Path, index: dict[str, Path], known: set[Path]) -> Path | None:
    if level:
        base = here.parent
        for _ in range(level - 1):
            base = base.parent
        cand = base.joinpath(*dotted.split(".")) if dotted else base
        for c in (cand.with_suffix(".py"), cand / "__init__.py"):
            if c in known:
                return c
        return None
    parts = dotted.split(".")
    while parts:
        hit = index.get(".".join(parts))
        if hit:
            return hit
        parts.pop()
    return None


def layers(graph: dict[str, set[str]]) -> tuple[dict[str, int], list[list[str]]]:
    """Longest-path depth in the import graph. Only a file that is itself on a cycle gets
    no layer; a file that merely imports one is layered above the whole cycle."""
    sys.setrecursionlimit(10000)
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    on_stack: set[str] = set()
    stack: list[str] = []
    comp_of: dict[str, int] = {}
    comps: list[list[str]] = []

    def strong(v: str) -> None:  # Tarjan: strongly connected components
        index[v] = low[v] = len(index)
        stack.append(v)
        on_stack.add(v)
        for w in sorted(graph.get(v, ())):
            if w not in index:
                strong(w)
                low[v] = min(low[v], low[w])
            elif w in on_stack:
                low[v] = min(low[v], index[w])
        if low[v] == index[v]:
            comp: list[str] = []
            while True:
                w = stack.pop()
                on_stack.discard(w)
                comp_of[w] = len(comps)
                comp.append(w)
                if w == v:
                    break
            comps.append(sorted(comp))

    for n in sorted(graph):
        if n not in index:
            strong(n)
    cdepth: dict[int, int] = {}

    def depth_of(c: int) -> int:
        if c not in cdepth:
            cdepth[c] = 0  # a component never depends on itself in the condensation
            below = {comp_of[d] for n in comps[c] for d in graph.get(n, ()) if d in comp_of} - {c}
            cdepth[c] = max((depth_of(b) + 1 for b in below), default=0)
        return cdepth[c]

    cycles = [c for c in comps if len(c) > 1 or c[0] in graph.get(c[0], ())]
    cyclic = {n for c in cycles for n in c}
    depth = {n: depth_of(comp_of[n]) for n in graph if n not in cyclic}
    return depth, sorted(cycles)


def build(src: list[Path], tests: list[Path], aliases: dict[str, Path], rel_to: Path) -> dict:
    src_files = [f for root in src for f in walk(root)]
    test_files = [f for root in tests for f in walk(root)]
    # tests living inside the source tree are tests, not source
    inline_tests = [f for f in src_files if TEST_MARK.search(f.as_posix())]
    src_files = [f for f in src_files if f not in inline_tests]
    test_files = sorted(set(test_files + inline_tests))

    known = {f.resolve() for f in src_files + test_files}
    index = python_module_index([f.resolve() for f in src_files], [r.resolve() for r in src])

    def rel(p: Path) -> str:
        try:
            return p.resolve().relative_to(rel_to.resolve()).as_posix()
        except ValueError:
            return p.as_posix()

    def scan(f: Path) -> tuple[FileInfo, set[Path], set[Path]]:
        text = f.read_text(encoding="utf-8", errors="replace")
        fr = f.resolve()
        deps: set[Path] = set()
        erased: set[Path] = set()  # reached by a type-only import alone
        ext: set[str] = set()
        if f.suffix in PY:
            doc, names, raw, entry = read_python(f, text)
            for dotted, level in raw:
                hit = resolve_py(dotted, level, fr, index, known)
                if hit and hit != fr:
                    deps.add(hit)
                elif not level and dotted:
                    ext.add(dotted.split(".")[0])
            reader = "ast"
        else:
            doc, names, raw_ts, entry, type_only = read_ts(text)
            for spec in raw_ts:
                hit = resolve_ts(spec, fr, aliases, known)
                if hit and hit != fr:
                    deps.add(hit)
                    if spec in type_only:
                        erased.add(hit)
                elif not spec.startswith("."):
                    ext.add(spec.split("/")[0] if not spec.startswith("@") else "/".join(spec.split("/")[:2]))
            reader = "regex"
        info = FileInfo(path=rel(f), lines=text.count("\n") + (0 if text.endswith("\n") or not text else 1),
                        reader=reader, doc=doc, exports=names, entry=entry, external=sorted(ext))
        return info, deps, erased

    infos: dict[Path, FileInfo] = {}
    graph: dict[str, set[str]] = {}
    runtime: dict[str, set[str]] = {}  # without type-only imports: what layers and cycles use
    src_set = {f.resolve() for f in src_files}
    for f in src_files:
        info, deps, erased = scan(f)
        infos[f.resolve()] = info
        internal = sorted(rel(d) for d in deps if d in src_set)
        info.imports = internal
        graph[info.path] = set(internal)
        runtime[info.path] = {rel(d) for d in deps if d in src_set and d not in erased}
    for info in infos.values():
        info.external = [e for e in info.external if e not in sys.stdlib_module_names]

    depth, cycles = layers(runtime)
    by_path = {i.path: i for i in infos.values()}
    for path, d in depth.items():
        by_path[path].layer = d
    for deps in graph.values():
        for d in deps:
            by_path[d].imported_by += 1

    covered: dict[str, set[str]] = defaultdict(set)
    # a helper under tests/ (fixtures, conftest) is not a test: follow it one hop, so
    # a test that reaches a module through a fixture still counts, but do not list it
    test_deps = {t.resolve(): scan(t)[1] for t in test_files}
    for t in test_files:
        if not IS_TEST.search(t.name):
            continue
        reach = set(test_deps[t.resolve()])
        for d in list(reach):
            reach |= test_deps.get(d, set())
        for d in reach:
            if d in src_set:
                covered[rel(d)].add(rel(t))
    for path, ts in covered.items():
        by_path[path].tests = sorted(ts)

    files = sorted(by_path.values(), key=lambda i: (i.layer if i.layer is not None else 99, i.path))
    return {
        "roots": [rel(r) for r in src],
        "files": [asdict(i) for i in files],
        "cycles": cycles,
        "totals": {
            "files": len(files),
            "lines": sum(i.lines for i in files),
            "test_files": sum(1 for t in test_files if IS_TEST.search(t.name)),
            "untested": sum(1 for i in files if not i.tests),
            "layers": (max((i.layer for i in files if i.layer is not None), default=-1) + 1),
        },
    }


def rollup(inv: dict, depth: int) -> list[dict]:
    groups: dict[str, dict] = {}
    for f in inv["files"]:
        parts = f["path"].split("/")
        key = "/".join(parts[:-1][: depth + len(inv["roots"][0].split("/"))]) or "."
        g = groups.setdefault(key, {"dir": key, "files": 0, "lines": 0, "exports": 0, "untested": 0})
        g["files"] += 1
        g["lines"] += f["lines"]
        g["exports"] += len(f["exports"])
        g["untested"] += 0 if f["tests"] else 1
    return sorted(groups.values(), key=lambda g: g["dir"])


def to_md(inv: dict, roll: list[dict] | None) -> str:
    t = inv["totals"]
    out = [
        f"{t['files']} files, {t['lines']} lines, {t['layers']} import layers, "
        f"{t['test_files']} test files, {t['untested']} source files no test imports.",
        "",
    ]
    if roll is not None:
        out += ["| Directory | Files | Lines | Exports | No test imports |", "|---|--:|--:|--:|--:|"]
        out += [f"| `{g['dir']}` | {g['files']} | {g['lines']} | {g['exports']} | {g['untested']} |" for g in roll]
        out.append("")
    else:
        out += ["| Layer | File | Lines | Exports | Imports (internal) | Imported by | Tests |",
                "|--:|---|--:|---|---|--:|---|"]
        for f in inv["files"]:
            name = lambda p: p.rsplit("/", 1)[-1]  # noqa: E731
            ex = ", ".join(f["exports"][:8]) + (f" +{len(f['exports']) - 8}" if len(f["exports"]) > 8 else "")
            out.append(
                f"| {'cycle' if f['layer'] is None else f['layer']} | `{f['path']}`{' (entry)' if f['entry'] else ''} "
                f"| {f['lines']} | {ex or 'none'} | {', '.join(name(i) for i in f['imports']) or 'none'} "
                f"| {f['imported_by']} | {', '.join(name(x) for x in f['tests']) or '**none**'} |"
            )
        out.append("")
    if inv["cycles"]:
        out.append("Import cycles: " + "; ".join(" -> ".join(c) for c in inv["cycles"]))
    readers = {f["reader"] for f in inv["files"]}
    if "regex" in readers:
        out.append("TypeScript/JavaScript read by regex: barrel re-exports (`export * from`) and "
                   "computed imports are not followed, so 'Imported by' and 'Tests' undercount there.")
    return "\n".join(out)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("src", nargs="+", type=Path)
    ap.add_argument("--tests", nargs="*", type=Path, default=[])
    ap.add_argument("--alias", action="append", default=[], help="TS path alias, e.g. @=web")
    ap.add_argument("--rel-to", type=Path, default=None, help="print paths relative to this dir")
    ap.add_argument("--format", choices=["md", "json"], default="md")
    ap.add_argument("--rollup", type=int, nargs="?", const=1, default=None,
                    help="one row per directory, N levels below the source root (default 1)")
    a = ap.parse_args()
    for p in a.src + a.tests:
        if not p.exists():
            print(f"not found: {p}", file=sys.stderr)
            return 2
    aliases = {}
    for item in a.alias:
        k, _, v = item.partition("=")
        aliases[k] = Path(v).resolve()
    rel_to = a.rel_to or Path.cwd()
    inv = build(a.src, a.tests, aliases, rel_to)
    roll = rollup(inv, a.rollup) if a.rollup is not None else None
    if a.format == "json":
        if roll is not None:
            inv["rollup"] = roll
        print(json.dumps(inv, indent=2))
    else:
        print(to_md(inv, roll))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
