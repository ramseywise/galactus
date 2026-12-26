#!/usr/bin/env bash
# End-to-end tests for plan_status_validate.sh — the real hook, real JSON payloads on
# stdin, real files in a temp dir. Mirroring the logic would not catch the defect this
# file exists for — the house pattern (docs_hygiene.sh) exits 10 under `set -e`, not 0.
#
# Since #79 the hook BLOCKS: a non-conforming Status exits 2 (the PostToolUse blocking
# code) and a conforming one exits 0. Both directions are asserted — valid docs must exit
# 0 silently, invalid docs must exit 2 with a reason. A hook that always exited 0 would
# pass the valid cases and fail every invalid one, so this suite cannot go green on a
# guard that never fires.

set -euo pipefail

HOOK="$(cd "$(dirname "$0")/.." && pwd)/plan_status_validate.sh"

PASS=0
FAIL=0
pass() { echo "PASS: $1"; (( PASS++ )) || true; }
fail() { echo "FAIL: $1"; (( FAIL++ )) || true; }

TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

# Redirect the transition ledger into the temp dir. Without this the suite writes
# its fixture edges into the operator's real `plan-transitions.jsonl` — the
# ledger whose whole purpose is counting transitions a human actually made. A
# measurement a test run can increment measures the test run.
export GALACTUS_TRANSITION_LOG="$TMP/plan-transitions.jsonl"
# Same for the hook log (lib.sh defaults it to the operator's telemetry dir): every
# fixture block the hook logs must land here, not in the real log (#87).
export CLAUDE_TELEMETRY_DIR="$TMP"
# Hard assertion (FA-010): no fixture row may reach the real hook log.
case "${CLAUDE_TELEMETRY_DIR:-}" in
  "$TMP"*) ;;
  *) echo "FATAL: CLAUDE_TELEMETRY_DIR is unset or outside the temp dir; refusing to run" >&2; exit 1 ;;
esac
PLANS="$TMP/.claude/docs/plans"
mkdir -p "$PLANS"

# --- Harness ---
# run <file-path> -> sets $LAST_RC and $LAST_MSG
LAST_RC=0
LAST_MSG=""
run() {
  local p="$1" err
  err="$TMP/stderr.$$"
  set +e
  printf '{"tool_input":{"file_path":"%s"}}' "$p" | bash "$HOOK" 2>"$err"
  LAST_RC=$?
  set -e
  LAST_MSG=$(cat "$err")
}

# assert_exit0 <label>
assert_exit0() {
  [ "$LAST_RC" -eq 0 ] && pass "exit 0 — $1" || fail "exit $LAST_RC (must be 0) — $1"
}

# assert_blocked <label> — 2 is the PostToolUse blocking code
assert_blocked() {
  [ "$LAST_RC" -eq 2 ] && pass "exit 2 (blocked) — $1" || fail "exit $LAST_RC (must be 2) — $1"
}

# write_doc <name> <content...>
write_doc() { local n="$1"; shift; printf '%b' "$*" > "$PLANS/$n"; }

echo "=== Valid members pass silently (exit 0, no warning) ==="
# EXECUTED and SUPERSEDED carry their required companion fields.
declare -a VALID=(
  "RESEARCH|Status: RESEARCH\n"
  "RESEARCHED|Status: RESEARCHED\n\n## Research\n\n### Course grounding\n- query: \`q\` (domain=course) → 1 hits\n"
  "PLANNED|Status: PLANNED\n"
  "REFINED|Status: REFINED\n"
  "READY|Status: READY\n"
  "IN_PROGRESS|Status: IN_PROGRESS\n"
  "EXECUTED|Status: EXECUTED\nReview: pending\n"
  # Every member of the Review: vocabulary, not only the one /proto-execute writes.
  # `failed` and `blocked` are the outcomes that hold a doc AT EXECUTED; a hook that
  # accepted only `pending` and `passed` would make a failed review unrecordable and
  # push writers to lie about the outcome to get past the gate.
  "EXECUTED-passed|Status: EXECUTED\nReview: passed\n"
  "EXECUTED-failed|Status: EXECUTED\nReview: failed\n"
  "EXECUTED-blocked|Status: EXECUTED\nReview: blocked\n"
  "COMPLETE|Status: COMPLETE\nReview: passed\nCompleted: 2026-08-14\n"
  "SUPERSEDED|Status: SUPERSEDED\nSuperseded-by: 2026-07-19-other.md\n"
)
for entry in "${VALID[@]}"; do
  name="${entry%%|*}"; body="${entry#*|}"
  write_doc "v-$name.md" "$body"
  run "$PLANS/v-$name.md"
  assert_exit0 "valid $name"
  [ -z "$LAST_MSG" ] && pass "silent — valid $name" || fail "warned on valid $name: $LAST_MSG"
done

echo "=== Non-conforming values are rejected (exit 2, with a reason) ==="
# label|content|expected substring in the warning
declare -a BAD=(
  "space form|Status: IN PROGRESS\n|not a canonical state"
  "lowercase hyphen|Status: in-progress\n|not a canonical state"
  "bogus value|Status: BOGUS\n|not a canonical state"
  "suffix|Status: EXECUTED — pending /proto-review\nReview: pending\n|carries a suffix"
  "EXECUTED without Review|Status: EXECUTED\n|requires a 'Review:' line"
  "SUPERSEDED without pointer|Status: SUPERSEDED\n|requires a 'Superseded-by:' line"
  # COMPLETE's companions are checked by VALUE, not presence. The c-* section below
  # covers the same three shapes; these entries additionally pin the wording, so a
  # rewrite that keeps blocking but stops explaining why still fails here.
  "COMPLETE at Review: pending|Status: COMPLETE\nReview: pending\nCompleted: 2026-08-14\n|requires 'Review: passed'"
  "COMPLETE without Completed|Status: COMPLETE\nReview: passed\n|requires a 'Completed:' date"
  "COMPLETE without Review|Status: COMPLETE\nCompleted: 2026-08-14\n|must read 'passed'"
  # Review: is an enum, not free text. Without these the field would satisfy
  # EXECUTED's requirement by presence alone, which is the stuck-at-pending shape
  # in a different disguise: any prose after the colon would count as an outcome.
  "Review: not run|Status: EXECUTED\nReview: not run\n|is not a valid outcome"
  "Review with suffix|Status: EXECUTED\nReview: passed with nits\n|exactly one token"
)
i=0
for entry in "${BAD[@]}"; do
  i=$((i+1))
  label="${entry%%|*}"; rest="${entry#*|}"
  body="${rest%|*}"; want="${rest##*|}"
  write_doc "b-$i.md" "$body"
  run "$PLANS/b-$i.md"
  assert_blocked "invalid: $label"
  case "$LAST_MSG" in
    *"$want"*) pass "explains — $label" ;;
    *) fail "no reason matching '$want' — $label (got: ${LAST_MSG:-<empty>})" ;;
  esac
done

echo "=== Scope: only plan docs are validated ==="
printf 'Status: BOGUS\n' > "$TMP/outside.md"
run "$TMP/outside.md"
assert_exit0 "non-plan-doc path"
[ -z "$LAST_MSG" ] && pass "silent — non-plan-doc path ignored" || fail "fired outside docs/plans: $LAST_MSG"

mkdir -p "$TMP/.claude/docs/research"
printf 'Status: BOGUS\n' > "$TMP/.claude/docs/research/r.md"
run "$TMP/.claude/docs/research/r.md"
assert_exit0 "sibling docs/ dir"
[ -z "$LAST_MSG" ] && pass "silent — docs/research ignored" || fail "fired on docs/research: $LAST_MSG"

echo "=== Edge cases ==="
run "$PLANS/does-not-exist.md"
assert_exit0 "missing file"

write_doc "no-status.md" "# A plan with no Status line\n\nSome prose.\n"
run "$PLANS/no-status.md"
assert_exit0 "no Status line"
[ -z "$LAST_MSG" ] && pass "silent — no Status line (presence is #75's concern)" || fail "warned on absent Status: $LAST_MSG"

write_doc "leading-ws.md" "  Status: BOGUS\n"
run "$PLANS/leading-ws.md"
assert_blocked "leading whitespace"
case "$LAST_MSG" in *"not a canonical state"*) pass "detects leading-whitespace form" ;; *) fail "missed leading-whitespace form" ;; esac

write_doc "bold.md" "**Status**: BOGUS\n"
run "$PLANS/bold.md"
assert_blocked "bold key form"
case "$LAST_MSG" in *"not a canonical state"*) pass "detects bold key form" ;; *) fail "missed bold key form" ;; esac

echo "=== Track: is validated when present, never required ==="
# The line is optional by design: every plan doc written before the router lacks
# it, and requiring it would make all of them instantly unwritable.

write_doc "t-absent.md" "Status: READY\n\nNo track line here.\n"
run "$PLANS/t-absent.md"
assert_exit0 "no Track line (legacy docs stay writable)"
[ -z "$LAST_MSG" ] && pass "silent — absent Track is valid" || fail "warned on absent Track: $LAST_MSG"

for t in ml agent; do
  write_doc "t-$t.md" "Status: READY\nTrack: $t\n"
  run "$PLANS/t-$t.md"
  assert_exit0 "valid Track: $t"
  [ -z "$LAST_MSG" ] && pass "silent — valid Track: $t" || fail "warned on valid Track $t: $LAST_MSG"
done

write_doc "t-bogus.md" "Status: READY\nTrack: nonsense\n"
run "$PLANS/t-bogus.md"
assert_blocked "invalid Track value"
case "$LAST_MSG" in *"not a valid track"*) pass "explains — invalid Track" ;; *) fail "no reason for invalid Track (got: ${LAST_MSG:-<empty>})" ;; esac

write_doc "t-suffix.md" "Status: READY\nTrack: ml — because it is tabular\n"
run "$PLANS/t-suffix.md"
assert_blocked "Track with a suffix"
case "$LAST_MSG" in *"exactly one token"*) pass "explains — Track suffix" ;; *) fail "no reason for Track suffix (got: ${LAST_MSG:-<empty>})" ;; esac

write_doc "t-bold.md" "Status: READY\n  **Track**: nonsense\n"
run "$PLANS/t-bold.md"
assert_blocked "bold/indented Track form"
case "$LAST_MSG" in *"not a valid track"*) pass "detects bold Track form" ;; *) fail "missed bold Track form" ;; esac

# A Track: line is checked even with no Status: line — the early accept path for
# a Status-less doc must not become a way to smuggle a bad Track past the hook.
write_doc "t-only.md" "# Plan\n\nTrack: nonsense\n"
run "$PLANS/t-only.md"
assert_blocked "bad Track with no Status line"
case "$LAST_MSG" in *"not a valid track"*) pass "explains — Track checked without Status" ;; *) fail "Track unchecked when Status absent" ;; esac

write_doc "t-only-ok.md" "# Plan\n\nTrack: ml\n"
run "$PLANS/t-only-ok.md"
assert_exit0 "valid Track with no Status line"

echo
echo "=== Fenced snippets are not front matter ==="
# A design doc that *documents* the state machine shows Status:/Epistemic: inside
# code fences. Every scan is first-match-wins over lines, so without fence
# filtering a snippet is indistinguishable from a declaration — and the doc that
# specifies a rule gets judged by it. Track: never exposed this because no plan
# doc discusses Track: in a fence at column zero.

# Front matter wins over a later fenced Status:.
write_doc "f-front-wins.md" "Status: PLANNED\nTrack: agent\n\n\`\`\`\nStatus: COMPLETE\nFrom: EXECUTED\n\`\`\`\n"
run "$PLANS/f-front-wins.md"
assert_exit0 "fenced Status: ignored, front matter used"

# A fenced-only bad Status must not register at all — no Status line means the
# doc is accepted, not blocked on the snippet's value.
write_doc "f-only-fenced.md" "# Design\n\n\`\`\`\nStatus: NOT_A_STATE\n\`\`\`\n"
run "$PLANS/f-only-fenced.md"
assert_exit0 "fenced-only bad Status does not register"

# The companion-field scan (has_field) reads the same filtered view: a fenced
# Review: must not satisfy EXECUTED's requirement.
write_doc "f-companion.md" "Status: EXECUTED\n\n\`\`\`\nReview: passed\n\`\`\`\n"
run "$PLANS/f-companion.md"
assert_blocked "fenced Review: does not satisfy EXECUTED"

# A real front-matter companion still satisfies it with a fence present.
write_doc "f-companion-ok.md" "Status: EXECUTED\nReview: pending\n\n\`\`\`\nStatus: COMPLETE\n\`\`\`\n"
run "$PLANS/f-companion-ok.md"
assert_exit0 "real Review: satisfies EXECUTED despite fenced snippet"

# Indented fences (inside a list item) still toggle.
write_doc "f-indented.md" "Status: PLANNED\n\n  \`\`\`\n  Status: NOT_A_STATE\n  \`\`\`\n"
run "$PLANS/f-indented.md"
assert_exit0 "indented fence toggles correctly"

# The filter must not become an escape hatch. Every case above proves the hook
# ignores what is INSIDE a fence; this one proves the presence of a fence does not
# make it ignore what is outside — the direction in which a fence-filter bug is a
# silent bypass rather than a false reject.
write_doc "f-plus-bad.md" "Status: BOGUS\n\n\`\`\`\nStatus: COMPLETE\n\`\`\`\n"
run "$PLANS/f-plus-bad.md"
assert_blocked "unfenced BOGUS beside a fence"
case "$LAST_MSG" in *"not a canonical state"*) pass "fence filter is not an escape hatch" ;; *) fail "fence filter swallowed a real violation" ;; esac

echo
echo "=== From: validates against the legal-edge table ==="
# These cases test the EDGE TABLE, which is still this hook's job: they prove a
# declared-illegal edge is rejected. They do not prove the writer told the truth
# about the prior state, and they are not meant to — that is verified against the
# doc on disk by plan_transition_validate.sh (PreToolUse), whose own suite is
# test_plan_transition_validate.sh. The two hooks answer different questions:
# this one owns "is that edge legal", the other owns "was that prior state there".

write_doc "e-legal.md" "Status: EXECUTED\nReview: pending\nFrom: IN_PROGRESS\n"
run "$PLANS/e-legal.md"
assert_exit0 "legal edge IN_PROGRESS → EXECUTED"

# The edge /proto-execute declares at step 2. Together with the case above it,
# these two cover the execute→review handoff that previously went unrecorded:
# READY → IN_PROGRESS → EXECUTED. Both halves must hold for the D10 loop-back
# count to be measurable, since a missing From: leaves no traversal to count.
write_doc "e-start.md" "Status: IN_PROGRESS\nFrom: READY\n"
run "$PLANS/e-start.md"
assert_exit0 "legal edge READY → IN_PROGRESS"

# The waved-through path: /proto-execute run on a doc that never cleared refine.
# The skill is told to name the state it actually found, so this is the shape a
# truthful writer produces there — and the gate rejecting it is the point.
write_doc "e-skipgate.md" "Status: IN_PROGRESS\nFrom: PLANNED\n"
run "$PLANS/e-skipgate.md"
assert_blocked "illegal edge PLANNED → IN_PROGRESS (refine gate skipped)"

write_doc "e-illegal.md" "Status: EXECUTED\nReview: pending\nFrom: READY\n"
run "$PLANS/e-illegal.md"
assert_blocked "illegal edge READY → EXECUTED"
case "$LAST_MSG" in *"not a legal transition"*) pass "explains — illegal edge" ;; *) fail "no reason for illegal edge (got: ${LAST_MSG:-<empty>})" ;; esac

write_doc "e-absent.md" "Status: EXECUTED\nReview: pending\n"
run "$PLANS/e-absent.md"
assert_exit0 "From: absent is valid (every pre-existing doc lacks it)"

write_doc "e-terminal.md" "Status: COMPLETE\nFrom: EXECUTED\nReview: passed\nCompleted: 2026-08-14\n"
run "$PLANS/e-terminal.md"
assert_exit0 "legal edge EXECUTED → COMPLETE"

# SUPERSEDED is escalation — reachable from anywhere, so no edge check applies.
write_doc "e-sup.md" "Status: SUPERSEDED\nSuperseded-by: other.md\nFrom: RESEARCH\n"
run "$PLANS/e-sup.md"
assert_exit0 "SUPERSEDED reachable from any state"

write_doc "e-badstate.md" "Status: PLANNED\nFrom: NOT_A_STATE\n"
run "$PLANS/e-badstate.md"
assert_blocked "From: with a non-canonical state"

write_doc "e-suffix.md" "Status: REFINED\nFrom: PLANNED — after review\n"
run "$PLANS/e-suffix.md"
assert_blocked "From: with a suffix"

echo
echo "=== Golden table: all 81 (from, to) pairs, written by hand from pipeline.md ==="
# Rows are `from`, columns are `to`, both in STATES order. L = legal edge, S = to
# SUPERSEDED (reachable from any state), - = rejected. Written from pipeline.md's
# "Legal edges" list, NOT derived from the hook, so a table edit in the hook alone fails here.
GSTATES=(RESEARCH RESEARCHED PLANNED REFINED READY IN_PROGRESS EXECUTED COMPLETE SUPERSEDED)
GOLDEN=(
  "RESEARCH|-|L|L|-|-|-|-|-|S"
  "RESEARCHED|-|-|L|-|-|-|-|-|S"
  "PLANNED|-|-|-|L|L|-|-|-|S"
  "REFINED|-|-|-|-|L|-|-|-|S"
  "READY|-|-|-|-|-|L|-|-|S"
  "IN_PROGRESS|-|-|-|-|-|-|L|-|S"
  "EXECUTED|-|-|L|-|-|-|-|L|S"
  "COMPLETE|-|-|-|-|-|-|-|-|S"
  "SUPERSEDED|-|-|-|-|-|-|-|-|S"
)
# Companion fields each target state requires, so a rejection can only be the edge.
golden_body() {
  case "$1" in
    RESEARCHED)  printf 'Status: RESEARCHED\nFrom: %s\n\n## Research\n\n### Course grounding\n- query: `q` (domain=course) → 1 hits\n' "$2" ;;
    EXECUTED)    printf 'Status: EXECUTED\nFrom: %s\nReview: pending\n' "$2" ;;
    COMPLETE)    printf 'Status: COMPLETE\nFrom: %s\nReview: passed\nCompleted: 2026-08-14\n' "$2" ;;
    SUPERSEDED)  printf 'Status: SUPERSEDED\nFrom: %s\nSuperseded-by: other.md\n' "$2" ;;
    *)           printf 'Status: %s\nFrom: %s\n' "$1" "$2" ;;
  esac
}
g_total=0; g_acc=0; g_rej=0
for row in "${GOLDEN[@]}"; do
  IFS='|' read -r gfrom c1 c2 c3 c4 c5 c6 c7 c8 c9 <<<"$row"
  cells=("$c1" "$c2" "$c3" "$c4" "$c5" "$c6" "$c7" "$c8" "$c9")
  for idx in 0 1 2 3 4 5 6 7 8; do
    gto="${GSTATES[$idx]}"; cell="${cells[$idx]}"
    g_total=$((g_total+1))
    printf '%s' "$(golden_body "$gto" "$gfrom")" > "$PLANS/g-$gfrom-$gto.md"
    run "$PLANS/g-$gfrom-$gto.md"
    if [ "$cell" = "-" ]; then
      g_rej=$((g_rej+1))
      if [ "$LAST_RC" -eq 2 ] && [[ "$LAST_MSG" == *"is not a legal transition"* ]]; then
        pass "golden reject $gfrom -> $gto"
      else
        fail "golden $gfrom -> $gto must be rejected as an illegal edge (rc=$LAST_RC: ${LAST_MSG:-<empty>})"
      fi
    else
      g_acc=$((g_acc+1))
      [ "$LAST_RC" -eq 0 ] && pass "golden accept $gfrom -> $gto" || fail "golden $gfrom -> $gto must be accepted (rc=$LAST_RC: ${LAST_MSG:-<empty>})"
    fi
  done
done
[ "$g_total" -eq 81 ] && pass "golden table has 81 cases" || fail "golden table has $g_total cases, expected 81"
[ "$g_acc" -eq 19 ] && pass "golden table accepts 19 pairs" || fail "golden table accepts $g_acc pairs, expected 19"
[ "$g_rej" -eq 62 ] && pass "golden table rejects 62 pairs" || fail "golden table rejects $g_rej pairs, expected 62"

# pipeline.md's "Legal edges" list equals LEGAL_EDGES, both directions (Step 1, FA-009).
PIPELINE_MD="$(cd "$(dirname "$HOOK")/.." && pwd)/docs/pipeline.md"
if [ -f "$PIPELINE_MD" ]; then
  edge_res=$(python3 -I - "$HOOK" "$PIPELINE_MD" <<'PY'
import re, sys
hook = open(sys.argv[1]).read()
m = re.search(r"LEGAL_EDGES = \{(.*?)\n\}", hook, re.S)
edges = set(re.findall(r'\("(\w+)", "(\w+)"\)', m.group(1)))
md = open(sys.argv[2]).read()
sec = md.split("Legal edges (10", 1)[1].split("Conflict", 1)[0]
pairs, any_sup = set(), False
for ln in sec.splitlines():
    if not ln.startswith("- "):
        continue
    if ln.startswith("- any → SUPERSEDED"):
        any_sup = True
        continue
    a = re.match(r"- (\w+) → (\w+)", ln)
    if a:
        pairs.add(a.groups())
print("ok" if edges == pairs and len(edges) == 10 and any_sup else f"mismatch: only-hook={sorted(edges-pairs)} only-prose={sorted(pairs-edges)} any={any_sup}")
PY
)
  [ "$edge_res" = "ok" ] && pass "pipeline.md legal-edge list equals LEGAL_EDGES (both directions)" || fail "pipeline.md legal edges: $edge_res"
fi

# A MultiEdit payload reaches this hook too (#93 CL-2): it reads the file on disk, and
# MultiEdit carries .tool_input.file_path like Write and Edit, so the verdict is the same.
run_multi_payload() {
  local p="$1" err="$TMP/stderr.$$"
  printf '{"tool_name":"MultiEdit","tool_input":{"file_path":"%s","edits":[{"old_string":"a","new_string":"b"}]}}' "$p" > "$TMP/payload.json"
  set +e
  bash "$HOOK" < "$TMP/payload.json" 2>"$err"
  LAST_RC=$?
  set -e
  LAST_MSG=$(cat "$err")
}
write_doc "m-illegal.md" "Status: COMPLETE\nFrom: PLANNED\nReview: passed\nCompleted: 2026-08-14\n"
run_multi_payload "$PLANS/m-illegal.md"
assert_blocked "MultiEdit payload on a doc left with an illegal edge (PLANNED -> COMPLETE)"
write_doc "m-legal.md" "Status: COMPLETE\nFrom: EXECUTED\nReview: passed\nCompleted: 2026-08-14\n"
run_multi_payload "$PLANS/m-legal.md"
assert_exit0 "MultiEdit payload on a doc left with a legal edge"

echo
echo "=== Epistemic: gates by value, never by presence ==="
# Coherence, not presence: requiring the field on READY would rebuild the
# `Review: pending` failure (a required field with an override becomes a field
# everyone sets to the override). UNTESTED + READY stays legal AND visible.

write_doc "p-conflicted.md" "Status: READY\nEpistemic: CONFLICTED\n"
run "$PLANS/p-conflicted.md"
assert_blocked "READY + CONFLICTED"
case "$LAST_MSG" in *"not legal while Epistemic"*) pass "explains — READY blocked by epistemic state" ;; *) fail "no reason for READY+CONFLICTED (got: ${LAST_MSG:-<empty>})" ;; esac

write_doc "p-blocked.md" "Status: READY\nEpistemic: BLOCKED\n"
run "$PLANS/p-blocked.md"
assert_blocked "READY + BLOCKED"

write_doc "p-untested.md" "Status: READY\nEpistemic: UNTESTED\n"
run "$PLANS/p-untested.md"
assert_exit0 "READY + UNTESTED is legal and visible by design"

write_doc "p-noconflict.md" "Status: READY\nEpistemic: NO_CONFLICT\n"
run "$PLANS/p-noconflict.md"
assert_exit0 "READY + NO_CONFLICT"

# CONFLICTED is only incoherent with READY — it must not block other states.
write_doc "p-planned.md" "Status: PLANNED\nEpistemic: CONFLICTED\n"
run "$PLANS/p-planned.md"
assert_exit0 "CONFLICTED is legal on a non-READY state"

write_doc "p-badenum.md" "Status: PLANNED\nEpistemic: PROBABLY_FINE\n"
run "$PLANS/p-badenum.md"
assert_blocked "invalid Epistemic enum value"

write_doc "p-absent.md" "Status: READY\n"
run "$PLANS/p-absent.md"
assert_exit0 "Epistemic: absent is valid — the hook never requires it"

# Provenance companions are free-form and must not trip the enum check.
write_doc "p-prov.md" "Status: READY\nEpistemic: NO_CONFLICT\nEpistemic-by: /assumption-audit\nEpistemic-at: 2026-08-14\nEpistemic-findings: 0\n"
run "$PLANS/p-prov.md"
assert_exit0 "Epistemic provenance companions accepted"

# --- COMPLETE checks its companions by value, not presence -------------------
# Status: and Review: are separate Edits, so a doc can transiently sit at
# COMPLETE while Review: still reads pending. COMPLETE asserts an outcome, so
# presence-only validation would certify the exact stuck-at-pending shape this
# build exists to unstick.

write_doc "c-pending.md" "Status: COMPLETE\nFrom: EXECUTED\nReview: pending\nCompleted: 2026-08-14\n"
run "$PLANS/c-pending.md"
assert_blocked "COMPLETE + Review: pending"
case "$LAST_MSG" in *"Review: passed"*) pass "explains — COMPLETE needs a passed review" ;; *) fail "no reason for COMPLETE+pending (got: ${LAST_MSG:-<empty>})" ;; esac

write_doc "c-noreview.md" "Status: COMPLETE\nFrom: EXECUTED\nCompleted: 2026-08-14\n"
run "$PLANS/c-noreview.md"
assert_blocked "COMPLETE with no Review: line"

write_doc "c-nodate.md" "Status: COMPLETE\nFrom: EXECUTED\nReview: passed\n"
run "$PLANS/c-nodate.md"
assert_blocked "COMPLETE with no Completed: date"

write_doc "c-ok.md" "Status: COMPLETE\nFrom: EXECUTED\nReview: passed\nCompleted: 2026-08-14\n"
run "$PLANS/c-ok.md"
assert_exit0 "COMPLETE with Review: passed + Completed:"

# --- Fence detection is by marker and width, not a bare toggle ----------------
# A 4-backtick block wrapping a 3-backtick one is the standard way to document
# fence syntax. A boolean toggled on any ``` desyncs and leaks the inner
# content as front matter; tilde fences bypass a backtick-only matcher entirely.

write_doc "f-nested.md" "Status: PLANNED\n\`\`\`\`\n\`\`\`\nStatus: COMPLETE\n\`\`\`\n\`\`\`\`\n"
run "$PLANS/f-nested.md"
assert_exit0 "nested 4-backtick fence does not leak an inner Status:"

write_doc "f-tilde.md" "Status: PLANNED\n~~~\nStatus: COMPLETE\n~~~\n"
run "$PLANS/f-tilde.md"
assert_exit0 "tilde fence hides its contents like a backtick fence"

# The front-matter value must still win — proof the filter drops the snippet
# rather than merely tolerating it.
write_doc "f-tilde-super.md" "Status: PLANNED\n~~~\nStatus: SUPERSEDED\n~~~\n"
run "$PLANS/f-tilde-super.md"
assert_exit0 "a fenced SUPERSEDED does not trigger the Superseded-by: requirement"

# --- The transition ledger (step 4) -------------------------------------------
# The hook is the only component that sees every accepted edge, so it is the only
# place D10 — the loop-back count — can be recorded. Three properties matter, and
# each one is a way the count could lie:
#
#   1. an accepted edge is recorded (or the count undercounts)
#   2. a *rejected* edge is not (or an attempt inflates the count it exists to measure)
#   3. a non-transition write is not (or prose edits bury the traversals in noise)

# ledger_count <from> <to> -> number of matching records
ledger_count() {
  grep -c "\"from\":\"$1\",\"to\":\"$2\"" "$GALACTUS_TRANSITION_LOG" 2>/dev/null || true
}

: > "$GALACTUS_TRANSITION_LOG"

write_doc "t-accept.md" "Status: EXECUTED\nFrom: IN_PROGRESS\nReview: pending\n"
run "$PLANS/t-accept.md"
[ "$(ledger_count IN_PROGRESS EXECUTED)" -eq 1 ] \
  && pass "ledger records an accepted edge" \
  || fail "ledger records an accepted edge (got $(ledger_count IN_PROGRESS EXECUTED))"

# The loop-back itself — the edge D10 counts and the corpus has never shown.
write_doc "t-loopback.md" "Status: PLANNED\nFrom: EXECUTED\n"
run "$PLANS/t-loopback.md"
[ "$(ledger_count EXECUTED PLANNED)" -eq 1 ] \
  && pass "ledger records the EXECUTED -> PLANNED loop-back (D10)" \
  || fail "ledger records the EXECUTED -> PLANNED loop-back (D10)"

# A blocked write never landed, so the transition did not happen. Counting the
# attempt would inflate exactly the number the ledger exists to measure.
write_doc "t-reject.md" "Status: COMPLETE\nFrom: IN_PROGRESS\nReview: passed\nCompleted: 2026-08-14\n"
run "$PLANS/t-reject.md"
assert_blocked "illegal edge is rejected — precondition for the next assertion"
[ "$(ledger_count IN_PROGRESS COMPLETE)" -eq 0 ] \
  && pass "ledger does NOT record a rejected edge" \
  || fail "ledger does NOT record a rejected edge"

# Most writes to a plan doc are prose edits, not transitions. `From:` absent is
# the signal for "this was not an edge" — recording those buries the traversals.
before=$(wc -l < "$GALACTUS_TRANSITION_LOG")
write_doc "t-prose.md" "Status: PLANNED\n\nSome prose, no From: line.\n"
run "$PLANS/t-prose.md"
assert_exit0 "a write with no From: is valid — not every write is a transition"
[ "$(wc -l < "$GALACTUS_TRANSITION_LOG")" -eq "$before" ] \
  && pass "ledger does NOT record a write that declares no From:" \
  || fail "ledger does NOT record a write that declares no From:"

# --- The recorder marker (galactus#20 fix direction 2) ------------------------
# The ledger above records edges *traversed*. That leaves one thing unsaid: a
# session where nothing moved is byte-identical to a session where no recorder
# ran — the failure #20 hit, where the wrong copy of this hook won and recorded
# nothing at all. A once-per-session marker is what makes the difference legible.
#
# `run()` deliberately sends no session_id, which is why nothing above emitted a
# marker. That is itself the first property: no id, no marker — never an
# invented one.

# run_sid <session-id> <path> — the payload the harness actually supplies.
run_sid() {
  local sid="$1" p="$2" err
  err="$TMP/stderr.$$"
  set +e
  printf '{"session_id":"%s","tool_input":{"file_path":"%s"}}' "$sid" "$p" | bash "$HOOK" 2>"$err"
  LAST_RC=$?
  set -e
  LAST_MSG=$(cat "$err")
}

marker_count() {
  grep -c "\"kind\":\"session\",\"session\":\"$1\"" "$GALACTUS_TRANSITION_LOG" 2>/dev/null || true
}

[ "$(grep -c '"kind":"session"' "$GALACTUS_TRANSITION_LOG" 2>/dev/null || true)" -eq 0 ] \
  && pass "no session_id yields no marker — the hook never invents a session identity" \
  || fail "no session_id yields no marker"

# Marker fixtures need their own TMPDIR: the once-per-session latch is a sentinel
# file, and a stale one from an earlier run would silently suppress the marker,
# turning this section green for the wrong reason.
export TMPDIR="$TMP/sentinels"
mkdir -p "$TMPDIR"

# The case the marker exists for: a validate pass that moved nothing. Every
# assertion above this point involves an edge; this one has none, which is
# exactly why the edge ledger alone could not witness it.
: > "$GALACTUS_TRANSITION_LOG"
write_doc "m-prose.md" "Status: PLANNED\n\nProse only, no From: line.\n"
run_sid "SESS-A" "$PLANS/m-prose.md"
assert_exit0 "a no-transition write still passes"
[ "$(marker_count SESS-A)" -eq 1 ] \
  && pass "a pass with NO transition still marks the recorder alive" \
  || fail "a pass with NO transition still marks the recorder alive"
[ "$(grep -vc '"kind":"session"' "$GALACTUS_TRANSITION_LOG" 2>/dev/null || true)" -eq 0 ] \
  && pass "the marker is not an edge — it adds no transition record" \
  || fail "the marker is not an edge"

# Once per session, not once per write. The ledger is never rotated, so a marker
# on every write would bury the edges it exists to contextualize. This also
# covers the merged-settings double-fire: both hook copies run, one marker lands.
run_sid "SESS-A" "$PLANS/m-prose.md"
run_sid "SESS-A" "$PLANS/m-prose.md"
[ "$(marker_count SESS-A)" -eq 1 ] \
  && pass "the marker is latched — one per session, not one per write" \
  || fail "the marker is latched (got $(marker_count SESS-A))"

# A different session is a different marker: that is what makes a *gap* visible
# rather than inferred.
run_sid "SESS-B" "$PLANS/m-prose.md"
[ "$(marker_count SESS-B)" -eq 1 ] \
  && pass "a second session records its own marker" \
  || fail "a second session records its own marker"

# A rejected write means the recorder ran and disagreed. It was still alive, and
# the marker must say so — otherwise a session that only ever wrote invalid docs
# reads as no recorder at all.
run_sid "SESS-C" "$PLANS/t-reject.md"
assert_blocked "illegal edge still rejected under a session id"
[ "$(marker_count SESS-C)" -eq 0 ] \
  && pass "a blocked write records no marker — the doc never landed" \
  || fail "a blocked write records no marker"

# --- The backfill marker ------------------------------------------------------
# Reconciling a stranded doc with work already merged walks real edges. They are
# edits, not cycles, and the ledger they land in is the sole input to the
# loop-back rate — so the writer says which kind it wrote and the reader
# (review/transitions.py) excludes the reconciliation ones from every count.
#
# Two properties, and the second is the one that would silently break: the flag
# must not become part of the dedup key, or the same edge written once
# backfilled and once live would stop collapsing and re-open the double-count
# bug the tail -1 guard exists to prevent.

: > "$GALACTUS_TRANSITION_LOG"

write_doc "b-fill.md" "Status: EXECUTED\nFrom: IN_PROGRESS\nReview: pending\n"
GALACTUS_BACKFILL=1 run "$PLANS/b-fill.md"
assert_exit0 "a backfilled edge is still validated like any other"
[ "$(grep -c '"backfill":true' "$GALACTUS_TRANSITION_LOG" 2>/dev/null || true)" -eq 1 ] \
  && pass "GALACTUS_BACKFILL marks the edge it wrote" \
  || fail "GALACTUS_BACKFILL marks the edge it wrote"

: > "$GALACTUS_TRANSITION_LOG"
write_doc "b-live.md" "Status: EXECUTED\nFrom: IN_PROGRESS\nReview: pending\n"
run "$PLANS/b-live.md"
[ "$(grep -c '"backfill"' "$GALACTUS_TRANSITION_LOG" 2>/dev/null || true)" -eq 0 ] \
  && pass "an unflagged edge carries no backfill key — absence means live" \
  || fail "an unflagged edge carries no backfill key"

# The dedup guard is edge-scoped, so the merged-settings double-fire collapses
# whether or not the flag is set. Simulated here by running the hook twice on
# one doc, which is what two registered copies of it do on a single Write.
: > "$GALACTUS_TRANSITION_LOG"
write_doc "b-dedup.md" "Status: EXECUTED\nFrom: IN_PROGRESS\nReview: pending\n"
GALACTUS_BACKFILL=1 run "$PLANS/b-dedup.md"
GALACTUS_BACKFILL=1 run "$PLANS/b-dedup.md"
[ "$(wc -l < "$GALACTUS_TRANSITION_LOG")" -eq 1 ] \
  && pass "the backfill flag stays out of the dedup key" \
  || fail "the backfill flag stays out of the dedup key ($(wc -l < "$GALACTUS_TRANSITION_LOG") records)"

# --- The double-fire is CONCURRENT ---------------------------------------------
# Every dedup case above runs the hook in SERIES, which the `tail -1` read collapses
# on its own. Two registered copies fired on one Write overlap: both read the ledger
# before either appends, both miss the match, both write. That is not hypothetical —
# it produced two records for one edge at an identical timestamp in the real galactus
# ledger on 2026-08-15, which is the double count the guard exists to prevent
# occurring inside the guard. Series-only coverage is why it went unseen.

: > "$GALACTUS_TRANSITION_LOG"
write_doc "b-race.md" "Status: EXECUTED\nFrom: IN_PROGRESS\nReview: pending\n"
printf '{"tool_input":{"file_path":"%s"}}' "$PLANS/b-race.md" > "$TMP/race.json"
for _ in 1 2 3 4 5 6 7 8; do
  bash "$HOOK" < "$TMP/race.json" >/dev/null 2>&1 &
done
wait || true
RACE_N=$(wc -l < "$GALACTUS_TRANSITION_LOG")
[ "$RACE_N" -eq 1 ] \
  && pass "concurrent double-fire collapses to one record" \
  || fail "concurrent double-fire collapses to one record (got $RACE_N)"

# The lock must not outlive the call. A leaked lock directory makes every later write
# pay the full timeout and then append unlocked — the race back, plus a 1s stall on
# every plan-doc edit.
[ ! -d "${GALACTUS_TRANSITION_LOG}.lock" ] \
  && pass "the ledger lock is released, not leaked" \
  || fail "the ledger lock is released, not leaked"

echo "=== Course grounding is required at RESEARCHED ==="
# Keyed on the state, because /proto-research creates its doc at RESEARCHED with no
# From:. Both directions matter: the rule fires only at RESEARCHED, and an outage is
# recorded rather than blocked, so research never stalls on Librarian.

G_HEAD="Status: RESEARCHED\n\n## Research\n\n"
G_TAIL="\n### Findings\n- something\n\n## Plan\n"

# label|body under ## Research
declare -a G_OK=(
  "query line|### Course grounding\n- query: \`evals\` (domain=course) → 3 hits\n  - used: course/evals/notes/01\n"
  "zero-hit query line|### Course grounding\n- query: \`evals\` (domain=course) → 0 hits — no course coverage for evals\n"
  "unavailable line, em dash|### Course grounding\nLibrarian: unavailable — MCP tools missing\n"
  "unavailable line, hyphen|### Course grounding\nLibrarian: unavailable - MCP tools missing\n"
)
i=0
for entry in "${G_OK[@]}"; do
  i=$((i+1))
  write_doc "g-ok-$i.md" "$G_HEAD${entry#*|}$G_TAIL"
  run "$PLANS/g-ok-$i.md"
  assert_exit0 "grounding accepted: ${entry%%|*}"
  [ -z "$LAST_MSG" ] && pass "silent — ${entry%%|*}" || fail "warned on ${entry%%|*}: $LAST_MSG"
done

# label|body under ## Research|expected substring in the rejection
declare -a G_BAD=(
  "no section|### Scope\nsomething\n|requires \`### Course grounding\`"
  "empty heading|### Course grounding\n|needs a non-empty"
  "prose only|### Course grounding\nDid not get to it.\n|needs a non-empty"
  "unavailable, em dash, no reason|### Course grounding\nLibrarian: unavailable —\n|needs a non-empty"
  "unavailable, hyphen, blank reason|### Course grounding\nLibrarian: unavailable -   \n|needs a non-empty"
  "unavailable, no separator|### Course grounding\nLibrarian: unavailable\n|needs a non-empty"
  "query line with no query|### Course grounding\n- query:\n|needs a non-empty"
)
i=0
for entry in "${G_BAD[@]}"; do
  i=$((i+1))
  label="${entry%%|*}"; rest="${entry#*|}"
  write_doc "g-bad-$i.md" "$G_HEAD${rest%|*}$G_TAIL"
  run "$PLANS/g-bad-$i.md"
  assert_blocked "grounding rejected: $label"
  want="${rest##*|}"
  case "$LAST_MSG" in
    *"$want"*) pass "explains — $label" ;;
    *) fail "no reason matching '$want' — $label (got: ${LAST_MSG:-<empty>})" ;;
  esac
done

# The rejection has to teach the fix, so it names both accepted forms.
case "$LAST_MSG" in
  *"- query:"*"Librarian: unavailable — <reason>"*) pass "the rejection names both accepted forms" ;;
  *) fail "the rejection names both accepted forms (got: ${LAST_MSG:-<empty>})" ;;
esac

# Boundaries: the section has to be in the right place, and a query elsewhere must
# not satisfy it.
write_doc "g-wrong-parent.md" "Status: RESEARCHED\n\n## Research\n\n### Findings\nx\n\n## Plan\n\n### Course grounding\n- query: \`q\` → 1 hits\n"
run "$PLANS/g-wrong-parent.md"
assert_blocked "section under a different ## heading"

write_doc "g-no-research.md" "Status: RESEARCHED\n\n### Course grounding\n- query: \`q\` → 1 hits\n"
run "$PLANS/g-no-research.md"
assert_blocked "section with no ## Research above it"

write_doc "g-fenced.md" "Status: RESEARCHED\n\n## Research\n\n\`\`\`\n### Course grounding\n- query: \`q\` → 1 hits\n\`\`\`\n"
run "$PLANS/g-fenced.md"
assert_blocked "section only inside a fence"

write_doc "g-fenced-line.md" "Status: RESEARCHED\n\n## Research\n\n### Course grounding\n\`\`\`\n- query: \`q\` → 1 hits\n\`\`\`\n"
run "$PLANS/g-fenced-line.md"
assert_blocked "real heading whose only query line is fenced"

write_doc "g-next-section.md" "Status: RESEARCHED\n\n## Research\n\n### Course grounding\n\n### Findings\n- query: \`q\` → 1 hits\n"
run "$PLANS/g-next-section.md"
assert_blocked "a query line in the next ### section does not count"

write_doc "g-sub-heading.md" "Status: RESEARCHED\n\n## Research\n\n### Course grounding\n#### Core question\n- query: \`q\` → 1 hits\n"
run "$PLANS/g-sub-heading.md"
assert_exit0 "a #### inside the section does not end it"

# The rule applies at RESEARCHED and nowhere else. Every doc past this point reached
# its state some other way or predates the rule, and must stay writable.
write_doc "g-planned.md" "Status: PLANNED\n\n## Research\n\n### Findings\nx\n"
run "$PLANS/g-planned.md"
assert_exit0 "PLANNED with no section — the rule is keyed on RESEARCHED"

write_doc "g-research.md" "Status: RESEARCH\n\n## Research\n"
run "$PLANS/g-research.md"
assert_exit0 "RESEARCH with no section — research still under way"

# A fenced RESEARCHED is an example, not the doc's state.
write_doc "g-fenced-status.md" "Status: PLANNED\n\n\`\`\`\nStatus: RESEARCHED\n\`\`\`\n"
run "$PLANS/g-fenced-status.md"
assert_exit0 "a fenced Status: RESEARCHED does not trigger the rule"

# A rejected origin edge is not recorded, and an accepted one still is.
: > "$GALACTUS_TRANSITION_LOG"
write_doc "g-edge-bad.md" "Status: RESEARCHED\nFrom: RESEARCH\n"
run "$PLANS/g-edge-bad.md"
assert_blocked "RESEARCH -> RESEARCHED with no section"
[ "$(ledger_count RESEARCH RESEARCHED)" -eq 0 ] \
  && pass "ledger does NOT record an ungrounded RESEARCHED edge" \
  || fail "ledger does NOT record an ungrounded RESEARCHED edge"
write_doc "g-edge-ok.md" "Status: RESEARCHED\nFrom: RESEARCH\n\n## Research\n\n### Course grounding\nLibrarian: unavailable — down\n"
run "$PLANS/g-edge-ok.md"
[ "$(ledger_count RESEARCH RESEARCHED)" -eq 1 ] \
  && pass "ledger records a grounded RESEARCHED edge" \
  || fail "ledger records a grounded RESEARCHED edge"

echo "=== spike/* branches skip validation; other branches do not ==="
# Spikes carry no plan doc by design, so the state machine stands down there. The
# control case on a feature branch proves the skip is the branch, not the fixture.
SPIKE="$TMP/spike-repo"
mkdir -p "$SPIKE/.claude/docs/plans"
git -C "$SPIKE" init -q -b spike/try-a-thing
printf 'Status: BOGUS\n' > "$SPIKE/.claude/docs/plans/s.md"
run "$SPIKE/.claude/docs/plans/s.md"
assert_exit0 "invalid Status on a spike/* branch"
git -C "$SPIKE" checkout -q -b GAL-1-feature
run "$SPIKE/.claude/docs/plans/s.md"
[ "$LAST_RC" -eq 2 ] && pass "same doc on a feature branch is rejected" || fail "same doc on a feature branch exited $LAST_RC (must be 2)"

# Same shape for course grounding, with the skip proved in both directions.
printf 'Status: RESEARCHED\n' > "$SPIKE/.claude/docs/plans/g.md"
run "$SPIKE/.claude/docs/plans/g.md"
assert_blocked "RESEARCHED with no section on a feature branch"
git -C "$SPIKE" checkout -q -b spike/grounding
run "$SPIKE/.claude/docs/plans/g.md"
assert_exit0 "RESEARCHED with no section on a spike/* branch"

echo "=== Malformed and conflicting headers (regression) ==="
# Added as a block: duplicate/conflicting fields, encodings, quoting, hostile payloads.
# Expected outcomes come from what the hook's code and comments intend. Every gap found
# in the first pass of this block is fixed and promoted to a counted assertion; a new
# unfixed gap should be added as a printed, uncounted KNOWN-GAP line.

# run_raw <stdin-payload> — hook payloads that are not the well-formed shape.
run_raw() {
  local err="$TMP/stderr.$$"
  printf '%s' "$1" > "$TMP/raw.json"
  set +e
  bash "$HOOK" < "$TMP/raw.json" >/dev/null 2>"$err"
  LAST_RC=$?
  set -e
  LAST_MSG=$(cat "$err")
}

# -- Duplicate Status:/From: — one header field, one line --------------------------
write_doc "m-dup-bogus-first.md" "Status: BOGUS\nStatus: PLANNED\n"
run "$PLANS/m-dup-bogus-first.md"
assert_blocked "two Status: lines, first is invalid"

write_doc "m-dup-same.md" "Status: PLANNED\nStatus: PLANNED\n"
run "$PLANS/m-dup-same.md"
assert_blocked "two Status: lines with the same value (identical duplicates rejected too)"
case "$LAST_MSG" in *"declared 2 times"*) pass "explains — identical duplicate" ;; *) fail "identical duplicate message — $LAST_MSG" ;; esac

write_doc "m-dup-body.md" "Status: PLANNED\n\n## Notes\n**Status:** PLANNED -> READY (prose, not a declaration of this doc)\n"
run "$PLANS/m-dup-body.md"
assert_exit0 "a Status:-shaped line in the body, after a ## heading, is not a header duplicate"

write_doc "m-dup-fenced.md" "Status: PLANNED\n\n\`\`\`\nStatus: COMPLETE\n\`\`\`\n"
run "$PLANS/m-dup-fenced.md"
assert_exit0 "a fenced second Status: is not a duplicate"

# Conflicting duplicates: the second line is never read, so an invalid or contradictory
# second declaration lands silently. A doc that declares two states is ambiguous.
write_doc "m-dup-conflict.md" "Status: PLANNED\nStatus: COMPLETE\n"
run "$PLANS/m-dup-conflict.md"
assert_blocked "two Status: lines, PLANNED then COMPLETE"
case "$LAST_MSG" in *"conflicting values"*) pass "explains — conflicting Status:" ;; *) fail "conflict message — $LAST_MSG" ;; esac

write_doc "m-dup-conflict-bogus.md" "Status: PLANNED\nStatus: BOGUS\n"
run "$PLANS/m-dup-conflict-bogus.md"
assert_blocked "two Status: lines, PLANNED then BOGUS"

# -- Duplicate From: ----------------------------------------------------------------
write_doc "m-from-first-illegal.md" "Status: REFINED\nFrom: READY\nFrom: PLANNED\n"
run "$PLANS/m-from-first-illegal.md"
assert_blocked "two From: lines, first is an illegal edge (first-match-wins)"

write_doc "m-from-conflict.md" "Status: REFINED\nFrom: PLANNED\nFrom: READY\n"
run "$PLANS/m-from-conflict.md"
assert_blocked "two From: lines, legal then illegal"
write_doc "m-from-same.md" "Status: REFINED\nFrom: PLANNED\nFrom: PLANNED\n"
run "$PLANS/m-from-same.md"
assert_blocked "two identical From: lines"

# -- Status vocabulary: case and emptiness ------------------------------------------
write_doc "m-lower.md" "Status: planned\n"
run "$PLANS/m-lower.md"
assert_blocked "lowercase state token"
case "$LAST_MSG" in *"not a canonical state"*) pass "explains — lowercase token" ;; *) fail "no reason for lowercase (got: ${LAST_MSG:-<empty>})" ;; esac

write_doc "m-title.md" "Status: Planned\n"
run "$PLANS/m-title.md"
assert_blocked "Title-case state token"

write_doc "m-empty-value.md" "Status:\n"
run "$PLANS/m-empty-value.md"
assert_blocked "Status: with no value"

# -- Quoted blocks are not declarations (the key must start the line) ----------------
write_doc "m-quote-only.md" "# Design\n\n> Status: BOGUS\n"
run "$PLANS/m-quote-only.md"
assert_exit0 "Status: only inside a blockquote does not register"

write_doc "m-quote-after.md" "Status: PLANNED\n\n> Status: COMPLETE\n> Review: passed\n"
run "$PLANS/m-quote-after.md"
assert_exit0 "a quoted Status: does not override the real one"

write_doc "m-quote-companion.md" "Status: EXECUTED\n\n> Review: passed\n"
run "$PLANS/m-quote-companion.md"
assert_blocked "a quoted Review: does not satisfy EXECUTED"

# -- CRLF line endings ---------------------------------------------------------------
write_doc "m-crlf-ok.md" "Status: PLANNED\r\n"
run "$PLANS/m-crlf-ok.md"
assert_exit0 "CRLF, valid Status"

write_doc "m-crlf-companion.md" "Status: EXECUTED\r\nReview: pending\r\n"
run "$PLANS/m-crlf-companion.md"
assert_exit0 "CRLF, EXECUTED with its Review:"

write_doc "m-crlf-bad.md" "Status: BOGUS\r\n"
run "$PLANS/m-crlf-bad.md"
assert_blocked "CRLF, invalid Status"

write_doc "m-crlf-edge.md" "Status: PLANNED\r\nFrom: READY\r\n"
run "$PLANS/m-crlf-edge.md"
assert_blocked "CRLF, illegal edge READY -> PLANNED"

write_doc "m-crlf-fence.md" "Status: PLANNED\r\n\`\`\`\r\nStatus: BOGUS\r\n\`\`\`\r\n"
run "$PLANS/m-crlf-fence.md"
assert_exit0 "CRLF, fenced Status: still hidden"

# -- Leading BOM ---------------------------------------------------------------------
# A BOM makes line 1 start with U+FEFF, so the first line no longer matches and the
# header is read as absent. The doc's real Status: is then never validated.
write_doc "m-bom-bad.md" "\xef\xbb\xbfStatus: BOGUS\n"
run "$PLANS/m-bom-bad.md"
assert_blocked "BOM before an invalid Status: (header now read)"
case "$LAST_MSG" in *"not a canonical state"*) pass "explains — BOM'd invalid Status:" ;; *) fail "BOM message — $LAST_MSG" ;; esac

write_doc "m-bom-companion.md" "\xef\xbb\xbfStatus: EXECUTED\n"
run "$PLANS/m-bom-companion.md"
assert_blocked "BOM before EXECUTED with no Review: (header now read)"

write_doc "m-bom-crlf.md" "\xef\xbb\xbfStatus: BOGUS\r\n"
run "$PLANS/m-bom-crlf.md"
assert_blocked "BOM plus CRLF, invalid Status:"

write_doc "m-bom-dup.md" "\xef\xbb\xbfStatus: PLANNED\nStatus: PLANNED\n"
run "$PLANS/m-bom-dup.md"
assert_blocked "BOM on line 1 counts toward duplicate detection"

write_doc "m-bom-ok.md" "\xef\xbb\xbfStatus: PLANNED\n"
run "$PLANS/m-bom-ok.md"
assert_exit0 "BOM before a valid Status: does not crash the hook"

# -- Status outside the header --------------------------------------------------------
# The hook has no notion of a header: it scans the whole (unfenced) file. The existing
# t-only case relies on that, so a declaration under a heading is still a declaration.
write_doc "m-body-bad.md" "# Plan\n\n## Notes\nStatus: BOGUS\n"
run "$PLANS/m-body-bad.md"
assert_blocked "Status: under a heading is still validated"

write_doc "m-body-companion.md" "# Plan\n\n## Notes\nStatus: EXECUTED\n"
run "$PLANS/m-body-companion.md"
assert_blocked "EXECUTED declared under a heading still needs Review:"

# -- Empty and whitespace-only files ----------------------------------------------------
write_doc "m-empty.md" ""
run "$PLANS/m-empty.md"
assert_exit0 "empty file"
[ -z "$LAST_MSG" ] && pass "silent — empty file" || fail "warned on empty file: $LAST_MSG"

write_doc "m-blank.md" "\n\n   \n"
run "$PLANS/m-blank.md"
assert_exit0 "whitespace-only file"

# -- Describes: is not this hook's field -------------------------------------------------
# CLAUDE.md asks every plan header to carry `Describes:`. This hook reads the file AFTER
# the write and cannot tell a new doc from an edit, so it never requires it (about 60
# existing docs lack it); the origin-write rule lives in plan_transition_validate.sh only.
# Pinned so the rule stays in one place.
write_doc "m-no-describes.md" "Status: PLANNED\nTrack: agent\n"
run "$PLANS/m-no-describes.md"
assert_exit0 "Status: with no Describes: (not required by this hook)"

# -- Undecodable bytes -----------------------------------------------------------------
# Invalid UTF-8 is a clear rejection naming the file, not a traceback and not a pass.
write_doc "m-badbytes.md" "Status: BOGUS\n\xff\xfe\n"
run "$PLANS/m-badbytes.md"
assert_blocked "invalid UTF-8 beside Status: BOGUS"
case "$LAST_MSG" in
  *"not valid UTF-8"*"m-badbytes.md"*|*"m-badbytes.md"*"not valid UTF-8"*) pass "explains — invalid UTF-8, names the file" ;;
  *) fail "invalid UTF-8 message — $LAST_MSG" ;;
esac
case "$LAST_MSG" in *Traceback*) fail "invalid UTF-8 produced a traceback" ;; *) pass "no traceback on invalid UTF-8" ;; esac

write_doc "m-badbytes-ok.md" "Status: PLANNED\n\xff\n"
run "$PLANS/m-badbytes-ok.md"
assert_blocked "invalid UTF-8 beside a VALID Status: is still blocked (header cannot be trusted)"

# Any other crash of the embedded Python blocks too: only an explicit success code is a
# pass. An unreadable file makes open() raise; skipped when running as root (chmod is moot).
write_doc "m-unreadable.md" "Status: PLANNED\n"
chmod 000 "$PLANS/m-unreadable.md"
if [ -r "$PLANS/m-unreadable.md" ]; then
  echo "SKIP: unreadable-file crash case (running with privileges that ignore chmod 000)"
else
  run "$PLANS/m-unreadable.md"
  assert_blocked "python crash (unreadable file)"
  case "$LAST_MSG" in
    *"could not run"*"m-unreadable.md"*) pass "crash: message says the validator could not run and names the file" ;;
    *) fail "crash message — $LAST_MSG" ;;
  esac
fi
chmod 644 "$PLANS/m-unreadable.md"

# A hook copied without plan_header.py must fail closed.
NOHELPER="$TMP/nohelper"
mkdir -p "$NOHELPER"
cp "$(dirname "$HOOK")/plan_status_validate.sh" "$(dirname "$HOOK")/lib.sh" "$NOHELPER/"
write_doc "m-nohelper.md" "Status: PLANNED\n"
printf '{"tool_input":{"file_path":"%s"}}' "$PLANS/m-nohelper.md" > "$TMP/raw.json"
set +e
bash "$NOHELPER/plan_status_validate.sh" < "$TMP/raw.json" >/dev/null 2>"$TMP/stderr.$$"
LAST_RC=$?
set -e
LAST_MSG=$(cat "$TMP/stderr.$$")
assert_blocked "hook installed without plan_header.py"
case "$LAST_MSG" in *"could not run"*) pass "missing helper: message says the validator could not run" ;; *) fail "missing helper message — $LAST_MSG" ;; esac

# -- Line splitting: only \n (and \r\n) separate lines, the same in both hooks ------------
# \x0c, \x0b, \x85 and \u2028 mid-line must not create a From:/Status: line.
write_doc "m-ff.md" "Status: PLANNED\nnote\x0cFrom: READY\nx\xc2\x85From: READY\ny\xe2\x80\xa8From: READY\nz\x0bStatus: BOGUS\n"
run "$PLANS/m-ff.md"
assert_exit0 "control characters mid-line do not create header lines"
write_doc "m-ff-ctl.md" "Status: PLANNED\nFrom: READY\n"
run "$PLANS/m-ff-ctl.md"
assert_blocked "control: a real From: READY line is still read"

# -- Hook payloads that are not the usual shape ------------------------------------------
run_raw ''
assert_exit0 "empty stdin payload"
run_raw '{"tool_input":{}}'
assert_exit0 "payload with no file_path"
run_raw '{"tool_input":{"content":"Status: BOGUS"}}'
assert_exit0 "payload with content but no file_path"
run_raw 'null'
assert_exit0 "JSON null payload"
# Post-write: the write has already landed, so a payload this hook cannot parse stays
# NON-blocking (jq aborts the shell with its own code, never 2). Only the pre-write hook
# blocks on this.
run_raw 'this is not json'
[ "$LAST_RC" -ne 2 ] && pass "payload that is not JSON does not block (post-write, unchanged)" || fail "non-JSON payload blocked the post-write hook"

echo
echo "RESULT: $PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
