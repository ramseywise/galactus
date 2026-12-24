"""Shared plan-doc header parsing, loaded by plan_status_validate.sh and
plan_transition_validate.sh (each embeds a Python block that imports this).

Why one file: the two hooks used to carry copies of the fence filter and the
header-field regex, plus a drift note saying "keep them identical". They drifted
anyway (line splitting, BOM, casing). Anything that decides what a `Status:` line
*is* lives here, so the two hooks cannot disagree about it.

Not shipped in `template/.claude/hooks/`: neither plan hook is shipped there either.
If the hooks are ever copied somewhere, copy this file beside them; without it the
embedded Python fails to import, which both shells treat as "validator could not
run" and block on.
"""
import re

STATES = {
    "RESEARCH", "RESEARCHED", "PLANNED", "REFINED", "READY",
    "IN_PROGRESS", "EXECUTED", "COMPLETE", "SUPERSEDED",
}

DESCRIBES_VALUES = ("current", "partly", "historical")

_FENCE_RE = re.compile(r"^[ \t]*(`{3,}|~{3,})")


def decode(data, errors="strict"):
    """Bytes -> text, BOM-safe. `utf-8-sig` drops one leading U+FEFF.

    A BOM would otherwise sit in front of line 1 and hide that line from every
    field scan. Callers choose `errors`: strict where invalid bytes must reject
    the write, "replace" where the text is only observed (a prior doc).
    """
    return data.decode("utf-8-sig", errors)


def split_lines(text):
    """Split on \\n only, tolerating \\r\\n.

    Not str.splitlines() (breaks on \\x0b \\x0c \\x1c-\\x1e \\x85 \\u2028 \\u2029)
    and not universal-newline reads (break on a lone \\r): both hooks use this, so
    a stray control character cannot create a line in one hook and not the other.
    """
    return [ln[:-1] if ln.endswith("\r") else ln for ln in text.split("\n")]


def unfenced(lines):
    """Drop fenced code blocks before any field scan.

    Front matter is never inside a fence. A doc that *documents* the state
    machine shows `Status: COMPLETE` in a snippet and would otherwise be read as
    declaring it. Fences are matched by marker and width, not a bare toggle: a
    4-backtick block wrapping a 3-backtick one toggles four times under a boolean
    and leaks the inner content. Only a fence of the same marker and at least the
    opening width closes the block (CommonMark); tilde fences count too.
    """
    out = []
    opener = None
    for ln in lines:
        m = _FENCE_RE.match(ln)
        if m:
            marker = m.group(1)
            if opener is None:
                opener = marker
                continue
            if marker[0] == opener[0] and len(marker) >= len(opener):
                opener = None
                continue
            # A shorter or different-marker fence is content inside the block.
        if opener is None:
            out.append(ln)
    return out


def field_re(name):
    """Tolerant header-field regex: leading whitespace and the bold key form
    (`**Status**:`) both occur in the corpus; authoring form is bare `Status:`."""
    return re.compile(r"^[ \t]*(?:\*\*)?" + name + r"(?:\*\*)?:[ \t]*(.*)$")


def field_values(lines, name):
    """Every stripped value of `name:` over the (already unfenced) lines, in order."""
    pat = field_re(name)
    return [m.group(1).strip() for m in (pat.match(ln) for ln in lines) if m]


def first_token(value):
    """First whitespace-separated token; None when the field is absent, "" when blank."""
    if value is None:
        return None
    parts = value.split()
    return parts[0] if parts else ""


_SECTION_RE = re.compile(r"^ {0,3}#{2,6}[ \t]")


def header_lines(lines):
    """The header block: lines before the first `##`-or-deeper heading.

    Duplicate detection reads only this. The field scans elsewhere are whole-file
    (a lone `Status:` under a heading still counts), but prose further down legitimately
    contains lines such as `**Status:** PLANNED -> READY` or `**Status: red.**`; read as
    header fields they would false-reject real plans (7 in the corpus on 2026-12-23).
    """
    out = []
    for ln in lines:
        if _SECTION_RE.match(ln):
            break
        out.append(ln)
    return out


def duplicate_issues(lines, names=("Status", "From")):
    """One header field is one line. Returns a message per field declared twice+.

    Scans the header block only (see header_lines).

    Conflicting duplicates would otherwise be first-match-wins with the later line
    never read; identical duplicates are rejected too, so a header has exactly one
    declaration of each.
    """
    issues = []
    lines = header_lines(lines)
    for name in names:
        vals = field_values(lines, name)
        if len(vals) < 2:
            continue
        if len(set(vals)) > 1:
            issues.append(
                f"  {name}: is declared {len(vals)} times with conflicting values "
                f"({', '.join(repr(v) for v in vals)}) — a header carries exactly one {name}: line"
            )
        else:
            issues.append(
                f"  {name}: is declared {len(vals)} times ({vals[0]!r}) — "
                f"one header field, one line; remove the duplicate"
            )
    return issues


def has_valid_describes(lines):
    """True when a `Describes:` line starts with current | partly | historical."""
    pat = re.compile(r"(?:" + "|".join(DESCRIBES_VALUES) + r")\b")
    return any(pat.match(v) for v in field_values(lines, "Describes"))
