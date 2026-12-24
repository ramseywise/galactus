#!/usr/bin/env bash

set -euo pipefail

source "$(dirname "$0")/lib.sh"

path=$(claude_path)
[ -z "$path" ] && exit 0
[ -f "$path" ] || exit 0
echo "$path" | grep -q '/\.claude/docs/plans/.*\.md$' || exit 0
on_spike_branch "$path" && exit 0

# `|| status=$?` keeps set -e from aborting here: the reject path still has to reach
# log_event below before the hook exits non-zero, so the block is recorded either way.
# The Python block is written to a temp file rather than piped through a heredoc
# inside `$(...)`. Command substitution processes backticks as legacy command
# substitution *before* the quoted heredoc protects them, so the fence regexes
# below (`{3,}` and friends) were mangled into a syntax error the moment this
# block started being captured. A file has no such layer.
# A check that cannot run must not wave the write through (CLAUDE.md contract 6).
# Full template, not `mktemp -t <prefix>`: GNU mktemp (CI) rejects a template with no X's.
_py=$(mktemp "${TMPDIR:-/tmp}/plan_status_validate.XXXXXX") || {
  log_event "plan_status_validate" 2 "validator could not run (mktemp): $path"
  block "plan_status_validate: the validator could not run (no temp file) for $path — write blocked"
}
trap 'rm -f "$_py"' EXIT
cat > "$_py" <<'PY'
import os
import re
import sys

# The fence filter, field regex, line splitting and BOM handling are shared with
# plan_transition_validate.sh (plan_header.py) so the two hooks cannot disagree.
sys.path.insert(0, os.environ["PLAN_HEADER_DIR"])
from plan_header import (  # noqa: E402
    STATES as SHARED_STATES, decode, duplicate_issues, field_re, field_values, split_lines, unfenced,
)

# The vocabulary stays literal HERE because review/tests/test_phases.py parses it out of
# this file; plan_header.STATES (used by plan_transition_validate.sh) must equal it. A
# mismatch crashes the validator, which both shells treat as "could not run" and block.
STATES = {
    "RESEARCH", "RESEARCHED", "PLANNED", "REFINED", "READY",
    "IN_PROGRESS", "EXECUTED", "COMPLETE", "SUPERSEDED",
}
assert STATES == SHARED_STATES, "STATES drifted from plan_header.STATES"

REVIEWS = {"pending", "passed", "failed", "blocked"}

path = sys.argv[1]
with open(path, "rb") as fh:
    raw = fh.read()
try:
    text = decode(raw)
except UnicodeDecodeError as exc:
    print(f"Plan-doc front matter is not conforming in {path}:", file=sys.stderr)
    print(
        f"  the file is not valid UTF-8 (byte offset {exc.start}); the header cannot be "
        "read, so the write is blocked. Re-save it as UTF-8.",
        file=sys.stderr,
    )
    sys.exit(10)

# Every scan below reads the filtered view, including has_field().
lines = unfenced(split_lines(text))

# First-match-wins for the value; duplicates are rejected separately below.
status_values = field_values(lines, "Status")
value = status_values[0] if status_values else None


def has_field(name):
    pat = field_re(name)
    return any(pat.match(ln) for ln in lines)


def field_value(name):
    vals = field_values(lines, name)
    return vals[0] if vals else None


issues = list(duplicate_issues(lines, ("Status", "From")))
token = ""  # stays empty when the doc has no Status: line; the state-specific
# checks below then simply do not fire.

# `Review:` — validate the value whenever the line is present; never require it.
# Absence means no review outcome is being claimed, which is honest; blocking on
# absence would make every doc predating this rule instantly unwritable.
#
# The four values are the outcomes /proto-review can reach, and they are
# distinct on purpose: `pending` means *no review concluded*, so a concluded
# review never writes it. Collapsing "rejected" and "could not decide" into
# `pending` is the defect this enum exists to remove.
review_value = field_value("Review")
if review_value is not None:
    r = review_value.split()[0] if review_value.split() else ""
    if r not in REVIEWS:
        issues.append(
            f"  Review: '{r}' is not a valid outcome; expected one of: {', '.join(sorted(REVIEWS))}"
        )
    elif review_value[len(r):].strip():
        issues.append("  Review: must be exactly one token (pending | passed | failed | blocked)")

# `Track:` — same tolerant form as Status, and the same one-token rule.
#
# Validate the value; never require the line. Every plan doc that predates the
# router lacks it, and blocking on absence would make all of them instantly
# unwritable. Absence is valid; later phases backfill.
TRACKS = {"ml", "agent"}

track_value = field_value("Track")

if track_value is not None:
    t = track_value.split()[0] if track_value.split() else ""
    if t not in TRACKS:
        issues.append(f"  '{t}' is not a valid track; expected one of: {', '.join(sorted(TRACKS))}")
    elif track_value[len(t):].strip():
        issues.append("  Track: must be exactly one token (ml | agent)")

if value is not None:
    token = value.split()[0] if value.split() else ""
    suffix = value[len(token):].strip()

    if token not in STATES:
        issues.append(f"  '{token}' is not a canonical state; expected one of: {', '.join(sorted(STATES))}")
    if suffix:
        issues.append(
            f"  Status: carries a suffix ({suffix!r}) — it must be exactly one token. "
            "Move detail to Released:/Outstanding:/Review:/Evidence:/Superseded-by:/Completed:"
        )

if token == "EXECUTED" and not has_field("Review"):
    issues.append("  EXECUTED requires a 'Review:' line (pending | passed | failed | blocked)")

# COMPLETE is the one state that asserts an outcome rather than a position, so
# its companions are checked by value. Requiring only presence would let a doc
# land at COMPLETE carrying `Review: pending` — the state reads as "reviewed and
# accepted" while the hook guaranteed something strictly weaker, and the stuck-
# at-pending docs this rule exists to unstick are exactly that shape. Writing
# Status: and Review: is two Edits, so the intermediate file state is reachable.
if token == "COMPLETE":
    review = field_value("Review")
    if review is None:
        issues.append("  COMPLETE requires a 'Review:' line — and it must read 'passed'")
    elif (review.split()[0] if review.split() else "") != "passed":
        issues.append(
            f"  COMPLETE requires 'Review: passed'; found {review!r}. "
            "Resolve the review before recording the work as done"
        )
    if not has_field("Completed"):
        issues.append("  COMPLETE requires a 'Completed:' date")

if token == "SUPERSEDED" and not has_field("Superseded-by"):
    issues.append("  SUPERSEDED requires a 'Superseded-by:' line naming the replacing doc")

# `From:` — the declared prior state, validated against the legal-edge table.
#
# Same rule as Track:, and for the same reason: validate the value, never require
# the line. Every doc predating this lacks it; blocking on absence makes all of
# them instantly unwritable.
#
# `From:` is verified against the OBSERVED prior state by `plan_transition_validate.sh`
# (PreToolUse), which reads the doc before the write. This hook still cannot see the
# prior value and does not try to — it owns the legal-edge table and field presence;
# the PreToolUse hook owns "was that prior state actually there".
#
# Residual gap, deliberate: the observer is fragment-scoped. It validates only a write
# whose fragment carries BOTH From: and Status: AND whose Status: differs from the one
# on disk — a restatement of settled front matter is not a transition and is not
# checked. So a writer that splits the pair across two Edits is still unchecked.
# Narrowing that means requiring From: presence, which #14 places out of scope — it
# belongs at the writer. Measured 2026-08-14: current writers emit both fields in one
# operation (7 of 7 passing writes on gal-17 produced one edge each), so the gap is
# latent, not active.
#
# What the PreToolUse check certifies, exactly: the From: named in the write matched
# the Status: on disk at that moment. It does NOT certify that the phase actually ran.
# A writer told "declares From: READY but the doc is at PLANNED" can retry with
# From: PLANNED and pass — correctly labelled, having skipped whatever the operator
# thought happened. The edge table below is what catches the illegal ones; the
# observer is about file state, not phase execution.
LEGAL_EDGES = {
    ("RESEARCH", "RESEARCHED"), ("RESEARCHED", "PLANNED"),
    ("RESEARCH", "PLANNED"), ("PLANNED", "REFINED"),
    ("PLANNED", "READY"), ("REFINED", "READY"),
    ("READY", "IN_PROGRESS"), ("IN_PROGRESS", "EXECUTED"),
    ("EXECUTED", "PLANNED"), ("EXECUTED", "COMPLETE"),
}

from_value = field_value("From")

if from_value is not None and token:
    prior = from_value.split()[0] if from_value.split() else ""
    if prior not in STATES:
        issues.append(
            f"  From: '{prior}' is not a canonical state; expected one of: {', '.join(sorted(STATES))}"
        )
    elif from_value[len(prior):].strip():
        issues.append("  From: must be exactly one token")
    # SUPERSEDED is reachable from any state — escalation has no fixed origin.
    elif token != "SUPERSEDED" and (prior, token) not in LEGAL_EDGES:
        issues.append(
            f"  '{prior}' → '{token}' is not a legal transition. Legal edges from "
            f"'{prior}': {', '.join(sorted(b for a, b in LEGAL_EDGES if a == prior)) or '(none)'}"
        )

# `Epistemic:` — the second axis: what is known about the work's soundness, as
# opposed to where the work is. READY is not the same as correct.
#
# Coherence, not presence. Requiring the field whenever Status: READY would
# rebuild the `Review: pending` failure — a mandatory field with an escape hatch
# becomes a field everyone sets to the escape hatch. Instead the hook rejects
# illegal *combinations*, and the writer (/proto-refine) guarantees freshness.
# UNTESTED + READY stays legal and visible: that is the "nothing checked it"
# state, and making it illegal is what creates override pressure.
EPISTEMIC = {"UNTESTED", "NO_CONFLICT", "CONFLICTED", "BLOCKED"}

epistemic_value = field_value("Epistemic")

if epistemic_value is not None:
    e = epistemic_value.split()[0] if epistemic_value.split() else ""
    if e not in EPISTEMIC:
        issues.append(
            f"  '{e}' is not a valid epistemic state; expected one of: {', '.join(sorted(EPISTEMIC))}"
        )
    elif epistemic_value[len(e):].strip():
        issues.append("  Epistemic: must be exactly one token")
    elif token == "READY" and e in {"CONFLICTED", "BLOCKED"}:
        issues.append(
            f"  READY is not legal while Epistemic: is {e} — resolve the findings "
            "or record why they do not block, then advance"
        )


# Course grounding — a doc at RESEARCHED must show it queried the course, or say why
# it could not (knowledge-grounded-prototyping, Phase B). Keyed on the state, not on
# From:, because /proto-research's origin write declares no From:.
#
# Shape only: the hook cannot tell a query that ran from one that was typed. The
# unavailable line is what keeps research from stalling on an outage — an outage is
# recorded, not blocked — so an empty section is the one thing this refuses.
#
# These read `lines`, so a fenced example never counts. A `####` stays in the body.
HEADING_RE = re.compile(r"^ {0,3}#{1,3}[ \t]")
QUERY_RE = re.compile(r"^[ \t]*-[ \t]+query:[ \t]*\S")
UNAVAILABLE_RE = re.compile(r"^[ \t]*Librarian:[ \t]+unavailable[ \t]+[—-][ \t]+\S")


def section_body(src, parent, heading):
    """Return the lines under `heading` inside `parent`; None if it is not there.

    `parent` runs to the next `#`/`##` heading, the section to the next `#`/`##`/`###`.
    An empty section returns [], which the caller must not read as a missing one.
    """
    in_parent = False
    body = None
    for ln in src:
        is_heading = HEADING_RE.match(ln)
        if body is not None:
            if is_heading:
                return body
            body.append(ln)
            continue
        if not is_heading:
            continue
        text = " ".join(ln.split())
        if len(text.split()[0]) <= len(parent.split()[0]):
            in_parent = text == parent
        elif in_parent and text == heading:
            body = []
    return body


if token == "RESEARCHED":
    accepted = "`- query: <text>` or `Librarian: unavailable — <reason>`"
    body = section_body(lines, parent="## Research", heading="### Course grounding")
    if body is None:
        issues.append(
            f"  Status: RESEARCHED requires `### Course grounding` under `## Research`, holding {accepted}"
        )
    elif not any(QUERY_RE.match(ln) or UNAVAILABLE_RE.match(ln) for ln in body):
        issues.append(f"  `### Course grounding` needs a non-empty {accepted}")

if issues:
    print(f"Plan-doc front matter is not conforming in {path}:", file=sys.stderr)
    for issue in issues:
        print(issue, file=sys.stderr)
    print(
        "  Write is blocked until Status: carries exactly one canonical state "
        "and Review:, if present, is exactly one of: pending | passed | failed | blocked.",
        file=sys.stderr,
    )
    sys.exit(10)

# The transition record (galactus step 4). The hook is the only component that sees
# every accepted edge, and until now it discarded that: the log said a write passed,
# never *which transition* passed. D10 — the loop-back count — was therefore
# unmeasurable even after `From:` gave every edge a name.
#
# Emitted on stdout for the shell to append. Only edges are recorded: a write that
# declares no `From:` is not a transition (most writes to a plan doc are prose
# edits), and recording those would bury the traversals in noise.
#
# Nothing is recorded on the reject path — a blocked write never landed, so the
# transition did not happen. Counting attempts as traversals would inflate exactly
# the number this exists to measure.
if from_value is not None and token:
    prior = from_value.split()[0] if from_value.split() else ""
    print(f"{prior}\t{token}\t{track_value or ''}\t{epistemic_value or ''}")
PY

status=0
# `|| status=$?` on the *substitution*, not inside it: a `$(...)` runs in a
# subshell, so an assignment made in there is discarded when it exits. An
# earlier form of this line always reported 0, which would have logged every
# rejection as a pass.
# PLAN_HEADER_DIR tells the embedded Python where plan_header.py lives; `-I` keeps
# the temp file's directory and the cwd off sys.path.
transition=$(PLAN_HEADER_DIR="$(cd "$(dirname "$0")" && pwd)" python3 -I "$_py" "$path") || status=$?

if [ "$status" -eq 10 ]; then
  # Exit 2 is the PostToolUse blocking code: stderr is fed back so the writer sees the
  # reason and can fix it. Warn mode (#74) surfaced nothing in the tool result, which
  # made a silently-disagreeing hook indistinguishable from a passing one — see #79.
  log_event "plan_status_validate" 2 "reject: $path"
  exit 2
fi
# Only an explicit success code is a pass. Python exits 1 on a crash (undecodable
# input, unreadable file, missing helper) and 127 when python3 is absent; treating
# every code but 10 as a pass let a validator that never ran accept the write.
if [ "$status" -ne 0 ]; then
  log_event "plan_status_validate" 2 "validator error rc=$status: $path"
  block "plan_status_validate: the validator could not run (exit $status) for $path — write blocked. Fix the file (valid UTF-8, readable) or the hook install."
fi
log_event "plan_status_validate" 0 "pass: $path"

# Mark the recorder alive before recording any edge. Unconditional on this path:
# reaching here means a plan doc validated, which is proof a recorder ran whether
# or not the write moved a state. A marker emitted only alongside a transition
# would be absent in precisely the case it exists to disambiguate — see
# `log_recorder_session` in lib.sh (galactus#20 fix direction 2).
log_recorder_session "plan_status_validate"

# Record the traversal, not just the pass. `log_transition` is a no-op when the
# write declared no `From:` — see the emit site in the Python block above.
if [ -n "$transition" ]; then
  IFS=$'\t' read -r t_from t_to t_track t_epistemic <<<"$transition"
  # Tell log_transition whether an observer is REGISTERED at all. Without this it
  # cannot separate "the observer ran and skipped this edge" (unverified) from
  # "there is no observer" (absent) — a distinction that is the whole point of the
  # field being three-valued. Presence of the hook file is the signal; whether it
  # verified THIS edge is answered by the token, not by this variable.
  if [ -f "$(dirname "$0")/plan_transition_validate.sh" ]; then
    _TRANSITION_OBSERVER_LIVE=1
    export _TRANSITION_OBSERVER_LIVE
  fi
  log_transition "$path" "$t_from" "$t_to" "$t_track" "$t_epistemic"
fi
exit 0
