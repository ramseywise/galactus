"""Read-only loader for canon: skills, specs and the template.

Cuts files on ``## `` and ``### `` headings. Strips YAML frontmatter and any line containing
``$ARGUMENTS``. Heading-like lines inside fenced code blocks (``` or ~~~) are content, not
boundaries (A6). Never summarises, never writes: this module has no write function.

Reference pointers: a loaded section that holds a line ``read references/<file>.md first``
(how a split skill points at moved text) gets that file's text inlined, resolved relative to
the file being loaded, so callers see the full text. A pointer to a missing file raises
``PointerUnresolved``; it never returns the bare pointer.
"""

from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass
from pathlib import Path

ALLOWED = (".claude/skills", ".claude/specs", "template", "copier.yaml")
DURABLE_PREFIX = "**Durable question:**"
_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*$")
_POINTER = re.compile(r"\bread (references/[\w./-]+\.md) first\b")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")


class SectionNotFound(LookupError):
    """A (file, heading) key matched no heading."""


class SectionAmbiguous(LookupError):
    """A (file, heading) key matched more than one heading."""


class PointerUnresolved(FileNotFoundError):
    """A ``read references/<file>.md first`` pointer names a file that cannot be read."""


class ReadNotAllowed(PermissionError):
    """The path is outside the roots canon may be read from."""


@dataclass(frozen=True)
class Section:
    file: str
    heading: str
    text: str
    sha256: str
    est_tokens: int


def repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _make(file: str, heading: str, text: str) -> Section:
    return Section(
        file=file,
        heading=heading,
        text=text,
        sha256=hashlib.sha256(text.encode()).hexdigest(),
        est_tokens=math.ceil(len(text.encode()) / 4),
    )


def _read_allowed(file: str, root: Path | None) -> list[str]:
    base = (root or repo_root()).resolve()
    target = (base / file).resolve()
    allowed = [(base / a).resolve() for a in ALLOWED]
    if not any(target == a or target.is_relative_to(a) for a in allowed):
        raise ReadNotAllowed(f"{file} is outside the readable roots {ALLOWED}")
    with open(target, encoding="utf-8") as fh:  # read-only
        lines = fh.read().splitlines()
    if lines and lines[0].strip() == "---":
        for i in range(1, len(lines)):
            if lines[i].strip() == "---":
                lines = lines[i + 1 :]
                break
    return [ln for ln in lines if "$ARGUMENTS" not in ln]


Fence = tuple[str, int]  # (marker character, opener length)


def track_fence(line: str, fence: Fence | None) -> tuple[Fence | None, bool]:
    """Advance the fenced-code state over one line: (new state, whether the line is a fence).

    CommonMark: a closing fence is the same character, at least as long as the opener, with
    nothing after it but whitespace (so a line such as "```python" never closes a block).
    """
    m = _FENCE.match(line)
    if not m:
        return fence, False
    marker = m.group(1)
    if fence is None:
        return (marker[0], len(marker)), True
    if marker[0] == fence[0] and len(marker) >= fence[1] and line.strip() == marker:
        return None, True
    return fence, True


def _headings(lines: list[str]) -> list[tuple[int, int, str]]:
    """(line index, level, text) for headings outside fenced code blocks."""
    out = []
    fence: Fence | None = None
    for i, line in enumerate(lines):
        fence, is_fence = track_fence(line, fence)
        if is_fence:
            continue
        if fence is not None:
            continue
        h = _HEADING.match(line)
        if h:
            out.append((i, len(h.group(1)), h.group(2)))
    return out


def _expand_pointers(body: list[str], file: str, root: Path | None) -> list[str]:
    """Inline the file named by each pointer line (outside fences) after that line."""
    out: list[str] = []
    fence: Fence | None = None
    last_heading = ""
    for line in body:
        out.append(line)
        fence, is_fence = track_fence(line, fence)
        if is_fence or fence is not None:
            continue
        if _HEADING.match(line):
            last_heading = line
            continue
        m = _POINTER.search(line)
        if not m:
            continue
        target = str(Path(file).parent / m.group(1))
        try:
            text = _read_allowed(target, root)
        except FileNotFoundError as e:
            raise PointerUnresolved(f"{file}: pointer to {m.group(1)} does not resolve") from e
        if text and text[0] == last_heading:
            text = text[1:]  # the reference repeats the heading the pointer sits under
        out.extend(text)
    return out


def load_section(
    file: str, heading: str, *, exclude: tuple[str, ...] = (), root: Path | None = None
) -> Section:
    lines = _read_allowed(file, root)
    heads = [h for h in _headings(lines) if h[1] in (2, 3)]
    matches = [h for h in heads if h[2].startswith(heading)]
    if not matches:
        raise SectionNotFound(f"{file}: no heading starts with {heading!r}")
    if len(matches) > 1:
        found = [m[2] for m in matches]
        raise SectionAmbiguous(f"{file}: {heading!r} matches {len(matches)} headings: {found}")
    start, level, _ = matches[0]
    end = len(lines)
    for idx, lvl, _text in heads:
        if idx > start and lvl <= level:
            end = idx
            break
    body = _expand_pointers(lines[start:end], file, root)
    if exclude:
        kept: list[str] = []
        skipping = False
        child_starts = {
            idx: (lvl, txt) for idx, lvl, txt in _headings(body) if idx > 0 and lvl in (2, 3)
        }
        for off, line in enumerate(body):
            if off in child_starts:
                lvl, txt = child_starts[off]
                skipping = lvl > level and any(txt.startswith(e) for e in exclude)
            if not skipping:
                kept.append(line)
        body = kept
    return _make(file, heading, "\n".join(body).strip("\n") + "\n")


def load_file(file: str, *, root: Path | None = None) -> Section:
    lines = _read_allowed(file, root)
    return _make(file, "", "\n".join(lines).strip("\n") + "\n")


def durable_question(file: str, *, root: Path | None = None) -> Section:
    for line in _read_allowed(file, root):
        if line.startswith(DURABLE_PREFIX):
            return _make(file, "Durable question", line + "\n")
    raise SectionNotFound(f"{file}: no {DURABLE_PREFIX} line")
