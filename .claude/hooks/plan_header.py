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
import datetime
import os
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


# ---------------------------------------------------------------------------
# Transition gates (#93): the post-edit document, step marks, Review-ref, Reason.
# plan_transition_validate.sh is the only caller. Regexes are the ones measured in
# .claude/notes/stepgate_sim.py (35 pass / 6 exempt / 41 reject over the 82
# COMPLETE/EXECUTED plans, exemption off).
# ---------------------------------------------------------------------------

# Plans whose first `Date:` is before this are exempt from the step-mark rule only.
# Set to the date Step 3 landed. `Date:` is writer-attested (see the plan's Risks).
STEP_GATE_LANDED = "2026-12-26"


class EditError(Exception):
    """The post-edit document cannot be built. Callers reject: a check that cannot run
    never passes."""


def apply_edit(text, old, new, replace_all=False):
    """Apply one Edit to `text`. old must occur exactly once (at least once with
    replace_all); an empty `old` is only legal against an empty doc (file creation)."""
    if old == "":
        if text.strip() == "":
            return new
        raise EditError("old_string is empty but the doc is not")
    n = text.count(old)
    if n == 0 or (n > 1 and not replace_all):
        raise EditError("old_string not found exactly once in the doc")
    return text.replace(old, new) if replace_all else text.replace(old, new, 1)


def build_post_doc(meta, prior, fragment):
    """The document as it will be after this write. Write: the new content. Edit: the
    prior doc with old_string -> new_string applied. MultiEdit: each edit in order.
    Never fragment-union-prior (that lets an Edit that deletes a mark still pass).
    `meta` is the payload description: tool, has_content, has_old, old, edits,
    replace_all. Raises EditError (fail closed) when it cannot be built."""
    tool = meta.get("tool") or ""
    if not tool:
        if meta.get("has_content"):
            tool = "Write"
        elif isinstance(meta.get("edits"), list):
            tool = "MultiEdit"
        elif meta.get("has_old"):
            tool = "Edit"
        else:
            raise EditError(
                "cannot tell which tool wrote this doc (no tool_name, content, old_string or edits)"
            )
    if tool == "Write":
        return fragment
    if tool == "Edit":
        return apply_edit(prior, meta.get("old") or "", fragment, bool(meta.get("replace_all")))
    if tool == "MultiEdit":
        edits = meta.get("edits")
        if not isinstance(edits, list) or not edits:
            raise EditError("MultiEdit carries no readable edits list")
        text = prior
        for ed in edits:
            if not isinstance(ed, dict):
                raise EditError("MultiEdit carries an unreadable edit")
            text = apply_edit(
                text, ed.get("old_string") or "", ed.get("new_string") or "",
                bool(ed.get("replace_all")),
            )
        return text
    raise EditError(f"tool '{tool}' is not Write, Edit or MultiEdit")


_SEP = r"(?:\*\*)?[\s:—–-]*"
_STEP_HEAD = re.compile(r"^(#{2,6})\s+(?:\*\*)?Step\s+([0-9][0-9A-Za-z]*)")
_STEPS_SECTION = re.compile(r"^(#{2,3})\s+Steps\s*$")
_ANY_HEAD = re.compile(r"^(#{1,6})\s")
_PFX = r"^\s*(?:[-*]\s+|#{1,6}\s+)?(?:\*\*)?"
_MARK = re.compile(
    _PFX + r"Step\s+([0-9][0-9A-Za-z]*)(?:" + _SEP + r"DONE\b|\b.*?(?:✓\s*DONE\b|SKIPPED:\s*\S))"
)
_HELD = re.compile(_PFX + r"Step\s+([0-9][0-9A-Za-z]*)" + _SEP + r"HELD\b")
_RANGE = re.compile(
    _PFX + r"Steps\s+([0-9]+)\s*(?:-|–|to)\s*([0-9]+)" + _SEP + r"(✓\s*DONE\b|DONE\b|done\b)"
)


def _lead(step_id):
    return int(re.match(r"\d+", step_id).group())


def step_mark_issues(lines):
    """(steps, unmarked) for the unfenced `lines` of a post-edit doc.

    The step list is the Steps section (headings `Step <digit-led id>`; the section ends
    at the next heading of level <= its own that is not itself a step heading); with no
    Steps section or no step heading in it, every step heading that is not itself a mark.
    Marks sit anywhere: `Step <id> ... ✓ DONE`, `SKIPPED: <reason>`, a bare `DONE`
    straight after the id, or a range line `Steps a-b ✓ DONE`. `HELD` is not a mark and
    beats a range. Catches a forgotten step; it is not built to resist forgery."""
    marks = {m.group(1) for ln in lines if (m := _MARK.match(ln))}
    held = {m.group(1) for ln in lines if (m := _HELD.match(ln))}
    ranges = [(int(m.group(1)), int(m.group(2))) for ln in lines if (m := _RANGE.match(ln))]
    start, level, steps = None, 0, []
    for ln in lines:
        if start is None:
            m = _STEPS_SECTION.match(ln)
            if m:
                start, level = True, len(m.group(1))
            continue
        m = _STEP_HEAD.match(ln)
        if m:
            steps.append(m.group(2))
            continue
        h = _ANY_HEAD.match(ln)
        if h and len(h.group(1)) <= level:
            break
    if not steps:
        steps = [
            m.group(2) for ln in lines
            if (m := _STEP_HEAD.match(ln)) and not _MARK.match(ln) and not _HELD.match(ln)
        ]
    steps = list(dict.fromkeys(steps))

    def marked(s):
        return s not in held and (s in marks or any(a <= _lead(s) <= b for a, b in ranges))

    return steps, [s for s in steps if not marked(s)]


def step_gate_exempt(lines):
    """True when the first unfenced `Date:` parses and is before STEP_GATE_LANDED.
    A missing or unparseable `Date:` is not exempt."""
    vals = field_values(lines, "Date")
    if not vals:
        return False
    try:
        return datetime.date.fromisoformat(first_token(vals[0])) < datetime.date.fromisoformat(
            STEP_GATE_LANDED
        )
    except ValueError:
        return False


def _repo_root(plan_path):
    marker = os.sep + ".claude" + os.sep
    i = plan_path.find(marker)
    return plan_path[:i] if i >= 0 else os.path.dirname(plan_path)


def review_ref_issue(post_lines, plan_path):
    """None when the header carries a usable `Review-ref:`; else the reason it does not.
    `self`, an existing path (repo-relative or absolute) or a one-token run id. The scan
    reads header lines only, so a `Review-ref:` in the body does not count."""
    vals = field_values(header_lines(post_lines), "Review-ref")
    if not vals or not vals[0]:
        return "no `Review-ref:` line in the header (use `self`, a review path or a run id)"
    toks = vals[0].split()
    if len(toks) != 1:
        return f"`Review-ref: {vals[0]}` must be exactly one token"
    tok = toks[0]
    if tok == "self":
        return None
    if "/" in tok or tok.endswith((".md", ".json", ".txt")):
        full = tok if os.path.isabs(tok) else os.path.join(_repo_root(plan_path), tok)
        if not os.path.exists(full):
            return f"`Review-ref: {tok}` names a path that does not exist"
    return None


def reason_issue(post_lines, prior_lines):
    """None when this edit adds a non-empty `Reason:` line (one the prior doc did not
    already carry); a stale Reason from an earlier loop-back cannot satisfy it."""
    pat = field_re("Reason")
    seen = set(prior_lines)
    for ln in post_lines:
        m = pat.match(ln)
        if m and m.group(1).strip() and ln not in seen:
            return None
    return "no new `Reason:` line (EXECUTED → PLANNED must say why, and not reuse an old Reason)"
