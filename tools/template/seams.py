"""Locate the seams of an `adapt` file and hash what lies outside them.

A string seam is a `def`, `async def` or `class` of that name at any depth, or a module level
assignment to it. A `{key: name}` seam is an assignment to that name at module or class level.

A seam is cut only when it matches exactly once: its node's span, from the first decorator's
line, is replaced by a placeholder. Text after the node on the same line stays. A seam that
matches zero or several times cuts nothing, so deleting, renaming or duplicating one changes
the hash.

Plan: .claude/docs/plans/2027-01-02-scaffold-lock-write-guard.md, step 1.
"""

from __future__ import annotations

import ast
import codecs
import hashlib
from collections.abc import Iterator, Sequence
from typing import Any

ASSIGNMENTS = (ast.Assign, ast.AnnAssign)
DEFINITIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


def _assigns(node: ast.stmt, name: str) -> bool:
    if not isinstance(node, ASSIGNMENTS):
        return False
    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
    return any(isinstance(target, ast.Name) and target.id == name for target in targets)


def _matches(tree: ast.Module, seam: Any) -> tuple[str, list[ast.stmt]]:
    """The seam's label and every node it names."""
    if isinstance(seam, str):
        found = [n for n in ast.walk(tree) if isinstance(n, DEFINITIONS) and n.name == seam]
        return seam, found + [n for n in tree.body if _assigns(n, seam)]
    if isinstance(seam, dict) and isinstance(seam.get("key"), str):
        key = seam["key"]
        classes = [n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)]
        bodies: Iterator[ast.stmt] = (s for owner in (tree, *classes) for s in owner.body)
        return f"key:{key}", [n for n in bodies if _assigns(n, key)]
    raise ValueError(f"seam {seam!r} is neither a name nor {{key: name}}")


def _span(node: ast.stmt, starts: Sequence[int]) -> tuple[int, int]:
    """The byte range of `node`, decorators included. `starts` holds each line's offset."""
    decorators = getattr(node, "decorator_list", [])
    first = min([node.lineno, *(d.lineno for d in decorators)])
    assert node.end_lineno is not None and node.end_col_offset is not None
    return (
        starts[first - 1] + node.col_offset,
        starts[node.end_lineno - 1] + node.end_col_offset,
    )


def _cut(source: bytes, spans: Sequence[tuple[int, int, str]]) -> bytes:
    """`source` with each span replaced by a placeholder; nested spans merge."""
    merged: list[tuple[int, int, str]] = []
    for start, end, label in sorted(spans, key=lambda s: (s[0], -s[1], s[2])):
        if merged and start < merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end), merged[-1][2])
        else:
            merged.append((start, end, label))
    pieces: list[bytes] = []
    done = 0
    for start, end, label in merged:
        # A NUL byte cannot occur in Python source, so no file can spell a placeholder.
        pieces += [source[done:start], b"\0seam:" + label.encode("utf-8") + b"\0"]
        done = end
    return b"".join([*pieces, source[done:]])


def frozen_sha256(source: bytes, seams: Sequence[Any]) -> tuple[str, list[int]]:
    """The hash of `source` outside its seams, and the number of matches for each seam.

    Raises SyntaxError or ValueError when the source is not UTF-8 Python.
    """
    # ast counts columns in UTF-8 bytes of the text without its byte order mark.
    mark = codecs.BOM_UTF8 if source.startswith(codecs.BOM_UTF8) else b""
    body = source[len(mark) :]
    tree = ast.parse(body.decode("utf-8"))
    starts = [0]
    for line in body.splitlines(keepends=True):
        starts.append(starts[-1] + len(line))
    counts: list[int] = []
    spans: list[tuple[int, int, str]] = []
    for seam in seams:
        label, nodes = _matches(tree, seam)
        counts.append(len(nodes))
        if len(nodes) == 1:
            spans.append((*_span(nodes[0], starts), label))
    return hashlib.sha256(mark + _cut(body, spans)).hexdigest(), counts
