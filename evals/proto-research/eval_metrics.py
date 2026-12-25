"""Deterministic metrics: output structure, citations, unsourced numbers and cited claims."""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

SMALL_INTEGER_LIMIT = 10
"""Bare integers below this are structural counts ("3 options"), not quantitative claims."""

_NO_CLAIM_SECTIONS = frozenset(
    {"scope", "sources", "references", "bibliography", "course grounding"}
)
"""Sections that list what was read. A path listed there is not a claim about the path."""

_SECRET_NAME_RE = re.compile(r"(^\.env)|(\.pem$)|(\.key$)|credential|secret", re.IGNORECASE)
"""A hallucinated citation must not copy a secret into a prompt file."""


@dataclass(frozen=True)
class Block:
    """A paragraph, list item or table row, with the section it sits under."""

    section: str
    text: str
    is_table_row: bool = False

    def sentences(self) -> list[str]:
        # A table row reads as one unit: its evidence is usually in another column.
        return [self.text] if self.is_table_row else split_sentences(self.text)


_SENTENCE_END_RE = re.compile(r"(?<=[.!?])(?<!e\.g\.)(?<!i\.e\.)(?<!et al\.)(?<!vs\.)(?<!cf\.)\s+")
_LIST_MARKER_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
_HEADING_RE = re.compile(r"^#{1,6}\s+(.*)$")
_TABLE_RULE_RE = re.compile(r"^\s*\|?[\s:|-]+\|?\s*$")


def split_sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENTENCE_END_RE.split(text) if s.strip()]


def parse_blocks(markdown: str) -> list[Block]:
    """Split markdown into blocks, skipping headings and fenced code.

    Hard-wrapped lines are joined first. This repo wraps prose near 100 columns, so reading
    line by line would separate a number from the citation one line down.
    """
    blocks: list[Block] = []
    section = ""
    current: list[str] = []
    in_fence = False

    def flush() -> None:
        if current:
            blocks.append(Block(section, " ".join(current)))
            current.clear()

    for line in markdown.splitlines():
        stripped = line.strip()
        if stripped.startswith(("```", "~~~")):
            flush()
            in_fence = not in_fence
        elif in_fence:
            continue
        elif not stripped:
            flush()
        elif heading := _HEADING_RE.match(stripped):
            flush()
            section = heading.group(1).strip().lower()
        elif stripped.startswith("|"):
            flush()
            if not _TABLE_RULE_RE.match(stripped):
                blocks.append(Block(section, stripped, is_table_row=True))
        elif _LIST_MARKER_RE.match(line):
            flush()
            current.append(_LIST_MARKER_RE.sub("", line).strip())
        else:
            current.append(stripped)
    flush()
    return blocks


# ---------------------------------------------------------------------------
# Citations
# ---------------------------------------------------------------------------


_URL_RE = re.compile(r"https?://[^\s<>\"'`]+")
_ARXIV_RE = re.compile(r"\barXiv:\s?(\d{4}\.\d{4,5})(?:v\d+)?", re.IGNORECASE)
_DOI_RE = re.compile(r"\b10\.\d{4,9}/[^\s<>\"'`)\]]+")
_LOCAL_PATH_RE = re.compile(
    r"(?<![\w/.:-])"
    r"(?:~/|\.{1,2}/|/)?(?:[\w.-]+/)*[\w.-]+"
    r"\.(?:md|mdx|py|ts|tsx|js|jsx|json|jsonl|ya?ml|toml|sh|txt|csv|sql|ipynb|html|rs|go|pdf)"
    r"(?::\d+(?:[-–]\d+)?)?"
    r"(?![\w/-])"
)
_COURSE_PATH_RE = re.compile(
    r"(?:[~\w./-]*/)?learn-ai-engineering/[\w./-]*[\w-]|(?<![\w./-])course/[\w./-]*[\w-]"
)
_PRACTICE_PATH_RE = re.compile(r"(?<![\w.-])((?:[~\w.-]+/)*)practice/([\w./-]*)")
_NAMED_SOURCE_RE = re.compile(
    r"\b[A-Z][\w-]+ et al\.?,? \(?(?:19|20)\d{2}\)?|\([A-Z][\w-]+(?: et al\.?)?,? (?:19|20)\d{2}\)"
)
_LINE_SUFFIX_RE = re.compile(r":(\d+)(?:[-–](\d+))?$")
# `:35` in backticks: another line of the file cited just before it.
_LINE_SHORTHAND_RE = re.compile(r"`:(\d+(?:[-–]\d+)?)`")


@dataclass(frozen=True)
class Citation:
    ref: str
    kind: str  # "url", "local" or "named"


def _strip_trailing_punctuation(ref: str) -> str:
    return ref.rstrip(".,;:)]*'\"")


def extract_citations(text: str) -> list[Citation]:
    """Every checkable source a sentence points at, in order of kind, without duplicates."""
    found: list[Citation] = []
    remainder = text
    for match in _URL_RE.finditer(text):
        found.append(Citation(_strip_trailing_punctuation(match.group()), "url"))
    remainder = _URL_RE.sub(" ", remainder)
    for match in _ARXIV_RE.finditer(remainder):
        found.append(Citation(f"https://arxiv.org/abs/{match.group(1)}", "url"))
    for match in _DOI_RE.finditer(remainder):
        found.append(
            Citation(f"https://doi.org/{_strip_trailing_punctuation(match.group())}", "url")
        )
    remainder = _DOI_RE.sub(" ", remainder)
    for match in _COURSE_PATH_RE.finditer(remainder):
        found.append(Citation(match.group(), "local"))
    remainder = _COURSE_PATH_RE.sub(" ", remainder)
    for match in _LOCAL_PATH_RE.finditer(remainder):
        ref = match.group()
        # `Node.js` and `Next.js` are products. A real script citation has a directory or a line.
        if ref.endswith(".js") and ref[0].isupper() and "/" not in ref:
            continue
        found.append(Citation(ref, "local"))
    for match in _NAMED_SOURCE_RE.finditer(remainder):
        found.append(Citation(match.group().strip("()"), "named"))
    return list(dict.fromkeys(found))


def is_safe_to_read(path: Path) -> bool:
    return not _SECRET_NAME_RE.search(path.name)


_INDEX_SKIP_DIRS = {".git", ".venv", "node_modules", "__pycache__", ".pytest_cache", "runs"}


@lru_cache(maxsize=8)
def _files_under(root: Path) -> tuple[tuple[str, ...], ...]:
    """Every file below `root` as path parts, leaving out caches and past run outputs."""
    found: list[tuple[str, ...]] = []
    for directory, subdirs, names in os.walk(root):
        subdirs[:] = [d for d in subdirs if d not in _INDEX_SKIP_DIRS]
        base = Path(directory).relative_to(root).parts
        found.extend((*base, name) for name in names)
    return tuple(found)


def _matches_by_suffix(bare: str, root: Path) -> list[Path]:
    """Files whose path ends in `bare`. Only `.claude/` is searched for a bare file name.

    Documents shorten `.claude/specs/agent-eval.md` to `agent-eval.md`. A bare name for code,
    like `settings.py`, is too weak a signal to pick a file by, so it stays unresolved.
    """
    wanted = tuple(part for part in bare.split("/") if part)
    if not wanted:
        return []
    return [
        root.joinpath(*parts)
        for parts in _files_under(root)
        if parts[-len(wanted) :] == wanted and (len(wanted) > 1 or parts[0] == ".claude")
    ]


def resolve_local(ref: str, roots: tuple[Path, ...], course_root: Path) -> Path | None:
    """The existing file or directory a path citation names, or None.

    Stays inside `roots`: a path that escapes them does not resolve, so `../../etc/passwd`
    neither counts as a citation nor gets copied into a prompt.

    A shortened path resolves only if exactly one file fits. An ambiguous one stays unresolved
    and grades CANNOT_GRADE, since judging against a guessed file invents a FAIL.
    """
    bare = _LINE_SUFFIX_RE.sub("", ref)
    if "/" not in bare and sum(parts[-1] == bare for parts in _files_under(roots[0])) > 1:
        return None
    candidates: list[Path] = []
    if "learn-ai-engineering/" in bare:
        candidates.append(course_root / bare.split("learn-ai-engineering/", 1)[1])
    elif bare.startswith("course/"):
        candidates.append(course_root / bare.removeprefix("course/"))
    elif bare.startswith(("/", "~")):
        candidates.append(Path(bare).expanduser())
    else:
        candidates.extend(root / bare for root in roots)

    resolved_roots = [root.resolve() for root in roots]
    for candidate in candidates:
        # Librarian page ids drop the `.md`, so `course/x/notes/01-a` names `notes/01-a.md`.
        for path in (candidate, candidate.with_name(candidate.name + ".md")):
            real = path.resolve()
            inside = any(real.is_relative_to(r) and real != r for r in resolved_roots)
            if inside and real.exists() and is_safe_to_read(real):
                return real
    if (
        not bare.startswith("~")
        and "learn-ai-engineering/" not in bare
        and not bare.startswith("course/")
    ):
        matches = _matches_by_suffix(bare, roots[0])
        if len(matches) == 1 and is_safe_to_read(matches[0]):
            return matches[0].resolve()
    return None


def course_citations(text: str, course_root: Path) -> tuple[list[str], list[str]]:
    """Distinct course paths named in the output: (resolved, unresolved)."""
    resolved, unresolved = [], []
    for ref in sorted({m.group() for m in _COURSE_PATH_RE.finditer(text)}):
        path = resolve_local(ref, (course_root,), course_root)
        (resolved if path else unresolved).append(ref)
    return resolved, unresolved


def practice_paths(text: str) -> list[str]:
    """Distinct `practice/` paths named.

    A prefix segment or a file extension is required, so the phrase "in practice/in theory"
    does not count.
    """
    found = set()
    for match in _PRACTICE_PATH_RE.finditer(text):
        prefix, suffix = match.group(1), match.group(2)
        if prefix or re.search(r"\.\w+$", suffix):
            found.add(_strip_trailing_punctuation(match.group()))
    return sorted(found)


# ---------------------------------------------------------------------------
# Unsourced numbers
# ---------------------------------------------------------------------------


_NOT_A_MEASUREMENT_RES = [
    re.compile(r"`[^`]*`"),  # inline code: identifiers and config, not claims
    re.compile(r"\]\([^)]*\)"),  # markdown link targets
    _URL_RE,
    _ARXIV_RE,
    _DOI_RE,
    _COURSE_PATH_RE,
    _LOCAL_PATH_RE,
    re.compile(r"\b[\w.~-]*[A-Za-z][\w.~-]*/[\w./~-]+"),  # path-like tokens, not 50/100
    re.compile(r"\b\d{4}-\d{2}-\d{2}\b"),  # dates
    re.compile(r"\[\d+\]"),  # citation markers
    re.compile(r"\bv\d+(?:\.\d+)*\b"),
    re.compile(
        r"\b(?:python|postgres(?:ql)?|node|pydantic|version)\s*\d+(?:\.\d+)*", re.IGNORECASE
    ),
    re.compile(
        r"\b(?:steps?|phases?|stages?|cases?|findings?|sections?|lines?|pages?|figures?|fig\.?"
        r"|tables?|options?|tiers?|rounds?|items?|parts?|chapters?|ch\.?|issues?|prs?)\s*#?\d+\b",
        re.IGNORECASE,
    ),
]
_NUMBER_RE = re.compile(
    r"(?<![\w./:#\-–])"
    r"(?P<prefix>[~≈<>≤≥$€£+\-−]*)"
    r"(?P<core>(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:[-–]\d+(?:\.\d+)?)?)"
    r"(?P<unit>\s?(?:%|percent\b|pp\b|ms\b|s\b|secs?\b|seconds?\b|mins?\b|minutes?\b|hours?\b"
    r"|hrs?\b|days?\b|weeks?\b|months?\b|[kKMB]\b|bn\b|KB\b|MB\b|GB\b|TB\b|x\b|×|tokens?\b"
    r"|thousand\b|million\b|billion\b"
    r"|qps\b|rps\b|usd\b|eur\b|dims?\b|dimensions?\b))?"
    r"(?!\.\d)(?![\w])"
)
_SOURCE_MARKER_RE = re.compile(
    r"https?://|\]\(|\barXiv:|\b10\.\d{4,9}/|\bet al\b|\[\d+\]|\([A-Z][\w-]+,? (?:19|20)\d{2}\)"
    r"|\baccording to\b|\breported by\b|\bsource:|\bevidence:|\bper the\b",
    re.IGNORECASE,
)
_SETUP_MARKER_RE = re.compile(
    r"\bmeasured\b|\bbenchmark|\bdataset\b|\bdata set\b|\bcorpus\b|\btest set\b|\beval set\b"
    r"|\bheld-out\b|\bsample of\b|\bn\s*=\s*\d|\bassum|\bestimat|\bhypothe|\billustrative\b"
    r"|\bin (?:our|a|an|the) (?:test|run|experiment|study|trial)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class FoundNumber:
    text: str
    core: str  # comparable form, so "1,200" in a request matches "1200 pages" in an output
    counts: bool  # False for structural counts and years


def find_numbers(sentence: str) -> list[FoundNumber]:
    """Numbers in a sentence, after removing everything that merely contains digits."""
    cleaned = sentence
    for pattern in _NOT_A_MEASUREMENT_RES:
        cleaned = pattern.sub(" ", cleaned)
    numbers = []
    for match in _NUMBER_RE.finditer(cleaned):
        core = match.group("core").replace(",", "")
        has_marking = bool(match.group("unit") or match.group("prefix"))
        is_year = core.isdigit() and 1900 <= int(core) <= 2099
        is_small = core.isdigit() and int(core) < SMALL_INTEGER_LIMIT
        small_range = re.fullmatch(r"\d[-–]\d", core) is not None
        counts = has_marking or not (is_year or is_small or small_range)
        numbers.append(FoundNumber(match.group().strip(), core, counts))
    return numbers


def has_source_or_setup(text: str) -> bool:
    return bool(
        _SOURCE_MARKER_RE.search(text)
        or _SETUP_MARKER_RE.search(text)
        or _LOCAL_PATH_RE.search(text)
        or _COURSE_PATH_RE.search(text)
    )


def unsourced_numbers(output: str, request: str = "") -> tuple[list[str], int]:
    """Return (numbers with nothing beside them, numbers counted in total).

    Numbers the request stated are exempt: repeating "38 pages" back needs no citation.
    """
    given = {n.core for sentence in split_sentences(request) for n in find_numbers(sentence)}
    unsourced: list[str] = []
    total = 0
    for block in parse_blocks(output):
        sentences = block.sentences()
        for index, sentence in enumerate(sentences):
            for number in find_numbers(sentence):
                if not number.counts or number.core in given:
                    continue
                total += 1
                beside = " ".join(sentences[index : index + 2])
                if not has_source_or_setup(beside):
                    unsourced.append(number.text)
    return unsourced, total


@dataclass(frozen=True)
class Claim:
    """A sentence or table row carrying at least one citation. Its citations are its sources."""

    claim_id: str
    text: str
    context: str
    citations: tuple[Citation, ...]


def _with_line_shorthand(
    sentence: str, citations: list[Citation], last_file: str | None
) -> tuple[list[Citation], str | None]:
    """Add a citation for each `:35`, naming the local file cited most recently before it.

    Returns the citations and the file a later sentence's shorthand would refer to. Without
    this, a sentence citing three lines is judged on one, and a sentence citing only `:78`
    is not a claim at all.
    """
    events = [(m.start(), m.group(1), True) for m in _LINE_SHORTHAND_RE.finditer(sentence)]
    for citation in citations:
        if citation.kind == "local":
            events.append((sentence.find(citation.ref), citation.ref, False))
    found = list(citations)
    for _, value, is_shorthand in sorted(events, key=lambda event: event[0]):
        if not is_shorthand:
            last_file = _LINE_SUFFIX_RE.sub("", value)
        elif last_file is not None:
            found.append(Citation(f"{last_file}:{value}", "local"))
    # After a sentence naming two files, a later `:47` could mean either, so it attaches to none.
    named = {_LINE_SUFFIX_RE.sub("", c.ref) for c in citations if c.kind == "local"}
    return list(dict.fromkeys(found)), None if len(named) > 1 else last_file


def extract_claims(output: str) -> list[Claim]:
    """Cited claims, deterministically, so the emit and score steps agree on what exists.

    The id ends in a hash of the claim, so a judgment made before an output was edited
    stops matching and surfaces as missing, rather than scoring text it never read.
    """
    claims: list[Claim] = []
    last_file: str | None = None
    for block in parse_blocks(output):
        if block.section in _NO_CLAIM_SECTIONS:
            continue
        for sentence in block.sentences():
            citations, last_file = _with_line_shorthand(
                sentence, extract_citations(sentence), last_file
            )
            if citations:
                digest = hashlib.sha256(sentence.encode()).hexdigest()[:6]
                claims.append(
                    Claim(f"{len(claims) + 1:02d}-{digest}", sentence, block.text, tuple(citations))
                )
    return claims


UNRESOLVED_COURSE = "UNRESOLVED_COURSE"


def classify_claim_sources(claim: Claim, course_root: Path) -> str | None:
    """UNRESOLVED_COURSE when any citation names a course path that does not resolve, else None.

    The judge is never asked: the path the output named does not exist, so there is nothing to
    grade against and a CANNOT_GRADE would hide that it is a bad path (FA-012).
    """
    for citation in claim.citations:
        if citation.kind != "local":
            continue
        if not (citation.ref.startswith("course/") or "learn-ai-engineering/" in citation.ref):
            continue
        if resolve_local(citation.ref, (course_root,), course_root) is None:
            return UNRESOLVED_COURSE
    return None
